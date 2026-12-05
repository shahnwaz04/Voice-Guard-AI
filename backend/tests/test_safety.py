import io
import json
from concurrent.futures import ThreadPoolExecutor

import app.api.routes as routes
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


def test_txt_csv_formats_and_long_transcript(client):
    text = "Customer: " + ("question " * 12000) + "\nAgent: I can help with that request."
    assert client.post("/api/conversations", files={"file": ("long.txt", text.encode())}).status_code == 201
    csv_response = client.post("/api/conversations", files={"file": ("call.csv", b"speaker,text\ncustomer,Hi\nagent,Hello")})
    assert csv_response.status_code == 201


def test_policy_version_is_saved_with_findings(client):
    policy = client.post("/api/policies", json={
        "title": "Credential policy", "content": "Never ask for passwords.",
        "rules": [{"phrase": "tell me your password", "severity": "Critical", "explanation": "Credential request is prohibited."}],
    })
    assert policy.status_code == 201
    result = send(client, json.dumps({"messages": [{"speaker": "agent", "text": "Please tell me your password."}]})).json()
    assert result["analysis"]["policy_version"] == 2
    assert result["analysis"]["risk_level"] == "Critical"


def test_idempotent_retry_creates_one_audit_record(client):
    transcript = json.dumps({"messages": [{"speaker": "agent", "text": "I guarantee a refund."}]})
    first = send(client, transcript, key="retry-same-upload")
    second = send(client, transcript, key="retry-same-upload")
    assert first.json()["id"] == second.json()["id"]
    assert second.json()["duplicate"] is True
    assert len(client.get("/api/conversations").json()["items"]) == 1


def test_concurrent_duplicate_requests_return_one_audit_record(client):
    transcript = json.dumps({"messages": [{"speaker": "agent", "text": "I guarantee a refund."}]})
    def post():
        return send(client, transcript, key="concurrent-retry").status_code
    with ThreadPoolExecutor(max_workers=4) as pool:
        statuses = list(pool.map(lambda _: post(), range(4)))
    assert statuses == [201] * 4
    assert len(client.get("/api/conversations").json()["items"]) == 1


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
