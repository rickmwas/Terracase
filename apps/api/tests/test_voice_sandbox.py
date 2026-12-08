import hashlib
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.models.models import VoiceCallJob, VoiceCallbackRequest, VoiceCallSession, VoiceWebhookEvent
from app.services.voice import (
    MockVoiceProvider,
    VoiceAuthorizationError,
    VoiceEligibilityError,
    VoiceIdempotencyConflict,
    VoiceOrchestrator,
    VoiceProviderUnsupported,
    VoiceProviderTransientError,
    WapzenVoiceProvider,
    check_call_eligibility,
    store_webhook_event,
)


WORK_HOURS = datetime(2026, 12, 8, 12, 0, tzinfo=timezone(timedelta(hours=3)))


class FlakyVoiceProvider(MockVoiceProvider):
    def __init__(self) -> None:
        super().__init__()
        self.fail_once = True

    async def start_call(self, request):
        if self.fail_once:
            self.fail_once = False
            raise VoiceProviderTransientError("Synthetic temporary provider failure")
        return await super().start_call(request)


async def create_job(db_session, provider=None, **overrides):
    values = {
        "idempotency_key": "voice-job-001",
        "purpose": "information_request",
        "reference": "ACC-TEST-0001",
        "case_status": "awaiting_information",
        "communication_preference": "voice",
        "contact_consent": True,
        "scheduled_at": WORK_HOURS,
    }
    values.update(overrides)
    orchestrator = VoiceOrchestrator(db_session, provider or MockVoiceProvider())
    job = await orchestrator.schedule_call(**values)
    return orchestrator, job


def test_call_eligibility_rejects_non_synthetic_and_unconsented_calls():
    with pytest.raises(VoiceEligibilityError, match="synthetic"):
        check_call_eligibility(
            purpose="callback",
            reference="ACC-REAL-0001",
            case_status="open",
            communication_preference="voice",
            contact_consent=True,
            is_synthetic=True,
        )
    with pytest.raises(VoiceEligibilityError, match="consent"):
        check_call_eligibility(
            purpose="callback",
            reference="ACC-TEST-0001",
            case_status="open",
            communication_preference="voice",
            contact_consent=False,
            is_synthetic=True,
        )
    with pytest.raises(VoiceEligibilityError, match="awaiting information"):
        check_call_eligibility(
            purpose="information_request",
            reference="ACC-TEST-0001",
            case_status="open",
            communication_preference="voice",
            contact_consent=True,
            is_synthetic=True,
        )


@pytest.mark.asyncio
async def test_wapzen_provider_fails_closed_for_all_provider_operations():
    provider = WapzenVoiceProvider()
    from app.services.voice import VoiceCallRequest

    with pytest.raises(VoiceProviderUnsupported):
        await provider.start_call(VoiceCallRequest("job", "callback", "ACC-TEST-0001", "key"))
    with pytest.raises(VoiceProviderUnsupported):
        await provider.transfer_call("provider-id", "transfer-key")
    with pytest.raises(VoiceProviderUnsupported):
        await provider.end_call("provider-id", "end-key")
    with pytest.raises(VoiceProviderUnsupported):
        await provider.verify_webhook({}, b"")


@pytest.mark.asyncio
async def test_schedule_is_idempotent_and_mock_dispatch_creates_synthetic_session(db_session):
    provider = MockVoiceProvider()
    orchestrator, job = await create_job(db_session, provider)
    same_job = await orchestrator.schedule_call(
        idempotency_key=job.idempotency_key,
        purpose=job.purpose,
        reference=job.reference,
        case_status=job.case_status,
        communication_preference=job.communication_preference,
        contact_consent=job.contact_consent,
        scheduled_at=WORK_HOURS,
    )
    assert same_job.id == job.id
    with pytest.raises(VoiceIdempotencyConflict):
        await orchestrator.schedule_call(
            idempotency_key=job.idempotency_key,
            purpose="callback",
            reference=job.reference,
            case_status=job.case_status,
            communication_preference=job.communication_preference,
            contact_consent=job.contact_consent,
        )

    session = await orchestrator.dispatch(job, now=WORK_HOURS)
    assert session.state == "connected"
    assert session.provider == "mock"
    assert job.status == "connected"
    assert provider.started[job.idempotency_key] == session.provider_call_id


@pytest.mark.asyncio
async def test_wapzen_dispatch_marks_job_unsupported_without_retry(db_session):
    orchestrator, job = await create_job(db_session, WapzenVoiceProvider())
    with pytest.raises(VoiceProviderUnsupported):
        await orchestrator.dispatch(job, now=WORK_HOURS)
    assert job.status == "unsupported"
    assert job.next_attempt_at is None
    assert job.attempts == 1


@pytest.mark.asyncio
async def test_scheduling_outside_calling_hours_waits_until_nairobi_business_hours(db_session):
    orchestrator, job = await create_job(db_session)
    late_evening = datetime(2026, 12, 8, 18, 0, tzinfo=timezone(timedelta(hours=3)))
    with pytest.raises(VoiceEligibilityError, match="calling hours"):
        await orchestrator.dispatch(job, now=late_evening)
    assert job.status == "retry_wait"
    assert job.next_attempt_at == datetime(2026, 12, 9, 6, 0, tzinfo=timezone.utc)


@pytest.mark.asyncio
async def test_transient_provider_failures_use_bounded_retry_schedule(db_session):
    provider = FlakyVoiceProvider()
    orchestrator, job = await create_job(db_session, provider)
    with pytest.raises(VoiceProviderTransientError):
        await orchestrator.dispatch(job, now=WORK_HOURS)
    assert job.status == "retry_wait"
    assert job.attempts == 1
    assert job.next_attempt_at == WORK_HOURS.astimezone(timezone.utc) + timedelta(seconds=30)

    session = await orchestrator.dispatch(job, now=job.next_attempt_at)
    assert session.state == "connected"
    assert job.status == "connected"
    assert job.attempts == 2


@pytest.mark.asyncio
async def test_tools_require_verification_and_replay_idempotently(db_session):
    orchestrator, job = await create_job(db_session)
    session = await orchestrator.dispatch(job, now=WORK_HOURS)
    session.verification_code_hash = hashlib.sha256(b"synthetic-code").hexdigest()

    with pytest.raises(VoiceAuthorizationError, match="verification"):
        await orchestrator.execute_tool(
            session,
            "get_test_case_status",
            {},
            "status-before-verify",
        )
    result = await orchestrator.execute_tool(
        session,
        "verify_contact",
        {"verification_code": "synthetic-code"},
        "verify-001",
    )
    assert result == {"verified": True}
    assert await orchestrator.execute_tool(
        session,
        "verify_contact",
        {"verification_code": "synthetic-code"},
        "verify-001",
    ) == result
    status_result = await orchestrator.execute_tool(
        session,
        "get_test_case_status",
        {},
        "status-001",
    )
    assert status_result == {
        "reference": "ACC-TEST-0001",
        "status": "awaiting_information",
        "synthetic": True,
    }
    with pytest.raises(VoiceIdempotencyConflict):
        await orchestrator.execute_tool(
            session,
            "get_test_case_status",
            {"different": "payload"},
            "status-001",
        )


@pytest.mark.asyncio
async def test_response_callback_transfer_and_end_tools_record_outcomes(db_session):
    provider = MockVoiceProvider()
    orchestrator, job = await create_job(db_session, provider)
    session = await orchestrator.dispatch(job, now=WORK_HOURS)
    session.verification_code_hash = hashlib.sha256(b"synthetic-code").hexdigest()
    await orchestrator.execute_tool(
        session,
        "verify_contact",
        {"verification_code": "synthetic-code"},
        "verify-002",
    )

    response = await orchestrator.execute_tool(
        session,
        "record_information_response",
        {"response": "Synthetic response"},
        "response-001",
    )
    assert response["recorded"] is True
    assert response["verified"] is False
    assert session.outcome == "information_response_recorded"
    callback = await orchestrator.execute_tool(
        session,
        "request_callback",
        {"preferred_window": "weekday morning", "reason": "Synthetic request"},
        "callback-001",
    )
    assert callback == {"callback_requested": True, "status": "open"}
    assert await db_session.scalar(select(VoiceCallbackRequest)) is not None

    transfer_result = await orchestrator.execute_tool(
        session,
        "request_human_transfer",
        {},
        "transfer-001",
    )
    assert transfer_result == {"transfer_requested": True}
    assert await orchestrator.execute_tool(
        session,
        "request_human_transfer",
        {},
        "transfer-001",
    ) == transfer_result
    assert provider.transferred == [session.provider_call_id]

    end_result = await orchestrator.execute_tool(session, "end_call", {}, "end-001")
    assert end_result == {"ended": True}
    assert session.state == "completed"
    assert job.status == "completed"
    assert provider.ended == [session.provider_call_id]


@pytest.mark.asyncio
async def test_webhook_events_deduplicate_and_apply_outcome_once(db_session):
    orchestrator, job = await create_job(db_session)
    session = await orchestrator.dispatch(job, now=WORK_HOURS)
    event, inserted = await store_webhook_event(
        db_session,
        provider="mock",
        event_id="event-no-answer-1",
        event_type="no_answer",
        payload={"synthetic": True},
        call_session_id=session.id,
        processed_at=WORK_HOURS,
    )
    assert inserted is True
    assert event.event_type == "no_answer"
    assert session.state == "failed"
    assert session.outcome == "no_answer"
    assert job.status == "retry_wait"
    retry_at = job.next_attempt_at

    duplicate, inserted = await store_webhook_event(
        db_session,
        provider="mock",
        event_id="event-no-answer-1",
        event_type="no_answer",
        payload={"synthetic": True},
        call_session_id=session.id,
        processed_at=WORK_HOURS + timedelta(seconds=20),
    )
    assert inserted is False
    assert duplicate.id == event.id
    assert job.next_attempt_at == retry_at
    assert await db_session.scalar(select(VoiceWebhookEvent)) is not None
    assert await db_session.scalar(select(VoiceCallJob)) == job
