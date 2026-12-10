# Preparing a Helm production release

> **Deploys are automatic on Gitea.** A push to `beta` deploys private beta
> and a merge to `main` deploys production, through the final `deploy` job of
> [`.gitea/workflows/ci.yml`](../.gitea/workflows/ci.yml) once that
> revision's other CI jobs pass. No watcher or deployer VM is involved, and
> a failed deploy restores the previous release. GitHub Actions no longer
> deploys; steps below that mention GitHub CI or deployments describe the
> retired path. Failure contract:
> [GITEA_AUTODEPLOY_FAILURES.md](GITEA_AUTODEPLOY_FAILURES.md).

The main entry point is:

```sh
make prepare-release VERSION=v0.2.2
```

Choose the next unused stable version. The command prepares a PR into `main`
from the exact private-beta revision that passed CI and is currently ready.
It writes `VERSION`, a small `.helm-release.json` manifest, versioned release
notes, and a fresh Unreleased page in an isolated Git worktree. It publishes
the release branch to canonical Gitea first, then GitHub, and opens one PR.
Rerunning reuses the matching branch and PR.

**Preparation never checks out or pushes `main`, merges a PR, creates a
version tag, or deploys production.** Your current branch and uncommitted
files remain untouched. Uncommitted local work is not included: the source is
the explicitly reported remote beta SHA, not an implicit snapshot of disk.

> **Gitea cutover status.** Gitea now builds, tests and deploys both lanes:
> every green push to `beta` deploys beta and every green push to `main`
> deploys production ([`.gitea/workflows/ci.yml`](../.gitea/workflows/ci.yml)).
> GitHub is a mirror. `make release-status` reads Gitea. `prepare-release` and
> `finish-release` still read GitHub Actions runs and GitHub pull requests, so
> they stop with "CI has not passed" until they move to Gitea (item H8 in the
> [Gitea CI migration plan](GITEA_CI_MIGRATION_PLAN.md)). Until then, promote a
> tested beta with a Gitea pull request from a promotion branch into `main`.

## The everyday path

1. Commit the local work you want to test, then run `make publish-beta`.
   This requires a clean checkout and fast-forwards `beta` on Gitea and GitHub
   in that order. Gitea CI builds, tests and deploys private beta.
2. Run `make release-status` until beta reports **Deployed**, then test the
   private beta. See [Checking beta and production](#checking-beta-and-production).
3. Run `make prepare-release VERSION=v0.2.2`. Review its PR, release notes,
   and pre-merge checklist. Required `checks`, `browser`, `race`, and
   `container` checks still run on the release PR.
4. Merge the reviewed PR into `main`. **This is the production deployment
   action.** The existing CI builds and deploys its exact merge revision
   through the protected production environment.
5. Once production is ready, run `make finish-release VERSION=v0.2.2`.
   It verifies the PR merge, unchanged prepared tree, successful main CI,
   deployment artifact, and exact live production revision. It then
   fast-forwards canonical Gitea `main` to that protected merge, publishes
   matching version tags and release notes on both hosts, and records the
   deployed immutable image digest in the release notes.
6. Check the Helm cards covered by the release, including work integrated
   through an earlier PR. On each card whose acceptance criteria passed,
   record the release tag and the verifying check, then select **Complete**.
   For an outstanding check, record who will run it and when to follow up.

The final command does not deploy anything. It refuses to tag a newer,
unrelated `main` commit or publish after a failed deployment. Repeating it
finishes a matching partial publication; conflicting tags or notes are never
overwritten. Keep the release branch until publication finishes.

## Checking beta and production

```sh
make release-status          # or: python3 deploy/release.py status
```

Status is read-only, needs no token and is safe to poll. For each lane it
reads the branch tip on Gitea, the canonical host, and reports on that exact
commit:

```text
beta (beta): 7d0a0702cd5b216df95d0f8645e2a792f8d5b14c
  Deployed: https://beta-helm.home.shanekanterman.dev serves this revision and is ready.
  Jobs: checks success, browser success, race success, container success, deploy success
  Run: https://gitea.home.shanekanterman.dev/KanterLabs/helm/actions/runs/1790
  Image: gitea.home.shanekanterman.dev/kanterlabs/helm@sha256:c288…
```

`beta` deploys to the beta lane and `main` to production. The first line under
each branch is the verdict:

| Verdict | Meaning | What to do |
| --- | --- | --- |
| **Deployed** | `checks`, `browser`, `race`, `container` and `deploy` passed for this commit, the site's `/healthz` and `/readyz` report this exact revision and ready, and the deploy evidence agrees. | Nothing; the lane is live. |
| **CI running** | A required job is pending or has not reported yet. | Wait and rerun. Never treat an older green run as this one. |
| **CI failed** | A required job failed or errored. Each failed job's Gitea link is shown. | Open the link, fix, and publish again. |
| **Deploying** | CI passed and the `deploy` job is running. | Wait; a deploy can take several minutes. |
| **Deploy not run** | CI passed but `deploy` has not run. It may still be queued, or the lane is paused by the `HELM_BETA_DEPLOY_PAUSED` or `HELM_PRODUCTION_DEPLOY_PAUSED` repository variable. | Check the run and the variable. |
| **Deploy failed** | The `deploy` job failed. It restores the previous image on failure. | Read the [deploy failure contract](GITEA_AUTODEPLOY_FAILURES.md) and the job log. |
| **Not live** | The deploy job passed, but the site is unreachable or not ready, serves another revision, or the deploy evidence contradicts the job. A newer push can also supersede the revision. | Read the reason shown; rerun after any newer push finishes. |
| **Unknown** | Gitea could not be read. The other lane still reports. | Check connectivity to Gitea and rerun. |

Other lines:

- **Jobs** shows every required job's state, and **Run** links the Gitea run.
- **Image** is the immutable digest from the deploy job's evidence artifact.
  Gitea keeps that artifact for a limited time (currently about a week). After
  it expires, status still reports **Deployed** when CI, deploy and the live
  site agree, and says the evidence is unavailable.
- **GitHub mirror** appears when GitHub's branch tip differs from Gitea's. The
  mirror lagging never changes the verdict.

What it reads, all public Gitea or site endpoints: the branch tip on each
remote, the commit's `Helm CI / <job> (push)` statuses, the `helm-deploy-<sha>`
artifact's `deployment.json`, and the lane's `/healthz` and `/readyz`.
The command exits 0 whenever it can print a report, whatever the verdict.

## Preview, notes, and interrupted work

```sh
python3 deploy/release.py prepare v0.2.2 --dry-run
python3 deploy/release.py prepare v0.2.2 --notes /path/to/reviewed-notes.md
```

By default, notes come from `docs/releases/unreleased.md` on tested beta.
Its old heading and release preamble are replaced. Custom notes are limited
to 12,000 bytes to leave room for deployment details; every generated file
stays at most 20,000 bytes. `VERSION` is the production release identifier;
the web package's internal build version is not changed.

The command prints the isolated checkout location under the repository's
Git common directory. It never resets an existing release branch or deletes
a conflicted checkout. If `main` adds application code absent from beta,
merge it into beta and validate/deploy beta before preparing again. Changes
limited to release metadata can be reconciled during preparation.

After an interrupted push or PR creation, rerun the same preparation command.
If beta/main changed or a branch no longer matches its recorded inputs,
inspect the retained checkout rather than forcing a retry. A manual edit to
release notes is supported when it is committed on the release branch and
published consistently to both hosts; application changes require another
beta validation. Do not change the manifest's recorded source revisions.

## Data-preservation gate before merging

The preparation command does **not** claim that a production backup or
migration rehearsal happened. Its PR includes explicit checklist items for:

- A fresh verified production backup and the currently retained rollback image.
- For changes under `internal/db`, an upgrade rehearsal on a populated copy
  and readiness with the retained image against the upgraded copy.
- Review of release notes, the diff, and the required PR checks.

Follow the current [Coolify backup and rollback procedure](../deploy/coolify/README.md#backup-and-rollback).
Capture the backup timestamp and verification evidence in the PR before
merging. Production keeps its own database, credentials, and account state;
**never copy fake beta tasks to production**. Failed deployment rolls back
the image, not the database. Destructive restore is a separate operation.

## Requirements and host roles

Run on the Linux development host with Python 3.11+, Git, authenticated `gh`,
tailnet connectivity, and the installed Infisical access helper. The command
requests only `lab:/gitea:gitea_token` through that helper. A deliberately
injected `GITEA_TOKEN` is also supported. Secrets stay in process memory and
are never placed in command arguments, Git configuration files, or artifacts.

The remote names and URLs must be exactly:

- `gitea`: `https://gitea.home.shanekanterman.dev/KanterLabs/helm.git`
- `origin`: `https://github.com/KanterLabs/helm.git`

Gitea is canonical: it runs CI and deploys both lanes. `publish-beta` and
`prepare-release` still publish branches to Gitea first and GitHub second.
`prepare-release` and `finish-release` were written for the earlier flow, in
which the protected-main merge and its deployment happened on GitHub; see the
cutover note at the top. `release-status` shows any GitHub mirror drift.
The commands do not bypass protection or use force pushes.

These commands reuse the existing CI and Coolify service. They do not change
runner tiers, deployment credentials, service configuration, or database mounts.

## Repeatable verification

`make release-test` runs the command flow and every release-status verdict
against disposable real Git repositories and local HTTP service fixtures. CI
does not run it; run it after changing `deploy/release*.py`. Evidence is written to
`.artifacts/release-pipeline/` (`result.json`, `failure-paths.json` and
`status.json`); use an explicit fresh directory
when repeating:

```sh
python3 test/release-pipeline/run.py .artifacts/release-pipeline-repeat
```

The [failure contract](RELEASE_PIPELINE_FAILURES.md) explains the boundaries.
The fixture tests do not create a real release, merge main, or touch live data.
