"""Add case intelligence result and AI control-plane records."""

from alembic import op
import sqlalchemy as sa

revision = "20261208_0011_case_ai_control_plane"
down_revision = "20261208_0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "case_ai_analyses",
        sa.Column("case_id", sa.Uuid(), nullable=False),
        sa.Column("requested_by_id", sa.Uuid(), nullable=True),
        sa.Column("analysis_type", sa.String(length=40), nullable=False),
        sa.Column("result", sa.JSON(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["case_id"], ["cases.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["requested_by_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_case_ai_analyses_case_id", "case_ai_analyses", ["case_id"])

    op.create_table(
        "control_plane_identities",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("case_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("scopes", sa.JSON(), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["case_id"], ["cases.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_control_plane_identities_case_id", "control_plane_identities", ["case_id"])
    op.create_index("ix_control_plane_identities_user_id", "control_plane_identities", ["user_id"])
    op.create_index(
        "ix_control_plane_identity_scope",
        "control_plane_identities",
        ["user_id", "case_id", "is_active"],
    )

    op.create_table(
        "control_plane_proposals",
        sa.Column("identity_id", sa.Uuid(), nullable=False),
        sa.Column("case_id", sa.Uuid(), nullable=False),
        sa.Column("proposed_by_id", sa.Uuid(), nullable=False),
        sa.Column("tool_name", sa.String(length=120), nullable=False),
        sa.Column("action_level", sa.String(length=2), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("execution_result", sa.JSON(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["case_id"], ["cases.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["identity_id"], ["control_plane_identities.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["proposed_by_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("identity_id", "idempotency_key", name="uq_control_plane_proposal_idempotency"),
    )
    op.create_index("ix_control_plane_proposals_case_id", "control_plane_proposals", ["case_id"])
    op.create_index("ix_control_plane_proposals_identity_id", "control_plane_proposals", ["identity_id"])
    op.create_index(
        "ix_control_plane_proposal_case_status",
        "control_plane_proposals",
        ["case_id", "status"],
    )

    op.create_table(
        "control_plane_approvals",
        sa.Column("proposal_id", sa.Uuid(), nullable=False),
        sa.Column("approver_id", sa.Uuid(), nullable=False),
        sa.Column("decision", sa.String(length=20), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["approver_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["proposal_id"], ["control_plane_proposals.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("proposal_id", "approver_id", name="uq_control_plane_approval_actor"),
    )
    op.create_index("ix_control_plane_approvals_proposal_id", "control_plane_approvals", ["proposal_id"])

    op.create_table(
        "control_plane_kill_switches",
        sa.Column("tool_name", sa.String(length=120), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("changed_by_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["changed_by_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tool_name"),
    )

    op.create_table(
        "control_plane_audit_events",
        sa.Column("case_id", sa.Uuid(), nullable=True),
        sa.Column("actor_id", sa.Uuid(), nullable=True),
        sa.Column("proposal_id", sa.Uuid(), nullable=True),
        sa.Column("action", sa.String(length=80), nullable=False),
        sa.Column("details", sa.JSON(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["actor_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["case_id"], ["cases.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["proposal_id"], ["control_plane_proposals.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_control_plane_audit_events_actor_id", "control_plane_audit_events", ["actor_id"])
    op.create_index("ix_control_plane_audit_events_case_id", "control_plane_audit_events", ["case_id"])
    op.create_index(
        "ix_control_plane_audit_events_proposal_id",
        "control_plane_audit_events",
        ["proposal_id"],
    )


def downgrade() -> None:
    op.drop_table("control_plane_audit_events")
    op.drop_table("control_plane_kill_switches")
    op.drop_table("control_plane_approvals")
    op.drop_table("control_plane_proposals")
    op.drop_table("control_plane_identities")
    op.drop_table("case_ai_analyses")
