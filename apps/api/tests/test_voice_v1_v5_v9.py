"""
Tests for Wave V backend changes:
- V1: VOICE_REAL_MODE eligibility gate
- V5: service-to-service JWT
- V6: OTP generation
- V9: public-status endpoint
"""
from __future__ import annotations

import hashlib
import uuid
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool
from unittest.mock import patch

from app.core.database import get_db
from app.core.security import create_service_token, verify_service_token
from app.main import app
from app.models.base import Base, RoleName
from app.models.models import Complaint, ComplaintStatus, Role, User, VoiceCallJob
from app.core.security import hash_password
from app.services.voice import VoiceEligibilityError, check_call_eligibility


# ---------------------------------------------------------------------------
# V1 — VOICE_REAL_MODE eligibility gate
# ---------------------------------------------------------------------------

def _voice_settings(real_mode: bool):
    """Context manager: patch voice_real_mode on the global lru-cached settings."""
    from unittest.mock import patch, MagicMock
    from app.core.config import get_settings
    real_s = get_settings()
    mock_s = MagicMock(wraps=real_s)
    mock_s.voice_real_mode = real_mode
    return patch("app.core.config.get_settings", return_value=mock_s)


def test_synthetic_mode_rejects_real_reference():
    with _voice_settings(False):
        with pytest.raises(VoiceEligibilityError, match="synthetic"):
            check_call_eligibility(
                purpose="information_request",
                reference="ACC-2026-001",
                case_status="awaiting_information",
                communication_preference="voice",
                contact_consent=True,
                is_synthetic=False,
            )


def test_synthetic_mode_accepts_synthetic_reference():
    with _voice_settings(False):
        check_call_eligibility(
            purpose="information_request",
            reference="ACC-TEST-001",
            case_status="awaiting_information",
            communication_preference="voice",
            contact_consent=True,
            is_synthetic=True,
        )


def test_real_mode_accepts_real_reference():
    with _voice_settings(True):
        check_call_eligibility(
            purpose="information_request",
            reference="ACC-2026-001",
            case_status="awaiting_information",
            communication_preference="voice",
            contact_consent=True,
            is_synthetic=False,
        )


def test_real_mode_still_enforces_consent():
    with _voice_settings(True):
        with pytest.raises(VoiceEligibilityError, match="consent"):
            check_call_eligibility(
                purpose="information_request",
                reference="ACC-2026-001",
                case_status="awaiting_information",
                communication_preference="voice",
                contact_consent=False,
                is_synthetic=False,
            )


def test_real_mode_still_enforces_communication_preference():
    with _voice_settings(True):
        with pytest.raises(VoiceEligibilityError, match="communication"):
            check_call_eligibility(
                purpose="information_request",
                reference="ACC-2026-001",
                case_status="awaiting_information",
                communication_preference="email",
                contact_consent=True,
                is_synthetic=False,
            )


# ---------------------------------------------------------------------------
# V5 — service-to-service JWT
# ---------------------------------------------------------------------------

def test_service_token_can_be_created_and_verified():
    from app.core.config import get_settings
    settings = get_settings()
    # Temporarily use a known secret for this test
    with patch.object(settings, "voice_service_secret", "test-service-secret-32charslongXXX"):
        token = create_service_token()
        assert token
        payload = verify_service_token(token)
        assert payload["sub"] == "voice-service"
        assert payload["scope"] == "voice.tools"


def test_service_token_rejected_with_wrong_secret():
    from jose import JWTError
    from app.core.config import get_settings
    settings = get_settings()
    with patch.object(settings, "voice_service_secret", "correct-secret-32charsXXXXXXXXX"):
        token = create_service_token()
    # Verify with a different secret — should raise
    with patch.object(settings, "voice_service_secret", "wrong-secret-32charslongXXXXXXX"):
        with pytest.raises(JWTError):
            verify_service_token(token)


def test_service_token_blocked_on_user_endpoints():
    """A service token must not be accepted on user auth endpoints."""
    # The service token uses voice_service_secret, not jwt_secret_key,
    # so the user auth dependency (which decodes with jwt_secret_key) must reject it.
    from app.core.config import get_settings
    settings = get_settings()
    with patch.object(settings, "voice_service_secret", "svc-secret-32charsXXXXXXXXXXXX"):
        svc_token = create_service_token()
    # Attempt to use it on the /me endpoint (user auth)
    from fastapi.testclient import TestClient
    client = TestClient(app)
    resp = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {svc_token}"})
    assert resp.status_code == 401


# ---------------------------------------------------------------------------
# V6 — OTP generation
# ---------------------------------------------------------------------------

def test_otp_generation_produces_six_digit_code():
    from app.api.routes.voice import generate_voice_otp
    otp, otp_hash = generate_voice_otp()
    assert len(otp) == 6
    assert otp.isdigit()
    assert len(otp_hash) == 64   # sha256 hex


def test_otp_hash_matches_plaintext():
    from app.api.routes.voice import generate_voice_otp
    otp, otp_hash = generate_voice_otp()
    expected = hashlib.sha256(otp.encode()).hexdigest()
    assert otp_hash == expected


def test_otp_calls_produce_different_codes():
    from app.api.routes.voice import generate_voice_otp
    codes = {generate_voice_otp()[0] for _ in range(10)}
    assert len(codes) > 1   # statistically guaranteed with 10 draws from 900k space


# ---------------------------------------------------------------------------
# V9 — public-status endpoint
# ---------------------------------------------------------------------------

@pytest_asyncio.fixture
async def status_client():
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async with factory() as db:
        roles = {}
        for rn in RoleName:
            r = Role(id=uuid.uuid4(), name=rn)
            db.add(r)
            roles[rn] = r
        await db.flush()
        user = User(
            id=uuid.uuid4(), email="v9@t.com", full_name="V9 User",
            password_hash=hash_password("Pass123!"),
            role_id=roles[RoleName.COMPLAINANT].id, is_active=True,
        )
        db.add(user)
        await db.flush()
        complaint = Complaint(
            id=uuid.uuid4(), reference="ACC-V9-001",
            title="V9 Test", description="Test",
            category="service",
            status=ComplaintStatus.AWAITING_INFORMATION,
            complainant_id=user.id,
            declaration_accepted=True, privacy_accepted=True,
            completeness_status="complete",
        )
        db.add(complaint)
        await db.flush()
        # Create voice call job with an OTP hash
        otp = "123456"
        otp_hash = hashlib.sha256(otp.encode()).hexdigest()
        job = VoiceCallJob(
            idempotency_key="test-v9-job",
            purpose="information_request",
            reference="ACC-V9-001",
            case_status="awaiting_information",
            communication_preference="voice",
            contact_consent=True,
            is_synthetic=True,       # SQLite test DB still has constraint; use synthetic
            status="queued",
            scheduled_at=__import__("datetime").datetime.now(__import__("datetime").timezone.utc),
            max_attempts=1,
            requested_by_id=user.id,
            verification_code_hash=otp_hash,
        )
        db.add(job)
        await db.commit()

    async def override():
        async with factory() as s:
            yield s

    app.dependency_overrides[get_db] = override
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield {"client": client}
    app.dependency_overrides.pop(get_db, None)
    await engine.dispose()


@pytest.mark.asyncio
async def test_public_status_returns_status_with_correct_otp(status_client):
    resp = await status_client["client"].get(
        "/api/v1/voice/public-status",
        params={"reference": "ACC-V9-001", "otp": "123456"},
    )
    assert resp.status_code == 200
    assert resp.json()["reference"] == "ACC-V9-001"
    assert resp.json()["status"] == "awaiting_information"


@pytest.mark.asyncio
async def test_public_status_rejects_wrong_otp(status_client):
    resp = await status_client["client"].get(
        "/api/v1/voice/public-status",
        params={"reference": "ACC-V9-001", "otp": "999999"},
    )
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_public_status_rejects_nonexistent_reference(status_client):
    # No job exists for this reference
    resp = await status_client["client"].get(
        "/api/v1/voice/public-status",
        params={"reference": "ACC-MISSING-999", "otp": "123456"},
    )
    # In dev mode (non-production): no hash stored → complaint lookup fails → 404
    assert resp.status_code in {403, 404}


@pytest.mark.asyncio
async def test_public_status_rejects_bad_otp_format(status_client):
    resp = await status_client["client"].get(
        "/api/v1/voice/public-status",
        params={"reference": "ACC-V9-001", "otp": "abc"},   # not 6 digits
    )
    assert resp.status_code == 400
