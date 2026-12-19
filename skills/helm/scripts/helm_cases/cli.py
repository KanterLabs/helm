"""Command dispatch, request handling and sanitized diagnostics."""

from __future__ import annotations

import contextlib
import io
import json
from email.message import Message
from unittest import mock

import helm as helper


class CommandLineCases:
    def test_cli_parser_dispatches_coherent_agent_workflow(self) -> None:
        """Exercise representative reads and mutations through the real CLI."""

        class WorkflowClient:
            config = helper.Config("https://tc.example", "test-token")

            def __init__(self) -> None:
                self.calls: list[tuple[str, str, dict[str, object]]] = []
                self.task_version = 1
                self.task_claimed = False
                self.task_semantic = "ready"
                self.bug_version = 1

            def task(self) -> dict[str, object]:
                task: dict[str, object] = {
                    "id": "task-1",
                    "key": "TC-1",
                    "project_id": "project-1",
                    "version": self.task_version,
                    "column_id": "column-active" if self.task_semantic == "active" else "column-ready",
                    "semantic_state": self.task_semantic,
                }
                if self.task_claimed:
                    task["claimed_by"] = "agent-1"
                return task

            def bug(self) -> dict[str, object]:
                return {
                    "id": "bug-1",
                    "key": "TC-2",
                    "project_id": "project-1",
                    "version": self.bug_version,
                    "kind": "bug",
                }

            def call(self, method: str, path: str, **kwargs):  # type: ignore[no-untyped-def]
                self.calls.append((method, path, kwargs))
                if method == "GET" and path == "/auth/me":
                    return {"id": "agent-1", "kind": "agent", "name": "Workflow agent", "admin": False}, {}
                if method == "GET" and path.startswith("/projects?"):
                    return {"data": [{"id": "project-1", "key": "TC", "name": "Test Coordination"}], "next_cursor": ""}, {}
                if method == "GET" and path.startswith("/projects/project-1/tasks?"):
                    return {"data": [self.task()], "next_cursor": ""}, {}
                if method == "GET" and path == "/tasks/TC-1":
                    return self.task(), {}
                if method == "GET" and path == "/tasks/TC-2":
                    return self.bug(), {}
                if method == "GET" and path == "/projects/project-1/columns?limit=200":
                    return {"data": [{"id": "column-active", "semantic_state": "active"}], "next_cursor": ""}, {}
                if method == "GET" and path == "/tasks/task-1/dependencies":
                    return {"prerequisites": [], "dependents": []}, {}
                if method == "GET" and path.startswith("/tasks/TC-1/timeline?"):
                    return {"data": [{"id": "timeline-1", "kind": "agent_progress"}], "next_cursor": ""}, {}
                if method == "GET" and path.startswith("/issues?"):
                    return {"data": [self.bug()], "next_cursor": ""}, {}
                if method == "POST" and path == "/tasks/task-1/claim":
                    self.task_claimed = True
                    self.task_version += 1
                    return self.task(), {}
                if method == "POST" and path == "/tasks/task-1/renew":
                    self.task_version += 1
                    return self.task(), {}
                if method == "POST" and path == "/tasks/task-1/progress":
                    self.task_version += 1
                    return self.task(), {}
                if method == "POST" and path == "/tasks/task-1/release":
                    self.task_claimed = False
                    self.task_version += 1
                    return self.task(), {}
                if method == "PATCH" and path == "/tasks/task-1":
                    self.task_semantic = "active"
                    self.task_version += 1
                    return self.task(), {}
                if method == "GET" and path == "/tasks/task-1/agent-notes":
                    return {"data": []}, {}
                if method == "POST" and path == "/tasks/task-1/dependencies":
                    self.task_version += 1
                    return self.task(), {}
                if method == "DELETE" and path == "/tasks/task-1/dependencies/TC-2":
                    self.task_version += 1
                    return self.task(), {}
                if method == "POST" and path == "/projects/project-1/tasks":
                    return self.bug(), {}
                if method == "POST" and path in {
                    "/tasks/bug-1/triage",
                    "/tasks/bug-1/resolve",
                    "/tasks/bug-1/reopen",
                }:
                    self.bug_version += 1
                    return self.bug(), {}
                raise AssertionError(f"unexpected mocked API call: {method} {path}")

        client = WorkflowClient()

        def invoke(argv: list[str]) -> object:
            stdout = io.StringIO()
            with (
                mock.patch.object(helper, "Client", return_value=client),
                mock.patch.object(helper, "load_config", return_value=client.config),
                mock.patch.object(helper.sys, "argv", ["helm.py", *argv]),
                mock.patch.object(helper, "_record_session_start"),
                mock.patch.object(helper, "_record_session_progress"),
                mock.patch.object(helper, "_clear_matching_session"),
                contextlib.redirect_stdout(stdout),
            ):
                self.assertEqual(helper.main(), 0, argv)
            return json.loads(stdout.getvalue())

        self.assertTrue(invoke(["auth-check"])["authenticated"])
        self.assertEqual(invoke(["projects", "--limit", "2"])["projects"][0]["key"], "TC")
        self.assertEqual(invoke(["tasks", "--project", "TC", "--limit", "2"])["tasks"][0]["key"], "TC-1")
        self.assertEqual(invoke(["resume", "--task", "TC-1", "--lease-seconds", "600", "--operation-id", "11111111-1111-4111-8111-111111111111"])["task"]["semantic_state"], "active")
        self.assertEqual(invoke(["renew", "--task", "TC-1", "--lease-seconds", "600", "--operation-id", "22222222-2222-4222-8222-222222222222"])["task"]["version"], 4)
        self.assertEqual(invoke(["progress", "--task", "TC-1", "--message", "Working", "--state", "verifying", "--phase", "API", "--completed", "1", "--total", "2", "--next", "Run tests", "--checkpoint-ref", "client", "--checkpoint-ref", "tests", "--operation-id", "33333333-3333-4333-8333-333333333333"])["task"]["version"], 5)
        self.assertFalse(invoke(["release", "--task", "TC-1", "--operation-id", "44444444-4444-4444-8444-444444444444"])["task"].get("claimed_by"))
        self.assertEqual(invoke(["dependencies", "list", "--task", "TC-1"])["prerequisites"], [])
        invoke(["dependencies", "add", "--task", "TC-1", "--prerequisite", "TC-2", "--operation-id", "55555555-5555-4555-8555-555555555555"])
        invoke(["dependencies", "remove", "--task", "TC-1", "--prerequisite", "TC-2", "--operation-id", "66666666-6666-4666-8666-666666666666"])
        self.assertEqual(invoke(["timeline", "--task", "TC-1", "--kind", "agent_progress"])["data"][0]["kind"], "agent_progress")
        self.assertEqual(invoke(["issues", "--project", "TC", "--severity", "s2", "--resolution", "unresolved"])["data"][0]["key"], "TC-2")
        self.assertEqual(invoke(["bug-report", "--project", "TC", "--title", "Crash", "--actual-behavior", "It exits"])["task"]["kind"], "bug")
        invoke(["bug-triage", "--task", "TC-2", "--severity", "s2", "--operation-id", "77777777-7777-4777-8777-777777777777"])
        invoke(["bug-resolve", "--task", "TC-2", "--resolution", "fixed", "--operation-id", "88888888-8888-4888-8888-888888888888"])
        invoke(["bug-duplicate", "--task", "TC-2", "--duplicate-of", "TC-3", "--operation-id", "99999999-9999-4999-8999-999999999999"])
        invoke(["bug-reopen", "--task", "TC-2", "--reason", "Still reproducible", "--operation-id", "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"])

        expected_paths = {
            "/auth/me",
            "/projects?limit=2",
            "/projects?limit=200",
            "/projects/project-1/tasks?limit=2",
            "/tasks/TC-1",
            "/tasks/task-1/claim",
            "/tasks/task-1/renew",
            "/tasks/task-1/progress",
            "/tasks/task-1/release",
            "/tasks/task-1/dependencies",
            "/tasks/task-1/dependencies/TC-2",
            "/tasks/TC-1/timeline?kind=agent_progress&limit=50",
            "/issues?project=TC&severity=s2&resolution=unresolved&limit=50",
            "/projects/project-1/tasks",
            "/tasks/bug-1/triage",
            "/tasks/bug-1/resolve",
            "/tasks/bug-1/reopen",
        }
        actual_paths = {path for _method, path, _kwargs in client.calls}
        self.assertTrue(expected_paths.issubset(actual_paths))
        release_call = next(entry for entry in client.calls if entry[1] == "/tasks/task-1/release")
        self.assertNotIn("body", release_call[2])
        for method, path, kwargs in client.calls:
            if method in {"POST", "PATCH", "DELETE"}:
                self.assertIn("idempotency_key", kwargs, (method, path))
                if path != "/projects/project-1/tasks":
                    self.assertIn("if_match", kwargs, (method, path))

    def test_client_request_does_not_place_token_in_url_or_user_agent(self) -> None:
        class Response:
            headers = Message()

            def __enter__(self):  # type: ignore[no-untyped-def]
                return self

            def __exit__(self, *_args):  # type: ignore[no-untyped-def]
                return False

            def read(self, _limit: int) -> bytes:
                return b"{}"

        client = helper.Client(helper.Config("https://tc.example", "secret-token"))
        opener = mock.Mock()
        opener.open.return_value = Response()
        with mock.patch.object(helper.request, "build_opener", return_value=opener):
            client.call("GET", "/auth/me")
        request_object = opener.open.call_args.args[0]
        self.assertNotIn("secret-token", request_object.full_url)
        self.assertNotIn("secret-token", request_object.headers.get("User-agent", ""))
        self.assertEqual(request_object.headers.get("Authorization"), "Bearer secret-token")

    def test_main_emits_machine_readable_sanitized_errors(self) -> None:
        stderr = io.StringIO()
        with mock.patch.object(helper, "load_config", side_effect=helper.HelmError("bad credentials", status_code=401, error_code="unauthorized")), mock.patch.object(
            helper.sys, "argv", ["helm.py", "events"]
        ), contextlib.redirect_stderr(stderr):
            result = helper.main()
        self.assertEqual(result, 1)
        payload = json.loads(stderr.getvalue())
        self.assertEqual(payload["error"]["code"], "unauthorized")
        self.assertNotIn("secret-token", stderr.getvalue())
