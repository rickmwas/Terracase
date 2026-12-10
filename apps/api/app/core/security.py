from datetime import datetime, timedelta, timezone
import hashlib
import secrets
from typing import Any

from jose import JWTError, jwt
from passlib.context import CryptContext

from app.core.config import get_settings

password_context = CryptContext(schemes=["argon2"], deprecated="auto")
settings = get_settings()


def hash_password(password: str) -> str:
    return password_context.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    return password_context.verify(password, password_hash)


def create_access_token(subject: str, role: str) -> str:
    expires = datetime.now(timezone.utc) + timedelta(minutes=settings.access_token_expire_minutes)
    payload: dict[str, Any] = {"sub": subject, "role": role, "exp": expires}
    return jwt.encode(payload, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)


def create_refresh_token() -> str:
    return secrets.token_urlsafe(48)


def create_reset_token() -> str:
    return secrets.token_urlsafe(32)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Service-to-service JWT (voice agent → TerraCase API)
# Uses voice_service_secret, not jwt_secret_key, so a leaked service token
# cannot be used to impersonate a user.
# ---------------------------------------------------------------------------

_SERVICE_SUBJECT = "voice-service"
_SERVICE_SCOPE   = "voice.tools"


def create_service_token(ttl_hours: int = 1) -> str:
    """Mint a short-lived service JWT for the voice agent to call tool endpoints."""
    expires = datetime.now(timezone.utc) + timedelta(hours=ttl_hours)
    payload: dict[str, Any] = {
        "sub": _SERVICE_SUBJECT,
        "scope": _SERVICE_SCOPE,
        "exp": expires,
    }
    return jwt.encode(payload, settings.voice_service_secret, algorithm=settings.jwt_algorithm)


def verify_service_token(token: str) -> dict[str, Any]:
    """
    Decode and validate a service JWT.
    Raises JWTError on any validation failure — callers should convert to HTTP 401.
    """
    payload = jwt.decode(token, settings.voice_service_secret, algorithms=[settings.jwt_algorithm])
    if payload.get("sub") != _SERVICE_SUBJECT or payload.get("scope") != _SERVICE_SCOPE:
        raise JWTError("Service token has unexpected claims")
    return payload
