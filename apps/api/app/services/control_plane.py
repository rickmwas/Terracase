from __future__ import annotations

from enum import Enum
from typing import Type

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.schemas.case_ai import AnalysisType


class ActionLevel(str, Enum):
    L1 = "L1"
    L2 = "L2"
    L3 = "L3"


class AnalysisToolInput(BaseModel):
    analysis_type: AnalysisType


class NoteToolInput(BaseModel):
    body: str = Field(min_length=1, max_length=20000)


class StatusToolInput(BaseModel):
    status: str = Field(min_length=1, max_length=30)
    reason: str = Field(min_length=3, max_length=2000)

    @field_validator("status")
    @classmethod
    def known_status(cls, value: str) -> str:
        allowed = {"open", "assigned", "investigation", "adr", "resolved", "closed"}
        if value not in allowed:
            raise ValueError("Unknown case status.")
        return value


class AnalysisToolOutput(BaseModel):
    analysis_id: str
    case_id: str
    analysis_type: AnalysisType
    human_review_required: bool = True


class NoteToolOutput(BaseModel):
    note_id: str
    case_id: str


class StatusToolOutput(BaseModel):
    status: str
    case_id: str


class ToolContract(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    version: str
    action_level: ActionLevel
    input_model: Type[BaseModel]
    output_model: Type[BaseModel]
    required_approvals: int
    executable: bool

    def public_dict(self, *, enabled: bool = True) -> dict:
        return {
            "name": self.name,
            "version": self.version,
            "action_level": self.action_level.value,
            "input_schema": self.input_model.model_json_schema(),
            "output_schema": self.output_model.model_json_schema(),
            "required_approvals": self.required_approvals,
            "executable": self.executable,
            "enabled": enabled,
        }


TOOL_CATALOG: dict[str, ToolContract] = {
    "case.ai.analyze": ToolContract(
        name="case.ai.analyze",
        version="1",
        action_level=ActionLevel.L1,
        input_model=AnalysisToolInput,
        output_model=AnalysisToolOutput,
        required_approvals=0,
        executable=True,
    ),
    "case.note.create": ToolContract(
        name="case.note.create",
        version="1",
        action_level=ActionLevel.L2,
        input_model=NoteToolInput,
        output_model=NoteToolOutput,
        required_approvals=1,
        executable=True,
    ),
    "case.status.change": ToolContract(
        name="case.status.change",
        version="1",
        action_level=ActionLevel.L3,
        input_model=StatusToolInput,
        output_model=StatusToolOutput,
        required_approvals=2,
        executable=False,
    ),
}

IDENTITY_SCOPES = frozenset(
    {
        "analysis:read",
        "analysis:run",
        "proposal:create",
        "proposal:approve",
        "proposal:execute",
        *(f"tool:{name}" for name in TOOL_CATALOG),
    }
)


def validate_tool_input(tool_name: str, payload: dict) -> tuple[ToolContract, dict]:
    contract = TOOL_CATALOG.get(tool_name)
    if contract is None:
        raise ValueError(f"Unknown control-plane tool: {tool_name}")
    try:
        parsed = contract.input_model.model_validate(payload)
    except ValidationError as exc:
        raise ValueError(f"Invalid input for tool {tool_name}: {exc}") from exc
    return contract, parsed.model_dump(mode="json")


def execution_is_approved(contract: ToolContract, decisions: list[str]) -> bool:
    if contract.action_level == ActionLevel.L1:
        return True
    approved = sum(decision == "approved" for decision in decisions)
    return approved >= contract.required_approvals


def can_execute(contract: ToolContract, *, enabled: bool, approvals: list[str]) -> tuple[bool, str | None]:
    if not enabled:
        return False, "Tool execution is disabled by a kill switch."
    if not contract.executable:
        return False, "This contract is proposal-only; no execution handler is registered."
    if not execution_is_approved(contract, approvals):
        return False, f"Action level {contract.action_level.value} requires {contract.required_approvals} approval(s)."
    return True, None


def idempotency_payload_matches(
    proposal: object,
    *,
    case_id: object,
    tool_name: str,
    payload: dict,
) -> bool:
    return (
        getattr(proposal, "case_id", None) == case_id
        and getattr(proposal, "tool_name", None) == tool_name
        and getattr(proposal, "payload", None) == payload
    )
