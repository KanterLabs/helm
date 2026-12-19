"""J19: warmed, relative board, review, writer and admission latency for the
main baseline and the candidate on byte-identical populated data, with the
live stream connected and disconnected. Failure inventory 26-33.

Gate (docs/HELM_OVERHAUL_PLAN.md, "Know when to act"): compare the median of
three warmed p95 runs; a regression over 20% must be investigated.
"""
from contextlib import ExitStack
import copy
import math
import os
import re
import shutil
import statistics
import time
import uuid

from overhaul_stream import connect, visibility

W = None
THRESHOLD = 1.20
RUNS = 3
POOL = 8
MINIMUM = {'read': 20, 'write': 15, 'admission': 8}


def configure(world_module):
    global W
    W = world_module


def percentile(values, fraction):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, math.ceil(fraction * len(ordered)) - 1))]


def summary(values):
    if not values:
        return {'n': 0}
    return {'n': len(values), 'p50_ms': round(percentile(values, .50) * 1000, 3),
            'p95_ms': round(percentile(values, .95) * 1000, 3), 'mean_ms': round(statistics.fmean(values) * 1000, 3)}


def metric(text, name):
    """Sum every sample of one metric; None when the build does not expose it."""
    values = [float(match.group(1)) for match in
              re.finditer(rf'^{re.escape(name)}(?:{{[^}}]*}})? ([0-9.eE+-]+)$', text, re.M)]
    return sum(values) if values else None


def observed(url):
    """Numeric, low-cardinality server measurements only."""
    text = W.metrics_text(url)
    return {name: metric(text, name) for name in (
        'helm_http_requests_total', 'helm_database_lock_latency_seconds_sum',
        'helm_database_lock_latency_seconds_count', 'helm_database_lock_errors_total',
        'helm_rate_limit_failures_total', 'helm_database_pool_wait_count', 'helm_database_wal_bytes')}


class Side:
    """One build's server, callers and consumable cards."""

    def __init__(self, name, world, url):
        self.name = name
        self.world = copy.copy(world)
        self.world.bind(url, name)
        self.url = url
        self.cards = list(world.ids.get('cards', []))
        self.pool = list(getattr(world, 'pool', [])) or ['agent']
        self.throttled = 0
        self.failed = {}

    def timed(self, kind, reply):
        if reply.ok:
            return reply.seconds
        if reply.status == 429 or reply.code == 'storage_busy':
            self.throttled += 1
            time.sleep(min(5.0, float(reply.retry_after or 1)))
        else:
            label = f'{kind}:{reply.status}:{reply.code}'
            self.failed[label] = self.failed.get(label, 0) + 1
        return None

    def agent(self, index):
        return self.world.who(self.pool[index % len(self.pool)])

    def board(self, _):
        return self.world.who('owner').get('/projects/QUAL/tasks?summary=board&limit=100', patient=False)

    def review_queue(self, _):
        return self.world.who('reviewer').get('/my-work?view=review&limit=50', patient=False)

    def review_bell(self, _):
        return self.world.who('reviewer').get('/notifications?unread=true&limit=50', patient=False)

    def writer(self, index):
        card = self.cards[index % len(self.cards)]
        return self.world.who('owner').call('POST', f'/tasks/{card}/comments', {'body': 'Synthetic timing note'},
                                            patient=False)

    def admission_read(self, index):
        reply = self.agent(index).get('/projects/QUAL/agent-work/eligibility', patient=False)
        time.sleep(.02)     # untimed: stay under each actor's 20 requests per second
        return reply

    def admission_start(self, index):
        """Timed: one agent claims the first eligible card. Untimed: finding
        the card and finishing it so the Active limit never fills."""
        agent = self.agent(index)
        eligible = agent.get('/projects/QUAL/agent-work/eligibility').json()
        keys = [item['key'] for item in eligible.get('data', {}).get('tasks', [])]
        session = W.SECRETS.add(str(uuid.uuid4()))
        body = {'session_id': session, 'next_action': 'Run the synthetic checks',
                'finish_condition': 'All synthetic checks pass'}
        body.update({'task_key': keys[0]} if keys else {'title': 'Synthetic timed start ' + uuid.uuid4().hex[:8]})
        reply = agent.call('POST', '/projects/QUAL/agent-work/admit', body, patient=False)
        if reply.ok:
            admission = reply.json()['data']
            task = admission['task']
            agent.call('POST', f"/tasks/{task['id']}/complete", {'comment': 'Synthetic done'},
                       version=task['version'], session=session, fence=W.SECRETS.add(admission['fence']))
        return reply


ROUTES = (('board', 'read'), ('review_queue', 'read'), ('review_bell', 'read'), ('writer', 'write'),
          ('admission_read', 'read'), ('admission_start', 'admission'))


def one_run(sides, samples, turn):
    """One run of every route, alternating builds request by request so load
    drift on the machine lands on every build alike."""
    names = list(sides)
    result = {name: {route: [] for route, _ in ROUTES} for name in names}
    for route, kind in ROUTES:
        wanted = {'read': samples, 'write': max(MINIMUM['write'], samples * 3 // 4),
                  'admission': max(MINIMUM['admission'], samples // 4)}[kind]
        for index in range(wanted):
            for offset in range(len(names)):
                name = names[(index + turn + offset) % len(names)]
                side = sides[name]
                seconds = side.timed(route, getattr(side, route)(index))
                if seconds is not None:
                    result[name][route].append(seconds)
    return result


def p95_median(runs):
    return statistics.median(percentile(run, .95) for run in runs)


def verdict(kind, runs, throttled):
    """Median of three warmed p95 values, relative to the baseline.

    `control` is a second baseline server on a third copy of the data. When
    two identical builds differ by more than the threshold, this machine
    cannot resolve the gate for that route and the result is `noisy`: neither
    a pass nor a regression.
    """
    sizes = [len(run) for side in runs.values() for run in side]
    if any(len(side) < RUNS for side in runs.values()) or min(sizes, default=0) < MINIMUM[kind]:
        return {'verdict': 'insufficient', 'smallest_sample': min(sizes, default=0)}
    if throttled > sum(sizes) * .10:
        return {'verdict': 'insufficient', 'throttled': throttled}
    base, control = p95_median(runs['baseline']), p95_median(runs['control'])
    noise = max(control / base, base / control) if base and control else float('inf')
    result = {'median_p95_baseline_ms': round(base * 1000, 3), 'median_p95_control_ms': round(control * 1000, 3),
              'control_ratio': round(control / base, 3) if base else None, 'threshold_ratio': THRESHOLD,
              'gate_resolvable': noise <= THRESHOLD}
    if 'candidate' not in runs:
        return {**result, 'verdict': 'resolvable' if noise <= THRESHOLD else 'noisy'}
    cand = p95_median(runs['candidate'])
    ratio = cand / base if base else float('inf')
    result.update(median_p95_candidate_ms=round(cand * 1000, 3), ratio=round(ratio, 3),
                  absolute_delta_ms=round((cand - base) * 1000, 3))
    if ratio <= THRESHOLD:
        return {**result, 'verdict': 'pass'}
    return {**result, 'verdict': 'investigate' if noise <= THRESHOLD else 'noisy'}


def run(stages, baseline, candidate, scratch, *, tasks, samples, control):
    """`control` compares the baseline with itself to show the noise floor."""
    state = {}
    seed = W.Lane(scratch / 'perf-seed').create()
    world = W.World()

    def fixture():
        with seed.serve(baseline, label='perf-seed') as url:
            world.populate(url, 'baseline', tasks=tasks, review_page=True)
            world.agent_pool(POOL)
        lanes = {}
        for name in ('baseline', 'control', 'candidate'):
            lanes[name] = W.Lane(scratch / f'perf-{name}')
            shutil.copytree(seed.root, lanes[name].root)
        digests = {W.sha256_file(lane.db) for lane in lanes.values()}
        assert len(digests) == 1, 'the builds were given different data'
        state['lanes'] = lanes
        facts = W.healthy(W.facts(seed.db))
        return {'database_sha256': digests.pop(), 'database_bytes': seed.db.stat().st_size,
                'copies': sorted(lanes), 'rows': {name: table['rows'] for name, table in facts['tables'].items()}}

    def measure():
        """Fills state['report']; the two stages below judge it."""
        lanes = state['lanes']
        builds = {'baseline': (baseline, False), 'control': (baseline, False)}
        if not control:
            builds['candidate'] = (candidate, True)
        with ExitStack() as stack:
            sides = {name: Side(name, world, stack.enter_context(
                lanes[name].serve(binary, workflow=gate, label=f'perf-{name}')))
                for name, (binary, gate) in builds.items()}
            # A byte-identical database alone is insufficient. Main omits
            # a Ready card with an unmet prerequisite from an empty queue.
            pages = {name: [row['id'] for row in side.review_queue(0).expect(200)['data']]
                     for name, side in sides.items()}
            assert world.ids['second'] in pages['baseline'], 'the blocked dependent is missing from the queue'
            assert all(page == pages['baseline'] for page in pages.values()), 'review pages differ between builds'
            report = {'builds': {'baseline': 'main baseline', 'control': 'main baseline, second server and copy',
                                 **({} if control else {'candidate': 'candidate with HELM_AGENT_WORKFLOW_V2=true'})},
                      'settings': {'server_gomaxprocs': os.environ.get('HELM_QUALIFICATION_SERVER_GOMAXPROCS', '2'),
                                   'cpu_count': os.cpu_count(), 'samples_per_read_route': samples,
                                   'review_rows_per_build': {name: len(page) for name, page in pages.items()},
                                   'measured_runs': RUNS, 'warmup_runs': 1, 'auth_mode': 'local',
                                   'interleaving': 'builds alternate request by request',
                                   'agent_actors_for_admission': POOL,
                                   'routes': {'board': 'GET /projects/{key}/tasks?summary=board&limit=100',
                                              'review_queue': 'GET /my-work?view=review&limit=50',
                                              'review_bell': 'GET /notifications?unread=true&limit=50',
                                              'writer': 'POST /tasks/{task}/comments',
                                              'admission_read': 'GET /projects/{key}/agent-work/eligibility',
                                              'admission_start': 'POST /projects/{key}/agent-work/admit'},
                                   'statement_counts': 'unavailable: not observable from outside the process'},
                      'modes': {}}
            for mode in ('stream_disconnected', 'stream_connected'):
                streams = [connect(side) for side in sides.values()] if mode == 'stream_connected' else []
                for side in sides.values():
                    side.throttled = 0
                try:
                    before = {name: observed(side.url) for name, side in sides.items()}
                    runs = {name: [] for name in sides}
                    load = []
                    for index in range(RUNS + 1):
                        load.append(round(os.getloadavg()[0], 2))
                        measured = one_run(sides, samples, index)
                        if index:               # the first run only warms caches
                            for name in sides:
                                runs[name].append(measured[name])
                    after = {name: observed(side.url) for name, side in sides.items()}
                finally:
                    live = {stream_side: stream.counts() for stream_side, stream in zip(sides, streams)}
                    for stream in streams:
                        stream.close()
                throttled = sum(side.throttled for side in sides.values())
                routes = {}
                for route, kind in ROUTES:
                    per_side = {name: [run[route] for run in runs[name]] for name in sides}
                    routes[route] = {**{f'{name}_runs': [summary(run) for run in per_side[name]] for name in sides},
                                     **verdict(kind, per_side, throttled)}
                server = {}
                for name in sides:
                    delta = {key: (after[name][key] - before[name][key])
                             for key in after[name] if after[name][key] is not None and before[name][key] is not None}
                    waits = delta.get('helm_database_lock_latency_seconds_count') or 0
                    server[name] = {
                        'requests_served': delta.get('helm_http_requests_total'),
                        'writer_lock_waits': waits,
                        'writer_lock_wait_mean_ms': round(
                            delta['helm_database_lock_latency_seconds_sum'] / waits * 1000, 4) if waits else None,
                        'writer_lock_errors': delta.get('helm_database_lock_errors_total'),
                        'rate_limited': delta.get('helm_rate_limit_failures_total'),
                        'pool_waits': delta.get('helm_database_pool_wait_count'),
                        'wal_bytes_after': after[name].get('helm_database_wal_bytes')}
                report['modes'][mode] = {'routes': routes, 'server': server, 'load_average_per_run': load,
                                         'live_loop_per_build': live, 'client_requests_throttled': throttled}
            report['client_failures'] = {name: side.failed for name, side in sides.items() if side.failed}
        state['report'] = report
        stages.note('performance_report', report)

    def verdicts(wanted):
        return sorted(f'{mode}:{route}' for mode, detail in state['report']['modes'].items()
                      for route, result in detail['routes'].items() if result['verdict'] in wanted)

    def noise_control():
        measure()
        report = state['report']
        assert not report['client_failures'], f"timed requests failed: {report['client_failures']}"
        short = verdicts({'insufficient'})
        assert not short, f'too few clean samples: {short}'
        noisy = sorted(f'{mode}:{route}' for mode, detail in report['modes'].items()
                       for route, result in detail['routes'].items() if not result['gate_resolvable'])
        assert not noisy, ('two identical builds differ by more than 20% on this machine, so the gate cannot be '
                           f'resolved for: {noisy}')
        return {'routes': len(ROUTES), 'modes': list(report['modes']), 'gate_resolvable': True}

    def compare():
        regressed, noisy = verdicts({'investigate'}), verdicts({'noisy'})
        assert not regressed, f'candidate p95 is over 20% slower than the baseline on: {regressed}'
        assert not noisy, f'candidate is slower but the machine was too noisy to judge: {noisy}'
        return {'routes_compared': len(ROUTES), 'modes': list(state['report']['modes']), 'regressions': 0}

    def visible():
        lane = state['lanes']['candidate']
        with lane.serve(candidate, workflow=True, label='perf-visibility') as url:
            return visibility(Side('candidate', world, url))

    stages.run('performance_identical_fixture', fixture)
    stages.run('performance_noise_control', noise_control, needs=('performance_identical_fixture',))
    if control:
        stages.blocked('performance_warmed_comparison', ['candidate binary'])
        stages.blocked('review_visibility', ['candidate binary'])
    elif 'report' not in state:
        stages.blocked('performance_warmed_comparison', ['performance_noise_control'])
        stages.run('review_visibility', visible, needs=('performance_identical_fixture',))
    else:
        # Judged on its own evidence even when the noise control failed: a
        # slower candidate on a noisy route is reported as unresolved there.
        stages.run('performance_warmed_comparison', compare)
        stages.run('review_visibility', visible, needs=('performance_identical_fixture',))
