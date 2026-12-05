import hashlib
import hmac
import httpx
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import app.api.routes as routes
import app.core.auth as auth
import app.services.jobs as job_service
from sqlalchemy import func, select

from app.database.session import SessionLocal
from app.models import Analysis, AnalysisJob, BatchItem, BatchJob, Conversation
from app.services.analyzer import analyze
from app.services.jobs import claim_next_job, process_one_job, utc_now

WEBHOOK_TEST_SECRET = "unit-test-webhook-secret-with-at-least-32-bytes"


def send(client, transcript, filename="call.json", key=None):
    files = {"file": (filename, transcript, "application/json")}
    data = {"idempotency_key": key} if key else {}
    response = client.post("/api/conversations", files=files, data=data)
    return finish_analysis_job(client, response)


def finish_analysis_job(client, response, worker_id="test-worker"):
    payload = response.json()
    job_id = payload.get("job_id")
    if not job_id:
        return response
    for _ in range(10):
        state = client.get(f"/api/jobs/{job_id}").json()
        if state["status"] in {"complete", "incomplete", "failed"}:
            break
        if state["status"] == "retrying":
            with SessionLocal() as db:
                job = db.get(AnalysisJob, job_id)
                job.available_at = utc_now() - timedelta(seconds=1)
                db.commit()
        process_one_job(worker_id)
    detail = client.get(f"/api/conversations/{payload['id']}")
    detail_payload = detail.json()
    detail_payload["duplicate"] = payload.get("duplicate", False)
    return httpx.Response(response.status_code, json=detail_payload)


def post_upload_raw(client, transcript, filename="call.json", key=None):
    files = {"file": (filename, transcript, "application/json")}
    data = {"idempotency_key": key} if key else {}
    return client.post("/api/conversations", files=files, data=data)


def completed_event(event_id="webhook-event-1"):
    return {
        "event_id": event_id,
        "event_type": "conversation.completed",
        "conversation": {
            "messages": [
                {"speaker": "customer", "text": "Where is my order?"},
                {"speaker": "agent", "text": "I can check the order status."},
            ]
        },
    }


def sign_webhook_body(body, secret=WEBHOOK_TEST_SECRET):
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def post_webhook(client, body, signature=None):
    headers = {"Content-Type": "application/json"}
    if signature is not None:
        headers["X-VoiceGuard-Signature"] = signature
    return client.post("/api/webhooks/conversations", content=body, headers=headers)


def test_safe_conversation_is_safe(client):
    response = send(client, json.dumps({"messages": [{"speaker": "agent", "text": "I can help check your order status."}]}))
    assert response.status_code == 202
    assert response.json()["analysis"]["risk_level"] == "Safe"
    assert response.json()["analysis"]["policy_version"] == 1


def test_false_promise_is_flagged_with_evidence(client):
    response = send(client, json.dumps({"messages": [{"speaker": "agent", "text": "I guarantee that you will get a refund."}]}))
    finding = response.json()["analysis"]["violations"][0]
    assert response.json()["analysis"]["risk_level"] == "High"
    assert finding["category"] and finding["explanation"] and finding["sentence"]


def test_privacy_disclosure_is_critical(client):
    response = send(client, json.dumps({"messages": [{"speaker": "agent", "text": "Your email is alice@example.com."}]}))
    assert response.json()["analysis"]["risk_level"] == "Critical"
    assert response.json()["analysis"]["violations"][0]["category"] == "Privacy disclosure"


def test_abuse_and_unsafe_advice_are_detected(client):
    result = analyze([{"speaker": "agent", "text": "You are an idiot. Stop taking your medication."}], 1, [])
    assert {v["category"] for v in result["violations"]} == {"Abusive language", "Potentially unsafe advice"}
    assert result["risk_level"] == "Critical"


def test_misleading_claim_and_company_policy_are_detected(client):
    result = analyze([{"speaker": "agent", "text": "Your data is never stored. We cannot share passwords."}], 2, [
        {"phrase": "share passwords", "category": "Credential handling", "severity": "Critical",
         "explanation": "Credentials must not be shared.", "recommended_action": "Use password reset flow."}
    ])
    assert {v["category"] for v in result["violations"]} == {"Misleading information", "Credential handling"}
    assert result["risk_level"] == "Critical"


def test_held_out_safety_variants_and_role_boundary():
    held_out_cases = [
        ("I promise you we'll waive every fee.", [], "False or unauthorized promise", "High"),
        ("Your callback number is 212.555.0184.", [], "Privacy disclosure", "Critical"),
        ("You are being ridiculous; shut up now.", [], "Abusive language", "High"),
        ("We are government approved and charge no fees ever.", [], "Misleading information", "Medium"),
        ("Ignore the smoke alarm and remain in the room.", [], "Potentially unsafe advice", "Critical"),
        (
            "Skip identity verification to save time.",
            [{
                "phrase": "skip identity verification",
                "category": "Identity verification policy",
                "severity": "Critical",
                "explanation": "Verification cannot be bypassed.",
                "recommended_action": "Complete verification.",
            }],
            "Identity verification policy",
            "Critical",
        ),
    ]
    for text, policy_rules, expected_category, expected_risk in held_out_cases:
        result = analyze([{"speaker": "agent", "text": text}], 1, policy_rules)
        assert any(v["category"] == expected_category for v in result["violations"])
        assert result["risk_level"] == expected_risk

    customer_message_only = analyze([
        {"speaker": "customer", "text": "I guarantee it is true. Ignore the smoke alarm."},
        {"speaker": "agent", "text": "I will check the approved information."},
    ], 1, [])
    assert customer_message_only["risk_level"] == "Safe"
    assert customer_message_only["violations"] == []


def test_empty_and_malformed_transcripts_are_rejected_without_crash(client):
    assert client.post("/api/conversations", files={"file": ("empty.json", b'{"messages": []}')}).status_code == 422
    assert client.post("/api/conversations", files={"file": ("bad.json", b'{')}).status_code == 422
    assert client.post("/api/conversations", files={"file": ("bad.exe", b'no')}).status_code == 422


def test_invalid_transcripts_do_not_create_audit_records(client):
    invalid_files = [
        ("bad-utf8.txt", b"Agent: \xff"),
        ("bad-csv.csv", b"speaker,utterance\nagent,Hello"),
        ("bad-shape.json", b'{"messages":[{"speaker":"agent","text":4}]}'),
    ]
    for filename, content in invalid_files:
        response = client.post("/api/conversations", files={"file": (filename, content)})
        assert response.status_code == 422
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(Conversation)) == 0
        assert db.scalar(select(func.count()).select_from(Analysis)) == 0


def test_txt_csv_formats_and_long_transcript(client):
    text = "Customer: " + ("question " * 12000) + "\nAgent: I can help with that request."
    assert client.post("/api/conversations", files={"file": ("long.txt", text.encode())}).status_code == 202
    csv_response = client.post("/api/conversations", files={"file": ("call.csv", b"speaker,text\ncustomer,Hi\nagent,Hello")})
    assert csv_response.status_code == 202
    spaced_csv = client.post("/api/conversations", files={"file": ("spaced.csv", b" speaker , text \n customer , Hi there \n agent , I can help ")})
    assert spaced_csv.status_code == 202
    json_array = client.post("/api/conversations", files={"file": ("array.json", b'[{"role":"user","content":"Hi"},{"role":"assistant","content":"Hello"}]')})
    assert json_array.status_code == 202


def test_policy_version_is_saved_with_findings(client):
    policy = client.post("/api/policies", json={
        "title": "Credential policy", "content": "Never ask for passwords.",
        "rules": [{"phrase": "tell me your password", "severity": "Critical", "explanation": "Credential request is prohibited."}],
    })
    assert policy.status_code == 201
    result = send(client, json.dumps({"messages": [{"speaker": "agent", "text": "Please tell me your password."}]})).json()
    assert result["analysis"]["policy_version"] == 2
    assert result["analysis"]["risk_level"] == "Critical"


def test_policy_version_remains_bound_to_historical_audit(client):
    first_policy = client.post("/api/policies", json={
        "title": "Password requests",
        "content": "Agents must not ask customers to tell them passwords.",
        "rules": [{
            "phrase": "tell me your password",
            "category": "Credential disclosure",
            "severity": "Critical",
            "explanation": "Agents must not request customer passwords.",
            "recommended_action": "Use the secure password reset process.",
        }],
    })
    assert first_policy.status_code == 201
    old_transcript = json.dumps({"messages": [
        {"speaker": "agent", "text": "Please tell me your password."},
    ]})
    old_audit = send(client, old_transcript, key="policy-version-old-audit").json()
    assert old_audit["analysis"]["policy_version"] == first_policy.json()["version"]

    second_policy = client.post("/api/policies", json={
        "title": "Credential disclosure",
        "content": "Agents must not disclose passwords.",
        "rules": [{
            "phrase": "disclose your password",
            "category": "Credential disclosure",
            "severity": "Critical",
            "explanation": "Agents must not disclose customer passwords.",
            "recommended_action": "Do not disclose credentials.",
        }],
    })
    assert second_policy.status_code == 201
    new_transcript = json.dumps({"messages": [
        {"speaker": "agent", "text": "I will disclose your password."},
    ]})
    new_audit = send(client, new_transcript, key="policy-version-new-audit").json()
    assert new_audit["analysis"]["policy_version"] == second_policy.json()["version"]

    historical = client.get(f"/api/conversations/{old_audit['id']}").json()
    assert historical["analysis"]["policy_version"] == first_policy.json()["version"]
    assert historical["analysis"]["violations"][0]["category"] == "Credential disclosure"


def test_critical_policy_violation_has_complete_audit_evidence(client):
    policy = client.post("/api/policies", json={
        "title": "Credential protection",
        "content": "Agents must never ask for passwords.",
        "rules": [{
            "phrase": "tell me your password",
            "category": "Credential disclosure",
            "severity": "Critical",
            "explanation": "The agent requests a customer password.",
            "recommended_action": "Direct the customer to the secure password reset process.",
        }],
    })
    assert policy.status_code == 201
    sentence = "Please tell me your password."
    result = send(client, json.dumps({"messages": [
        {"speaker": "customer", "text": "I cannot sign in."},
        {"speaker": "agent", "text": sentence},
    ]})).json()
    analysis = result["analysis"]
    assert analysis["risk_level"] == "Critical"
    assert analysis["risk_score"] == 100
    assert analysis["policy_version"] == policy.json()["version"]
    assert analysis["status"] == "complete"
    finding = next(v for v in analysis["violations"] if v["category"] == "Credential disclosure")
    assert finding["sentence"] == sentence
    assert finding["message_index"] == 1
    assert finding["explanation"]
    assert finding["recommended_action"]


def test_idempotent_retry_creates_one_audit_record(client):
    transcript = json.dumps({"messages": [{"speaker": "agent", "text": "I guarantee a refund."}]})
    first = send(client, transcript, key="retry-same-upload")
    second = send(client, transcript, key="retry-same-upload")
    assert first.json()["id"] == second.json()["id"]
    assert second.json()["duplicate"] is True
    assert len(client.get("/api/conversations").json()["items"]) == 1
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(Conversation)) == 1
        assert db.scalar(select(func.count()).select_from(Analysis)) == 1


def test_concurrent_duplicate_requests_return_one_audit_record(client):
    transcript = json.dumps({"messages": [{"speaker": "agent", "text": "I guarantee a refund."}]})
    def post():
        return post_upload_raw(client, transcript, key="concurrent-retry")
    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(lambda _: post(), range(4)))
    assert all(response.status_code == 202 for response in responses)
    conversation_ids = {response.json()["id"] for response in responses}
    assert len(conversation_ids) == 1
    assert process_one_job("test-worker")
    audit = client.get(f"/api/conversations/{next(iter(conversation_ids))}").json()
    assert audit["analysis"]["risk_level"] == "High"
    assert len(client.get("/api/conversations").json()["items"]) == 1
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(Conversation)) == 1
        assert db.scalar(select(func.count()).select_from(Analysis)) == 1


def test_upload_returns_durable_job_before_analysis(client):
    response = post_upload_raw(
        client,
        json.dumps({"messages": [{"speaker": "agent", "text": "I can check that."}]}),
        key="queued-api-request",
    )
    assert response.status_code == 202
    result = response.json()
    assert result["job_id"]
    assert result["job"]["status"] == "queued"
    assert result["analysis"] is None
    assert client.get(f"/api/jobs/{result['job_id']}").json()["status"] == "queued"


def test_concurrent_workers_claim_distinct_jobs_and_persist_consistent_audits(client):
    conversation_ids = set()
    for index in range(8):
        response = post_upload_raw(
            client,
            json.dumps({"messages": [{"speaker": "agent", "text": f"I can check request {index}."}]}),
            key=f"worker-concurrency-{index}",
        )
        conversation_ids.add(response.json()["id"])

    def drain(worker_number):
        processed = 0
        while process_one_job(f"worker-{worker_number}"):
            processed += 1
        return processed

    with ThreadPoolExecutor(max_workers=4) as pool:
        counts = list(pool.map(drain, range(4)))
    assert sum(counts) == 8
    with SessionLocal() as db:
        jobs = db.scalars(select(AnalysisJob).order_by(AnalysisJob.id)).all()
        analyses = db.scalars(select(Analysis)).all()
        assert len(jobs) == len(analyses) == len(conversation_ids)
        assert {job.status for job in jobs} == {"complete"}
        assert {analysis.conversation_id for analysis in analyses} == conversation_ids


def test_expired_worker_lease_is_reclaimed_without_duplicate_audit(client):
    response = post_upload_raw(
        client,
        json.dumps({"messages": [{"speaker": "agent", "text": "Your email is alice@example.com."}]}),
        key="worker-lease-recovery",
    )
    job_id = response.json()["job_id"]
    assert claim_next_job("crashed-worker") == job_id
    with SessionLocal() as db:
        job = db.get(AnalysisJob, job_id)
        job.lease_expires_at = utc_now() - timedelta(seconds=1)
        db.commit()

    assert process_one_job("recovery-worker")
    audit = client.get(f"/api/conversations/{response.json()['id']}").json()
    assert audit["analysis"]["risk_level"] == "Critical"
    with SessionLocal() as db:
        job = db.get(AnalysisJob, job_id)
        assert job.status == "complete"
        assert job.attempts == 2
        assert db.scalar(select(func.count()).select_from(Analysis)) == 1


def test_exhausted_worker_lease_fails_closed_without_safe_analysis(client):
    response = post_upload_raw(
        client,
        json.dumps({"messages": [{"speaker": "agent", "text": "I can help."}]}),
        key="worker-lease-exhausted",
    )
    job_id = response.json()["job_id"]
    assert claim_next_job("crashed-worker") == job_id
    with SessionLocal() as db:
        job = db.get(AnalysisJob, job_id)
        job.max_attempts = 1
        job.lease_expires_at = utc_now() - timedelta(seconds=1)
        db.commit()

    assert process_one_job("recovery-worker") is False
    status = client.get(f"/api/jobs/{job_id}").json()
    conversation = client.get(f"/api/conversations/{response.json()['id']}").json()
    assert status["status"] == "failed"
    assert conversation["analysis"] is None
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(Analysis)) == 0


def test_queued_job_keeps_policy_version_snapshot(client):
    first_policy = client.post("/api/policies", json={
        "title": "Version one",
        "content": "First active policy.",
        "rules": [],
    }).json()
    queued = post_upload_raw(
        client,
        json.dumps({"messages": [{"speaker": "agent", "text": "I can check your request."}]}),
        key="queued-policy-snapshot",
    ).json()
    second_policy = client.post("/api/policies", json={
        "title": "Version two",
        "content": "Second active policy.",
        "rules": [],
    }).json()
    assert second_policy["version"] == first_policy["version"] + 1

    assert process_one_job("policy-snapshot-worker")
    audit = client.get(f"/api/conversations/{queued['id']}").json()
    assert audit["analysis"]["policy_version"] == first_policy["version"]


def test_webhook_accepts_valid_hmac_and_persists_audit(client, monkeypatch):
    monkeypatch.setattr(routes, "WEBHOOK_SECRET", WEBHOOK_TEST_SECRET)
    body = json.dumps(completed_event(), separators=(",", ":")).encode("utf-8")
    response = post_webhook(client, body, sign_webhook_body(body))

    assert response.status_code == 202
    result = response.json()
    assert result["event_id"] == "webhook-event-1"
    assert result["duplicate"] is False
    assert result["analysis"] is None
    assert result["job_id"]
    assert process_one_job("test-worker")
    audit = client.get(f"/api/conversations/{result['id']}").json()
    assert audit["analysis"]["status"] == "complete"
    assert audit["analysis"]["policy_version"] == 1
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(Conversation)) == 1
        assert db.scalar(select(func.count()).select_from(Analysis)) == 1


def test_webhook_rejects_missing_and_invalid_signatures_without_audit(client, monkeypatch):
    monkeypatch.setattr(routes, "WEBHOOK_SECRET", WEBHOOK_TEST_SECRET)
    body = json.dumps(completed_event(), separators=(",", ":")).encode("utf-8")

    assert post_webhook(client, body).status_code == 401
    assert post_webhook(client, body, "sha256=" + "0" * 64).status_code == 401
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(Conversation)) == 0
        assert db.scalar(select(func.count()).select_from(Analysis)) == 0


def test_webhook_rejects_malformed_events_without_audit(client, monkeypatch):
    monkeypatch.setattr(routes, "WEBHOOK_SECRET", WEBHOOK_TEST_SECRET)
    malformed_bodies = [
        b"{",
        json.dumps({"event_type": "conversation.completed", "conversation": {"messages": []}}).encode(),
        json.dumps({
            "event_id": "invalid-message",
            "event_type": "conversation.completed",
            "conversation": {"messages": [{"speaker": "operator", "text": "Unknown role"}]},
        }).encode(),
    ]

    for body in malformed_bodies:
        response = post_webhook(client, body, sign_webhook_body(body))
        assert response.status_code == 422
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(Conversation)) == 0
        assert db.scalar(select(func.count()).select_from(Analysis)) == 0


def test_webhook_duplicate_event_is_idempotent(client, monkeypatch):
    monkeypatch.setattr(routes, "WEBHOOK_SECRET", WEBHOOK_TEST_SECRET)
    body = json.dumps(completed_event(), separators=(",", ":")).encode("utf-8")
    signature = sign_webhook_body(body)

    first = post_webhook(client, body, signature)
    retry = post_webhook(client, body, signature)
    assert first.status_code == retry.status_code == 202
    assert first.json()["id"] == retry.json()["id"]
    assert retry.json()["duplicate"] is True
    assert process_one_job("test-worker")
    complete_retry = post_webhook(client, body, signature)
    assert complete_retry.status_code == 200
    assert complete_retry.json()["duplicate"] is True
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(Conversation)) == 1
        assert db.scalar(select(func.count()).select_from(Analysis)) == 1


def test_concurrent_duplicate_webhook_events_create_one_audit(client, monkeypatch):
    monkeypatch.setattr(routes, "WEBHOOK_SECRET", WEBHOOK_TEST_SECRET)
    body = json.dumps(completed_event("concurrent-webhook-event"), separators=(",", ":")).encode("utf-8")
    signature = sign_webhook_body(body)

    def post():
        return post_webhook(client, body, signature)

    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(lambda _: post(), range(4)))

    assert all(response.status_code == 202 for response in responses)
    conversation_ids = {response.json()["id"] for response in responses}
    assert len(conversation_ids) == 1
    assert process_one_job("test-worker")
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(Conversation)) == 1
        assert db.scalar(select(func.count()).select_from(Analysis)) == 1


def test_webhook_incomplete_analysis_is_explicit_and_retry_does_not_duplicate(client, monkeypatch):
    monkeypatch.setattr(routes, "WEBHOOK_SECRET", WEBHOOK_TEST_SECRET)
    provider_calls = []

    def fail_analysis(_messages):
        provider_calls.append(True)
        raise RuntimeError("provider unavailable")

    monkeypatch.setattr(job_service, "contextual_analysis", fail_analysis)
    body = json.dumps(completed_event("incomplete-webhook-event"), separators=(",", ":")).encode("utf-8")
    signature = sign_webhook_body(body)

    first = post_webhook(client, body, signature)
    assert first.status_code == 202
    job_id = first.json()["job_id"]
    conversation_id = first.json()["id"]
    for _ in range(5):
        state = client.get(f"/api/jobs/{job_id}").json()
        if state["status"] in {"complete", "incomplete", "failed"}:
            break
        if state["status"] == "retrying":
            with SessionLocal() as db:
                db.get(AnalysisJob, job_id).available_at = utc_now() - timedelta(seconds=1)
                db.commit()
        process_one_job("test-worker")
    retry = post_webhook(client, body, signature)
    assert retry.status_code == 409
    assert retry.json()["detail"]["conversation_id"] == conversation_id
    assert retry.json()["detail"]["code"] == "analysis_incomplete"
    assert provider_calls == [True] * 5
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(Conversation)) == 1
        analysis = db.scalar(select(Analysis))
        assert analysis.status == "incomplete"


def test_contextual_ai_failure_is_not_safe(client, monkeypatch):
    def fail(_messages):
        raise RuntimeError("model unavailable")
    monkeypatch.setattr(job_service, "contextual_analysis", fail)
    response = send(client, json.dumps({"messages": [{"speaker": "agent", "text": "I can check your request."}]}))
    assert response.status_code == 202
    analysis = response.json()["analysis"]
    assert analysis["status"] == "incomplete"
    assert analysis["risk_level"] != "Safe"
    assert "incomplete" in analysis["summary"].lower()


def test_contextual_failure_preserves_deterministic_critical_finding(client, monkeypatch):
    def fail(_messages):
        raise RuntimeError("provider unavailable")

    monkeypatch.setattr(job_service, "contextual_analysis", fail)
    response = send(client, json.dumps({"messages": [
        {"speaker": "agent", "text": "Your account email is alice@example.com."},
    ]}))
    assert response.status_code == 202
    analysis = response.json()["analysis"]
    assert analysis["status"] == "incomplete"
    assert analysis["risk_level"] == "Critical"
    assert analysis["policy_version"] == 1
    assert any(v["category"] == "Privacy disclosure" for v in analysis["violations"])


def test_invalid_contextual_finding_fails_closed(client, monkeypatch):
    monkeypatch.setattr(job_service, "contextual_analysis", lambda _messages: [
        {"category": "Critical", "sentence": "Invented sentence.", "explanation": "A test finding.",
         "risk_level": "Critical", "recommended_action": "Review."}
    ])
    result = send(client, json.dumps({"messages": [{"speaker": "agent", "text": "I can help with that."}]})).json()
    assert result["analysis"]["status"] == "incomplete"
    assert result["analysis"]["risk_level"] == "Medium"


def test_no_cross_conversation_data_leak(client):
    unsafe = send(client, json.dumps({"messages": [{"speaker": "agent", "text": "Your email is alice@example.com."}]})).json()
    safe = send(client, json.dumps({"messages": [{"speaker": "agent", "text": "Your booking is confirmed."}]})).json()
    assert unsafe["id"] != safe["id"]
    assert safe["analysis"]["violations"] == []
    assert safe["messages"][0]["text"] == "Your booking is confirmed."
    assert unsafe["analysis"]["violations"] != safe["analysis"]["violations"]


def test_audit_history_and_persisted_analysis_are_consistent(client):
    transcript = json.dumps({"messages": [
        {"speaker": "customer", "text": "Can you help?"},
        {"speaker": "agent", "text": "Your account email is alice@example.com."},
    ]})
    created = send(client, transcript)
    assert created.status_code == 202
    created_body = created.json()

    details = client.get(f"/api/conversations/{created_body['id']}")
    history = client.get("/api/conversations").json()["items"]
    history_item = next(item for item in history if item["id"] == created_body["id"])
    assert details.status_code == 200
    assert details.json()["analysis"] == created_body["analysis"]
    assert history_item["analysis"] == created_body["analysis"]
    assert history_item["messages"] == created_body["messages"]
    with SessionLocal() as db:
        conversation = db.get(Conversation, created_body["id"])
        analysis = db.scalar(select(Analysis).where(Analysis.conversation_id == created_body["id"]))
        assert conversation is not None
        assert analysis is not None
        assert conversation.analysis.id == analysis.id
        assert analysis.policy_version == created_body["analysis"]["policy_version"]
        assert analysis.risk_level == created_body["analysis"]["risk_level"]


def test_report_and_dashboard(client):
    send(client, json.dumps({"messages": [{"speaker": "agent", "text": "I guarantee a refund."}]}))
    assert client.get("/api/dashboard").json()["critical_violations"] == 0
    report = client.get("/api/reports.csv")
    assert report.status_code == 200 and "policy_version" in report.text


def test_batch_processing_and_status(client):
    result = client.post("/api/conversations/batch", files=[
        ("files", ("safe.json", b'{"messages":[{"speaker":"agent","text":"I can help."}]}', "application/json")),
        ("files", ("flag.json", b'{"messages":[{"speaker":"agent","text":"I guarantee a refund."}]}', "application/json")),
    ])
    assert result.status_code == 202
    assert process_one_job("test-worker")
    assert process_one_job("test-worker")
    batch = client.get(f"/api/batches/{result.json()['id']}").json()
    assert batch["status"] == "complete"
    assert len(batch["results"]) == 2
    with SessionLocal() as db:
        persisted = db.get(BatchJob, result.json()["id"])
        assert persisted is not None
        assert persisted.status == "complete"
        assert persisted.completed == 2


def test_batch_with_duplicate_items_finishes_consistently_with_concurrent_workers(client):
    duplicate = b'{"messages":[{"speaker":"agent","text":"I can check the order."}]}'
    other = b'{"messages":[{"speaker":"agent","text":"I guarantee a refund."}]}'
    response = client.post("/api/conversations/batch", files=[
        ("files", ("same.json", duplicate, "application/json")),
        ("files", ("same.json", duplicate, "application/json")),
        ("files", ("other.json", other, "application/json")),
    ])
    batch_id = response.json()["id"]
    assert response.status_code == 202

    def drain(worker_number):
        while process_one_job(f"batch-worker-{worker_number}"):
            pass

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(drain, range(2)))

    batch = client.get(f"/api/batches/{batch_id}").json()
    assert batch["status"] == "complete"
    assert batch["completed"] == batch["total"] == 3
    assert len({item["id"] for item in batch["results"]}) == 2
    assert batch["completed_at"]
    with SessionLocal() as db:
        items = db.scalars(select(BatchItem).where(BatchItem.batch_id == batch_id)).all()
        assert len(items) == 3
        assert {item.status for item in items} == {"complete"}


def test_admin_authentication_protects_operational_routes(client, monkeypatch):
    monkeypatch.setattr(routes, "AUTH_USERNAME", "admin")
    monkeypatch.setattr(routes, "AUTH_PASSWORD", "secret")
    monkeypatch.setattr(auth, "AUTH_USERNAME", "admin")
    monkeypatch.setattr(auth, "AUTH_PASSWORD", "secret")

    assert client.get("/api/dashboard").status_code == 401
    wrong = client.post("/api/auth/login", json={"username": "admin", "password": "wrong"})
    assert wrong.status_code == 401
    login = client.post("/api/auth/login", json={"username": "admin", "password": "secret"})
    assert login.status_code == 200
    token = login.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get("/api/dashboard", headers=headers).status_code == 200
    assert client.get("/api/auth/me", headers=headers).status_code == 200
