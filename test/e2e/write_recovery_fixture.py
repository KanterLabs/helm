"""Request, row-count and screenshot fixtures for the write-recovery journeys."""
from dataclasses import dataclass
import json
import struct
from urllib import error, request
import zlib


TABLES = ('projects', 'columns', 'tasks', 'task_labels', 'bug_details', 'tickets',
          'task_checklist_items', 'comments', 'task_agent_work_history', 'events',
          'notifications', 'idempotency_keys', 'task_attachment_links', 'task_attachments', 'watches', 'task_dependencies', 'releases', 'actors')


@dataclass(frozen=True)
class Reply:
    status: int
    body: bytes
    location: str
    etag: str
    retry_after: str

    def data(self):
        return json.loads(self.body or b'{}')


def submit(server, path, payload, key, *, method='POST', version=None, token=None,
           content_type='application/json', drop_reply=False):
    headers = {'Origin': server.url, 'Content-Type': content_type, 'Idempotency-Key': key}
    if version is not None:
        headers['If-Match'] = f'"v{version}"'
    if token:
        headers['Authorization'] = 'Bearer ' + token
    body = payload if isinstance(payload, bytes) or payload is None else json.dumps(payload).encode()
    req = request.Request(server.url + '/api/v1' + path, method=method, data=body, headers=headers)
    try:
        response = request.build_opener(request.ProxyHandler({})).open(req, timeout=15)
    except error.HTTPError as exc:
        response = exc
    with response:
        return Reply(response.status, b"" if drop_reply else response.read(), *(response.headers.get(name, '') for name
                                                        in ('Location', 'ETag', 'Retry-After')))


def snapshot(db):
    result = {table: db.execute(f'SELECT count(*) FROM {table}').fetchone()[0] for table in TABLES}
    result['next_numbers'] = db.execute('SELECT coalesce(sum(next_number), 0) FROM project_counters').fetchone()[0]
    result['versions'] = db.execute('SELECT coalesce(sum(version), 0) FROM tasks').fetchone()[0]
    result['attachment_versions'] = db.execute('SELECT coalesce(sum(version),0) FROM task_attachments').fetchone()[0]
    return result


def image_part():
    def chunk(kind, content):
        return (struct.pack('>I', len(content)) + kind + content
                + struct.pack('>I', zlib.crc32(kind + content)))
    png = (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 2, 2, 8, 2, 0, 0, 0))
           + chunk(b'IDAT', zlib.compress((b'\x00' + b'\x11\x33\x77' * 2) * 2)) + chunk(b'IEND', b''))
    return png, (b'--fixture\r\nContent-Disposition: form-data; name="file"; filename="synthetic.png"\r\n'
                 b'Content-Type: image/png\r\n\r\n' + png + b'\r\n--fixture--\r\n')


def imported_images(server):
    return sorted(p.read_bytes() for p in (server.root / 'attachments' / 'objects').glob('*/original'))


def delta(before, after):
    return {key: value - before[key] for key, value in after.items() if value != before[key]}
