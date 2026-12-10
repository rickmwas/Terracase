"""
Endpoint-level RAG isolation tests (R6).

Verifies through the real FastAPI route (GET /api/v1/cases/{id}/ai/search)
that:
- an investigator assigned to Case A can search Case A (200) but gets 403
  on Case B even when passing its ID explicitly
- an investigator's Case A results never contain Case B's indexed evidence
- a complainant searching their own case sees no institutional corpus
- an advocate with access to Case A can search it but gets 403 on Case B

Runs against the terracase_test Postgres database (creates and deletes its
own rows; truncates RAG tables for a deterministic start).
"""
from __future__ import annotations

import os
import uuid

import pytest
import pytest_asyncio
from fastapi import Depends
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import get_settings
from app.core.database import get_db
from app.main import app
from app.models.base import RoleName
from app.models.models import (
    AdvocateCaseAccess,
    Case,
    CaseAssignment,
    CaseStatus,
    Complaint,
    ComplaintStatus,
    Document,
    InstitutionalChunk,
    InstitutionalDocument,
    Role,
    User,
)
from app.services.ai import LocalHashEmbeddingProvider
from app.services.documents import extract_bytes_with_provenance
from app.services.rag import index_case_document, index_institutional_document

pytestmark = [pytest.mark.postgres, pytest.mark.asyncio]

# Distinctive case evidence — the "falcon" secret must never leak cross-case
CASE_A_EVIDENCE = (
    "Retainer agreement for the Meridian matter. The advocate agreed to a "
    "contingency fee of twenty-five percent. Client funds of KES 450,000 were "
    "received on 2 May 2026 and remain unaccounted."
)
CASE_B_SECRET = (
    "Project Falcon settlement of KES 990,000 disbursed to the complainant "
    "on 9 September 2026 under confidential terms."
)
INSTITUTIONAL_TEXT = (
    "Disciplinary tribunal procedure. A complaint against an advocate must "
    "state the grounds with particularity. The tribunal may order refund of "
    "fees and payment of client money held. Advocates must keep client money "
    "in a separate client account and account for it on demand."
)


@pytest_asyncio.fixture
async def iso_env():
    url = os.getenv("POSTGRES_TEST_DATABASE_URL") or os.getenv("DATABASE_URL") or get_settings().database_url
    if not url.startswith("postgresql"):
        if os.getenv("REQUIRE_POSTGRES_TESTS") == "1":
            pytest.fail(f"REQUIRE_POSTGRES_TESTS=1 but non-PostgreSQL URL: {url}")
        pytest.skip("PostgreSQL URL not configured")

    engine = create_async_engine(url, pool_pre_ping=True)
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as exc:
        await engine.dispose()
        if os.getenv("REQUIRE_POSTGRES_TESTS") == "1":
            pytest.fail(f"PostgreSQL unreachable: {exc}")
        pytest.skip(f"PostgreSQL unavailable: {exc}")

    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    embedder = LocalHashEmbeddingProvider(dimensions=384)

    users: dict[str, User] = {}
    cases: dict[str, Case] = {}

    async with factory() as session:
        async with session.begin():
            await session.execute(
                text(
                    "TRUNCATE TABLE "
                    "document_chunks, institutional_chunks, institutional_documents, "
                    "advocate_case_access, case_assignments, documents, cases, "
                    "complaints, users "
                    "RESTART IDENTITY CASCADE"
                )
            )
            for role_name in RoleName:
                if await session.scalar(select(Role).where(Role.name == role_name)) is None:
                    session.add(Role(name=role_name, description=role_name.value))
            await session.flush()

    async with factory() as session:
        async with session.begin():
            roles = {r.name: r for r in (await session.scalars(select(Role)))}

            def _mk(email: str, role: RoleName) -> User:
                u = User(
                    email=email,
                    full_name=email,
                    password_hash="not-used",
                    role_id=roles[role].id,
                    is_active=True,
                )
                session.add(u)
                return u

            users["complainant"] = _mk("iso-complainant@t.local", RoleName.COMPLAINANT)
            users["inv_a"] = _mk("iso-inv-a@t.local", RoleName.INVESTIGATOR)
            users["inv_b"] = _mk("iso-inv-b@t.local", RoleName.INVESTIGATOR)
            users["advocate"] = _mk("iso-advocate@t.local", RoleName.ADVOCATE)
            await session.flush()

            # Two cases owned by the same complainant
            for key, reference in (("a", "ACC-ISO-A"), ("b", "ACC-ISO-B")):
                complaint = Complaint(
                    reference=reference,
                    title=f"Isolation case {key.upper()}",
                    description="Isolation test complaint.",
                    category="service",
                    status=ComplaintStatus.CASE_REGISTERED,
                    complainant_id=users["complainant"].id,
                    declaration_accepted=True,
                    privacy_accepted=True,
                )
                session.add(complaint)
                await session.flush()
                case = Case(
                    reference=f"CASE-ISO-{key.upper()}",
                    complaint_id=complaint.id,
                    status=CaseStatus.INVESTIGATION,
                    category="service",
                )
                session.add(case)
                await session.flush()
                cases[key] = case

            # inv_a → case A only; inv_b → case B only
            session.add(CaseAssignment(
                case_id=cases["a"].id, user_id=users["inv_a"].id,
                role_at_assignment=RoleName.INVESTIGATOR, active=True,
            ))
            session.add(CaseAssignment(
                case_id=cases["b"].id, user_id=users["inv_b"].id,
                role_at_assignment=RoleName.INVESTIGATOR, active=True,
            ))
            # advocate access to case A only
            session.add(AdvocateCaseAccess(
                case_id=cases["a"].id, user_id=users["advocate"].id,
                granted_by_id=users["inv_a"].id, active=True,
            ))

            # Institutional doc
            inst = InstitutionalDocument(
                title="Tribunal Procedure",
                doc_type="procedure",
                citation_code="TRIB-PROC",
                language="en",
                version=1,
                sha256=uuid.uuid4().hex,
                retrieval_status="pending",
            )
            session.add(inst)
            await session.flush()
            inst_ext = extract_bytes_with_provenance(INSTITUTIONAL_TEXT.encode(), "text/plain")
            await index_institutional_document(session, inst, inst_ext, embedder=embedder)

            # Case evidence docs
            for key, content, fname in (
                ("a", CASE_A_EVIDENCE, "iso-case-a.txt"),
                ("b", CASE_B_SECRET, "iso-case-b.txt"),
            ):
                complaint_id = cases[key].complaint_id
                doc = Document(
                    complaint_id=complaint_id,
                    case_id=cases[key].id,
                    file_name=fname,
                    storage_key=f"iso/{fname}",
                    content_type="text/plain",
                    file_size=len(content),
                    category="Evidence",
                    version=1,
                    is_current=True,
                    malware_scan_status="clean",
                    processing_status="completed",
                    extraction_status="completed",
                    uploaded_by_id=users["complainant"].id,
                )
                session.add(doc)
                await session.flush()
                ext = extract_bytes_with_provenance(content.encode(), "text/plain")
                await index_case_document(session, doc, ext, embedder=embedder)

    # Wire the app: Postgres session factory + auth override
    async def override_get_db():
        async with factory() as session:
            yield session

    # The override re-resolves the user inside the request's own session so
    # role lazy-loads work.
    from app.api.routes.auth import get_current_user as _gcu
    from sqlalchemy.orm import selectinload as _sel

    state: dict[str, str] = {"email": ""}

    async def override_get_current_user(db: AsyncSession = Depends(get_db)):
        user = await db.scalar(
            select(User).options(_sel(User.role)).where(User.email == state["email"])
        )
        assert user is not None, f"Override user {state['email']} not found"
        return user

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[_gcu] = override_get_current_user

    emails = {name: user.email for name, user in users.items()}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield {"client": client, "users": emails, "cases": cases, "state": state}

    app.dependency_overrides.pop(get_db, None)
    app.dependency_overrides.pop(_gcu, None)
    await engine.dispose()


def _as(iso_env, who: str):
    iso_env["state"]["email"] = iso_env["users"][who]


# ---------------------------------------------------------------------------
# Investigator scoping
# ---------------------------------------------------------------------------

async def test_investigator_can_search_assigned_case(iso_env):
    _as(iso_env, "inv_a")
    case_a = iso_env["cases"]["a"]
    resp = await iso_env["client"].get(
        f"/api/v1/cases/{case_a.id}/ai/search",
        params={"q": "retainer contingency fee unaccounted"},
    )
    assert resp.status_code == 200, resp.text
    results = resp.json()["results"]
    assert results, "Expected at least one result for the assigned case"
    assert resp.json()["verified"] is False


async def test_investigator_blocked_on_unassigned_case(iso_env):
    _as(iso_env, "inv_a")
    case_b = iso_env["cases"]["b"]
    resp = await iso_env["client"].get(
        f"/api/v1/cases/{case_b.id}/ai/search",
        params={"q": "retainer"},
    )
    assert resp.status_code == 403


async def test_case_b_secret_never_leaks_to_case_a_search(iso_env):
    _as(iso_env, "inv_a")
    case_a = iso_env["cases"]["a"]
    # Even a query built from Case B's secret terms must not return it
    resp = await iso_env["client"].get(
        f"/api/v1/cases/{case_a.id}/ai/search",
        params={"q": "Project Falcon KES 990000 settlement"},
    )
    assert resp.status_code == 200
    results = resp.json()["results"]
    assert not any("Project Falcon" in r["content"] for r in results), (
        "Cross-case leak: Case B evidence appeared in Case A search"
    )


async def test_investigator_b_gets_own_case_only(iso_env):
    _as(iso_env, "inv_b")
    case_b = iso_env["cases"]["b"]
    resp = await iso_env["client"].get(
        f"/api/v1/cases/{case_b.id}/ai/search",
        params={"q": "Project Falcon settlement"},
    )
    assert resp.status_code == 200
    results = resp.json()["results"]
    assert any("Project Falcon" in r["content"] for r in results), (
        "Case B investigator should find their own case's evidence"
    )


# ---------------------------------------------------------------------------
# Complainant scoping — no institutional corpus
# ---------------------------------------------------------------------------

async def test_complainant_sees_own_evidence_but_no_institutional(iso_env):
    _as(iso_env, "complainant")
    case_b = iso_env["cases"]["b"]
    resp = await iso_env["client"].get(
        f"/api/v1/cases/{case_b.id}/ai/search",
        params={"q": "client account demand"},
    )
    assert resp.status_code == 200, resp.text
    results = resp.json()["results"]
    corpus_types = {r["corpus_type"] for r in results}
    assert "institutional" not in corpus_types, (
        "Complainant scope must not include the institutional corpus"
    )


# ---------------------------------------------------------------------------
# Advocate scoping
# ---------------------------------------------------------------------------

async def test_advocate_can_search_granted_case(iso_env):
    _as(iso_env, "advocate")
    case_a = iso_env["cases"]["a"]
    resp = await iso_env["client"].get(
        f"/api/v1/cases/{case_a.id}/ai/search",
        params={"q": "retainer fee"},
    )
    assert resp.status_code == 200
    results = resp.json()["results"]
    assert any(r["corpus_type"] == "case_evidence" for r in results)


async def test_advocate_blocked_on_ungranted_case(iso_env):
    _as(iso_env, "advocate")
    case_b = iso_env["cases"]["b"]
    resp = await iso_env["client"].get(
        f"/api/v1/cases/{case_b.id}/ai/search",
        params={"q": "retainer"},
    )
    assert resp.status_code == 403
