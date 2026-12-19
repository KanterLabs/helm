"""J15–17. Real HTTP over a disposable project. Output contains no credentials."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier

from agent_admission_fixture import Fixture, SCOPES, operation
from agent_admission_journeys import request_body


def priority(world):
    project = world.project('PRIORITY')
    agent = world.agent('Priority fixture', [project])
    token = world.token(agent, [project])
    release = world.call('POST', '/projects/PRIORITY/releases', {'name': 'Synthetic focus'}).expect(201)
    ready = world.column(project, 'ready')
    active = world.column(project, 'active')
    low = world.task(project, 'Low', priority='low', column_id=active, release_id=release['id'])
    high = world.task(project, 'High', priority='high', column_id=ready, release_id=release['id'])

    def suggestions():
        rows = world.call('GET', '/projects/PRIORITY/agent-work/eligibility', token=token).expect(200)
        return [item['key'] for item in rows['data']['tasks']]

    def focus():
        rows = world.call('GET', f"/releases/{release['id']}/work-queue", token=token).expect(200)
        return [item['task']['key'] for item in rows['data'] if item['disposition'] == 'claimable']

    assert suggestions() == focus() == [high['key'], low['key']], 'selection and Focus priority differ'
    reason = 'A synthetic incident needs a response'
    urgent = request_body(title='Immediate', priority='urgent', priority_reason=reason)
    world.admit(project, token, dict(urgent, priority_reason=' ')).expect(400)
    world.admit(project, token, request_body(title='Immediate', priority='urgent')).expect(409, 'eligible_task_exists')
    world.admit(project, token, dict(urgent, title=' HIGH ')).expect(409, 'eligible_task_exists')
    key = operation()
    first = world.admit(project, token, urgent, key=key).expect(200)
    assert world.admit(project, token, urgent, key=key).expect(200) == first
    events = world.snapshot(project)['events']
    assert sum(reason in event['payload'] for event in events if event['type'] == 'task.claimed') == 1
    saved = world.task(project, 'Saved urgent', priority='urgent', column_id=world.column(project, 'backlog'))
    resume = request_body(task_key=saved['key'])
    world.admit(project, token, resume).expect(409, 'eligible_task_exists')
    world.admit(project, token, dict(resume, priority_reason=reason)).expect(200)
    duplicate = world.task(project, 'Low', priority='urgent', column_id=world.column(project, 'backlog'))
    world.admit(project, token, request_body(task_key=duplicate['key'], priority_reason=reason)).expect(409, 'eligible_task_exists')
    equal = world.task(project, 'Equal', priority='urgent', column_id=ready, release_id=release['id'])
    refusal = world.admit(project, token, dict(urgent, title='Second urgent', session_id=operation()))
    refusal.expect(409, 'eligible_task_exists')
    assert refusal.details['task_keys'][0] == equal['key'] == suggestions()[0] == focus()[0]
    owner = world.task(project, 'Owned low', priority='low', assignee=agent['id'], column_id=ready, release_id=release['id'])
    assert suggestions()[0] == focus()[0] == owner['key']
    denied = world.admit(project, token, dict(urgent, title='Another', session_id=operation()))
    denied.expect(409, 'eligible_task_exists')
    assert denied.details['task_keys'][0] == owner['key']
    blind = world.token(world.agent('Blind fixture', [project]), [project], scopes=['tasks:write', 'tasks:claim'])
    denied = world.admit(project, blind, dict(urgent, title='Blind', session_id=operation()))
    denied.expect(409, 'eligible_task_exists')
    assert not denied.details
    world.admit(project, token, request_body(task_key=owner['key'])).expect(200)
    return {'focus_matches_eligibility': True, 'urgent_audit_entries': 1, 'backlog_reason_required': True,
            'owned_first': True, 'duplicate_and_equal_blocked': True, 'write_only_redacted': True}


def capacity(world):
    project = world.project('LIMITS')
    path = '/projects/LIMITS'
    version = project['version']
    agent = world.agent('Capacity fixture', [project])
    token = world.token(agent, [project], scopes=[*SCOPES, 'projects:write'])
    change = {'active_task_limit': 15, 'capacity_reason': 'Prepare a synthetic surge'}
    world.call('PATCH', path, change, token=token, version=version).expect(403)
    world.call('PATCH', path, change).expect(428)
    world.call('PATCH', path, {'active_task_limit': 15}, version=version).expect(400)
    world.call('PATCH', path, dict(change, active_task_limit=0), version=version).expect(400)
    new = world.call('PATCH', path, change, version=version).expect(200)
    assert new['active_task_limit'] == 15
    world.call('PATCH', path, change, version=version).expect(409)
    new = world.call('PATCH', path, {'description': 'Preserve limit'}).expect(200)
    assert new['active_task_limit'] == 15
    columns = [world.column(project, 'active'), world.call('POST', path + '/columns',
               {'name': 'More active', 'semantic_state': 'active'}).expect(201)['id']]
    ready = world.column(project, 'ready')
    items = [world.task(project, f'Card {i}', column_id=columns[i % 2]) for i in range(14)]
    start = Barrier(2, timeout=5)

    def race(i):
        start.wait()
        return world.call('POST', path + '/tasks', {'title': f'Race {i}', 'column_id': columns[i]})

    with ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(race, range(2)))
    assert sorted(item.status for item in responses) == [201, 409]
    before = world.snapshot(project)['tasks']
    new = world.call('PATCH', path, dict(change, active_task_limit=5), version=new['version']).expect(200)
    assert world.snapshot(project)['tasks'] == before
    assert new['active_task_count'] == 15 and new['active_task_limit'] == 5
    health = world.call('GET', '/work-insights?section=health&project=LIMITS').expect(200)['data'][0]
    assert (health['active'], health['limit'], health['exits_needed']) == (15, 5, 11)
    denial = world.admit(project, token, request_body(title='Overflow', priority='urgent', priority_reason='Surge'))
    denial.expect(409, 'project_capacity_reached')
    assert denial.details['exits_needed'] == 11
    world.admit(project, token, request_body(task_key=items[-1]['key'])).expect(200)
    world.have_capacity(project, 15)
    selected = [{'task': item['id'], 'version': item['version'], 'operation': 'move', 'source': 'capacity_recovery',
                 'expected_source_column_id': item['column_id'], 'destination_column_id': ready}
                for item in items[:11]]
    edited = world.call('PATCH', '/tasks/' + items[4]['id'], {'title': 'Changed during preview'},
                        version=items[4]['version']).expect(200)
    batch = {'mode': 'atomic', 'mutations': selected}
    stale = world.call('POST', path + '/tasks/bulk', batch).expect(200)
    assert stale['applied'] == 0 and stale['conflicts'] > 0
    world.have_capacity(project, 15)
    selected[4]['version'] = edited['version']
    restored = world.call('POST', path + '/tasks/bulk', batch).expect(200)
    assert restored['applied'] == 11
    world.have_capacity(project, 4)
    events = world.snapshot(project)['events']
    assert sum(change['capacity_reason'] in row['payload'] for row in events if row['type'] == 'project.updated') == 2
    start.reset()

    def resize(i):
        start.wait()
        if i:
            return world.call('POST', path + '/tasks', {'title': 'Concurrent placement', 'column_id': columns[1]})
        return world.call('PATCH', path, dict(change, active_task_limit=4), version=new['version'])

    with ThreadPoolExecutor(2) as pool:
        changed, placed = list(pool.map(resize, range(2)))
    assert placed.status in (201, 409)
    count = changed.expect(200)['active_task_count']
    assert count == 4 + (placed.status == 201)
    return {'last_slot': [201, 409], 'over_limit': [15, 5], 'exits_needed': 11, 'preview_stale_applied': 0,
            'after_retry': 4, 'resize_race_count': count, 'last_version': changed.body['version']}


def ready_captures(world):
    project = world.project('CAPTURES')
    path = '/projects/CAPTURES'
    agent = world.agent('Capture worker', [project])
    token = world.token(agent, [project])
    ready, backlog = world.column(project, 'ready'), world.column(project, 'backlog')
    low = world.task(project, 'Existing Ready', column_id=ready, priority='low')

    def capture(title, column):
        return world.call('POST', path + '/tasks', {'title': title, 'priority': 'urgent',
                          'column_id': column}, token=token).expect(201)

    direct = capture('Fresh direct', ready)
    saved = capture('Fresh saved', backlog)
    saved = world.call('PATCH', '/tasks/' + saved['id'], {'column_id': ready},
                       version=saved['version'], token=token).expect(200)
    for task in [direct, saved]:
        refused = world.admit(project, token, request_body(task_key=task['key']))
        refused.expect(409, 'eligible_task_exists')
        assert refused.details.get('task_keys') == [low['key']]
    assert [task['key'] for task in world.call('GET', path + '/agent-work/eligibility',
            token=token).expect(200)['data']['tasks']] == [low['key']]
    world.admit(project, token, request_body(task_key=direct['key'], priority_reason='Urgent capture')).expect(200)
    world.call('PATCH', '/tasks/' + saved['id'], {'assignee': agent['id']}, version=saved['version']).expect(200)
    world.admit(project, token, request_body(task_key=saved['key'])).expect(200)
    world.admit(project, token, request_body(task_key=low['key'])).expect(200)
    return {'direct_capture_refused': True, 'promoted_capture_refused': True,
            'human_assignment_preserved': True, 'human_placement_preserved': True}


def placement_matrix(world):
    destination = world.project('MATRIX')
    path = '/projects/MATRIX'
    other = world.project('COPY')
    world.task(other, 'Imported Active', column_id=world.column(other, 'active'))
    archive = world.call('GET', '/projects/COPY/export?version=4').expect(200)
    source = world.column(destination, 'ready')
    active = world.column(destination, 'active')
    reclassify = world.call('POST', path + '/columns', {'name': 'Staging', 'semantic_state': 'ready'}).expect(201)
    waiting = world.task(destination, 'Waiting', column_id=source)
    world.task(destination, 'Staging', column_id=reclassify['id'])
    deleted = world.task(destination, 'Restore me', column_id=active)
    world.call('DELETE', '/tasks/' + deleted['id'], version=deleted['version']).expect(204)
    incident = world.task(destination, 'Incident', kind='bug', bug={'actual_behavior': 'Synthetic issue'})
    occupied = world.task(destination, 'First', column_id=active)
    extra = world.task(destination, 'Second', column_id=active)
    changed = world.call('PATCH', path, {'active_task_limit': 1, 'capacity_reason': 'Placement matrix'},
                         version=destination['version']).expect(200)
    for archived in [True, False]:
        changed = world.call('PATCH', path, {'archived': archived}, version=changed['version']).expect(200)
        assert changed['active_task_count'] == 2 and changed['active_task_limit'] == 1
    reorder = dict(placement='first', expected_source_column_id=active, destination_column_id=active, source='board')
    extra = world.task_action(extra, 'reorder', reorder).expect(200)
    before = world.snapshot(destination)
    import_args = {'archive': archive, 'conflict': 'remap', 'target_project': destination['id']}
    actions = {
        'create': world.call('POST', path + '/tasks', {'title': 'Overflow', 'column_id': active}),
        'patch': world.call('PATCH', '/tasks/' + waiting['id'], {'column_id': active}, version=waiting['version']),
        'reorder': world.task_action(waiting, 'reorder', dict(reorder, expected_source_column_id=source)),
        'move_column': world.call('PATCH', '/columns/' + reclassify['id'], {'semantic_state': 'active'},
                                  version=reclassify['version']),
        'restore': world.call('POST', '/tasks/' + deleted['id'] + '/restore', version=deleted['version'] + 1),
        'triage': world.task_action(incident, 'triage', {'severity': 's2', 'column_id': active}),
        'import_preview': world.call('POST', '/import', dict(import_args, dry_run=True)),
        'import_apply': world.call('POST', '/import', import_args),
    }
    for name, reply in actions.items():
        assert (reply.status, reply.code) == (409, 'project_capacity_reached'), (name, reply.status, reply.code)
        assert reply.details.get('limit') == 1 and reply.details.get('exits_needed') == 2, name
    assert world.snapshot(destination) == before, 'a refused placement left side effects'
    for card in (occupied, extra):
        world.task_action(card, 'complete', {'comment': 'Open a slot'}).expect(200)
    world.call('POST', '/tasks/' + deleted['id'] + '/restore', version=deleted['version'] + 1).expect(200)
    assert world.call('GET', path).expect(200)['active_task_count'] == 1
    return {'refused': {name: response.status for name, response in actions.items()},
            'occupancy': [2, 1], 'preserved_after_archive': True, 'active_reorder': 200,
            'restore_after_two_exits': 200, 'unchanged_after_refusals': True}


def execution_loop(world):
    project = world.project('EXECUTION')
    path = '/projects/EXECUTION'
    world.call('PATCH', path, {'active_task_limit': 1, 'capacity_reason': 'Verify zero-slot recovery'},
               version=project['version']).expect(200)
    release = world.call('POST', path + '/releases', {'name': 'Incident checks'}).expect(201)
    first, second = [world.token(world.agent(f'Pilot {n}', [project]), [project]) for n in range(2)]
    prerequisite = world.task(project, 'Prepare report', priority='low', column_id=world.column(project, 'ready'),
                              release_id=release['id'])
    dependent = world.task(project, 'Send report', priority='urgent', column_id=world.column(project, 'ready'),
                           release_id=release['id'])
    world.task_action(dependent, 'dependencies', {'prerequisite': prerequisite['id']}).expect(200)
    blocked = world.admit(project, first, request_body(task_key=dependent['key']))
    blocked.expect(409, 'task_not_eligible')
    assert blocked.details.get('reason') == 'unmet_prerequisite'

    def eligible(token):
        return world.call('GET', path + '/agent-work/eligibility', token=token)

    def queue(token):
        focus = world.call('GET', f"/releases/{release['id']}/work-queue", token=token).expect(200)
        return {entry['task']['key']: entry for entry in focus['data']}

    available = eligible(first).expect(200)['data']['tasks']
    assert len(available) == 1 and available[0]['unlocks_urgent']
    assert queue(first)[prerequisite['key']]['unlocks_urgent']
    # Use an ordinary legacy capture first and the new reason only at admission.
    urgent = world.task(project, 'Respond to incident', priority='urgent', column_id=world.column(project, 'backlog'),
                        release_id=release['id'])
    body = request_body(task_key=urgent['key'], priority_reason='The incident is blocking production')
    admitted = world.admit(project, first, body).expect(200)['data']
    assert queue(second)[prerequisite['key']]['reason'] == 'project_capacity_reached'
    refusal = world.admit(project, second, request_body(title='Cannot take a second slot'))
    refusal.expect(409, 'project_capacity_reached')
    assert not refusal.details.get('task_keys'), 'a held task was offered for recovery'
    world.expire(urgent)
    refusal = world.admit(project, second, request_body(title='Recovery only'))
    refusal.expect(409, 'project_capacity_reached')
    assert refusal.details.get('task_keys') == [urgent['key']], 'recoverable Active work was omitted'
    available = eligible(second).expect(200)['data']['tasks']
    assert [item['key'] for item in available] == [urgent['key']]
    assert queue(second)[urgent['key']]['disposition'] == 'claimable'
    legacy = world.admit(project, second, request_body(task_key=urgent['key'])).expect(200)['data']
    assert legacy['fence'] != admitted['fence']
    world.resume_session(project, first, body['session_id']).expect(404)
    sent = world.task_action(legacy['task'], 'handoff', {
        'state': 'handoff', 'operation_id': operation(), 'intent': 'review',
        'summary': 'Synthetic checks passed', 'next_action': 'Inspect the result'},
        token=second, session=legacy['session_id'], fence=legacy['fence']).expect(200)
    pending = world.admit(project, first, request_body(task_key=urgent['key']))
    pending.expect(409, 'task_not_eligible')
    assert pending.details['reason'] == queue(first)[urgent['key']]['reason'] == 'awaiting_decision'
    health = world.call('GET', '/work-insights?section=health&project=EXECUTION').expect(200)['data'][0]
    assert (health['awaiting_decision'], health['free_slots']) == (1, 0)
    eligible(first).expect(409, 'project_capacity_reached')
    accepted = world.task_action(sent, 'review', {
        'action': 'accept', 'request_id': sent['work_status']['request']['id']}).expect(200)
    assert accepted['completed_at'] and queue(first)[urgent['key']]['disposition'] == 'completed'
    assert eligible(first).expect(200)['data']['tasks'][0]['key'] == prerequisite['key']
    return {'urgent_on_backlog': True, 'last_prerequisite_explained': True, 'zero_slot_takeover': True,
            'old_session_rejected': True, 'legacy_resume_without_new_fields': True,
            'pending_reason': pending.details['reason'], 'decision': 'completed'}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--binary', type=Path, required=True)
    parser.add_argument('--report', type=Path)
    options = parser.parse_args()
    binary = options.binary.resolve(strict=True)
    with TemporaryDirectory(prefix='priority-capacity-') as tmp:
        world = Fixture(Path(tmp))
        with world.server(binary, workflow=True, priority=True, capacity=True):
            report = {'priority': priority(world), 'capacity': capacity(world), 'execution_loop': execution_loop(world),
                      'placements': placement_matrix(world), 'ready_captures': ready_captures(world)}
        with world.server(binary):
            current = world.call('GET', '/projects/LIMITS').expect(200)
            assert current['active_task_limit'] == 4
            world.call('PATCH', '/projects/LIMITS', {'active_task_limit': 5, 'capacity_reason': 'Disabled'},
                       version=current['version']).expect(403)
            report['gate_disabled_preserves_limit'] = True
    result = json.dumps(report, sort_keys=True, indent=2) + '\n'
    if options.report:
        options.report.write_text(result)
    print(result, end='')


if __name__ == '__main__':
    main()
