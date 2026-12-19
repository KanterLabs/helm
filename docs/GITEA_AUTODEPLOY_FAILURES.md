# Gitea → Coolify automatic deployment: failure contract

The `deploy` job at the end of `.gitea/workflows/ci.yml` deploys every green
push to `beta` (beta lane) and `main` (production lane). It runs only on
Gitea runners and talks only to Gitea and the Coolify API; there is no
watcher, observer or deployer VM. The deployer is
`deploy/coolify_autodeploy.py`; its isolation proofs are
`deploy/security-tests/test_coolify_autodeploy.py`.

This path replaces the per-release runtime acceptance bundle and external stop
witness of `deploy/coolify-deploy.py`. The authorization floor remains a hard
precondition: a lane deploys only when its floor is already activated at the
current minimum for exactly that lane and service, and the deployer never
writes or lowers it. Gitea's `checks`, `browser`, `race` and `container` jobs
(including the membership suites) are the required release gate.

## Pipeline failures

| # | Failure | Required behaviour |
| --- | --- | --- |
| P1 | Pull request, manual dispatch, or push to any other branch or tag | The `deploy` job is skipped; its secrets are never read. |
| P2 | Any of `checks`, `browser`, `race` or `container` fails for the revision | The `deploy` job never starts. The gate re-reads the exact SHA's statuses and refuses anything not green. |
| P3 | Branch advanced before the deploy job runs | The older run exits successfully without deploying; the newer push deploys. |
| P4 | Two pushes deploy the same lane concurrently | `ci.yml`'s per-ref concurrency never cancels `main`/`beta` runs, so deploys queue in push order. |
| P5 | Image build, smoke test or HIGH/CRITICAL scan fails | `container` fails, so nothing is pushed or deployed. |
| P6 | Image artifact missing, checksum mismatch, registry push fails or the digest cannot be read back anonymously | Deploy fails before any Coolify request. The deployed digest is the exact archive `container` built and scanned. |
| P7 | Lane is paused (`HELM_<LANE>_DEPLOY_PAUSED=true` repo variable) | The `deploy` job is skipped. |
| P8 | Registry or Coolify token leaks into logs/evidence | Tokens are passed only via environment/stdin and never echoed or saved. |
| P9 | `deploy` job widened (condition, needs, extra secret, unpinned action, other runner, privileged path) or any other `ci.yml` job reads a secret | `deploy/test-gitea-ci-policy.py` keeps every other job secret-free and `deploy/test-gitea-deploy-policy.py` admits only the reviewed `deploy` job; only `ci.yml` and the README may exist in `.gitea/workflows`. |
| P10 | Transient Gitea API error (timeout, reset, 5xx) during the gate | Retried until the gate's deadline; only a persistent error or a red/missing check fails the deploy. |
| P11 | A deploy job holds one of Helm's few runner slots while CI is still running | Impossible by construction: `deploy` starts only after every CI job has finished, so it never waits on CI and never starves CI of a runner. |

## Deployer failures

| # | Failure | Required behaviour |
| --- | --- | --- |
| D1 | Missing/invalid input, non-HTTPS API URL, credentials in URL | Refuse before any request. |
| D2 | Image is a tag, or not a Helm registry digest; SHA not 40 hex | Refuse before any request. |
| D3 | Service UUID/name, server, project/environment membership drift; extra applications or databases | Refuse before any mutation. |
| D4 | Previous `HELM_IMAGE`/`HELM_RELEASE_SHA`/floor missing, hidden, duplicated or mutable | Refuse before any mutation. |
| D5 | Floor not activated at the minimum, malformed, or bound to another lane/service | Refuse before any mutation; never write the floor. |
| D6 | Floor value changes at any point during the deploy | Stop treating the run as healthy; fail (recover if a candidate started). |
| D7 | Candidate already configured and healthy | No mutation; record `already-current`. |
| D8 | Candidate already configured but not healthy | No restart loop; fail for operator inspection. |
| D9 | Stop request does not reach a stopped status in time | Fail without patching; the previous release is left as configured. |
| D10 | Environment PATCH read-back differs from the candidate | Restore the preflighted recovery pair, start and verify it, then report failure. |
| D11 | Candidate never reaches `running:healthy` (container healthcheck covers `/healthz` and `/readyz`) | Stop, restore the preflighted recovery pair, start and verify it, then record `failed-recovery-verified`; fail. |
| D12 | Recovery also fails | Stop the service (fail closed) and record `failed-recovery-failed`. |
| D13 | Coolify API error, timeout, redirect, invalid or oversized JSON | Treated as a failure of the current stage; redirects are never followed. |
| D14 | Stop prunes the previous image | Stop always uses `docker_cleanup=false` so recovery can start it. |
| D15 | A CI-built binary differs from the binary hash an operator recorded in the lane's admission marker | Boot admission no longer pins the executable (`internal/deployadmission`); data/lock identity, uid 70541 without capabilities, NoNewPrivs, the read-only root-owned authority, the single-writer lock, floor 41 and lane still gate startup. Existing markers stay valid. |
| D16 | A candidate or recovery image lacks the writer capabilities required by the highest possible schema | Refuse before stopping the active service. Qualify a compatible recovery image for the lane. |
| D17 | The image probe fails, returns malformed metadata, or the configured pair drifts during preflight | Refuse deployment without changing service state. |

See [rollback writer selection](WRITE_RECOVERY.md#choosing-a-safe-rollback-writer) for the capability matrix, lane variables and isolated proof.
