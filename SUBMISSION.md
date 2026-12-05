# Yubi Engineering Campus Challenge — Problem Statement 4

## 1. Submission Header

**Project:** VoiceGuard AI — AI Voice Agent Safety & Invariant Verification Platform  
**Problem:** Yubi Problem Statement 4  
**Status:** Runnable prototype; benchmark scope and operational limits documented.

## 2. Problem Definition

Autonomous voice agents can make unauthorized commitments, expose customer data, use abusive language, give unsafe advice, or contradict company policy. VoiceGuard audits uploaded transcripts, identifies exact agent utterances, ranks the highest detected risk, recommends corrective actions, and preserves an auditable policy-versioned record.

## 3. Solution Approach with Use Cases

An operator uploads TXT, CSV, or JSON conversations, or an external platform sends a provider-neutral `conversation.completed` event to the signed webhook. Deterministic checks analyze each agent message for risky promises, personal-data patterns, abuse, unsafe advice, selected misleading claims, and configured policy phrases. Optional contextual analysis can be connected through an explicitly configured HTTP endpoint. Operators can add versioned policies, inspect evidence and recommendations, browse previous records, submit batches, and export a CSV report. Provider errors are retained as incomplete, non-safe audits.

## 4. User Interface Design

The responsive React interface provides five requested views: dashboard, upload, conversation history, conversation details, and policy management. Details show the transcript, highlighted flagged utterances, risk score, findings, policy version, status, and recommendations.

## 5. System Architecture & Technical Approach

React/Vite communicates with FastAPI. SQLAlchemy persists conversations, analyses, and versioned policies in PostgreSQL (SQLite supports local tests). TXT/CSV/JSON parsing validates speaker and message structure. The generic webhook verifies HMAC-SHA256 over raw request bytes and uses the event ID for idempotency; it does not claim a provider-specific format. An incomplete webhook audit returns an explicit conflict and is not reported as successfully complete on retry. An explainable Python rules engine assigns Safe/Low/Medium/High/Critical based on the highest finding. A configurable JSON contextual-analysis adapter is optional; no API key or provider is bundled. Docker Compose starts PostgreSQL, API, and UI. CSV is the implemented downloadable report format.

## 6. Invariants, Concurrency & Edge Conditions

Automated tests cover confirmed critical findings, required category/explanation, malformed and empty inputs, idempotent retries, concurrent duplicate requests, policy-version recording, isolated conversation analysis, provider failure, and persisted batch status. Unique database constraints protect idempotency and one analysis per conversation. Provider failure raises no false-safe result. Batch submissions are validated and persisted, but processing still uses in-process background tasks rather than a durable distributed queue.

## 7. Empirical Benchmarks & Performance Metrics

**Measured deterministic run:** 100,000 generated synthetic transcripts; 3.685 s elapsed; 27,137.55 conversations/s; 0.0366 ms mean and 0.0471 ms p95 per analysis; 0 errors. Host: Windows 11 Home build 26300, Python 3.11.9, Intel Core i3-1115G4. Six scenarios were exercised in approximately equal proportions. This is an in-process deterministic-engine microbenchmark only; PostgreSQL, HTTP, batch scheduling, and LLM inference are excluded. Reproduction: `python benchmarks/run_benchmark.py --count 100000`; raw output: `benchmarks/latest-results.json`.

**Measured full-stack run:** 500 unique multipart JSON uploads at concurrency 10 against Docker Compose produced 47.20 HTTP requests/s, 205.3845 ms mean and 367.1926 ms p95; 0 errors. The scope includes HTTP, FastAPI parsing, analysis, and PostgreSQL persistence. The API container ran Linux 6.6.87.2 on WSL2 with Python 3.11.9.

**Measured database run:** 500 direct SQLAlchemy `Conversation` plus `Analysis` pair inserts in PostgreSQL measured 226.99 writes/s, 4.3988 ms mean and 11.3555 ms p95; 0 errors. This excludes HTTP and the analyzer. Raw outputs are `benchmarks/latest-api-benchmark.json` and `benchmarks/latest-db-benchmark.json`.

## 8. Trade-Off Analysis & Scalability Limits

Deterministic rules make critical patterns auditable and operate without an LLM but can miss paraphrases and produce false positives. Contextual analysis is opt-in because transcript data handling must be approved; failures are explicit. Optional admin login and bearer-token protection can be enabled by configuring credentials; local evaluation defaults to the dashboard without a login screen. The prototype does not include OIDC, RBAC, tenant isolation, MFA, session revocation, or rate limiting. PostgreSQL and persisted bounded batch jobs improve auditability, but measured full-stack throughput is far below a production 100,000 daily-call target. Remaining bottlenecks include synchronous per-request database writes, a 500-file in-process background task, dashboard queries that load every analysis, JSON policy/version storage, and absence of connection/queue tuning. Production needs workload tests against selected hardware, a durable queue, migrations, monitoring, retention controls, stronger identity controls, rate limits, and provider-specific evaluation.

## 9. AI Assistance Audit Log

**Tool used:** AI assistant using Copilot SDK in VS Code, used to audit and revise the implementation and tests.
**Actual issues found during development and audit:** (1) An initial generated concurrency-test draft attempted to construct a `TestClient` directly from FastAPI's `APIRouter`, assuming the router was itself a complete ASGI application. It was diagnosed before execution; tests now exercise the mounted application. (2) Batch status existed only in an in-memory dictionary and was not shared across workers or restarts. It was replaced with a PostgreSQL `BatchJob` record. (3) Nginx initially lacked SPA fallback for nested conversation URLs. A fallback to `index.html` was added and verified. (4) A first host-side benchmark attempted direct PostgreSQL cleanup through localhost, although Compose did not publish port 5432. Benchmark execution and cleanup were moved inside the API container.
**Human verification:** Existing tests, live Docker smoke checks, format/category/policy/retry checks, and benchmark commands were executed locally. Only observed outputs are reported.
