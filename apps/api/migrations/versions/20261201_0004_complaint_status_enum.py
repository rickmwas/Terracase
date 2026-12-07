"""Convert complaint status to PostgreSQL enum.

Revision ID: 20261201_0004
Revises: 20261201_0003
"""
from alembic import op

revision = "20261201_0004"
down_revision = "20261201_0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_type WHERE typname = 'complaint_status'
            ) THEN
                CREATE TYPE complaint_status AS ENUM (
                    'draft', 'submitted', 'incomplete', 'assessment', 'accepted',
                    'rejected', 'closed', 'awaiting_information', 'registry_review',
                    'case_registered', 'out_of_scope'
                );
            ELSE
                EXECUTE 'ALTER TYPE complaint_status ADD VALUE IF NOT EXISTS ''awaiting_information''';
                EXECUTE 'ALTER TYPE complaint_status ADD VALUE IF NOT EXISTS ''registry_review''';
                EXECUTE 'ALTER TYPE complaint_status ADD VALUE IF NOT EXISTS ''case_registered''';
                EXECUTE 'ALTER TYPE complaint_status ADD VALUE IF NOT EXISTS ''out_of_scope''';
            END IF;
        END $$;
        """
    )
    op.execute(
        """
        ALTER TABLE complaints
        ALTER COLUMN status TYPE complaint_status
        USING (
            CASE
                WHEN status IN (
                    'draft', 'submitted', 'incomplete', 'assessment', 'accepted',
                    'rejected', 'closed', 'awaiting_information', 'registry_review',
                    'case_registered', 'out_of_scope'
                ) THEN status
                ELSE 'draft'
            END
        )::complaint_status
        """
    )


def downgrade() -> None:
    op.execute("ALTER TABLE complaints ALTER COLUMN status TYPE VARCHAR(30) USING status::text")
