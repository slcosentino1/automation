import uuid
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest
from fastapi import Request
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from openhands.automation.app import app
from openhands.automation.auth import AuthMethod, AuthenticatedUser, authenticate_request
from openhands.automation.db import get_session, set_sqlite_mode
from openhands.automation.models import (
    Automation,
    AutomationOutcomeValue,
    AutomationRun,
    AutomationRunStatus,
    Base,
    TrajectoryCaptureSummary,
)
from openhands.automation.utils.change_events import bind_request
from openhands.automation.trajectory_sync import (
    aggregate_capture_metrics,
    sync_run_trajectory_metrics,
)


USER = AuthenticatedUser(
    user_id=uuid.UUID("12345678-1234-5678-1234-567812345678"),
    org_id=uuid.UUID("87654321-4321-8765-4321-876543218765"),
    email="test@example.com",
    role="owner",
    permissions=["view_org_settings", "view_automations", "manage_automations"],
    auth_method=AuthMethod.API_KEY,
    api_key="test-api-key",
)


def _summary(capture_id, conversation_id, *, attempts, tools, closed=True):
    return {
        "schema_version": 3,
        "conversation_id": str(conversation_id),
        "captures": [
            {
                "capture_id": capture_id,
                "conversation_id": str(conversation_id),
                "sdk_version": "1.69.13",
                "reason": "initial",
                "started_at": "2026-12-29T10:00:00Z",
                "ended_at": "2026-12-29T10:01:00Z" if closed else None,
                "closed": closed,
                "row_count": 1,
                "record_counts": {},
                "capture_gaps": [],
            }
        ],
        "attempts": attempts,
        "tools": tools,
        "runs": [],
    }


def _attempt(attempt_id, capture_id, *, cost, prompt, cache_read, complete=True):
    return {
        "attempt_id": attempt_id,
        "capture_id": capture_id,
        "request_id": f"req-{attempt_id}",
        "attempt": 1,
        "usage_id": None,
        "adapter": "test",
        "run_id": None,
        "response_model": "test",
        "response_models": ["test"],
        "response_model_conflict": False,
        "status": "completed",
        "error_type": None,
        "tokens": {
            "availability": "complete" if prompt is not None else "unavailable",
            "provenance": "sdk_normalized_usage" if prompt is not None else None,
            "values": {
                "prompt_tokens": prompt,
                "completion_tokens": 10 if prompt is not None else None,
                "reasoning_tokens": 2 if prompt is not None else None,
                "cache_read_tokens": cache_read if prompt is not None else None,
                "cache_write_tokens": 0 if prompt is not None else None,
            },
        },
        "cost": {
            "availability": "complete" if cost is not None else "unavailable",
            "value": cost,
            "currency": "USD",
            "provenance": "sdk_normalized_usage" if cost is not None else None,
            "interpretation": (
                "complete_for_captured_attempts" if cost is not None else "unavailable"
            ),
        },
        "started_at": "2026-12-29T10:00:00Z",
        "ended_at": "2026-12-29T10:00:01Z",
        "duration_seconds": 1.0,
        "record_complete": complete,
    }


def _tool(action_id, capture_id):
    return {
        "action_id": action_id,
        "capture_id": capture_id,
        "run_id": None,
        "tool_name": "terminal",
        "outcome": "completed",
        "record_complete": True,
    }


@pytest.fixture
async def engine(tmp_path: Path):
    previous = set_sqlite_mode(True)
    url = f"sqlite+aiosqlite:///{tmp_path}/observability.db"
    engine = create_async_engine(url)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    try:
        yield engine
    finally:
        await engine.dispose()
        set_sqlite_mode(previous)


@pytest.fixture
async def session_factory(engine):
    return async_sessionmaker(engine, expire_on_commit=False)


@pytest.fixture
async def client(engine, session_factory, monkeypatch):
    async def override_get_session(request: Request):
        async with session_factory() as session:
            bind_request(session, request)
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    async def override_authenticate():
        return USER

    app.dependency_overrides[get_session] = override_get_session
    app.dependency_overrides[authenticate_request] = override_authenticate
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.http_client = httpx.AsyncClient()
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        yield client
    await app.state.http_client.aclose()
    app.dependency_overrides.clear()


async def test_trajectory_sync_projects_cost_tokens_outcomes_idempotently(
    session_factory,
):
    conversation_id = uuid.UUID("11111111-1111-4111-8111-111111111111")
    capture = "a" * 32
    resume = "b" * 32
    first_attempt = _attempt(
        "att-1", capture, cost=0.01, prompt=100, cache_read=40
    )
    first_attempt_v2 = _attempt(
        "att-1", capture, cost=0.099, prompt=999, cache_read=999
    )  # older schema version must lose to v3
    second_attempt = _attempt(
        "att-2", resume, cost=0.005, prompt=50, cache_read=20
    )
    async with session_factory() as session:
        automation = Automation(
            user_id=USER.user_id,
            org_id=USER.org_id,
            name="Observability",
            trigger={"type": "cron", "schedule": "*/5 * * * *"},
            tarball_path="s3://bucket/code.tar.gz",
            entrypoint="python3 worker.py",
        )
        session.add(automation)
        await session.flush()
        run = AutomationRun(
            automation_id=automation.id,
            status=AutomationRunStatus.COMPLETED,
            conversation_id=str(conversation_id),
            cost=0.0,
        )
        session.add(run)
        session.add(
            TrajectoryCaptureSummary(
                org_id=USER.org_id,
                conversation_id=conversation_id,
                capture_id=capture,
                schema_version=3,
                summary=_summary(
                    capture,
                    conversation_id,
                    attempts=[first_attempt],
                    tools=[_tool("act-1", capture)],
                ),
                source_id="agent-host",
                source_digest="1" * 64,
                source_row_count=1,
                capture_closed=True,
                capture_started_at=datetime(2026, 12, 29, 10, 0, tzinfo=timezone.utc),
                capture_ended_at=datetime(2026, 12, 29, 10, 1, tzinfo=timezone.utc),
                revision=1,
                collector_version="1.0.0",
                total_cost_value=0.01,
                total_cost_availability="complete",
                total_cost_provenance="sdk_normalized_usage",
                prompt_tokens=100,
                model_attempts=1,
                confirmed_tool_calls=1,
                capture_gaps=0,
                incomplete_records=0,
            )
        )
        session.add(
            TrajectoryCaptureSummary(
                org_id=USER.org_id,
                conversation_id=conversation_id,
                capture_id=capture,
                schema_version=2,
                summary=_summary(
                    capture,
                    conversation_id,
                    attempts=[first_attempt_v2],
                    tools=[_tool("act-old", capture)],
                ),
                source_id="agent-host",
                source_digest="2" * 64,
                source_row_count=1,
                capture_closed=True,
                revision=1,
                collector_version="1.0.0",
                total_cost_value=0.099,
                total_cost_availability="complete",
                prompt_tokens=999,
                model_attempts=1,
                confirmed_tool_calls=1,
                capture_gaps=0,
                incomplete_records=0,
            )
        )
        session.add(
            TrajectoryCaptureSummary(
                org_id=USER.org_id,
                conversation_id=conversation_id,
                capture_id=resume,
                schema_version=3,
                summary=_summary(
                    resume,
                    conversation_id,
                    attempts=[second_attempt],
                    tools=[_tool("act-2", resume)],
                ),
                source_id="agent-host",
                source_digest="3" * 64,
                source_row_count=1,
                capture_closed=True,
                revision=1,
                collector_version="1.0.0",
                total_cost_value=0.005,
                total_cost_availability="complete",
                prompt_tokens=50,
                model_attempts=1,
                confirmed_tool_calls=1,
                capture_gaps=0,
                incomplete_records=0,
            )
        )
        await session.commit()

        assert await sync_run_trajectory_metrics(session, USER.org_id, conversation_id) == 1
        await session.commit()
        await session.refresh(run)
        assert run.cost == pytest.approx(0.015)
        trace = run.run_metadata["trajectory"]
        assert trace["capture_count"] == 2
        assert trace["model_attempts"] == 2
        assert trace["tool_calls"] == 2
        assert trace["tokens"]["prompt_tokens"]["value"] == 150
        assert trace["tokens"]["cache_read_tokens"]["value"] == 60
        assert trace["cost"]["value"] == pytest.approx(0.015)
        assert trace["cost"]["availability"] == "complete"
        rows = (
            await session.scalars(
                select(AutomationOutcomeValue).where(
                    AutomationOutcomeValue.run_id == run.id
                )
            )
        ).all()
        values = {row.key: row for row in rows}
        assert values["platform.trajectory.cost_usd"].numeric_value == pytest.approx(0.015)
        assert values["platform.trajectory.prompt_tokens"].numeric_value == 150
        assert values["platform.trajectory.cache_read_tokens"].numeric_value == 60
        assert values["platform.trajectory.model_attempts"].numeric_value == 2
        assert values["platform.trajectory.tool_calls"].numeric_value == 2
        assert values["platform.trajectory.capture_count"].numeric_value == 2
        assert values["platform.trajectory.cost_usd"].source == "platform"
        assert values["platform.trajectory.cost_usd"].factory_id is None
        count = len(rows)

        assert await sync_run_trajectory_metrics(session, USER.org_id, conversation_id) == 1
        await session.commit()
        rows_again = (
            await session.scalars(
                select(AutomationOutcomeValue).where(
                    AutomationOutcomeValue.run_id == run.id
                )
            )
        ).all()
        assert len(rows_again) == count


async def test_missing_cost_remains_null_and_outcome_is_unavailable(tmp_path):
    # Pure aggregate behavior beyond the API fixtures.
    metrics = aggregate_capture_metrics(
        [
            {
                "capture_id": "c" * 32,
                "schema_version": 3,
                "revision": 1,
                "capture_closed": True,
                "summary": _summary(
                    "c" * 32,
                    uuid.UUID("22222222-2222-4222-8222-222222222222"),
                    attempts=[
                        _attempt(
                            "att-x",
                            "c" * 32,
                            cost=None,
                            prompt=None,
                            cache_read=None,
                        )
                    ],
                    tools=[],
                ),
            }
        ]
    )
    assert metrics["cost"]["value"] is None
    assert metrics["cost"]["availability"] == "unavailable"
    assert metrics["tokens"]["prompt_tokens"]["value"] is None


async def test_complete_and_reconcile_record_dispatch_vs_terminal_lifecycle(
    client, session_factory, monkeypatch
):
    async def no_finish_response(*_args, **_kwargs):
        return None

    monkeypatch.setattr(
        "openhands.automation.router.fetch_latest_finish_tool_response_for_run",
        no_finish_response,
    )
    conversation_id = str(uuid.uuid4())
    async with session_factory() as session:
        automation = Automation(
            user_id=USER.user_id,
            org_id=USER.org_id,
            name="Lifecycle",
            trigger={"type": "cron", "schedule": "*/5 * * * *"},
            tarball_path="s3://bucket/code.tar.gz",
            entrypoint="python3 worker.py",
        )
        session.add(automation)
        await session.flush()
        run = AutomationRun(
            automation_id=automation.id,
            status=AutomationRunStatus.RUNNING,
        )
        session.add(run)
        await session.commit()
        run_id = str(run.id)

    response = await client.post(
        f"/api/automation/v1/runs/{run_id}/complete",
        json={"status": "COMPLETED", "conversation_id": conversation_id},
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["status"] == "COMPLETED"
    assert payload["execution_state"] == "dispatched"
    assert payload["conversation_status"] == "unknown"
    assert payload["run_metadata"]["execution"]["terminal_verified"] is False
    assert payload["run_metadata"]["execution"]["delivery_verified"] is True

    response = await client.post(
        f"/api/automation/v1/runs/{run_id}/reconcile",
        json={
            "conversation_id": conversation_id,
            "conversation_status": "error",
            "execution_state": "failed",
            "error": "LLMBadRequestError",
        },
    )
    assert response.status_code == 200, response.text
    reconciled = response.json()
    assert reconciled["status"] == "COMPLETED"  # worker dispatch status preserved
    assert reconciled["execution_state"] == "failed"
    assert reconciled["conversation_status"] == "error"
    assert reconciled["run_metadata"]["execution"]["terminal_verified"] is True
    assert reconciled["run_metadata"]["execution"]["conversation_error"] == "LLMBadRequestError"

    response = await client.post(
        f"/api/automation/v1/runs/{run_id}/reconcile",
        json={
            "conversation_id": str(uuid.uuid4()),
            "conversation_status": "finished",
            "execution_state": "completed",
        },
    )
    assert response.status_code == 409


async def test_failed_dispatch_without_conversation_records_missing_explicitly(
    client, session_factory
):
    async with session_factory() as session:
        automation = Automation(
            user_id=USER.user_id,
            org_id=USER.org_id,
            name="Failed dispatch",
            trigger={"type": "event", "source": "github", "on": "pull_request.labeled"},
            tarball_path="s3://bucket/code.tar.gz",
            entrypoint="python3 worker.py",
        )
        session.add(automation)
        await session.flush()
        run = AutomationRun(
            automation_id=automation.id,
            status=AutomationRunStatus.RUNNING,
        )
        session.add(run)
        await session.commit()
        run_id = str(run.id)

    response = await client.post(
        f"/api/automation/v1/runs/{run_id}/complete",
        json={"status": "FAILED", "error": "coordination missing"},
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["status"] == "FAILED"
    assert payload["execution_state"] == "failed"
    assert payload["conversation_status"] == "missing"
    assert payload["run_metadata"]["execution"]["delivery_verified"] is False
