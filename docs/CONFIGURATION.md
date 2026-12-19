# Configuration reference

Every setting Helm reads, from `internal/config`. `make lint` fails when a
`HELM_*` setting is missing here or from another tracked doc
(`web/scripts/check-docs.mjs`), so this page stays complete.

`HELM_*` names are current; the older `ROADMAP_*` names still work. Where a
setting has several accepted names they are listed together; if more than one
is set they must agree, or Helm refuses to start. Values are read once at
startup.

## Server

| Variable | Default | Meaning |
| --- | --- | --- |
| `HELM_ADDR` | `:8080` (`0.0.0.0:8080` in Compose) | Listen address. `cloudflare`, `tailnet` and `disabled` auth modes require a loopback address. |
| `HELM_DB` | `data/roadmap.db` (`/data/roadmap.db` in Compose) | SQLite database path. Tunnel run tokens live in a `public-endpoints` directory beside it. |
| `HELM_LEGACY_ORIGIN` | empty | Optional exact former browser origin for direct scoped bearer API compatibility. Production private uses `https://tc.shanekanterman.dev`; UI GET/HEAD redirects to the canonical origin and old browser writes are rejected. |
| `HELM_PUBLIC_ORIGIN` | none | External URL users reach Helm at, as a normalized origin (no trailing slash). Required for `local` and `cloudflare` auth; also where "Sign in with Cloudflare" returns. |
| `HELM_SECURE_COOKIES` | `true` | Mark session cookies `Secure`; must be `true` in `cloudflare` and `tailnet` modes. Set `false` only for plain-HTTP local use. |
| `HELM_DEMO_SEED` | `false` (`true` in Compose) | Seed demo projects on first start; must be `false` in SSO modes. |
| `HELM_RELEASE_SHA` | empty | 40-character commit the binary was built from, shown by `/api/v1` and checked by deployment tooling. |

## Work requests

Set `HELM_AGENT_WORKFLOW_V2=true` to enable new handoffs, questions and expiry reminders. The default is `false`. A compatible reader always advertises `agent_workflow_supported`. Disabling submissions keeps existing requests visible and protected, keeps their receipts available and lets reviewers finish their decisions. Administrators can recover a live claim or convert a held legacy handoff with a reason. Read the [activation and rollback instructions](OVERHAUL_OPERATIONS.md) before enabling a writer.

## Agent priority and project capacity

Both settings require `HELM_AGENT_WORKFLOW_V2=true`. Each is opt-in and can be disabled independently.

| Variable | Default | Meaning |
| --- | --- | --- |
| `HELM_AGENT_PRIORITY_V2` | `false` | Advertise `agent_priority_v2` in API discovery. Rank actionable owned work first, then priority, Active recovery, and stable task number. An urgent start or agent capture can pass lower priorities with an audited `priority_reason`. |
| `HELM_CONFIGURABLE_CAPACITY` | `false` | Expose limit edits to human administrators. Enable only when every writer, including the rollback version, honors saved project limits. Disabling changes freezes the saved values. |

Every project starts with five In Progress slots. In **Settings → Projects & columns**, choose a project, preview its new positive limit and give a reason. The project version protects the change. Existing work stays in place. An agent recovering an eligible Active task uses its current slot.

At 15 of 5, ten exits reach the limit and eleven open one slot. Choose **Plan recovery** on the board to review owners, missing or expired claims and pending decisions across all Active columns. Select up to 100 eligible cards, preview the changes and confirm the move to Ready. A stale selection rolls back the whole batch. Reload the cards before trying again.

## Sign-in

| Variable | Default | Meaning |
| --- | --- | --- |
| `HELM_AUTH_MODE` | `local` | `local`, `cloudflare`, `tailnet`, or `disabled` (development only, loopback only). |
| `HELM_ADMIN_EMAIL` | empty | Administrator identity; required in `cloudflare` and `tailnet` modes. |
| `HELM_CLOUDFLARE_ISSUER`, `HELM_CF_ACCESS_ISSUER` | empty | Cloudflare Access team domain (`https://<team>.cloudflareaccess.com`); required in `cloudflare` mode. |
| `HELM_CF_ACCESS_AUDIENCES`, `HELM_CLOUDFLARE_AUDIENCES` | empty | Comma-separated Access application AUD tags (UI and API). |
| `HELM_CLOUDFLARE_AUDIENCE`, `HELM_CLOUDFLARE_AUD` | empty | Single-audience form of the above. |
| `HELM_CLOUDFLARE_JWKS_URL`, `HELM_CF_ACCESS_JWKS_URL`, `HELM_CLOUDFLARE_CERTS_URL` | issuer's `/cdn-cgi/access/certs` | Signing keys for Access assertions. |
| `HELM_TAILNET_OWNER_LOGIN`, `HELM_TAILNET_ADMIN_EMAIL` | empty | Tailnet login that maps to the administrator (`tailnet` mode). |
| `HELM_TAILNET_AUDIENCE` | empty | Must equal `HELM_PUBLIC_ORIGIN` in `tailnet` mode. |
| `HELM_TAILNET_ASSERTION_KEY_FILE`, `HELM_TAILNET_AUTH_KEY_FILE`, `HELM_TAILNET_KEY_FILE` | empty | Owner-only file with the edge's HMAC assertion key. |
| `HELM_TAILNET_TLS_ADDR` | empty | TLS listener for the trusted edge. |
| `HELM_TAILNET_TLS_CERT_FILE`, `HELM_TAILNET_TLS_KEY_FILE` | empty | Certificate and key for that listener. |
| `HELM_TAILNET_ALLOWED_PEER_IPS` | empty | Comma-separated edge IPs allowed to connect. |

The private beta's exact values are in
[BETA_DEPLOYMENT_PLAN.md](BETA_DEPLOYMENT_PLAN.md). Production uses
[`deploy/tailnet-owner-production.env.example`](../deploy/tailnet-owner-production.env.example):
`https://helm.home.shanekanterman.dev` is both the exact public origin and
assertion audience; the listener is `10.0.0.38:8443`, and the only permitted
origin peer is `10.0.0.101`. Both canonical and legacy settings must agree.
Keep the existing admin email to preserve the owner actor. The assertion key
is separate from the origin TLS key and the release-signing key; production
and beta provision separate key bytes even though guest-local paths match.
Never distribute assertion or TLS signing keys to owner/agent clients.

## Luna (Codex task assist)

| Variable | Default | Meaning |
| --- | --- | --- |
| `HELM_LUNA_ENABLED` | `true` | Offer task assist through each user's own Codex subscription. |
| `HELM_LUNA_MODEL` | `gpt-5.6-luna` | Model requested from Codex. |
| `HELM_LUNA_EFFORT` | `medium` | `low`, `medium`, `high`, `xhigh`, `max` or `ultra`. |
| `HELM_CODEX_BINARY` | `codex` | Codex CLI used for sign-in and runs. |
| `HELM_CODEX_HOME_ROOT` | `data/codex-users` | Per-user Codex credential directories. |

See [LUNA_TASK_ASSIST.md](LUNA_TASK_ASSIST.md).

## OpenAI task triage

In **Settings → OpenAI**, save an OpenAI project API key with access to
`POST /v1/decisions`. Helm validates it using a synthetic request. From a
saved task, **Suggest triage** sends its title and up to 4,096 bytes of its
description using the signed-in user's key. The drawer shows an advisory
readiness status and lets the user edit and apply the suggested priority.
OpenAI bills the key's project.

Credential files live in the private directory `<HELM_DB>.openai-decisions`.
It contains per-user encrypted credentials and a separate installation seal
file. Keep the directory permissions private. To preserve connections across
host recovery, include that directory in protected host backups. Ordinary
database backups and project exports exclude it. Each user can alternatively
reconnect their own key after recovery. This feature adds no database migration.

## GitHub beta

The connected GitHub integration and Branches view were removed in TC-391.
The only GitHub/Gitea feature is [PR URL linking](PULL_REQUEST_LINKS.md), which
requires no credentials or runtime configuration.
All `HELM_GITHUB_*` runtime settings are ignored. Remove them and retire
associated credentials when upgrading; see [feature removal](GITHUB_REMOVAL.md).
Historical SQLite/import records remain for compatibility and ordinary Board
Audit remains available. Repository CI and GHCR publication are separate.

## Public access and alert intake

Public URLs, email addresses and guided Cloudflare setup are configured by
`HELM_PUBLIC_HOOKS_ADDR`, `HELM_CLOUDFLARED_BINARY`,
`HELM_CLOUDFLARE_API_BASE`, `HELM_CLOUDFLARE_OAUTH`,
`HELM_CLOUDFLARE_OAUTH_CLIENT_ID`, `HELM_CLOUDFLARE_OAUTH_RELAY_URL`,
`HELM_CLOUDFLARE_DASHBOARD_URL` and `HELM_PUBLIC_PROBE_ORIGIN`; see
[PUBLIC_ACCESS.md § Settings](PUBLIC_ACCESS.md#settings). The Coolify
webhook intake (`HELM_COOLIFY_*`) is described in
[COOLIFY_EMAIL_INTAKE_PLAN.md](COOLIFY_EMAIL_INTAKE_PLAN.md#implemented-v1-webhook-intake).

## External alerts

Optional and off by default. `HELM_EXTERNAL_ALERTS_ENABLED=true` with
`HELM_EXTERNAL_ALERTS_WEBHOOK_URL` lets consenting people receive a minimal
alert outside Helm. See [EXTERNAL_ALERTS.md](EXTERNAL_ALERTS.md) for every
setting, the delivery limits and the rollback drill.

## Beta release switching

| Variable | Default | Meaning |
| --- | --- | --- |
| `HELM_BETA_SWITCH_ENABLED` | `false` | Show the beta release switcher; requires `tailnet` mode on the beta origin. |
| `HELM_BETA_SWITCH_SOCKET`, `HELM_BETA_SWITCH_SOCKET_PATH` | `/run/helm-beta-switcher/helm-beta-switchd.sock` | Unix socket of the root-owned switch controller. |

## Task images

| Variable | Default | Purpose |
| --- | --- | --- |
| `HELM_ATTACHMENT_MAX_FILE_BYTES` | `10485760` | Maximum original image bytes; integer 1–41,943,040. |
| `HELM_ATTACHMENT_PROJECT_QUOTA_BYTES` | `1073741824` | Retained image bytes per project; integer 1–1,099,511,627,776. |

Decoded limits remain 40 million pixels and 8,192 pixels per dimension, with
four images per update. Capabilities expose effective file and quota limits.
See [task images](TASK_IMAGES.md) and [attachment operations](ATTACHMENT_OPERATIONS.md)
for workflows, storage and backup requirements.
