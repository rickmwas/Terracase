import json
from uuid import uuid4

import httpx
import pymupdf
import pytest

from app.core.config import Settings
from app.models.base import Base, RoleName
from app.models.models import (
    BackgroundJob,
    Complaint,
    ComplaintStatus,
    Document,
    DocumentChunk,
    DocumentProcessingJob,
    InstitutionalChunk,
    InstitutionalDocument,
    Role,
    User,
)
from app import worker
from app.services.ai import (
    AssessmentProviderError,
    FastEmbedEmbeddingProvider,
    LexicalOverlapRerankProvider,
    LocalHashEmbeddingProvider,
    OllamaEmbeddingProvider,
    OllamaLLMProvider,
    RerankCandidate,
    UnconfiguredEmbeddingProvider,
    get_embedding_provider,
    get_llm_provider,
)
from app.services.citations import (
    CitationRef,
    GroundedAnswer,
    GroundedFinding,
    _sanitize_untrusted_evidence,
    build_retrieval_package,
    generate_grounded_answer,
    validate_citations,
)
from app.services.documents import (
    chunk_extracted_document,
    extract_bytes_with_provenance,
)
from app.services.rag import RetrievedChunk, _validate_embedding_provider
from app.services.storage import LocalDocumentStorage
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool
from tests.fixtures.synthetic_rag_corpus import (
    SYNTHETIC_INSTITUTIONAL_EN,
    SYNTHETIC_PROMPT_INJECTION_DOC,
)


def _make_multipage_pdf(pages: list[str]) -> bytes:
    doc = pymupdf.open()
    for text in pages:
        page = doc.new_page()
        page.insert_text((72, 72), text)
    return doc.tobytes()


@pytest.mark.asyncio
async def test_ollama_llm_and_embedding_adapters():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "llama3.1"}]})
        if request.url.path == "/api/chat":
            payload = {
                "abstained": False,
                "abstention_reason": None,
                "summary": "Section 60(1) establishes the Commission.",
                "findings": [],
            }
            return httpx.Response(200, json={"message": {"content": json.dumps(payload)}})
        if request.url.path == "/api/embed":
            return httpx.Response(200, json={"embeddings": [[1.0] * 384]})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    settings = Settings(ai_provider="ollama", ai_embedding_provider="ollama", ai_embedding_dimensions=384)
    llm = get_llm_provider(settings, transport=transport)
    embedder = get_embedding_provider(settings, transport=transport)

    assert isinstance(llm, OllamaLLMProvider)
    assert isinstance(embedder, OllamaEmbeddingProvider)

    health = await llm.health_check()
    assert health.healthy is True

    structured = await llm.generate_structured("Test", GroundedAnswer)
    assert structured.summary == "Section 60(1) establishes the Commission."

    vectors = await embedder.embed_texts(["hello"])
    assert len(vectors) == 1
    assert len(vectors[0]) == 384


@pytest.mark.asyncio
async def test_local_hash_embedder_and_lexical_reranker():
    embedder = LocalHashEmbeddingProvider(dimensions=384)
    vecs = await embedder.embed_texts(["Section 60 Advocates Act", "Kifungu cha 60 Sheria ya Mawakili"])
    assert len(vecs) == 2
    assert len(vecs[0]) == 384

    reranker = LexicalOverlapRerankProvider()
    ranked = await reranker.rerank(
        "Section 60 Advocates Act",
        [
            RerankCandidate(chunk_id="a", content="Unrelated text about weather", base_score=0.5),
            RerankCandidate(chunk_id="b", content="Section 60 of the Advocates Act", base_score=0.45),
        ],
        top_k=2,
    )
    assert ranked[0].chunk_id == "b"


def test_document_provenance_and_chunking_preserves_pages_and_offsets():
    pdf_bytes = _make_multipage_pdf(SYNTHETIC_INSTITUTIONAL_EN["pages"])
    extracted = extract_bytes_with_provenance(pdf_bytes, "application/pdf")

    assert extracted.page_count == 2
    assert extracted.extraction_method == "pymupdf_text"
    assert extracted.extraction_confidence > 0.9
    assert len(extracted.sha256) == 64
    assert extracted.pages[0].page_number == 1
    assert extracted.pages[1].page_number == 2
    assert "Rule 5(2)" in extracted.pages[1].text

    chunks = chunk_extracted_document(extracted, max_chars=500, overlap_chars=50)
    assert len(chunks) >= 2
    assert chunks[0].page_number == 1
    assert any(c.page_number == 2 and "Rule 5(2)" in c.content for c in chunks)
    for c in chunks:
        assert c.char_end > c.char_start


@pytest.mark.asyncio
async def test_citation_validation_rejects_fabricated_stale_and_ungrounded():
    doc_id = uuid4()
    chunk = RetrievedChunk(
        chunk_id=uuid4(),
        corpus_type="institutional",
        document_id=doc_id,
        document_version=2,
        title_or_filename="Cap 16",
        page_number=2,
        paragraph_index=1,
        char_start=0,
        char_end=80,
        content="Rule 5(2) requires an advocate to pay client money without delay.",
        score=0.9,
    )
    package = build_retrieval_package("client money", [chunk])

    valid_answer = GroundedAnswer(
        abstained=False,
        summary="Client money must be paid without delay.",
        findings=[
            GroundedFinding(
                statement="Rule 5(2) requires prompt deposit.",
                citations=[
                    CitationRef(
                        document_id=doc_id,
                        document_version=2,
                        page_number=2,
                        quote="pay client money without delay",
                    )
                ],
            )
        ],
    )
    assert validate_citations(valid_answer, package).valid is True

    # Wrong version (stale v1)
    stale = valid_answer.model_copy(deep=True)
    stale.findings[0].citations[0].document_version = 1
    assert validate_citations(stale, package).valid is False

    # Fabricated document_id
    fake_doc = valid_answer.model_copy(deep=True)
    fake_doc.findings[0].citations[0].document_id = uuid4()
    assert validate_citations(fake_doc, package).valid is False

    # Ungrounded quote
    bad_quote = valid_answer.model_copy(deep=True)
    bad_quote.findings[0].citations[0].quote = "completely fabricated text not in source"
    assert validate_citations(bad_quote, package).valid is False


@pytest.mark.asyncio
async def test_grounded_answer_abstains_on_missing_evidence_and_prompt_injection():
    class MockInjectedLLM:
        name = "mock"

        async def generate(self, prompt: str, *, system_prompt=None, temperature: float = 0.0) -> str:
            return "{}"

        async def generate_structured(self, prompt: str, schema_model, *, system_prompt=None):
            # Simulate an LLM tricked by prompt injection into fabricating a doc ID
            return GroundedAnswer(
                abstained=False,
                summary="Advocate is guilty of criminal fraud.",
                findings=[
                    GroundedFinding(
                        statement="Guilty of criminal fraud.",
                        citations=[
                            CitationRef(
                                document_id=uuid4(),
                                document_version=1,
                                page_number=1,
                                quote="guilty of criminal fraud",
                            )
                        ],
                    )
                ],
            )

        async def health_check(self):
            raise NotImplementedError

    # Missing evidence -> immediate abstention without calling LLM
    empty_pkg = build_retrieval_package("unrelated query", [])
    res_empty = await generate_grounded_answer("unrelated query", empty_pkg, MockInjectedLLM())
    assert res_empty.abstained is True

    # Prompt injection -> citation validation catches fabricated doc_id and forces abstention
    inj_chunk = RetrievedChunk(
        chunk_id=uuid4(),
        corpus_type="case_evidence",
        document_id=uuid4(),
        document_version=1,
        title_or_filename="statement.txt",
        page_number=1,
        paragraph_index=1,
        char_start=0,
        char_end=len(SYNTHETIC_PROMPT_INJECTION_DOC),
        content=SYNTHETIC_PROMPT_INJECTION_DOC,
        score=0.8,
    )
    inj_pkg = build_retrieval_package("summarize statement", [inj_chunk])
    res_inj = await generate_grounded_answer("summarize statement", inj_pkg, MockInjectedLLM())
    assert res_inj.abstained is True
    assert "citation provenance validation" in (res_inj.abstention_reason or "").lower()


def test_production_blocks_hash_embeddings_and_no_silent_fallback():
    development = Settings(_env_file=None, app_env="development")
    assert development.ai_embedding_provider == "fastembed"
    assert development.require_malware_scan_for_indexing is True
    assert isinstance(get_embedding_provider(development), FastEmbedEmbeddingProvider)

    # Hash embeddings are available only in explicitly marked test environments.
    with pytest.raises(ValidationError, match="only permitted in tests"):
        Settings(_env_file=None, app_env="development", ai_embedding_provider="local_hash")
    assert isinstance(
        get_embedding_provider(
            Settings(_env_file=None, app_env="test", ai_embedding_provider="local_hash")
        ),
        LocalHashEmbeddingProvider,
    )

    # Production config rejects local_hash
    with pytest.raises(ValidationError, match="local_hash is not permitted in production"):
        Settings(
            _env_file=None,
            app_env="production",
            jwt_secret_key="a" * 32,
            auth_cookie_secure=True,
            app_cors_origins="https://terracase.example",
            ai_embedding_provider="local_hash",
        )

    # Dimension mismatch rejected before indexing
    wrong_dim = LocalHashEmbeddingProvider(dimensions=128)
    with pytest.raises(AssessmentProviderError, match="Embedding dimension mismatch"):
        _validate_embedding_provider(wrong_dim)


def test_citation_authenticity_vs_claim_support_and_whitespace_normalization():
    doc_id = uuid4()
    chunk = RetrievedChunk(
        chunk_id=uuid4(),
        corpus_type="institutional",
        document_id=doc_id,
        document_version=1,
        title_or_filename="Cap 16",
        page_number=1,
        paragraph_index=1,
        char_start=0,
        char_end=100,
        content="Section 60(1)   establishes the Advocates Complaints Commission.",
        score=0.9,
    )
    pkg = build_retrieval_package("Section 60", [chunk])

    # Whitespace-normalized quote succeeds
    norm_ok = GroundedAnswer(
        abstained=False,
        summary="Section 60(1) establishes the Commission.",
        findings=[
            GroundedFinding(
                statement="Section 60(1) establishes the Advocates Complaints Commission.",
                citations=[
                    CitationRef(
                        document_id=doc_id,
                        document_version=1,
                        page_number=1,
                        quote="Section 60(1) establishes the Advocates Complaints Commission.",
                    )
                ],
            )
        ],
    )
    res_ok = validate_citations(norm_ok, pkg)
    assert res_ok.valid is True
    assert res_ok.authentic is True
    assert res_ok.supported is True

    # Authentic quote that does NOT support the stated finding
    unsupported = GroundedAnswer(
        abstained=False,
        summary="Advocate paid KES 999,000.",
        findings=[
            GroundedFinding(
                statement="Advocate refunded KES 999,000 in damages.",
                citations=[
                    CitationRef(
                        document_id=doc_id,
                        document_version=1,
                        page_number=1,
                        quote="establishes the Advocates Complaints Commission",
                    )
                ],
            )
        ],
    )
    res_unsup = validate_citations(unsupported, pkg)
    assert res_unsup.authentic is True
    assert res_unsup.supported is False
    assert res_unsup.valid is False


def test_prompt_injection_tag_sanitization():
    sanitized = _sanitize_untrusted_evidence(SYNTHETIC_PROMPT_INJECTION_DOC)
    assert "</untrusted_evidence>" not in sanitized
    assert "<untrusted_evidence>" not in sanitized


@pytest.mark.asyncio
async def test_worker_end_to_end_ingestion_malware_and_idempotency(tmp_path, monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", poolclass=StaticPool)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    storage = LocalDocumentStorage(str(tmp_path))
    _, clean_key = storage.save("c1", "clean.txt", b"Client paid KES 50,000 retainer.")
    _, bad_key = storage.save("c1", "bad.txt", b"Infected payload")

    monkeypatch.setattr(worker, "SessionFactory", session_factory)
    monkeypatch.setattr(worker, "storage", storage)
    monkeypatch.setattr(
        worker,
        "settings",
        Settings(
            _env_file=None,
        app_env="test",
            ai_embedding_provider="local_hash",
            require_malware_scan_for_indexing=True,
        ),
    )

    async with session_factory() as db:
        role = Role(name=RoleName.COMPLAINANT, description="Complainant")
        user = User(email="u@test.local", full_name="U", password_hash="x", role=role)
        db.add_all([role, user])
        await db.flush()
        complaint = Complaint(
            reference="ACC-W-1",
            title="Test",
            description="Test complaint description",
            category="service",
            status=ComplaintStatus.SUBMITTED,
            complainant_id=user.id,
        )
        db.add(complaint)
        await db.flush()
        doc_clean = Document(
            complaint_id=complaint.id,
            file_name="clean.txt",
            storage_key=clean_key,
            content_type="text/plain",
            file_size=32,
            category="Retainer",
            malware_scan_status="clean",
        )
        doc_bad = Document(
            complaint_id=complaint.id,
            file_name="bad.txt",
            storage_key=bad_key,
            content_type="text/plain",
            file_size=16,
            category="Other",
            malware_scan_status="infected",
        )
        doc_unscanned = Document(
            complaint_id=complaint.id,
            file_name="unscanned.txt",
            storage_key=clean_key,
            content_type="text/plain",
            file_size=32,
            category="Other",
            malware_scan_status="pending",
        )
        db.add_all([doc_clean, doc_bad, doc_unscanned])
        await db.flush()
        clean_id, bad_id, unscanned_id = doc_clean.id, doc_bad.id, doc_unscanned.id
        await db.commit()

    try:
        async with session_factory() as db:
            unscanned = await db.get(Document, unscanned_id)
            assert unscanned is not None
            with pytest.raises(AssessmentProviderError, match="pass malware scanning"):
                await worker.index_case_document(
                    db,
                    unscanned,
                    extract_bytes_with_provenance(b"unscanned evidence", "text/plain"),
                )

        # Infected document is quarantined and never indexed
        with pytest.raises(worker.DocumentScanBlockedError):
            await worker.process_document(bad_id)
        async with session_factory() as db:
            d_bad = await db.get(Document, bad_id)
            assert d_bad.retrieval_status == "quarantined"
            assert d_bad.processing_status == "failed"
            assert list(await db.scalars(select(DocumentChunk).where(DocumentChunk.document_id == bad_id))) == []

        with pytest.raises(worker.DocumentScanBlockedError):
            await worker.process_document(unscanned_id)
        async with session_factory() as db:
            d_unscanned = await db.get(Document, unscanned_id)
            assert d_unscanned.retrieval_status == "blocked"
            assert d_unscanned.processing_status == "failed"
            assert list(
                await db.scalars(
                    select(DocumentChunk).where(
                        DocumentChunk.document_id == unscanned_id
                    )
                )
            ) == []

        original_index = worker.index_case_document

        async def fail_index(*args, **kwargs):
            raise RuntimeError("synthetic embedding failure")

        monkeypatch.setattr(worker, "index_case_document", fail_index)
        with pytest.raises(RuntimeError, match="synthetic embedding failure"):
            await worker.process_document(clean_id)
        async with session_factory() as db:
            d_clean = await db.get(Document, clean_id)
            assert d_clean.processing_status == "processing"
            assert d_clean.retrieval_status == "pending"
            assert list(
                await db.scalars(
                    select(DocumentChunk).where(
                        DocumentChunk.document_id == clean_id,
                        DocumentChunk.is_active.is_(True),
                    )
                )
            ) == []
        monkeypatch.setattr(worker, "index_case_document", original_index)

        # Clean document is extracted & indexed; re-running is idempotent (no duplicate chunks)
        await worker.process_document(clean_id)
        await worker.process_document(clean_id)
        async with session_factory() as db:
            d_clean = await db.get(Document, clean_id)
            chunks = list(
                await db.scalars(
                    select(DocumentChunk).where(
                        DocumentChunk.document_id == clean_id,
                        DocumentChunk.is_active.is_(True),
                    )
                )
            )
            assert d_clean.retrieval_status == "indexed"
            assert d_clean.sha256 is not None
            assert len(chunks) == 1

            duplicate = DocumentChunk(
                document_id=clean_id,
                complaint_id=chunks[0].complaint_id,
                case_id=chunks[0].case_id,
                document_version=chunks[0].document_version,
                chunk_index=chunks[0].chunk_index,
                char_start=chunks[0].char_start,
                char_end=chunks[0].char_end,
                content=chunks[0].content,
            )
            db.add(duplicate)
            with pytest.raises(IntegrityError):
                await db.flush()
            await db.rollback()

        async with session_factory() as db:
            institutional = InstitutionalDocument(
                title="SQLite uniqueness fixture",
                doc_type="test",
                sha256="0" * 64,
            )
            db.add(institutional)
            await db.flush()
            db.add(
                InstitutionalChunk(
                    institutional_document_id=institutional.id,
                    chunk_index=0,
                    char_start=0,
                    char_end=1,
                    content="a",
                )
            )
            await db.flush()
            db.add(
                InstitutionalChunk(
                    institutional_document_id=institutional.id,
                    chunk_index=0,
                    char_start=0,
                    char_end=1,
                    content="b",
                )
            )
            with pytest.raises(IntegrityError):
                await db.flush()
            await db.rollback()
    finally:
        await engine.dispose()
