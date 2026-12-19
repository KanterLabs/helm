# Overhaul qualification failure inventory (P30, P31, J19, J20)

Written before the journeys in `overhaul-qualification*.py`. Each item names a
way recovery or the integrated release could fail and the check that must turn
red when it does. Everything runs on loopback against disposable synthetic
state; no lane, live database, registry or deployment is contacted.

## Backup and isolated recovery (P30, first half of J20)

1. **A backup is taken of an idle or empty database.** It proves nothing about
   populated data. The fixture has two projects, three humans, one agent, a
   release, dependencies, checklists, comments, progress history, a live claim,
   replay receipts and published plus staged attachments, and the server keeps
   running with an open WAL while the backup is taken.
2. **The snapshot reads through a writable source.** SQLite can create or touch
   WAL/SHM sidecars even with `mode=ro`. The existing lane backup refuses a
   source that is not on a kernel read-only mount. When the runner cannot enter
   a mount namespace or use a snapshot image it must say which snapshot mode ran
   and never report the stricter one.
3. **An original is missing, truncated or replaced after the snapshot.** The
   restore must fail before it creates a target. A second restore over an
   existing target must be refused, even when the first succeeded.
4. **A checksum or metadata companion is wrong.** The restore drill must return
   `checksum_mismatch`, not an `ok` report.
5. **The runtime archive is incomplete or unsafe.** Configuration, per-user
   runtime homes and public-endpoint material must round-trip byte for byte.
   A member outside the allowed roots must be rejected. Codex can leave
   disposable command symlinks under each runtime home's tmp/arg0 directory.
   Backing them up makes strict restore fail. Following them can copy an
   executable into the archive. Test both runtime layouts and keep adjacent
   regular files. An unexpected link must never get a verified receipt.
6. **Restored rows no longer relate.** `integrity_check` and
   `foreign_key_check` must be clean and the identity and relationship digests
   must equal the source's: projects, columns, tasks and their numbers, release
   membership, dependencies, checklist items, comments, progress history,
   attachment links, actors, workspace roles, project grants and token scopes.
7. **Restored state is only correct on disk.** A server started on the restored
   copy must accept the original credentials, enforce the original grants,
   serve the original attachment bytes and replay every pre-backup receipt
   byte for byte without a new durable effect.
8. **The source moves during the drill.** Source artifacts must have the same
   identity and digest after the drill as before it.
9. **Recovery time is asserted, not measured.** Each stage is timed and the
   total is reported next to the dataset size; no target is invented.
10. **Off-host coverage is assumed.** The runner cannot see an off-host copy
    from a synthetic fixture. It must report coverage as unverified and never
    as present.
11. **Evidence leaks.** No password, cookie, bearer token, session, fence,
    replay key, email address or task text may reach the retained artifact
    directory. The runner scans the directory for every secret it minted and
    fails when one is found.

## Upgrade, compatible rollback and re-upgrade (P31, second half of J20)

12. **The candidate cannot open or migrate the populated database.** Startup
    or readiness fails, or migration is not additive: a baseline identity,
    grant or relationship changes.
13. **Upgrade rewrites a replay receipt.** A pre-upgrade key must return the
    original status, body, `ETag` and `Location` and add no rows.
14. **Upgrade widens access.** A member without a grant must still be refused
    the other project; a token must still be refused outside its project and
    scopes; a read-only token must not write.
15. **The candidate does not advertise or implement the new lifecycle.** With
    `HELM_AGENT_WORKFLOW_V2=true`, `POST /tasks/{task}/handoff` must create
    exactly one open request with intent `review` and release the agent's
    authority. A retry with the same key returns the same response and no
    second request. A changed body under the same key is refused.
16. **A superseded session keeps writing.** After submission the old session
    and fence must be refused progress and completion.
17. **The agent, or an unrelated person, resolves the request.** A bearer
    token, a member without a grant, a stale `If-Match` and a wrong
    `request_id` must each be refused and leave the request open.
18. **Rollback loses or unlocks pending decisions.** The retained candidate
    started with the gate absent on the same upgraded database must still show
    the open request, still refuse the superseded session and still let a
    separate human resolve it with `POST /tasks/{task}/review`. The second
    request must remain open and guarded for the re-upgrade.
19. **Rollback opens a new lifecycle writer.** With the gate absent a new
    handoff submission must not silently create a request the build would then
    fail to protect; it is either refused or fully guarded. The runner records
    which, and fails on an unguarded request.
20. **An older writer breaks a pending decision.** The main baseline opens
    newer schemas by design, so it can be started on a database that holds
    requests it has never heard of. Probed on a *copy*: it must either refuse
    to start, or be unable to write as the superseded session, unable to move
    a card with a pending request, and unable to lose a request. The candidate
    must then read the same open requests from that copy. Whether main can
    resolve a request is recorded; it is not expected to. (Revised once the
    candidate showed its guards live in the database: the first version of
    this item required main to refuse to start.)
21. **Rollback or re-upgrade drops a write.** Rows written by the baseline, the
    candidate and the retained build must all be present, with their original
    identities, after the second upgrade. Each build's receipts must replay
    identically under every later build.
22. **Counters drift.** Project task numbers must stay strictly increasing and
    unique across all three builds, a refused write must not consume a number,
    and the Active count must equal the cards in Active at every stage.
23. **A resolved request reopens, or a notification repeats.** After the
    re-upgrade the accepted request stays accepted and the count of unread
    items for the reviewer does not grow from restarts alone.
24. **Attachments diverge from the database.** After the last stage a new
    backup of the final database must verify and every ready original must
    still match its recorded digest.
25. **A failing stage hides the next one.** Stages that do not depend on a
    failed one still run. A stage whose precondition failed is recorded as
    `blocked` with the stage that blocked it, never as passed or skipped.

## Warmed relative performance (J19)

26. **The two builds are measured on different data.** One populated database
    is built once and copied byte for byte for each build; the copy digests
    are recorded.
27. **Cold caches or migration cost enter the sample.** Each server is started,
    migrated and warmed before any timed request, and the first run is
    discarded as warm-up.
28. **Machine noise decides the verdict.** Runs alternate between builds, the
    gate uses the median of three warmed p95 values, and load average and CPU
    count are recorded with every run. A verdict from fewer than three runs or
    under the minimum sample size is `insufficient`, not a pass.
29. **Only one route is compared.** Board read, review read, a single-card
    write (the writer path) and admission are all measured, with the stream
    connected and disconnected.
30. **Timed writes hit a limiter instead of the writer.** A `429` or
    `storage_busy` reply is counted and reported separately and excluded from
    the latency sample; too many of them makes the route `insufficient`.
31. **A regression over 20% is reported as green.** The route fails the gate.
    A route missing on the baseline is reported as candidate-only and is not
    compared.
32. **Query counts are invented.** The server exposes request counts, request
    duration and writer-lock latency. Statement counts are not observable from
    outside the process and are reported as unavailable.
33. **A review is visible only after a manual reload.** After a submission the
    reviewer must see the request within 5 seconds on a connected stream, or
    within two 15-second polls after reconnecting. Polls are counted.
34. **Identical databases yield different review work.** The old server omits
    a Ready card with an unmet dependency. Comparing its empty response to a
    populated page times different operations. Include a page of blocked cards
    with a dependency and check the same IDs on each server before timing.
35. **An unrelated event looks like a fast handoff.** Only a work.requested
    event for this task counts. Use distinct titles for the stream and polling
    submissions in case the preceding admissions exhausted the Ready queue.
36. **A database probe counts background work or leaks query content.**
    The query companion uses throwaway builds with request-scoped counters.
    Require a nonzero count per successful tagged request, one sample per
    request, the same review IDs on both builds and larger pages with no
    proportional increase in database calls. Store only counts and digests.
    Fail if the overlay anchors or database driver entry points change.
