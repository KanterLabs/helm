# Using the Helm workspace

## Start with Work

- **Mine** shows tasks you own through assignment or a current claim. **Agents** groups unfinished tasks by their latest update. A check-in becomes stale after 15 minutes. The Handoff filter still finds an old handoff, and Stale finds the same task by age. In All, its card appears once.
- **Needs review** collects handoffs, decisions, verification, stale reports, explicitly blocked tasks and active tasks without a current claim. Filter by project or reason. Review the next action, completion condition, checklist and evidence before accepting. **Request changes** requires feedback, adds a comment, moves the task to Blocked and releases its claim in one operation. **Move task** uses the guarded board move to Ready or Backlog. Release your own claim first. A task moved back after its last report leaves review until it needs attention again.
- **Since you were away** shows the most recent relevant change per task since you last chose **Mark all reviewed**. It includes human comments and task, bug, checklist, dependency and progress changes. It omits claim renewals. If there are more than 100 changed tasks, Helm asks before marking changes outside the displayed list reviewed. **Show recent history** displays recent events without erasing the saved marker.

## Capture and find work

Choose **New task** on a board. A Feature, Fix a regression or Review and handoff template adds editable instructions, acceptance criteria and checklist items. To reuse your own wording, expand **Checklist and saved templates**, give the template a name and select **Save template**. Templates store the description and checklist only. Creation commits the task and its open checklist together. A rejected item rolls the whole creation back.

Search the assignee picker by name. Use the arrow keys and Enter to select, or Escape to leave the current assignment unchanged. The picker shows enabled people and agents eligible for the chosen project. The explicit-ID API retains its existing cross-project assignment behavior. An assignment grants no access.

Press **Ctrl+K** or **Cmd+K** to open search. Exact task keys rank first. Enter opens the task. **Ctrl+Enter** or **Cmd+Enter** loads actions for the selected task using its latest version. You can assign it, claim or release it, move it or complete it. Bugs still require a resolution in task details. Search for “Filter handoffs”, “Filter waiting tasks”, “Filter stale updates” or “Clear board filters” to change the board.

## Choose a view

- **Board**, **List** and **Activity** share a project. Board and List use the same filters and page limits. Load more within a column to include older cards. The loaded count describes the visible pages. Capacity comes from the project, independent of filters.
- **Intake** shows incoming tickets and bugs once each, including when one task is both. **Needs triage** drives the navigation badge. **All incoming**, **Issues** and **Tickets** open the broader queues. Existing issue, ticket, project, timeline and roadmap links still work.
- **Progress** shows project health, capacity, overdue work and outstanding dependencies. Quiet means there is enough activity history to establish at least 14 days without meaningful work. Unknown activity has its own count. **Review work** opens the matching project in Needs review. Full projects stay unchanged until someone takes an explicit action.
- **Dependencies** shows each unfinished prerequisite and its direct dependents. Unlocks counts dependents with just that one prerequisite remaining. Open either task from the map. The first 500 edges are ordered by unlock count.
- **Agent history** summarizes up to 200 agents over the last 30 days. It attributes completions to the actor who recorded them. Accepted and Rework are inferred from the next distinct recorded transition after a handoff. Waiting time includes only closed intervals in that window. These indicators describe recorded activity. Verify approvals and deployments separately.

Layout choices are per account and project. Templates and review markers are per account. All three use browser storage on this device and are cleared with site data. Task descriptions, assignments, checklists and review decisions live on the server.

## How updates work

The browser requests compact board cards and reads a full task before enabling edits. A failed detail read offers Retry. A live notification prompts the browser to read authorized events. If the stream drops, 15-second polling continues. Changes to a loaded card such as comments or checklist edits refresh the affected columns. Structural changes trigger a broader refresh. Unsaved drawer text stays in place.

New workspace reads require a human session and honor its project grants. The [API contract](../openapi/paths/workspace.yaml) describes the available responses. The task, event and My Work APIs also support `summary=board`, `tail=true` and `view=review` respectively.


## What can go wrong

- A stale check-in can hide an unresolved handoff, inflate a count or imply a running process. An expired claim can appear to own a task. Human work without an agent update can disappear from review.
- A reviewer can act on an old version, override a live claim, close an unresolved bug, skip a prerequisite or lose feedback. A capacity recommendation can silently move real work.
- Names can collide, historical assignments can disappear or filtered and disabled identities can become newly assignable. Account switches can leak cached project names, recaps or drafts.
- Lists can lose tasks beyond a page, report loaded counts as totals, show hidden projects or duplicate incoming work that is both a ticket and a bug.
- A partial load, disconnected stream or outdated search can erase newer results, make a quiet project look healthy or overwrite a dirty drawer. Unbounded per-task and per-project fetches can stall a workspace.
- A template can overwrite a manual draft, a mobile action can be off-screen, and keyboard navigation or old deep links can stop working.
- An activity summary can count renewals as work. History can attribute human work to an agent or report unverifiable acceptance rates. A graph can treat deleted or completed prerequisites as blockers.

## Verification

Run `test/e2e/run.sh workspace-roadmap.spec.ts workspace-agent-history.spec.ts` against the disposable Helm binary. Each journey leaves a screenshot or sanitized response among the Playwright attachments. The normal supervisor also writes checksums and a machine-readable report. Use only the synthetic fixture. No production data or account material belongs in evidence.
