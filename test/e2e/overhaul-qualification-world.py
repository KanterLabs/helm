"""Synthetic actors, grants and replay ledger shared by release journeys."""
import hashlib
import secrets
import uuid

# Re-export the lane and evidence helpers used by the qualification driver.
from overhaul_fixture import (
    Client,
    FULL_SCOPES,
    Lane,
    READ_SCOPES,
    REPO,
    SECRETS,
    StartFailure,
    counters,
    difference,
    facts,
    healthy,
    metrics_text,
    migration_info,
    open_readonly,
    png,
    row_counts,
    sha256_file,
)


class World:
    """People, agents and a ledger of replayable writes across builds."""

    def __init__(self):
        self.people = {}
        for name in ('owner', 'reviewer', 'outsider'):
            self.people[name] = {'name': f'Synthetic {name}', 'email': f'{name}.qualification@example.test',
                                 'password': SECRETS.add('Qual-' + secrets.token_urlsafe(18) + '-9a')}
            SECRETS.add(self.people[name]['email'])
        self.tokens = {}
        self.ids = {}
        self.ledger = []
        self.clients = {}
        self.attachments = {}
        self.url = None
        self.build = None

    # -- binding -----------------------------------------------------------
    def bind(self, url, build):
        """Fresh clients on a new server. Every person signs in again with the
        original password, so a pass also proves credentials survived."""
        self.url, self.build = url, build
        self.clients = {'anonymous': Client(url)}
        for name, person in self.people.items():
            if 'id' not in person:
                continue
            client = Client(url)
            client.call('POST', '/auth/login', {'email': person['email'], 'password': person['password']}).expect(200)
            self.clients[name] = client
        for name, token in self.tokens.items():
            self.clients[name] = Client(url, token)
        return self

    def who(self, name):
        return self.clients[name]

    # -- ledger ------------------------------------------------------------
    def write(self, name, who, method, path, payload=None, *, expect=(200, 201), **options):
        """A keyed write whose exact reply every later build must replay."""
        key = str(uuid.uuid4())
        reply = self.who(who).call(method, path, payload, key=key, **options)
        assert reply.status in expect, f'{name}: expected HTTP {expect}, got HTTP {reply.status} ({reply.code})'
        self.ledger.append({'name': name, 'who': who, 'method': method, 'path': path, 'payload': payload,
                            'key': key, 'options': options, 'digest': reply.digest, 'status': reply.status,
                            'build': self.build})
        return reply

    def replay_all(self, db_path):
        """Resubmit every recorded write; none may differ or add a row."""
        before = row_counts(db_path)
        differing = []
        for entry in self.ledger:
            reply = self.who(entry['who']).call(entry['method'], entry['path'], entry['payload'],
                                                key=entry['key'], **entry['options'])
            if reply.digest != entry['digest']:
                differing.append(f"{entry['build']}:{entry['name']}:{reply.status}")
        after = row_counts(db_path)
        changed = {table: after[table] - before[table] for table in after if after[table] != before.get(table)}
        builds = sorted({entry['build'] for entry in self.ledger})
        return {'receipts': len(self.ledger), 'from_builds': builds, 'differing': differing, 'row_changes': changed}

    # -- populated workspace -----------------------------------------------
    def populate(self, url, build, *, tasks=40, review_page=False):
        """Create the synthetic workspace through real HTTP on `build`."""
        self.url, self.build = url, build
        owner = Client(url)
        person = self.people['owner']
        created = owner.call('POST', '/auth/setup', {key: person[key] for key in ('name', 'email', 'password')})
        person['id'] = created.expect(201)['id']
        self.bind(url, build)
        qual = self.write('project', 'owner', 'POST', '/projects', {'name': 'Synthetic qualification', 'key': 'QUAL'},
                          expect=(201,)).json()
        other = self.who('owner').call('POST', '/projects', {'name': 'Synthetic other', 'key': 'OTHER'}).expect(201)
        self.ids.update(qual=qual['id'], other=other['id'])
        for name, grant in (('reviewer', qual['id']), ('outsider', other['id'])):
            member = self.people[name]
            body = {'email': member['email'], 'name': member['name'], 'password': member['password'],
                    'role': 'member', 'project_ids': [grant]}
            member['id'] = self.who('owner').call('POST', '/members', body).expect(201)['id']
        agent = self.who('owner').call('POST', '/agents', {'name': 'Synthetic agent', 'project_ids': [qual['id']]})
        self.ids['agent'] = agent.expect(201)['id']
        for name, scopes in (('agent', FULL_SCOPES), ('reader', READ_SCOPES)):
            body = {'name': f'Synthetic {name}', 'scopes': scopes, 'project_ids': [qual['id']]}
            issued = self.who('owner').call('POST', f"/agents/{self.ids['agent']}/tokens", body).expect(201)
            self.tokens[name] = SECRETS.add(issued['token'])
        self.bind(url, build)
        # The reviewer watches the project: a request reaches the named
        # reviewer, the card's assignee and watchers, not every member.
        self.who('reviewer').call('POST', '/projects/QUAL/watch').expect(200, 201, 204)
        columns = self.who('owner').get('/projects/QUAL/columns').expect(200)['data']
        self.columns = {column['semantic_state']: column['id'] for column in columns}
        release = self.who('owner').call('POST', '/projects/QUAL/releases', {'name': 'Synthetic focus'}).expect(201)
        self.ids['release'] = release['id']

        first = self.write('task', 'owner', 'POST', '/projects/QUAL/tasks',
                           {'title': 'Synthetic first', 'initial_checklist': ['One', 'Two'],
                            'release_id': release['id']}, expect=(201,)).json()
        second = self.write('dependent', 'owner', 'POST', '/projects/QUAL/tasks',
                            {'title': 'Synthetic dependent', 'column_id': self.columns['blocked' if review_page else 'ready'],
                             'release_id': release['id'], 'assignee': self.people['reviewer']['id']},
                            expect=(201,)).json()
        self.ids.update(first=first['id'], second=second['id'])
        self.who('owner').call('POST', f"/tasks/{second['id']}/dependencies",
                               {'prerequisite': first['key']}, version=second['version']).expect(200, 201)
        for index in range(max(0, tasks - 2)):
            state = ('backlog', 'ready', 'backlog', 'ready')[index % 4]
            if review_page and index % 20 == 0:
                state = 'blocked'
            body = {'title': f'Synthetic card {index + 1}', 'column_id': self.columns[state],
                    'priority': ('low', 'normal', 'high')[index % 3]}
            if index % 5 == 0:
                body['assignee'] = self.people['reviewer']['id']
            card = self.who('owner').call('POST', '/projects/QUAL/tasks', body).expect(201)
            if index % 4 == 0:
                self.who('reviewer' if index % 8 == 0 else 'owner').call(
                    'POST', f"/tasks/{card['id']}/comments", {'body': f'Synthetic note {index + 1}'}).expect(201)
            self.ids.setdefault('cards', []).append(card['id'])
        self.write('comment', 'reviewer', 'POST', f"/tasks/{first['id']}/comments",
                   {'body': 'Synthetic review comment'}, expect=(201,))
        for seed in (1, 2):
            self.publish('owner', first['id'], seed)
        staged = self.who('owner').upload(first['id'], png(3)).expect(201)
        self.attachments[staged['id']] = {'sha256': staged['sha256'], 'task': first['id'], 'published': False}
        self.who('owner').call('POST', '/projects/OTHER/tasks', {'title': 'Synthetic private'}).expect(201)
        live = self.admit('live', 'Synthetic live work')
        self.progress(live, 'working', record='progress')
        done = self.admit('done', 'Synthetic finished work')
        self.who('agent').call('POST', f"/tasks/{done['task']['id']}/complete", {'comment': 'Synthetic done'},
                               version=done['task']['version'], session=done['session'],
                               fence=done['fence']).expect(200)
        return self

    def agent_pool(self, count):
        """Separate agent actors, so timed admissions measure the server and
        not one actor's write allowance. Call while bound as the owner."""
        for index in range(count):
            agent = self.who('owner').call('POST', '/agents', {'name': f'Synthetic pool {index + 1}',
                                                              'project_ids': [self.ids['qual']]}).expect(201)
            body = {'name': 'Synthetic pool', 'scopes': FULL_SCOPES, 'project_ids': [self.ids['qual']]}
            issued = self.who('owner').call('POST', f"/agents/{agent['id']}/tokens", body).expect(201)
            self.tokens[f'pool{index}'] = SECRETS.add(issued['token'])
        self.pool = [f'pool{index}' for index in range(count)]

    def publish(self, who, task_id, seed):
        """Upload an original and publish it through a comment."""
        image = png(seed)
        staged = self.who(who).upload(task_id, image).expect(201)
        assert staged['sha256'] == hashlib.sha256(image).hexdigest(), 'server recorded a different original digest'
        self.who(who).call('POST', f'/tasks/{task_id}/comments',
                           {'body': f'Synthetic evidence {seed}', 'attachment_ids': [staged['id']]}).expect(201)
        self.attachments[staged['id']] = {'sha256': staged['sha256'], 'task': task_id, 'published': True}
        return staged['id']

    def admit(self, name, title):
        """Start agent work in its own session: the first eligible Ready card,
        as admission requires, or a new card when none is eligible."""
        session = SECRETS.add(str(uuid.uuid4()))
        eligible = self.who('agent').get('/projects/QUAL/agent-work/eligibility').expect(200)['data']['tasks']
        body = {'session_id': session, 'next_action': 'Run the synthetic checks',
                'finish_condition': 'All synthetic checks pass'}
        body.update({'task_key': eligible[0]['key']} if eligible else {'title': title})
        reply = self.write('admit_' + name, 'agent', 'POST', '/projects/QUAL/agent-work/admit', body, expect=(200,))
        admission = reply.json()['data']
        work = {'task': admission['task'], 'session': session, 'fence': SECRETS.add(admission['fence'])}
        self.ids['work_' + name] = work['task']['id']
        return work

    def progress(self, work, state, *, record=None, route='progress', extra=None):
        """Publish progress, or submit a handoff, with the session's authority."""
        current = self.who('agent').get(f"/tasks/{work['task']['id']}").expect(200)
        body = {'operation_id': 'op-' + uuid.uuid4().hex[:12], 'state': state,
                'summary': 'Synthetic summary', 'next_action': 'Review the synthetic result', **(extra or {})}
        options = {'version': current['version'], 'session': work['session'], 'fence': work['fence']}
        path = f"/tasks/{work['task']['id']}/{route}"
        if record:
            return self.write(record, 'agent', 'POST', path, body, expect=(200, 201), **options), body, options
        return self.who('agent').call('POST', path, body, **options), body, options

    # -- cross-stage checks ------------------------------------------------
    def authorization(self):
        """Status of each access decision. Must be identical at every stage."""
        first, qual = self.ids['first'], 'QUAL'
        return {
            'anonymous_lists_projects': self.who('anonymous').get('/projects').status,
            'owner_reads_granted_project': self.who('owner').get(f'/projects/{qual}').status,
            'owner_reads_other_project': self.who('owner').get('/projects/OTHER').status,
            'owner_lists_members': self.who('owner').get('/members').status,
            'reviewer_reads_granted_project': self.who('reviewer').get(f'/projects/{qual}').status,
            'reviewer_reads_ungranted_project': self.who('reviewer').get('/projects/OTHER').status,
            'reviewer_lists_members': self.who('reviewer').get('/members').status,
            'outsider_reads_ungranted_project': self.who('outsider').get(f'/projects/{qual}').status,
            'outsider_reads_ungranted_task': self.who('outsider').get(f'/tasks/{first}').status,
            'outsider_comments_ungranted_task': self.who('outsider').call(
                'POST', f'/tasks/{first}/comments', {'body': 'Synthetic refusal'}).status,
            'agent_reads_granted_project': self.who('agent').get(f'/projects/{qual}/tasks?limit=1').status,
            'agent_reads_ungranted_project': self.who('agent').get('/projects/OTHER/tasks?limit=1').status,
            'reader_token_creates_task': self.who('reader').call(
                'POST', f'/projects/{qual}/tasks', {'title': 'Synthetic refusal'}).status,
        }

    def expected_authorization(self, matrix):
        """The baseline matrix itself must show real restrictions."""
        assert matrix['anonymous_lists_projects'] == 401, 'anonymous access is not refused'
        for name in ('owner_reads_granted_project', 'owner_reads_other_project', 'owner_lists_members',
                     'reviewer_reads_granted_project', 'agent_reads_granted_project'):
            assert matrix[name] == 200, f'{name} is not allowed'
        for name in ('reviewer_reads_ungranted_project', 'reviewer_lists_members', 'outsider_reads_ungranted_project',
                     'outsider_reads_ungranted_task', 'outsider_comments_ungranted_task',
                     'agent_reads_ungranted_project', 'reader_token_creates_task'):
            assert matrix[name] in (403, 404), f'{name} is not refused'
        return matrix

    def originals(self):
        """Published originals served over HTTP must match recorded digests."""
        checked = 0
        for ident, item in self.attachments.items():
            if not item['published']:
                continue
            reply = self.who('owner').get(f"/tasks/{item['task']}/attachments/{ident}/content")
            assert reply.status == 200, f'published original returned HTTP {reply.status}'
            assert hashlib.sha256(reply.body).hexdigest() == item['sha256'], 'served original differs from its digest'
            checked += 1
        return checked

    def capacity(self):
        """The Active count and limit the API reports for QUAL."""
        project = self.who('owner').get('/projects/QUAL').expect(200)
        return {'active_task_count': project.get('active_task_count'),
                'active_task_limit': project.get('active_task_limit')}
