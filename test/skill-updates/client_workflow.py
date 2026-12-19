#!/usr/bin/env python3
"""Installed CLI, replay, hook and priority journeys. See FAILURES.md."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
from urllib import error, request
import uuid

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "test/e2e"))
from agent_admission_fixture import Fixture


class Journal:
    """Keep only transient request metadata. Never write a request log."""

    def __init__(self):
        self.paths = []
        self.handoffs = []
        self.creates = []
        self.bound = []
        self.edge = 0
        self.delay_admission = False
        self.committed = threading.Event()
        self.killed = threading.Event()


@contextmanager
def relay(target):
    journal = Journal()

    class Relay(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def forward(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", "0"))) or None
            headers = {key: val for key, val in self.headers.items() if key.lower() != "host"}
            req = request.Request(target + self.path, body, headers, method=self.command)
            journal.paths.append(self.path)
            if journal.edge:
                self.send_response(journal.edge)
                self.send_header("Retry-After", "0")
                self.end_headers()
                self.wfile.write(b"<html>Test gateway</html>")
                return
            session = bool(self.headers.get("X-Helm-Agent-Session")) and not journal.delay_admission
            if not journal.delay_admission:
                assert session == bool(self.headers.get("X-Helm-Agent-Fence"))
            if self.command == "GET":
                assert not session
            if self.command != "GET" and self.path.startswith("/api/v1/tasks/"):
                journal.bound.append(session)
            try:
                result = request.build_opener(request.ProxyHandler({})).open(req, timeout=5)
            except error.HTTPError as exc:
                result = exc
            with result:
                payload = result.read()
                if journal.delay_admission and self.path.endswith("/admit") and self.command == "POST":
                    assert result.status == 200
                    journal.committed.set()
                    journal.killed.wait(12)
                    return
                if self.path.endswith("/tasks") and self.command == "POST":
                    journal.creates.append((self.headers["Idempotency-Key"], body, result.status))
                    if result.status == 201 and sum(row[2] == 201 for row in journal.creates) == 1:
                        self.close_connection = True  # discard the committed receipt
                        return
                if self.path.endswith("/handoff"):
                    journal.handoffs.append((self.headers["Idempotency-Key"], body, result.status))
                    if result.status == 200 and not journal.committed.is_set():
                        journal.committed.set()
                        journal.killed.wait(12)
                        return
                self.send_response_only(result.status)
                self.send_header("Date", result.headers["Date"])
                if "Retry-After" in result.headers:
                    self.send_header("Retry-After", result.headers["Retry-After"])
                self.end_headers()
                self.wfile.write(payload)

        do_GET = do_POST = do_PATCH = do_DELETE = forward

    with ThreadingHTTPServer(("127.0.0.1", 0), Relay) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", journal
        finally:
            journal.killed.set()
            server.shutdown()
            thread.join()


class Client:
    def __init__(self, package, root, url, token):
        self.cli = package / "scripts/helm.py"
        self.hook = package / "scripts/helm_hook.py"
        self.env = dict(HOME=str(root), PATH=os.environ["PATH"], HELM_URL=url, HELM_TOKEN=token,
                        HELM_STATE_DIR=str(root / "state"), PYTHONDONTWRITEBYTECODE="1",
                        CODEX_SESSION_ID="primary", HELM_HEARTBEAT_INTERVAL_SECONDS="0")

    def invoke(self, *args, session="primary", fails=False, event=None, hook_data=None, **settings):
        env = {**self.env, "CODEX_SESSION_ID": session, **settings}
        value = subprocess.run([sys.executable, str(self.hook if event else self.cli), *args], env=env,
                               text=True, capture_output=True, timeout=20,
                               input=json.dumps({"event": event, "session_id": session, "tool_use_id": str(uuid.uuid4()), **(hook_data or {})})
                               if event else None)
        assert env["HELM_TOKEN"] not in value.stdout + value.stderr
        assert "fence" not in value.stdout
        assert value.returncode == int(fails), (event or args[0], value.returncode, value.stderr[:160])
        if fails:
            return json.loads(value.stderr.splitlines()[-1])["error"]
        return json.loads(value.stdout)


def start(client, project):
    return client.invoke("start", "--project", project["key"], "--title", "Fixture service",
                         "--goal", "Synthetic receipt", "--step", "Confirm health")["task"]


def near_expiry(fixture, task):
    with closing(sqlite3.connect(fixture.db_path)) as db, db:
        assert db.execute("""UPDATE tasks SET claim_expires_at=strftime('%Y-%m-%dT%H:%M:%fZ','now','+5 minutes')
                             WHERE id=?""", (task["id"],)).rowcount == 1


def remaining(task):
    expires = datetime.fromisoformat(task["claim_expires_at"].replace("Z", "+00:00"))
    return (expires - datetime.now(timezone.utc)).total_seconds()


def exercise(fixture, package, root, current):
    project = fixture.project("CLI")
    agent = fixture.agent("CLI fixture", [project])
    token = fixture.token(agent, [project])
    with relay(fixture.url) as (url, log):
        client = Client(package, root, url, token)
        run = client.invoke
        assert run("auth-check")["ok"]
        task = start(client, project)
        key = task["key"]
        assert 1750 < remaining(task) <= 1801
        handoff = ("progress", "--task", key, "--state", "handoff", "--message", "Fixture ready",
                   "--next", "Inspect the synthetic receipt", "--operation-id", str(uuid.uuid4()))
        if not current:
            run(*handoff, "--intent", "continuation", fails=True)
            report = run(*handoff)
            assert report["task"]["claimed_by"] and report["release_required"]
            assert "release" in report["next_action"]
            assert not run("release", "--task", key)["task"].get("claimed_by")
            assert key not in json.dumps(run(event="SessionStart"))
            assert not log.handoffs
            return dict(legacy_progress_held_claim=True, explicit_release=True, unsupported_intent_refused=True)

        def read():
            return fixture.call("GET", "/tasks/" + key).expect(200)

        def history():
            return len(fixture.snapshot(project)["task_agent_work_history"])

        reference = fixture.task(project, "Cross-task control")
        run("comment", "--task", key, "--message", "Bound comment")
        run("comment", "--task", reference["key"], "--message", "Unbound control")
        fixture.task_action(reference, "complete", {"comment": "Prerequisite satisfied"}).expect(200)
        run("dependencies", "add", "--task", key, "--prerequisite", reference["key"])
        run("dependencies", "remove", "--task", key, "--prerequisite", reference["key"])
        assert log.bound == [True, False, True, True]
        progress = run("progress", "--task", key, "--state", "working", "--message", "Synthetic checkpoint")
        before = len(log.paths)
        for env in (dict(HELM_URL=fixture.url), dict(HELM_TOKEN=fixture.token(agent, [project]))):
            assert key not in json.dumps(run(event="SessionStart", **env))
            assert not run(event="Stop", **env)
            run(event="PostToolUse", **env)
        assert len(log.paths) == before
        for status in (503, 403, 404):
            log.edge = status
            recovered_context = run(event="SessionStart")["hookSpecificOutput"]["additionalContext"]
            assert key in recovered_context and "unverified" in recovered_context.lower()
            run(event="PostToolUse")
        log.edge = 0
        assert key in json.dumps(run(event="SessionStart"))
        run(event="PostToolUse", hook_data={"tool_use_id": "seen-event"})
        near_expiry(fixture, task)
        old, old_history = read(), history()
        run("heartbeat", "--task", key, "--operation-id", progress["operation_id"])
        run(event="PreCompact")
        run(event="SessionStart")
        run(event="PostToolUse", hook_data={"tool_use_id": "seen-event"})
        run(event="PostToolUse", hook_data={"timestamp": "2000-01-01T00:00:00Z"})
        run(event="PostToolUse", hook_data={"is_replay": True})
        assert read()["version"] == old["version"] and read()["claim_expires_at"] == old["claim_expires_at"]
        assert history() == old_history
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda _: run(event="PostToolUse"), range(2)))
        assert sum(path.endswith("/renew") for path in log.paths) == 1
        assert 1750 < remaining(read()) <= 1801 and read()["version"] == old["version"] + 1
        assert history() == old_history
        run("progress", "--task", key, "--state", "verifying", "--message", "Synthetic check passed")

        # A generated operation is unavailable to the caller if the process
        # dies before stdout. Recovery must reuse the private pending key.
        handoff = handoff[:-2]
        child = subprocess.Popen([sys.executable, str(client.cli), *handoff], env=client.env,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            assert log.committed.wait(8), "new handoff did not commit"
        finally:
            child.kill()
            child.wait(5)
            log.killed.set()
        assert not read().get("claimed_by")
        count = history()
        assert not run(event="Stop")
        recovered = run(*handoff)
        assert not recovered["release_required"] and recovered["intent"] == "review"
        successes = [entry for entry in log.handoffs if entry[2] == 200]
        assert len(successes) == 2 and all(entry[2] in {200, 429, 503} for entry in log.handoffs)
        assert all(entry[:2] == successes[0][:2] for entry in log.handoffs)
        assert history() == count, (history(), count)
        assert not run(event="Stop")
        assert key not in json.dumps(run(event="SessionStart"))
        stale = run("comment", "--task", key, "--message", "Obsolete session", fails=True)
        assert stale["status"] in {403, 409}
        run("resume", "--task", key, "--next-action", "Verify again", session="second", fails=True)

        second = run("start", "--project", "CLI", "--title", "Continue fixture", "--goal", "Checks pass",
                     "--next-action", "Check the next receipt")["task"]
        continuation = run("progress", "--task", second["key"], "--state", "handoff", "--intent", "continuation",
                           "--message", "Another session needed", "--next", "Inspect the backup")
        assert not continuation["task"].get("claimed_by")
        resume = run("resume", "--task", second["key"], session="second")
        assert resume["next_action"] == "Inspect the backup"
        assert resume["finish_condition"] == "Checks pass"
        run("progress", "--task", second["key"], "--state", "waiting", "--message", "Which backup?",
            "--next", "Read reply", session="second")
        near_expiry(fixture, second)
        size = len(log.paths)
        run(event="PostToolUse", session="second")
        assert not run(event="Stop", session="second")
        assert len(log.paths) == size
        incident = fixture.project("URG")
        urgent = Client(package, root, url, fixture.token(fixture.agent("Urgent fixture", [incident]), [incident]))
        fixture.task(incident, "Minor issue", priority="low", column_id=fixture.column(incident, "ready"))
        selection = urgent.invoke("select-next", "--project", "URG")
        assert selection["capacity"]["free_slots"] == 5
        urgent_start = ("start", "--project", "URG", "--title", "Immediate incident", "--goal", "Resolved",
                        "--step", "Validate", "--priority", "urgent")
        rejected = urgent.invoke(*urgent_start, fails=True)
        assert rejected["details"]["task_keys"]
        started = urgent.invoke(*urgent_start, "--priority-reason", "Service unavailable")
        assert started["task"]["priority"] == "urgent"
        urgent.invoke("progress", "--task", started["task"]["key"], "--state", "working", "--message", "Verify expiry")
        fixture.expire(started["task"])
        size = sum(path.endswith("/renew") for path in log.paths)
        urgent.invoke(event="PostToolUse")
        assert sum(path.endswith("/renew") for path in log.paths) == size
        before = run("notifications", "preferences")["preferences"]
        muted = run("notifications", "preferences", "--work-requests", "false")["preferences"]
        assert before["work_requests"] is True and muted["work_requests"] is False
        for field in ("assignments", "blockers", "mentions", "state_changes"):
            assert before[field] == muted[field]
        draft = ("backlog", "--project", "CLI", "--goal", "Isolated replay",
                 "--operation-id", str(uuid.uuid4()), "--title")
        # Start with an unused actor budget. A 429 from the earlier lease
        # exercises would otherwise consume a retry before the lost reply.
        writer = Client(package, root, url, fixture.token(fixture.agent("Draft fixture", [project]), [project]))
        created = writer.invoke(*draft, "Original draft")
        assert len(log.creates) == 2 and log.creates[0] == log.creates[1] and log.creates[0][2] == 201
        assert writer.invoke(*draft, "Changed draft", fails=True)["status"] == 409
        assert writer.invoke(*draft, "Original draft")["task"]["id"] == created["task"]["id"]
        assert sum("draft" in row["title"] for row in fixture.snapshot(project)["tasks"]) == 1
        log.creates.clear()
        bug = writer.invoke("bug", "report", "--project", "CLI", "--title", "Bug receipt", "--actual-behavior", "Test fixture")
        assert bug["task"]["kind"] == "bug" and len(log.creates) == 2
        assert log.creates[0] == log.creates[1] and log.creates[0][2] == 201
        over = fixture.project("FULL")
        update = dict(active_task_limit=15, capacity_reason="Synthetic surge")
        high = fixture.call("PATCH", "/projects/FULL", update, version=over["version"]).expect(200)
        active = fixture.column(over, "active")
        for index in range(15):
            fixture.task(over, f"Existing {index}", column_id=active)
        fixture.call("PATCH", "/projects/FULL", dict(update, active_task_limit=5),
                     version=high["version"]).expect(200)
        full = Client(package, root, url, fixture.token(fixture.agent("Full board", [over]), [over]))
        selected = full.invoke("select-next", "--project", "FULL")
        refusal = full.invoke("start", "--project", "FULL", "--title", "Overflow", "--goal", "Capture",
                              "--step", "Record", "--priority", "urgent", "--priority-reason", "Surge", fails=True)
        for counts in (selected["capacity"], refusal["details"]):
            assert (counts["active_count"], counts["limit"], counts["free_slots"], counts["exits_needed"]) == (15, 5, 0, 11)
            assert counts["next_action"]
        return dict(default_lease_seconds=1800, renewals=1, heartbeat_changed_version=False,
                    replayed_tool_rejected=True, over_limit={"active": 15, "limit": 5, "free": 0, "exits": 11},
                    dropped_bug_reply_handled=True, task_only_bindings=True, obsolete_session_http=stale["status"],
                    dropped_create_reply_handled=True, changed_create_rejected=True, preference_isolated=True,
                    waiting_quiet=True, profile_switch_requests=0, killed_after_commit=True,
                    identical_handoff_responses=len(successes), continuation_resumed=True, outage_context_preserved=True,
                    stale_authority_did_not_renew=True, urgent_reason_recorded=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--candidate", type=Path)
    parser.add_argument("--package", type=Path, default=ROOT / "skills/helm")
    parser.add_argument("--receipt", type=Path, required=True)
    args = parser.parse_args()
    results = {}
    for label, binary in (("baseline", args.baseline), ("candidate", args.candidate)):
        if not binary:
            continue
        with tempfile.TemporaryDirectory(prefix="helm-workflow-") as directory:
            root = Path(directory)
            enabled = label == "candidate"
            with Fixture(root).server(binary.resolve(), workflow=enabled, priority=enabled, capacity=enabled) as fixture:
                results[label] = exercise(fixture, args.package.resolve(), root, label == "candidate")
    args.receipt.parent.mkdir(parents=True, exist_ok=True)
    args.receipt.write_text(json.dumps(results, indent=2) + "\n")
    print(json.dumps(results))


if __name__ == "__main__":
    main()
