"""
Tests for the authentication rate limiter.

Covers both the in-process (local) backend and the Redis backend.
The Redis backend test is skipped when Redis is not reachable.
"""
from __future__ import annotations

import asyncio
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import HTTPException
from starlette.testclient import TestClient
from starlette.requests import Request as StarletteRequest


# ---------------------------------------------------------------------------
# Helpers to build a fake Request object without a live ASGI server
# ---------------------------------------------------------------------------

def _make_request(path: str, method: str = "POST", host: str = "127.0.0.1") -> StarletteRequest:
    scope = {
        "type": "http",
        "method": method,
        "path": path,
        "query_string": b"",
        "headers": [],
        "client": (host, 1234),
    }
    return StarletteRequest(scope)


# ---------------------------------------------------------------------------
# Local (in-process) backend
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_local_limiter_allows_requests_under_limit():
    from app.core.rate_limit import _LocalRateLimiter
    limiter = _LocalRateLimiter(limit=3, window_seconds=60)
    req = _make_request("/api/v1/auth/login")
    for _ in range(3):
        await limiter.check(req)  # must not raise


@pytest.mark.asyncio
async def test_local_limiter_blocks_on_limit_exceeded():
    from app.core.rate_limit import _LocalRateLimiter
    limiter = _LocalRateLimiter(limit=3, window_seconds=60)
    req = _make_request("/api/v1/auth/login")
    for _ in range(3):
        await limiter.check(req)
    with pytest.raises(HTTPException) as exc_info:
        await limiter.check(req)
    assert exc_info.value.status_code == 429


@pytest.mark.asyncio
async def test_local_limiter_does_not_block_non_auth_paths():
    from app.core.rate_limit import _LocalRateLimiter
    limiter = _LocalRateLimiter(limit=1, window_seconds=60)
    req = _make_request("/api/v1/cases", method="GET")
    for _ in range(10):
        await limiter.check(req)  # must not raise


@pytest.mark.asyncio
async def test_local_limiter_does_not_block_get_on_auth_path():
    from app.core.rate_limit import _LocalRateLimiter
    limiter = _LocalRateLimiter(limit=1, window_seconds=60)
    req = _make_request("/api/v1/auth/me", method="GET")
    for _ in range(10):
        await limiter.check(req)  # GET is not rate-limited


@pytest.mark.asyncio
async def test_local_limiter_separates_clients():
    from app.core.rate_limit import _LocalRateLimiter
    limiter = _LocalRateLimiter(limit=2, window_seconds=60)
    req_a = _make_request("/api/v1/auth/login", host="1.2.3.4")
    req_b = _make_request("/api/v1/auth/login", host="5.6.7.8")
    # exhaust client A
    await limiter.check(req_a)
    await limiter.check(req_a)
    with pytest.raises(HTTPException):
        await limiter.check(req_a)
    # client B is unaffected
    await limiter.check(req_b)


# ---------------------------------------------------------------------------
# AuthenticationRateLimiter factory — falls back to local when no Redis URL
# ---------------------------------------------------------------------------

def test_factory_uses_local_backend_when_no_redis_url(monkeypatch):
    """When REDIS_URL is empty the factory must use the local backend."""
    from app.core import rate_limit as rl_module

    with patch("app.core.config.get_settings") as mock_settings:
        mock_settings.return_value = MagicMock(redis_url="")
        limiter = rl_module.AuthenticationRateLimiter(limit=5, window_seconds=30)
    assert isinstance(limiter._backend, rl_module._LocalRateLimiter)


def test_factory_uses_redis_backend_when_redis_url_is_set(monkeypatch):
    """When REDIS_URL is set and redis package is available, use Redis backend."""
    from app.core import rate_limit as rl_module

    with patch("app.core.config.get_settings") as mock_settings:
        mock_settings.return_value = MagicMock(redis_url="redis://localhost:6379/0")
        limiter = rl_module.AuthenticationRateLimiter(limit=5, window_seconds=30)
    assert isinstance(limiter._backend, rl_module._RedisRateLimiter)


# ---------------------------------------------------------------------------
# Redis backend — skipped when Redis is not reachable
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_redis_limiter_allows_under_limit():
    """Skip if Redis isn't running locally."""
    import redis.asyncio as aioredis
    from app.core.rate_limit import _RedisRateLimiter

    client = aioredis.from_url("redis://localhost:6379/0")
    try:
        await client.ping()
    except Exception:
        pytest.skip("Redis not available")
    finally:
        await client.aclose()

    limiter = _RedisRateLimiter("redis://localhost:6379/0", limit=5, window_seconds=10)
    req = _make_request("/api/v1/auth/login", host="10.0.0.1")
    # clean slate
    test_key = f"rate:10.0.0.1:/api/v1/auth/login"
    client2 = aioredis.from_url("redis://localhost:6379/0")
    await client2.delete(test_key)
    await client2.aclose()

    for _ in range(5):
        await limiter.check(req)


@pytest.mark.asyncio
async def test_redis_limiter_blocks_over_limit():
    """Skip if Redis isn't running locally."""
    import redis.asyncio as aioredis
    from app.core.rate_limit import _RedisRateLimiter

    client = aioredis.from_url("redis://localhost:6379/0")
    try:
        await client.ping()
    except Exception:
        pytest.skip("Redis not available")

    limiter = _RedisRateLimiter("redis://localhost:6379/0", limit=3, window_seconds=10)
    req = _make_request("/api/v1/auth/login", host="10.0.0.2")
    test_key = "rate:10.0.0.2:/api/v1/auth/login"
    await client.delete(test_key)
    await client.aclose()

    for _ in range(3):
        await limiter.check(req)
    with pytest.raises(HTTPException) as exc_info:
        await limiter.check(req)
    assert exc_info.value.status_code == 429


@pytest.mark.asyncio
async def test_redis_limiter_fails_open_on_connection_error():
    """When Redis is unreachable the limiter fails open (does NOT raise 429)."""
    from app.core.rate_limit import _RedisRateLimiter
    limiter = _RedisRateLimiter("redis://127.0.0.1:19999/0", limit=1, window_seconds=10)
    req = _make_request("/api/v1/auth/login", host="10.0.0.3")
    # Should not raise — connection errors are swallowed
    await limiter.check(req)
