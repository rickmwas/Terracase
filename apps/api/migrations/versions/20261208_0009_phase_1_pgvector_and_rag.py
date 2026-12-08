"""Add pgvector, document provenance, institutional corpus, and case document chunks."""

from alembic import op
import sqlalchemy as sa
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

revision = "20261208_0009"
down_revision = "20261208_0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    # Document provenance & retrieval status columns
    op.add_column("documents", sa.Column("sha256", sa.String(length=64), nullable=True))
    op.add_column("documents", sa.Column("page_count", sa.Integer(), nullable=True))
    op.add_column("documents", sa.Column("extraction_method", sa.String(length=40), nullable=True))
    op.add_column("documents", sa.Column("extraction_confidence", sa.Float(), nullable=True))
    op.add_column(
        "documents",
        sa.Column("retrieval_status", sa.String(length=30), server_default="pending", nullable=False),
    )
    op.add_column(
        "documents",
        sa.Column("is_current", sa.Boolean(), server_default=sa.text("true"), nullable=False),
    )
    op.add_column("documents", sa.Column("supersedes_document_id", sa.UUID(), nullable=True))
    op.create_index("ix_documents_sha256", "documents", ["sha256"], unique=False)
    op.create_foreign_key(
        "fk_documents_supersedes",
        "documents",
        "documents",
        ["supersedes_document_id"],
        ["id"],
        ondelete="SET NULL",
    )

    # Institutional Legal Corpus
    op.create_table(
        "institutional_documents",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("doc_type", sa.String(length=50), nullable=False),
        sa.Column("citation_code", sa.String(length=120), nullable=True),
        sa.Column("language", sa.String(length=10), server_default="en", nullable=False),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("storage_key", sa.String(length=1024), nullable=True),
        sa.Column("retrieval_status", sa.String(length=30), server_default="pending", nullable=False),
        sa.Column("uploaded_by_id", sa.UUID(), nullable=True),
        sa.ForeignKeyConstraint(["uploaded_by_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_institutional_documents_citation_code", "institutional_documents", ["citation_code"])
    op.create_index("ix_institutional_documents_sha256", "institutional_documents", ["sha256"])
    op.create_index("ix_institutional_documents_uploaded_by_id", "institutional_documents", ["uploaded_by_id"])

    op.create_table(
        "institutional_chunks",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("institutional_document_id", sa.UUID(), nullable=False),
        sa.Column("document_version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("page_number", sa.Integer(), nullable=True),
        sa.Column("paragraph_index", sa.Integer(), nullable=True),
        sa.Column("section_heading", sa.String(length=255), nullable=True),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("char_start", sa.Integer(), nullable=False),
        sa.Column("char_end", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("embedding", Vector(384), nullable=True),
        sa.Column("embedding_model", sa.String(length=100), nullable=True),
        sa.Column("embedding_version", sa.String(length=40), nullable=True),
        sa.Column(
            "search_tsv",
            postgresql.TSVECTOR(),
            sa.Computed("to_tsvector('simple', content)", persisted=True),
            nullable=True,
        ),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.ForeignKeyConstraint(["institutional_document_id"], ["institutional_documents.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_institutional_chunks_institutional_document_id", "institutional_chunks", ["institutional_document_id"])
    op.create_index("ix_institutional_chunks_search_tsv", "institutional_chunks", ["search_tsv"], postgresql_using="gin")
    op.create_index(
        "ix_institutional_chunks_embedding_hnsw",
        "institutional_chunks",
        ["embedding"],
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )

    # Case Evidence Corpus
    op.create_table(
        "document_chunks",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("document_id", sa.UUID(), nullable=False),
        sa.Column("complaint_id", sa.UUID(), nullable=False),
        sa.Column("case_id", sa.UUID(), nullable=True),
        sa.Column("document_version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("page_number", sa.Integer(), nullable=True),
        sa.Column("paragraph_index", sa.Integer(), nullable=True),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("char_start", sa.Integer(), nullable=False),
        sa.Column("char_end", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("embedding", Vector(384), nullable=True),
        sa.Column("embedding_model", sa.String(length=100), nullable=True),
        sa.Column("embedding_version", sa.String(length=40), nullable=True),
        sa.Column(
            "search_tsv",
            postgresql.TSVECTOR(),
            sa.Computed("to_tsvector('simple', content)", persisted=True),
            nullable=True,
        ),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.ForeignKeyConstraint(["case_id"], ["cases.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["complaint_id"], ["complaints.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["document_id"], ["documents.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_document_chunks_document_id", "document_chunks", ["document_id"])
    op.create_index("ix_document_chunks_complaint_id", "document_chunks", ["complaint_id"])
    op.create_index("ix_document_chunks_case_id", "document_chunks", ["case_id"])
    op.create_index("ix_document_chunks_case_active", "document_chunks", ["case_id", "is_active"])
    op.create_index("ix_document_chunks_complaint_active", "document_chunks", ["complaint_id", "is_active"])
    op.create_index("ix_document_chunks_search_tsv", "document_chunks", ["search_tsv"], postgresql_using="gin")
    op.create_index(
        "ix_document_chunks_embedding_hnsw",
        "document_chunks",
        ["embedding"],
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )


def downgrade() -> None:
    op.drop_table("document_chunks")
    op.drop_table("institutional_chunks")
    op.drop_table("institutional_documents")
    op.drop_constraint("fk_documents_supersedes", "documents", type_="foreignkey")
    op.drop_index("ix_documents_sha256", table_name="documents")
    op.drop_column("documents", "supersedes_document_id")
    op.drop_column("documents", "is_current")
    op.drop_column("documents", "retrieval_status")
    op.drop_column("documents", "extraction_confidence")
    op.drop_column("documents", "extraction_method")
    op.drop_column("documents", "page_count")
    op.drop_column("documents", "sha256")
