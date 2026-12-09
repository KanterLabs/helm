#!/usr/bin/env python3
"""Verify the reviewed boundary of the Gitea deploy workflow (row P9 of
docs/GITEA_AUTODEPLOY_FAILURES.md). Proofs:
deploy/security-tests/test_gitea_deploy_policy.py.

deploy.yml is the only workflow allowed to read secrets. It must trigger
only on pushes to beta and main, read exactly the registry token in the
publish step and exactly the Coolify token in the gated deploy step, use
pinned reviewed actions on reviewed runners, and never cancel a deploy.
Like the ci.yml policy this accepts only the simple reviewed layout.
"""
import argparse
from pathlib import Path
import re
import sys

TOP_KEYS = ["name", "on", "permissions", "concurrency", "jobs"]
ON = ["push:", "branches: [beta, main]"]
PERMISSIONS = ["contents: read"]
CONCURRENCY = ["group: helm-deploy-${{ gitea.ref }}", "cancel-in-progress: false"]
RUNNERS = {"image": "homelab-heavy", "deploy": "ar-helm-canary-short"}
ACTIONS = {"actions/checkout", "ChristopherHX/gitea-upload-artifact"}
REMOTE = re.compile(r"https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)@[0-9a-f]{40}(?:\s+#[^\n]*)?")
SECRETS = {"HELM_REGISTRY_TOKEN": ("image", "run: ./.gitea/scripts/publish-image.sh"),
           "COOLIFY_API_TOKEN": ("deploy", "run: python3 deploy/coolify_autodeploy.py")}
GATE = "if: ${{ steps.gate.outputs.current == 'true' }}"
FORBIDDEN = [
    (r"\b(?:github|gitea)\.token\b|\b(?:GITHUB|GITEA)_TOKEN\b|ACTIONS_RUNTIME_TOKEN", "reads the Actions token"),
    (r"pull_request|workflow_run|workflow_dispatch|schedule:", "uses another trigger"),
    (r":\s*write\b", "grants write permission"),
    (r"docker\.sock|--privileged|\bsudo\b", "needs a privileged runner path"),
    (r"persist-credentials:\s*true", "persists checkout credentials"),
    (r"<<\s*:|:\s*[&*][A-Za-z_]", "uses YAML anchors or merge keys"),
]
WORKFLOW_FILES = {"ci.yml", "deploy.yml", "README.md"}


class PolicyError(ValueError):
    pass


def blocks(lines, indent):
    result = []
    for line in lines:
        depth = len(line) - len(line.lstrip(" "))
        if depth < indent:
            raise PolicyError(f"unexpected indentation: {line.strip()}")
        if depth == indent:
            match = re.fullmatch(r"([A-Za-z_][A-Za-z0-9_-]*):(?:\s+(.*))?", line.strip())
            if not match:
                raise PolicyError(f"unsupported declaration: {line.strip()}")
            result.append([match.group(1), match.group(2), []])
        elif not result:
            raise PolicyError(f"unexpected indentation: {line.strip()}")
        else:
            result[-1][2].append(line)
    names = [key for key, _, _ in result]
    if len(names) != len(set(names)):
        raise PolicyError(f"duplicate keys: {names}")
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


def check_step(job, step):
    text = "\n".join(step)
    for reference in re.findall(r"uses:\s*(.+)", text):
        match = REMOTE.fullmatch(reference.strip())
        if not match or match.group(1) not in ACTIONS:
            raise PolicyError(f"job {job} uses an unpinned or unreviewed action: {reference.strip()}")
        if match.group(1) == "actions/checkout" and "persist-credentials: false" not in text:
            raise PolicyError(f"job {job} checkout must not persist credentials")
    for name in re.findall(r"\bsecrets\.([A-Za-z0-9_]+)", text):
        if name not in SECRETS:
            raise PolicyError(f"job {job} reads unreviewed secret {name}")
        owner, run = SECRETS[name]
        if job != owner or run not in text:
            raise PolicyError(f"secret {name} is only allowed in its reviewed {owner} step")
        if name == "COOLIFY_API_TOKEN" and GATE not in text:
            raise PolicyError("the Coolify deploy step must wait for the CI gate")


def validate(text):
    if "\t" in text:
        raise PolicyError("tabs are not reviewed YAML")
    lines = [line for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")]
    body = "\n".join(lines)
    for pattern, reason in FORBIDDEN:
        if re.search(pattern, body, re.MULTILINE):
            raise PolicyError(f"deploy workflow {reason}")
    found = re.findall(r"\bsecrets\.([A-Za-z0-9_]+)", body)
    if sorted(found) != sorted(SECRETS):
        raise PolicyError(f"secrets must be exactly {sorted(SECRETS)}, found {found}")
    top = blocks(lines, 0)
    if [key for key, _, _ in top] != TOP_KEYS:
        raise PolicyError(f"top-level keys must be {TOP_KEYS}")
    sections = {key: (value, rest) for key, value, rest in top}
    for key, expected in (("on", ON), ("permissions", PERMISSIONS), ("concurrency", CONCURRENCY)):
        if sections[key][0] or [line.strip() for line in sections[key][1]] != expected:
            raise PolicyError(f"{key} must be exactly {expected}")
    jobs = blocks(sections["jobs"][1], 2)
    names = [key for key, _, _ in jobs]
    if names != list(RUNNERS):
        raise PolicyError(f"jobs must be exactly {list(RUNNERS)}")
    for name, header, job_lines in jobs:
        if header:
            raise PolicyError(f"job {name} must be a plain mapping")
        values = {key: (value, rest) for key, value, rest in blocks(job_lines, 4)}
        if values.get("runs-on", (None,))[0] != RUNNERS[name]:
            raise PolicyError(f"job {name} must run on {RUNNERS[name]}")
        if "steps" not in values:
            raise PolicyError(f"job {name} needs steps")
        for step in steps_of(values["steps"][1]):
            check_step(name, step)
    deploy = "\n".join(jobs[1][2])
    if "needs: image" not in deploy or "run: python3 deploy/gitea_ci_gate.py" not in deploy:
        raise PolicyError("deploy must follow the image job and run the CI gate")
    return names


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
        names = validate(args.workflow.read_text())
    except (OSError, ValueError) as error:
        print(f"[gitea-deploy-policy] {error}", file=sys.stderr)
        return 1
    print(f"gitea_deploy_policy=ok ({len(names)} jobs; push-only, two scoped secrets, pinned, gated)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
