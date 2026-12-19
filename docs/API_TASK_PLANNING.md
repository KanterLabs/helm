# Releases, dependencies and checklists

Part of the [Helm v1 API contract](API_CONTRACT.md).

## Releases and release-bound work

A release is a project-local product-planning boundary. It is separate from
the deployed `X-Roadmap-Revision`, from the task claim action
`POST /api/v1/tasks/{task}/release` (which releases an agent lease), and from a
bug's `affected_version`. A live task or bug belongs to zero or one release;
existing tasks remain unassigned unless explicitly changed.

The release routes are:

- `GET|POST /api/v1/projects/{project}/releases`
- `GET|PATCH|DELETE /api/v1/releases/{release}`
- `POST /api/v1/releases/{release}/complete`
- `POST /api/v1/releases/{release}/reopen`
- `GET /api/v1/releases/{release}/work-queue`

Release reads and the read-only work queue require `tasks:read`; creation,
PATCH, DELETE, complete, and reopen require `tasks:write`. Existing project
ceilings apply before a release or any release-bound task is returned. No new
token scope is introduced. Release names are unique case-insensitively within
their project, while the opaque release ID is the stable cross-request filter
value.

A release has `id`, `project_id`, `name`, `description`, optional ISO
`target_date` (`YYYY-MM-DD`), `status` (`planned` or `released`), optional
`released_at`/`released_by`, `version`, timestamps, and a `summary`:

```json
{
  "id": "release_14",
  "project_id": "proj_ops",
  "name": "1.4",
  "description": "Search and release planning.",
  "target_date": "2026-11-15",
  "status": "planned",
  "version": 3,
  "summary": {
    "task_count": 12,
    "completed_count": 7,
    "blocked_count": 2,
    "claimed_count": 1,
    "checklist_warning_count": 0,
    "required_task_count": 15,
    "required_completed_count": 9,
    "cross_release_conflict_count": 1,
    "ready_to_release": false
  }
}
```

`GET /api/v1/projects/{project}/releases` is cursor-paginated and accepts
`status=planned|released`, inclusive `target_from`/`target_to` date filters,
`cursor`, and `limit`. `POST` requires `name`; `description` is capped at
10,000 characters. `PATCH` accepts partial `name`, `description`, and
`target_date`; omission preserves each field and explicit null clears
description or target date. PATCH, DELETE, complete, and reopen require the
exact release ETag in `If-Match: "vN"`; all release mutations accept an
`Idempotency-Key`, return the resulting release ETag where a release remains,
and replay the original scope-aware body. DELETE is allowed only for an empty,
planned release and returns 204. A released release and its membership are
frozen until reopened.

Complete is explicit and transactional. It succeeds only when the release has
at least one direct member, every required task in the transitive prerequisite
closure is complete in its completed semantic column, and no incomplete
prerequisite belongs to another planned release. Completing the last task only
makes the release `ready_to_release`; it never completes the release
automatically. Reopen requires a non-empty `reason`, increments the release
version, records `release.reopened`, and makes metadata/membership/task
lifecycle writable again.

Release mutation responses follow the existing redaction boundary: humans and
bearer tokens with `tasks:read` receive the full Release; a bearer with
`tasks:write` but without `tasks:read` receives only `{ "id": "...", "version":
N }` and the strong ETag. Direct release reads and release collections always
require `tasks:read`. Missing `If-Match` is 428; malformed is 400; stale is a
409 release conflict. A missing release returns 404 `release_not_found`;
stable release conflict codes are
`release_name_exists`, `release_cross_project`, `release_already_completed`,
`release_not_completed`, `release_has_tasks`, `release_incomplete`,
`release_dependency_conflict`, `release_frozen`, and `release_queue_changed`
(plus the existing `conflict`, `stale_task`, and `idempotency_key_reused`
envelopes where applicable). A caller without access to the release's project
receives the existing redacted 403 boundary and never learns cross-project
release details.

### Release work queue

`GET /api/v1/releases/{release}/work-queue` is read-only and returns a bounded,
cursor-paginated snapshot:

```json
{
  "release": {"id": "release_14", "name": "1.4", "version": 3},
  "snapshot": {"project_revision": 812, "read_at": "2026-08-27T10:00:00Z"},
  "summary": {
    "direct": 12, "required": 15, "completed": 9, "claimable": 1,
    "owned": 1, "dependency_blocked": 2, "manually_blocked": 1,
    "claimed_elsewhere": 1, "cross_release_conflicts": 1
  },
  "data": [{
    "task": {"id": "task_42", "key": "OPS-42", "version": 8},
    "relationship": "direct",
    "disposition": "claimable",
    "blocked_by": []
  }],
  "next_cursor": ""
}
```

The scope starts with live direct release members and walks existing
dependency edges toward same-project prerequisites. It does not add hierarchy
children unless they are direct release members or dependency prerequisites.
Each item is classified at one read timestamp as `completed`, `owned`,
`claimable`, `dependency_blocked`, `manually_blocked`, `claimed_elsewhere`, or
`cross_release_conflict`. Tasks without dependencies are claimable when
unfinished, not manually blocked, and free of a foreign active claim. Owned
items sort first; claimable items then follow topological prerequisite order,
with priority, board position, task number, and task ID tie-breakers. The queue
never claims, reassigns, completes, or otherwise mutates a task.

The cursor captures release version, project/task-collection revision, page
offset, and read timestamp. A task, dependency, claim, or release change
invalidates a continuation with HTTP 409, `error.code: release_queue_changed`, and
`error.details.restart: true`; clients discard the cursor and restart from the
first page. Agents continue to use individual versioned claim, progress,
complete, block, and release-claim actions. There is no bulk-claim endpoint.

### Release filters and events

The project task collection accepts `release={id|name|unassigned}`. Names are
resolved case-insensitively only within the selected project; `unassigned`
selects a NULL release assignment (`none` remains a compatibility alias). The
global `/api/v1/issues`, `/api/v1/my-work`, and `/api/v1/search` collections use
`release_id={opaque-id|unassigned}` because a bare release name can repeat in
different projects. The same `release_id` field is supported in saved-view
filters and in `/api/v1/views/{view}/search`. Every release filter is applied
before pagination; assignment changes invalidate an in-flight project task
cursor with the existing `task_collection_changed` contract.

Helm emits bounded, project-scoped `release.created`, `release.updated`,
`release.completed`, `release.reopened`, and `release.deleted` events containing
safe release IDs, names, target dates, statuses, and (where a live release
version exists) versions. Task assignment or clearing emits
`task.release_changed` with nullable old/new release IDs and names. Bearer
event reads retain the existing `events:read` scope and redaction rules;
payloads never include task descriptions, credentials, or claim secrets.

Portable archives use `helm.portable` **v2** and include a `releases` array
plus each task's nullable `release_id`. Import validates release/project/task
references and remaps release IDs transactionally alongside other stable IDs.
New binaries continue accepting **v1** archives; because v1 has no release
model, v1 imports omit release records and force every imported task to
`release_id = null`. Unknown archive versions are rejected. Release data is
never inferred from labels, dates, titles, Git revisions, or bug
`affected_version`.

## Task dependencies

The dependency graph is a direct-edge graph scoped to one live project. The
routes are:

- `GET /api/v1/tasks/{task}/dependencies`
- `POST /api/v1/tasks/{task}/dependencies`
- `DELETE /api/v1/tasks/{task}/dependencies/{prerequisite}`

`{task}` and `{prerequisite}` accept an opaque task ID or a case-insensitive
project-local key such as `OPS-42`. Reads require `tasks:read`; bearer tokens
may only read tasks in their project access ceiling. The GET response is:

```json
{
  "prerequisites": [
    {
      "id": "task_41",
      "key": "OPS-41",
      "title": "Define event cursor contract",
      "completed_at": "2026-08-27T10:15:00Z",
      "satisfied": true
    }
  ],
  "dependents": []
}
```

Both arrays contain direct, live, same-project relations only and are capped
at 200 entries. Deleted tasks and dangling historical edges are omitted. Each
relation has `id`, `key`, `title`, `completed_at` (or JSON `null`), and
`satisfied`; a relation is satisfied only when its task is complete in the
completed semantic column. The GET response includes the referenced task's
strong `ETag: "vN"`.

Adding and removing an edge require `tasks:write`, the exact current dependent
task ETag in `If-Match: "vN"`, and an explicitly non-empty,
non-whitespace `Idempotency-Key`. The POST body is exactly:

```json
{"prerequisite":"OPS-41"}
```

The DELETE path identifies the prerequisite. Both mutations enforce the
caller's project access ceiling, the same-project rule, 200 direct
prerequisite and 200 direct dependent limits, and cycle prevention. A task
with a live claim may be changed only by its claim owner; a human administrator
may explicitly override another actor's claim. A successful mutation advances
only the dependent task version, returns the updated Task and its new strong
ETag (or `{ "id": "...", "version": N }` for a write-only bearer without
`tasks:read`), and emits the corresponding dependency event. Idempotent
retries replay the original body and ETag before mutable task lookup.

Lifecycle ordering is enforced inside the store transaction for every entry
point: claim, generic task PATCH or move into `active`/`completed`, complete,
ordinary task reopen or `completed`-to-`blocked` transition, bug triage,
resolve, or reopen, semantic column changes (including bulk column updates),
and dependency insertion into already active, completed, or actively claimed
work.
Every direct prerequisite must be live and satisfied before a task crosses a
start/finish boundary. Reopening a completed prerequisite is rejected while
an unfinished dependent is active or actively claimed, and deleting a
prerequisite is rejected while it has a live dependent. Deleting a dependent
cleans up its own graph edges atomically. Rejected lifecycle requests do not
change the task, claim, graph, comments, or events.

The stable dependency error codes are:

- `dependency_self_reference`: the task was supplied as its own prerequisite.
- `dependency_cross_project`: the two visible tasks are not in the same
  project. References outside a bearer token's project ceiling are masked as
  `not_found` (or `forbidden` for a directly requested task) rather than
  disclosing another project.
- `dependency_already_exists`: the requested direct edge already exists.
- `dependency_limit_exceeded`: a 200 direct-prerequisite or direct-dependent
  limit would be exceeded.
- `dependency_cycle`: the edge would create a direct or transitive cycle.
- `dependency_not_found`: the referenced task or edge does not exist as a live
  relation.
- `unmet_dependencies`: a lifecycle transition attempted to activate or
  complete a task while a prerequisite remained unsatisfied.
- `dependency_in_use`: deleting a prerequisite task would leave a live
  dependent edge; remove the edge first.

These codes appear in the normal error envelope. Validation-style dependency
errors use `400`; graph, stale-task, active-claim, and idempotency conflicts
use `409`; missing `If-Match` uses `428` with `if_match_required`; malformed
preconditions use `400`. Reusing a key under the same authenticated principal
for another method, path, or payload returns `409` with
`idempotency_key_reused`; different principals (and bearer credentials) have
isolated key namespaces. A missing or blank required key returns `400` with
`idempotency_required`. Error details
are scope-aware: callers without `tasks:read` never receive task titles,
descriptions, or other read-protected fields. Conflict details are reduced to
bounded safe metadata. Write-only dependency callers receive no relation IDs,
keys, titles, completion timestamps, satisfaction flags, or cycle paths; only
non-sensitive fields such as direction, count, or limit may remain. Callers
with `tasks:read` may receive bounded IDs/keys and cycle paths, but never more
than the 200-edge graph limits. Stale task conflicts retain only the dependent
task `id` and `version` for write-only retry callers.

## Task checklists

Task acceptance criteria are represented by the checklist endpoints documented
in [TASK_CHECKLISTS.md](TASK_CHECKLISTS.md):

- `GET|POST|PATCH /api/v1/tasks/{task}/checklist`
- `PATCH|DELETE /api/v1/tasks/{task}/checklist/{item}`

Checklist reads require `tasks:read`; writes require `tasks:write`, the exact
owning-task `If-Match: "vN"`, and may include an `Idempotency-Key`. Every
mutation advances the task version and records the actor, timestamp, and
change event. A task has at most 100 items, each item is capped at 1,000
Unicode characters, and aggregate checklist text is capped at 100,000 bytes.
The project `checklist_completion_policy` is `warn` by default or `require`;
the latter rejects any completion path—including explicit completion, a direct
move into a completed-semantic column, bug resolution, or a completed-column
transition—with `409 checklist_incomplete` while open items remain. Board cards
expose checklist progress and task details provide keyboard-operable editing,
checking, ordering, and removal controls.
