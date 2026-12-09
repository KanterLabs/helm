# Gitea → Coolify automatic deployment: failure contract

`.gitea/workflows/deploy.yml` deploys every green push to `beta` (beta lane)
and `main` (production lane). It runs only on Gitea runners and talks only to
Gitea and the Coolify API; there is no watcher, observer or deployer VM. The
deployer is `deploy/coolify_autodeploy.py`; its isolation proofs are
`deploy/security-tests/test_coolify_autodeploy.py`.

This path replaces the per-release runtime acceptance bundle and external stop
witness of `deploy/coolify-deploy.py`. The authorization floor remains a hard
precondition: a lane deploys only when its floor is already activated at the
current minimum for exactly that lane and service, and the deployer never
writes or lowers it. Gitea's `checks`, `browser` and `race` jobs (including
the membership suites) are the required release gate.

## Pipeline failures

| # | Failure | Required behaviour |
| --- | --- | --- |
| P1 | Push to any other branch, tag or a pull request | Workflow does not trigger; no secret is exposed to the run. |
| P2 | `ci.yml` checks/browser/race/container not all successful for the exact SHA | Deploy job waits (bounded) and fails without deploying. The image job may already have pushed that SHA's digest; an unreleased digest is never configured in Coolify. |
| P3 | Branch advanced while waiting | Older run exits successfully without deploying; the newer push deploys. |
| P4 | Two pushes deploy the same lane concurrently | Per-lane concurrency group queues them; never cancels an in-flight deploy. |
| P5 | Image build, smoke test or HIGH/CRITICAL scan fails | Nothing is pushed or deployed. |
| P6 | Registry push fails or the pushed digest cannot be read back | Deploy fails before any Coolify request. |
| P7 | Lane is paused (`HELM_<LANE>_DEPLOY_PAUSED=true` repo variable) | Deploy job is skipped. |
| P8 | Registry or Coolify token leaks into logs/evidence | Tokens are passed only via environment/stdin and never echoed or saved. |
| P10 | Transient Gitea API error (timeout, reset, 5xx) while the gate waits | Retried until the gate's deadline; only a persistent error or a red/missing check fails the deploy. |
| P9 | `deploy.yml` widened: new trigger, extra secret, unpinned action, other runner or privileged path | `deploy/test-gitea-deploy-policy.py` rejects it in the `checks` job; only `ci.yml`, `deploy.yml` and the README may exist in `.gitea/workflows`. |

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
| D10 | Environment PATCH read-back differs from the candidate | Restore the previous pair, start and verify it; fail. |
| D11 | Candidate never reaches `running:healthy` (container healthcheck covers `/healthz` and `/readyz`) | Stop, restore the previous pair, start and verify; record `failed-recovery-verified`; fail. |
| D12 | Recovery also fails | Stop the service (fail closed) and record `failed-recovery-failed`. |
| D13 | Coolify API error, timeout, redirect, invalid or oversized JSON | Treated as a failure of the current stage; redirects are never followed. |
| D14 | Stop prunes the previous image | Stop always uses `docker_cleanup=false` so recovery can start it. |
