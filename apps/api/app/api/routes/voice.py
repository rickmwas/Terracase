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
