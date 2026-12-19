#!/usr/bin/env python3
"""Check a retained writer without starting the application or migrating data."""
import argparse
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory, TemporaryFile

# Keep these explicit. Embedding a migration alone says nothing about whether
# the revision guards an existing workflow when creation flags are disabled.
REQUIRED = {46: 'work-requests-v1', 47: 'project-capacity-v1', 48: 'external-alerts-v1'}
LAST_KNOWN = max(REQUIRED)


class IncompatibleWriter(Exception):
    pass


def run_metadata(command, env, timeout):
    # Never relay stderr, response bodies, environment settings or paths to
    # the deployment record. Only the allowlisted metadata below may escape.
    try:
        with TemporaryFile() as output:
            result = subprocess.run(command, env=env, stdin=subprocess.DEVNULL, stdout=output,
                                    stderr=subprocess.DEVNULL, timeout=timeout, check=False)
            output.seek(0)
            raw = output.read(4097)
        if result.returncode or len(raw) > 4096:
            raise IncompatibleWriter('writer migration-info failed or exceeded its output limit')
        return raw.decode('ascii')
    except (OSError, UnicodeError, subprocess.TimeoutExpired):
        raise IncompatibleWriter('writer migration-info unavailable or timed out') from None


def image_metadata(image):
    # The controllers have already checked the approved registry, repository
    # and digest. Local image IDs also allow a fully offline staging drill.
    if not re.fullmatch(r'(?:(?:ghcr\.io|gitea\.home\.shanekanterman\.dev)/kanterlabs/helm@)?sha256:[0-9a-f]{64}', image):
        raise IncompatibleWriter('writer preflight requires an immutable Helm digest')
    command = ['docker', 'run', '--rm', '--network=none', '--read-only', '--no-healthcheck',
               '--user=65532:65532', '--cap-drop=ALL', '--security-opt=no-new-privileges',
               '--pids-limit=64', '--memory=128m', '--entrypoint=/usr/local/bin/helm', image, 'migration-info']
    with TemporaryDirectory(prefix='helm-writer-probe-') as home:
        env = {k: os.environ[k] for k in ('PATH', 'DOCKER_HOST', 'XDG_RUNTIME_DIR') if k in os.environ}
        env.update(HOME=home, DOCKER_CONFIG=home)
        return run_metadata(command, env, 180)


def writer_info(raw):
    fields = {}
    for line in raw.splitlines():
        key, sep, value = line.partition('=')
        if not sep or key in fields or key not in ('latest_schema_version', 'migration_digest', 'writer_capabilities'):
            raise IncompatibleWriter('invalid or repeated writer migration-info field')
        fields[key] = value
    if (not re.fullmatch('[1-9][0-9]{0,3}', fields.get('latest_schema_version', ''))
            or not re.fullmatch('[0-9a-f]{64}', fields.get('migration_digest', ''))):
        raise IncompatibleWriter('missing or invalid writer schema version or migration digest')
    caps = fields['writer_capabilities'].split(',') if 'writer_capabilities' in fields else []
    if len(caps) != len(set(caps)) or any(cap not in REQUIRED.values() for cap in caps):
        raise IncompatibleWriter('unknown or repeated writer capability')
    return {'latest_schema_version': int(fields['latest_schema_version']),
            'migration_digest': fields['migration_digest'], 'writer_capabilities': caps}


def require_writer(writer, floor, role):
    version = writer['latest_schema_version']
    # A rollback may itself apply a migration on startup.
    floor = max(floor, version)
    if floor > LAST_KNOWN:
        raise IncompatibleWriter(f'unknown schema {floor:03d} exceeds rollback policy {LAST_KNOWN:03d}')
    if floor >= 41 and version < 41:
        raise IncompatibleWriter(f'{role} predates authorization schema 041')
    for step, capability in REQUIRED.items():
        if floor >= step and (version < step or capability not in writer['writer_capabilities']):
            raise IncompatibleWriter(f'{role} embeds schema {version:03d}, but schema {floor:03d} requires '
                                     f'{capability} and migrations through {step:03d}')


def image_floor(previous, candidate, recovery, probe):
    """Preflight all possible startups before changing any service setting.

    Coolify has no direct database mount on the runner. The outgoing image
    and every image that might start bound the highest possible schema,
    including a crash or lost response after a migration but before health.
    """
    observed = {}
    for role, image in [('current', previous), ('candidate', candidate), ('recovery', recovery)]:
        if image not in observed:
            try:
                observed[image] = writer_info(probe(image))
            except IncompatibleWriter as error:
                raise IncompatibleWriter(f'{role} image: {error}') from None
    floor = max(41, *(w['latest_schema_version'] for w in observed.values()))
    require_writer(observed[candidate], floor, 'candidate image')
    require_writer(observed[recovery], floor, 'recovery image')
    return {'required_schema': floor, 'current': observed[previous],
            'candidate': observed[candidate], 'recovery': observed[recovery]}


@contextmanager
def database_reader(path):
    wal, shared, journal = [path.with_name(path.name + suffix) for suffix in ('-wal', '-shm', '-journal')]
    if (not path.is_file() or path.parent.is_symlink() or
            any(p.is_symlink() or (p.exists() and not p.is_file()) for p in (path, wal, shared, journal))):
        raise IncompatibleWriter('regular database and safe SQLite sidecars required')

    def stamps():
        return tuple(p.stat() if p.exists() else None for p in (path, wal, journal))

    def signature(stat):
        if stat is None:
            return None
        return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns

    # SQLite mode=ro can create root-owned -wal and -shm files beside a
    # stopped database. Only use immutable mode after establishing that
    # there is no WAL to read. Recheck the files before returning a result.
    before = stamps()
    _, wal_stat, journal_stat = before
    if journal_stat and journal_stat.st_size:
        raise IncompatibleWriter('pending SQLite rollback journal requires recovery before a switch')
    uri = path.absolute().as_uri() + '?mode=ro'
    if wal_stat is None:
        with closing(sqlite3.connect(uri + '&immutable=1', uri=True)) as db:
            yield db
    elif shared.is_file():
        # With live sidecars SQLite can take its normal snapshot and read
        # every committed migration, including ones still in the WAL.
        with closing(sqlite3.connect(uri, uri=True, timeout=3)) as db:
            yield db
        return
    else:
        # After a crash the WAL may survive without its shared-memory
        # index. Rebuild only the private copy's index, never the original.
        with TemporaryDirectory(prefix='helm-writer-inspection-') as folder:
            staged = Path(folder) / 'copy.db'
            shutil.copyfile(path, staged)
            shutil.copyfile(wal, str(staged) + '-wal')
            with closing(sqlite3.connect(staged.as_uri() + '?mode=ro', uri=True)) as db:
                yield db

    if tuple(map(signature, stamps())) != tuple(map(signature, before)):
        raise IncompatibleWriter('database changed during offline writer preflight, retry with a stable copy')


def database_version(path):
    try:
        with database_reader(path) as db:
            db.execute('PRAGMA trusted_schema=OFF')
            db.execute('BEGIN')
            low, high, count = db.execute('SELECT min(version), max(version), count(*) FROM schema_migrations').fetchone()
            if low != 1 or type(high) is not int or high != count:
                raise IncompatibleWriter('migration ledger is empty, malformed or has gaps')
            if high > LAST_KNOWN:
                raise IncompatibleWriter(f'unknown schema {high:03d} exceeds rollback policy {LAST_KNOWN:03d}')
            # Reject a partially applied schema, including lost tail rows.
            sentinels = db.execute("""SELECT
                EXISTS(SELECT 1 FROM sqlite_schema WHERE type='table' AND name='work_requests'),
                EXISTS(SELECT 1 FROM pragma_table_info('projects') WHERE name='active_task_limit'),
                EXISTS(SELECT 1 FROM sqlite_schema WHERE type='table' AND name='external_alert_deliveries')
            """).fetchone()
            if tuple(high >= v for v in REQUIRED) != sentinels:
                raise IncompatibleWriter('migration ledger disagrees with the installed workflow schema')
            return high
    except sqlite3.Error:
        raise IncompatibleWriter('database schema unavailable or migration ledger missing') from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', required=True, type=Path)
    parser.add_argument('--binary', required=True, type=Path)
    args = parser.parse_args()
    try:
        floor = database_version(args.database)
        if args.binary.is_symlink() or not args.binary.is_file():
            raise IncompatibleWriter('regular retained binary required')
        writer = writer_info(run_metadata([str(args.binary.absolute()), 'migration-info'],
                                          {'PATH': '/usr/bin:/bin', 'GOMAXPROCS': '2'}, 10))
        require_writer(writer, floor, 'retained binary')
        print(json.dumps(dict(status='compatible', schema_version=floor, **writer), sort_keys=True))
        return 0
    except (IncompatibleWriter, OSError) as exc:
        reason = str(exc) if isinstance(exc, IncompatibleWriter) else 'cannot inspect the retained image or schema'
        print(json.dumps(dict(status='refused', reason=reason), sort_keys=True))
        print('helm rollback refused: ' + reason, file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
