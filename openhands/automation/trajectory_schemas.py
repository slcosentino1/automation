"""Schemas and validation for trajectory capture summary ingestion."""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)


SUPPORTED_SCHEMA_VERSION = 3
SUPPORTED_SCHEMA_VERSIONS = frozenset({2, 3})
CAPTURE_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")
CAPTURE_ID_INPUT_PATTERN = re.compile(r"^[0-9a-fA-F]{32}$")
SOURCE_DIGEST_PATTERN = r"^[0-9a-f]{64}$"

NonNegativeInt = Annotated[int, Field(ge=0)]
NonNegativeNumber = Annotated[float, Field(ge=0, allow_inf_nan=False)]
CacheHitRate = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]


def _validate_timestamp_string(value: str) -> str:
    if not value:
        raise ValueError("must be an RFC 3339 timestamp")
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise ValueError("must be an RFC 3339 timestamp") from error
    return value


Timestamp = Annotated[str, AfterValidator(_validate_timestamp_string)]


class _StrictSummaryModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class CaptureGap(_StrictSummaryModel):
    seq: int
    kind: str
    error_type: str | None
    row_kind: str | None


class TrajectoryCapture(_StrictSummaryModel):
    capture_id: str
    conversation_id: str
    sdk_version: str | None
    reason: str | None
    started_at: Timestamp | None
    ended_at: Timestamp | None
    closed: bool
    row_count: NonNegativeInt
    record_counts: dict[str, NonNegativeInt]
    capture_gaps: list[CaptureGap]

    @model_validator(mode="after")
    def validate_closed_timestamp(self) -> TrajectoryCapture:
        if self.closed and self.ended_at is None:
            raise ValueError("capture.ended_at is required for a closed capture")
        if not self.closed and self.ended_at is not None:
            raise ValueError("capture.ended_at must be null for an open capture")
        return self


class AttemptTokenValues(_StrictSummaryModel):
    prompt_tokens: NonNegativeInt | None
    completion_tokens: NonNegativeInt | None
    reasoning_tokens: NonNegativeInt | None
    cache_read_tokens: NonNegativeInt | None
    cache_write_tokens: NonNegativeInt | None


class AttemptTokens(_StrictSummaryModel):
    availability: Literal["complete", "partial", "unavailable"]
    provenance: Literal["sdk_normalized_usage"] | None
    values: AttemptTokenValues

    @model_validator(mode="after")
    def validate_token_availability(self) -> AttemptTokens:
        observed = sum(
            1
            for value in (
                self.values.prompt_tokens,
                self.values.completion_tokens,
                self.values.reasoning_tokens,
                self.values.cache_read_tokens,
                self.values.cache_write_tokens,
            )
            if value is not None
        )
        if observed == 5:
            expected = "complete"
        elif observed:
            expected = "partial"
        else:
            expected = "unavailable"
        if self.availability != expected:
            raise ValueError("attempt tokens availability does not match values")
        if observed and self.provenance != "sdk_normalized_usage":
            raise ValueError("observed attempt tokens require sdk_normalized_usage")
        if not observed and self.provenance is not None:
            raise ValueError("unavailable attempt tokens require null provenance")
        return self


class AttemptCost(_StrictSummaryModel):
    availability: Literal["complete", "unavailable"]
    value: NonNegativeNumber | None
    currency: Literal["USD"]
    provenance: str | None
    interpretation: Literal["complete_for_captured_attempts", "unavailable"]

    @model_validator(mode="after")
    def validate_attempt_cost(self) -> AttemptCost:
        if self.availability == "complete":
            if self.value is None:
                raise ValueError("complete attempt cost requires a numeric value")
            if self.provenance is None:
                raise ValueError("complete attempt cost requires provenance")
            if self.interpretation != "complete_for_captured_attempts":
                raise ValueError("complete attempt cost has invalid interpretation")
        else:
            if self.value is not None:
                raise ValueError("unavailable attempt cost requires a null value")
            if self.interpretation != "unavailable":
                raise ValueError("unavailable attempt cost has invalid interpretation")
        return self


class TrajectoryAttempt(_StrictSummaryModel):
    attempt_id: str
    capture_id: str
    request_id: str | None
    attempt: int | None
    usage_id: str | None
    adapter: str | None
    run_id: str | None
    response_model: str | None
    response_models: list[str]
    response_model_conflict: bool
    status: str
    error_type: str | None
    tokens: AttemptTokens
    cost: AttemptCost
    started_at: Timestamp | None
    ended_at: Timestamp | None
    duration_seconds: NonNegativeNumber | None
    record_complete: bool


class CountMetric(_StrictSummaryModel):
    value: NonNegativeInt | None
    availability: Literal["complete", "partial", "unavailable"]
    interpretation: Literal[
        "complete_for_captured_attempts",
        "lower_bound_for_captured_attempts",
        "unavailable",
    ]

    @model_validator(mode="after")
    def validate_count_metric(self) -> CountMetric:
        if self.availability == "unavailable":
            if self.value is not None:
                raise ValueError("unavailable count metric requires a null value")
            if self.interpretation != "unavailable":
                raise ValueError("unavailable count metric has invalid interpretation")
        elif self.value is None:
            raise ValueError("available count metric requires a value")
        elif self.availability == "complete":
            if self.interpretation != "complete_for_captured_attempts":
                raise ValueError("complete count metric has invalid interpretation")
        elif self.interpretation != "lower_bound_for_captured_attempts":
            raise ValueError("partial count metric has invalid interpretation")
        return self


class AttemptAggregate(_StrictSummaryModel):
    model_attempts: NonNegativeInt
    attempts_without_request_id: NonNegativeInt
    attempts_with_attempt_number_gt_one: NonNegativeInt
    retry_evidence_without_request_id: NonNegativeInt
    logical_requests: CountMetric
    retries: CountMetric
    completed: NonNegativeInt
    failed: NonNegativeInt
    cancelled: NonNegativeInt
    incomplete: NonNegativeInt
    unknown: NonNegativeInt


class TokenAggregate(_StrictSummaryModel):
    value: NonNegativeInt | None
    availability: Literal["complete", "partial", "unavailable"]
    observed_attempts: NonNegativeInt
    missing_attempts: NonNegativeInt
    provenance: Literal["sdk_normalized_usage"] | None
    interpretation: Literal[
        "complete_for_captured_attempts",
        "lower_bound_for_captured_attempts",
        "unavailable",
    ]

    @model_validator(mode="after")
    def validate_token_aggregate(self) -> TokenAggregate:
        if self.availability == "unavailable":
            if self.value is not None or self.observed_attempts != 0:
                raise ValueError("unavailable token aggregate is inconsistent")
            if self.provenance is not None or self.interpretation != "unavailable":
                raise ValueError("unavailable token aggregate has invalid metadata")
        elif self.availability == "complete":
            if self.value is None or self.observed_attempts == 0:
                raise ValueError("complete token aggregate requires observed values")
            if self.missing_attempts != 0:
                raise ValueError("complete token aggregate cannot have missing values")
            if (
                self.provenance != "sdk_normalized_usage"
                or self.interpretation != "complete_for_captured_attempts"
            ):
                raise ValueError("complete token aggregate has invalid metadata")
        else:
            if self.value is None or self.observed_attempts == 0:
                raise ValueError("partial token aggregate requires observed values")
            if self.missing_attempts == 0:
                raise ValueError("partial token aggregate requires missing values")
            if (
                self.provenance != "sdk_normalized_usage"
                or self.interpretation != "lower_bound_for_captured_attempts"
            ):
                raise ValueError("partial token aggregate has invalid metadata")
        return self


class TokenAggregateMap(_StrictSummaryModel):
    prompt_tokens: TokenAggregate
    completion_tokens: TokenAggregate
    reasoning_tokens: TokenAggregate
    cache_read_tokens: TokenAggregate
    cache_write_tokens: TokenAggregate


class CostAggregate(_StrictSummaryModel):
    value: NonNegativeNumber | None
    availability: Literal["complete", "partial", "unavailable"]
    observed_attempts: NonNegativeInt
    missing_attempts: NonNegativeInt
    currency: Literal["USD"]
    provenance: str | None
    provenance_counts: dict[str, NonNegativeInt]
    interpretation: Literal[
        "complete_for_captured_attempts",
        "lower_bound_for_captured_attempts",
        "unavailable",
    ]

    @model_validator(mode="after")
    def validate_cost_aggregate(self) -> CostAggregate:
        if self.availability == "unavailable":
            if self.value is not None:
                raise ValueError("unavailable cost requires a null value")
            if self.observed_attempts != 0:
                raise ValueError("unavailable cost cannot have observed attempts")
            if self.interpretation != "unavailable":
                raise ValueError("unavailable cost has invalid interpretation")
        elif self.availability == "complete":
            if self.value is None:
                raise ValueError("complete cost requires a numeric value")
            if self.observed_attempts == 0 or self.missing_attempts != 0:
                raise ValueError("complete cost cannot have missing attempts")
            if self.interpretation != "complete_for_captured_attempts":
                raise ValueError("complete cost has invalid interpretation")
        else:
            if self.value is None:
                raise ValueError("partial cost requires a numeric value")
            if self.observed_attempts == 0 or self.missing_attempts == 0:
                raise ValueError("partial cost requires observed and missing attempts")
            if self.interpretation != "lower_bound_for_captured_attempts":
                raise ValueError("partial cost has invalid interpretation")
        return self


class ResponseModelAggregate(_StrictSummaryModel):
    counts: dict[str, NonNegativeInt]
    unknown_attempts: NonNegativeInt
    conflicting_attempts: NonNegativeInt


class ToolAggregate(_StrictSummaryModel):
    calls: NonNegativeInt
    results_recorded: NonNegativeInt
    completed: NonNegativeInt
    failed: NonNegativeInt
    incomplete: NonNegativeInt
    interrupted: NonNegativeInt
    unmatched_results: NonNegativeInt
    unmatched_result_status: dict[str, NonNegativeInt]
    late_results: NonNegativeInt
    by_tool: dict[str, dict[str, NonNegativeInt]]

    @model_validator(mode="after")
    def validate_by_tool_outcomes(self) -> ToolAggregate:
        allowed = {
            "completed",
            "failed",
            "incomplete",
            "interrupted",
            "unmatched_result",
        }
        for tool_name, outcomes in self.by_tool.items():
            if not isinstance(tool_name, str):
                raise ValueError("by_tool keys must be strings")
            unknown = set(outcomes) - allowed
            if unknown:
                raise ValueError("by_tool contains an unknown outcome")
        return self


class TrajectoryTool(_StrictSummaryModel):
    action_id: str
    capture_id: str
    tool_name: str | None
    run_id: str | None
    has_start: bool
    has_result: bool
    late_result: bool
    status: str | None
    error_type: str | None
    outcome: Literal[
        "completed",
        "failed",
        "interrupted",
        "incomplete",
        "unmatched_result",
    ]
    record_complete: bool


class ReadCacheCounters(_StrictSummaryModel):
    hits: NonNegativeInt
    misses: NonNegativeInt
    invalidations: NonNegativeInt
    entries: NonNegativeInt
    capacity: NonNegativeInt
    repeat_read_actions: NonNegativeInt
    checkpoint_notices: NonNegativeInt


class ReadCacheCounterDeltas(_StrictSummaryModel):
    hits: NonNegativeInt
    misses: NonNegativeInt
    invalidations: NonNegativeInt
    repeat_read_actions: NonNegativeInt
    checkpoint_notices: NonNegativeInt


class ReadCacheAggregateValues(_StrictSummaryModel):
    hits: NonNegativeInt | None
    misses: NonNegativeInt | None
    invalidations: NonNegativeInt | None
    repeat_read_actions: NonNegativeInt | None
    checkpoint_notices: NonNegativeInt | None
    entries: NonNegativeInt | None
    capacity: NonNegativeInt | None


class ReadCacheMetricsAggregate(_StrictSummaryModel):
    availability: Literal["complete", "partial", "unavailable"]
    scope_count: NonNegativeInt
    values: ReadCacheAggregateValues
    hit_rate: CacheHitRate | None
    provenance: Literal["native_trajectory_observation"] | None
    interpretation: Literal[
        "per_action_counter_deltas_and_final_executor_gauges",
        "unavailable",
    ]

    @model_validator(mode="after")
    def validate_read_cache_metrics(self) -> ReadCacheMetricsAggregate:
        values = self.values.model_dump()
        if self.availability == "unavailable":
            if self.scope_count != 0 or any(
                value is not None for value in values.values()
            ):
                raise ValueError(
                    "unavailable read-cache metrics require null values and zero scopes"
                )
            if self.hit_rate is not None or self.provenance is not None:
                raise ValueError(
                    "unavailable read-cache metrics cannot have provenance or hit rate"
                )
            if self.interpretation != "unavailable":
                raise ValueError(
                    "unavailable read-cache metrics have invalid interpretation"
                )
        else:
            if self.scope_count == 0 or any(value is None for value in values.values()):
                raise ValueError(
                    "available read-cache metrics require scopes and numeric values"
                )
            if self.provenance != "native_trajectory_observation":
                raise ValueError(
                    "available read-cache metrics require native trajectory provenance"
                )
            if (
                self.interpretation
                != "per_action_counter_deltas_and_final_executor_gauges"
            ):
                raise ValueError(
                    "available read-cache metrics have invalid interpretation"
                )
            if self.values.entries > self.values.capacity:
                raise ValueError("read-cache entries cannot exceed capacity")
            operations = (self.values.hits or 0) + (self.values.misses or 0)
            if operations == 0 and self.hit_rate is not None:
                raise ValueError("read-cache hit rate must be null without lookups")
            if operations > 0 and self.hit_rate is None:
                raise ValueError("read-cache hit rate is required when lookups exist")
        return self


class ToolAggregateV3(ToolAggregate):
    read_cache_metrics: ReadCacheMetricsAggregate


class TrajectoryToolV3(TrajectoryTool):
    read_cache_scope_id: str | None = Field(default=None, max_length=128)
    read_cache_metrics: ReadCacheCounters | None = None
    read_cache_metric_deltas: ReadCacheCounterDeltas | None = None
    read_cache_snapshot_seq: NonNegativeInt | None = None


class TrajectoryRun(_StrictSummaryModel):
    capture_id: str
    run_id: str
    status: str
    started_at: Timestamp | None
    ended_at: Timestamp | None
    duration_seconds: NonNegativeNumber | None
    record_complete: bool
    attempt_ids: list[str]
    attempts: AttemptAggregate
    tokens: TokenAggregateMap
    cost: CostAggregate
    response_models: ResponseModelAggregate
    tools: ToolAggregate


class TrajectoryTotals(_StrictSummaryModel):
    attempts: AttemptAggregate
    tokens: TokenAggregateMap
    cost: CostAggregate
    response_models: ResponseModelAggregate
    tools: ToolAggregate


class TrajectoryRunV3(TrajectoryRun):
    tools: ToolAggregateV3


class TrajectoryTotalsV3(TrajectoryTotals):
    tools: ToolAggregateV3


class TrajectoryCompleteness(_StrictSummaryModel):
    capture_count: NonNegativeInt
    closed_capture_count: NonNegativeInt
    open_capture_ids: list[str]
    capture_gap_counts: dict[str, NonNegativeInt]
    incomplete_attempt_ids: list[str]
    incomplete_run_ids: list[str]
    incomplete_tool_action_ids: list[str]
    interrupted_tool_batches: NonNegativeInt
    late_tool_results: NonNegativeInt


def _check_cost_attempt_count(
    cost: CostAggregate, attempt_count: int, field_name: str
) -> None:
    if cost.observed_attempts + cost.missing_attempts != attempt_count:
        raise ValueError(
            f"{field_name} observed/missing attempts do not match model_attempts"
        )
    if cost.availability == "unavailable" and cost.missing_attempts != attempt_count:
        raise ValueError(f"{field_name} unavailable cost attempt count is inconsistent")


class TrajectorySummaryV2(_StrictSummaryModel):
    schema_version: Literal[2]
    conversation_id: str
    captures: list[TrajectoryCapture]
    attempts: list[TrajectoryAttempt]
    tools: list[TrajectoryTool]
    runs: list[TrajectoryRun]
    totals: TrajectoryTotals
    completeness: TrajectoryCompleteness

    @model_validator(mode="after")
    def validate_summary_consistency(self) -> TrajectorySummaryV2:
        if self.completeness.capture_count != len(self.captures):
            raise ValueError(
                "completeness.capture_count does not match summary captures"
            )
        if self.totals.attempts.model_attempts != len(self.attempts):
            raise ValueError(
                "totals.attempts.model_attempts does not match summary attempts"
            )
        actual_calls = sum(1 for tool in self.tools if tool.has_start)
        if self.totals.tools.calls != actual_calls:
            raise ValueError("totals.tools.calls does not match confirmed tool calls")
        _check_cost_attempt_count(
            self.totals.cost,
            self.totals.attempts.model_attempts,
            "totals.cost",
        )
        for index, run in enumerate(self.runs):
            _check_cost_attempt_count(
                run.cost,
                run.attempts.model_attempts,
                f"summary.runs[{index}].cost",
            )
        return self


class TrajectorySummaryV3(TrajectorySummaryV2):
    schema_version: Literal[3]
    tools: list[TrajectoryToolV3]
    runs: list[TrajectoryRunV3]
    totals: TrajectoryTotalsV3


def _format_validation_error(error: ValidationError) -> str:
    details = []
    for item in error.errors(
        include_url=False, include_context=False, include_input=False
    ):
        location = ".".join(str(part) for part in item.get("loc", ()))
        message = item.get("msg", "invalid value")
        details.append(f"{location}: {message}" if location else message)
    return "; ".join(details) or "summary failed schema validation"


class IngestTrajectoryCaptureRequest(BaseModel):
    """Privacy-safe summary plus source metadata for one capture."""

    model_config = ConfigDict(extra="forbid")

    summary: dict[str, Any]
    source_id: str = Field(min_length=1, max_length=255)
    source_digest: str = Field(pattern=SOURCE_DIGEST_PATTERN)
    source_row_count: int = Field(ge=0)
    collector_version: str = Field(min_length=1, max_length=128)

    @field_validator("summary")
    @classmethod
    def validate_schema_version(cls, value: dict[str, Any]) -> dict[str, Any]:
        version = value.get("schema_version")
        if type(version) is not int or version not in SUPPORTED_SCHEMA_VERSIONS:
            raise ValueError(
                "summary.schema_version must be one of "
                f"{sorted(SUPPORTED_SCHEMA_VERSIONS)}"
            )
        return value


class IngestTrajectoryCaptureResponse(BaseModel):
    """Result of an idempotent capture ingestion attempt."""

    status: Literal["created", "updated", "unchanged", "conflict"]
    conversation_id: uuid.UUID
    capture_id: str
    schema_version: int
    revision: int
    source_digest: str
    capture_closed: bool


class TrajectoryCaptureEvidenceRecord(BaseModel):
    """Persisted privacy-safe capture evidence needed by budget evaluation."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    conversation_id: uuid.UUID
    capture_id: str = Field(pattern=CAPTURE_ID_PATTERN)
    schema_version: NonNegativeInt
    revision: NonNegativeInt
    source_digest: str = Field(pattern=SOURCE_DIGEST_PATTERN)
    capture_closed: bool
    collected_at: datetime
    summary: TrajectorySummaryV2 | TrajectorySummaryV3

    @model_validator(mode="after")
    def validate_summary_version(self) -> TrajectoryCaptureEvidenceRecord:
        if self.schema_version != self.summary.schema_version:
            raise ValueError(
                "capture schema_version does not match summary schema_version"
            )
        return self


class TrajectoryCaptureEvidenceResponse(BaseModel):
    """Bounded batch of persisted capture evidence, scoped to the caller's org."""

    captures: list[TrajectoryCaptureEvidenceRecord]
    count: NonNegativeInt
    truncated: bool


@dataclass(frozen=True)
class TrajectoryCaptureProjection:
    """Validated capture metadata and projections derived from a summary."""

    schema_version: int
    sdk_version: str | None
    capture_closed: bool
    capture_started_at: datetime | None
    capture_ended_at: datetime | None
    source_row_count: int
    total_cost_value: float | None
    total_cost_availability: str
    total_cost_provenance: str | None
    prompt_tokens: int | None
    model_attempts: int
    confirmed_tool_calls: int
    capture_gaps: int
    incomplete_records: int


def parse_conversation_id(value: str) -> uuid.UUID:
    """Parse a canonical UUID or 32-character hex conversation ID."""
    if not isinstance(value, str) or not value:
        raise ValueError("conversation_id must be a UUID or 32-character hex")
    try:
        return uuid.UUID(value)
    except (ValueError, AttributeError) as error:
        raise ValueError(
            "conversation_id must be a UUID or 32-character hex"
        ) from error


def normalize_capture_id(value: str) -> str:
    """Validate and lowercase a 32-character hex capture ID."""
    if not isinstance(value, str) or not CAPTURE_ID_INPUT_PATTERN.fullmatch(value):
        raise ValueError("capture_id must be a 32-character hex string")
    return value.lower()


def validate_trajectory_summary(
    summary: Mapping[str, Any],
    *,
    expected_conversation_id: uuid.UUID,
    expected_capture_id: str,
) -> TrajectoryCaptureProjection:
    """Validate a supported capture summary and derive queryable projections."""
    version = summary.get("schema_version")
    model = {2: TrajectorySummaryV2, 3: TrajectorySummaryV3}.get(version)
    if model is None:
        raise ValueError("summary.schema_version is unsupported")
    try:
        parsed = model.model_validate(summary)
    except ValidationError as error:
        raise ValueError(_format_validation_error(error)) from None

    summary_conversation = parse_conversation_id(parsed.conversation_id)
    if summary_conversation != expected_conversation_id:
        raise ValueError("summary.conversation_id does not match path")

    if len(parsed.captures) != 1:
        raise ValueError("summary must contain exactly one capture")
    capture = parsed.captures[0]
    summary_capture_id = normalize_capture_id(capture.capture_id)
    if summary_capture_id != expected_capture_id:
        raise ValueError("summary capture_id does not match path")
    capture_conversation = parse_conversation_id(capture.conversation_id)
    if capture_conversation != expected_conversation_id:
        raise ValueError("capture.conversation_id does not match path")

    started_at = _parse_timestamp(capture.started_at, "capture.started_at")
    ended_at = _parse_timestamp(capture.ended_at, "capture.ended_at")
    totals = parsed.totals
    total_cost = totals.cost
    prompt_tokens = totals.tokens.prompt_tokens.value
    total_cost_value = None if total_cost.value is None else float(total_cost.value)

    return TrajectoryCaptureProjection(
        schema_version=parsed.schema_version,
        sdk_version=capture.sdk_version or None,
        capture_closed=capture.closed,
        capture_started_at=started_at,
        capture_ended_at=ended_at,
        source_row_count=capture.row_count,
        total_cost_value=total_cost_value,
        total_cost_availability=total_cost.availability,
        total_cost_provenance=total_cost.provenance or None,
        prompt_tokens=prompt_tokens,
        model_attempts=totals.attempts.model_attempts,
        confirmed_tool_calls=totals.tools.calls,
        capture_gaps=len(capture.capture_gaps),
        incomplete_records=(
            len(parsed.completeness.incomplete_attempt_ids)
            + len(parsed.completeness.incomplete_run_ids)
            + len(parsed.completeness.incomplete_tool_action_ids)
        ),
    )


def _parse_timestamp(value: str | None, field_name: str) -> datetime | None:
    if value is None:
        return None
    if not value:
        raise ValueError(f"{field_name} must be an RFC 3339 timestamp or null")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise ValueError(
            f"{field_name} must be an RFC 3339 timestamp or null"
        ) from error
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)
