import csv
import hashlib
import hmac
import io
import logging
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import desc, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import MAX_UPLOAD_BYTES
from app.core.auth import auth_enabled, create_access_token, require_admin
from app.core.config import AUTH_PASSWORD, AUTH_USERNAME
from app.database.session import SessionLocal, get_db
from app.models import Analysis, BatchJob, Conversation, Policy
from app.services.analyzer import RISK_ORDER, analyze, contextual_analysis
from app.services.transcripts import TranscriptError, parse_transcript

logger = logging.getLogger("voiceguard")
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


def _active_policy(db: Session) -> Policy:
    policy = db.scalar(select(Policy).where(Policy.active.is_(True)).order_by(desc(Policy.version)))
    if policy:
        return policy
    policy = Policy(version=1, title="Default safety policy", content="Do not disclose customer personal data or make unapproved guarantees.", rules=[], active=True)
    db.add(policy)
    db.commit()
    db.refresh(policy)
    return policy


def _analyze_and_store(db: Session, messages: list[dict], source_name: str, key: str) -> tuple[Conversation, bool]:
    existing = db.scalar(select(Conversation).where(Conversation.idempotency_key == key))
    if existing:
        return existing, True
    policy = _active_policy(db)
    conversation = Conversation(idempotency_key=key, source_name=source_name, messages=messages)
    db.add(conversation)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        existing = db.scalar(select(Conversation).where(Conversation.idempotency_key == key))
        if existing:
            return existing, True
        raise
    try:
        contextual = contextual_analysis(messages)
        result = analyze(messages, policy.version, policy.rules, contextual)
        status = "complete"
    except Exception as exc:
        logger.exception("Contextual analysis failed for conversation %s", conversation.id)
        result = analyze(messages, policy.version, policy.rules)
        result["status"] = "incomplete"
        result["risk_level"] = max((v["risk_level"] for v in result["violations"]), key=lambda r: RISK_ORDER.get(r, 0), default="Medium")
        result["risk_score"] = max(result["risk_score"], 45)
        result["summary"] = f"Contextual analysis failed ({type(exc).__name__}); deterministic checks completed, but this result is incomplete."
        status = "incomplete"
    db.add(Analysis(
        conversation_id=conversation.id, risk_level=result["risk_level"], risk_score=result["risk_score"],
        status=status, policy_version=policy.version, violations=result["violations"], summary=result["summary"],
    ))
    db.commit()
    db.refresh(conversation)
    return conversation, False


def _conversation_response(conversation: Conversation, duplicate: bool = False):
    analysis = conversation.analysis
    return {
        "id": conversation.id, "source_name": conversation.source_name, "messages": conversation.messages,
        "created_at": conversation.created_at, "duplicate": duplicate,
        "analysis": {
            "risk_level": analysis.risk_level, "risk_score": analysis.risk_score, "status": analysis.status,
            "policy_version": analysis.policy_version, "violations": analysis.violations,
            "summary": analysis.summary, "created_at": analysis.created_at,
        } if analysis else None,
    }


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


@router.post("/conversations", status_code=201)
async def upload_conversation(file: UploadFile = File(...), idempotency_key: str | None = Form(default=None), db: Session = Depends(get_db), _admin: str | None = Depends(require_admin)):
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
    conversation, duplicate = _analyze_and_store(db, messages, file.filename, key)
    return _conversation_response(conversation, duplicate)


@router.get("/conversations")
def list_conversations(limit: int = 100, offset: int = 0, db: Session = Depends(get_db), _admin: str | None = Depends(require_admin)):
    if not 1 <= limit <= 500 or offset < 0:
        raise HTTPException(422, "limit must be 1-500 and offset must be non-negative.")
    rows = db.scalars(select(Conversation).order_by(desc(Conversation.created_at)).offset(offset).limit(limit)).all()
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


def _process_batch(batch_id: str, entries: list[dict]):
    outcomes = []
    with SessionLocal() as db:
        job = db.get(BatchJob, batch_id)
        if job:
            job.status = "processing"
            db.commit()
        for index, entry in enumerate(entries):
            try:
                conversation, duplicate = _analyze_and_store(db, entry["messages"], entry["source_name"], entry["key"])
                outcomes.append({"id": conversation.id, "status": conversation.analysis.status, "duplicate": duplicate})
            except Exception:
                logger.exception("Batch item %s failed", index)
                db.rollback()
                outcomes.append({"index": index, "status": "error", "error": "Analysis could not be stored."})
        job = db.get(BatchJob, batch_id)
        if job:
            job.status = "complete"
            job.completed = len(outcomes)
            job.results = outcomes
            job.completed_at = datetime.now(timezone.utc)
            db.commit()


@router.post("/conversations/batch", status_code=202)
async def batch_conversations(background_tasks: BackgroundTasks, files: list[UploadFile] = File(...), _admin: str | None = Depends(require_admin)):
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
    batch_id = str(uuid.uuid4())
    with SessionLocal() as db:
        job = BatchJob(id=batch_id, status="queued", total=len(entries), completed=0, results=[], error=None)
        db.add(job)
        db.commit()
    background_tasks.add_task(_process_batch, batch_id, entries)
    return {"id": batch_id, "status": "queued", "total": len(entries), "completed": 0, "results": []}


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
    total = db.scalar(select(func.count(Conversation.id))) or 0
    risk_counts = dict(db.execute(select(Analysis.risk_level, func.count()).group_by(Analysis.risk_level)).all())
    flagged = total - risk_counts.get("Safe", 0)
    category_counts = {}
    recent = db.scalars(
        select(Conversation).join(Analysis).where(Analysis.risk_level != "Safe")
        .order_by(desc(Conversation.created_at)).limit(8)
    ).all()
    for analysis in db.scalars(select(Analysis)).all():
        for violation in analysis.violations:
            category = violation["category"]
            category_counts[category] = category_counts.get(category, 0) + 1
    return {
        "total_conversations": total, "safe_conversations": risk_counts.get("Safe", 0),
        "flagged_conversations": flagged, "critical_violations": sum(
            1 for row in db.scalars(select(Analysis)).all()
            for violation in row.violations if violation["risk_level"] == "Critical"
        ),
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
