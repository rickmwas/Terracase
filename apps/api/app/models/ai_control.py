from __future__ import annotations

import uuid

from sqlalchemy import Boolean, ForeignKey, Index, Integer, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDMixin


class CaseAIAnalysis(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "case_ai_analyses"

    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("cases.id", ondelete="CASCADE"), index=True, nullable=False)
    requested_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    analysis_type: Mapped[str] = mapped_column(String(40), nullable=False)
    result: Mapped[dict] = mapped_column(JSON, nullable=False)


class ControlPlaneIdentity(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "control_plane_identities"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("cases.id", ondelete="CASCADE"), index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    scopes: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    __table_args__ = (Index("ix_control_plane_identity_scope", "user_id", "case_id", "is_active"),)


class ControlPlaneProposal(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "control_plane_proposals"

    identity_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("control_plane_identities.id", ondelete="CASCADE"), index=True, nullable=False
    )
    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("cases.id", ondelete="CASCADE"), index=True, nullable=False)
    proposed_by_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    tool_name: Mapped[str] = mapped_column(String(120), nullable=False)
    action_level: Mapped[str] = mapped_column(String(2), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="proposed", nullable=False)
    execution_result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    __table_args__ = (
        UniqueConstraint("identity_id", "idempotency_key", name="uq_control_plane_proposal_idempotency"),
        Index("ix_control_plane_proposal_case_status", "case_id", "status"),
    )


class ControlPlaneApproval(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "control_plane_approvals"

    proposal_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("control_plane_proposals.id", ondelete="CASCADE"), index=True, nullable=False
    )
    approver_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    decision: Mapped[str] = mapped_column(String(20), nullable=False)
    reason: Mapped[str | None] = mapped_column(Text)
    __table_args__ = (
        UniqueConstraint("proposal_id", "approver_id", name="uq_control_plane_approval_actor"),
    )


class ControlPlaneKillSwitch(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "control_plane_kill_switches"

    tool_name: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    changed_by_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)


class ControlPlaneAuditEvent(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "control_plane_audit_events"

    case_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("cases.id", ondelete="SET NULL"), index=True)
    actor_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    proposal_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("control_plane_proposals.id", ondelete="SET NULL"), index=True
    )
    action: Mapped[str] = mapped_column(String(80), nullable=False)
    details: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
