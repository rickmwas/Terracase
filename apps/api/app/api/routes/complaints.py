import json
from datetime import datetime, timezone
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile, status
from fastapi.responses import Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.routes.auth import get_current_user, record_audit
from app.core.config import get_settings
from app.core.database import get_db
from app.models.base import RoleName
from app.models.models import (
    Case,
    CaseActivity,
    Complaint,
    ComplaintStatus,
    ComplaintAssessment,
    ComplaintInformationRequest,
    ComplaintResponse,
    ComplaintStatusHistory,
    ComplaintCategory,
    Document,
    DocumentProcessingJob,
    BackgroundJob,
    FinancialObligation,
    FinancialTransaction,
    Notification,
    User,
)
from app.schemas.complaints import (
    AssessmentResponse,
    CaseResponse,
    ComplaintCreate,
    ComplaintDetail,
    ComplaintResponseCreate,
    ComplaintResponse as ComplaintListResponse,
    InformationRequestCreate,
    ReviewRequest,
)
from app.services.reference_service import generate_case_reference, generate_complaint_reference
from app.services.storage import get_document_storage, reject_mismatched_upload
from app.services.ai import AssessmentProviderError, get_assessment_provider
from app.services.documents import DocumentExtractionError, MalwareScanResult, scan_document, extract_document_text as extract_stored_document_text

router = APIRouter(prefix="/complaints", tags=["Complaints"])
storage = get_document_storage()
settings = get_settings()
ALLOWED_TYPES = {
    "application/pdf",
    "image/jpeg",
    "image/png",
    "text/plain",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}
MAX_UPLOAD_SIZE = 10 * 1024 * 1024


def complaint_response(complaint: Complaint) -> ComplaintListResponse:
    return ComplaintListResponse(
        id=str(complaint.id),
        reference=complaint.reference,
        title=complaint.title,
        category=complaint.category,
        status=complaint.status.value,
        completeness_status=complaint.completeness_status,
        advocate_name=complaint.advocate_name,
        incident_date=complaint.incident_date,
        amount_involved=complaint.amount_involved,
        claimed_amount=complaint.claimed_amount,
        claimed_currency=complaint.claimed_currency,
        created_at=complaint.created_at,
        updated_at=complaint.updated_at,
        case_reference=complaint.case.reference if complaint.case else None,
    )


def require_registry(user: User) -> User:
    if user.role.name not in {RoleName.REGISTRY_OFFICER, RoleName.ADMIN}:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Registry permissions required")
    return user


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_complaint(
    payload: ComplaintCreate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if user.role.name != RoleName.COMPLAINANT:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only complainants may submit complaints")
    if not payload.declaration_accepted or not payload.privacy_accepted:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Declaration and privacy acknowledgements are required")
    complaint = Complaint(
        reference=generate_complaint_reference(),
        title=payload.title.strip(),
        description=payload.description.strip(),
        category=payload.category.strip(),
        status=ComplaintStatus.SUBMITTED,
        complainant_id=user.id,
        advocate_name=payload.advocate_name.strip() if payload.advocate_name else None,
        advocate_law_firm=payload.advocate_law_firm.strip() if payload.advocate_law_firm else None,
        advocate_reference=payload.advocate_reference.strip() if payload.advocate_reference else None,
        advocate_contact=payload.advocate_contact.strip() if payload.advocate_contact else None,
        complainant_phone=payload.complainant_phone.strip() if payload.complainant_phone else None,
        complainant_address=payload.complainant_address.strip() if payload.complainant_address else None,
        preferred_communication=payload.preferred_communication,
        incident_date=payload.incident_date,
        amount_involved=payload.amount_involved.strip() if payload.amount_involved else None,
        claimed_amount=payload.claimed_amount,
        claimed_currency=payload.claimed_currency,
        matter_reference=payload.matter_reference.strip() if payload.matter_reference else None,
        other_parties=payload.other_parties.strip() if payload.other_parties else None,
        declaration_accepted=True,
        privacy_accepted=True,
        completeness_status="pending",
    )
    db.add(complaint)
    await db.flush()
    db.add(ComplaintStatusHistory(
        complaint_id=complaint.id,
        actor_id=user.id,
        from_status=None,
        to_status="submitted",
        note="Complaint submitted by complainant",
    ))
    db.add(Notification(
        user_id=user.id,
        title="Complaint submitted",
        body=f"Your complaint {complaint.reference} was submitted for preliminary assessment.",
        channel="in_app",
    ))
    await record_audit(db, "complaint_submitted", user.id, request, str(complaint.id))
    await db.commit()
    await db.refresh(complaint, attribute_names=["case"])
    return complaint_response(complaint)


@router.get("/my")
async def my_complaints(
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    result = await db.execute(
        select(Complaint).options(selectinload(Complaint.case)).where(
            Complaint.complainant_id == user.id
        ).order_by(Complaint.created_at.desc())
    )
    return [complaint_response(item) for item in result.scalars().all()]


@router.get("/categories")
async def list_complaint_categories(db: AsyncSession = Depends(get_db)):
    categories = await db.scalars(
        select(ComplaintCategory)
        .where(ComplaintCategory.active.is_(True))
        .order_by(ComplaintCategory.name)
    )
    return [
        {"id": str(category.id), "name": category.name, "description": category.description}
        for category in categories
    ]


async def get_owned_complaint(complaint_id: UUID, user: User, db: AsyncSession) -> Complaint:
    result = await db.execute(
        select(Complaint).options(
            selectinload(Complaint.case),
            selectinload(Complaint.documents),
            selectinload(Complaint.assessments),
            selectinload(Complaint.information_requests),
            selectinload(Complaint.responses),
            selectinload(Complaint.status_history),
        ).where(Complaint.id == complaint_id)
    )
    complaint = result.scalar_one_or_none()
    if not complaint:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Complaint not found")
    if complaint.complainant_id != user.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Complaint access denied")
    return complaint


@router.get("/{complaint_id}")
async def get_complaint(
    complaint_id: UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    complaint = await get_owned_complaint(complaint_id, user, db)
    data = ComplaintDetail(
        id=str(complaint.id),
        reference=complaint.reference,
        title=complaint.title,
        description=complaint.description,
        category=complaint.category,
        status=complaint.status.value,
        completeness_status=complaint.completeness_status,
        advocate_name=complaint.advocate_name,
        advocate_law_firm=complaint.advocate_law_firm,
        advocate_reference=complaint.advocate_reference,
        advocate_contact=complaint.advocate_contact,
        complainant_phone=complaint.complainant_phone,
        complainant_address=complaint.complainant_address,
        preferred_communication=complaint.preferred_communication,
        incident_date=complaint.incident_date,
        amount_involved=complaint.amount_involved,
        claimed_amount=complaint.claimed_amount,
        claimed_currency=complaint.claimed_currency,
        matter_reference=complaint.matter_reference,
        other_parties=complaint.other_parties,
        created_at=complaint.created_at,
        updated_at=complaint.updated_at,
        case_reference=complaint.case.reference if complaint.case else None,
        information_requests=[
            {
                "id": item.id,
                "message": item.message,
                "required_items": json.loads(item.required_items),
                "resolved_at": item.resolved_at,
                "created_at": item.created_at,
            }
            for item in complaint.information_requests
        ],
    )
    return data


@router.post("/{complaint_id}/documents")
async def upload_document(
    complaint_id: UUID,
    request: Request,
    document_type: str = "Other",
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    complaint = await get_owned_complaint(complaint_id, user, db)
    content = await file.read(MAX_UPLOAD_SIZE + 1)
    if len(content) > MAX_UPLOAD_SIZE:
        raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="File exceeds 10 MB")
    if file.content_type not in ALLOWED_TYPES:
        raise HTTPException(status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, detail="Unsupported document type")
    reject_mismatched_upload(content, file.content_type)
    # Malware scan before persisting
    scan_result = scan_document(content)
    if scan_result == MalwareScanResult.INFECTED:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="The uploaded file was rejected by the malware scanner.",
        )
    if scan_result == MalwareScanResult.ERROR:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Malware scanning is temporarily unavailable. Please try again shortly.",
        )
    if not document_type.strip():
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Document type is required")
    _, storage_key = storage.save(str(complaint.id), file.filename or "document", content)
    document = Document(
        complaint_id=complaint.id,
        file_name=file.filename or "document",
        storage_key=storage_key,
        content_type=file.content_type or "application/octet-stream",
        file_size=len(content),
        category=document_type.strip(),
        processing_status="queued",
        extraction_status="queued",
        malware_scan_status=scan_result.value,
        uploaded_by_id=user.id,
    )
    db.add(document)
    await db.flush()
    idempotency_key = f"document:{document.id}:extract"
    db.add(DocumentProcessingJob(
        document_id=document.id,
        operation="text_extraction",
        provider=settings.ocr_provider if file.content_type != "text/plain" else "local",
        status="queued",
        idempotency_key=idempotency_key,
    ))
    db.add(BackgroundJob(
        task_type="document_extract",
        entity_type="document",
        entity_id=str(document.id),
        status="queued",
        idempotency_key=idempotency_key,
    ))
    await record_audit(db, "complaint_document_uploaded", user.id, request, str(complaint.id))
    await db.commit()
    return {"id": str(document.id), "file_name": document.file_name, "processing_status": document.processing_status}


@router.get("/{complaint_id}/documents")
async def list_complaint_documents(
    complaint_id: UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    complaint = await get_owned_complaint(complaint_id, user, db)
    document_ids = [document.id for document in complaint.documents]
    processing_jobs = list(await db.scalars(
        select(DocumentProcessingJob).where(
            DocumentProcessingJob.document_id.in_(document_ids)
        )
    )) if document_ids else []
    job_by_document = {job.document_id: job for job in processing_jobs}
    return [
        {
            "id": str(document.id),
            "file_name": document.file_name,
            "category": document.category,
            "content_type": document.content_type,
            "file_size": document.file_size,
            "processing_status": document.processing_status,
            "extraction_status": document.extraction_status,
            "processing_error": (
                job_by_document[document.id].error_message
                if document.id in job_by_document
                else None
            ),
            "character_count": len(document.extracted_text) if document.extracted_text else None,
            "uploaded_at": document.created_at.isoformat(),
        }
        for document in sorted(complaint.documents, key=lambda item: item.created_at, reverse=True)
    ]


@router.post("/{complaint_id}/documents/{document_id}/extract")
async def extract_document_text(
    complaint_id: UUID,
    document_id: UUID,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    complaint = await get_owned_complaint(complaint_id, user, db)
    document = await db.scalar(
        select(Document)
        .where(Document.id == document_id, Document.complaint_id == complaint.id)
        .with_for_update()
    )
    if not document:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")
    if document.extraction_status == "completed":
        return {
            "document_id": str(document.id),
            "extraction_status": document.extraction_status,
            "character_count": len(document.extracted_text or ""),
        }
    if document.content_type == "text/plain" and document.extraction_status != "processing":
        try:
            extracted_text = extract_stored_document_text(
                storage, document.storage_key, document.content_type
            )
        except FileNotFoundError as exc:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Stored document unavailable",
            ) from exc
        except DocumentExtractionError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=str(exc),
            ) from exc
        document.extracted_text = extracted_text
        document.extracted_at = datetime.now(timezone.utc)
        document.extraction_status = "completed"
        document.processing_status = "completed"
        idempotency_key = f"document:{document.id}:extract"
        processing_job = await db.scalar(
            select(DocumentProcessingJob).where(
                DocumentProcessingJob.idempotency_key == idempotency_key
            )
        )
        background_job = await db.scalar(
            select(BackgroundJob).where(
                BackgroundJob.idempotency_key == idempotency_key
            )
        )
        if processing_job:
            processing_job.status = "completed"
            processing_job.error_message = None
        if background_job:
            background_job.status = "completed"
            background_job.error_message = None
        await record_audit(db, "document_text_extracted", user.id, request, str(document.id))
        await db.commit()
        return {
            "document_id": str(document.id),
            "extraction_status": document.extraction_status,
            "character_count": len(extracted_text),
        }
    if document.extraction_status != "processing":
        idempotency_key = f"document:{document.id}:extract"
        processing_job = await db.scalar(
            select(DocumentProcessingJob).where(
                DocumentProcessingJob.idempotency_key == idempotency_key
            )
        )
        background_job = await db.scalar(
            select(BackgroundJob).where(BackgroundJob.idempotency_key == idempotency_key)
        )
        document.processing_status = "queued"
        document.extraction_status = "queued"
        if processing_job:
            processing_job.status = "queued"
            processing_job.error_message = None
        else:
            db.add(DocumentProcessingJob(
                document_id=document.id,
                operation="text_extraction",
                provider=settings.ocr_provider if document.content_type != "text/plain" else "local",
                status="queued",
                idempotency_key=idempotency_key,
            ))
        if background_job:
            background_job.status = "queued"
            background_job.error_message = None
            background_job.next_attempt_at = None
        else:
            db.add(BackgroundJob(
                task_type="document_extract",
                entity_type="document",
                entity_id=str(document.id),
                status="queued",
                idempotency_key=idempotency_key,
            ))
    await record_audit(db, "document_text_extraction_queued", user.id, request, str(document.id))
    await db.commit()
    response.status_code = status.HTTP_202_ACCEPTED
    return {
        "document_id": str(document.id),
        "extraction_status": document.extraction_status,
    }


@router.get("/{complaint_id}/documents/{document_id}/text")
async def get_document_text(
    complaint_id: UUID,
    document_id: UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    complaint = await get_owned_complaint(complaint_id, user, db)
    document = await db.scalar(
        select(Document).where(
            Document.id == document_id,
            Document.complaint_id == complaint.id,
        )
    )
    if not document:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")
    if document.extraction_status != "completed":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Document extraction is {document.extraction_status}.",
        )
    return {"document_id": str(document.id), "text": document.extracted_text or ""}


@router.get("/{complaint_id}/documents/{document_id}")
async def download_document(
    complaint_id: UUID,
    document_id: UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    complaint = await get_owned_complaint(complaint_id, user, db)
    document = await db.get(Document, document_id)
    if not document or document.complaint_id != complaint.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")
    try:
        content = storage.read(document.storage_key)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Stored document unavailable") from exc
    return Response(
        content=content,
        media_type=document.content_type,
        headers={"Content-Disposition": f"inline; filename*=UTF-8''{quote(document.file_name, safe='')}"},
    )


@router.post("/{complaint_id}/responses")
async def respond_to_information_request(
    complaint_id: UUID,
    payload: ComplaintResponseCreate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    complaint = await get_owned_complaint(complaint_id, user, db)
    if complaint.status != ComplaintStatus.AWAITING_INFORMATION:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This complaint is not awaiting information")

    open_requests = list(await db.scalars(
        select(ComplaintInformationRequest)
        .where(
            ComplaintInformationRequest.complaint_id == complaint.id,
            ComplaintInformationRequest.resolved_at.is_(None),
        )
        .order_by(ComplaintInformationRequest.created_at)
        .with_for_update()
    ))
    if not open_requests:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="There are no open information requests")

    if payload.request_id:
        information_request = next(
            (item for item in open_requests if item.id == payload.request_id),
            None,
        )
        if not information_request:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Open information request not found")
    elif len(open_requests) == 1:
        information_request = open_requests[0]
    else:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Select the information request being answered")

    information_request.resolved_at = datetime.now(timezone.utc)
    remaining_requests = len(open_requests) > 1
    response = ComplaintResponse(
        complaint_id=complaint.id,
        submitted_by_id=user.id,
        request_id=information_request.id,
        message=payload.message.strip(),
    )
    db.add(response)
    old_status = complaint.status.value
    if not remaining_requests:
        complaint.status = ComplaintStatus.REGISTRY_REVIEW
        complaint.completeness_status = "clarification_received"
    db.add(ComplaintStatusHistory(
        complaint_id=complaint.id,
        actor_id=user.id,
        from_status=old_status,
        to_status=complaint.status.value,
        note="Complainant submitted an information response",
    ))
    db.add(Notification(
        user_id=user.id,
        title="Response received",
        body=f"TerraCase recorded your additional response for complaint {complaint.reference}.",
        channel="in_app",
    ))
    await record_audit(db, "complaint_information_received", user.id, request, str(complaint.id))
    await db.commit()
    return {"id": str(response.id)}


@router.post("/{complaint_id}/assess")
async def assess_complaint(
    complaint_id: UUID,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    complaint = await get_owned_complaint(complaint_id, user, db)
    provider = get_assessment_provider()

    # Retrieve institutional legal context (public knowledge, not other
    # cases' evidence) plus this complaint's own indexed evidence, to ground
    # the assessment. Failures here degrade gracefully — the assessment can
    # still run ungrounded.
    institutional_context: list[dict] = []
    try:
        from app.services.rag import PermittedScopes, hybrid_search

        scopes = PermittedScopes(
            allow_institutional=True,
            case_ids=[complaint.case.id] if complaint.case else [],
            complaint_ids=[complaint.id],
        )
        chunks = await hybrid_search(
            db,
            f"{complaint.title} {complaint.category} {complaint.description[:300]}",
            scopes,
            corpora=("institutional", "case_evidence"),
            top_k=5,
        )
        institutional_context = [
            {
                "citation_code": chunk.citation_code or chunk.title_or_filename,
                "content": chunk.content,
                "source": chunk.corpus_type,
            }
            for chunk in chunks
        ]
    except Exception as exc:
        import logging
        logging.getLogger("terracase.assessment").warning(
            "RAG grounding unavailable during assessment: %s", exc
        )

    try:
        assessment_data = await provider.assess({
            "title": complaint.title,
            "description": complaint.description,
            "category": complaint.category,
            "incident_date": complaint.incident_date.isoformat() if complaint.incident_date else None,
            "amount_involved": complaint.amount_involved,
            "claimed_amount": str(complaint.claimed_amount) if complaint.claimed_amount is not None else None,
            "claimed_currency": complaint.claimed_currency,
            "document_count": len(complaint.documents),
            "institutional_context": institutional_context,
        })
    except AssessmentProviderError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc
    assessment = ComplaintAssessment(
        complaint_id=complaint.id,
        status=assessment_data.status,
        completeness_score=assessment_data.completeness_score,
        missing_information=json.dumps(assessment_data.missing_information),
        missing_documents=json.dumps(assessment_data.missing_documents),
        unclear_statements=json.dumps(assessment_data.unclear_statements),
        clarification_questions=json.dumps(assessment_data.clarification_questions),
        extracted_key_information=json.dumps(assessment_data.extracted_key_information),
        explanation=assessment_data.explanation,
        jurisdiction_concern=assessment_data.jurisdiction_concern,
        confidence=assessment_data.confidence,
        provider=provider.name,
    )
    db.add(assessment)
    complaint.completeness_status = assessment_data.status
    db.add(ComplaintStatusHistory(
        complaint_id=complaint.id,
        actor_id=user.id,
        from_status=complaint.status.value,
        to_status=complaint.status.value,
        note=f"AI assessment {assessment_data.status}",
    ))
    await record_audit(db, "complaint_assessment_requested", user.id, request, str(complaint.id))
    await db.commit()
    return {
        "id": str(assessment.id),
        "status": assessment.status,
        "provider": assessment.provider,
        "explanation": assessment.explanation,
    }


@router.get("/{complaint_id}/assessment")
async def get_assessment(
    complaint_id: UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    complaint = await get_owned_complaint(complaint_id, user, db)
    if not complaint.assessments:
        return None
    assessment = max(complaint.assessments, key=lambda item: item.created_at)
    return AssessmentResponse(
        id=str(assessment.id),
        status=assessment.status,
        completeness_score=assessment.completeness_score,
        missing_information=json.loads(assessment.missing_information),
        missing_documents=json.loads(assessment.missing_documents),
        unclear_statements=json.loads(assessment.unclear_statements),
        clarification_questions=json.loads(assessment.clarification_questions),
        extracted_key_information=json.loads(assessment.extracted_key_information),
        explanation=assessment.explanation,
        jurisdiction_concern=assessment.jurisdiction_concern,
        confidence=assessment.confidence,
        provider=assessment.provider,
        created_at=assessment.created_at,
    )


@router.get("/{complaint_id}/timeline")
async def complaint_timeline(
    complaint_id: UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    complaint = await get_owned_complaint(complaint_id, user, db)
    return [
        {
            "to_status": item.to_status,
            "created_at": item.created_at.isoformat(),
        }
        for item in sorted(complaint.status_history, key=lambda value: value.created_at)
    ]


@router.get("/{complaint_id}/financials")
async def complaint_financials(
    complaint_id: UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """
    Public-safe financial summary for the complainant.

    Shows obligations, amounts paid, and remaining balances for the case
    linked to this complaint. Never exposes transaction detail, internal
    notes, or reconciliation records.
    """
    complaint = await get_owned_complaint(complaint_id, user, db)
    case = complaint.case
    if not case:
        return {
            "obligations": [],
            "total_owed": "0.00",
            "total_paid": "0.00",
            "currency": "KES",
        }

    from sqlalchemy import case as sql_case
    from decimal import Decimal as _Decimal

    obligations = list(await db.scalars(
        select(FinancialObligation)
        .where(FinancialObligation.case_id == case.id)
        .order_by(FinancialObligation.created_at)
    ))
    if not obligations:
        return {
            "obligations": [],
            "total_owed": "0.00",
            "total_paid": "0.00",
            "currency": "KES",
        }

    net_expr = sql_case(
        (FinancialTransaction.transaction_type == "payment", FinancialTransaction.amount),
        (FinancialTransaction.transaction_type == "refund", -FinancialTransaction.amount),
        else_=_Decimal("0.00"),
    )

    results: list[dict] = []
    total_owed = _Decimal("0.00")
    total_paid = _Decimal("0.00")
    primary_currency = obligations[0].currency

    for obligation in obligations:
        net_paid = await db.scalar(
            select(
                func.coalesce(func.sum(net_expr), _Decimal("0.00"))
            ).where(
                FinancialTransaction.obligation_id == obligation.id,
                FinancialTransaction.status == "reconciled",
                FinancialTransaction.transaction_type.in_(("payment", "refund")),
            )
        )
        paid = min(max(net_paid or _Decimal("0.00"), _Decimal("0.00")), obligation.amount)
        total_owed += obligation.amount
        total_paid += paid
        results.append({
            "id": str(obligation.id),
            "obligation_type": obligation.obligation_type,
            "amount": str(obligation.amount),
            "paid": str(paid),
            "remaining": str(obligation.amount - paid),
            "currency": obligation.currency,
            "status": obligation.status,
        })

    return {
        "obligations": results,
        "total_owed": str(total_owed),
        "total_paid": str(total_paid),
        "currency": primary_currency,
    }
