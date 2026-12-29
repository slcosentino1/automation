"""Track reconciled execution state and allow platform-scoped outcome facts.

Revision ID: 046
Revises: 045
Create Date: 2026-12-29
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = "046"
down_revision: str | Sequence[str] | None = "045"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _run_columns() -> set[str]:
    inspector = sa.inspect(op.get_bind())
    if "automation_runs" not in inspector.get_table_names():
        return set()
    return {column["name"] for column in inspector.get_columns("automation_runs")}


def upgrade() -> None:
    existing = _run_columns()
    with op.batch_alter_table("automation_runs") as batch:
        if "execution_state" not in existing:
            batch.add_column(
                sa.Column("execution_state", sa.String(length=32), nullable=True)
            )
        if "conversation_status" not in existing:
            batch.add_column(
                sa.Column("conversation_status", sa.String(length=32), nullable=True)
            )

    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "automation_outcome_values" in inspector.get_table_names():
        columns = {
            column["name"]: column
            for column in inspector.get_columns("automation_outcome_values")
        }
        factory = columns.get("factory_id")
        if factory is not None and not factory.get("nullable", False):
            with op.batch_alter_table("automation_outcome_values") as batch:
                batch.alter_column(
                    "factory_id", existing_type=sa.Uuid(), nullable=True
                )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "automation_outcome_values" in inspector.get_table_names():
        bind.execute(
            sa.text(
                "DELETE FROM automation_outcome_values WHERE factory_id IS NULL"
            )
        )
        columns = {
            column["name"]: column
            for column in inspector.get_columns("automation_outcome_values")
        }
        factory = columns.get("factory_id")
        if factory is not None and factory.get("nullable", False):
            with op.batch_alter_table("automation_outcome_values") as batch:
                batch.alter_column(
                    "factory_id", existing_type=sa.Uuid(), nullable=False
                )
    existing = _run_columns()
    with op.batch_alter_table("automation_runs") as batch:
        if "conversation_status" in existing:
            batch.drop_column("conversation_status")
        if "execution_state" in existing:
            batch.drop_column("execution_state")
