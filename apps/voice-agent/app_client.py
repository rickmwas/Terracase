"""
TerraCase API client for the voice agent.

Manages the service JWT lifecycle (auto-refresh when < 5 min remain)
and provides a thin async httpx wrapper for tool calls.
"""
from __future__ import annotations

import os
import time
from datetime import datetime, timezone
from typing import Any

import httpx
from jose import jwt as _jwt

TERRACASE_API_URL = os.getenv("TERRACASE_API_URL", "http://localhost:8000")
VOICE_SERVICE_SECRET = os.getenv("VOICE_SERVICE_SECRET", "change-voice-service-secret")
LIVEKIT_API_SECRET = os.getenv("LIVEKIT_API_SECRET", "change-livekit-secret")

_cached_token: str | None = None
_token_exp: float = 0.0


def get_service_token() -> str:
    """Return a valid service JWT, refreshing it if it expires within 5 minutes."""
    global _cached_token, _token_exp
    now = time.monotonic()
    if _cached_token and now < _token_exp - 300:
        return _cached_token
    # Fetch a fresh token from the TerraCase API
    import httpx as _httpx
    resp = _httpx.post(
        f"{TERRACASE_API_URL}/api/v1/voice/service-token",
        headers={"x-agent-secret": LIVEKIT_API_SECRET},
        timeout=10,
    )
    if not resp.is_success:
        raise RuntimeError(f"Failed to obtain service token: {resp.status_code} {resp.text}")
    data = resp.json()
    _cached_token = data["token"]
    # Decode exp without verification (we just need the timestamp)
    payload = _jwt.get_unverified_claims(_cached_token)
    exp: float = payload.get("exp", time.time() + 3600)
    _token_exp = now + (exp - time.time())
    return _cached_token


async def api_call(method: str, path: str, **kwargs: Any) -> dict:
    """Make an authenticated call to the TerraCase API."""
    headers = kwargs.pop("headers", {})
    headers["Authorization"] = f"Bearer {get_service_token()}"
    async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.request(
            method,
            f"{TERRACASE_API_URL}{path}",
            headers=headers,
            **kwargs,
        )
    if not resp.is_success:
        return {"error": f"API call failed ({resp.status_code})", "detail": resp.text[:200]}
    return resp.json()
