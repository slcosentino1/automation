"""Ingestion API tests for native trajectory capture summaries."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC
from typing import Any

import pytest
from fastapi import Request
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from openhands.automation.app import app
from openhands.automation.auth import (
    AuthenticatedUser,
    AuthMethod,
    authenticate_request,
    create_http_client,
)
from openhands.automation.config import clear_config_cache
from openhands.automation.db import get_session
from openhands.automation.models import TrajectoryCaptureSummary
from openhands.automation.utils.change_events import bind_request


CONVERSATION = "0f2d7361816c48ec99102226d64f9faf"
CONVERSATION_UUID = uuid.UUID(CONVERSATION)
CAPTURE = "0625f0cd3ff64d41a9581b44e978e1f8"
BASE = "/api/automation/v1/trajectory/captures"


def _summary(
    *,
    conversation_id: str = CONVERSATION,
    capture_id: str = CAPTURE,
    closed: bool = True,
    prompt_tokens: int = 24525,
    cost: float | None = 0.001251606,
    cost_availability: str = "complete",
    cost_provenance: str | None = "usage_or_pricing",
    cost_observed_attempts: int | None = None,
    cost_missing_attempts: int | None = None,
    cost_interpretation: str | None = None,
    model_attempts: int = 3,
    tool_calls: int = 1,
    gaps: list[dict[str, Any]] | None = None,
    incomplete_attempts: list[str] | None = None,
    incomplete_runs: list[str] | None = None,
    incomplete_tools: list[str] | None = None,
) -> dict[str, Any]:
    gaps = gaps if gaps is not None else []
    incomplete_attempts = incomplete_attempts or []
    incomplete_runs = incomplete_runs or []
    incomplete_tools = incomplete_tools or []
    if cost_observed_attempts is None:
        if cost_availability == "complete":
            cost_observed_attempts = model_attempts
        elif cost_availability == "partial":
            cost_observed_attempts = max(1, model_attempts - 1)
        else:
            cost_observed_attempts = 0
    if cost_missing_attempts is None:
        cost_missing_attempts = max(0, model_attempts - cost_observed_attempts)
    if cost_interpretation is None:
        cost_interpretation = {
            "complete": "complete_for_captured_attempts",
            "partial": "lower_bound_for_captured_attempts",
            "unavailable": "unavailable",
        }.get(cost_availability, "complete_for_captured_attempts")
    attempts = []
    for index in range(model_attempts):
        has_cost = index < cost_observed_attempts
        attempts.append(
            {
                "attempt_id": f"attempt-{index}",
                "capture_id": capture_id,
                "request_id": f"request-{index}",
                "attempt": 1,
                "usage_id": "agent",
                "adapter": "chat",
                "run_id": "run-1",
                "response_model": "deepseek-flash",
                "response_models": ["deepseek-flash"],
                "response_model_conflict": False,
                "status": "completed",
                "error_type": None,
                "tokens": {
                    "availability": "complete",
                    "provenance": "sdk_normalized_usage",
                    "values": {
                        "prompt_tokens": prompt_tokens,
                        "completion_tokens": 157,
                        "reasoning_tokens": 66,
                        "cache_read_tokens": 17152,
                        "cache_write_tokens": 0,
                    },
                },
                "cost": {
                    "availability": "complete" if has_cost else "unavailable",
                    "value": cost if has_cost else None,
                    "currency": "USD",
                    "provenance": (
                        cost_provenance or "unknown" if has_cost else cost_provenance
                    ),
                    "interpretation": (
                        "complete_for_captured_attempts" if has_cost else "unavailable"
                    ),
                },
                "started_at": "2026-12-23T13:44:53.915274Z",
                "ended_at": "2026-12-23T13:44:55.000000Z",
                "duration_seconds": 1.0,
                "record_complete": True,
            }
        )
    tools = [
        {
            "action_id": f"tool-{index}",
            "capture_id": capture_id,
            "tool_name": "file_editor",
            "run_id": "run-1",
            "has_start": True,
            "has_result": True,
            "late_result": False,
            "status": "completed",
            "error_type": None,
            "outcome": "completed",
            "record_complete": True,
        }
        for index in range(tool_calls)
    ]
    return {
        "schema_version": 2,
        "conversation_id": conversation_id,
        "captures": [
            {
                "capture_id": capture_id,
                "conversation_id": conversation_id,
                "sdk_version": "1.69.3",
                "reason": "new",
                "started_at": "2026-12-23T13:44:53.800403Z",
                "ended_at": "2026-12-23T13:45:00.000000Z" if closed else None,
                "closed": closed,
                "row_count": 28,
                "record_counts": {
                    "capture_start": 1,
                    "capture_end": 1 if closed else 0,
                },
                "capture_gaps": gaps,
            }
        ],
        "attempts": attempts,
        "tools": tools,
        "runs": [],
        "totals": {
            "attempts": {
                "model_attempts": model_attempts,
                "attempts_without_request_id": 0,
                "attempts_with_attempt_number_gt_one": 0,
                "retry_evidence_without_request_id": 0,
                "logical_requests": {
                    "value": model_attempts,
                    "availability": "complete",
                    "interpretation": "complete_for_captured_attempts",
                },
                "retries": {
                    "value": 0,
                    "availability": "complete",
                    "interpretation": "complete_for_captured_attempts",
                },
                "completed": model_attempts,
                "failed": 0,
                "cancelled": 0,
                "incomplete": 0,
                "unknown": 0,
            },
            "tokens": {
                key: {
                    "value": value,
                    "availability": "complete",
                    "observed_attempts": model_attempts,
                    "missing_attempts": 0,
                    "provenance": "sdk_normalized_usage",
                    "interpretation": "complete_for_captured_attempts",
                }
                for key, value in (
                    ("prompt_tokens", prompt_tokens),
                    ("completion_tokens", 157),
                    ("reasoning_tokens", 66),
                    ("cache_read_tokens", 17152),
                    ("cache_write_tokens", 0),
                )
            },
            "cost": {
                "value": cost,
                "availability": cost_availability,
                "observed_attempts": cost_observed_attempts,
                "missing_attempts": cost_missing_attempts,
                "currency": "USD",
                "provenance": cost_provenance,
                "provenance_counts": {cost_provenance or "unavailable": model_attempts},
                "interpretation": cost_interpretation,
            },
            "response_models": {
                "counts": {"deepseek-flash": model_attempts},
                "unknown_attempts": 0,
                "conflicting_attempts": 0,
            },
            "tools": {
                "calls": tool_calls,
                "results_recorded": tool_calls,
                "completed": tool_calls,
                "failed": 0,
                "incomplete": 0,
                "interrupted": 0,
                "unmatched_results": 0,
                "unmatched_result_status": {},
                "late_results": 0,
                "by_tool": (
                    {"file_editor": {"completed": tool_calls}} if tool_calls else {}
                ),
            },
        },
        "completeness": {
            "capture_count": 1,
            "closed_capture_count": 1 if closed else 0,
            "open_capture_ids": [] if closed else [capture_id],
            "capture_gap_counts": {},
            "incomplete_attempt_ids": incomplete_attempts,
            "incomplete_run_ids": incomplete_runs,
            "incomplete_tool_action_ids": incomplete_tools,
            "interrupted_tool_batches": 0,
            "late_tool_results": 0,
        },
    }


def _summary_v3(**kwargs) -> dict[str, Any]:
    cache_available = kwargs.pop("cache_available", True)
    summary = _summary(**kwargs)
    summary["schema_version"] = 3
    for index, tool in enumerate(summary["tools"], start=1):
        if not cache_available:
            continue
        tool.update(
            read_cache_scope_id="a" * 32,
            read_cache_metrics={
                "hits": 2, "misses": 1, "invalidations": 0,
                "entries": 1, "capacity": 64,
                "repeat_read_actions": 2, "checkpoint_notices": 0,
            },
            read_cache_metric_deltas={
                "hits": 2, "misses": 1, "invalidations": 0,
                "repeat_read_actions": 2, "checkpoint_notices": 0,
            },
            read_cache_snapshot_seq=index,
        )
    has_tools = bool(summary["tools"]) and cache_available
    summary["totals"]["tools"]["read_cache_metrics"] = {
        "availability": "complete" if has_tools else "unavailable",
        "scope_count": 1 if has_tools else 0,
        "values": {
            "hits": 2 if has_tools else None,
            "misses": 1 if has_tools else None,
            "invalidations": 0 if has_tools else None,
            "entries": 1 if has_tools else None,
            "capacity": 64 if has_tools else None,
            "repeat_read_actions": 2 if has_tools else None,
            "checkpoint_notices": 0 if has_tools else None,
        },
        "hit_rate": 2 / 3 if has_tools else None,
        "provenance": "native_trajectory_observation" if has_tools else None,
        "interpretation": (
            "per_action_counter_deltas_and_final_executor_gauges"
            if has_tools else "unavailable"
        ),
    }
    summary["runs"] = [
        {
            "capture_id": summary["captures"][0]["capture_id"],
            "run_id": "run-1",
            "status": "completed",
            "started_at": "2026-12-23T13:44:53.800403Z",
            "ended_at": "2026-12-23T13:45:00.000000Z",
            "duration_seconds": 6.2,
            "record_complete": True,
            "attempt_ids": [
                attempt["attempt_id"] for attempt in summary["attempts"]
            ],
            "attempts": summary["totals"]["attempts"],
            "tokens": summary["totals"]["tokens"],
            "cost": summary["totals"]["cost"],
            "response_models": summary["totals"]["response_models"],
            "tools": summary["totals"]["tools"],
        }
    ]
    return summary


def _body(summary: dict[str, Any], *, digest: str = "a" * 64, row_count: int = 28):
    return {
        "summary": summary,
        "source_id": "agent-host-1",
        "source_digest": digest,
        "source_row_count": row_count,
        "collector_version": "1.0.0",
    }


def _url(conversation_id: str = CONVERSATION, capture_id: str = CAPTURE) -> str:
    return f"{BASE}/{conversation_id}/{capture_id}"


async def _row(async_session: AsyncSession) -> TrajectoryCaptureSummary | None:
    return (
        (await async_session.execute(select(TrajectoryCaptureSummary)))
        .scalars()
        .first()
    )


async def test_new_capture_is_created_with_consistent_projections(
    async_client, async_session
):
    summary = _summary(
        gaps=[
            {"seq": 1, "kind": "spool_lost", "error_type": None, "row_kind": None},
            {"seq": 2, "kind": "spool_full", "error_type": None, "row_kind": None},
        ],
        incomplete_attempts=["a1"],
        incomplete_runs=["r1", "r2"],
        incomplete_tools=["t1", "t2", "t3"],
    )
    response = await async_client.put(_url(), json=_body(summary, digest="b" * 64))

    assert response.status_code == 201, response.text
    assert response.json() == {
        "status": "created",
        "conversation_id": str(CONVERSATION_UUID),
        "capture_id": CAPTURE,
        "schema_version": 2,
        "revision": 1,
        "source_digest": "b" * 64,
        "capture_closed": True,
    }
    stored = await _row(async_session)
    assert stored is not None
    assert stored.conversation_id == CONVERSATION_UUID
    assert stored.capture_id == CAPTURE
    assert stored.schema_version == 2
    assert stored.sdk_version == "1.69.3"
    assert stored.summary == summary
    assert stored.source_id == "agent-host-1"
    assert stored.source_digest == "b" * 64
    assert stored.source_row_count == 28
    assert stored.capture_closed is True
    assert stored.capture_started_at.tzinfo == UTC
    assert stored.capture_ended_at is not None
    assert stored.revision == 1
    assert stored.collected_at is not None
    assert stored.collector_version == "1.0.0"
    assert stored.total_cost_value == pytest.approx(summary["totals"]["cost"]["value"])
    assert stored.total_cost_availability == "complete"
    assert stored.total_cost_provenance == "usage_or_pricing"
    assert stored.prompt_tokens == summary["totals"]["tokens"]["prompt_tokens"]["value"]
    assert stored.model_attempts == summary["totals"]["attempts"]["model_attempts"]
    assert stored.confirmed_tool_calls == summary["totals"]["tools"]["calls"]
    assert stored.capture_gaps == len(summary["captures"][0]["capture_gaps"])
    assert stored.incomplete_records == 6


async def test_v3_cache_metrics_persist_and_read_back(async_client, async_session):
    summary = _summary_v3()
    created = await async_client.put(_url(), json=_body(summary, digest="9" * 64))
    assert created.status_code == 201, created.text
    assert created.json()["schema_version"] == 3

    stored = await _row(async_session)
    assert stored is not None
    assert stored.schema_version == 3
    assert stored.summary["tools"][0]["read_cache_scope_id"] == "a" * 32
    assert (
        stored.summary["totals"]["tools"]["read_cache_metrics"]["values"]["hits"]
        == 2
    )

    read = await async_client.get(
        READ_BASE, params=[("conversation_id", CONVERSATION)]
    )
    assert read.status_code == 200, read.text
    capture = read.json()["captures"][0]
    assert capture["schema_version"] == 3
    assert capture["summary"]["tools"][0]["read_cache_metrics"]["hits"] == 2
    assert (
        capture["summary"]["runs"][0]["tools"]["read_cache_metrics"]["values"]["hits"]
        == 2
    )


async def test_schema_v3_preserves_unavailable_cache_metrics_as_null(async_client):
    summary = _summary_v3(tool_calls=0)
    metrics = summary["totals"]["tools"]["read_cache_metrics"]
    assert metrics["availability"] == "unavailable"
    assert metrics["values"]["hits"] is None
    response = await async_client.put(_url(), json=_body(summary, digest="a" * 64))
    assert response.status_code == 201, response.text



async def test_v3_missing_cache_observations_remain_unavailable(async_client):
    summary = _summary_v3(cache_available=False)
    metrics = summary["totals"]["tools"]["read_cache_metrics"]
    assert metrics["availability"] == "unavailable"
    assert metrics["values"]["hits"] is None
    response = await async_client.put(_url(), json=_body(summary))
    assert response.status_code == 201, response.text


async def test_schema_v3_rejects_raw_cache_payload(async_client, async_session):
    secret = "PRIVATE_FILE_CONTENT_MUST_NOT_BE_PERSISTED"
    summary = _summary_v3()
    summary["tools"][0]["read_cache_metrics"]["raw_payload"] = secret
    response = await async_client.put(_url(), json=_body(summary))
    assert response.status_code == 422
    assert secret not in response.text
    assert await _row(async_session) is None


async def test_same_digest_retry_is_unchanged_noop(async_client, async_session):
    payload = _body(_summary(), digest="c" * 64)
    first = await async_client.put(_url(), json=payload)
    assert first.status_code == 201
    stored = await _row(async_session)
    assert stored is not None
    first_collected_at = stored.collected_at

    second = await async_client.put(_url(), json=payload)

    assert second.status_code == 200
    assert second.json()["status"] == "unchanged"
    assert second.json()["revision"] == 1
    stored = await _row(async_session)
    assert stored.revision == 1
    assert stored.collected_at == first_collected_at
    assert stored.source_digest == "c" * 64


async def test_open_capture_revision_update_recomputes_projections(
    async_client, async_session
):
    first_summary = _summary(closed=False, prompt_tokens=10, cost=0.1)
    created = await async_client.put(_url(), json=_body(first_summary, digest="1" * 64))
    assert created.status_code == 201
    assert created.json()["capture_closed"] is False

    updated_summary = _summary(
        closed=False,
        prompt_tokens=50,
        cost=0.25,
        cost_availability="partial",
        cost_provenance="mixed",
        model_attempts=4,
        tool_calls=2,
    )
    updated = await async_client.put(
        _url(), json=_body(updated_summary, digest="2" * 64)
    )

    assert updated.status_code == 200, updated.text
    assert updated.json()["status"] == "updated"
    assert updated.json()["revision"] == 2
    assert updated.json()["source_digest"] == "2" * 64
    stored = await _row(async_session)
    assert stored is not None
    assert stored.revision == 2
    assert stored.summary == updated_summary
    assert stored.source_digest == "2" * 64
    assert stored.prompt_tokens == 50
    assert stored.total_cost_value == pytest.approx(0.25)
    assert stored.total_cost_availability == "partial"
    assert stored.total_cost_provenance == "mixed"
    assert stored.model_attempts == 4
    assert stored.confirmed_tool_calls == 2

    closed_summary = _summary(closed=True, prompt_tokens=50, cost=0.25)
    closed = await async_client.put(_url(), json=_body(closed_summary, digest="3" * 64))
    assert closed.status_code == 200
    assert closed.json()["status"] == "updated"
    assert closed.json()["revision"] == 3
    assert closed.json()["capture_closed"] is True


async def test_closed_capture_is_immutable(async_client, async_session, caplog):
    original = _body(_summary(prompt_tokens=100), digest="4" * 64)
    created = await async_client.put(_url(), json=original)
    assert created.status_code == 201

    changed_summary = _summary(prompt_tokens=999)
    conflict = await async_client.put(
        _url(), json=_body(changed_summary, digest="5" * 64)
    )

    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["status"] == "conflict"
    assert conflict.json()["revision"] == 1
    assert conflict.json()["source_digest"] == "4" * 64
    stored = await _row(async_session)
    assert stored is not None
    assert stored.summary["totals"]["tokens"]["prompt_tokens"]["value"] == 100
    assert stored.prompt_tokens == 100
    assert stored.source_digest == "4" * 64
    assert stored.revision == 1
    assert "Rejected closed trajectory capture conflict" in caplog.text

    retry = await async_client.put(_url(), json=original)
    assert retry.status_code == 200
    assert retry.json()["status"] == "unchanged"


@pytest.mark.parametrize(
    ("path_conversation", "path_capture", "payload"),
    [
        (
            CONVERSATION,
            CAPTURE,
            {**_body(_summary()), "summary": {**_summary(), "schema_version": 1}},
        ),
        (
            CONVERSATION,
            CAPTURE,
            {**_body(_summary()), "summary": {**_summary(), "schema_version": 4}},
        ),
        (
            CONVERSATION,
            CAPTURE,
            _body(
                _summary(conversation_id="1" * 32),
            ),
        ),
        (
            CONVERSATION,
            CAPTURE,
            _body(_summary(capture_id="2" * 32)),
        ),
        (
            str(uuid.UUID("11111111-1111-1111-1111-111111111111")),
            CAPTURE,
            _body(_summary()),
        ),
        (
            "not-a-uuid",
            CAPTURE,
            _body(_summary()),
        ),
        (
            CONVERSATION,
            "short",
            _body(_summary()),
        ),
        (
            CONVERSATION,
            CAPTURE,
            _body(_summary(), digest="not-hex"),
        ),
        (
            CONVERSATION,
            CAPTURE,
            _body(_summary(), row_count=27),
        ),
    ],
)
async def test_schema_and_identity_validation_rejects_inconsistent_requests(
    async_client, async_session, path_conversation, path_capture, payload
):
    response = await async_client.put(
        _url(path_conversation, path_capture), json=payload
    )
    assert response.status_code == 422, response.text
    assert await _row(async_session) is None


async def test_required_summary_fields_are_validated(async_client, async_session):
    summary = _summary()
    del summary["totals"]["cost"]["value"]
    summary["totals"]["cost"]["availability"] = "bogus"
    response = await async_client.put(_url(), json=_body(summary))
    assert response.status_code == 422

    summary = _summary(closed=True)
    summary["captures"][0]["ended_at"] = None
    response = await async_client.put(_url(), json=_body(summary))
    assert response.status_code == 422

    summary = _summary()
    del summary["completeness"]
    response = await async_client.put(_url(), json=_body(summary))
    assert response.status_code == 422
    assert await _row(async_session) is None


@pytest.mark.parametrize(
    "path",
    [
        ("attempts", 0, "prompt"),
        ("captures", 0, "raw_payload"),
        ("tools", 0, "arguments"),
        ("totals", "cost", "raw_payload"),
        ("completeness", "secret"),
        ("attempts", 0, "tokens", "values", "raw_tokens"),
    ],
)
async def test_unknown_nested_summary_fields_are_rejected_without_persistence(
    async_client, async_session, caplog, path
):
    secret = "SECRET_PROMPT_CONTENT_DO_NOT_PERSIST"
    summary = _summary()
    target: Any = summary
    for part in path[:-1]:
        target = target[part]
    target[path[-1]] = secret
    response = await async_client.put(_url(), json=_body(summary))

    assert response.status_code == 422, response.text
    assert secret not in response.text
    assert secret not in caplog.text
    assert await _row(async_session) is None


async def test_secret_prompt_field_is_rejected_with_422_without_persistence(
    async_client, async_session, caplog
):
    secret = "RAW_PROMPT_SECRET_VALUE"
    summary = _summary()
    summary["attempts"][0]["prompt"] = secret
    response = await async_client.put(_url(), json=_body(summary))

    assert response.status_code == 422
    assert secret not in response.text
    assert secret not in caplog.text
    assert await _row(async_session) is None


async def test_valid_partial_cost_summary_is_accepted(async_client, async_session):
    summary = _summary(
        closed=False,
        cost_availability="partial",
        cost=0.25,
        cost_provenance="mixed",
        model_attempts=4,
    )
    response = await async_client.put(_url(), json=_body(summary, digest="7" * 64))
    assert response.status_code == 201, response.text
    stored = await _row(async_session)
    assert stored is not None
    assert stored.total_cost_availability == "partial"
    assert stored.total_cost_value == pytest.approx(0.25)
    assert stored.total_cost_provenance == "mixed"


async def test_valid_unavailable_cost_summary_is_accepted(async_client, async_session):
    summary = _summary(
        closed=False,
        cost=None,
        cost_availability="unavailable",
        cost_provenance=None,
    )
    response = await async_client.put(_url(), json=_body(summary, digest="8" * 64))
    assert response.status_code == 201, response.text
    stored = await _row(async_session)
    assert stored is not None
    assert stored.total_cost_availability == "unavailable"
    assert stored.total_cost_value is None
    assert stored.total_cost_provenance is None


@pytest.mark.parametrize(
    "mutate",
    [
        lambda summary: summary["totals"]["attempts"].__setitem__(
            "model_attempts",
            summary["totals"]["attempts"]["model_attempts"] + 1,
        ),
        lambda summary: summary["totals"]["tools"].__setitem__(
            "calls", summary["totals"]["tools"]["calls"] + 1
        ),
        lambda summary: summary["completeness"].__setitem__("capture_count", 2),
        lambda summary: summary["totals"]["cost"].__setitem__("value", None),
        lambda summary: summary["totals"]["cost"].update(
            {
                "availability": "unavailable",
                "value": 0.125,
                "observed_attempts": 0,
                "missing_attempts": 3,
                "interpretation": "unavailable",
            }
        ),
        lambda summary: summary["totals"]["cost"].update(
            {
                "availability": "partial",
                "value": None,
                "observed_attempts": 2,
                "missing_attempts": 1,
                "interpretation": "lower_bound_for_captured_attempts",
            }
        ),
        lambda summary: summary["totals"]["cost"].update(
            {
                "availability": "partial",
                "value": 0.125,
                "observed_attempts": 3,
                "missing_attempts": 0,
                "interpretation": "lower_bound_for_captured_attempts",
            }
        ),
        lambda summary: summary["totals"]["cost"].update(
            {
                "availability": "partial",
                "value": 0.125,
                "observed_attempts": 1,
                "missing_attempts": 1,
                "interpretation": "lower_bound_for_captured_attempts",
            }
        ),
        lambda summary: summary["attempts"][0]["cost"].__setitem__("value", None),
    ],
)
async def test_inconsistent_summary_invariants_are_rejected_without_persistence(
    async_client, async_session, mutate
):
    summary = _summary()
    mutate(summary)
    response = await async_client.put(_url(), json=_body(summary))

    assert response.status_code == 422, response.text
    assert await _row(async_session) is None


READ_BASE = f"{BASE}"


async def test_read_returns_persisted_privacy_safe_evidence(
    async_client, async_session
):
    summary = _summary()
    created = await async_client.put(_url(), json=_body(summary, digest="d" * 64))
    assert created.status_code == 201

    response = await async_client.get(
        READ_BASE, params=[("conversation_id", CONVERSATION)]
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["count"] == 1
    assert body["truncated"] is False
    [record] = body["captures"]
    assert set(record) == {
        "conversation_id",
        "capture_id",
        "schema_version",
        "revision",
        "source_digest",
        "capture_closed",
        "collected_at",
        "summary",
    }
    assert record["conversation_id"] == str(CONVERSATION_UUID)
    assert record["capture_id"] == CAPTURE
    assert record["schema_version"] == 2
    assert record["revision"] == 1
    assert record["source_digest"] == "d" * 64
    assert record["capture_closed"] is True
    assert record["summary"] == summary
    assert "org_id" not in record
    assert "source_id" not in record
    assert "collector_version" not in record


async def test_read_missing_evidence_is_empty_not_a_synthetic_record(async_client):
    response = await async_client.get(
        READ_BASE,
        params=[("conversation_id", "11111111-1111-4111-8111-111111111111")],
    )
    assert response.status_code == 200
    assert response.json() == {"captures": [], "count": 0, "truncated": False}


async def test_read_returns_multiple_open_incomplete_and_resumed_captures(
    async_client, async_session
):
    second_capture = "a" * 32
    closed = _summary()
    open_incomplete = _summary(
        capture_id=second_capture,
        closed=False,
        gaps=[{"seq": 1, "kind": "spool_lost", "error_type": None, "row_kind": None}],
        incomplete_attempts=["attempt-0"],
    )
    assert (
        await async_client.put(_url(), json=_body(closed, digest="1" * 64))
    ).status_code == 201
    assert (
        await async_client.put(
            _url(capture_id=second_capture),
            json=_body(open_incomplete, digest="2" * 64),
        )
    ).status_code == 201
    # A new digest for the open capture replaces it as a higher revision.
    resumed = _summary(capture_id=second_capture, closed=False, prompt_tokens=100)
    assert (
        await async_client.put(
            _url(capture_id=second_capture),
            json=_body(resumed, digest="3" * 64),
        )
    ).status_code == 200
    # Duplicate ingestion of the closed capture remains a single no-op record.
    assert (
        await async_client.put(_url(), json=_body(closed, digest="1" * 64))
    ).status_code == 200

    response = await async_client.get(
        READ_BASE, params=[("conversation_id", CONVERSATION)]
    )
    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 2
    assert body["truncated"] is False
    by_capture = {item["capture_id"]: item for item in body["captures"]}
    assert set(by_capture) == {CAPTURE, second_capture}
    assert by_capture[CAPTURE]["revision"] == 1
    assert by_capture[CAPTURE]["capture_closed"] is True
    assert by_capture[second_capture]["revision"] == 2
    assert by_capture[second_capture]["capture_closed"] is False
    assert by_capture[second_capture]["source_digest"] == "3" * 64
    assert by_capture[second_capture]["summary"]["completeness"][
        "open_capture_ids"
    ] == [second_capture]
    assert by_capture[second_capture]["summary"]["captures"][0]["capture_gaps"] == []


async def test_read_truncation_is_explicit_for_bounded_batches(async_client):
    for capture_id in ("a" * 32, "b" * 32):
        response = await async_client.put(
            _url(capture_id=capture_id),
            json=_body(_summary(capture_id=capture_id), digest=capture_id * 2),
        )
        assert response.status_code == 201

    response = await async_client.get(
        READ_BASE,
        params=[("conversation_id", CONVERSATION), ("limit", "1")],
    )
    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 1
    assert body["truncated"] is True
    assert len(body["captures"]) == 1


async def test_read_requires_view_permission_and_isolates_organizations(
    async_client, async_session, mock_readonly_user
):
    summary = _summary()
    created = await async_client.put(_url(), json=_body(summary, digest="e" * 64))
    assert created.status_code == 201

    async def use_readonly():
        return mock_readonly_user

    app.dependency_overrides[authenticate_request] = use_readonly
    readonly = await async_client.get(
        READ_BASE, params=[("conversation_id", CONVERSATION)]
    )
    assert readonly.status_code == 200
    assert readonly.json()["count"] == 1

    no_permissions = AuthenticatedUser(
        user_id=uuid.uuid4(),
        org_id=uuid.UUID("87654321-4321-8765-4321-876543218765"),
        email="member@example.com",
        role="member",
        permissions=[],
        auth_method=AuthMethod.API_KEY,
        api_key="test-api-key",
    )
    app.dependency_overrides[authenticate_request] = lambda: no_permissions
    denied = await async_client.get(
        READ_BASE, params=[("conversation_id", CONVERSATION)]
    )
    assert denied.status_code == 403

    other_org = AuthenticatedUser(
        user_id=uuid.uuid4(),
        org_id=uuid.uuid4(),
        email="other@example.com",
        role="owner",
        permissions=["view_automations", "manage_automations"],
        auth_method=AuthMethod.API_KEY,
        api_key="other-api-key",
    )
    app.dependency_overrides[authenticate_request] = lambda: other_org
    hidden = await async_client.get(
        READ_BASE, params=[("conversation_id", CONVERSATION)]
    )
    assert hidden.status_code == 200
    assert hidden.json() == {"captures": [], "count": 0, "truncated": False}

    cross_tenant_write = await async_client.put(
        _url(), json=_body(summary, digest="f" * 64)
    )
    assert cross_tenant_write.status_code == 409
    stored = await _row(async_session)
    assert stored is not None
    assert stored.org_id == mock_readonly_user.org_id
    assert stored.source_digest == "e" * 64


async def test_read_validates_conversation_ids_and_batch_bound(async_client):
    invalid = await async_client.get(
        READ_BASE, params=[("conversation_id", "not-a-uuid")]
    )
    assert invalid.status_code == 422

    too_many = [("conversation_id", str(uuid.uuid4())) for _ in range(101)]
    bounded = await async_client.get(READ_BASE, params=too_many)
    assert bounded.status_code == 422


async def test_ingestion_requires_authentication(
    async_engine, async_session_factory, async_session, monkeypatch
):
    monkeypatch.delenv("AUTOMATION_AGENT_SERVER_URL", raising=False)
    monkeypatch.delenv("AUTOMATION_LOCAL_API_KEY", raising=False)
    clear_config_cache()

    async def override_get_session(request: Request):
        bind_request(async_session, request)
        yield async_session

    app.dependency_overrides.clear()
    app.dependency_overrides[get_session] = override_get_session
    app.state.engine = async_engine
    app.state.session_factory = async_session_factory
    http_client = create_http_client()
    app.state.http_client = http_client
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.put(_url(), json=_body(_summary()))
        assert response.status_code == 401
    finally:
        await http_client.aclose()
        app.dependency_overrides.clear()
        clear_config_cache()


async def test_ingestion_requires_manage_automations_permission(
    async_client, mock_readonly_user
):
    async def override_authenticate():
        return mock_readonly_user

    app.dependency_overrides[authenticate_request] = override_authenticate
    response = await async_client.put(_url(), json=_body(_summary()))
    assert response.status_code == 403


@pytest.fixture
async def concurrent_client(dual_db_production_engine, mock_authenticated_user):
    engine = dual_db_production_engine
    async_session_factory = async_sessionmaker(
        engine, class_=AsyncSession, expire_on_commit=False
    )

    async def override_authenticate():
        return mock_authenticated_user

    app.dependency_overrides.clear()
    app.dependency_overrides[authenticate_request] = override_authenticate
    app.state.engine = engine
    app.state.session_factory = async_session_factory
    http_client = create_http_client()
    app.state.http_client = http_client
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            yield client
    finally:
        await http_client.aclose()
        app.dependency_overrides.clear()


async def test_concurrent_same_digest_creates_one_row(
    concurrent_client, dual_db_production_engine
):
    payload = _body(_summary(closed=False), digest="6" * 64)
    responses = await asyncio.gather(
        *[concurrent_client.put(_url(), json=payload) for _ in range(4)]
    )
    statuses = sorted(response.json()["status"] for response in responses)
    assert statuses == ["created", "unchanged", "unchanged", "unchanged"], [
        (response.status_code, response.text) for response in responses
    ]
    assert sorted(response.status_code for response in responses) == [
        200,
        200,
        200,
        201,
    ]

    factory = async_sessionmaker(
        dual_db_production_engine, class_=AsyncSession, expire_on_commit=False
    )
    async with factory() as session:
        rows = (await session.execute(select(TrajectoryCaptureSummary))).scalars().all()
    assert len(rows) == 1
    assert rows[0].revision == 1
    assert rows[0].source_digest == "6" * 64


async def test_concurrent_open_updates_increment_revision(
    concurrent_client, dual_db_production_engine
):
    payloads = [
        _body(_summary(closed=False, prompt_tokens=10 + index), digest=f"{index}" * 64)
        for index in range(1, 5)
    ]
    responses = await asyncio.gather(
        *[concurrent_client.put(_url(), json=payload) for payload in payloads]
    )
    assert all(response.status_code in (200, 201) for response in responses), [
        (response.status_code, response.text) for response in responses
    ]
    statuses = sorted(response.json()["status"] for response in responses)
    assert statuses == ["created", "updated", "updated", "updated"]

    factory = async_sessionmaker(
        dual_db_production_engine, class_=AsyncSession, expire_on_commit=False
    )
    async with factory() as session:
        rows = (await session.execute(select(TrajectoryCaptureSummary))).scalars().all()
    assert len(rows) == 1
    assert rows[0].revision == 4
    assert rows[0].source_digest in {f"{index}" * 64 for index in range(1, 5)}
