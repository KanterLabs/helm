# Release acceptance and evidence

Part of the [Helm overhaul delivery plan](HELM_OVERHAUL_DELIVERY.md).

## Acceptance journeys

Document the failing outcome and preserve the baseline before the corresponding implementation. Each journey below uses a real process boundary. Start with disposable data and dedicated synthetic identities. A proof must include the tested revision, fixture, command, exit status, before and after observations, and a checksum. Keep credentials, raw session data, user content and private account material out of artifacts.

| ID | Exercise | Pass condition and retained evidence |
| --- | --- | --- |
| J01 | CLI, startup hook, worker and attachment client with no URL, a mismatched profile or a redirect | Stop before sending an unintended authenticated request. Retain origin classification and attempt counts only. |
| J02 | Fresh installation, legacy profile, profile switch, upgrade and safe client rollback | The configured origin alone is contacted. No old authority follows the switch. Save sanitized configuration and identity-check transcripts. |
| J03 | Inject failure after each domain write, during response construction and before receipt commit | The failed operation leaves zero tasks, dependent effects or receipts. Same-key retry creates one. Save HTTP statuses, key equality and row deltas. |
| J04 | Race two callers, drop a reply after commit, terminate and restart, replay after deletion | One set of effects. Identical authorized status, body, ETag and Location on replay. Retain response comparisons and row counts. |
| J05 | Change payload, project grant, token, or visibility between attempts. Edit a browser draft during a failed create. | Mismatched input conflicts. No private replay across authority changes. Unrelated drafts survive. Save a response matrix and sanitized browser capture. |
| J06 | Admit an agent, add evidence, request review, stop the worker, sign in as a different authorized member | The human can act immediately. No live old claim or second generic pickup. Save the two-role trace and admission response summary. |
| J07 | Drop a handoff reply, replay the submission and try an old-session write. Separately request a continuation. | Exactly one submission and receipt. Old authority fails. Exactly one eligible session can resume the continuation with fresh authority. Save counts and status codes. |
| J08 | Ask a question. Answer before expiry and after expiry. Race answer with a second responder. | The question remains discoverable, answer and takeover are separate and only one answer resolves the occurrence. Save the event sequence. |
| J09 | Exercise acceptance, request changes, Ready return, bug resolution, missing checklist and unmet dependency | Guards match the ordinary lifecycle. Acceptance identifies the reviewer. Feedback and block commit together. Capture task state before and after each action. |
| J10 | Race two reviewers, an edited task, a membership change and a bulk move | One authorized outcome, no stale acceptance, no bypass and no lost feedback. Record the conflict and a retained-draft screenshot. |
| J11 | Overlap recipient, assignee and watcher. Repeat a pulse, mute, revoke, reconnect and request review again. | One eligible alert per occurrence, zero on repetition, another on a new request and none after revocation. Save inbox deltas and queue counts. |
| J12 | Exercise old CLI on new server, new CLI on old server, held handoff, legacy explicit release and administrator recovery | No startup eviction. A current claim survives an outdated intervention. Verify review controls on phone and keyboard with independent roles. Retain the compatibility table and screenshots. |
| J13 | Run a long command, renew, suspend heartbeats, expire, revoke and race a second session | Heartbeats leave the lease alone. Renewals retain the correct version. Expired authority cannot write. Record server times, statuses and process shutdown evidence. |
| J14 | Hold a question across expiry and run a bounded sweep across busy and quiet projects | One event per actual expiry, no false expiry on renewal, no missing last page, and no unjustified move. Retain occurrence counts and scan cursors. |
| J15 | At 0/5 request urgent work against lower, equal and higher priorities. Repeat through Backlog and through a saved card. | A reasoned urgent start ahead of only lower priorities succeeds. Duplicate, owner and prerequisite rules hold. Record reason codes and selection parity. |
| J16 | Test 4/5, 5/5, 7/5 and 15/5. Race contenders for one slot. Change the project limit during a move. | Never exceed the current limit by adding work. Retain existing cards. At 15/5 show eleven exits to open a slot. Save counts, versions and preview results. |
| J17 | Repeat placement through API, filtered board, drag, keyboard, bulk, import, restore, triage and Focus | Counts agree despite page limits. No unconfirmed card moves. Existing recovery remains possible when full. Retain the path matrix and mobile capture. |
| J18 | Exercise remaining writes with faults, contention, a full disposable database, restart and interrupted file linkage | No repeated subset or missing file. Pressure and retry instructions match the cause. Save the route inventory, readiness responses and redacted metrics. |
| J19 | Compare the main baseline and candidate on identical populated data, with the stream connected and disconnected | Meet the performance and visibility targets in the plan. Save sample sizes, warmed percentiles, polling counts, query counts and relevant settings. |
| J20 | Verify a backup, restore to a fresh location, upgrade, write, roll back the image, write again and re-upgrade | Preserve IDs, grants, relationships, history, requests, original files, receipts and both writes. Retain integrity and manifest checks plus exact image receipts. |
| J21 | Compete for delivery, interrupt after provider acceptance, exhaust retries and restart | Only one current lease. Reuse a provider key or record uncertainty. Cap attempts at five. Save a synthetic delivery ledger and evidence that the inbox still works. |
| J22 | Opt out, revoke project access, resolve a request, disable the channel and reopen a permitted link | No new sends after the worker observes suppression. No private content in payloads. Link access is checked again. Save counts and the operator recovery sequence. |

### Existing harnesses to extend on main

- Use `test/e2e/agent_admission_fixture.py`, `agent_admission_journeys.py` and `agent-admission-cli.py` for isolated server, CLI, recovery and final-slot races. Exercise the actual controlled-worker harness separately.
- Start browser work with `creation-safety.spec.ts`, `workspace-roadmap.spec.ts`, `workspace-agent-history.spec.ts`, `work-in-progress-capacity.spec.ts`, `notifications.spec.ts` and `membership-sessions.spec.ts` under `web/e2e`. Include real local membership sessions in addition to development-mode fixtures.
- Use the existing Focus and neglect fixtures for activity history and scale. Check that a heartbeat, renewal or retry does not become meaningful work. Reuse the attachment backup, migration, release and authorization recovery fixtures. Verify evidence integrity using the existing end-to-end supervisor.
- Keep the prior synthetic results as a baseline. Some baseline checks assert the old refusal to demonstrate the failure. Write the desired end-to-end expectations before changing that behavior. Keep the baseline reproduction separate from the release verdict.

### Definition of done

A work package is reviewable when the real user journey passes, its evidence is sanitized and the operator knows how to recover. A release is ready when its named journeys, compatibility checks and deployment safeguards pass on the same candidate. A production milestone is complete only with the actual release receipt, healthy revision, rollback evidence and a recorded human decision where required.
