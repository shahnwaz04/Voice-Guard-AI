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

Measured in this implementation environment: 100,000 generated conversations in 5.721 s; 17,479.4 conversations/s; average 0.0565 ms and p95 0.0746 ms per deterministic analysis; 0 errors. Host: Windows 11 Home build 26300, Python 3.11.9, Intel Core i3-1115G4 @ 3.00 GHz, 7.75 GiB RAM. These are single-process, in-process measurements and deliberately exclude PostgreSQL writes, HTTP, background batch scheduling, and any LLM. They are not a full-stack 100,000-calls/day capacity claim and are hardware-dependent; see the generated JSON for scenario counts and full platform string.

## Operational limits

The current batch endpoint accepts up to 500 files per request and uses FastAPI background tasks (in-process, non-durable queue); multi-worker production deployments should replace it with a durable queue and persist batch state. Schema creation uses SQLAlchemy `create_all`; use a migration system before evolving production schemas. Rules are explainable and conservative but are not a substitute for human review, legal/privacy advice, or a calibrated domain-specific classifier.
