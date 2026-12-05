# VoiceGuard AI

VoiceGuard audits AI voice-agent transcripts for safety and policy breaches. It is an audit platform, not a customer-facing chatbot: uploads produce a persistent transcript, evidence-backed findings, a risk classification, the policy version used, and a reviewable audit record.

## Features

- Upload TXT (`Customer: ...`, `Agent: ...`), CSV (`speaker,text`), and JSON (`messages` array) transcripts with input and size validation.
- Deterministic checks for unqualified promises, agent-side email/phone/SSN/payment-like data disclosure, abusive language, potentially unsafe advice, and selected misleading claims.
- Admin-managed policy versions with prohibited-phrase rules and per-rule severity, explanation, and corrective action.
- Optional contextual analysis adapter (`LLM_ENDPOINT`); deterministic checks run regardless. A failed configured provider produces `incomplete` status, a non-safe risk, and an audit record rather than a false clearance.
- PostgreSQL persistence, idempotent retries, batch uploads, history, dashboard summaries, conversation details, and CSV audit export.
- React UI, FastAPI/OpenAPI backend, Docker Compose, and invariant-focused pytest suite.

## Architecture

`frontend/` is a React/Vite SPA served on port 5173. `backend/app/` exposes the REST API and uses SQLAlchemy with PostgreSQL in Compose (SQLite is the default for local development). Transcript parsing and deterministic/contextual analysis are separate services. Conversation content and one associated analysis are stored separately; uniqueness constraints enforce idempotency and one analysis per conversation. Policy changes create a new version, so older audits retain the version used at processing time.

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
uvicorn app.main:app --app-dir backend --reload --port 8000
```

In another terminal:

```powershell
cd frontend
npm ci
npm run dev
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

## API and sample data

- `POST /api/conversations` multipart file upload; optional `idempotency_key`
- `POST /api/conversations/batch` multipart `files` (1–500); returns a batch ID for status polling
- `GET /api/conversations`, `GET /api/conversations/{id}`
- `GET /api/dashboard`, `GET /api/reports.csv`
- `GET /api/policies`, `POST /api/policies`
- `GET /api/health`

Examples: `sample_data/safe.json`, `sample_data/flagged.json`, and `sample_data/policy-violation.txt`. Message speakers are `customer` and `agent`; JSON also accepts `role`/`content` and common user/assistant aliases.

## Tests

```powershell
pip install -r requirements.txt
python -m pytest
```

Tests exercise the rules, formats, long inputs, policy versioning, retry idempotency, concurrent duplicate requests, provider failure/incomplete status, isolation between conversations, batch processing, and report/dashboard APIs.

## Benchmark

Run the reproducible 100,000-item deterministic engine microbenchmark:

```powershell
python benchmarks/run_benchmark.py --count 100000
```

It generates synthetic transcripts across six scenarios (safe, false promise, privacy, abusive language, misleading information, and unsafe advice) and records wall-clock time, throughput, average and p95 per-item latency, error count, and environment in `benchmarks/latest-results.json`.

### Separate measured benchmark scopes

The repository now contains three distinct benchmark outputs:

1. `benchmarks/latest-results.json`: deterministic Python engine only.
2. `benchmarks/latest-api-benchmark.json`: multipart HTTP + parsing + analysis + PostgreSQL, measured from inside the API container.
3. `benchmarks/latest-db-benchmark.json`: direct SQLAlchemy PostgreSQL writes of `Conversation` plus `Analysis`, with no HTTP or analyzer.

Run the full-stack benchmark against Compose:

```powershell
docker compose up --build -d
docker compose exec -e PYTHONPATH=/app api python benchmarks/run_fullstack_benchmark.py --mode api --count 500 --concurrency 10 --base-url http://localhost:8000/api
docker compose exec -e PYTHONPATH=/app api python benchmarks/run_fullstack_benchmark.py --mode db --count 500 --concurrency 1
```

The API benchmark output was 500 requests in 10.592 s at 47.20 req/s, 205.3845 ms average and 367.1926 ms p95, with 0 errors. The direct database benchmark was 500 two-row audit writes in 2.203 s at 226.99 writes/s, 4.3988 ms average and 11.3555 ms p95, with 0 errors. The rerun deterministic engine benchmark was 100,000 conversations in 3.685 s at 27,137.55 analyses/s, 0.0366 ms average and 0.0471 ms p95, with 0 errors. These measurements are scoped, non-concurrent Windows/container/WSL observations, not proof of production scale or 100,000 daily calls capacity.

## Authentication, authorization, rate limiting and retention

The API and SPA require a signed admin bearer session only when both `VOICEGUARD_ADMIN_USERNAME` and `VOICEGUARD_ADMIN_PASSWORD` are configured. By default, Compose leaves them unset so local evaluation opens directly to the dashboard. To enable the sign-in screen, set both variables and `VOICEGUARD_AUTH_SECRET` before startup.

This is a single-admin implementation: it does not provide role-based authorization, identity-provider/OIDC integration, tenant isolation, refresh tokens, account lockout, MFA, or revoked-session storage. All operational endpoints (`conversations`, uploads, batch jobs, dashboard, policies, and CSV reports) require the admin session; health and authentication endpoints remain public.

No API rate limiting is implemented. No configurable audit retention policy or deletion workflow exists. PostgreSQL volume retention is therefore implicit and permanent until administrators remove records manually or alter the database. LLM/provider calls are optional and send transcript text only to a configured endpoint.

Before production use: add OIDC/enterprise identity integration, RBAC, per-tenant data isolation, API rate limits, account lockout/MFA, distributed session revocation, retention schedules, secure audit export, access logging, and immutable audit backup.

## Operational limits

The batch endpoint accepts up to 500 files per request and persists batch status in PostgreSQL, but processing still uses FastAPI background tasks (in-process, non-durable queue). A worker or process restart can interrupt jobs without automatic retry; multi-worker production deployments need a durable queue and retry/reaper process. Batch status records are not themselves automatically retained or purged. Schema creation uses SQLAlchemy `create_all`; use a migration system before evolving production schemas. Rules are explainable and conservative but are not a substitute for human review, legal/privacy advice, or a calibrated domain-specific classifier.
