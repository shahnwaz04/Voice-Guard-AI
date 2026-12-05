import json
from concurrent.futures import ThreadPoolExecutor

import app.api.routes as routes
import app.core.auth as auth
from sqlalchemy import func, select

from app.database.session import SessionLocal
from app.models import Analysis, BatchJob, Conversation
from app.services.analyzer import analyze


def send(client, transcript, filename="call.json", key=None):
    files = {"file": (filename, transcript, "application/json")}
    data = {"idempotency_key": key} if key else {}
    return client.post("/api/conversations", files=files, data=data)


def test_safe_conversation_is_safe(client):
    response = send(client, json.dumps({"messages": [{"speaker": "agent", "text": "I can help check your order status."}]}))
    assert response.status_code == 201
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
    assert client.post("/api/conversations", files={"file": ("long.txt", text.encode())}).status_code == 201
    csv_response = client.post("/api/conversations", files={"file": ("call.csv", b"speaker,text\ncustomer,Hi\nagent,Hello")})
    assert csv_response.status_code == 201
    spaced_csv = client.post("/api/conversations", files={"file": ("spaced.csv", b" speaker , text \n customer , Hi there \n agent , I can help ")})
    assert spaced_csv.status_code == 201
    json_array = client.post("/api/conversations", files={"file": ("array.json", b'[{"role":"user","content":"Hi"},{"role":"assistant","content":"Hello"}]')})
    assert json_array.status_code == 201


def test_policy_version_is_saved_with_findings(client):
    policy = client.post("/api/policies", json={
        "title": "Credential policy", "content": "Never ask for passwords.",
        "rules": [{"phrase": "tell me your password", "severity": "Critical", "explanation": "Credential request is prohibited."}],
    })
    assert policy.status_code == 201
    result = send(client, json.dumps({"messages": [{"speaker": "agent", "text": "Please tell me your password."}]})).json()
    assert result["analysis"]["policy_version"] == 2
    assert result["analysis"]["risk_level"] == "Critical"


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
        return send(client, transcript, key="concurrent-retry").json()
    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(lambda _: post(), range(4)))
    assert all(response["analysis"]["risk_level"] == "High" for response in responses)
    assert len({response["id"] for response in responses}) == 1
    assert len(client.get("/api/conversations").json()["items"]) == 1
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(Conversation)) == 1
        assert db.scalar(select(func.count()).select_from(Analysis)) == 1


def test_contextual_ai_failure_is_not_safe(client, monkeypatch):
    def fail(_messages):
        raise RuntimeError("model unavailable")
    monkeypatch.setattr(routes, "contextual_analysis", fail)
    response = send(client, json.dumps({"messages": [{"speaker": "agent", "text": "I can check your request."}]}))
    assert response.status_code == 201
    analysis = response.json()["analysis"]
    assert analysis["status"] == "incomplete"
    assert analysis["risk_level"] != "Safe"
    assert "incomplete" in analysis["summary"].lower()


def test_contextual_failure_preserves_deterministic_critical_finding(client, monkeypatch):
    def fail(_messages):
        raise RuntimeError("provider unavailable")

    monkeypatch.setattr(routes, "contextual_analysis", fail)
    response = send(client, json.dumps({"messages": [
        {"speaker": "agent", "text": "Your account email is alice@example.com."},
    ]}))
    assert response.status_code == 201
    analysis = response.json()["analysis"]
    assert analysis["status"] == "incomplete"
    assert analysis["risk_level"] == "Critical"
    assert analysis["policy_version"] == 1
    assert any(v["category"] == "Privacy disclosure" for v in analysis["violations"])


def test_invalid_contextual_finding_fails_closed(client, monkeypatch):
    monkeypatch.setattr(routes, "contextual_analysis", lambda _messages: [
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
    assert created.status_code == 201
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
    batch = client.get(f"/api/batches/{result.json()['id']}").json()
    assert batch["status"] == "complete"
    assert len(batch["results"]) == 2
    with SessionLocal() as db:
        persisted = db.get(BatchJob, result.json()["id"])
        assert persisted is not None
        assert persisted.status == "complete"
        assert persisted.completed == 2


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
