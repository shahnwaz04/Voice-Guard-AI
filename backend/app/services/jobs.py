import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import JOB_LEASE_SECONDS, JOB_MAX_ATTEMPTS, JOB_RETRY_BASE_SECONDS
from app.database.session import SessionLocal
from app.models import Analysis, AnalysisJob, BatchItem, BatchJob, Conversation
from app.services.analyzer import RISK_ORDER, analyze, contextual_analysis

logger = logging.getLogger("voiceguard.worker")
TERMINAL_STATUSES = {"complete", "incomplete", "failed"}


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def enqueue_conversation(
    db: Session,
    messages: list[dict],
    source_name: str,
    idempotency_key: str,
    policy_version: int,
    policy_rules: list[dict],
) -> tuple[Conversation, AnalysisJob | None, bool]:
    existing = db.scalar(
        select(Conversation).where(Conversation.idempotency_key == idempotency_key)
    )
    if existing:
        return existing, existing.job, True

    try:
        with db.begin_nested():
            conversation = Conversation(
                idempotency_key=idempotency_key,
                source_name=source_name,
                messages=messages,
            )
            db.add(conversation)
            db.flush()
            job = AnalysisJob(
                conversation_id=conversation.id,
                policy_version=policy_version,
                policy_rules=policy_rules,
                max_attempts=JOB_MAX_ATTEMPTS,
            )
            db.add(job)
            db.flush()
    except IntegrityError:
        existing = db.scalar(
            select(Conversation).where(Conversation.idempotency_key == idempotency_key)
        )
        if existing:
            return existing, existing.job, True
        raise
    return conversation, job, False


def sync_batch_progress(db: Session, job: AnalysisJob) -> None:
    items = db.scalars(select(BatchItem).where(BatchItem.job_id == job.id)).all()
    batch_ids = set()
    for item in items:
        item.status = job.status
        item.error = job.last_error
        batch_ids.add(item.batch_id)

    for batch_id in batch_ids:
        refresh_batch_progress(db, batch_id)


def refresh_batch_progress(db: Session, batch_id: str) -> None:
    batch = db.scalar(
        select(BatchJob)
        .where(BatchJob.id == batch_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if not batch:
        return
    batch_items = db.scalars(
        select(BatchItem).where(BatchItem.batch_id == batch_id).order_by(BatchItem.id)
    ).all()
    statuses = [item.status for item in batch_items]
    batch.completed = sum(status in TERMINAL_STATUSES for status in statuses)
    if statuses and all(status in TERMINAL_STATUSES for status in statuses):
        batch.status = "complete" if all(status == "complete" for status in statuses) else "failed"
        batch.completed_at = utc_now()
    elif any(status in {"processing", "retrying"} for status in statuses):
        batch.status = "processing"
        batch.completed_at = None
    else:
        batch.status = "queued"
        batch.completed_at = None
    batch.results = [
        {"id": item.conversation_id, "status": item.status, "error": item.error}
        for item in batch_items
    ]
    batch.error = "One or more batch items failed or were incomplete." if batch.status == "failed" else None


def claim_next_job(worker_id: str) -> str | None:
    now = utc_now()
    eligible = or_(
        and_(AnalysisJob.status.in_(("queued", "retrying")), AnalysisJob.available_at <= now),
        and_(
            AnalysisJob.status == "processing",
            AnalysisJob.lease_expires_at.is_not(None),
            AnalysisJob.lease_expires_at <= now,
        ),
    )
    with SessionLocal() as db:
        candidate = db.scalar(
            select(AnalysisJob)
            .where(eligible)
            .order_by(AnalysisJob.available_at, AnalysisJob.created_at)
            .with_for_update(skip_locked=True)
            .limit(1)
        )
        if not candidate:
            return None

        candidate_id = candidate.id
        candidate_status = candidate.status
        if candidate.attempts >= candidate.max_attempts:
            result = db.execute(
                update(AnalysisJob)
                .where(
                    AnalysisJob.id == candidate_id,
                    AnalysisJob.status == candidate_status,
                    AnalysisJob.attempts >= AnalysisJob.max_attempts,
                )
                .values(
                    status="failed",
                    worker_id=None,
                    lease_expires_at=None,
                    completed_at=now,
                    last_error="retry_exhausted_after_worker_lease_expired",
                )
            )
            if result.rowcount:
                candidate.status = "failed"
                candidate.worker_id = None
                candidate.lease_expires_at = None
                candidate.completed_at = now
                candidate.last_error = "retry_exhausted_after_worker_lease_expired"
                sync_batch_progress(db, candidate)
                db.commit()
            else:
                db.rollback()
            return None

        conditions = [
            AnalysisJob.id == candidate_id,
            AnalysisJob.status == candidate_status,
            AnalysisJob.attempts < AnalysisJob.max_attempts,
        ]
        if candidate_status in {"queued", "retrying"}:
            conditions.append(AnalysisJob.available_at <= now)
        else:
            conditions.extend([
                AnalysisJob.lease_expires_at.is_not(None),
                AnalysisJob.lease_expires_at <= now,
            ])
        result = db.execute(
            update(AnalysisJob)
            .where(*conditions)
            .values(
                status="processing",
                attempts=AnalysisJob.attempts + 1,
                worker_id=worker_id,
                lease_expires_at=now + timedelta(seconds=JOB_LEASE_SECONDS),
                started_at=candidate.started_at or now,
            ),
            execution_options={"synchronize_session": False},
        )
        if result.rowcount != 1:
            db.rollback()
            return None
        candidate.status = "processing"
        candidate.attempts += 1
        candidate.worker_id = worker_id
        candidate.lease_expires_at = now + timedelta(seconds=JOB_LEASE_SECONDS)
        candidate.started_at = candidate.started_at or now
        sync_batch_progress(db, candidate)
        db.commit()
        return candidate_id


def _load_job(job_id: str, worker_id: str) -> dict | None:
    with SessionLocal() as db:
        job = db.get(AnalysisJob, job_id)
        if not job or job.status != "processing" or job.worker_id != worker_id:
            return None
        return {
            "id": job.id,
            "conversation_id": job.conversation_id,
            "messages": job.conversation.messages,
            "policy_version": job.policy_version,
            "policy_rules": job.policy_rules,
            "attempts": job.attempts,
            "max_attempts": job.max_attempts,
        }


def _persist_result(job_id: str, worker_id: str, result: dict, status: str, error: str | None = None) -> None:
    now = utc_now()
    with SessionLocal() as db:
        job = db.scalar(
            select(AnalysisJob)
            .where(
                AnalysisJob.id == job_id,
                AnalysisJob.status == "processing",
                AnalysisJob.worker_id == worker_id,
            )
            .with_for_update()
        )
        if not job:
            return
        existing = db.scalar(select(Analysis).where(Analysis.conversation_id == job.conversation_id))
        if not existing:
            db.add(Analysis(
                conversation_id=job.conversation_id,
                risk_level=result["risk_level"],
                risk_score=result["risk_score"],
                status=status,
                policy_version=job.policy_version,
                violations=result["violations"],
                summary=result["summary"],
            ))
        job.status = status
        job.last_error = error
        job.worker_id = None
        job.lease_expires_at = None
        job.completed_at = now
        sync_batch_progress(db, job)
        db.commit()


def _record_failure(job_id: str, worker_id: str, attempt: dict, error: Exception) -> None:
    error_code = type(error).__name__
    if attempt["attempts"] < attempt["max_attempts"]:
        now = utc_now()
        delay = min(JOB_RETRY_BASE_SECONDS * (2 ** (attempt["attempts"] - 1)), 300)
        with SessionLocal() as db:
            job = db.scalar(
                select(AnalysisJob)
                .where(
                    AnalysisJob.id == job_id,
                    AnalysisJob.status == "processing",
                    AnalysisJob.worker_id == worker_id,
                )
                .with_for_update()
            )
            if not job:
                return
            job.status = "retrying"
            job.last_error = error_code
            job.worker_id = None
            job.lease_expires_at = None
            job.available_at = now + timedelta(seconds=delay)
            sync_batch_progress(db, job)
            db.commit()
        logger.warning("Analysis job %s scheduled for retry after %s", job_id, error_code)
        return

    try:
        result = analyze(
            attempt["messages"],
            attempt["policy_version"],
            attempt["policy_rules"],
        )
        result["status"] = "incomplete"
        result["risk_level"] = max(
            (finding["risk_level"] for finding in result["violations"]),
            key=lambda risk: RISK_ORDER.get(risk, 0),
            default="Medium",
        )
        result["risk_score"] = max(result["risk_score"], 45)
        result["summary"] = (
            f"Analysis failed after {attempt['attempts']} attempts ({error_code}); "
            "deterministic checks completed, but this audit is incomplete."
        )
    except Exception as fallback_error:
        logger.exception("Deterministic fallback failed for analysis job %s", job_id)
        _persist_failure(job_id, worker_id, type(fallback_error).__name__)
        return
    _persist_result(job_id, worker_id, result, "incomplete", error_code)


def _persist_failure(job_id: str, worker_id: str, error_code: str) -> None:
    now = utc_now()
    with SessionLocal() as db:
        job = db.scalar(
            select(AnalysisJob)
            .where(
                AnalysisJob.id == job_id,
                AnalysisJob.status == "processing",
                AnalysisJob.worker_id == worker_id,
            )
            .with_for_update()
        )
        if not job:
            return
        job.status = "failed"
        job.last_error = error_code
        job.worker_id = None
        job.lease_expires_at = None
        job.completed_at = now
        sync_batch_progress(db, job)
        db.commit()


def process_claimed_job(job_id: str, worker_id: str) -> None:
    attempt = _load_job(job_id, worker_id)
    if not attempt:
        return
    try:
        contextual = contextual_analysis(attempt["messages"])
        result = analyze(
            attempt["messages"],
            attempt["policy_version"],
            attempt["policy_rules"],
            contextual,
        )
    except Exception as exc:
        logger.exception("Analysis job %s failed on attempt %s", job_id, attempt["attempts"])
        _record_failure(job_id, worker_id, attempt, exc)
        return
    _persist_result(job_id, worker_id, result, "complete")


def process_one_job(worker_id: str) -> bool:
    job_id = claim_next_job(worker_id)
    if not job_id:
        return False
    process_claimed_job(job_id, worker_id)
    return True
