import base64
import hashlib
import hmac
import json
import secrets
import time

from fastapi import Header, HTTPException

from app.core.config import (
    AUTH_PASSWORD,
    AUTH_SECRET,
    AUTH_TOKEN_TTL_SECONDS,
    AUTH_USERNAME,
)


def auth_enabled() -> bool:
    return bool(AUTH_USERNAME and AUTH_PASSWORD)


def create_access_token(username: str) -> str:
    payload = {
        "sub": username,
        "exp": int(time.time()) + AUTH_TOKEN_TTL_SECONDS,
        "nonce": secrets.token_urlsafe(8),
    }
    encoded = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode()).decode().rstrip("=")
    signature = hmac.new(AUTH_SECRET.encode(), encoded.encode(), hashlib.sha256).digest()
    signed = base64.urlsafe_b64encode(signature).decode().rstrip("=")
    return f"{encoded}.{signed}"


def verify_access_token(token: str) -> str:
    try:
        encoded, signed = token.split(".", 1)
        signature = base64.urlsafe_b64decode(signed + "=" * (-len(signed) % 4))
        expected = hmac.new(AUTH_SECRET.encode(), encoded.encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(signature, expected):
            raise ValueError("Invalid signature")
        padding = "=" * (-len(encoded) % 4)
        payload = json.loads(base64.urlsafe_b64decode(encoded + padding))
        if int(payload["exp"]) < int(time.time()):
            raise ValueError("Expired token")
        if payload["sub"] != AUTH_USERNAME:
            raise ValueError("Invalid subject")
        return payload["sub"]
    except (ValueError, KeyError, json.JSONDecodeError):
        raise HTTPException(status_code=401, detail="Invalid or expired access token.")


def require_admin(authorization: str | None = Header(default=None)):
    if not auth_enabled():
        return None
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Authentication required.")
    token = authorization.split(" ", 1)[1].strip()
    if not token:
        raise HTTPException(status_code=401, detail="Authentication required.")
    return verify_access_token(token)
