#!/usr/bin/env python3
"""Run web/e2e/external-alerts.spec.ts against an isolated synthetic fixture.

Owns one local-auth Helm process with the channel enabled, the loopback
synthetic provider from external-alerts.py and a loopback control port that
lets the spec create an occurrence, choose the provider's behavior and read
the alert link the provider received. The binary must embed a current web
build. Nothing leaves loopback.
"""
from argparse import ArgumentParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import util
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading

HERE = Path(__file__).resolve().parent
spec = util.spec_from_file_location('external_alerts', HERE / 'external-alerts.py')
journey = util.module_from_spec(spec)
spec.loader.exec_module(journey)


def control_server(helm, owner, project):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get('Content-Length') or 0)) or b'{}')
            reply = {}
            if self.path == '/mode':
                helm.provider.mode = body['mode']
            elif self.path == '/occurrence':
                mark = helm.provider.mark()
                item = helm.occurrence(owner, project, [body['recipient']])
                wanted = body.get('wait', 'delivered')
                helm.wait(item, body['recipient'], {wanted})
                reply = {'task_key': item['task']['key'], 'title': item['task']['title']}
                if wanted == 'delivered':
                    reply['link'] = json.loads(helm.provider.since(mark)[-1]['body'])['link']
            data = json.dumps(reply).encode()
            self.send_response(200)
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def main():
    parser = ArgumentParser()
    parser.add_argument('binary', type=Path)
    parser.add_argument('artifacts', type=Path)
    args = parser.parse_args()
    provider = journey.Provider(secrets.token_bytes(32))
    provider.start()
    with TemporaryDirectory(prefix='helm-external-alerts-ui-', dir=os.environ.get('TMPDIR')) as temp:
        helm = journey.Helm(Path(temp), args.binary.resolve(), provider)
        with helm.server(helm.enabled()):
            owner, project = helm.setup()
            control = control_server(helm, owner, project)
            env = dict(os.environ, HELM_E2E_BASE_URL=helm.base, HELM_E2E_ARTIFACT_DIR=str(args.artifacts.resolve()),
                       HELM_E2E_EXTERNAL_ALERTS_CONTROL=f'http://127.0.0.1:{control.server_port}',
                       HELM_E2E_EXTERNAL_ALERTS_PASSWORD=helm.password)
            status = subprocess.run(['npx', 'playwright', 'test', 'e2e/external-alerts.spec.ts'],
                                    cwd=HERE.parent.parent / 'web', env=env).returncode
            control.shutdown()
    provider.stop()
    sys.exit(status)


if __name__ == '__main__':
    main()
