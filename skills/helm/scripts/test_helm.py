#!/usr/bin/env python3
"""Unit tests for the Helm helper."""

from __future__ import annotations

import argparse
import io
import json
import os
import tempfile
import unittest
from email.message import Message
from pathlib import Path
from unittest import mock

import helm as helper
import helm_session as session

# Keep fixtures and unittest selectors here while grouping case methods by feature.
from helm_cases.audit import AuditCases
from helm_cases.audit_delivery import AuditDeliveryCases
from helm_cases.cli import CommandLineCases
from helm_cases.lifecycle import LifecycleCases
from helm_cases.notifications import NotificationCases
from helm_cases.releases import ReleaseCases
from helm_cases.workflow import WorkflowCases


class ConfigTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._config_root = tempfile.TemporaryDirectory(prefix="helm-config-tests-")

    @classmethod
    def tearDownClass(cls) -> None:
        cls._config_root.cleanup()

    def setUp(self) -> None:
        self._config_defaults = [
            mock.patch.object(helper, "DEFAULT_CONFIG", Path(self._config_root.name) / "helm.json"),
            mock.patch.object(helper, "LEGACY_CONFIG", Path(self._config_root.name) / "tc-roadmap.json"),
        ]
        for patcher in self._config_defaults:
            patcher.start()

    def tearDown(self) -> None:
        for patcher in self._config_defaults:
            patcher.stop()

    def test_loads_mode_0600_config_without_exposing_values(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            path = Path(raw) / "credentials.json"
            path.write_text(
                json.dumps({"base_url": "https://tc.example", "token": "private-token"}),
                encoding="utf-8",
            )
            path.chmod(0o600)
            with mock.patch.dict(os.environ, {"HELM_CONFIG": str(path)}, clear=True):
                config = helper.load_config()
            self.assertEqual(config.base_url, "https://tc.example")
            self.assertEqual(config.token, "private-token")

    def test_reads_legacy_credential_file_as_a_read_only_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            path = Path(raw) / "credentials.json"
            path.write_text(json.dumps({"base_url": "https://legacy.example", "token": "legacy-token"}), encoding="utf-8")
            path.chmod(0o600)
            with mock.patch.dict(os.environ, {"TC_ROADMAP_CONFIG": str(path)}, clear=True):
                config = helper.load_config()
            self.assertEqual(config.base_url, "https://legacy.example")
            self.assertEqual(config.token, "legacy-token")

    def test_conflicting_credential_file_aliases_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            canonical = Path(raw) / "helm.json"
            legacy = Path(raw) / "roadmap.json"
            canonical.write_text("{}", encoding="utf-8")
            legacy.write_text("{}", encoding="utf-8")
            canonical.chmod(0o600)
            legacy.chmod(0o600)
            with mock.patch.dict(
                os.environ,
                {"HELM_CONFIG": str(canonical), "TC_ROADMAP_CONFIG": str(legacy)},
                clear=True,
            ):
                with self.assertRaisesRegex(helper.HelmError, "conflicting"):
                    helper.load_config()


    def test_rejects_broad_credential_permissions(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            path = Path(raw) / "credentials.json"
            path.write_text('{"token":"private-token"}', encoding="utf-8")
            path.chmod(0o644)
            with mock.patch.dict(os.environ, {"HELM_CONFIG": str(path)}, clear=True):
                with self.assertRaisesRegex(helper.HelmError, "permissions are too broad"):
                    helper.load_config()

    def test_rejects_remote_plain_http(self) -> None:
        with mock.patch.dict(
            os.environ,
            {"HELM_URL": "http://tc.example", "HELM_TOKEN": "private-token"},
            clear=True,
        ):
            with self.assertRaisesRegex(helper.HelmError, "must use HTTPS"):
                helper.load_config()

    def test_legacy_environment_aliases_are_supported(self) -> None:
        with mock.patch.dict(
            os.environ,
            {"TC_ROADMAP_URL": "https://legacy.example", "TC_ROADMAP_TOKEN": "legacy-token"},
            clear=True,
        ):
            config = helper.load_config()
        self.assertEqual(config.base_url, "https://legacy.example")
        self.assertEqual(config.token, "legacy-token")

        with mock.patch.dict(
            os.environ,
            {"TC_ROADMAP_URL": "https://legacy.example", "ROADMAP_TOKEN": "legacy-token"},
            clear=True,
        ):
            config = helper.load_config()
        self.assertEqual(config.base_url, "https://legacy.example")
        self.assertEqual(config.token, "legacy-token")

    def test_canonical_environment_wins_only_when_aliases_agree(self) -> None:
        with mock.patch.dict(
            os.environ,
            {
                "HELM_URL": "https://helm.example",
                "TC_ROADMAP_URL": "https://helm.example/",
                "HELM_TOKEN": "same-token",
                "TC_ROADMAP_TOKEN": "same-token",
                "ROADMAP_TOKEN": "same-token",
            },
            clear=True,
        ):
            config = helper.load_config()
        self.assertEqual(config.base_url, "https://helm.example")
        self.assertEqual(config.token, "same-token")

    def test_conflicting_canonical_and_legacy_environment_fails_closed(self) -> None:
        with mock.patch.dict(
            os.environ,
            {"HELM_URL": "https://helm.example", "TC_ROADMAP_URL": "https://legacy.example", "HELM_TOKEN": "same-token"},
            clear=True,
        ):
            with self.assertRaisesRegex(helper.HelmError, "conflicting"):
                helper.load_config()
        with mock.patch.dict(
            os.environ,
            {"HELM_URL": "https://helm.example", "HELM_TOKEN": "helm-token", "ROADMAP_TOKEN": "legacy-token"},
            clear=True,
        ):
            with self.assertRaisesRegex(helper.HelmError, "conflicting"):
                helper.load_config()

    def test_cloudflare_aliases_follow_the_same_precedence_rules(self) -> None:
        with mock.patch.dict(
            os.environ,
            {
                "HELM_URL": "https://helm.example",
                "HELM_TOKEN": "same-token",
                "HELM_CF_ACCESS_CLIENT_ID": "client-id",
                "TC_CF_ACCESS_CLIENT_ID": "client-id",
                "HELM_CF_ACCESS_CLIENT_SECRET": "client-secret",
                "TC_CF_ACCESS_CLIENT_SECRET": "client-secret",
            },
            clear=True,
        ):
            config = helper.load_config()
        self.assertEqual(config.cf_access_client_id, "client-id")
        self.assertEqual(config.cf_access_client_secret, "client-secret")


class DiagnosticTests(unittest.TestCase):
    def test_offline_diagnostics_and_sources(self):
        with tempfile.TemporaryDirectory() as raw:
            path = Path(raw) / "config.json"
            path.write_text(json.dumps({"base_url": "https://file.example", "token": "fake-secret"}))
            path.chmod(0o600)
            with mock.patch.dict(os.environ, {"HELM_CONFIG": str(path)}, clear=True), mock.patch.object(helper.Client, "call", side_effect=AssertionError("network forbidden")):
                args = helper.build_parser().parse_args(["config-check"])
                config = helper.load_config()
                result = args.handler(helper.Client(config), args)
                self.assertEqual(result, {"origin": "https://file.example", "url_source": "file:base_url", "config_source": "env:HELM_CONFIG", "application_token_present": True, "cloudflare_pair_present": False})
                with mock.patch.dict(os.environ, {"HELM_URL": "https://helm.example.com", "HELM_TOKEN": "new-secret", "HELM_CF_ACCESS_CLIENT_ID": "edge-id", "HELM_CF_ACCESS_CLIENT_SECRET": "edge-secret"}):
                    result = args.handler(helper.Client(helper.load_config()), args)
                    self.assertEqual(result["url_source"], "env:HELM_URL")
                    self.assertEqual(result["origin"], "https://helm.example.com")
                    self.assertTrue(result["cloudflare_pair_present"])
                for value in ("fake-secret", "edge-id", "edge-secret", str(path)):
                    self.assertNotIn(value, json.dumps(result))

    def test_canonical_legacy_and_missing_sources(self):
        with tempfile.TemporaryDirectory() as raw:
            canonical, legacy = Path(raw) / "helm.json", Path(raw) / "legacy.json"
            for path, origin in ((canonical, "https://canonical.example"), (legacy, "https://legacy.example")):
                path.write_text(json.dumps({"base_url": origin, "token": "fake-secret"}))
                path.chmod(0o600)
            canonical_name = "DEFAULT_CONFIG" if hasattr(helper, "LEGACY_CONFIG") else "CANONICAL_CONFIG"
            legacy_name = "LEGACY_CONFIG" if hasattr(helper, "LEGACY_CONFIG") else "DEFAULT_CONFIG"
            with mock.patch.object(helper, canonical_name, canonical), mock.patch.object(helper, legacy_name, legacy), mock.patch.dict(os.environ, {}, clear=True):
                self.assertEqual(helper.load_config().config_source, "canonical-file")
                self.assertEqual(helper.load_config().base_url, "https://canonical.example")
                canonical.unlink()
                self.assertEqual(helper.load_config().config_source, "legacy-file")
                legacy.unlink()
                with mock.patch.dict(os.environ, {"HELM_TOKEN": "fake-secret"}):
                    with self.assertRaisesRegex(helper.HelmError, "HELM_URL"):
                        helper.load_config()

    def test_malformed_urls_fail_safely(self):
        for origin in ("https://[private-secret", "https://private-secret:bad", "https://@private-secret", "https://user:private-secret@helm.example", "https://private-secret\n.example"):
            with self.subTest(origin=origin), tempfile.TemporaryDirectory() as raw, mock.patch.dict(os.environ, {"HELM_CONFIG": str(Path(raw)/"absent"), "HELM_URL": origin, "HELM_TOKEN": "fake-secret"}, clear=True):
                with self.assertRaises(helper.RoadmapError) as caught:
                    helper.load_config()
                self.assertNotIn("private-secret", str(caught.exception))

    def test_conflicting_file_urls_fail_closed(self):
        with tempfile.TemporaryDirectory() as raw:
            path = Path(raw) / "config.json"
            path.write_text(json.dumps({"base_url": "https://one.example", "helm_url": "https://two.example", "token": "fake-secret"}))
            path.chmod(0o600)
            with mock.patch.dict(os.environ, {"HELM_CONFIG": str(path)}, clear=True):
                with self.assertRaisesRegex(helper.RoadmapError, "conflicting"):
                    helper.load_config()


class TerminalActionTests(unittest.TestCase):
    def test_complete_and_block_clear_by_task_after_progress_operation_changes(self) -> None:
        for action, field in (("complete", "comment"), ("block", "reason")):
            calls: list[tuple[str, str, dict[str, object]]] = []

            class StubClient:
                def call(self, method: str, path: str, **kwargs):  # type: ignore[no-untyped-def]
                    calls.append((method, path, kwargs))
                    if method == "GET":
                        return {"id": "task-1", "version": 4}, {}
                    return {"id": "task-1", "version": 5}, {}

            args = argparse.Namespace(task="TC-1", operation_id="terminal-operation", **{field: "done"})
            with mock.patch.object(helper, "_clear_matching_session") as clear:
                result = helper._action(StubClient(), args, action, field)  # type: ignore[arg-type]
            self.assertEqual(result["task"]["version"], 5)
            clear.assert_called_once_with({"id": "task-1", "version": 4}, operation_id=None)

    def test_terminal_action_removes_local_progress_state_with_new_operation_id(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            store = session.StateStore("session-1", directory=raw)
            store.save(
                session.SessionState(
                    task_id="task-1",
                    task_key="TC-1",
                    project_id="project-1",
                    operation_id="progress-operation-a",
                    agent_state="verifying",
                    snapshot_ready=True,
                )
            )

            class StubClient:
                def call(self, method: str, path: str, **kwargs):  # type: ignore[no-untyped-def]
                    if method == "GET":
                        return {"id": "task-1", "version": 4}, {}
                    return {"id": "task-1", "version": 5}, {}

            args = argparse.Namespace(task="TC-1", operation_id="terminal-operation-b", comment="done")
            with mock.patch.object(helper, "_session_store", return_value=store):
                helper._action(StubClient(), args, "complete", "comment")  # type: ignore[arg-type]
            self.assertIsNone(store.load())

    def test_replaying_terminal_operation_reuses_mutation_idempotency_key(self) -> None:
        calls: list[tuple[str, str, dict[str, object]]] = []

        class StubClient:
            def call(self, method: str, path: str, **kwargs):  # type: ignore[no-untyped-def]
                calls.append((method, path, kwargs))
                if method == "GET":
                    return {"id": "task-1", "version": 4}, {}
                return {"id": "task-1", "version": 5}, {}

        args = argparse.Namespace(task="TC-1", operation_id="terminal-operation", comment="done")
        with mock.patch.object(helper, "_clear_matching_session"):
            helper._action(StubClient(), args, "complete", "comment")  # type: ignore[arg-type]
            helper._action(StubClient(), args, "complete", "comment")  # type: ignore[arg-type]
        self.assertEqual(calls[1][2]["idempotency_key"], calls[3][2]["idempotency_key"])


class CommandTests(LifecycleCases, ReleaseCases, AuditCases, AuditDeliveryCases, unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._state_root = tempfile.TemporaryDirectory(prefix="helm-tests-")

    @classmethod
    def tearDownClass(cls) -> None:
        cls._state_root.cleanup()

    def setUp(self) -> None:
        self._state_env = mock.patch.dict(
            os.environ,
            {
                "CODEX_HOME": self._state_root.name,
                "HELM_STATE_DIR": str(Path(self._state_root.name) / "state"),
                "TC_ROADMAP_STATE_DIR": str(Path(self._state_root.name) / "legacy-state"),
            },
            clear=False,
        )
        self._state_env.start()

    def tearDown(self) -> None:
        self._state_env.stop()


class WorkflowCommandTests(NotificationCases, WorkflowCases, CommandLineCases, unittest.TestCase):
    """Workflow cases retain their original command-line test selectors."""


class RetryTests(unittest.TestCase):
    class Response:
        def __init__(self, body: bytes = b"{}", headers: Message | None = None) -> None:
            self.body = body
            self.headers = headers or Message()

        def __enter__(self):  # type: ignore[no-untyped-def]
            return self

        def __exit__(self, *_args):  # type: ignore[no-untyped-def]
            return False

        def read(self, _limit: int) -> bytes:
            return self.body

    @staticmethod
    def _http_error(status: int, body: bytes = b'{"error":{"code":"busy","message":"try later"}}', retry_after: str = "") -> helper.error.HTTPError:
        headers = Message()
        if retry_after:
            headers["Retry-After"] = retry_after
        return helper.error.HTTPError("https://tc.example/api/v1/tasks", status, "busy", headers, io.BytesIO(body))

    def test_get_and_replay_safe_mutation_retry_twice_with_bounded_delay(self) -> None:
        client = helper.Client(helper.Config("https://tc.example", "token"))
        opener = mock.Mock()
        opener.open.side_effect = [self._http_error(503, retry_after="99"), self._http_error(429, retry_after="1"), self.Response()]
        with mock.patch.object(helper.request, "build_opener", return_value=opener), mock.patch.object(helper.time, "sleep") as sleep:
            payload, _ = client.call("POST", "/tasks/task-1/claim", body={"lease_seconds": 600}, idempotency_key="deterministic")
        self.assertEqual(payload, {})
        self.assertEqual(opener.open.call_count, 3)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [5.0, 1.0])

    def test_non_replayable_mutation_is_not_retried_and_error_context_survives(self) -> None:
        client = helper.Client(helper.Config("https://tc.example", "token"))
        opener = mock.Mock()
        opener.open.side_effect = [self._http_error(503, retry_after="4")]
        with mock.patch.object(helper.request, "build_opener", return_value=opener), mock.patch.object(helper.time, "sleep") as sleep:
            with self.assertRaises(helper.HelmError) as caught:
                client.call("POST", "/tasks/task-1/comments", body={"body": "note"})
        self.assertEqual(opener.open.call_count, 1)
        sleep.assert_not_called()
        self.assertEqual(caught.exception.status_code, 503)
        self.assertEqual(caught.exception.code, 503)
        self.assertEqual(caught.exception.error_code, "busy")
        self.assertEqual(caught.exception.retry_after, "4")

    def test_heartbeat_without_key_is_replay_safe_but_conflict_is_not_retried(self) -> None:
        client = helper.Client(helper.Config("https://tc.example", "token"))
        opener = mock.Mock()
        opener.open.side_effect = [self._http_error(503), self.Response()]
        with mock.patch.object(helper.request, "build_opener", return_value=opener), mock.patch.object(helper.time, "sleep"):
            payload, _ = client.call("POST", "/tasks/task-1/heartbeat", body={"operation_id": "op-1"})
        self.assertEqual(payload, {})
        self.assertEqual(opener.open.call_count, 2)

        opener.open.reset_mock()
        opener.open.side_effect = [self._http_error(409)]
        with mock.patch.object(helper.request, "build_opener", return_value=opener), mock.patch.object(helper.time, "sleep") as sleep:
            with self.assertRaises(helper.HelmError):
                client.call("GET", "/tasks/task-1")
        self.assertEqual(opener.open.call_count, 1)
        sleep.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
