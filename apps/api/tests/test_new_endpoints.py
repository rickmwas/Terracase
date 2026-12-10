"""
Tests for Wave C new endpoints:
- T3-2 Complainant financials
- T3-3 Investigator findings + interviews
- T3-4 Reports net aggregation
- T3-5 OpenAPI BearerAuth
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from decimal import Decimal

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.database import get_db
from app.core.security import hash_password
from app.main import app
from app.models.base import Base, RoleName
from app.models.models import (
    AdvocateCaseAccess,
    Case,
    CaseAssignment,
    CaseStatus,
    Complaint,
    ComplaintStatus,
    FinancialObligation,
    FinancialTransaction,
    Role,
    User,
)


# ---------------------------------------------------------------------------
# Fixture: one complainant, one investigator, two cases, obligations + transactions
# ---------------------------------------------------------------------------

@pytest_asyncio.fixture
async def env():
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    roles: dict[RoleName, Role] = {}
    users: dict[str, User] = {}

    async with session_factory() as db:
        for role_name in RoleName:
            role = Role(id=uuid.uuid4(), name=role_name)
            db.add(role)
            roles[role_name] = role
        await db.flush()

        def _user(email: str, role_name: RoleName) -> User:
            u = User(
                id=uuid.uuid4(),
                email=email,
                full_name=email,
                password_hash=hash_password("Pass123!"),
                role_id=roles[role_name].id,
                is_active=True,
            )
            db.add(u)
            return u

        users["complainant"] = _user("c@t.com", RoleName.COMPLAINANT)
        users["complainant2"] = _user("c2@t.com", RoleName.COMPLAINANT)
        users["investigator"] = _user("inv@t.com", RoleName.INVESTIGATOR)
        users["admin"] = _user("admin@t.com", RoleName.ADMIN)
        await db.flush()

        complaint = Complaint(
            id=uuid.uuid4(), reference="ACC-F-001", title="Fin complaint",
            description="Desc", category="Misconduct",
            status=ComplaintStatus.CASE_REGISTERED,
            complainant_id=users["complainant"].id,
            declaration_accepted=True, privacy_accepted=True,
            completeness_status="complete",
        )
        complaint2 = Complaint(
            id=uuid.uuid4(), reference="ACC-F-002", title="Other complaint",
            description="Desc2", category="Misconduct",
            status=ComplaintStatus.CASE_REGISTERED,
            complainant_id=users["complainant2"].id,
            declaration_accepted=True, privacy_accepted=True,
            completeness_status="complete",
        )
        db.add(complaint)
        db.add(complaint2)
        await db.flush()

        case = Case(
            id=uuid.uuid4(), reference="CASE-F-001",
            complaint_id=complaint.id,
            status=CaseStatus.INVESTIGATION, priority="medium", category="Misconduct",
        )
        case2 = Case(
            id=uuid.uuid4(), reference="CASE-F-002",
            complaint_id=complaint2.id,
            status=CaseStatus.INVESTIGATION, priority="medium", category="Misconduct",
        )
        db.add(case)
        db.add(case2)
        await db.flush()

        # Investigator assigned only to case 1
        db.add(CaseAssignment(
            id=uuid.uuid4(), case_id=case.id, user_id=users["investigator"].id,
            role_at_assignment=RoleName.INVESTIGATOR, active=True,
        ))

        # Obligation on case 1: KES 10,000 settlement
        obligation = FinancialObligation(
            id=uuid.uuid4(), case_id=case.id,
            obligation_type="settlement",
            amount=Decimal("10000.00"), currency="KES",
            description="Settlement",
        )
        db.add(obligation)
        await db.flush()

        # Reconciled transactions: 10,000 payment + 2,000 refund → net 8,000
        db.add(FinancialTransaction(
            id=uuid.uuid4(), case_id=case.id, obligation_id=obligation.id,
            recorded_by_id=users["admin"].id,
            transaction_reference="PAY-001",
            amount=Decimal("10000.00"), currency="KES",
            transaction_type="payment", channel="mpesa",
            transaction_at=datetime(2026, 12, 1, tzinfo=timezone.utc),
            idempotency_key="idem-pay-1", status="reconciled",
        ))
        db.add(FinancialTransaction(
            id=uuid.uuid4(), case_id=case.id, obligation_id=obligation.id,
            recorded_by_id=users["admin"].id,
            transaction_reference="REF-001",
            amount=Decimal("2000.00"), currency="KES",
            transaction_type="refund", channel="mpesa",
            transaction_at=datetime(2026, 12, 2, tzinfo=timezone.utc),
            idempotency_key="idem-ref-1", status="reconciled",
        ))
        await db.commit()

    async def override_get_db():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db

    tokens: dict[str, str] = {}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        for name, user in users.items():
            resp = await client.post(
                "/api/v1/auth/login",
                json={"email": user.email, "password": "Pass123!"},
            )
            assert resp.status_code == 200, f"login failed for {name}"
            tokens[name] = resp.json()["access_token"]

        yield {
            "client": client,
            "tokens": tokens,
            "complaint_id": str(complaint.id),
            "complaint2_id": str(complaint2.id),
            "other_complaint_id": str(complaint2.id),
            "case_id": str(case.id),
            "case2_id": str(case2.id),
        }

    app.dependency_overrides.pop(get_db, None)
    await engine.dispose()


def _auth(env: dict, role: str) -> dict:
    return {"Authorization": f"Bearer {env['tokens'][role]}"}


# ---------------------------------------------------------------------------
# T3-3 — Findings
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_investigator_can_create_and_list_findings(env):
    client: AsyncClient = env["client"]
    create = await client.post(
        f"/api/v1/cases/{env['case_id']}/investigation/findings",
        json={
            "conclusion": "The advocate failed to account for client funds.",
            "recommendation": "Recommend disciplinary review by the tribunal.",
            "severity": "major",
            "status": "draft",
        },
        headers=_auth(env, "investigator"),
    )
    assert create.status_code == 201, create.text

    listing = await client.get(
        f"/api/v1/cases/{env['case_id']}/investigation/findings",
        headers=_auth(env, "investigator"),
    )
    assert listing.status_code == 200
    body = listing.json()
    assert len(body) == 1
    assert body[0]["severity"] == "major"
    assert body[0]["conclusion"].startswith("The advocate")


@pytest.mark.asyncio
async def test_investigator_cannot_create_findings_on_unassigned_case(env):
    client: AsyncClient = env["client"]
    resp = await client.post(
        f"/api/v1/cases/{env['case2_id']}/investigation/findings",
        json={
            "conclusion": "Sneaky finding about a case I am not assigned to.",
            "recommendation": "Should not be allowed at all here.",
            "severity": "minor",
            "status": "draft",
        },
        headers=_auth(env, "investigator"),
    )
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_finalize_finding(env):
    client: AsyncClient = env["client"]
    create = await client.post(
        f"/api/v1/cases/{env['case_id']}/investigation/findings",
        json={
            "conclusion": "Evidence supports a finding of professional misconduct.",
            "recommendation": "Escalate to the disciplinary tribunal for review.",
            "severity": "severe",
            "status": "draft",
        },
        headers=_auth(env, "investigator"),
    )
    finding_id = create.json()["id"]

    finalize = await client.post(
        f"/api/v1/cases/{env['case_id']}/investigation/findings/{finding_id}/finalize",
        headers=_auth(env, "investigator"),
    )
    assert finalize.status_code == 200
    assert finalize.json()["status"] == "final"

    # Finalizing again is a replay
    again = await client.post(
        f"/api/v1/cases/{env['case_id']}/investigation/findings/{finding_id}/finalize",
        headers=_auth(env, "investigator"),
    )
    assert again.json()["replayed"] is True


# ---------------------------------------------------------------------------
# T3-3 — Interviews
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_create_and_list_interviews(env):
    client: AsyncClient = env["client"]
    create = await client.post(
        f"/api/v1/cases/{env['case_id']}/investigation/interviews",
        json={
            "interviewee_name": "Jane Witness",
            "interviewee_role": "Former client of the advocate",
            "interview_at": datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc).isoformat(),
            "summary": "Witness confirmed the retainer agreement was never signed.",
        },
        headers=_auth(env, "investigator"),
    )
    assert create.status_code == 201, create.text

    listing = await client.get(
        f"/api/v1/cases/{env['case_id']}/investigation/interviews",
        headers=_auth(env, "investigator"),
    )
    assert listing.status_code == 200
    assert listing.json()[0]["interviewee_name"] == "Jane Witness"


# ---------------------------------------------------------------------------
# T3-2 — Complainant financials
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_complainant_sees_own_financials(env):
    client: AsyncClient = env["client"]
    resp = await client.get(
        f"/api/v1/complaints/{env['complaint_id']}/financials",
        headers=_auth(env, "complainant"),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert len(body["obligations"]) == 1
    assert body["obligations"][0]["amount"] == "10000.00"
    assert body["obligations"][0]["paid"] == "8000.00"  # 10k - 2k refund
    assert body["obligations"][0]["remaining"] == "2000.00"
    assert body["total_owed"] == "10000.00"
    assert body["total_paid"] == "8000.00"


@pytest.mark.asyncio
async def test_other_complainant_cannot_view_financials(env):
    client: AsyncClient = env["client"]
    resp = await client.get(
        f"/api/v1/complaints/{env['complaint_id']}/financials",
        headers=_auth(env, "complainant2"),
    )
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_financials_empty_for_caseless_complaint(env):
    client: AsyncClient = env["client"]
    # complainant2's complaint has a case (case2) with no obligations
    resp = await client.get(
        f"/api/v1/complaints/{env['other_complaint_id']}/financials",
        headers=_auth(env, "complainant2"),
    )
    assert resp.status_code == 200
    assert resp.json()["obligations"] == []


# ---------------------------------------------------------------------------
# T3-4 — Reports net aggregation
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_reports_net_collected_nets_refunds(env):
    client: AsyncClient = env["client"]
    resp = await client.get(
        "/api/v1/reports/overview",
        headers=_auth(env, "admin"),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    financials = body["financials_by_currency"]
    assert financials, "Expected at least one currency entry"
    kes = next(f for f in financials if f["currency"] == "KES")
    assert kes["net_collected"] == "8000.00"     # 10,000 payment - 2,000 refund
    assert kes["gross_payments"] == "10000.00"
    assert kes["total_refunds"] == "2000.00"


# ---------------------------------------------------------------------------
# T3-5 — OpenAPI BearerAuth
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_openapi_contains_bearer_auth(env):
    client: AsyncClient = env["client"]
    resp = await client.get("/openapi.json")
    assert resp.status_code == 200
    schema = resp.json()
    assert "BearerAuth" in schema["components"]["securitySchemes"]
    assert schema["components"]["securitySchemes"]["BearerAuth"]["scheme"] == "bearer"

    # A protected path must declare the security requirement
    login_op = schema["paths"]["/api/v1/auth/me"]["get"]
    assert login_op.get("security") == [{"BearerAuth": []}]

    # Health is public
    health_op = schema["paths"]["/api/v1/health"]["get"]
    assert not health_op.get("security")
