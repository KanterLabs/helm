#!/usr/bin/env python3
"""Hold a Helm deployment until ci.yml has passed for the exact revision.

Failure contract rows P2/P3: docs/GITEA_AUTODEPLOY_FAILURES.md. Proofs:
deploy/security-tests/test_gitea_ci_gate.py. Reads only public repository
status through the Gitea API and needs no token. Writes `current=true` to
$GITHUB_OUTPUT when the revision is green and still the branch tip, or
`current=false` when a newer push has superseded it.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

API = "https://gitea.home.shanekanterman.dev/api/v1/repos/KanterLabs/helm"
REQUIRED = tuple(f"Helm CI / {job} (push)" for job in ("checks", "browser", "race", "container"))
BRANCHES = {"refs/heads/beta": "beta", "refs/heads/main": "main"}
SHA_RE = re.compile(r"[0-9a-f]{40}\Z")


class GateError(Exception):
    pass


def fetch(path):
    request = urllib.request.Request(API + path, headers={"Accept": "application/json",
                                                         "User-Agent": "helm-ci-gate/1"})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return json.loads(response.read(1_048_577))
    except urllib.error.HTTPError as error:
        raise GateError(f"Gitea GET {path} returned HTTP {error.code}") from None
    except (urllib.error.URLError, OSError, ValueError) as error:
        reason = getattr(error, "reason", None) or type(error).__name__
        raise GateError(f"Gitea GET {path} failed: {reason}") from None


def required_states(payload):
    states = {}
    entries = payload.get("statuses") if isinstance(payload, dict) else None
    for status in entries if isinstance(entries, list) else []:
        if isinstance(status, dict) and status.get("context") in REQUIRED:
            states[status["context"]] = status.get("status")
    return states


def wait_for_release(get, sha, ref, *, timeout, poll, monotonic=time.monotonic, sleep=time.sleep):
    if not SHA_RE.fullmatch(sha or "") or ref not in BRANCHES:
        raise GateError("release must be a full SHA pushed to beta or main")
    deadline = monotonic() + timeout

    def patient(path):
        # A transient API error is not a verdict: retry until the deadline.
        while True:
            try:
                return get(path)
            except GateError as error:
                if monotonic() >= deadline:
                    raise GateError(f"{error} (still failing at the deadline)") from None
                print(f"helm-ci-gate: {error}; retrying", file=sys.stderr)
                sleep(poll)

    while True:
        states = required_states(patient(f"/commits/{sha}/status"))
        failed = sorted(c for c, s in states.items() if s in ("failure", "error"))
        if failed:
            raise GateError("CI failed for this revision: " + ", ".join(failed))
        if all(states.get(context) == "success" for context in REQUIRED):
            break
        if monotonic() >= deadline:
            waiting = sorted(c for c in REQUIRED if states.get(c) != "success")
            raise GateError("timed out waiting for CI: " + ", ".join(waiting))
        sleep(poll)
    tip = patient(f"/branches/{BRANCHES[ref]}")
    current = isinstance(tip, dict) and isinstance(tip.get("commit"), dict) and tip["commit"].get("id")
    return current == sha


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--ref", required=True)
    parser.add_argument("--timeout", type=int, default=5400)
    parser.add_argument("--poll", type=int, default=30)
    args = parser.parse_args()
    try:
        current = wait_for_release(fetch, args.sha, args.ref, timeout=args.timeout, poll=args.poll)
    except GateError as error:
        print("helm-ci-gate: " + str(error), file=sys.stderr)
        return 1
    print("CI passed; " + ("revision is the branch tip" if current else "branch advanced, deferring to the newer push"))
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as handle:
            handle.write(f"current={'true' if current else 'false'}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
