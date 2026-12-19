# Recovering Helm writes

## Retry rules

Save a fresh operation key with the original method, path, import options, exact request body and preconditions before sending a supported mutation. Retry an ambiguous result with those values and the original credential. A successful replay proves that operation committed. Read the task again before attempting new work. A saved claim or handoff response conveys no current execution authority.

The service authenticates and checks current access before replay. It compares the existing request digest, including effective project grants, scopes and any execution fence. A lost grant can yield 403 or an opaque 404 on a scoped resource. A different request or changed authority under the original key can yield 409 `idempotency_key_reused`. Stop and compare the original operation with current state. Changing credentials or allocating a fresh key could perform another write. Human keys belong to the actor, bearer keys to the individual token.

On a cache miss, the writer rechecks authority and the receipt, validates current state and writes domain rows, related records, events, notification intents and the response on one SQLite connection. Only the final commit makes these changes visible. Projector wakeups occur after commit. A failed response read, aborted receipt insert or skipped insertion rolls back the work. Existing receipts retain their original body, status, ETag and Location with no new expiry.

## Mutation inventory

| Surface | Contract and recovery |
| --- | --- |
| Projects, columns, labels, saved views, Focus releases | Keyed create, edit, delete and release actions share the transaction. A previously successful hard deletion can replay its empty acknowledgement after the row is gone. |
| Tasks, bugs, tickets and children | Keyed creation includes counters, labels, parent edges, initial checklist, bug details and ticket membership. Shared intake also owns first-use queue creation and integration retargeting. Filing and lifecycle writes use the same receipt path. |
| Edits, assignment, move, ordering, delete, restore, claim, renew, release, complete, block | Version and ownership checks still apply. Repeated calls return the recorded projection, including the reduced response for a write-only token. |
| Notes, comments, progress, handoffs, decisions, bug actions, checklist, dependency and hierarchy changes, pull request links | The response, history, publication links, comments and inbox effects commit together. A handoff replay cannot reactivate a released session. |
| Bulk changes | Per-item savepoints preserve deliberate partial successes. Atomic mode discards the entire failed batch. A receipt failure rolls back all successful items in either mode. Compare the recorded item results before starting any new batch. |
| Watches, notification read state and preferences, audit runs and findings, members, agents, token revocation, inbox and webhook disable | Keyed writes use the shared transaction. Administration and scope checks happen on every request. |
| Subscription, channel pause and retry of external alerts | Keyed writes commit the local decision. The delivery worker owns provider calls and reconciliation. See [external alerts](EXTERNAL_ALERTS.md). |
| Portable JSON, Trello and image bundles | A keyed preview stores only the report. Changing import options conflicts under that key. Application stores the report with the imported records. ZIP bytes and query options identify a bundle. Decode and stage before acquiring the database writer. |
| Attachment upload, publication, metadata and deletion | Upload uses its existing actor, task and upload key, verifies the content digest and returns 201 on creation or 200 with current metadata on a readable replay. Reservation, installation and marking ready share one writer. Linking, metadata changes and removal use ordinary keyed writes. |
| Agent admission and heartbeat | Admission retains its dedicated transactional receipt and live-session recovery query. Heartbeat rejects a key and refreshes liveness only. |
| Authentication, session management, passwords, agent token issue, webhook secret issue or rotation, inbox address issue or replacement | These use their own credential protocols. Never cache a one-time secret. Inspect current registrations or revoke and reissue through the administrator interface if a reveal is lost. |
| Intake events, public endpoint provisioning, provider setup and tests, Luna and beta switching | These retain their source-specific delivery, run or job identities. Inspect the existing result or provider state before retrying. There is no generic exactly-once guarantee for external effects. |

Keyless requests retain their per-route semantics. Never infer replay support merely because a server accepts a request header.

### Operation and fixture index

The index uses the runtime OpenAPI operation IDs. The ordinary entries share `Store.WithMutation` and preserve the original response and headers. The final three entries use the dedicated contracts described above. Treat all results, including identifiers and empty acknowledgements, as private to the authorized caller. The last column identifies representative route fixtures. The injected database and file failures run in `write_recovery.py` and the creation races run in `creation-pressure.py`.

| Handler in `internal/httpapi` | OpenAPI operations | What the retry must preserve | Fixtures |
| --- | --- | --- | --- |
| [projects.go](../internal/httpapi/projects.go) | `createProject`, `updateProject` | Project and initial columns | [write_recovery.py](../test/e2e/write_recovery.py), [contract_round2_test.go](../internal/httpapi/contract_round2_test.go) |
| [project_columns.go](../internal/httpapi/project_columns.go) | `createColumn`, `updateColumn` | Column and order | [contract_round2_test.go](../internal/httpapi/contract_round2_test.go) |
| [project_labels.go](../internal/httpapi/project_labels.go) | `createLabel`, `deleteLabel` | Label or deletion acknowledgement | [write_recovery.py](../test/e2e/write_recovery.py), [membership_replay_test.go](../internal/httpapi/membership_replay_test.go) |
| [saved_views.go](../internal/httpapi/saved_views.go) | `createSavedView`, `updateSavedView`, `deleteSavedView` | View filters and ownership | [membership_replay_test.go](../internal/httpapi/membership_replay_test.go), [search_test.go](../internal/httpapi/search_test.go) |
| [releases.go](../internal/httpapi/releases.go) | `createProjectRelease`, `updateRelease`, `completeRelease`, `reopenRelease`, `deleteRelease` | Focus membership, decision or deletion | [releases_replay_test.go](../internal/httpapi/releases_replay_test.go), [write_recovery.py](../test/e2e/write_recovery.py) |
| [tasks.go](../internal/httpapi/tasks.go) | `createTask`, `updateTask`, `deleteTask` | Task or bug, numbering, assignment and version | [creation-pressure.py](../test/e2e/creation-pressure.py), [write_recovery.py](../test/e2e/write_recovery.py) |
| [tickets.go](../internal/httpapi/tickets.go) | `createTicket`, `createQueueTicket`, `fileTicket` | Ticket, intake queue and destination | [creation-pressure.py](../test/e2e/creation-pressure.py), [write_recovery.py](../test/e2e/write_recovery.py) |
| [task_actions.go](../internal/httpapi/task_actions.go) | `claimTask`, `renewTaskClaim`, `releaseTaskClaim`, `completeTask`, `blockTask` | Claim and lifecycle outcome | [write_recovery.py](../test/e2e/write_recovery.py), [contract_round2_test.go](../internal/httpapi/contract_round2_test.go) |
| [task_moves.go](../internal/httpapi/task_moves.go), [task_ordering.go](../internal/httpapi/task_ordering.go), [task_restore.go](../internal/httpapi/task_restore.go) | `moveTask`, `reorderTask`, `restoreTask` | Task version and position | [task_moves_test.go](../internal/httpapi/task_moves_test.go), [task_ordering_test.go](../internal/httpapi/task_ordering_test.go), [task_restore_test.go](../internal/httpapi/task_restore_test.go) |
| [issues.go](../internal/httpapi/issues.go) | `triageTask`, `resolveTask`, `reopenTask` | Bug state and resolution comment | [write_recovery.py](../test/e2e/write_recovery.py) |
| [comments.go](../internal/httpapi/comments.go) | `createTaskComment`, `updateTaskComment`, `deleteTaskComment` | Comment and linked evidence | [comment_lifecycle_test.go](../internal/httpapi/comment_lifecycle_test.go), [write_recovery.py](../test/e2e/write_recovery.py) |
| [agent_notes.go](../internal/httpapi/agent_notes.go) | `createTaskAgentNote`, `updateTaskAgentNote`, `resolveTaskAgentNote` | Agent note and resolution | [agent_notes_test.go](../internal/httpapi/agent_notes_test.go) |
| [agent_work.go](../internal/httpapi/agent_work.go) | `publishTaskProgress` | Progress history and publications | [agent_work_test.go](../internal/httpapi/agent_work_test.go), [write_recovery.py](../test/e2e/write_recovery.py) |
| [work_review.go](../internal/httpapi/work_review.go) | `submitWorkHandoff`, `decideWorkRequest` | Request, evidence, decision, claim and alerts | [workflow-review.py](../test/e2e/workflow-review.py), [workflow-provider.py](../test/e2e/workflow-provider.py) |
| [checklists.go](../internal/httpapi/checklists.go) | `addTaskChecklistItem`, `updateTaskChecklistItem`, `reorderTaskChecklist`, `deleteTaskChecklistItem` | Criteria and order | [checklists_test.go](../internal/httpapi/checklists_test.go), [write_recovery.py](../test/e2e/write_recovery.py) |
| [dependencies.go](../internal/httpapi/dependencies.go) | `addTaskDependency`, `removeTaskDependency` | Dependency edge and task version | [dependencies_test.go](../internal/httpapi/dependencies_test.go), [write_recovery.py](../test/e2e/write_recovery.py) |
| [hierarchy.go](../internal/httpapi/hierarchy.go) | `addTaskChild`, `removeTaskChild`, `setTaskParent`, `clearTaskParent` | Parent edge and task version | [hierarchy_test.go](../internal/httpapi/hierarchy_test.go) |
| [pull_request_links.go](../internal/httpapi/pull_request_links.go) | `linkTaskPullRequest`, `unlinkTaskPullRequest` | Link and task version | [pull-request-links.spec.ts](../web/e2e/pull-request-links.spec.ts) |
| [task_bulk.go](../internal/httpapi/task_bulk.go) | `bulkMutateProjectTasks` | Recorded results for every item | [task_bulk_test.go](../internal/httpapi/task_bulk_test.go), [write_recovery.py](../test/e2e/write_recovery.py) |
| [notifications.go](../internal/httpapi/notifications.go) | `markNotificationsRead`, `markNotificationRead`, `markNotificationReadAlias`, `patchNotificationReadState`, `updateNotificationPreferences` | Read state or preferences | [notifications_test.go](../internal/httpapi/notifications_test.go) |
| [notifications.go](../internal/httpapi/notifications.go) | `createWatch`, `deleteWatch`, `watchTask`, `watchProject` | Watch target and membership | [notifications_test.go](../internal/httpapi/notifications_test.go), [write_recovery.py](../test/e2e/write_recovery.py) |
| [audits.go](../internal/httpapi/audits.go), [audits_findings.go](../internal/httpapi/audits_findings.go) | `createProjectAudit`, `finalizeAudit`, `appendAuditFinding`, `reviewAuditFinding` | Audit, finding or decision | [audits_test.go](../internal/httpapi/audits_test.go) |
| [agents.go](../internal/httpapi/agents.go), [members.go](../internal/httpapi/members.go) | `createAgent`, `revokeToken`, `createMember`, `updateMember` | Member or agent access and revocation | [write_recovery.py](../test/e2e/write_recovery.py), [members_test.go](../internal/httpapi/members_test.go) |
| [email_inboxes.go](../internal/httpapi/email_inboxes.go), [ticket_webhooks.go](../internal/httpapi/ticket_webhooks.go) | `disableEmailInbox`, `disableTicketWebhook` | Disable acknowledgement | [email-intake.spec.ts](../web/e2e/email-intake.spec.ts), [ticket-webhooks.spec.ts](../web/e2e/ticket-webhooks.spec.ts) |
| [attachments.go](../internal/httpapi/attachments.go) | `updateTaskAttachment`, `deleteTaskAttachment` | Metadata and deletion | [task-image-agents.spec.ts](../web/e2e/task-image-agents.spec.ts), [write_recovery.py](../test/e2e/write_recovery.py) |
| [portable.go](../internal/httpapi/portable.go), [attachments_bundle.go](../internal/httpapi/attachments_bundle.go) | `importPortableArchive`, `importPortableArchiveIntoProject`, `importPortableBundle`, `importTrelloBoard` | Preview or import report and remaps | [portable_test.go](../internal/httpapi/portable_test.go), [write_recovery.py](../test/e2e/write_recovery.py) |
| [external_alerts.go](../internal/httpapi/external_alerts.go) | `saveExternalAlertSubscription`, `deleteExternalAlertSubscription`, `setExternalAlertChannel`, `retryExternalAlertDelivery` | Subscription, channel or delivery decision | [external-alerts.py](../test/e2e/external-alerts.py) |
| [agent_admission.go](../internal/httpapi/agent_admission.go) | `admitAgentWork` | Dedicated admission receipt and current-session check | [agent-admission.py](../test/e2e/agent-admission.py) |
| [attachments_upload.go](../internal/httpapi/attachments_upload.go) | `uploadTaskAttachment` | Dedicated digest and attachment identity | [write_recovery.py](../test/e2e/write_recovery.py), [task-image-agents.spec.ts](../web/e2e/task-image-agents.spec.ts) |
| [beta_switch.go](../internal/httpapi/beta_switch.go) | `requestBetaSwitch` | Broker job and ten-minute process cache | [beta_switch_test.go](../internal/httpapi/beta_switch_test.go) |

## Interruptions and operator action

- A 503 `storage_busy` response includes `Retry-After: 1`. Wait before the bounded retry. Keep the same operation if the result remains uncertain.
- A 507 `storage_full` response stops automatic retries. Keep the draft and check the effective page cap, reusable pages, disk headroom and WAL. A 500 `storage_unavailable` response calls for an operator to check the filesystem and database. Verify recovery in [observability](OBSERVABILITY.md) before retrying.
- A failed installation rolls back unpublished rows and removes only newly installed objects owned by this request. A hard stop after rename or an uncertain commit can leave an unlinked directory. The existing attachment reconciler checks retained files and collects unreferenced objects after the retention window. Never remove a file manually based only on an HTTP failure. See [attachment operations](ATTACHMENT_OPERATIONS.md).
- On a suspected duplicate from an older binary, compare the original actor, project, creation times, related events and receipt privately. Preserve both records for a human decision. Do not rewrite receipts, purge history or resolve duplicates automatically.

## Choosing a safe rollback writer

A binary can start against additive SQLite changes while still ignoring an outstanding human decision or a saved project limit. The authorization floor at 041 protects membership. The following additional checks apply to every candidate and recovery image that could write to the upgraded database, even when feature flags are off.

| Applied migration | Additional capability required from `helm migration-info` |
| --- | --- |
| 046 | `work-requests-v1` protects pending decisions and lease deadlines |
| 047 | `project-capacity-v1` honors each project's saved limit |
| 048 | `external-alerts-v1` understands the durable delivery queue |

The checks accumulate. Schema 048 requires all three capabilities and migrations through 048. Schema 045 still permits a membership-aware retained image without these fields. Missing metadata, an unknown newer version or an incomplete migration ledger blocks the switch. Keep the data and choose a qualified writer. Never edit the migration ledger to lower the floor.

For a restored copy, use the exact verified executable intended for recovery. This command reads the SQLite ledger and migration markers including committed WAL entries. It invokes only the executable's embedded metadata command. Exit zero reports `compatible`. A refusal exits nonzero and identifies the unmet requirement without disclosing database contents or paths.

```sh
python3 -I -B deploy/rollback_preflight.py --database "$RESTORED_DATABASE" --binary "$RETAINED_HELM"
```

The Gitea and protected Coolify controllers probe the configured image, proposed image and recovery image by immutable digest before stopping service. Each probe runs with networking disabled and no application volume or API credentials. The runner needs Docker and anonymous pull access to those digests. The highest embedded version among the images determines the deployment floor. This covers a candidate that migrates and fails before readiness. When data was restored or moved outside the controller, run the database check above on that data first. The runner has no direct view of the host database.

Gitea normally recovers to the configured image. For the first 045 to 048 transition, qualify a distinct compatible recovery build against the populated upgrade and provide both repository variables for that lane. Use `HELM_BETA_RECOVERY_IMAGE` and `HELM_BETA_RECOVERY_SHA` for beta or `HELM_PRODUCTION_RECOVERY_IMAGE` and `HELM_PRODUCTION_RECOVERY_SHA` for production. Supply an immutable Helm registry digest and its full source revision. Remove both overrides together when the prior image is a qualified fallback. An incompatible or incomplete pair refuses deployment before stopping the current service. The protected controller also requires its existing approval bundle and exclusion checks.

The signed guest rollback helper runs the same database check under the deployment lock before stopping services and again before switching the release link. Both the installer and the rollback helper recheck a fallback after an unsuccessful startup. If an upgrade left no safe writer, keep the service stopped for operator recovery. The preflight never restores a backup or deletes outstanding requests.

## Repeatable local evidence

Build a candidate and run the following from the repository root. The API journey launches disposable loopback servers with synthetic records. Its JSON contains row deltas, HTTP statuses, response comparisons and bounded counters. Keep all test output in a private directory.

```sh
mkdir -p .artifacts/overhaul
go build -o .artifacts/overhaul/helm-candidate ./cmd/helm
python3 -B test/e2e/write_recovery.py .artifacts/overhaul/helm-candidate .artifacts/overhaul/writes.json
python3 -B test/e2e/storage_growth.py > .artifacts/overhaul/growth.json
go test -v ./internal/db ./internal/store ./internal/httpapi -run 'Test(PageBudgetAcrossWriterPoolAndReconnect|ProjectionUsesMutationSnapshot|StorageFullRollbackAndRecovery)$'
```

The browser journeys in `web/e2e/creation-safety.spec.ts` cover lost delivery, safe retry, a later ticket draft, storage exhaustion, reconnect, duplicate submit and reload against a disposable service. Use the [browser suite](../test/e2e/README.md) with synthetic data. Keep credentials, user content and real responses out of shared artifacts.

For the rollback journey, use a schema 045 binary and the candidate built above. The optional `--image` flag exercises the Docker probe with a disposable local image. The controllers use simulated Coolify responses throughout. The report records decisions, startup counts and whether the database stayed unchanged.

```sh
python3 -B test/e2e/rollback_floor.py "$HELM_045_BINARY" .artifacts/overhaul/helm-candidate .artifacts/overhaul/rollback-floor.json --image
```
