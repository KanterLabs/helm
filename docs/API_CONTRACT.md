# Helm v1 API contract

The browser and external agents use the same JSON API under `/api/v1`.
Single-resource responses return the resource directly. Collection responses
are `{ "data": [...], "next_cursor": "..." }`. Every error uses the same
envelope:

```json
{"error":{"code":"machine_code","message":"Human-readable summary","details":{}}}
```

IDs are opaque strings and timestamps are UTC RFC 3339 values. Optional JSON
fields are omitted when they have no value unless a route explicitly documents
`null`.

## Discovery, headers, and security

- `GET /api/v1` is public discovery and returns `{ "name": "helm", "version": "v1" }`, plus `revision` when configured.
- `GET /openapi.json` returns the OpenAPI 3.1 contract and is served with
  `Cache-Control: no-store`, like the JSON API responses.
- `GET /metrics` returns bounded Prometheus text. Unauthenticated collection is
  allowed only from a loopback peer without forwarding or proxy identity
  headers; a loopback request carrying those headers is treated as proxied and
  requires a normal Helm session or scoped bearer token. The endpoint never
  includes task text, request bodies, credentials, or user-provided labels.
  Remote authenticated collection uses the normal auth path and may update
  the existing throttled session `last_seen_at` or token `last_used_at` fields.
- `GET /readyz` (and `/ready`) returns bounded machine-readable database,
  schema, migration, writable-capacity, and storage checks. It returns 200
  with `ready: true` when all checks pass and 503 with `ready: false` and
  `status: "degraded"` when a check fails. See
  [`docs/OBSERVABILITY.md`](OBSERVABILITY.md) for thresholds and operator
  responses. Unknown newer additive migrations are reported as a compatibility
  warning but remain ready for retained-binary rollback; pending embedded
  migrations and inspection errors are degraded.
- Every response includes `X-Request-ID`. Deployments with a release SHA also include `X-Roadmap-Revision`.
- API responses are `Cache-Control: no-store`. Clients may send `X-Request-ID` (up to 128 characters); otherwise the server generates one.
- Cookie-, Cloudflare-, and Tailnet-authenticated mutations require an `Origin` exactly equal to the configured public origin. Missing or different origins return `403` (`csrf_origin`). Bearer-token requests are exempt from this Origin check. `GET`, `HEAD`, and `OPTIONS` do not require Origin.
- Public mutation routes (`setup`, `login`, and `logout`) use the same exact-Origin rule and reject `Idempotency-Key` with `400` (`idempotency_not_supported`).
- Humans use the local session cookie, verified Cloudflare Access identity, or the private Tailnet edge identity. Agents use scoped `Authorization: Bearer` tokens. Missing credentials return `401`; valid credentials without the required permission or scope return `403`.

## Authentication

- `GET /api/v1/auth/status`
- `POST /api/v1/auth/setup`
- `POST /api/v1/auth/login`
- `POST /api/v1/auth/logout`
- `GET /api/v1/auth/me`

The server supports `local`, `cloudflare`, `tailnet`, and development-only
`disabled` authentication modes. Cloudflare identity comes from the protected
Tunnel `Cf-Access-Jwt-Assertion` header. The server verifies its RS256
signature, issuer, expiration, and configured UI/API application audience
before using the signed email claim; generic proxy identity headers are not
trusted.

Tailnet identity is established only by the private edge. The edge resolves
the real Tailnet peer through tailscaled, requires the configured untagged
owner, and forwards a short-lived HMAC assertion bound to the exact private
origin, method, and request URI. Helm accepts only that request-bound
assertion; raw Tailscale or proxy identity headers are not credentials. In
Tailnet mode, `setup_required` remains false because authentication is
deployment-owned; `configured` may remain false until the first verified owner
request creates or reconciles the configured human actor.

Setup accepts required `email` and `password`, with optional `name`, only in
`local` mode; when name is omitted it defaults to the email's local part.
Setup is single-use. Login accepts email and password only in `local` mode;
Cloudflare and Tailnet deployments do not use password login. Logout is safe to
call without an active session and does not turn Tailnet access into a password
login.
Missing, explicit-null, mistyped, malformed, or schema-invalid setup/login
fields are `400` (`invalid_request` or `invalid_json`). Only a syntactically
valid request whose credentials are not accepted is `401` (`invalid_credentials`);
CSRF-origin failures are `403`. Unknown JSON fields are rejected with `400`.

Actors always contain `id`, `kind`, `name`, `admin`, `created_at`, and
`updated_at`. Human actors may include `email`; agent email is unsupported.
Actors may include `description`, `project_ids`, and agent token metadata. Token
metadata never includes plaintext token values.

## Projects, columns, and labels

- `GET|POST /api/v1/projects`
- `GET|PATCH /api/v1/projects/{project}`
- `GET|POST /api/v1/projects/{project}/columns`
- `GET /api/v1/projects/{project}/timeline`
- `GET /api/v1/columns/{column}`
- `PATCH /api/v1/columns/{column}`
- `GET|POST /api/v1/projects/{project}/labels`
- `DELETE /api/v1/labels/{label}`

A project contains `id`, uppercase `key`, stable `slug`, `name`,
`description`, `color`, `favorite`, timestamps, an optimistic `version`, and
optional aggregate counts. Archive/restore changes `archived_at` while
preserving the key and slug unless those identifiers are explicitly edited.
A supplied slug is normalized to lowercase, must be URL-safe, and is limited to
64 characters; an omitted slug is generated. Project color defaults to `#64748b`.

Creating a project atomically creates ordered Backlog, Ready, In progress,
Blocked, and Done columns. A column contains `id`, `project_id`, `name`,
`semantic_state`, `position`, `ordering_version`, timestamps, an optimistic
`version`, and an optional `archived_at`. The `ordering_version` increments
whenever task ordering in that column changes. An empty object or a body with
no recognized field in a project or column PATCH returns `400`; null is not a
clear operation for their non-null fields. Explicit null, wrong types, empty
strings, invalid formats, and values outside declared min/max constraints are
rejected for non-nullable request properties; array items reject null,
wrong-type, empty, and duplicate values. A human administrator may explicitly
override an active task claim when changing a column's semantic state; bearer
tokens and ordinary human actors cannot.

Project and column mutation responses are scope-aware. Humans and bearer tokens
with `projects:read` receive the full object. A bearer token with
`projects:write` but without `projects:read` receives only `{ "id": "..." }`
for project mutations, or `{ "id": "...", "project_id": "..." }` for column
mutations. Idempotent retries replay that same reduced body; direct GET routes
still require the corresponding read scope. If a write-only bearer attempts a
semantic-state change blocked by an active task claim, the `409`
`task_already_claimed` response has an empty `details` object; human callers
and bearer tokens with `tasks:read` retain diagnostic claim details. Human
administrators may explicitly override this active-claim restriction, while
bearer tokens and ordinary human actors cannot.

Project and column PATCH requests may include `If-Match: "vN"`; stale guarded
edits return `409` without a partial write. The board-facing column collection
hides archived columns by default; `?archived=true` includes active columns
followed by archived columns for administration. Creating, renaming, and
reordering columns is transactional. Archiving a column moves its live tasks
to another active column with the same semantic state and is rejected if that
would remove the only active mapping for backlog, ready, active, blocked, or
completed. A restored column receives a fresh board position, and task column
IDs remain valid throughout the move.

Labels contain `id`, `project_id`, `name`, `color`, and timestamps. Label color
defaults to `#94a3b8` when omitted or null.

## Task and board operations

- [Portable archives, tasks, comments, claims and bugs](API_TASKS.md)
- [Releases, dependencies and checklists](API_TASK_PLANNING.md)
- [Board audits, live work, timeline and search](API_TASK_WORK.md)

## Pagination and filters

Collection routes default to 50 records and cap `limit` at 200. Non-positive,
malformed, or repeated `limit` values return `400`; values above 200 are capped.
The project task collection returns a versioned, opaque keyset `next_cursor`
scoped to its requested sort and direction; retained collection routes continue
to accept raw decimal or URL-safe base64 offset cursors. Task clients should
pass that task `next_cursor` unchanged on the next request. Malformed,
negative, empty, or repeated supplied cursor values return `400`. The terminal
value is the literal empty string, not JSON null. Boolean filters (`archived`,
`favorite`, `action_needed`, and agent `disabled`) reject empty, malformed, or
repeated values. Agents are listed as
`kind=agent` only and disabled agents are excluded by default; pass
`disabled=true` to include them.

Task listings support `state`, `column`, `kind`, `priority`, `severity`,
`label`, `assignee`, `reporter`, `resolution`, `dependency`, `q`,
`updated_after`, `sort`, `order`, `cursor`, `agent_state`, `action_needed`,
and `limit`. `sort` accepts `board`, `position`, `number`, `created_at`,
`updated_at`, `priority`, and `title`; `order` accepts `asc` or `desc` and
defaults to ascending. The default board ordering is column position, task
position, task number, and task ID. Keyset cursors are strict boundaries for
that ordering, and unchanged collections traverse without gaps or duplicates.
Each task cursor carries the project event revision, a fixed read timestamp,
and a task-collection revision. Any intervening task, board, enrichment, or
heartbeat mutation invalidates the cursor with HTTP 409 and error code
`task_collection_changed`; clients must discard it and restart from the first
page. The response details include `restart: true` and the observed
collection revisions. Continuations use the cursor's original read timestamp for
`agent_state=stale` and `action_needed` classification, so page traversal does
not drift as the wall clock advances.
`dependency=blocked` selects tasks with at least one unmet live,
same-project prerequisite. `dependency=ready` selects tasks with at least one
live prerequisite and none unmet; tasks with no prerequisites do not match.
`kind` filters `task` or `bug`;
`severity`, `reporter`, and `resolution` apply to bug details. `agent_state`
accepts the published states `working`, `waiting`, `verifying`, and `handoff`,
plus the read-time conditions `stale` and `missing`. `missing` selects tasks
without a snapshot; `stale` selects snapshots whose 15-minute liveness window
has elapsed. `action_needed`
is a boolean filter and `action_needed=true` matches a snapshot whose state is
`waiting`/`handoff` or whose 15-minute liveness window has elapsed. These
filters classify unfinished work only; completed tasks never match them even
though their last snapshot remains available on the Task response. Filters
on a first page use the server's current time; continuation pages reuse the
cursor's fixed read timestamp. Column names and
label names are matched case-insensitively. Enum values must use the
documented lowercase spelling; mixed-case values are rejected. Enum,
identifier, boolean, and timestamp filters reject empty, malformed, repeated,
or out-of-range values with `400`; search values are capped at 200 characters
and repeated values are rejected.

`GET /api/v1/my-work` defaults to the existing assigned-or-actively-claimed
view for the current actor. `view=live` instead lists tasks with published
agent-work snapshots, including work by other agents, and accepts the
`agent_state`, `action_needed`, `dependency`, `state`, `priority`, `label`, `q`,
`updated_after`, `cursor`, and `limit` filters. `dependency=blocked` selects
work with an unmet live prerequisite. `dependency=ready` requires at least one
live prerequisite and none unmet; tasks with no prerequisites do not match. For
an unscoped human identity,
`view=live` can aggregate across all visible projects. A project-scoped bearer
token must supply `project` and may select only one permitted project;
omitting it returns `403`, just as for the global roadmap route. The normal
task-read scope and collection pagination rules still apply. Events use a
separate monotonic integer `after` cursor: a supplied empty, negative,
non-integer, malformed, or repeated value returns `400`; event `next_cursor`
is the last event's decimal cursor or the empty string.

## Roadmap, events, and agent administration

- `GET /api/v1/roadmap`
- `GET /api/v1/projects/{project}/roadmap`
- `GET /api/v1/my-work`
- `GET /api/v1/sidebar-counts?view={live|assigned}`
- `GET /api/v1/issues/metrics?project={project}`
- `GET /api/v1/events?after={cursor}&project={project}`
- `GET|POST /api/v1/agents`
- `POST /api/v1/agents/{agent}/tokens`
- `DELETE /api/v1/tokens/{token}`

Roadmap summaries include `task_total`, `completed`, `completion_percent`,
top-level `state_counts` for backlog/ready/active/blocked/completed, `overdue`,
`due_soon`, `upcoming`, `upcoming_tasks`, and `recent_activity`. `due_soon` counts incomplete
tasks due from now through the next seven days. Global responses include
per-project totals in `projects`; those current project entries omit
`state_counts`. Project-scoped responses include `project` instead.

Bearer tokens accessing roadmap routes require `projects:read`. For bearer
tokens without `tasks:read`, both `upcoming` and `upcoming_tasks` are present as empty arrays; without
`events:read`, `recent_activity` is an empty array. A token receives only the
collections covered by its read scopes, while project totals and other project
aggregates remain available under `projects:read`. Humans and tokens with both
read scopes receive the full collections.

The global `/api/v1/roadmap` route aggregates all projects for an unscoped
identity. A project-scoped bearer token must supply a `project` query or use
`/api/v1/projects/{project}/roadmap`; omitting it returns `403`. The same
project query requirement applies to `/api/v1/my-work` for project-scoped
tokens.

`GET /api/v1/projects`, `GET /api/v1/projects/{project}/columns`,
`GET /api/v1/tasks/{task}/comments`, `GET /api/v1/projects/{project}/labels`,
and `GET /api/v1/roadmap` return `400` for invalid pagination or query values.
`POST /api/v1/auth/logout` returns `400` when an `Idempotency-Key` is supplied;
authentication routes do not cache idempotent responses.

Agent administration is human-admin-only (`403` for other actors): this applies
to listing/creating agents, issuing tokens, and revoking tokens. Bearer agent
tokens are not an alternative security scheme for these operations. Agent
records support descriptions and a project access ceiling. Token plaintext is
returned only once when a token is created; tokens are hashed at rest and may
be limited to project IDs. Token issuance deliberately rejects Idempotency-Key
with `400` because replay caching a secret is unsafe.

## Idempotency, limits, and errors

Create, update, delete, and task-action mutations that expose
`Idempotency-Key` replay the original response for the same authenticated
principal, key, method, path, and payload. Authentication, required scope, and
administrator checks happen before replay; mutable target lookup and ordinary
body validation happen only after a cache miss. Thus valid retries preserve
their original response even after a target is deleted or its state/version
changes. Successful replays preserve the original `Location` (and `ETag`)
headers. Bearer-token idempotency namespaces are isolated by immutable token
credential, so two tokens owned by one actor cannot replay each other's key.
For the same authenticated principal and key, a different method, path, or
payload returns `409`; different principals (and bearer credentials) may reuse
the visible key independently.

A keyed write commits its response and related database effects together.
Keep the original key, exact body, query options and preconditions through
an uncertain result. A changed effective authority can also invalidate replay.
See the [mutation inventory and recovery guide](WRITE_RECOVERY.md) for bulk
results, file staging, secret-issuing exclusions and dedicated protocols.

SQLite writer contention returns 503 `storage_busy` with `Retry-After: 1`.
Storage exhaustion returns 507 `storage_full`. Persistent storage access
errors return 500 `storage_unavailable`. Stop automatic attempts for either
persistent failure and preserve the draft until the operator restores service.

Validation, malformed request, and unknown JSON field errors are `400` (the
runtime does not use `422`). Common statuses are `401` authentication required, `403` forbidden
or CSRF/scope failure, `404` missing resource, `409` conflict/stale state,
`413` request body too large, `429` agent rate limited, `500` internal
error, `503` temporary authentication/body admission saturation with
`Retry-After: 1`.

The request body limit is 2 MiB. Agent bearer traffic is limited per actor to
20 requests/second with burst 40; mutations have a separate 1 request/second
bucket with burst 10. There is no lifetime mutation allowance. Body-buffer saturation may return `503` with
`Retry-After`.

All accepted mutations record their actor and append an event in the same
database transaction. Bug lifecycle actions append `bug.triaged`,
`bug.resolved` (or `bug.duplicated` for duplicate resolution), and
`bug.reopened` events with lifecycle/version metadata; resolution events carry
the selected resolution, while a reopen reason is retained in the atomic
`comment.created` event and task comment. They are available through the same
`/api/v1/events` cursor and require `events:read` for bearer tokens.

Dependency mutations append `task.dependency_added` or
`task.dependency_removed` in the same transaction. The enclosing event's
`task_id` is the dependent task, and the payload shape is:

```json
{
  "dependent_id": "task_42",
  "dependent_key": "OPS-42",
  "prerequisite_id": "task_41",
  "prerequisite_key": "OPS-41",
  "version": 8
}
```

The `version` is the resulting dependent-task version. Whenever a
prerequisite's satisfied state changes, the server emits one
`task.dependency_state_changed` event for each direct live dependent. The
enclosing event's `task_id` is the dependent task. Its payload is:

```json
{
  "dependent_id": "task_43",
  "dependent_key": "OPS-43",
  "prerequisite_id": "task_41",
  "prerequisite_key": "OPS-41",
  "satisfied": true
}
```

This is a derived-readiness invalidation only: it does not increment the
dependent's editable task version. Polling clients should refetch each
affected task or its dependency graph, then recompute `dependency=blocked|ready`
views as needed. The notification is bounded to the 200 direct-dependent
limit and applies only to live, same-project relations.
