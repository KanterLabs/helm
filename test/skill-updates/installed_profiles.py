#!/usr/bin/env python3
"""Exercise a complete Helm package from disposable homes. See FAILURES.md."""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

SOURCE = Path(__file__).resolve().parents[2] / "skills/helm"
GUARD = '''
import os, sys
from pathlib import Path
marker = Path(os.environ["PROBE"])
marker.write_text("armed")
def audit(event, args):
    if event in {"urllib.Request", "socket.connect", "socket.getaddrinfo", "subprocess.Popen"}:
        marker.write_text("attempted")
        raise RuntimeError("network or process creation forbidden")
sys.addaudithook(audit)
'''
WORKER = ("helm_runner.py", "--project", "TEST", "--task", "TEST-1", "--actor", "probe",
          "--next-action", "Verify", "--finish-condition", "Receipt", "--run-seconds", "5",
          "--image", "sha256:" + "0" * 64, "--", "true")
COMMANDS = [
    ("helm.py", "config-check"), ("helm.py", "auth-check"), ("helm.py", "projects"),
    ("helm.py", "attachments", "download", "--task", "TEST-1", "--attachment", "image", "--output", "unused"),
    ("helm.py", "attachments", "upload", "--task", "TEST-1", "--image", "unused.png"),
    WORKER,
]
SECRETS = ("private-test-token", "other-test-token", "private-edge-id", "private-edge-secret")
TOKEN, OTHER, EDGE_ID, EDGE_SECRET = SECRETS


def private_file(path, contents):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(contents))
    path.chmod(0o600)


def exercise(package, root):
    guard = root / "sitecustomize.py"
    guard.write_text(GUARD)
    config = root / ".config/helm/credentials.json"
    marker = root / "probe"
    base = dict(PATH=os.environ["PATH"], HOME=str(root), HELM_STATE_DIR=str(root / "state"),
                PYTHONDONTWRITEBYTECODE="1", CODEX_SESSION_ID="probe")
    count = 0

    def run(args, env, *, ok=False, event=None, offline=True):
        nonlocal count
        settings = {**base, **env}
        if offline:
            settings.update(PYTHONPATH=str(root), PROBE=str(marker))
            marker.unlink(missing_ok=True)
        result = subprocess.run([sys.executable, str(package / "scripts" / args[0]), *args[1:]],
                                cwd=root, env=settings, capture_output=True, text=True, timeout=12,
                                input=json.dumps(dict(event=event, session_id="probe")) if event else None)
        if offline:
            assert marker.read_text() == "armed", (args[:2], "attempted network or process creation")
            count += 1
        output = result.stderr + result.stdout
        assert "Traceback" not in output and all(value not in output for value in (*SECRETS, str(root)))
        assert result.returncode == (0 if ok else 1), (args[:2], result.returncode)
        return result

    def hook(env, event):
        return run(("helm_hook.py",), env, event=event, ok=True)

    fresh = hook({}, "SessionStart")
    assert not fresh.stderr and json.loads(fresh.stdout) == {}
    assert "HELM_URL" in run(COMMANDS[0], {"HELM_TOKEN": TOKEN}).stderr
    warnings = [hook({"HELM_TOKEN": TOKEN}, event) for event in ("SessionStart", "SessionStart", "PostToolUse", "Stop")]
    assert sum(bool(value.stderr) for value in warnings) == 1
    assert all(json.loads(value.stdout) == {} for value in warnings)
    old = "https://old.example.invalid"
    profile = dict(base_url=old, token=TOKEN, cf_access_client_id=EDGE_ID, cf_access_client_secret=EDGE_SECRET)
    for invalid, env in [
        ({}, dict(HELM_TOKEN=TOKEN)),
        ({"token": TOKEN}, dict(HELM_URL=old)),
        (profile, dict(HELM_TOKEN=OTHER)),
        (profile, dict(HELM_CONFIG=str(config), HELM_TOKEN=OTHER)),
        (profile, dict(HELM_CONFIG=str(config), HELM_CF_ACCESS_CLIENT_ID="different-id",
                       HELM_CF_ACCESS_CLIENT_SECRET="different-secret")),
        (dict(base_url=old, token=TOKEN), dict(TC_ROADMAP_CONFIG=str(config),
                                             TC_CF_ACCESS_CLIENT_ID=EDGE_ID, TC_CF_ACCESS_CLIENT_SECRET=EDGE_SECRET)),
        (profile, dict(HELM_URL="https://other.example.invalid")),
        (profile, dict(HELM_URL=old, TC_ROADMAP_URL="https://other.example.invalid")),
        (profile, dict(HELM_CF_ACCESS_CLIENT_ID=EDGE_ID)),
        (profile, dict(HELM_URL=old, HELM_TOKEN=TOKEN, ROADMAP_TOKEN=OTHER)),
        (dict(profile, helm_url="https://other.example.invalid"), {}),
        (dict(profile, base_url="http://other.example.invalid"), {}),
        (dict(profile, base_url="https://ambiguous.example.invalid?"), {}),
        (dict(profile, base_url="https://ambiguous.example.invalid\\host"), {}),
        (dict(profile, base_url="https://ambiguous.example.invalid:0"), {}),
    ]:
        private_file(config, invalid)
        for command in COMMANDS:
            run(command, env)
        hook(env, "PostToolUse")

    config.write_text('{"base_url":"https://one.invalid","base_url":"https://two.invalid","token":"private-test-token"}')
    run(COMMANDS[0], {})
    config.unlink()
    os.mkfifo(config, 0o600)
    run(COMMANDS[0], {})
    config.unlink()
    private_file(config, profile)
    disabled = hook({"HELM_HOOKS_DISABLED": "1"}, "SessionStart")
    assert not disabled.stderr and json.loads(disabled.stdout) == {}
    config.chmod(0o644)
    run(COMMANDS[0], {})
    config.chmod(0o600)
    assert json.loads(run(COMMANDS[0], {}, ok=True).stdout)["origin"] == old
    selected = dict(HELM_CONFIG=str(config), HELM_TOKEN=TOKEN)
    assert json.loads(run(COMMANDS[0], selected, ok=True).stdout)["cloudflare_pair_present"]
    switched = dict(HELM_URL="https://next.example.invalid", HELM_TOKEN=OTHER)
    result = json.loads(run(COMMANDS[0], switched, ok=True).stdout)
    assert result["origin"] == switched["HELM_URL"] and not result["cloudflare_pair_present"]
    legacy = root / ".config/tc-roadmap/credentials.json"
    config.rename(root / "backup")
    private_file(legacy, dict(base_url=old, token=TOKEN))
    result = json.loads(run(COMMANDS[0], dict(TC_ROADMAP_URL=old + "/"), ok=True).stdout)
    assert result["origin"] == old and result["config_source"] == "legacy-file"

    requests = []

    class Identity(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            requests.append((self.path, self.headers.get("Authorization") == "Bearer " + OTHER,
                             bool(self.headers.get("CF-Access-Client-Id") or self.headers.get("CF-Access-Client-Secret"))))
            if len(requests) == 1:
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"kind":"agent","id":"probe"}')
            else:
                self.send_response(307)
                self.send_header("Location", "/forbidden")
                self.end_headers()

    private_file(config, profile)
    with ThreadingHTTPServer(("127.0.0.1", 0), Identity) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            settings = dict(HELM_URL=f"http://127.0.0.1:{server.server_port}", HELM_TOKEN=OTHER)
            assert json.loads(run(COMMANDS[1], settings, ok=True, offline=False).stdout)["ok"]
            run(COMMANDS[1], settings, offline=False)
        finally:
            server.shutdown()
            thread.join()
    assert requests == [("/api/v1/auth/me", True, False)] * 2
    assert json.loads(config.read_text()) == profile
    return dict(offline_invocations=count, attempted_network_or_launch=0, legacy_profile=True,
                selected_file_auth_conflicts_refused=True,
                profile_change_without_edge_credentials=True, read_only_identity=True,
                followed_redirects=0, unconfigured_hook_quiet=True, broken_profile_warnings=1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package", default=SOURCE, type=Path)
    parser.add_argument("--receipt", type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="helm-client-profiles-") as directory:
        result = exercise(args.package.resolve(), Path(directory))
    args.receipt.parent.mkdir(parents=True, exist_ok=True)
    args.receipt.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
