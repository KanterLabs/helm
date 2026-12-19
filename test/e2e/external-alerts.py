#!/usr/bin/env python3
"""Exercise P33–P36, J21 and J22 against isolated Helm processes.

Failure inventory: test/e2e/EXTERNAL_ALERTS_FAILURES.md. Every provider request
goes to the loopback synthetic provider. Sessions are real local-auth
cookies. Evidence holds counts, states, reasons and field names only.
"""
from argparse import ArgumentParser
import json
import os
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
import time

from external_alert_fixture import FAST, PAYLOAD_FIELDS, Helm, Provider, Session, free_port, subscribe, summary
from external_alert_delivery import ben_can_opt_out, ownership, shutdown_drain, suppression, transport_boundaries


def disabled_by_default(helm, evidence):
    with helm.server():
        owner, project = helm.setup()
        status = owner.ok('GET', '/external-alerts/subscription')
        refused = owner.code('PUT', '/external-alerts/subscription', {'consent': True, 'consent_version': 1})
        helm.occurrence(owner, project, ['ada'])
        time.sleep(.5)
        inbox = helm.login('ada').ok('GET', '/notifications')['data']
        admin = owner.ok('GET', '/admin/external-alerts')
        evidence['disabled_by_default'] = {
            'available': status['available'], 'channel': status['channel']['state'], 'consent': refused,
            'deliveries': len(helm.rows()), 'provider_requests': helm.provider.count(),
            'inbox_items': len(inbox), 'admin_state': admin['channel']['state']}
        assert status['available'] is False and refused == [409, 'external_alerts_disabled']
        assert not helm.rows() and helm.provider.count() == 0 and len(inbox) == 1
    return owner, project


def rejected_settings(helm, evidence):
    results = {}
    for name, extra in {
        'plain_http': {'HELM_EXTERNAL_ALERTS_SYNTHETIC': '', 'HELM_EXTERNAL_ALERTS_WEBHOOK_URL': 'http://example.test/hook'},
        'credentials_in_url': {'HELM_EXTERNAL_ALERTS_SYNTHETIC': '', 'HELM_EXTERNAL_ALERTS_WEBHOOK_URL': 'https://user:pw@example.test/hook'},
        'synthetic_not_loopback': {'HELM_EXTERNAL_ALERTS_WEBHOOK_URL': 'http://example.test/hook'},
        'missing_destination': {'HELM_EXTERNAL_ALERTS_WEBHOOK_URL': ''},
    }.items():
        with helm.server(helm.enabled(**extra)):
            owner = helm.login('owner')
            status = owner.ok('GET', '/external-alerts/subscription')
            admin = owner.ok('GET', '/admin/external-alerts')['channel']
            results[name] = {'available': status['available'], 'state': admin['state'],
                             'projects_readable': owner.call('GET', '/projects')[0]}
            assert status['available'] is False and admin['state'] == 'misconfigured', name
            assert results[name]['projects_readable'] == 200
    evidence['rejected_settings'] = results


def rules(helm, project, evidence):
    """P33: consent, minimal payload, mute, destination change, no subscription."""
    provider, out = helm.provider, {}
    with helm.server(helm.enabled()):
        owner, ada, ben = (helm.login(name) for name in ('owner', 'ada', 'ben'))
        first = helm.occurrence(owner, project, ['ada', 'ben'])
        time.sleep(.6)
        out['no_subscription'] = {'deliveries': len(helm.rows()), 'provider_requests': provider.count()}
        assert not helm.rows() and provider.count() == 0
        agent = owner.ok('POST', '/agents', {'name': 'Synthetic agent', 'project_ids': [project['id']]}, 201)
        token = owner.ok('POST', f"/agents/{agent['id']}/tokens", {
            'name': 'Synthetic', 'scopes': ['tasks:read', 'tasks:write', 'projects:read'],
            'project_ids': [project['id']]}, 201)['token']
        out['consent'] = {
            'missing': ada.code('PUT', '/external-alerts/subscription', {}),
            'false': ada.code('PUT', '/external-alerts/subscription', {'consent': False, 'consent_version': 1}),
            'outdated': ada.code('PUT', '/external-alerts/subscription', {'consent': True, 'consent_version': 0}),
            'agent_token': Session(helm.base, token).code('PUT', '/external-alerts/subscription',
                                                          {'consent': True, 'consent_version': 1}),
            'signed_out': Session(helm.base).code('GET', '/external-alerts/subscription')}
        assert out['consent'] == {'missing': [400, 'consent_required'], 'false': [400, 'consent_required'],
                                  'outdated': [409, 'consent_outdated'], 'agent_token': [403, 'forbidden'],
                                  'signed_out': [401, 'unauthorized']}, out['consent']
        granted = subscribe(ada)
        assert granted['subscription']['state'] == 'active' and granted['channel']['destination'] == '127.0.0.1'
        assert first['request'] not in {row['occurrence_id'] for row in helm.rows()}, 'consent must not backfill'

        mark = provider.mark()
        second = helm.occurrence(owner, project, ['ada', 'ben'])
        row = helm.wait(second, 'ada', {'delivered'})
        time.sleep(.4)
        sent = provider.since(mark)
        assert len(sent) == 1 and helm.row(second, 'ben') is None
        body = json.loads(sent[0]['body'])
        text = sent[0]['body'].decode()
        private = [second['task']['title'], second['task']['id'], second['task']['key'], project['id'], project['key'],
                   project['name'], helm.people['ada']['id'], helm.people['ada']['email'], 'Synthetic ada',
                   helm.password, 'Review requested']
        link = body['link']
        out['payload'] = {
            'fields': sorted(body), 'bytes': len(sent[0]['body']), 'signed': sent[0]['signed'],
            'credentials_forwarded': sent[0]['cookie'], 'private_values_present': sum(v in text for v in private),
            'link_is_opaque_alert_path': link == f"{helm.base}/alerts/{body['delivery_id']}",
            'provider_key_is_stable_header': sent[0]['key'] == row['provider_key'], 'delivery': summary(row)}
        assert out['payload']['fields'] == PAYLOAD_FIELDS and sent[0]['signed'] and not sent[0]['cookie']
        assert out['payload']['private_values_present'] == 0 and out['payload']['link_is_opaque_alert_path']
        assert out['payload']['provider_key_is_stable_header'] and row['attempts'] == 1

        mark = provider.mark()
        ada.ok('PUT', '/external-alerts/subscription', {'consent': True, 'consent_version': 1, 'paused': True})
        paused = helm.wait(helm.occurrence(owner, project, ['ada']), 'ada', {'suppressed'})
        subscribe(ada)
        with helm.db() as db:
            db.execute("""INSERT INTO notification_preferences(actor_id, work_requests, updated_at) VALUES (?, 0, 'x')
                          ON CONFLICT(actor_id) DO UPDATE SET work_requests=0""", (helm.people['ada']['id'],))
        muted = helm.wait(helm.occurrence(owner, project, ['ada']), 'ada', {'suppressed'})
        with helm.db() as db:
            db.execute('UPDATE notification_preferences SET work_requests=1 WHERE actor_id=?', (helm.people['ada']['id'],))
        provider.mode = 'redirect'
        redirected = helm.wait(helm.occurrence(owner, project, ['ada']), 'ada', {'exhausted'})
        provider.mode = 'ok'
        out['mute'] = {'subscription_paused': summary(paused), 'category_muted': summary(muted)}
        out['redirect'] = {'delivery': summary(redirected), 'requests': len(provider.since(mark)),
                           'followed': any(b'elsewhere' in e['body'] for e in provider.since(mark))}
        assert paused['reason'] == 'subscription_paused' and muted['reason'] == 'category_muted'
        assert redirected['reason'] == 'provider_rejected' and out['redirect']['requests'] == 1

    moved = Provider(provider.key)
    moved.start()
    try:
        with helm.server(helm.enabled(HELM_EXTERNAL_ALERTS_WEBHOOK_URL=moved.url + '/moved')):
            owner, ada = helm.login('owner'), helm.login('ada')
            status = ada.ok('GET', '/external-alerts/subscription')
            changed = helm.wait(helm.occurrence(owner, project, ['ada']), 'ada', {'suppressed'})
            subscribe(ada)
            renewed = helm.wait(helm.occurrence(owner, project, ['ada']), 'ada', {'delivered'})
            out['destination_change'] = {'consent_current': status['subscription']['destination_current'],
                                         'before_new_consent': summary(changed), 'after_new_consent': summary(renewed),
                                         'new_destination_requests': moved.count()}
            assert changed['reason'] == 'destination_changed' and moved.count() == 1
            assert status['subscription']['destination_current'] is False
    finally:
        moved.stop()
    evidence['P33_rules'] = out


def consent_boundaries(helm, project, evidence):
    path = '/external-alerts/subscription'
    channel = '/admin/external-alerts/channel'
    provider = helm.provider
    mark = provider.mark()
    with helm.server(helm.enabled()):
        owner, ada = helm.login('owner'), helm.login('ada')
        assert owner.ok('PUT', channel, {'paused': True, 'reason': 'Hold grant changes'})['channel']['state'] == 'paused'
        original = subscribe(ada)['subscription']
        old = helm.occurrence(owner, project, ['ada'])
        changed = subscribe(ada)['subscription']
        assert changed['id'] != original['id'], 'renewing consent reused an old grant'
        second = helm.occurrence(owner, project, ['ada'])
    with helm.server():
        ada = helm.login('ada')
        paused = ada.ok('PUT', path, {'paused': True})['subscription']
        assert paused['state'] == 'paused' and paused['consented_at'] == changed['consented_at']
        assert paused['id'] == changed['id'] and not paused['destination_current']
        assert ada.call('PUT', path, {'paused': False})[0] == 409
    with helm.server(helm.enabled()):
        ada, owner = helm.login('ada'), helm.login('owner')
        resumed = ada.ok('PUT', path, {'paused': False})['subscription']
        assert resumed['id'] == paused['id'] and resumed['consented_at'] == paused['consented_at']
        assert resumed['state'] == 'active'
        before_change = helm.occurrence(owner, project, ['ada'])
    # Keep the same hostname. Consent covers the exact destination, including the path.
    moved = helm.enabled(HELM_EXTERNAL_ALERTS_WEBHOOK_URL=provider.url + '/new')
    with helm.server(moved):
        ada, owner = helm.login('ada'), helm.login('owner')
        outdated = ada.ok('PUT', path, {'paused': True})['subscription']
        assert not outdated['destination_current'] and outdated['consented_at'] == paused['consented_at']
        assert ada.call('PUT', path, {'paused': False})[0] == 409
        on_new = subscribe(ada)['subscription']
        assert on_new['id'] != resumed['id']
        stale = helm.occurrence(owner, project, ['ada'])
        ada.ok('DELETE', path)
        latest = subscribe(ada)['subscription']
        assert latest['id'] != on_new['id']
        moved_card = helm.occurrence(owner, project, ['ada'])
        foreign = owner.ok('POST', '/projects', {'name': 'Synthetic move', 'key': 'OTHERALR'}, 201)
        # Simulate a retained writer that moved a task without rewriting old delivery history.
        with helm.db() as db:
            # Authorize the actor for the historical project only. The task relation is newer.
            other_task = owner.ok('POST', '/projects/OTHERALR/tasks', {'title': 'Relocated'}, 201)
            db.execute('UPDATE external_alert_deliveries SET task_id=? WHERE occurrence_id=?',
                       (other_task['id'], moved_card['request']))
        current = helm.occurrence(owner, project, ['ada'])
        assert owner.ok('PUT', channel, {'paused': False, 'reason': 'Verify current grants'})['channel']['state'] == 'active'
        rows = [helm.wait(item, 'ada', {'suppressed', 'delivered'})
                for item in (old, second, before_change, stale, moved_card, current)]
        assert [row['state'] for row in rows] == ['suppressed'] * 5 + ['delivered']
        assert rows[4]['reason'] == 'target_unavailable'
        assert provider.count() - mark == 1
        assert provider.since(mark)[0]['key'] == rows[-1]['provider_key']
        assert ada.code('GET', '/external-alerts/links/' + rows[4]['id']) == [404, 'not_found']
        # A renewed destination with the old queue still pending must not
        # borrow the latest consent, even without withdrawing the old grant.
        owner.ok('PUT', channel, {'paused': True, 'reason': 'Hold the source destination'})
        queued = helm.occurrence(owner, project, ['ada'])
    with helm.server(helm.enabled()):
        ada, owner = helm.login('ada'), helm.login('owner')
        subscribe(ada)
        owner.ok('PUT', channel, {'paused': False, 'reason': 'Check destination generation'})
        final = helm.wait(queued, 'ada', {'delivered', 'suppressed'})
        assert final['state'] == 'suppressed' and final['reason'] == 'consent_changed'
        assert provider.count() - mark == 1
        evidence['grant_boundaries'] = {'pause_preserved_grant': True, 'offline_pause': True,
                                        'outdated_pause': True, 'stale_resume_denied': True,
                                        'outcomes': [summary(r) for r in rows], 'new_destination': summary(final),
                                        'provider_requests': 1}


def main():
    parser = ArgumentParser()
    parser.add_argument('binary', type=Path)
    parser.add_argument('evidence', type=Path)
    args = parser.parse_args()
    evidence, provider = {'result': 'failed'}, Provider(secrets.token_bytes(32))
    provider.start()
    try:
        with TemporaryDirectory(prefix='helm-external-alerts-', dir=os.environ.get('TMPDIR')) as temp:
            helm = Helm(Path(temp), args.binary.resolve(), provider)
            _, project = disabled_by_default(helm, evidence)
            rejected_settings(helm, evidence)
            rules(helm, project, evidence)
            ownership(helm, project, evidence)
            suppression(helm, project, evidence)
            consent_boundaries(helm, project, evidence)
            transport_boundaries(helm, project, evidence)
            shutdown_drain(helm, project, evidence)
            with helm.db() as db:
                evidence['ledger'] = {
                    'provider_requests': provider.count(), 'deliveries_by_state': dict(db.execute(
                        'SELECT state, count(*) FROM external_alert_deliveries GROUP BY state ORDER BY state')),
                    'max_attempts': db.execute('SELECT max(attempts) FROM external_alert_deliveries').fetchone()[0],
                    'live_providers_contacted': 0}
            assert evidence['ledger']['max_attempts'] <= 5
        evidence['result'] = 'passed'
    finally:
        if provider.server:
            provider.stop()
        args.evidence.parent.mkdir(parents=True, exist_ok=True)
        args.evidence.write_text(json.dumps(evidence, indent=2, sort_keys=True) + '\n')


if __name__ == '__main__':
    main()
