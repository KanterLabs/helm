#!/usr/bin/env python3
"""Isolated recovery and release qualification: P30, P31, J19 and J20.

Everything runs on loopback against disposable synthetic state under a scratch
directory. No lane, live database, registry or deployment is contacted, and
nothing is committed or pushed. The failure inventory these journeys answer is
overhaul-qualification-FAILURES.md; the operator view is docs/OVERHAUL_RECOVERY.md.

  python3 test/e2e/overhaul-qualification.py \
      --baseline .artifacts/overhaul/helm-before --candidate PATH_TO_CANDIDATE \
      --evidence .artifacts/overhaul/qualification

The candidate is used twice: with HELM_AGENT_WORKFLOW_V2=true, and as the
retained rollback build with that variable absent. When the candidate cannot
be built yet, pass --no-candidate: recovery still runs in full, the upgrade
stages are recorded as blocked, and performance compares the baseline with
itself to show the noise floor of this machine.

Evidence holds counts, digests, statuses and timings only. The run fails if a
credential, replay key, session or email address it minted reaches evidence.
"""
import argparse
import datetime
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent


def load(name):
    spec = importlib.util.spec_from_file_location(name.replace('-', '_'), HERE / f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Stages:
    """Each stage is passed, failed or blocked; a blocked stage names why."""

    def __init__(self):
        self.results = {}
        self.notes = {}

    def status(self, name):
        return self.results.get(name, {}).get('status')

    def ready(self, name, needs=()):
        waiting = [need for need in needs if self.status(need) != 'passed']
        if waiting:
            self.blocked(name, waiting)
        return not waiting

    def passed(self, name, detail=None):
        self.results[name] = {**(detail or {}), 'status': 'passed'}

    def failed(self, name, reason):
        self.results[name] = {'status': 'failed', 'failure': reason}

    def blocked(self, name, by):
        self.results[name] = {'status': 'blocked', 'blocked_by': list(by)}

    def note(self, name, value):
        self.notes[name] = value

    def run(self, name, check, needs=()):
        if not self.ready(name, needs):
            return None
        started = time.perf_counter()
        try:
            detail = check() or {}
        except AssertionError as exc:
            self.failed(name, str(exc) or 'assertion failed')
            return None
        except Exception as exc:  # A crash is a failed stage; keep its type, never its payload.
            self.failed(name, f'unexpected {type(exc).__name__}')
            if os.environ.get('HELM_QUALIFICATION_DEBUG'):
                raise
            return None
        self.passed(name, {**detail, 'stage_seconds': round(time.perf_counter() - started, 3)})
        return detail


def receipt(world, path, role):
    """What identifies an executable in place of an image digest."""
    path = Path(path)
    return {'role': role, 'name': path.name, 'sha256': world.sha256_file(path), 'bytes': path.stat().st_size,
            **world.migration_info(path)}


def checkout():
    def git(*args):
        result = subprocess.run(['git', '-C', str(HERE), *args], capture_output=True, text=True, timeout=60)
        return result.stdout.strip()
    # Other work may be editing this checkout: the tree is described as it
    # was when the run finished. The binary digests are the build identity.
    return {'revision': git('rev-parse', 'HEAD'), 'branch': git('rev-parse', '--abbrev-ref', 'HEAD'),
            'uncommitted_paths': len(git('status', '--porcelain').splitlines()),
            'tracked_diff_sha256_at_finish': hashlib.sha256(git('diff', 'HEAD').encode()).hexdigest()}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--baseline', type=Path, required=True, help='main build that writes the populated data')
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--candidate', type=Path, help='integrated candidate build')
    group.add_argument('--no-candidate', action='store_true', help='candidate not buildable yet')
    parser.add_argument('--evidence', type=Path, required=True, help='sanitized evidence directory')
    parser.add_argument('--scratch', type=Path, help='parent for disposable state (default: $TMPDIR)')
    parser.add_argument('--only', default='recovery,upgrade,performance')
    parser.add_argument('--tasks', type=int, default=60, help='cards in the recovery fixture')
    parser.add_argument('--performance-tasks', type=int, default=400)
    parser.add_argument('--samples', type=int, default=60, help='timed requests per read route per run')
    parser.add_argument('--keep-scratch', action='store_true')
    args = parser.parse_args()
    selected = set(args.only.split(','))
    assert selected <= {'recovery', 'upgrade', 'performance'}, 'unknown journey selected'
    baseline = args.baseline.resolve(strict=True)
    candidate = args.candidate.resolve(strict=True) if args.candidate else None
    evidence = args.evidence.resolve()
    evidence.mkdir(parents=True, exist_ok=True)
    os.umask(0o077)

    world = load('overhaul-qualification-world')
    recovery = load('overhaul-qualification-recovery')
    upgrade = load('overhaul-qualification-upgrade')
    performance = load('overhaul-qualification-performance')
    recovery.configure(world)
    upgrade.configure(world, recovery)
    performance.configure(world)

    scratch = Path(tempfile.mkdtemp(prefix='helm-qualification-', dir=args.scratch or os.environ.get('TMPDIR')))
    stages = Stages()
    started = datetime.datetime.now(datetime.timezone.utc)
    cleanup = None
    binaries = []
    try:
        if selected & {'recovery', 'upgrade'}:
            image, mode, cleanup = recovery.snapshot_image()
        binaries = [receipt(world, baseline, 'main baseline')]
        if candidate:
            binaries.append(receipt(world, candidate, 'candidate; also the retained rollback build, gate absent'))
        if selected & {'recovery', 'upgrade'}:
            people, lane, facts, matrix = recovery.run(stages, baseline, scratch, evidence, tasks=args.tasks,
                                                       snapshot=(image, mode))
            if 'upgrade' in selected:
                if candidate and stages.status('recovery_service_on_restored_copy') == 'passed':
                    upgrade.run(stages, people, lane, facts, matrix, baseline, candidate, scratch,
                                snapshot=(image, mode))
                else:
                    stages.blocked('upgrade_start', ['candidate binary' if not candidate
                                                     else 'recovery_service_on_restored_copy'])
        if 'performance' in selected:
            performance.run(stages, baseline, candidate or baseline, scratch, tasks=args.performance_tasks,
                            samples=args.samples, control=candidate is None)
    except Exception as exc:
        stages.failed('qualification_harness', f'unexpected {type(exc).__name__}')
    finally:
        try:
            if selected & {'recovery', 'upgrade'}:
                recovery.reap_containers(scratch)
            if cleanup:
                cleanup()
        except Exception as exc:
            stages.failed('qualification_cleanup', f'unexpected {type(exc).__name__}')
        if not args.keep_scratch:
            shutil.rmtree(scratch, ignore_errors=True)

    def write(name, value):
        (evidence / name).write_text(json.dumps(value, indent=2, sort_keys=True) + '\n')

    report = stages.notes.pop('performance_report', None)
    if report is not None:
        write('performance.json', report)
    counts = {status: sum(1 for result in stages.results.values() if result['status'] == status)
              for status in ('passed', 'failed', 'blocked')}
    verdict = 'passed' if counts['failed'] == 0 and counts['blocked'] == 0 else (
        'failed' if counts['failed'] else 'incomplete')
    write('stages.json', {'stages': stages.results, 'notes': stages.notes})
    write('receipts.json', {'binaries': binaries, 'checkout': checkout(),
                            'started_at': started.strftime('%Y-%m-%dT%H:%M:%SZ'),
                            'finished_at': datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
                            'journeys': sorted(selected), 'candidate_supplied': candidate is not None,
                            'python': sys.version.split()[0], 'command': 'test/e2e/overhaul-qualification.py'})
    write('summary.json', {'verdict': verdict, 'counts': counts,
                           'failed': {name: result['failure'] for name, result in stages.results.items()
                                      if result['status'] == 'failed'},
                           'blocked': {name: result['blocked_by'] for name, result in stages.results.items()
                                       if result['status'] == 'blocked'}})
    leaks = world.SECRETS.leaks(evidence)
    sums = [f'{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}'
            for path in sorted(evidence.glob('*.json'))]
    (evidence / 'SHA256SUMS').write_text('\n'.join(sums) + '\n')
    print(json.dumps({'verdict': verdict, **counts, 'evidence': str(evidence), 'leaked_into': leaks}))
    for name, result in stages.results.items():
        tail = result.get('failure') or ', '.join(result.get('blocked_by', []))
        print(f"  {result['status']:8} {name}" + (f'  <- {tail}' if tail else ''))
    if leaks:
        print('Minted secrets reached evidence: ' + ', '.join(leaks), file=sys.stderr)
        return 3
    return {'passed': 0, 'failed': 1, 'incomplete': 2}[verdict]


if __name__ == '__main__':
    sys.exit(main())
