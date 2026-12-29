"""Authenticated persistence and read API for native trajectory summaries."""

from __future__ import annotations

import logging
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import select
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.ext.asyncio import AsyncSession

from openhands.automation.auth import AuthenticatedUser, require_permission
from openhands.automation.db import get_session
from openhands.automation.models import TrajectoryCaptureSummary
from openhands.automation.trajectory_schemas import (
    IngestTrajectoryCaptureRequest,
    IngestTrajectoryCaptureResponse,
    TrajectoryCaptureEvidenceRecord,
    TrajectoryCaptureEvidenceResponse,
    TrajectoryCaptureProjection,
    normalize_capture_id,
    parse_conversation_id,
    validate_trajectory_summary,
)
from openhands.automation.trajectory_sync import sync_run_trajectory_metrics
from openhands.automation.utils import utcnow


logger = logging.getLogger(__name__)
router = APIRouter(prefix="/v1", tags=["Trajectory"])
_require_manage_automations = require_permission("manage_automations")
_require_view_automations = require_permission("view_automations")
_MAX_READ_CONVERSATIONS = 100
_DEFAULT_READ_LIMIT = 200
_MAX_READ_LIMIT = 500


@router.put(
    "/trajectory/captures/{conversation_id}/{capture_id}",
    response_model=IngestTrajectoryCaptureResponse,
)
async def ingest_trajectory_capture(
    conversation_id: str,
    capture_id: str,
    body: IngestTrajectoryCaptureRequest,
    response: Response,
    _user: AuthenticatedUser = Depends(_require_manage_automations),
    session: AsyncSession = Depends(get_session, scope="function"),
) -> IngestTrajectoryCaptureResponse:
    """Persist one capture summary idempotently.

    Same identity and digest is a no-op; an open capture accepts a new digest
    as a new revision; a closed capture with a different digest is rejected as
    a conflict and never overwritten.
    """
    try:
        conversation_uuid = parse_conversation_id(conversation_id)
        canonical_capture = normalize_capture_id(capture_id)
        projection = validate_trajectory_summary(
            body.summary,
            expected_conversation_id=conversation_uuid,
            expected_capture_id=canonical_capture,
        )
    except ValueError as error:
        logger.warning(
            "Rejected trajectory capture summary conversation_id=%s capture_id=%s "
            "reason=%s",
            conversation_id,
            capture_id,
            error,
        )
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(error),
        ) from error

    if body.source_row_count != projection.source_row_count:
        logger.warning(
            "Rejected trajectory capture summary conversation_id=%s capture_id=%s "
            "reason=source_row_count_mismatch",
            conversation_uuid,
            canonical_capture,
        )
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="source_row_count does not match the capture summary",
        )

    values = {
        "org_id": _user.org_id,
        "conversation_id": conversation_uuid,
        "capture_id": canonical_capture,
        "schema_version": projection.schema_version,
        "sdk_version": projection.sdk_version,
        "summary": body.summary,
        "source_id": body.source_id,
        "source_digest": body.source_digest,
        "source_row_count": body.source_row_count,
        "capture_closed": projection.capture_closed,
        "capture_started_at": projection.capture_started_at,
        "capture_ended_at": projection.capture_ended_at,
        "revision": 1,
        "collected_at": utcnow(),
        "collector_version": body.collector_version,
        **_projection_columns(projection),
    }
    dialect = session.get_bind().dialect.name
    insert = sqlite.insert if dialect == "sqlite" else postgresql.insert
    statement = (
        insert(TrajectoryCaptureSummary)
        .values(**values)
        .on_conflict_do_nothing(
            index_elements=[
                TrajectoryCaptureSummary.conversation_id,
                TrajectoryCaptureSummary.capture_id,
                TrajectoryCaptureSummary.schema_version,
            ]
        )
        .returning(TrajectoryCaptureSummary)
    )
    inserted = (await session.scalars(statement)).one_or_none()
    if inserted is not None:
        response.status_code = status.HTTP_201_CREATED
        logger.info(
            "Created trajectory capture summary conversation_id=%s capture_id=%s "
            "schema_version=%s revision=1 closed=%s",
            conversation_uuid,
            canonical_capture,
            projection.schema_version,
            projection.capture_closed,
        )
        await _sync_run_projection(session, _user.org_id, conversation_uuid)
        return _response(inserted, "created")

    query = select(TrajectoryCaptureSummary).where(
        TrajectoryCaptureSummary.org_id == _user.org_id,
        TrajectoryCaptureSummary.conversation_id == conversation_uuid,
        TrajectoryCaptureSummary.capture_id == canonical_capture,
        TrajectoryCaptureSummary.schema_version == projection.schema_version,
    )
    if dialect != "sqlite":
        query = query.with_for_update()
    existing = (await session.scalars(query)).one_or_none()
    if existing is None:
        logger.warning(
            "Rejected trajectory capture tenant conflict conversation_id=%s "
            "capture_id=%s schema_version=%s",
            conversation_uuid,
            canonical_capture,
            projection.schema_version,
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="trajectory capture identity is not available for this organization",
        )

    if existing.source_digest == body.source_digest:
        logger.info(
            "Trajectory capture summary unchanged conversation_id=%s capture_id=%s "
            "schema_version=%s revision=%s",
            conversation_uuid,
            canonical_capture,
            projection.schema_version,
            existing.revision,
        )
        await _sync_run_projection(session, _user.org_id, conversation_uuid)
        return _response(existing, "unchanged")

    if existing.capture_closed:
        logger.warning(
            "Rejected closed trajectory capture conflict conversation_id=%s "
            "capture_id=%s schema_version=%s revision=%s",
            conversation_uuid,
            canonical_capture,
            projection.schema_version,
            existing.revision,
        )
        response.status_code = status.HTTP_409_CONFLICT
        return _response(existing, "conflict")

    existing.sdk_version = projection.sdk_version
    existing.summary = body.summary
    existing.source_id = body.source_id
    existing.source_digest = body.source_digest
    existing.source_row_count = body.source_row_count
    existing.capture_closed = projection.capture_closed
    existing.capture_started_at = projection.capture_started_at
    existing.capture_ended_at = projection.capture_ended_at
    existing.revision = existing.revision + 1
    existing.collected_at = utcnow()
    existing.collector_version = body.collector_version
    for name, value in _projection_columns(projection).items():
        setattr(existing, name, value)
    await session.flush()
    logger.info(
        "Updated trajectory capture summary conversation_id=%s capture_id=%s "
        "schema_version=%s revision=%s closed=%s",
        conversation_uuid,
        canonical_capture,
        projection.schema_version,
        existing.revision,
        projection.capture_closed,
    )
    await _sync_run_projection(session, _user.org_id, conversation_uuid)
    return _response(existing, "updated")


@router.get(
    "/trajectory/captures",
    response_model=TrajectoryCaptureEvidenceResponse,
)
async def read_trajectory_captures(
    conversation_id: list[str] = Query(...),
    limit: int = Query(
        default=_DEFAULT_READ_LIMIT,
        ge=1,
        le=_MAX_READ_LIMIT,
    ),
    user: AuthenticatedUser = Depends(_require_view_automations),
    session: AsyncSession = Depends(get_session, scope="function"),
) -> TrajectoryCaptureEvidenceResponse:
    """Read persisted privacy-safe evidence for the caller's organization.

    The batch is bounded by ``limit``. If more rows match, ``truncated`` is
    true and callers must treat the result as incomplete evidence rather than
    silently evaluating a partial history. Only summary fields and ingestion
    provenance are returned; raw journals and collector internals stay local to
    the Agent Server host.
    """
    if len(conversation_id) > _MAX_READ_CONVERSATIONS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "at most "
                f"{_MAX_READ_CONVERSATIONS} conversation_id values are allowed per read"
            ),
        )
    try:
        conversation_ids = sorted(
            {parse_conversation_id(value) for value in conversation_id}
        )
    except ValueError as error:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(error),
        ) from error

    query = (
        select(TrajectoryCaptureSummary)
        .where(
            TrajectoryCaptureSummary.org_id == user.org_id,
            TrajectoryCaptureSummary.conversation_id.in_(conversation_ids),
        )
        .order_by(
            TrajectoryCaptureSummary.conversation_id,
            TrajectoryCaptureSummary.capture_id,
            TrajectoryCaptureSummary.schema_version,
        )
        .limit(limit + 1)
    )
    rows = list((await session.scalars(query)).all())
    truncated = len(rows) > limit
    rows = rows[:limit]
    logger.info(
        "Read trajectory capture summaries org_id=%s conversations=%s rows=%s "
        "truncated=%s",
        user.org_id,
        len(conversation_ids),
        len(rows),
        truncated,
    )
    return TrajectoryCaptureEvidenceResponse(
        captures=[TrajectoryCaptureEvidenceRecord.model_validate(row) for row in rows],
        count=len(rows),
        truncated=truncated,
    )


async def _sync_run_projection(
    session: AsyncSession, org_id: Any, conversation_id: Any
) -> None:
    """Best-effort normalized run projection; ingestion remains authoritative."""
    try:
        await sync_run_trajectory_metrics(session, org_id, conversation_id)
    except Exception:  # noqa: BLE001 - keep capture ingestion independent
        logger.exception(
            "Could not project trajectory capture onto run conversation_id=%s",
            conversation_id,
        )


def _projection_columns(projection: TrajectoryCaptureProjection) -> dict[str, Any]:
    return {
        "total_cost_value": projection.total_cost_value,
        "total_cost_availability": projection.total_cost_availability,
        "total_cost_provenance": projection.total_cost_provenance,
        "prompt_tokens": projection.prompt_tokens,
        "model_attempts": projection.model_attempts,
        "confirmed_tool_calls": projection.confirmed_tool_calls,
        "capture_gaps": projection.capture_gaps,
        "incomplete_records": projection.incomplete_records,
    }


def _response(
    record: TrajectoryCaptureSummary,
    outcome: Literal["created", "updated", "unchanged", "conflict"],
) -> IngestTrajectoryCaptureResponse:
    return IngestTrajectoryCaptureResponse(
        status=outcome,
        conversation_id=record.conversation_id,
        capture_id=record.capture_id,
        schema_version=record.schema_version,
        revision=record.revision,
        source_digest=record.source_digest,
        capture_closed=record.capture_closed,
    )
