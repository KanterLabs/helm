# Development, deployment identity and access setup

Part of the [Helm operations guide](OPERATIONS.md).

## Local development and image checks

The Compose file runs exactly one unprivileged Helm container. It publishes
only `127.0.0.1:8080`, mounts a persistent `/data` volume, drops all Linux
capabilities, uses a read-only root filesystem, and has `/healthz` and `/readyz`
healthcheck.

```sh
make build                 # npm ci, check, test, build, embed, then Go build
make test
make vet
make lint
docker compose up --build -d
curl http://127.0.0.1:8080/healthz
curl http://127.0.0.1:8080/readyz
# Metrics are loopback-only unless a normal Helm session or bearer token is used.
curl http://127.0.0.1:8080/metrics
docker compose down
```

The local defaults use local authentication and demo seed data. Never use
`HELM_AUTH_MODE=disabled` outside a disposable development environment.
Production uses the immutable `dist/helm` binary from a release bundle;
the Compose image is also built in CI as the container packaging check and is
available for self-hosting.

## One-time Proxmox deploy identity

Create a deploy-only key that is unrelated to the operator's login key, then
install its public half on the Proxmox host from a trusted shell:

```sh
ssh-keygen -t ed25519 -C roadmap-deploy -f ./helm-deploy-key
openssl genpkey -algorithm ED25519 -out ./helm-release-signing-private.pem
openssl pkey -in ./helm-release-signing-private.pem -pubout \
  -out ./helm-release-signing-public.pem
chmod 0600 ./helm-release-signing-private.pem
cp .helm-deploy.env.example .helm-deploy.env
./deploy/bootstrap-proxmox.sh ./helm-deploy-key.pub \
  ./helm-release-signing-public.pem
```

The installer creates `roadmap-deploy` with one forced SSH command that runs
only `sudo -n /usr/local/sbin/helm-deploy-gateway`, with no agent, X11,
port, PTY, or user-rc forwarding. Its only sudo rule permits that exact
root-owned command (and preserves only the SSH original-command variables).
The gateway accepts only a deployment, rollback, or status request with a
validated SHA and only operates on CTID 103. Do not add this account to
`docker`, `sudo`, or another supplementary group. Keep the private key in the GitHub secret
`ROADMAP_DEPLOY_SSH_KEY`, never in the repository. The separate Ed25519
release-signing private key must never be installed on PVE or included in a
bundle; store its PEM contents in the production GitHub environment secret
`ROADMAP_RELEASE_SIGNING_KEY`. The public key installed by bootstrap is the
only release key trusted by the root gateway. To rotate it, generate a new
keypair, install the new public key with bootstrap during a maintenance window,
then replace the GitHub secret and test one signed release.

Before the first run, inspect the existing guest and template on the PVE host:

```sh
pct config 103
pveam list local
```

Provision beta with a separately generated deploy key and release-signing key:

```sh
ssh-keygen -t ed25519 -C helm-beta-deploy -f ./helm-beta-deploy-key
openssl genpkey -algorithm ED25519 -out ./helm-beta-release-signing-private.pem
openssl pkey -in ./helm-beta-release-signing-private.pem -pubout \
  -out ./helm-beta-release-signing-public.pem
chmod 0600 ./helm-beta-release-signing-private.pem
HELM_DEPLOY_ENVIRONMENT=beta ./deploy/bootstrap-proxmox.sh \
  ./helm-beta-deploy-key.pub ./helm-beta-release-signing-public.pem
```

Store the beta private keys only in the approved secret manager and the GitHub
`beta` environment. Never reuse the production deploy or signing key.

The gateway checks the QEMU VMID namespace before every status, deploy, or
rollback request. A QEMU guest at VMID 103 is a hard collision: the request
fails closed instead of treating the missing LXC config as `current_sha=none`.

### CT configuration preflight diagnostics

Before status, rollback, or deployment work, the gateway reads the existing
CT configuration and compares it with the reviewed identity. A rejection is
fail-closed and read-only; it does not change the guest, release link, or
database. The diagnostic names only the bounded field reason, for example:

* `nameserver`: missing, duplicate, malformed, or invalid setting. Production
  expects `10.0.0.1 1.1.1.1`.
* `searchdomain`: missing, duplicate, malformed, or invalid setting.
  Production expects `lan`.
* `startup`: missing, duplicate, malformed, or invalid setting. The reviewed
  options are `order=5`, `up=10`, and `down=30`.
* `tags`: missing, duplicate, malformed, or invalid setting. Production uses
  the exact set `lan`, `roadmap`, and `service`; beta uses `lan`, `beta`, and
  `service`.

For a failed preflight, first run the forced read-only status command and, if
needed, inspect `pct config 103` from an approved PVE console. Do not paste
the full CT configuration into CI or logs, and do not bypass the gateway or
relax its identity checks; configuration repair is a separately reviewed
maintenance action.

The gateway refuses to reuse a CTID with a different hostname, address, or
privilege mode. Deploy CI sends the validated release bundle only on standard
input for the `deploy <sha>` request; the root gateway captures it in a
root-owned mode-0600 staging file, reads at most 512 MiB + 1 byte to reject
oversize input, then validates archive paths, links, modes, and release SHA
before extraction. Every archive member is a regular file from the exact
allowlist and the detached Ed25519 signature covers a canonical manifest of
each payload member's exact name, byte size, and SHA-256. The deployment
account has no usable scp, SFTP, or shell subsystem. An incomplete deploy
stream is bounded by the gateway's ingest timeout as well as its 512 MiB cap.
The signed payload includes the pinned Codex executable and checksum; the
guest retains them with each release so application and Codex runtime roll
forward together. The guest installs `bubblewrap`, which Codex requires for
its Linux sandbox. Pre-Luna retained releases remain valid rollback targets.

Production also takes `cloudflared` and `cloudflared.sha256` from that run's
scanned image artifact. CI verifies the checksum before packaging, and the
signed manifest covers the connector's exact bytes. Local production bundle
builds require those files in `dist/`; the packager fails if they are missing
or disagree. It does not download another binary during deployment. The
container builds cloudflared from checksum-pinned upstream source with the
Go and networking security fixes documented in the release notes. Private
beta's optional connector download remains a separate bootstrap path.

## Cloudflare Access and tunnel bootstrap

The Cloudflare API token used by CI needs only the permissions required to
manage the account's Access applications/policies, service tokens, tunnel,
and the `tc.shanekanterman.dev` DNS record. Set it as the GitHub secret
`ROADMAP_CLOUDFLARE_API_TOKEN`.

The first `prepare` call, before DNS publication, creates or verifies all of
these resources:

* a Cloudflare Access identity provider named `Cloudflare` with
  `type: "cloudflare"` and `config.restrict_to_account_members: true`; an
  existing provider is reused only when exactly one provider of that type has
  that restriction, otherwise the bootstrap fails closed;
* a self-hosted owner UI application for exactly
  `tc.shanekanterman.dev`;
* a separate self-hosted API application for exactly
  `tc.shanekanterman.dev/api/v1/*` (path applications do not inherit the UI
  policy);
* an exact-owner Allow policy on each application using the restricted
  Cloudflare identity provider;
* a `Helm agents` service token (with a future expiry no longer than one
  year) and a
  `Helm agents Service Auth` (`non_identity`) policy on the API application;
* the remote-managed `roadmap-homelab` tunnel, with both application audience
  tags in `originRequest.access.audTag` and `required: true`.

Run it with an output path outside source control:

```sh
export CLOUDFLARE_API_TOKEN='provided by the approved secret manager'
./deploy/cloudflare.sh prepare \
  dist/cloudflared.token \
  dist/owner.env \
  dist/helm-access-token.env
```

The first bootstrap must be run from a trusted, persistent operator shell
before enabling the GitHub workflow. The service-token secret is returned only
once; a mode-0600 file on an ephemeral CI runner is not a durable capture.
Copy `dist/helm-access-token.env` into the approved secret manager (or an
equivalent encrypted operator vault) immediately after this first run, and
verify that the working-tree path is ignored. Later CI runs find the existing
`Helm agents` token and reconcile its policy without needing to read its
one-time secret again.

CI sets `HELM_REQUIRE_DURABLE_SERVICE_TOKEN_CAPTURE=1`, so it refuses to
create this token when the one-time secret would be written only to the runner.
Manual `prepare` leaves this guard disabled and remains the supported way to
perform the first bootstrap.

`prepare` renders the owner environment with literal, validated substitutions
(including the `https://` issuer), verifies every required key/value, and only
then atomically installs the mode-0600 outputs. A failed API request or
template render leaves any previously valid output files unchanged. If either
output rename fails during the final commit, the staged token and owner
environment are both restored byte-for-byte before `prepare` reports failure.

The tunnel token is copied into the LXC's mode-0640 root/cloudflared file and
is not retained on PVE after the gateway finishes. The service-token output is
different: Cloudflare returns its `CF-Access-Client-Secret` only once, so the
first bootstrap writes `CF_ACCESS_CLIENT_ID` and
`CF_ACCESS_CLIENT_SECRET` to the explicitly requested mode-0600 ignored file.
Subsequent runs find the existing named token and do not require its secret;
if the local output is present, its client ID is checked against Cloudflare.
Do not print, upload, or commit either secret.

The generated `dist/owner.env` pins Helm's Cloudflare mode to the Access
team issuer and both application audience tags (`HELM_CF_ACCESS_AUDIENCES`):
the owner UI application and the `/api/v1/*` application. Helm validates
the RS256 `Cf-Access-Jwt-Assertion` against the team's `/cdn-cgi/access/certs`
endpoint and does not authorize from ordinary identity headers.

`prepare` never removes an existing one-time-PIN provider. Such providers may
remain in the account for other applications, but Helm's applications are
bound only to the restricted Cloudflare provider. A missing provider is
created with the exact API shape above; duplicate or nonconforming Cloudflare
providers stop the bootstrap instead of being guessed at or silently changed.

After a successful deploy, create the proxied CNAME and validate it:

```sh
./deploy/cloudflare.sh publish
./deploy/validate-live.sh
```

The live validator checks both Access applications and their policies, the
named tunnel status, the proxied CNAME, and Access responses for `/`,
`/api/v1/roadmap`, `/healthz`, `/readyz`, and `/openapi.json`. Health and OpenAPI are not
bypassed; an unauthenticated request must receive an Access redirect (or the
configured service-auth 401 for the API path). In CI, the validator also sends
`CF_ACCESS_CLIENT_ID` and `CF_ACCESS_CLIENT_SECRET` to `/api/v1/roadmap`
without an application bearer token and requires the origin's JSON
`unauthorized` response with the echoed `X-Request-ID`; this distinguishes the
Helm service from an Access edge error. A local health check through the
LXC loopback is part of every install and rollback.

### Service-token rotation

Service-token secrets cannot be read back from the Cloudflare API. To rotate
one, create a new token named for the rotation, add it to the API application's
`non_identity` Service Auth policy, validate an API request with the new
`CF-Access-Client-Id` and `CF-Access-Client-Secret`, then remove the old token
from the policy and revoke it. Replace the mode-0600 output only after the new
token works. Never put service credentials in `roadmap.env`, Compose, the
container image, or an agent's task data.
