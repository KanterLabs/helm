# Authentication

## Upgrade notice

Every authenticated command, hook, upload, download and worker now requires an
explicit server. A token on its own stops locally. The installer never edits
your credentials. Choose the authorized HTTPS origin, without a path or query.
For local development, HTTP is supported on `127.0.0.1`, `[::1]` and
`localhost` only. The CLI, hooks, worker and image transfers always connect
directly to loopback even if the launch environment defines an HTTP proxy.

Select one complete profile. The client resolves the following settings in order.

1. Environment variables (`HELM_*` canonical; legacy aliases are accepted only when they do not conflict).
2. A JSON file selected by `HELM_CONFIG` or the compatibility alias `TC_ROADMAP_CONFIG`.
3. `~/.config/helm/credentials.json`, falling back read-only to `~/.config/tc-roadmap/credentials.json`.

Pair `HELM_URL` and `HELM_TOKEN` in the same environment. A different origin
requires a new token in that environment and drops both file-based Cloudflare
fields. When using `HELM_CONFIG` without an environment URL, remove inherited
tokens and Cloudflare settings. Only exact copies of that file's credentials
are accepted. A matching environment URL may reuse the file's token. Keep both edge fields together in the same source. The
canonical and legacy spellings at each level must agree.

Supported environment variables include the following.

- `HELM_URL`
- `HELM_TOKEN`
- `HELM_CF_ACCESS_CLIENT_ID`
- `HELM_CF_ACCESS_CLIENT_SECRET`
- `TC_ROADMAP_URL` (compatibility alias)
- `TC_ROADMAP_TOKEN` (compatibility alias)
- `ROADMAP_TOKEN` (compatibility alias)
- `TC_CF_ACCESS_CLIENT_ID` (compatibility alias)
- `TC_CF_ACCESS_CLIENT_SECRET` (compatibility alias)

An operator-managed JSON profile can use these fields. Omit both edge fields
unless your installation requires them.

```json
{
  "base_url": "https://helm.example.com",
  "token": "agent-token",
  "cf_access_client_id": "optional-service-token-id",
  "cf_access_client_secret": "optional-service-token-secret"
}
```

The credential file must be owned by the current user and have no group or world permissions; mode `0600` is recommended. The helper refuses a broader mode. Cloudflare fields are optional for deployments whose API is not behind Cloudflare Access.

`HELM_TOKEN` is the Helm application credential issued to an agent actor. It
authorizes API scopes such as `tasks:read`, `tasks:write`, `tasks:claim`, and
`events:read`. `HELM_CF_ACCESS_CLIENT_ID` and
`HELM_CF_ACCESS_CLIENT_SECRET` are separate Cloudflare Access edge credentials
used only to cross the protected tunnel. Supplying Cloudflare credentials
cannot replace a missing Helm token, and the two kinds of credential must not
be copied into one another's fields.

Create a dedicated agent identity and grant only the scopes needed for tracking:
`projects:read`, `tasks:read`, `tasks:write`, `tasks:claim`, and `events:read`.
Add `notifications:read` or `notifications:write` only when the agent uses the
inbox or watch workflows; the existing task/project read and write scopes also
provide the documented compatibility fallbacks. Restrict the token to relevant
projects when practical. Token plaintext is returned only once by Helm and must
never be committed, pasted into Helm tasks, or printed in logs. Configure the authorized origin explicitly for each installation, using
`base_url` in its secure file or `HELM_URL`; requests use `/api/v1`.
Use an independent profile for each server. The client refuses redirects and
never supplies an implicit destination.

In `tailnet` mode, human sign-in belongs to the private deployment edge. The
edge derives the real Tailnet peer from tailscaled and sends a short-lived HMAC
assertion bound to the exact origin, HTTP method, and request URI. Do not supply
a local password, trust raw Tailscale/proxy headers, copy the edge signing key
into this credential file, or attempt to synthesize an assertion. The helper
still needs its Helm application bearer token and merely uses the configured
private HTTPS origin; Cloudflare service-token fields are unrelated to Tailnet
identity and should remain unset unless that deployment separately requires
Cloudflare Access.

To verify endpoint reachability and the Helm application identity without
performing a mutation, run `python3 scripts/helm.py auth-check`. The command
returns only bounded actor metadata and emits a sanitized machine-readable
error on failure; credential values never appear in its output.

For portable setup, create `~/.config/helm/credentials.json` with
`"base_url": "https://helm.example.com"` replaced by the operator-authorized
HTTPS origin, and the existing application credential. Keep the file owner-only
(mode `0600`). The canonical file wins unless a config-path override selects
another file. Aliases must agree. Changing the URL never bypasses file
validation.
Cloudflare ID and secret must be configured together. Remove obsolete edge
aliases from the launch environment as well as the file when an edge no longer
requires them.

Run `python3 scripts/helm.py config-check` to inspect local setup without
making any network request. JSON output contains only the validated `origin`,
`url_source` (`env:HELM_URL`, `env:TC_ROADMAP_URL` or `file:<key>`),
`config_source` (`environment`, `env:HELM_CONFIG`, `env:TC_ROADMAP_CONFIG`, `canonical-file` or
`legacy-file`), `application_token_present`, and `cloudflare_pair_present`.
The config source names the selected location, even if no file exists there;
source labels never contain file contents or arbitrary paths. All existing
configuration checks apply before output, so a missing token, partial edge pair,
unsafe file, conflicting aliases or invalid URL returns an offline error that
identifies the setting to repair.
No token values, edge credential values, headers, or raw auth errors are shown.
This local check does not establish reachability or authenticated identity.

Endpoint discovery is explicit configuration. The helper does not scan the
network, fetch `.well-known` endpoint advertisements, or follow redirects.
Credentials remain bound to the configured origin. An old-origin redirect does
not migrate clients. Verify the new authorized endpoint before changing each
installation's secure file. A newly invoked helper or hook reads the file again;
a running agent's inherited URL/config overrides require a corrected launch
environment and restart. A shell export does not update its running parent.
End or release work on the old installation first. Changing the origin or token
isolates the original admission and hook metadata. After checking identity,
obtain a fresh admission for the selected project in the new profile.

After `config-check`, run `python3 scripts/helm.py auth-check` from the actual
hook launch environment to verify the protected identity using GET `/auth/me`.
Compare the actor identity with the pre-migration baseline before resuming work.

## Verify a test installation

Choose an existing owner-only test profile. Clear inherited overrides first so
they cannot select a different installation. Confirm that the offline origin
and protected identity are correct before using the disposable test project.
Replace `TEST` with its actual project key.

```sh
unset HELM_URL HELM_TOKEN HELM_CF_ACCESS_CLIENT_ID HELM_CF_ACCESS_CLIENT_SECRET
unset TC_ROADMAP_URL TC_ROADMAP_TOKEN ROADMAP_TOKEN TC_ROADMAP_CONFIG
unset TC_CF_ACCESS_CLIENT_ID TC_CF_ACCESS_CLIENT_SECRET
export HELM_CONFIG="$HOME/.config/helm/test.json"
python3 scripts/helm.py config-check
python3 scripts/helm.py auth-check
python3 scripts/helm.py projects
```

Only in a project designated for testing, create a synthetic unclaimed card.

```sh
python3 scripts/helm.py backlog --project TEST --title "Verify self-hosted setup" \
  --goal "Confirm the test card appears on this installation"
```

## Beta and production are separate installations

An origin and its token form one credential profile. A production token can
receive HTTP 401 from beta even when both services are healthy; changing `HELM_URL`
does not create a beta grant. Use `HELM_CONFIG` to select a separate owner-only
credential file and run `config-check` then `auth-check` before mutations. Do not
overwrite a working production profile to try beta.

Screenshot publishing needs `projects:read`, `tasks:read` and `tasks:write`,
with an agent project grant and token ceiling covering the target project.
Structured progress also uses the existing task claim/workflow scopes. Prefer
an expiring project-scoped credential for a one-off example.

Use existing authorized administrative access when credential provisioning is
part of the user's request. Do not ask for a secret that approved access already
provides. Creating credentials still needs that authorization; an HTTP 401 alone does
not grant it. Use the supported agent/token administration flow. Native recovery
or maintenance must follow the deployment's writer-lease, backup and audit
procedure; do not fabricate human headers or sign a Tailnet owner assertion.
Read [authorized admin provisioning](admin-provisioning.md) only when that
conditional maintenance path is needed. Never place a bearer in a task link. After temporary work, remove plaintext
copies and record the token's scope and expiry without its value.
