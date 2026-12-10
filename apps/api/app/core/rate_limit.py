"""
Authentication rate limiter.

Uses Redis when available (REDIS_URL is configured and reachable) so the limit
is shared across every API worker process.  Falls back to an in-process deque
automatically — useful for tests and local dev without Redis.
"""
from __future__ import annotations

import logging
import time
from collections import defaultdict, deque
from typing import TYPE_CHECKING

from fastapi import HTTPException, Request, status

if TYPE_CHECKING:
    pass

logger = logging.getLogger("terracase.rate_limit")

_AUTH_PATHS_PREFIX = "/api/v1/auth"
_AUTH_METHODS = {"POST", "PUT", "PATCH"}


def _is_auth_request(request: Request) -> bool:
    return (
        request.url.path.startswith(_AUTH_PATHS_PREFIX)
        and request.method in _AUTH_METHODS
    )


def _client_key(request: Request, path: str) -> str:
    client = request.client.host if request.client else "unknown"
    return f"rate:{client}:{path}"


# ---------------------------------------------------------------------------
# Redis backend
# ---------------------------------------------------------------------------

class _RedisRateLimiter:
    """Sliding-window counter backed by Redis (single EVAL, atomic)."""

    _SCRIPT = """
local key   = KEYS[1]
local now   = tonumber(ARGV[1])
local win   = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local exp   = win + 1

redis.call('ZREMRANGEBYSCORE', key, '-inf', now - win)
local count = redis.call('ZCARD', key)
if count >= limit then
    return 0
end
redis.call('ZADD', key, now, now .. ':' .. math.random(1, 1000000))
redis.call('EXPIRE', key, exp)
return 1
"""

    def __init__(self, redis_url: str, limit: int, window_seconds: int) -> None:
        import redis.asyncio as aioredis  # type: ignore[import]
        self._client = aioredis.from_url(redis_url, decode_responses=False)
        self._limit = limit
        self._window = window_seconds
        self._sha: str | None = None

    async def _get_sha(self) -> str:
        if self._sha is None:
            self._sha = await self._client.script_load(self._SCRIPT)
        return self._sha

    async def check(self, request: Request) -> None:
        if not _is_auth_request(request):
            return
        key = _client_key(request, request.url.path)
        now_ms = int(time.time() * 1000)
        try:
            sha = await self._get_sha()
            allowed = await self._client.evalsha(
                sha, 1, key, now_ms, self._window * 1000, self._limit
            )
        except Exception as exc:
            # Redis unavailable: fail open with a warning so the API stays up.
            logger.warning("Redis rate-limit check failed (%s); allowing request", exc)
            return
        if not allowed:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many authentication attempts",
            )


# ---------------------------------------------------------------------------
# In-process fallback (single worker only — for dev / tests)
# ---------------------------------------------------------------------------

class _LocalRateLimiter:
    def __init__(self, limit: int, window_seconds: int) -> None:
        self._limit = limit
        self._window = window_seconds
        self._requests: dict[str, deque[float]] = defaultdict(deque)

    async def check(self, request: Request) -> None:
        if not _is_auth_request(request):
            return
        key = _client_key(request, request.url.path)
        now = time.monotonic()
        timestamps = self._requests[key]
        while timestamps and now - timestamps[0] > self._window:
            timestamps.popleft()
        if len(timestamps) >= self._limit:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many authentication attempts",
            )
        timestamps.append(now)


# ---------------------------------------------------------------------------
# Public factory — used by main.py
# ---------------------------------------------------------------------------

class AuthenticationRateLimiter:
    """
    Wraps either the Redis or local backend.

    Resolution order:
      1. If REDIS_URL is set in settings, attempt to build a Redis limiter.
      2. If redis package is missing or the URL is empty, fall back to local.

    The active backend is logged at startup so it is always visible.
    """

    def __init__(self, limit: int = 10, window_seconds: int = 60) -> None:
        from app.core.config import get_settings
        settings = get_settings()
        redis_url = getattr(settings, "redis_url", "") or ""

        self._backend: _RedisRateLimiter | _LocalRateLimiter

        if redis_url:
            try:
                import redis.asyncio  # noqa: F401 — just check import
                self._backend = _RedisRateLimiter(redis_url, limit, window_seconds)
                logger.info(
                    "Rate limiter: Redis backend at %s (limit=%d / %ds)",
                    redis_url, limit, window_seconds,
                )
            except ImportError:
                logger.warning(
                    "redis package not installed; falling back to in-process rate limiter. "
                    "Run: pip install redis"
                )
                self._backend = _LocalRateLimiter(limit, window_seconds)
        else:
            logger.info(
                "Rate limiter: in-process backend (no REDIS_URL configured)."
            )
            self._backend = _LocalRateLimiter(limit, window_seconds)

    async def check(self, request: Request) -> None:
        await self._backend.check(request)

    def reset(self) -> None:
        """Clear all in-process counters. Use in tests only."""
        if isinstance(self._backend, _LocalRateLimiter):
            self._backend._requests.clear()
