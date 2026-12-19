# Helm overhaul plan

Status: Locally qualified at `03c6d29`, hosted rollout pending

The 18-stage release rehearsal covered migrations 045 through 048, recovery with the new writers disabled and the opt-in provider on synthetic data. The [operations guide](OVERHAUL_OPERATIONS.md) covers activation and rollback. Hosted beta, production, off-host recovery verification and the adoption checks remain open.

**Proposed 18 December 2026 · Design and delivery plan · Main at `e36fc3b`**

**A person should be able to give an agent urgent work, walk away, get a useful alert, and make a decision without chasing the original session.** If a connection fails halfway through any of those steps, Helm must be able to say exactly what happened.

The [delivery plan](HELM_OVERHAUL_DELIVERY.md) divides this into 36 work packages. Each has a dependency list, an implementation owner, a separate reviewer and an observable result. The first two fixes can ship independently. Outbound delivery is optional. All product behavior, thresholds and API additions below are proposals unless described as observed.

## Release decisions

| Release | What changes for the user | Proof that matters |
| --- | --- | --- |
| [A · Trusted setup](HELM_OVERHAUL_DELIVERY.md#a-trusted-setup) | The CLI shows which installation it will use. A missing or ambiguous server setting stops the request locally. | Zero network attempts with credentials and no explicit destination. |
| [B · Safe creation](HELM_OVERHAUL_DELIVERY.md#b-safe-creation) | A failed response no longer forces a user to guess whether to create a second card. | A failed transaction leaves zero effects. A lost reply followed by a retry leaves exactly one card. |
| [C · Human review](HELM_OVERHAUL_DELIVERY.md#c-actionable-review) | A handoff gives the reviewer control, shows the evidence and reaches their inbox. | A different, authorized non-admin can finish the review immediately while the original agent is offline. |
| [D · Recovery and priority](HELM_OVERHAUL_DELIVERY.md#d-recovery-and-priority) | Abandoned sessions stop holding work for a week. Urgent work has a direct path. Full boards explain what to do next. | A stopped worker loses authority on schedule. Two requests for the last slot admit exactly one. |
| [E · Durable operation](HELM_OVERHAUL_DELIVERY.md#e-durable-operation) | Remaining write paths, storage pressure, recovery and mixed-version upgrades get the same scrutiny as task creation. | A populated upgrade, rollback and re-upgrade preserve every committed change and all access restrictions. |
| [F · Optional external alerts](HELM_OVERHAUL_DELIVERY.md#f-optional-external-alerts) | A consenting reviewer can receive a minimal alert outside Helm. | The provider can be offline or a recipient can lose access without losing the in-app review or sending private content. |

### What to start first

Run P01, P02 and P05 in parallel when admitted. Ship the destination guard as soon as A passes. Start the review contract with P09 as soon as the current interfaces are mapped. Ship the guarded recovery action for existing handoffs before switching new agents to the new lifecycle. Keep storage and rollback work running alongside the product work.

The execution roster is **Astra, Opus and Fable only**. This applies to all planning, implementation, review, verification, release and replacement agents on the overhaul. Pick an available model in that set explicitly. Record the family and revision on the work evidence. If one is unavailable, use another allowed family with independent review or leave that assignment pending. This staffing decision does not restrict which clients may use a self-hosted Helm installation.

## Evidence and scope

The baseline is the shared main revision, 44 commits ahead of the local feature branch at planning time. Recheck the canonical branch and migrations before implementation. Preserve unrelated working files. The baseline checks used the compiled server, a disposable SQLite database and the real Python CLI. The review controls were inspected in source. The destination check stopped at request construction.

| Observed failure | Control or important qualification | First code to inspect on main |
| --- | --- | --- |
| A review appeared with about 168 hours left on the agent claim. Another session received `409 agent_session_in_use`. | The admin completion API succeeded. The review UI disables acceptance and hides change requests for another actor's live claim. | `skills/helm/scripts/helm_parser_work.py`, `internal/store/agent_work.go`, `web/src/app/views/TaskActions.svelte` |
| With a token and no configured URL, the normal CLI prepared an authenticated request for a fixed external domain. | No request was transmitted. The Docker worker already rejects the implicit origin. | `helm_config.py`, `helm_http.py`, `helm_runner.py` in the skill |
| A watcher received zero unread items for Waiting and Handoff. | Blocking the same card produced one. Explicit mentions already have their own notification path. | `internal/store/notification_delivery.go`, `internal/store/agent_work.go` |
| A single low-priority Ready card rejected an urgent start at 0/5 active. Five expired claims still occupied 5/5. | Backlog followed by resume succeeded in the first case. Recovery of existing Active work remained possible in the second. | `internal/store/agent_admission.go`, `agent_admission_query.go`, `active_capacity.go` |
| A simulated receipt insertion failure returned 500 after one card persisted. The identical retry produced a second card. | Normal retries replayed correctly. Agent admission already stores its receipt with the write. | `internal/httpapi/mutation.go`, `internal/store/task_creation.go`, `idempotency.go`, `agent_admission.go` |

Keep the Go service, SQLite, Svelte, the five semantic board states, stable task keys, project access rules and versioned API. Reuse Work, the board, task drawer, Progress, Focus, Intake and the existing bell. No new top-level product area, database replacement, autonomous scheduler, automatic backlog cleanup or external messaging service is required for A–E.

## What using Helm should feel like

### A reviewer comes back after lunch

1. The bell says **Review requested · APP-42**. Opening it loads the latest authorized card in **Work → Needs review**. Opening the same link on a phone or with a keyboard reaches the same action.
2. The reviewer sees what changed, what counts as finished, the remaining checklist, the last actor, and evidence links. Missing evidence is explicit. A plain path stays copyable. A permitted attachment opens through its existing authorized endpoint.
3. **Accept and complete** records the reviewer and closes eligible work. **Request changes** requires feedback, blocks the task and tells the previous agent or assignee. **Return to Ready** permits another worker to pick it up. A bug opens the resolution flow. A dependency or mandatory checklist explains exactly what still needs attention.
4. If the task changed during review, Helm preserves draft feedback and shows the new version. The reviewer consciously rechecks it. A second reviewer sees the recorded outcome. The row disappears from the open queue only after the server confirms it.

### An agent needs a decision

The agent marks **Waiting**, supplies the question, and names the next step. The human can answer without taking the claim. A live worker receives the answer and explicitly acknowledges it by resuming work. If the session has gone away, the answer makes the card recoverable through normal admission. An answer never launches a process. An unanswered question remains visible even after its claim expires.

### An urgent incident arrives

The CLI shows that the project is at 4/5, identifies existing matching work and explains the highest-priority alternative. The agent can start a distinct urgent incident with a recorded reason when only lower-priority alternatives exist. At 5/5, the same request offers safe actions on existing cards and unclaimed capture. It never drops a current worker to make room.

### A self-hoster changes machines

The client shows the selected origin and setting source before a request. A token alone produces an offline configuration error. The setup guide pairs a profile with the intended server, checks identity read-only, then creates a synthetic task in a selected test project. Changing servers does not carry the previous server's credentials or execution authority across.

## A · Bind every credential to an explicit installation

- Resolve an explicit origin for normal commands, auth checks, uploads, downloads, lifecycle hooks and workers. Centralize this in the skill configuration layer. Remove the personal server fallback. Allow HTTPS origins and the existing loopback development exception. Refuse redirects that would forward authorization.
- Keep canonical and legacy keys when they agree. Treat the origin, bearer token and optional Cloudflare pair as one profile. When an override changes the destination, require matching credentials for that destination. Reject ambiguous environment/file combinations before constructing a request. A token-only override requires an explicit matching origin in that override or a deliberate profile selection.
- Keep `config-check` offline even for an incomplete profile. Explain which setting is missing and how to correct it. Show only origin and source category in diagnostics. Never show token values, credential paths, session fences or headers. A broken hook warns once and stays offline. An execution runner that cannot verify authority does not launch.
- Publish explicit setup examples and an upgrade notice with the skill. Existing complete profiles must keep working. Reauthenticate and reacquire an admission when changing profiles. Do not silently edit user credentials. Test a fresh installation, a legacy configuration and an update of the installed skill. Its updater follows public main, so a beta server deployment alone cannot validate distribution.

## B · Commit the response and the work together

For each supported keyed mutation, one database transaction must own the durable side effects and the exact replayable response. This includes dependent rows, counters, history, events, inbox items and any delivery requests caused by that operation.

1. Authenticate, check the current scope, form the existing principal and request identity, and look for an authorized receipt. A replay of an already committed operation must survive later task edits or deletion. Different input under the same key conflicts. A change in authority cannot expose the old payload.
2. On a miss, apply the existing rate and request limits. Acquire the writer and check for the receipt again. Resolve mutable objects, validate the version, membership and execution authority, then perform writes on that same connection.
3. Build the response through transaction-aware reads, including the correct redaction for write-only callers. Store status, body, ETag and Location before the one commit. Wake readers and projectors after commit. A failed response build or receipt insert rolls back the operation. A lost response after commit replays from the receipt.
4. The browser and CLI keep a stable key and identical payload through an ambiguous retry. A changed draft starts a distinct operation. A new key is never an automatic recovery for uncertainty. Preserve feedback and show a reconciliation action after bounded retries. Keep keyless and secret-issuing operations on their documented contracts.

Use the transaction shape already in `Store.AdmitAgentWork`. Extract transaction-aware helpers from stores that commit internally and then call `s.GetTask`. Wrapping those functions in an outer transaction can deadlock or read old state. A process mutex alone cannot survive a crash. Preserve the current receipt schema and matching rules in the first conversion.

Convert task, bug, ticket and project creation first. Inventory every other generic mutation, including preview branches. Classify dedicated admission, file staging, imports and external calls separately. Store an intent or use existing staging and reconciliation when SQLite cannot own the external effect. Preserve original receipt bytes while the replay contract has no expiry. Existing suspected duplicates get a read-only comparison and a human decision.

## Workflow and operations

- [C and D cover human review, lease recovery, urgent admission and capacity](HELM_OVERHAUL_WORKFLOW.md).
- [E and F cover transactional integrity, performance gates, recovery and optional delivery](HELM_OVERHAUL_RELIABILITY.md).
- [The qualification matrix](HELM_OVERHAUL_JOURNEYS.md) lists all 22 journeys and the evidence to retain.

## Release safety

1. **Prepare the evidence.** Document failure scenarios before implementing a slice. Use real compiled-server, CLI, worker and Playwright journeys. Follow [the end-to-end policy](E2E_TESTING.md). Any necessary isolation tests belong before their implementation. Never add unit tests after the behavior they cover.
2. **Expand first.** Use additive, retry-safe migrations. Confirm the next free migration number against both branches. Publish the compatibility build, guarded read/write paths, and a tested rollback target before enabling a new lifecycle, project policy or delivery writer. Distinguish support from activation in discovery. Do not allocate permission based on client version.
3. **Exercise mixed versions.** Run old client with new server, new client with old server, interrupted upgrade, candidate with new writes, retained writer on the same database and roll-forward. Regenerate OpenAPI and TypeScript bindings and update the skill, help, operator runbook and release notes with each contract. Preserve older client expectations when a capability is absent.
4. **Pilot one synthetic beta project.** Record revision, immutable image, skill revision, enabled capabilities, test identities by role and evidence checksums. Verify a recent lane-specific backup before migration. Exercise the failure and recovery path with two independently authenticated people and two separate agent sessions. Demonstrate the legacy held-handoff path and the 15/5 board.
5. **Promote a known revision.** Gitea is authoritative. A green beta push deploys beta. A green main merge deploys production. Use the current [release procedure](RELEASING.md) and verify checks, browser, race, container, deploy receipt, expected revision, image digest and `/readyz`. Check readiness after activation and after any rollback. A mirror run or liveness response alone cannot establish readiness.
6. **Contain a regression.** Stop new submissions or external sends for the affected feature. Preserve the ability to resolve outstanding requests, replay committed results and inspect failed deliveries. Revert to the tested compatible image on current data with the authorization floor intact. If no safe older writer exists, keep the guard active and roll forward. A destructive restore is a separate explicitly authorized incident action with a specific target and a fresh pre-restore snapshot.
7. **Close on evidence.** For each release publish the passed and failed scenarios, remaining exceptions, owner, next review trigger and the tested way back. Review early error rates, queue age, contention and storage after one operating day and again after one week. Resolve a card only against its own acceptance criteria.

## Boundaries and open decisions

| Decision | Recommended starting point | Evidence that would change it |
| --- | --- | --- |
| How long should interactive work remain reserved? | 30 minutes with supervised renewal. Keep 15-minute staleness separate. | Measure long quiet commands and false expiries in beta. Extend deliberately per launcher if authority can be verified. |
| Does review consume a slot? | Yes while the card stays in Active. Show decision load separately. | If review routinely stalls the board, evaluate an explicit separate review limit with admission and rollback tests. |
| Who may override a recommendation? | A permitted agent can explain an urgent start ahead of lower priorities. No sixth slot. | If priority inflation appears, make the exception a project-admin-controlled policy. |
| When should old receipt bodies expire? | Preserve them under the current replay contract. | Measure growth, define a supported retry window and agree on the expired-key response before changing retention. |
| Which external provider should ship? | Validate one opt-in webhook using a local synthetic provider. | Select a different adapter only if its delivery contract, access controls and recovery are stronger for the intended operators. |

The [work packages and acceptance journeys](HELM_OVERHAUL_DELIVERY.md) are the implementation checklist. This plan does not initiate a release, alter production settings or schedule external delivery.
