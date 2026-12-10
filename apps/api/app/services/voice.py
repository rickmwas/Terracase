"""Provider-independent voice call orchestration for the synthetic sandbox."""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from enum import Enum
from typing import Protocol
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.models import (
    ADRReferral,
    AuditLog,
    AdvocateCaseAccess,
    Case,
    CaseAssignment,
    Complaint,
    VoiceCallJob,
    VoiceCallSession,
    VoiceCallbackRequest,
    VoiceToolExecution,
    VoiceWebhookEvent,
)


NAIROBI = ZoneInfo("Africa/Nairobi")
SYNTHETIC_REFERENCE_PREFIX = "ACC-TEST-"


class VoicePurpose(str, Enum):
    INFORMATION_REQUEST = "information_request"
    ATTENDANCE_REMINDER = "attendance_reminder"
    CALLBACK = "callback"


class VoiceTool(str, Enum):
    VERIFY_CONTACT = "verify_contact"
    GET_TEST_CASE_STATUS = "get_test_case_status"
    RECORD_INFORMATION_RESPONSE = "record_information_response"
    RECORD_ATTENDANCE_RESPONSE = "record_attendance_response"
    REQUEST_CALLBACK = "request_callback"
    REQUEST_HUMAN_TRANSFER = "request_human_transfer"
    END_CALL = "end_call"


class VoiceProviderError(Exception):
    """Base provider error, with retryability explicit for the scheduler."""

    retryable = False


class VoiceProviderUnsupported(VoiceProviderError):
    """Raised when a provider capability is not officially verified."""


class VoiceProviderTransientError(VoiceProviderError):
    retryable = True


class VoiceAuthorizationError(Exception):
    pass


class VoiceEligibilityError(Exception):
    pass


class VoiceIdempotencyConflict(Exception):
    pass


@dataclass(frozen=True)
class VoiceCallRequest:
    job_id: str
    purpose: str
    synthetic_reference: str
    idempotency_key: str


@dataclass(frozen=True)
class VoiceCallResult:
    provider_call_id: str


class VoiceProvider(Protocol):
    name: str

    async def start_call(self, request: VoiceCallRequest) -> VoiceCallResult: ...

    async def transfer_call(self, provider_call_id: str, idempotency_key: str) -> None: ...

    async def end_call(self, provider_call_id: str, idempotency_key: str) -> None: ...

    async def verify_webhook(self, headers: dict[str, str], body: bytes) -> bool: ...


class WapzenVoiceProvider:
    """Disabled adapter until official Wapzen API and security capabilities are verified."""

    name = "wapzen"

    @staticmethod
    def _unsupported(capability: str) -> VoiceProviderUnsupported:
        return VoiceProviderUnsupported(f"Wapzen {capability} is not officially verified")

    async def start_call(self, request: VoiceCallRequest) -> VoiceCallResult:
        raise self._unsupported("call origination")

    async def transfer_call(self, provider_call_id: str, idempotency_key: str) -> None:
        raise self._unsupported("call transfer")

    async def end_call(self, provider_call_id: str, idempotency_key: str) -> None:
        raise self._unsupported("call termination")

    async def verify_webhook(self, headers: dict[str, str], body: bytes) -> bool:
        raise self._unsupported("webhook verification")


class MockVoiceProvider:
    """Deterministic provider for synthetic tests only."""

    name = "mock"

    def __init__(self) -> None:
        self.started: dict[str, str] = {}
        self.transferred: list[str] = []
        self.ended: list[str] = []
        self._transfer_keys: set[str] = set()
        self._end_keys: set[str] = set()

    async def start_call(self, request: VoiceCallRequest) -> VoiceCallResult:
        call_id = self.started.setdefault(request.idempotency_key, f"mock-{request.job_id}")
        return VoiceCallResult(provider_call_id=call_id)

    async def transfer_call(self, provider_call_id: str, idempotency_key: str) -> None:
        if idempotency_key not in self._transfer_keys:
            self._transfer_keys.add(idempotency_key)
            self.transferred.append(provider_call_id)

    async def end_call(self, provider_call_id: str, idempotency_key: str) -> None:
        if idempotency_key not in self._end_keys:
            self._end_keys.add(idempotency_key)
            self.ended.append(provider_call_id)

    async def verify_webhook(self, headers: dict[str, str], body: bytes) -> bool:
        return headers.get("x-terracase-synthetic") == "true"


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _within_calling_hours(value: datetime) -> bool:
    local = _utc(value).astimezone(NAIROBI)
    return local.weekday() < 5 and 9 <= local.hour < 17


def _next_calling_time(value: datetime) -> datetime:
    local = _utc(value).astimezone(NAIROBI)
    day = local.date()
    while True:
        day += timedelta(days=1)
        if day.weekday() < 5:
            return datetime.combine(day, time(9), tzinfo=NAIROBI).astimezone(timezone.utc)


def check_call_eligibility(
    *,
    purpose: str,
    reference: str,
    case_status: str,
    communication_preference: str,
    contact_consent: bool,
    is_synthetic: bool,
) -> None:
    from app.core.config import get_settings
    config = get_settings()

    if not config.voice_real_mode:
        # Synthetic-only sandbox — used in CI and test mode
        if not is_synthetic or not reference.startswith(SYNTHETIC_REFERENCE_PREFIX):
            raise VoiceEligibilityError("Voice sandbox accepts synthetic test references only")
    # In real mode: any reference is accepted; identity is verified by room
    # token (V3) and OTP (V6) at call time, not at scheduling time.

    try:
        selected_purpose = VoicePurpose(purpose)
    except ValueError as exc:
        raise VoiceEligibilityError("Unsupported voice call purpose") from exc
    if communication_preference.lower() not in {"voice", "phone", "call"}:
        raise VoiceEligibilityError("The contact has not selected voice communication")
    if not contact_consent:
        raise VoiceEligibilityError("Voice contact consent is required")
    state = case_status.lower()
    if selected_purpose is VoicePurpose.INFORMATION_REQUEST and state not in {
        "awaiting_information",
        "incomplete",
    }:
        raise VoiceEligibilityError("Information calls require an awaiting information case")
    if selected_purpose is VoicePurpose.ATTENDANCE_REMINDER and state not in {"adr", "scheduled"}:
        raise VoiceEligibilityError("Attendance reminders require a scheduled ADR case")


def _retry_delay(attempt: int) -> timedelta:
    return timedelta(seconds=min(300, 30 * (2 ** max(0, attempt - 1))))


class VoiceOrchestrator:
    def __init__(self, db: AsyncSession, provider: VoiceProvider) -> None:
        self.db = db
        self.provider = provider

    async def schedule_call(
        self,
        *,
        idempotency_key: str,
        purpose: str,
        reference: str,
        case_status: str,
        communication_preference: str,
        contact_consent: bool,
        scheduled_at: datetime | None = None,
        requested_by_id: uuid.UUID | None = None,
        is_synthetic: bool = True,
        max_attempts: int = 3,
    ) -> VoiceCallJob:
        check_call_eligibility(
            purpose=purpose,
            reference=reference,
            case_status=case_status,
            communication_preference=communication_preference,
            contact_consent=contact_consent,
            is_synthetic=is_synthetic,
        )
        if not idempotency_key or len(idempotency_key) > 120:
            raise VoiceEligibilityError("A valid idempotency key is required")
        existing = await self.db.scalar(
            select(VoiceCallJob).where(VoiceCallJob.idempotency_key == idempotency_key)
        )
        if existing:
            same_payload = (
                existing.purpose == purpose
                and existing.reference == reference
                and existing.case_status == case_status
                and existing.communication_preference == communication_preference
                and existing.contact_consent == contact_consent
            )
            if not same_payload:
                raise VoiceIdempotencyConflict("Idempotency key was already used for a different call")
            return existing
        job = VoiceCallJob(
            idempotency_key=idempotency_key,
            purpose=purpose,
            reference=reference,
            case_status=case_status,
            communication_preference=communication_preference,
            contact_consent=contact_consent,
            is_synthetic=is_synthetic,
            status="queued",
            scheduled_at=_utc(scheduled_at or datetime.now(timezone.utc)),
            next_attempt_at=None,
            max_attempts=max_attempts,
            requested_by_id=requested_by_id,
        )
        self.db.add(job)
        await self.db.flush()
        return job

    async def dispatch(self, job: VoiceCallJob, *, now: datetime | None = None) -> VoiceCallSession:
        current_time = _utc(now or datetime.now(timezone.utc))
        if job.status not in {"queued", "retry_wait"}:
            raise VoiceEligibilityError("Call job is not dispatchable")
        if current_time < _utc(job.scheduled_at):
            raise VoiceEligibilityError("Call is not due yet")
        if job.next_attempt_at and current_time < _utc(job.next_attempt_at):
            raise VoiceEligibilityError("Call retry is not due yet")
        check_call_eligibility(
            purpose=job.purpose,
            reference=job.reference,
            case_status=job.case_status,
            communication_preference=job.communication_preference,
            contact_consent=job.contact_consent,
            is_synthetic=job.is_synthetic,
        )
        if not _within_calling_hours(current_time):
            job.status = "retry_wait"
            job.next_attempt_at = _next_calling_time(current_time)
            job.eligibility_reason = "Outside Africa/Nairobi weekday calling hours"
            await self.db.flush()
            raise VoiceEligibilityError(job.eligibility_reason)

        job.status = "dispatching"
        job.attempts += 1
        await self.db.flush()
        try:
            result = await self.provider.start_call(
                VoiceCallRequest(
                    job_id=str(job.id),
                    purpose=job.purpose,
                    synthetic_reference=job.reference,
                    idempotency_key=job.idempotency_key,
                )
            )
        except VoiceProviderUnsupported as exc:
            job.status = "unsupported"
            job.eligibility_reason = str(exc)
            job.next_attempt_at = None
            await self.db.flush()
            raise
        except VoiceProviderError as exc:
            job.eligibility_reason = str(exc)[:255]
            if exc.retryable and job.attempts < job.max_attempts:
                job.status = "retry_wait"
                job.next_attempt_at = current_time + _retry_delay(job.attempts)
            else:
                job.status = "failed"
                job.next_attempt_at = None
            await self.db.flush()
            raise

        session = VoiceCallSession(
            job_id=job.id,
            job=job,
            provider=self.provider.name,
            provider_call_id=result.provider_call_id,
            state="connected",
            consent_recorded=job.contact_consent,
            tool_results={},
        )
        job.status = "connected"
        job.next_attempt_at = None
        self.db.add(session)
        # V8 — audit: call started
        self.db.add(AuditLog(
            actor_id=job.requested_by_id,
            action="voice_call_started",
            resource_type="voice_call_session",
            resource_id=str(session.id) if session.id else None,
        ))
        await self.db.flush()
        return session

    async def execute_tool(
        self,
        session: VoiceCallSession,
        tool_name: str,
        payload: dict[str, str],
        idempotency_key: str,
    ) -> dict[str, object]:
        try:
            tool = VoiceTool(tool_name)
        except ValueError as exc:
            raise VoiceEligibilityError("Unknown voice tool") from exc
        if not session.job.is_synthetic or not session.job.reference.startswith(SYNTHETIC_REFERENCE_PREFIX):
            raise VoiceAuthorizationError("Voice tools are restricted to synthetic call sessions")
        if session.state in {"completed", "failed"}:
            raise VoiceEligibilityError("Call session is already closed")
        if not idempotency_key or len(idempotency_key) > 120:
            raise VoiceEligibilityError("A valid tool idempotency key is required")
        request_hash = hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        existing = await self.db.scalar(
            select(VoiceToolExecution).where(
                VoiceToolExecution.call_session_id == session.id,
                VoiceToolExecution.idempotency_key == idempotency_key,
            )
        )
        if existing:
            if existing.tool_name != tool.value or existing.request_hash != request_hash:
                raise VoiceIdempotencyConflict("Tool idempotency key was already used for a different request")
            if existing.status != "completed" or existing.result_json is None:
                raise VoiceIdempotencyConflict("Tool request with this idempotency key is still in progress")
            return existing.result_json
        execution = VoiceToolExecution(
            call_session_id=session.id,
            tool_name=tool.value,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            status="pending",
        )
        try:
            async with self.db.begin_nested():
                self.db.add(execution)
                await self.db.flush()
        except IntegrityError:
            existing = await self.db.scalar(
                select(VoiceToolExecution).where(
                    VoiceToolExecution.call_session_id == session.id,
                    VoiceToolExecution.idempotency_key == idempotency_key,
                )
            )
            if (
                existing
                and existing.tool_name == tool.value
                and existing.request_hash == request_hash
                and existing.status == "completed"
                and existing.result_json is not None
            ):
                return existing.result_json
            raise VoiceIdempotencyConflict("Tool request with this idempotency key is already in progress")
        result: dict[str, object]
        if tool is VoiceTool.VERIFY_CONTACT:
            expected_hash = session.verification_code_hash or ""
            supplied_hash = hashlib.sha256(payload.get("verification_code", "").encode()).hexdigest()
            if not expected_hash or not hmac.compare_digest(expected_hash, supplied_hash):
                raise VoiceAuthorizationError("Contact verification failed")
            session.verified_at = datetime.now(timezone.utc)
            result = {"verified": True}
        elif tool is VoiceTool.GET_TEST_CASE_STATUS:
            self._require_verified(session)
            result = {
                "reference": session.job.reference,
                "status": session.job.case_status,
                "synthetic": True,
            }
        elif tool in {VoiceTool.RECORD_INFORMATION_RESPONSE, VoiceTool.RECORD_ATTENDANCE_RESPONSE}:
            self._require_verified(session)
            text = payload.get("response", "").strip()
            if not text or len(text) > 2000:
                raise VoiceEligibilityError("Response must contain 1 to 2000 characters")
            result = {"recorded": True, "verified": False}
            session.outcome = "information_response_recorded" if tool is VoiceTool.RECORD_INFORMATION_RESPONSE else "attendance_response_recorded"
            result = {"recorded": True, "verified": False, "response": text}
        elif tool is VoiceTool.REQUEST_CALLBACK:
            window = payload.get("preferred_window", "").strip()
            reason = payload.get("reason", "Caller requested a callback").strip()
            if not window or len(window) > 80 or not reason or len(reason) > 255:
                raise VoiceEligibilityError("A valid callback window and reason are required")
            callback = VoiceCallbackRequest(
                call_session_id=session.id,
                reference=session.job.reference,
                preferred_window=window,
                reason=reason,
                is_synthetic=True,
                status="open",
            )
            self.db.add(callback)
            result = {"callback_requested": True, "status": "open"}
        elif tool is VoiceTool.REQUEST_HUMAN_TRANSFER:
            if not session.provider_call_id:
                raise VoiceProviderUnsupported("No provider call is available for transfer")
            provider_key = f"{session.id}:{idempotency_key}"
            await self.provider.transfer_call(session.provider_call_id, provider_key)
            session.state = "transfer_requested"
            session.outcome = "human_transfer_requested"
            result = {"transfer_requested": True}
        else:
            if session.provider_call_id:
                provider_key = f"{session.id}:{idempotency_key}"
                await self.provider.end_call(session.provider_call_id, provider_key)
            session.state = "completed"
            session.ended_at = datetime.now(timezone.utc)
            session.outcome = session.outcome or "caller_ended"
            session.job.status = "completed"
            # V8 — audit: call completed + compute duration
            if session.ended_at and hasattr(session, "created_at") and session.created_at:
                duration = int((session.ended_at - session.created_at).total_seconds())
                if hasattr(session, "duration_seconds"):
                    session.duration_seconds = duration
            self.db.add(AuditLog(
                actor_id=session.job.requested_by_id,
                action="voice_call_completed",
                resource_type="voice_call_session",
                resource_id=str(session.id),
            ))
            result = {"ended": True}

        session.tool_results = {**session.tool_results, tool.value: result}
        execution.status = "completed"
        execution.result_json = result
        await self.db.flush()
        return result

    @staticmethod
    def _require_verified(session: VoiceCallSession) -> None:
        if session.verified_at is None:
            raise VoiceAuthorizationError("Caller verification is required")


async def store_webhook_event(
    db: AsyncSession,
    *,
    provider: str,
    event_id: str,
    event_type: str,
    payload: dict[str, object],
    call_session_id: uuid.UUID | None = None,
    processed_at: datetime | None = None,
) -> tuple[VoiceWebhookEvent, bool]:
    if not provider or not event_id or not event_type or len(event_id) > 150:
        raise VoiceEligibilityError("Webhook event identity is invalid")
    if event_type not in {"ringing", "answered", "completed", "failed", "no_answer", "transfer_requested"}:
        raise VoiceEligibilityError("Unsupported voice webhook event type")
    session = None
    job = None
    if call_session_id:
        session = await db.get(VoiceCallSession, call_session_id)
        if session is None:
            raise VoiceEligibilityError("Voice call session does not exist")
        if session.provider != provider:
            raise VoiceEligibilityError("Webhook provider does not match the call session")
        job = await db.get(VoiceCallJob, session.job_id)
    try:
        async with db.begin_nested():
            event = VoiceWebhookEvent(
                provider=provider,
                event_id=event_id,
                event_type=event_type,
                payload_json=payload,
                call_session_id=call_session_id,
                processed_at=_utc(processed_at or datetime.now(timezone.utc)),
                is_synthetic=True,
            )
            db.add(event)
            await db.flush()
        if session and job:
            current_time = _utc(processed_at or datetime.now(timezone.utc))
            if event_type == "answered":
                session.state = "connected"
            elif event_type == "transfer_requested":
                session.state = "transfer_requested"
                session.outcome = "human_transfer_requested"
            elif event_type == "completed":
                session.state = "completed"
                session.outcome = "completed"
                session.ended_at = current_time
                job.status = "completed"
                job.next_attempt_at = None
            elif event_type in {"failed", "no_answer"}:
                session.state = "failed"
                session.outcome = event_type
                session.ended_at = current_time
                if job.attempts < job.max_attempts:
                    job.status = "retry_wait"
                    job.next_attempt_at = current_time + _retry_delay(job.attempts)
                else:
                    job.status = "failed"
                    job.next_attempt_at = None
            await db.flush()
        return event, True
    except IntegrityError:
        existing = await db.scalar(
            select(VoiceWebhookEvent).where(
                VoiceWebhookEvent.provider == provider,
                VoiceWebhookEvent.event_id == event_id,
            )
        )
        if existing is None:
            raise
        return existing, False
