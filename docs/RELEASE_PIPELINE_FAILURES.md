# Release preparation failure contract

Recorded before implementation. The entry point prepares a protected-main PR;
it never merges that PR or deploys production. Publication is a separate action
after the existing main deployment has completed.

| Failure | Required outcome |
| --- | --- |
| Wrong repository/remotes or missing authentication | Stop before writes; never expose credentials. |
| Local dirty files, detached checkout, or a different local branch | Prepare from the explicitly reported, deployed remote beta SHA in an isolated worktree; never stage or discard local work. Publishing local beta requires a clean checkout. |
| Gitea and GitHub branch tips differ | Stop with the exact ref that needs reconciliation; never force-push. A matching partial release-branch/tag publication may resume. |
| Beta CI pending, failed, missing deployment evidence, or live revision differs | Stop before preparing the release. Never substitute a previous successful run. |
| Invalid, reused, or older version | Stop. Never move an existing tag or overwrite another release. |
| Main contains application changes absent from tested beta | Refuse promotion; merge main into beta, test and deploy beta first. Release metadata alone may be reconciled. |
| Merge conflict | Preserve the isolated checkout for inspection and stop without changing the caller's checkout. |
| Branch advances during preparation | Recheck both remotes before publishing; stop on drift. Protected-main checks remain authoritative at merge time. |
| Release branch already exists | Validate its manifest, candidate ancestry, version, and allowed metadata-only diff; reuse it or stop. Never reset it. |
| Mirror push or PR creation fails after canonical push | Retain the branch and report a resumable failure. Rerunning must not duplicate PRs or commits. |
| Missing or oversized notes | Stop. Never invent feature descriptions or claim unperformed validation. Keep every authored file at most 20,000 bytes. |
| Schema or migration-engine changes | Identify them explicitly in the PR. Require populated-data upgrade and retained-binary compatibility evidence before merge; do not claim they have been verified by preparation. |
| Production backup is absent or stale | The PR's pre-merge checklist requires a fresh verified backup. Preparation itself never accesses or replaces production data. |
| Release PR unmerged, main CI pending/failed, or production not on its merge SHA | Refuse version publication. Never tag whatever happens to be current main. |
| Unexpected merge tree or mismatched release manifest | Refuse publication. |
| Tag/release exists at a different SHA or with different notes | Refuse to overwrite. Matching partial publication resumes safely. |
| Production deploy fails | Existing Coolify deployment restores only the previous image. Never restore a database automatically. |

The repeatable command test uses actual isolated Git repositories and a local
HTTP fixture for GitHub/Gitea/readiness responses. It captures the resulting
refs, release manifests, command output, and call history without credentials.
It must prove dry-run/preparation cannot mutate main or create version tags,
that uncommitted caller files survive, and that successful publication uses the
verified production merge commit. Network fixtures cannot prove real host
backup or migration behavior; those remain explicit pre-merge evidence gates.

## Release status from Gitea

Recorded before `release-status` moved from GitHub Actions to Gitea (plan item
H8 in [the Gitea CI migration plan](GITEA_CI_MIGRATION_PLAN.md)). Gitea runs CI
and deploys both lanes; GitHub is a mirror. Status is read-only and must work
without a token, so it is safe to poll.

| Failure | Required report |
| --- | --- |
| A required job (`checks`, `browser`, `race`, `container`) failed or errored | **CI failed**, naming each failed job and linking its Gitea job. |
| A required job is pending or has not reported yet | **CI running**, naming the jobs still waiting. Never report an older green run. |
| CI passed but `deploy` failed or errored | **Deploy failed**, linking the deploy job. |
| CI passed but `deploy` has not reported (queued, paused or skipped) | **Deploy not run**, naming the `HELM_*_DEPLOY_PAUSED` variable to check. |
| Deploy passed but the live site serves another revision or is not ready | **Not live**, showing the revision the site reports. A newer push may have superseded it. |
| The live site is unreachable | **Not live**, saying the site could not be reached. |
| Deploy evidence reports a failed or refused deployment, another revision or lane, or an image that is not an immutable Helm registry digest | **Not live**: evidence contradicts the deploy job. |
| Deploy evidence has expired or was never uploaded | **Deployed** when CI, deploy and the live site agree, with a note that evidence is unavailable. |
| An evidence download link points outside the Gitea API | Ignore it and treat the evidence as unavailable. |
| Gitea is unreachable or returns an unexpected shape | **Unknown** for that lane, with the reason; the other lane still reports. |
| GitHub's branch tip differs from Gitea's | Report from Gitea, the canonical host, and note the GitHub tip. Never fail status for mirror lag. |
| `GITEA_TOKEN` is absent | Status still runs; it reads only public Gitea data and never starts the secret helper. |
