import os


DATABASE_URL = os.getenv(
    "DATABASE_URL", "sqlite:///./voiceguard.db"
)
LLM_ENDPOINT = os.getenv("LLM_ENDPOINT", "").strip()
LLM_API_KEY = os.getenv("LLM_API_KEY", "").strip()
MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_BYTES", str(10 * 1024 * 1024)))
AUTH_USERNAME = os.getenv("VOICEGUARD_ADMIN_USERNAME", "").strip()
AUTH_PASSWORD = os.getenv("VOICEGUARD_ADMIN_PASSWORD", "").strip()
AUTH_SECRET = os.getenv("VOICEGUARD_AUTH_SECRET", "voiceguard-local-development-secret").strip()
AUTH_TOKEN_TTL_SECONDS = int(os.getenv("VOICEGUARD_AUTH_TOKEN_TTL_SECONDS", "28800"))
WEBHOOK_SECRET = os.getenv("VOICEGUARD_WEBHOOK_SECRET", "").strip()
JOB_LEASE_SECONDS = int(os.getenv("VOICEGUARD_JOB_LEASE_SECONDS", "90"))
JOB_MAX_ATTEMPTS = int(os.getenv("VOICEGUARD_JOB_MAX_ATTEMPTS", "5"))
JOB_RETRY_BASE_SECONDS = int(os.getenv("VOICEGUARD_JOB_RETRY_BASE_SECONDS", "1"))
WORKER_POLL_INTERVAL = float(os.getenv("VOICEGUARD_WORKER_POLL_INTERVAL", "0.5"))
DB_POOL_SIZE = int(os.getenv("VOICEGUARD_DB_POOL_SIZE", "5"))
DB_MAX_OVERFLOW = int(os.getenv("VOICEGUARD_DB_MAX_OVERFLOW", "5"))
DB_POOL_TIMEOUT_SECONDS = int(os.getenv("VOICEGUARD_DB_POOL_TIMEOUT_SECONDS", "30"))
