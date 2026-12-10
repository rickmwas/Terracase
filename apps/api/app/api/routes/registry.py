from datetime import datetime, timezone
import json
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.routes.auth import get_current_user, record_audit
from app.core.database import get_db
from app.models.base import RoleName
from app.models.models import (
    AuditLog,
    BackgroundJob,
    Case,
    CaseActivity,
    Complaint,
    ComplaintStatus,
    ComplaintAssessment,
    ComplaintInformationRequest,
    ComplaintStatusHistory,
    Notification,
    User,
)
from app.schemas.complaints import CaseResponse, InformationRequestCreate, ReviewRequest
from app.services.reference_service import generate_case_reference

router = APIRouter(prefix="/registry", tags=["Registry"])


def require_registry(user: User) -> User:
    if user.role.name not in {RoleName.REGISTRY_OFFICER, RoleName.ADMIN}:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Registry permissions required")
    return user


@router.get("/complaints")
async def list_complaints(
    search: str | None = None,
    status_filter: str | None = None,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    require_registry(user)
    statement = select(Complaint).options(
        selectinload(Complaint.case),
        selectinload(Complaint.assessments),
    ).order_by(Complaint.created_at.desc())
    if search:
        term = f"%{search.strip()}%"
        statement = statement.where(Complaint.reference.ilike(term) | Complaint.title.ilike(term) | Complaint.advocate_name.ilike(term))
    if status_filter:
        statement = statement.where(Complaint.status == status_filter)
    result = await db.execute(statement)
    complaints = result.scalars().all()
    return [
        {
            "id": str(item.id),
            "reference": item.reference,
            "title": item.title,
            "category": item.category,
            "advocate_name": item.advocate_name,
            "status": item.status.value,
            "completeness_status": item.completeness_status,
            "created_at": item.created_at.isoformat(),
            "case_reference": item.case.reference if item.case else None,
        }
        for item in complaints
    ]


async def get_complaint_for_registry(complaint_id: UUID, db: AsyncSession) -> Complaint:
    result = await db.execute(
        select(Complaint).options(
            selectinload(Complaint.complainant),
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
    return complaint


@router.get("/complaints/{complaint_id}")
async def registry_complaint_detail(
    complaint_id: UUID,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    require_registry(user)
    complaint = await get_complaint_for_registry(complaint_id, db)
    latest_assessment = max(complaint.assessments, key=lambda item: item.created_at, default=None)
    assessment = None
    if latest_assessment:
        assessment = {
            "id": str(latest_assessment.id),
            "status": latest_assessment.status,
            "completeness_score": latest_assessment.completeness_score,
            "missing_information": json.loads(latest_assessment.missing_information),
            "missing_documents": json.loads(latest_assessment.missing_documents),
            "unclear_statements": json.loads(latest_assessment.unclear_statements),
            "clarification_questions": json.loads(latest_assessment.clarification_questions),
            "extracted_key_information": json.loads(latest_assessment.extracted_key_information),
            "explanation": latest_assessment.explanation,
            "jurisdiction_concern": latest_assessment.jurisdiction_concern,
            "confidence": latest_assessment.confidence,
            "provider": latest_assessment.provider,
            "created_at": latest_assessment.created_at.isoformat(),
        }
    return {
        "complaint": {
            "id": str(complaint.id),
            "reference": complaint.reference,
            "title": complaint.title,
            "description": complaint.description,
            "category": complaint.category,
            "status": complaint.status.value,
            "created_at": complaint.created_at.isoformat(),
            "complainant": {"name": complaint.complainant.full_name, "email": complaint.complainant.email},
            "advocate": {
                "name": complaint.advocate_name,
                "law_firm": complaint.advocate_law_firm,
                "reference": complaint.advocate_reference,
                "contact": complaint.advocate_contact,
            },
            "incident_date": complaint.incident_date.isoformat() if complaint.incident_date else None,
            "amount_involved": complaint.amount_involved,
            "claimed_amount": str(complaint.claimed_amount) if complaint.claimed_amount is not None else None,
            "claimed_currency": complaint.claimed_currency,
            "matter_reference": complaint.matter_reference,
            "other_parties": complaint.other_parties,
        },
        "documents": [
            {
                "id": str(document.id),
                "file_name": document.file_name,
                "category": document.category,
                "file_size": document.file_size,
                "processing_status": document.processing_status,
                "extraction_status": document.extraction_status,
                "malware_scan_status": document.malware_scan_status,
                "uploaded_at": document.created_at.isoformat(),
            }
            for document in complaint.documents
        ],
        "assessment": assessment,
        "information_requests": [
            {
                "id": str(item.id),
                "message": item.message,
                "required_items": json.loads(item.required_items),
                "resolved_at": item.resolved_at.isoformat() if item.resolved_at else None,
                "created_at": item.created_at.isoformat(),
            }
            for item in complaint.information_requests
        ],
        "timeline": [
            {
                "to_status": item.to_status,
                "note": item.note,
                "created_at": item.created_at.isoformat(),
            }
            for item in sorted(complaint.status_history, key=lambda value: value.created_at)
        ],
    }


@router.post("/complaints/{complaint_id}/request-information")
async def request_information(
    complaint_id: UUID,
    payload: InformationRequestCreate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    require_registry(user)
    complaint = await get_complaint_for_registry(complaint_id, db)
    old_status = complaint.status.value
    information_request = ComplaintInformationRequest(
        complaint_id=complaint.id,
        requested_by_id=user.id,
        message=payload.message.strip(),
        required_items=json.dumps(payload.required_items),
    )
    db.add(information_request)
    complaint.status = ComplaintStatus.AWAITING_INFORMATION
    complaint.completeness_status = "requires_clarification"
    db.add(ComplaintStatusHistory(
        complaint_id=complaint.id,
        actor_id=user.id,
        from_status=old_status,
        to_status="awaiting_information",
        note="Registry officer requested additional information",
    ))
    db.add(Notification(
        user_id=complaint.complainant_id,
        title="Additional information requested",
        body=f"TerraCase requires additional information for complaint {complaint.reference}.",
        channel="in_app",
    ))
    await record_audit(db, "complaint_information_requested", user.id, request, str(complaint.id))
    await db.commit()
    # If the complainant prefers voice communication, queue a call-link reminder
    complainant = await db.get(User, complaint.complainant_id)
    if complainant and getattr(complainant, "preferred_communication", None) == "voice":
        await db.refresh(complainant)
        from app.models.models import VoiceCallJob as _VCJ
        voice_job = _VCJ(
            idempotency_key=f"info_req:{information_request.id}",
            purpose="information_request",
            reference=complaint.reference,
            case_status="awaiting_information",
            communication_preference="voice",
            contact_consent=True,
            is_synthetic=False,
            status="queued",
            scheduled_at=__import__("datetime").datetime.now(__import__("datetime").timezone.utc),
            max_attempts=3,
            requested_by_id=complaint.complainant_id,
        )
        db.add(voice_job)
        await db.flush()
        db.add(BackgroundJob(
            task_type="voice_reminder",
            entity_type="voice_call_job",
            entity_id=str(voice_job.id),
            status="queued",
            idempotency_key=f"voice_remind:{information_request.id}",
        ))
        await db.commit()
    return {"id": str(information_request.id), "status": "awaiting_information"}


@router.post("/complaints/{complaint_id}/review")
async def review_complaint(
    complaint_id: UUID,
    payload: ReviewRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    require_registry(user)
    complaint = await get_complaint_for_registry(complaint_id, db)
    allowed = {"registry_review", "out_of_scope", "assessment"}
    if payload.status not in allowed:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid registry status")
    old_status = complaint.status.value
    try:
        complaint.status = ComplaintStatus(payload.status)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid registry status") from exc
    complaint.completeness_status = "registry_reviewed" if payload.status == "registry_review" else payload.status
    db.add(ComplaintStatusHistory(
        complaint_id=complaint.id,
        actor_id=user.id,
        from_status=old_status,
        to_status=payload.status,
        note=payload.note,
    ))
    if payload.status == "out_of_scope":
        complaint.completeness_status = "potentially_out_of_scope"
    await record_audit(db, "complaint_registry_review", user.id, request, str(complaint.id))
    await db.commit()
    return {"status": payload.status}


@router.post("/complaints/{complaint_id}/register-case", response_model=CaseResponse)
async def register_case(
    complaint_id: UUID,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    require_registry(user)
    complaint = await get_complaint_for_registry(complaint_id, db)
    existing = await db.scalar(select(Case).where(Case.complaint_id == complaint.id))
    if existing:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="A case is already registered for this complaint")
    try:
        async with db.begin_nested():
            case = Case(
                reference=generate_case_reference(),
                complaint_id=complaint.id,
                status="open",
                category=complaint.category,
                registered_by_id=user.id,
                registered_at=datetime.now(timezone.utc),
            )
            db.add(case)
            await db.flush()
            complaint.status = ComplaintStatus.CASE_REGISTERED
            complaint.completeness_status = "complete"
            db.add(ComplaintStatusHistory(
                complaint_id=complaint.id,
                actor_id=user.id,
                from_status="registry_review",
                to_status="case_registered",
                note="Formal case registered by registry officer",
            ))
            db.add(CaseActivity(
                case_id=case.id,
                actor_id=user.id,
                activity_type="case_registered",
                description=f"Case registered for complaint {complaint.reference}",
            ))
            db.add(Notification(
                user_id=complaint.complainant_id,
                title="Case registered",
                body=f"Your complaint {complaint.reference} has been registered as case {case.reference}.",
                channel="in_app",
            ))
            await record_audit(db, "case_registered", user.id, request, str(case.id))
        await db.commit()
    except Exception:
        await db.rollback()
        raise
    return CaseResponse(
        id=str(case.id),
        reference=case.reference,
        complaint_id=str(case.complaint_id),
        status=case.status.value if hasattr(case.status, "value") else str(case.status),
        registered_at=case.registered_at,
        created_at=case.created_at,
    )
