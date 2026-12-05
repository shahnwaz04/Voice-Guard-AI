"""
Measured full-stack and database benchmarks.

API mode requires a running VoiceGuard API.
Database mode requires DATABASE_URL for the target PostgreSQL database.
Both modes generate synthetic data and clean up benchmark rows afterward.
"""
import argparse
import json
import platform
import statistics
import sys
import time
import uuid
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.core.config import DATABASE_URL
from app.database.session import SessionLocal
from app.models import Analysis, Conversation


def percentile(values: list[float], percentile_value: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, int(len(ordered) * percentile_value))
    return ordered[index]


def api_benchmark(base_url: str, count: int, concurrency: int):
    prefix = f"benchmark-{uuid.uuid4()}"
    delays = []
    status_counts = {}
    errors = 0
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
            response = client.post(
                f"{base_url}/conversations",
                data={"idempotency_key": f"{prefix}-{index}"},
                files={"file": (f"benchmark-{index}.json", payload.encode(), "application/json")},
            )
            status_counts[str(response.status_code)] = status_counts.get(str(response.status_code), 0) + 1
            if response.status_code != 201:
                errors += 1
        except Exception:
            errors += 1
        finally:
            delays.append(time.perf_counter() - item_start)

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
        "scope": "multipart HTTP upload + FastAPI parsing + deterministic/contextual decision + PostgreSQL transaction",
        "conversations": count,
        "concurrency": concurrency,
        "elapsed_seconds": round(elapsed, 3),
        "throughput_per_second": round(count / elapsed, 2) if elapsed else 0,
        "average_latency_ms": round(statistics.mean(delays) * 1000, 4) if delays else 0,
        "p95_latency_ms": round(percentile(delays, 0.95) * 1000, 4),
        "errors": errors,
        "error_rate_percent": round(errors / count * 100, 4) if count else 0,
        "http_status_counts": status_counts,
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
    db = SessionLocal()
    try:
        for index in range(count):
            item_start = time.perf_counter()
            try:
                conversation = Conversation(
                    idempotency_key=f"{prefix}-{index}",
                    source_name="database-benchmark.json",
                    messages=[{"speaker": "agent", "text": "I can check the account status."}],
                )
                db.add(conversation)
                db.flush()
                db.add(Analysis(
                    conversation_id=conversation.id,
                    risk_level="Safe",
                    risk_score=0,
                    status="complete",
                    policy_version=1,
                    violations=[],
                    summary="No deterministic safety or policy violations detected.",
                ))
            except Exception:
                db.rollback()
                errors += 1
            finally:
                delays.append(time.perf_counter() - item_start)
        db.commit()
    finally:
        db.close()
    elapsed = time.perf_counter() - start

    return {
        "mode": "database-write",
        "scope": "SQLAlchemy single-session commit of Conversation + Analysis rows; no HTTP or analyzer",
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
    db = SessionLocal()
    try:
        conversations = db.query(Conversation).filter(Conversation.idempotency_key.like(prefix + "%")).all()
        for conversation in conversations:
            db.query(Analysis).filter(Analysis.conversation_id == conversation.id).delete(synchronize_session=False)
            db.delete(conversation)
        db.commit()
    finally:
        db.close()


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
