from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.auth import get_current_user, record_audit
from app.core.database import get_db
from app.models.base import RoleName
from app.models.models import (
    AdvocateCaseAccess,
    AdvocateResponseRecord,
    Case,
    CaseActivity,
    Role,
    User,
)
from app.services.case_access import require_case_access

router = APIRouter(prefix="/advocate", tags=["Advocate portal"])
Db = Annotated[AsyncSession, Depends(get_db)]
CurrentUser = Annotated[User, Depends(get_current_user)]


class GrantAccessRequest(BaseModel):
    advocate_user_id: UUID


class AdvocateResponseRequest(BaseModel):
    response_text: str = Field(min_length=1, max_length=20000)


def require_registry_access(user: User) -> None:
    if user.role.name not in {RoleName.ADMIN, RoleName.REGISTRY_OFFICER}:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Registry permissions required")


@router.get("/users/available")
async def available_advocates(db: Db, user: CurrentUser):
    require_registry_access(user)
    advocates = await db.scalars(
        select(User)
        .join(Role, User.role_id == Role.id)
        .where(Role.name == RoleName.ADVOCATE, User.is_active.is_(True))
        .order_by(User.full_name)
    )
    return [{"id": str(item.id), "name": item.full_name} for item in advocates]


@router.get("/cases")
async def advocate_cases(db: Db, user: CurrentUser):
    if user.role.name != RoleName.ADVOCATE:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Advocate account required")
    cases = await db.scalars(
        select(Case)
        .join(AdvocateCaseAccess, AdvocateCaseAccess.case_id == Case.id)
        .where(AdvocateCaseAccess.user_id == user.id, AdvocateCaseAccess.active.is_(True))
        .order_by(Case.created_at.desc())
    )
    return [
        {"id": str(case.id), "reference": case.reference, "status": case.status.value, "created_at": case.created_at.isoformat()}
        for case in cases
    ]


@router.get("/cases/{case_id}/access")
async def list_case_advocate_access(case_id: UUID, db: Db, user: CurrentUser):
    require_registry_access(user)
    case = await db.get(Case, case_id)
    if not case:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Case not found")
    access_records = await db.execute(
        select(AdvocateCaseAccess, User.full_name)
        .join(User, AdvocateCaseAccess.user_id == User.id)
        .where(AdvocateCaseAccess.case_id == case.id, AdvocateCaseAccess.active.is_(True))
        .order_by(AdvocateCaseAccess.created_at)
    )
    return [
        {"user_id": str(item.user_id), "name": name}
        for item, name in access_records
    ]


@router.post("/cases/{case_id}/responses", status_code=status.HTTP_201_CREATED)
async def submit_response(
    case_id: UUID, payload: AdvocateResponseRequest, request: Request, db: Db, user: CurrentUser
):
    if user.role.name != RoleName.ADVOCATE:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Advocate account required")
    case = await db.get(Case, case_id)
    if not case:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Case not found")
    await require_case_access(db, case, user, write=False)
    response = AdvocateResponseRecord(
        case_id=case.id,
        advocate_id=user.id,
        submitted_by_id=user.id,
        response_text=payload.response_text.strip(),
    )
    db.add(response)
    db.add(CaseActivity(
        case_id=case.id,
        actor_id=user.id,
        activity_type="advocate_response",
        description="Advocate submitted a case response",
    ))
    await db.flush()
    await record_audit(db, "advocate_response_submitted", user.id, request, str(response.id))
    await db.commit()
    await db.refresh(response)
    return {"id": str(response.id), "case_id": str(case.id), "status": response.status, "created_at": response.created_at.isoformat()}


@router.get("/cases/{case_id}/responses")
async def list_responses(case_id: UUID, db: Db, user: CurrentUser):
    case = await db.get(Case, case_id)
    if not case:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Case not found")
    await require_case_access(db, case, user)
    responses = await db.scalars(
        select(AdvocateResponseRecord)
        .where(AdvocateResponseRecord.case_id == case.id)
        .order_by(AdvocateResponseRecord.created_at.desc())
    )
    return [
        {"id": str(item.id), "advocate_id": str(item.advocate_id), "response_text": item.response_text,
         "status": item.status, "created_at": item.created_at.isoformat()}
        for item in responses
    ]


@router.post("/cases/{case_id}/access", status_code=status.HTTP_201_CREATED)
async def grant_advocate_access(
    case_id: UUID, payload: GrantAccessRequest, request: Request, db: Db, user: CurrentUser
):
    if user.role.name not in {RoleName.ADMIN, RoleName.REGISTRY_OFFICER}:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Registry permissions required")
    case = await db.get(Case, case_id)
    advocate = await db.get(User, payload.advocate_user_id)
    if not case:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Case not found")
    if not advocate or not advocate.is_active:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Active advocate not found")
    await db.refresh(advocate, attribute_names=["role"])
    if advocate.role.name != RoleName.ADVOCATE:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="User must have the advocate role")
    access = await db.scalar(select(AdvocateCaseAccess).where(
        AdvocateCaseAccess.case_id == case.id,
        AdvocateCaseAccess.user_id == advocate.id,
    ))
    if access:
        if access.active:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Advocate already has access")
        access.active = True
        access.granted_by_id = user.id
    else:
        access = AdvocateCaseAccess(
            case_id=case.id,
            user_id=advocate.id,
            granted_by_id=user.id,
            active=True,
        )
        db.add(access)
    await record_audit(db, "advocate_case_access_granted", user.id, request, str(case.id))
    await db.commit()
    return {"case_id": str(case.id), "advocate_user_id": str(advocate.id), "active": True}


@router.delete("/cases/{case_id}/access/{advocate_user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_advocate_access(
    case_id: UUID, advocate_user_id: UUID, request: Request, db: Db, user: CurrentUser
):
    if user.role.name not in {RoleName.ADMIN, RoleName.REGISTRY_OFFICER}:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Registry permissions required")
    access = await db.scalar(select(AdvocateCaseAccess).where(
        AdvocateCaseAccess.case_id == case_id,
        AdvocateCaseAccess.user_id == advocate_user_id,
        AdvocateCaseAccess.active.is_(True),
    ))
    if not access:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Active advocate access not found")
    access.active = False
    await record_audit(db, "advocate_case_access_revoked", user.id, request, str(case_id))
    await db.commit()
