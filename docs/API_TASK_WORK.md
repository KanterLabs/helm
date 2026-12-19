# Board audits, live work, timeline and search

Part of the [Helm v1 API contract](API_CONTRACT.md).

## Board audits and guarded moves

Board audits are durable, read-first snapshots. The routes are:

- `GET|POST /api/v1/projects/{project}/audits`
- `GET /api/v1/audits/{audit}`
- `GET|POST /api/v1/audits/{audit}/findings`
- `POST /api/v1/audits/{audit}/finalize`
- `PATCH /api/v1/audit-findings/{finding}`
- `POST /api/v1/tasks/{task}/move`
- `POST /api/v1/tasks/{task}/reorder`

Audit reads (`GET` on the project run collection, run summary, or findings)
require `tasks:read`. Audit writes (creating a run, appending a finding,
finalizing a run, or reviewing a finding) require `tasks:write`. These are the
existing task scopes; audits do not introduce a separate permission scope.
Project-scoped bearer tokens may access only runs in their permitted project.
Collections use the normal cursor pagination (`limit` defaults to 50 and is
capped at 200).

Creating a run requires `scope` and accepts optional `status` (`queued` or
`running`, default `running`). A run uses exactly these lifecycle states:
`queued`, `running`, `complete`, `partial`, and `failed`. Finalization requires
one terminal `status`: `complete`, `partial`, or `failed`; timestamps and all
lifecycle transitions are server-owned. A run response contains
`id`, `project_id`, `actor_id`, `scope`, `status`, `started_at`, optional
`finalized_at`, `created_at`, `updated_at`, `finding_count`, and `findings`.
The run detail endpoint is intentionally a summary: `findings` is always an
empty array there. Fetch findings through the paginated findings endpoint.
Each project retains at most 1,000 audit runs and each run at most 10,000
findings. Reaching a ceiling rejects new data; the server never silently
deletes older audits.

Appending a finding requires the following JSON fields:

```json
{
  "task_id": "task_42",
  "captured_version": 7,
  "source_column": "col_backlog",
  "verdict": "move_proposed",
  "proposed_semantic_destination": "ready",
  "confidence": 0.9,
  "reason": "Move to Ready after triage.",
  "evidence_refs": ["/api/v1/tasks/task_42"]
}
```

`source_column_id` is accepted as an alias for `source_column`; if both are
sent they must match. `verdict` is `correct`, `needs_attention`, or
`move_proposed`. A `move_proposed` finding requires
`proposed_semantic_destination`; other verdicts must omit it. The destination
is one of the five semantic states (`backlog`, `ready`, `active`, `blocked`,
or `completed`). `confidence` is from 0 through 1, `reason` is 1–2,000
characters, and `evidence_refs` contains at most 100 unique safe identifiers
(each at most 512 characters; query strings, fragments, executable URLs, and
data URLs are rejected). New findings always begin with `review_state` set to
`pending`; approval or dismissal is accepted only through the versioned review
endpoint. A returned finding contains its immutable snapshot fields plus
`version` (starting at 1), timestamps, and the read-time boolean
`changed_since_audit`, which is true when the task version or source column no
longer matches the captured snapshot. Repeating the same finding for the same
task is safe; changing its snapshot returns `409`.

`PATCH /api/v1/audit-findings/{finding}` requires the finding's strong quoted
`If-Match: "vN"` and a body containing `review_state`. It may also contain
`proposed_semantic_destination`; omission preserves the existing value and
explicit `null` clears it. Only review metadata changes. The response carries
the incremented finding `ETag`; stale versions return `409` with the normal
conflict envelope. `Idempotency-Key` is supported on all audit writes and
should be sent for retries.
Approval is accepted only after the agent finalizes the run as `complete` or
`partial`. Approving a queued/running/failed run, or a finding whose task
version or source column has already changed, returns `409`; the finding
remains pending.

Audit reads, finding appends, finalization, and finding review never move or
otherwise mutate a task. A client should show the captured source,
destination, evidence, confidence, and current drift state in a read-only
preview, then require an explicit confirmation before calling the separate
task-move endpoint. Approving a finding is not an apply operation.

`POST /api/v1/tasks/{task}/move` is the only audit reconciliation apply step.
It requires `tasks:write`, `If-Match` for the current task version, and a
non-empty `Idempotency-Key`. Its canonical request shape is:

```json
{
  "destination_column_id": "col_ready",
  "expected_source_column_id": "col_backlog",
  "source": "board_audit",
  "reason": "Approved board-audit recommendation."
}
```

The destination and expected-source fields also accept the compatibility
aliases `destination_column`, `to_column_id`, `to_column`, `column_id`,
`column`, and `source_column_id`, `from_column_id`, `expected_column_id`,
`source_column`, `from_column`, respectively; multiple aliases must agree.
`source` is required and capped at 200 characters; `reason` is optional and
capped at 10,000 characters. `position` is not accepted: the server computes
the destination position atomically. Only columns with semantic state
`backlog` or `ready` are valid destinations. The expected source column,
current task version, unfinished state, and claim state are guarded in the
same transaction. Any live claim—including the caller's own—returns `409`
`task_already_claimed`; stale version or source returns `409` (`stale_task` or
`conflict`) and does not move the task. A successful move increments the task
version, returns the normal full Task or `{ "id": "...", "version": N }`
write-only response, sets the strong task `ETag`, and emits a `task.moved`
event containing the from/to columns, old/new position, resulting version,
actor, source, and reason. An idempotent retry replays the original response.

`POST /api/v1/tasks/{task}/reorder` provides precise placement for board drag
and keyboard controls. It uses the same guarded ETag/idempotency contract and
requires `destination_column_id`, `expected_source_column_id`, and `source`.
Use `placement: first` or `last`, or supply `before_task_id` and/or
`after_task_id`; both anchors place the task between those cards. Compatibility
aliases (`before_task`, `before`, `after_task`, and `after`) are accepted.
Anchors are resolved against all cards in the destination column, so a hidden
card between visible anchors remains in place. Optional source and destination
ordering revisions (`expected_source_ordering_version` and
`expected_destination_ordering_version`, or the shared
`expected_ordering_version`) reject stale snapshots with `409` rather than
silently losing another reorder. Positions use deterministic midpoint keys and
are transactionally rebalanced when no representable gap remains. The event
includes placement, anchors, resulting ordering revisions, and whether a
rebalance occurred.

## Live agent work

`POST /api/v1/tasks/{task}/progress` publishes the current live-work snapshot
for a task. The caller must be the actor that owns an unexpired active claim;
bearer tokens also require the `tasks:claim` scope and must remain inside their
project ceiling. The task must not already be complete. The request requires
the exact quoted current task ETag in `If-Match: "vN"`; missing or malformed
preconditions use the normal `428` or `400` responses, and a stale ETag returns
`409` with the current task. Clients should also send an `Idempotency-Key` for
safe retries. A successful publish advances the task version and returns the
normal full-or-reduced Task mutation response with its new strong ETag. Retries
with the same key replay the original response.

The JSON body is a complete replacement snapshot. Required, non-null fields
are `operation_id`, `state`, and `summary`:

```json
{
  "operation_id": "deploy-42",
  "state": "working",
  "summary": "Validated the migration against the copied database.",
  "phase": "Preflight",
  "next_action": "Run the release smoke test",
  "checkpoint_refs": ["backup", "preflight", "smoke"],
  "checkpoint_completed": 2,
  "checkpoint_total": 3
}
```

`state` is one of `working`, `waiting`, `verifying`, or `handoff`; it describes
agent coordination and is independent of the task's board-column state.
`phase` and `next_action` are optional strings. `checkpoint_refs` is an
optional list of unique reference strings. `checkpoint_completed` and
`checkpoint_total` are optional but must be supplied together; counts satisfy
`0 <= checkpoint_completed <= checkpoint_total <= 100`, and a non-empty refs
list must contain exactly `checkpoint_total` entries. Omitting optional fields
clears their prior snapshot values; explicit JSON `null` is not accepted.
`operation_id` is a stable safe identifier for the current operation. Reusing
it preserves `started_at`; changing it starts a new operation. The server
sets `actor_id` and the `started_at`/`updated_at` timestamps; the timestamps
are UTC RFC 3339 values and are never accepted from the client.

Every Task response that includes a snapshot embeds `agent_work` with
`operation_id`, `actor_id`, `state`, `phase`, `summary`, `next_action`,
`checkpoint_refs`, optional paired checkpoint counts, `started_at`,
`updated_at`, `stale`, and `action_needed`. `stale` is computed at read time
when `updated_at` is at least 15 minutes old, using the server clock and an
inclusive boundary. It is deterministic and is not a task failure: the server
does not mark the task failed or release its claim merely because a pulse is
stale. `action_needed` is true when the state is `waiting` or `handoff`, or
when the pulse is stale. These are response/filter signals, not additional
writeable states. Completion preserves the latest snapshot as historical
context while forcing both liveness flags to false. Completed tasks are
excluded from every `agent_state` and `action_needed=true` result; reopening a
task restores ordinary read-time classification of the retained snapshot.

Publishing is atomic. Alongside the snapshot, the server appends a
`task.progressed` event whose payload is bounded safe metadata (`version`,
`state`, `completed`, and `total`), and a `comment.created` event for the
generated narrative comment. The comment body contains the required summary
and, when supplied, `Next: {next_action}`; free-form narrative is therefore
kept out of the structured event payload. Ordinary comments remain compatible:
`POST /api/v1/tasks/{task}/comments` still creates an independent comment and
does not require an agent claim, progress fields, or the progress endpoint.

Comments return `id`, `task_id`, `actor_id`, `body`, `created_at`, and
`updated_at`. On create, `body` and compatibility field `text` are accepted;
when both are non-empty, `body` wins, otherwise a non-empty `text` is used.
Both empty returns `400`.

## Durable task activity timeline

`GET /api/v1/tasks/{task}/timeline` requires `tasks:read` and returns the
task's durable activity as `{ "data": [...], "next_cursor": "" }`. The page
is newest-first and accepts `limit` (default 50, capped at 200), an optional
`kind` filter (`agent_progress`, `comment`, or `task_change`), and an opaque
`before` cursor from a prior item or `next_cursor`. Cursors are keyset
boundaries rather than offsets, so newer writes do not shift an older page;
malformed, empty, repeated, or overlong `before` values return `400`.

Each item has `id`, its stable opaque `cursor`, `kind`, `task_id`, an enriched
`actor` (`id`, `kind`, and `name`, or `null` when the actor no longer exists),
`created_at`, and exactly one typed payload. `agent_progress` uses `progress`
with the persisted operation, state, phase, summary, next action, checkpoint
references/counts, and start time. `comment` carries the canonical Comment
object. `task_change` carries the original event ID/type/payload. The other
two payload fields are JSON `null`.

Progress publication appends one immutable structured history row while
retaining `task_agent_work` as the latest snapshot. Its generated narrative
comment and `comment.created` event are de-duplicated from the timeline and
represented by one `agent_progress` item. Ordinary comments are represented
once by their `comment` item; their `comment.created` event is not emitted as
a second change. Events and comments written before the history migration
remain readable, with legacy progress events represented as generic
`task_change` items rather than inferred rich progress records.

## Global task search and saved views

`GET /api/v1/search` requires `tasks:read` and searches live tasks across the
caller-visible projects. A project-scoped bearer token may omit `project` to
search the union of its permitted projects; every project ceiling is applied
in SQL before pagination. Archived projects and deleted tasks are excluded.
The free-text `q` filter matches task keys, titles, descriptions, project
names/keys, labels, board state, priority, assignee and claim-owner names,
and bug detail text. Field filters are `key`, `title`, `description`, `label`,
`state`, `priority`, `assignee`, `claim_owner`, `project`, `due_from`, and
`due_to`. `project` accepts an ID, key, or slug; due filters are RFC3339
timestamps. `sort` accepts up to eight comma-separated `field:direction`
terms (`updated_at`, `created_at`, `due_at`, `title`, `key`, `priority`,
`state`, or `position`, with `asc` or `desc`). `view` applies a saved view
before URL filters override matching fields. The optional `clear` parameter
accepts a comma-separated list of `q`, `priority`, `state`, and `release_id`;
these criteria are cleared before explicit overrides, without mutating the
saved view or removing its project scope and other filters. Unsupported or
empty criterion names return `400`. `next_cursor` is the same opaque
offset cursor used by other collections and never counts inaccessible rows.
When `q` is supplied, the response can also include matching visible `projects`
and `views` for command-palette navigation.

Saved views use the following lifecycle:

- `GET /api/v1/views` lists the actor's owned views and shared views visible to
  the caller; `POST /api/v1/views` creates one and requires `tasks:write`.
- `GET /api/v1/views/{view}/search` executes a view; the equivalent
  `GET /api/v1/search?view={view}` form is also supported.
- `GET /api/v1/views/{view}` reads a visible view. `PATCH` and `DELETE` are
  owner-only and require `tasks:write`; all mutations accept
  `Idempotency-Key`.

Create requests require a non-empty `name` (maximum 200 characters) and a
JSON-object `filters`; optional `description` is capped at 2,000 characters,
`sort` has at most eight terms, and `shared` controls visibility to other
actors. Supported saved filter keys are the search fields above plus
`query`/`claimed_by` and `project_id`/`project_ids` aliases. Scoped bearer
tokens cannot create or update a view that names a project outside their
allow-list. A shared view never widens the task project ceiling of the actor
executing it, and a view naming inaccessible projects is omitted from a
scoped actor's shared-view results.
