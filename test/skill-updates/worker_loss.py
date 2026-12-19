#!/usr/bin/env python3
"""Verify expiry and token revocation against the controlled Docker worker.

See FAILURES.md. This extends test/deployment-policy/agent_runner_e2e.py with
a live authority change while a detached descendant is producing a canary.
"""

import argparse
import json
from pathlib import Path
import shlex
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "test/e2e"), str(ROOT / "test/deployment-policy")]
from agent_admission_fixture import Fixture
from agent_runner_e2e import Journey, docker
from client_workflow import relay


class WorkerLoss(Journey):
    def call(self, method, path, *args, **kwargs):
        result = super().call(method, path, *args, **kwargs)
        if method == "POST" and path.endswith("/tokens"):
            self.token_id = result["id"]
        return result

    def slow_admission(self, fixture):
        task = self.task("Slow admission")
        with relay(fixture.url) as (url, journal):
            journal.delay_admission = True
            self.env["HELM_URL"] = url
            child, trace = self.launch("delayed-post", task)
            assert journal.committed.wait(6), "POST never committed"
            assert child.wait(12) != 0 and "canary=" not in trace.read_text()
            assert not self.call("GET", "/tasks/" + task["id"]).get("claimed_by"), "launcher stranded a claim"
            return dict(cause="delayed-admission", refused_launch=True, released_after_timeout=True)

    def interrupt(self, fixture, cause):
        task = self.task("Synthetic " + cause)
        child, trace = self.launch(cause, task, hold=True, duration=25)
        _, name = self.live_session(trace)
        if cause == "expired-lease":
            fixture.expire(task)
        else:
            self.call("DELETE", "/tokens/" + self.token_id, status=204)
        start = time.monotonic()
        assert child.wait(8) != 0, "work continued after authority loss"
        elapsed = time.monotonic() - start
        assert elapsed < 4, "worker exceeded its four-second permit"
        assert docker("inspect", name).returncode != 0, "controlled container survived"
        size = trace.stat().st_size
        time.sleep(0.35)
        assert trace.stat().st_size == size, "detached worker continued"
        return dict(cause=cause, stopped_ms=round(1000 * elapsed), permit_ms=4000,
                    container_removed=True, descendant_silent=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True, type=Path)
    parser.add_argument("--image", default="python:3.11-slim")
    parser.add_argument("--receipt", required=True, type=Path)
    args = parser.parse_args()
    local = docker("image", "inspect", "--format", "{{.Id}}", args.image)
    assert local.returncode == 0, "an existing local Python fixture image is required"
    with tempfile.TemporaryDirectory(prefix="helm-worker-loss-") as folder:
        root = Path(folder)
        runner = root / "run-server"
        runner.write_text("#!/bin/sh\nexport HELM_AUTH_MODE=local HELM_AGENT_WORKFLOW_V2=true "
                          "HELM_DEMO_SEED=false HELM_SECURE_COOKIES=false\nexec "
                          + shlex.quote(str(args.binary.resolve())) + "\n")
        runner.chmod(0o700)
        rows = []
        for reason in ("expired-lease", "permission-revoked", "delayed-admission"):
            case = root / reason
            case.mkdir()
            with Fixture(case).server(runner) as fixture:
                journey = WorkerLoss(fixture.url, local.stdout.strip(), case)
                try:
                    rows.append(journey.slow_admission(fixture) if reason == "delayed-admission" else journey.interrupt(fixture, reason))
                finally:
                    journey.close()
    args.receipt.parent.mkdir(parents=True, exist_ok=True)
    args.receipt.write_text(json.dumps(rows, indent=2) + "\n")
    print(json.dumps(rows))


if __name__ == "__main__":
    main()
