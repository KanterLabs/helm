# Overhaul recovery and release qualification

Use this drill to verify a populated backup, rehearse a compatible rollback and compare latency on the same host. It covers P30, P31, J19 and J20 in the [delivery plan](HELM_OVERHAUL_DELIVERY.md). The fixtures run on loopback. A hosted pilot and production promotion require separate approval and lane-specific evidence.

## Running the drill

Supply absolute paths to the two executables extracted from their images. Use a fresh output directory. Set `BASELINE` to main with migration 045 and `CANDIDATE` to the build with migrations 046–048.

```bash
python3 -B test/e2e/overhaul-qualification.py \
  --baseline "$BASELINE" --candidate "$CANDIDATE" \
  --samples 80 --evidence .artifacts/overhaul/qualification
```

Use `--only recovery,upgrade` for a shorter recovery drill. If no candidate can be built, `--no-candidate` measures baseline noise and reports blocked stages. Exit codes 0, 1, 2 and 3 mean passed, failed, blocked and credential detected respectively.

Run the [integrated release suite](OVERHAUL_OPERATIONS.md#qualification-and-release-boundaries) with both image IDs to test real container restarts. It uses the same candidate binary with submissions, priority overrides and policy edits disabled for recovery. It compares both executables against the bytes in their images and runs the native health and readiness checks. No live mounts are used.

The failure inventory, written before the journeys, is
[`test/e2e/overhaul-qualification-FAILURES.md`](../test/e2e/overhaul-qualification-FAILURES.md).

## What the drill does

| Step | Build | What must hold |
| --- | --- | --- |
| Populate | main | Two projects, three people with different grants, an agent with a full and a read-only token, a release, a dependency, checklists, comments, progress, a live claim and three attachments, all through HTTP with local sign-in. |
| Back up | main, still running | `deploy/coolify/backup.py` snapshots through a kernel read-only mount, pins attachment cleanup, copies originals and archives runtime material. |
| Drill | none | `deploy/helm-restore-drill.py` validates checksum, metadata, identities and relationships. A modified copy is refused as `checksum_mismatch`. |
| Restore | none | `deploy/coolify/restore_attachments.py` rebuilds a fresh directory. A second restore, a missing or truncated original, a modified database, a missing receipt and an unexpected archive member are each refused before a target exists. |
| Serve the copy | main | Original passwords work, 13 access decisions are unchanged, originals are served byte for byte, every earlier write replays identically and a write made after the backup is absent. |
| Upgrade | candidate, gate set | Identities and relationships unchanged, receipts replay, access unchanged. The agent hands work off; one open review request per card; the old session is refused; the agent, an ungranted member, a stale version and a wrong request id cannot resolve it. |
| Older writer, on a copy | main | Main cannot write as the superseded session, cannot move a pending card and cannot lose a request. The candidate then reads the same requests. |
| Roll back | candidate, gate absent | Requests still shown and guarded. A separate human accepts one. A new handoff is refused. Ordinary writes continue. |
| Upgrade again | candidate, gate set | The accepted request stays resolved, the other is still open and is then accepted, no notification repeats, all three builds' writes and receipts survive, counters agree. |
| Final backup | candidate, running | Backs up and restores identically, with all five originals. |

## Reading the evidence

Inspect `summary.json`, then the individual checks in `stages.json`. Verify the checksums in `SHA256SUMS`. Store `receipts.json` alongside both image IDs. The compatibility check requires an explicit refusal for the original writer and a successful capability check for the retained writer. A startup failure alone fails the drill. A separate disposable copy tests the remaining database guards in isolation.

The benchmark uses three copies of the same populated fixture. A second instance of main measures variation on the test host. The default 400-card fixture includes 21 blocked cards. The runner checks the same review IDs in the same order before timing. Main omits a Ready card with an unmet prerequisite from review, so the timed dependent is in Blocked. The recovery fixture retains the Ready case.

After a warm-up, three runs alternate requests between servers. Inspect the median of the per-run p95 values for the board, `/my-work?view=review`, unread inbox, comments, eligibility and admission. Repeat with and without the event stream. Investigate differences above 20%. Two main instances more than 20% apart leave that measurement inconclusive. The report includes HTTP sample counts and stream reads. SQL statement counts are unavailable from the external client. Writer request time includes authorization, storage and response construction. The readiness lock probe alone cannot measure each write.

### Counting database calls

Use the [query probe](../test/e2e/overhaul-query-counts.py) separately from the timed run. It takes two local Git revisions and builds them with temporary Go overlays. Set the candidate revision to the one used for the packaged image.

```bash
python3 -B test/e2e/overhaul-query-counts.py \
  --baseline e36fc3b --candidate 03c6d29 \
  --output .artifacts/overhaul/query-counts.json
```

The probe counts calls to Go's `database/sql` query and execution methods that carry the tagged HTTP request context. It checks one row against larger pages, compares the actual review IDs and samples writes and admission. It excludes transaction control, driver internals and background work. Only counts, revisions and digests leave scratch. The production executable contains no probe. Use its own timings for the latency gate.

## Operator precautions

1. Take the backup while the lane is running with `deploy/coolify/backup.py`. Check the `verified.json` completion record. An early stopped-fixture trial timed out during the snapshot step. Treat a timeout as a failed backup. Preserve the source, identify the snapshot process by its mount and investigate before retrying.
2. Validate the copy with `deploy/helm-restore-drill.py`. Rebuild into a fresh directory using `deploy/coolify/restore_attachments.py`. Keep outbound delivery off on restored copies. Inspect the queue before any authorized resumption.
3. Use the deployment [writer preflight](WRITE_RECOVERY.md) before changing images. A pre-046 executable can start on newer data but cannot resolve a pending request and may report an internal error when a database guard rejects a move. Keep a compatible writer and its revision available.
4. Verify activation, permissions and the target lane using [operations](OPERATIONS.md) and [release procedures](RELEASING.md). Check the age and restorability of an independent off-host copy. The synthetic backup cannot verify that coverage or predict recovery time at production size.
