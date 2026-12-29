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


def test_046_adds_lifecycle_columns_and_nullable_platform_outcome_factory(
    tmp_path: Path,
):
    db_url = f"sqlite:///{tmp_path / 'lifecycle.db'}"
    _alembic(db_url, "upgrade", "head")
    engine = create_engine(db_url)
    inspector = inspect(engine)
    run_columns = {
        column["name"]: column for column in inspector.get_columns("automation_runs")
    }
    outcome_columns = {
        column["name"]: column
        for column in inspector.get_columns("automation_outcome_values")
    }
    engine.dispose()
    assert {"execution_state", "conversation_status"} <= set(run_columns)
    assert run_columns["execution_state"]["nullable"]
    assert run_columns["conversation_status"]["nullable"]
    assert outcome_columns["factory_id"]["nullable"]

    _alembic(db_url, "downgrade", "045")
    engine = create_engine(db_url)
    inspector = inspect(engine)
    run_columns = {
        column["name"]: column for column in inspector.get_columns("automation_runs")
    }
    outcome_columns = {
        column["name"]: column
        for column in inspector.get_columns("automation_outcome_values")
    }
    engine.dispose()
    assert "execution_state" not in run_columns
    assert "conversation_status" not in run_columns
    assert not outcome_columns["factory_id"]["nullable"]
