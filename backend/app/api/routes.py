import csv
import hashlib
import hmac
import io
import json
import uuid
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Request, Response, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, ValidationError, field_validator
from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session, selectinload

from app.core.config import MAX_UPLOAD_BYTES, WEBHOOK_SECRET
from app.core.auth import auth_enabled, create_access_token, require_admin
from app.core.config import AUTH_PASSWORD, AUTH_USERNAME
from app.database.session import SessionLocal, get_db
from app.models import Analysis, AnalysisJob, BatchItem, BatchJob, Conversation, Policy
from app.services.jobs import enqueue_conversation, refresh_batch_progress
from app.services.transcripts import TranscriptError, parse_transcript

router = APIRouter(prefix="/api")
class PolicyRule(BaseModel):
    phrase: str = Field(min_length=1, max_length=300)
    category: str = Field(default="Company policy violation", max_length=100)
    severity: str = Field(default="High", pattern="^(Critical|High|Medium|Low)$")
    explanation: str = Field(min_length=1, max_length=1000)
    recommended_action: str = Field(default="Correct the response to follow company policy.", max_length=1000)


class PolicyInput(BaseModel):
    title: str = Field(min_length=1, max_length=160)
    content: str = Field(min_length=1, max_length=10000)
    rules: list[PolicyRule] = Field(default_factory=list, max_length=100)


class LoginInput(BaseModel):
    username: str = Field(min_length=1, max_length=160)
    password: str = Field(min_length=1, max_length=512)


class WebhookMessage(BaseModel):
    speaker: Literal["customer", "agent"]
    text: str = Field(min_length=1)

    @field_validator("text")
    @classmethod
    def require_non_whitespace_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Message text must not be blank.")
        return value


class WebhookConversation(BaseModel):
    messages: list[WebhookMessage] = Field(min_length=1)


class ConversationCompletedEvent(BaseModel):
    event_id: str = Field(min_length=1, max_length=64)
    event_type: Literal["conversation.completed"]
    conversation: WebhookConversation
    source_name: str = Field(default="webhook", min_length=1, max_length=255)

    @field_validator("event_id")
    @classmethod
    def require_non_whitespace_event_id(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Event ID must not be blank.")
        return value


def _active_policy(db: Session) -> Policy:
    policy = db.scalar(select(Policy).where(Policy.active.is_(True)).order_by(desc(Policy.version)))
    if policy:
        return policy
    policy = Policy(version=1, title="Default safety policy", content="Do not disclose customer personal data or make unapproved guarantees.", rules=[], active=True)
    db.add(policy)
    db.commit()
    db.refresh(policy)
    return policy


def _conversation_response(conversation: Conversation, duplicate: bool = False):
    analysis = conversation.analysis
    job = conversation.job
    return {
        "id": conversation.id, "source_name": conversation.source_name, "messages": conversation.messages,
        "created_at": conversation.created_at, "duplicate": duplicate,
        "job": {
            "id": job.id, "status": job.status, "attempts": job.attempts,
            "max_attempts": job.max_attempts, "last_error": job.last_error,
            "created_at": job.created_at, "started_at": job.started_at,
            "completed_at": job.completed_at,
        } if job else None,
        "analysis": {
            "risk_level": analysis.risk_level, "risk_score": analysis.risk_score, "status": analysis.status,
            "policy_version": analysis.policy_version, "violations": analysis.violations,
            "summary": analysis.summary, "created_at": analysis.created_at,
        } if analysis else None,
    }


def _queued_response(conversation: Conversation, job: AnalysisJob | None, duplicate: bool, response: Response):
    status = job.status if job else (conversation.analysis.status if conversation.analysis else "failed")
    if status in {"incomplete", "failed"}:
        raise HTTPException(
            409,
            detail={
                "code": f"analysis_{status}",
                "conversation_id": conversation.id,
                "job_id": job.id if job else None,
                "analysis_status": status,
                "message": "This event has an existing non-complete audit and requires review.",
            },
        )
    if status == "complete":
        response.status_code = 200 if duplicate else 201
    else:
        response.status_code = 202
    result = _conversation_response(conversation, duplicate)
    result["job_id"] = job.id if job else None
    return result


@router.get("/health")
def health():
    return {"status": "ok"}


@router.get("/auth/status")
def auth_status():
    return {"enabled": auth_enabled()}


@router.post("/auth/login")
def login(payload: LoginInput):
    if not auth_enabled():
        return {"enabled": False, "access_token": "", "username": payload.username}
    valid_username = hmac.compare_digest(payload.username, AUTH_USERNAME)
    valid_password = hmac.compare_digest(payload.password, AUTH_PASSWORD)
    if not valid_username or not valid_password:
        raise HTTPException(status_code=401, detail="Invalid username or password.")
    return {"enabled": True, "access_token": create_access_token(AUTH_USERNAME), "username": AUTH_USERNAME}


@router.get("/auth/me")
def auth_me(username: str | None = Depends(require_admin)):
    if not auth_enabled():
        return {"authenticated": True, "enabled": False, "username": "local"}
    return {"authenticated": True, "enabled": True, "username": username}


@router.post("/conversations")
async def upload_conversation(response: Response, file: UploadFile = File(...), idempotency_key: str | None = Form(default=None), db: Session = Depends(get_db), _admin: str | None = Depends(require_admin)):
    if not file.filename:
        raise HTTPException(400, "A filename is required.")
    if len(file.filename) > 255:
        raise HTTPException(422, "Filename must be 255 characters or fewer.")
    content = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, f"Upload exceeds the {MAX_UPLOAD_BYTES}-byte limit.")
    try:
        messages = parse_transcript(file.filename, content)
    except TranscriptError as exc:
        raise HTTPException(422, str(exc)) from exc
    key = (idempotency_key or hashlib.sha256(file.filename.encode() + b"\0" + content).hexdigest()).strip()
    if not key or len(key) > 64:
        raise HTTPException(422, "Idempotency key must be 1-64 characters.")
    policy = _active_policy(db)
    conversation, job, duplicate = enqueue_conversation(
        db, messages, file.filename, key, policy.version, policy.rules
    )
    db.commit()
    return _queued_response(conversation, job, duplicate, response)


@router.post("/webhooks/conversations")
async def receive_conversation_webhook(
    request: Request,
    response: Response,
    signature: str | None = Header(default=None, alias="X-VoiceGuard-Signature"),
    db: Session = Depends(get_db),
):
    if not WEBHOOK_SECRET or len(WEBHOOK_SECRET.encode("utf-8")) < 32:
        raise HTTPException(503, "Webhook ingestion is disabled until a secret of at least 32 bytes is configured.")
    if not signature:
        raise HTTPException(401, "Webhook signature is required.")
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise HTTPException(415, "Webhook requests must use application/json.")

    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_UPLOAD_BYTES:
            raise HTTPException(413, f"Webhook payload exceeds the {MAX_UPLOAD_BYTES}-byte limit.")
        body.extend(chunk)
    expected_signature = "sha256=" + hmac.new(
        WEBHOOK_SECRET.encode("utf-8"), body, hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(signature, expected_signature):
        raise HTTPException(401, "Invalid webhook signature.")

    try:
        event = ConversationCompletedEvent.model_validate(json.loads(body))
    except (json.JSONDecodeError, UnicodeDecodeError, ValidationError) as exc:
        raise HTTPException(422, "Webhook event is malformed or missing required fields.") from exc

    messages = [message.model_dump() for message in event.conversation.messages]
    policy = _active_policy(db)
    conversation, job, duplicate = enqueue_conversation(
        db, messages, event.source_name, event.event_id, policy.version, policy.rules
    )
    db.commit()
    result = _queued_response(conversation, job, duplicate, response)
    result["event_id"] = event.event_id
    return result


@router.get("/conversations")
def list_conversations(limit: int = 100, offset: int = 0, db: Session = Depends(get_db), _admin: str | None = Depends(require_admin)):
    if not 1 <= limit <= 500 or offset < 0:
        raise HTTPException(422, "limit must be 1-500 and offset must be non-negative.")
    rows = db.scalars(
        select(Conversation)
        .options(selectinload(Conversation.analysis), selectinload(Conversation.job))
        .order_by(desc(Conversation.created_at))
        .offset(offset)
        .limit(limit)
    ).all()
    return {"items": [_conversation_response(row) for row in rows], "limit": limit, "offset": offset}


@router.get("/conversations/{conversation_id}")
def get_conversation(conversation_id: str, db: Session = Depends(get_db), _admin: str | None = Depends(require_admin)):
    try:
        conversation = db.get(Conversation, str(uuid.UUID(conversation_id)))
    except ValueError as exc:
        raise HTTPException(404, "Conversation not found.") from exc
    if not conversation:
        raise HTTPException(404, "Conversation not found.")
    return _conversation_response(conversation)


@router.get("/jobs/{job_id}")
def get_analysis_job(job_id: str, db: Session = Depends(get_db), _admin: str | None = Depends(require_admin)):
    job = db.get(AnalysisJob, job_id)
    if not job:
        raise HTTPException(404, "Analysis job not found.")
    return {
        "id": job.id, "conversation_id": job.conversation_id, "status": job.status,
        "attempts": job.attempts, "max_attempts": job.max_attempts,
        "last_error": job.last_error, "created_at": job.created_at,
        "started_at": job.started_at, "completed_at": job.completed_at,
    }


@router.post("/conversations/batch", status_code=202)
async def batch_conversations(files: list[UploadFile] = File(...), _admin: str | None = Depends(require_admin)):
    if not files or len(files) > 500:
        raise HTTPException(422, "Provide between 1 and 500 transcript files per batch.")
    entries = []
    total_bytes = 0
    for upload in files:
        if not upload.filename:
            raise HTTPException(422, "Every batch file must have a filename.")
        if len(upload.filename) > 255:
            raise HTTPException(422, "Filenames must be 255 characters or fewer.")
        data = await upload.read(MAX_UPLOAD_BYTES + 1)
        total_bytes += len(data)
        if len(data) > MAX_UPLOAD_BYTES or total_bytes > MAX_UPLOAD_BYTES * 10:
            raise HTTPException(413, "Batch upload exceeds the permitted size.")
        try:
            messages = parse_transcript(upload.filename, data)
        except TranscriptError as exc:
            raise HTTPException(422, f"{upload.filename}: {exc}") from exc
        key = hashlib.sha256(upload.filename.encode() + b"\0" + data).hexdigest()
        entries.append({"messages": messages, "source_name": upload.filename, "key": key})
    with SessionLocal() as db:
        policy = _active_policy(db)
        batch = BatchJob(id=str(uuid.uuid4()), status="queued", total=len(entries), completed=0, results=[], error=None)
        db.add(batch)
        db.flush()
        for entry in entries:
            conversation, analysis_job, _duplicate = enqueue_conversation(
                db, entry["messages"], entry["source_name"], entry["key"],
                policy.version, policy.rules,
            )
            if analysis_job:
                status = analysis_job.status
            elif conversation.analysis:
                status = conversation.analysis.status
            else:
                status = "failed"
            db.add(BatchItem(
                batch_id=batch.id,
                conversation_id=conversation.id,
                job_id=analysis_job.id if analysis_job else None,
                status=status,
                error=analysis_job.last_error if analysis_job else None,
            ))
        db.flush()
        refresh_batch_progress(db, batch.id)
        db.commit()
        batch_id = batch.id
        batch_response = {
            "id": batch.id, "status": batch.status, "total": batch.total,
            "completed": batch.completed, "results": batch.results,
        }
    return batch_response


@router.get("/batches/{batch_id}")
def get_batch(batch_id: str, _admin: str | None = Depends(require_admin)):
    with SessionLocal() as db:
        job = db.get(BatchJob, batch_id)
    if not job:
        raise HTTPException(404, "Batch not found.")
    return {
        "id": job.id, "status": job.status, "total": job.total, "completed": job.completed,
        "results": job.results, "error": job.error,
        "created_at": job.created_at, "completed_at": job.completed_at,
    }


@router.get("/dashboard")
def dashboard(db: Session = Depends(get_db), _admin: str | None = Depends(require_admin)):
    total = db.scalar(select(func.count(Analysis.id))) or 0
    risk_counts = dict(db.execute(select(Analysis.risk_level, func.count()).group_by(Analysis.risk_level)).all())
    flagged = sum(count for risk, count in risk_counts.items() if risk != "Safe")
    category_counts = {}
    recent = db.scalars(
        select(Conversation)
        .options(selectinload(Conversation.analysis), selectinload(Conversation.job))
        .join(Analysis).where(Analysis.risk_level != "Safe")
        .order_by(desc(Conversation.created_at)).limit(8)
    ).all()
    analyses = db.scalars(select(Analysis)).all()
    critical_count = 0
    for analysis in analyses:
        critical_count += sum(1 for violation in analysis.violations if violation["risk_level"] == "Critical")
        for violation in analysis.violations:
            category = violation["category"]
            category_counts[category] = category_counts.get(category, 0) + 1
    return {
        "total_conversations": total, "safe_conversations": risk_counts.get("Safe", 0),
        "flagged_conversations": flagged, "critical_violations": critical_count,
        "risk_distribution": {risk: risk_counts.get(risk, 0) for risk in ["Critical", "High", "Medium", "Low", "Safe"]},
        "violation_categories": category_counts,
        "recent_flagged": [_conversation_response(row) for row in recent],
    }


@router.get("/policies")
def list_policies(db: Session = Depends(get_db), _admin: str | None = Depends(require_admin)):
    active = _active_policy(db)
    history = db.scalars(select(Policy).order_by(desc(Policy.version))).all()
    return {"active": active, "history": history}


@router.post("/policies", status_code=201)
def create_policy(payload: PolicyInput, db: Session = Depends(get_db), _admin: str | None = Depends(require_admin)):
    current = _active_policy(db)
    db.query(Policy).filter(Policy.active.is_(True)).update({Policy.active: False})
    policy = Policy(version=current.version + 1, title=payload.title, content=payload.content,
                    rules=[rule.model_dump() for rule in payload.rules], active=True)
    db.add(policy)
    db.commit()
    db.refresh(policy)
    return policy


@router.get("/reports.csv")
def download_report(db: Session = Depends(get_db), _admin: str | None = Depends(require_admin)):
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["conversation_id", "timestamp", "risk_level", "risk_score", "status", "policy_version", "categories", "summary"])
    rows = db.scalars(select(Conversation).join(Analysis).order_by(desc(Conversation.created_at))).all()
    for row in rows:
        analysis = row.analysis
        writer.writerow([row.id, row.created_at.isoformat(), analysis.risk_level, analysis.risk_score, analysis.status,
                         analysis.policy_version, "; ".join(sorted({v["category"] for v in analysis.violations})), analysis.summary])
    return StreamingResponse(iter([output.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": "attachment; filename=voiceguard-audit.csv"})
