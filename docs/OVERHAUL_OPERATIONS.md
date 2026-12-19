# Enabling work requests and recovering from interruptions

This is the operator guide for the [overhaul](HELM_OVERHAUL_PLAN.md). The safe starting configuration has all new writers and outbound delivery disabled. A normal startup applies additive migrations 046–048. There is no automatic migration of historical handoff pulses to requests.

## Before enabling a writer

1. Record the exact candidate binary or image digest, the complete skill revision, lane, schema digest and active feature settings. Verify a recent backup of that lane including originals and runtime state. Test a restore to a separate location. Check the last independently verified off-host copy. A passing local drill gives no evidence about off-host copies.
2. Keep a copy of the candidate with the new settings absent. Exercise it as the compatible recovery build on the upgraded fixture. It must list, guard, answer and resolve a pending request and honor the saved project limit. A pre-046 server is unsuitable once a request can exist. A pre-047 server cannot protect a changed project policy.
3. Install the complete skill package. Pair each installation with a separate explicit origin and credential. Use `python3 scripts/helm.py config-check` inside the skill to inspect the selected profile offline, then `python3 scripts/helm.py auth-check` to verify identity. Keep the installation and all session files private. See [profile setup](../skills/helm/references/authentication.md).
4. On an authorized synthetic project, enable one capability at a time and restart. Check `/readyz`, deployed revision, image digest and `GET /api/v1`. The API always advertises support separately from activation. Check the same endpoints after a rollback.

| Setting | Default | Effect and way back |
| --- | --- | --- |
| `HELM_AGENT_WORKFLOW_V2` | false | Enables review submissions, continuation submissions, questions and reminders. Disable to pause new submissions. Outstanding decisions and explicit administration remain available. |
| `HELM_AGENT_PRIORITY_V2` | false | Enables the urgent override when the workflow is active. Disabling it keeps prior audit events. |
| `HELM_CONFIGURABLE_CAPACITY` | false | Enables administrator edits when the workflow is active. Switching off freezes each project's saved limit. |
| `HELM_EXTERNAL_ALERTS_ENABLED` | false | Independent opt-in provider. Keep off until destination approval, operator checks and individual consent. Pause in Operations before changing providers. |

No release path needs a higher project limit. Existing Active cards are counted even if filtered out or their claims have expired. At 15 of 5 it takes eleven exits to start another card. Recover an existing eligible card or preview a selected return to Ready. A stale version aborts that selection.

## Following one task

- A worker with a bound execution session sends the matching session and fence on task writes. It uses a unique operation key and the exact task version. An updated interactive launcher requests a 30-minute lease, checks for quiet work at 15 minutes and uses a 10-minute renewal window. Explicit durations and live legacy claims keep their deadlines. A heartbeat has no effect on the lease or version.
- Waiting opens a single question and retains the current lease. Repeating it updates the evidence. The original worker can withdraw the question by resuming work. An answer adds a comment and leaves the existing lease alone. An expired claim gives no execution rights. Until the question is dealt with, ordinary pickup is denied.
- A handoff with review intent releases the claim and opens a protected review. The task stays Active until an explicit lifecycle change. A continuation permits one new admission. After a lost reply repeat the original request with the same key, body and authority. The replay proves the result of the original operation. Execution requires a current admission.
- A project member opens Work → Review or a notification. Compare the evidence and current version. Another person can accept, resolve a bug with its resolution, request changes with feedback, return the task to Ready or Backlog, or explain why another worker should continue. The original submitter cannot accept their own handoff. A conflict requires reading the new record before deciding again.
- For a stuck legacy handoff, prefer holder release. An administrator may supply a reason and the current public claim generation to end exactly that lease or convert a held handoff. A stale generation or task version conflicts. Check the event and confirm that the old session is refused. Automatic reminders record expiry without moving the task.
- Deletion or archival suspends pending work. Undo restores the original request identity without creating a new alert. A recorded decision stays closed. Muting work requests affects the inbox. Review access still depends on membership. A recipient count of zero means the project queue is the remaining route.

## Diagnosing a failed operation

| Observation | What to do |
| --- | --- |
| HTTP 409 with a changed version or request | Keep the draft. Reopen the task, verify the current owner and compare the new evidence before issuing a fresh decision. |
| HTTP 403 or loss of admission | Stop controlled work. Verify the profile, access, lease and current session. Never reuse another session's fence. |
| HTTP 503 with `storage_busy` | Respect Retry-After and use a bounded retry of the same keyed request. |
| HTTP 507 with `storage_full` | Preserve drafts. Check effective page limit, reusable pages, filesystem headroom and WAL growth. Verify the backup before remediation. |
| HTTP 500 with `storage_unavailable` | Stop automatic retries. Inspect permissions, mount state and storage health. |
| Provider outage or uncertain delivery | Use the protected delivery ledger. Preserve the provider key. Check the provider before retrying an uncertain send. In-app decisions remain available. |

Inspect private `/metrics` for write outcomes, table growth, claims, queue depth and reminder lag. The normal page budget is 512 MiB. Investigate 80% page use, 48 MiB WAL or 64 MiB free disk. A missing measurement is unknown. Do not purge receipts, originals or history as a response to a pressure warning.

## Qualification and release boundaries

Build the migration-045 baseline and the proposed release with their production Dockerfiles. Record both immutable local image IDs. Use `docker create --network=none` followed by `docker cp` to extract `/usr/local/bin/helm` from each image, then remove those temporary containers and their volumes. Use a fresh output directory.

```bash
make overhaul-test BASELINE="$BASELINE" CANDIDATE="$CANDIDATE" \
  BASELINE_IMAGE="$BASELINE_IMAGE" IMAGE="$IMAGE" \
  OUTPUT=.artifacts/overhaul/release
(cd .artifacts/overhaul/release && sha256sum --check SHA256SUMS)
```

The [runner](../test/e2e/overhaul-release.py) needs the local images, Python 3, Docker with `python:3.11-slim`, the installed web dependencies, Playwright Chromium and the original skill in `origin/main`. It creates isolated test accounts, a disposable Git source and a local rollback package. The [image check](../test/e2e/overhaul-image.py) uses a disposable volume and no external network. Omitting both image arguments runs binary checks only. Set `--only` on the Python runner for diagnostics. A partial run cannot qualify a deployment.

Inspect each exit code, command and digest in `manifest.json`. Look for skipped journeys, missing prerequisites, stale binaries or noise in the [recovery and performance report](OVERHAUL_RECOVERY.md). Compare against the [initial failures](../test/e2e/overhaul-baseline.json).

Retain the tested recovery binary and the complete client package privately. Use [the release procedure](RELEASING.md) only with authorization for the target lane. Gitea pushes to beta and merges to main can deploy. Retain the immutable digest, CI and deployment receipts, readiness, the independent reviewer decision and a verified backup for each lane. Recheck alert lag, repeated work, lost-session writes, capacity refusals, adoption and error rates after a day and a week. Close matching cards individually on that evidence. A live database restore, hosted pilot, external notification and Focus sign-off each have their own decision.
