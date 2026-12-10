"""Add investigation findings and interview records.

Revision ID: 20261209_0014
Revises: 20261208_0013
"""

from alembic import op
import sqlalchemy as sa

revision = "20261209_0014_findings"
down_revision = "20261208_0013_merge_ai_heads"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "investigation_findings",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "case_id",
            sa.Uuid(),
            sa.ForeignKey("cases.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("author_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("conclusion", sa.Text(), nullable=False),
        sa.Column("recommendation", sa.Text(), nullable=False),
        sa.Column(
            "severity",
            sa.String(length=30),
            nullable=False,
            server_default="moderate",
        ),
        sa.Column(
            "status",
            sa.String(length=30),
            nullable=False,
            server_default="draft",
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "severity IN ('minor', 'moderate', 'major', 'severe')",
            name="ck_finding_severity",
        ),
        sa.CheckConstraint(
            "status IN ('draft', 'final')",
            name="ck_finding_status",
        ),
    )

    op.create_table(
        "interview_records",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "case_id",
            sa.Uuid(),
            sa.ForeignKey("cases.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("author_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("interviewee_name", sa.String(length=255), nullable=False),
        sa.Column("interviewee_role", sa.String(length=255), nullable=True),
        sa.Column("interview_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )


def downgrade() -> None:
    op.drop_table("interview_records")
    op.drop_table("investigation_findings")
