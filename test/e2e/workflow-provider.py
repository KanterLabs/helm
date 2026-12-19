#!/usr/bin/env python3
"""Follow one real handoff all the way to a consenting reviewer on loopback.

Failure cases: a rolled-back receipt leaks an alert, a watched direct request
sends twice, a replay sends again, the outbox loses its request identity,
a provider receives private evidence, or a different member can open the link.
Only counts, status codes and field names leave the disposable fixture.
"""
import argparse
from importlib import util
import json
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
from urllib import request as http

from agent_admission_fixture import Fixture, SCOPES, operation
from agent_admission_journeys import request_body

spec = util.spec_from_file_location('external_alerts', Path(__file__).with_name('external-alerts.py'))
journey = util.module_from_spec(spec)
spec.loader.exec_module(journey)


def exercise(helm, report):
    owner, project = helm.setup()
    ada = helm.login('ada')
    journey.subscribe(ada)
    ada.ok('POST', '/projects/ALR/watch', {}, 201)
    projects = [project['id']]
    agent = owner.ok('POST', '/agents', {'name': 'Synthetic worker', 'project_ids': projects}, 201)
    token = owner.ok('POST', f"/agents/{agent['id']}/tokens", {
        'name': 'Synthetic', 'scopes': SCOPES, 'project_ids': projects}, 201)['token']
    fixture = Fixture(helm.root)
    fixture.url = helm.base
    grant = fixture.admit(project, token, request_body(title='Private synthetic task')).expect(200)['data']
    task = grant['task']
    auth = dict(token=token, session=grant['session_id'], fence=grant['fence'], key=operation())
    body = dict(state='handoff', intent='review', operation_id=operation(), summary='Private synthetic result',
                next_action='Inspect the private result', reviewer_id=helm.people['ada']['id'])

    def submit():
        return fixture.task_action(task, 'handoff', body, **auth)

    def inbox():
        return [row for row in ada.ok('GET', '/notifications')['data']
                if row.get('event_type') == 'work.requested' and row.get('task_id') == task['id']]

    # SQL is used only to inject a fault and inspect committed state.
    with helm.db() as db:
        db.execute("""CREATE TRIGGER reject_receipt BEFORE INSERT ON idempotency_keys
                      BEGIN SELECT RAISE(ABORT,'injected'); END""")
        try:
            failed = submit()
            report['injected_failure'] = failed.status
            failed.expect(500)
            assert not helm.rows() and not inbox() and helm.provider.count() == 0
            report['alerts_after_rollback'] = 0
        finally:
            db.execute('DROP TRIGGER reject_receipt')
    sent = submit().expect(200)
    request = sent['work_status']['request']
    assert request['kind'] == 'review' and request['reviewer_id'] == helm.people['ada']['id']
    assert submit().expect(200) == sent
    delivery = helm.wait({'request': request['id']}, 'ada', {'delivered'})
    entries = helm.provider.since(0)
    report.update(inbox=len(inbox()), deliveries=len(helm.rows()), provider_calls=len(entries))
    assert report['inbox'] == report['deliveries'] == report['provider_calls'] == 1
    entry, = entries
    payload = json.loads(entry['body'])
    assert entry['signed'] and not entry['cookie'] and entry['key'] == delivery['provider_key']
    assert sorted(payload) == journey.PAYLOAD_FIELDS
    assert payload['occurrence_id'] == request['id']
    assert payload['link'] == f"{helm.base}/alerts/{delivery['id']}"
    private = (token, task['title'], task['id'], body['summary'], body['next_action'], helm.password,
               grant['session_id'], helm.people['ada']['email'])
    assert not any(value.encode() in entry['body'] for value in private)
    link = '/external-alerts/links/' + delivery['id']
    assert ada.ok('GET', link)['path'].endswith('/tasks/' + task['key'])
    report.update(signed=True, private_values=0, fields=sorted(payload), recipient=200,
                  other_member=helm.login('ben').call('GET', link)[0],
                  signed_out=journey.Session(helm.base).call('GET', link)[0])
    assert report['other_member'] == 404 and report['signed_out'] == 401
    # The private scrape must show queue pressure without identifying the
    # reviewer, subscription, task, provider key or webhook destination.
    opener = http.build_opener(http.ProxyHandler({}))
    with opener.open(helm.base + '/metrics', timeout=5) as response:
        metrics = response.read().decode()
    assert 'helm_external_alert_deliveries{outcome="delivered"} 1\n' in metrics
    assert 'helm_external_alert_oldest_waiting_seconds 0\n' in metrics
    assert 'helm_work_requests_open{kind="review"} 1\n' in metrics
    assert not any(value in metrics for value in private + (
        request['id'], delivery['id'], delivery['subscription_id'], delivery['provider_key'], helm.provider.url))
    report['metrics_redacted'] = True


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('binary', type=Path)
    parser.add_argument('artifact', type=Path)
    args = parser.parse_args()
    report = {'passed': False}
    provider = journey.Provider(secrets.token_bytes(32))
    provider.start()
    try:
        with TemporaryDirectory(prefix='helm-handoff-provider-') as root:
            helm = journey.Helm(Path(root), args.binary.resolve(), provider)
            with helm.server(helm.enabled(HELM_AGENT_WORKFLOW_V2='true')):
                exercise(helm, report)
            report['passed'] = True
    finally:
        provider.stop()
        args.artifact.write_text(json.dumps(report, indent=2) + '\n')


if __name__ == '__main__':
    main()
