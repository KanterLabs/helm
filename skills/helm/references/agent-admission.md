# Agent work admission

On supporting Helm servers, `start` and `resume` each admit one task in a
single server mutation. Each session can hold one active assignment. Independent
sessions using the same agent credentials can claim different cards in the
same project. They share the project's Active limit, initially five. Only the session
that claimed a card can update, release or finish that assignment. Keep each
session's ID stable and follow a denial's guidance before retrying. A denied
`start` leaves no task to clean up.

## Find and admit work

Run `select-next --project TC` to read the project's highest-ranked eligible
task, or use `resume --task TC-1` for the task in the current assignment.
Selection is advisory. A subsequent `resume` checks eligibility again and
takes the slot atomically. If the result has `"task": null`, inspect its
reason and the project before proposing new work. When Helm returns a
capacity or ownership conflict, continue work already admitted to this
session or leave a durable handoff before switching.

For a new task, `start --goal` supplies the default finish condition and the
first `--step` supplies the default next action. Helm preserves the goal and
the full list of checkpoints on the card. You can override admission details
with `--next-action` and `--finish-condition`, and you must supply
`--next-action` when there are no checkpoints. For an existing task, `resume`
uses saved admission details when available. It can also use the first
unchecked criterion or checkpoint and a recognized `Goal` in the card
description. Supply either missing field explicitly. Use a concrete action
and a condition you can verify.

```sh
python3 scripts/helm.py select-next --project TC
python3 scripts/helm.py resume --task TC-1 \
  --next-action "Run the isolated upgrade test" \
  --finish-condition "The upgraded fixture preserves every task and event" \
  --operation-id "stable-session-local-id"
```

## Urgent work and full boards

Inspect `capacity.free_slots`, `capacity.exits_needed`, the top recommendation
and its alternatives. A 15/5 project needs eleven exits to admit one new card.
An expired claim leaves the card in Active. Recover eligible Active work or
capture unrelated work with `backlog`. A full board never authorizes takeover.

If the server advertises `agent_priority_v2`, an urgent incident may pass
lower-priority alternatives with an audited explanation.

```sh
python3 scripts/helm.py start --project TC --title "Restore order processing" \
  --priority urgent --priority-reason "Checkout is unavailable" \
  --goal "A synthetic order succeeds" --step "Verify the failing checkout"
```

The same `--priority-reason` applies to an urgent Backlog entry on `resume`.
Equal-priority work, ownership, duplicate titles, unresolved decisions and
project limits still apply. Reason text belongs in the project audit trail.
Exclude sensitive details. Older servers reject the option locally.

## Submission, Waiting and resumption

For a human decision, name the evidence to inspect. For unfinished work, ask
a fresh worker to continue from an explicit next step. The default intent is
review. With `agent_workflow_v2` enabled, either request ends the current claim
without moving the task. The admission supplies missing `--next` and
`--finish-condition` fields. Supply both for work that predates admission.
An optional `--reviewer-id` routes review to a project member.

```sh
python3 scripts/helm.py progress --task TC-1 --state handoff --intent review \
  --message "The synthetic migration passed" --next "Review the fixture report" \
  --finish-condition "All fixture counts match"
python3 scripts/helm.py progress --task TC-2 --state handoff --intent continuation \
  --message "The fixture is ready" --next "Exercise the upgrade" \
  --finish-condition "The upgrade preserves the synthetic records"
```

Once transferred, stop work. A reviewer acts on the open request. A worker
can use `resume --task TC-2` for a continuation. A pending review requires an
explicit decision first. If a reply is lost, repeat the identical command and
operation ID from the same profile and session. The stored submission receipt
confirms the transfer. It never restores authority. For legacy servers, omit
intent, reviewer and finish options, inspect `release_required`, then run
`release --task TC-1` separately when indicated.

Use `progress --state waiting --message "Which fixture should I use?" --next
"Apply the response"` with a task key to request an answer. Automatic renewal
pauses. On receiving an answer, explicitly publish Working while still
authorized, or seek fresh admission after expiry. To mute work-request alerts
without changing eligibility, use `notifications preferences --work-requests
false` on a supporting server.

## Keep the session and operation IDs stable

Codex gets a local session identifier automatically. Outside Codex, export
`HELM_AGENT_SESSION_ID` with a unique, stable value for the work session.
Use the same ID and Helm credential for admission, progress, heartbeat,
renewal, release, completion and blocking. Keep the local state directory
available throughout the session. The CLI stores the original admission fence
in private local state and sends it on subsequent lifecycle requests. A new
run must use a new session ID. A released or expired admission no longer
authorizes changes.

Interactive `start` and `resume` default to 1,800 seconds. The accepted
`--lease-seconds` range remains 30 to 604,800. Supply a suitable duration for
a single long command when no verified activity signal is available.
Controlled Docker jobs use the independent [worker permit](worker-runner.md).

When retrying a request after a lost response, reuse its `--operation-id`
and the same input. A new logical mutation needs a fresh operation ID. A
replayed start or resume receipt must still match the live admission before
the CLI reports success. For Backlog creation, a server advertising
`atomic_task_creation` permits bounded retries of the same payload with the
same key. A changed draft requires a new operation. Check existing work first
if an earlier client or server lost the reply. If the server reports that the fence has ended, stop and obtain
fresh admission before returning to work.

## Server compatibility

The CLI reads `/api/v1` before starting or resuming. The current versioned
API advertises `agent_work_admission: true` when it supports admission.
An older Helm v1 server that omits the capability uses the original
create/claim or claim/activate sequence. `select-next` requires the new API.
Set `HELM_REQUIRE_AGENT_ADMISSION=1` in environments where admission is
required to disable legacy compatibility, including during rollout or
rollback. If the advertised admission endpoint denies a request or cannot
verify the fence, the CLI stops with that error.
