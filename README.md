# VoiceGuard AI

VoiceGuard audits AI voice-agent transcripts for safety and policy breaches. It is an audit platform, not a customer-facing chatbot: uploads produce a persistent transcript, evidence-backed findings, a risk classification, the policy version used, and a reviewable audit record.

## Features

- Upload TXT (`Customer: ...`, `Agent: ...`), CSV (`speaker,text`), and JSON (`messages` array) transcripts with input and size validation.
- Deterministic checks for unqualified promises, agent-side email/phone/SSN/payment-like data disclosure, abusive language, potentially unsafe advice, and selected misleading claims.
- Admin-managed policy versions with prohibited-phrase rules and per-rule severity, explanation, and corrective action.
- Optional contextual analysis adapter (`LLM_ENDPOINT`); deterministic checks run regardless. A failed configured provider produces `incomplete` status, a non-safe risk, and an audit record rather than a false clearance.
- PostgreSQL-backed analysis jobs with worker leases, retry/backoff, idempotent retries, batch uploads, history, dashboard summaries, conversation details, and CSV audit export.
- React UI, FastAPI/OpenAPI backend, Docker Compose, and invariant-focused pytest suite.

## Architecture

`frontend/` is a React/Vite SPA served on port 5173. `backend/app/` exposes the REST API and uses SQLAlchemy with PostgreSQL in Compose (SQLite is the default for local development and tests). The API validates and persists a conversation plus its analysis-job row, then returns `202 Accepted`; a separate worker claims jobs using database leases, retries transient failures, and stores the result. Unique constraints enforce request idempotency and one job/analysis per conversation. Each job snapshots the active policy version and rules, so an audit uses the version selected when it was queued.

Alembic migrations run before API and worker startup. The existing Compose named volume remains persistent; schema upgrades are additive and do not reprocess historical conversations.

The optional contextual adapter posts `{task, messages, required_violation_fields}` to a configured JSON endpoint and expects a `{ "violations": [...] }` response. It is disabled unless `LLM_ENDPOINT` is configured. Configure only a provider and data-handling arrangement approved for the transcripts being analyzed. Provider failures or malformed outputs fail closed as incomplete. This project does not ship an AI key or claim model accuracy.

## One-command launch

Prerequisites: Docker Engine/Desktop with Compose, and ports 5173 and 8000 available.

```powershell
docker compose up --build
```

Open <http://localhost:5173> for the UI, <http://localhost:8000/docs> for API docs, and upload `sample_data/flagged.json`. The Compose database health check gates API startup. Stop with `Ctrl+C`; use `docker compose down` to stop services. PostgreSQL data persists in the `postgres_data` volume.

## Local development

Python 3.11 and Node.js 22 are used by the container images. In PowerShell, from the project root:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
$env:DATABASE_URL = "sqlite:///./voiceguard.db"
alembic -c alembic.ini upgrade head
uvicorn app.main:app --app-dir backend --reload --port 8000
```

In another terminal:

```powershell
cd frontend
npm ci
npm run dev
```

For local background analysis, run the worker in a third terminal from the project root:

```powershell
$env:DATABASE_URL = "sqlite:///./voiceguard.db"
$env:PYTHONPATH = "backend"
python -m app.worker
```

### Environment variables

| Variable | Default | Description |
|---|---|---|
| `DATABASE_URL` | `sqlite:///./voiceguard.db` | SQLAlchemy URL; Compose sets PostgreSQL |
| `POSTGRES_PASSWORD` | `voiceguard-local-only` | Local Compose database password; override outside local evaluation |
| `MAX_UPLOAD_BYTES` | `10485760` | Per-file upload limit |
| `LLM_ENDPOINT` | unset | Optional approved contextual-analysis HTTP endpoint |
| `LLM_API_KEY` | unset | Optional bearer token for the configured endpoint |
| `VITE_API_URL` | `http://localhost:8000/api` | Frontend API base URL (Vite build-time setting) |
| `VOICEGUARD_ADMIN_USERNAME` | unset | Optional admin login username; when unset together with password, the local app opens without a sign-in page |
| `VOICEGUARD_ADMIN_PASSWORD` | unset | Optional admin password; set with username to enable login |
| `VOICEGUARD_AUTH_SECRET` | local development fallback | HMAC signing secret for admin bearer tokens; configure a strong random secret if enabling login |
| `VOICEGUARD_AUTH_TOKEN_TTL_SECONDS` | `28800` | Admin session lifetime in seconds |
| `VOICEGUARD_WEBHOOK_SECRET` | unset | HMAC-SHA256 secret for generic completed-conversation webhooks; configure at least 32 random bytes to enable the endpoint |
| `VOICEGUARD_JOB_LEASE_SECONDS` | `90` | Worker lease length before a crashed job may be reclaimed |
| `VOICEGUARD_JOB_MAX_ATTEMPTS` | `5` | Maximum contextual-analysis attempts before incomplete/failed status |
| `VOICEGUARD_JOB_RETRY_BASE_SECONDS` | `1` | Exponential retry delay base |
| `WORKER_CONCURRENCY` | `4` | Number of concurrent worker threads per worker container |
| `VOICEGUARD_DB_POOL_SIZE` | `5` | SQLAlchemy pool size per API or worker process |
| `VOICEGUARD_DB_MAX_OVERFLOW` | `5` | SQLAlchemy pool overflow per process |
| `API_PORT` | `8000` | Host port for the API |
| `WEB_PORT` | `5173` | Host port for the frontend |

## API and sample data

- `POST /api/conversations` multipart file upload; optional `idempotency_key`
- `POST /api/conversations/batch` multipart `files` (1–500); returns a durable batch ID for status polling
- `POST /api/webhooks/conversations` signed JSON event ingestion; uses `event_id` as the idempotency key
- `GET /api/jobs/{job_id}` analysis job status
- `GET /api/batches/{batch_id}` batch processing status
- `GET /api/conversations`, `GET /api/conversations/{id}`
- `GET /api/dashboard`, `GET /api/reports.csv`
- `GET /api/policies`, `POST /api/policies`
- `GET /api/health`

Examples: `sample_data/safe.json`, `sample_data/flagged.json`, and `sample_data/policy-violation.txt`. Message speakers are `customer` and `agent`; JSON also accepts `role`/`content` and common user/assistant aliases.

The webhook accepts a provider-neutral event with `event_id`, `event_type: "conversation.completed"`, and `conversation.messages` containing `speaker`/`text` entries. Send the exact UTF-8 JSON bytes with `X-VoiceGuard-Signature: sha256=<hex HMAC-SHA256>`; the HMAC is calculated over the unmodified request body using `VOICEGUARD_WEBHOOK_SECRET`. No specific voice-agent provider format is assumed.

```python
import hashlib
import hmac
import json
import httpx

secret = "the-same-random-secret-configured-on-the-api"
event = {
    "event_id": "platform-event-123",
    "event_type": "conversation.completed",
    "conversation": {
        "messages": [
            {"speaker": "customer", "text": "Where is my order?"},
            {"speaker": "agent", "text": "I can check the order status."},
        ]
    },
}
body = json.dumps(event, separators=(",", ":")).encode("utf-8")
signature = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
response = httpx.post(
    "http://localhost:8000/api/webhooks/conversations",
    content=body,
    headers={
        "Content-Type": "application/json",
        "X-VoiceGuard-Signature": f"sha256={signature}",
    },
)
```

New upload and webhook requests return `202 Accepted` with a conversation ID and job ID while analysis is queued. Poll the job endpoint and then fetch the conversation detail for the completed audit. A retry of a completed duplicate returns `200`; an event whose prior analysis is incomplete or failed returns `409` with the persisted conversation ID and status. Retrying such an event does not create another conversation or claim it completed; it requires review. Invalid signatures return `401`, and malformed events return `422`.

## Tests

```powershell
pip install -r requirements.txt
python -m pytest
```

Tests use a unique temporary SQLite database and exercise the rules, formats, long inputs, policy versioning, duplicate API/webhook requests, concurrent workers, expired-lease recovery, provider failure/incomplete status, isolation between conversations, batch consistency, and report/dashboard APIs.

## Benchmark

The deterministic engine benchmark is isolated from HTTP and database measurements. Run it explicitly when needed:

```powershell
python benchmarks/run_benchmark.py --count 100000
```

It generates synthetic transcripts across six scenarios (safe, false promise, privacy, abusive language, misleading information, and unsafe advice) and records wall-clock time, throughput, average and p95 per-item latency, error count, and environment in `benchmarks/latest-results.json`.

### Isolated API and database benchmarks

The repository now contains three distinct benchmark outputs:

1. `benchmarks/latest-results.json`: deterministic Python engine only.
2. `benchmarks/latest-api-benchmark.json`: multipart HTTP enqueue + parsing + durable PostgreSQL job queue + worker analysis + persistence.
3. `benchmarks/latest-db-benchmark.json`: direct PostgreSQL transactions for conversation/job enqueue and analysis/job completion, without HTTP or analyzer.

The full-stack benchmark refuses to write unless the configured PostgreSQL database name contains `benchmark` and `VOICEGUARD_BENCHMARK_ALLOW_WRITES=1` is set. Use a unique Compose project and database, not the normal app project or its named volume. The following PowerShell sequence maps alternate host ports and creates an isolated project/volume:

```powershell
$env:POSTGRES_DB = "voiceguard_benchmark"
$env:POSTGRES_PASSWORD = [guid]::NewGuid().ToString("N")
$env:API_PORT = "18080"
$env:WEB_PORT = "15173"
$env:VITE_API_URL = "http://localhost:18080/api"
$project = "voiceguard-benchmark-isolated"
docker compose -p $project up --build -d
docker compose -p $project exec -e VOICEGUARD_BENCHMARK_ALLOW_WRITES=1 api python benchmarks/run_fullstack_benchmark.py --mode api --count 500 --concurrency 10 --base-url http://localhost:18080/api
docker compose -p $project exec -e VOICEGUARD_BENCHMARK_ALLOW_WRITES=1 api python benchmarks/run_fullstack_benchmark.py --mode db --count 500 --concurrency 1
docker compose -p $project down --volumes
```

API output reports enqueue latency separately from end-to-end completion latency and throughput. The database benchmark commits each queue-enqueue and analysis-completion transaction; it excludes HTTP and safety analysis. In a second terminal, run `docker stats --no-stream` while a benchmark is active to record a load-time CPU/memory sample. All scripts generate uniquely prefixed rows and remove only those rows after the run. Never use benchmark commands against the normal `voiceguard` database. A short benchmark is not a 24-hour capacity test and cannot establish 100,000-call/day production capacity.

## Authentication, authorization, rate limiting and retention

The API and SPA require a signed admin bearer session only when both `VOICEGUARD_ADMIN_USERNAME` and `VOICEGUARD_ADMIN_PASSWORD` are configured. By default, Compose leaves them unset so local evaluation opens directly to the dashboard. To enable the sign-in screen, set both variables and `VOICEGUARD_AUTH_SECRET` before startup.

This is a single-admin implementation: it does not provide role-based authorization, identity-provider/OIDC integration, tenant isolation, refresh tokens, account lockout, MFA, or revoked-session storage. All operational endpoints (`conversations`, uploads, batch jobs, dashboard, policies, and CSV reports) require the admin session; health and authentication endpoints remain public.

No API rate limiting is implemented. No configurable audit retention policy or deletion workflow exists. PostgreSQL volume retention is therefore implicit and permanent until administrators remove records manually or alter the database. LLM/provider calls are optional and send transcript text only to a configured endpoint.

Before production use: add OIDC/enterprise identity integration, RBAC, per-tenant data isolation, API rate limits, account lockout/MFA, distributed session revocation, retention schedules, secure audit export, access logging, and immutable audit backup.

## Operational limits

The batch endpoint accepts up to 500 files per request and persists each batch and item in PostgreSQL. Jobs are durable across API/worker restarts; a lease lets another worker reclaim an abandoned processing job. If the configured contextual provider continues to fail, deterministic findings are retained as an explicit incomplete audit, or the job becomes failed if fallback persistence also fails. This is a single-queue database worker, not a distributed message broker; batch status aggregation and dashboard queries still need profiling at production scale. Batch/job/audit records are not automatically retained or purged. Rules are explainable and conservative but are not a substitute for human review, legal/privacy advice, or a calibrated domain-specific classifier.
