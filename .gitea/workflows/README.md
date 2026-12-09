# Gitea workflow discovery

Gitea runs Helm's CI from [`ci.yml`](ci.yml). Gitea uses the first workflow
directory it finds, so keeping this directory on a branch prevents fallback to
the legacy workflows in `.github/workflows`. The workflow uses the shared
browser test action and uploads its evidence to the Gitea run.

[`deploy.yml`](deploy.yml) deploys every green push automatically: `beta` to
the beta lane and `main` to production. It builds, smoke-tests and scans the
image, pushes it to the Gitea registry by digest, waits for `ci.yml` to pass
for the exact revision, then pins that digest in Coolify and waits for the
container to report healthy, restoring the previous release on failure. It is
the only workflow that reads secrets (`HELM_REGISTRY_TOKEN`,
`COOLIFY_API_TOKEN`); `ci.yml` stays secret-free. Pause a lane with the repo
variable `HELM_BETA_DEPLOY_PAUSED` or `HELM_PRODUCTION_DEPLOY_PAUSED` set to
`true`. See [the failure contract](../../docs/GITEA_AUTODEPLOY_FAILURES.md).
