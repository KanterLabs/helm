#!/usr/bin/env python3
"""P31. Exercise real migration metadata and deployment transactions locally.

Failure inventory before implementing the guard:
* additive SQLite startup silently allows a writer that ignores reviews,
  project limits or pending alert ownership; the gate could trust the schema
  number alone, accept malformed/duplicate capabilities or skip a WAL change.
* missing/unreadable data, a future or gapped migration ledger, swapped paths,
  missing runtime metadata or expired probe must fail before a release switch.
* Coolify may reconfigure an old candidate, restore an incompatible image after
  a migrated start (including a lost start reply), or trust an explicit
  recovery image without checking it. Earlier lanes and safe recovery must work.
* The retained guest script could stop the existing app before discovering
  the mismatch, or package a guard that only works in the source checkout.
Only use synthetic, temporary data. No live Coolify API, registry or unit calls.
"""
from argparse import ArgumentParser
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory

from agent_admission_fixture import Fixture

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / 'deploy'
GUARD = DEPLOY / 'rollback_preflight.py'
sys.path[:0] = [str(DEPLOY / 'security-tests'), str(ROOT / 'test/deployment-policy')]
import test_coolify_autodeploy as auto
import fixture as protected

CAPS = ['work-requests-v1', 'project-capacity-v1', 'external-alerts-v1']
APPROVED = 'ghcr.io/kanterlabs/helm@sha256:' + 'c' * 64


def metadata(binary):
    return subprocess.check_output([str(binary), 'migration-info'], text=True, timeout=10)


def controller(root, old, candidate, report):
    # Run both production transitions with the existing synthetic Coolify
    # transport. The probe maps each immutable test digest to its real binary.
    def run(name, prior, next_image, recovery=None, healthy=False, expect='refused'):
        c = auto.FakeCoolify()
        if healthy:
            c.healthy.add(auto.NEW_IMAGE)
        c.healthy.add(APPROVED)
        clock = auto.Clock()
        overrides = {} if not recovery else {
            'HELM_PRODUCTION_RECOVERY_IMAGE': APPROVED, 'HELM_PRODUCTION_RECOVERY_SHA': '3' * 40}
        config = auto.autodeploy.Config.from_env(auto.environ(root, **overrides))
        control = auto.autodeploy.Deployer(config, transport=c, monotonic=clock.monotonic, sleep=clock.sleep)
        available = {auto.NEW_IMAGE: next_image, auto.OLD_IMAGE: prior, APPROVED: recovery}
        control.image_probe = lambda image: available[image]
        try:
            control.deploy()
        except auto.autodeploy.DeployError:
            pass
        result = control.evidence
        assert auto.TOKEN not in json.dumps(result)
        report[name] = {'status': result['status'], 'starts': len(c.started), 'mutations': len(c.mutations())}
        assert expect == result['status'], name
        if expect == 'refused':
            assert c.mutations() == [] and not c.started, name
        if expect == 'failed-recovery-verified':
            assert c.started == [auto.NEW_IMAGE, APPROVED if recovery else auto.OLD_IMAGE], name
    run('rollback_to_045', candidate, old, healthy=True)
    run('upgrade_without_safe_fallback', old, candidate, healthy=True)
    run('unqualified_explicit_fallback', candidate, candidate, old, healthy=True)
    run('failed_migrated_start_recovers', old, candidate, candidate, expect='failed-recovery-verified')
    run('current_recovery', candidate, candidate, expect='failed-recovery-verified')
    run('earlier_lane', old, old, expect='failed-recovery-verified')
    run('missing_probe', candidate, '', healthy=True)
    run('duplicate_writer_info', candidate, candidate + 'writer_capabilities=' + ','.join(CAPS) + '\n')
    for cap in CAPS:
        lacking = candidate.replace(','.join(CAPS), ','.join(c for c in CAPS if c != cap))
        run('missing_' + cap, candidate, lacking, healthy=True)
    for valid in (False, True):
        world = protected.World(root)
        world.image_probe = {protected.OLD['image']: old, protected.CANDIDATE['image']: candidate,
                             protected.RECOVERY['image']: candidate if valid else old}.__getitem__
        world.bad_candidate = True
        error, data = world.run()
        assert error
        report['protected_recovery_' + str(valid)] = {'status': data['status'], 'starts': len(world.starts)}
        if valid:
            assert world.active == protected.RECOVERY and data['status'] == 'failed-recovery-verified'
        else:
            assert world.mutations() == [] and not world.starts


def cli(database, binary, expected, name, report):
    def files():
        return {p.name for p in database.parent.glob(database.name + '-*')}
    sidecars = files()
    before = sha256(database.read_bytes()).hexdigest() if database.is_file() else None
    proc = subprocess.run([sys.executable, '-I', '-B', str(GUARD), '--database', str(database),
                           '--binary', str(binary)], capture_output=True, text=True, timeout=20)
    result = json.loads(proc.stdout)
    assert str(database) not in proc.stdout + proc.stderr
    after = sha256(database.read_bytes()).hexdigest() if database.is_file() else None
    report[name] = {'exit': proc.returncode, 'unchanged': before == after, 'status': result['status']}
    assert before == after and (proc.returncode == 0) == expected, name
    assert files() == sidecars, f'preflight changed SQLite sidecars for {name}'
    if expected:
        assert result['status'] == 'compatible'
    elif name.startswith('deny_0'):
        assert 'work-requests-v1' in proc.stderr, name


def guest(root, database, baseline, candidate, report):
    state = root / 'state'
    config = root / 'config'
    config.mkdir()
    data = state / 'data'
    data.mkdir(parents=True)
    shutil.copyfile(database, data / 'roadmap.db')
    for sha, binary in [('1' * 40, candidate), ('2' * 40, baseline)]:
        path = state / 'releases' / sha
        path.mkdir(parents=True)
        shutil.copyfile(binary, path / 'helm')
        (path / 'helm').chmod(0o755)
        (path / 'helm.sha256').write_text(sha256(binary.read_bytes()).hexdigest() + '  helm\n')
        (path / 'roadmap.env').write_text('HELM_RELEASE_SHA=' + sha + '\nHELM_DB=' + str(data / 'roadmap.db') + '\n')
    (state / 'current').symlink_to(state / 'releases' / ('1' * 40))
    state.chmod(0o755)
    shutil.copyfile(state / 'current' / 'roadmap.env', config / 'roadmap.env')
    # As in the existing guest journey, only ownership checks are elided in
    # the temporary unprivileged copy. The systemctl shim must never be called.
    script = root / 'rollback'
    command = 'source <(sed -n "/^bundle_rollback_helper()/,/^}/p" "$1"); bundle_rollback_helper "$2" "$3"'
    subprocess.run(['bash', '-eu', '-c', command, 'fixture', str(DEPLOY / 'build-bundle.sh'),
                    str(DEPLOY), str(script)], check=True, timeout=10)
    script.write_text(''.join(line for line in script.read_text().splitlines(True)
                               if not any(text in line for text in ['must run as root', 'state directory owner is invalid',
                                                                    'deployment lock owner is invalid'])))
    shim = root / 'systemctl'
    shim.write_text('#!/bin/sh\ntouch "$HELM_STATE_DIR/unexpected-switch"\nexit 1\n')
    shim.chmod(0o755)
    env = dict(PATH=f'{root}:/usr/bin:/bin', HELM_STATE_DIR=str(state), HELM_CONFIG_DIR=str(config))
    for mode in ('explicit', 'installer', 'current'):
        args = ['2' * 40] if mode == 'explicit' else ['--check-writer', ('1' if mode == 'current' else '2') * 40]
        proc = subprocess.run(['bash', str(script), *args], env=env, capture_output=True, timeout=20)
        report['guest_' + mode] = {'exit': proc.returncode, 'switched': (state / 'unexpected-switch').exists()}
        assert (proc.returncode == 0) == (mode == 'current'), mode
        if mode != 'current':
            assert b'work-requests-v1' in proc.stderr
        assert not (state / 'unexpected-switch').exists()
        assert (state / 'current').resolve().name == '1' * 40


def image_check(root, candidate, report):
    # Keep the candidate in a local disposable image. Exercise the real
    # non-networked Docker runner using a local image ID without a pull.
    from rollback_preflight import image_metadata
    archive = root / 'candidate.tar'
    with tarfile.open(archive, 'w', dereference=True) as tar:
        tar.add(candidate, arcname='usr/local/bin/helm')
        # Ordinary Linux development builds may link libc. Include the
        # interpreter and resolved libraries only for this private probe.
        deps = subprocess.run(['ldd', str(candidate)], capture_output=True, text=True, timeout=10)
        if deps.returncode == 0:
            for token in deps.stdout.split():
                if token.startswith(('/lib/', '/lib64/', '/usr/lib/', '/usr/lib64/')):
                    tar.add(token, arcname=token.lstrip('/'), recursive=False)
    image = subprocess.check_output(['docker', 'image', 'import', str(archive)], text=True, timeout=60).strip()
    try:
        assert image_metadata(image) == metadata(candidate)
        report['local_image'] = {'metadata_matches': True}
    finally:
        subprocess.run(['docker', 'image', 'rm', image], check=True, stdout=subprocess.DEVNULL, timeout=30)


def journey(root, baseline, candidate, report):
    server = Fixture(root)
    with server.server(baseline):
        server.project('FLOOR')
    old, current = metadata(baseline), metadata(candidate)
    assert 'latest_schema_version=45\n' in old
    controller(root, old, current, report)
    cli(server.db_path, baseline, True, 'allow_045', report)
    for number in range(46, 49):
        with closing(sqlite3.connect(server.db_path, isolation_level=None)) as db:
            # Leave the newly applied version in a live WAL during the probe.
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('PRAGMA wal_autocheckpoint=0')
            migration, = (ROOT / 'internal/db/migrations').glob(f'{number:03}_*.sql')
            db.executescript(migration.read_text())
            db.execute("INSERT INTO schema_migrations VALUES (?, 'synthetic')", (number,))
            cli(server.db_path, baseline, False, f'deny_{number:03}', report)
            cli(server.db_path, candidate, True, f'allow_{number:03}', report)
            if number == 48:
                # A stopped copy with an unapplied WAL must retain that
                # transaction even when no shared-memory file was copied.
                snapshot = root / 'interrupted.db'
                shutil.copyfile(server.db_path, snapshot)
                shutil.copyfile(str(server.db_path) + '-wal', str(snapshot) + '-wal')
                cli(snapshot, baseline, False, 'deny_048_uncheckpointed', report)
                cli(snapshot, candidate, True, 'allow_048_uncheckpointed', report)
    guest(root, server.db_path, baseline, candidate, report)
    with closing(sqlite3.connect(server.db_path, isolation_level=None)) as db:
        db.execute("INSERT INTO schema_migrations VALUES (49,'synthetic')")
        cli(server.db_path, candidate, False, 'future', report)
        db.execute('DELETE FROM schema_migrations WHERE version IN (47,49)')
        cli(server.db_path, candidate, False, 'gap', report)
    cli(root / 'missing.db', candidate, False, 'missing', report)


if __name__ == '__main__':
    parser = ArgumentParser()
    parser.add_argument('baseline', type=Path)
    parser.add_argument('candidate', type=Path)
    parser.add_argument('artifact', type=Path)
    parser.add_argument('--image', action='store_true', help='Also probe a Linux candidate in a local scratch image')
    args = parser.parse_args()
    evidence = {}
    try:
        with TemporaryDirectory(prefix='helm-rollback-floor-') as tmp:
            journey(Path(tmp), args.baseline.resolve(), args.candidate.resolve(), evidence)
            if args.image:
                image_check(Path(tmp), args.candidate.resolve(), evidence)
    finally:
        args.artifact.parent.mkdir(exist_ok=True, parents=True)
        args.artifact.write_text(json.dumps(evidence, indent=2) + '\n')
