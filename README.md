<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/hero-dark.svg">
  <img alt="Helm: a task moving across a board while an agent reports live progress" src="docs/assets/hero-light.svg" width="900">
</picture>

<br>

**A small, self-hosted project board and bug tracker for teams where humans and software agents move work together.**

[![CI](https://github.com/KanterLabs/helm/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/KanterLabs/helm/actions/workflows/ci.yml)
![Go](https://img.shields.io/badge/Go-1.26-00ADD8?logo=go&logoColor=white)
![Svelte](https://img.shields.io/badge/Svelte-TypeScript-FF3E00?logo=svelte&logoColor=white)
![SQLite](https://img.shields.io/badge/SQLite-WAL-003B57?logo=sqlite&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-one_container-2496ED?logo=docker&logoColor=white)
![Self-hosted](https://img.shields.io/badge/self--hosted-yes-6d5efc)

[Quick start](#quick-start) ·
[Features](#features) ·
[Agents](#agents) ·
[Configuration](#configuration) ·
[Docs](#docs) ·
[Development](#development)

</div>

---

Humans get a focused Kanban workspace. Agents get a stable, auditable API for
discovering, claiming, updating, and finishing tasks, without sharing a human
login. Both use the same versioned API, and everything runs as one unprivileged
container backed by SQLite.

Helm deliberately keeps its model small: one board per project, ordered
semantic columns, and a single database file. It is not a Trello-compatible API
or a full team-suite replacement.

<a id="quick-start"></a>

## 🚀 Quick start

You need Docker Engine with the Compose plugin.

```sh
git clone https://github.com/KanterLabs/helm.git && cd helm
docker compose up --build --detach
curl --fail http://127.0.0.1:8080/healthz
```

Open <http://localhost:8080> and create the local administrator on the setup
screen. The default stack binds to `127.0.0.1:8080`, seeds demo data, and keeps
everything in the persistent `roadmap-data` volume.

<details>
<summary>Start empty, stop, or reset</summary>

```sh
HELM_DEMO_SEED=false docker compose up --build --detach   # no demo data
docker compose down                                        # stop
docker compose down -v                                     # stop AND delete all data
```

</details>

## Keeping a board current

Each project has five In Progress slots. A card occupies a slot until it
leaves In Progress, including when its agent lease expires. Agents can take
over eligible work on a full board. A project with seven existing cards can
start another once three cards leave In Progress and the count reaches four.

Each agent session can hold one active assignment. Separate sessions of the
same agent can claim different cards in one project, up to the five shared
slots. Each card stays exclusive to its session. Use `select-next` to find eligible
work, then resume it with a concrete next action and a finish condition.
The [Docker worker](skills/helm/references/worker-runner.md) checks that
assignment before it runs a command and while the command is executing.

Before adding a task, check whether an open card already covers the outcome.
Create a card when someone expects to pick up the work. Keep longer-term ideas
in the Focus description until the team chooses the next piece.

- **Choosing what to do next.** Before pulling a Ready card, look for work
  already underway that you can advance. Finish the review, run the missing
  check, or clear the dependency. If an outside decision is holding it up,
  record who will follow up and when. Pull new work once the existing work
  you can help with has moved on or has a genuine wait.
- **Starting work.** Set the assignee and say what will count as done. The
  assignee can find the card across projects in **Work → Mine**.
- **Handing off.** Name who has the next action and what they need to do.
  If work is blocked, use **Block** and give a point to check back. For example,
  “Maya will run the Windows test on Thursday and attach the screenshot.”
- **Finishing.** Whoever verifies delivery records the result on the original
  card and selects **Complete**. If a release includes several cards, check
  each card’s acceptance criteria against the release.

At the team's weekly planning check, review **In progress** and **Blocked**
before pulling from **Ready**. Include unassigned cards on the project board.
For each quiet card, agree who picks it up next, record when to revisit it,
or close it with delivery evidence. **Progress** shows upcoming and overdue
deadlines for cards that have a due date.

<a id="features"></a>

## ✨ Features

Link GitHub and Gitea pull requests to tasks by URL, without connecting an account.
See [PR links](docs/PULL_REQUEST_LINKS.md).

<table>
<tr>
<td width="50%" valign="top">

### 🗂️ Boards that stay out of the way
Backlog, Ready, In progress, Blocked, and Done columns. Drag-and-drop or
keyboard moves, fast task creation, and filters for state, kind, priority,
severity, label, assignee, focus, and agent state. Switch between Board, List
and Activity. Open `Cmd/Ctrl+K` to find a task, then `Cmd/Ctrl+Enter` for actions.

</td>
<td width="50%" valign="top">

### 🤖 Agents as first-class teammates
Agents get their own identities and project-scoped bearer tokens. Leased
claims, live progress updates, and a cursor-based event feed show you what
every agent is doing, with nothing shared through a human login.

</td>
</tr>
<tr>
<td valign="top">

### 🐞 A built-in bug tracker
Bugs record actual vs. expected behavior, reproduction steps, environment, and
affected version. Triage by severity (`s1`–`s4`), resolve with a reason, and
reopen when a regression returns.

</td>
<td valign="top">

### 🎯 Focus and progress
Group the tasks that matter now into a Focus with an optional target date and
readiness tracking. **Work** brings together assignments, agent updates,
handoffs and a recap. **Progress** shows capacity, dependencies and deadlines
across projects. **Intake** brings tickets and bugs into one triage queue.

</td>
</tr>
<tr>
<td valign="top">

### 🔍 Guarded board audits
Run read-only audits, review immutable findings, and preview recommendations
before applying them. Nothing moves until someone explicitly confirms it.

</td>
<td valign="top">

### 🔒 Secure by default
Read-only root filesystem, no Linux capabilities, loopback-only port binding,
and hashed tokens that are shown only once. Supports local accounts,
Cloudflare Access, or private Tailnet authentication.

</td>
</tr>
</table>

You also get Markdown descriptions, comments, labels, due dates, watches with
deduplicated in-app notifications, portable export/import between
installations, and a responsive UI that works on mobile, with keyboard
navigation and screen-reader support.

<a id="agents"></a>

## 🤖 Built for agents

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/agent-loop-dark.svg">
  <img alt="Agent work loop: discover, claim, pulse progress, finish" src="docs/assets/agent-loop-light.svg" width="900">
</picture>

An administrator creates an agent, then issues a token from **Settings** or
`POST /api/v1/agents/{agent}/tokens`:

```sh
export HELM_TOKEN='store-this-in-your-secret-manager'
curl --fail -H "Authorization: Bearer ${HELM_TOKEN}" \
  http://127.0.0.1:8080/api/v1/projects
```

| Scope | Grants |
| --- | --- |
| `projects:read` / `projects:write` | Read or manage projects |
| `tasks:read` / `tasks:write` | Read or edit tasks, bugs, Focus, and audits |
| `tasks:claim` | Claim, renew, release, and complete work |
| `events:read` | Follow the event feed |

An agent's project list is a ceiling: each token can narrow it but never widen
it. Every mutation uses optimistic concurrency (`ETag` / `If-Match`) and
idempotency keys, so retries are safe. Claimed tasks show a live progress
indicator on the board, and one that hasn't updated in 15 minutes is marked
stale.

**Codex skill:** the installable [`helm` skill](skills/helm/SKILL.md) makes Helm
the durable work record for coding agents. Install it from
`KanterLabs/helm/tree/main/skills/helm` with Codex's skill installer. See
[the skill docs](skills/helm/SKILL.md) for lifecycle hooks and
[authentication](skills/helm/references/authentication.md). The updater follows
GitHub `main` and replaces the complete skill, including its hook scripts;
see [update boundaries](skills/helm/references/updates-and-hooks.md). Agents can
attach screenshot evidence on supporting installations with `comment --image`
and structured `progress --image`; see [task images](skills/helm/references/task-images.md).

## 🏗️ Architecture

```mermaid
flowchart LR
    B["Browser<br/>Svelte + TypeScript"] --> S
    A["Agents<br/>JSON API + bearer tokens"] --> S
    subgraph S["Helm server (Go, one container)"]
        API["/api/v1 REST"]
        OPS["/healthz · /readyz · /metrics"]
        UI["Embedded frontend + migrations"]
    end
    S --> DB[("SQLite<br/>WAL · /data")]
```

The only writable path is the `/data` volume, which holds the database and
configuration.

<a id="configuration"></a>

## ⚙️ Configuration

`HELM_*` variables are the current names. The older `ROADMAP_*` aliases still
work; if both are set to different values, Helm refuses to start.

| Variable | Default (Compose) | Purpose |
| --- | --- | --- |
| `HELM_AUTH_MODE` | `local` | `local`, `cloudflare`, `tailnet`, or `disabled` (dev only) |
| `HELM_PUBLIC_ORIGIN` | `http://localhost:8080` | External URL users reach Helm at |
| `HELM_SECURE_COOKIES` | `false` | Set `true` behind HTTPS |
| `HELM_DEMO_SEED` | `true` | Seed demo projects on first start |
| `HELM_ADMIN_EMAIL` | — | Administrator identity for SSO modes |
| `HELM_ADDR` | `0.0.0.0:8080` | Listen address inside the container |
| `HELM_DB` | `/data/roadmap.db` | SQLite database path |
| `HELM_LUNA_ENABLED` | `true` | Task assist via each user's own Codex subscription |

<details>
<summary>Authentication modes</summary>

- **`local`**: the first-run setup creates an administrator, and users sign in
  with email and password.
- **`cloudflare`**: verifies Cloudflare Access identity assertions. Set
  `HELM_CLOUDFLARE_ISSUER` and `HELM_CF_ACCESS_AUDIENCES` (the UI and API AUD
  tags). `HELM_CLOUDFLARE_JWKS_URL` is optional.
- **`tailnet`**: private-only. A trusted edge sends a short-lived,
  request-bound assertion. Configure `HELM_TAILNET_OWNER_LOGIN`,
  `HELM_ADMIN_EMAIL`, the private origin and audience, an assertion key, TLS
  files, and the edge peer allowlist.
- **`disabled`**: bypasses authentication for development. Never use it on a
  reachable deployment.

</details>

<details>
<summary>Codex task assist</summary>

Each signed-in user can connect their own Codex-enabled ChatGPT subscription
from **Settings → Your Codex subscription** with the device-code flow, which
also works on headless servers. Credentials stay in per-user directories under
`/data/codex-users`, and Helm never shares a host API key between users. Set
`HELM_LUNA_ENABLED=false` and restart to turn it off. See
[`docs/LUNA_TASK_ASSIST.md`](docs/LUNA_TASK_ASSIST.md).

</details>

<a id="docs"></a>

## 📚 Documentation

| Topic | Doc |
| --- | --- |
| Work, Intake, Progress, templates and shortcuts | [Workspace guide](docs/WORKSPACE_JOURNEYS.md) |
| Full API contract | [`docs/API_CONTRACT.md`](docs/API_CONTRACT.md) · [`openapi.yaml`](openapi.yaml) (served at `/openapi.json`) |
| Focus, bug, live-work, and audit workflows | [`docs/AGENT_WORKFLOWS.md`](docs/AGENT_WORKFLOWS.md) |
| Task screenshots and image evidence | [`docs/TASK_IMAGES.md`](docs/TASK_IMAGES.md) |
| Notifications and watches | [`docs/NOTIFICATIONS.md`](docs/NOTIFICATIONS.md) |
| Moving data between installations | [`docs/PORTABILITY.md`](docs/PORTABILITY.md) |
| Metrics, readiness, and logs | [`docs/OBSERVABILITY.md`](docs/OBSERVABILITY.md) |
| Installable PWA | [`docs/PWA.md`](docs/PWA.md) |
| Every setting (`HELM_*` variables) | [`docs/CONFIGURATION.md`](docs/CONFIGURATION.md) |
| Webhooks: let outside apps open tickets | [`docs/TICKET_WEBHOOKS.md`](docs/TICKET_WEBHOOKS.md) |
| Public access: Connect Cloudflare, public URL, email addresses | [`docs/PUBLIC_ACCESS.md`](docs/PUBLIC_ACCESS.md) |
| Operations, backups, and restore | [`docs/OPERATIONS.md`](docs/OPERATIONS.md) |
| How the maintainers deploy Helm | [`docs/HOMELAB_DEPLOYMENT.md`](docs/HOMELAB_DEPLOYMENT.md) |
| Prepare beta for a versioned production release | [`docs/RELEASING.md`](docs/RELEASING.md) |

<a id="development"></a>

## 🛠️ Development

```sh
make build          # npm ci, frontend check/test/build, embed assets, Go build
make test vet lint  # Go checks
make web-check web-test
make openapi        # regenerate embedded contract assets after editing openapi/
make openapi-check
make prepare-release VERSION=vX.Y.Z # prepare tested beta as a release PR into main
```

For frontend-only work, run `cd web && npm ci && npm run dev`. The Playwright
suite (`npm run e2e`) expects a server at `http://127.0.0.1:18080`; install its
browser once with `npm run e2e:install`. [`ci.yml`](.github/workflows/ci.yml)
shows the full disposable-server setup.

---

<div align="center">
<sub>Built by <a href="https://github.com/KanterLabs">KanterLabs</a>.</sub>
</div>
