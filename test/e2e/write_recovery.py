#!/usr/bin/env python3
"""Exercise J03–05 and J18 against an isolated loopback Helm binary.

Failure inventory: counter advances without children, response hydration fails,
a receipt insert aborts or silently skips, two writers both miss, a reply is
lost, a retry follows deletion/restart, a caller changes input or authority,
a bulk subset is repeated, and a writer is held. The sibling Go journeys cover
pooled page limits, real SQLite FULL, reusable space and unavailable telemetry.
Artifacts include only numeric deltas and comparisons, never payloads or keys.
"""
from argparse import ArgumentParser
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Barrier
from urllib import request

from agent_admission_fixture import Fixture, operation
from write_recovery_fixture import TABLES, Reply, delta, image_part, imported_images, snapshot, submit


def journey(server, binary, evidence):
    restart = []
    with server.server(binary), closing(sqlite3.connect(server.db_path, isolation_level=None)) as db:
        project = server.project('KEY')
        create = '/projects/KEY/tasks'
        task = {'title': 'Synthetic task', 'initial_checklist': ['One', 'Two']}

        def verify(name, path, payload, *, expected=201, fault='idempotency_keys', **options):
            key = operation()
            before = snapshot(db)
            db.execute(f"""CREATE TRIGGER reject_write AFTER INSERT ON {fault}
                           BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END""")
            try:
                failure = submit(server, path, payload, key, **options)
            finally:
                db.execute('DROP TRIGGER reject_write')
            failed = snapshot(db)
            results = evidence[name] = {'failure': failure.status, 'after_failure': delta(before, failed)}
            success = submit(server, path, payload, key, **options)
            committed = snapshot(db)
            replay = submit(server, path, payload, key, **options)
            results.update(retry=success.status, replay=replay.status, same_response=success == replay,
                           after_retry=delta(before, committed), repeated_effects=delta(committed, snapshot(db)))
            assert failure.status >= 500 and not failure.location and not failure.etag, name
            assert failed == before and success.status == expected and replay == success, name
            assert not results['repeated_effects'] and results['after_retry']['idempotency_keys'] == 1, name
            if expected == 201 and path.endswith(('/tasks', '/tickets')):
                assert success.location and success.etag and results['after_retry']['tasks'] == 1, name
            if payload is not None and isinstance(payload, dict):
                changed = {**payload}
                field = next((k for k in ('title', 'name', 'body') if k in changed), None)
                if field:
                    changed[field] += ' changed'
                    mismatch = submit(server, path, changed, key, **options)
                    results['changed_input'] = mismatch.status
                    assert mismatch.status == 409 and mismatch.data()['error']['code'] == 'idempotency_key_reused', name
            if not options.get('token'):
                restart.append((name, path, payload, key, options, success))
            return success.data()

        first = verify('task', create, task)
        assert evidence['task']['after_retry']['task_checklist_items'] == 2
        assert evidence['task']['after_retry']['next_numbers'] == 1
        verify('project', '/projects', {'name': 'Synthetic project', 'key': 'NEW'})
        focus = verify('focus', '/projects/KEY/releases', {'name': 'Synthetic focus'})
        verify('delete_focus', '/releases/' + focus['id'], None, method='DELETE', version=focus['version'], expected=204)
        bug = verify('bug', create, {'title': 'Synthetic bug', 'kind': 'bug', 'bug': {'actual_behavior': 'Synthetic issue'}})
        bug_path = '/tasks/' + bug['id']
        triaged = verify('triage', bug_path + '/triage', {'severity': 's2', 'priority': 'urgent'}, version=1, expected=200)
        resolved = verify('resolve', bug_path + '/resolve', {'resolution': 'fixed', 'note': 'Synthetic fix'},
                          version=triaged['version'], expected=200)
        verify('reopen', bug_path + '/reopen', {'reason': 'Synthetic regression'}, version=resolved['version'], expected=200)
        assert evidence['resolve']['after_retry']['comments'] == 1
        verify('ticket', '/projects/KEY/tickets', {'title': 'Synthetic ticket'})
        intake = verify('intake', '/tickets', {'title': 'Synthetic queue'})
        verify('ticket_file', '/tickets/' + intake['id'] + '/file', {'project': project['id']}, expected=200)
        # Release the response without reading its body, then recover it from
        # another connection with the same input. Repeat after a process restart.
        lost_key = operation()
        before = snapshot(db)
        discarded = submit(server, create, task, lost_key, drop_reply=True)
        recovered = submit(server, create, task, lost_key)
        evidence['dropped_reply'] = {'status': discarded.status, 'retry': recovered.status,
                                     'delta': delta(before, snapshot(db))}
        assert discarded.status == recovered.status == 201
        assert evidence['dropped_reply']['delta']['tasks'] == 1
        restart.append(('dropped_reply', create, task, lost_key, {}, recovered))
        label = server.call('POST', '/projects/KEY/labels', {'name': 'Synthetic label', 'color': '#123456'}).expect(201)
        verify('child', create, {'title': 'Synthetic child', 'parent_id': recovered.data()['id'],
                                 'label_ids': [label['id']], 'initial_checklist': ['Example']})
        assert evidence['child']['after_retry']['task_labels'] == 1
        for table in ('tasks', 'task_checklist_items', 'events'):
            verify('abort_' + table, create, task, fault=table)
        # A trigger removes a just-inserted task from the response query.
        db.execute("""CREATE TRIGGER hide_task AFTER INSERT ON tasks
                       BEGIN UPDATE tasks SET deleted_at = datetime('now') WHERE id = NEW.id; END""")
        before = snapshot(db)
        try:
            hydration = submit(server, create, task, operation())
        finally:
            db.execute('DROP TRIGGER hide_task')
        evidence['hydration'] = {'status': hydration.status, 'delta': delta(before, snapshot(db))}
        assert hydration.status >= 400 and before == snapshot(db)
        db.execute('CREATE TRIGGER skip_receipt BEFORE INSERT ON idempotency_keys BEGIN SELECT RAISE(IGNORE); END')
        try:
            skipped = submit(server, create, task, operation())
        finally:
            db.execute('DROP TRIGGER skip_receipt')
        evidence['skipped_receipt'] = {'status': skipped.status, 'delta': delta(before, snapshot(db))}
        assert skipped.status >= 500 and before == snapshot(db)
        comment = '/tasks/' + first['id'] + '/comments'
        verify('comment', comment, {'body': 'Synthetic comment'})
        first_path = '/tasks/' + first['id']
        verify('watch', first_path + '/watch', {}, expected=201)
        current = server.call('GET', first_path).expect(200)
        updated = verify('edit', first_path, {'title': 'Synthetic edit', 'priority': 'high'}, method='PATCH',
                         version=current['version'], expected=200)
        checked = verify('checklist', first_path + '/checklist', {'text': 'Synthetic item'},
                         version=updated['version'], expected=200)
        dependent = verify('dependency', first_path + '/dependencies', {'prerequisite': bug['id']},
                           version=checked['version'], expected=200)
        verify('unlink', first_path + '/dependencies/' + bug['id'], None, method='DELETE',
               version=dependent['version'], expected=200)
        claimed = verify('claim', first_path + '/claim', {'lease_seconds': 600}, version=dependent['version'] + 1, expected=200)
        renewed = verify('renew', first_path + '/renew', {'lease_seconds': 600}, version=claimed['version'], expected=200)
        progress = verify('progress', first_path + '/progress',
                          {'state': 'working', 'operation_id': 'synthetic-progress', 'summary': 'Synthetic progress'},
                          version=renewed['version'], expected=200)
        assert evidence['progress']['after_retry']['task_agent_work_history'] == 1
        verify('release', first_path + '/release', {}, version=progress['version'], expected=200)
        current = server.call('GET', '/tasks/' + first['id']).expect(200)
        verify('delete', '/tasks/' + first['id'], None, method='DELETE', version=current['version'], expected=204)
        for mode in ('partial', 'atomic'):
            one = server.task(project, 'Synthetic first')
            two = server.task(project, 'Synthetic stale')
            batch = {'mode': mode, 'mutations': [
                {'task': one['key'], 'version': one['version'], 'operation': 'priority', 'priority': 'urgent'},
                {'task': two['key'], 'version': two['version'] + 1, 'operation': 'priority', 'priority': 'high'},
            ]}
            result = verify('bulk_' + mode, create + '/bulk', batch, expected=200)
            assert result['applied'] == (1 if mode == 'partial' else 0)
            assert evidence['bulk_' + mode]['after_retry'].get('versions', 0) == result['applied']
        # An upload can fail after filesystem installation and before the
        # staged URL becomes readable. No orphan or poisoned key may remain.
        upload_project = server.project('ZIP')
        upload_task = server.task(upload_project, 'Synthetic image')
        upload_path = '/tasks/' + upload_task['id'] + '/attachments'
        image, multipart = image_part()
        multipart_type = 'multipart/form-data; boundary=fixture'
        upload_key = operation()
        before = snapshot(db)
        db.execute("""CREATE TRIGGER reject_link BEFORE UPDATE OF ready ON task_attachments
                      WHEN NEW.ready=1 BEGIN SELECT RAISE(ABORT, 'synthetic upload failure'); END""")
        try:
            failed = submit(server, upload_path, multipart, upload_key, content_type=multipart_type)
        finally:
            db.execute('DROP TRIGGER reject_link')
        evidence['stage'] = {'status': failed.status, 'delta': delta(before, snapshot(db)),
                             'orphan_count': len(imported_images(server))}
        assert failed.status >= 500 and before == snapshot(db) and not imported_images(server)
        staged = submit(server, upload_path, multipart, upload_key, content_type=multipart_type)
        repeated = submit(server, upload_path, multipart, upload_key, content_type=multipart_type)
        assert staged.status == 201 and repeated.status == 200 and staged.body == repeated.body
        assert imported_images(server) == [image] and staged.location == repeated.location
        evidence['stage'].update(retry=staged.status, replay=repeated.status, matched_bytes=True)
        attachment = staged.data()
        updated = verify('metadata', upload_path + '/' + attachment['id'], {'caption': 'Synthetic capture'},
                         method='PATCH', version=attachment['version'], expected=200)
        assert updated['version'] == attachment['version'] + 1
        verify('publish', '/tasks/' + upload_task['id'] + '/comments',
               {'body': 'Synthetic image', 'attachment_ids': [attachment['id']]})
        assert evidence['publish']['after_retry']['task_attachment_links'] == 1
        exported = submit(server, '/projects/ZIP/export?format=bundle', None, operation(), method='GET')
        assert exported.status == 200
        with TemporaryDirectory(prefix='helm-bundle-') as target:
            destination = Fixture(Path(target))
            with destination.server(binary), closing(sqlite3.connect(destination.db_path, isolation_level=None)) as out:
                destination.call('GET', '/projects').expect(200)
                key = operation()
                before = snapshot(out)
                out.execute("""CREATE TRIGGER reject_receipt AFTER INSERT ON idempotency_keys
                               BEGIN SELECT RAISE(ABORT, 'synthetic bundle failure'); END""")
                try:
                    failed = submit(destination, '/import/bundle', exported.body, key, content_type='application/zip')
                finally:
                    out.execute('DROP TRIGGER reject_receipt')
                evidence['bundle'] = {'status': failed.status, 'delta': delta(before, snapshot(out)),
                                      'orphan_count': len(imported_images(destination))}
                assert failed.status >= 500 and before == snapshot(out) and not imported_images(destination)
                accepted = submit(destination, '/import/bundle', exported.body, key, content_type='application/zip')
                repeated = submit(destination, '/import/bundle', exported.body, key, content_type='application/zip')
                assert accepted == repeated and accepted.status == 200
                assert imported_images(destination) == [image]
                evidence['bundle'].update(retry=accepted.status, replay=repeated.status,
                                          after_retry=delta(before, snapshot(out)), matched_bytes=True)
        trello = {'id': 'board', 'name': 'Synthetic import', 'lists': [{'id': 'list', 'name': 'To do'}],
                  'cards': [{'id': 'card', 'name': 'Synthetic card', 'idList': 'list'}]}
        verify('preview', '/import/trello?dry_run=true&target_project=KEY', trello, expected=200)
        assert evidence['preview']['after_retry'] == {'idempotency_keys': 1}
        verify('import', '/import/trello?target_project=KEY', trello, expected=200)
        assert evidence['import']['after_retry']['tasks'] == 1
        agent = verify('admin_agent', '/agents', {'name': 'Synthetic writer', 'project_ids': [project['id']]})
        assert evidence['admin_agent']['after_retry']['actors'] == 1
        issue = submit(server, '/agents/' + agent['id'] + '/tokens', {'name': 'Synthetic', 'scopes': ['tasks:write']}, operation())
        assert issue.status == 400 and issue.data()['error']['code'] == 'idempotency_not_supported_for_secret'
        evidence['secret_exclusion'] = {'status': issue.status}
        token = server.token(agent, [project], scopes=['tasks:write'])
        hidden = verify('write_only', create, task, token=token)
        assert 'title' not in hidden and 'description' not in hidden
        assigned = server.task(project, 'Synthetic assignment')
        verify('assignment', '/tasks/' + assigned['id'], {'assignee': agent['id']}, method='PATCH',
               version=assigned['version'], expected=200)
        # Same actor, distinct credential and changed scopes. No stored payload
        # should cross a credential or a reduction of effective authority.
        reader = server.token(agent, [project], scopes=['tasks:write', 'tasks:read'])
        key = operation()
        original = submit(server, create, task, key, token=reader)
        other_token = submit(server, create, task, key, token=token)
        assert original.status == other_token.status == 201 and other_token.data()['id'] != original.data()['id']
        assert 'title' not in other_token.data()
        # Replay still pays the general request limit but may not consume
        # the smaller mutation allowance. Issue more than one full burst.
        staged_key = operation()
        staged_reply = submit(server, upload_path.replace(upload_task['id'], assigned['id']), multipart,
                              staged_key, token=reader, content_type=multipart_type)
        assert staged_reply.status == 201
        repeated_status = []
        for _ in range(12):
            repeated = submit(server, '/tasks/' + assigned['id'] + '/attachments', multipart, staged_key,
                              token=reader, content_type=multipart_type)
            repeated_status.append(repeated.status)
        evidence['upload_replay'] = {'statuses': repeated_status}
        assert repeated_status == [200] * 12
        db.execute("""UPDATE tokens SET scopes='["tasks:write"]' WHERE actor_id=?""", (agent['id'],))
        reduced = submit(server, create, task, key, token=reader)
        assert reduced.status == 409 and task['title'].encode() not in reduced.body
        db.execute('UPDATE tokens SET project_ids=? WHERE actor_id=?', (json.dumps([upload_project['id']]), agent['id']))
        revoked = submit(server, create, task, key, token=reader)
        assert revoked.status == 403 and task['title'].encode() not in revoked.body
        evidence['authority'] = {'separate_credentials': True, 'reduced_scope': reduced.status,
                                  'revoked_grant': revoked.status, 'redacted': True}
        key = operation()
        gate = Barrier(4)
        before = snapshot(db)

        def race(_):
            gate.wait(timeout=5)
            return submit(server, create, task, key)

        with ThreadPoolExecutor(max_workers=4) as pool:
            replies = list(pool.map(race, range(4)))
        difference = delta(before, snapshot(db))
        evidence['race'] = {'statuses': [r.status for r in replies], 'same_response': len(set(replies)) == 1,
                            'delta': difference}
        assert replies[0].status == 201 and len(set(replies)) == 1 and difference['tasks'] == 1
        restart.append(('race', create, task, key, {}, replies[0]))
        db.execute('BEGIN IMMEDIATE')
        try:
            held = submit(server, create, task, operation())
        finally:
            db.execute('ROLLBACK')
        evidence['contention'] = {'status': held.status, 'retry_after': held.retry_after}
        assert held.status == 503 and held.data()['error']['code'] == 'storage_busy' and held.retry_after == '1'
        with request.urlopen(server.url + '/metrics', timeout=5) as response:
            metrics = response.read().decode()
        samples = [line for line in metrics.splitlines() if line.startswith((
            'helm_idempotency_total', 'helm_storage_failures_total', 'helm_database_reusable_pages',
            'helm_database_capacity_known', 'helm_database_table_bytes', 'helm_work_', 'helm_claim_'))]
        assert all(value not in metrics for value in (token, key, task['title'], first['id']))
        assert all(any('outcome="' + outcome + '"' in line for line in samples)
                   for outcome in ('committed', 'replayed', 'mismatch', 'receipt_failed'))
        evidence['metrics'] = samples

    with server.server(binary), closing(sqlite3.connect(server.db_path)) as db:
        before = snapshot(db)
        for name, path, payload, key, options, reply in restart:
            repeated = submit(server, path, payload, key, **options)
            evidence[name]['same_after_restart'] = repeated == reply
            assert repeated == reply, name
        assert before == snapshot(db)


def main():
    parser = ArgumentParser()
    parser.add_argument('binary', type=Path)
    parser.add_argument('evidence', type=Path)
    args = parser.parse_args()
    evidence = {}
    try:
        with TemporaryDirectory(prefix='helm-write-recovery-') as temp:
            journey(Fixture(Path(temp)), args.binary.resolve(), evidence)
    finally:
        args.evidence.parent.mkdir(parents=True, exist_ok=True)
        args.evidence.write_text(json.dumps(evidence, indent=2) + '\n')


if __name__ == '__main__':
    main()
