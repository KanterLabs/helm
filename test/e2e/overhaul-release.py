#!/usr/bin/env python3
"""Rehearse the Helm release locally with two compiled servers and disposable data.

A missing tool, skipped browser journey, failed command, absent receipt or
changed binary fails the run. Never send a hosted request or persist test
stdout, browser sessions or API responses outside each suite's own redaction.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

from agent_admission_fixture import Fixture

ROOT = Path(__file__).resolve().parents[2]
PY = [sys.executable, '-B']
SELF = 'test/e2e/overhaul-release.py'


def digest(path):
    with path.open('rb') as stream:
        result = hashlib.sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            result.update(block)
    return result.hexdigest()


def environment():
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(('HELM_', 'ROADMAP_', 'TC_ROADMAP_', 'CODEX_', 'PLAYWRIGHT_TEST_'))}
    env.pop('PYTHONOPTIMIZE', None)
    env.update(PYTHONDONTWRITEBYTECODE='1', NO_PROXY='localhost,127.0.0.1,::1',
               no_proxy='localhost,127.0.0.1,::1')
    return env


def browser(binary, directory):
    with TemporaryDirectory(prefix='helm-release-web-') as work:
        server = Fixture(Path(work))
        with server.server(binary, workflow=True, priority=True, capacity=True):
            env = environment()
            env.update(HELM_E2E_BASE_URL=server.url, HELM_E2E_ARTIFACT_DIR=str(directory))
            return subprocess.call(['node_modules/.bin/playwright', 'test', '--trace', 'off',
                                    'creation-safety.spec.ts', 'work-in-progress-capacity.spec.ts',
                                    'project-capacity-recovery.spec.ts'], cwd=ROOT / 'web', env=env)


def suites(baseline, candidate, out, images):
    pair = ['--baseline', baseline, '--candidate', candidate]
    for name in ('installed_profiles', 'loopback_proxy', 'client_workflow', 'worker_loss', 'run'):
        args = {'client_workflow': pair, 'worker_loss': ['--binary', candidate],
                'run': ['--fixture-source', '--candidate', candidate,
                        '--rollback-package', out / 'rollback' / 'helm']}.get(name, [])
        receipt = out / ('skill-' + name + '.json')
        yield 'skill-' + name, [*PY, f'test/skill-updates/{name}.py', *args, '--receipt', receipt], receipt
    for name in ('write_recovery', 'creation-pressure', 'workflow-review', 'priority-capacity',
                 'storage_growth', 'external-alerts', 'workflow-provider'):
        receipt = out / (name + '.json')
        args = {'priority-capacity': ['--binary', candidate, '--report', receipt],
                'storage_growth': []}.get(name, [candidate, receipt])
        yield name, [*PY, f'test/e2e/{name}.py', *args], receipt
    yield 'board', [*PY, SELF, '--browser', candidate, out / 'board'], out / 'board/results.json'
    yield 'review', ['env', f'HELM_REVIEW_UI_BINARY={candidate}', f'HELM_E2E_ARTIFACT_DIR={out / "review"}',
                     'bash', 'test/e2e/review-ui.sh'], out / 'review/results.json'
    yield 'alerts', [*PY, 'test/e2e/external-alerts-browser.py', candidate, out / 'alerts'], out / 'alerts/results.json'
    yield 'rollback', [*PY, 'test/e2e/rollback_floor.py', baseline, candidate,
                       out / 'rollback-floor.json', '--image'], out / 'rollback-floor.json'
    if images:
        yield 'images', [*PY, 'test/e2e/overhaul-image.py', *pair, '--baseline-image', images[0],
                         '--image', images[1], '--artifact', out / 'images.json'], out / 'images.json'
    yield 'qualification', [*PY, 'test/e2e/overhaul-qualification.py', *pair,
                            '--samples', '80', '--evidence', out / 'qualification'], out / 'qualification/summary.json'


def checkout():
    def git(*args):
        return subprocess.check_output(['git', *args], cwd=ROOT, text=True).strip()
    return {'revision': git('rev-parse', 'HEAD'), 'branch': git('branch', '--show-current'),
            'uncommitted_paths': len(git('status', '--porcelain').splitlines())}


def run(name, args, receipt):
    command = list(map(str, args))
    record = {'command': shlex.join(command), 'passed': False}
    started = time.monotonic()
    try:
        # Keep even a failing child's unsanitized diagnostics out of the manifest.
        process = subprocess.run(command, cwd=ROOT, env=environment(), stderr=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE if name == 'storage_growth' else subprocess.DEVNULL)
        record['exit'] = process.returncode
        if process.returncode == 0 and name == 'storage_growth':
            receipt.write_text(json.dumps(json.loads(process.stdout), indent=2) + '\n')
            record['command'] += ' > ' + shlex.quote(str(receipt))
        if receipt.exists():
            data = json.loads(receipt.read_bytes())
            record['sha256'] = digest(receipt)
            if receipt.name == 'results.json':
                stats = data['stats']
                record['browser'] = {key: stats[key] for key in ('expected', 'unexpected', 'skipped', 'flaky')}
                if not stats['expected'] or any(stats[key] for key in ('unexpected', 'skipped', 'flaky')):
                    return record
            record['passed'] = process.returncode == 0
        else:
            record['missing_receipt'] = True
    except (OSError, ValueError, KeyError, TypeError) as exc:
        record['error'] = type(exc).__name__
    finally:
        record['seconds'] = round(time.monotonic() - started, 2)
    return record


def main():
    os.umask(0o077)
    if len(sys.argv) == 4 and sys.argv[1] == '--browser':
        return browser(Path(sys.argv[2]).resolve(strict=True), Path(sys.argv[3]).resolve())
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline', required=True, type=Path)
    parser.add_argument('--candidate', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--baseline-image', help='Local Docker image used for the baseline binary')
    parser.add_argument('--image', help='Local Docker image used for the candidate binary')
    parser.add_argument('--only', help='Comma-separated stages for diagnostics. Never counts as a full run.')
    opts = parser.parse_args()
    old, new = (path.resolve(strict=True) for path in (opts.baseline, opts.candidate))
    if old.samefile(new) or digest(old) == digest(new):
        parser.error('baseline and candidate must be distinct builds')
    out = opts.output.resolve()
    if bool(opts.image) != bool(opts.baseline_image):
        parser.error('provide both images for the packaged image drill')
    images = (opts.baseline_image, opts.image) if opts.image else None
    checks = list(suites(old, new, out, images))
    wanted = set(opts.only.split(',')) if opts.only else {name for name, *_ in checks}
    unknown = wanted.difference(name for name, *_ in checks)
    if unknown:
        parser.error('unknown stages ' + ', '.join(sorted(unknown)))
    out.mkdir(parents=True, exist_ok=False)
    manifest = {'started': datetime.now(timezone.utc).isoformat(), 'checkout': checkout(),
                'full_suite': not opts.only, 'packaged_images': bool(images),
                'baseline': digest(old), 'candidate': digest(new),
                'outcome': 'incomplete', 'stages': {}}

    def save():
        (out / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')

    save()
    for name, args, receipt in checks:
        if name in wanted:
            result = run(name, args, receipt)
            manifest['stages'][name] = result
            print(name, 'passed' if result['passed'] else 'FAILED', result['seconds'], flush=True)
            save()
    unchanged = digest(old) == manifest['baseline'] and digest(new) == manifest['candidate']
    passed = unchanged and all(stage['passed'] for stage in manifest['stages'].values())
    manifest.update(finished=datetime.now(timezone.utc).isoformat(), binaries_unchanged=unchanged,
                    outcome=('partial' if opts.only else 'passed') if passed else 'failed')
    save()
    hashes = [f'{digest(path)}  {path.relative_to(out)}' for path in sorted(out.rglob('*'))
              if path.is_file() and not path.is_symlink()]
    (out / 'SHA256SUMS').write_text('\n'.join(hashes) + '\n')
    return 0 if passed else 1


if __name__ == '__main__':
    sys.exit(main())
