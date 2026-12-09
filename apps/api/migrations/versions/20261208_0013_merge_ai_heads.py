"""Merge the RAG, case AI, and voice migration heads."""

revision = "20261208_0013_merge_ai_heads"
down_revision = (
    "20261208_0010_rag_hardening",
    "20261208_0011_case_ai",
    "20261208_0012_voice_sandbox",
)
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
