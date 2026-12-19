# Helm operations

Helm is an agent-first project board. The production path is intentionally
narrow:

```text
Cloudflare Access (owner UI or agent service token)
  -> tc.shanekanterman.dev /api/v1/*
  -> roadmap-homelab Tunnel
  -> cloudflared (LXC loopback)
  -> helm.service at 127.0.0.1:8080
  -> /var/lib/roadmap/data/roadmap.db
```

The target is the unprivileged Debian 12 LXC `roadmap` (CTID 103) on
`10.0.0.20`, address `10.0.0.38/24`, one CPU, 2048 MiB RAM, and a 16 GiB
`local-lvm` root disk. The guest has no inbound application or SSH port. Its
nftables input policy is default-drop; both the application and cloudflared
connector use loopback while cloudflared makes the outbound tunnel connection.

The beta target is a second unprivileged Debian 12 LXC, `helm-beta` (CTID 106)
at `10.0.0.39/24`. Its selected hostname is the private-only
`beta-helm.home.shanekanterman.dev`; its private Tailnet route is active, no
public DNS record is allowed, and public Cloudflare provisioning is disabled.
No public Cloudflare tunnel or Access application is active. The beta private
profile permits only the homelab-edge LAN source `10.0.0.101` to the TLS
listener at `10.0.0.39:8443`; it keeps the application health/auth checks on
loopback, does not require a Tailscale interface in CT 106, and masks
`cloudflared.service`. The
`helm-beta-deploy` forced SSH account,
`/var/lib/helm-beta-deploy` host staging, and a distinct Ed25519 signing trust
under `/etc/helm-beta-deploy`. The separate guest gives beta its own database,
backups, releases, services, connector token, and runtime credentials while
allowing the stable in-guest `/var/lib/roadmap` compatibility layout.

Before beta deployment, root must provision `/etc/roadmap/tailnet-owner.env`
(`root:root`, `0600`), `/etc/roadmap/tailnet.key` (`roadmap:roadmap`, `0600`),
`/etc/roadmap/tailnet-origin.crt` (`root:root`, `0644`), and
`/etc/roadmap/tailnet-origin.key` (`roadmap:roadmap`, `0600`) inside CT 106.
The `roadmap` service reads the two private keys directly. The
signed release carries only matching paths and identity settings; it never
carries key bytes. These root-managed files back the active private Tailnet
route; the beta job automatically deploys successful `beta` pushes after its
normal checks. The optional `HELM_BETA_DEPLOY_PAUSED=true` setting is reserved
for an explicit maintenance stop.

The complete design and promotion gates are in
[`BETA_DEPLOYMENT_PLAN.md`](BETA_DEPLOYMENT_PLAN.md).

## Installing a new instance

See [development, Proxmox identity, Cloudflare Access and tunnel setup](OPERATIONS_SETUP.md) for the initial installation and service-token rotation.

## Release, backup, and rollback

### Production private profile

Use `HELM_DEPLOY_ENVIRONMENT=production-private` to build/deploy CT 103 through
the existing production gateway/account. Production remains the default public
profile for retained releases; beta still selects only CT 106. The production
verifier accepts the exact original production member set or that set plus
`validate-beta-private.sh`. It rejects beta controller members and a beta
origin in a production envelope. Install the reviewed verifier and gateway on
the PVE host before sending the new envelope.

Provision CT 103 separately from beta before deploying:

- Copy `deploy/tailnet-owner-production.env.example` to
  `/etc/roadmap/tailnet-owner.env` (`root:root`, `0600`), replacing the admin
  email with the existing production owner email. Match this file to the
  signed release owner environment; never copy beta credentials or state.
- Provision `/etc/roadmap/tailnet.key` (`roadmap:roadmap`, `0600`, at least 32
  bytes) with a production-only assertion key also held by the trusted edge.
  Provision the separate origin certificate `tailnet-origin.crt`
  (`root:root`, `0644`) and TLS key `tailnet-origin.key`
  (`roadmap:roadmap`, `0600`) in the same directory. The certificate must match
  the production hostname and key and remain valid for at least one day.
- Configure the trusted edge to verify the certificate chain and hostname for
  `10.0.0.38:8443`, sign the exact production audience, authorize approved
  owner/agent peers, and preserve bearer authorization. Never disable origin
  TLS verification. CT 103 admits only origin peer `10.0.0.101` on 8443.
- Retain the existing production Cloudflare connector/token and protected
  legacy API hostname. The new app must implement the exact legacy-origin
  compatibility policy before cutover. The installer does not rewrite remote
  tunnel ingress. Keep `HELM_BETA_SWITCH_ENABLED=false` and its legacy alias;
  production removes the switch controller.

Build a new immutable release revision for the changed profile. A retained
same-SHA directory with a different environment is rejected. The installer
preserves `/var/lib/roadmap/data/roadmap.db`, backup paths, Unix identities,
`helm.service` and compatibility aliases; it never attaches beta storage.
The assertion key and origin TLS private key stay outside the bundle. The
production release signature remains separate from edge signing.

After deployment run:

```sh
HELM_DEPLOY_ENVIRONMENT=production-private ./deploy/deploy-ci.sh private-ready
# Or inside CT 103 via an approved console:
/usr/local/sbin/helm-private-ready --profile production-private
```

The helper checks exact effective profile values, credential ownership,
certificate expiry/hostname/key match, service state, `/readyz` and a loopback
HTTP 401 without credentials. Promotion additionally requires verified edge
TLS, approved and rejected owner/agent access, scoped bearer reads/writes,
stable actor/project/task IDs, and the physical iPhone session/PWA flow.
The helper cannot prove external edge authorization or TLS trust.

Roll back with the existing production gateway and retained compatible SHA:

```sh
HELM_DEPLOY_ENVIRONMENT=production-private ./deploy/deploy-ci.sh rollback \
  <40-character-retained-production-sha>
```

Rollback switches the binary and its retained environment against the same
live database and gates on `/readyz`; it does not restore a database backup.
A private target must match its provisioned owner environment. For rollback
between private configurations, first stage the matching owner environment
and edge route/auth configuration under the deployment lock through the
approved operator procedure. A legacy public target removes the Tailnet
environment drop-in and restores its retained Cloudflare configuration;
coordinate the edge route/auth rollback and verify the existing Cloudflare
owner access before reopening that browser origin. This rollback intentionally
restores the previous browser policy, so only one write origin is promoted.
The last validated firewall policy is retained. Never weaken TLS validation
or attach CT 106 data to recover access. Verify stable IDs and post-cutover
writes after rollback; database restoration is a separate destructive recovery
procedure.

The push-to-main workflow runs checks on `homelab`, the browser suite and
container build on `homelab-heavy`, and deployment orchestration on
`homelab`. Its production concurrency is non-canceling, so a second main push
waits for the first deployment. CI builds the frontend and Go binary, creates
an immutable SHA-tagged bundle, prepares Access/tunnel resources, deploys via
the constrained PVE identity, publishes DNS, and performs live validation.

The same checks run for `beta`, but its deployment job uses only the GitHub
`beta` environment, `BETA_*` secrets, the `helm-beta` concurrency lock, and
`HELM_DEPLOY_ENVIRONMENT=beta`. Its private Tailnet deployment is active;
`cloudflare.sh prepare`, `cloudflare.sh publish`, and `validate-live.sh` still
fail closed for beta, so no public DNS or Access/tunnel resources are
provisioned. A beta push cannot invoke the production gateway because its SSH
key is forced to `/usr/local/sbin/helm-beta-deploy-gateway`.
Promotion is an explicit pull request or merge from `beta` to `main`; the
resulting `main` push remains the only automatic production trigger.

The beta environment also stores `BETA_ADMIN_EMAIL` explicitly for its private
Tailnet owner profile; beta deployment does not use Cloudflare credentials.

Read beta status or roll back a retained beta release with:

```sh
HELM_DEPLOY_ENVIRONMENT=beta ./deploy/deploy-ci.sh status
HELM_DEPLOY_ENVIRONMENT=beta ./deploy/deploy-ci.sh rollback \
  <40-character-beta-release-sha>
```

Normal deployment requires these secrets:

* `ROADMAP_CLOUDFLARE_API_TOKEN`
* `ROADMAP_DEPLOY_SSH_KEY`
* `ROADMAP_DEPLOY_KNOWN_HOSTS`
* `ROADMAP_RELEASE_SIGNING_KEY`
* `ROADMAP_CF_ACCESS_CLIENT_ID`
* `ROADMAP_CF_ACCESS_CLIENT_SECRET`

The install transaction first creates an online SQLite backup while the
application is still serving. The backup sidecars record the source
`schema_version` and embedded `migration_digest`; the complete-set check
validates those fields, the checksum, `PRAGMA integrity_check`, and
`PRAGMA foreign_key_check`. The candidate binary then runs
`schema-preflight` against a private copy of that verified backup. Only after
that copy reaches the candidate's latest schema does the installer stop the
connector and application and atomically switch `/var/lib/roadmap/current` to
the new release. The production database remains at
`/var/lib/roadmap/data/roadmap.db` and is never used as the preflight target.
After all of those gates pass, the installer emits one sanitized line on the
deploy stream before stopping either service:

```text
pre_upgrade_backup=roadmap-<timestamp>-<sha>.db source_schema=<n> candidate_schema=<n> latest_schema=<n> migration_digest=<64-hex> checksum=valid integrity=ok fk=ok preflight=ok
```

The backup value is only the retained basename (or `none` on a fresh install);
no credentials or filesystem paths are included. The root gateway leaves this
guest output attached, and the SSH/deploy-ci stream carries the proof into the
CI log. A fresh install runs the same candidate preflight against a disposable
empty SQLite source and reports source schema `0`. A failed backup, predicate,
digest, or preflight check aborts before the proof is emitted, before either
service is stopped, and before the release link changes. Binary rollback still
switches only the release link and never restores the database.
Automatic upgrades require the current `/var/lib/roadmap/data/roadmap.db`
layout. An obsolete `/var/lib/roadmap/roadmap.db` layout is refused before
either service is stopped; migrating that legacy pathname is an explicit
offline maintenance operation and is never folded into a normal deployment.
The state root, retained releases, and backups are root-owned; only the
dedicated data directory is writable by `roadmap`. Failed health or connector
checks restart the previous release only if the
[rollback writer preflight](WRITE_RECOVERY.md#choosing-a-safe-rollback-writer)
accepts it against the current data. A failed preflight leaves the service
stopped for operator recovery. Five releases and fourteen backups are
retained by default; a randomized persistent systemd timer also runs the same
verified backup helper daily. Historical backups made before schema metadata
was introduced remain valid explicit restore sources and are not silently
pruned solely because those fields are absent.

The normal server intentionally tolerates an unknown newer schema version so a
retained rollback binary can continue to start. To inspect a candidate without
touching its source database, run the explicit command against a verified
standalone backup:

```sh
/var/lib/roadmap/current/helm schema-preflight \
  /var/lib/roadmap/backups/roadmap-<timestamp>-<sha-or-manual>.db
```

`migration-preflight` is an equivalent command name. Both copy the supplied
file into a mode-0600 temporary sibling, run migrations and integrity checks on
that copy, report the final schema version/digest, and remove the copy. They
reject a live WAL source; use `helm-backup` for an online database. The
one-shot `migration-info` command reports the embedded version, digest and
supported writer capabilities without opening the database.
During the rollback window, the new backup helper may be paired with an older
retained binary that has no `migration-info`; it reuses the newest complete
backup's recorded digest (or a deterministic fresh-install compatibility
identity when no prior backup exists) and never prints credentials.

To make an explicit backup (for example before an operator migration):

```sh
ssh roadmap-deploy@10.0.0.20 \
  'status'
# Run from a PVE console or approved pct wrapper:
pct exec 103 -- /usr/local/sbin/helm-backup manual
```

To roll back to a retained release from CI or an approved operator shell:

```sh
./deploy/deploy-ci.sh rollback <40-character-release-sha>
```

The workflow also exposes this as a `workflow_dispatch` `rollback_sha` input.
Rollback validates that the release is retained, uses the same atomic link
switch, and health-checks both Helm and cloudflared. An application-health
or connector start/active failure restores the release that was active before
the request, restarts and verifies both prior services, and returns failure so
the requested rollback is never reported as successful. If that recovery also
fails, leave the guest on the prior release link and inspect both units before
retrying.

For a manual database restore, use only the root-owned helper with one
explicit retained backup path:

```sh
pct exec 103 -- /usr/local/sbin/helm-restore \
  /var/lib/roadmap/backups/roadmap-20260827T120000Z-<sha-or-manual>.db
```

The helper validates the matching checksum/metadata sidecars and both SQLite
integrity predicates, stops both services, preserves the current database as a
new recoverable `pre-restore` backup, and stages the selected source. Before
the authorization overlay, the active binary migrates that disposable staged
candidate; this is what makes old retained schema prefixes safe to restore.
Only then does the helper overlay the current authorization state (including
actor password, admin, disabled/deleted state, setup, and valid project
grants), disable and clear credentials for actors that exist only in the old
backup, and clear all sessions, application tokens, and idempotency records
before restart. The final candidate is checked again before activation.
Restore is explicit and destructive; binary-only rollback never restores a
database or runs a migration. Rotate the Cloudflare service token and any
credentials that may have been exposed by the incident; reissue agent
credentials after validation. Never swap a raw SQLite file or bypass this
helper.

### Isolated restore drill (TC-163)

To rehearse recovery without a maintenance window, run the standalone drill
from an approved operator shell with one explicit retained backup:

```sh
./deploy/helm-restore-drill.py \
  --backup /var/lib/roadmap/backups/roadmap-<timestamp>-<sha-or-manual>.db \
  --report /tmp/helm-restore-drill.json
```

The report path must be a new file; publication is atomic and no-clobber.

This TC-163 slice is intentionally SQLite-only. It does not execute a
candidate binary, apply migrations, or start an application process. The
report records external migration/startup compatibility as `not_run`.
Candidate migration and loopback readiness require a separately sandboxed
implementation (TC-164), so a successful TC-163 report is not evidence that a
new binary can open or migrate the backup.

The selected `.db`, `.sha256`, and `.metadata` files must be regular mode-0600
files with no `.`/`..` traversal or symlink path components. The filename,
checksum sidecar, UTC metadata, and optional schema/digest fields are checked
before the database is copied. The source is held open read-only and its inode,
size, timestamps, and digest are checked again after every drill path. The
isolated copy is mode 0600 inside a fresh mode-0700 directory. SQLite `integrity_check`,
`foreign_key_check`, every source table's row count, primary-key identity, and
foreign-key relationship are compared before and after the isolated copy;
`schema_migrations` must remain unchanged. A failed check removes
the disposable directory (and reports `retained: true` if an unexpected
cleanup error prevents removal) and leaves the selected source unchanged.
The retained `.db` is treated as a standalone SQLite snapshot: pending WAL/SHM
companions are not part of this artifact and are ignored during the read-only
source inspection.

The command prints exactly one sanitized JSON report. It includes check
statuses and row counts but never database values, credentials, candidate
output, or filesystem paths. It does not replace the live database, open the
live database, stop or start systemd units, run `helm-restore.sh`, or revoke
sessions/tokens. This is an isolated validation rehearsal, not a production
restore. TC-119's encrypted backup and remote/off-host repository, transfer,
retention, and scheduling work is intentionally not part of TC-163.

## Recovery checks

Useful read-only checks from the PVE host are:

```sh
pct status 103
pct exec 103 -- systemctl is-active helm.service roadmap.service cloudflared.service
pct exec 103 -- ss -ltn
pct exec 103 -- curl --fail http://127.0.0.1:8080/healthz
pct exec 103 -- curl --fail http://127.0.0.1:8080/readyz
pct exec 103 -- nft list ruleset
```

The expected listener is only `127.0.0.1:8080`; guest SSH units are masked.
If the app is healthy locally but the public URL redirects incorrectly, check
the two Access application paths and both audience tags before changing the
tunnel route. If the tunnel is unhealthy, inspect
`journalctl -u cloudflared.service` in the guest and confirm that the token
file remains mode 0640 and owned by `root:cloudflared`.

### Existing production guest metadata

CT103 currently has 1024 MiB and a 16 GiB volume on `sata-ssd`. Its root-owned,
mode 0600 `/etc/roadmap-deploy/target.env` sets `CT_MEMORY_MB=1024` and
`CT_ROOTFS_STORAGE=sata-ssd`. The fixed production gateway validates these
expectations without resizing or replacing the guest. Only those two metadata
keys are permitted; CT identity, network and signing trust remain fixed.
Beta uses its separate `/etc/helm-beta-deploy` directory and is unchanged.

The October 15 private cutover used an operator-signed archive verified against
an operation-specific protected public key before root installation. The
ordinary production gateway signing key was preserved for protected CI.
The operator private key is removed after installation; its public key,
manifest verification and backup/rollback proofs are retained privately.

### Legacy observation after private cutover

The root-owned `helm-legacy-observation.timer` records bounded aggregate usage
and backend readiness daily, without storing task content, headers or raw logs.
Its private state is `/var/lib/roadmap/operations/legacy-origin-observation.json`.
The earliest 30-day retirement review is 2026-11-14; it never removes routes.
Require migrated callers, no unexplained legacy traffic, healthy private access
and physical iPhone/PWA acceptance before TC-150 retires old API credentials.
The private owner UI and actual protected tagged-machine bearer path were
verified live. Physical iPhone installation remains an owner acceptance item.
