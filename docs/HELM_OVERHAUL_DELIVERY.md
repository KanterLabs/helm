# Helm overhaul delivery plan

**Proposed work for [the Helm overhaul](HELM_OVERHAUL_PLAN.md) · 18 December 2026**

P01–P36 are local planning IDs. TC keys identify existing Helm work. No new cards, moves, assignments, claims, releases or deployments are implied. The release letters identify independently testable outcomes. The dependency column determines when a package can start.

## How to run the work

- **Allowed agents are Astra, Opus and Fable.** Use these families for every lead, reviewer, tester, follow-up and delegated child. Each result needs a different reviewer from its author. The proposed staffing below can be reassigned within that set. Keep the reviewer independent. Never auto-select a model outside the set.
- **Astra** leads transaction integrity, server lifecycle and release safety. **Opus** leads client behavior, policy and compatibility. **Fable** leads reviewer experience, end-to-end journeys and failure analysis. Each lead owns the tests, documentation and acceptance evidence for their package.
- **First parallel assignments** are P01 to Fable, P02 to Opus and P05 to Astra. Start only the work with available project capacity and authorized sessions. Continue a matching card before opening another. One live session takes one package. An independent review can run when its author hands over the work.
- **Integrate by dependency.** A package may start after its prerequisites pass. A new lifecycle capability stays off until the relevant release gate passes. Give shared transaction helpers, schema migrations, generated contracts and board policy one writer at a time. Agree on payload examples first so the UI and API can progress independently.
- **Finish with evidence.** Each handoff records the revision, intended behavior, exact test command, sanitized artifact and checksum, remaining risk, rollback action and reviewer decision. Work that still needs a human goes to review with one clear question. Do not mark it complete on the strength of a merge alone.

### The first project decision

At planning time TC had 15 active cards against a limit of five. New admission was unavailable. Work already on the board can still be reviewed or resumed where eligible. Review existing work for actual delivery, blockers and ownership. An item moves only with valid evidence and an authorized decision. At the unchanged cap, a new slot first exists at four active cards. Do not change the limit or mark cards done to manufacture room.

The proposed Focus is **Reliable work from request to review**. Its outcome is a verified urgent start, safe retry, actionable handoff, human decision and recovery after interruption. Its finish condition is P32 plus all mandatory journeys. Keep P33–P36 in a separate opt-in follow-up. The existing server-side activity Focus is relevant to liveness evidence but covers a different goal. The bounded Focus review reported partial coverage. Recheck matching work, dependencies, permissions and live claims before scheduling.

| Existing work to reconcile | Use in this plan | Boundary |
| --- | --- | --- |
| TC-154, TC-155 | P02–P04 | Reuse credential and self-hosting work. Separate the urgent destination fix from a full token-management redesign. |
| TC-16, TC-165, TC-167 | P14, P17, P22, P28 | Coordinate existing watches, occurrence handling and bulk delivery. Leave unrelated automation rules separate. |
| TC-166 | P33–P36 | Use its worker ownership, provider and retry criteria for the optional external channel. |
| TC-401–TC-410 | P09–P11, P19–P26 | Preserve the delivered admission, independent-session and placement guarantees. Verify the remaining TC-405 beta evidence against the later rollout before scheduling anything twice. |
| TC-118, TC-119, TC-163 | P29–P32 | Reuse existing metrics and isolated restore work. Check off-host coverage before proposing another backup service. |
| TC-113, TC-335, TC-336 | P11, P18, P31 | Preserve human membership, credential ceilings and the minimum authorization-compatible rollback build. |

## A. Trusted setup

**Ship separately.** Missing origins should fail safely even if no server change has shipped. Main touchpoints are the installed skill, `helm_config.py`, `helm_http.py`, `helm_attachment_transport.py`, `helm_hook.py`, `helm_runner.py`, startup help and self-hosting instructions.

| ID | Deliverable | Lead | Review | Needs | Acceptance evidence |
| --- | --- | --- | --- | --- | --- |
| P01 | Map consumers and freeze the baseline | Fable | Astra | — | Record the main and beta revisions, current migrations, old and new client combinations, access roles, active counts and the five red journeys. Save a sanitized baseline manifest. |
| P02 | Bind credentials to an explicit origin | Opus | Fable | — | First capture the offline failure. Then prove zero connection attempts for missing, conflicting and cross-profile settings across the CLI, hooks, attachments and worker. Preserve valid legacy and loopback profiles. |
| P03 | Make installation and profile changes understandable | Fable | Opus | P02 | Fresh and upgraded self-hosters can select a server, inspect the configuration offline, check identity read-only and switch profiles without carrying over a claim. Capture the sanitized setup transcript. |
| P04 | Release the client protection | Astra | Opus | P01, P03 | Rehearse installing and updating a complete skill against old and current servers. Confirm the published source and installed revision match and a disabled integration stays quiet. Keep a known-safe client rollback package. |

**Gate A.** Verify J01 and J02 in a clean home directory and in an upgraded profile. Any credential-bearing attempt at an unintended origin stops distribution. A broken beta must not require restoring an unsafe default.

## B. Safe creation

**Ship separately.** Use the code in `internal/httpapi/mutation.go`, `internal/store/store_transactions.go`, `task_creation.go`, `task_reads.go`, `agent_admission.go` and `web/src/app/creation.ts`. Treat stable replay, authorization and human draft recovery as one contract.

| ID | Deliverable | Lead | Review | Needs | Acceptance evidence |
| --- | --- | --- | --- | --- | --- |
| P05 | Reproduce interrupted writes | Astra | Opus | — | Use the real create route and an isolated failure at receipt insertion. Keep response pairs and counts. Cover a dropped reply, restart, simultaneous callers, changed input and normal replay. |
| P06 | Add a single-transaction write and replay path | Astra | Fable | P01, P05 | Classify keyed handlers. Show one writer connection, replay recheck, in-transaction response construction, one commit and post-commit wakeup. A failed receipt leaves no domain changes. |
| P07 | Convert high-risk create operations | Opus | Astra | P06 | Task, bug, ticket and project creation survive the failure matrix with correct numbering, children, labels, comments, checklist, headers and redacted responses. Include the shared intake path. |
| P08 | Reconcile browser and CLI creation | Fable | Opus | P07 | A lost response preserves the same key, returns one card and retains any later draft edits. A changed request conflicts. Record CLI responses and a browser trace through retry and reload. |

**Gate B.** J03–J05 pass for each converted create family. Preserve the existing v1 response contract and old receipts. Do not widen automatic retries on routes whose atomicity is unproven.

## C. Actionable review

**Ship a compatible reader and guard before enabling transfer.** Start with `internal/db/migrations/045_agent_admission.sql`, the admission, claims, progress, review, insights and notification stores, the OpenAPI task paths, and the Svelte Work surfaces. Update the CLI, lifecycle hook and help together.

| ID | Deliverable | Lead | Review | Needs | Acceptance evidence |
| --- | --- | --- | --- | --- | --- |
| P09 | Define the work and review contract | Fable | Opus | P01 | Capture separate agent, member and administrator journeys. Agree on versioned request, decision and action payloads, work status precedence, conflicts, redaction and interaction text before coding. |
| P10 | Store open requests and guard all claim paths | Astra | Opus | P06, P09 | Add a retry-safe schema and server status projection. Verify one open request, stable history, and consistent eligibility across claim, admission, moves, bulk, column changes, restoration, transfer and Focus. |
| P11 | Provide a safe legacy recovery build | Opus | Fable | P10 | Held legacy handoffs are discoverable. Prove holder release, a reasoned administrator intervention and a conflicting newer claim. Retain a rollback image that can read, protect and resolve pending requests. |
| P12 | Transfer work atomically | Astra | Opus | P11 | Review and continuation submissions commit evidence, progress, request, session termination and receipt together. Replayed success is readable after release. The old session cannot write. |
| P13 | Resolve reviews and questions | Opus | Astra | P12 | Authorize answers, acceptance, request changes, continuation, cancellation and explicit return. Race two reviewers and a changed task. Show one recorded decision and preserve bug, checklist and dependency requirements. |
| P14 | Create durable work notifications | Astra | Fable | P12, P13 | Persist direct and watched alerts with the causing writes. Cover repeated progress, overlapping recipients, muted preferences, revoked access, missing recipients and repeated genuine requests. |
| P15 | Teach installed agents to transfer and resume | Opus | Fable | P02, P12 | Update submission intent, capability negotiation, local recovery, stop handling and explicit continuation. Kill the CLI after server commit and recover the receipt without reclaiming work. Exercise a legacy server. |
| P16 | Rebuild the review interaction | Fable | Astra | P13 | A separate project member opens a deep link, reviews evidence, accepts or sends feedback and sees the recorded result. Preserve drafts on conflict and restore keyboard focus on desktop and phone. |
| P17 | Reconcile board, Work, bell and history | Fable | Opus | P14, P16 | One row per request with consistent reasons across filters. An answer or decision propagates after reconnect. Historical estimates remain labelled and recorded decisions identify the reviewer. |
| P18 | Prove the mixed-version human handoff | Opus | Astra | P04, P08, P15, P17 | Pass the current and legacy journeys with different actors, clean install, upgrade, rollback and roll-forward. Attach the reviewer recording, response sequence and invariant checks. |

**Gate C.** J06–J12 pass. P11 is independently deployable for held claims. Before enabling the new writer, prove the rollback image protects an unresolved request created by the candidate. The original agent may be offline throughout the decision. A fresh worker can take a continuation exactly once.

## D. Recovery and priority

**Keep claim recovery independent from the board count.** Update `active_capacity.go`, the admission query and session helpers, `release_queue.go`, all task placement paths, project settings, the skill and the controlled worker. Verify the same policy through keyboard, drag, API, bulk and import.

| ID | Deliverable | Lead | Review | Needs | Acceptance evidence |
| --- | --- | --- | --- | --- | --- |
| P19 | Define short-lease behavior and race fixtures | Astra | Fable | P09, P10 | Exercise server time, simultaneous renew and transfer, missed check-ins, explicit durations and a paused client. Confirm the server accepts older requests without silently cutting live claims short. |
| P20 | Renew from a verified interactive session | Opus | Astra | P15, P19 | Use the proposed default and renewal window. Serialize renewal with updates. Prove a heartbeat alone cannot renew, change the version or count as progress. Waiting and handoff stop automatic renewal. |
| P21 | Verify controlled worker shutdown | Astra | Opus | P20 | Capture permission loss, lease loss, network loss, launcher exit and a second session. The controlled process stops within its permit contract. Document enforcement boundaries for other launchers. |
| P22 | Reconcile unanswered and expired work | Fable | Astra | P14, P19 | Emit at most one reminder per expiry, skip renewed claims, preserve unanswered questions and make recovery visible without a new event. Prove bounded scans eventually reach the last project. |
| P23 | Make agent selection and admission agree | Opus | Fable | P11 | Use the same eligibility reasons and priority comparison for selection and guarded admission. Test urgent starts, reasons, unrelated low priority work, duplicate titles, explicit resume and two-step creation. |
| P24 | Apply one capacity policy everywhere | Astra | Opus | P23 | Version project limits and audit changes. Verify counts and deltas on all placement paths, including restoring projects, imports and multiple active columns. Preserve above-limit boards and race the last slot. |
| P25 | Give people and agents a recovery path | Fable | Opus | P16, P24 | Render accurate free slots, ownership, exits needed and scoped next actions in the board, drawer, Progress and CLI. Preview a selected recovery on a 15/5 fixture and reject a stale selection. |
| P26 | Pilot the complete execution loop | Opus | Fable | P18, P21, P22, P25 | Follow an urgent task from admission to interruption, takeover, handoff, decision and completion. Prove eligibility parity with Focus and record how an old client handles the capability change. |

**Gate D.** J13–J17 pass. Activate shorter leases for verified launchers first. Enable priority policy separately. Enable configurable capacity only with a compatible retained writer. Never auto-edit an over-limit board during migration or rollback.

## E. Durable operation

**Run this work alongside C and D.** Reuse the transaction inventory, existing readiness checks, private metrics, transfer and attachment tools, and the verified backup and deployment path. Keep external calls out of the database transaction.

| ID | Deliverable | Lead | Review | Needs | Acceptance evidence |
| --- | --- | --- | --- | --- | --- |
| P27 | Extend replay guarantees to single-task writes | Astra | Opus | P07, P13 | Cover comments, changes, assignment, progress, lifecycle, bug operations, dependency and checklist mutations. A retry after deletion returns the original authorized response. Confirm no repeat inbox or history item. |
| P28 | Close the remaining mutation inventory | Opus | Astra | P27, P14 | Classify and prove bulk, import, attachment, administration and preview behavior. Verify partial bulk results, staged-object recovery, import counts, original headers and secret-issuing exclusions. |
| P29 | Measure pressure and explain failures | Fable | Astra | P05 | Test page limits across pooled and reconnected SQLite handles. Classify busy, full and unknown storage. Capture scrubbed metrics, readiness decisions, browser recovery and CLI retry limits. |
| P30 | Rehearse backup and isolated recovery | Astra | Fable | P29 | Validate a populated backup, original attachments, runtime archives, checksums, foreign keys, stable IDs and grants. Report off-host coverage and measured recovery time without touching live data. |
| P31 | Qualify the integrated release and rollback | Opus | Astra | P26, P28, P30 | Run three warmed performance comparisons, a populated upgrade, candidate writes, retained-image writes and re-upgrade. Compare replay, authorization, counters, request state and recovery artifacts. |
| P32 | Verify the core release and prepare Focus sign-off | Fable | Opus | P31 | Collect the exact beta and production evidence when release is authorized. Confirm the five original failures are fixed, check adoption after one day and one week and reconcile each matching card against its own criteria. |

**Gate E.** J01–J20 pass on the integrated candidate. No unexplained route gaps, lost writes, unsafe rollback, unexpected recipients or silent recovery failures. Keep the core open if only beta evidence exists. Focus completion remains an explicit action.

## F. Optional external alerts

**Independent opt-in pilot.** Reuse the in-app occurrence and permissions from C. Coordinate with TC-166. Keep the external channel off by default. The core release has no dependency on this track.

| ID | Deliverable | Lead | Review | Needs | Acceptance evidence |
| --- | --- | --- | --- | --- | --- |
| P33 | Define subscription and destination rules | Opus | Fable | P17 | Record consent, allowed operator destinations, minimal payload, mute behavior, current-access checks, provider idempotency and an offline fixture. Demonstrate that no subscription means no sends. |
| P34 | Implement durable delivery ownership | Astra | Opus | P29, P33 | Commit delivery intent locally. Exercise competing workers, owner loss, bounded retry, provider outage and uncertain success. No provider call holds a SQLite writer lock. |
| P35 | Provide delivery controls and diagnostics | Fable | Astra | P34 | Show pending, failed, suppressed and uncertain outcomes. Demonstrate disable, authorized retry, revoked membership, a resolved request, and a phone deep link through the real session gate. |
| P36 | Qualify an opt-in provider | Opus | Fable | P35, P18 | Demonstrate outage and recovery against a synthetic provider and inspect redacted evidence. Record provider limits, cancellation behavior and an operator rollback drill before any authorized live pilot. |

**Gate F.** J21 and J22 pass. Only a configured and authorized pilot may send externally. Keep the feature off if the provider cannot support the promised delivery behavior.

## Acceptance journeys

See [J01–J22, existing harnesses and the evidence checklist](HELM_OVERHAUL_JOURNEYS.md).
