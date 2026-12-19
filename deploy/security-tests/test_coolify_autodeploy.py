#!/usr/bin/env python3
"""Isolation proofs for deploy/coolify_autodeploy.py.

Failure contract: docs/GITEA_AUTODEPLOY_FAILURES.md (rows D1-D14). A fake
Coolify models service status, environment reads/writes, stop/start and the
container healthcheck; time is simulated so timeouts run instantly.
"""
import copy
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "deploy"))
spec = importlib.util.spec_from_file_location("coolify_autodeploy", ROOT / "deploy/coolify_autodeploy.py")
autodeploy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(autodeploy)

REGISTRY = "gitea.home.shanekanterman.dev/kanterlabs/helm"
OLD_IMAGE = "ghcr.io/kanterlabs/helm@sha256:" + "a" * 64
OLD_SHA = "1" * 40
NEW_IMAGE = REGISTRY + "@sha256:" + "b" * 64
NEW_SHA = "2" * 40
SERVICE, ENVIRONMENT, PROJECT, SERVER = "w7bbeca8q8cs4btkzu9p9v9z", "v9xj0s5y34wrjmlhfym4xxup", "ucwlqka3uuzqw8bdvyx8zgxw", "hqk4glwvzgixoh7puycadp5d"
FLOOR_KEY = "HELM_AUTHORIZATION_FLOOR"
TOKEN = "coolify-secret-token-value"


def floor(lane="production", service=SERVICE, minimum=41, activated=True):
    target = {"lane": lane, "service_uuid": service, "service_name": "helm-production",
              "project_uuid": PROJECT, "environment_uuid": ENVIRONMENT, "server_uuid": SERVER,
              "site_url": "https://helm.home.shanekanterman.dev", "data_identity": "production"}
    value = {"format": 1, "minimum": minimum, "target": target}
    if activated:
        value["activation"] = {"bundle_sha256": "c" * 64,
                               "candidate": {"image": OLD_IMAGE, "sha": OLD_SHA},
                               "recovery": {"image": OLD_IMAGE, "sha": OLD_SHA}}
    return json.dumps(value, sort_keys=True)


def environ(tmp, **overrides):
    value = {
        "COOLIFY_API_URL": "https://coolify.home.shanekanterman.dev/api/v1",
        "COOLIFY_API_TOKEN": TOKEN,
        "COOLIFY_SERVICE_UUID": SERVICE, "COOLIFY_SERVICE_NAME": "helm-production",
        "COOLIFY_ENVIRONMENT_UUID": ENVIRONMENT, "COOLIFY_PROJECT_UUID": PROJECT,
        "COOLIFY_SERVER_UUID": SERVER, "HELM_DEPLOY_LANE": "production",
        "HELM_IMAGE": NEW_IMAGE, "HELM_RELEASE_SHA": NEW_SHA,
        "HELM_DEPLOY_EVIDENCE": str(Path(tmp) / "evidence.json"),
        "COOLIFY_DEPLOYMENT_TIMEOUT": "60", "COOLIFY_POLL_SECONDS": "5",
    }
    value.update(overrides)
    return {k: v for k, v in value.items() if v is not None}


class FakeCoolify:
    """Simulated Coolify API. `healthy` lists images whose container passes
    the healthcheck; `stops` is False when a stop never completes."""

    def __init__(self):
        self.envs = {"HELM_IMAGE": OLD_IMAGE, "HELM_RELEASE_SHA": OLD_SHA, FLOOR_KEY: floor()}
        self.status = "running:healthy"
        self.healthy = {OLD_IMAGE}
        self.stops = True
        self.patch_mismatch = False
        self.floor_change_after_start = False
        self.extra_envs = []
        self.service_override = {}
        self.calls = []
        self.started = []

    def __call__(self, method, path, body=None):
        self.calls.append((method, path, copy.deepcopy(body)))
        if method == "GET" and path == f"/services/{SERVICE}":
            value = {"uuid": SERVICE, "name": "helm-production", "environment_id": 7,
                     "server": {"uuid": SERVER}, "applications": [{"name": "helm"}],
                     "databases": [], "status": self.status}
            value.update(self.service_override)
            return value
        if method == "GET" and path == f"/projects/{PROJECT}/{ENVIRONMENT}":
            return {"uuid": ENVIRONMENT, "id": 7, "services": [{"uuid": SERVICE, "name": "helm-production"}]}
        if method == "GET" and path == f"/services/{SERVICE}/envs":
            return [{"key": k, "value": v} for k, v in self.envs.items()] + self.extra_envs
        if method == "PATCH" and path == f"/services/{SERVICE}/envs":
            value = body["value"]
            if self.patch_mismatch and body["key"] == "HELM_IMAGE" and value == NEW_IMAGE:
                value = REGISTRY + "@sha256:" + "d" * 64
            self.envs[body["key"]] = value
            return {"uuid": "env"}
        if method == "POST" and path.startswith(f"/services/{SERVICE}/stop"):
            if self.stops:
                self.status = "exited"
            return {"message": "stopping"}
        if method == "POST" and path == f"/services/{SERVICE}/start":
            self.started.append(self.envs["HELM_IMAGE"])
            self.status = "running:healthy" if self.envs["HELM_IMAGE"] in self.healthy else "running:unhealthy"
            if self.floor_change_after_start:
                self.envs[FLOOR_KEY] = floor(minimum=0, activated=False)
            return {"message": "starting"}
        raise autodeploy.DeployError(f"unexpected {method} {path}")

    def mutations(self):
        return [c for c in self.calls if c[0] != "GET"]


class Clock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class AutodeployTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.coolify = FakeCoolify()
        self.clock = Clock()

    def run_deploy(self, **overrides):
        config = autodeploy.Config.from_env(environ(self.tmp.name, **overrides))
        deployer = autodeploy.Deployer(config, transport=self.coolify,
                                       monotonic=self.clock.monotonic, sleep=self.clock.sleep)
        deployer.image_probe = lambda _: 'latest_schema_version=45\nmigration_digest=' + 'a' * 64 + '\n'
        try:
            deployer.deploy()
            return deployer.evidence, None
        except autodeploy.DeployError as error:
            return deployer.evidence, error

    def saved(self):
        return json.loads((Path(self.tmp.name) / "evidence.json").read_text())

    def assert_refused_before_mutation(self, error):
        self.assertIsNotNone(error)
        self.assertEqual(self.coolify.mutations(), [])
        self.assertEqual(self.coolify.envs["HELM_IMAGE"], OLD_IMAGE)

    # Happy path -----------------------------------------------------------
    def test_deploys_candidate_stopping_before_start_without_pruning(self):
        self.coolify.healthy.add(NEW_IMAGE)
        evidence, error = self.run_deploy()
        self.assertIsNone(error)
        self.assertEqual(evidence["status"], "deployed")
        self.assertEqual(self.coolify.envs["HELM_IMAGE"], NEW_IMAGE)
        self.assertEqual(self.coolify.envs["HELM_RELEASE_SHA"], NEW_SHA)
        self.assertEqual(self.coolify.envs[FLOOR_KEY], floor())
        kinds = [(m, p.split("?")[0].rsplit("/", 1)[-1]) for m, p, _ in self.coolify.mutations()]
        self.assertEqual(kinds, [("POST", "stop"), ("PATCH", "envs"), ("PATCH", "envs"), ("POST", "start")])
        self.assertIn("docker_cleanup=false", self.coolify.mutations()[0][1])  # D14
        self.assertEqual(self.saved()["status"], "deployed")
        self.assertEqual(evidence["previous_image"], OLD_IMAGE)

    def test_never_writes_the_floor(self):  # D5
        self.coolify.healthy.add(NEW_IMAGE)
        self.run_deploy()
        self.assertFalse([c for c in self.coolify.mutations() if c[2] and c[2].get("key") == FLOOR_KEY])

    # D1/D2 inputs -----------------------------------------------------------
    def test_refuses_invalid_inputs_before_any_request(self):
        cases = [
            {"COOLIFY_API_TOKEN": None},
            {"COOLIFY_API_URL": "http://coolify.home.shanekanterman.dev/api/v1"},
            {"COOLIFY_API_URL": "https://user:pw@coolify.home.shanekanterman.dev/api/v1"},
            {"COOLIFY_API_URL": "https://coolify.home.shanekanterman.dev/api/v2"},
            {"COOLIFY_SERVICE_UUID": "../etc"},
            {"HELM_DEPLOY_LANE": "staging"},
            {"HELM_IMAGE": REGISTRY + ":latest"},
            {"HELM_IMAGE": "docker.io/library/helm@sha256:" + "b" * 64},
            {"HELM_RELEASE_SHA": "abc123"},
            {"COOLIFY_POLL_SECONDS": "0"},
            {"COOLIFY_API_ADDRESS": "not-an-ip"},
        ]
        for case in cases:
            with self.subTest(case=case):
                with self.assertRaises(autodeploy.DeployError):
                    autodeploy.Config.from_env(environ(self.tmp.name, **case))
        self.assertEqual(self.coolify.calls, [])

    def test_accepts_ghcr_and_gitea_digests_and_pinned_address(self):
        for image in (NEW_IMAGE, OLD_IMAGE):
            config = autodeploy.Config.from_env(environ(self.tmp.name, HELM_IMAGE=image, COOLIFY_API_ADDRESS="10.0.0.101"))
            self.assertEqual(config.image, image)

    # D3/D4/D5 preflight -------------------------------------------------------
    def test_refuses_target_drift_before_mutation(self):
        drifts = [{"name": "helm-beta"}, {"server": {"uuid": "other"}},
                  {"applications": [{"name": "helm"}, {"name": "extra"}]},
                  {"databases": [{"name": "postgres"}]}, {"environment_id": 8}]
        for drift in drifts:
            with self.subTest(drift=drift):
                self.coolify = FakeCoolify()
                self.coolify.service_override = drift
                _, error = self.run_deploy()
                self.assert_refused_before_mutation(error)

    def test_refuses_missing_duplicate_or_mutable_previous_release(self):
        for mutate in (lambda c: c.envs.pop("HELM_RELEASE_SHA"),
                       lambda c: c.extra_envs.append({"key": "HELM_IMAGE", "value": OLD_IMAGE}),
                       lambda c: c.envs.__setitem__("HELM_IMAGE", "ghcr.io/kanterlabs/helm:latest")):
            with self.subTest():
                self.coolify = FakeCoolify()
                mutate(self.coolify)
                _, error = self.run_deploy()
                self.assertIsNotNone(error)
                self.assertEqual(self.coolify.mutations(), [])

    def test_refuses_unactivated_malformed_or_foreign_floor(self):
        for value in (floor(minimum=0, activated=False), "{not json", floor(lane="beta"),
                      floor(service="other"), floor(minimum=40)):
            with self.subTest(value=value):
                self.coolify = FakeCoolify()
                self.coolify.envs[FLOOR_KEY] = value
                _, error = self.run_deploy()
                self.assert_refused_before_mutation(error)
        self.coolify = FakeCoolify()
        self.coolify.envs.pop(FLOOR_KEY)
        _, error = self.run_deploy()
        self.assert_refused_before_mutation(error)

    # D6 floor drift -------------------------------------------------------------
    def test_floor_change_after_start_fails_and_recovers(self):
        self.coolify.healthy.add(NEW_IMAGE)
        self.coolify.floor_change_after_start = True
        evidence, error = self.run_deploy()
        self.assertIsNotNone(error)
        self.assertNotEqual(evidence["status"], "deployed")

    # D7/D8 already current -----------------------------------------------------
    def test_already_current_and_healthy_is_a_no_op(self):
        self.coolify.envs.update(HELM_IMAGE=NEW_IMAGE, HELM_RELEASE_SHA=NEW_SHA)
        evidence, error = self.run_deploy()
        self.assertIsNone(error)
        self.assertEqual(evidence["status"], "already-current")
        self.assertEqual(self.coolify.mutations(), [])

    def test_already_current_but_unhealthy_fails_without_restart(self):
        self.coolify.envs.update(HELM_IMAGE=NEW_IMAGE, HELM_RELEASE_SHA=NEW_SHA)
        self.coolify.status = "running:unhealthy"
        evidence, error = self.run_deploy()
        self.assertIsNotNone(error)
        self.assertEqual(self.coolify.mutations(), [])

    # D9 stop never completes ------------------------------------------------------
    def test_stop_timeout_patches_nothing(self):
        self.coolify.stops = False
        evidence, error = self.run_deploy()
        self.assertIsNotNone(error)
        self.assertFalse([c for c in self.coolify.mutations() if c[0] == "PATCH"])
        self.assertEqual(self.coolify.envs["HELM_IMAGE"], OLD_IMAGE)

    # D10 readback mismatch --------------------------------------------------------
    def test_patch_readback_mismatch_restores_previous(self):
        self.coolify.patch_mismatch = True
        evidence, error = self.run_deploy()
        self.assertIsNotNone(error)
        self.assertEqual(self.coolify.envs["HELM_IMAGE"], OLD_IMAGE)
        self.assertEqual(self.coolify.envs["HELM_RELEASE_SHA"], OLD_SHA)
        self.assertEqual(self.coolify.status, "running:healthy")
        self.assertEqual(evidence["status"], "failed-recovery-verified")

    # D11 unhealthy candidate ------------------------------------------------------
    def test_unhealthy_candidate_rolls_back_and_verifies_previous(self):
        evidence, error = self.run_deploy()
        self.assertIsNotNone(error)
        self.assertEqual(evidence["status"], "failed-recovery-verified")
        self.assertEqual(self.coolify.started, [NEW_IMAGE, OLD_IMAGE])
        self.assertEqual(self.coolify.envs["HELM_IMAGE"], OLD_IMAGE)
        self.assertEqual(self.coolify.status, "running:healthy")
        self.assertEqual(self.saved()["status"], "failed-recovery-verified")

    # D12 recovery fails -------------------------------------------------------------
    def test_failed_recovery_leaves_service_stopped(self):
        self.coolify.healthy = set()
        evidence, error = self.run_deploy()
        self.assertIsNotNone(error)
        self.assertEqual(evidence["status"], "failed-recovery-failed")
        self.assertEqual(self.coolify.status, "exited")

    # D13/P8 transport and secrecy -------------------------------------------------------
    def test_api_failure_mid_deploy_is_a_failure_not_a_success(self):
        self.coolify.healthy.add(NEW_IMAGE)
        original = self.coolify.__call__

        def flaky(method, path, body=None):
            if method == "POST" and path.endswith("/start") and not self.coolify.started:
                self.coolify.started.append("attempted")
                raise autodeploy.DeployError("Coolify POST start returned HTTP 502")
            return original(method, path, body)
        self.coolify_call = flaky
        config = autodeploy.Config.from_env(environ(self.tmp.name))
        deployer = autodeploy.Deployer(config, transport=flaky, monotonic=self.clock.monotonic, sleep=self.clock.sleep)
        deployer.image_probe = lambda _: 'latest_schema_version=45\nmigration_digest=' + 'a' * 64 + '\n'
        with self.assertRaises(autodeploy.DeployError):
            deployer.deploy()
        self.assertNotEqual(deployer.evidence["status"], "deployed")

    def transport_returning(self, status, payload):
        sent = []

        class Response:
            def __init__(self):
                self.status = status

            def read(self, limit):
                return payload[:limit]

        class Connection:
            def request(self, method, path, body=None, headers=None):
                sent.append((method, path, headers))

            def getresponse(self):
                return Response()

            def close(self):
                pass

        config = autodeploy.Config.from_env(environ(self.tmp.name))
        return autodeploy.HttpTransport(config, connection_factory=Connection), sent

    def test_redirects_errors_and_oversized_responses_fail_without_leaking_the_token(self):
        cases = [(302, b""), (401, b'{"message":"Unauthenticated."}'),
                 (200, b"{" + b" " * autodeploy.RESPONSE_LIMIT + b"}"), (200, b"<html>")]
        for status, payload in cases:
            with self.subTest(status=status, size=len(payload)):
                transport, sent = self.transport_returning(status, payload)
                with self.assertRaises(autodeploy.DeployError) as raised:
                    transport("GET", f"/services/{SERVICE}")
                self.assertNotIn(TOKEN, str(raised.exception))
                self.assertEqual(sent[0][1], f"/api/v1/services/{SERVICE}")
                self.assertEqual(sent[0][2]["Authorization"], "Bearer " + TOKEN)
        transport, _ = self.transport_returning(200, b'{"uuid":"x"}')
        self.assertEqual(transport("GET", "/x"), {"uuid": "x"})

    def test_token_never_reaches_evidence_or_errors(self):
        self.coolify.healthy = set()
        evidence, error = self.run_deploy()
        self.assertNotIn(TOKEN, json.dumps(evidence))
        self.assertNotIn(TOKEN, str(error))
        self.assertNotIn(TOKEN, (Path(self.tmp.name) / "evidence.json").read_text())


if __name__ == "__main__":
    unittest.main(verbosity=2)
