from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.auth import get_current_user
from app.core.database import get_db
from app.models.ai_control import CaseAIAnalysis, ControlPlaneAuditEvent, ControlPlaneIdentity
from app.models.models import Case, Document, User
from app.schemas.case_ai import (
    AnalysisRequest,
    CaseAIAnalysisResponse,
    CaseAnalysisResult,
    RagSearchResponse,
    RetrievedChunkResponse,
)
from app.services.case_access import require_case_access
from app.services.case_ai import CaseDocumentEvidence, build_case_analysis, parse_case_analysis_result
from app.services.rag import hybrid_search, resolve_permitted_scopes

router = APIRouter(prefix="/cases/{case_id}/ai", tags=["Case intelligence"])
Db = Annotated[AsyncSession, Depends(get_db)]
CurrentUser = Annotated[User, Depends(get_current_user)]


async def load_case_evidence(db: AsyncSession, case: Case) -> list[CaseDocumentEvidence]:
    records = await db.scalars(
        select(Document)
        .where(
            or_(Document.case_id == case.id, Document.complaint_id == case.complaint_id),
            Document.is_current.is_(True),
            Document.malware_scan_status == "clean",
            Document.processing_status == "completed",
            Document.extraction_status == "completed",
            Document.retrieval_status == "indexed",
        )
        .order_by(Document.created_at, Document.id)
    )
    return [
        CaseDocumentEvidence(
            id=document.id,
            file_name=document.file_name,
            version=document.version,
            extracted_text=document.extracted_text,
            extraction_status=document.extraction_status,
        )
        for document in records
    ]


async def require_identity_scope(
    db: AsyncSession,
    user: User,
    identity_id: UUID,
    case_id: UUID,
    scope: str,
) -> ControlPlaneIdentity:
    identity = await db.scalar(
        select(ControlPlaneIdentity).where(
            ControlPlaneIdentity.id == identity_id,
            ControlPlaneIdentity.user_id == user.id,
            ControlPlaneIdentity.case_id == case_id,
            ControlPlaneIdentity.is_active.is_(True),
        )
    )
    if not identity or scope not in identity.scopes:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="A matching scoped identity is required.")
    return identity


async def create_analysis_record(
    db: AsyncSession,
    case: Case,
    user: User,
    analysis_type,
) -> CaseAnalysisResult:
    result = build_case_analysis(case.id, await load_case_evidence(db, case), analysis_type)
    db.add(
        CaseAIAnalysis(
            id=result.analysis_id,
            case_id=case.id,
            requested_by_id=user.id,
            analysis_type=result.analysis_type.value,
            result=result.model_dump(mode="json"),
        )
    )
    db.add(
        ControlPlaneAuditEvent(
            case_id=case.id,
            actor_id=user.id,
            action="analysis.created",
            details={"analysis_id": str(result.analysis_id), "analysis_type": result.analysis_type.value},
        )
    )
    return result


@router.post("/analyses", response_model=CaseAIAnalysisResponse, status_code=status.HTTP_201_CREATED)
async def create_case_analysis(
    case_id: UUID,
    payload: AnalysisRequest,
    db: Db,
    user: CurrentUser,
):
    case = await db.get(Case, case_id)
    if not case:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Case not found.")
    await require_case_access(db, case, user)
    await require_identity_scope(db, user, payload.identity_id, case_id, "analysis:run")
    result = await create_analysis_record(db, case, user, payload.analysis_type)
    await db.commit()
    return result


@router.get("/analyses/{analysis_id}", response_model=CaseAIAnalysisResponse)
async def get_case_analysis(case_id: UUID, analysis_id: UUID, db: Db, user: CurrentUser):
    case = await db.get(Case, case_id)
    if not case:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Case not found.")
    await require_case_access(db, case, user)
    identity = await db.scalar(
        select(ControlPlaneIdentity).where(
            ControlPlaneIdentity.user_id == user.id,
            ControlPlaneIdentity.case_id == case_id,
            ControlPlaneIdentity.is_active.is_(True),
        )
    )
    if not identity or "analysis:read" not in identity.scopes:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Analysis read scope is required.")
    analysis = await db.scalar(
        select(CaseAIAnalysis).where(CaseAIAnalysis.id == analysis_id, CaseAIAnalysis.case_id == case_id)
    )
    if not analysis:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Analysis not found.")
    try:
        return parse_case_analysis_result(analysis.result)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)) from exc


@router.get("/search", response_model=RagSearchResponse)
async def search_case_knowledge(
    case_id: UUID,
    db: Db,
    user: CurrentUser,
    q: str = Query(min_length=2, max_length=500),
    top_k: int = Query(default=5, ge=1, le=20),
):
    """
    Hybrid (semantic + lexical) search over the institutional legal corpus and
    this case's evidence, restricted to the caller's record-level ACL scope.

    Results are retrieval aids, always marked verified=false. They are not
    findings or decisions.
    """
    case = await db.get(Case, case_id)
    if not case:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Case not found.")
    await require_case_access(db, case, user)

    scopes = await resolve_permitted_scopes(
        db, user, requested_case_id=case.id, requested_complaint_id=case.complaint_id
    )
    # The ACL service must confirm the caller actually holds this case.
    if case.id not in scopes.case_ids and case.complaint_id not in scopes.complaint_ids:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Case search scope was not granted.")

    try:
        chunks = await hybrid_search(
            db,
            q,
            scopes,
            corpora=("institutional", "case_evidence"),
            top_k=top_k,
        )
    except Exception as exc:  # provider errors (embedding unavailable, etc.)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Search is temporarily unavailable. The embedding provider may not be ready.",
        ) from exc

    return RagSearchResponse(
        query=q,
        case_id=case.id,
        results=[
            RetrievedChunkResponse(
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
                score=chunk.score,
                citation_code=chunk.citation_code,
                case_id=chunk.case_id,
                complaint_id=chunk.complaint_id,
            )
            for chunk in chunks
        ],
        generated_at=datetime.now(timezone.utc).isoformat(),
    )
