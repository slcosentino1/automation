"""Store privacy-safe native trajectory capture summaries.

Revision ID: 044
Revises: 043
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = "044"
down_revision: str | Sequence[str] | None = "043"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "trajectory_capture_summaries",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("capture_id", sa.String(length=32), nullable=False),
        sa.Column("schema_version", sa.Integer(), nullable=False),
        sa.Column("sdk_version", sa.String(length=64), nullable=True),
        sa.Column("summary", sa.JSON(), nullable=False),
        sa.Column("source_id", sa.String(length=255), nullable=False),
        sa.Column("source_digest", sa.String(length=64), nullable=False),
        sa.Column("source_row_count", sa.Integer(), nullable=False),
        sa.Column("capture_closed", sa.Boolean(), nullable=False),
        sa.Column("capture_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("capture_ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "revision",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("1"),
        ),
        sa.Column(
            "collected_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("CURRENT_TIMESTAMP"),
        ),
        sa.Column("collector_version", sa.String(length=128), nullable=False),
        sa.Column("total_cost_value", sa.Float(), nullable=True),
        sa.Column("total_cost_availability", sa.String(length=16), nullable=False),
        sa.Column("total_cost_provenance", sa.String(length=128), nullable=True),
        sa.Column("prompt_tokens", sa.BigInteger(), nullable=True),
        sa.Column("model_attempts", sa.Integer(), nullable=False),
        sa.Column("confirmed_tool_calls", sa.Integer(), nullable=False),
        sa.Column("capture_gaps", sa.Integer(), nullable=False),
        sa.Column("incomplete_records", sa.Integer(), nullable=False),
        sa.UniqueConstraint(
            "conversation_id",
            "capture_id",
            "schema_version",
            name="uq_trajectory_capture_summaries_identity",
        ),
    )
    op.create_index(
        "ix_trajectory_capture_summaries_conversation_collected",
        "trajectory_capture_summaries",
        ["conversation_id", "collected_at"],
    )
    op.create_index(
        "ix_trajectory_capture_summaries_org_conversation",
        "trajectory_capture_summaries",
        ["org_id", "conversation_id"],
    )
    op.create_index(
        "ix_trajectory_capture_summaries_capture_closed",
        "trajectory_capture_summaries",
        ["capture_closed"],
    )


def downgrade() -> None:
    op.drop_table("trajectory_capture_summaries")
