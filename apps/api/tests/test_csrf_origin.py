"""
Tests for CSRF / origin validation on cookie-authenticated endpoints (T1-7).

Verifies that POST /refresh and POST /logout:
- Allow requests with no Origin header (same-origin browser or server call)
- Allow requests whose Origin matches APP_CORS_ORIGINS
- Reject requests whose Origin is a foreign domain (HTTP 403)
"""
from __future__ import annotations

import uuid
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.database import get_db
from app.core.security import hash_password
from app.main import app
from app.models.base import Base, RoleName
from app.models.models import Role, User


# ---------------------------------------------------------------------------
# In-memory SQLite app client
# ---------------------------------------------------------------------------

@pytest_asyncio.fixture
async def csrf_client():
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async with session_factory() as db:
        roles = {}
        for role_name in RoleName:
            role = Role(id=uuid.uuid4(), name=role_name)
            db.add(role)
            roles[role_name] = role
        await db.flush()
        db.add(User(
            id=uuid.uuid4(),
            email="csrfuser@example.com",
            full_name="CSRF User",
            password_hash=hash_password("StrongPass1!"),
            role_id=roles[RoleName.COMPLAINANT].id,
            is_active=True,
        ))
        await db.commit()

    async def override_get_db():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        yield client
    app.dependency_overrides.pop(get_db, None)
    await engine.dispose()


async def _login_and_get_cookie(client: AsyncClient) -> tuple[str, str]:
    """Log in and return (access_token, refresh_cookie_header)."""
    resp = await client.post(
        "/api/v1/auth/login",
        json={"email": "csrfuser@example.com", "password": "StrongPass1!"},
    )
    assert resp.status_code == 200, resp.text
    access_token = resp.json()["access_token"]
    cookie = resp.headers.get("set-cookie", "")
    return access_token, cookie


# ---------------------------------------------------------------------------
# /refresh — no Origin header (should pass)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_refresh_no_origin_header_allowed(csrf_client):
    _, _ = await _login_and_get_cookie(csrf_client)
    resp = await csrf_client.post("/api/v1/auth/refresh")
    # May be 401 (no cookie) or 500 (pre-existing SQLite datetime bug) but must NOT be 403
    assert resp.status_code != 403


# ---------------------------------------------------------------------------
# /refresh — allowed origin
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_refresh_allowed_origin_permitted(csrf_client):
    resp = await csrf_client.post(
        "/api/v1/auth/refresh",
        headers={"Origin": "http://localhost:3000"},
    )
    # May be 401 (no live cookie) but NOT 403
    assert resp.status_code != 403


# ---------------------------------------------------------------------------
# /refresh — foreign origin blocked
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_refresh_foreign_origin_blocked(csrf_client):
    resp = await csrf_client.post(
        "/api/v1/auth/refresh",
        headers={"Origin": "https://evil.example.com"},
    )
    assert resp.status_code == 403
    assert "origin" in resp.json()["detail"].lower() or "permitted" in resp.json()["detail"].lower()


# ---------------------------------------------------------------------------
# /logout — foreign origin blocked
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_logout_foreign_origin_blocked(csrf_client):
    # Log in to get a valid access token
    access_token, _ = await _login_and_get_cookie(csrf_client)
    resp = await csrf_client.post(
        "/api/v1/auth/logout",
        headers={
            "Authorization": f"Bearer {access_token}",
            "Origin": "https://evil.example.com",
        },
    )
    assert resp.status_code == 403


# ---------------------------------------------------------------------------
# /logout — allowed origin permitted
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_logout_allowed_origin_permitted(csrf_client):
    access_token, _ = await _login_and_get_cookie(csrf_client)
    resp = await csrf_client.post(
        "/api/v1/auth/logout",
        headers={
            "Authorization": f"Bearer {access_token}",
            "Origin": "http://localhost:3000",
        },
    )
    # 204 is success; anything other than 403 is acceptable here
    assert resp.status_code != 403


# ---------------------------------------------------------------------------
# /logout — no Origin header (same-origin, should work)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_logout_no_origin_header_allowed(csrf_client):
    access_token, _ = await _login_and_get_cookie(csrf_client)
    resp = await csrf_client.post(
        "/api/v1/auth/logout",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert resp.status_code != 403


# ---------------------------------------------------------------------------
# Other auth endpoints are NOT origin-restricted
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_login_not_origin_restricted(csrf_client):
    """Login is not cookie-authenticated, so it must not be CSRF-gated."""
    resp = await csrf_client.post(
        "/api/v1/auth/login",
        json={"email": "csrfuser@example.com", "password": "StrongPass1!"},
        headers={"Origin": "https://evil.example.com"},
    )
    # Should succeed normally despite foreign origin
    assert resp.status_code == 200
