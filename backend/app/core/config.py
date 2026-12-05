import os


DATABASE_URL = os.getenv(
    "DATABASE_URL", "sqlite:///./voiceguard.db"
)
LLM_ENDPOINT = os.getenv("LLM_ENDPOINT", "").strip()
LLM_API_KEY = os.getenv("LLM_API_KEY", "").strip()
MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_BYTES", str(10 * 1024 * 1024)))
