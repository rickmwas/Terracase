from datetime import datetime, timezone
from typing import Annotated
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.routes.auth import get_current_user, record_audit
from app.core.database import get_db
from app.models.base import RoleName
from app.models.models import (
    ADRReferral,
    AdvocateCaseAccess,
    Case,
    CaseActivity,
    CaseAssignment,
    CaseAssignmentHistory,
    CaseStatus,
    CaseStatusHistory,
    CaseTask,
    Document,
    Notification,
    Role,
    User,
)
from app.services.case_access import require_case_access
from app.services.storage import LocalDocumentStorage

router = APIRouter(prefix="/cases", tags=["Case management"])
storage = LocalDocumentStorage()
Db = Annotated[AsyncSession, Depends(get_db)]
CurrentUser = Annotated[User, Depends(get_current_user)]

TRANSITIONS = {
    CaseStatus.OPEN: {CaseStatus.ASSIGNED},
    CaseStatus.ASSIGNED: {CaseStatus.INVESTIGATION, CaseStatus.CLOSED},
    CaseStatus.INVESTIGATION: {CaseStatus.ADR, CaseStatus.RESOLVED, CaseStatus.CLOSED},
    CaseStatus.ADR: {CaseStatus.INVESTIGATION, CaseStatus.RESOLVED, CaseStatus.CLOSED},
    CaseStatus.RESOLVED: {CaseStatus.CLOSED},
    CaseStatus.CLOSED: set(),
}


class AssignmentRequest(BaseModel):
    user_id: UUID
    reason: str | None = Field(default=None, max_length=2000)


class StatusRequest(BaseModel):
    status: CaseStatus
    reason: str = Field(min_length=3, max_length=2000)


class TaskCreate(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=10000)
    assigned_to_id: UUID | None = None
    due_at: datetime | None = None


async def load_case(db: AsyncSession, case_id: UUID) -> Case:
    case = await db.scalar(
        select(Case)
        .options(selectinload(Case.assignments), selectinload(Case.complaint))
        .where(Case.id == case_id)
    )
    if not case:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Case not found")
    return case


@router.get("")
async def list_cases(db: Db, user: CurrentUser):
    registry_view = user.role.name in {
        RoleName.ADMIN,
        RoleName.REGISTRY_OFFICER,
    }
    statement = select(Case).options(
        selectinload(Case.complaint),
    ).order_by(Case.created_at.desc())
    if user.role.name not in {RoleName.ADMIN, RoleName.REGISTRY_OFFICER, RoleName.FINANCE_OFFICER}:
        if user.role.name == RoleName.INVESTIGATOR:
            statement = statement.join(CaseAssignment).where(
                CaseAssignment.user_id == user.id,
                CaseAssignment.active.is_(True),
            )
        elif user.role.name == RoleName.ADVOCATE:
            statement = statement.join(AdvocateCaseAccess).where(
                AdvocateCaseAccess.user_id == user.id,
                AdvocateCaseAccess.active.is_(True),
            )
        elif user.role.name == RoleName.ADR_OFFICER:
            statement = statement.join(ADRReferral).where(ADRReferral.assigned_officer_id == user.id)
        else:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Case access required")
    cases = (await db.execute(statement)).scalars().unique().all()
    assignees: dict[UUID, dict[str, str]] = {}
    if registry_view and cases:
        assignments = await db.execute(
            select(CaseAssignment, User.full_name)
            .join(User, CaseAssignment.user_id == User.id)
            .where(
                CaseAssignment.case_id.in_([case.id for case in cases]),
                CaseAssignment.active.is_(True),
            )
            .order_by(CaseAssignment.created_at.desc())
        )
        for assignment, name in assignments:
            assignees.setdefault(
                assignment.case_id,
                {"id": str(assignment.user_id), "name": name},
            )
    return [
        {
            "id": str(case.id),
            "reference": case.reference,
            "complaint_id": str(case.complaint_id),
            "status": case.status.value,
            "priority": case.priority,
            "category": case.category,
            "deadline": case.deadline.isoformat() if case.deadline else None,
            "created_at": case.created_at.isoformat(),
            "assigned_to": assignees.get(case.id) if registry_view else None,
        }
        for case in cases
    ]


@router.get("/investigators")
async def list_investigators(db: Db, user: CurrentUser):
    if user.role.name not in {RoleName.ADMIN, RoleName.REGISTRY_OFFICER}:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Registry permissions required")
    investigators = await db.scalars(
        select(User)
        .join(Role, User.role_id == Role.id)
        .where(Role.name == RoleName.INVESTIGATOR, User.is_active.is_(True))
        .order_by(User.full_name)
    )
    return [{"id": str(item.id), "name": item.full_name} for item in investigators]


@router.get("/{case_id}")
async def case_detail(case_id: UUID, db: Db, user: CurrentUser):
    case = await load_case(db, case_id)
    await require_case_access(db, case, user)
    activities = await db.scalars(
        select(CaseActivity)
        .where(CaseActivity.case_id == case.id)
        .order_by(CaseActivity.created_at.desc())
        .limit(100)
    )
    return {
        "id": str(case.id),
        "reference": case.reference,
        "complaint_id": str(case.complaint_id),
        "complaint_reference": case.complaint.reference,
        "status": case.status.value,
        "priority": case.priority,
        "category": case.category,
        "deadline": case.deadline.isoformat() if case.deadline else None,
        "registered_at": case.registered_at.isoformat() if case.registered_at else None,
        "closed_at": case.closed_at.isoformat() if case.closed_at else None,
        "activities": [
            {
                "id": str(item.id),
                "type": item.activity_type,
                "description": item.description,
                "created_at": item.created_at.isoformat(),
            }
            for item in activities
            if user.role.name != RoleName.ADVOCATE
        ],
    }


def require_evidence_access(user: User) -> None:
    if user.role.name not in {RoleName.ADMIN, RoleName.REGISTRY_OFFICER, RoleName.INVESTIGATOR}:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Case evidence access required")


@router.get("/{case_id}/documents")
async def list_case_documents(case_id: UUID, db: Db, user: CurrentUser):
    require_evidence_access(user)
    case = await load_case(db, case_id)
    await require_case_access(db, case, user)
    documents = await db.scalars(
        select(Document)
        .where(Document.complaint_id == case.complaint_id)
        .order_by(Document.created_at.desc())
    )
    return [
        {
            "id": str(document.id),
            "file_name": document.file_name,
            "category": document.category,
            "content_type": document.content_type,
            "file_size": document.file_size,
            "processing_status": document.processing_status,
            "extraction_status": document.extraction_status,
            "malware_scan_status": document.malware_scan_status,
            "uploaded_at": document.created_at.isoformat(),
        }
        for document in documents
    ]


@router.get("/{case_id}/documents/{document_id}")
async def download_case_document(case_id: UUID, document_id: UUID, db: Db, user: CurrentUser):
    require_evidence_access(user)
    case = await load_case(db, case_id)
    await require_case_access(db, case, user)
    document = await db.scalar(
        select(Document).where(
            Document.id == document_id,
            Document.complaint_id == case.complaint_id,
        )
    )
    if not document:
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


@router.post("/{case_id}/assignments", status_code=status.HTTP_201_CREATED)
async def assign_case(case_id: UUID, payload: AssignmentRequest, request: Request, db: Db, user: CurrentUser):
    if user.role.name not in {RoleName.ADMIN, RoleName.REGISTRY_OFFICER}:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Registry permissions required")
    case = await load_case(db, case_id)
    if case.status in {CaseStatus.RESOLVED, CaseStatus.CLOSED}:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Resolved or closed cases cannot be assigned")
    assignee = await db.scalar(
        select(User).options(selectinload(User.role)).where(User.id == payload.user_id)
    )
    if not assignee or assignee.role.name != RoleName.INVESTIGATOR or not assignee.is_active:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="An active investigator is required")
    assignment = await db.scalar(
        select(CaseAssignment)
        .where(CaseAssignment.case_id == case.id, CaseAssignment.user_id == assignee.id)
        .with_for_update()
    )
    active_assignments = list(await db.scalars(
        select(CaseAssignment)
        .where(CaseAssignment.case_id == case.id, CaseAssignment.active.is_(True))
        .with_for_update()
    ))
    if assignment and assignment.active and len(active_assignments) == 1:
        return {"case_id": str(case.id), "assigned_to_id": str(assignee.id), "active": True, "replayed": True}
    old_status = case.status
    prior_user_ids = [item.user_id for item in active_assignments if item.user_id != assignee.id]
    for current in active_assignments:
        if current.user_id != assignee.id:
            current.active = False
    if assignment:
        assignment.active = True
    else:
        assignment = CaseAssignment(
            case_id=case.id,
            user_id=assignee.id,
            role_at_assignment=RoleName.INVESTIGATOR,
            active=True,
        )
        db.add(assignment)
    if not prior_user_ids:
        db.add(CaseAssignmentHistory(
            case_id=case.id,
            actor_id=user.id,
            from_user_id=None,
            to_user_id=assignee.id,
            reason=payload.reason,
        ))
    for prior_user_id in prior_user_ids:
        db.add(CaseAssignmentHistory(
            case_id=case.id,
            actor_id=user.id,
            from_user_id=prior_user_id,
            to_user_id=assignee.id,
            reason=payload.reason,
        ))
    if case.status == CaseStatus.OPEN:
        case.status = CaseStatus.ASSIGNED
    if case.status != old_status:
        db.add(CaseStatusHistory(
            case_id=case.id,
            actor_id=user.id,
            from_status=old_status.value,
            to_status=case.status.value,
            reason=payload.reason or "Case assigned",
        ))
    db.add(CaseActivity(
        case_id=case.id,
        actor_id=user.id,
        activity_type="assigned",
        description=f"Case assigned to {assignee.full_name}",
    ))
    db.add(Notification(
        user_id=assignee.id,
        title="Case assigned",
        body=f"Case {case.reference} has been assigned to you.",
        channel="in_app",
    ))
    await record_audit(db, "case_assigned", user.id, request, str(case.id))
    await db.commit()
    return {"case_id": str(case.id), "assigned_to_id": str(assignee.id), "active": True}


@router.post("/{case_id}/status", status_code=status.HTTP_200_OK)
async def transition_case(case_id: UUID, payload: StatusRequest, request: Request, db: Db, user: CurrentUser):
    case = await load_case(db, case_id)
    await require_case_access(db, case, user, write=True)
    old_status = case.status
    if payload.status not in TRANSITIONS[old_status]:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Transition from {old_status.value} to {payload.status.value} is not allowed",
        )
    if payload.status == CaseStatus.ADR:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Use the ADR referral endpoint to refer a case")
    if payload.status == CaseStatus.ASSIGNED and user.role.name not in {RoleName.ADMIN, RoleName.REGISTRY_OFFICER}:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Registry assignment permissions required")
    if user.role.name not in {RoleName.ADMIN, RoleName.REGISTRY_OFFICER}:
        if payload.status == CaseStatus.ADR and user.role.name != RoleName.INVESTIGATOR:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="An investigator must refer cases to ADR")
        if payload.status == CaseStatus.RESOLVED and user.role.name not in {RoleName.INVESTIGATOR, RoleName.ADR_OFFICER}:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Resolution permission required")
        if payload.status == CaseStatus.CLOSED:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only registry staff may close a case")
    case.status = payload.status
    case.closed_at = datetime.now(timezone.utc) if payload.status == CaseStatus.CLOSED else None
    db.add(CaseStatusHistory(
        case_id=case.id,
        actor_id=user.id,
        from_status=old_status.value,
        to_status=payload.status.value,
        reason=payload.reason.strip(),
    ))
    db.add(CaseActivity(
        case_id=case.id,
        actor_id=user.id,
        activity_type="status_changed",
        description=f"Status changed from {old_status.value} to {payload.status.value}: {payload.reason.strip()}",
    ))
    await record_audit(db, "case_status_changed", user.id, request, str(case.id))
    await db.commit()
    return {"case_id": str(case.id), "from_status": old_status.value, "status": payload.status.value}


@router.post("/{case_id}/tasks", status_code=status.HTTP_201_CREATED)
async def create_task(case_id: UUID, payload: TaskCreate, request: Request, db: Db, user: CurrentUser):
    case = await load_case(db, case_id)
    await require_case_access(db, case, user, write=True)
    if user.role.name not in {RoleName.ADMIN, RoleName.REGISTRY_OFFICER, RoleName.INVESTIGATOR}:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Investigation task permissions required")
    if payload.assigned_to_id:
        assignee = await db.scalar(
            select(User).options(selectinload(User.role)).where(
                User.id == payload.assigned_to_id,
                User.is_active.is_(True),
            )
        )
        if not assignee or assignee.role.name != RoleName.INVESTIGATOR:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Task assignee must be an active investigator")
        assigned = await db.scalar(select(CaseAssignment.id).where(
            CaseAssignment.case_id == case.id,
            CaseAssignment.user_id == assignee.id,
            CaseAssignment.active.is_(True),
        ))
        if not assigned:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Assignee must be assigned to this case")
    task = CaseTask(
        case_id=case.id,
        assigned_to_id=payload.assigned_to_id,
        created_by_id=user.id,
        title=payload.title.strip(),
        description=payload.description,
        due_at=payload.due_at,
    )
    db.add(task)
    db.add(CaseActivity(case_id=case.id, actor_id=user.id, activity_type="task_created", description=task.title))
    await db.flush()
    await record_audit(db, "case_task_created", user.id, request, str(case.id))
    await db.commit()
    await db.refresh(task)
    return {
        "id": str(task.id),
        "case_id": str(task.case_id),
        "title": task.title,
        "status": task.status,
        "assigned_to_id": str(task.assigned_to_id) if task.assigned_to_id else None,
        "due_at": task.due_at.isoformat() if task.due_at else None,
    }


@router.get("/{case_id}/tasks")
async def list_tasks(case_id: UUID, db: Db, user: CurrentUser):
    if user.role.name not in {RoleName.ADMIN, RoleName.REGISTRY_OFFICER, RoleName.INVESTIGATOR}:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Investigation task permissions required")
    case = await load_case(db, case_id)
    await require_case_access(db, case, user)
    tasks = await db.scalars(
        select(CaseTask)
        .where(CaseTask.case_id == case.id)
        .order_by(CaseTask.created_at.desc())
    )
    return [
        {
            "id": str(task.id),
            "title": task.title,
            "description": task.description,
            "status": task.status,
            "assigned_to_id": str(task.assigned_to_id) if task.assigned_to_id else None,
            "due_at": task.due_at.isoformat() if task.due_at else None,
            "completed_at": task.completed_at.isoformat() if task.completed_at else None,
        }
        for task in tasks
    ]


@router.patch("/{case_id}/tasks/{task_id}/complete")
async def complete_task(case_id: UUID, task_id: UUID, request: Request, db: Db, user: CurrentUser):
    case = await load_case(db, case_id)
    await require_case_access(db, case, user, write=True)
    task = await db.scalar(select(CaseTask).where(CaseTask.id == task_id, CaseTask.case_id == case.id))
    if not task:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")
    if task.status == "completed":
        return {"id": str(task.id), "status": task.status}
    if task.assigned_to_id != user.id and task.created_by_id != user.id and user.role.name not in {
        RoleName.ADMIN,
        RoleName.REGISTRY_OFFICER,
    }:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only the assignee or task creator may complete this task")
    task.status = "completed"
    task.completed_at = datetime.now(timezone.utc)
    db.add(CaseActivity(case_id=case.id, actor_id=user.id, activity_type="task_completed", description=task.title))
    await record_audit(db, "case_task_completed", user.id, request, str(task.id))
    await db.commit()
    return {"id": str(task.id), "status": task.status}
