import enum
import uuid
from datetime import datetime
from decimal import Decimal

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    FetchedValue,
    Float,
    ForeignKey,
    Index,
    Integer,
    JSON,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, RoleName, TimestampMixin, UUIDMixin


class ComplaintStatus(str, enum.Enum):
    DRAFT = "draft"
    SUBMITTED = "submitted"
    INCOMPLETE = "incomplete"
    ASSESSMENT = "assessment"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    CLOSED = "closed"
    AWAITING_INFORMATION = "awaiting_information"
    REGISTRY_REVIEW = "registry_review"
    CASE_REGISTERED = "case_registered"
    OUT_OF_SCOPE = "out_of_scope"


class CaseStatus(str, enum.Enum):
    OPEN = "open"
    ASSIGNED = "assigned"
    INVESTIGATION = "investigation"
    ADR = "adr"
    RESOLVED = "resolved"
    CLOSED = "closed"


class Role(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "roles"
    name: Mapped[RoleName] = mapped_column(
        Enum(RoleName, name="role_name", values_callable=lambda enum: [item.value for item in enum]),
        unique=True,
        nullable=False,
    )
    description: Mapped[str | None] = mapped_column(String(255))
    users: Mapped[list["User"]] = relationship(back_populates="role")


class User(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "users"
    email: Mapped[str] = mapped_column(String(255), index=True, nullable=False)
    full_name: Mapped[str] = mapped_column(String(255), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    role_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("roles.id"), index=True, nullable=False)
    role: Mapped[Role] = relationship(back_populates="users")
    assignments: Mapped[list["CaseAssignment"]] = relationship(back_populates="user")
    __table_args__ = (UniqueConstraint("email", name="users_email_key"),)


class Complaint(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "complaints"
    reference: Mapped[str] = mapped_column(String(50), index=True, nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    category: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[ComplaintStatus] = mapped_column(
        Enum(ComplaintStatus, name="complaint_status", values_callable=lambda enum: [item.value for item in enum]),
        default=ComplaintStatus.SUBMITTED,
        nullable=False,
    )
    complainant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True, nullable=False)
    advocate_name: Mapped[str | None] = mapped_column(String(255))
    advocate_law_firm: Mapped[str | None] = mapped_column(String(255))
    advocate_reference: Mapped[str | None] = mapped_column(String(255))
    advocate_contact: Mapped[str | None] = mapped_column(String(255))
    complainant_phone: Mapped[str | None] = mapped_column(String(50))
    complainant_address: Mapped[str | None] = mapped_column(Text)
    preferred_communication: Mapped[str | None] = mapped_column(String(50))
    incident_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    amount_involved: Mapped[str | None] = mapped_column(String(100))
    claimed_amount: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    claimed_currency: Mapped[str] = mapped_column(String(3), default="KES", server_default="KES", nullable=False)
    matter_reference: Mapped[str | None] = mapped_column(String(255))
    other_parties: Mapped[str | None] = mapped_column(Text)
    declaration_accepted: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    privacy_accepted: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    completeness_status: Mapped[str] = mapped_column(String(30), default="pending", nullable=False)
    complainant: Mapped[User] = relationship(foreign_keys=[complainant_id])
    case: Mapped["Case | None"] = relationship(back_populates="complaint", uselist=False)
    documents: Mapped[list["Document"]] = relationship(back_populates="complaint")
    assessments: Mapped[list["ComplaintAssessment"]] = relationship(back_populates="complaint")
    information_requests: Mapped[list["ComplaintInformationRequest"]] = relationship(back_populates="complaint")
    responses: Mapped[list["ComplaintResponse"]] = relationship(back_populates="complaint")
    status_history: Mapped[list["ComplaintStatusHistory"]] = relationship(back_populates="complaint")
    __table_args__ = (
        UniqueConstraint("reference", name="complaints_reference_key"),
        Index("ix_complaints_status_created", "status", "created_at"),
    )


class Case(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "cases"
    reference: Mapped[str] = mapped_column(String(50), index=True, nullable=False)
    complaint_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("complaints.id"), unique=True, nullable=False)
    status: Mapped[CaseStatus] = mapped_column(
        Enum(CaseStatus, name="case_status", values_callable=lambda enum: [item.value for item in enum]),
        default=CaseStatus.OPEN,
        nullable=False,
    )
    deadline: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    registered_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), index=True)
    registered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    priority: Mapped[str] = mapped_column(String(30), default="normal", server_default="normal", nullable=False)
    category: Mapped[str | None] = mapped_column(String(100))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    complaint: Mapped[Complaint] = relationship(back_populates="case")
    assignments: Mapped[list["CaseAssignment"]] = relationship(back_populates="case")
    activities: Mapped[list["CaseActivity"]] = relationship(back_populates="case")
    __table_args__ = (
        UniqueConstraint("reference", name="cases_reference_key"),
        Index("ix_cases_status_deadline", "status", "deadline"),
    )


class CaseAssignment(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "case_assignments"
    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("cases.id"), index=True, nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True, nullable=False)
    role_at_assignment: Mapped[RoleName] = mapped_column(
        Enum(RoleName, name="role_name", values_callable=lambda enum: [item.value for item in enum]),
        nullable=False,
    )
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    case: Mapped[Case] = relationship(back_populates="assignments")
    user: Mapped[User] = relationship(back_populates="assignments")
    __table_args__ = (
        UniqueConstraint("case_id", "user_id", name="uq_case_assignment"),
        Index(
            "uq_case_assignments_one_active",
            "case_id",
            unique=True,
            postgresql_where=text("active IS TRUE"),
            sqlite_where=text("active = 1"),
        ),
    )


class Document(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "documents"
    complaint_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("complaints.id"), index=True)
    case_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("cases.id"), index=True)
    file_name: Mapped[str] = mapped_column(String(255), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(1024), nullable=False)
    content_type: Mapped[str] = mapped_column(String(127), nullable=False)
    file_size: Mapped[int] = mapped_column(Integer, nullable=False)
    category: Mapped[str] = mapped_column(String(100), nullable=False)
    processing_status: Mapped[str] = mapped_column(String(30), default="pending", nullable=False)
    uploaded_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
    malware_scan_status: Mapped[str] = mapped_column(String(30), default="pending", server_default="pending", nullable=False)
    extraction_status: Mapped[str] = mapped_column(String(30), default="pending", server_default="pending", nullable=False)
    extracted_text: Mapped[str | None] = mapped_column(Text)
    extracted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sha256: Mapped[str | None] = mapped_column(String(64), index=True)
    page_count: Mapped[int | None] = mapped_column(Integer)
    extraction_method: Mapped[str | None] = mapped_column(String(40))
    extraction_confidence: Mapped[float | None] = mapped_column(Float)
    retrieval_status: Mapped[str] = mapped_column(String(30), default="pending", server_default="pending", nullable=False)
    is_current: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"), nullable=False)
    supersedes_document_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("documents.id", ondelete="SET NULL"))
    complaint: Mapped[Complaint | None] = relationship(back_populates="documents")


class CaseActivity(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "case_activities"
    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("cases.id"), index=True, nullable=False)
    actor_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True, nullable=False)
    activity_type: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    case: Mapped[Case] = relationship(back_populates="activities")


class Notification(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "notifications"
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True, nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    channel: Mapped[str] = mapped_column(String(30), nullable=False)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    delivery_status: Mapped[str] = mapped_column(String(30), default="delivered", server_default="delivered", nullable=False)
    delivery_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    last_error: Mapped[str | None] = mapped_column(String(500))


class AuditLog(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "audit_logs"
    actor_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), index=True)
    action: Mapped[str] = mapped_column(String(100), nullable=False)
    resource_type: Mapped[str] = mapped_column(String(100), nullable=False)
    resource_id: Mapped[str | None] = mapped_column(String(100))
    ip_address: Mapped[str | None] = mapped_column(String(45))
    metadata_json: Mapped[str | None] = mapped_column(Text)
    request_id: Mapped[str | None] = mapped_column(String(100), index=True)
    previous_values: Mapped[str | None] = mapped_column(Text)
    new_values: Mapped[str | None] = mapped_column(Text)


class AuthSession(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "auth_sessions"
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    replaced_by_hash: Mapped[str | None] = mapped_column(String(64))
    __table_args__ = (
        UniqueConstraint("token_hash", name="auth_sessions_token_hash_key"),
        Index("ix_auth_sessions_token_hash", "token_hash", unique=True),
    )


class PasswordResetToken(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "password_reset_tokens"
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        UniqueConstraint("token_hash", name="password_reset_tokens_token_hash_key"),
        Index("ix_password_reset_tokens_token_hash", "token_hash", unique=True),
    )


class ComplaintAssessment(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "complaint_assessments"
    complaint_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("complaints.id", ondelete="CASCADE"), index=True, nullable=False)
    status: Mapped[str] = mapped_column(String(40), nullable=False)
    completeness_score: Mapped[int | None] = mapped_column(Integer)
    missing_information: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    missing_documents: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    unclear_statements: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    clarification_questions: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    extracted_key_information: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    explanation: Mapped[str] = mapped_column(Text, nullable=False)
    jurisdiction_concern: Mapped[str | None] = mapped_column(Text)
    confidence: Mapped[str] = mapped_column(String(20), default="unknown", nullable=False)
    provider: Mapped[str] = mapped_column(String(50), nullable=False)
    complaint: Mapped[Complaint] = relationship(back_populates="assessments")
    __table_args__ = (Index("ix_complaint_assessment_status", "complaint_id", "status"),)


class ComplaintInformationRequest(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "complaint_information_requests"
    complaint_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("complaints.id", ondelete="CASCADE"), index=True, nullable=False)
    requested_by_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True, nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    required_items: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    complaint: Mapped[Complaint] = relationship(back_populates="information_requests")


class ComplaintResponse(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "complaint_responses"
    complaint_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("complaints.id", ondelete="CASCADE"), index=True, nullable=False)
    submitted_by_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True, nullable=False)
    request_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("complaint_information_requests.id", ondelete="SET NULL"), index=True)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    complaint: Mapped[Complaint] = relationship(back_populates="responses")


class ComplaintStatusHistory(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "complaint_status_history"
    complaint_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("complaints.id", ondelete="CASCADE"), index=True, nullable=False)
    actor_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), index=True)
    from_status: Mapped[str | None] = mapped_column(String(40))
    to_status: Mapped[str] = mapped_column(String(40), nullable=False)
    note: Mapped[str | None] = mapped_column(Text)
    complaint: Mapped[Complaint] = relationship(back_populates="status_history")


class CaseAssignmentHistory(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "case_assignment_history"
    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("cases.id", ondelete="CASCADE"), index=True, nullable=False)
    actor_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    from_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    to_user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    reason: Mapped[str | None] = mapped_column(Text)


class CaseStatusHistory(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "case_status_history"
    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("cases.id", ondelete="CASCADE"), index=True, nullable=False)
    actor_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    from_status: Mapped[str | None] = mapped_column(String(40))
    to_status: Mapped[str] = mapped_column(String(40), nullable=False)
    reason: Mapped[str | None] = mapped_column(Text)


class CaseTask(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "case_tasks"
    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("cases.id", ondelete="CASCADE"), index=True, nullable=False)
    assigned_to_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), index=True)
    created_by_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(30), default="open", nullable=False)
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class InvestigationNote(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "investigation_notes"
    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("cases.id", ondelete="CASCADE"), index=True, nullable=False)
    author_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    visibility: Mapped[str] = mapped_column(String(30), default="internal", nullable=False)


class InvestigationFinding(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "investigation_findings"
    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("cases.id", ondelete="CASCADE"), index=True, nullable=False)
    author_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    conclusion: Mapped[str] = mapped_column(Text, nullable=False)
    recommendation: Mapped[str] = mapped_column(Text, nullable=False)
    severity: Mapped[str] = mapped_column(String(30), default="moderate", nullable=False)
    status: Mapped[str] = mapped_column(String(30), default="draft", nullable=False)
    __table_args__ = (
        CheckConstraint(
            "severity IN ('minor', 'moderate', 'major', 'severe')",
            name="ck_finding_severity",
        ),
        CheckConstraint(
            "status IN ('draft', 'final')",
            name="ck_finding_status",
        ),
    )


class InterviewRecord(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "interview_records"
    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("cases.id", ondelete="CASCADE"), index=True, nullable=False)
    author_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    interviewee_name: Mapped[str] = mapped_column(String(255), nullable=False)
    interviewee_role: Mapped[str | None] = mapped_column(String(255))
    interview_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)


class EvidenceObservation(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "evidence_observations"
    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("cases.id", ondelete="CASCADE"), index=True, nullable=False)
    document_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("documents.id", ondelete="SET NULL"), index=True)
    author_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    observation: Mapped[str] = mapped_column(Text, nullable=False)
    verified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class AdvocateCaseAccess(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "advocate_case_access"
    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("cases.id", ondelete="CASCADE"), index=True, nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    granted_by_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    __table_args__ = (UniqueConstraint("case_id", "user_id", name="uq_advocate_case_access"),)


class CaseBriefing(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "case_briefings"
    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("cases.id", ondelete="CASCADE"), index=True, nullable=False)
    created_by_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(30), default="draft", nullable=False)
    approved_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (UniqueConstraint("case_id", "version", name="uq_case_briefing_version"),)


class AudioBriefing(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "audio_briefings"
    briefing_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("case_briefings.id", ondelete="CASCADE"), index=True, nullable=False)
    provider: Mapped[str] = mapped_column(String(50), nullable=False)
    storage_key: Mapped[str | None] = mapped_column(String(1024))
    status: Mapped[str] = mapped_column(String(30), default="pending", nullable=False)
    error_message: Mapped[str | None] = mapped_column(String(500))
    duration_seconds: Mapped[int | None] = mapped_column(Integer)
    __table_args__ = (UniqueConstraint("briefing_id", name="uq_audio_briefing_per_version"),)


class ADRReferral(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "adr_referrals"
    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("cases.id", ondelete="CASCADE"), unique=True, nullable=False)
    referred_by_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    assigned_officer_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), index=True)
    status: Mapped[str] = mapped_column(String(30), default="referred", nullable=False)
    eligibility_reason: Mapped[str] = mapped_column(Text, nullable=False)
    outcome: Mapped[str | None] = mapped_column(String(40))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ADRSession(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "adr_sessions"
    referral_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("adr_referrals.id", ondelete="CASCADE"), index=True, nullable=False)
    scheduled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    location: Mapped[str | None] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(30), default="scheduled", nullable=False)
    confidential_record: Mapped[str | None] = mapped_column(Text)


class SettlementAgreement(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "settlement_agreements"
    referral_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("adr_referrals.id", ondelete="CASCADE"), index=True, nullable=False)
    created_by_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), default="KES", nullable=False)
    terms: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(30), default="proposed", nullable=False)
    complainant_accepted: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    advocate_accepted: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    __table_args__ = (
        CheckConstraint("amount >= 0", name="ck_settlement_amount_nonnegative"),
        Index(
            "uq_settlement_one_accepted_per_referral",
            "referral_id",
            unique=True,
            postgresql_where=text("status = 'accepted'"),
            sqlite_where=text("status = 'accepted'"),
        ),
    )


class FinancialObligation(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "financial_obligations"
    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("cases.id", ondelete="CASCADE"), index=True, nullable=False)
    agreement_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("settlement_agreements.id", ondelete="SET NULL"), index=True)
    obligation_type: Mapped[str] = mapped_column(String(30), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), default="KES", nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(30), default="open", nullable=False)
    __table_args__ = (
        CheckConstraint("amount >= 0", name="ck_obligation_amount_nonnegative"),
        UniqueConstraint("agreement_id", name="uq_financial_obligation_agreement"),
    )


class Instalment(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "instalments"
    obligation_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("financial_obligations.id", ondelete="CASCADE"), index=True, nullable=False)
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    status: Mapped[str] = mapped_column(String(30), default="due", nullable=False)
    __table_args__ = (CheckConstraint("amount > 0", name="ck_instalment_amount_positive"),)


class FinancialTransaction(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "financial_transactions"
    obligation_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("financial_obligations.id", ondelete="SET NULL"), index=True)
    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("cases.id", ondelete="CASCADE"), index=True, nullable=False)
    recorded_by_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    transaction_reference: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), default="KES", nullable=False)
    transaction_type: Mapped[str] = mapped_column(String(30), nullable=False)
    channel: Mapped[str] = mapped_column(String(30), nullable=False)
    transaction_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(30), default="recorded", nullable=False)
    idempotency_key: Mapped[str | None] = mapped_column(String(120), unique=True)
    notes: Mapped[str | None] = mapped_column(Text)
    __table_args__ = (CheckConstraint("amount > 0", name="ck_transaction_amount_positive"),)


class ComplaintAiTriage(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "complaint_ai_triage"
    complaint_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("complaints.id", ondelete="CASCADE"), index=True, nullable=False)
    provider: Mapped[str] = mapped_column(String(50), nullable=False)
    status: Mapped[str] = mapped_column(String(30), nullable=False)
    result_json: Mapped[str | None] = mapped_column(Text)
    error_message: Mapped[str | None] = mapped_column(String(500))
    reviewed_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DocumentProcessingJob(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "document_processing_jobs"
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True, nullable=False)
    operation: Mapped[str] = mapped_column(String(30), nullable=False)
    provider: Mapped[str] = mapped_column(String(50), nullable=False)
    status: Mapped[str] = mapped_column(String(30), default="queued", nullable=False)
    error_message: Mapped[str | None] = mapped_column(String(500))
    idempotency_key: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)


class ReconciliationRecord(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "reconciliation_records"
    transaction_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("financial_transactions.id", ondelete="CASCADE"), index=True, nullable=False)
    reconciled_by_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    status: Mapped[str] = mapped_column(String(30), nullable=False)
    external_reference: Mapped[str | None] = mapped_column(String(120))
    note: Mapped[str | None] = mapped_column(Text)


class AdvocateResponseRecord(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "advocate_responses"
    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("cases.id", ondelete="CASCADE"), index=True, nullable=False)
    advocate_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True, nullable=False)
    submitted_by_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    response_text: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(30), default="submitted", nullable=False)


class SystemSetting(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "system_settings"
    key: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    updated_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))


class BackgroundJob(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "background_jobs"
    task_type: Mapped[str] = mapped_column(String(50), index=True, nullable=False)
    entity_type: Mapped[str] = mapped_column(String(50), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    status: Mapped[str] = mapped_column(String(30), default="queued", nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error_message: Mapped[str | None] = mapped_column(String(500))
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    idempotency_key: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)


class VoiceCallJob(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "voice_call_jobs"
    idempotency_key: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    purpose: Mapped[str] = mapped_column(String(40), nullable=False)
    reference: Mapped[str] = mapped_column(String(50), index=True, nullable=False)
    case_status: Mapped[str] = mapped_column(String(40), nullable=False)
    communication_preference: Mapped[str] = mapped_column(String(30), nullable=False)
    contact_consent: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_synthetic: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"), nullable=False)
    status: Mapped[str] = mapped_column(String(30), default="queued", nullable=False)
    eligibility_reason: Mapped[str | None] = mapped_column(String(255))
    scheduled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    requested_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    verification_code_hash: Mapped[str | None] = mapped_column(String(64))
    sessions: Mapped[list["VoiceCallSession"]] = relationship(back_populates="job")
    __table_args__ = (
        CheckConstraint("attempts >= 0 AND max_attempts > 0", name="ck_voice_call_job_attempts"),
        # is_synthetic was TRUE-only in sandbox mode; now optional for real calls
        Index("ix_voice_call_jobs_dispatch", "status", "scheduled_at", "next_attempt_at"),
    )


class VoiceCallSession(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "voice_call_sessions"
    job_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("voice_call_jobs.id", ondelete="CASCADE"), nullable=False
    )
    provider: Mapped[str] = mapped_column(String(30), nullable=False)
    provider_call_id: Mapped[str | None] = mapped_column(String(150), index=True)
    state: Mapped[str] = mapped_column(String(30), default="queued", nullable=False)
    outcome: Mapped[str | None] = mapped_column(String(50))
    consent_recorded: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    verification_code_hash: Mapped[str | None] = mapped_column(String(64))
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    tool_results: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    job: Mapped[VoiceCallJob] = relationship(back_populates="sessions")
    tool_executions: Mapped[list["VoiceToolExecution"]] = relationship(back_populates="session")
    __table_args__ = (
        CheckConstraint("state IN ('queued', 'connected', 'transfer_requested', 'completed', 'failed')", name="ck_voice_call_session_state"),
    )


class VoiceToolExecution(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "voice_tool_executions"
    call_session_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("voice_call_sessions.id", ondelete="CASCADE"), nullable=False
    )
    tool_name: Mapped[str] = mapped_column(String(80), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(120), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False)
    result_json: Mapped[dict | None] = mapped_column(JSON)
    session: Mapped[VoiceCallSession] = relationship(back_populates="tool_executions")
    __table_args__ = (
        UniqueConstraint("call_session_id", "idempotency_key", name="uq_voice_tool_session_idempotency"),
        CheckConstraint("status IN ('pending', 'completed')", name="ck_voice_tool_execution_status"),
    )


class VoiceCallbackRequest(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "voice_callback_requests"
    call_session_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("voice_call_sessions.id", ondelete="SET NULL"), index=True
    )
    reference: Mapped[str] = mapped_column(String(50), index=True, nullable=False)
    preferred_window: Mapped[str] = mapped_column(String(80), nullable=False)
    reason: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(30), default="open", nullable=False)
    is_synthetic: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"), nullable=False)
    __table_args__ = (
        CheckConstraint("is_synthetic IS TRUE", name="ck_voice_callback_synthetic_only"),
        CheckConstraint("status IN ('open', 'assigned', 'completed')", name="ck_voice_callback_status"),
    )


class VoiceWebhookEvent(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "voice_webhook_events"
    provider: Mapped[str] = mapped_column(String(30), nullable=False)
    event_id: Mapped[str] = mapped_column(String(150), nullable=False)
    event_type: Mapped[str] = mapped_column(String(80), nullable=False)
    payload_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    call_session_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("voice_call_sessions.id", ondelete="SET NULL"), index=True
    )
    processed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    is_synthetic: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"), nullable=False)
    __table_args__ = (
        UniqueConstraint("provider", "event_id", name="uq_voice_webhook_provider_event"),
        CheckConstraint("is_synthetic IS TRUE", name="ck_voice_webhook_synthetic_only"),
    )


class ComplaintCategory(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "complaint_categories"
    name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class InstitutionalDocument(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "institutional_documents"
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    doc_type: Mapped[str] = mapped_column(String(50), nullable=False)
    citation_code: Mapped[str | None] = mapped_column(String(120), index=True)
    language: Mapped[str] = mapped_column(String(10), default="en", server_default="en", nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    storage_key: Mapped[str | None] = mapped_column(String(1024))
    retrieval_status: Mapped[str] = mapped_column(String(30), default="pending", server_default="pending", nullable=False)
    uploaded_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    chunks: Mapped[list["InstitutionalChunk"]] = relationship(back_populates="document", cascade="all, delete-orphan")


class InstitutionalChunk(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "institutional_chunks"
    institutional_document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("institutional_documents.id", ondelete="CASCADE"), index=True, nullable=False
    )
    document_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
    page_number: Mapped[int | None] = mapped_column(Integer)
    paragraph_index: Mapped[int | None] = mapped_column(Integer)
    section_heading: Mapped[str | None] = mapped_column(String(255))
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    char_start: Mapped[int] = mapped_column(Integer, nullable=False)
    char_end: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    embedding: Mapped[list[float] | None] = mapped_column(Vector(384).with_variant(JSON(), "sqlite"))
    embedding_model: Mapped[str | None] = mapped_column(String(100))
    embedding_version: Mapped[str | None] = mapped_column(String(40))
    search_tsv: Mapped[str | None] = mapped_column(
        TSVECTOR().with_variant(Text(), "sqlite"),
        server_default=FetchedValue(),
        nullable=True,
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"), nullable=False)
    document: Mapped[InstitutionalDocument] = relationship(back_populates="chunks")
    __table_args__ = (
        UniqueConstraint(
            "institutional_document_id",
            "chunk_index",
            name="uq_institutional_chunks_document_chunk_index",
        ),
        Index("ix_institutional_chunks_search_tsv", "search_tsv", postgresql_using="gin"),
        Index(
            "ix_institutional_chunks_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )


class DocumentChunk(Base, UUIDMixin, TimestampMixin):
    __tablename__ = "document_chunks"
    document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), index=True, nullable=False
    )
    complaint_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("complaints.id", ondelete="CASCADE"), index=True, nullable=False
    )
    case_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("cases.id", ondelete="CASCADE"), index=True
    )
    document_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
    page_number: Mapped[int | None] = mapped_column(Integer)
    paragraph_index: Mapped[int | None] = mapped_column(Integer)
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    char_start: Mapped[int] = mapped_column(Integer, nullable=False)
    char_end: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    embedding: Mapped[list[float] | None] = mapped_column(Vector(384).with_variant(JSON(), "sqlite"))
    embedding_model: Mapped[str | None] = mapped_column(String(100))
    embedding_version: Mapped[str | None] = mapped_column(String(40))
    search_tsv: Mapped[str | None] = mapped_column(
        TSVECTOR().with_variant(Text(), "sqlite"),
        server_default=FetchedValue(),
        nullable=True,
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"), nullable=False)
    __table_args__ = (
        UniqueConstraint(
            "document_id",
            "chunk_index",
            name="uq_document_chunks_document_chunk_index",
        ),
        Index("ix_document_chunks_case_active", "case_id", "is_active"),
        Index("ix_document_chunks_complaint_active", "complaint_id", "is_active"),
        Index("ix_document_chunks_search_tsv", "search_tsv", postgresql_using="gin"),
        Index(
            "ix_document_chunks_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )
