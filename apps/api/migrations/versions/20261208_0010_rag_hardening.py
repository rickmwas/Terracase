"""Enforce idempotent chunk indexes for both RAG corpora."""

from alembic import op

revision = "20261208_0010_rag_hardening"
down_revision = "20261208_0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("document_chunks") as batch_op:
        batch_op.create_unique_constraint(
            "uq_document_chunks_document_chunk_index",
            ["document_id", "chunk_index"],
        )
    with op.batch_alter_table("institutional_chunks") as batch_op:
        batch_op.create_unique_constraint(
            "uq_institutional_chunks_document_chunk_index",
            ["institutional_document_id", "chunk_index"],
        )


def downgrade() -> None:
    with op.batch_alter_table("institutional_chunks") as batch_op:
        batch_op.drop_constraint(
            "uq_institutional_chunks_document_chunk_index",
            type_="unique",
        )
    with op.batch_alter_table("document_chunks") as batch_op:
        batch_op.drop_constraint(
            "uq_document_chunks_document_chunk_index",
            type_="unique",
        )
