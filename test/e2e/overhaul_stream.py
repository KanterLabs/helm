"""Observe the reviewer stream, notification delivery and polling fallback."""
import json
import threading
import time
from urllib import error, request
import uuid


class Stream(threading.Thread):
    """The browser's live loop for one person: hold /work-stream open, and on
    a wake read /events past the last cursor. Counts wakes and reads."""

    def __init__(self, client):
        super().__init__(daemon=True)
        self.url = client.url
        self.opener = request.build_opener(request.ProxyHandler({}), request.HTTPCookieProcessor(client.jar))
        self.done = threading.Event()
        self.caught_up = threading.Event()
        self.status = None
        self.cursor = 0
        self.wakes = self.reads = 0
        self.tasks = set()
        self.lock = threading.Lock()

    def _read_events(self):
        with self.opener.open(f'{self.url}/api/v1/events?after={self.cursor}&limit=200', timeout=20) as response:
            rows = json.loads(response.read()).get('data', [])
        with self.lock:
            self.reads += 1
            for row in rows:
                self.cursor = max(self.cursor, int(row.get('cursor', 0)))
                if row.get('task_id') and row.get('type') == 'work.requested':
                    self.tasks.add(row['task_id'])
        return len(rows)

    def run(self):
        try:
            while not self.done.is_set():
                with self.opener.open(f'{self.url}/api/v1/work-stream?after={self.cursor}', timeout=45) as response:
                    self.status = response.status
                    message = None
                    for line in response:
                        if line.startswith(b'data:'):
                            message = line[5:].strip()
                            break
                if self.done.is_set():
                    break
                if message == b'changed':
                    self.wakes += 1
                    if self._read_events() == 0:
                        self.caught_up.set()
                        time.sleep(.25)
                else:
                    self.caught_up.set()
        except (error.URLError, OSError, ValueError):
            self.status = self.status or 0
        finally:
            self.caught_up.set()

    def saw(self, task_id):
        with self.lock:
            return task_id in self.tasks

    def counts(self):
        with self.lock:
            return {'wakes': self.wakes, 'event_reads': self.reads}

    def close(self):
        self.done.set()


def connect(side):
    stream = Stream(side.world.who('reviewer'))
    stream.start()
    assert stream.caught_up.wait(timeout=60) and stream.status == 200, (
        f'the live stream did not connect (HTTP {stream.status})')
    return stream


def visibility(side):
    """After a handoff the reviewer sees it: 5 s on a stream, 2 polls without."""
    def handoff():
        occurrence = uuid.uuid4().hex[:12]
        work = side.world.admit('visible_' + occurrence, 'Synthetic visible handoff ' + occurrence)
        reply, _, _ = side.world.progress(work, 'handoff', route='handoff',
                                          extra={'intent': 'review', 'finish_condition': 'All synthetic checks pass'})
        assert reply.ok, f'handoff submission returned HTTP {reply.status} ({reply.code})'
        return work['task']['id']

    def unread(who, task):
        listing = side.world.who(who).get('/notifications?unread=true&limit=200')
        assert listing.status == 200, 'unread request listing failed'
        return sum(1 for item in listing.json().get('data', [])
                   if item.get('task_id') == task and item.get('event_type') == 'work.requested')

    stream = connect(side)
    try:
        before = stream.counts()
        started = time.perf_counter()
        task = handoff()
        while not stream.saw(task) and time.perf_counter() - started < 5:
            time.sleep(.02)
        streamed = time.perf_counter() - started
        assert stream.saw(task), 'the live stream did not surface the card within 5 seconds'
        assert unread('reviewer', task) == 1, 'the reviewer does not have exactly one unread item'
        assert unread('outsider', task) == 0, 'an ungranted member received the item'
        after = stream.counts()
    finally:
        stream.close()
    task = handoff()
    polls = 0
    for _ in range(2):
        time.sleep(15)
        polls += 1
        if unread('reviewer', task) == 1:
            break
    assert unread('reviewer', task) == 1, 'the request was not visible within two 15-second polls'
    return {'stream_seconds': round(streamed, 3), 'stream_target_seconds': 5,
            'stream_wakes': after['wakes'] - before['wakes'],
            'event_reads_after_wake': after['event_reads'] - before['event_reads'],
            'polls_without_stream': polls, 'poll_interval_seconds': 15,
            'reviewer_unread_per_request': 1, 'ungranted_unread': 0}
