#!/usr/bin/env python3
"""J20. Boot both packaged images without networking or a host data mount.

Failures: the delivered executable differs from the tested binary, readiness
never succeeds, assets are missing, an unprivileged upgrade loses state, the
retained writer opens pickup or drops a decision, or roll-forward loses writes.
Only local immutable IDs, checksums, statuses and synthetic counts are saved.
"""
from argparse import ArgumentParser
from contextlib import contextmanager
from hashlib import sha256
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import time


def docker(*args, data=None, timeout=45):
    reply = subprocess.run(['docker', *args], input=data, capture_output=True, text=True, timeout=timeout)
    if reply.returncode:
        raise RuntimeError(f'docker {args[0]} failed with status {reply.returncode}')
    return reply.stdout.strip()


@contextmanager
def boot(image, volume, enabled):
    options = []
    if enabled:
        for gate in ('HELM_AGENT_WORKFLOW_V2', 'HELM_AGENT_PRIORITY_V2', 'HELM_CONFIGURABLE_CAPACITY'):
            options.extend(['-e', gate + '=true'])
    cid = docker('run', '--pull=never', '--detach', '--network=none', '--read-only', '--cap-drop=ALL',
                 '--security-opt=no-new-privileges', '--mount', f'type=volume,source={volume},target=/data',
                 '--tmpfs', '/tmp:rw,noexec,nosuid,mode=1777', '-e', 'HELM_AUTH_MODE=disabled',
                 '-e', 'HELM_PUBLIC_ORIGIN=http://127.0.0.1:8080', '-e', 'HELM_SECURE_COOKIES=false',
                 '-e', 'HELM_ADDR=127.0.0.1:8080', '-e', 'GOMAXPROCS=2', *options, image)
    try:
        assert docker('inspect', '-f', '{{.Config.User}}', cid) == '65532:65532'
        for _ in range(40):
            ready = subprocess.run(['docker', 'exec', cid, '/usr/local/bin/helm', 'healthcheck'],
                                   capture_output=True, timeout=8)
            if not ready.returncode:
                break
            time.sleep(.25)
        else:
            raise AssertionError('health and readiness did not both pass')
        yield cid
    finally:
        try:
            docker('stop', '--time', '20', cid)
        finally:
            docker('rm', '--force', '--volumes', cid)


PROBE = r"""
from hashlib import sha256
from pathlib import Path
import sys
stage = sys.argv[1]
f = Fixture(Path('/tmp'))
f.url = 'http://127.0.0.1:8080'
with request.build_opener(request.ProxyHandler({})).open(f.url + '/', timeout=5) as response:
    assert response.status == 200 and b'/assets/' in response.read()
discovery = f.call('GET', '').expect(200)
report = {'health_ready_assets': True}
if stage == 'baseline':
    f.project('IMG')
    assert not discovery.get('agent_workflow_supported')
else:
    assert discovery['agent_workflow_supported'] is True
    assert discovery['agent_workflow_v2'] is (stage != 'retained')
    project = f.call('GET', '/projects/IMG').expect(200)
    if stage == 'upgrade':
        token = f.token(f.agent('Synthetic image worker', [project]), [project])
        lease = f.admit(project, token, dict(session_id=operation(), title='Synthetic image task',
            next_action='Review build', finish_condition='Reviewed')).expect(200)['data']
        task = f.task_action(lease['task'], 'handoff',
            dict(operation_id=operation(), state='handoff', intent='review', summary='Synthetic evidence'),
            token=token, session=lease['session_id'], fence=lease['fence']).expect(200)
        assert not task.get('claimed_by')
        request_id = task['work_status']['request']['id']
    elif stage == 'retained':
        task = f.call('GET', '/tasks/IMG-1').expect(200)
        request_id = task['work_status']['request']['id']
        f.task_action(task, 'complete', {}).expect(409)
        task = f.task_action(task, 'review', dict(action='accept', request_id=request_id)).expect(200)
        assert task.get('completed_at')
        f.task(project, 'Synthetic recovery write')
        report.update(pickup_guard=409, accepted=200)
    else:
        task = f.call('GET', '/tasks/IMG-1').expect(200)
        decision = task['work_status']['last_decision']
        assert decision['action'] == 'accept' and task.get('completed_at')
        request_id = decision['request_id']
        f.call('GET', '/tasks/IMG-2').expect(200)
        assert f.task(project, 'Synthetic roll-forward write')['number'] == 3
        report['preserved_number_sequence'] = True
    report['request_sha256'] = sha256(request_id.encode()).hexdigest()
print(json.dumps(report))
"""


def main():
    parser = ArgumentParser(description=__doc__)
    for name in ('baseline', 'candidate', 'artifact'):
        parser.add_argument('--' + name, required=True, type=Path)
    parser.add_argument('--image', required=True)
    parser.add_argument('--baseline-image', required=True)
    args = parser.parse_args()
    images = [docker('image', 'inspect', '--format', '{{.Id}}', ref)
              for ref in (args.baseline_image, args.image)]
    assert images[0] != images[1]
    fixture = Path(__file__).with_name('agent_admission_fixture.py').read_text()
    report = {'passed': False, 'images': images, 'network': 'none', 'stages': {}}
    volume = docker('volume', 'create')
    try:
        for index, stage in enumerate(('baseline', 'upgrade', 'retained', 'rollforward')):
            image = images[int(index != 0)]
            with boot(image, volume, stage in ('upgrade', 'rollforward')) as cid:
                with TemporaryDirectory(prefix='helm-image-') as work:
                    target = Path(work) / 'helm'
                    docker('cp', cid + ':/usr/local/bin/helm', str(target))
                    digest = sha256(target.read_bytes()).hexdigest()
                    expected = args.baseline if index == 0 else args.candidate
                    assert digest == sha256(expected.read_bytes()).hexdigest(), 'executable differs from image'
                result = docker('run', '--rm', '--pull=never', '--network=container:' + cid, '--read-only',
                                '--user=65532:65532', '--cap-drop=ALL', '--security-opt=no-new-privileges',
                                '-i', 'python:3.11-slim', 'python', '-B', '-', stage, data=fixture + '\n' + PROBE)
                report['stages'][stage] = {'binary_sha256': digest, **json.loads(result)}
        assert len({row['request_sha256'] for row in report['stages'].values() if 'request_sha256' in row}) == 1
        report['passed'] = True
    finally:
        args.artifact.write_text(json.dumps(report, indent=2) + '\n')
        docker('volume', 'rm', volume)


if __name__ == '__main__':
    main()
