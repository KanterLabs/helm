"""P31 and the second half of J20: upgrade the recovered database, write with
the candidate, roll back to the retained candidate with the workflow gate
absent, write again, then upgrade a second time. Failure inventory 12-25.

The lifecycle contract exercised here:
  POST /tasks/{task}/handoff  If-Match, Idempotency-Key, agent session + fence;
                              the progress body with state "handoff" plus
                              intent "review" and finish_condition
  POST /tasks/{task}/review   If-Match, Idempotency-Key, by a separate human;
                              {request_id: task.work_status.request.id,
                               action: "accept"}
"""
from overhaul_upgrade_checks import (
    REFUSED, guarded, plain_writes, preserved, probe_writers, replays, request_of,
    review, same_access, submit, unread,
)

W = None
RECOVERY = None


def configure(world_module, recovery_module):
    global W, RECOVERY
    W, RECOVERY = world_module, recovery_module


def run(stages, world, lane, baseline_facts, matrix, baseline, candidate, scratch, *, snapshot):
    state = {'facts': baseline_facts}
    world.lane = lane
    handoffs = {}

    def stop(label):
        state['facts'] = W.healthy(W.facts(lane.db))
        state['counters_' + label] = W.counters(lane.db, world.ids['qual'])

    def serve(name, binary, workflow, body, needs=()):
        if not stages.ready(name, needs):
            return
        try:
            with lane.serve(binary, workflow=workflow, policy=workflow, label=name) as url:
                stages.passed(name, {'workflow_gate': 'HELM_AGENT_WORKFLOW_V2=true' if workflow else 'absent',
                                     'ready_seconds': round(lane.ready_seconds, 3)})
                body(url)
        except W.StartFailure as exc:
            stages.failed(name, str(exc))
        except Exception as exc:
            stages.failed(name, f'unexpected {type(exc).__name__} during the lane checks')

    def policy(enabled, *, install=False):
        discovery = world.who('anonymous').get('').expect(200)
        assert discovery['agent_workflow_supported'] is True
        for key in ('agent_workflow_v2', 'agent_priority_v2', 'configurable_capacity'):
            assert discovery[key] is enabled, f'discovery reports an unexpected value for {key}'
        owner = world.who('owner')
        project = owner.get('/projects/QUAL').expect(200)
        if install:
            project = owner.call('PATCH', '/projects/QUAL', {
                'active_task_limit': 7, 'capacity_reason': 'Synthetic rollout drill'
            }, version=project['version']).expect(200)
        assert project['active_task_limit'] == 7, 'the saved capacity was lost'
        if not enabled:
            response = owner.call('PATCH', '/projects/QUAL', {
                'active_task_limit': 8, 'capacity_reason': 'Frozen synthetic policy'
            }, version=project['version'])
            assert response.status in REFUSED, 'disabled capacity editing changed a policy'
            assert world.capacity()['active_task_limit'] == 7
        return {'workflow_priority_capacity': enabled, 'saved_limit': 7}

    # ---- first upgrade: candidate with the gate set ----------------------
    def upgraded(url):
        stages.run('upgrade_preserves_baseline', lambda: preserved(state, lane, 'upgrade'))
        world.bind(url, 'candidate')
        stages.run('candidate_policy', lambda: policy(True, install=True))
        stages.run('upgrade_replays_baseline_receipts', lambda: replays(world, lane))
        stages.run('upgrade_preserves_authorization', lambda: same_access(world, matrix))
        stages.run('candidate_plain_writes', lambda: plain_writes(world, 'candidate'))

        def handoff():
            result = {}
            for name in ('accepted_under_rollback', 'left_open'):
                before = W.row_counts(lane.db)
                work, reply, _, _ = submit(world, name)
                assert reply.ok, f'handoff submission returned HTTP {reply.status} ({reply.code})'
                view = request_of(world, work['task']['id'])
                assert view['open'], 'a handoff did not leave an open request on the card'
                assert not view['claimed'], 'a review left the original claim live'
                assert view['intent'] == 'review', f"request intent is {view['intent']}"
                task = work['task']['id']
                told = {who: unread(world, who, task) for who in ('reviewer', 'owner', 'outsider')}
                assert told['reviewer'] == 1, f"the watching reviewer has {told['reviewer']} unread items, not one"
                assert told['outsider'] == 0, 'a member without a grant was told about the request'
                handoffs[name] = {'work': work, 'request': view['id']}
                after = W.row_counts(lane.db)
                assert after['work_requests'] - before['work_requests'] == 1, (
                    'a handoff did not create exactly one request')
                result[name] = {'status': reply.status, 'intent': view['intent'],
                                'claim_released': not view['claimed'], 'recipient_count': view['recipients'],
                                'unread': told}
            return result

        def handoff_replay():
            # A second submission with its own key on a new card, then the
            # exact retry and a changed body under the same key.
            work = world.admit('replayed', 'Synthetic handoff replayed')
            world.progress(work, 'working')
            current = world.who('agent').get(f"/tasks/{work['task']['id']}").expect(200)
            body = {'operation_id': 'op-replayed', 'state': 'handoff', 'summary': 'Synthetic summary',
                    'next_action': 'Review the synthetic result', 'intent': 'review',
                    'finish_condition': 'All synthetic checks pass'}
            options = {'version': current['version'], 'session': work['session'], 'fence': work['fence']}
            path = f"/tasks/{work['task']['id']}/handoff"
            first = world.write('handoff_replayed', 'agent', 'POST', path, body, expect=(200, 201), **options)
            entry = world.ledger[-1]
            before = W.row_counts(lane.db)
            again = world.who('agent').call('POST', path, body, key=entry['key'], **options)
            changed = world.who('agent').call('POST', path, dict(body, summary='Synthetic different'),
                                              key=entry['key'], **options)
            assert again.digest == first.digest, 'an exact handoff retry returned a different response'
            assert changed.status == 409 and changed.code == 'idempotency_key_reused', (
                f'a changed handoff under the same key returned HTTP {changed.status} ({changed.code})')
            assert W.row_counts(lane.db) == before, 'a handoff retry added rows'
            handoffs['replayed'] = {'work': work, 'request': request_of(world, work['task']['id'])['id']}
            return {'retry': again.status, 'changed_body': changed.code}

        def superseded():
            return {name: guarded(world, item['work']) for name, item in handoffs.items()}

        def review_guards():
            item = handoffs['left_open']
            task = item['work']['task']['id']
            view = request_of(world, task)
            attempts = {
                'agent_token': review(world, 'agent', task, view['id'], view['version']),
                'ungranted_member': review(world, 'outsider', task, view['id'], view['version']),
                'stale_version': review(world, 'reviewer', task, view['id'], view['version'] - 1),
                'wrong_request': review(world, 'reviewer', task, 'synthetic-unknown-request', view['version']),
            }
            for name, reply in attempts.items():
                assert reply.status in REFUSED, f'{name} resolved or reached the request (HTTP {reply.status})'
            after = request_of(world, task)
            assert after['open'] and after['id'] == view['id'], 'a refused review changed the request'
            return {name: reply.status for name, reply in attempts.items()}

        stages.run('candidate_handoff_creates_request', handoff)
        stages.run('candidate_handoff_replay', handoff_replay, needs=('candidate_handoff_creates_request',))
        stages.run('candidate_superseded_session_refused', superseded, needs=('candidate_handoff_creates_request',))
        stages.run('candidate_review_guards', review_guards, needs=('candidate_handoff_creates_request',))
        state['unread'] = {name: unread(world, 'reviewer', item['work']['task']['id'])
                           for name, item in handoffs.items()}

    serve('upgrade_start', candidate, True, upgraded)
    if stages.status('upgrade_start') == 'passed':
        stop('candidate')

    probe_writers(stages, world, lane, baseline, candidate, scratch, handoffs)

    # ---- compatible rollback: same build, gate absent --------------------
    def rolled_back(url):
        stages.run('rollback_preserves_all', lambda: preserved(state, lane, 'rollback'))
        world.bind(url, 'retained')
        stages.run('rollback_frozen_policy', lambda: policy(False), needs=('candidate_policy',))
        stages.run('rollback_replays_all_receipts', lambda: replays(world, lane))
        stages.run('rollback_preserves_authorization', lambda: same_access(world, matrix))

        def shows_and_guards():
            result = {}
            for name, item in handoffs.items():
                view = request_of(world, item['work']['task']['id'])
                assert view['open'] and view['id'] == item['request'], f'{name}: the open request is not shown'
                result[name] = guarded(world, item['work'])
            item = handoffs['left_open']
            view = request_of(world, item['work']['task']['id'])
            denied = review(world, 'agent', item['work']['task']['id'], view['id'], view['version'])
            assert denied.status in REFUSED, 'an agent token resolved a request under the retained build'
            result['agent_review'] = denied.status
            return result

        def resolves():
            item = handoffs['accepted_under_rollback']
            task = item['work']['task']['id']
            view = request_of(world, task, 'reviewer')
            accepted = world.write('review_accept_retained', 'reviewer', 'POST', f'/tasks/{task}/review',
                                   {'request_id': view['id'], 'action': 'accept'}, expect=(200, 201),
                                   version=view['version'])
            after = request_of(world, task)
            assert not (after['open'] and after['id'] == view['id']), 'the accepted request is still open'
            other = request_of(world, handoffs['left_open']['work']['task']['id'])
            assert other['open'] and other['id'] == handoffs['left_open']['request'], (
                'resolving one request changed another')
            entry = world.ledger[-1]
            again = world.who('reviewer').call('POST', f'/tasks/{task}/review', entry['payload'],
                                               key=entry['key'], **entry['options'])
            assert again.digest == accepted.digest, 'an exact review retry returned a different response'
            state['accepted'] = {'task': task, 'request': view['id'], 'state': after['state']}
            return {'status': accepted.status, 'resolved_state': after['state'], 'other_request_open': True}

        def new_handoff():
            before = W.row_counts(lane.db)
            work, reply, _, _ = submit(world, 'under_rollback')
            view = request_of(world, work['task']['id'])
            if reply.ok:
                assert view['open'], 'the retained build accepted a handoff without a guarded request'
                guarded(world, work)
                handoffs['under_rollback'] = {'work': work, 'request': view['id']}
                return {'outcome': 'accepted and guarded', 'status': reply.status}
            assert reply.status in REFUSED, f'unexpected handoff outcome (HTTP {reply.status})'
            assert not view['open'], 'a refused handoff left a request behind'
            after = W.row_counts(lane.db)
            assert after.get('work_requests') == before.get('work_requests'), 'a refused handoff added a request'
            return {'outcome': 'refused', 'status': reply.status, 'code': reply.code}

        stages.run('rollback_shows_and_guards_requests', shows_and_guards,
                   needs=('candidate_handoff_creates_request',))
        stages.run('rollback_human_resolves_request', resolves, needs=('candidate_handoff_creates_request',))
        stages.run('rollback_new_handoff_refused_or_guarded', new_handoff)
        stages.run('rollback_plain_writes', lambda: plain_writes(world, 'retained'))
        state['unread_rollback'] = {name: unread(world, 'reviewer', item['work']['task']['id'])
                                    for name, item in handoffs.items()}

    serve('rollback_start', candidate, False, rolled_back, needs=('upgrade_start', 'writer_preflight'))
    if stages.status('rollback_start') == 'passed':
        stop('retained')

    # ---- second upgrade --------------------------------------------------
    def upgraded_again(url):
        stages.run('reupgrade_preserves_all', lambda: preserved(state, lane, 're-upgrade'))
        world.bind(url, 'candidate')
        stages.run('reupgrade_saved_policy', lambda: policy(True), needs=('rollback_frozen_policy',))
        stages.run('reupgrade_replays_all_receipts', lambda: replays(world, lane))
        stages.run('reupgrade_preserves_authorization', lambda: same_access(world, matrix))

        def request_states():
            accepted = state['accepted']
            view = request_of(world, accepted['task'])
            assert not (view['open'] and view['id'] == accepted['request']), 'an accepted request reopened'
            item = handoffs['left_open']
            still = request_of(world, item['work']['task']['id'])
            assert still['open'] and still['id'] == item['request'], 'the pending request did not survive'
            counts = {name: unread(world, 'reviewer', entry['work']['task']['id'])
                      for name, entry in handoffs.items()}
            earlier = state['unread_rollback']
            assert counts == earlier, 'restarting the server changed unread work items'
            return {'accepted_stays_resolved': True, 'pending_survives': True,
                    'reviewer_unread_per_request': counts, 'superseded': guarded(world, item['work'])}

        def resolves_remaining():
            item = handoffs['left_open']
            task = item['work']['task']['id']
            view = request_of(world, task, 'reviewer')
            world.write('review_accept_candidate', 'reviewer', 'POST', f'/tasks/{task}/review',
                        {'request_id': view['id'], 'action': 'accept'}, expect=(200, 201), version=view['version'])
            after = request_of(world, task)
            assert not (after['open'] and after['id'] == view['id']), 'the candidate did not resolve the request'
            return {'resolved_state': after['state']}

        def all_writes_present():
            missing = [name for name in ('candidate_task', 'retained_task')
                       if world.who('owner').get(f'/tasks/{world.ids.get(name)}').status != 200]
            assert not missing, f'writes from an earlier build are missing: {missing}'
            capacity = world.capacity()
            return {'builds_with_surviving_writes': ['baseline', 'candidate', 'retained'],
                    'receipts_recorded': len(world.ledger), **capacity}

        stages.run('reupgrade_request_states', request_states, needs=('rollback_human_resolves_request',))
        stages.run('reupgrade_resolves_remaining_request', resolves_remaining,
                   needs=('reupgrade_request_states',))
        stages.run('reupgrade_preserves_every_write', all_writes_present,
                   needs=('candidate_plain_writes', 'rollback_plain_writes'))
        state['capacity'] = world.capacity()

        def final_backup():
            # Last action of the session: the running, upgraded lane is backed
            # up and restored; the copy is compared once the server stops.
            ran = RECOVERY.lane_backup(lane, 'final', snapshot[0], snapshot[1])
            target = scratch / 'final-restored' / 'beta'
            target.parent.mkdir(mode=0o700)
            RECOVERY.tool(RECOVERY.COOLIFY / 'restore_attachments.py', lane.root / 'backups/final', target)
            state['final_restored'] = target
            return {'snapshot_mode': ran, 'receipt_sha256': W.sha256_file(lane.root / 'backups/final/verified.json')}

        stages.run('final_backup_of_running_upgraded_lane', final_backup)

    serve('reupgrade_start', candidate, True, upgraded_again, needs=('rollback_start',))
    if stages.status('reupgrade_start') != 'passed':
        return

    def counters():
        stop('final')
        final = state['counters_final']
        earlier = [state[name] for name in ('counters_candidate', 'counters_retained')]
        assert earlier[0]['next_number'] <= earlier[1]['next_number'] <= final['next_number'], (
            'the project counter moved backwards across builds')
        assert final['active_cards'] == state['capacity']['active_task_count'], (
            'the reported Active count differs from the cards in Active')
        return {'candidate': earlier[0], 'retained': earlier[1], 'final': final,
                'active_limit': state['capacity']['active_task_limit']}

    def final_restore():
        target = state['final_restored']
        restored = W.healthy(W.facts(target / 'data/roadmap.db'))
        changed = W.difference(state['facts'], restored)
        assert not changed, f'the final backup does not restore identically: {changed}'
        for ident, item in world.attachments.items():
            original = target / 'data/attachments/objects' / ident / 'original'
            assert W.sha256_file(original) == item['sha256'], 'an original no longer matches its digest'
        return {'originals_verified': len(world.attachments), 'tables_identical': len(restored['tables']),
                'requests': restored['requests']}

    stages.run('counters_consistent_across_builds', counters, needs=('rollback_start',))
    stages.run('final_backup_restores_with_originals', final_restore,
               needs=('final_backup_of_running_upgraded_lane',))
