"""J06–J14. Isolated process evidence. Never persist credentials or API bodies.

Failures to catch before activation: orphaned progress/receipt after transfer,
old fence reuse, silent review bypass, duplicated or hidden questions, stale
decisions, lost legacy claims, replay acquiring authority, muted fan-out,
repeated or missed expiry and rollback writers ignoring outstanding decisions.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time

from agent_admission_fixture import Fixture, operation
from agent_admission_journeys import request_body, separate_tokens


def workflow(f, binary, report):
    def get(task):
        return f.call('GET', '/tasks/' + task['id']).expect(200)

    def count(query, *params):
        with closing(sqlite3.connect(f.db_path)) as db:
            return db.execute(query, params).fetchone()[0]

    def worker(code):
        project = f.project(code)
        token, other = separate_tokens(f, project, code, 2)
        data = f.admit(project, token, request_body(title='Sample ' + code)).expect(200)['data']
        return project, data['task'], dict(token=token, session=data['session_id'], fence=data['fence']), other

    def pulse(state, **more):
        return dict(state=state, operation_id=operation(), summary='Synthetic evidence',
                    next_action='Inspect synthetic result', **more)

    def action(task, name, **more):
        return f.task_action(task, 'review', dict(request_id=task['work_status']['request']['id'],
                                                 action=name, **more))

    def race(task, name, **more):
        with ThreadPoolExecutor(2) as pool:
            replies = list(pool.map(lambda _: action(task, name, **more), range(2)))
        statuses = sorted(r.status for r in replies)
        assert statuses == [200, 409], statuses
        return statuses

    def alerts(task, event='work.requested'):
        return count('SELECT count(*) FROM notifications WHERE task_id=? AND event_type=?', task['id'], event)

    with f.server(binary, workflow=True):
        project, task, auth, other = worker('REV')
        f.call('POST', '/projects/REV/watch', {}).expect(201)
        f.call('POST', '/tasks/' + task['id'] + '/watch', {}).expect(201)
        body, key = pulse('handoff', intent='review'), operation()
        # Fail after progress and inbox insertion, before the keyed receipt.
        with closing(sqlite3.connect(f.db_path)) as db, db:
            db.execute("""CREATE TRIGGER reject_review BEFORE INSERT ON idempotency_keys
                          BEGIN SELECT RAISE(ABORT,'injected'); END""")
        try:
            fault = f.task_action(task, 'handoff', body, key=key, **auth)
            report['fault'] = fault.status
            fault.expect(500)
            assert get(task)['version'] == task['version'] and alerts(task) == 0
            assert count('SELECT count(*) FROM work_requests') == 0
        finally:
            with closing(sqlite3.connect(f.db_path)) as db, db:
                db.execute('DROP TRIGGER reject_review')
        sent = f.task_action(task, 'handoff', body, key=key, **auth).expect(200)
        assert not sent.get('claimed_by') and sent['work_status']['reason'] == 'review'
        assert 'legacy_handoff' not in sent['work_status']['facts']
        assert alerts(task) == 1
        assert f.task_action(task, 'handoff', body, key=key, **auth).expect(200) == sent
        f.task_action(sent, 'progress', pulse('working'), **auth).expect(403)
        f.admit(project, other, request_body(task_key=task['key'])).expect(409)
        f.task_action(sent, 'complete', {}).expect(409)
        f.task_action(sent, 'checklist', {'text': 'Obsolete worker'}, **auth).expect(403)
        f.task_action(sent, 'comments', {'body': 'Obsolete worker'}, **auth).expect(403)
        assert get(sent)['version'] == sent['version']
        report['old_session_secondary_writes'] = [403, 403]
        f.task_action(sent, 'review', {'action': 'accept', 'request_id': sent['work_status']['request']['id']},
                      token=other).expect(403)
        report['handoff'] = dict(replay=True, old_session=403, bypass=409, alerts=alerts(task))
        assert f.call('GET', '').expect(200)['agent_workflow_v2']
    # Retained writer must still protect, replay and resolve a pending review.
    with f.server(binary):
        f.task_action(sent, 'complete', {}).expect(409)
        assert f.task_action(task, 'handoff', body, key=key, **auth).expect(200) == sent
        report['review_race'] = race(sent, 'accept')
        decided = get(sent)
        assert decided.get('completed_at') and decided['work_status']['last_decision']['action'] == 'accept'
        assert alerts(task, 'work.decided') == 1
        recorded = f.call('GET', '/work-insights?section=history&project=REV').expect(200)['data']
        assert sum(row['recorded_acceptances'] for row in recorded) == 1
        _, old, auth, _ = worker('OLD')
        legacy = f.task_action(old, 'progress', pulse('handoff'), **auth).expect(200)
        assert legacy['claimed_by'] and legacy['work_status']['reason'] == 'legacy_handoff'
        generation = legacy['work_status']['claim_generation']
    with f.server(binary, workflow=True):
        recovery = dict(action='convert_review', claim_generation=generation, reason='Worker stopped')
        f.task_action(legacy, 'review', dict(recovery, claim_generation='stale')).expect(409)
        converted = f.task_action(legacy, 'review', recovery).expect(200)
        assert not converted.get('claimed_by')
        decision = get(converted)['work_status']['last_decision']
        assert decision['request_id'] == generation and decision['action'] == 'convert_review'
        assert decision['reason'] == recovery['reason'] and decision['actor_name']
        action(converted, 'changes', reason='Please revise the result').expect(200)
        assert get(converted)['work_status']['reason'] == 'blocked'
        report['legacy'] = dict(stale=409, converted=True, feedback='blocked')
        # A claim can go quiet without ever publishing. Renewal isn't progress.
        # A second claim by the same actor must not inherit a prior handoff.
        project, held, worker_auth, _ = worker('SLW')
        with closing(sqlite3.connect(f.db_path)) as db, db:
            db.execute("""UPDATE work_claim_deadlines SET started_at=strftime('%Y-%m-%dT%H:%M:%fZ','now','-16 minutes')
                          WHERE task_id=?""", (held['id'],))
        held = f.task_action(held, 'renew', {'lease_seconds': 3600}, **worker_auth).expect(200)
        assert get(held)['work_status']['reason'] == 'quiet'
        assert len(f.call('GET', '/my-work?view=review&project=SLW').expect(200)['data']) == 1
        held = f.task_action(held, 'progress', pulse('handoff'), **worker_auth).expect(200)
        held_generation = held['work_status']['claim_generation']
        intervention = dict(action='recover', reason='Offline worker', claim_generation=held_generation)
        released = f.task_action(held, 'review', intervention).expect(200)
        decision = get(released)['work_status']['last_decision']
        assert decision['request_id'] == held_generation and decision['action'] == 'recover'
        assert get(released)['work_status']['reason'] == 'unclaimed'
        resumed = f.admit(project, worker_auth['token'], request_body(task_key=held['key'])).expect(200)['data']['task']
        resumed = get(resumed)
        assert resumed['work_status']['reason'] == 'working'
        assert resumed['work_status']['claim_generation'] != held_generation
        assert not f.call('GET', '/my-work?view=review&project=SLW').expect(200)['data']
        report['quiet_without_progress'] = report['durable_intervention'] = True
        # Deletion and archival suspend the occurrence. Undo restores the
        # same decision and never creates a second notification or a claim.
        undo_project, old, auth, candidate = worker('UNDO')
        f.call('POST', '/tasks/' + old['id'] + '/watch', {}).expect(201)
        review = f.task_action(old, 'handoff', pulse('handoff', intent='review'), **auth).expect(200)
        request_id = review['work_status']['request']['id']
        f.call('DELETE', '/tasks/' + old['id'], version=review['version']).expect(204)
        assert count("SELECT count(*) FROM work_requests WHERE id=? AND resolved_at IS NULL", request_id) == 0
        restored = f.task_action(dict(review, version=review['version']+1), 'restore', {}).expect(200)
        assert restored['work_status']['request']['id'] == request_id and not restored.get('claimed_by')
        f.admit(undo_project, candidate, request_body(task_key=old['key'])).expect(409)
        archived = f.call('PATCH', '/projects/UNDO', {'archived': True}, version=undo_project['version']).expect(200)
        assert count("SELECT count(*) FROM work_requests WHERE id=? AND resolved_at IS NULL", request_id) == 0
        f.call('PATCH', '/projects/UNDO', {'archived': False}, version=archived['version']).expect(200)
        assert get(restored)['work_status']['request']['id'] == request_id
        assert alerts(old) == 1
        report['restored_review'] = True
        human = f.project('PAIR')
        card = f.task(human, 'Independent reviewer', column_id=f.column(human, 'active'))
        held = f.task_action(card, 'claim', {}).expect(200)
        asked = f.task_action(held, 'handoff', pulse('handoff', intent='review', finish_condition='Checked')).expect(200)
        action(asked, 'accept').expect(403)
        action(asked, 'cancel', reason='Withdraw own request').expect(200)
        report['self_acceptance'] = 403
        for code, expire in [('QSN', False), ('AGE', True)]:
            project, task, auth, other = worker(code)
            f.call('POST', '/tasks/' + task['id'] + '/watch', {}).expect(201)
            first = f.task_action(task, 'progress', pulse('waiting'), **auth).expect(200)
            again = f.task_action(first, 'progress', pulse('waiting'), **auth).expect(200)
            assert first['work_status']['request']['id'] == again['work_status']['request']['id']
            assert alerts(task) == 1
            if expire:
                f.expire(task)
                f.admit(project, other, request_body(task_key=task['key'])).expect(409)
            report[code] = race(again, 'answer', reason='Proceed with the second option')
            updated = get(task)
            assert not updated['work_status'].get('request')
            review = f.call('GET', '/my-work?view=review&project=' + code).expect(200)['data']
            assert len(review) == int(expire), 'answered question stayed in the queue'
            if expire:
                assert updated['work_status']['reason'] == 'expired'
                f.admit(project, other, request_body(task_key=task['key'])).expect(200)
            else:
                assert updated['claimed_by'] == task['claimed_by']
                f.task_action(updated, 'progress', pulse('waiting'), **auth).expect(200)
                assert alerts(task) == 2
        for intent in ['review', 'continuation']:
            project, task, auth, other = worker('CNT' if intent == 'continuation' else 'RDR')
            handoff = f.task_action(task, 'handoff', pulse('handoff', intent=intent), **auth).expect(200)
            if intent == 'review':
                handoff = action(handoff, 'continue', reason='Re-run the last check').expect(200)
            assert handoff['work_status']['reason'] == 'continuation'
            contenders = separate_tokens(f, project, 'Takeover ' + intent, 2)
            with ThreadPoolExecutor(2) as pool:
                replies = list(pool.map(lambda t: f.admit(project, t, request_body(task_key=task['key'])), contenders))
            report[intent] = sorted(r.status for r in replies)
            assert report[intent] == [200, 409]
            assert not get(task)['work_status'].get('request')
        _, task, auth, _ = worker('MUT')
        f.call('POST', '/tasks/' + task['id'] + '/watch', {}).expect(201)
        f.call('PATCH', '/notification-preferences', {'work_requests': False}).expect(200)
        q = f.task_action(task, 'progress', pulse('waiting'), **auth).expect(200)
        assert alerts(task) == 0 and q['work_status']['reason'] == 'waiting'
        f.call('PATCH', '/notification-preferences', {'work_requests': True}).expect(200)
        f.expire(task)
        report['muted_alerts'] = alerts(task)
        # A bounded sweep must reach the last project. Seed unrelated deadlines
        # through real admissions on the synthetic DB, then advance server time
        # for the selected rows only. One renewed claim stays out of the sweep.
        overdue = []
        for number in range(7):
            group = f.project(f'PG{number}')
            for i, token in enumerate(separate_tokens(f, group, f'Sweep {number}', 5)):
                acquired = f.admit(group, token, request_body(title=f'Expiry {i}')).expect(200)['data']
                overdue.append(acquired['task'])
        spared = overdue.pop()
        renewed = f.task_action(spared, 'renew', {'lease_seconds': 3600}, token=token,
                                session=acquired['session_id'], fence=acquired['fence']).expect(200)
        assert renewed['version'] == spared['version'] + 1
        for item in overdue:
            f.expire(item)
        # Record one occurrence per generation even across more than one page.
    for _ in range(2):
        with f.server(binary, workflow=True):
            for _ in range(50):
                if alerts(task, 'work.expired') and not count(
                        "SELECT count(*) FROM work_claim_deadlines WHERE reminded_at IS NULL AND julianday(deadline)<=julianday('now')"):
                    break
                time.sleep(.1)
            assert get(task)['work_status']['reason'] == 'waiting'
            report['expiry_reminders'] = count("SELECT count(*) FROM events WHERE task_id=? AND type='work.expired'", task['id'])
            assert alerts(task, 'work.expired') == 2  # owner and independent watcher
            assert count("SELECT count(DISTINCT recipient_id) FROM notifications WHERE task_id=? AND event_type='work.expired'", task['id']) == 2
            assert report['expiry_reminders'] == 1
            assert alerts(spared, 'work.expired') == 0
            for item in overdue:
                assert alerts(item, 'work.expired') == 1
            report['overdue_across_projects'] = len(overdue)
            report['renewed_reminders'] = 0
            assert count('SELECT count(*) FROM pragma_foreign_key_check') == 0


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('binary', type=Path)
    p.add_argument('artifact', type=Path)
    args = p.parse_args()
    evidence = {'sha256': sha256(args.binary.read_bytes()).hexdigest(), 'passed': False}
    try:
        with TemporaryDirectory() as root:
            workflow(Fixture(Path(root)), args.binary.resolve(), evidence)
        evidence['passed'] = True
    finally:
        args.artifact.parent.mkdir(exist_ok=True, parents=True)
        args.artifact.write_text(json.dumps(evidence, indent=2) + '\n')
        print(evidence)
