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
