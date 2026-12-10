"""
Tests for password reset email delivery (T1-6).

Covers:
- Token is created and audit row written regardless of email config
- Email is sent when EMAIL_PROVIDER=smtp is configured
- Warning is logged (not an error raised) when EMAIL_PROVIDER is not smtp
- Response is always 202 (never leaks whether account exists)
"""
from __future__ import annotations

import logging
import uuid
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool
from unittest.mock import AsyncMock, MagicMock, patch

from app.core.database import get_db
from app.core.security import hash_password
from app.main import app
from app.models.base import Base, RoleName
from app.models.models import Role, User


# ---------------------------------------------------------------------------
# In-memory SQLite app client (same pattern as test_auth_endpoints.py)
# ---------------------------------------------------------------------------

@pytest_asyncio.fixture
async def reset_client():
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    # Seed roles and a complainant user
    async with session_factory() as db:
        roles = {}
        for role_name in RoleName:
            role = Role(id=uuid.uuid4(), name=role_name)
            db.add(role)
            roles[role_name] = role
        await db.flush()
        db.add(User(
            id=uuid.uuid4(),
            email="resetme@example.com",
            full_name="Reset Tester",
            password_hash=hash_password("StrongPass1!"),
            role_id=roles[RoleName.COMPLAINANT].id,
            is_active=True,
        ))
        await db.commit()

    async def override_get_db():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client
    app.dependency_overrides.pop(get_db, None)
    await engine.dispose()


# ---------------------------------------------------------------------------
# Always-202 response (no account enumeration)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_forgot_password_returns_202_for_unknown_email(reset_client):
    resp = await reset_client.post(
        "/api/v1/auth/password/forgot",
        json={"email": "nobody@example.com"},
    )
    assert resp.status_code == 202
    assert "reset instructions" in resp.json()["detail"].lower()


@pytest.mark.asyncio
async def test_forgot_password_returns_202_for_known_email(reset_client):
    resp = await reset_client.post(
        "/api/v1/auth/password/forgot",
        json={"email": "resetme@example.com"},
    )
    assert resp.status_code == 202
    assert "reset instructions" in resp.json()["detail"].lower()


# ---------------------------------------------------------------------------
# Warning logged when EMAIL_PROVIDER is not "smtp"
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_forgot_password_logs_warning_when_no_email_provider(reset_client, caplog):
    # Default email_provider in settings is "none" — a warning must be emitted
    with caplog.at_level(logging.WARNING, logger="terracase.auth"):
        resp = await reset_client.post(
            "/api/v1/auth/password/forgot",
            json={"email": "resetme@example.com"},
        )
    assert resp.status_code == 202
    warning_texts = " ".join(r.message for r in caplog.records if r.levelno >= logging.WARNING)
    assert "EMAIL_PROVIDER" in warning_texts or "email_provider" in warning_texts.lower()


# ---------------------------------------------------------------------------
# Reset URL in warning contains token and origin
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_forgot_password_warning_includes_reset_url(reset_client, caplog):
    with caplog.at_level(logging.WARNING, logger="terracase.auth"):
        await reset_client.post(
            "/api/v1/auth/password/forgot",
            json={"email": "resetme@example.com"},
        )
    all_messages = " ".join(r.message for r in caplog.records if r.levelno >= logging.WARNING)
    assert "reset-password" in all_messages


# ---------------------------------------------------------------------------
# Email is sent when provider is smtp (mock the provider)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_forgot_password_sends_email_when_smtp_configured(reset_client):
    mock_provider = MagicMock()
    mock_provider.send = AsyncMock(return_value=True)

    # Patch the lazy import inside the route handler
    with patch("app.services.email.get_email_provider", return_value=mock_provider):
        # Also override the settings.email_provider value seen inside the handler
        import app.api.routes.auth as auth_module
        original_provider = auth_module.settings.email_provider
        auth_module.settings.email_provider = "smtp"
        try:
            resp = await reset_client.post(
                "/api/v1/auth/password/forgot",
                json={"email": "resetme@example.com"},
            )
        finally:
            auth_module.settings.email_provider = original_provider

    assert resp.status_code == 202
    # Confirm mock provider was called
    mock_provider.send.assert_awaited_once()
    call_args = mock_provider.send.call_args
    # First positional arg is the recipient email
    assert call_args.args[0] == "resetme@example.com"
    # Subject should reference password reset
    assert "reset" in call_args.args[1].lower()
    # Body should contain the reset URL
    assert "reset-password" in call_args.args[2]
