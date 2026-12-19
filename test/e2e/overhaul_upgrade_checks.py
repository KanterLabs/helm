"""Assertions for mixed-version writes and offline retained-writer probes."""
from contextlib import closing
import copy
import json
import shutil
import subprocess
import sys

import overhaul_fixture as W

OPEN_STATES = (None, '', 'open', 'pending', 'requested')
REFUSED = (400, 401, 403, 404, 409, 412, 422, 428)


def request_of(world, task_id, who='owner'):
    """The card's request as a human sees it, without any card text."""
    task = world.who(who).get(f'/tasks/{task_id}').expect(200)
    found = (task.get('work_status') or {}).get('request') or {}
    state = found.get('status', found.get('state'))
    return {'id': found.get('id'), 'state': state, 'intent': found.get('kind', found.get('intent')),
            'open': bool(found.get('id')) and state in OPEN_STATES, 'version': task['version'],
            'claimed': bool(task.get('claimed_by')), 'recipients': found.get('recipient_count')}


def submit(world, name):
    """Agent starts work, reports progress, then hands it off for review."""
    work = world.admit(name, f'Synthetic handoff {name}')
    world.progress(work, 'working', record=f'progress_{name}')
    extra = {'intent': 'review', 'finish_condition': 'All synthetic checks pass'}
    reply, body, options = world.progress(work, 'handoff', route='handoff', extra=extra)
    return work, reply, body, options


def guarded(world, work):
    """A superseded session must not write. Returns the refusal statuses."""
    before = world.who('owner').get(f"/tasks/{work['task']['id']}").expect(200)['version']
    progress, _, _ = world.progress(work, 'working')
    complete = world.who('agent').call('POST', f"/tasks/{work['task']['id']}/complete",
                                       {'comment': 'Synthetic superseded'}, version=before,
                                       session=work['session'], fence=work['fence'])
    after = world.who('owner').get(f"/tasks/{work['task']['id']}").expect(200)['version']
    assert progress.status in REFUSED, f'superseded session published progress (HTTP {progress.status})'
    assert complete.status in REFUSED, f'superseded session completed the card (HTTP {complete.status})'
    assert after == before, 'a refused superseded write changed the card'
    return {'progress': progress.status, 'complete': complete.status}


def review(world, who, task_id, request_id, version, *, key=None):
    return world.who(who).call('POST', f'/tasks/{task_id}/review', {'request_id': request_id, 'action': 'accept'},
                               version=version, key=key)


def unread(world, who, task_id):
    """Unread `work.requested` items this person holds for one card."""
    listing = world.who(who).get('/notifications?unread=true&limit=200')
    assert listing.status == 200, f'unread listing failed for {who} (HTTP {listing.status})'
    # One occurrence, one item: other events on the card (its claim, its move)
    # are separate occurrences and are not counted here.
    return sum(1 for item in listing.json().get('data', [])
               if item.get('task_id') == task_id and item.get('event_type') == 'work.requested')


def preserved(state, lane, label):
    """No stable identity or relationship changed across a stop and start."""
    now = W.healthy(W.facts(lane.db))
    changed = W.difference(state['facts'], now)
    assert not changed, f'{label}: identities or relationships changed across the restart: {changed}'
    return {'tables_identical': len(now['tables']), 'schema_version': now['schema_version'],
            'requests': now['requests']}


def replays(world, lane):
    replay = world.replay_all(lane.db)
    assert not replay['differing'], f"receipts replay differently: {replay['differing']}"
    assert not replay['row_changes'], f"replays changed rows: {replay['row_changes']}"
    return {'receipts': replay['receipts'], 'from_builds': replay['from_builds']}


def same_access(world, matrix):
    now = world.authorization()
    changed = sorted(name for name in matrix if now[name] != matrix[name])
    assert not changed, f'authorization decisions changed: {changed}'
    return {'checks': len(now), 'originals_served': world.originals()}


def plain_writes(world, build):
    """Ordinary writes by two people; the task number must be the next one."""
    before = W.row_counts(world.lane.db)
    project = world.who('owner').get('/projects/QUAL').expect(200)
    author = 'reviewer' if build == 'retained' else 'owner'
    created = world.write(f'{build}_task', author, 'POST', '/projects/QUAL/tasks',
                          {'title': f'Synthetic {build} card'}, expect=(201,)).json()
    world.ids[f'{build}_task'] = created['id']
    refused = world.who('reader').call('POST', '/projects/QUAL/tasks', {'title': 'Synthetic refusal'})
    assert refused.status in (403, 404), 'a read-only token created a card'
    again = world.write(f'{build}_task_two', author, 'POST', '/projects/QUAL/tasks',
                        {'title': f'Synthetic {build} second'}, expect=(201,)).json()
    assert again['number'] == created['number'] + 1, 'a refused write consumed a task number'
    other = 'owner' if author == 'reviewer' else 'reviewer'
    world.write(f'{build}_comment', other, 'POST', f"/tasks/{world.ids['first']}/comments",
                {'body': f'Synthetic {build} note'}, expect=(201,))
    world.publish(author, created['id'], {'candidate': 11, 'retained': 12}.get(build, 13))
    after = W.row_counts(world.lane.db)
    assert after['tasks'] - before['tasks'] == 2, 'unexpected number of new cards'
    return {'task_numbers': [created['number'], again['number']], 'by': author,
            'active_before': project.get('active_task_count')}


def probe_writers(stages, world, lane, baseline, candidate, scratch, handoffs):
    def preflight():
        # The real controller must reject the old writer for this specific
        # reason. A launch failure on its own proves no compatibility property.
        def check(path, code):
            reply = subprocess.run([sys.executable, '-B', str(W.REPO / 'deploy/rollback_preflight.py'),
                                    '--database', lane.db, '--binary', path],
                                   capture_output=True, timeout=60)
            assert reply.returncode == code, 'unexpected result from rollback preflight'
            return json.loads(reply.stdout)
        old = check(baseline, 1)
        assert old['status'] == 'refused' and 'work-requests-v1' in old['reason'], 'incorrect refusal reason'
        new = check(candidate, 0)
        assert new['status'] == 'compatible' and new['schema_version'] >= 48
        return {'baseline': old['status'], 'retained': new}

    stages.run('writer_preflight', preflight, needs=('candidate_handoff_creates_request',))

    # ---- an older writer must not be able to break a pending request ----
    def older_writer():
        """Run main directly on an isolated copy to exercise the database guards: no write by a
        superseded session, no move of a pending card, no request lost. The
        candidate must then read the same open requests from that copy."""
        probe = W.Lane(scratch / 'older-writer-probe')
        shutil.copytree(lane.root, probe.root)
        expected = sorted(item['request'] for item in handoffs.values())

        def open_requests():
            with closing(W.open_readonly(probe.db)) as db:
                return sorted(ident for ident, in db.execute('SELECT id FROM work_requests WHERE resolved_at IS NULL'))

        assert open_requests() == expected, 'the copy does not hold the submitted requests'
        result = {'probe': 'copy only', 'open_requests': len(expected)}
        try:
            with probe.serve(baseline, label='older-writer-probe') as url:
                other = copy.copy(world)
                other.bind(url, 'main-on-upgraded-copy')
                control = other.who('owner').get(f"/tasks/{world.ids['candidate_task']}").expect(200)
                moved = other.who('owner').call('POST', f"/tasks/{control['id']}/move",
                                                {'column_id': world.columns['ready'],
                                                 'expected_source_column_id': control['column_id'],
                                                 'source': 'api'},
                                                version=control['version'])
                assert moved.ok, f'control move of an ordinary card failed (HTTP {moved.status})'
                attempts = {}
                for name, item in handoffs.items():
                    task = item['work']['task']['id']
                    current = other.who('owner').get(f'/tasks/{task}').expect(200)
                    progress, _, _ = other.progress(item['work'], 'working')
                    complete = other.who('agent').call(
                        'POST', f'/tasks/{task}/complete', {'comment': 'Synthetic superseded'},
                        version=current['version'], session=item['work']['session'], fence=item['work']['fence'])
                    human = other.who('owner').call('POST', f'/tasks/{task}/move',
                                                    {'column_id': world.columns['backlog'],
                                                     'expected_source_column_id': current['column_id'],
                                                     'source': 'api'},
                                                    version=current['version'])
                    attempts[name] = {'superseded_progress': progress.status, 'superseded_complete': complete.status,
                                      'human_move_of_pending_card': human.status}
                    broken = sorted(kind for kind, status in attempts[name].items() if 200 <= status < 300)
                    assert not broken, f'the main baseline changed a card with a pending request: {broken}'
                task = handoffs['left_open']['work']['task']['id']
                view = other.who('reviewer').get(f'/tasks/{task}').expect(200)
                resolve = review(other, 'reviewer', task, handoffs['left_open']['request'], view['version'])
                result.update(main_baseline='started and was held by database guards', attempts=attempts,
                              main_can_resolve_requests=resolve.ok, review_route_status=resolve.status)
        except W.StartFailure as exc:
            raise AssertionError('older-writer control could not run on the disposable copy') from exc
        assert open_requests() == expected, 'running the main baseline lost or resolved a pending request'
        with probe.serve(candidate, workflow=True, label='older-writer-rollforward') as url:
            other = copy.copy(world)
            other.bind(url, 'candidate-after-main')
            for name, item in handoffs.items():
                view = request_of(other, item['work']['task']['id'])
                assert view['open'] and view['id'] == item['request'], f'{name}: request lost after the main baseline'
        result['candidate_reads_requests_after_main'] = True
        return result

    stages.run('older_writer_cannot_break_pending_requests', older_writer,
               needs=('candidate_handoff_creates_request',))
