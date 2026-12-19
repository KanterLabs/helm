#!/usr/bin/env python3
"""Count direct and proxied CLI requests without recording sensitive data."""

import argparse
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from urllib.parse import urlsplit

IMAGE = b"\x89PNG\r\n\x1a\nsynthetic-upload"
METADATA = {"filename": "proof.png", "id": "synthetic", "content_type": "image/png", "status": "staged",
            "size_bytes": len(IMAGE), "sha256": hashlib.sha256(IMAGE).hexdigest()}


class Listener(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def respond(self):
        self.server.requests += 1
        path = urlsplit(self.path).path
        payload = {"id": "task", "key": "TEST-1", "version": 1}
        if path.endswith("/auth/me"):
            payload = {"kind": "agent", "id": "synthetic"}
        elif path.endswith("/capabilities"):
            payload = {"enabled": True, "max_images_per_update": 4}
        elif self.command == "POST":
            self.rfile.read(int(self.headers["Content-Length"]))
            payload = METADATA
        elif path.endswith("/attachments"):
            payload = {"data": []}
        elif path.endswith("/synthetic"):
            payload = METADATA
        self.send_response(200)
        self.end_headers()
        self.wfile.write(IMAGE if path.endswith("/content") else json.dumps(payload).encode())

    do_GET = do_POST = respond


def exercise(package, root):
    image = root / "proof.png"
    image.write_bytes(IMAGE)
    with ThreadingHTTPServer(("127.0.0.1", 0), Listener) as service, ThreadingHTTPServer(("127.0.0.1", 0), Listener) as proxy:
        threads = []
        for server in (service, proxy):
            server.requests = 0
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            threads.append(thread)
        try:
            address = f"http://127.0.0.1:{proxy.server_port}"
            env = dict(PATH=os.environ["PATH"], HOME=str(root), HELM_URL=f"http://127.0.0.1:{service.server_port}",
                       HELM_TOKEN="private-probe", HELM_CF_ACCESS_CLIENT_ID="test-edge",
                       HELM_CF_ACCESS_CLIENT_SECRET="test-edge-secret", PYTHONDONTWRITEBYTECODE="1",
                       http_proxy=address, HTTP_PROXY=address)
            for args in [("auth-check",), ("attachments", "upload", "--task", "TEST-1", "--image", str(image)),
                         ("attachments", "download", "--task", "TEST-1", "--attachment", "synthetic",
                          "--output", str(root / "copy.png"))]:
                run = subprocess.run([sys.executable, str(package / "scripts/helm.py"), *args],
                                     env=env, capture_output=True, text=True, timeout=12)
                assert run.returncode == 0, (args[0], run.returncode)
            assert (root / "copy.png").read_bytes() == IMAGE
            assert proxy.requests == 0, ("proxy received loopback traffic", proxy.requests)
            assert service.requests == 8
            return dict(identity_upload_download=True, direct_requests=service.requests, proxy_requests=proxy.requests)
        finally:
            for server in (service, proxy):
                server.shutdown()
            for thread in threads:
                thread.join()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package", type=Path, default=Path(__file__).resolve().parents[2] / "skills/helm")
    parser.add_argument("--receipt", type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="helm-loopback-") as folder:
        result = exercise(args.package.resolve(), Path(folder))
    args.receipt.parent.mkdir(parents=True, exist_ok=True)
    args.receipt.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
