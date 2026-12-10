from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.base import RoleName
from app.models.models import ADRReferral, AdvocateCaseAccess, Case, CaseAssignment, Complaint, User


async def require_case_access(
    db: AsyncSession,
    case: Case,
    user: User,
    *,
    write: bool = False,
) -> None:
    role = user.role.name
    if role in {RoleName.ADMIN, RoleName.REGISTRY_OFFICER}:
        return
    if role == RoleName.COMPLAINANT and not write:
        # Complainants may read their own case (search, detail) but never
        # mutate case-level records.
        complaint = await db.scalar(
            select(Complaint.id).where(
                Complaint.id == case.complaint_id,
                Complaint.complainant_id == user.id,
            )
        )
        if complaint:
            return
    if role == RoleName.INVESTIGATOR:
        assigned = await db.scalar(
            select(CaseAssignment.id).where(
                CaseAssignment.case_id == case.id,
                CaseAssignment.user_id == user.id,
                CaseAssignment.active.is_(True),
            )
        )
        if assigned:
            return
    if role == RoleName.ADR_OFFICER and not write:
        assigned = await db.scalar(
            select(ADRReferral.id).where(
                ADRReferral.case_id == case.id,
                ADRReferral.assigned_officer_id == user.id,
            )
        )
        if assigned:
            return
    if role == RoleName.ADVOCATE and not write:
        permitted = await db.scalar(
            select(AdvocateCaseAccess.id).where(
                AdvocateCaseAccess.case_id == case.id,
                AdvocateCaseAccess.user_id == user.id,
                AdvocateCaseAccess.active.is_(True),
            )
        )
        if permitted:
            return
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="You do not have access to this case",
    )
