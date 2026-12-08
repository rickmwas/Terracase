from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.models.base import RoleName
from app.models.models import (
    ADRReferral,
    AdvocateCaseAccess,
    Case,
    CaseAssignment,
    Complaint,
    Document,
    DocumentChunk,
    InstitutionalChunk,
    InstitutionalDocument,
    User,
)
from app.services.ai import (
    AssessmentProviderError,
    EmbeddingProvider,
    RerankCandidate,
    RerankProvider,
    get_embedding_provider,
    get_rerank_provider,
)
from app.services.documents import ExtractedDocument, chunk_extracted_document

SCHEMA_VECTOR_DIMENSIONS = 384


def _validate_embedding_provider(provider: EmbeddingProvider) -> None:
    if provider.dimensions != SCHEMA_VECTOR_DIMENSIONS:
        raise AssessmentProviderError(
            f"Embedding dimension mismatch: provider {provider.name} uses {provider.dimensions}, "
            f"but database schema requires {SCHEMA_VECTOR_DIMENSIONS}."
        )


@dataclass(frozen=True)
class RetrievedChunk:
    chunk_id: UUID
    corpus_type: str  # "institutional" | "case_evidence"
    document_id: UUID
    document_version: int
    title_or_filename: str
    page_number: int | None
    paragraph_index: int | None
    char_start: int
    char_end: int
    content: str
    score: float
    citation_code: str | None = None
    case_id: UUID | None = None
    complaint_id: UUID | None = None


@dataclass(frozen=True)
class PermittedScopes:
    allow_institutional: bool
    case_ids: list[UUID]
    complaint_ids: list[UUID]


async def resolve_permitted_scopes(
    db: AsyncSession,
    user: User,
    *,
    requested_case_id: UUID | None = None,
    requested_complaint_id: UUID | None = None,
) -> PermittedScopes:
    """Resolve record-level ACLs before any RAG SQL query executes."""
    role = user.role.name
    allow_institutional = role in {
        RoleName.ADMIN,
        RoleName.REGISTRY_OFFICER,
        RoleName.INVESTIGATOR,
        RoleName.ADR_OFFICER,
        RoleName.HUDUMA_STAFF,
    }

    if role in {RoleName.ADMIN, RoleName.REGISTRY_OFFICER}:
        if requested_case_id is not None:
            case_ids = [requested_case_id]
        else:
            case_ids = list(await db.scalars(select(Case.id)))
        if requested_complaint_id is not None:
            complaint_ids = [requested_complaint_id]
        else:
            complaint_ids = list(await db.scalars(select(Complaint.id)))
        return PermittedScopes(allow_institutional, case_ids, complaint_ids)

    case_ids: list[UUID] = []
    complaint_ids: list[UUID] = []

    if role == RoleName.INVESTIGATOR:
        case_ids = list(
            await db.scalars(
                select(CaseAssignment.case_id).where(
                    CaseAssignment.user_id == user.id,
                    CaseAssignment.active.is_(True),
                )
            )
        )
    elif role == RoleName.ADR_OFFICER:
        case_ids = list(
            await db.scalars(
                select(ADRReferral.case_id).where(ADRReferral.assigned_officer_id == user.id)
            )
        )
    elif role == RoleName.ADVOCATE:
        case_ids = list(
            await db.scalars(
                select(AdvocateCaseAccess.case_id).where(
                    AdvocateCaseAccess.user_id == user.id,
                    AdvocateCaseAccess.active.is_(True),
                )
            )
        )
    elif role == RoleName.COMPLAINANT:
        complaint_ids = list(
            await db.scalars(
                select(Complaint.id).where(Complaint.complainant_id == user.id)
            )
        )
        if complaint_ids:
            case_ids = list(
                await db.scalars(select(Case.id).where(Case.complaint_id.in_(complaint_ids)))
            )

    if case_ids and not complaint_ids:
        complaint_ids = list(
            await db.scalars(select(Case.complaint_id).where(Case.id.in_(case_ids)))
        )

    if requested_case_id is not None:
        case_ids = [cid for cid in case_ids if cid == requested_case_id]
        if case_ids:
            complaint_ids = list(
                await db.scalars(select(Case.complaint_id).where(Case.id == requested_case_id))
            )
        else:
            complaint_ids = []

    if requested_complaint_id is not None:
        complaint_ids = [cid for cid in complaint_ids if cid == requested_complaint_id]
        if complaint_ids:
            case_ids = list(
                await db.scalars(select(Case.id).where(Case.complaint_id == requested_complaint_id))
            )
        else:
            case_ids = []

    return PermittedScopes(allow_institutional, case_ids, complaint_ids)


async def index_institutional_document(
    db: AsyncSession,
    doc: InstitutionalDocument,
    extracted: ExtractedDocument,
    *,
    embedder: EmbeddingProvider | None = None,
    settings: Settings | None = None,
) -> int:
    config = settings or get_settings()
    provider = embedder or get_embedding_provider(config)
    _validate_embedding_provider(provider)

    existing_chunks = {
        chunk.chunk_index: chunk
        for chunk in await db.scalars(
            select(InstitutionalChunk).where(
                InstitutionalChunk.institutional_document_id == doc.id
            )
        )
    }
    for existing in existing_chunks.values():
        existing.is_active = False
    if doc.citation_code:
        prior_doc_ids = list(
            await db.scalars(
                select(InstitutionalDocument.id).where(
                    InstitutionalDocument.citation_code == doc.citation_code,
                    InstitutionalDocument.id != doc.id,
                    InstitutionalDocument.version < doc.version,
                )
            )
        )
        if prior_doc_ids:
            await db.execute(
                update(InstitutionalDocument)
                .where(InstitutionalDocument.id.in_(prior_doc_ids))
                .values(is_active=False)
            )
            await db.execute(
                update(InstitutionalChunk)
                .where(InstitutionalChunk.institutional_document_id.in_(prior_doc_ids))
                .values(is_active=False)
            )

    chunks = chunk_extracted_document(extracted)
    if not chunks:
        doc.retrieval_status = "indexed"
        return 0

    vectors = await provider.embed_texts([c.content for c in chunks])
    for chunk_payload, vector in zip(chunks, vectors, strict=True):
        if len(vector) != SCHEMA_VECTOR_DIMENSIONS:
            raise AssessmentProviderError(
                f"Produced vector has {len(vector)} dims; expected {SCHEMA_VECTOR_DIMENSIONS}."
            )
        existing = existing_chunks.get(chunk_payload.chunk_index)
        if existing is None:
            existing = InstitutionalChunk(
                institutional_document_id=doc.id,
                chunk_index=chunk_payload.chunk_index,
            )
            db.add(existing)
        existing.document_version = doc.version
        existing.page_number = chunk_payload.page_number
        existing.paragraph_index = chunk_payload.paragraph_index
        existing.char_start = chunk_payload.char_start
        existing.char_end = chunk_payload.char_end
        existing.content = chunk_payload.content
        existing.embedding = vector
        existing.embedding_model = provider.model_name
        existing.embedding_version = config.ai_embedding_version
        existing.is_active = True
    doc.retrieval_status = "indexed"
    await db.flush()
    return len(chunks)


async def index_case_document(
    db: AsyncSession,
    doc: Document,
    extracted: ExtractedDocument,
    *,
    embedder: EmbeddingProvider | None = None,
    settings: Settings | None = None,
) -> int:
    config = settings or get_settings()
    provider = embedder or get_embedding_provider(config)
    _validate_embedding_provider(provider)

    if not doc.is_current:
        doc.retrieval_status = "superseded"
        await db.execute(
            update(DocumentChunk)
            .where(DocumentChunk.document_id == doc.id)
            .values(is_active=False)
        )
        return 0

    # Supersede old chunks for this document and any document it replaces
    target_doc_ids = [doc.id]
    if doc.supersedes_document_id:
        target_doc_ids.append(doc.supersedes_document_id)
        superseded_doc = await db.get(Document, doc.supersedes_document_id)
        if superseded_doc:
            superseded_doc.is_current = False
            superseded_doc.retrieval_status = "superseded"

    existing_chunks = {
        chunk.chunk_index: chunk
        for chunk in await db.scalars(
            select(DocumentChunk).where(DocumentChunk.document_id == doc.id)
        )
    }
    for existing in existing_chunks.values():
        existing.is_active = False
    if len(target_doc_ids) > 1:
        await db.execute(
            update(DocumentChunk)
            .where(DocumentChunk.document_id == doc.supersedes_document_id)
            .values(is_active=False)
        )

    doc.sha256 = extracted.sha256
    doc.page_count = extracted.page_count
    doc.extraction_method = extracted.extraction_method
    doc.extraction_confidence = extracted.extraction_confidence
    doc.extracted_text = extracted.full_text
    chunks = chunk_extracted_document(extracted)
    if not chunks:
        doc.retrieval_status = "indexed"
        return 0

    vectors = await provider.embed_texts([c.content for c in chunks])
    for chunk_payload, vector in zip(chunks, vectors, strict=True):
        if len(vector) != SCHEMA_VECTOR_DIMENSIONS:
            raise AssessmentProviderError(
                f"Produced vector has {len(vector)} dims; expected {SCHEMA_VECTOR_DIMENSIONS}."
            )
        existing = existing_chunks.get(chunk_payload.chunk_index)
        if existing is None:
            existing = DocumentChunk(
                document_id=doc.id,
                complaint_id=doc.complaint_id,
                case_id=doc.case_id,
                chunk_index=chunk_payload.chunk_index,
            )
            db.add(existing)
        existing.complaint_id = doc.complaint_id
        existing.case_id = doc.case_id
        existing.document_version = doc.version
        existing.page_number = chunk_payload.page_number
        existing.paragraph_index = chunk_payload.paragraph_index
        existing.char_start = chunk_payload.char_start
        existing.char_end = chunk_payload.char_end
        existing.content = chunk_payload.content
        existing.embedding = vector
        existing.embedding_model = provider.model_name
        existing.embedding_version = config.ai_embedding_version
        existing.is_active = True
    doc.retrieval_status = "indexed"
    await db.flush()
    return len(chunks)


async def semantic_search(
    db: AsyncSession,
    query: str,
    scopes: PermittedScopes,
    *,
    corpora: tuple[str, ...] = ("institutional", "case_evidence"),
    top_k: int = 10,
    embedder: EmbeddingProvider | None = None,
    settings: Settings | None = None,
) -> list[RetrievedChunk]:
    config = settings or get_settings()
    provider = embedder or get_embedding_provider(config)
    _validate_embedding_provider(provider)
    if hasattr(provider, "embed_query"):
        query_vector = await provider.embed_query(query)
    else:
        [query_vector] = await provider.embed_texts([query])
    results: list[RetrievedChunk] = []

    if "institutional" in corpora and scopes.allow_institutional:
        distance = InstitutionalChunk.embedding.cosine_distance(query_vector)
        stmt = (
            select(InstitutionalChunk, InstitutionalDocument, (1.0 - distance).label("score"))
            .join(
                InstitutionalDocument,
                InstitutionalDocument.id == InstitutionalChunk.institutional_document_id,
            )
            .where(
                InstitutionalChunk.is_active.is_(True),
                InstitutionalDocument.is_active.is_(True),
                InstitutionalChunk.embedding.is_not(None),
                InstitutionalChunk.embedding_model == provider.model_name,
                InstitutionalChunk.embedding_version == config.ai_embedding_version,
            )
            .order_by(distance)
            .limit(top_k)
        )
        rows = (await db.execute(stmt)).all()
        for chunk, doc, score in rows:
            results.append(
                RetrievedChunk(
                    chunk_id=chunk.id,
                    corpus_type="institutional",
                    document_id=doc.id,
                    document_version=chunk.document_version,
                    title_or_filename=doc.title,
                    citation_code=doc.citation_code,
                    page_number=chunk.page_number,
                    paragraph_index=chunk.paragraph_index,
                    char_start=chunk.char_start,
                    char_end=chunk.char_end,
                    content=chunk.content,
                    score=float(score or 0.0),
                )
            )

    if "case_evidence" in corpora and (scopes.case_ids or scopes.complaint_ids):
        distance = DocumentChunk.embedding.cosine_distance(query_vector)
        acl_filter = (
            DocumentChunk.case_id.in_(scopes.case_ids)
            if scopes.case_ids and not scopes.complaint_ids
            else (
                DocumentChunk.complaint_id.in_(scopes.complaint_ids)
                if scopes.complaint_ids and not scopes.case_ids
                else (
                    DocumentChunk.case_id.in_(scopes.case_ids)
                    | DocumentChunk.complaint_id.in_(scopes.complaint_ids)
                )
            )
        )
        malware_filter = (
            Document.malware_scan_status == "clean"
            if config.require_malware_scan_for_indexing
            else Document.malware_scan_status.notin_(("infected", "quarantined"))
        )
        stmt = (
            select(DocumentChunk, Document, (1.0 - distance).label("score"))
            .join(Document, Document.id == DocumentChunk.document_id)
            .where(
                DocumentChunk.is_active.is_(True),
                Document.is_current.is_(True),
                DocumentChunk.embedding.is_not(None),
                DocumentChunk.embedding_model == provider.model_name,
                DocumentChunk.embedding_version == config.ai_embedding_version,
                malware_filter,
                acl_filter,
            )
            .order_by(distance)
            .limit(top_k)
        )
        rows = (await db.execute(stmt)).all()
        for chunk, doc, score in rows:
            results.append(
                RetrievedChunk(
                    chunk_id=chunk.id,
                    corpus_type="case_evidence",
                    document_id=doc.id,
                    document_version=chunk.document_version,
                    title_or_filename=doc.file_name,
                    page_number=chunk.page_number,
                    paragraph_index=chunk.paragraph_index,
                    char_start=chunk.char_start,
                    char_end=chunk.char_end,
                    content=chunk.content,
                    score=float(score or 0.0),
                    case_id=chunk.case_id,
                    complaint_id=chunk.complaint_id,
                )
            )

    results.sort(key=lambda item: item.score, reverse=True)
    return results[:top_k]


async def lexical_search(
    db: AsyncSession,
    query: str,
    scopes: PermittedScopes,
    *,
    corpora: tuple[str, ...] = ("institutional", "case_evidence"),
    top_k: int = 10,
) -> list[RetrievedChunk]:
    ts_query = func.websearch_to_tsquery("simple", query)
    results: list[RetrievedChunk] = []

    if "institutional" in corpora and scopes.allow_institutional:
        rank = func.ts_rank_cd(InstitutionalChunk.search_tsv, ts_query)
        stmt = (
            select(InstitutionalChunk, InstitutionalDocument, rank.label("score"))
            .join(
                InstitutionalDocument,
                InstitutionalDocument.id == InstitutionalChunk.institutional_document_id,
            )
            .where(
                InstitutionalChunk.is_active.is_(True),
                InstitutionalDocument.is_active.is_(True),
                text("institutional_chunks.search_tsv @@ websearch_to_tsquery('simple', :q)").bindparams(q=query),
            )
            .order_by(rank.desc())
            .limit(top_k)
        )
        rows = (await db.execute(stmt)).all()
        for chunk, doc, score in rows:
            results.append(
                RetrievedChunk(
                    chunk_id=chunk.id,
                    corpus_type="institutional",
                    document_id=doc.id,
                    document_version=chunk.document_version,
                    title_or_filename=doc.title,
                    citation_code=doc.citation_code,
                    page_number=chunk.page_number,
                    paragraph_index=chunk.paragraph_index,
                    char_start=chunk.char_start,
                    char_end=chunk.char_end,
                    content=chunk.content,
                    score=float(score or 0.0),
                )
            )

    if "case_evidence" in corpora and (scopes.case_ids or scopes.complaint_ids):
        config = get_settings()
        malware_filter = (
            Document.malware_scan_status == "clean"
            if config.require_malware_scan_for_indexing
            else Document.malware_scan_status.notin_(("infected", "quarantined"))
        )
        rank = func.ts_rank_cd(DocumentChunk.search_tsv, ts_query)
        acl_filter = (
            DocumentChunk.case_id.in_(scopes.case_ids)
            if scopes.case_ids and not scopes.complaint_ids
            else (
                DocumentChunk.complaint_id.in_(scopes.complaint_ids)
                if scopes.complaint_ids and not scopes.case_ids
                else (
                    DocumentChunk.case_id.in_(scopes.case_ids)
                    | DocumentChunk.complaint_id.in_(scopes.complaint_ids)
                )
            )
        )
        stmt = (
            select(DocumentChunk, Document, rank.label("score"))
            .join(Document, Document.id == DocumentChunk.document_id)
            .where(
                DocumentChunk.is_active.is_(True),
                Document.is_current.is_(True),
                malware_filter,
                acl_filter,
                text("document_chunks.search_tsv @@ websearch_to_tsquery('simple', :q)").bindparams(q=query),
            )
            .order_by(rank.desc())
            .limit(top_k)
        )
        rows = (await db.execute(stmt)).all()
        for chunk, doc, score in rows:
            results.append(
                RetrievedChunk(
                    chunk_id=chunk.id,
                    corpus_type="case_evidence",
                    document_id=doc.id,
                    document_version=chunk.document_version,
                    title_or_filename=doc.file_name,
                    page_number=chunk.page_number,
                    paragraph_index=chunk.paragraph_index,
                    char_start=chunk.char_start,
                    char_end=chunk.char_end,
                    content=chunk.content,
                    score=float(score or 0.0),
                    case_id=chunk.case_id,
                    complaint_id=chunk.complaint_id,
                )
            )

    results.sort(key=lambda item: item.score, reverse=True)
    return results[:top_k]


async def hybrid_search(
    db: AsyncSession,
    query: str,
    scopes: PermittedScopes,
    *,
    corpora: tuple[str, ...] = ("institutional", "case_evidence"),
    top_k: int = 5,
    rrf_k: int = 60,
    embedder: EmbeddingProvider | None = None,
    reranker: RerankProvider | None = None,
) -> list[RetrievedChunk]:
    semantic_hits = await semantic_search(
        db, query, scopes, corpora=corpora, top_k=max(top_k * 3, 10), embedder=embedder
    )
    lexical_hits = await lexical_search(
        db, query, scopes, corpora=corpora, top_k=max(top_k * 3, 10)
    )

    by_id: dict[UUID, RetrievedChunk] = {}
    rrf_scores: dict[UUID, float] = {}

    for rank_idx, hit in enumerate(semantic_hits, start=1):
        by_id[hit.chunk_id] = hit
        rrf_scores[hit.chunk_id] = rrf_scores.get(hit.chunk_id, 0.0) + 1.0 / (rrf_k + rank_idx)

    for rank_idx, hit in enumerate(lexical_hits, start=1):
        by_id[hit.chunk_id] = hit
        rrf_scores[hit.chunk_id] = rrf_scores.get(hit.chunk_id, 0.0) + 1.0 / (rrf_k + rank_idx)

    fused = sorted(
        (
            RetrievedChunk(
                chunk_id=chunk.chunk_id,
                corpus_type=chunk.corpus_type,
                document_id=chunk.document_id,
                document_version=chunk.document_version,
                title_or_filename=chunk.title_or_filename,
                page_number=chunk.page_number,
                paragraph_index=chunk.paragraph_index,
                char_start=chunk.char_start,
                char_end=chunk.char_end,
                content=chunk.content,
                score=rrf_scores[chunk_id],
                citation_code=chunk.citation_code,
                case_id=chunk.case_id,
                complaint_id=chunk.complaint_id,
            )
            for chunk_id, chunk in by_id.items()
        ),
        key=lambda item: item.score,
        reverse=True,
    )

    if not fused:
        return []

    rerank_provider = reranker or get_rerank_provider()
    reranked = await rerank_provider.rerank(
        query,
        [RerankCandidate(chunk_id=str(item.chunk_id), content=item.content, base_score=item.score) for item in fused],
        top_k=top_k,
    )
    score_map = {UUID(item.chunk_id): item.score for item in reranked}
    ordered = [
        RetrievedChunk(
            chunk_id=by_id[cid].chunk_id,
            corpus_type=by_id[cid].corpus_type,
            document_id=by_id[cid].document_id,
            document_version=by_id[cid].document_version,
            title_or_filename=by_id[cid].title_or_filename,
            page_number=by_id[cid].page_number,
            paragraph_index=by_id[cid].paragraph_index,
            char_start=by_id[cid].char_start,
            char_end=by_id[cid].char_end,
            content=by_id[cid].content,
            score=score_map[cid],
            citation_code=by_id[cid].citation_code,
            case_id=by_id[cid].case_id,
            complaint_id=by_id[cid].complaint_id,
        )
        for cid in score_map
        if cid in by_id
    ]
    ordered.sort(key=lambda item: item.score, reverse=True)
    return ordered[:top_k]
