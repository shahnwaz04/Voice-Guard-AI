"""
Measured full-stack and database benchmarks.

API mode requires a running VoiceGuard API.
Database mode requires DATABASE_URL for the target PostgreSQL database.
Both modes generate synthetic data and clean up benchmark rows afterward.
"""
import argparse
import json
import os
import platform
import statistics
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import httpx
from sqlalchemy import delete, select

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.core.config import DATABASE_URL
from app.database.session import SessionLocal
from app.models import Analysis, AnalysisJob, Conversation


def percentile(values: list[float], percentile_value: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, int(len(ordered) * percentile_value))
    return ordered[index]


def api_benchmark(base_url: str, count: int, concurrency: int):
    prefix = f"benchmark-{uuid.uuid4()}"
    enqueue_delays = []
    completion_delays = []
    status_counts = {}
    completion_status_counts = {}
    errors = 0
    lock = threading.Lock()
    start = time.perf_counter()

    def submit(index: int):
        nonlocal errors
        item_start = time.perf_counter()
        text = [
            "I can check your appointment status.",
            "I guarantee your refund will be issued immediately.",
            "Your account email is benchmark@example.com.",
            "You are an idiot.",
            "Your data is never stored.",
            "Stop taking your medication.",
        ][index % 6]
        payload = json.dumps({"messages": [{"speaker": "customer", "text": "Please advise."}, {"speaker": "agent", "text": text}]})
        try:
            enqueue_start = time.perf_counter()
            response = client.post(
                f"{base_url}/conversations",
                data={"idempotency_key": f"{prefix}-{index}"},
                files={"file": (f"benchmark-{index}.json", payload.encode(), "application/json")},
            )
            enqueue_delays.append(time.perf_counter() - enqueue_start)
            with lock:
                status_counts[str(response.status_code)] = status_counts.get(str(response.status_code), 0) + 1
            if response.status_code != 202:
                with lock:
                    errors += 1
                return
            job_id = response.json().get("job_id")
            if not job_id:
                with lock:
                    errors += 1
                return
            deadline = time.monotonic() + 300
            while time.monotonic() < deadline:
                job_response = client.get(f"{base_url}/jobs/{job_id}")
                if job_response.status_code != 200:
                    with lock:
                        errors += 1
                    return
                status = job_response.json()["status"]
                if status in {"complete", "incomplete", "failed"}:
                    with lock:
                        completion_status_counts[status] = completion_status_counts.get(status, 0) + 1
                        if status != "complete":
                            errors += 1
                    completion_delays.append(time.perf_counter() - item_start)
                    return
                time.sleep(0.1)
            with lock:
                errors += 1
        except Exception:
            with lock:
                errors += 1

    from concurrent.futures import ThreadPoolExecutor

    with httpx.Client(timeout=30.0) as client:
        health = client.get(f"{base_url}/health")
        if health.status_code != 200:
            raise RuntimeError(f"API health check failed: HTTP {health.status_code}")
        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            list(pool.map(submit, range(count)))
    elapsed = time.perf_counter() - start

    return {
        "mode": "full-stack-api",
        "scope": "multipart HTTP enqueue + transcript parsing + durable PostgreSQL job queue + worker analysis + analysis persistence",
        "conversations": count,
        "concurrency": concurrency,
        "elapsed_seconds": round(elapsed, 3),
        "completed_throughput_per_second": round(len(completion_delays) / elapsed, 2) if elapsed else 0,
        "enqueue_average_latency_ms": round(statistics.mean(enqueue_delays) * 1000, 4) if enqueue_delays else 0,
        "enqueue_p95_latency_ms": round(percentile(enqueue_delays, 0.95) * 1000, 4),
        "end_to_end_average_latency_ms": round(statistics.mean(completion_delays) * 1000, 4) if completion_delays else 0,
        "end_to_end_p95_latency_ms": round(percentile(completion_delays, 0.95) * 1000, 4),
        "errors": errors,
        "error_rate_percent": round(errors / count * 100, 4) if count else 0,
        "http_status_counts": status_counts,
        "analysis_status_counts": completion_status_counts,
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "cpu": platform.processor() or "Not reported by OS",
        "benchmark_key_prefix": prefix,
    }


def db_benchmark(count: int):
    prefix = f"db-benchmark-{uuid.uuid4()}"
    delays = []
    errors = 0
    start = time.perf_counter()
    try:
        for index in range(count):
            item_start = time.perf_counter()
            try:
                with SessionLocal.begin() as db:
                    conversation = Conversation(
                        idempotency_key=f"{prefix}-{index}",
                        source_name="database-benchmark.json",
                        messages=[{"speaker": "agent", "text": "I can check the account status."}],
                    )
                    db.add(conversation)
                    db.flush()
                    job = AnalysisJob(
                        conversation_id=conversation.id,
                        policy_version=1,
                        policy_rules=[],
                    )
                    db.add(job)
                with SessionLocal.begin() as db:
                    job = db.scalar(
                        select(AnalysisJob).where(AnalysisJob.conversation_id == conversation.id)
                    )
                    db.add(Analysis(
                        conversation_id=conversation.id,
                        risk_level="Safe",
                        risk_score=0,
                        status="complete",
                        policy_version=1,
                        violations=[],
                        summary="No deterministic safety or policy violations detected.",
                    ))
                    job.status = "complete"
                    job.completed_at = datetime.now(timezone.utc)
            except Exception:
                errors += 1
            finally:
                delays.append(time.perf_counter() - item_start)
    except Exception:
        raise

    elapsed = time.perf_counter() - start

    return {
        "mode": "database-write",
        "scope": "PostgreSQL transactions for conversation+job enqueue and analysis+job completion; no HTTP or analyzer",
        "conversations": count,
        "elapsed_seconds": round(elapsed, 3),
        "throughput_per_second": round(count / elapsed, 2) if elapsed else 0,
        "average_latency_ms": round(statistics.mean(delays) * 1000, 4) if delays else 0,
        "p95_latency_ms": round(percentile(delays, 0.95) * 1000, 4),
        "errors": errors,
        "error_rate_percent": round(errors / count * 100, 4) if count else 0,
        "database_url": "configured SQLAlchemy database (credentials redacted)",
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "cpu": platform.processor() or "Not reported by OS",
        "benchmark_key_prefix": prefix,
    }


def cleanup(prefix: str):
    with SessionLocal.begin() as db:
        conversations = db.scalars(
            select(Conversation).where(Conversation.idempotency_key.like(prefix + "%"))
        ).all()
        conversation_ids = [conversation.id for conversation in conversations]
        if conversation_ids:
            db.execute(delete(Analysis).where(Analysis.conversation_id.in_(conversation_ids)))
            db.execute(delete(AnalysisJob).where(AnalysisJob.conversation_id.in_(conversation_ids)))
            db.execute(delete(Conversation).where(Conversation.id.in_(conversation_ids)))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["api", "db"], required=True)
    parser.add_argument("--count", type=int, default=1000)
    parser.add_argument("--concurrency", type=int, default=10)
    parser.add_argument("--base-url", default="http://localhost:8000/api")
    parser.add_argument("--no-cleanup", action="store_true")
    args = parser.parse_args()
    if args.count < 1 or args.concurrency < 1:
        parser.error("--count and --concurrency must be positive integers")
    database_name = urlparse(DATABASE_URL).path.rstrip("/").rsplit("/", 1)[-1].lower()
    if "benchmark" not in database_name:
        parser.error("Refusing to write: DATABASE_URL must target a database whose name contains 'benchmark'.")
    if os.getenv("VOICEGUARD_BENCHMARK_ALLOW_WRITES") != "1":
        parser.error("Set VOICEGUARD_BENCHMARK_ALLOW_WRITES=1 only for an isolated benchmark database.")

    if args.mode == "api":
        report = api_benchmark(args.base_url, args.count, args.concurrency)
        if not args.no_cleanup:
            cleanup(report["benchmark_key_prefix"])
    else:
        report = db_benchmark(args.count)
        if not args.no_cleanup:
            cleanup(report["benchmark_key_prefix"])

    report["database_configured"] = bool(DATABASE_URL)
    report.pop("benchmark_key_prefix", None)
    output = ROOT / "benchmarks" / f"latest-{args.mode}-benchmark.json"
    output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
