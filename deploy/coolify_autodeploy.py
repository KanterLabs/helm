#!/usr/bin/env python3
"""Deploy one exact Helm release to one exact Coolify service from Gitea CI.

Failure contract: docs/GITEA_AUTODEPLOY_FAILURES.md. Proofs:
deploy/security-tests/test_coolify_autodeploy.py.

Sequence: exact-target preflight -> stop (keeping images) -> set the immutable
image digest and source revision -> start -> wait for Coolify to report the
container healthy (its healthcheck covers /healthz and /readyz). Any failure
after the stop restores and verifies the preflighted recovery image. If that
also fails the service is stopped for operator inspection. The authorization
floor must already be activated for this exact lane and service; it is read
and compared throughout and never written.
"""
from __future__ import annotations

import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import ssl
import sys
import time
import urllib.parse

from rollback_preflight import IncompatibleWriter, image_floor, image_metadata

ID_RE = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
SHA_RE = re.compile(r"[0-9a-f]{40}\Z")
IMAGE_RE = re.compile(
    r"(?:ghcr\.io/kanterlabs/helm|gitea\.home\.shanekanterman\.dev/kanterlabs/helm)@sha256:[0-9a-f]{64}\Z")
FLOOR_KEY = "HELM_AUTHORIZATION_FLOOR"
FLOOR_MINIMUM = 41
LANES = {"beta", "production"}
STOPPED = {"exited", "stopped", "exited:unhealthy", "stopped:unhealthy"}
HEALTHY = "running:healthy"
RESPONSE_LIMIT = 1_048_576


class DeployError(Exception):
    pass


class Config:
    """Validated deployment inputs. Nothing here performs a request."""

    @classmethod
    def from_env(cls, env):
        def required(key):
            value = str(env.get(key, "")).strip()
            if not value:
                raise DeployError(f"missing environment variable: {key}")
            return value

        self = cls()
        self.api = required("COOLIFY_API_URL").rstrip("/")
        self.token = required("COOLIFY_API_TOKEN")
        self.uuid = required("COOLIFY_SERVICE_UUID")
        self.name = required("COOLIFY_SERVICE_NAME")
        self.environment = required("COOLIFY_ENVIRONMENT_UUID")
        self.project = required("COOLIFY_PROJECT_UUID")
        self.server = required("COOLIFY_SERVER_UUID")
        self.lane = required("HELM_DEPLOY_LANE")
        self.image = required("HELM_IMAGE")
        self.sha = required("HELM_RELEASE_SHA")
        self.evidence_path = required("HELM_DEPLOY_EVIDENCE")
        address = str(env.get("COOLIFY_API_ADDRESS", "")).strip()
        try:
            self.timeout = int(env.get("COOLIFY_DEPLOYMENT_TIMEOUT", "600"))
            self.poll = int(env.get("COOLIFY_POLL_SECONDS", "5"))
            self.address = str(ipaddress.IPv4Address(address)) if address else None
        except ValueError:
            raise DeployError("invalid polling bounds or COOLIFY_API_ADDRESS") from None
        for identifier in (self.uuid, self.environment, self.project, self.server):
            if not ID_RE.fullmatch(identifier):
                raise DeployError("invalid Coolify target identifier")
        parsed = urllib.parse.urlsplit(self.api)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
                or parsed.query or parsed.fragment or parsed.path != "/api/v1"):
            raise DeployError("COOLIFY_API_URL must be https://host/api/v1 without credentials")
        if self.lane not in LANES:
            raise DeployError("HELM_DEPLOY_LANE must be beta or production")
        if not IMAGE_RE.fullmatch(self.image) or not SHA_RE.fullmatch(self.sha):
            raise DeployError("image must be an immutable Helm registry digest and revision a full SHA")
        # A migration may make the preceding image unsafe. Select an explicit
        # retained pair only from the requested lane, never the other lane.
        prefix = 'HELM_' + self.lane.upper() + '_RECOVERY_'
        recovery_image = str(env.get(prefix + 'IMAGE', '')).strip()
        recovery_sha = str(env.get(prefix + 'SHA', '')).strip()
        self.recovery = None
        if recovery_image or recovery_sha:
            if (not IMAGE_RE.fullmatch(recovery_image) or not SHA_RE.fullmatch(recovery_sha)
                    or recovery_image == self.image or recovery_sha == self.sha):
                raise DeployError('recovery requires a distinct immutable Helm image and source revision')
            self.recovery = {"HELM_IMAGE": recovery_image, "HELM_RELEASE_SHA": recovery_sha}
        if not 1 <= self.poll <= 30 or not 30 <= self.timeout <= 1800:
            raise DeployError("invalid deployment polling bounds")
        return self


class HttpTransport:
    """JSON-over-HTTPS client. Redirects are refused, responses are bounded
    and the bearer token only ever travels in the Authorization header."""

    def __init__(self, config, connection_factory=None):
        parsed = urllib.parse.urlsplit(config.api)
        self.host, self.port, self.base = parsed.hostname, parsed.port or 443, parsed.path
        self.token, self.address = config.token, config.address
        self.connect = connection_factory or self._connection

    def _connection(self):
        context = ssl.create_default_context()
        address = self.address

        class Pinned(http.client.HTTPSConnection):
            # Connect to the pinned internal address while still verifying
            # the certificate and SNI of the configured API hostname.
            def connect(inner):
                sock = socket.create_connection((address or inner.host, inner.port), inner.timeout)
                inner.sock = context.wrap_socket(sock, server_hostname=inner.host)

        return Pinned(self.host, self.port, timeout=20, context=context)

    def __call__(self, method, path, body=None):
        headers = {"Accept": "application/json", "User-Agent": "helm-gitea-autodeploy/1",
                   "Authorization": "Bearer " + self.token}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        operation = f"Coolify {method} {path.split('?')[0]}"
        connection = self.connect()
        try:
            connection.request(method, self.base + path, body=data, headers=headers)
            response = connection.getresponse()
            payload = response.read(RESPONSE_LIMIT + 1)
        except (OSError, http.client.HTTPException):
            raise DeployError(operation + " failed") from None
        finally:
            connection.close()
        if 300 <= response.status < 400:
            raise DeployError(operation + " redirected; redirects are never followed")
        if response.status >= 400:
            raise DeployError(operation + f" returned HTTP {response.status}")
        if len(payload) > RESPONSE_LIMIT:
            raise DeployError(operation + " response exceeds limit")
        try:
            return json.loads(payload) if payload.strip() else {}
        except ValueError:
            raise DeployError(operation + " returned invalid JSON") from None


def validate_floor(raw, config):
    try:
        value = json.loads(raw)
    except ValueError:
        raise DeployError("authorization floor is not valid JSON") from None
    target = value.get("target") if isinstance(value, dict) else None
    expected = {"lane": config.lane, "service_uuid": config.uuid, "service_name": config.name,
                "project_uuid": config.project, "environment_uuid": config.environment,
                "server_uuid": config.server}
    if (not isinstance(value, dict) or value.get("format") != 1
            or type(value.get("minimum")) is not int or value["minimum"] != FLOOR_MINIMUM
            or not isinstance(value.get("activation"), dict) or not isinstance(target, dict)
            or any(target.get(key) != wanted for key, wanted in expected.items())):
        raise DeployError("authorization floor is not activated for this exact lane and service")
    return raw


class Deployer:
    def __init__(self, config, transport=None, monotonic=time.monotonic, sleep=time.sleep):
        self.c = config
        self.call = transport or HttpTransport(config)
        self.image_probe = image_metadata
        self.monotonic, self.sleep = monotonic, sleep
        self.candidate = {"HELM_IMAGE": config.image, "HELM_RELEASE_SHA": config.sha}
        self.evidence = {"lane": config.lane, "service_uuid": config.uuid,
                         "image": config.image, "revision": config.sha, "status": "preflight"}
        self.floor = None

    @property
    def path(self):
        return "/services/" + self.c.uuid

    def service(self):
        value = self.call("GET", self.path)
        if not isinstance(value, dict) or value.get("uuid") != self.c.uuid or value.get("name") != self.c.name:
            raise DeployError("exact service UUID/name preflight mismatch")
        server = value.get("server")
        if not isinstance(server, dict):
            destination = value.get("destination")
            server = destination.get("server") if isinstance(destination, dict) else None
        if not isinstance(server, dict) or server.get("uuid") != self.c.server:
            raise DeployError("exact service server UUID preflight mismatch")
        apps = value.get("applications")
        if (not isinstance(apps, list) or len(apps) != 1 or not isinstance(apps[0], dict)
                or apps[0].get("name") != "helm" or value.get("databases") != []):
            raise DeployError("service must contain exactly the Helm application and no databases")
        if not isinstance(value.get("status"), str):
            raise DeployError("invalid Coolify service status")
        return value

    def preflight(self):
        value = self.service()
        env = self.call("GET", f"/projects/{self.c.project}/{self.c.environment}")
        if not isinstance(env, dict) or env.get("uuid") != self.c.environment or not isinstance(env.get("services"), list):
            raise DeployError("exact environment UUID preflight mismatch")
        matches = [s for s in env["services"] if isinstance(s, dict) and s.get("uuid") == self.c.uuid]
        if len(matches) != 1 or matches[0].get("name") != self.c.name:
            raise DeployError("service does not belong to the expected project/environment")
        if env.get("id") is not None and value.get("environment_id") != env["id"]:
            raise DeployError("service environment ID disagrees with UUID membership")
        return self.current()

    def current(self):
        envs = self.call("GET", self.path + "/envs")
        if not isinstance(envs, list):
            raise DeployError("invalid service environment response")
        result = {}
        for key in ("HELM_IMAGE", "HELM_RELEASE_SHA", FLOOR_KEY):
            matches = [e for e in envs if isinstance(e, dict) and e.get("key") == key]
            if len(matches) != 1 or not isinstance(matches[0].get("value"), str):
                raise DeployError("release environment is missing, hidden or duplicated: " + key)
            result[key] = matches[0]["value"]
        if not IMAGE_RE.fullmatch(result["HELM_IMAGE"]) or not SHA_RE.fullmatch(result["HELM_RELEASE_SHA"]):
            raise DeployError("configured release is not an immutable digest/revision pair")
        validate_floor(result[FLOOR_KEY], self.c)
        if self.floor is not None and result[FLOOR_KEY] != self.floor:
            raise DeployError("authorization floor changed during deployment")
        return result

    def save(self):
        path = Path(self.c.evidence_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.evidence, sort_keys=True, indent=2) + "\n")
        path.chmod(0o600)

    def stop(self):
        if self.service()["status"] not in STOPPED:
            # Keep images so the previous release can always be restarted.
            self.call("POST", self.path + "/stop?docker_cleanup=false", {})
        deadline = self.monotonic() + self.c.timeout
        while self.monotonic() < deadline:
            if self.service()["status"] in STOPPED:
                return
            self.sleep(self.c.poll)
        raise DeployError("service did not stop in time")

    def configure(self, pair):
        for key in ("HELM_IMAGE", "HELM_RELEASE_SHA"):
            self.call("PATCH", self.path + "/envs", {"key": key, "value": pair[key],
                                                     "is_literal": True, "is_multiline": False})
        current = self.current()
        if {k: current[k] for k in pair} != pair:
            raise DeployError("Coolify did not retain the exact image/revision")

    def wait_healthy(self, pair):
        deadline = self.monotonic() + self.c.timeout
        streak, last = 0, "unknown"
        while self.monotonic() < deadline:
            current = self.current()
            if {k: current[k] for k in pair} != pair:
                raise DeployError("configured release changed during verification")
            last = self.service()["status"]
            # Two consecutive healthy reports so a stale status cannot pass.
            streak = streak + 1 if last == HEALTHY else 0
            if streak >= 2:
                return
            self.sleep(self.c.poll)
        raise DeployError(f"service did not become healthy in time (last status {last})")

    def activate(self, pair):
        self.configure(pair)
        self.call("POST", self.path + "/start", {})
        self.wait_healthy(pair)

    def deploy(self):
        try:
            previous = self.preflight()
        except DeployError as error:
            self.evidence.update(status="refused", deployment_error=str(error))
            self.save()
            raise
        self.floor = previous[FLOOR_KEY]
        prior = {"HELM_IMAGE": previous["HELM_IMAGE"], "HELM_RELEASE_SHA": previous["HELM_RELEASE_SHA"]}
        self.evidence.update(previous_image=prior["HELM_IMAGE"], previous_revision=prior["HELM_RELEASE_SHA"])
        if prior == self.candidate:
            status = self.service()["status"]
            self.evidence["status"] = "already-current" if status == HEALTHY else "failed-already-current-unhealthy"
            self.save()
            if status != HEALTHY:
                raise DeployError(f"release is already configured but the service is {status}; not restarting")
            return
        recovery = self.c.recovery or prior
        self.evidence.update(recovery_image=recovery["HELM_IMAGE"], recovery_revision=recovery["HELM_RELEASE_SHA"])
        try:
            self.evidence["writer_preflight"] = image_floor(prior["HELM_IMAGE"], self.c.image,
                                                            recovery["HELM_IMAGE"], self.image_probe)
            # Probing a cold image may take time. Do not switch using stale
            # coordinates or a changed authorization floor.
            if self.preflight() != previous:
                raise DeployError("configured release changed during writer preflight")
        except (IncompatibleWriter, DeployError) as error:
            self.evidence.update(status="refused", deployment_error=str(error))
            self.save()
            raise DeployError(str(error)) from None
        self.evidence["status"] = "stopping"
        self.save()
        try:
            self.stop()
        except DeployError as error:
            self.evidence.update(status="failed-stop", deployment_error=str(error))
            self.save()
            raise DeployError("deployment failed before any change: " + str(error)) from None
        try:
            self.evidence["status"] = "activating"
            self.save()
            self.activate(self.candidate)
            self.evidence["status"] = "deployed"
            self.save()
        except DeployError as original:
            self.evidence["deployment_error"] = str(original)
            self.recover(recovery)
            raise DeployError(f"deployment failed ({original}); compatible recovery release is healthy") from None

    def recover(self, recovery):
        try:
            self.stop()
            self.activate(recovery)
            self.evidence["status"] = "failed-recovery-verified"
            self.save()
        except DeployError as error:
            self.evidence.update(status="failed-recovery-failed", recovery_error=str(error))
            try:
                self.call("POST", self.path + "/stop?docker_cleanup=false", {})
                self.evidence["stopped_for_inspection"] = True
            except DeployError as stop_error:
                self.evidence["stop_error"] = str(stop_error)
            self.save()
            raise DeployError("deployment and recovery failed; service stopped for operator inspection") from None


def main():
    try:
        deployer = Deployer(Config.from_env(os.environ))
    except DeployError as error:
        print("helm-autodeploy: " + str(error), file=sys.stderr)
        return 1
    try:
        deployer.deploy()
    except DeployError as error:
        print(json.dumps(deployer.evidence, sort_keys=True))
        print("helm-autodeploy: " + str(error), file=sys.stderr)
        return 1
    print(json.dumps(deployer.evidence, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
