"""Add complaint intake and registry workflow tables.

Revision ID: 20261201_0003
Revises: 20261201_0002
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20261201_0003"
down_revision = "20261201_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute(
            """
            DO $$
            BEGIN
                IF EXISTS (SELECT 1 FROM pg_type WHERE typname = 'complaint_status') THEN
                    EXECUTE 'ALTER TYPE complaint_status ADD VALUE IF NOT EXISTS ''awaiting_information''';
                    EXECUTE 'ALTER TYPE complaint_status ADD VALUE IF NOT EXISTS ''registry_review''';
                    EXECUTE 'ALTER TYPE complaint_status ADD VALUE IF NOT EXISTS ''case_registered''';
                    EXECUTE 'ALTER TYPE complaint_status ADD VALUE IF NOT EXISTS ''out_of_scope''';
                END IF;
            END $$;
            """
        )
    op.add_column("complaints", sa.Column("advocate_law_firm", sa.String(255)))
    op.add_column("complaints", sa.Column("advocate_reference", sa.String(255)))
    op.add_column("complaints", sa.Column("advocate_contact", sa.String(255)))
    op.add_column("complaints", sa.Column("complainant_phone", sa.String(50)))
    op.add_column("complaints", sa.Column("complainant_address", sa.Text()))
    op.add_column("complaints", sa.Column("preferred_communication", sa.String(50)))
    op.add_column("complaints", sa.Column("incident_date", sa.DateTime(timezone=True)))
    op.add_column("complaints", sa.Column("amount_involved", sa.String(100)))
    op.add_column("complaints", sa.Column("matter_reference", sa.String(255)))
    op.add_column("complaints", sa.Column("other_parties", sa.Text()))
    op.add_column("complaints", sa.Column("declaration_accepted", sa.Boolean(), server_default=sa.false(), nullable=False))
    op.add_column("complaints", sa.Column("privacy_accepted", sa.Boolean(), server_default=sa.false(), nullable=False))
    op.add_column("cases", sa.Column("registered_by_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id")))
    op.add_column("cases", sa.Column("registered_at", sa.DateTime(timezone=True)))
    op.create_index("ix_cases_registered_by_id", "cases", ["registered_by_id"])
    op.add_column("documents", sa.Column("uploaded_by_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id")))
    op.create_index("ix_documents_uploaded_by_id", "documents", ["uploaded_by_id"])

    op.create_table(
        "complaint_assessments",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("complaint_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("complaints.id", ondelete="CASCADE"), nullable=False),
        sa.Column("status", sa.String(40), nullable=False),
        sa.Column("completeness_score", sa.Integer()),
        sa.Column("missing_information", sa.Text(), server_default="[]", nullable=False),
        sa.Column("missing_documents", sa.Text(), server_default="[]", nullable=False),
        sa.Column("unclear_statements", sa.Text(), server_default="[]", nullable=False),
        sa.Column("clarification_questions", sa.Text(), server_default="[]", nullable=False),
        sa.Column("extracted_key_information", sa.Text(), server_default="{}", nullable=False),
        sa.Column("explanation", sa.Text(), nullable=False),
        sa.Column("jurisdiction_concern", sa.Text()),
        sa.Column("confidence", sa.String(20), server_default="unknown", nullable=False),
        sa.Column("provider", sa.String(50), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_complaint_assessments_complaint_id", "complaint_assessments", ["complaint_id"])
    op.create_index("ix_complaint_assessment_status", "complaint_assessments", ["complaint_id", "status"])

    op.create_table(
        "complaint_information_requests",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("complaint_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("complaints.id", ondelete="CASCADE"), nullable=False),
        sa.Column("requested_by_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("required_items", sa.Text(), server_default="[]", nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_complaint_information_requests_complaint_id", "complaint_information_requests", ["complaint_id"])
    op.create_index("ix_complaint_information_requests_requested_by_id", "complaint_information_requests", ["requested_by_id"])

    op.create_table(
        "complaint_responses",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("complaint_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("complaints.id", ondelete="CASCADE"), nullable=False),
        sa.Column("submitted_by_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("request_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("complaint_information_requests.id", ondelete="SET NULL")),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_complaint_responses_complaint_id", "complaint_responses", ["complaint_id"])
    op.create_index("ix_complaint_responses_submitted_by_id", "complaint_responses", ["submitted_by_id"])
    op.create_index("ix_complaint_responses_request_id", "complaint_responses", ["request_id"])

    op.create_table(
        "complaint_status_history",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("complaint_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("complaints.id", ondelete="CASCADE"), nullable=False),
        sa.Column("actor_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id")),
        sa.Column("from_status", sa.String(40)),
        sa.Column("to_status", sa.String(40), nullable=False),
        sa.Column("note", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_complaint_status_history_complaint_id", "complaint_status_history", ["complaint_id"])
    op.create_index("ix_complaint_status_history_actor_id", "complaint_status_history", ["actor_id"])


def downgrade() -> None:
    for table in ("complaint_status_history", "complaint_responses", "complaint_information_requests", "complaint_assessments"):
        op.drop_table(table)
    op.drop_index("ix_documents_uploaded_by_id", table_name="documents")
    op.drop_column("documents", "uploaded_by_id")
    op.drop_index("ix_cases_registered_by_id", table_name="cases")
    op.drop_column("cases", "registered_at")
    op.drop_column("cases", "registered_by_id")
    for column in (
        "privacy_accepted", "declaration_accepted", "other_parties", "matter_reference",
        "amount_involved", "incident_date", "preferred_communication", "complainant_address",
        "complainant_phone", "advocate_contact", "advocate_reference", "advocate_law_firm",
    ):
        op.drop_column("complaints", column)
