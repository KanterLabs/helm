"""P30 and the first half of J20: back up a populated, running lane and recover
it into a fresh directory using the existing lane backup, attachment manifest,
runtime archive and restore drill. Failure inventory items 1-11.
"""
from contextlib import closing
import datetime
import io
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tarfile
import time

COOLIFY = None  # set by configure(); the directory holding the existing tools
DRILL = None
W = None        # the shared world module


def configure(world_module):
    global W, COOLIFY, DRILL
    W = world_module
    COOLIFY = W.REPO / 'deploy/coolify'
    DRILL = W.REPO / 'deploy/helm-restore-drill.py'


def reap_containers(fragment):
    """Remove snapshot containers this run started, matched by its own scratch
    mount. A killed `docker run` client leaves its container running."""
    if not shutil.which('docker'):
        return 0
    listed = subprocess.run(['docker', 'ps', '-q'], capture_output=True, text=True, timeout=60)
    removed = 0
    for ident in listed.stdout.split():
        mounts = subprocess.run(['docker', 'inspect', '--format', '{{range .Mounts}}{{.Source}} {{end}}', ident],
                                capture_output=True, text=True, timeout=60).stdout
        if str(fragment) in mounts:
            subprocess.run(['docker', 'rm', '-f', ident], capture_output=True, timeout=120)
            removed += 1
    return removed


def tool(script, *args, expect=True, timeout=120, scratch=None):
    process = subprocess.Popen([sys.executable, str(script), *map(str, args)], stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True, start_new_session=True)
    try:
        process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.communicate()
        if scratch:
            reap_containers(scratch)
        raise AssertionError(f'{Path(script).name} did not finish within {timeout} seconds') from None
    assert (process.returncode == 0) == expect, (
        f'{Path(script).name} exited {process.returncode}, expected {"success" if expect else "failure"}')
    return process


def snapshot_image():
    """Find a way to give the lane backup its kernel read-only source mount.

    Order: an operator-supplied image, then root's mount namespace, then a
    throwaway image layered on a local Python base with no network. Returns
    (image, mode, cleanup). With none available the caller degrades openly.
    """
    supplied = os.environ.get('HELM_BACKUP_TEST_IMAGE')
    if supplied:
        return supplied, 'container-readonly-mount (supplied image)', None
    if os.geteuid() == 0 and shutil.which('unshare'):
        return None, 'private-mount-namespace', None
    if not shutil.which('docker'):
        return False, None, None
    listed = subprocess.run(['docker', 'images', '--format', '{{.Repository}}:{{.Tag}}'],
                            capture_output=True, text=True, timeout=60)
    bases = [name for name in listed.stdout.split() if name.startswith('python:3.') and name.endswith('-slim')]
    if listed.returncode != 0 or not bases:
        return False, None, None
    tag = f'helm-qualification-snapshot:{os.getpid()}'
    dockerfile = f'FROM {sorted(bases)[-1]}\nRUN ln -s /usr/local/bin/python3 /usr/bin/python3\n'
    built = subprocess.run(['docker', 'build', '--network', 'none', '--pull=false', '-q', '-t', tag, '-'],
                           input=dockerfile, capture_output=True, text=True, timeout=300)
    if built.returncode != 0:
        return False, None, None

    def cleanup():
        subprocess.run(['docker', 'image', 'rm', '-f', tag], capture_output=True, timeout=120)
    return tag, 'container-readonly-mount (throwaway local image)', cleanup


def lane_backup(lane, stamp, image, mode):
    """Run the existing lane backup. Returns the snapshot mode that ran."""
    if image is not False:
        args = ['--base', lane.base, '--lane', lane.name, '--stamp', stamp]
        if image:
            args += ['--snapshot-container-image', image]
        tool(COOLIFY / 'backup.py', *args, scratch=lane.base)
        return mode
    # Degraded: no read-only mount is available to this user. Every other step
    # (GC pin, attachment capture, runtime archive, receipt) is the real tool;
    # only the snapshot is replaced by SQLite's online backup of the source.
    script = lane.base / 'degraded-backup.py'
    script.write_text('''import sqlite3, sys
from contextlib import closing
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import backup, snapshot_database
def create(source, output, container_image=None):
    with closing(sqlite3.connect((Path(source) / 'roadmap.db').as_uri() + '?mode=ro', uri=True, timeout=30)) as src:
        with closing(sqlite3.connect(output, timeout=30)) as dst:
            src.backup(dst, pages=256, sleep=.05)
            dst.execute('PRAGMA journal_mode=DELETE')
snapshot_database.create = create
backup.main(['--base', sys.argv[2], '--lane', sys.argv[3], '--stamp', sys.argv[4]])
''')
    tool(script, COOLIFY, lane.base, lane.name, stamp)
    return 'online-backup-of-writable-source (DEGRADED: no kernel read-only mount)'


def tree_digests(root):
    return {str(path.relative_to(root)): W.sha256_file(path) for path in sorted(Path(root).rglob('*')) if path.is_file()}


def retained_set(snapshot_db, folder, binary):
    """Companions in the retained-backup format the restore drill validates."""
    folder.mkdir(mode=0o700)
    stamp = datetime.datetime.now(datetime.timezone.utc)
    target = folder / f"roadmap-{stamp.strftime('%Y%m%dT%H%M%SZ')}-manual.db"
    shutil.copyfile(snapshot_db, target)
    info = W.migration_info(binary)
    with closing(W.open_readonly(target)) as db:
        version = db.execute('SELECT max(version) FROM schema_migrations').fetchone()[0]
    checksum = target.with_name(target.name + '.sha256')
    metadata = target.with_name(target.name + '.metadata')
    checksum.write_text(f'{W.sha256_file(target)}  {target.name}\n')
    metadata.write_text(f"release_sha=manual\ncreated_at={stamp.strftime('%Y-%m-%dT%H:%M:%SZ')}\n"
                        f"schema_version={version}\nmigration_digest={info['migration_digest']}\n")
    for path in (target, checksum, metadata):
        path.chmod(0o600)
    return target


def drill(backup, workspace, report, expect=True):
    workspace.mkdir(mode=0o700, exist_ok=True)
    result = subprocess.run([sys.executable, str(DRILL), '--backup', str(backup), '--workspace-dir', str(workspace),
                             '--report', str(report)], capture_output=True, text=True, timeout=300)
    document = json.loads(result.stdout)
    assert (result.returncode == 0 and document['status'] == 'ok') == expect, (
        f"restore drill reported {document['status']} ({document.get('failure', {}).get('code')})")
    return document


def rejections(snapshot, scratch):
    """Damaged backups must fail before a target exists. Returns the cases."""
    cases = []
    restore = COOLIFY / 'restore_attachments.py'
    manifest = json.loads((snapshot / 'attachments.json').read_text())
    ident = manifest['objects'][0]['id']

    def damaged(name, change):
        copy = scratch / f'damaged-{name}'
        shutil.copytree(snapshot, copy)
        change(copy)
        target = scratch / f'target-{name}'
        tool(restore, copy, target, expect=False)
        assert not target.exists(), f'{name}: a rejected restore left a target behind'
        cases.append(name)

    damaged('missing-original', lambda copy: (copy / 'attachments/objects' / ident / 'original').unlink())
    damaged('truncated-original', lambda copy: (copy / 'attachments/objects' / ident / 'original').write_bytes(b'x'))
    damaged('modified-database', lambda copy: (copy / 'roadmap.db').open('ab').write(b'\0'))
    damaged('missing-receipt', lambda copy: (copy / 'verified.json').unlink())

    def unsafe_archive(copy):
        # A consistent receipt over an archive with a member outside the
        # allowed roots: only the member policy can reject it.
        with tarfile.open(copy / 'runtime.tar.gz', 'w:gz') as archive:
            data = b'synthetic escape\n'
            member = tarfile.TarInfo('unexpected/escape')
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
        receipt = json.loads((copy / 'verified.json').read_text())
        receipt['sha256']['runtime.tar.gz'] = W.sha256_file(copy / 'runtime.tar.gz')
        (copy / 'verified.json').write_text(json.dumps(receipt, indent=2) + '\n')
    damaged('unexpected-runtime-member', unsafe_archive)
    return cases


def run(stages, baseline, scratch, evidence, *, tasks, snapshot):
    """Returns (world, restored lane, baseline facts, authorization matrix)."""
    state = {}
    source = W.Lane(scratch / 'source').create()
    world = W.World()
    image, mode = snapshot

    def populated_backup():
        with source.serve(baseline, label='source') as url:
            world.populate(url, 'baseline', tasks=tasks)
            state['matrix'] = world.expected_authorization(world.authorization())
            homes = ('codex-users', 'data/codex-users')
            helpers = ('applypatch', 'apply_patch', 'codex-execve-wrapper', 'codex-linux-sandbox')
            folders = [source.data / h / 'synthetic/tmp/arg0/run' for h in homes]
            for folder in folders:
                folder.mkdir(parents=True)
                (folder / 'keep').write_bytes(b'ordinary file')
            state['runtime'] = source.runtime_digests()
            for folder in folders:
                for helper in helpers:
                    (folder / helper).symlink_to('/usr/local/bin/codex')
            assert (source.data / 'roadmap.db-wal').exists(), 'the source was not running with an open WAL'
            started = time.perf_counter()
            state['mode'] = lane_backup(source, 'qualification', image, mode)
            backup_seconds = time.perf_counter() - started
            unexpected = folders[0] / 'apply_patch'
            unexpected.unlink()
            unexpected.symlink_to('/unexpected')
            try:
                lane_backup(source, 'unsafe-link', image, mode)
            except AssertionError as exc:
                assert 'exited 1' in str(exc), str(exc)
                assert not (source.root / 'backups/unsafe-link/verified.json').exists()
            else:
                raise AssertionError('a backup with an unexpected symlink was marked verified')
            # Written after the snapshot: must be absent from the recovered copy.
            late = world.who('owner').call('POST', f"/tasks/{world.ids['first']}/comments",
                                           {'body': 'Synthetic post-backup note'}).expect(201)
            state['late_comment'] = late['id']
            state['comments_at_backup'] = world.who('owner').get(
                f"/tasks/{world.ids['first']}").expect(200)['comment_count'] - 1
        snapshot = source.root / 'backups/qualification'
        state['snapshot'] = snapshot
        receipt = json.loads((snapshot / 'verified.json').read_text())
        assert receipt['integrity'] == 'ok' and receipt['foreign_keys'] == 'ok', 'backup receipt is not clean'
        manifest = json.loads((snapshot / 'attachments.json').read_text())
        with tarfile.open(snapshot / 'runtime.tar.gz') as archive:
            for folder in folders:
                path = folder.relative_to(source.root)
                assert archive.extractfile(str(path / 'keep')).read() == b'ordinary file'
                assert all(str(path / h) not in archive.getnames() for h in helpers)
        ready = {item['id'] for item in manifest['objects']}
        assert ready == set(world.attachments), 'the manifest does not cover every ready original, staged included'
        state['facts'] = W.healthy(W.facts(snapshot / 'roadmap.db'))
        state['source_digests'] = tree_digests(snapshot)
        size = sum(path.stat().st_size for path in (snapshot / 'attachments').rglob('*') if path.is_file())
        return {'omitted_runtime_links': len(folders) * len(helpers), 'unsafe_link_refused': True,
                'snapshot_mode': state['mode'], 'degraded': 'DEGRADED' in state['mode'],
                'backup_seconds': round(backup_seconds, 3), 'receipt_format': receipt['format'],
                'gc_pin': receipt['gc_pin'], 'attachment_objects': receipt['attachment_objects'],
                'attachment_bytes': size, 'database_bytes': (snapshot / 'roadmap.db').stat().st_size,
                'rows': {name: table['rows'] for name, table in state['facts']['tables'].items()},
                'schema_version': state['facts']['schema_version'],
                'receipt_sha256': W.sha256_file(snapshot / 'verified.json')}

    def restore_drill():
        retained = retained_set(state['snapshot'] / 'roadmap.db', scratch / 'retained', baseline)
        started = time.perf_counter()
        report = drill(retained, scratch / 'drill', scratch / 'restore-drill.json')
        shutil.copyfile(scratch / 'restore-drill.json', evidence / 'restore-drill.json')
        seconds = time.perf_counter() - started
        assert report['source']['unchanged'] is True, 'the drill changed its source backup'
        bad = scratch / 'retained-corrupt'
        shutil.copytree(retained.parent, bad)
        with (bad / retained.name).open('r+b') as stream:
            stream.seek(4096)
            byte = stream.read(1)
            stream.seek(4096)
            stream.write(bytes([byte[0] ^ 0xFF]))
        refused = drill(bad / retained.name, scratch / 'drill-corrupt', scratch / 'drill-corrupt.json', expect=False)
        assert refused['failure']['code'] == 'checksum_mismatch', 'a modified backup was not a checksum mismatch'
        return {'drill_seconds': round(seconds, 3), 'drill_status': report['status'],
                'identity_tables_checked': report['checks']['stable_identities']['tables_checked'],
                'relationships_checked': report['checks']['relationships']['foreign_key_relationships_checked'],
                'modified_backup_refused': refused['failure']['code']}

    def restore():
        target = scratch / 'restored' / 'beta'
        target.parent.mkdir(mode=0o700)
        started = time.perf_counter()
        tool(COOLIFY / 'restore_attachments.py', state['snapshot'], target)
        state['restore_seconds'] = time.perf_counter() - started
        tool(COOLIFY / 'restore_attachments.py', state['snapshot'], target, expect=False)
        cases = rejections(state['snapshot'], scratch)
        lane = W.Lane(scratch / 'restored')
        restored = W.healthy(W.facts(lane.db))
        changed = W.difference(state['facts'], restored)
        assert not changed, f'restored identities or relationships differ: {changed}'
        assert lane.runtime_digests() == state['runtime'], 'runtime archive did not round-trip byte for byte'
        for ident, item in world.attachments.items():
            original = lane.data / 'attachments/objects' / ident / 'original'
            assert W.sha256_file(original) == item['sha256'], 'a restored original differs from its digest'
        assert not (target.stat().st_mode & 0o077), 'the restored lane is readable by others'
        assert tree_digests(state['snapshot']) == state['source_digests'], 'restoring changed the source backup'
        state['lane'] = lane
        return {'restore_seconds': round(state['restore_seconds'], 3), 'second_restore_refused': True,
                'rejected': cases, 'tables_identical': len(restored['tables']),
                'originals_verified': len(world.attachments), 'runtime_files': len(state['runtime'])}

    def recovered_service():
        lane = state['lane']
        with lane.serve(baseline, label='restored-baseline') as url:
            world.bind(url, 'baseline')
            matrix = world.authorization()
            assert matrix == state['matrix'], 'authorization differs on the recovered copy'
            originals = world.originals()
            replay = world.replay_all(lane.db)
            assert not replay['differing'], f"receipts differ after recovery: {replay['differing']}"
            assert not replay['row_changes'], f"replays changed rows: {replay['row_changes']}"
            task = world.who('owner').get(f"/tasks/{world.ids['first']}").expect(200)
            assert task['comment_count'] == state['comments_at_backup'], 'a post-backup write appeared in the copy'
            ready = lane.ready_seconds
        total = state['restore_seconds'] + ready
        # Signing in and probing access is itself recorded; later stages
        # compare against the copy as this verification session left it.
        verified = W.healthy(W.facts(lane.db))
        touched = W.difference(state['facts'], verified)
        assert set(touched) <= {'events'}, f'verifying the copy changed more than its event log: {touched}'
        state['facts'] = verified
        return {'ready_seconds': round(ready, 3), 'recovery_seconds_restore_to_ready': round(total, 3),
                'credentials_accepted': len(world.people), 'authorization_checks': len(matrix),
                'originals_served': originals, 'receipts_replayed': replay['receipts'],
                'post_backup_write_absent': True, 'tables_touched_by_verification': touched}

    stages.run('recovery_populated_backup', populated_backup)
    stages.run('recovery_restore_drill', restore_drill, needs=('recovery_populated_backup',))
    stages.run('recovery_isolated_restore', restore, needs=('recovery_populated_backup',))
    stages.run('recovery_service_on_restored_copy', recovered_service, needs=('recovery_isolated_restore',))
    stages.note('off_host_coverage', {
        'status': 'unverified',
        'reason': 'a synthetic loopback fixture cannot observe an off-host copy, its age or its restore',
        'feeds': 'TC-119'})
    return world, state.get('lane'), state.get('facts'), state.get('matrix')
