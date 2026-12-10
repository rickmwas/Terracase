"""Add synthetic voice call orchestration and webhook deduplication."""

from alembic import op
import sqlalchemy as sa

revision = "20261208_0012_voice_sandbox"
down_revision = "20261208_0009"
branch_labels = None
depends_on = None


def _timestamps() -> list[sa.Column]:
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    ]


def upgrade() -> None:
    op.create_table(
        "voice_call_jobs",
        sa.Column("id", sa.UUID(), nullable=False),
        *_timestamps(),
        sa.Column("idempotency_key", sa.String(length=120), nullable=False),
        sa.Column("purpose", sa.String(length=40), nullable=False),
        sa.Column("reference", sa.String(length=50), nullable=False),
        sa.Column("case_status", sa.String(length=40), nullable=False),
        sa.Column("communication_preference", sa.String(length=30), nullable=False),
        sa.Column("contact_consent", sa.Boolean(), nullable=False),
        sa.Column("is_synthetic", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("status", sa.String(length=30), nullable=False),
        sa.Column("eligibility_reason", sa.String(length=255), nullable=True),
        sa.Column("scheduled_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("requested_by_id", sa.UUID(), nullable=True),
        sa.CheckConstraint("attempts >= 0 AND max_attempts > 0", name="ck_voice_call_job_attempts"),
        sa.CheckConstraint("is_synthetic IS TRUE", name="ck_voice_call_job_synthetic_only"),
        sa.ForeignKeyConstraint(["requested_by_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("idempotency_key", name="uq_voice_call_jobs_idempotency"),
    )
    op.create_index("ix_voice_call_jobs_reference", "voice_call_jobs", ["reference"])
    op.create_index(
        "ix_voice_call_jobs_dispatch",
        "voice_call_jobs",
        ["status", "scheduled_at", "next_attempt_at"],
    )

    op.create_table(
        "voice_call_sessions",
        sa.Column("id", sa.UUID(), nullable=False),
        *_timestamps(),
        sa.Column("job_id", sa.UUID(), nullable=False),
        sa.Column("provider", sa.String(length=30), nullable=False),
        sa.Column("provider_call_id", sa.String(length=150), nullable=True),
        sa.Column("state", sa.String(length=30), nullable=False),
        sa.Column("outcome", sa.String(length=50), nullable=True),
        sa.Column("consent_recorded", sa.Boolean(), nullable=False),
        sa.Column("verification_code_hash", sa.String(length=64), nullable=True),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("tool_results", sa.JSON(), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "state IN ('queued', 'connected', 'transfer_requested', 'completed', 'failed')",
            name="ck_voice_call_session_state",
        ),
        sa.ForeignKeyConstraint(["job_id"], ["voice_call_jobs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_voice_call_sessions_provider_call_id", "voice_call_sessions", ["provider_call_id"])

    op.create_table(
        "voice_tool_executions",
        sa.Column("id", sa.UUID(), nullable=False),
        *_timestamps(),
        sa.Column("call_session_id", sa.UUID(), nullable=False),
        sa.Column("tool_name", sa.String(length=80), nullable=False),
        sa.Column("idempotency_key", sa.String(length=120), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("result_json", sa.JSON(), nullable=True),
        sa.CheckConstraint("status IN ('pending', 'completed')", name="ck_voice_tool_execution_status"),
        sa.ForeignKeyConstraint(["call_session_id"], ["voice_call_sessions.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("call_session_id", "idempotency_key", name="uq_voice_tool_session_idempotency"),
    )

    op.create_table(
        "voice_callback_requests",
        sa.Column("id", sa.UUID(), nullable=False),
        *_timestamps(),
        sa.Column("call_session_id", sa.UUID(), nullable=True),
        sa.Column("reference", sa.String(length=50), nullable=False),
        sa.Column("preferred_window", sa.String(length=80), nullable=False),
        sa.Column("reason", sa.String(length=255), nullable=False),
        sa.Column("status", sa.String(length=30), nullable=False),
        sa.Column("is_synthetic", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.CheckConstraint("is_synthetic IS TRUE", name="ck_voice_callback_synthetic_only"),
        sa.CheckConstraint("status IN ('open', 'assigned', 'completed')", name="ck_voice_callback_status"),
        sa.ForeignKeyConstraint(["call_session_id"], ["voice_call_sessions.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_voice_callback_requests_call_session_id", "voice_callback_requests", ["call_session_id"])
    op.create_index("ix_voice_callback_requests_reference", "voice_callback_requests", ["reference"])

    op.create_table(
        "voice_webhook_events",
        sa.Column("id", sa.UUID(), nullable=False),
        *_timestamps(),
        sa.Column("provider", sa.String(length=30), nullable=False),
        sa.Column("event_id", sa.String(length=150), nullable=False),
        sa.Column("event_type", sa.String(length=80), nullable=False),
        sa.Column("payload_json", sa.JSON(), nullable=False),
        sa.Column("call_session_id", sa.UUID(), nullable=True),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("is_synthetic", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.CheckConstraint("is_synthetic IS TRUE", name="ck_voice_webhook_synthetic_only"),
        sa.ForeignKeyConstraint(["call_session_id"], ["voice_call_sessions.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("provider", "event_id", name="uq_voice_webhook_provider_event"),
    )
    op.create_index("ix_voice_webhook_events_call_session_id", "voice_webhook_events", ["call_session_id"])


def downgrade() -> None:
    op.drop_index("ix_voice_webhook_events_call_session_id", table_name="voice_webhook_events")
    op.drop_table("voice_webhook_events")
    op.drop_index("ix_voice_callback_requests_reference", table_name="voice_callback_requests")
    op.drop_index("ix_voice_callback_requests_call_session_id", table_name="voice_callback_requests")
    op.drop_table("voice_callback_requests")
    op.drop_table("voice_tool_executions")
    op.drop_index("ix_voice_call_sessions_provider_call_id", table_name="voice_call_sessions")
    op.drop_table("voice_call_sessions")
    op.drop_index("ix_voice_call_jobs_dispatch", table_name="voice_call_jobs")
    op.drop_index("ix_voice_call_jobs_reference", table_name="voice_call_jobs")
    op.drop_table("voice_call_jobs")
