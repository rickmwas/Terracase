from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.api.routes import cases as case_routes
from app.api.routes import complaints as complaint_routes
from app.api.routes import notifications as notification_routes
from app.api.routes.auth import get_current_user
from app.core.config import Settings, get_settings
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
    BackgroundJob,
    Complaint,
    ComplaintCategory,
    ComplaintInformationRequest,
    ComplaintResponse,
    ComplaintStatus,
    ComplaintStatusHistory,
    Document,
    FinancialObligation,
    Notification,
    Role,
    SettlementAgreement,
    User,
)
from app.services.storage import LocalDocumentStorage


@pytest_asyncio.fixture
async def api_client(db_session):
    current_user: dict[str, User | None] = {"value": None}

    async def override_db():
        yield db_session

    async def override_user():
        return current_user["value"]

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = override_user
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client, lambda user: current_user.__setitem__("value", user)
    app.dependency_overrides.clear()


async def make_user(db_session, role_name: RoleName) -> User:
    role = await db_session.scalar(select(Role).where(Role.name == role_name))
    if role is None:
        role = Role(name=role_name, description=role_name.value)
        db_session.add(role)
        await db_session.flush()
    user = User(
        email=f"{role_name.value}-{uuid4()}@example.test",
        full_name=f"Test {role_name.value}",
        password_hash="not-used",
        role=role,
    )
    db_session.add(user)
    await db_session.flush()
    return user


async def make_case(db_session):
    complainant = await make_user(db_session, RoleName.COMPLAINANT)
    complaint = Complaint(
        reference=f"ACC-{uuid4().hex[:12]}",
        title="Test complaint",
        description="A sufficiently detailed test complaint.",
        category="service",
        status=ComplaintStatus.SUBMITTED,
        complainant_id=complainant.id,
    )
    db_session.add(complaint)
    await db_session.flush()
    case = Case(
        reference=f"CASE-{uuid4().hex[:12]}",
        complaint_id=complaint.id,
        status=CaseStatus.OPEN,
        category=complaint.category,
    )
    db_session.add(case)
    await db_session.flush()
    return case


@pytest.mark.asyncio
async def test_case_assignment_is_exclusive_audited_and_access_scoped(db_session, api_client):
    client, set_user = api_client
    registry = await make_user(db_session, RoleName.REGISTRY_OFFICER)
    first_investigator = await make_user(db_session, RoleName.INVESTIGATOR)
    next_investigator = await make_user(db_session, RoleName.INVESTIGATOR)
    case = await make_case(db_session)
    await db_session.commit()

    set_user(registry)
    url = f"/api/v1/cases/{case.id}/assignments"
    first = await client.post(url, json={"user_id": str(first_investigator.id), "reason": "Initial assignment"})
    assert first.status_code == 201
    assert first.json()["assigned_to_id"] == str(first_investigator.id)

    repeated = await client.post(url, json={"user_id": str(first_investigator.id)})
    assert repeated.status_code == 201
    assert repeated.json()["replayed"] is True

    reassigned = await client.post(url, json={"user_id": str(next_investigator.id), "reason": "Workload change"})
    assert reassigned.status_code == 201
    listed_cases = await client.get("/api/v1/cases")
    assert listed_cases.status_code == 200
    assigned_case = next(item for item in listed_cases.json() if item["id"] == str(case.id))
    assert assigned_case["assigned_to"] == {
        "id": str(next_investigator.id),
        "name": next_investigator.full_name,
    }

    assignments = list(await db_session.scalars(select(CaseAssignment).where(CaseAssignment.case_id == case.id)))
    assert {item.user_id: item.active for item in assignments} == {
        first_investigator.id: False,
        next_investigator.id: True,
    }
    history = list(await db_session.scalars(
        select(CaseAssignmentHistory).where(CaseAssignmentHistory.case_id == case.id)
    ))
    assert len(history) == 2
    assert history[1].from_user_id == first_investigator.id
    assert history[1].to_user_id == next_investigator.id

    set_user(first_investigator)
    denied = await client.get(f"/api/v1/cases/{case.id}")
    assert denied.status_code == 403

    set_user(next_investigator)
    detail = await client.get(f"/api/v1/cases/{case.id}")
    assert detail.status_code == 200
    assert detail.json()["status"] == "assigned"

    changed = await client.post(
        f"/api/v1/cases/{case.id}/status",
        json={"status": "investigation", "reason": "Investigation started"},
    )
    assert changed.status_code == 200
    bad_transition = await client.post(
        f"/api/v1/cases/{case.id}/status",
        json={"status": "open", "reason": "Invalid backwards transition"},
    )
    assert bad_transition.status_code == 409


@pytest.mark.asyncio
async def test_registry_can_list_active_investigators_only(db_session, api_client):
    client, set_user = api_client
    registry = await make_user(db_session, RoleName.REGISTRY_OFFICER)
    investigator = await make_user(db_session, RoleName.INVESTIGATOR)
    inactive_investigator = await make_user(db_session, RoleName.INVESTIGATOR)
    inactive_investigator.is_active = False
    advocate = await make_user(db_session, RoleName.ADVOCATE)
    await db_session.commit()

    set_user(registry)
    response = await client.get("/api/v1/cases/investigators")
    assert response.status_code == 200
    assert response.json() == [{"id": str(investigator.id), "name": investigator.full_name}]

    set_user(advocate)
    denied = await client.get("/api/v1/cases/investigators")
    assert denied.status_code == 403


@pytest.mark.asyncio
async def test_registry_can_manage_case_advocate_access_choices(db_session, api_client):
    client, set_user = api_client
    registry = await make_user(db_session, RoleName.REGISTRY_OFFICER)
    advocate = await make_user(db_session, RoleName.ADVOCATE)
    additional_advocate = await make_user(db_session, RoleName.ADVOCATE)
    inactive_advocate = await make_user(db_session, RoleName.ADVOCATE)
    inactive_advocate.is_active = False
    case = await make_case(db_session)
    db_session.add(AdvocateCaseAccess(
        case_id=case.id,
        user_id=advocate.id,
        granted_by_id=registry.id,
        active=True,
    ))
    await db_session.commit()

    set_user(registry)
    available = await client.get("/api/v1/advocate/users/available")
    assert available.status_code == 200
    assert {item["id"] for item in available.json()} == {
        str(advocate.id),
        str(additional_advocate.id),
    }

    accesses = await client.get(f"/api/v1/advocate/cases/{case.id}/access")
    assert accesses.status_code == 200
    assert accesses.json() == [{"user_id": str(advocate.id), "name": advocate.full_name}]
    granted = await client.post(
        f"/api/v1/advocate/cases/{case.id}/access",
        json={"advocate_user_id": str(additional_advocate.id)},
    )
    assert granted.status_code == 201
    revoked = await client.delete(
        f"/api/v1/advocate/cases/{case.id}/access/{additional_advocate.id}"
    )
    assert revoked.status_code == 204

    set_user(advocate)
    denied = await client.get(f"/api/v1/advocate/cases/{case.id}/access")
    assert denied.status_code == 403


@pytest.mark.asyncio
async def test_financial_transaction_is_idempotent_and_obligation_capped(db_session, api_client):
    client, set_user = api_client
    admin = await make_user(db_session, RoleName.ADMIN)
    finance_officer = await make_user(db_session, RoleName.FINANCE_OFFICER)
    registry = await make_user(db_session, RoleName.REGISTRY_OFFICER)
    case = await make_case(db_session)
    obligation = FinancialObligation(
        case_id=case.id,
        obligation_type="settlement",
        amount=Decimal("100.00"),
        currency="KES",
        description="Test settlement",
    )
    db_session.add(obligation)
    await db_session.commit()
    set_user(registry)
    assert (await client.get("/api/v1/finance/transactions")).status_code == 403
    set_user(admin)
    assert (await client.get("/api/v1/finance/transactions")).status_code == 200
    set_user(finance_officer)
    listed_cases = await client.get("/api/v1/cases")
    assert listed_cases.status_code == 200
    assert any(item["id"] == str(case.id) for item in listed_cases.json())

    payload = {
        "case_id": str(case.id),
        "obligation_id": str(obligation.id),
        "transaction_reference": f"TX-{uuid4().hex}",
        "amount": "40.00",
        "currency": "KES",
        "transaction_type": "payment",
        "channel": "bank",
        "transaction_at": "2026-12-01T10:00:00+03:00",
        "idempotency_key": f"request-{uuid4()}",
    }
    first = await client.post("/api/v1/finance/transactions", json=payload)
    assert first.status_code == 201
    replay = await client.post("/api/v1/finance/transactions", json=payload)
    assert replay.status_code == 201
    assert replay.json()["id"] == first.json()["id"]
    assert replay.json()["replayed"] is True

    conflicting = {**payload, "amount": "41.00"}
    rejected_replay = await client.post("/api/v1/finance/transactions", json=conflicting)
    assert rejected_replay.status_code == 409

    overspend = {
        **payload,
        "transaction_reference": f"TX-{uuid4().hex}",
        "amount": "61.00",
        "idempotency_key": f"request-{uuid4()}",
    }
    rejected_overspend = await client.post("/api/v1/finance/transactions", json=overspend)
    assert rejected_overspend.status_code == 409

    no_timezone = {**payload, "transaction_at": datetime.now().replace(tzinfo=None).isoformat()}
    invalid_date = await client.post("/api/v1/finance/transactions", json=no_timezone)
    assert invalid_date.status_code == 422

    over_refund = {
        **payload,
        "transaction_reference": f"RF-{uuid4().hex}",
        "transaction_type": "refund",
        "amount": "41.00",
        "idempotency_key": f"refund-{uuid4()}",
    }
    rejected_refund = await client.post("/api/v1/finance/transactions", json=over_refund)
    assert rejected_refund.status_code == 409

    reconciled_payment = await client.post(
        f"/api/v1/finance/transactions/{first.json()['id']}/reconcile",
        json={"status": "reconciled"},
    )
    assert reconciled_payment.status_code == 201
    refund = {
        **over_refund,
        "transaction_reference": f"RF-{uuid4().hex}",
        "amount": "10.00",
        "idempotency_key": f"refund-{uuid4()}",
    }
    accepted_refund = await client.post("/api/v1/finance/transactions", json=refund)
    assert accepted_refund.status_code == 201
    reconciled_refund = await client.post(
        f"/api/v1/finance/transactions/{accepted_refund.json()['id']}/reconcile",
        json={"status": "reconciled"},
    )
    assert reconciled_refund.status_code == 201
    balances = await client.get(f"/api/v1/finance/cases/{case.id}/obligations")
    assert balances.status_code == 200
    assert balances.json()[0]["paid"] == "30.00"
    assert balances.json()[0]["remaining"] == "70.00"


@pytest.mark.asyncio
async def test_email_notification_retry_enqueues_an_idempotent_worker_job(
    db_session, api_client, monkeypatch
):
    client, set_user = api_client
    admin = await make_user(db_session, RoleName.ADMIN)
    notification = Notification(
        user_id=admin.id,
        title="Test email",
        body="Synthetic test content",
        channel="email",
        delivery_status="failed",
    )
    db_session.add(notification)
    await db_session.commit()
    set_user(admin)
    monkeypatch.setattr(
        notification_routes,
        "settings",
        Settings(
            _env_file=None,
            email_provider="smtp",
            email_smtp_host="smtp.example.test",
            email_from_address="noreply@example.test",
        ),
    )

    url = f"/api/v1/notifications/{notification.id}/retry"
    first = await client.post(url)
    replay = await client.post(url)

    assert first.status_code == 202
    assert first.json()["delivery_status"] == "pending"
    assert replay.status_code == 202
    assert replay.json()["replayed"] is True
    jobs = list(
        await db_session.scalars(
            select(BackgroundJob).where(
                BackgroundJob.idempotency_key == f"notification:{notification.id}:email"
            )
        )
    )
    assert len(jobs) == 1
    assert jobs[0].status == "queued"


@pytest.mark.asyncio
async def test_adr_settlement_requires_both_parties_and_creates_obligation(db_session, api_client):
    client, set_user = api_client
    registry = await make_user(db_session, RoleName.REGISTRY_OFFICER)
    investigator = await make_user(db_session, RoleName.INVESTIGATOR)
    adr_officer = await make_user(db_session, RoleName.ADR_OFFICER)
    complainant = await make_user(db_session, RoleName.COMPLAINANT)
    advocate = await make_user(db_session, RoleName.ADVOCATE)
    case = await make_case(db_session)
    complaint = await db_session.get(Complaint, case.complaint_id)
    complaint.complainant_id = complainant.id
    await db_session.commit()

    set_user(registry)
    assignment = await client.post(
        f"/api/v1/cases/{case.id}/assignments",
        json={"user_id": str(investigator.id)},
    )
    assert assignment.status_code == 201

    set_user(investigator)
    started = await client.post(
        f"/api/v1/cases/{case.id}/status",
        json={"status": "investigation", "reason": "Initial investigation"},
    )
    assert started.status_code == 200
    referral_response = await client.post(
        f"/api/v1/adr/cases/{case.id}/referrals",
        json={"reason": "The parties may resolve this matter through mediation.", "officer_id": str(adr_officer.id)},
    )
    assert referral_response.status_code == 201
    referral_id = referral_response.json()["id"]

    set_user(adr_officer)
    session = await client.post(
        f"/api/v1/adr/referrals/{referral_id}/sessions",
        json={
            "scheduled_at": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
            "location": "Nairobi",
        },
    )
    assert session.status_code == 201
    agreement_response = await client.post(
        f"/api/v1/adr/referrals/{referral_id}/agreements",
        json={"amount": "1250.00", "currency": "KES", "terms": "Payment in full within thirty days."},
    )
    assert agreement_response.status_code == 201
    agreement_id = agreement_response.json()["id"]

    set_user(complainant)
    first_consent = await client.post(f"/api/v1/adr/agreements/{agreement_id}/consent")
    assert first_consent.status_code == 200
    assert first_consent.json()["status"] == "proposed"

    set_user(registry)
    access = await client.post(
        f"/api/v1/advocate/cases/{case.id}/access",
        json={"advocate_user_id": str(advocate.id)},
    )
    assert access.status_code == 201

    set_user(advocate)
    second_consent = await client.post(f"/api/v1/adr/agreements/{agreement_id}/consent")
    assert second_consent.status_code == 200
    assert second_consent.json()["status"] == "accepted"
    case_detail = await client.get(f"/api/v1/cases/{case.id}")
    assert case_detail.status_code == 200
    assert case_detail.json()["status"] == "resolved"
    assert case_detail.json()["activities"] == []

    accepted = await db_session.get(SettlementAgreement, UUID(agreement_id))
    assert accepted.complainant_accepted is True
    assert accepted.advocate_accepted is True
    obligations = list(await db_session.scalars(
        select(FinancialObligation).where(FinancialObligation.agreement_id == accepted.id)
    ))
    assert len(obligations) == 1

    set_user(adr_officer)
    additional_agreement = await client.post(
        f"/api/v1/adr/referrals/{referral_id}/agreements",
        json={"amount": "500.00", "currency": "KES", "terms": "An invalid second settlement offer."},
    )
    assert additional_agreement.status_code == 409


@pytest.mark.asyncio
async def test_adr_referral_is_assigned_to_least_loaded_active_officer(db_session, api_client):
    client, set_user = api_client
    registry = await make_user(db_session, RoleName.REGISTRY_OFFICER)
    busier_officer = await make_user(db_session, RoleName.ADR_OFFICER)
    available_officer = await make_user(db_session, RoleName.ADR_OFFICER)
    inactive_officer = await make_user(db_session, RoleName.ADR_OFFICER)
    inactive_officer.is_active = False

    existing_case = await make_case(db_session)
    db_session.add(ADRReferral(
        case_id=existing_case.id,
        referred_by_id=registry.id,
        assigned_officer_id=busier_officer.id,
        eligibility_reason="Existing active referral for workload balancing.",
        status="in_progress",
    ))
    case = await make_case(db_session)
    case.status = CaseStatus.INVESTIGATION
    await db_session.commit()

    set_user(registry)
    response = await client.post(
        f"/api/v1/adr/cases/{case.id}/referrals",
        json={"reason": "The parties may resolve this matter through mediation."},
    )
    assert response.status_code == 201
    referral = await db_session.get(ADRReferral, UUID(response.json()["id"]))
    assert referral.assigned_officer_id == available_officer.id

    notification = await db_session.scalar(
        select(Notification).where(
            Notification.user_id == available_officer.id,
            Notification.title == "ADR referral assigned",
        )
    )
    assert notification is not None

    busier_officer.is_active = False
    available_officer.is_active = False
    case_without_officer = await make_case(db_session)
    case_without_officer.status = CaseStatus.INVESTIGATION
    await db_session.commit()
    unavailable = await client.post(
        f"/api/v1/adr/cases/{case_without_officer.id}/referrals",
        json={"reason": "The parties may resolve this matter through mediation."},
    )
    assert unavailable.status_code == 409
    assert unavailable.json()["detail"] == "No active ADR officers are available for assignment"


@pytest.mark.asyncio
async def test_complaint_amount_and_active_categories_are_exposed(db_session, api_client):
    client, set_user = api_client
    complainant = await make_user(db_session, RoleName.COMPLAINANT)
    db_session.add(ComplaintCategory(name="employment", description="Employment-related complaints"))
    await db_session.commit()
    set_user(complainant)

    created = await client.post(
        "/api/v1/complaints",
        json={
            "title": "Unpaid contractual amount",
            "description": "The respondent has not paid the amount due under our agreement.",
            "category": "employment",
            "claimed_amount": "1250.50",
            "claimed_currency": "KES",
            "declaration_accepted": True,
            "privacy_accepted": True,
        },
    )
    assert created.status_code == 201
    assert created.json()["claimed_amount"] == "1250.50"
    assert created.json()["claimed_currency"] == "KES"

    categories = await client.get("/api/v1/complaints/categories")
    assert categories.status_code == 200
    assert len(categories.json()) == 1
    assert categories.json()[0]["name"] == "employment"
    assert categories.json()[0]["description"] == "Employment-related complaints"


@pytest.mark.asyncio
async def test_complaint_text_extraction_and_case_evidence_access(
    db_session,
    api_client,
    monkeypatch,
    tmp_path,
):
    client, set_user = api_client
    complainant = await make_user(db_session, RoleName.COMPLAINANT)
    investigator = await make_user(db_session, RoleName.INVESTIGATOR)
    unassigned_investigator = await make_user(db_session, RoleName.INVESTIGATOR)
    case = await make_case(db_session)
    complaint = await db_session.get(Complaint, case.complaint_id)
    complaint.complainant_id = complainant.id

    storage = LocalDocumentStorage(str(tmp_path))
    monkeypatch.setattr(complaint_routes, "storage", storage)
    monkeypatch.setattr(case_routes, "storage", storage)
    _, storage_key = storage.save(str(complaint.id), "evidence.txt", b"\xef\xbb\xbfEvidence text")
    document = Document(
        complaint_id=complaint.id,
        file_name="evidence.txt",
        storage_key=storage_key,
        content_type="text/plain",
        file_size=len(b"\xef\xbb\xbfEvidence text"),
        category="Evidence",
        uploaded_by_id=complainant.id,
    )
    db_session.add(document)
    db_session.add(CaseAssignment(
        case_id=case.id,
        user_id=investigator.id,
        role_at_assignment=RoleName.INVESTIGATOR,
        active=True,
    ))
    await db_session.commit()

    set_user(complainant)
    extracted = await client.post(
        f"/api/v1/complaints/{complaint.id}/documents/{document.id}/extract"
    )
    assert extracted.status_code == 200
    assert extracted.json()["character_count"] == len("Evidence text")
    await db_session.refresh(document)
    assert document.extracted_text == "Evidence text"
    assert document.extraction_status == "completed"

    set_user(investigator)
    documents = await client.get(f"/api/v1/cases/{case.id}/documents")
    assert documents.status_code == 200
    assert documents.json()[0]["id"] == str(document.id)
    download = await client.get(f"/api/v1/cases/{case.id}/documents/{document.id}")
    assert download.status_code == 200
    assert download.content == b"\xef\xbb\xbfEvidence text"

    set_user(unassigned_investigator)
    denied = await client.get(f"/api/v1/cases/{case.id}/documents")
    assert denied.status_code == 403


@pytest.mark.asyncio
async def test_complainant_timeline_does_not_expose_internal_notes(db_session, api_client):
    client, set_user = api_client
    complainant = await make_user(db_session, RoleName.COMPLAINANT)
    complaint = Complaint(
        reference=f"ACC-{uuid4().hex[:12]}",
        title="Timeline privacy",
        description="A sufficiently detailed test complaint.",
        category="service",
        status=ComplaintStatus.SUBMITTED,
        complainant_id=complainant.id,
    )
    db_session.add(complaint)
    await db_session.flush()
    db_session.add(ComplaintStatusHistory(
        complaint_id=complaint.id,
        from_status=None,
        to_status="submitted",
        note="CONFIDENTIAL STAFF NOTE",
    ))
    await db_session.commit()
    set_user(complainant)

    response = await client.get(f"/api/v1/complaints/{complaint.id}/timeline")

    assert response.status_code == 200
    assert "CONFIDENTIAL STAFF NOTE" not in response.text
    assert "note" not in response.json()[0]


@pytest.mark.asyncio
async def test_registry_request_information_uses_uuid_path_parameter(db_session, api_client):
    client, set_user = api_client
    registry = await make_user(db_session, RoleName.REGISTRY_OFFICER)
    complaint = Complaint(
        reference=f"ACC-{uuid4().hex[:12]}",
        title="UUID route",
        description="A sufficiently detailed test complaint.",
        category="service",
        status=ComplaintStatus.SUBMITTED,
        complainant_id=(await make_user(db_session, RoleName.COMPLAINANT)).id,
    )
    db_session.add(complaint)
    await db_session.commit()
    set_user(registry)

    invalid_id = await client.post(
        "/api/v1/registry/complaints/not-a-uuid/request-information",
        json={"message": "Please provide the missing document.", "required_items": ["document"]},
    )
    valid_id = await client.post(
        f"/api/v1/registry/complaints/{complaint.id}/request-information",
        json={"message": "Please provide the missing document.", "required_items": ["document"]},
    )

    assert invalid_id.status_code == 422
    assert valid_id.status_code == 200


@pytest.mark.asyncio
async def test_last_admin_cannot_be_demoted_and_deactivated_together(db_session, api_client):
    client, set_user = api_client
    admin = await make_user(db_session, RoleName.ADMIN)
    admin_role_id = admin.role_id
    await make_user(db_session, RoleName.COMPLAINANT)
    await db_session.commit()
    set_user(admin)

    response = await client.patch(
        f"/api/v1/auth/users/{admin.id}",
        json={"role": RoleName.COMPLAINANT.value, "is_active": False},
    )

    assert response.status_code == 409
    await db_session.refresh(admin)
    assert admin.is_active is True
    assert admin.role_id == admin_role_id


@pytest.mark.asyncio
async def test_logout_returns_refresh_cookie_deletion(db_session, api_client):
    client, set_user = api_client
    complainant = await make_user(db_session, RoleName.COMPLAINANT)
    await db_session.commit()
    set_user(complainant)
    cookie_name = get_settings().auth_cookie_name
    client.cookies.set(cookie_name, "test-refresh-token", path="/api/v1/auth")

    response = await client.post("/api/v1/auth/logout")

    assert response.status_code == 204
    assert cookie_name in response.headers["set-cookie"]
    assert "Max-Age=0" in response.headers["set-cookie"]


@pytest.mark.asyncio
async def test_information_responses_resolve_only_the_selected_open_request(db_session, api_client):
    client, set_user = api_client
    complainant = await make_user(db_session, RoleName.COMPLAINANT)
    registry = await make_user(db_session, RoleName.REGISTRY_OFFICER)
    complaint = Complaint(
        reference=f"ACC-{uuid4().hex[:12]}",
        title="Clarification request",
        description="A sufficiently detailed test complaint.",
        category="service",
        status=ComplaintStatus.AWAITING_INFORMATION,
        complainant_id=complainant.id,
    )
    db_session.add(complaint)
    await db_session.flush()
    requests = [
        ComplaintInformationRequest(
            complaint_id=complaint.id,
            requested_by_id=registry.id,
            message=f"Please provide requested detail {index}.",
            required_items='["supporting document"]',
        )
        for index in (1, 2)
    ]
    db_session.add_all(requests)
    await db_session.commit()
    set_user(complainant)

    details = await client.get(f"/api/v1/complaints/{complaint.id}")
    missing_selection = await client.post(
        f"/api/v1/complaints/{complaint.id}/responses",
        json={"message": "Here is the requested additional detail."},
    )
    first_response = await client.post(
        f"/api/v1/complaints/{complaint.id}/responses",
        json={"request_id": str(requests[0].id), "message": "Here is the requested additional detail."},
    )

    assert details.status_code == 200
    assert len(details.json()["information_requests"]) == 2
    assert missing_selection.status_code == 422
    assert first_response.status_code == 200
    await db_session.refresh(complaint)
    assert complaint.status == ComplaintStatus.AWAITING_INFORMATION
    assert requests[0].resolved_at is not None
    assert requests[1].resolved_at is None

    second_response = await client.post(
        f"/api/v1/complaints/{complaint.id}/responses",
        json={"request_id": str(requests[1].id), "message": "Here is the other requested detail."},
    )

    assert second_response.status_code == 200
    await db_session.refresh(complaint)
    assert complaint.status == ComplaintStatus.REGISTRY_REVIEW
    responses = list(await db_session.scalars(
        select(ComplaintResponse).where(ComplaintResponse.complaint_id == complaint.id)
    ))
    assert {response.request_id for response in responses} == {item.id for item in requests}
