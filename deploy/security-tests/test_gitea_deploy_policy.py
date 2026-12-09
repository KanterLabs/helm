#!/usr/bin/env python3
"""Proofs for deploy/test-gitea-deploy-policy.py and its use by
deploy/test-gitea-ci-policy.py (rows P1, P2, P7, P9 and P11 of
docs/GITEA_AUTODEPLOY_FAILURES.md): the reviewed ci.yml passes, every
widening of its `deploy` job is rejected, and no other job may read a
secret."""
import importlib.util
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


deploy_policy = load("deploy_policy", "deploy/test-gitea-deploy-policy.py")
ci_policy = load("ci_policy", "deploy/test-gitea-ci-policy.py")
WORKFLOW = (ROOT / ".gitea/workflows/ci.yml").read_text()
CHECKOUT = "https://github.com/actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1"
DEPLOY_STEP = "run: python3 deploy/coolify_autodeploy.py"


def deploy_section(text):
    return text[text.index("\n  deploy:\n"):]


def mutate_deploy(old, new):
    head, tail = WORKFLOW[:WORKFLOW.index("\n  deploy:\n")], deploy_section(WORKFLOW)
    assert old in tail, old
    return head + tail.replace(old, new, 1)


class DeployPolicyTest(unittest.TestCase):
    def assert_rejected(self, text):
        with self.assertRaises((deploy_policy.PolicyError, ci_policy.PolicyError)):
            ci_policy.validate(text)

    def test_reviewed_workflow_passes_both_policies(self):
        self.assertEqual(sorted(ci_policy.validate(WORKFLOW)), ["browser", "checks", "container", "race"])
        self.assertEqual(deploy_policy.validate_workflow(WORKFLOW), "deploy")

    def test_deploy_job_is_required_and_last(self):  # P9
        self.assert_rejected(WORKFLOW[:WORKFLOW.index("\n  deploy:\n") + 1])

    def test_condition_must_stay_push_only_and_pausable(self):  # P1, P7
        for old, new in (("gitea.event_name == 'push' && ", ""),
                         ("vars.HELM_PRODUCTION_DEPLOY_PAUSED != 'true'", "true"),
                         ("refs/heads/main'", "refs/heads/feature'")):
            with self.subTest(new=new):
                self.assert_rejected(mutate_deploy(old, new))

    def test_deploy_must_follow_every_ci_job(self):  # P2, P11
        for needs in ("needs: [checks, browser, container]", "needs: [checks]", "needs: container"):
            with self.subTest(needs=needs):
                self.assert_rejected(mutate_deploy("needs: [checks, browser, race, container]", needs))

    def test_extra_or_moved_secrets_are_rejected(self):  # P8, P9
        self.assert_rejected(mutate_deploy(
            "HELM_CI_REVISION: ${{ gitea.sha }}\n        run: ./.gitea/scripts/load-image.sh",
            "HELM_CI_REVISION: ${{ gitea.sha }}\n          LEAK: ${{ secrets.COOLIFY_API_TOKEN }}\n        run: ./.gitea/scripts/load-image.sh"))
        self.assert_rejected(mutate_deploy("secrets.HELM_REGISTRY_TOKEN", "secrets.OTHER_TOKEN"))
        self.assert_rejected(WORKFLOW + "      - run: echo ${{ gitea.token }}\n")

    def test_secrets_stay_out_of_every_other_job(self):  # P9
        text = WORKFLOW.replace("HELM_CI_REVISION: ${{ gitea.sha }}\n        run: ./.gitea/scripts/build-image.sh",
                                "HELM_CI_REVISION: ${{ gitea.sha }}\n          LEAK: ${{ secrets.COOLIFY_API_TOKEN }}\n        run: ./.gitea/scripts/build-image.sh", 1)
        self.assertNotEqual(text, WORKFLOW)
        self.assert_rejected(text)

    def test_unpinned_or_unreviewed_actions_are_rejected(self):  # P9
        self.assert_rejected(mutate_deploy(CHECKOUT, "https://github.com/actions/checkout@v4"))
        self.assert_rejected(mutate_deploy(CHECKOUT, "https://github.com/evil/checkout@" + "a" * 40))
        self.assert_rejected(mutate_deploy("persist-credentials: false", "persist-credentials: true"))

    def test_runner_and_privilege_changes_are_rejected(self):  # P9
        for old, new in (("runs-on: homelab-heavy", "runs-on: ar-helm-canary-short"),
                         (DEPLOY_STEP, "run: sudo python3 deploy/coolify_autodeploy.py"),
                         ("run: ./.gitea/scripts/load-image.sh", "run: docker run --privileged x")):
            with self.subTest(new=new):
                self.assert_rejected(mutate_deploy(old, new))

    def test_coolify_step_must_follow_the_gate(self):  # P2, P3
        self.assert_rejected(mutate_deploy("if: ${{ steps.gate.outputs.current == 'true' }}\n        env:\n          COOLIFY", "env:\n          COOLIFY"))

    def test_image_must_be_the_tested_artifact(self):  # P6
        self.assert_rejected(mutate_deploy("run: ./.gitea/scripts/load-image.sh", "run: ./.gitea/scripts/build-image.sh"))

    def test_unexpected_workflow_files_are_rejected(self):  # P9
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            for name in ("ci.yml", "README.md"):
                (directory / name).write_text("x")
            deploy_policy.check_directory(directory)
            (directory / "deploy.yml").write_text("x")
            with self.assertRaises(deploy_policy.PolicyError):
                deploy_policy.check_directory(directory)


if __name__ == "__main__":
    unittest.main(verbosity=2)
