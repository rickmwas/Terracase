"""Enforce one active case assignment and one accepted ADR settlement per referral."""

from alembic import op
import sqlalchemy as sa

revision = "20261208_0008"
down_revision = "20261205_0007"
branch_labels = None
depends_on = None


def _check_for_conflicts(connection: sa.Connection) -> None:
    dup_assignments = connection.execute(
        sa.text(
            "SELECT case_id::text, COUNT(*) AS cnt "
            "FROM case_assignments "
            "WHERE active IS TRUE "
            "GROUP BY case_id "
            "HAVING COUNT(*) > 1"
        )
    ).fetchall()

    dup_settlements = connection.execute(
        sa.text(
            "SELECT referral_id::text, COUNT(*) AS cnt "
            "FROM settlement_agreements "
            "WHERE status = 'accepted' "
            "GROUP BY referral_id "
            "HAVING COUNT(*) > 1"
        )
    ).fetchall()

    if not dup_assignments and not dup_settlements:
        return

    report_lines = ["Migration aborted: existing data violates Phase 0A uniqueness invariants."]
    if dup_assignments:
        report_lines.append("Conflicting active case_assignments (case_id -> count):")
        for case_id, cnt in dup_assignments:
            report_lines.append(f"  - {case_id}: {cnt} active assignments")
    if dup_settlements:
        report_lines.append("Conflicting accepted settlement_agreements (referral_id -> count):")
        for referral_id, cnt in dup_settlements:
            report_lines.append(f"  - {referral_id}: {cnt} accepted agreements")
    report_lines.append("Reconcile conflicting records manually before re-running alembic upgrade.")
    raise RuntimeError("\n".join(report_lines))


def upgrade() -> None:
    connection = op.get_bind()
    _check_for_conflicts(connection)

    op.create_index(
        "uq_case_assignments_one_active",
        "case_assignments",
        ["case_id"],
        unique=True,
        postgresql_where=sa.text("active IS TRUE"),
        sqlite_where=sa.text("active = 1"),
    )
    op.create_index(
        "uq_settlement_one_accepted_per_referral",
        "settlement_agreements",
        ["referral_id"],
        unique=True,
        postgresql_where=sa.text("status = 'accepted'"),
        sqlite_where=sa.text("status = 'accepted'"),
    )


def downgrade() -> None:
    op.drop_index("uq_settlement_one_accepted_per_referral", table_name="settlement_agreements")
    op.drop_index("uq_case_assignments_one_active", table_name="case_assignments")
