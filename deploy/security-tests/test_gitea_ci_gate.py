#!/usr/bin/env python3
"""Isolation proofs for deploy/gitea_ci_gate.py (rows P2 and P3 of
docs/GITEA_AUTODEPLOY_FAILURES.md). Gitea responses and time are simulated."""
import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("gitea_ci_gate", ROOT / "deploy/gitea_ci_gate.py")
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)

SHA = "3" * 40
JOBS = ("checks", "browser", "race", "container")


def statuses(**states):
    return {"statuses": [{"context": f"Helm CI / {job} (push)", "status": states.get(job, "success")}
                         for job in JOBS if states.get(job) != "absent"]
            + [{"context": "Helm deploy / image (push)", "status": "pending"}]}


class FakeGitea:
    def __init__(self, timeline, tip=SHA):
        self.timeline, self.tip, self.paths = list(timeline), tip, []

    def __call__(self, path):
        self.paths.append(path)
        if path.endswith(f"/commits/{SHA}/status"):
            return self.timeline.pop(0) if len(self.timeline) > 1 else self.timeline[0]
        if path.endswith("/branches/beta"):
            return {"name": "beta", "commit": {"id": self.tip}}
        raise gate.GateError("unexpected path " + path)


class Clock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class GateTest(unittest.TestCase):
    def wait(self, fake, timeout=600):
        clock = Clock()
        return gate.wait_for_release(fake, SHA, "refs/heads/beta", timeout=timeout, poll=30,
                                     monotonic=clock.monotonic, sleep=clock.sleep)

    def test_all_required_jobs_green_and_tip_current(self):
        self.assertTrue(self.wait(FakeGitea([statuses()])))

    def test_waits_through_pending_until_green(self):
        fake = FakeGitea([statuses(browser="pending"), statuses(race="pending"), statuses()])
        self.assertTrue(self.wait(fake))

    def test_any_failed_required_job_blocks_the_release(self):  # P2
        for job in JOBS:
            for state in ("failure", "error"):
                with self.subTest(job=job, state=state):
                    with self.assertRaises(gate.GateError):
                        self.wait(FakeGitea([statuses(**{job: state})]))

    def test_missing_or_pending_required_job_times_out(self):  # P2
        for timeline in ([statuses(container="absent")], [statuses(browser="pending")]):
            with self.subTest():
                with self.assertRaises(gate.GateError):
                    self.wait(FakeGitea(timeline), timeout=120)

    def test_transient_api_errors_are_retried_until_the_deadline(self):  # P10
        fake = FakeGitea([statuses(browser="pending"), statuses()])
        calls = {"n": 0}

        def flaky(path):
            calls["n"] += 1
            if calls["n"] in (1, 3):
                raise gate.GateError("Gitea GET " + path + " failed: timed out")
            return fake(path)
        self.assertTrue(self.wait(flaky))

    def test_persistent_api_errors_fail_at_the_deadline(self):  # P10
        def down(path):
            raise gate.GateError("Gitea GET " + path + " returned HTTP 502")
        with self.assertRaises(gate.GateError) as raised:
            self.wait(down, timeout=120)
        self.assertIn("HTTP 502", str(raised.exception))

    def test_advanced_branch_is_superseded_not_deployed(self):  # P3
        self.assertFalse(self.wait(FakeGitea([statuses()], tip="4" * 40)))

    def test_rejects_invalid_inputs(self):
        for sha, ref in (("abc", "refs/heads/beta"), (SHA, "refs/heads/feature"), (SHA, "refs/tags/v1")):
            with self.subTest(sha=sha, ref=ref):
                with self.assertRaises(gate.GateError):
                    gate.wait_for_release(FakeGitea([statuses()]), sha, ref, timeout=60, poll=30)


if __name__ == "__main__":
    unittest.main(verbosity=2)
