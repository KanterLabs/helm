#!/usr/bin/env python3
"""Verify the reviewed `deploy` job at the end of .gitea/workflows/ci.yml
(rows P1, P2, P6-P9 and P11 of docs/GITEA_AUTODEPLOY_FAILURES.md). Proofs:
deploy/security-tests/test_gitea_deploy_policy.py.

`deploy` is the only job in any workflow allowed to read secrets. It must run
only for pushes to beta or main, only after every CI job, on the reviewed
runner, with pinned reviewed actions; it must deploy the exact image archive
that `container` built, read the registry token only in the publish step and
the Coolify token only in the gated deploy step. test-gitea-ci-policy.py
removes this job with split_deploy() and keeps every other job secret-free.
Like that policy, this accepts only the simple reviewed layout.
"""
import argparse
from pathlib import Path
import re
import sys

HEADER = "  deploy:"
CONDITION = ("${{ gitea.event_name == 'push' && ((gitea.ref == 'refs/heads/beta' && "
             "vars.HELM_BETA_DEPLOY_PAUSED != 'true') || (gitea.ref == 'refs/heads/main' && "
             "vars.HELM_PRODUCTION_DEPLOY_PAUSED != 'true')) }}")
NEEDS = "[checks, browser, race, container]"
RUNNER = "homelab-heavy"
JOB_KEYS = ["if", "needs", "runs-on", "timeout-minutes", "steps"]
ACTIONS = {"actions/checkout", "ChristopherHX/gitea-download-artifact", "ChristopherHX/gitea-upload-artifact"}
REMOTE = re.compile(r"https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)@[0-9a-f]{40}(?:\s+#[^\n]*)?")
# The reviewed order of the steps that matter, identified by their command.
ORDER = ["run: ./.gitea/scripts/load-image.sh", "run: ./.gitea/scripts/publish-image.sh",
         "run: python3 deploy/gitea_ci_gate.py", "run: python3 deploy/coolify_autodeploy.py"]
SECRETS = {"HELM_REGISTRY_TOKEN": ORDER[1], "COOLIFY_API_TOKEN": ORDER[3]}
GATE = "if: ${{ steps.gate.outputs.current == 'true' }}"
FORBIDDEN = [
    (r"\b(?:github|gitea)\.token\b|\b(?:GITHUB|GITEA)_TOKEN\b|ACTIONS_RUNTIME_TOKEN", "reads the Actions token"),
    (r"build-image\.sh", "rebuilds instead of deploying the tested artifact"),
    (r":\s*write\b", "grants write permission"),
    (r"docker\.sock|--privileged|\bsudo\b", "needs a privileged runner path"),
    (r"persist-credentials:\s*true", "persists checkout credentials"),
    (r"<<\s*:|:\s*[&*][A-Za-z_]", "uses YAML anchors or merge keys"),
]
WORKFLOW_FILES = {"ci.yml", "README.md"}


class PolicyError(ValueError):
    pass


def split_deploy(lines):
    """Return (lines before the deploy job, deploy job lines); the deploy job
    must be the last job. `lines` are workflow lines without comments."""
    if HEADER not in lines:
        raise PolicyError("ci.yml must end with the reviewed deploy job")
    index = lines.index(HEADER)
    job = lines[index:]
    if any(re.fullmatch(r"  [A-Za-z_][A-Za-z0-9_-]*:.*", line) for line in job[1:]):
        raise PolicyError("the deploy job must be the last job")
    return lines[:index], job


def keyed(lines, indent):
    result = []
    for line in lines:
        depth = len(line) - len(line.lstrip(" "))
        if depth == indent:
            match = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_-]*):(?:\s+(.*))?", line.strip())
            if not match:
                raise PolicyError(f"unsupported declaration: {line.strip()}")
            result.append([match.group(1), match.group(2), []])
        elif depth < indent or not result:
            raise PolicyError(f"unexpected indentation: {line.strip()}")
        else:
            result[-1][2].append(line)
    return result


def steps_of(lines):
    steps = []
    for line in lines:
        if line.startswith("      - "):
            steps.append([line])
        elif not steps or not line.startswith("        "):
            raise PolicyError(f"unsupported step layout: {line.strip()}")
        else:
            steps[-1].append(line)
    return steps


def validate_job(job):
    body = "\n".join(job)
    for pattern, reason in FORBIDDEN:
        if re.search(pattern, body, re.MULTILINE):
            raise PolicyError(f"deploy job {reason}")
    found = sorted(re.findall(r"\bsecrets\.([A-Za-z0-9_]+)", body))
    if found != sorted(SECRETS):
        raise PolicyError(f"deploy secrets must be exactly {sorted(SECRETS)}, found {found}")
    if job[0] != HEADER:
        raise PolicyError("deploy job header changed")
    values = keyed(job[1:], 4)
    if [key for key, _, _ in values] != JOB_KEYS:
        raise PolicyError(f"deploy job keys must be exactly {JOB_KEYS}")
    values = {key: (value, rest) for key, value, rest in values}
    if values["if"] != (CONDITION, []):
        raise PolicyError("deploy must run only for unpaused pushes to beta or main")
    if values["needs"] != (NEEDS, []):
        raise PolicyError(f"deploy must need exactly {NEEDS}")
    if values["runs-on"] != (RUNNER, []):
        raise PolicyError(f"deploy must run on {RUNNER}")
    seen = []
    for step in steps_of(values["steps"][1]):
        text = "\n".join(step)
        for reference in re.findall(r"uses:\s*(.+)", text):
            match = REMOTE.fullmatch(reference.strip())
            if not match or match.group(1) not in ACTIONS:
                raise PolicyError(f"deploy uses an unpinned or unreviewed action: {reference.strip()}")
            if match.group(1) == "actions/checkout" and "persist-credentials: false" not in text:
                raise PolicyError("deploy checkout must not persist credentials")
        command = next((c for c in ORDER if c in text), None)
        if command:
            seen.append(command)
        for name in re.findall(r"\bsecrets\.([A-Za-z0-9_]+)", text):
            if SECRETS[name] != command:
                raise PolicyError(f"secret {name} is only allowed in its reviewed step")
        if command == ORDER[3] and GATE not in text:
            raise PolicyError("the Coolify deploy step must wait for the gate")
    if seen != ORDER:
        raise PolicyError(f"deploy steps must run in the reviewed order {ORDER}")
    return "deploy"


def validate_workflow(text):
    if "\t" in text:
        raise PolicyError("tabs are not reviewed YAML")
    lines = [line for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")]
    _, job = split_deploy(lines)
    return validate_job(job)


def check_directory(directory):
    present = {path.name for path in Path(directory).iterdir()}
    if present != WORKFLOW_FILES:
        raise PolicyError(f".gitea/workflows must contain exactly {sorted(WORKFLOW_FILES)}, found {sorted(present)}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workflow", type=Path)
    args = parser.parse_args()
    try:
        check_directory(args.workflow.parent)
        validate_workflow(args.workflow.read_text())
    except (OSError, ValueError) as error:
        print(f"[gitea-deploy-policy] {error}", file=sys.stderr)
        return 1
    print("gitea_deploy_policy=ok (push-only, after all CI jobs, tested artifact, two scoped secrets, gated)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
