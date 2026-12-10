from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.auth import get_current_user, require_admin
from app.api.routes.case_ai import create_analysis_record, require_identity_scope
from app.core.database import get_db
from app.models.ai_control import (
    ControlPlaneApproval,
    ControlPlaneAuditEvent,
    ControlPlaneIdentity,
    ControlPlaneKillSwitch,
    ControlPlaneProposal,
)
from app.models.base import RoleName
from app.models.models import Case, CaseActivity, InvestigationNote, User
from app.schemas.case_ai import AnalysisType
from app.services.case_access import require_case_access
from app.services.control_plane import (
    IDENTITY_SCOPES,
    TOOL_CATALOG,
    ActionLevel,
    can_execute,
    idempotency_payload_matches,
    validate_tool_input,
)

router = APIRouter(prefix="/cases/{case_id}/control-plane", tags=["AI control plane"])
Db = Annotated[AsyncSession, Depends(get_db)]
CurrentUser = Annotated[User, Depends(get_current_user)]


class IdentityRequest(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    scopes: list[str] = Field(min_length=1, max_length=12)


class ProposalRequest(BaseModel):
    identity_id: UUID
    tool_name: str = Field(min_length=1, max_length=120)
    payload: dict
    idempotency_key: str = Field(min_length=8, max_length=128)


class ApprovalRequest(BaseModel):
    identity_id: UUID
    approved: bool
    reason: str | None = Field(default=None, max_length=2000)


class ExecuteRequest(BaseModel):
    identity_id: UUID


class KillSwitchRequest(BaseModel):
    enabled: bool
    reason: str = Field(min_length=3, max_length=500)


async def require_case(db: AsyncSession, case_id: UUID, user: User, *, write: bool = False) -> Case:
    case = await db.get(Case, case_id)
    if not case:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Case not found.")
    await require_case_access(db, case, user, write=write)
    return case


async def require_tool_identity(
    db: AsyncSession,
    user: User,
    identity_id: UUID,
    case_id: UUID,
    scope: str,
    tool_name: str | None = None,
) -> ControlPlaneIdentity:
    identity = await require_identity_scope(db, user, identity_id, case_id, scope)
    if tool_name and f"tool:{tool_name}" not in identity.scopes:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Identity is not scoped for this tool.")
    return identity


def _proposal_response(proposal: ControlPlaneProposal, approvals: list[ControlPlaneApproval] | None = None) -> dict:
    return {
        "id": str(proposal.id),
        "case_id": str(proposal.case_id),
        "tool_name": proposal.tool_name,
        "action_level": proposal.action_level,
        "payload": proposal.payload,
        "status": proposal.status,
        "idempotency_key": proposal.idempotency_key,
        "execution_result": proposal.execution_result,
        "approvals": [
            {
                "approver_id": str(item.approver_id),
                "decision": item.decision,
                "reason": item.reason,
            }
            for item in (approvals or [])
        ],
    }


async def _audited(
    db: AsyncSession,
    case_id: UUID | None,
    actor_id: UUID | None,
    action: str,
    details: dict,
    proposal_id: UUID | None = None,
) -> None:
    db.add(
        ControlPlaneAuditEvent(
            case_id=case_id,
            actor_id=actor_id,
            proposal_id=proposal_id,
            action=action,
            details=details,
        )
    )


@router.post("/identities", status_code=status.HTTP_201_CREATED)
async def create_identity(case_id: UUID, payload: IdentityRequest, db: Db, user: CurrentUser):
    await require_case(db, case_id, user)
    if not set(payload.scopes) <= IDENTITY_SCOPES:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Identity contains an unknown scope.")
    identity = ControlPlaneIdentity(
        user_id=user.id,
        case_id=case_id,
        name=payload.name.strip(),
        scopes=sorted(set(payload.scopes)),
    )
    db.add(identity)
    await db.flush()
    await _audited(db, case_id, user.id, "identity.created", {"identity_id": str(identity.id)})
    await db.commit()
    return {
        "id": str(identity.id),
        "case_id": str(case_id),
        "name": identity.name,
        "scopes": identity.scopes,
        "is_active": identity.is_active,
    }


@router.get("/tools")
async def list_tools(case_id: UUID, db: Db, user: CurrentUser):
    await require_case(db, case_id, user)
    switches = await db.scalars(select(ControlPlaneKillSwitch))
    switch_map = {item.tool_name: item.enabled for item in switches}
    global_enabled = switch_map.get("*", True)
    return [
        contract.public_dict(enabled=global_enabled and switch_map.get(name, True))
        for name, contract in TOOL_CATALOG.items()
    ]


@router.post("/proposals", status_code=status.HTTP_201_CREATED)
async def create_proposal(case_id: UUID, payload: ProposalRequest, db: Db, user: CurrentUser):
    await require_case(db, case_id, user)
    identity = await require_tool_identity(
        db, user, payload.identity_id, case_id, "proposal:create", payload.tool_name
    )
    try:
        contract, validated_payload = validate_tool_input(payload.tool_name, payload.payload)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc

    existing = await db.scalar(
        select(ControlPlaneProposal).where(
            ControlPlaneProposal.identity_id == identity.id,
            ControlPlaneProposal.idempotency_key == payload.idempotency_key,
        )
    )
    if existing:
        if not idempotency_payload_matches(
            existing, case_id=case_id, tool_name=payload.tool_name, payload=validated_payload
        ):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Idempotency key was reused with different input.")
        return _proposal_response(existing)

    proposal = ControlPlaneProposal(
        identity_id=identity.id,
        case_id=case_id,
        proposed_by_id=user.id,
        tool_name=contract.name,
        action_level=contract.action_level.value,
        idempotency_key=payload.idempotency_key,
        payload=validated_payload,
        status="proposed",
    )
    db.add(proposal)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Proposal idempotency key already exists.") from exc
    await _audited(
        db,
        case_id,
        user.id,
        "proposal.created",
        {"tool_name": contract.name, "action_level": contract.action_level.value},
        proposal.id,
    )
    await db.commit()
    await db.refresh(proposal)
    return _proposal_response(proposal)


@router.post("/proposals/{proposal_id}/approvals")
async def review_proposal(
    case_id: UUID,
    proposal_id: UUID,
    payload: ApprovalRequest,
    db: Db,
    user: CurrentUser,
):
    await require_case(db, case_id, user)
    proposal = await db.scalar(
        select(ControlPlaneProposal).where(
            ControlPlaneProposal.id == proposal_id,
            ControlPlaneProposal.case_id == case_id,
        ).with_for_update()
    )
    if not proposal:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Proposal not found.")
    contract = TOOL_CATALOG[proposal.tool_name]
    if contract.action_level == ActionLevel.L1:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="L1 actions do not require approval.")
    if proposal.proposed_by_id == user.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="A proposer cannot approve their own action.")
    if proposal.status in {"executed", "rejected"}:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Proposal is already finalized.")
    await require_tool_identity(
        db, user, payload.identity_id, case_id, "proposal:approve", proposal.tool_name
    )
    if contract.action_level == ActionLevel.L3 and user.role.name != RoleName.ADMIN:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="L3 approvals require an administrator.")
    approval = ControlPlaneApproval(
        proposal_id=proposal.id,
        approver_id=user.id,
        decision="approved" if payload.approved else "rejected",
        reason=payload.reason,
    )
    db.add(approval)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This user has already reviewed the proposal.") from exc
    if not payload.approved:
        proposal.status = "rejected"
    else:
        approvals = await db.scalars(
            select(ControlPlaneApproval).where(
                ControlPlaneApproval.proposal_id == proposal.id,
                ControlPlaneApproval.decision == "approved",
            )
        )
        if len(list(approvals)) >= contract.required_approvals:
            proposal.status = "approved"
    await _audited(
        db,
        case_id,
        user.id,
        "proposal.approved" if payload.approved else "proposal.rejected",
        {"tool_name": proposal.tool_name, "action_level": contract.action_level.value},
        proposal.id,
    )
    await db.commit()
    approvals = list(
        await db.scalars(select(ControlPlaneApproval).where(ControlPlaneApproval.proposal_id == proposal.id))
    )
    return _proposal_response(proposal, approvals)


@router.post("/proposals/{proposal_id}/execute")
async def execute_proposal(
    case_id: UUID,
    proposal_id: UUID,
    payload: ExecuteRequest,
    db: Db,
    user: CurrentUser,
):
    case = await require_case(db, case_id, user)
    proposal = await db.scalar(
        select(ControlPlaneProposal).where(
            ControlPlaneProposal.id == proposal_id,
            ControlPlaneProposal.case_id == case_id,
        ).with_for_update()
    )
    if not proposal:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Proposal not found.")
    await require_tool_identity(
        db, user, payload.identity_id, case_id, "proposal:execute", proposal.tool_name
    )
    if proposal.status == "executed":
        return _proposal_response(proposal)
    if proposal.status == "rejected":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Rejected proposals cannot execute.")

    contract, validated_payload = validate_tool_input(proposal.tool_name, proposal.payload)
    switches = await db.scalars(
        select(ControlPlaneKillSwitch).where(
            ControlPlaneKillSwitch.tool_name.in_(["*", proposal.tool_name])
        )
    )
    switch_map = {switch.tool_name: switch.enabled for switch in switches}
    approvals = list(
        await db.scalars(
            select(ControlPlaneApproval.decision).where(ControlPlaneApproval.proposal_id == proposal.id)
        )
    )
    allowed, reason = can_execute(
        contract,
        enabled=switch_map.get("*", True) and switch_map.get(proposal.tool_name, True),
        approvals=approvals,
    )
    if not allowed:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=reason)

    if proposal.tool_name == "case.ai.analyze":
        result = await create_analysis_record(
            db, case, user, AnalysisType(validated_payload["analysis_type"])
        )
        execution_result = contract.output_model.model_validate(result.model_dump(mode="json")).model_dump(mode="json")
    elif proposal.tool_name == "case.note.create":
        await require_case(db, case_id, user, write=True)
        note = InvestigationNote(
            case_id=case_id,
            author_id=user.id,
            body=validated_payload["body"].strip(),
            visibility="internal",
        )
        db.add(note)
        db.add(
            CaseActivity(
                case_id=case_id,
                actor_id=user.id,
                activity_type="control_plane_note",
                description="Approved control-plane action created an investigation note.",
            )
        )
        await db.flush()
        execution_result = contract.output_model.model_validate(
            {"note_id": str(note.id), "case_id": str(case_id)}
        ).model_dump(mode="json")
    else:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="No execution handler is registered.")

    proposal.status = "executed"
    proposal.execution_result = execution_result
    await _audited(
        db,
        case_id,
        user.id,
        "proposal.executed",
        {"tool_name": proposal.tool_name, "action_level": proposal.action_level},
        proposal.id,
    )
    await db.commit()
    return _proposal_response(proposal)


@router.put("/kill-switches/{tool_name}")
async def set_kill_switch(
    case_id: UUID,
    tool_name: str,
    payload: KillSwitchRequest,
    db: Db,
    user: Annotated[User, Depends(require_admin)],
):
    await require_case(db, case_id, user)
    if tool_name != "*" and tool_name not in TOOL_CATALOG:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Unknown tool.")
    switch = await db.scalar(
        select(ControlPlaneKillSwitch).where(ControlPlaneKillSwitch.tool_name == tool_name).with_for_update()
    )
    if switch:
        switch.enabled = payload.enabled
        switch.changed_by_id = user.id
    else:
        switch = ControlPlaneKillSwitch(tool_name=tool_name, enabled=payload.enabled, changed_by_id=user.id)
        db.add(switch)
    await _audited(
        db,
        case_id,
        user.id,
        "kill_switch.changed",
        {"tool_name": tool_name, "enabled": payload.enabled, "reason": payload.reason},
    )
    await db.commit()
    return {"tool_name": tool_name, "enabled": switch.enabled}
