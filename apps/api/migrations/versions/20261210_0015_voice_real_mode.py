"""Allow real (non-synthetic) voice calls and add OTP hash to VoiceCallJob.

Revision ID: 20261210_0015_voice_real_mode
Revises: 20261209_0014_findings
"""

from alembic import op
import sqlalchemy as sa

revision = "20261210_0015_voice_real_mode"
down_revision = "20261209_0014_findings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Remove the is_synthetic = TRUE constraint so real calls are allowed
    op.drop_constraint(
        "ck_voice_call_job_synthetic_only",
        "voice_call_jobs",
        type_="check",
    )
    # Add OTP hash column to VoiceCallJob for call-link verification
    op.add_column(
        "voice_call_jobs",
        sa.Column("verification_code_hash", sa.String(length=64), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("voice_call_jobs", "verification_code_hash")
    op.create_check_constraint(
        "ck_voice_call_job_synthetic_only",
        "voice_call_jobs",
        "is_synthetic IS TRUE",
    )
