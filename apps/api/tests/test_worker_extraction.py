"""
Worker integration tests:
- T2-2: PDF extraction end-to-end through process_document
- T3-1: ADR list endpoints role scoping
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest
import pytest_asyncio
import pymupdf
from unittest.mock import patch, MagicMock
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.database import get_db
from app.core.security import hash_password
from app import worker
from app.main import app
from app.models.base import Base, RoleName
from app.models.models import (
    ADRReferral,
    Case,
    CaseStatus,
    Complaint,
    ComplaintStatus,
    Document,
    Role,
    User,
)


# ---------------------------------------------------------------------------
# T2-2 — PDF extraction through the worker
# ---------------------------------------------------------------------------

def _make_pdf_with_text() -> bytes:
    """Create a one-page PDF containing extractable text."""
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Retainer agreement between advocate and complainant.")
    page.insert_text((72, 100), "Fees were not disclosed as required by statute.")
    data = doc.tobytes()
    doc.close()
    return data


@pytest.mark.asyncio
async def test_worker_extracts_pdf_and_sets_provenance(monkeypatch, tmp_path):
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    # Point the worker's storage at a temp directory with the file pre-saved
    from app.services.storage import LocalDocumentStorage
    local = LocalDocumentStorage(root=str(tmp_path))

    complaint_id = str(uuid.uuid4())
    _, storage_key = local.save(complaint_id, "test-doc.pdf", _make_pdf_with_text())

    monkeypatch.setattr(worker, "SessionFactory", session_factory)
    monkeypatch.setattr(worker, "storage", local)

    # Also patch the RAG index step — it needs pgvector, which SQLite lacks
    async def _fake_index(db, document, extracted, settings=None):
        return 0

    monkeypatch.setattr("app.services.rag.index_case_document", _fake_index)
    import app.worker as worker_module
    monkeypatch.setattr(worker_module, "index_case_document", _fake_index)

    async with session_factory() as db:
        role = Role(id=uuid.uuid4(), name=RoleName.COMPLAINANT)
        db.add(role)
        user = User(
            id=uuid.uuid4(), email="pdf@t.com", full_name="PDF",
            password_hash="x", role_id=role.id, is_active=True,
        )
        db.add(user)
        complaint = Complaint(
            id=uuid.uuid4(), reference="ACC-P-001", title="PDF complaint",
            description="d", category="Misconduct",
            status=ComplaintStatus.CASE_REGISTERED,
            complainant_id=user.id,
            declaration_accepted=True, privacy_accepted=True,
            completeness_status="complete",
        )
        db.add(complaint)
        await db.flush()
        case = Case(
            id=uuid.uuid4(), reference="CASE-P-001",
            complaint_id=complaint.id,
            status=CaseStatus.INVESTIGATION, priority="low", category="Misconduct",
        )
        db.add(case)
        await db.flush()

        document = Document(
            id=uuid.uuid4(),
            complaint_id=complaint.id,
            case_id=case.id,
            file_name="test-doc.pdf",
            storage_key=storage_key,
            content_type="application/pdf",
            file_size=100,
            category="Evidence",
            processing_status="queued",
            extraction_status="queued",
            malware_scan_status="clean",
            uploaded_by_id=user.id,
        )
        db.add(document)
        await db.commit()
        document_id = document.id

    try:
        await worker.process_document(document_id)

        async with session_factory() as db:
            document = await db.get(Document, document_id)
            assert document.extraction_status == "completed", document.extraction_status
            assert document.processing_status == "completed"
            assert document.extraction_method == "pymupdf_text"
            assert document.page_count == 1
            assert document.sha256
            assert "Retainer agreement" in (document.extracted_text or "")
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# T2-3 — TTS provider dispatch
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_tts_dispatch_rejects_unconfigured_provider():
    from unittest.mock import patch, MagicMock
    with patch.object(worker.settings, "tts_provider", "none"):
        with pytest.raises(RuntimeError, match="TTS_PROVIDER is not configured"):
            await worker.process_audio_briefing(uuid.uuid4())


@pytest.mark.asyncio
async def test_tts_dispatch_rejects_unknown_provider():
    with patch.object(worker.settings, "tts_provider", "bogus"):
        with pytest.raises(RuntimeError, match="Unknown TTS_PROVIDER"):
            await worker.process_audio_briefing(uuid.uuid4())


# ---------------------------------------------------------------------------
# T3-1 — ADR referral list role scoping
# ---------------------------------------------------------------------------

@pytest_asyncio.fixture
async def adr_env():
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
                id=uuid.uuid4(), email=email, full_name=email,
                password_hash=hash_password("Pass123!"),
                role_id=roles[role_name].id, is_active=True,
            )
            db.add(u)
            return u

        users["adr_officer_a"] = _user("adr_a@t.com", RoleName.ADR_OFFICER)
        users["adr_officer_b"] = _user("adr_b@t.com", RoleName.ADR_OFFICER)
        users["registry"] = _user("reg@t.com", RoleName.REGISTRY_OFFICER)
        users["investigator"] = _user("inv2@t.com", RoleName.INVESTIGATOR)
        await db.flush()

        # Two complaints + cases, each referred to a different ADR officer
        for idx, (officer_key, reference) in enumerate([
            ("adr_officer_a", "ADR-A"), ("adr_officer_b", "ADR-B"),
        ], start=1):
            complaint = Complaint(
                id=uuid.uuid4(), reference=f"ACC-ADR-{idx:03d}",
                title=f"ADR complaint {idx}", description="d",
                category="Misconduct",
                status=ComplaintStatus.CASE_REGISTERED,
                complainant_id=users["registry"].id,
                declaration_accepted=True, privacy_accepted=True,
                completeness_status="complete",
            )
            db.add(complaint)
            await db.flush()
            case = Case(
                id=uuid.uuid4(), reference=f"CASE-ADR-{idx:03d}",
                complaint_id=complaint.id,
                status=CaseStatus.ADR, priority="low", category="Misconduct",
            )
            db.add(case)
            await db.flush()
            db.add(ADRReferral(
                id=uuid.uuid4(), case_id=case.id,
                referred_by_id=users["registry"].id,
                assigned_officer_id=users[officer_key].id,
                eligibility_reason=f"Eligibility reason {reference}",
                status="referred",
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
            tokens[name] = resp.json()["access_token"]
        yield {"client": client, "tokens": tokens}

    app.dependency_overrides.pop(get_db, None)
    await engine.dispose()


@pytest.mark.asyncio
async def test_adr_officer_sees_only_own_referrals(adr_env):
    client: AsyncClient = adr_env["client"]
    resp = await client.get(
        "/api/v1/adr/referrals",
        headers={"Authorization": f"Bearer {adr_env['tokens']['adr_officer_a']}"},
    )
    assert resp.status_code == 200
    referrals = resp.json()
    assert len(referrals) == 1
    assert referrals[0]["case_id"]


@pytest.mark.asyncio
async def test_registry_sees_all_referrals(adr_env):
    client: AsyncClient = adr_env["client"]
    resp = await client.get(
        "/api/v1/adr/referrals",
        headers={"Authorization": f"Bearer {adr_env['tokens']['registry']}"},
    )
    assert resp.status_code == 200
    assert len(resp.json()) == 2


@pytest.mark.asyncio
async def test_investigator_rejected_from_adr_list(adr_env):
    client: AsyncClient = adr_env["client"]
    resp = await client.get(
        "/api/v1/adr/referrals",
        headers={"Authorization": f"Bearer {adr_env['tokens']['investigator']}"},
    )
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_adr_referral_sessions_and_agreements_endpoints(adr_env):
    client: AsyncClient = adr_env["client"]
    listing = await client.get(
        "/api/v1/adr/referrals",
        headers={"Authorization": f"Bearer {adr_env['tokens']['adr_officer_a']}"},
    )
    referral_id = listing.json()[0]["id"]

    sessions = await client.get(
        f"/api/v1/adr/referrals/{referral_id}/sessions",
        headers={"Authorization": f"Bearer {adr_env['tokens']['adr_officer_a']}"},
    )
    assert sessions.status_code == 200
    assert sessions.json() == []

    agreements = await client.get(
        f"/api/v1/adr/referrals/{referral_id}/agreements",
        headers={"Authorization": f"Bearer {adr_env['tokens']['adr_officer_a']}"},
    )
    assert agreements.status_code == 200
    assert agreements.json() == []
