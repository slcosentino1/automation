"""Migration 044: trajectory_capture_summaries schema."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from sqlalchemy import create_engine, inspect


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _alembic(db_url: str, *args: str) -> str:
    env = os.environ.copy()
    env["AUTOMATION_DB_URL"] = db_url
    result = subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        env=env,
        capture_output=True,
        text=True,
        cwd=PROJECT_ROOT,
    )
    assert result.returncode == 0, f"alembic {args} failed: {result.stderr}"
    return result.stdout + result.stderr


def test_upgrade_creates_table_identity_indexes_and_downgrades(tmp_path: Path):
    db_url = f"sqlite:///{tmp_path / 'trajectory.db'}"
    _alembic(db_url, "upgrade", "head")

    engine = create_engine(db_url)
    inspector = inspect(engine)
    columns = {
        column["name"]
        for column in inspector.get_columns("trajectory_capture_summaries")
    }
    indexes = {
        index["name"]: index
        for index in inspector.get_indexes("trajectory_capture_summaries")
    }
    unique_constraints = {
        constraint["name"]
        for constraint in inspector.get_unique_constraints(
            "trajectory_capture_summaries"
        )
    }
    engine.dispose()

    assert {
        "id",
        "org_id",
        "conversation_id",
        "capture_id",
        "schema_version",
        "sdk_version",
        "summary",
        "source_id",
        "source_digest",
        "source_row_count",
        "capture_closed",
        "capture_started_at",
        "capture_ended_at",
        "revision",
        "collected_at",
        "collector_version",
        "total_cost_value",
        "total_cost_availability",
        "total_cost_provenance",
        "prompt_tokens",
        "model_attempts",
        "confirmed_tool_calls",
        "capture_gaps",
        "incomplete_records",
    } <= columns
    assert "uq_trajectory_capture_summaries_identity" in unique_constraints
    assert "ix_trajectory_capture_summaries_conversation_collected" in indexes
    assert "ix_trajectory_capture_summaries_org_conversation" in indexes
    assert "ix_trajectory_capture_summaries_capture_closed" in indexes

    _alembic(db_url, "downgrade", "043")
    engine = create_engine(db_url)
    assert "trajectory_capture_summaries" not in inspect(engine).get_table_names()
    engine.dispose()
