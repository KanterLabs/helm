# Gitea workflow discovery

Gitea runs Helm's CI from [`ci.yml`](ci.yml). Gitea uses the first workflow
directory it finds, so keeping this directory on a branch prevents fallback to
the legacy workflows in `.github/workflows`. The workflow uses the shared
browser test action and uploads its evidence to the Gitea run.
