"""Add organization scope to trajectory capture summaries.

Revision ID: 045
Revises: 044
Create Date: 2026-12-25
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = "045"
down_revision: str | Sequence[str] | None = "044"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _has_column() -> bool:
    inspector = sa.inspect(op.get_bind())
    if "trajectory_capture_summaries" not in inspector.get_table_names():
        return False
    return any(
        column["name"] == "org_id"
        for column in inspector.get_columns("trajectory_capture_summaries")
    )


def upgrade() -> None:
    if _has_column():
        # A deployment that already applied an earlier form of revision 044 has
        # the column; only ensure the tenant read index exists.
        inspector = sa.inspect(op.get_bind())
        indexes = {
            index["name"]
            for index in inspector.get_indexes("trajectory_capture_summaries")
        }
        if "ix_trajectory_capture_summaries_org_conversation" not in indexes:
            op.create_index(
                "ix_trajectory_capture_summaries_org_conversation",
                "trajectory_capture_summaries",
                ["org_id", "conversation_id"],
            )
        return

    with op.batch_alter_table("trajectory_capture_summaries") as batch:
        batch.add_column(sa.Column("org_id", sa.Uuid(), nullable=True))

    connection = op.get_bind()
    # Attribute legacy rows to the owning automation's organization when the
    # conversation is linked to a run.
    connection.execute(
        sa.text(
            """
            UPDATE trajectory_capture_summaries
            SET org_id = (
                SELECT a.org_id
                FROM automation_runs AS r
                JOIN automations AS a ON a.id = r.automation_id
                WHERE r.conversation_id = trajectory_capture_summaries.conversation_id
                LIMIT 1
            )
            WHERE org_id IS NULL
            """
        )
    )
    remaining = connection.execute(
        sa.text(
            "SELECT COUNT(*) FROM trajectory_capture_summaries WHERE org_id IS NULL"
        )
    ).scalar_one()
    if remaining:
        org_ids = [
            row[0]
            for row in connection.execute(
                sa.text("SELECT DISTINCT org_id FROM automations")
            )
        ]
        if len(org_ids) == 1:
            connection.execute(
                sa.text(
                    "UPDATE trajectory_capture_summaries SET org_id = :org "
                    "WHERE org_id IS NULL"
                ),
                {"org": org_ids[0]},
            )
        else:
            # Legacy rows that cannot be attributed safely are privacy-safe,
            # re-collectable summaries; drop them rather than expose them to a
            # guessed tenant.
            connection.execute(
                sa.text(
                    "DELETE FROM trajectory_capture_summaries WHERE org_id IS NULL"
                )
            )
    with op.batch_alter_table("trajectory_capture_summaries") as batch:
        batch.alter_column(
            "org_id", existing_type=sa.Uuid(), nullable=False
        )
    op.create_index(
        "ix_trajectory_capture_summaries_org_conversation",
        "trajectory_capture_summaries",
        ["org_id", "conversation_id"],
    )


def downgrade() -> None:
    # Revision 044 owns the table; leaving the tenant column in place keeps its
    # schema valid until 044 drops the table.
    pass
