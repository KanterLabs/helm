# Unreleased (on `beta`)

User-visible changes after v0.2.2 belong here, newest first. Latest release:
[Helm v0.2.2](v0.2.2.md).

## Features

- **Work requests and decisions.** On enabled installations, a worker can ask a question, submit evidence for human review or hand over a next step. Reviewers can answer from Work, request changes, accept a result or return a card to the queue. A recovered session cannot silently take over a pending decision.
- **Safer retries.** Keyed writes store the result with the change. Reopening a saved creation draft after a lost reply can recover the same card. Temporary writer contention, full storage and unavailable storage have distinct guidance.
- **Installation profiles and claims.** Agents require an explicit server origin. Updated interactive sessions use shorter, renewable claims on supported servers. Existing leases retain their deadlines.
- **Project limits and urgent work.** Administrators can enable reasoned urgent starts and versioned limit edits separately. Over-limit boards keep their cards. The recovery preview shows the effect of a selected move before it is applied.
- **Operations.** Work notifications are durable in the inbox. A separately enabled webhook requires user consent. See the [activation and rollback guide](../OVERHAUL_OPERATIONS.md).

- **Focused board column:** one board column is always focused. It grows into
  a grid of full cards, and **In progress** is focused when a board opens and
  is scrolled into view. The other columns keep full cards, with selection,
  actions and drag handles, at a narrower width. Click another column's header
  to focus it and scroll to its start when space allows. Each project remembers
  that choice on the device. Phones keep the one-column swipe layout. Boards
  fill the available screen height even when empty, with a themed horizontal
  scrollbar when the columns overflow.

- **Faster board loading:** opening a project board no longer slows down as
  the whole workspace grows. Each card's parent is now read by its ID instead
  of scanning every task, and dependency counts always use their indexes.
  A 1,000-card board loads its columns about 2–4× faster, with larger gains on
  bigger databases. Boards also use the full width of wide screens.

- **Finished focus settles:** on the Focus page, completed focus and active
  focus whose direct tasks are all done collapse into one **Settled** stack
  beneath live work. Ready focus can be completed straight from the stack, and
  completed focus can be reopened there.

- **Branches view:** a project with a selected GitHub repository gets a
  **Branches** page in its sidebar group. Every branch is drawn against `main`:
  it forks from the main line where it fell behind, and each dot is a commit
  ahead. A headline states how `beta` compares with `main`, and a branch that
  `beta` already contains is marked. Stale and merged branches stay hidden
  behind counted toggles. The page reads GitHub live and stores nothing, so
  revoked access removes branch names at the next refresh. See the
  [GitHub beta API](../GITHUB_BETA_API.md).

- **Focus review uses the server's neglect signal:** on servers that compute
  card activity, `focus review` reads one neglect listing instead of replaying
  every card's timeline, so the unfocused Backlog answer is complete rather
  than capped. Cards with ambiguous legacy history get a bound, so old cards
  are reported inactive instead of unknown. Output names the server path and
  its coverage, and marks cards whose activity is undetermined or still being
  processed; neither is ever described as active. Older servers get exactly
  the previous output. See the [Focus changelog](../FOCUS_AGENT_CHANGELOG.md).

- **Focus guidance for agents:** discover existing goal groups before proposing
  more Backlog work, review meaningful inactivity and blockers, and carry the
  remaining cards into a handoff. New `focus` CLI commands cover discovery,
  bounded read-only review and lifecycle/membership management. Startup hooks
  mention Focus even in fresh sessions. Heartbeats and identical progress do
  not make old work look fresh. See the [full main changelog](../FOCUS_AGENT_CHANGELOG.md).

- **Screenshot evidence on tasks:** paste, drop or select PNG, JPEG and static
  WebP images in task activity. Captions, original downloads, comparison view
  and durable progress history help humans and agents review UI and game work.
  Agent tooling supports upload retries and image updates with project-scoped
  access. Version 5 portable bundles and verified backups preserve image files.
  See [Task images](../TASK_IMAGES.md) for limits and workflows.

- **Roadmap explore mode:** select **Explore** on a roadmap to hide the sidebar,
  top bar and page heading and enlarge the roadmap. Zoom from 100% to 175% with
  the controls or `+`/`-`, optionally go full screen, and leave with **Exit
  explore** or `Esc`. The mode stays on through a reload and after opening a task.
  Roadmaps on phones no longer scroll sideways.

- **Roomier project boards:** wider columns and larger three-line titles improve
  readability. Centred cards, separate bug metadata, and quieter footer controls
  make tasks easier to scan. Expanded details keep their controls within reach.
  A compact heading and toolbar bring the board higher on the page, align mobile
  actions to the left, and keep Add task beside the work in each column.

- **Bugs intake connected to ticket triage:** classify an existing ticket as a bug,
  keep its comments and history, and file it into a project's Bugs column.
  Review severity and priority, then use **Triage & move to Ready** to accept it.
  Bug reports and reopened bugs default to Bugs; ordinary tasks stay in Backlog.
  The additive upgrade adds the column without moving existing work.
