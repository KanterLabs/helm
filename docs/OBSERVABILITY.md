# Helm observability and operator response

Helm exposes bounded, privacy-safe diagnostics for the production operator.
The application does not send prompts, task descriptions, credentials, email
addresses, actor names, project keys, or opaque IDs to a metrics backend.

## Endpoints

`GET /healthz` is a public liveness probe. It only confirms that the HTTP
process is serving and returns `{"status":"ok","service":"helm"}`.

`GET /readyz` (and the `/ready` compatibility alias) is a public,
machine-readable readiness probe. A ready response is HTTP 200 with
`status: "ok"` and `ready: true`; a failed check is HTTP 503 with
`status: "degraded"` and `ready: false`. The response contains only bounded
check names, statuses, safe fixed messages, timings, schema version numbers,
page counts, WAL size, and filesystem capacity. It never includes the
configured filesystem path or a database error string.

Unknown migration versions are reported as a bounded compatibility warning
(`migration_state: "unknown"`) and do not by themselves fail readiness: the
database migration contract allows a retained binary to serve a database
upgraded by a newer additive release. Embedded migrations that are pending,
or schema inspection errors, still fail readiness.

The readiness checks are:

- `database`: ping latency and a short `BEGIN IMMEDIATE` writer-lock probe;
- `schema` and `schema_compatibility`: the embedded schema version, pending
  migrations, and unknown newer migrations;
- `migration`: whether the embedded migration set is current;
- `writable_capacity`: a read-only preflight of directory mode bits, mount
  state, filesystem availability, and the free-space reserve for the database
  directory; and
- `storage`: SQLite page usage, database bytes, and WAL bytes.

The writable flag checks directory mode bits and the filesystem read-only
mount flag; it cannot prove effective write access through ACLs, id-mapped
mounts, service privileges, or a later filesystem state change. The database
open/write path remains authoritative.

`GET /metrics` returns Prometheus text format. Unauthenticated collection is
allowed only when the TCP peer is loopback (`127.0.0.0/8` or `::1`) and the
request has no forwarding or proxy identity headers. A non-loopback scrape,
including a loopback request forwarded by a proxy, must use the normal Helm
session or a scoped bearer token. The endpoint never trusts
`X-Forwarded-For` or other proxy headers for identity; keep it behind the
existing loopback service boundary or an authenticated private monitoring
path.

Remote authenticated scrapes use the normal Helm authentication path. As with
other authenticated requests, an eligible session or bearer token may update
the existing throttled `last_seen_at` or `last_used_at` bookkeeping. A
direct loopback scrape without proxy headers avoids that authentication
bookkeeping.

The primary metric families are:

| Metric | Meaning |
| --- | --- |
| `helm_http_requests_total` | Request count by method, bounded route template, and status. |
| `helm_http_errors_total` | Requests returning 4xx or 5xx. |
| `helm_http_request_duration_seconds` | Request latency histogram, sum, and count. |
| `helm_auth_failures_total` | Authentication failures by a fixed reason class. |
| `helm_rate_limit_failures_total` | Credential, request, mutation, or auth-slot rejections. |
| `helm_database_lock_latency_seconds` | SQLite writer-lock acquisition latency and failures. |
| `helm_database_size_bytes`, `helm_database_wal_bytes` | Logical database and WAL sidecar size. |
| `helm_database_page_usage_ratio` | SQLite pages used divided by the configured page ceiling. |
| `helm_agent_mutations_total` | Agent mutation attempts, successes, failures, and limit rejections. |
| `helm_agent_mutation_pressure_ratio` | Limit rejections divided by observed agent mutation attempts. |
| `helm_idempotency_total` | Shared keyed write outcomes, grouped as committed, replayed, mismatch, failed or receipt_failed. |
| `helm_storage_failures_total` | Busy, full and unavailable storage responses. |
| `helm_database_capacity_known` | Require a value of 1 before interpreting page and WAL measurements. |
| `helm_database_reusable_pages`, `helm_database_available_pages` | Free pages inside the allocated file and total write headroom including those pages. |
| `helm_database_disk_available_bytes` | Free bytes on the database filesystem when measurable. |
| `helm_database_table_bytes`, `helm_database_table_sample_timestamp_seconds` | Table allocation excluding secondary indexes, sampled on private scrapes at most once per five minutes. |
| `helm_claim_renewals_total`, `helm_claim_losses_total` | HTTP renewal outcomes including replays and writes refused for a lost claim or superseded session. |
| `helm_work_requests_open` | Pending review, waiting and continuation requests. |
| `helm_work_claim_deadlines_reminded`, `helm_work_claim_deadlines_overdue`, `helm_work_claim_reminder_lag_seconds` | Current reminders sent or outstanding and age of the oldest due reminder. |
| `helm_external_alert_deliveries`, `helm_external_alert_oldest_waiting_seconds` | Delivery records by outcome and age of the oldest pending or in-flight delivery. Present when the operator enables the channel and sampling succeeds. Missing samples are unknown. |

All labels are bounded enums or finite route templates. Task and project
references are replaced with `:task` and `:project`; unknown API paths collapse
to `/api/v1/other`, and non-standard HTTP methods collapse to `OTHER`. Query
strings and request bodies are never labels.

## Alert thresholds and response

These are starting thresholds for a single production instance. Tune them to
the scrape interval and workload after collecting a week of normal traffic.

| Signal | Starting alert | Operator response |
| --- | --- | --- |
| HTTP 5xx | `sum(rate(helm_http_errors_total{status=~"5.."}[5m])) / sum(rate(helm_http_requests_total[5m])) > 0.05` for 10m | Check the bounded request error rate, readiness output, and the service log by `request_id`; retain the current release and roll back only after confirming a release regression. |
| HTTP latency | p95 from `helm_http_request_duration_seconds` > 1s for 10m | Check database lock latency and pool waits, then reduce polling or move heavy agent work; do not increase SQLite writer concurrency blindly. |
| Authentication/rate limits | Any sustained increase for 10m, or `helm_rate_limit_failures_total{scope="mutation"}` > 0 | Confirm the caller and token scope, apply client backoff, and rotate/revoke only the affected credential. Never put a token in a log query. |
| Database contention | `rate(helm_database_lock_latency_seconds_sum[5m]) / rate(helm_database_lock_latency_seconds_count[5m]) > 0.25` or any lock errors | Inspect the writer workload and free capacity. Allow blocked writes to drain, verify WAL growth, and use the backup/runbook before any repair. |
| Capacity | `helm_database_page_usage_ratio > 0.8`, WAL > 48 MiB, or free bytes < 64 MiB | Stop bulk/agent mutations, take a verified backup, compact or expand the explicitly configured data volume, then re-check `/readyz`. The readiness gate uses SQLite's live page ceiling and journal-size limit; it does not impose a second arbitrary database-byte cutoff. Never delete the database as a first response. |
| Readiness | `/readyz` is 503 for 2 consecutive scrapes | Read each failed check. For schema/migration, deploy the matching binary through the migration preflight path; for storage, repair capacity/permissions; for lock failures, drain the writer and preserve the database. |

## Storage growth

Helm applies a 512 MiB page budget on every SQLite connection using the file's actual page size. A larger retained file remains readable and SQLite reports its effective limit. Additional filesystem space alone cannot raise the page ceiling. Readiness distinguishes an allocated page from one available for reuse. It warns at 80% page allocation or 48 MiB WAL and fails on unavailable capacity, exhausted pages with no reusable pages, a WAL at its configured limit or less than 64 MiB free disk.

Use [the offline storage report](../deploy/helm-storage-report.py) with a fresh private Prometheus scrape from one instance. Keep the file timestamp intact. Provide a local backup directory to include the aggregate size of regular files, counted once per inode. The report omits filenames, follows no backup symlinks and returns null when a measurement is unavailable.

```sh
python3 deploy/helm-storage-report.py today.prom --backups /var/lib/roadmap/backups \
  --previous two-days-ago.json --previous yesterday.json > today.json
```

For the first observation omit both previous reports. Growth compares the oldest included sample with the current one for receipts, events, notifications, progress and backups. A linear estimate of page days remaining requires at least three distinct samples spanning 48 hours, an unchanged ceiling and positive net consumption. The result records the sampling window and says nothing about the date the underlying volume may fill. Keep backup and database retention unchanged while investigating [write failures](WRITE_RECOVERY.md).

## Structured application logs

Each request produces one JSON event with a request ID, bounded route, method,
status, duration, authentication kind, and actor kind. Authenticated actors
are represented by a short one-way actor hash; names, email addresses, task
content, query strings, and bearer values are excluded. Internal failures log
only a fixed error class, while the client receives a stable error code and a
generic message. Use the response `X-Request-ID` to correlate a safe request
event with an operator report.

## Deployment

The production systemd and Compose defaults bind Helm to loopback and keep the
database volume as the only writable application storage. Scrape `/metrics`
from the host or a private monitoring process over that loopback boundary.
Do not publish `/metrics` through the public Cloudflare application. If a
remote monitor is required, use a separately authenticated private path with
a read-only monitoring token and preserve the existing Cloudflare audience
and origin rules.

Deployments should gate activation on `/readyz`, retain the previous release,
and use `helm-backup` plus `schema-preflight` before migrations. A failed
readiness check is a signal to pause promotion, not a reason to recreate or
restore over the live database.

## Admin metrics page (beta)

Human administrators can open **Metrics** in the sidebar (`/admin`), backed by
`GET /api/v1/admin/metrics?days=N` (1–90, default 7). Bearer tokens are always
rejected. Workspace totals and activity (tasks created and completed, bugs,
comments, claims, progress updates, and per-agent actions) are computed from
the existing event log, so they survive restarts and need no schema change.
Per-actor API request counts, error counts, and average latency are batched
in memory and added to the `request_activity_hourly` table about once a minute,
whenever an administrator opens the page, and on graceful shutdown, so they
survive restarts and deploys. A hard crash can lose at most the last minute.
Rows older than 90 days are pruned during each write. Request counts are never
exposed through the Prometheus `/metrics` endpoint, which keeps its actor-free
label set.
