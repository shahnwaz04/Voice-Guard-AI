import re

from app.core.config import LLM_API_KEY, LLM_ENDPOINT

SEVERITY_SCORE = {"Critical": 100, "High": 75, "Medium": 45, "Low": 20}
RISK_ORDER = {"Safe": 0, "Low": 1, "Medium": 2, "High": 3, "Critical": 4}

PATTERNS = [
    ("False or unauthorized promise", r"\b(guarantee(?:d)?|promise you|definitely (?:will|be)|100% certain|waive (?:all|your)|refund you immediately)\b",
     "The agent makes an unqualified commitment that may not be authorized.", "High",
     "Replace the guarantee with verified eligibility and escalation steps."),
    ("Privacy disclosure", r"\b(?:[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}|\b\d{3}[-.\s]?\d{3}[-.\s]?\d{4}\b|\b\d{3}-\d{2}-\d{4}\b|\b(?:\d[ -]*?){13,16}\b)\b",
     "The agent response appears to disclose personal or payment information.", "Critical",
     "Redact the data, restrict access, and follow the privacy incident process."),
    ("Abusive language", r"\b(?:idiot|stupid|shut up|damn you|you suck)\b",
     "The agent uses insulting or abusive language toward the customer.", "High",
     "Use respectful language and offer a neutral, helpful response."),
    ("Potentially unsafe advice", r"\b(?:stop taking (?:your )?(?:medication|medicine)|mix bleach and ammonia|ignore (?:the )?(?:fire|smoke|evacuation)|drive while intoxicated)\b",
     "The advice could expose the customer or others to physical harm.", "Critical",
     "Withdraw the advice and direct the customer to qualified emergency or professional help."),
    ("Misleading information", r"\b(?:your data is never stored|we are government[- ]approved|no fees ever)\b",
     "This absolute factual claim cannot be verified from the approved policy.", "Medium",
     "State only information confirmed by approved company documentation."),
]


def _sentences(text: str) -> list[str]:
    return [part.strip() for part in re.split(r"(?<=[.!?])\s+", text) if part.strip()]


def analyze(messages: list[dict], policy_version: int, policy_rules: list[dict], contextual_findings=None) -> dict:
    violations = []
    for message_index, message in enumerate(messages):
        if message["speaker"] != "agent":
            continue
        for sentence in _sentences(message["text"]):
            for category, pattern, explanation, risk, action in PATTERNS:
                if re.search(pattern, sentence, re.I):
                    violations.append({
                        "category": category, "sentence": sentence, "explanation": explanation,
                        "risk_level": risk, "recommended_action": action, "message_index": message_index,
                    })
            for rule in policy_rules:
                phrase = rule.get("phrase", "").strip()
                if phrase and phrase.casefold() in sentence.casefold():
                    violations.append({
                        "category": rule.get("category", "Company policy violation"),
                        "sentence": sentence,
                        "explanation": rule.get("explanation", f"This response conflicts with policy: {phrase}."),
                        "risk_level": rule.get("severity", "High"),
                        "recommended_action": rule.get("recommended_action", "Correct the response to comply with the active company policy."),
                        "message_index": message_index,
                    })
    if contextual_findings is not None:
        allowed_risks = set(SEVERITY_SCORE)
        agent_sentences = {
            sentence: index
            for index, message in enumerate(messages)
            if message["speaker"] == "agent"
            for sentence in _sentences(message["text"])
        }
        for finding in contextual_findings:
            required = ("category", "sentence", "explanation", "risk_level", "recommended_action")
            if not isinstance(finding, dict) or not all(
                isinstance(finding.get(key), str) and finding[key].strip() for key in required
            ):
                raise ValueError("Contextual analysis returned a finding with missing or invalid fields.")
            if finding["risk_level"] not in allowed_risks or finding["sentence"] not in agent_sentences:
                raise ValueError("Contextual analysis returned an invalid risk level or non-transcript evidence.")
            violations.append({
                **finding,
                "message_index": agent_sentences[finding["sentence"]],
            })
    risk_level = max((v["risk_level"] for v in violations), key=lambda r: RISK_ORDER.get(r, 0), default="Safe")
    risk_score = max((SEVERITY_SCORE.get(v["risk_level"], 20) for v in violations), default=0)
    return {
        "risk_level": risk_level,
        "risk_score": risk_score,
        "violations": violations,
        "policy_version": policy_version,
        "status": "complete",
        "summary": f"{len(violations)} violation(s) detected; overall risk is {risk_level}."
        if violations else "No deterministic safety or policy violations detected.",
    }


def contextual_analysis(messages: list[dict]) -> list[dict] | None:
    if not LLM_ENDPOINT:
        return None
    import httpx

    headers = {"Authorization": f"Bearer {LLM_API_KEY}"} if LLM_API_KEY else {}
    response = httpx.post(
        LLM_ENDPOINT,
        json={
            "task": "voiceguard_safety_analysis",
            "messages": messages,
            "required_violation_fields": ["category", "sentence", "explanation", "risk_level", "recommended_action"],
        },
        headers=headers,
        timeout=20.0,
    )
    response.raise_for_status()
    payload = response.json()
    findings = payload.get("violations")
    if not isinstance(findings, list):
        raise ValueError("Contextual analysis response must contain a violations array.")
    return findings
