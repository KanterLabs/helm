"""J03–05 stress gate. Fault every receipt, then race each retry twice.

A failed create may leave counters or children behind. Concurrent replays may
get a different result, write twice or advance numbering. Capture only counts
and comparisons from real requests on a loopback server.
"""
from argparse import ArgumentParser
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Barrier

from agent_admission_fixture import Fixture, operation
from write_recovery import delta, snapshot, submit


def stress(f, binary, iterations, report):
    with f.server(binary), closing(sqlite3.connect(f.db_path, isolation_level=None)) as db, ThreadPoolExecutor(2) as pool:
        f.project('STRESS')
        for kind, path, base in (
            ('task', '/projects/STRESS/tasks', {'initial_checklist': ['Check once', 'Report once']}),
            ('bug', '/projects/STRESS/tasks', {'kind': 'bug', 'bug': {'actual_behavior': 'Synthetic failure'}}),
            ('ticket', '/projects/STRESS/tickets', {}),
            ('intake', '/tickets', {}),
            ('project', '/projects', {}),
        ):
            sample = report[kind] = {'rolled_back': 0, 'concurrent_identical': 0, 'restarted': 0}
            restart = []
            for i in range(iterations):
                title = f'Synthetic {kind} {i}'
                payload = dict(base, title=title) if kind != 'project' else dict(name=title, key=f'F{i}')
                key = operation()
                before = snapshot(db)
                db.execute("""CREATE TRIGGER reject_once BEFORE INSERT ON idempotency_keys
                              BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END""")
                try:
                    failure = submit(f, path, payload, key)
                    assert failure.status == 500 and not failure.etag and not failure.location, (kind, i, failure.status)
                    assert snapshot(db) == before, (kind, i)
                    sample['rolled_back'] += 1
                finally:
                    db.execute('DROP TRIGGER reject_once')
                barrier = Barrier(2, timeout=10)

                def try_create(_):
                    barrier.wait()
                    return submit(f, path, payload, key)

                left, right = pool.map(try_create, range(2))
                assert left == right and left.status == 201, (kind, i, left.status, right.status)
                change = delta(before, snapshot(db))
                assert change['idempotency_keys'] == 1, (kind, i)
                if kind == 'project':
                    assert change['projects'] == 1
                else:
                    assert change['tasks'] == 1
                    assert change.get('task_checklist_items', 0) == (2 if kind == 'task' else 0)
                    assert change.get('bug_details', 0) == int(kind == 'bug')
                    assert change.get('tickets', 0) == int(kind in {'ticket', 'intake'})
                sample['concurrent_identical'] += 1
                restart.append((payload, key, left))
            report['restart_checks'].append((kind, path, restart))
    with f.server(binary), closing(sqlite3.connect(f.db_path)) as db:
        before = snapshot(db)
        for kind, path, restart in report['restart_checks']:
            for payload, key, expected in restart:
                assert submit(f, path, payload, key) == expected, kind
                report[kind]['restarted'] += 1
        assert snapshot(db) == before
        assert db.execute('PRAGMA integrity_check').fetchone() == ('ok',)
        assert not db.execute('PRAGMA foreign_key_check').fetchall()


if __name__ == '__main__':
    parser = ArgumentParser()
    parser.add_argument('binary', type=Path)
    parser.add_argument('artifact', type=Path)
    parser.add_argument('--iterations', type=int, default=100)
    opts = parser.parse_args()
    assert 1 <= opts.iterations <= 1000
    result = {'passed': False, 'restart_checks': [], 'binary_sha256': sha256(opts.binary.read_bytes()).hexdigest()}
    try:
        with TemporaryDirectory() as tmp:
            stress(Fixture(Path(tmp)), opts.binary.resolve(), opts.iterations, result)
        result['passed'] = True
    finally:
        result.pop('restart_checks')  # private synthetic replies and keys are memory-only
        opts.artifact.parent.mkdir(parents=True, exist_ok=True)
        opts.artifact.write_text(json.dumps(result, indent=2) + '\n')
        print(result)
