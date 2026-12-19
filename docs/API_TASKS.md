# Portable archives, tasks, comments and claims

Part of the [Helm v1 API contract](API_CONTRACT.md).

## Portable archives and board navigation

- `GET /api/v1/export?project={project}` or `GET /api/v1/projects/{project}/export`
- `POST /api/v1/import`
- `POST /api/v1/projects/{project}/import`
- `POST /api/v1/import/trello`
- `GET /api/v1/projects/{project}/boards`

Portable archives use the versioned `helm.portable` format (`version: 2`) and
include projects, columns, tasks/bug details, labels, comments, agent notes,
task-label/dependency/link relationships, actor display references,
project-scoped activity, releases, and each task's explicit nullable
`release_id`. Export requires `projects:read`, `tasks:read`, and `events:read`;
import requires `projects:write` and `tasks:write`. Authentication material is
never exported. The global and Trello import routes accept an existing
`target_project` ID/key/slug when a destination should be selected.

Version 1 archives remain import-compatible. Since v1 has no release model,
v1 imports create no release records and force every imported task to
`release_id = null`; unknown archive versions are rejected. Release IDs and
task references are validated and remapped transactionally alongside the other
stable IDs.

Import validates the entire archive before mutation. `dry_run=true` returns a
report without writing; `conflict=remap` (the default) keeps stable IDs where
possible and reports every generated ID/key/slug/position/number remap;
`conflict=fail` aborts on incompatible stable-ID conflicts. Actual imports are
one additive transaction and never replace, delete, or restore destination
rows. Repeating an archive skips equal stable records. Event cursors are
instance-local and are assigned by the destination SQLite sequence; activity
IDs remain stable. A project-scoped bearer must provide an existing allowed
`target_project` (or use the project import route). A project-scoped Trello
import must select an existing allowed target; a global import without a
target is rejected for project-scoped bearers because it may create a project
outside the allow-list.

The Trello route is an isolated adapter for lists, cards, labels, due dates,
and comment actions. Unsupported Trello members, memberships, checklists,
attachments, custom fields, Power-Ups/plugins, non-comment actions, and card
assignees are explicit warnings in the conversion/import report.

Helm v1 exposes one permission-filtered virtual board descriptor per project.
Multiple boards remain a deferred, explicit additive migration decision, so
existing `/p/{project-slug}` URLs and project-level permissions remain
unchanged. Portable import/export is not disaster-recovery backup/restore;
use the separate documented SQLite workflow for exact database recovery.

## Tasks, comments, and claims

- `GET|POST /api/v1/projects/{project}/tasks`
- `POST /api/v1/projects/{project}/tasks/bulk`
- `GET /api/v1/issues`
- `GET|PATCH|DELETE /api/v1/tasks/{task}`
- `GET|POST /api/v1/tasks/{task}/comments`
- `GET|PATCH|DELETE /api/v1/tasks/{task}/comments/{comment}`
- `GET|POST /api/v1/tasks/{task}/agent-notes`
- `GET|PATCH|DELETE /api/v1/tasks/{task}/agent-notes/{note}`
- `GET /api/v1/tasks/{task}/timeline`
- `POST /api/v1/tasks/{task}/claim`
- `POST /api/v1/tasks/{task}/progress`
- `POST /api/v1/tasks/{task}/renew`
- `POST /api/v1/tasks/{task}/release` (release the task claim; not a product release)
- `POST /api/v1/tasks/{task}/complete`
- `POST /api/v1/tasks/{task}/block`
- `POST /api/v1/tasks/{task}/triage`
- `POST /api/v1/tasks/{task}/resolve`
- `POST /api/v1/tasks/{task}/reopen`

Task references accept an opaque task ID or a project-local key such as
`OPS-42`; key matching is case-insensitive. A task contains `id`, `number`,
`key`, `project_id`, `kind`, non-null `column_id`, `title`, Markdown
`description`, `priority`, `position`, `version`, timestamps, `labels`, and
`comment_count`. It may also contain the latest agent progress snapshot in
`agent_work`; this field is omitted until an agent publishes progress. `kind`
is `task` or `bug`; bug tasks also contain the optional nested `bug` details
described below. The assignee, current claimant, claim expiry, due date, and
completion timestamp are omitted when unset. Task responses may also include a
bounded `dependency_summary` with `prerequisite_count`,
`unmet_prerequisite_count`, `dependent_count`, and `blocked`; the counts cover
only live, same-project direct relations and each count is capped at 200. A
task may additionally contain `release_id` and a compact `release` reference
(`id`, `name`, `status`, and optional `target_date`). These are explicit
project-local planning fields; a null/omitted release means `No release` and
is never inferred from a bug's `affected_version`, labels, dates, hierarchy,
or dependencies.

Task PATCH requires at least one recognized field. `{}` and unknown-only bodies
return `400`. `column_id`/`column`, `position`, and other non-null fields
reject JSON null. `description`, `assignee`/`assignee_id`, `due_at`, `release_id`, and
`labels`/`label_ids` accept null to clear their value. The `column` names are
aliases for `column_id`; `labels` and `label_ids` are aliases. Task responses
include a strong `ETag` in the exact form `"vN"`. Position is non-negative and
is limited to `1e12`.

Successful task mutations return the full Task for humans and bearer tokens
with `tasks:read`. Bearer tokens without `tasks:read` receive exactly
`{ "id": "...", "version": N }`, with the strong ETag still set to `"vN"`.
This reduced form applies to task creation, PATCH, claim, renew, release,
complete, block, progress, triage, resolve, and reopen, and idempotent retries
replay the already-reduced body.
Direct task GET and task collections still require `tasks:read`.

Task creation and PATCH accept a nullable `release_id` for explicit release
assignment. Creation may leave it omitted or null. On PATCH, omission preserves
the current membership and explicit null clears it. The target release must be
live, planned, and in the same project; assigning a released release or a
cross-project release returns a stable `release_frozen` or
`release_cross_project` conflict. Assignment changes advance the task version,
participate in the project task-collection revision, and an existing task's
assignment update emits one `task.release_changed` event. Initial membership
is included on the `task.created` or `bug.created` event. A task can belong to
at most one release.

`POST /api/v1/projects/{project}/tasks/bulk` applies a bounded set of guarded
task mutations. The request must contain 1–100 items, each with a `task`
reference, positive `version`, and one operation: `move`, `assign`, `priority`,
`labels`, `due_at`, `complete`, or `block`. Move items include destination and
expected source column IDs plus non-empty provenance. Assignee, labels, and due
date values may be JSON `null` to clear them. A typical request is:

```json
{
  "mode": "partial",
  "mutations": [
    {"task": "OPS-41", "version": 7, "operation": "priority", "priority": "urgent"},
    {"task": "OPS-42", "version": 3, "operation": "move", "destination_column_id": "col_ready", "expected_source_column_id": "col_backlog", "source": "bulk_triage"}
  ]
}
```

`partial` mode (the default) commits each item in its own transaction and
returns a `200` response with `status: "partial"`. Every result contains the
original `reference` and `status`: `"applied"`, `"skipped"`, or `"conflict"`;
applied results include the resulting `version` and task response, while
conflicts include a least-privilege error envelope. `atomic` mode evaluates
all items in one transaction and rolls back every change if any item fails;
rolled-back items are reported as `skipped` with an `atomic_rollback` error.
Malformed envelopes, empty batches, and batches with more than 100 items are
rejected as a normal top-level `400` error.

Each item repeats the corresponding single-task version, claim, dependency,
project, and lifecycle guards inside its write transaction. A batch never
turns into an unguarded loop: active claims, unmet prerequisites, stale
versions, invalid destinations, and cross-project references remain per-item
outcomes in partial mode. Every committed item emits its normal task activity
event (and an optional completion/block note emits its comment activity) with
bulk provenance. The request uses the normal mutation rate limiter and agent
resource budget once for the bounded body; an `Idempotency-Key` caches the
complete response so replay cannot apply an item twice. Human lifecycle
behavior matches the single-task routes; bearer lifecycle items require the
`tasks:claim` scope and an active claim owned by that actor. All items must
belong to the path project, and a project-scoped bearer token must include that
project in its access ceiling.

Comments contain `id`, `task_id`, `actor_id`, Markdown `body`, timestamps, and
an optimistic-concurrency `version`. The API returns the Markdown source as
plain JSON text; the web UI escapes HTML before rendering its small Markdown
subset. Comment PATCH and DELETE require the comment's `If-Match: "vN"` and an
idempotency key is recommended for retries. Authors and human administrators
may edit or tombstone comments. Tombstones retain the body for retention and
are omitted from active comment reads; immutable `comment.updated` and
`comment.deleted` events remain in the task timeline. Stale versions return
`409` without changing the comment.

Agent notes are a separate, deliberately bounded surface for verified reusable
task knowledge: known issues, rejected approaches, constraints, and
workarounds. A task may have at most six active notes. Bodies are 1–500
characters and each note may carry up to six short evidence references. Notes
are not progress logs or scratchpads. Active reads are capped at six; adding a
seventh returns `409`. `include_resolved=true` exposes at most 200 retained
records for review. Authors and human administrators may update or resolve an
active note with its exact `If-Match: "vN"`; resolution is a retained soft
delete and resolved notes are immutable. Claim and resume clients return the
fresh active set, and the lifecycle hook re-reads it on every `SessionStart`,
including compaction recovery, without persisting note bodies locally.

`GET /api/v1/projects/{project}/timeline` returns the same typed, newest-first
timeline items as the task route, merged across every non-deleted task in the
selected project. It requires `tasks:read` and honors project-scoped bearer
tokens. Use the opaque `next_cursor` as `before` for stable keyset pagination;
`kind` optionally restricts results to `agent_progress`, `comment`, or
`task_change`. Generated progress comments and their `comment.created` and
`task.progressed` events are represented once by the corresponding structured
progress item. Legacy comments and events remain visible with their original
typed payloads, and actor enrichment includes only actor ID, kind, and name.
Actor names are resolved at read time, so disabled actors remain attributable
without stale event copies; events whose actor was deleted remain readable with
the actor field omitted.

PATCH, DELETE, and task action requests require an exact quoted `If-Match: "vN"`
value. Missing If-Match returns `428`; an unquoted, weak, malformed, or
non-positive value returns `400`; a stale version returns `409` (`stale_task`)
with the current task in `error.details.current`. PATCH and DELETE also return
`409` (`task_already_claimed`) when another actor holds an active claim; humans
and tokens with `tasks:read` may receive `claimed_by` and `claim_expires_at`.
Human administrators may explicitly override an active claim for PATCH, DELETE,
complete, and block; bearer tokens and ordinary human actors cannot. For tokens
without `tasks:read`, stale or claim conflict details never include the task
title, description, or other read-protected fields: `details.current` is
reduced to the task `id` and `version` needed for retry. Humans and tokens with
`tasks:read` retain the full current task. The runtime does not use `412` for
this contract.

Claims default to a 1,800-second lease. Explicit `lease_seconds` (or the
compatibility alias `duration_seconds`) must be an integer from 30 through
604,800 seconds, inclusive. Unclaimed or expired tasks may be claimed; only
the current owner may renew or release an active lease. A non-owner cannot
complete or block a task with an active claim (`403`), except for a human
administrator explicitly overriding that claim.

## Built-in bug tracker (internal MVP)

Bug tracking uses the existing task resource. Create a bug by sending
`kind: "bug"` and a nested `bug` object; `bug.actual_behavior` is required on
creation. A normal task may send `kind: "task"` and omit `bug`; omitting kind
preserves the legacy default of `task`. The nested bug
details may contain `reporter_id`, nullable `severity` (`s1` through `s4`),
`actual_behavior`, `expected_behavior`, `reproduction_steps`, `environment`,
`affected_version`, and lifecycle fields `resolution`, `resolved_by`,
`resolved_at`, and `duplicate_of`. Unset optional fields are omitted. PATCH
merges the supplied nested bug fields, so omitted fields are unchanged.
`reporter_id` is populated from the authenticated creator; resolution fields
are controlled by the lifecycle actions rather than arbitrary client input.

The bug lifecycle is intentionally small:

- A newly-created bug is open and may be untriaged. `POST .../triage` requires
  `severity` and may also change `priority`, `assignee`/`assignee_id`, or
  `column`/`column_id`.
- `POST .../resolve` requires `resolution`. The allowed values are `fixed`,
  `duplicate`, `not_planned`, `cannot_reproduce`, and `works_as_designed`.
  `duplicate_of` is required only for `duplicate` resolutions. Resolution
  records the actor and timestamp in `resolved_by` and `resolved_at`.
- `POST .../reopen` requires a non-empty `reason` and clears the resolution,
  resolved actor/timestamp, and duplicate reference. The reason is retained
  as a task comment and in the associated event history.

Severity describes the impact of a defect (`s1` is highest impact and `s4` is
lowest). Priority remains the scheduling signal for all work items. They are
independent: triage never changes priority unless the request supplies one,
and a high-priority task can still have a low-severity bug.

All three bug actions require the exact quoted `If-Match` task ETag and accept
`Idempotency-Key`. They return the same full-or-reduced task mutation response
as other task mutations and obey the `tasks:write` scope, task-read response
rules, claim checks, stale-version `409`, and idempotent replay rules. Every
accepted action records
the actor and appends its bug lifecycle event atomically with the task update;
clients can poll those events through `/api/v1/events?after=...`.

This is an internal-only MVP. It does not provide public issue intake, external
issue-tracker synchronization, provider-specific email/Slack integrations,
attachments, service-level agreements, or a separate bug-permission model.
The one external intake is the operator-configured Coolify webhook
(`POST /api/v1/intake/coolify/{secret}`, see
[`docs/COOLIFY_EMAIL_INTAKE_PLAN.md`](COOLIFY_EMAIL_INTAKE_PLAN.md)); it creates
ordinary assigned Backlog tasks with read-only `alert_source` evidence, not bugs.
Those tasks, and tasks created with `POST /api/v1/projects/{project}/tickets`,
carry `ticket` membership and are listed by `GET /api/v1/tickets`. That
endpoint returns queue pages with server counts, and queue status derives
from the column semantic state.
Outside apps open tickets through admin-managed ticket webhooks
(`POST /api/v1/hooks/tickets/{secret}`); see
[`docs/TICKET_WEBHOOKS.md`](TICKET_WEBHOOKS.md) for the readable setup guide,
JSON fields, responses and repeat handling.
Core in-app notifications and watches are documented in
[`docs/NOTIFICATIONS.md`](NOTIFICATIONS.md). Safe event-driven automations and
external delivery are tracked separately as TC-165 and TC-166. Bugs remain
project tasks and use the existing board columns, claims, labels, comments,
scopes, and audit/event feed.

`GET /api/v1/issues` is the agent-friendly global bug listing. It requires
`tasks:read`, returns only `kind: "bug"` tasks, and respects the caller's
project ceiling. Unscoped identities may omit `project` to search all visible
projects; project-scoped bearer tokens may also omit `project` to search the
union of their permitted projects. An optional `project` ID, key, or slug
narrows the result to one permitted project. Optional filters are `project`,
`state`, `column`, `priority`, `severity`, `label`, `assignee`, `reporter`,
`resolution`, `agent_state`, `action_needed`, `q`,
`updated_after`, `cursor`, and `limit`. Use `severity=untriaged` and
`resolution=unresolved` to find bugs whose corresponding lifecycle field is
unset. Pagination and validation follow the existing collection contract.

`GET /api/v1/issues/metrics` returns aggregate issue health without task rows.
Its `reopened` value is the number of distinct live bug task IDs with at least
one `bug.reopened` event during the inclusive trailing seven-day UTC interval
reported by `since` and `as_of`. The server evaluates this bounded query
directly, so the value does not depend on the browser's event-poll buffer. An
optional `project` narrows the result to one permitted project; when omitted,
project-scoped bearer tokens are limited to the union of their permitted
projects. The route requires `tasks:read`.

`GET /api/v1/sidebar-counts` returns only scalar primary-navigation counts and
never task rows. `issues` counts live bug tasks. `my_work` follows `view=live`
(the default) or `view=assigned`: live counts unfinished tasks with an
agent-work snapshot in active projects, while assigned counts tasks assigned
to or actively claimed by the authenticated actor. An optional `project`
narrows both counts; omitted project-scoped bearer requests aggregate only
their permitted project ceiling. The route requires `tasks:read`.
