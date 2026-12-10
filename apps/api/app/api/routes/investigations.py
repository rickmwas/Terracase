from datetime import datetime, timezone
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from fastapi.responses import Response

from app.api.routes.auth import get_current_user, record_audit
from app.core.config import get_settings
from app.core.database import get_db
from app.models.base import RoleName
from app.models.models import (
    AudioBriefing,
    BackgroundJob,
    Case,
    CaseActivity,
    CaseBriefing,
    Complaint,
    Document,
    EvidenceObservation,
    InvestigationFinding,
    InvestigationNote,
    InterviewRecord,
    User,
)
from app.services.case_access import require_case_access
from app.services.storage import get_document_storage

router = APIRouter(prefix="/cases/{case_id}/investigation", tags=["Investigations"])
Db = Annotated[AsyncSession, Depends(get_db)]
CurrentUser = Annotated[User, Depends(get_current_user)]
settings = get_settings()
storage = get_document_storage()


class NoteRequest(BaseModel):
    body: str = Field(min_length=1, max_length=20000)


class EvidenceObservationRequest(BaseModel):
    document_id: UUID | None = None
    observation: str = Field(min_length=1, max_length=20000)


async def investigation_case(case_id: UUID, db: AsyncSession, user: User) -> Case:
    case = await db.get(Case, case_id)
    if not case:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Case not found")
    await require_case_access(db, case, user, write=True)
    return case


def require_investigator(user: User) -> None:
    if user.role.name not in {RoleName.ADMIN, RoleName.REGISTRY_OFFICER, RoleName.INVESTIGATOR}:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Investigation permissions required")


@router.get("/notes")
async def list_notes(case_id: UUID, db: Db, user: CurrentUser):
    case = await investigation_case(case_id, db, user)
    require_investigator(user)
    notes = await db.scalars(
        select(InvestigationNote)
        .where(InvestigationNote.case_id == case.id)
        .order_by(InvestigationNote.created_at.desc())
    )
    return [
        {"id": str(note.id), "author_id": str(note.author_id), "body": note.body, "visibility": note.visibility,
         "created_at": note.created_at.isoformat()}
        for note in notes
    ]


@router.post("/notes", status_code=status.HTTP_201_CREATED)
async def create_note(case_id: UUID, payload: NoteRequest, request: Request, db: Db, user: CurrentUser):
    case = await investigation_case(case_id, db, user)
    require_investigator(user)
    note = InvestigationNote(case_id=case.id, author_id=user.id, body=payload.body.strip())
    db.add(note)
    db.add(CaseActivity(case_id=case.id, actor_id=user.id, activity_type="investigation_note", description="Investigation note added"))
    await db.flush()
    await record_audit(db, "investigation_note_created", user.id, request, str(note.id))
    await db.commit()
    await db.refresh(note)
    return {"id": str(note.id), "case_id": str(case.id), "created_at": note.created_at.isoformat()}


@router.get("/evidence-observations")
async def list_evidence_observations(case_id: UUID, db: Db, user: CurrentUser):
    case = await investigation_case(case_id, db, user)
    require_investigator(user)
    observations = await db.scalars(
        select(EvidenceObservation)
        .where(EvidenceObservation.case_id == case.id)
        .order_by(EvidenceObservation.created_at.desc())
    )
    return [
        {"id": str(item.id), "document_id": str(item.document_id) if item.document_id else None,
         "author_id": str(item.author_id), "observation": item.observation, "verified": item.verified,
         "created_at": item.created_at.isoformat()}
        for item in observations
    ]


@router.post("/evidence-observations", status_code=status.HTTP_201_CREATED)
async def add_evidence_observation(
    case_id: UUID, payload: EvidenceObservationRequest, request: Request, db: Db, user: CurrentUser
):
    case = await investigation_case(case_id, db, user)
    require_investigator(user)
    if payload.document_id:
        complaint = await db.scalar(select(Complaint).where(Complaint.id == case.complaint_id))
        document = await db.scalar(
            select(Document).where(
                Document.id == payload.document_id,
                (Document.case_id == case.id) | (Document.complaint_id == complaint.id),
            )
        )
        if not document:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Evidence document not found for this case")
    observation = EvidenceObservation(
        case_id=case.id,
        document_id=payload.document_id,
        author_id=user.id,
        observation=payload.observation.strip(),
    )
    db.add(observation)
    db.add(CaseActivity(case_id=case.id, actor_id=user.id, activity_type="evidence_observation", description="Evidence observation recorded"))
    await db.flush()
    await record_audit(db, "evidence_observation_created", user.id, request, str(observation.id))
    await db.commit()
    return {"id": str(observation.id), "case_id": str(case.id), "verified": False}


@router.post("/briefings", status_code=status.HTTP_201_CREATED)
async def generate_briefing(case_id: UUID, request: Request, db: Db, user: CurrentUser):
    case = await db.scalar(select(Case).where(Case.id == case_id).with_for_update())
    if not case:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Case not found")
    await require_case_access(db, case, user, write=True)
    require_investigator(user)
    complaint = await db.get(Complaint, case.complaint_id)
    notes = list(await db.scalars(
        select(InvestigationNote)
        .where(InvestigationNote.case_id == case.id, InvestigationNote.visibility == "internal")
        .order_by(InvestigationNote.created_at)
    ))
    observations = list(await db.scalars(
        select(EvidenceObservation)
        .where(EvidenceObservation.case_id == case.id)
        .order_by(EvidenceObservation.created_at)
    ))
    version = (await db.scalar(
        select(func.max(CaseBriefing.version)).where(CaseBriefing.case_id == case.id)
    ) or 0) + 1
    content = "\n".join(
        [
            f"Case: {case.reference}",
            f"Status: {case.status.value}",
            f"Complaint title: {complaint.title}",
            f"Complaint category: {complaint.category}",
            f"Complaint description (as submitted):\n{complaint.description}",
            "Investigation notes:",
            *(f"- {note.created_at.date().isoformat()}: {note.body}" for note in notes),
            "Evidence observations:",
            *(f"- {item.observation}" for item in observations),
            "This briefing is a structured compilation of recorded case information, not an independent finding.",
        ]
    )
    briefing = CaseBriefing(
        case_id=case.id,
        created_by_id=user.id,
        version=version,
        content=content,
        status="draft",
    )
    db.add(briefing)
    db.add(CaseActivity(case_id=case.id, actor_id=user.id, activity_type="briefing_created", description=f"Briefing version {version} created"))
    await record_audit(db, "case_briefing_created", user.id, request, str(case.id))
    await db.commit()
    await db.refresh(briefing)
    return {"id": str(briefing.id), "version": briefing.version, "status": briefing.status, "content": briefing.content}


@router.get("/briefings")
async def list_briefings(case_id: UUID, db: Db, user: CurrentUser):
    case = await investigation_case(case_id, db, user)
    require_investigator(user)
    briefings = list(await db.scalars(
        select(CaseBriefing)
        .where(CaseBriefing.case_id == case.id)
        .order_by(CaseBriefing.version.desc())
    ))
    audio_records = list(await db.scalars(
        select(AudioBriefing).where(
            AudioBriefing.briefing_id.in_([item.id for item in briefings])
        )
    )) if briefings else []
    audio_by_briefing = {item.briefing_id: item for item in audio_records}
    return [
        {
            "id": str(item.id),
            "version": item.version,
            "status": item.status,
            "content": item.content,
            "approved_at": item.approved_at.isoformat() if item.approved_at else None,
            "created_at": item.created_at.isoformat(),
            "audio": (
                {
                    "id": str(audio.id),
                    "status": audio.status,
                    "provider": audio.provider,
                    "error_message": audio.error_message,
                }
                if (audio := audio_by_briefing.get(item.id))
                else None
            ),
        }
        for item in briefings
    ]


@router.post("/briefings/{briefing_id}/approve")
async def approve_briefing(
    case_id: UUID, briefing_id: UUID, request: Request, db: Db, user: CurrentUser
):
    case = await investigation_case(case_id, db, user)
    if user.role.name not in {RoleName.ADMIN, RoleName.REGISTRY_OFFICER}:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Registry approval required")
    briefing = await db.scalar(select(CaseBriefing).where(
        CaseBriefing.id == briefing_id, CaseBriefing.case_id == case.id
    ))
    if not briefing:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Briefing not found")
    if briefing.status != "draft":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Only draft briefings can be approved")
    if briefing.created_by_id == user.id:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Briefing author cannot approve their own briefing")
    briefing.status = "approved"
    briefing.approved_by_id = user.id
    briefing.approved_at = datetime.now(timezone.utc)
    await record_audit(db, "case_briefing_approved", user.id, request, str(briefing.id))
    await db.commit()
    return {"id": str(briefing.id), "status": briefing.status}


@router.post("/briefings/{briefing_id}/audio", status_code=status.HTTP_202_ACCEPTED)
async def request_audio_briefing(
    case_id: UUID, briefing_id: UUID, request: Request, db: Db, user: CurrentUser
):
    case = await investigation_case(case_id, db, user)
    require_investigator(user)
    briefing = await db.scalar(select(CaseBriefing).where(
        CaseBriefing.id == briefing_id, CaseBriefing.case_id == case.id
    ))
    if not briefing:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Briefing not found")
    if briefing.status != "approved":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Only approved briefings can be converted to audio")
    if settings.tts_provider.strip().lower() not in {"sapi", "pyttsx3"}:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Local Windows text-to-speech is not configured")
    audio = await db.scalar(select(AudioBriefing).where(AudioBriefing.briefing_id == briefing.id))
    job = await db.scalar(select(BackgroundJob).where(
        BackgroundJob.idempotency_key == f"tts:{briefing.id}"
    ))
    if audio and audio.status in {"queued", "processing", "completed"}:
        return {"id": str(audio.id), "status": audio.status, "provider": audio.provider}
    if not audio:
        audio = AudioBriefing(briefing_id=briefing.id, provider=settings.tts_provider, status="queued")
        db.add(audio)
    else:
        audio.provider = settings.tts_provider
        audio.status = "queued"
        audio.error_message = None
    if not job:
        db.add(BackgroundJob(
            task_type="tts_briefing",
            entity_type="case_briefing",
            entity_id=str(briefing.id),
            idempotency_key=f"tts:{briefing.id}",
        ))
    else:
        job.status = "queued"
        job.error_message = None
        job.next_attempt_at = None
    await db.flush()
    await record_audit(db, "case_audio_briefing_queued", user.id, request, str(briefing.id))
    await db.commit()
    return {"id": str(audio.id), "status": audio.status, "provider": audio.provider}


@router.get("/briefings/{briefing_id}/audio")
async def get_audio_briefing(case_id: UUID, briefing_id: UUID, db: Db, user: CurrentUser):
    case = await investigation_case(case_id, db, user)
    require_investigator(user)
    briefing = await db.scalar(
        select(CaseBriefing).where(
            CaseBriefing.id == briefing_id,
            CaseBriefing.case_id == case.id,
        )
    )
    if not briefing:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Briefing not found")
    audio = await db.scalar(
        select(AudioBriefing).where(AudioBriefing.briefing_id == briefing.id)
    )
    if not audio:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Audio has not been requested")
    return {
        "id": str(audio.id),
        "status": audio.status,
        "provider": audio.provider,
        "error_message": audio.error_message,
        "download_url": (
            f"/api/v1/cases/{case.id}/investigation/briefings/{briefing.id}/audio/file"
            if audio.status == "completed" and audio.storage_key
            else None
        ),
    }


@router.get("/briefings/{briefing_id}/audio/file")
async def download_audio_briefing(case_id: UUID, briefing_id: UUID, db: Db, user: CurrentUser):
    case = await investigation_case(case_id, db, user)
    require_investigator(user)
    audio = await db.scalar(
        select(AudioBriefing)
        .join(CaseBriefing, CaseBriefing.id == AudioBriefing.briefing_id)
        .where(
            CaseBriefing.id == briefing_id,
            CaseBriefing.case_id == case.id,
        )
    )
    if not audio:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Audio has not been requested")
    if audio.status != "completed" or not audio.storage_key:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Audio generation is {audio.status}.",
        )
    try:
        content = storage.read(audio.storage_key)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Generated audio file is unavailable") from exc
    return Response(
        content=content,
        media_type="audio/wav",
        headers={"Content-Disposition": f'attachment; filename="case-briefing-{briefing_id}.wav"'},
    )


# ---------------------------------------------------------------------------
# Structured findings
# ---------------------------------------------------------------------------

class FindingRequest(BaseModel):
    conclusion: str = Field(min_length=10, max_length=20000)
    recommendation: str = Field(min_length=10, max_length=20000)
    severity: Literal["minor", "moderate", "major", "severe"] = "moderate"
    status: Literal["draft", "final"] = "draft"


class InterviewRequest(BaseModel):
    interviewee_name: str = Field(min_length=1, max_length=255)
    interviewee_role: str | None = Field(default=None, max_length=255)
    interview_at: datetime
    summary: str = Field(min_length=10, max_length=20000)

    @field_validator("interview_at")
    @classmethod
    def require_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("interview_at must include a timezone")
        return value.astimezone(timezone.utc)


@router.get("/findings")
async def list_findings(case_id: UUID, db: Db, user: CurrentUser):
    case = await investigation_case(case_id, db, user)
    require_investigator(user)
    findings = await db.scalars(
        select(InvestigationFinding)
        .where(InvestigationFinding.case_id == case.id)
        .order_by(InvestigationFinding.created_at.desc())
    )
    return [
        {
            "id": str(item.id),
            "case_id": str(item.case_id),
            "author_id": str(item.author_id),
            "conclusion": item.conclusion,
            "recommendation": item.recommendation,
            "severity": item.severity,
            "status": item.status,
            "created_at": item.created_at.isoformat(),
        }
        for item in findings
    ]


@router.post("/findings", status_code=status.HTTP_201_CREATED)
async def create_finding(
    case_id: UUID, payload: FindingRequest, request: Request, db: Db, user: CurrentUser
):
    case = await investigation_case(case_id, db, user)
    require_investigator(user)
    finding = InvestigationFinding(
        case_id=case.id,
        author_id=user.id,
        conclusion=payload.conclusion.strip(),
        recommendation=payload.recommendation.strip(),
        severity=payload.severity,
        status=payload.status,
    )
    db.add(finding)
    db.add(CaseActivity(
        case_id=case.id,
        actor_id=user.id,
        activity_type="finding_recorded",
        description=f"Finding recorded ({payload.severity}, {payload.status})",
    ))
    await db.flush()
    await record_audit(db, "investigation_finding_created", user.id, request, str(finding.id))
    await db.commit()
    await db.refresh(finding)
    return {
        "id": str(finding.id),
        "case_id": str(case.id),
        "severity": finding.severity,
        "status": finding.status,
        "created_at": finding.created_at.isoformat(),
    }


@router.post("/findings/{finding_id}/finalize", status_code=status.HTTP_200_OK)
async def finalize_finding(
    case_id: UUID, finding_id: UUID, request: Request, db: Db, user: CurrentUser
):
    case = await investigation_case(case_id, db, user)
    require_investigator(user)
    finding = await db.scalar(
        select(InvestigationFinding).where(
            InvestigationFinding.id == finding_id,
            InvestigationFinding.case_id == case.id,
        )
    )
    if not finding:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Finding not found")
    if finding.status == "final":
        return {"id": str(finding.id), "status": "final", "replayed": True}
    finding.status = "final"
    await record_audit(db, "investigation_finding_finalized", user.id, request, str(finding.id))
    await db.commit()
    return {"id": str(finding.id), "status": "final"}


# ---------------------------------------------------------------------------
# Interview records
# ---------------------------------------------------------------------------

@router.get("/interviews")
async def list_interviews(case_id: UUID, db: Db, user: CurrentUser):
    case = await investigation_case(case_id, db, user)
    require_investigator(user)
    interviews = await db.scalars(
        select(InterviewRecord)
        .where(InterviewRecord.case_id == case.id)
        .order_by(InterviewRecord.interview_at.desc())
    )
    return [
        {
            "id": str(item.id),
            "case_id": str(item.case_id),
            "author_id": str(item.author_id),
            "interviewee_name": item.interviewee_name,
            "interviewee_role": item.interviewee_role,
            "interview_at": item.interview_at.isoformat(),
            "summary": item.summary,
            "created_at": item.created_at.isoformat(),
        }
        for item in interviews
    ]


@router.post("/interviews", status_code=status.HTTP_201_CREATED)
async def create_interview(
    case_id: UUID, payload: InterviewRequest, request: Request, db: Db, user: CurrentUser
):
    case = await investigation_case(case_id, db, user)
    require_investigator(user)
    interview = InterviewRecord(
        case_id=case.id,
        author_id=user.id,
        interviewee_name=payload.interviewee_name.strip(),
        interviewee_role=payload.interviewee_role.strip() if payload.interviewee_role else None,
        interview_at=payload.interview_at,
        summary=payload.summary.strip(),
    )
    db.add(interview)
    db.add(CaseActivity(
        case_id=case.id,
        actor_id=user.id,
        activity_type="interview_recorded",
        description=f"Interview recorded with {payload.interviewee_name}",
    ))
    await db.flush()
    await record_audit(db, "interview_record_created", user.id, request, str(interview.id))
    await db.commit()
    await db.refresh(interview)
    return {
        "id": str(interview.id),
        "case_id": str(case.id),
        "interviewee_name": interview.interviewee_name,
        "interview_at": interview.interview_at.isoformat(),
    }
