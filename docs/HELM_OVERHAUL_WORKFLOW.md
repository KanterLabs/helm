# Review, recovery and priority

Part of the [Helm overhaul plan](HELM_OVERHAUL_PLAN.md).

## C · Give the reviewer an actionable handoff

### One definition of who acts next

Keep board placement, assignment, claim, progress and review separate. The assignee remains accountable. A claim grants temporary execution authority. A progress snapshot describes what the worker reported. An open review or question says who needs to act. Only a move into or out of an Active column changes the project's active count.

Return a derived `work_status` with a primary reason, additional facts, server time, deadline, responsible actor when visible and permitted actions. Board, drawer, Work, Progress, search, Focus and CLI consume the same rules. A button is a hint. The server rechecks the current actor, task version, claim, question or review and dependencies under the write lock.

| State or condition | Who can act | What happens to the claim | What the reviewer sees |
| --- | --- | --- | --- |
| Working or verifying | Current worker | Live, renewable | Progress and next check. Verification alone does not demand a human. |
| Waiting for an answer | Eligible human answers. Original worker can acknowledge while authorized. | Existing lease runs to its deadline. No silent renewal. | Question, owner, age, answer action and expiry. |
| Waiting after expiry | Eligible human answers or explicitly redirects | None. Automatic selection skips the unanswered question. | Decision still needed. No implication that the worker is running. |
| Review requested | Authorized reviewer decides | Agent releases it in the submission transaction | Evidence and decision actions immediately. No generic pickup. |
| Continuation requested | Eligible worker resumes the saved next step | None until a fresh admission | Next action, finish condition and previous worker. No acceptance implied. |
| Quiet for 15 minutes with a live claim | Holder resumes, or an authorized administrator intervenes | Remains valid until expiry or an audited intervention | Last check-in and exact recovery time. |
| Expired or never claimed in Active | Eligible worker resumes if no unresolved review, question or blocker | New claim and new session authority on resume | Recover, assign or move. Expiry alone leaves the card in place. |
| Blocked or unmet prerequisite | Resolve the blocker or inspect the prerequisite | Explicit Block clears the claim. A dependency alone follows existing lifecycle rules. | Blocker, responsible person and link to the prerequisite. |
| Completed, archived or deleted | Existing authorized lifecycle actions only | No active execution | History survives. No open review or reminder. |

Show one queue row per card. A blocker takes precedence over a question, review, abandoned claim or other stale report. Preserve all applicable filters and the pending request underneath. Unblocking reveals any still-open request. Human work without a claim stays visible as assigned work. It must never be labelled a crashed agent.

### Submission, review and recovery

- Advertise workflow capabilities alongside `agent_work_admission`. Use a proposed `POST /tasks/{task}/handoff` with an explicit intent of review or continuation. Require the current worker's session and fence when bound, the exact version, an operation key, summary, next action and finish condition. Reuse existing evidence, checkpoints and attachment references. Make the intent visible before submission.
- Store the progress history, one readable activity entry, submission ID, evidence snapshot, actor, request status, claim release, event, eligible inbox items and retry receipt atomically. Clearing the claim ends the session binding through migration 045. The old worker must stop. A lost reply can replay the same receipt after claim release. The receipt never grants permission to execute.
- A review submission remains in its existing Active column and skips generic claim, automatic selection, ordinary resume and Focus pickup. A continuation explicitly allows a fresh eligible admission. A reviewer can turn a pending review into a continuation with a reason. Preserve assignment. If the assignee makes continuation impossible, explain it and offer authorized reassignment.
- The first Waiting progress update opens a question in the same transaction. Later updates to that question retain its identity. A genuine second question gets a new ID after the first is answered or explicitly withdrawn. The first successful admission for a continuation records who took it and closes that request. No automatic trigger starts a worker.
- Add versioned review and answer actions keyed by both task and request ID. Permit human project members with the required existing mutation rights. Viewing a request, receiving an alert or being assigned as reviewer never grants new rights. A closed request or changed version returns a conflict with a safe refresh path. An answer records a comment and notifies the original worker, without manufacturing a claim.
- Acceptance checks the latest evidence, prerequisite state, checklist policy and bug resolution in the same transaction. Changes requested requires nonblank feedback and uses the existing Block transition. Return to Ready and Backlog are explicit guarded moves. Resolve an outstanding review only with a recorded decision or a specified cancellation such as deletion. Prevent drag, bulk, shortcuts, imports and old clients from quietly bypassing an open request.
- Use an additive request table with one unresolved request per task, stable IDs, kind, originator, routing, submitted version, timestamps, resolution, responder and event references. Store evidence by authorized references. A resubmission creates a new occurrence. Preserve the historical progress stream and names. Count accepted reviews from decisions. Label historical estimates separately from recorded acceptance.
- Provide an administrator recovery action for a stuck live claim. Show the last check-in, current holder, review evidence and consequences. Require a reason, current version and the expected claim generation. Compare and end just that claim, stop the old worker, notify the owner and record the event. No force-completion, silent takeover by a second session, or permission for ordinary viewers to revoke work.

### Compatibility comes before activation

Ship the additive storage, read paths, guarded mutation paths and an explicit legacy recovery interface in a compatibility release first. Prove a retained build can protect pending decisions and resolve them on the same database before enabling new submissions. An older writer unaware of these protections is ineligible while requests can exist.

Keep v1 progress labels and the legacy explicit release sequence working. On a capable server the updated skill routes `progress --state handoff` through atomic submission, defaulting to review, and offers explicit continuation. With an old server, report the actual claim state and the separate release step. A partial legacy operation is recoverable, never reported as a transferred claim. Update hook recovery, stop handling, local session cleanup and worker termination alongside the command.

Existing seven-day claims keep their deadlines. Surface old handoffs with a held claim in a recovery list. Allow holder release or authorized, audited intervention and explicit conversion to review or continuation. Never infer surrender from an old pulse. Repeated human-authored progress and legacy progress followed by release must remain valid. Reconcile older releases, archival, restoration and imported history without inventing live claims or sending a historical flood of notifications.

### Make the inbox a reliable route to work

- Notify on entering Waiting, submitting a review or continuation, answering, requesting changes and resolving a review. Route first to an eligible explicit recipient, then a relevant assignee or prior worker, then eligible task and project watchers. Exclude the author and deduplicate overlapping recipients. If no eligible recipient exists, put the request in the project's unassigned review queue and tell the sender.
- A new work-request preference controls the durable inbox category. Muting alerts leaves the review queue intact. Use the current bounded fan-out, direct recipients first. Make backlog or truncation observable. A progress edit, heartbeat, repeated state, reconnect or retry cannot create another alert for the same occurrence. A later genuine request can.
- Keep notification rows, task transitions and occurrence IDs in one commit. Reading a notification does not approve anything. Revalidate access before displaying content or following a link. Deleted, revoked and archived targets fail safely. Review count, bell and recap reconcile after reconnect, polling fallback, opening on a second device and account change.
- Keep the board compact. Show one next action, owner and deadline. The drawer holds the full record. On phones put the decision and evidence within one scrollable view, preserve drafts, announce the result and restore focus. Support keyboard-only operation, readable timestamps, non-color status labels and reduced motion.

## D · Recover abandoned work and honor real priorities

### Lease policy

Proposed beta defaults for **new interactive sessions** are a 30-minute lease, a stale indicator after 15 minutes without a check-in and renewal when 10 minutes remain. Keep absolute expiry on the server clock. Long-running work may explicitly choose another permitted duration. Preserve the Docker worker's short run-specific lease, independent permit timeout and stop-on-loss behavior.

1. Renew only for an identified live session in Working or Verifying. Use the existing version-checked renewal action with a stable operation key. A heartbeat remains a lightweight liveness update. It cannot extend a lease, change the version, post an activity comment or count as meaningful project progress.
2. Serialize renewal with updates from that session. Refresh the version after renewal. On conflict re-read once, verify the same claim and session and reconcile the draft. Never retry a stale write under another owner's authority. Do not renew on historical hook replay, suspended work, Waiting, handoff or terminal states.
3. A runner with a verified activity signal can renew during a long command. A launcher with no such signal must use a suitable explicit duration or stop for revalidation. Warn before expiry. On loss of authority, stop controlled execution and require fresh admission. Interactive hooks cannot guarantee termination of arbitrary external processes.
4. Expiry takes effect at read and write time, independent of a background job. A bounded reconciler records the expiry once per claim generation, checks the latest deadline before emitting a reminder and makes forward progress past busy projects. Renewing or replacing the claim invalidates old work in the queue.
5. Test races between renewal, expiry, handoff, revocation, completion and a second session of the same agent. Respect independent sessions, one current admission per authorized session and exclusive ownership of each card. No takeover based only on sharing an agent name or token.

### Admission and capacity policy

One server policy answers eligibility, selection and admission. Recommendations are advisory. A start or resume rechecks the decision under the writer lock. Use this order for a new request.

| Check | Outcome |
| --- | --- |
| Missing grant, archived target, frozen Focus, owner conflict, unmet prerequisite or pending human decision | Refuse with a precise reason and only the options that actor may see. Never auto-switch to another assignment. |
| Existing live session or a duplicate of the proposed work | Return the current authorized task or matching keys. Replaying the original operation returns its receipt. |
| Explicit existing task | Allow eligible recovery in Active without a new slot. Entering Active from Ready or Backlog charges one slot. Recheck blockers and ownership. |
| No free slot for a positive change | Return count, limit, exits needed and safe recovery options. Keep unclaimed capture available. |
| Fresh urgent request with a reason and only lower-priority alternatives | Admit once under the normal limit. Record why the recommendation was passed over. Equal or higher priority, owned unfinished work and duplicate checks still apply. |
| Ordinary new request with eligible alternatives | Show eligible work and the reason for the recommendation. Support deliberately selecting a different existing task without changing the requested goal. |

Apply the priority rule to agent-driven entry from Backlog too. A two-step creation must not silently avoid a restriction on the same request. Preserve explicit human placement and existing Ready assignments. Rank actionable owned work first, then priority, recovery of existing work, then stable task number. Explain when a prerequisite unlocks urgent work. Do not silently rewrite priorities.

Keep the default of five active cards per project. Offer a versioned administrator setting for a positive project limit, with a preview, reason and audit entry. Reducing a limit never evicts existing work. Until every supported writer understands the setting, leave the default in force. Use one count across creation, bulk and keyboard moves, drag, restore, import, triage, column changes, claims, project health and CLI. Count all active-semantic columns, independent of filters and pagination.

**Over-capacity example.** At 15/5, ten exits bring the board back to its limit and eleven open one slot. Show the count, how many cards are awaiting a decision, and which have an expired or missing claim. Offer a preview of individually authorized moves, grouped by owner and reason. Recheck versions before applying an explicit selection. Keep active takeovers, in-column reorders and exits available. A lapsed claim changes who can work on a card. It never moves the card automatically.
