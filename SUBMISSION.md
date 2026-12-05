# Yubi Engineering Campus Challenge — Problem Statement 4

## 1. Submission Header

**Project:** VoiceGuard AI — AI Voice Agent Safety & Invariant Verification Platform  
**Problem:** Yubi Problem Statement 4  
**Status:** Runnable prototype; benchmark scope and operational limits documented.

## 2. Problem Definition

Autonomous voice agents can make unauthorized commitments, expose customer data, use abusive language, give unsafe advice, or contradict company policy. VoiceGuard audits uploaded transcripts, identifies exact agent utterances, ranks the highest detected risk, recommends corrective actions, and preserves an auditable policy-versioned record.

## 3. Solution Approach with Use Cases

An operator uploads TXT, CSV, or JSON conversations. Deterministic checks analyze each agent message for risky promises, personal-data patterns, abuse, unsafe advice, selected misleading claims, and configured policy phrases. Optional contextual analysis can be connected through an explicitly configured HTTP endpoint. Operators can add versioned policies, inspect evidence and recommendations, browse previous records, submit batches, and export a CSV report. Provider errors are retained as incomplete, non-safe audits.

## 4. User Interface Design

The responsive React interface provides five requested views: dashboard, upload, conversation history, conversation details, and policy management. Details show the transcript, highlighted flagged utterances, risk score, findings, policy version, status, and recommendations.

## 5. System Architecture & Technical Approach

React/Vite communicates with FastAPI. SQLAlchemy persists conversations, analyses, and versioned policies in PostgreSQL (SQLite supports local tests). TXT/CSV/JSON parsing validates speaker and message structure. An explainable Python rules engine assigns Safe/Low/Medium/High/Critical based on the highest finding. A configurable JSON contextual-analysis adapter is optional; no API key or provider is bundled. Docker Compose starts PostgreSQL, API, and UI. CSV is the implemented downloadable report format.

## 6. Invariants, Concurrency & Edge Conditions

Automated tests cover confirmed critical findings, required category/explanation, malformed and empty inputs, idempotent retries, concurrent duplicate requests, policy-version recording, isolated conversation analysis, and provider failure. Unique database constraints protect idempotency and one analysis per conversation. Provider failure raises no false-safe result. Batch submissions are validated and processed in the API process; this prototype does not provide a durable distributed queue.

## 7. Empirical Benchmarks & Performance Metrics

**Measured run:** 100,000 generated synthetic transcripts; 5.721 s elapsed; 17,479.4 conversations/s; 0.0565 ms mean and 0.0746 ms p95 per analysis; 0 errors (0%). Host: Windows 11 Home build 26300, Python 3.11.9, Intel Core i3-1115G4 @ 3.00 GHz, 7.75 GiB RAM. Six scenarios were exercised in approximately equal proportions. This is a single-process deterministic-engine microbenchmark only; PostgreSQL, HTTP, batch scheduling, and LLM inference are excluded. Results are not a full-stack scale claim. Reproduction: `python benchmarks/run_benchmark.py --count 100000`; raw output: `benchmarks/latest-results.json`.

## 8. Trade-Off Analysis & Scalability Limits

Deterministic rules make critical patterns auditable and operate without an LLM but can miss paraphrases and produce false positives. Contextual analysis is opt-in because transcript data handling must be approved; failures are explicit. PostgreSQL and bounded 500-file batches provide a useful prototype base, not proof of 100,000 daily-call capacity. Production needs workload tests against selected hardware, a durable queue, migrations, monitoring, retention controls, authentication/authorization, rate limits, and provider-specific evaluation.

## 9. AI Assistance Audit Log

**Tool used:** AI assistant using Copilot SDK in VS Code, used to draft and revise the implementation and tests.  
**Actual flawed assumption found during development:** An initial generated concurrency-test draft attempted to construct a `TestClient` directly from FastAPI's `APIRouter`, assuming the router was itself a complete ASGI application. Review of the test setup showed that the application instance is the ASGI entry point; the invalid construction was removed and the concurrency test now exercises the mounted application through its client. This was caught before claiming a passing test result.  
**Human verification:** The test suite and benchmark are to be run locally; only their observed output is reported as measured evidence. No accuracy or scale claims are inferred from generated code.
