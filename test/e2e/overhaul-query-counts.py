#!/usr/bin/env python3
"""Count request-scoped database/sql calls on disposable J19 builds.

The Go overlays live only in scratch. They never see the server's actual
timing run and record no SQL, parameters, request text or credentials.
Failure inventory in overhaul-qualification-FAILURES.md.
"""
import argparse
import importlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
import uuid

W = importlib.import_module('overhaul-qualification-world')
ROOT = W.REPO
PREFIX = 'HELM_DB_CALLS'
COUNTER = """
type helmProbeKey struct{}

func HelmProbe(ctx context.Context) (context.Context, func()) {
    var n atomic.Int64
    return context.WithValue(ctx, helmProbeKey{}, &n), func() { println("HELM_DB_CALLS", n.Load()) }
}

func countHelmCall(ctx context.Context) {
    if n, ok := ctx.Value(helmProbeKey{}).(*atomic.Int64); ok { n.Add(1) }
}
"""
HANDLER = 'func (s *Server) ServeHTTP(w http.ResponseWriter, r *http.Request) {'
TAG = """
    if r.Header.Get("X-Helm-Query-Probe") == "1" {
        probe, finish := sql.HelmProbe(r.Context())
        defer finish()
        r = r.WithContext(probe)
    }
"""


def git(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT, text=True).strip()


def build(folder, rev):
    source = folder / 'src'
    source.mkdir(parents=True)
    # Only committed first-party sources are used. No working tree or
    # toolchain file is changed, and no build overlay survives cleanup.
    archive = folder / 'src.tar'
    subprocess.run(['git', 'archive', '-o', str(archive), rev, 'cmd', 'docs', 'internal',
                    'go.mod', 'go.sum', 'openapi'], check=True, cwd=ROOT)
    with tarfile.open(archive) as tar:
        tar.extractall(source, filter='data')
    goroot = subprocess.check_output(['go', 'env', 'GOROOT'], cwd=source, text=True).strip()
    # Toolchains downloaded as modules are read-only. Work from a private
    # toolchain copy when Go's overlay cannot address that installation.
    cache = subprocess.check_output(['go', 'env', 'GOMODCACHE'], cwd=source, text=True).strip()
    if Path(goroot).is_relative_to(cache):
        private = folder.parent / 'go'
        if not private.exists():
            shutil.copytree(goroot, private, symlinks=True)
        goroot = str(private)
    sql = Path(goroot) / 'src/database/sql/sql.go'
    db = sql.read_text()
    for anchor in ('(db *DB) execDC', '(db *DB) queryDC', '(s *Stmt) ExecContext', '(s *Stmt) QueryContext'):
        db, n = re.subn(r'^func ' + re.escape(anchor) + r'\(ctx\b.*\{$', r'\g<0>\n\tcountHelmCall(ctx)', db, flags=re.M)
        assert n == 1, 'unexpected Go database/sql entry point'
    handler = source / 'internal/httpapi/server_request.go'
    code = handler.read_text()
    assert code.count(HANDLER) == 1 and code.count('import (') == 1
    (folder / 'sql.go').write_text(db + COUNTER)
    (folder / 'request.go').write_text(code.replace('import (', 'import (\n\t"database/sql"').replace(HANDLER, HANDLER + TAG))
    overlay = folder / 'overlay.json'
    overlay.write_text(json.dumps({'Replace': {str(sql): str(folder / 'sql.go'), str(handler): str(folder / 'request.go')}}))
    binary = folder / 'helm-instrumented'
    subprocess.run([str(Path(goroot) / 'bin/go'), 'build', '-buildvcs=false', '-trimpath', '-overlay', str(overlay),
                    '-o', str(binary), './cmd/helm'], cwd=source, check=True, env=dict(os.environ, CGO_ENABLED='0', GOROOT=goroot, GOTOOLCHAIN='local'))
    return binary


def measure(lane, binary, world, candidate):
    labels, sizes = [], {}

    def sample(label, who, method, path, body=None):
        client = world.who(who)
        old = client.opener.addheaders
        client.opener.addheaders = [*old, ('X-Helm-Query-Probe', '1')]
        try:
            response = client.call(method, path, body, patient=False).expect(200, 201)
        finally:
            client.opener.addheaders = old
        labels.append(label)
        if isinstance(response.get('data'), list):
            sizes[label] = len(response['data'])
        return response

    with lane.serve(binary, workflow=candidate, label='probe') as url:
        world.bind(url, 'candidate' if candidate else 'baseline')
        review = None
        for index in range(3):
            for count in (1, 100):
                sample(f'board_{count}', 'owner', 'GET', f'/projects/QUAL/tasks?summary=board&limit={count}')
            for count in (1, 50):
                page = sample(f'review_{count}', 'reviewer', 'GET', f'/my-work?view=review&limit={count}')
                sample(f'bell_{count}', 'reviewer', 'GET', f'/notifications?unread=true&limit={count}')
                if count == 50:
                    ids = [item['id'] for item in page['data']]
                    assert review is None or ids == review
                    review = ids
            task = world.ids['cards'][index]
            sample('comment', 'owner', 'POST', f'/tasks/{task}/comments', {'body': 'Synthetic query check'})
            who = world.pool[index]
            eligible = sample('eligibility', who, 'GET', '/projects/QUAL/agent-work/eligibility')['data']['tasks']
            session = W.SECRETS.add(str(uuid.uuid4()))
            item = sample('admission', who, 'POST', '/projects/QUAL/agent-work/admit',
                          {'task_key': eligible[0]['key'], 'session_id': session, 'next_action': 'Check evidence',
                           'finish_condition': 'Checks passed'})['data']
            task = item['task']
            world.who(who).call('POST', f"/tasks/{task['id']}/complete", {'comment': 'Synthetic complete'},
                                session=session, version=task['version'], fence=W.SECRETS.add(item['fence'])).expect(200)
    calls = [int(n) for n in re.findall(r'^' + PREFIX + r' (\d+)$', (lane.logs / 'probe.log').read_text(), re.M)]
    assert len(calls) == len(labels) and min(calls) > 0, 'missing or extra request measurement'
    result = {}
    for label, count in zip(labels, calls):
        result.setdefault(label, []).append(count)
    for name, large in [('board', 100), ('review', 50), ('bell', 50)]:
        small, full = f'{name}_1', f'{name}_{large}'
        assert sizes[small] == 1 and sizes[full] > 1, 'empty or trivial page'
        if candidate:
            # An extra bounded relationship lookup is legitimate on a mixed page.
            assert max(result[full]) <= max(result[small]) + 3, f'{name} scales with page size'
    return review, {'calls': result, 'rows': sizes, 'probe_sha256': W.sha256_file(binary)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline', default='e36fc3b51a11d7ef6519251cefe3c20e6de5d68c')
    parser.add_argument('--candidate', default='HEAD')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if not __debug__ or args.output.exists():
        parser.error('use assertions and a fresh output path')
    os.umask(0o077)
    revisions = {name: git('rev-parse', '--verify', '--end-of-options', rev + '^{commit}')
                 for name, rev in [('baseline', args.baseline), ('candidate', args.candidate)]}
    out = {'revisions': revisions, 'unit': 'database/sql queries and executions carrying the HTTP request context',
           'excludes': ['background work', 'transaction control', 'driver-internal operations']}
    with tempfile.TemporaryDirectory(prefix='helm-query-probe-') as tmp:
        scratch = Path(tmp)
        binaries = {name: build(scratch / name, sha) for name, sha in revisions.items()}
        seed = W.Lane(scratch / 'seed').create()
        world = W.World()
        with seed.serve(binaries['baseline'], label='seed') as url:
            world.populate(url, 'baseline', tasks=400, review_page=True)
            world.agent_pool(3)
        pages = {}
        for name, binary in binaries.items():
            lane = W.Lane(scratch / ('copy-' + name))
            shutil.copytree(seed.root, lane.root)
            assert W.sha256_file(lane.db) == W.sha256_file(seed.db)
            pages[name], out[name] = measure(lane, binary, world, name == 'candidate')
        assert pages['candidate'] == pages['baseline'] and world.ids['second'] in pages['candidate']
        out['passed'] = True
        clean = scratch / 'receipt'
        clean.mkdir()
        (clean / 'counts.json').write_text(json.dumps(out, indent=2) + '\n')
        assert not W.SECRETS.leaks(clean), 'private material in counts'
        args.output.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(clean / 'counts.json', args.output)
    print('Query counts verified')


if __name__ == '__main__':
    main()
