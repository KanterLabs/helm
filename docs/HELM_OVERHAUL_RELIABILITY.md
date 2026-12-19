# Durability, recovery and external alerts

Part of the [Helm overhaul plan](HELM_OVERHAUL_PLAN.md).

## E · Make failures survivable

### Extend the write guarantee

Maintain a route inventory from the actual Go handlers and OpenAPI operations. For every keyed write, show the owner of its transaction, what must survive a retry, whether the response can contain private data and which fixture proves it. Include comments, lifecycle actions, checklist and dependency changes, assignment, administrative operations, bulk mutations, import and staged attachments. Preserve documented per-item bulk results. A retry cannot repeat the successful subset.

A command that involves a file or provider needs an explicit recovery step. Use existing staged attachment ownership and garbage collection for abandoned uploads. Keep binary transfer and network calls outside the SQLite writer lock. A restart between staging and linking must leave either a visible committed reference or an identifiable unlinked object that can be reconciled safely.

### Know when to act

Measure baseline and candidate on the same runner and populated fixtures. The numbers below are proposed gates for engineering and beta. They do not describe current production load.

| Signal | Acceptance target | Response to a miss |
| --- | --- | --- |
| Replayed writes | Zero duplicate durable effects across 100 fault and concurrency iterations per converted family | Stop that route's rollout. Preserve the failed case and original key in protected state. |
| Review and bell | One open request per card and one unread item per eligible recipient per occurrence. Visible within 5 seconds with a healthy stream or two 15-second polling intervals after reconnection. | Check event wakeups, cursor recovery, membership, preferences and delivery lag. |
| Claim safety | Zero successful writes with a superseded session after transfer, expiry or revocation | Stop activation and retain the compatible recovery path. |
| Queue performance | For a fixed dataset and machine, compare the median of three warmed p95 runs. Investigate a regression over 20% in board, review, admission or writer-lock latency before promotion. | Look for repeated per-card reads, unbounded result sets and long write transactions. |
| SQLite and disk | Report page use, reusable pages, actual page ceiling, WAL, free space and growth by data category. Preserve the current warning levels of 80% page use, 48 MiB WAL and 64 MiB free disk. | Identify the limiting resource, verify a backup and reduce pressure. Unknown readings stay unknown. |
| Recovery | Identical stable IDs, relationships, membership ceilings, replay results and verified originals across the upgrade exercise. Zero missing committed writes. | Stop promotion. Preserve data and collect a bounded failure report. |

The configured page target is 512 MiB. Verify the effective limit across all pooled connections and after reconnects. A bigger disk alone cannot fix a page ceiling. Report growth for receipts, events, notifications, progress history and backups separately. Estimate days remaining only with enough history and disclose the sampling window. No automatic deletion of replay receipts, user history or backups is proposed. A future retention change needs an explicit versioned contract and recovery proof.

Classify temporary writer contention separately from persistent capacity exhaustion. Only a known transient condition gets bounded retries and retry guidance. For a persistent storage failure preserve the draft, show the operator action and stop the automatic retry loop. Expose low-cardinality counters for commits, replays, mismatches, failures, claim losses, unresolved reviews, renewal outcomes and delivery lag. Use private metrics and sanitized evidence. No user text, keys, request bodies, personal identifiers or unbounded labels.

### Prove recovery on populated data

Use the existing verified SQLite backup, attachment manifest and runtime archive together. Exercise checksum and relationship verification, recovery to an isolated directory, compatible rollback on the upgraded database, post-rollback writes and a second upgrade. Verify foreign keys, task and project identities, authorization, evidence links, release membership, counters, progress, claims, decisions and retry records. Preserve both the old and new writes. A portable export is insufficient for this exercise.

Check whether off-host copies already exist and can be restored before proposing a second system. Record the age of the last verified copy, tested recovery time and unresolved coverage. Feed any gap into TC-119. The isolated recovery drill does not authorize changes to a live database.

## F · Let people opt into one external channel

Start with a single operator-configured webhook adapter and an explicit per-user subscription. Keep it disabled by default. Use synthetic deliveries until an authorized destination is configured. The in-app request remains the durable record and the product remains usable with no outbound service.

- Commit a delivery intent alongside the inbox item with a stable occurrence and recipient identity. A worker leases it atomically, revalidates current membership, preferences and request status, then calls the provider outside the transaction. Competing workers cannot both own it. Revoked or resolved items are suppressed before delivery.
- Allow only configured HTTPS destinations under the operator's egress policy. Keep provider credentials outside task data and exports. Default to a minimal event description and authenticated deep link with no task content, token, attachment or session data. Authorize again on open.
- Apply an invocation-wide budget and at most five attempts with backoff. Recover expired worker leases. Reuse the provider delivery key after a crash. With no provider idempotency or status lookup, mark ambiguous success for reconciliation and explain the duplicate risk. Never promise exactly-once delivery across an uncooperative provider.
- Show pending, delayed, suppressed, uncertain and exhausted deliveries in restricted Operations. An authorized operator can retry a known failure with an audit record. A channel switch stops new sends while preserving the queue. Retain the in-app workflow throughout an outage.
