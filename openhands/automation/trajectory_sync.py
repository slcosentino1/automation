"""Reconcile persisted native trajectory summaries into run projections.

The platform trajectory collector already owns native journal parsing and
summary validation. This module only consumes the privacy-safe persisted
summaries to update existing normalized Automation structures: the run's
``cost``/metadata columns and platform-sourced ``automation_outcome_values``
rows. It is idempotent for repeated ingestion of the same captures.
"""

from __future__ import annotations

import logging
import math
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from openhands.automation.models import (
    Automation,
    AutomationOutcomeValue,
    AutomationRun,
    TrajectoryCaptureSummary,
)
from openhands.automation.utils import utcnow

logger = logging.getLogger(__name__)

TOKEN_FIELDS = (
    "prompt_tokens",
    "completion_tokens",
    "reasoning_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
)
OUTCOME_PREFIX = "platform.trajectory."


def _parse_time(value: Any) -> float | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    numeric = float(value)
    if not math.isfinite(numeric) or numeric < 0:
        return None
    return numeric


def _rank(row: Mapping[str, Any]) -> tuple:
    collected = row.get("collected_at")
    if isinstance(collected, datetime):
        collected_text = collected.astimezone(timezone.utc).isoformat()
    else:
        collected_text = str(collected or "")
    return (
        int(row.get("schema_version") or 0),
        int(row.get("revision") or 0),
        collected_text,
        str(row.get("source_digest") or ""),
    )


def aggregate_capture_metrics(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Aggregate persisted capture summaries with capture/attempt deduplication.

    Older schema versions of the same capture, older revisions, and duplicate
    attempt/action ids across resumed captures are counted once. Missing usage
    remains unavailable/null and is never converted into a synthetic zero.
    """
    latest: dict[str, Mapping[str, Any]] = {}
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        capture_id = str(row.get("capture_id") or "")
        if not capture_id:
            continue
        current = latest.get(capture_id)
        if current is None or _rank(row) > _rank(current):
            latest[capture_id] = row

    attempt_ids: set[str] = set()
    tool_ids: set[str] = set()
    token_values = {field: 0 for field in TOKEN_FIELDS}
    token_observed = {field: 0 for field in TOKEN_FIELDS}
    token_missing = {field: 0 for field in TOKEN_FIELDS}
    cost_values: list[float] = []
    cost_missing = 0
    attempt_count = 0
    intervals: list[tuple[float, float]] = []
    captures_all_closed = True
    capture_count = 0
    schema_versions: Counter[int] = Counter()
    source_ids: set[str] = set()

    for capture_id, row in sorted(latest.items()):
        capture_count += 1
        schema_version = int(row.get("schema_version") or 0)
        schema_versions[schema_version] += 1
        if not row.get("capture_closed"):
            captures_all_closed = False
        if row.get("source_id"):
            source_ids.add(str(row["source_id"]))
        summary = row.get("summary")
        if not isinstance(summary, Mapping):
            continue
        for capture in summary.get("captures") or ():
            if not isinstance(capture, Mapping) or str(capture.get("capture_id")) != capture_id:
                continue
            start = _parse_time(capture.get("started_at"))
            end = _parse_time(capture.get("ended_at"))
            if start is not None and end is not None and end >= start:
                intervals.append((start, end))
            if not capture.get("closed"):
                captures_all_closed = False
            elif capture.get("capture_gaps"):
                captures_all_closed = False

        for attempt in summary.get("attempts") or ():
            if not isinstance(attempt, Mapping):
                continue
            if str(attempt.get("capture_id") or capture_id) != capture_id:
                continue
            attempt_id = str(attempt.get("attempt_id") or "")
            key = attempt_id or f"{capture_id}:{len(attempt_ids)}"
            if key in attempt_ids:
                continue
            attempt_ids.add(key)
            attempt_count += 1
            tokens = attempt.get("tokens")
            values = tokens.get("values") if isinstance(tokens, Mapping) else None
            if isinstance(values, Mapping):
                for field in TOKEN_FIELDS:
                    raw = values.get(field)
                    if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0:
                        token_values[field] += raw
                        token_observed[field] += 1
                    else:
                        token_missing[field] += 1
            else:
                for field in TOKEN_FIELDS:
                    token_missing[field] += 1

            cost = attempt.get("cost")
            if isinstance(cost, Mapping) and cost.get("availability") == "complete":
                numeric = _finite_number(cost.get("value"))
                if numeric is not None:
                    cost_values.append(numeric)
                else:
                    cost_missing += 1
            else:
                cost_missing += 1
            if not attempt.get("record_complete"):
                captures_all_closed = False

        for tool in summary.get("tools") or ():
            if not isinstance(tool, Mapping):
                continue
            if str(tool.get("capture_id") or capture_id) != capture_id:
                continue
            action_id = str(tool.get("action_id") or "")
            key = action_id or f"{capture_id}:tool:{len(tool_ids)}"
            if key in tool_ids:
                continue
            tool_ids.add(key)

    token_metrics: dict[str, dict[str, Any]] = {}
    for field in TOKEN_FIELDS:
        total_missing = token_missing[field]
        if token_observed[field] == 0:
            availability = "unavailable"
            value = None
        else:
            value = token_values[field]
            availability = "complete" if total_missing == 0 else "partial"
        token_metrics[field] = {
            "value": value,
            "availability": availability,
            "provenance": "sdk_normalized_usage" if value is not None else None,
            "observed_attempts": token_observed[field],
            "missing_attempts": total_missing,
        }

    if attempt_count == 0 or cost_missing > 0:
        cost = {
            "value": None,
            "availability": "unavailable" if not cost_values else "partial",
            "observed_attempts": len(cost_values),
            "missing_attempts": cost_missing if attempt_count else 0,
            "provenance": "sdk_normalized_usage" if cost_values else None,
            "currency": "USD",
        }
        # Preserve a measured lower bound only in metadata when partial; never
        # publish a partial value as the run's accumulated cost.
        measured_total = round(sum(cost_values), 9) if cost_values else None
        cost["lower_bound_value"] = measured_total
    else:
        measured_total = round(sum(cost_values), 9)
        cost = {
            "value": measured_total,
            "availability": "complete",
            "observed_attempts": len(cost_values),
            "missing_attempts": 0,
            "provenance": "sdk_normalized_usage",
            "currency": "USD",
        }

    merged: list[list[float]] = []
    for start, end in sorted(intervals):
        if not merged or start > merged[-1][1]:
            merged.append([start, end])
        else:
            merged[-1][1] = max(merged[-1][1], end)
    elapsed_seconds = (
        round(sum(end - start for start, end in merged), 6) if merged else None
    )
    return {
        "capture_count": capture_count,
        "capture_ids": sorted(latest),
        "schema_versions": sorted(schema_versions),
        "source_ids": sorted(source_ids),
        "captures_closed": bool(capture_count) and captures_all_closed,
        "model_attempts": attempt_count,
        "tool_calls": len(tool_ids),
        "tokens": token_metrics,
        "cost": cost,
        "elapsed_seconds": elapsed_seconds,
        "privacy": {
            "contains_prompts": False,
            "contains_model_responses": False,
            "contains_tool_payloads": False,
        },
    }


def _outcome_value_type(value: Any) -> str:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return "number"
    if isinstance(value, str):
        return "string"
    return "json"


def _outcome_row(
    *,
    org_id: UUID,
    factory_id: UUID | None,
    automation_id: UUID,
    run_id: UUID,
    key: str,
    value: Any,
) -> AutomationOutcomeValue:
    value_type = _outcome_value_type(value)
    columns: dict[str, Any] = {
        "numeric_value": None,
        "text_value": None,
        "boolean_value": None,
        "datetime_value": None,
        "json_value": None,
    }
    if value_type == "number":
        columns["numeric_value"] = float(value)
    elif value_type == "boolean":
        columns["boolean_value"] = bool(value)
    elif value_type == "string":
        columns["text_value"] = value
    else:
        columns["json_value"] = value
    return AutomationOutcomeValue(
        org_id=org_id,
        factory_id=factory_id,
        automation_id=automation_id,
        run_id=run_id,
        source="platform",
        key=key,
        value_type=value_type,
        **columns,
    )


def trajectory_outcome_values(metrics: Mapping[str, Any]) -> dict[str, Any]:
    values: dict[str, Any] = {
        OUTCOME_PREFIX + "capture_count": int(metrics.get("capture_count") or 0),
        OUTCOME_PREFIX + "model_attempts": int(
            metrics.get("model_attempts") or 0
        ),
        OUTCOME_PREFIX + "tool_calls": int(metrics.get("tool_calls") or 0),
        OUTCOME_PREFIX + "captures_closed": bool(metrics.get("captures_closed")),
    }
    cost = metrics.get("cost") if isinstance(metrics.get("cost"), Mapping) else {}
    values[OUTCOME_PREFIX + "cost_usd"] = (
        float(cost["value"]) if cost.get("value") is not None else None
    )
    values[OUTCOME_PREFIX + "cost_availability"] = str(
        cost.get("availability") or "unavailable"
    )
    if cost.get("provenance"):
        values[OUTCOME_PREFIX + "cost_provenance"] = str(cost["provenance"])
    if metrics.get("elapsed_seconds") is not None:
        values[OUTCOME_PREFIX + "duration_seconds"] = float(
            metrics["elapsed_seconds"]
        )
    tokens = metrics.get("tokens") if isinstance(metrics.get("tokens"), Mapping) else {}
    for field in TOKEN_FIELDS:
        metric = tokens.get(field) if isinstance(tokens.get(field), Mapping) else {}
        if metric.get("value") is not None:
            values[OUTCOME_PREFIX + field] = int(metric["value"])
    # Omit unavailable/null values rather than persisting a misleading zero.
    return {key: value for key, value in values.items() if value is not None}


async def _capture_rows_for_conversation(
    session: AsyncSession, org_id: UUID, conversation_id: UUID
) -> list[dict[str, Any]]:
    rows = (
        await session.scalars(
            select(TrajectoryCaptureSummary).where(
                TrajectoryCaptureSummary.org_id == org_id,
                TrajectoryCaptureSummary.conversation_id == conversation_id,
            )
        )
    ).all()
    return [
        {
            "capture_id": row.capture_id,
            "schema_version": row.schema_version,
            "revision": row.revision,
            "collected_at": row.collected_at,
            "source_digest": row.source_digest,
            "source_id": row.source_id,
            "capture_closed": row.capture_closed,
            "summary": row.summary,
        }
        for row in rows
    ]


async def sync_run_trajectory_metrics(
    session: AsyncSession, org_id: UUID, conversation_id: UUID | str
) -> int:
    """Project persisted trajectory summaries onto matching Automation runs.

    Returns the number of runs updated. Safe to call repeatedly; platform
    outcome rows for the run are replaced atomically in the same transaction.
    """
    try:
        conversation_uuid = UUID(str(conversation_id))
    except (ValueError, TypeError, AttributeError):
        return 0
    captures = await _capture_rows_for_conversation(session, org_id, conversation_uuid)
    if not captures:
        return 0
    metrics = aggregate_capture_metrics(captures)

    runs = (
        await session.scalars(
            select(AutomationRun)
            .join(Automation, Automation.id == AutomationRun.automation_id)
            .where(
                Automation.org_id == org_id,
                AutomationRun.conversation_id == str(conversation_uuid),
            )
        )
    ).all()
    if not runs:
        return 0
    cost_value = metrics["cost"].get("value")
    projected_cost = float(cost_value) if cost_value is not None else None
    now = utcnow()
    projected_metrics = {**metrics, "projected_at": now.isoformat()}
    for run in runs:
        metadata = dict(run.run_metadata or {})
        metadata["trajectory"] = projected_metrics
        if projected_cost is not None:
            run.cost = projected_cost
        else:
            # Unknown/unavailable cost must remain NULL, never a synthetic 0.
            run.cost = None
        run.run_metadata = metadata
        automation = await session.get(Automation, run.automation_id)
        factory_id = automation.factory_id if automation is not None else None
        await session.execute(
            delete(AutomationOutcomeValue).where(
                AutomationOutcomeValue.run_id == run.id,
                AutomationOutcomeValue.source == "platform",
                AutomationOutcomeValue.key.like(OUTCOME_PREFIX + "%"),
            )
        )
        values = trajectory_outcome_values(metrics)
        for key, value in values.items():
            session.add(
                _outcome_row(
                    org_id=org_id,
                    factory_id=factory_id,
                    automation_id=run.automation_id,
                    run_id=run.id,
                    key=key,
                    value=value,
                )
            )
    await session.flush()
    return len(runs)
