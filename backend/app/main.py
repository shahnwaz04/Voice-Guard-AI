import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes import router

logging.basicConfig(level=logging.INFO)

app = FastAPI(title="VoiceGuard AI", version="1.0.0", description="Safety and policy auditing for AI voice-agent conversations.")
app.add_middleware(
    CORSMiddleware, allow_origins=["http://localhost:5173"], allow_credentials=True,
    allow_methods=["*"], allow_headers=["*"],
)
app.include_router(router)
