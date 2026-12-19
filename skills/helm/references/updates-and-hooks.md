# Skill publication and lifecycle updates

The canonical repository is Gitea; GitHub is its public mirror and the installed
skill's distribution source. Publish reviewed source changes to both. The
updater follows `KanterLabs/helm` **main**, not beta, a feature branch or a PR.
A pending PR does not update agents. Publishing this skill does not deploy an
application or change an installation's credentials.

## What updates, and when

1. The installed global session policy asks the agent to run
   `python3 scripts/update_skill.py` before substantive work. That policy injects
   instructions; it does not itself fetch GitHub or run the updater.
2. The updater checks the remote main revision. A matching `.source-revision`
   yields `updated:false` without cloning. Otherwise it fetches a sparse copy of
   `skills/helm` and replaces the complete installed directory atomically.
3. The package includes `SKILL.md`, references, all split `helm_*.py` helpers,
   `helm_hook.py`, its installer and the updater itself. Later hook invocations
   execute the new script at the existing stable command path.
4. The updater reconciles lifecycle hook entries on both update and no-op paths.
   It preserves unrelated hooks and does not edit `config.toml` or trust hashes.
   If reconciliation changes `hooks.json`, its notice asks for Codex `/hooks`
   review. A script-only update with identical hook configuration does not
   rewrite that file.

An already running agent may have read the previous instructions or imported
old Python modules. New sessions load the new skill. Run the updater explicitly
and reload instructions/restart a long-lived helper when an immediate refresh
is needed; a repository push is not a broadcast into running processes.

## Ownership boundaries

| Item | Managed by this updater? |
| --- | --- |
| Installed `skills/helm/**`, including lifecycle scripts | Yes, from GitHub main |
| Helm entries in local `hooks.json` | Reconciled additively |
| Existing credential files and task/session state outside the skill | Preserved |
| `~/.codex/hooks/global_session_policy.py` and its policy modules | No; separate local installation |
| Other skills, unrelated hooks and Codex trust configuration | No |
| Helm servers, deployment webhooks and GitHub Actions jobs | No |

Keep a global bootstrap/update policy separate from task workflow detail.
Screenshot commands, safe capture guidance and environment authentication live
inside the skill so the normal package update distributes them. Lifecycle hooks
recover task metadata and quietly refresh liveness; they never take screenshots,
upload files, provision credentials or manufacture progress.

## Verification

```sh
python3 scripts/update_skill.py
python3 scripts/helm.py comment --help
python3 scripts/helm.py attachments --help
python3 scripts/install_hooks.py
```

The second updater run should report `updated:false` for the same revision.
Review any installer change notice; do not rewrite trust configuration to hide
it. If fetching fails, retain the installed copy and report the failure.

Repository maintainers can run the process-level publication rehearsal:

```sh
python3 test/skill-updates/run.py --receipt /tmp/helm-skill-update.json
```

It runs an old installed updater against a local Git fixture, publishes the new
package, imports the split screenshot CLI and updated hook, and verifies a
remote-check-only no-op. It checks that unrelated hooks, credentials, session
state and trust configuration survive. The receipt contains no real credential
or private task content. This rehearsal does not publish source; follow it with
an actual update after GitHub main contains the reviewed change.

## Focus startup and recovery

Without a configured profile, or with `HELM_HOOKS_DISABLED=1`, hooks return
an empty response and stay offline. An incomplete profile warns on SessionStart
and stays offline for subsequent events. Run `config-check` in the same
environment as the hook to find the missing setting. A configured SessionStart
adds a brief Focus discovery reminder even without a task mapping. This static
reminder requires no API call and preserves the user's explicit scope.

Mapped sessions also recover safe task identity, operation ID, state, and
checkpoint counts. Current bounded agent notes are fetched from Helm; note
bodies are never persisted in hook state. If refresh fails, the hook warns
without exposing the private error and asks the agent to check the task.
Compaction recovery includes the same single reminder alongside that context.
When a gateway or outage prevents verification, local context remains available
with an explicit unverified warning. Confirm authority before executing work.

PostToolUse and PreCompact may refresh due liveness for an eligible mapped
task; they never perform Focus discovery/review or generate review comments.
Heartbeat is throttled, does not renew the claim, and cannot replace a
meaningful structured progress update. Before the initial snapshot,
PostToolUse may remind the agent to publish it without sending a heartbeat.
For an admitted task in Working or Verifying, a distinct PostToolUse event
with a fresh tool ID can trigger a separate renewal check. The hook checks the
server's clock and the admission fence, current actor, snapshot and version
under the same local lock as CLI updates. It renews a default 30-minute lease
in its last ten minutes. Shorter explicit durations use their last third.
Never depend on this for a launcher that supplies no activity events. See the
[worker permit](worker-runner.md) for controlled execution.

Waiting and handoff stop automatic liveness and renewal. Stop reconciles an
ended admission before requesting a durable outcome. The hook remains
fail-open when recovery data or the service is unavailable. It cannot stop
arbitrary external processes.

## Upgrade and rollback

Upgrade the complete package and keep a copy of the first verified version
that requires an explicit destination. A server rollback can use this client
with legacy progress followed by explicit release. Never restore a client
that silently chooses a server. Use the same private, complete profile across
the upgrade. Existing session metadata migrates only when its local admission
file binds that task to this origin, bearer and session. Otherwise verify the
task and obtain fresh admission.

For a pending skill revision, maintainers can rehearse a complete installation
and restoration from an isolated Git repository. The publication fixture
never changes the canonical repository or installed skills.

```sh
python3 test/skill-updates/run.py --fixture-source --previous-revision e36fc3b \
  --candidate /path/to/candidate/helm \
  --receipt .artifacts/skill/update.json --rollback-package .artifacts/skill/backup/helm
python3 test/skill-updates/client_workflow.py \
  --package .artifacts/skill/backup/helm --baseline /path/to/previous/helm \
  --candidate /path/to/candidate/helm --receipt .artifacts/skill/workflow.json
```

Supply an unused backup path and preserve its `.source-revision` marker.
For a release revision, run without `--fixture-source` and verify the actual
published main revision separately.
