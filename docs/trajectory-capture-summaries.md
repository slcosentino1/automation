# Native trajectory capture summaries

For investigating or exporting what happened during an execution (including
correlating persisted Automation DB usage/cost, optional Automation KV
`planning-state-*`/`work-breakdown-*` snapshots, Agent Server conversation
histories, and GitHub Reviewer markers), use the canonical
[execution audit contract](https://github.com/slcosentino1/openhands-engineering-platform/blob/main/docs/evaluation/execution-audit-contract.md)
and
[`execution-audit` skill](https://github.com/slcosentino1/openhands-engineering-platform/blob/main/.agents/skills/execution-audit/SKILL.md)
with `export-workflow-visualizer` or `export-live-workflow-visualizer`.
Automation persists the privacy-safe summaries and exposes the read API; it
does not own a second reporting/collector path. Preserve provenance and
missing/unavailable states, and never infer missing trajectory steps,
relationships, timestamps, usage, or costs from persisted run status.

Phase 1 persistence for privacy-safe native OpenHands trajectory summaries. The
collector lives in the platform repository; this document covers Automation
storage, ingestion semantics and the API contract.

## Storage schema and identity

Table `trajectory_capture_summaries` (migration `044_add_trajectory_capture_summaries.py`):

| Column | Type | Notes |
| --- | --- | --- |
| `id` | UUID | Primary key |
| `org_id` | UUID | Organization that ingested the summary; read isolation boundary |
| `conversation_id` | UUID | Canonical conversation UUID |
| `capture_id` | String(32) | 32-character lowercase hex capture ID |
| `schema_version` | Integer | Summary contract version (`2` or `3`) |
| `sdk_version` | String(64), nullable | SDK version reported in `capture_start` |
| `summary` | JSON | Full privacy-safe summary, unchanged as submitted |
| `source_id` | String(255) | Agent Server / host identifier |
| `source_digest` | String(64) | SHA-256 hex digest of native source rows |
| `source_row_count` | Integer | Number of native rows read |
| `capture_closed` | Boolean | True when `capture_end` was present |
| `capture_started_at` / `capture_ended_at` | DateTime(timezone=True), nullable | RFC 3339 timestamps normalized to UTC |
| `revision` | Integer | Starts at `1`; increments only on open-capture updates |
| `collected_at` | DateTime(timezone=True) | Server-assigned ingestion time |
| `collector_version` | String(128) | Collector version that produced the request |
| `total_cost_value` | Float, nullable | Projection of `totals.cost.value` |
| `total_cost_availability` | String(16) | Projection of `totals.cost.availability` |
| `total_cost_provenance` | String(128), nullable | Projection of `totals.cost.provenance` |
| `prompt_tokens` | BigInteger, nullable | Projection of `totals.tokens.prompt_tokens.value` |
| `model_attempts` | Integer | Projection of `totals.attempts.model_attempts` |
| `confirmed_tool_calls` | Integer | Projection of `totals.tools.calls` |
| `capture_gaps` | Integer | Number of gap rows in the capture |
| `incomplete_records` | Integer | Sum of incomplete attempt, run and tool IDs |

Identity is `(conversation_id, capture_id, schema_version)`, enforced by the
unique constraint `uq_trajectory_capture_summaries_identity`. The table also
indexes `(conversation_id, collected_at)`, `(org_id, conversation_id)` and
`capture_closed`.

All projections are derived from `summary` by
`trajectory_schemas.validate_trajectory_summary()` and written together with
the summary in the same transaction. No column stores prompts, responses, tool
arguments, tool outputs or raw journal rows.

## Source digest contract

The digest is over the native source rows, never over the generated summary.
For one journal:

1. Every row must be an object with a unique integer `seq`.
2. Rows are sorted by `seq` ascending.
3. Each row is serialized as canonical JSON: sorted keys, compact separators
   (`,` and `:`), UTF-8, `ensure_ascii=false`, `allow_nan=false`, lone
   surrogates escaped as `\uXXXX`.
4. SHA-256 is computed over the UTF-8 bytes of the ASCII domain prefix
   `openhands-native-trajectory-source-v1\n`, followed by each canonical row
   and a single `\n`.
5. `source_digest` is the lowercase 64-character hex digest and
   `source_row_count` is the number of rows included.

The platform implementation is `task_assessment.trajectory_summary.source_digest`
and `summarize_native_journal_with_source`. The digest is a hash only; raw
source rows stay on the Agent Server host.

## Idempotency and immutability

Requests are serialized per identity inside the request transaction

- No existing row: insert with `revision = 1` → `201 created`.
- Existing row with the same `source_digest`: no-op → `200 unchanged`.
- Existing open row (`capture_closed = false`) with a different digest: replace
  summary, metadata and all projections together, increment `revision` and
  refresh `collected_at` → `200 updated`.
- Existing closed row (`capture_closed = true`) with a different digest: reject
  without modifying the row → `409 conflict`. A closed capture is immutable.
- Concurrent requests are made safe by the unique identity constraint,
  `ON CONFLICT DO NOTHING` insert, a row lock on the subsequent select
  (PostgreSQL) and a single database transaction.

Conflicts and validation failures are logged with identifiers and reasons only;
raw journal content is never logged.

## Ingestion API

`PUT /api/automation/v1/trajectory/captures/{conversation_id}/{capture_id}`

Authentication reuses the existing Automation mechanisms (`Authorization:
Bearer <api-key>`, `X-Session-API-Key`, session cookies, or the local-mode
`AUTOMATION_LOCAL_API_KEY`) and requires the `manage_automations` permission.
There is no unauthenticated or public ingestion path.

Request body (`IngestTrajectoryCaptureRequest`, extra fields forbidden):

```json
{
  "summary": { "schema_version": 3, "...": "privacy-safe summary" },
  "source_id": "agent-host-1",
  "source_digest": "<64 lowercase hex>",
  "source_row_count": 28,
  "collector_version": "1.0.0"
}
```

Validation rejects (`422`) unsupported schema versions, mismatched path and
summary conversation/capture IDs, invalid capture IDs, missing contract
sections and fields, unknown fields at every nested object level, invalid
nested value types/enums, inconsistent closed/timestamp fields, invalid
cost/token projections, and a `source_row_count` that differs from
`capture.row_count`. Schema-v2 and schema-v3 summaries are validated against
separate strict models before persistence; unknown fields are rejected rather
than stripped, so raw prompts,
responses, tool arguments and tool outputs cannot be persisted inside the
summary.

Internal consistency is also checked before deriving projections: summary
attempt count must match `totals.attempts.model_attempts`, confirmed tool calls
must match `totals.tools.calls`, `completeness.capture_count` must match the
captures list, and cost availability/value/attempt-count fields must follow the
contract (`unavailable` has a null value and no observed attempts, `complete`
has a numeric value and no missing attempts, `partial` has a numeric
lower-bound value with observed and missing attempts matching the attempt
count). Phase 1 accepts single-capture summaries produced from one journal.

Response body (`IngestTrajectoryCaptureResponse`):

```json
{
  "status": "created | updated | unchanged | conflict",
  "conversation_id": "<uuid>",
  "capture_id": "<32-hex>",
  "schema_version": 3,
  "revision": 1,
  "source_digest": "<stored digest>",
  "capture_closed": true
}
```

Status codes: `201` created, `200` updated/unchanged, `409` conflict, `422`
validation error, `401`/`403` authentication/authorization failure.

## Read API

`GET /api/automation/v1/trajectory/captures?conversation_id=<uuid>`

- Authentication reuses the existing Automation mechanisms and requires the
  `view_automations` permission. Rows are filtered by the authenticated user's
  `org_id`; another organization receives an empty batch rather than another
  tenant's evidence.
- `conversation_id` is required and may be repeated up to 100 times. The
  response is ordered deterministically and bounded by `limit` (default 200,
  maximum 500). `truncated=true` means more rows matched than were returned;
  callers must not evaluate a truncated batch as complete evidence.
- Each `captures` item contains only `conversation_id`, `capture_id`,
  `schema_version`, `revision`, `source_digest`, `capture_closed`,
  `collected_at`, and the validated privacy-safe `summary`. No raw trajectory
  content is exposed. Missing evidence is `{"captures": [], "count": 0,
  "truncated": false}`.
- Multiple captures and resumed captures are separate rows; repeated ingestion
  of the same closed identity is a no-op and an open capture update increments
  `revision` in place. The read is side-effect free and idempotent.
- Example response:
  `{"captures":[{"conversation_id":"...","capture_id":"...","schema_version":3,"revision":1,"source_digest":"...","capture_closed":true,"collected_at":"...","summary":{...}}],"count":1,"truncated":false}`

Schema v3 adds an allowlisted read-cache telemetry contract. Tool observations may
carry an opaque executor scope ID, cumulative counters, per-action counter
deltas and a native journal sequence. The tool aggregate carries availability,
scope count, counters, hit rate, provenance and interpretation. The API validates
all counters as non-negative integers, rejects unknown nested fields, and
preserves `unavailable` as null values rather than converting missing telemetry
to zero. These fields contain no file paths, file contents, prompts or raw tool
payloads. Schema v2 remains accepted and readable unchanged.

The Flow Reconciler uses this endpoint through the platform
`TrajectoryEvidenceClient` with the existing `AUTOMATION_API_URL` and
child/local Automation credential. No additional endpoint, table or secret is
required. Unavailable, unauthorized, invalid or truncated responses fail
closed to the reconciler's conservative `UNKNOWN` budget decision.

## Authorization and tenant isolation

- Ingestion requires `manage_automations`; the row records the caller's
  `org_id`. A conflicting identity owned by another organization is rejected
  with `409` and is never modified or disclosed.
- Reads require `view_automations` and filter by the caller's `org_id`. The
  API never returns `org_id`, collector internals or raw source rows.
- Repository/task correlation is performed by the caller from its own
  authorized execution records; the read API does not infer repository
  ownership from summary text.

## Retention and deployment

- Summaries remain in `trajectory_capture_summaries` until the Automation
  database's normal backup/retention policy removes them. No pruning job or
  shorter retention is introduced by this change.
- Raw journals remain on the Agent Server host under its existing spool
  retention; the service stores only the validated privacy-safe summaries.
- Deploy migration `044` before enabling consumers of the read API. The
  migration creates the table with `org_id`, the unique identity constraint
  and all indexes; downgrade drops the trajectory table.

## Known limitations

- Phase 1 stores one capture summary per row and does not implement aggregate
  tables or dashboards; aggregation and budget evaluation remain in the
  platform consumer.
- No cleanup or retention automation is included.
- The service stores summaries only; raw journals remain local to the Agent
  Server host.


## Run projection and platform outcomes

Persisted capture ingestion also projects the privacy-safe summary onto the
existing `automation_runs` record whose `conversation_id` matches the capture's
conversation. The projection is idempotent and deduplicates repeated capture
schema versions/revisions and attempt/action IDs across resumed captures.

- `automation_runs.cost` is set to the measured complete native cost when all
  captured attempts provide a complete native cost. If cost is unavailable or
  partial, `cost` remains `NULL` (never a synthetic zero); availability and the
  measured lower bound, when any, stay in `run_metadata.trajectory.cost`.
- `run_metadata.trajectory` carries normalized token dimensions with separate
  `prompt_tokens`, `completion_tokens`, `reasoning_tokens`,
  `cache_read_tokens`, `cache_write_tokens` values, availability, provenance,
  model attempts, tool calls, capture count, schema versions, elapsed seconds
  and privacy flags. Cache read/write remain separate breakdown dimensions and
  are not added again to prompt tokens.
- Existing `automation_outcome_values` rows with source `platform` and keys
  `platform.trajectory.*` are replaced atomically for the run: measured cost,
  token dimensions, model attempts, tool calls, capture count, duration,
  availability and completion flag. Unavailable values are omitted rather than
  stored as zero. Migration `046` makes `factory_id` nullable so these
  platform-owned facts also work for automations without an optional factory.

## Run lifecycle separation and reconciliation

`automation_runs.status` records the worker/command dispatch outcome. A worker
that starts an asynchronous conversation may legitimately finish `COMPLETED`
while the conversation is still running. Completion callbacks now initialize
explicit `execution_state`/`conversation_status` columns and structured
`run_metadata.execution`:

- `COMPLETED` with a conversation ID: `execution_state=dispatched`,
  `conversation_status=unknown`, `terminal_verified=false`.
- `COMPLETED` without a conversation ID: `execution_state=no_conversation`.
- `FAILED`: `execution_state=failed`, `conversation_status=missing` when no
  conversation exists.

`POST /api/automation/v1/runs/{run_id}/reconcile` lets the existing Flow
Reconciler report observed Agent Server conversation status. It preserves the
worker dispatch `status` while updating `execution_state`,
`conversation_status` and `run_metadata.execution`/`reconciliation` with the
terminal observation (`completed`/`failed`/`unverified`), timestamp and bounded
safe error summary. Ownership and conversation identity are enforced, and a
mismatched conversation returns `409`. Terminal reconciliation suppresses the
repeated-write marker only when the same state/status was already reconciled.

Deploy migration `046` before enabling either the new lifecycle fields or
platform outcome facts. Downgrade deletes factoryless platform outcome rows
and restores the previous non-null factory constraint.
