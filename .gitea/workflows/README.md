# Gitea workflow discovery

Gitea runs Helm's CI from [`ci.yml`](ci.yml). Gitea uses the first workflow
directory it finds, so keeping this directory on a branch prevents fallback to
the legacy workflows in `.github/workflows`. The workflow uses the shared
browser test action and uploads its evidence to the Gitea run.

The final `deploy` job in [`ci.yml`](ci.yml) deploys every green push
automatically: `beta` to the beta lane and `main` to production. It starts
only after `checks`, `browser`, `race` and `container` pass, so it never holds
a runner while CI runs. It loads the exact image archive `container` built
and scanned, checks its digest, publishes it to the Gitea registry, confirms
the revision is still the branch tip, then pins the digest in Coolify and
waits for the container to report healthy, restoring the previous release on
failure. It is the only job that reads secrets (`HELM_REGISTRY_TOKEN`,
`COOLIFY_API_TOKEN`); every other job stays secret-free. Pause a lane with
the repo variable `HELM_BETA_DEPLOY_PAUSED` or `HELM_PRODUCTION_DEPLOY_PAUSED`
set to `true`. See [the failure contract](../../docs/GITEA_AUTODEPLOY_FAILURES.md).
