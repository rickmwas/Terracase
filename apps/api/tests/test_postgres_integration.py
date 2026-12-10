import asyncio
import os
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api.routes.auth import get_current_user
from app.core.config import get_settings
from app.core.database import get_db
from app.main import app
from app.models.base import RoleName
from app.models.models import (
    ADRReferral,
    AdvocateCaseAccess,
    Case,
    CaseAssignment,
    CaseAssignmentHistory,
    CaseStatus,
    Complaint,
    ComplaintStatus,
    FinancialObligation,
    Role,
    SettlementAgreement,
    User,
)

pytestmark = [pytest.mark.postgres, pytest.mark.asyncio]


def _postgres_url() -> str:
    url = os.getenv("POSTGRES_TEST_DATABASE_URL") or os.getenv("DATABASE_URL") or get_settings().database_url
    return url


@pytest_asyncio.fixture
async def pg_session_factory():
    url = _postgres_url()
    if not url.startswith("postgresql"):
        if os.getenv("REQUIRE_POSTGRES_TESTS") == "1":
            pytest.fail(f"REQUIRE_POSTGRES_TESTS=1 but non-PostgreSQL URL configured: {url}")
        pytest.skip("PostgreSQL URL not configured")

    engine = create_async_engine(url, pool_pre_ping=True)
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as exc:
        await engine.dispose()
        if os.getenv("REQUIRE_POSTGRES_TESTS") == "1":
            pytest.fail(f"PostgreSQL is required for integration tests but unreachable: {exc}")
        pytest.skip(f"PostgreSQL unavailable: {exc}")

    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    # Clean tables before each test in reverse dependency order
    async with factory() as session:
        async with session.begin():
            await session.execute(
                text(
                    "TRUNCATE TABLE "
                    "reconciliation_records, financial_transactions, instalments, financial_obligations, "
                    "settlement_agreements, adr_sessions, adr_referrals, audio_briefings, case_briefings, "
                    "advocate_responses, advocate_case_access, evidence_observations, investigation_findings, "
                    "interview_records, investigation_notes, "
                    "case_tasks, case_status_history, case_assignment_history, case_assignments, "
                    "case_activities, document_processing_jobs, documents, complaint_ai_triage, "
                    "complaint_status_history, complaint_responses, complaint_information_requests, "
                    "complaint_assessments, cases, complaints, notifications, audit_logs, "
                    "password_reset_tokens, auth_sessions, background_jobs, users "
                    "RESTART IDENTITY CASCADE"
                )
            )
            for role_name in RoleName:
                existing = await session.scalar(select(Role).where(Role.name == role_name))
                if existing is None:
                    session.add(Role(name=role_name, description=role_name.value))

    yield factory
    await engine.dispose()


async def _create_user(session: AsyncSession, role_name: RoleName) -> User:
    role = await session.scalar(select(Role).where(Role.name == role_name))
    assert role is not None
    user = User(
        email=f"{role_name.value}-{uuid4().hex[:10]}@pg-test.local",
        full_name=f"PG {role_name.value}",
        password_hash="not-used",
        role_id=role.id,
        is_active=True,
    )
    session.add(user)
    await session.flush()
    user.role = role
    return user


async def _create_case(session: AsyncSession, complainant: User) -> Case:
    complaint = Complaint(
        reference=f"ACC-PG-{uuid4().hex[:10]}",
        title="PostgreSQL integration test complaint",
        description="Detailed complaint description for PostgreSQL concurrency verification.",
        category="service",
        status=ComplaintStatus.CASE_REGISTERED,
        complainant_id=complainant.id,
        declaration_accepted=True,
        privacy_accepted=True,
    )
    session.add(complaint)
    await session.flush()
    case = Case(
        reference=f"CASE-PG-{uuid4().hex[:10]}",
        complaint_id=complaint.id,
        status=CaseStatus.OPEN,
        category=complaint.category,
    )
    session.add(case)
    await session.flush()
    return case


async def test_pg_assignment_partial_unique_index_enforced(pg_session_factory):
    async with pg_session_factory() as session:
        async with session.begin():
            complainant = await _create_user(session, RoleName.COMPLAINANT)
            inv1 = await _create_user(session, RoleName.INVESTIGATOR)
            inv2 = await _create_user(session, RoleName.INVESTIGATOR)
            case = await _create_case(session, complainant)
            # Historical inactive assignments are allowed
            session.add(
                CaseAssignment(
                    case_id=case.id,
                    user_id=inv1.id,
                    role_at_assignment=RoleName.INVESTIGATOR,
                    active=False,
                )
            )
            session.add(
                CaseAssignment(
                    case_id=case.id,
                    user_id=inv2.id,
                    role_at_assignment=RoleName.INVESTIGATOR,
                    active=True,
                )
            )

    async with pg_session_factory() as session:
        with pytest.raises(IntegrityError):
            async with session.begin():
                inv3 = await _create_user(session, RoleName.INVESTIGATOR)
                session.add(
                    CaseAssignment(
                        case_id=case.id,
                        user_id=inv3.id,
                        role_at_assignment=RoleName.INVESTIGATOR,
                        active=True,
                    )
                )


async def test_pg_concurrent_case_assignments_preserve_single_active_and_history(pg_session_factory):
    async with pg_session_factory() as session:
        async with session.begin():
            registry = await _create_user(session, RoleName.REGISTRY_OFFICER)
            complainant = await _create_user(session, RoleName.COMPLAINANT)
            inv1 = await _create_user(session, RoleName.INVESTIGATOR)
            inv2 = await _create_user(session, RoleName.INVESTIGATOR)
            case = await _create_case(session, complainant)

    async def override_db():
        async with pg_session_factory() as session:
            yield session

    async def override_user():
        return registry

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = override_user
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            url = f"/api/v1/cases/{case.id}/assignments"
            resp1, resp2 = await asyncio.gather(
                client.post(url, json={"user_id": str(inv1.id), "reason": "Concurrent assign 1"}),
                client.post(url, json={"user_id": str(inv2.id), "reason": "Concurrent assign 2"}),
            )
    finally:
        app.dependency_overrides.clear()

    assert {resp1.status_code, resp2.status_code} <= {201, 409}
    assert 201 in {resp1.status_code, resp2.status_code}

    async with pg_session_factory() as session:
        active_rows = list(
            await session.scalars(
                select(CaseAssignment).where(CaseAssignment.case_id == case.id, CaseAssignment.active.is_(True))
            )
        )
        all_rows = list(
            await session.scalars(select(CaseAssignment).where(CaseAssignment.case_id == case.id))
        )
        history_rows = list(
            await session.scalars(select(CaseAssignmentHistory).where(CaseAssignmentHistory.case_id == case.id))
        )
        assert len(active_rows) == 1
        assert len(all_rows) >= 1
        assert len(history_rows) >= 1


async def test_pg_settlement_partial_unique_index_enforced(pg_session_factory):
    async with pg_session_factory() as session:
        async with session.begin():
            complainant = await _create_user(session, RoleName.COMPLAINANT)
            adr_officer = await _create_user(session, RoleName.ADR_OFFICER)
            case = await _create_case(session, complainant)
            referral = ADRReferral(
                case_id=case.id,
                referred_by_id=adr_officer.id,
                assigned_officer_id=adr_officer.id,
                eligibility_reason="Eligible for mediation",
                status="in_progress",
            )
            session.add(referral)
            await session.flush()
            # Historical non-accepted statuses are allowed alongside one accepted agreement
            for historical_status in ("rejected", "withdrawn", "expired"):
                session.add(
                    SettlementAgreement(
                        referral_id=referral.id,
                        created_by_id=adr_officer.id,
                        amount=Decimal("1000.00"),
                        currency="KES",
                        terms=f"Historical {historical_status} terms",
                        status=historical_status,
                    )
                )
            session.add(
                SettlementAgreement(
                    referral_id=referral.id,
                    created_by_id=adr_officer.id,
                    amount=Decimal("2500.00"),
                    currency="KES",
                    terms="Accepted settlement terms",
                    status="accepted",
                    complainant_accepted=True,
                    advocate_accepted=True,
                )
            )

    async with pg_session_factory() as session:
        with pytest.raises(IntegrityError):
            async with session.begin():
                session.add(
                    SettlementAgreement(
                        referral_id=referral.id,
                        created_by_id=adr_officer.id,
                        amount=Decimal("3000.00"),
                        currency="KES",
                        terms="Duplicate accepted terms",
                        status="accepted",
                        complainant_accepted=True,
                        advocate_accepted=True,
                    )
                )


async def test_pg_concurrent_settlement_acceptance_returns_conflict(pg_session_factory):
    async with pg_session_factory() as session:
        async with session.begin():
            complainant = await _create_user(session, RoleName.COMPLAINANT)
            advocate = await _create_user(session, RoleName.ADVOCATE)
            adr_officer = await _create_user(session, RoleName.ADR_OFFICER)
            case = await _create_case(session, complainant)
            case.status = CaseStatus.ADR
            session.add(
                AdvocateCaseAccess(
                    case_id=case.id,
                    user_id=advocate.id,
                    granted_by_id=adr_officer.id,
                    active=True,
                )
            )
            referral = ADRReferral(
                case_id=case.id,
                referred_by_id=adr_officer.id,
                assigned_officer_id=adr_officer.id,
                eligibility_reason="Suitable for ADR settlement",
                status="in_progress",
            )
            session.add(referral)
            await session.flush()
            agreement_a = SettlementAgreement(
                referral_id=referral.id,
                created_by_id=adr_officer.id,
                amount=Decimal("5000.00"),
                currency="KES",
                terms="Option A settlement terms",
                status="proposed",
                complainant_accepted=True,
                advocate_accepted=False,
            )
            agreement_b = SettlementAgreement(
                referral_id=referral.id,
                created_by_id=adr_officer.id,
                amount=Decimal("6000.00"),
                currency="KES",
                terms="Option B settlement terms",
                status="proposed",
                complainant_accepted=True,
                advocate_accepted=False,
            )
            session.add_all([agreement_a, agreement_b])

    async def override_db():
        async with pg_session_factory() as session:
            yield session

    async def override_user():
        return advocate

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = override_user
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            resp_a, resp_b = await asyncio.gather(
                client.post(f"/api/v1/adr/agreements/{agreement_a.id}/consent"),
                client.post(f"/api/v1/adr/agreements/{agreement_b.id}/consent"),
            )
    finally:
        app.dependency_overrides.clear()

    statuses = sorted([resp_a.status_code, resp_b.status_code])
    assert statuses == [200, 409]

    async with pg_session_factory() as session:
        accepted = list(
            await session.scalars(
                select(SettlementAgreement).where(
                    SettlementAgreement.referral_id == referral.id,
                    SettlementAgreement.status == "accepted",
                )
            )
        )
        all_agreements = list(
            await session.scalars(
                select(SettlementAgreement).where(SettlementAgreement.referral_id == referral.id)
            )
        )
        obligations = list(
            await session.scalars(
                select(FinancialObligation).where(FinancialObligation.case_id == case.id)
            )
        )
        assert len(accepted) == 1
        assert len(all_agreements) == 2
        assert len(obligations) == 1


async def test_pg_transaction_rollback_leaves_clean_state(pg_session_factory):
    async with pg_session_factory() as session:
        with pytest.raises(RuntimeError):
            async with session.begin():
                await _create_user(session, RoleName.COMPLAINANT)
                raise RuntimeError("Simulated failure")

    async with pg_session_factory() as session:
        users = list(await session.scalars(select(User)))
        assert users == []


async def test_pg_uuid_validation_on_investigations_and_routes(pg_session_factory):
    async with pg_session_factory() as session:
        async with session.begin():
            investigator = await _create_user(session, RoleName.INVESTIGATOR)
            complainant = await _create_user(session, RoleName.COMPLAINANT)
            case = await _create_case(session, complainant)
            session.add(
                CaseAssignment(
                    case_id=case.id,
                    user_id=investigator.id,
                    role_at_assignment=RoleName.INVESTIGATOR,
                    active=True,
                )
            )

    async def override_db():
        async with pg_session_factory() as session:
            yield session

    async def override_user():
        return investigator

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = override_user
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            r1 = await client.get("/api/v1/cases/not-a-uuid/investigation/notes")
            r2 = await client.post(
                f"/api/v1/cases/{case.id}/investigation/evidence-observations",
                json={"document_id": "invalid-uuid", "observation": "Check formatting"},
            )
            r3 = await client.post(f"/api/v1/cases/{case.id}/investigation/briefings/not-a-uuid/approve")
            r4 = await client.get("/api/v1/cases/not-a-uuid")
    finally:
        app.dependency_overrides.clear()

    assert r1.status_code == 422
    assert r2.status_code == 422
    assert r3.status_code == 422
    assert r4.status_code == 422


async def test_pg_full_complaint_case_adr_workflow(pg_session_factory):
    async with pg_session_factory() as session:
        async with session.begin():
            complainant = await _create_user(session, RoleName.COMPLAINANT)
            registry = await _create_user(session, RoleName.REGISTRY_OFFICER)
            investigator = await _create_user(session, RoleName.INVESTIGATOR)
            adr_officer = await _create_user(session, RoleName.ADR_OFFICER)
            advocate = await _create_user(session, RoleName.ADVOCATE)

    current_user: dict[str, User | None] = {"value": complainant}

    async def override_db():
        async with pg_session_factory() as session:
            yield session

    async def override_user():
        return current_user["value"]

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = override_user
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            c_resp = await client.post(
                "/api/v1/complaints",
                json={
                    "title": "Delayed client payout",
                    "description": "Advocate withheld settlement proceeds after matter conclusion.",
                    "category": "misconduct",
                    "declaration_accepted": True,
                    "privacy_accepted": True,
                },
            )
            assert c_resp.status_code == 201
            complaint_id = c_resp.json()["id"]

            current_user["value"] = registry
            reg_resp = await client.post(f"/api/v1/registry/complaints/{complaint_id}/register-case")
            assert reg_resp.status_code == 200
            case_id = reg_resp.json()["id"]

            assign_resp = await client.post(
                f"/api/v1/cases/{case_id}/assignments",
                json={"user_id": str(investigator.id), "reason": "Initial assignment"},
            )
            assert assign_resp.status_code == 201

            adv_access = await client.post(
                f"/api/v1/advocate/cases/{case_id}/access",
                json={"advocate_user_id": str(advocate.id)},
            )
            assert adv_access.status_code == 201

            current_user["value"] = investigator
            status_resp = await client.post(
                f"/api/v1/cases/{case_id}/status",
                json={"status": "investigation", "reason": "Begin investigation"},
            )
            assert status_resp.status_code == 200

            note_resp = await client.post(
                f"/api/v1/cases/{case_id}/investigation/notes",
                json={"body": "Reviewed initial complaint and retainer details."},
            )
            assert note_resp.status_code == 201

            adr_resp = await client.post(
                f"/api/v1/adr/cases/{case_id}/referrals",
                json={"reason": "Parties open to mediated refund", "officer_id": str(adr_officer.id)},
            )
            assert adr_resp.status_code == 201
            referral_id = adr_resp.json()["id"]

            current_user["value"] = adr_officer
            sess_resp = await client.post(
                f"/api/v1/adr/referrals/{referral_id}/sessions",
                json={"scheduled_at": (datetime.now(timezone.utc) + timedelta(days=2)).isoformat(), "location": "Room 1"},
            )
            assert sess_resp.status_code == 201

            agree_resp = await client.post(
                f"/api/v1/adr/referrals/{referral_id}/agreements",
                json={"amount": "15000.00", "currency": "KES", "terms": "Full refund within 14 days."},
            )
            assert agree_resp.status_code == 201
            agreement_id = agree_resp.json()["id"]

            current_user["value"] = complainant
            c_consent = await client.post(f"/api/v1/adr/agreements/{agreement_id}/consent")
            assert c_consent.status_code == 200

            current_user["value"] = advocate
            a_consent = await client.post(f"/api/v1/adr/agreements/{agreement_id}/consent")
            assert a_consent.status_code == 200
            assert a_consent.json()["status"] == "accepted"
    finally:
        app.dependency_overrides.clear()
