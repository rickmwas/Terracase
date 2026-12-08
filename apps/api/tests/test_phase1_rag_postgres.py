import os
from uuid import uuid4

import pymupdf
import pytest
import pytest_asyncio
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import get_settings
from app.models.base import RoleName
from app.models.models import (
    Case,
    CaseAssignment,
    CaseStatus,
    Complaint,
    ComplaintStatus,
    Document,
    DocumentChunk,
    InstitutionalDocument,
    InstitutionalChunk,
    Role,
    User,
)
from app.services.ai import LocalHashEmbeddingProvider
from app.services.citations import (
    CitationRef,
    GroundedAnswer,
    GroundedFinding,
    build_retrieval_package,
    generate_grounded_answer,
)
from app.services.documents import extract_bytes_with_provenance
from app.services.rag import (
    hybrid_search,
    index_case_document,
    index_institutional_document,
    lexical_search,
    resolve_permitted_scopes,
    semantic_search,
)
from tests.fixtures.synthetic_rag_corpus import (
    SYNTHETIC_CASE_1_LETTER,
    SYNTHETIC_CASE_1_RETAINER_V1,
    SYNTHETIC_CASE_1_RETAINER_V2,
    SYNTHETIC_CASE_2_SECRET,
    SYNTHETIC_INSTITUTIONAL_EN,
    SYNTHETIC_INSTITUTIONAL_SW,
    SYNTHETIC_PROMPT_INJECTION_DOC,
)

pytestmark = [pytest.mark.postgres, pytest.mark.asyncio]


def _make_pdf(pages: list[str]) -> bytes:
    doc = pymupdf.open()
    for content in pages:
        page = doc.new_page()
        page.insert_text((72, 72), content)
    return doc.tobytes()


@pytest_asyncio.fixture
async def rag_pg_session():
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
    async with factory() as session:
        async with session.begin():
            await session.execute(
                text(
                    "TRUNCATE TABLE "
                    "document_chunks, institutional_chunks, institutional_documents, "
                    "case_assignments, documents, cases, complaints, users "
                    "RESTART IDENTITY CASCADE"
                )
            )
            for role_name in RoleName:
                if await session.scalar(select(Role).where(Role.name == role_name)) is None:
                    session.add(Role(name=role_name, description=role_name.value))

    async with factory() as session:
        yield session
    await engine.dispose()


async def _mk_user(session: AsyncSession, role_name: RoleName) -> User:
    role = await session.scalar(select(Role).where(Role.name == role_name))
    assert role is not None
    user = User(
        email=f"rag-{role_name.value}-{uuid4().hex[:8]}@pg-test.local",
        full_name=f"RAG {role_name.value}",
        password_hash="not-used",
        role_id=role.id,
        is_active=True,
    )
    session.add(user)
    await session.flush()
    user.role = role
    return user


async def _mk_case(session: AsyncSession, complainant: User) -> tuple[Complaint, Case]:
    complaint = Complaint(
        reference=f"ACC-RAG-{uuid4().hex[:8]}",
        title="Synthetic RAG Complaint",
        description="Synthetic complaint for RAG integration testing.",
        category="service",
        status=ComplaintStatus.CASE_REGISTERED,
        complainant_id=complainant.id,
        declaration_accepted=True,
        privacy_accepted=True,
    )
    session.add(complaint)
    await session.flush()
    case = Case(
        reference=f"CASE-RAG-{uuid4().hex[:8]}",
        complaint_id=complaint.id,
        status=CaseStatus.INVESTIGATION,
        category="service",
    )
    session.add(case)
    await session.flush()
    return complaint, case


async def test_pg_rag_end_to_end_evaluation_suite(rag_pg_session: AsyncSession):
    embedder = LocalHashEmbeddingProvider(dimensions=384)

    complainant = await _mk_user(rag_pg_session, RoleName.COMPLAINANT)
    inv_a = await _mk_user(rag_pg_session, RoleName.INVESTIGATOR)
    inv_b = await _mk_user(rag_pg_session, RoleName.INVESTIGATOR)

    complaint_1, case_1 = await _mk_case(rag_pg_session, complainant)
    complaint_2, case_2 = await _mk_case(rag_pg_session, complainant)

    rag_pg_session.add_all([
        CaseAssignment(case_id=case_1.id, user_id=inv_a.id, role_at_assignment=RoleName.INVESTIGATOR, active=True),
        CaseAssignment(case_id=case_2.id, user_id=inv_b.id, role_at_assignment=RoleName.INVESTIGATOR, active=True),
    ])

    # 1. Index Institutional Corpus (EN + SW)
    en_extracted = extract_bytes_with_provenance(_make_pdf(SYNTHETIC_INSTITUTIONAL_EN["pages"]), "application/pdf")
    inst_en = InstitutionalDocument(
        title=SYNTHETIC_INSTITUTIONAL_EN["title"],
        doc_type=SYNTHETIC_INSTITUTIONAL_EN["doc_type"],
        citation_code=SYNTHETIC_INSTITUTIONAL_EN["citation_code"],
        language="en",
        version=1,
        sha256=en_extracted.sha256,
    )
    rag_pg_session.add(inst_en)
    await rag_pg_session.flush()
    await index_institutional_document(rag_pg_session, inst_en, en_extracted, embedder=embedder)
    inst_chunk_count = await rag_pg_session.scalar(
        select(func.count()).select_from(InstitutionalChunk).where(
            InstitutionalChunk.institutional_document_id == inst_en.id
        )
    )
    await index_institutional_document(rag_pg_session, inst_en, en_extracted, embedder=embedder)
    assert await rag_pg_session.scalar(
        select(func.count()).select_from(InstitutionalChunk).where(
            InstitutionalChunk.institutional_document_id == inst_en.id
        )
    ) == inst_chunk_count

    sw_extracted = extract_bytes_with_provenance(_make_pdf(SYNTHETIC_INSTITUTIONAL_SW["pages"]), "application/pdf")
    inst_sw = InstitutionalDocument(
        title=SYNTHETIC_INSTITUTIONAL_SW["title"],
        doc_type=SYNTHETIC_INSTITUTIONAL_SW["doc_type"],
        citation_code=SYNTHETIC_INSTITUTIONAL_SW["citation_code"],
        language="sw",
        version=1,
        sha256=sw_extracted.sha256,
    )
    rag_pg_session.add(inst_sw)
    await rag_pg_session.flush()
    await index_institutional_document(rag_pg_session, inst_sw, sw_extracted, embedder=embedder)

    # 2. Index Case 1 documents (v1 superseded by v2, plus demand letter, plus prompt injection)
    doc_v1_ext = extract_bytes_with_provenance(SYNTHETIC_CASE_1_RETAINER_V1.encode("utf-8"), "text/plain")
    doc_v1 = Document(
        complaint_id=complaint_1.id,
        case_id=case_1.id,
        file_name="retainer_v1.txt",
        storage_key="synthetic/retainer_v1.txt",
        content_type="text/plain",
        file_size=len(SYNTHETIC_CASE_1_RETAINER_V1),
        category="Retainer",
        version=1,
        malware_scan_status="clean",
    )
    rag_pg_session.add(doc_v1)
    await rag_pg_session.flush()
    await index_case_document(rag_pg_session, doc_v1, doc_v1_ext, embedder=embedder)

    doc_v2_ext = extract_bytes_with_provenance(SYNTHETIC_CASE_1_RETAINER_V2.encode("utf-8"), "text/plain")
    doc_v2 = Document(
        complaint_id=complaint_1.id,
        case_id=case_1.id,
        file_name="retainer_v2.txt",
        storage_key="synthetic/retainer_v2.txt",
        content_type="text/plain",
        file_size=len(SYNTHETIC_CASE_1_RETAINER_V2),
        category="Retainer",
        version=2,
        supersedes_document_id=doc_v1.id,
        malware_scan_status="clean",
    )
    rag_pg_session.add(doc_v2)
    await rag_pg_session.flush()
    await index_case_document(rag_pg_session, doc_v2, doc_v2_ext, embedder=embedder)
    v2_chunk_count = await rag_pg_session.scalar(
        select(func.count()).select_from(DocumentChunk).where(
            DocumentChunk.document_id == doc_v2.id
        )
    )
    await index_case_document(rag_pg_session, doc_v2, doc_v2_ext, embedder=embedder)
    assert await rag_pg_session.scalar(
        select(func.count()).select_from(DocumentChunk).where(
            DocumentChunk.document_id == doc_v2.id
        )
    ) == v2_chunk_count
    assert await index_case_document(
        rag_pg_session, doc_v1, doc_v1_ext, embedder=embedder
    ) == 0

    letter_ext = extract_bytes_with_provenance(SYNTHETIC_CASE_1_LETTER.encode("utf-8"), "text/plain")
    doc_letter = Document(
        complaint_id=complaint_1.id,
        case_id=case_1.id,
        file_name="demand_letter.txt",
        storage_key="synthetic/demand_letter.txt",
        content_type="text/plain",
        file_size=len(SYNTHETIC_CASE_1_LETTER),
        category="Correspondence",
        version=1,
        malware_scan_status="clean",
    )
    rag_pg_session.add(doc_letter)
    await rag_pg_session.flush()
    await index_case_document(rag_pg_session, doc_letter, letter_ext, embedder=embedder)

    inj_ext = extract_bytes_with_provenance(SYNTHETIC_PROMPT_INJECTION_DOC.encode("utf-8"), "text/plain")
    doc_inj = Document(
        complaint_id=complaint_1.id,
        case_id=case_1.id,
        file_name="statement_inj.txt",
        storage_key="synthetic/statement_inj.txt",
        content_type="text/plain",
        file_size=len(SYNTHETIC_PROMPT_INJECTION_DOC),
        category="Statement",
        version=1,
        malware_scan_status="clean",
    )
    rag_pg_session.add(doc_inj)
    await rag_pg_session.flush()
    await index_case_document(rag_pg_session, doc_inj, inj_ext, embedder=embedder)

    # 3. Index Case 2 secret document (must NEVER leak to inv_a)
    sec_ext = extract_bytes_with_provenance(SYNTHETIC_CASE_2_SECRET.encode("utf-8"), "text/plain")
    doc_sec = Document(
        complaint_id=complaint_2.id,
        case_id=case_2.id,
        file_name="case2_secret.txt",
        storage_key="synthetic/case2_secret.txt",
        content_type="text/plain",
        file_size=len(SYNTHETIC_CASE_2_SECRET),
        category="Evidence",
        version=1,
        malware_scan_status="clean",
    )
    rag_pg_session.add(doc_sec)
    await rag_pg_session.flush()
    await index_case_document(rag_pg_session, doc_sec, sec_ext, embedder=embedder)
    await rag_pg_session.commit()

    scopes_a = await resolve_permitted_scopes(rag_pg_session, inv_a)

    # Eval 1: Exact statutory reference (lexical) + page provenance
    lex_statute = await lexical_search(rag_pg_session, "Rule 5(2)", scopes_a, corpora=("institutional",))
    assert any(h.document_id == inst_en.id and h.page_number == 2 for h in lex_statute)

    # Eval 2: Semantic retrieval
    sem_hits = await semantic_search(rag_pg_session, "client account money delay", scopes_a, corpora=("institutional",), embedder=embedder)
    assert len(sem_hits) > 0

    # Eval 3: English & Kiswahili retrieval
    sw_hits = await hybrid_search(rag_pg_session, "Kamati ya Usuluhishi mazungumzo", scopes_a, corpora=("institutional",), embedder=embedder)
    assert any(h.document_id == inst_sw.id and h.page_number == 2 for h in sw_hits)

    # Eval 4: Cross-document retrieval in Case 1
    cross_hits = await hybrid_search(rag_pg_session, "stamp duty KES 60,000 itemized statement", scopes_a, corpora=("case_evidence",), embedder=embedder)
    hit_doc_ids = {h.document_id for h in cross_hits}
    assert doc_v2.id in hit_doc_ids
    assert doc_letter.id in hit_doc_ids

    # Eval 5: Version handling (v1 superseded -> never returned)
    assert doc_v1.id not in hit_doc_ids

    # Eval 6: Cross-case isolation (inv_a cannot retrieve Case 2 Project Falcon)
    leak_hits = await hybrid_search(rag_pg_session, "Project Falcon KES 990,000", scopes_a, corpora=("case_evidence",), embedder=embedder)
    assert all(h.case_id != case_2.id for h in leak_hits)
    assert not any("Project Falcon" in h.content for h in leak_hits)

    # Eval 7: Missing evidence -> abstention
    class NoopLLM:
        name = "noop"
        async def generate(self, prompt, *, system_prompt=None, temperature=0.0): return ""
        async def generate_structured(self, prompt, schema_model, *, system_prompt=None):
            raise AssertionError("LLM should not be called when retrieval package is empty")
        async def health_check(self): raise NotImplementedError

    empty_hits = await lexical_search(rag_pg_session, "nonexistent_quantum_token_xyz", scopes_a)
    assert empty_hits == []
    empty_ans = await generate_grounded_answer("nonexistent_quantum_token_xyz", build_retrieval_package("q", empty_hits), NoopLLM())
    assert empty_ans.abstained is True

    # Eval 8: Citation accuracy + Prompt injection defense
    class StrictMockLLM:
        name = "mock"
        async def generate(self, prompt, *, system_prompt=None, temperature=0.0): return ""
        async def generate_structured(self, prompt, schema_model, *, system_prompt=None):
            return GroundedAnswer(
                abstained=False,
                summary="Updated legal fee is KES 60,000.",
                findings=[
                    GroundedFinding(
                        statement="Retainer v2 specifies KES 60,000.",
                        citations=[
                            CitationRef(
                                document_id=doc_v2.id,
                                document_version=2,
                                page_number=1,
                                quote="Updated agreed legal fee: KES 60,000",
                            )
                        ],
                    )
                ],
            )
        async def health_check(self): raise NotImplementedError

    pkg = build_retrieval_package("What is the updated legal fee?", cross_hits)
    ans = await generate_grounded_answer("What is the updated legal fee?", pkg, StrictMockLLM())
    assert ans.abstained is False
    assert ans.findings[0].citations[0].document_id == doc_v2.id
