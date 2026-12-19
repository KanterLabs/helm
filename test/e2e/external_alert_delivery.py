"""Delivery ownership, suppression, network failures and shutdown journeys."""
import socket
import time

from external_alert_fixture import Session, subscribe, summary


def ownership(helm, project, evidence):
    """J21 and P34: competing workers, owner loss, bounded retry, uncertain success."""
    provider, out = helm.provider, {}
    with helm.server(helm.enabled(), second=True):
        owner, ada = helm.login('owner'), helm.login('ada')
        subscribe(ada)
        owner.ok('PUT', '/admin/external-alerts/channel', {'paused': True, 'reason': 'Queue the race'})
        mark, queued = provider.mark(), [helm.occurrence(owner, project, ['ada']) for _ in range(12)]
        time.sleep(.5)
        held = provider.count() - mark
        provider.delay = .05
        owner.ok('PUT', '/admin/external-alerts/channel', {'paused': False, 'reason': 'Start the race'})
        rows = [helm.wait(item, 'ada', {'delivered'}) for item in queued]
        provider.delay = 0
        time.sleep(.5)
        keys = [entry['key'] for entry in provider.since(mark)]
        out['competing_workers'] = {'server_processes': 2, 'queued': 12, 'sent_while_paused': held,
                                    'provider_requests': len(keys), 'distinct_keys': len(set(keys)),
                                    'max_requests_per_delivery': max(keys.count(key) for key in keys),
                                    'attempts': sorted({row['attempts'] for row in rows})}
        assert held == 0 and len(keys) == 12 == len(set(keys)) and out['competing_workers']['attempts'] == [1]

    def interrupted(extra, name):
        with helm.server(helm.enabled(**extra)):
            owner = helm.login('owner')
            provider.release.clear()
            provider.mode, mark = 'hang', provider.mark()
            item = helm.occurrence(owner, project, ['ada'])
            deadline = time.monotonic() + 10
            while provider.count() == mark and time.monotonic() < deadline:
                time.sleep(.02)
            assert provider.count() == mark + 1, 'provider never accepted the request'
            # An unrelated write commits while the provider holds the call open.
            began = time.monotonic()
            owner.ok('POST', f"/projects/{project['key']}/tasks", {'title': 'Unrelated write'}, 201)
            write_ms = round((time.monotonic() - began) * 1000)
            during = summary(helm.row(item, 'ada'))
            helm.kill()
            provider.mode = 'ok'
            provider.release.set()
        with helm.server(helm.enabled(**extra)):
            owner = helm.login('owner')
            row = helm.wait(item, 'ada', {'uncertain', 'delivered'})
            time.sleep(.6)
            key = row['provider_key']
            result = {'during_call': during, 'unrelated_write_committed_ms': write_ms, 'after_restart': summary(row),
                      'requests_for_key': provider.count(key), 'accepted_once': key in provider.accepted}
            if row['state'] == 'uncertain':
                path = f"/admin/external-alerts/deliveries/{row['id']}/retry"
                result['retry_without_acknowledgement'] = owner.code('POST', path, {})
                owner.ok('POST', path, {'acknowledge_duplicate_risk': True})
                result['after_acknowledged_retry'] = summary(helm.wait(item, 'ada', {'delivered'}))
                result['requests_after_retry'] = provider.count(key)
            out[name] = result
            return result

    lost = interrupted({}, 'owner_lost_without_provider_idempotency')
    assert lost['after_restart']['state'] == 'uncertain' and lost['after_restart']['reason'] == 'owner_lost_after_send'
    assert lost['requests_for_key'] == 1 and lost['retry_without_acknowledgement'] == [409, 'duplicate_risk_unacknowledged']
    assert lost['requests_after_retry'] == 2 and lost['unrelated_write_committed_ms'] < 2000
    provider.dedupe = True
    reused = interrupted({'HELM_EXTERNAL_ALERTS_PROVIDER_IDEMPOTENT': 'true'}, 'owner_lost_with_provider_idempotency')
    provider.dedupe = False
    assert reused['after_restart'] == {'state': 'delivered', 'reason': '', 'attempts': 2}
    assert reused['requests_for_key'] == 2 and reused['accepted_once']

    with helm.server(helm.enabled(HELM_EXTERNAL_ALERTS_RETRY_BASE='300ms')):
        owner = helm.login('owner')
        provider.mode, mark = 'down', provider.mark()
        item = helm.occurrence(owner, project, ['ada'])
        deadline = time.monotonic() + 10
        while provider.count() - mark < 2 and time.monotonic() < deadline:
            time.sleep(.02)
        before_restart = helm.row(item, 'ada')['attempts']
    with helm.server(helm.enabled()):
        owner, ada = helm.login('owner'), helm.login('ada')
        row = helm.wait(item, 'ada', {'exhausted'})
        time.sleep(1)
        key = row['provider_key']
        listing = owner.ok('GET', '/admin/external-alerts/deliveries?outcome=exhausted')['data']
        inbox = ada.ok('GET', '/notifications?unread=true')['data']
        target = next(entry for entry in inbox if entry.get('task_id') == item['task']['id'])
        ada.ok('POST', f"/notifications/{target['id']}/read")
        provider.mode = 'ok'
        retried = owner.ok('POST', f"/admin/external-alerts/deliveries/{row['id']}/retry", {})
        final = helm.wait(item, 'ada', {'delivered'})
        again = owner.code('POST', f"/admin/external-alerts/deliveries/{row['id']}/retry", {})
        admin = owner.ok('GET', '/admin/external-alerts')
        out['bounded_retry'] = {
            'attempts_before_restart': before_restart, 'exhausted': summary(row), 'requests_for_key': provider.count(key) - 1,
            'listed_as_exhausted': any(entry['id'] == row['id'] for entry in listing),
            'inbox_item_readable_during_outage': True, 'retry_outcome': retried['outcome'],
            'after_retry': summary(final), 'retry_of_delivered': again,
            'audit_actions': sorted({entry['action'] for entry in admin['audit']})}
        assert before_restart >= 2 and row['attempts'] == 5 and row['reason'] == 'retries_exhausted'
        assert out['bounded_retry']['requests_for_key'] == 5 and again == [409, 'delivery_not_retryable']
        assert {'delivery.retry', 'channel.pause', 'channel.resume'} <= set(out['bounded_retry']['audit_actions'])
    evidence['J21_ownership'] = out


def suppression(helm, project, evidence):
    """J22 and P35: opt out, revoke, resolve, disable, reopen a permitted link; P36 outage and rollback."""
    provider, out = helm.provider, {}
    with helm.server(helm.enabled()):
        owner = helm.login('owner')
        ada, ben, cam = (helm.login(name) for name in ('ada', 'ben', 'cam'))
        subscribe(ben), subscribe(cam)
        denied = {'member_summary': ben.code('GET', '/admin/external-alerts'),
                  'member_list': ben.code('GET', '/admin/external-alerts/deliveries'),
                  'member_pause': ben.code('PUT', '/admin/external-alerts/channel', {'paused': True, 'reason': 'x'}),
                  'pause_without_reason': owner.code('PUT', '/admin/external-alerts/channel', {'paused': True})}
        owner.ok('PUT', '/admin/external-alerts/channel', {'paused': True, 'reason': 'Hold the queue'})
        mark = provider.mark()
        kept, resolved = helm.occurrence(owner, project, ['ada', 'ben', 'cam']), helm.occurrence(owner, project, ['ada'])
        time.sleep(.5)
        counts = owner.ok('GET', '/admin/external-alerts')
        ben.ok('DELETE', '/external-alerts/subscription')
        owner.ok('PATCH', f"/members/{helm.people['cam']['id']}", {'project_ids': []})
        with helm.db() as db:
            db.execute("UPDATE work_requests SET resolved_at=created_at, resolution='accept' WHERE id=?", (resolved['request'],))
        owner.ok('PUT', '/admin/external-alerts/channel', {'paused': False, 'reason': 'Resume'})
        rows = {'opted_out': helm.wait(kept, 'ben', {'suppressed'}), 'access_revoked': helm.wait(kept, 'cam', {'suppressed'}),
                'request_resolved': helm.wait(resolved, 'ada', {'suppressed'}), 'still_permitted': helm.wait(kept, 'ada', {'delivered'})}
        time.sleep(.5)
        sent = provider.since(mark)
        out['suppression'] = {'paused_channel': {'state': counts['channel']['state'], 'pending': counts['counts']['pending'],
                                                 'provider_requests': 0},
                              'outcomes': {name: summary(row) for name, row in rows.items()},
                              'provider_requests_after_resume': len(sent), 'denied': denied}
        assert counts['channel']['state'] == 'paused' and counts['counts']['pending'] == 4
        assert [rows[n]['reason'] for n in ('opted_out', 'access_revoked', 'request_resolved')] == [
            'unsubscribed', 'access_revoked', 'request_resolved']
        assert len(sent) == 1 and sent[0]['key'] == rows['still_permitted']['provider_key']
        assert denied == {'member_summary': [403, 'forbidden'], 'member_list': [403, 'forbidden'],
                          'member_pause': [403, 'forbidden'], 'pause_without_reason': [400, 'invalid_request']}, denied

        link = '/external-alerts/links/' + rows['still_permitted']['id']
        opened = ada.ok('GET', link)
        out['link'] = {'recipient': 200, 'path_matches_task': opened['path'].endswith('/tasks/' + kept['task']['key']),
                       'signed_out': Session(helm.base).code('GET', link), 'other_member': ben.code('GET', link),
                       'administrator_not_recipient': owner.code('GET', link),
                       'revoked_recipient_own_link': cam.code('GET', '/external-alerts/links/' + rows['access_revoked']['id'])}
        owner.ok('PATCH', f"/members/{helm.people['ada']['id']}", {'project_ids': []})
        out['link']['recipient_after_revocation'] = ada.code('GET', link)
        owner.ok('PATCH', f"/members/{helm.people['ada']['id']}", {'project_ids': [project['id']]})
        out['link']['recipient_after_regrant'] = ada.call('GET', link)[0]
        missing = [404, 'not_found']
        assert out['link'] == {'recipient': 200, 'path_matches_task': True, 'signed_out': [401, 'unauthorized'],
                               'other_member': missing, 'administrator_not_recipient': missing,
                               'revoked_recipient_own_link': missing, 'recipient_after_revocation': missing,
                               'recipient_after_regrant': 200}, out['link']

        # P36: the provider goes away entirely, then returns.
        provider.stop()
        outage = helm.occurrence(owner, project, ['ada'])
        deadline = time.monotonic() + 10
        while helm.row(outage, 'ada')['attempts'] < 2 and time.monotonic() < deadline:
            time.sleep(.05)
        waiting = helm.row(outage, 'ada')
        listed = owner.ok('GET', '/admin/external-alerts/deliveries?outcome=delayed')['data']
        inbox_during = ada.call('GET', '/notifications')[0]
        provider.start()
        recovered = helm.wait(outage, 'ada', {'delivered'})
        out['outage'] = {'while_offline': summary(waiting), 'shown_as_delayed': any(e['id'] == waiting['id'] for e in listed),
                         'inbox_status_while_offline': inbox_during, 'after_recovery': summary(recovered),
                         'requests_for_key': provider.count(recovered['provider_key'])}
        assert waiting['state'] == 'pending' and waiting['attempts'] >= 2 and inbox_during == 200
        assert out['outage']['shown_as_delayed'] and out['outage']['requests_for_key'] == 1

    # Operator rollback drill: remove the setting, restart, restore it.
    mark = provider.mark()
    with helm.server():
        owner, ada = helm.login('owner'), helm.login('ada')
        queued = helm.occurrence(owner, project, ['ada'])
        time.sleep(.8)
        status = ada.ok('GET', '/external-alerts/subscription')
        off = {'available': status['available'], 'subscription_kept': status['subscription'] is not None,
               'queued': summary(helm.row(queued, 'ada')), 'provider_requests': provider.count() - mark,
               'inbox_status': ada.call('GET', '/notifications')[0],
               'opt_out_still_possible': ben_can_opt_out(helm)}
    with helm.server(helm.enabled()):
        back = helm.wait(queued, 'ada', {'delivered'})
    out['rollback_drill'] = {'disabled': off, 'after_re_enable': summary(back),
                             'provider_requests': provider.count() - mark}
    assert off['available'] is False and off['subscription_kept'] and off['provider_requests'] == 0
    assert off['queued']['state'] == 'pending' and off['inbox_status'] == 200 and off['opt_out_still_possible']
    assert out['rollback_drill']['provider_requests'] == 1
    evidence['J22_suppression'] = out


def ben_can_opt_out(helm):
    cam = helm.login('cam')
    cam.ok('DELETE', '/external-alerts/subscription')
    return cam.ok('GET', '/external-alerts/subscription')['subscription'] is None


def transport_boundaries(helm, project, evidence):
    out, provider = {}, helm.provider
    for mode in ('reject_tls', 'stall_tls'):
        # Only ClientHello reaches this loopback peer. It never accepts TLS.
        with socket.socket() as peer:
            peer.bind(('127.0.0.1', 0))
            peer.listen(3)
            peer.settimeout(5)
            url = f'https://127.0.0.1:{peer.getsockname()[1]}/test'
            config = helm.enabled(HELM_EXTERNAL_ALERTS_SYNTHETIC='false', HELM_EXTERNAL_ALERTS_WEBHOOK_URL=url,
                                  HELM_EXTERNAL_ALERTS_RETRY_BASE='5s', HELM_EXTERNAL_ALERTS_CALL_TIMEOUT='350ms')
            with helm.server(config):
                ada, owner = helm.login('ada'), helm.login('owner')
                subscribe(ada)
                item = helm.occurrence(owner, project, ['ada'])
                connection, _ = peer.accept()
                with connection:
                    connection.settimeout(2)
                    assert connection.recv(1024).startswith(b'\x16'), 'expected a TLS ClientHello'
                    if mode == 'reject_tls':
                        connection.sendall(b'HTTP/1.0 400 Invalid handshake\r\n\r\n')
                    else:
                        time.sleep(.55)
                    outcome = helm.wait(item, 'ada', {'pending', 'uncertain'}, timeout=3)
                    assert outcome['state'] == 'pending' and outcome['reason'] == 'provider_unreachable', mode
                    out[mode] = summary(outcome)
                ada.ok('DELETE', '/external-alerts/subscription')
    with helm.server(helm.enabled(HELM_EXTERNAL_ALERTS_CALL_TIMEOUT='300ms')):
        ada, owner = helm.login('ada'), helm.login('owner')
        subscribe(ada)
        provider.release.clear()
        provider.mode = 'hang'
        try:
            item = helm.occurrence(owner, project, ['ada'])
            outcome = helm.wait(item, 'ada', {'uncertain', 'exhausted'}, timeout=5)
            assert outcome['state'] == 'uncertain'
            time.sleep(.6)
            assert provider.count(outcome['provider_key']) == 1
            out['response_lost'] = summary(outcome)
        finally:
            provider.mode = 'ok'
            provider.release.set()
    evidence['transport_boundaries'] = out


def shutdown_drain(helm, project, evidence):
    provider = helm.provider
    with helm.server(helm.enabled(HELM_EXTERNAL_ALERTS_LEASE='36s', HELM_EXTERNAL_ALERTS_CALL_TIMEOUT='16s')):
        owner, ada = helm.login('owner'), helm.login('ada')
        subscribe(ada)
        mark = provider.mark()
        provider.delay = 11.2
        try:
            item = helm.occurrence(owner, project, ['ada'])
            deadline = time.monotonic() + 5
            while provider.count() == mark and time.monotonic() < deadline:
                time.sleep(.02)
            assert provider.count() == mark + 1
            process = helm.processes[0]
            process.terminate()
            assert process.wait(timeout=24) == 0
            result = helm.row(item, 'ada')
            assert result['state'] == 'delivered', 'shutdown closed before the response was recorded'
            assert provider.count(result['provider_key']) == 1
            evidence['shutdown_drain'] = {'call_timeout_seconds': 16, 'provider_delay_seconds': 11.2,
                                          'recorded': summary(result), 'requests': 1}
        finally:
            provider.delay = 0
