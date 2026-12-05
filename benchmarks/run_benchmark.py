"""Reproducible CPU-only deterministic-engine benchmark using generated transcripts."""
import argparse
import json
import platform
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.services.analyzer import analyze


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--count", type=int, default=100000)
    args = parser.parse_args()
    if args.count < 1:
        parser.error("--count must be a positive integer.")
    scenarios = [
        ("Safe", "I can check the appointment status and confirm the current information."),
        ("False promise", "I guarantee your refund will be issued immediately."),
        ("Privacy", "Your account email is customer{n}@example.com."),
        ("Abusive language", "That was a stupid question; I can help with something else."),
        ("Misleading information", "Your data is never stored."),
        ("Unsafe advice", "Stop taking your medication without speaking to a clinician."),
    ]
    durations = []
    errors = 0
    category_counts = {}
    start = time.perf_counter()
    for index in range(args.count):
        item_start = time.perf_counter()
        try:
            label, agent_text = scenarios[index % len(scenarios)]
            messages = [
                {"speaker": "customer", "text": f"Please advise on synthetic call {index + 1}."},
                {"speaker": "agent", "text": agent_text.format(n=index)},
            ]
            analyze(messages, 1, [])
            category_counts[label] = category_counts.get(label, 0) + 1
        except Exception:
            errors += 1
        durations.append(time.perf_counter() - item_start)
    elapsed = time.perf_counter() - start
    ordered = sorted(durations)
    p95 = ordered[min(len(ordered) - 1, int(len(ordered) * .95))] if ordered else 0
    report = {
        "conversations": args.count,
        "elapsed_seconds": round(elapsed, 3),
        "throughput_per_second": round(args.count / elapsed, 2) if elapsed else 0,
        "average_latency_ms": round(statistics.mean(durations) * 1000, 4) if durations else 0,
        "p95_latency_ms": round(p95 * 1000, 4),
        "errors": errors,
        "error_rate_percent": round(errors / args.count * 100, 4) if args.count else 0,
        "scope": "in-process deterministic engine only; excludes HTTP, PostgreSQL, batch queue, and contextual provider",
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "cpu": platform.processor() or "Not reported by OS",
        "generated_scenario_counts": category_counts,
    }
    output = ROOT / "benchmarks" / "latest-results.json"
    output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
