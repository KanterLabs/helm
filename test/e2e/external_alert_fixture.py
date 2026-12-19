"""Loopback webhook receiver, local authentication and disposable Helm processes."""
from contextlib import closing, contextmanager
import hashlib
import hmac
from http.cookiejar import CookieJar
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import secrets
import signal
import socket
import sqlite3
import subprocess
import threading
import time
from urllib import error, request
import uuid

PAYLOAD_FIELDS = ['delivery_id', 'event', 'link', 'occurrence_id', 'sent_at', 'subscription_id', 'version']
FAST = {'HELM_EXTERNAL_ALERTS_POLL_INTERVAL': '100ms', 'HELM_EXTERNAL_ALERTS_RETRY_BASE': '150ms',
        'HELM_EXTERNAL_ALERTS_LEASE': '2s', 'HELM_EXTERNAL_ALERTS_CALL_TIMEOUT': '1s'}


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


class Provider:
    """Loopback webhook receiver. `mode` selects the next responses."""

    def __init__(self, key):
        self.key, self.port = key, free_port()
        self.mode, self.dedupe, self.delay = 'ok', False, 0.0
        self.requests, self.accepted, self.lock = [], set(), threading.Lock()
        self.release, self.server = threading.Event(), None

    def start(self):
        provider = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get('Content-Length') or 0))
                expected = 'sha256=' + hmac.new(provider.key, body, hashlib.sha256).hexdigest()
                key = self.headers.get('Idempotency-Key', '')
                mode = provider.mode
                with provider.lock:
                    duplicate = key in provider.accepted
                    entry = {'key': key, 'body': body, 'mode': mode, 'duplicate': duplicate,
                             'signed': hmac.compare_digest(expected, self.headers.get('X-Helm-Signature', '')),
                             'cookie': bool(self.headers.get('Cookie') or self.headers.get('Authorization'))}
                    provider.requests.append(entry)
                    if mode in ('ok', 'hang') and not (provider.dedupe and duplicate):
                        provider.accepted.add(key)
                if mode == 'hang':
                    provider.release.wait(30)
                    self.close_connection = True
                    return
                time.sleep(provider.delay)
                status = {'ok': 202, 'down': 503, 'reject': 400, 'redirect': 307}[mode]
                self.send_response(status)
                if mode == 'redirect':
                    self.send_header('Location', f'http://127.0.0.1:{provider.port}/elsewhere')
                self.send_header('Content-Length', '0')
                self.end_headers()

        ThreadingHTTPServer.allow_reuse_address = True
        self.server = ThreadingHTTPServer(('127.0.0.1', self.port), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.server = None

    @property
    def url(self):
        return f'http://127.0.0.1:{self.port}/hook'

    def count(self, key=None):
        with self.lock:
            return sum(1 for entry in self.requests if key is None or entry['key'] == key)

    def per_key(self):
        with self.lock:
            counts = {}
            for entry in self.requests:
                counts[entry['key']] = counts.get(entry['key'], 0) + 1
            return counts

    def mark(self):
        return self.count()

    def since(self, mark):
        with self.lock:
            return list(self.requests[mark:])


class Session:
    def __init__(self, base, token=None):
        self.base, self.token = base, token
        self.opener = request.build_opener(request.ProxyHandler({}), request.HTTPCookieProcessor(CookieJar()))

    def call(self, method, path, body=None, key=True):
        headers = {'Content-Type': 'application/json', 'Origin': self.base}
        if self.token:
            headers['Authorization'] = 'Bearer ' + self.token
        if key and method != 'GET' and not path.startswith('/auth/') and not path.endswith('/tokens'):
            headers['Idempotency-Key'] = str(uuid.uuid4())
        req = request.Request(self.base + '/api/v1' + path, method=method, headers=headers,
                              data=json.dumps(body).encode() if body is not None else None)
        try:
            response = self.opener.open(req, timeout=15)
        except error.HTTPError as exc:
            response = exc
        with response:
            data = response.read()
            return response.status, (json.loads(data) if data else {})

    def ok(self, method, path, body=None, status=200):
        got, data = self.call(method, path, body)
        assert got == status, f'{method} {path}: expected {status}, got {got} {data.get("error", {}).get("code")}'
        return data

    def code(self, method, path, body=None):
        status, data = self.call(method, path, body)
        return [status, data.get('error', {}).get('code')]


class Helm:
    def __init__(self, root, binary, provider):
        self.root, self.binary, self.provider = root, binary, provider
        self.db_path = root / 'helm.db'
        self.key_file = root / 'signing.key'
        self.key_file.write_bytes(provider.key)
        self.key_file.chmod(0o600)
        self.port = free_port()
        self.base = f'http://127.0.0.1:{self.port}'
        self.password = 'Sx-' + secrets.token_urlsafe(18) + '-9a'
        self.people = {}

    def enabled(self, **extra):
        env = {'HELM_EXTERNAL_ALERTS_ENABLED': 'true', 'HELM_EXTERNAL_ALERTS_SYNTHETIC': 'true',
               'HELM_EXTERNAL_ALERTS_WEBHOOK_URL': self.provider.url,
               'HELM_EXTERNAL_ALERTS_SIGNING_KEY_FILE': str(self.key_file), **FAST}
        env.update(extra)
        return env

    def spawn(self, extra, port=None):
        port = port or self.port
        env = {key: value for key, value in os.environ.items()
               if not key.startswith(('HELM_', 'ROADMAP_', 'TC_ROADMAP_', 'CODEX_'))}
        env.update(HELM_ADDR=f'127.0.0.1:{port}', HELM_DB=str(self.db_path), HELM_AUTH_MODE='local',
                   HELM_PUBLIC_ORIGIN=self.base, HELM_SECURE_COOKIES='false', GOMAXPROCS='2')
        env.update(extra)
        process = subprocess.Popen([str(self.binary)], cwd=self.root, env=env,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        opener = request.build_opener(request.ProxyHandler({}))
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            assert process.poll() is None, 'server stopped before readiness'
            try:
                with opener.open(f'http://127.0.0.1:{port}/readyz', timeout=.3) as response:
                    if response.status == 200:
                        return process
            except (error.URLError, OSError):
                time.sleep(.1)
        process.kill()
        raise AssertionError('server readiness timed out')

    @contextmanager
    def server(self, extra=None, *, second=False):
        processes = [self.spawn(extra or {})]
        if second:
            processes.append(self.spawn(extra or {}, port=free_port()))
        self.processes = processes
        try:
            yield self
        finally:
            for process in processes:
                if process.poll() is None:
                    process.terminate()
            for process in processes:
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)

    def kill(self):
        for process in self.processes:
            process.send_signal(signal.SIGKILL)
            process.wait(timeout=5)

    def login(self, name):
        session = Session(self.base)
        session.ok('POST', '/auth/login', {'email': self.people[name]['email'], 'password': self.password})
        return session

    def setup(self):
        owner = Session(self.base)
        email = 'owner.alerts@example.test'
        owner.ok('POST', '/auth/setup', {'name': 'Synthetic Owner', 'email': email, 'password': self.password}, 201)
        self.people['owner'] = {'email': email}
        owner = self.login('owner')
        self.people['owner']['id'] = owner.ok('GET', '/auth/me')['id']
        project = owner.ok('POST', '/projects', {'name': 'Synthetic Alerts', 'key': 'ALR'}, 201)
        for name in ('ada', 'ben', 'cam'):
            email = f'{name}.alerts@example.test'
            member = owner.ok('POST', '/members', {'email': email, 'name': f'Synthetic {name}', 'role': 'member',
                                                    'password': self.password, 'project_ids': [project['id']]}, 201)
            self.people[name] = {'email': email, 'id': member['id']}
        return owner, project

    def db(self):
        return closing(sqlite3.connect(self.db_path, timeout=10, isolation_level=None))

    def occurrence(self, owner, project, recipients, title='Private synthetic title'):
        """Stand-in for the work-request producer: one request and its inbox rows in one commit."""
        task = owner.ok('POST', f"/projects/{project['key']}/tasks", {'title': title}, 201)
        request_id, stamp = uuid.uuid4().hex, time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime())
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute("""INSERT INTO work_requests(id, task_id, project_id, kind, originator_id, submitted_version,
                          summary, next_action, finish_condition, created_at, updated_at)
                          VALUES (?, ?, ?, 'review', ?, 1, 'Synthetic', 'Review', 'Accepted', ?, ?)""",
                       (request_id, task['id'], project['id'], self.people['owner']['id'], stamp, stamp))
            for name in recipients:
                db.execute("""INSERT INTO notifications(id, recipient_id, actor_id, event_type, project_id, task_id,
                              title, body, payload, dedupe_key, created_at, updated_at)
                              VALUES (?, ?, ?, 'work.requested', ?, ?, ?, '', ?, ?, ?, ?)""",
                           (uuid.uuid4().hex, self.people[name]['id'], self.people['owner']['id'], project['id'],
                            task['id'], 'Review requested', json.dumps({'request_id': request_id}),
                            'work.requested:' + request_id, stamp, stamp))
            db.execute('COMMIT')
        return {'request': request_id, 'task': task}

    def rows(self, where='1=1', args=()):
        with self.db() as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute(
                f'SELECT * FROM external_alert_deliveries WHERE {where} ORDER BY created_at, id', args)]

    def row(self, occurrence, name):
        rows = self.rows('occurrence_id=? AND recipient_id=?', (occurrence['request'], self.people[name]['id']))
        return rows[0] if rows else None

    def wait(self, occurrence, name, states, timeout=25):
        deadline = time.monotonic() + timeout
        row = None
        while time.monotonic() < deadline:
            row = self.row(occurrence, name)
            if row and row['state'] in states:
                return row
            time.sleep(.05)
        raise AssertionError(f'delivery stayed {row and row["state"]}/{row and row["reason"]}, wanted {states}')


def summary(row):
    return {'state': row['state'], 'reason': row['reason'], 'attempts': row['attempts']}


def subscribe(session):
    return session.ok('PUT', '/external-alerts/subscription', {'consent': True, 'consent_version': 1})
