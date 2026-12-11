"""Real HTTP admission scenarios over isolated, synthetic Helm projects."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from agent_admission_fixture import operation


def request_body(**task_fields):
    return {'session_id': operation(), 'next_action': 'Run the synthetic checks',
            'finish_condition': 'All synthetic checks pass', **task_fields}


def start(world, project, token, title):
    body = request_body(title=title)
    return admitted(world.admit(project, token, body), body, 'started'), body


def admitted(response, body, action):
    admission = response.expect(200)['data']
    assert admission['action'] == action, 'incorrect admission action'
    assert admission.get('fence'), 'admission omitted its fence'
    for field in ('session_id', 'next_action', 'finish_condition'):
        assert admission[field] == body[field], f'admission changed {field}'
    task = admission['task']
    assert task.get('claimed_by') and task.get('claim_expires_at'), 'admitted task has no lease'
    if action == 'resumed':
        assert task['key'] == body['task_key'], 'admission resumed a different task'
    return task


def separate_tokens(world, project, prefix, count):
    return [world.token(world.agent(f'{prefix} {i + 1}', [project]), [project]) for i in range(count)]


def final_slot_and_retry(world, candidate, _baseline):
    with world.server(candidate):
        project = world.project('RACE')
        tokens = separate_tokens(world, project, 'Race agent', 6)
        for i, token in enumerate(tokens[:4]):
            start(world, project, token, f'Running fixture {i + 1}')
        world.have_capacity(project, 4)
        before = world.snapshot(project)

        bodies = [request_body(title=f'Fifth slot contender {i + 1}') for i in range(2)]
        keys = [operation(), operation()]
        ready = Barrier(2, timeout=5)

        def race(index):
            ready.wait()
            return world.admit(project, tokens[4 + index], bodies[index], key=keys[index])

        with ThreadPoolExecutor(2) as pool:
            responses = list(pool.map(race, range(2)))
        statuses = [response.status for response in responses]
        assert sorted(statuses) == [200, 409], f'expected one success and one conflict, got {statuses}'
        winner = statuses.index(200)
        loser = statuses.index(409)
        task = admitted(responses[winner], bodies[winner], 'started')
        responses[loser].expect(409, 'project_capacity_reached')
        world.have_capacity(project, 5)
        after = world.snapshot(project)
        assert len(after['tasks']) == len(before['tasks']) + 1, 'race left an orphan task'
        assert len(after['task_agent_admissions']) == len(before['task_agent_admissions']) + 1, (
            'race left an unexpected admission record'
        )
        assert after['project_counters'][0]['next_number'] == before['project_counters'][0]['next_number'] + 1, (
            'refusal consumed a project task number'
        )
        new_events = after['events'][len(before['events']):]
        assert {row['task_id'] for row in new_events} == {task['id']}, 'race added events unrelated to the winning card'
        tasks = world.call('GET', '/projects/RACE/tasks').expect(200)['data']
        assert task['title'] == bodies[winner]['title'], 'winning admission returned the wrong card'
        assert all(row['title'] != bodies[loser]['title'] for row in tasks), 'loser left a visible task'

        repeated = world.admit(project, tokens[4 + winner], bodies[winner], key=keys[winner])
        assert repeated.expect(200) == responses[winner].body, 'exact admission replay changed the response'
        changed = dict(bodies[winner], next_action='A different action under the same idempotency key')
        reused = world.admit(project, tokens[4 + winner], changed, key=keys[winner])
        reused.expect(409, 'idempotency_key_reused')
        again = world.admit(project, tokens[4 + loser], request_body(title='Full project denial'))
        again.expect(409, 'project_capacity_reached')
        assert world.snapshot(project) == after, 'replay or refusal changed project data'
        return {'active_before': 4, 'active_after': 5, 'responses': sorted(statuses),
                'new_task_rows': 1, 'winning_card_events': [row['type'] for row in new_events],
                'denial_code': again.code, 'idempotent_replay': True,
                'changed_replay_code': reused.code, 'refusal_preserved_project_rows': True}


def cross_project_claim(world, candidate, _baseline):
    with world.server(candidate):
        private = world.project('PRIVATEFIXTURE')
        target = world.project('DESTINATION')
        third = world.project('THIRD')
        agent = world.agent('Cross-project fixture agent', [private, target, third])
        full_token = world.token(agent, [private, target, third])
        target_token = world.token(agent, [target])
        no_read_token = world.token(agent, [target], scopes=['tasks:write', 'tasks:claim'])
        private_task, private_body = start(world, private, full_token, 'Synthetic private work title')
        private_before = world.snapshot(private)

        ready = world.task(target, 'Synthetic second project work', column_id=world.column(target, 'ready'))
        eligibility = world.call('GET', '/projects/DESTINATION/agent-work/eligibility', token=target_token)
        suggestions = eligibility.expect(200)['data']['tasks']
        assert [item['key'] for item in suggestions] == [ready['key']], 'second project lost its eligible card'
        body = request_body(task_key=ready['key'])
        resumed = admitted(world.admit(target, target_token, body), body, 'resumed')
        assert resumed['claimed_by'] == private_task['claimed_by'], 'projects used different agent identities'
        assert world.snapshot(private) == private_before, 'second project admission changed the original claim'

        same_session = dict(request_body(title='Synthetic session reuse'), session_id=private_body['session_id'])
        world.admit(third, full_token, same_session).expect(409, 'agent_session_in_use')
        third_task, _ = start(world, third, full_token, 'Synthetic third project work')
        assert third_task['claimed_by'] == private_task['claimed_by']

        pending = world.task(target, 'A second eligible task', column_id=world.column(target, 'ready'))
        eligibility = world.call('GET', '/projects/DESTINATION/agent-work/eligibility', token=target_token)
        suggestions = eligibility.expect(200)['data']['tasks']
        assert [item['key'] for item in suggestions] == [pending['key']]
        second = request_body(task_key=pending['key'])
        response = world.admit(target, target_token, second)
        second_task = admitted(response, second, 'resumed')
        world.have_capacity(target, 2)
        original = world.resume_session(target, target_token, body['session_id']).expect(200)['data']
        assert original['task']['id'] == resumed['id']
        assert original['fence'] != response.body['data']['fence']
        before = world.snapshot(target)
        duplicate = request_body(task_key=resumed['key'])
        world.admit(target, target_token, duplicate).expect(409, 'agent_session_in_use')
        redacted = world.admit(target, no_read_token, duplicate)
        redacted.expect(409, 'agent_session_in_use')
        assert not redacted.details, 'write-only conflict returned task details'
        reused = dict(request_body(title='Another task'), session_id=body['session_id'])
        world.admit(target, target_token, reused).expect(409, 'agent_session_in_use')
        denied = world.task_action(resumed, 'complete', {'comment': 'Wrong session'}, token=target_token,
                                   session=second['session_id'], fence=response.body['data']['fence'])
        denied.expect(403, 'forbidden')
        assert world.snapshot(target) == before, 'rejected requests changed project rows'
        world.task_action(second_task, 'complete', {'comment': 'Second task done'}, token=target_token,
                          session=second['session_id'], fence=response.body['data']['fence']).expect(200)
        assert world.resume_session(target, target_token, body['session_id']).expect(200)['data'] == original
        assert world.snapshot(private) == private_before
        for project in (private, target, third):
            world.have_capacity(project, 1)
        return {'cross_project_resume_status': 200, 'cross_project_start_status': 200,
                'active_counts': [1, 1, 1], 'same_project_peak': 2, 'cross_session_complete': denied.status,
                'write_only_conflict_keys': 0, 'session_reuse_refused': True,
                'original_claim_preserved': True, 'refusal_preserved_project_rows': True}


def concurrent_sessions(world, candidate, _baseline):
    with world.server(candidate):
        project = world.project('PARALLEL')
        token = world.token(world.agent('Shared agent', [project]), [project])
        for i in range(5):
            start(world, project, token, f'Independent session {i}')
        world.have_capacity(project, 5)
        before = world.snapshot(project)
        denial = world.admit(project, token, request_body(title='Over capacity'))
        denial.expect(409, 'project_capacity_reached')
        assert world.snapshot(project) == before
        path = '/projects/' + project['key']
        for archived in (True, False):
            version = world.call('GET', path).expect(200)['version']
            world.call('PATCH', path, {'archived': archived}, version=version).expect(200)
        world.have_capacity(project, 5)
        assert world.snapshot(project)['tasks'] == before['tasks']
        return {'same_agent_active': 5, 'sixth_denied': denial.code, 'restored_cards': 5}


def recover_stale_at_capacity(world, candidate, _baseline):
    with world.server(candidate):
        project = world.project('RECOVER')
        tokens = separate_tokens(world, project, 'Recovery agent', 6)
        for i, token in enumerate(tokens[:4]):
            start(world, project, token, f'Synthetic unaffected card {i + 1}')
        stale, original_body = start(world, project, tokens[4], 'Synthetic stalled card')
        world.have_capacity(project, 5)
        world.expire(stale)
        world.have_capacity(project, 5)
        before = world.snapshot(project)

        body = request_body(task_key=stale['key'])
        takeover = world.admit(project, tokens[5], body)
        recovered = admitted(takeover, body, 'resumed')
        fence = takeover.body['data']['fence']
        assert recovered['id'] == stale['id'], 'stale recovery replaced the task'
        assert recovered['claimed_by'] != stale['claimed_by'], 'stale recovery retained the old assignee as claimant'
        assert recovered['version'] > stale['version'], 'stale recovery did not advance the task version'
        world.have_capacity(project, 5)
        after = world.snapshot(project)
        assert len(after['tasks']) == len(before['tasks']), 'stale recovery inserted an extra task'
        current = world.resume_session(project, tokens[5], body['session_id']).expect(200)['data']
        assert current['task']['id'] == stale['id'] and current['fence'] == fence, 'session lookup changed the admission'
        world.resume_session(project, tokens[4], original_body['session_id']).expect(404, 'agent_admission_not_found')

        # Recover again with the same token. The old heartbeat or renewal
        # must fail even though the authenticated actor and token still match.
        world.expire(recovered)
        new_body = request_body(task_key=stale['key'])
        response = world.admit(project, tokens[5], new_body)
        fresh = admitted(response, new_body, 'resumed')
        fresh_fence = response.body['data']['fence']
        assert fresh_fence != fence, 'same-actor recovery reused the old fence'
        before_denials = world.snapshot(project)
        previous_renew = world.task_action(fresh, 'renew', {}, token=tokens[5], session=body['session_id'], fence=fence)
        previous_renew.expect(403, 'forbidden')
        world.task_action(fresh, 'renew', {}, token=tokens[5], session=new_body['session_id'], fence=fence).expect(403, 'forbidden')
        world.task_action(fresh, 'renew', {}, token=tokens[5]).expect(403, 'forbidden')
        assert world.snapshot(project) == before_denials, 'a refused renewal changed project data'
        world.task_action(fresh, 'renew', {}, token=tokens[5], session=new_body['session_id'], fence=fresh_fence).expect(200)
        world.have_capacity(project, 5)
        return {'response': 200, 'action': 'resumed', 'active_before': 5, 'active_after': 5,
                'new_task_rows': 0, 'replaced_claimant': True,
                'old_session_lookup_status': 404, 'old_session_renew_status': previous_renew.status,
                'same_credential_fence_rotated': True}


def upgrade_over_capacity(world, candidate, baseline):
    with world.server(baseline):
        project = world.project('UPGRADE')
        active = world.column(project, 'active')
        backlog = world.column(project, 'backlog')
        tasks = [world.task(project, f'Existing Active card {i + 1}', column_id=active,
                            description='Synthetic pre-upgrade history') for i in range(6)]
        deferred = world.task(project, 'Existing Backlog card', column_id=backlog)
        agent = world.agent('Legacy fixture agent', [project])
        token = world.token(agent, [project])
        tasks[0] = world.task_action(tasks[0], 'checklist', {'text': 'Retain existing criterion'}).expect(200)
        tasks[0] = world.task_action(tasks[0], 'claim', {}, token=token).expect(200)
        work = {'operation_id': 'legacy-upgrade', 'state': 'working', 'summary': 'Retain existing progress',
                'next_action': 'Continue after upgrade'}
        tasks[0] = world.task_action(tasks[0], 'progress', work, token=token).expect(200)
        before = world.snapshot(project)
        for table in ('comments', 'task_checklist_items', 'task_agent_work', 'task_agent_work_history'):
            assert before[table], f'legacy fixture lacks {table} data'

    with world.server(candidate):
        world.have_capacity(project, 6)
        assert world.snapshot(project) == before, 'starting the new server rewrote stored project data'
        world.task_action(tasks[0], 'renew', {}, token=token).expect(200)

        def reorder(task, source, destination):
            body = {'placement': 'first', 'expected_source_column_id': source,
                    'destination_column_id': destination, 'source': 'board'}
            return world.task_action(task, 'reorder', body)

        reorder(tasks[-1], active, active).expect(200)
        active_cards = world.call('GET', '/projects/UPGRADE/tasks?state=active').expect(200)['data']
        assert len(active_cards) == 6 and active_cards[0]['id'] == tasks[-1]['id'], 'legacy Active reorder did not persist'
        reorder(deferred, backlog, active).expect(409, 'project_capacity_reached')
        world.task_action(tasks[1], 'complete', {'comment': 'Synthetic over-capacity exit'}).expect(200)
        world.have_capacity(project, 5)
        at_capacity = world.snapshot(project)
        reorder(deferred, backlog, active).expect(409, 'project_capacity_reached')
        world.call('PATCH', f"/tasks/{deferred['id']}", {'column_id': active},
                   version=deferred['version']).expect(409, 'project_capacity_reached')
        world.call('POST', '/projects/UPGRADE/tasks', {'title': 'Synthetic denied creation',
                                                      'column_id': active}).expect(409, 'project_capacity_reached')
        assert world.snapshot(project) == at_capacity, 'refused human entry changed stored project rows'
        world.task_action(tasks[2], 'block', {'reason': 'Synthetic blocker opens an Active slot'}).expect(200)
        world.have_capacity(project, 4)
        reorder(deferred, backlog, active).expect(200)
        world.have_capacity(project, 5)
        return {'active_counts': [6, 5, 4, 5], 'preserved_rows': {table: len(rows) for table, rows in before.items()},
                'legacy_claim_renewed': True, 'same_column_reordered': True,
                'human_entry_conflicts': {'above_capacity': ['reorder'], 'at_capacity': ['reorder', 'patch', 'create']},
                'human_refusal_preserved_project_rows': True}
