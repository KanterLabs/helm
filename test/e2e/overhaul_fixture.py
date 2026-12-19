"""Loopback Helm lane, local-auth people and a populated synthetic workspace.

Shared by the overhaul qualification journeys. See
overhaul-qualification-FAILURES.md for the failure inventory these serve.
Nothing here contacts a lane, registry or live database.
"""
from contextlib import closing, contextmanager
from dataclasses import dataclass
import hashlib
import http.cookiejar
import json
import os
from pathlib import Path
import secrets
import socket
import sqlite3
import struct
import subprocess
import time
from urllib import error, request
import uuid
import zlib

REPO = Path(__file__).resolve().parents[2]
FULL_SCOPES = ['tasks:read', 'tasks:write', 'tasks:claim', 'projects:read']
READ_SCOPES = ['tasks:read', 'projects:read']
# Durable tables whose identities and relationships must survive every stage.
# Volatile bookkeeping (sessions, hourly request activity, signal projections)
# is deliberately absent: restarts and logins change it.
STABLE = {
    'projects': ('id', 'key'),
    'columns': ('id', 'project_id', 'semantic_state'),
    'tasks': ('id', 'project_id', 'number', 'kind', 'parent_task_id', 'release_id'),
    'project_counters': ('project_id',),
    'releases': ('id', 'project_id'),
    'comments': ('id', 'task_id', 'actor_id'),
    'task_checklist_items': ('id', 'task_id'),
    'task_dependencies': ('task_id', 'prerequisite_task_id'),
    'task_agent_work_history': ('id', 'task_id', 'actor_id', 'operation_id', 'state'),
    'task_agent_admissions': ('task_id', 'actor_id', 'session_id', 'action'),
    'task_attachments': ('id', 'task_id', 'project_id', 'actor_id', 'sha256', 'size_bytes'),
    'task_attachment_links': ('attachment_id', 'comment_id', 'progress_id'),
    'actors': ('id', 'kind', 'admin', 'disabled_at'),
    'workspace_memberships': ('actor_id', 'role'),
    'project_memberships': ('actor_id', 'project_id'),
    'actor_projects': ('actor_id', 'project_id'),
    'tokens': ('id', 'actor_id', 'scopes', 'project_ids'),
    'idempotency_keys': ('actor_id', 'key', 'method', 'path', 'request_hash', 'status'),
    'events': ('id', 'type', 'actor_id', 'project_id', 'task_id'),
    'notifications': ('id', 'recipient_id', 'event_type', 'project_id', 'task_id'),
}


class Secrets:
    """Every credential or replay key minted by a run, for the evidence scan."""

    def __init__(self):
        self.values = set()

    def add(self, value):
        if value:
            self.values.add(str(value))
        return value

    def leaks(self, directory):
        found = []
        needles = [value.encode() for value in self.values if len(value) >= 8]
        for path in sorted(Path(directory).rglob('*')):
            if path.is_file():
                data = path.read_bytes()
                if any(needle in data for needle in needles):
                    found.append(path.name)
        return found


SECRETS = Secrets()


class StartFailure(Exception):
    """The server exited or never became ready. Carries no log content."""


def sha256_file(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def png(seed):
    """A small valid image whose bytes differ per seed."""
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    size = 8
    rows = b''.join(b'\x00' + b''.join(bytes(((seed * 37 + row * 11 + col) % 256, (seed * 5) % 256, 160))
                                       for col in range(size)) for row in range(size))
    header = struct.pack('>IIBBBBB', size, size, 8, 2, 0, 0, 0)
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', header) + chunk(b'IDAT', zlib.compress(rows)) + chunk(b'IEND', b'')


@dataclass(frozen=True)
class Reply:
    status: int
    body: bytes
    etag: str
    location: str
    retry_after: str
    seconds: float

    def json(self):
        try:
            return json.loads(self.body) if self.body else {}
        except ValueError:
            return {}

    @property
    def code(self):
        value = self.json()
        return value.get('error', {}).get('code') if isinstance(value, dict) else None

    @property
    def digest(self):
        """What a replay must reproduce: status, validators and exact bytes."""
        head = f'{self.status}|{self.etag}|{self.location}|'.encode()
        return hashlib.sha256(head + self.body).hexdigest()

    @property
    def ok(self):
        return 200 <= self.status < 300

    def expect(self, *statuses, code=None):
        assert self.status in statuses, f'expected HTTP {statuses}, got HTTP {self.status} ({self.code})'
        if code is not None:
            assert self.code == code, f'expected {code}, got {self.code}'
        return self.json()


class Client:
    """One caller: a cookie-holding person, a bearer token, or nobody."""

    def __init__(self, url, token=None):
        self.url = url
        self.token = SECRETS.add(token)
        self.jar = http.cookiejar.CookieJar()
        self.opener = request.build_opener(request.ProxyHandler({}), request.HTTPCookieProcessor(self.jar))

    def call(self, method, path, body=None, *, patient=True, **options):
        """One request. A bearer caller is rate limited per actor (20 requests
        and 1 write per second); a patient call waits out `rate_limited` with
        the same key, so pacing is never mistaken for a refusal."""
        options.setdefault('key', None)
        if method != 'GET' and options['key'] is None:
            options['key'] = str(uuid.uuid4())
        for _ in range(60):
            reply = self._once(method, path, body, **options)
            if not patient or reply.status != 429:
                break
            time.sleep(min(5.0, float(reply.retry_after or 1)))
        return reply

    def _once(self, method, path, body=None, *, key=None, version=None, session=None, fence=None,
              raw=None, content_type='application/json', timeout=20):
        headers = {'Origin': self.url}
        keyed = method != 'GET' and not path.startswith('/auth/') and not path.endswith(('/tokens', '/heartbeat'))
        if keyed:
            headers['Idempotency-Key'] = SECRETS.add(key)
        if self.token:
            headers['Authorization'] = 'Bearer ' + self.token
        if version is not None:
            headers['If-Match'] = f'"v{version}"'
        if session is not None:
            headers['X-Helm-Agent-Session'] = session
        if fence is not None:
            headers['X-Helm-Agent-Fence'] = fence
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        if data is not None:
            headers['Content-Type'] = content_type
        req = request.Request(self.url + '/api/v1' + path, method=method, headers=headers, data=data)
        started = time.perf_counter()
        try:
            response = self.opener.open(req, timeout=timeout)
        except error.HTTPError as exc:
            response = exc
        with response:
            payload = response.read()
            elapsed = time.perf_counter() - started
            for cookie in self.jar:
                SECRETS.add(cookie.value)
            return Reply(response.status, payload, response.headers.get('ETag', ''),
                         response.headers.get('Location', ''), response.headers.get('Retry-After', ''), elapsed)

    def get(self, path, **options):
        return self.call('GET', path, **options)

    def upload(self, task_id, image, key=None):
        boundary = uuid.uuid4().hex
        body = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="synthetic.png"\r\n'
                'Content-Type: image/png\r\n\r\n').encode() + image + f'\r\n--{boundary}--\r\n'.encode()
        return self.call('POST', f'/tasks/{task_id}/attachments', raw=body, key=key,
                         content_type=f'multipart/form-data; boundary={boundary}')


class Lane:
    """A disposable lane directory in the layout the lane backup expects."""

    def __init__(self, base, name='beta'):
        self.base = Path(base)
        self.name = name
        self.root = self.base / name
        self.data = self.root / 'data'
        self.db = self.data / 'roadmap.db'
        self.logs = self.base / 'logs'

    def create(self):
        self.data.mkdir(parents=True, mode=0o700)
        (self.root / 'config').mkdir(mode=0o700)
        (self.root / 'config/synthetic.json').write_text('{"fixture": "overhaul-qualification"}\n')
        (self.data / 'public-endpoints').mkdir(mode=0o700)
        (self.data / 'public-endpoints/synthetic').write_text('synthetic endpoint material\n')
        (self.data / 'codex-users/synthetic').mkdir(parents=True, mode=0o700)
        (self.data / 'codex-users/synthetic/config.toml').write_text('fixture = true\n')
        return self

    def runtime_digests(self):
        result = {}
        for folder in ('config', 'data/public-endpoints', 'data/codex-users'):
            for path in sorted((self.root / folder).rglob('*')):
                if path.is_file():
                    result[str(path.relative_to(self.root))] = sha256_file(path)
        return result

    @contextmanager
    def serve(self, binary, *, workflow=False, policy=False, label='server'):
        """Run one server on this lane's database. `workflow` sets the v2 gate;
        when false the variable is absent, never the string false."""
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            address = f'127.0.0.1:{sock.getsockname()[1]}'
        url = 'http://' + address
        env = {key: value for key, value in os.environ.items()
               if not key.startswith(('HELM_', 'ROADMAP_', 'TC_ROADMAP_', 'CODEX_'))}
        env.update(HELM_ADDR=address, HELM_DB=str(self.db), HELM_AUTH_MODE='local', HELM_PUBLIC_ORIGIN=url,
                   HELM_SECURE_COOKIES='false', HELM_DEMO_SEED='false', HELM_LUNA_ENABLED='false',
                   GOMAXPROCS=os.environ.get('HELM_QUALIFICATION_SERVER_GOMAXPROCS', '2'))
        if workflow:
            env['HELM_AGENT_WORKFLOW_V2'] = 'true'
        if policy:
            env.update(HELM_AGENT_PRIORITY_V2='true', HELM_CONFIGURABLE_CAPACITY='true')
        self.logs.mkdir(parents=True, exist_ok=True)
        with (self.logs / f'{label}.log').open('ab') as log:
            started = time.perf_counter()
            server = subprocess.Popen([str(binary)], cwd=self.root, env=env, stdout=log, stderr=subprocess.STDOUT)
            try:
                self._wait_ready(server, url)
                self.ready_seconds = time.perf_counter() - started
                yield url
            finally:
                server.terminate()
                try:
                    server.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait(timeout=10)

    @staticmethod
    def _wait_ready(server, url):
        opener = request.build_opener(request.ProxyHandler({}))
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if server.poll() is not None:
                raise StartFailure(f'server exited with status {server.returncode} before readiness')
            try:
                with opener.open(url + '/readyz', timeout=.5) as response:
                    if response.status == 200:
                        return
            except (error.URLError, OSError):
                pass
            time.sleep(.05)
        raise StartFailure('server readiness timed out')


def migration_info(binary):
    env = {key: value for key, value in os.environ.items() if not key.startswith(('HELM_', 'ROADMAP_'))}
    result = subprocess.run([str(binary), 'migration-info'], capture_output=True, text=True, env=env, timeout=30)
    info = dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)
    return {'latest_schema_version': info.get('latest_schema_version'), 'migration_digest': info.get('migration_digest')}


def metrics_text(url):
    opener = request.build_opener(request.ProxyHandler({}))
    with opener.open(url + '/metrics', timeout=10) as response:
        return response.read().decode()


def open_readonly(path):
    return sqlite3.connect(f'{Path(path).as_uri()}?mode=ro', uri=True, timeout=30)


def facts(path):
    """Integrity plus content-free digests of stable identities and relations."""
    result = {'tables': {}}
    with closing(open_readonly(path)) as db:
        result['integrity'] = [row[0] for row in db.execute('PRAGMA integrity_check')]
        result['foreign_key_violations'] = len(db.execute('PRAGMA foreign_key_check').fetchall())
        result['schema_version'] = db.execute('SELECT coalesce(max(version), 0) FROM schema_migrations').fetchone()[0]
        present = {name for name, in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        for table, columns in STABLE.items():
            if table not in present:
                continue
            have = {row[1] for row in db.execute(f'PRAGMA table_info("{table}")')}
            chosen = [column for column in columns if column in have]
            rows = sorted(json.dumps(row, default=str) for row in
                          db.execute(f'SELECT {", ".join(chosen)} FROM "{table}"'))
            result['tables'][table] = {
                'rows': len(rows),
                'digest': hashlib.sha256('\n'.join(rows).encode()).hexdigest(),
            }
        result['next_numbers'] = sorted(number for number, in db.execute('SELECT next_number FROM project_counters'))
        result['requests'] = (db.execute('SELECT count(*) FROM work_requests').fetchone()[0]
                              if 'work_requests' in present else None)
    return result


def row_counts(path):
    with closing(open_readonly(path)) as db:
        present = {name for name, in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        tables = [table for table in (*STABLE, 'work_requests') if table in present]
        counts = {table: db.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0] for table in tables}
        counts['task_versions'] = db.execute('SELECT coalesce(sum(version), 0) FROM tasks').fetchone()[0]
        return counts


def difference(before, after):
    """Tables whose stable identity or relationship digest changed."""
    names = set(before['tables']) | set(after['tables'])
    return sorted(name for name in names if before['tables'].get(name) != after['tables'].get(name))


def healthy(value):
    assert value['integrity'] == ['ok'], 'SQLite integrity check failed'
    assert value['foreign_key_violations'] == 0, 'foreign key violations are present'
    return value


def counters(path, project_id):
    """Counter and Active-column facts read straight from the stopped file."""
    with closing(open_readonly(path)) as db:
        numbers = [number for number, in db.execute('SELECT number FROM tasks WHERE project_id=?', (project_id,))]
        next_number = db.execute('SELECT next_number FROM project_counters WHERE project_id=?',
                                 (project_id,)).fetchone()[0]
        active = db.execute("""SELECT count(*) FROM tasks t JOIN columns c ON c.id = t.column_id
                               WHERE t.project_id=? AND c.semantic_state='active' AND t.deleted_at IS NULL""",
                            (project_id,)).fetchone()[0]
    assert len(numbers) == len(set(numbers)), 'task numbers repeat within a project'
    assert next_number > max(numbers), 'the project counter does not exceed every issued number'
    return {'tasks': len(numbers), 'max_number': max(numbers), 'next_number': next_number, 'active_cards': active}
