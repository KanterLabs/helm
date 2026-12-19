#!/usr/bin/env python3
"""Real-process skill update journey through an isolated local Git transport.

Failure inventory recorded before changes: split CLI modules or references can
be omitted; an old updater may fail to install its replacement; a hook import
can break; no-op updates can fetch again; credentials, unrelated hooks, session
state or trust configuration can be replaced; hook entries can be duplicated.
No live service, real credential, global Git config or actual Codex home is used.
"""
import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import sys

from client_workflow import Client, Fixture, start
from installed_profiles import exercise
from loopback_proxy import exercise as check_proxy

REPO = Path(__file__).resolve().parents[2]
SOURCE = REPO / 'skills/helm'
REMOTE = 'https://github.com/KanterLabs/helm.git'


def run(command, *, cwd=None, env=None, payload=None):
    result = subprocess.run(command, cwd=cwd, env=env, input=payload,
                            capture_output=True, text=True, timeout=90)
    assert result.returncode == 0, result.stderr[-1500:]
    return result.stdout


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--receipt', type=Path, required=True)
    parser.add_argument('--previous-revision', default='origin/main', help='Older installed client for upgrade coverage')
    parser.add_argument('--candidate', type=Path, help='Also upgrade an actively admitted older client on this server')
    parser.add_argument('--fixture-source', action='store_true', help='Publish the current skill to a disposable local repository')
    parser.add_argument('--rollback-package', type=Path, help='Save a verified client-only backup at a new path')
    args = parser.parse_args()
    real_git = shutil.which('git')
    assert real_git
    with tempfile.TemporaryDirectory(prefix='helm-skill-update-') as temporary, ExitStack() as cleanup:
        root = Path(temporary)
        source_repo = root / 'source'
        # The remote, index and all new objects belong to this fixture.
        run([real_git, 'clone', '--quiet', '--bare', '--shared', str(REPO), str(source_repo)])
        old_revision = run([real_git, 'rev-parse', '--verify', '--end-of-options', args.previous_revision + '^{commit}'], cwd=REPO).strip()
        new_revision = run([real_git, 'rev-parse', 'HEAD'], cwd=REPO).strip()
        if args.fixture_source:
            isolated = dict(PATH=os.environ['PATH'], HOME=str(root), GIT_DIR=str(source_repo),
                            GIT_INDEX_FILE=str(root / 'index'), GIT_WORK_TREE=str(root / 'package'),
                            GIT_AUTHOR_NAME='Helm fixture', GIT_COMMITTER_NAME='Helm fixture',
                            GIT_AUTHOR_EMAIL='fixture@example.invalid', GIT_COMMITTER_EMAIL='fixture@example.invalid')
            checkout = root / 'package'
            shutil.copytree(SOURCE, checkout / 'skills/helm', ignore=shutil.ignore_patterns('__pycache__', '*.pyc', '.source-revision'))
            run([real_git, 'add', '--', 'skills/helm'], cwd=checkout, env=isolated)
            tree = run([real_git, 'write-tree'], cwd=checkout, env=isolated).strip()
            new_revision = run([real_git, 'commit-tree', tree, '-m', 'Isolated package rehearsal'], cwd=checkout, env=isolated).strip()
        assert old_revision != new_revision, 'use --fixture-source to rehearse a pending skill change'
        run([real_git, '--git-dir', str(source_repo), 'update-ref', 'refs/heads/main', old_revision])
        bootstrap = root / 'bootstrap'
        bootstrap.mkdir()
        for name in ['update_skill.py', 'install_hooks.py']:
            raw = subprocess.check_output([real_git, 'show', f'{old_revision}:skills/helm/scripts/{name}'], cwd=REPO)
            (bootstrap / name).write_bytes(raw)
        git_config = root / 'gitconfig'
        git_config.write_text(f'[url "{source_repo.as_uri()}"]\n\tinsteadOf = {REMOTE}\n[protocol "file"]\n\tallow = always\n')
        trace = root / 'git-invocations.jsonl'
        wrapper_dir = root / 'bin'
        wrapper_dir.mkdir()
        wrapper = wrapper_dir / 'git'
        wrapper.write_text('#!/usr/bin/python3\nimport json,os,sys\n'
                           f'with open({str(trace)!r},"a") as f:f.write(json.dumps(sys.argv[1:])+"\\n")\n'
                           f'os.execv({real_git!r},[{real_git!r},*sys.argv[1:]])\n')
        wrapper.chmod(0o700)
        codex_directory = root / 'codex'
        target = codex_directory / 'skills/helm'
        target.parent.mkdir(parents=True)
        hooks = codex_directory / 'hooks.json'
        hooks.write_text(json.dumps({'hooks': {'PreToolUse': [{'matcher': 'fixture', 'hooks': [{'type': 'command', 'command': 'unrelated-fixture-policy'}]}]}}))
        hooks.chmod(0o600)
        protected = {codex_directory / 'config.toml': b'# synthetic trust fixture\n',
                     root / 'state/session.json': b'{"task_id":"synthetic-task"}\n',
                     root / 'credentials.json': b'{"base_url":"https://helm.example.test","token":"synthetic-fixture-token"}\n'}
        for path, contents in protected.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(contents)
            path.chmod(0o600)
        # Only synthetic paths and test credentials enter this installation.
        env = {'PATH': str(wrapper_dir) + ':' + os.environ.get('PATH', '/usr/bin:/bin'),
               'GIT_CONFIG_GLOBAL': str(git_config), 'GIT_CONFIG_NOSYSTEM': '1',
               'PYTHONDONTWRITEBYTECODE': '1', 'HELM_CONFIG': str(root / 'credentials.json')}
        env['HOME'] = str(root)
        updater = bootstrap / 'update_skill.py'
        first = json.loads(run(['python3', str(updater), '--target', str(target)], env=env))
        assert first == {'updated': True, 'revision': old_revision}
        if args.candidate:
            project_home = root / 'mixed-server'
            project_home.mkdir()
            fixture = cleanup.enter_context(Fixture(project_home).server(args.candidate.resolve(), workflow=True))
            project = fixture.project('MIX')
            token = fixture.token(fixture.agent('Legacy client', [project]), [project])
            legacy = Client(target, project_home, fixture.url, token)
            key = start(legacy, project)['key']
            handed = legacy.invoke('progress', '--task', key, '--state', 'handoff', '--next', 'Review fixture',
                                   '--message', 'Old client handoff')
            assert handed['task'].get('claimed_by'), 'old handoff must retain its original claim'
            deadline = handed['task']['claim_expires_at']
        installed_updater = target / 'scripts/update_skill.py'
        before_hooks = hooks.read_bytes()
        before_script = hashlib.sha256((target / 'scripts/helm_hook.py').read_bytes()).hexdigest()
        run([real_git, '--git-dir', str(source_repo), 'update-ref', 'refs/heads/main', new_revision, old_revision])
        second = json.loads(run(['python3', str(installed_updater), '--target', str(target)], env=env))
        assert second == {'updated': True, 'revision': new_revision}
        if args.candidate:
            assert key in json.dumps(legacy.invoke(event='SessionStart'))
            assert fixture.call('GET', '/tasks/' + key).expect(200)['claim_expires_at'] == deadline
            assert not legacy.invoke('release', '--task', key)['task'].get('claimed_by')
            assert key not in json.dumps(legacy.invoke(event='SessionStart'))
        assert hooks.read_bytes() == before_hooks
        assert hashlib.sha256((target / 'scripts/helm_hook.py').read_bytes()).hexdigest() != before_script
        for path, contents in protected.items():
            assert path.read_bytes() == contents and path.stat().st_mode & 0o777 == 0o600
        source_modules = sorted(SOURCE.glob('scripts/helm_*.py'))
        for module in source_modules:
            assert (target / 'scripts' / module.name).read_bytes() == module.read_bytes()
        assert (target / 'references/task-images.md').read_bytes() == (SOURCE / 'references/task-images.md').read_bytes()
        helper = target / 'scripts/helm.py'
        assert '--image' in run(['python3', str(helper), 'comment', '--help'], env=env)
        assert 'upload' in run(['python3', str(helper), 'attachments', '--help'], env=env)
        assert 'review' in run(['python3', str(helper), 'focus', '--help'], env=env)
        assert '--inactive-days' in run(['python3', str(helper), 'focus', 'review', '--help'], env=env)
        assert '--task' in run(['python3', str(helper), 'focus', 'assign', '--help'], env=env)
        config = json.loads(run(['python3', str(helper), 'config-check'], env=env))
        assert config['origin'] == 'https://helm.example.test'
        hook_result = json.loads(run(['python3', str(target / 'scripts/helm_hook.py')],
                                     env=env, payload='{"hook_event_name":"SessionStart"}'))
        assert isinstance(hook_result, dict)
        assert 'Focus discovery' in hook_result['hookSpecificOutput']['additionalContext']
        assert (target / '.source-revision').read_text().strip() == new_revision
        profiles = root / 'profile-tests'
        profiles.mkdir()
        profile_results = exercise(target, profiles)
        proxy_results = check_proxy(target, root)
        backup = root / 'backup/helm'
        shutil.copytree(target, backup)
        # Restore a safe package from a complete backup, with the on-disk
        # version marker and split modules, in another disposable installation.
        restore = root / 'restore/skills/helm'
        shutil.copytree(backup, restore)
        offline = dict(PATH=os.environ['PATH'], HOME=str(root), PYTHONDONTWRITEBYTECODE='1', HELM_TOKEN='offline-probe')
        check = subprocess.run([sys.executable, str(restore / 'scripts/helm.py'), 'config-check'], env=offline, text=True, capture_output=True)
        assert check.returncode == 1 and 'HELM_URL' in check.stderr
        assert (restore / '.source-revision').read_text().strip() == new_revision
        if args.rollback_package:
            shutil.copytree(backup, args.rollback_package)
        trace.write_text('')
        third = json.loads(run(['python3', str(installed_updater), '--target', str(target)], env=env))
        assert third == {'updated': False, 'revision': new_revision}
        invocations = [json.loads(line) for line in trace.read_text().splitlines()]
        assert len(invocations) == 1 and invocations[0][0] == 'ls-remote', invocations
        assert hooks.read_bytes() == before_hooks
        result = dict(result='passed',old_updater_installs_new_package=True,
                      fixture_source=args.fixture_source,installed_revision=new_revision,
                      previous_revision=old_revision,legacy_claim_preserved_and_released=bool(args.candidate),
                      complete_offline_rollback_verified=True, profile_checks=profile_results, loopback=proxy_results,
                      copied_helper_modules=len(source_modules),image_commands_import=True,
                      hook_script_updated=True,hook_configuration_preserved=True,
                      focus_commands_import=True,fresh_session_focus_reminder=True,
                      unrelated_hooks_credentials_state_and_trust_preserved=True,
                      no_op_only_checks_remote_revision=True,network='isolated local Git transport')
    args.receipt.parent.mkdir(parents=True, exist_ok=True)
    args.receipt.write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps(result))


if __name__ == '__main__':
    main()
