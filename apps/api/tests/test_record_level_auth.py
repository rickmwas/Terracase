"""
Tests for record-level authorization (T1-8).

Verifies that:
1. A finance officer cannot access obligations or record transactions for a
   case that does not exist (404 not 500).
2. A user without a finance role is rejected with 403 on finance endpoints.
3. An investigator assigned to Case A cannot access Case B's investigation
   endpoints (403).
4. An advocate with access to Case A cannot submit responses to Case B (403).
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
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
    Role,
    User,
)


# ---------------------------------------------------------------------------
# Shared in-memory fixture with two cases and multiple users
# ---------------------------------------------------------------------------

@pytest_asyncio.fixture
async def rbac_env():
    """
    Returns a dict with:
      client          — AsyncClient
      tokens          — {role_name: access_token}
      case_a_id       — UUID of Case A
      case_b_id       — UUID of Case B
      investigator_id — UUID of investigator (assigned only to Case A)
      advocate_id     — UUID of advocate (access only to Case A)
    """
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    users: dict[str, User] = {}
    roles: dict[RoleName, Role] = {}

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

        users["admin"] = _user("admin@t.com", RoleName.ADMIN)
        users["finance"] = _user("finance@t.com", RoleName.FINANCE_OFFICER)
        users["complainant"] = _user("complainant@t.com", RoleName.COMPLAINANT)
        users["investigator"] = _user("investigator@t.com", RoleName.INVESTIGATOR)
        users["advocate"] = _user("advocate@t.com", RoleName.ADVOCATE)
        users["registry"] = _user("registry@t.com", RoleName.REGISTRY_OFFICER)
        await db.flush()

        # Create two complaints and two cases
        complaint_a = Complaint(
            id=uuid.uuid4(), reference="ACC-A-001", title="Complaint A",
            description="Desc A", category="Misconduct",
            status=ComplaintStatus.SUBMITTED,
            complainant_id=users["complainant"].id,
            declaration_accepted=True, privacy_accepted=True,
            completeness_status="pending",
        )
        complaint_b = Complaint(
            id=uuid.uuid4(), reference="ACC-B-001", title="Complaint B",
            description="Desc B", category="Misconduct",
            status=ComplaintStatus.SUBMITTED,
            complainant_id=users["complainant"].id,
            declaration_accepted=True, privacy_accepted=True,
            completeness_status="pending",
        )
        db.add(complaint_a)
        db.add(complaint_b)
        await db.flush()

        case_a = Case(
            id=uuid.uuid4(), reference="CASE-A-001",
            complaint_id=complaint_a.id,
            status=CaseStatus.INVESTIGATION, priority="medium", category="Misconduct",
        )
        case_b = Case(
            id=uuid.uuid4(), reference="CASE-B-001",
            complaint_id=complaint_b.id,
            status=CaseStatus.INVESTIGATION, priority="medium", category="Misconduct",
        )
        db.add(case_a)
        db.add(case_b)
        await db.flush()

        # Assign investigator only to Case A
        db.add(CaseAssignment(
            id=uuid.uuid4(),
            case_id=case_a.id,
            user_id=users["investigator"].id,
            role_at_assignment=RoleName.INVESTIGATOR,
            active=True,
        ))
        # Grant advocate access only to Case A
        db.add(AdvocateCaseAccess(
            id=uuid.uuid4(),
            case_id=case_a.id,
            user_id=users["advocate"].id,
            granted_by_id=users["admin"].id,
            active=True,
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
            assert resp.status_code == 200, f"Login failed for {name}: {resp.text}"
            tokens[name] = resp.json()["access_token"]

        yield {
            "client": client,
            "tokens": tokens,
            "case_a_id": str(case_a.id),
            "case_b_id": str(case_b.id),
        }

    app.dependency_overrides.pop(get_db, None)
    await engine.dispose()


def _auth(env: dict, role: str) -> dict:
    return {"Authorization": f"Bearer {env['tokens'][role]}"}


# ---------------------------------------------------------------------------
# Finance — non-finance role is rejected
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_obligations_non_finance_role_rejected(rbac_env):
    client: AsyncClient = rbac_env["client"]
    resp = await client.get(
        f"/api/v1/finance/cases/{rbac_env['case_a_id']}/obligations",
        headers=_auth(rbac_env, "investigator"),
    )
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_obligations_nonexistent_case_returns_404(rbac_env):
    client: AsyncClient = rbac_env["client"]
    fake_id = uuid.uuid4()
    resp = await client.get(
        f"/api/v1/finance/cases/{fake_id}/obligations",
        headers=_auth(rbac_env, "finance"),
    )
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_obligations_finance_officer_can_access_valid_case(rbac_env):
    client: AsyncClient = rbac_env["client"]
    resp = await client.get(
        f"/api/v1/finance/cases/{rbac_env['case_a_id']}/obligations",
        headers=_auth(rbac_env, "finance"),
    )
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_record_transaction_non_finance_role_rejected(rbac_env):
    client: AsyncClient = rbac_env["client"]
    resp = await client.post(
        "/api/v1/finance/transactions",
        json={
            "case_id": rbac_env["case_a_id"],
            "transaction_reference": "REF-001",
            "amount": "1000.00",
            "currency": "KES",
            "transaction_type": "payment",
            "channel": "mpesa",
            "transaction_at": datetime.now(timezone.utc).isoformat(),
            "idempotency_key": "idem-001",
        },
        headers=_auth(rbac_env, "investigator"),
    )
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_record_transaction_nonexistent_case_returns_404(rbac_env):
    client: AsyncClient = rbac_env["client"]
    resp = await client.post(
        "/api/v1/finance/transactions",
        json={
            "case_id": str(uuid.uuid4()),
            "transaction_reference": "REF-NX-001",
            "amount": "500.00",
            "currency": "KES",
            "transaction_type": "payment",
            "channel": "mpesa",
            "transaction_at": datetime.now(timezone.utc).isoformat(),
            "idempotency_key": "idem-nx-001",
        },
        headers=_auth(rbac_env, "finance"),
    )
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Investigator — cannot access a case they are not assigned to
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_investigator_cannot_add_note_to_unassigned_case(rbac_env):
    client: AsyncClient = rbac_env["client"]
    resp = await client.post(
        f"/api/v1/cases/{rbac_env['case_b_id']}/investigation/notes",
        json={"body": "Sneaky note"},
        headers=_auth(rbac_env, "investigator"),
    )
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_investigator_can_add_note_to_assigned_case(rbac_env):
    client: AsyncClient = rbac_env["client"]
    resp = await client.post(
        f"/api/v1/cases/{rbac_env['case_a_id']}/investigation/notes",
        json={"body": "Legitimate note"},
        headers=_auth(rbac_env, "investigator"),
    )
    assert resp.status_code == 201


# ---------------------------------------------------------------------------
# Advocate — cannot submit response to a case they have no access to
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_advocate_cannot_respond_to_ungranted_case(rbac_env):
    client: AsyncClient = rbac_env["client"]
    resp = await client.post(
        f"/api/v1/advocate/cases/{rbac_env['case_b_id']}/responses",
        json={"response_text": "Unauthorised response"},
        headers=_auth(rbac_env, "advocate"),
    )
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_advocate_can_respond_to_granted_case(rbac_env):
    client: AsyncClient = rbac_env["client"]
    resp = await client.post(
        f"/api/v1/advocate/cases/{rbac_env['case_a_id']}/responses",
        json={"response_text": "Authorised response from advocate"},
        headers=_auth(rbac_env, "advocate"),
    )
    assert resp.status_code == 201
