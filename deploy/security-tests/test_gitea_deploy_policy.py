#!/usr/bin/env python3
"""Proofs for deploy/test-gitea-deploy-policy.py (row P9 of
docs/GITEA_AUTODEPLOY_FAILURES.md): the reviewed deploy.yml passes and every
widening mutation of it is rejected."""
import importlib.util
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("deploy_policy", ROOT / "deploy/test-gitea-deploy-policy.py")
policy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(policy)
WORKFLOW = (ROOT / ".gitea/workflows/deploy.yml").read_text()
CHECKOUT = "https://github.com/actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1"


class DeployPolicyTest(unittest.TestCase):
    def assert_rejected(self, text):
        with self.assertRaises(policy.PolicyError):
            policy.validate(text)

    def test_reviewed_workflow_passes(self):
        self.assertEqual(policy.validate(WORKFLOW), ["image", "deploy"])

    def test_widened_triggers_are_rejected(self):
        for old, new in (("    branches: [beta, main]", "    branches: [beta, main, feature]"),
                         ("on:\n  push:", "on:\n  pull_request:\n  push:"),
                         ("on:\n  push:", "on:\n  workflow_dispatch:\n  push:"),
                         ("on:\n  push:", "on:\n  pull_request_target:\n  push:")):
            with self.subTest(new=new):
                self.assert_rejected(WORKFLOW.replace(old, new, 1))

    def test_extra_or_moved_secrets_are_rejected(self):
        self.assert_rejected(WORKFLOW.replace(
            "HELM_CI_REVISION: ${{ gitea.sha }}\n        run: ./.gitea/scripts/build-image.sh",
            "HELM_CI_REVISION: ${{ gitea.sha }}\n          LEAK: ${{ secrets.COOLIFY_API_TOKEN }}\n        run: ./.gitea/scripts/build-image.sh"))
        self.assert_rejected(WORKFLOW.replace("secrets.HELM_REGISTRY_TOKEN", "secrets.OTHER_TOKEN"))
        self.assert_rejected(WORKFLOW + "      - run: echo ${{ gitea.token }}\n")

    def test_unpinned_or_unreviewed_actions_are_rejected(self):
        self.assert_rejected(WORKFLOW.replace(CHECKOUT, "https://github.com/actions/checkout@v4", 1))
        self.assert_rejected(WORKFLOW.replace(CHECKOUT, "https://github.com/evil/checkout@" + "a" * 40, 1))
        self.assert_rejected(WORKFLOW.replace("persist-credentials: false", "persist-credentials: true", 1))

    def test_runner_privilege_and_cancellation_changes_are_rejected(self):
        for old, new in (("runs-on: ar-helm-canary-short", "runs-on: homelab"),
                         ("runs-on: homelab-heavy", "runs-on: windows-server"),
                         ("cancel-in-progress: false", "cancel-in-progress: true"),
                         ("permissions:\n  contents: read", "permissions:\n  contents: write"),
                         ("run: python3 deploy/coolify_autodeploy.py", "run: sudo python3 deploy/coolify_autodeploy.py"),
                         ("run: ./.gitea/scripts/build-image.sh", "run: docker run --privileged x")):
            with self.subTest(new=new):
                self.assert_rejected(WORKFLOW.replace(old, new, 1))

    def test_deploy_must_wait_for_the_gate(self):
        self.assert_rejected(WORKFLOW.replace("if: ${{ steps.gate.outputs.current == 'true' }}\n        env:", "env:", 1))

    def test_unexpected_workflow_files_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            for name in ("ci.yml", "deploy.yml", "README.md"):
                (directory / name).write_text("x")
            policy.check_directory(directory)
            (directory / "release.yml").write_text("x")
            with self.assertRaises(policy.PolicyError):
                policy.check_directory(directory)


if __name__ == "__main__":
    unittest.main(verbosity=2)
