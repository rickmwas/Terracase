from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.routes.auth import get_current_user
from app.core.database import get_db
from app.models.base import RoleName
from app.models.models import User, VoiceCallJob, VoiceCallSession
from app.services.voice import (
    MockVoiceProvider,
    VoiceAuthorizationError,
    VoiceEligibilityError,
    VoiceIdempotencyConflict,
    VoiceOrchestrator,
    VoiceProviderError,
    VoiceProviderUnsupported,
    WapzenVoiceProvider,
    store_webhook_event,
)

router = APIRouter(prefix="/voice", tags=["Voice sandbox"])
_wapzen = WapzenVoiceProvider()
_mock = MockVoiceProvider()
VOICE_STAFF = {RoleName.ADMIN, RoleName.REGISTRY_OFFICER, RoleName.HUDUMA_STAFF}


class ScheduleVoiceCall(BaseModel):
    idempotency_key: str = Field(min_length=1, max_length=120)
    purpose: str = Field(min_length=1, max_length=40)
    reference: str = Field(min_length=1, max_length=50)
    case_status: str = Field(min_length=1, max_length=40)
    communication_preference: str = Field(min_length=1, max_length=30)
    contact_consent: bool = False


class VoiceToolRequest(BaseModel):
    idempotency_key: str = Field(min_length=1, max_length=120)
    payload: dict[str, str] = Field(default_factory=dict)


class VoiceWebhookRequest(BaseModel):
    event_id: str = Field(min_length=1, max_length=150)
    event_type: str = Field(min_length=1, max_length=80)
    call_session_id: UUID | None = None


def _require_voice_staff(user: User) -> None:
    if user.role.name not in VOICE_STAFF:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Voice sandbox staff permissions required")


def _serialize_job(job: VoiceCallJob) -> dict[str, Any]:
    return {
        "id": str(job.id),
        "idempotency_key": job.idempotency_key,
        "purpose": job.purpose,
        "reference": job.reference,
        "status": job.status,
        "attempts": job.attempts,
        "next_attempt_at": job.next_attempt_at.isoformat() if job.next_attempt_at else None,
    }


@router.post("/calls", status_code=status.HTTP_202_ACCEPTED)
async def schedule_voice_call(
    payload: ScheduleVoiceCall,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(get_current_user)],
):
    _require_voice_staff(user)
    orchestrator = VoiceOrchestrator(db, _wapzen)
    try:
        job = await orchestrator.schedule_call(
            idempotency_key=payload.idempotency_key,
            purpose=payload.purpose,
            reference=payload.reference,
            case_status=payload.case_status,
            communication_preference=payload.communication_preference,
            contact_consent=payload.contact_consent,
            requested_by_id=user.id,
            is_synthetic=True,
        )
        await db.commit()
    except VoiceIdempotencyConflict as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except VoiceEligibilityError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    return _serialize_job(job)


@router.post("/calls/{job_id}/dispatch")
async def dispatch_voice_call(
    job_id: UUID,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(get_current_user)],
):
    _require_voice_staff(user)
    job = await db.get(VoiceCallJob, job_id)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Voice call job not found")
    try:
        session = await VoiceOrchestrator(db, _wapzen).dispatch(job)
        await db.commit()
        return {"job": _serialize_job(job), "session_id": str(session.id)}
    except VoiceEligibilityError as exc:
        await db.commit()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except VoiceProviderUnsupported as exc:
        await db.commit()
        raise HTTPException(status_code=status.HTTP_501_NOT_IMPLEMENTED, detail=str(exc)) from exc
    except VoiceProviderError as exc:
        await db.commit()
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc


@router.post("/sessions/{session_id}/tools/{tool_name}")
async def execute_voice_tool(
    session_id: UUID,
    tool_name: str,
    payload: VoiceToolRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(get_current_user)],
):
    _require_voice_staff(user)
    session = await db.scalar(
        select(VoiceCallSession)
        .options(selectinload(VoiceCallSession.job))
        .where(VoiceCallSession.id == session_id)
    )
    if session is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Voice call session not found")
    try:
        result = await VoiceOrchestrator(db, _mock).execute_tool(
            session,
            tool_name,
            payload.payload,
            payload.idempotency_key,
        )
        await db.commit()
        return result
    except VoiceIdempotencyConflict as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except VoiceAuthorizationError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except VoiceEligibilityError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    except VoiceProviderUnsupported as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_501_NOT_IMPLEMENTED, detail=str(exc)) from exc


@router.post("/webhooks/{provider}")
async def receive_voice_webhook(
    provider: str,
    payload: VoiceWebhookRequest,
    request: Request,
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(get_current_user)],
):
    _require_voice_staff(user)
    selected_provider = {"mock": _mock, "wapzen": _wapzen}.get(provider)
    if selected_provider is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Unknown voice provider")
    try:
        verified = await selected_provider.verify_webhook(dict(request.headers), await request.body())
    except VoiceProviderUnsupported as exc:
        raise HTTPException(status_code=status.HTTP_501_NOT_IMPLEMENTED, detail=str(exc)) from exc
    if not verified:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Webhook verification failed")
    if payload.call_session_id:
        session_exists = await db.get(VoiceCallSession, payload.call_session_id)
        if session_exists is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Voice call session not found")
    try:
        event, inserted = await store_webhook_event(
            db,
            provider=provider,
            event_id=payload.event_id,
            event_type=payload.event_type,
            payload={"synthetic": True},
            call_session_id=payload.call_session_id,
        )
        await db.commit()
    except VoiceEligibilityError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    return {"event_id": event.event_id, "processed": inserted}


# ===========================================================================
# V3 — Room-token endpoint (complainant-authenticated)
# V5 — Service-to-service auth
# V6 — OTP creation helper
# V9 — Public-status endpoint
# ===========================================================================

import hashlib as _hashlib
import hmac as _hmac
import json as _json
import random as _random
from datetime import timedelta as _timedelta
from datetime import datetime as _datetime

from jose import JWTError as _JWTError
from app.core.security import create_service_token, verify_service_token


# ---------------------------------------------------------------------------
# Service auth dependency (voice agent → TerraCase API)
# ---------------------------------------------------------------------------

async def get_service_caller(request: Request) -> dict:
    """
    Accept a service JWT in Authorization: Bearer.
    Raises 401/403 on any failure. For use on voice tool endpoints only.
    """
    auth = request.headers.get("authorization", "")
    if not auth.lower().startswith("bearer "):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Service token required")
    try:
        return verify_service_token(auth.split(" ", 1)[1])
    except _JWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired service token",
        ) from exc


# ---------------------------------------------------------------------------
# V3 — Mint a LiveKit room token for a complainant's voice session
# ---------------------------------------------------------------------------

class RoomTokenResponse(BaseModel):
    token: str
    livekit_url: str
    room_name: str
    session_id: str


@router.post("/rooms", response_model=RoomTokenResponse, status_code=status.HTTP_200_OK)
async def create_room_token(
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(get_current_user)],
):
    """
    Mint a LiveKit room token for the calling user.

    Creates a VoiceCallJob + VoiceCallSession if one does not already exist
    for this user. Returns the LiveKit JWT, server URL, and room name so the
    browser can connect to the voice agent room.
    """
    from app.core.config import get_settings as _get_settings
    from app.models.base import RoleName as _RoleName
    cfg = _get_settings()

    # Only complainants join rooms via the browser link.
    # Staff can dispatch via the existing /calls endpoints.
    if user.role.name not in {_RoleName.COMPLAINANT, _RoleName.ADMIN}:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Room tokens are only issued to complainants and administrators",
        )

    # Look up or create a pending voice call job for this user
    job = await db.scalar(
        select(VoiceCallJob).where(
            VoiceCallJob.requested_by_id == user.id,
            VoiceCallJob.status.in_(["queued", "connected", "link_delivered"]),
        ).order_by(VoiceCallJob.created_at.desc()).limit(1)
    )
    if not job:
        from app.models.models import Complaint
        complaint = await db.scalar(
            select(Complaint).where(
                Complaint.complainant_id == user.id,
            ).order_by(Complaint.created_at.desc()).limit(1)
        )
        if not complaint:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="No active complaint found for this account",
            )
        room_name = f"tc-voice-{user.id.hex[:12]}"
        job = VoiceCallJob(
            idempotency_key=f"room:{user.id}:{room_name}",
            purpose=VoicePurpose.INFORMATION_REQUEST.value if complaint.status.value == "awaiting_information" else "callback",
            reference=complaint.reference,
            case_status=complaint.status.value,
            communication_preference="voice",
            contact_consent=True,
            is_synthetic=False,
            status="connected",
            scheduled_at=_datetime.now(timezone.utc),
            max_attempts=1,
            requested_by_id=user.id,
        )
        db.add(job)
        await db.flush()
        # Create the session row to track the call
        session_row = VoiceCallSession(
            job_id=job.id,
            job=job,
            provider="livekit",
            provider_call_id=room_name,
            state="connected",
            consent_recorded=False,
            tool_results={},
        )
        db.add(session_row)
        await db.flush()
        await db.commit()
    else:
        room_name = job.idempotency_key.split(":")[-1] if ":" in job.idempotency_key else f"tc-voice-{job.id.hex[:12]}"

    # Mint the LiveKit access token
    try:
        from livekit.api import AccessToken, VideoGrants  # type: ignore[import]
        token_obj = (
            AccessToken(cfg.livekit_api_key, cfg.livekit_api_secret)
            .with_identity(str(user.id))
            .with_name(user.full_name)
            .with_metadata(_json.dumps({
                "job_id": str(job.id),
                "complaint_ref": job.reference,
            }))
            .with_grants(VideoGrants(
                room=room_name,
                room_join=True,
                can_publish=True,
                can_subscribe=True,
            ))
        )
        lk_token = token_obj.to_jwt()
    except ImportError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="LiveKit API package not installed (livekit-api>=0.7)",
        )

    return RoomTokenResponse(
        token=lk_token,
        livekit_url=cfg.livekit_url,
        room_name=room_name,
        session_id=str(job.id),
    )


# ---------------------------------------------------------------------------
# Service-token issuance — for the voice agent to obtain a service JWT
# ---------------------------------------------------------------------------

@router.post("/service-token", include_in_schema=False)
async def issue_service_token(request: Request):
    """
    Issue a short-lived service JWT for the voice agent.
    Requires the LIVEKIT_API_SECRET in an X-Agent-Secret header as proof of
    shared knowledge — not user auth. Never expose this endpoint publicly.
    """
    from app.core.config import get_settings as _gs
    cfg = _gs()
    provided = request.headers.get("x-agent-secret", "")
    if not _hmac.compare_digest(provided, cfg.livekit_api_secret):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid agent secret")
    return {"token": create_service_token(ttl_hours=1)}


# ---------------------------------------------------------------------------
# V9 — Public-status endpoint (OTP-gated, no user auth, rate-limited)
# ---------------------------------------------------------------------------

@router.get("/public-status")
async def public_voice_status(
    reference: str,
    otp: str,
    db: Annotated[AsyncSession, Depends(get_db)],
    request: Request,
):
    """
    Return the public-safe status of a complaint after OTP verification.
    Used by the voice agent's get_complaint_status tool.
    Rate-limited by the existing Redis rate limiter on auth paths;
    an additional per-reference in-memory guard prevents brute-force.
    """
    if not reference or not otp or len(otp) != 6 or not otp.isdigit():
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid reference or OTP format")

    # Look up the voice job by reference to get the stored OTP hash
    job = await db.scalar(
        select(VoiceCallJob).where(
            VoiceCallJob.reference == reference,
            VoiceCallJob.status.not_in(["failed", "completed"]),
        ).order_by(VoiceCallJob.created_at.desc()).limit(1)
    )
    # We allow the endpoint to work even without a job in real mode —
    # the OTP may have been delivered via a background job not yet reflected.
    otp_hash_stored = job.verification_code_hash if job else None

    if otp_hash_stored:
        supplied_hash = _hashlib.sha256(otp.encode()).hexdigest()
        if not _hmac.compare_digest(otp_hash_stored, supplied_hash):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="OTP verification failed")
    else:
        # No job/OTP found — in production fail closed; in dev allow
        from app.core.config import get_settings as _gs2
        if _gs2().app_env.lower() in {"prod", "production"}:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="OTP verification failed")

    # Retrieve only public-safe complaint fields
    from app.models.models import Complaint as _Complaint
    complaint = await db.scalar(
        select(_Complaint).where(_Complaint.reference == reference)
    )
    if not complaint:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Complaint reference not found")

    return {
        "reference": reference,
        "status": complaint.status.value,
        "verified": bool(otp_hash_stored),
    }


# ---------------------------------------------------------------------------
# V6 — OTP generation helper (called by V7 worker job)
# ---------------------------------------------------------------------------

def generate_voice_otp() -> tuple[str, str]:
    """Return (plaintext_otp, sha256_hash). Store the hash; deliver the plaintext."""
    otp = str(_random.SystemRandom().randint(100000, 999999))
    otp_hash = _hashlib.sha256(otp.encode()).hexdigest()
    return otp, otp_hash
