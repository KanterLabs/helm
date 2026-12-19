"""Claim renewal, dependencies, history and bug lifecycle."""

from __future__ import annotations

import argparse
import uuid
from unittest import mock

import helm as helper


class WorkflowCases:
    def test_uuid_operation_derives_distinct_replay_safe_keys_per_mutation(self) -> None:
        operation_id = "11111111-1111-4111-8111-111111111111"
        first = helper._command_mutation_id(operation_id, "POST", "/tasks/a", {"x": 1})
        second = helper._command_mutation_id(operation_id, "POST", "/tasks/b", {"x": 1})
        self.assertNotEqual(first, second)
        self.assertEqual(first, helper._command_mutation_id(operation_id, "POST", "/tasks/a", {"x": 1}))
        self.assertEqual(uuid.UUID(first).version, 4)
        self.assertEqual(uuid.UUID(second).version, 4)

    def test_workflow_parser_dispatches_renew_and_release(self) -> None:
        operation_id = "11111111-1111-4111-8111-111111111111"
        renew = helper.build_parser().parse_args(
            [
                "renew",
                "--task",
                "TC-1",
                "--lease-seconds",
                "600",
                "--operation-id",
                operation_id,
            ]
        )
        self.assertEqual(renew.command, "renew")
        self.assertIs(renew.handler, helper.cmd_renew)
        self.assertEqual(renew.task, "TC-1")
        self.assertEqual(renew.lease_seconds, 600)
        self.assertEqual(renew.operation_id, operation_id)

        release = helper.build_parser().parse_args(
            ["release", "--task", "TC-1", "--operation-id", operation_id]
        )
        self.assertEqual(release.command, "release")
        self.assertIs(release.handler, helper.cmd_release)
        self.assertEqual(release.task, "TC-1")
        self.assertEqual(release.operation_id, operation_id)

    def test_renew_uses_explicit_route_etag_and_uuid_key(self) -> None:
        calls: list[tuple[str, str, dict[str, object]]] = []
        fixed = "11111111-1111-4111-8111-111111111111"

        class StubClient:
            def call(self, method: str, path: str, **kwargs):  # type: ignore[no-untyped-def]
                calls.append((method, path, kwargs))
                if method == "GET":
                    return {"id": "task-1", "version": 3, "claimed_by": "agent-1"}, {}
                return {"id": "task-1", "version": 4}, {}

        with mock.patch.object(helper.uuid, "uuid4", return_value=uuid.UUID(fixed)):
            result = helper.cmd_renew(
                StubClient(), argparse.Namespace(task="TC-1", lease_seconds=600, operation_id=None)  # type: ignore[arg-type]
            )
        self.assertEqual(calls[1][0:2], ("POST", "/tasks/task-1/renew"))
        self.assertEqual(calls[1][2]["if_match"], 3)
        self.assertEqual(calls[1][2]["idempotency_key"], fixed)
        self.assertEqual(result["operation_id"], fixed)

    def test_dependency_add_and_remove_use_task_version_and_uuid_key(self) -> None:
        calls: list[tuple[str, str, dict[str, object]]] = []
        fixed = "22222222-2222-4222-8222-222222222222"

        class StubClient:
            def call(self, method: str, path: str, **kwargs):  # type: ignore[no-untyped-def]
                calls.append((method, path, kwargs))
                if method == "GET":
                    return {"id": "task-1", "key": "TC-1", "version": 7}, {}
                return {"id": "task-1", "version": 8}, {}

        add_args = argparse.Namespace(task="TC-1", prerequisite="TC-2", operation_id=None)
        remove_args = argparse.Namespace(task="TC-1", prerequisite="TC-2", operation_id=None)
        with mock.patch.object(helper.uuid, "uuid4", return_value=uuid.UUID(fixed)):
            helper.cmd_dependency_add(StubClient(), add_args)  # type: ignore[arg-type]
            helper.cmd_dependency_remove(StubClient(), remove_args)  # type: ignore[arg-type]
        self.assertEqual(calls[1][0:2], ("POST", "/tasks/task-1/dependencies"))
        self.assertEqual(calls[1][2]["body"], {"prerequisite": "TC-2"})
        self.assertEqual(calls[1][2]["if_match"], 7)
        self.assertEqual(calls[1][2]["idempotency_key"], fixed)
        self.assertEqual(calls[3][0:2], ("DELETE", "/tasks/task-1/dependencies/TC-2"))
        self.assertEqual(calls[3][2]["if_match"], 7)
        self.assertEqual(calls[3][2]["idempotency_key"], fixed)

    def test_timeline_preserves_opaque_before_cursor(self) -> None:
        paths: list[str] = []

        class StubClient:
            def call(self, _method: str, path: str, **_kwargs):  # type: ignore[no-untyped-def]
                paths.append(path)
                if "before=" not in path:
                    return {"data": [{"id": "event-1"}], "next_cursor": "opaque/cursor"}, {}
                return {"data": [{"id": "event-2"}], "next_cursor": ""}, {}

        result = helper.cmd_timeline(
            StubClient(),
            argparse.Namespace(task="TC-1", project=None, before="", kind="comment", limit=1, all=True),  # type: ignore[arg-type]
        )
        self.assertEqual([item["id"] for item in result["data"]], ["event-1", "event-2"])
        self.assertIn("before=opaque%2Fcursor", paths[1])
        self.assertEqual(result["next_cursor"], "")

    def test_events_follows_monotonic_cursor(self) -> None:
        paths: list[str] = []

        class StubClient:
            def call(self, _method: str, path: str, **_kwargs):  # type: ignore[no-untyped-def]
                paths.append(path)
                if "after=0" in path:
                    return {"data": [{"cursor": 1}], "next_cursor": "2"}, {}
                return {"data": [{"cursor": 3}], "next_cursor": ""}, {}

        result = helper.cmd_events(
            StubClient(), argparse.Namespace(after=0, project="TC", limit=1, all=True)  # type: ignore[arg-type]
        )
        self.assertEqual(len(result["data"]), 2)
        self.assertIn("after=2", paths[1])

    def test_events_rejects_repeated_cursor_without_looping(self) -> None:
        class StubClient:
            def call(self, _method: str, _path: str, **_kwargs):  # type: ignore[no-untyped-def]
                return {"data": [{"cursor": 1}], "next_cursor": "1"}, {}

        with self.assertRaisesRegex(helper.HelmError, "repeated cursor"):
            helper.cmd_events(StubClient(), argparse.Namespace(after=0, project=None, limit=1, all=True))  # type: ignore[arg-type]

    def test_timeline_rejects_repeated_opaque_cursor_without_looping(self) -> None:
        class StubClient:
            def call(self, _method: str, _path: str, **_kwargs):  # type: ignore[no-untyped-def]
                return {"data": [{"id": "event-1"}], "next_cursor": "same"}, {}

        with self.assertRaisesRegex(helper.HelmError, "repeated cursor"):
            helper.cmd_timeline(
                StubClient(),
                argparse.Namespace(task="TC-1", project=None, before="", kind=None, limit=1, all=True),  # type: ignore[arg-type]
            )

    def test_issues_support_filters_and_cursor_pages(self) -> None:
        paths: list[str] = []

        class StubClient:
            def call(self, _method: str, path: str, **_kwargs):  # type: ignore[no-untyped-def]
                paths.append(path)
                if "cursor=opaque" not in path:
                    return {"data": [{"id": "bug-1"}], "next_cursor": "opaque"}, {}
                return {"data": [{"id": "bug-2"}], "next_cursor": ""}, {}

        result = helper.cmd_issues(
            StubClient(),
            argparse.Namespace(
                project="TC",
                state=None,
                column=None,
                priority="high",
                severity="untriaged",
                label=None,
                assignee=None,
                reporter=None,
                resolution="unresolved",
                agent_state=None,
                action_needed="true",
                query="crash",
                updated_after=None,
                cursor="",
                limit=1,
                all=True,
            ),  # type: ignore[arg-type]
        )
        self.assertEqual([item["id"] for item in result["data"]], ["bug-1", "bug-2"])
        self.assertIn("severity=untriaged", paths[0])
        self.assertIn("cursor=opaque", paths[1])

    def test_bug_report_and_lifecycle_actions_send_structured_payloads(self) -> None:
        calls: list[tuple[str, str, dict[str, object]]] = []
        fixed = "33333333-3333-4333-8333-333333333333"

        class StubClient:
            def call(self, method: str, path: str, **kwargs):  # type: ignore[no-untyped-def]
                calls.append((method, path, kwargs))
                if method == "GET" and path == "/projects?limit=200":
                    return {"data": [{"id": "project-1", "key": "TC"}]}, {}
                if method == "GET":
                    return {"id": "bug-1", "version": 2, "kind": "bug"}, {}
                return {"id": "bug-1", "version": 3}, {}

        report_args = argparse.Namespace(
            project="TC",
            title="Crash",
            actual_behavior="It exits",
            expected_behavior="It completes",
            reproduction_steps=None,
            environment=None,
            affected_version=None,
            severity="s2",
            description=None,
            priority="high",
            column=None,
            assignee=None,
            operation_id=None,
        )
        triage_args = argparse.Namespace(task="TC-1", severity="s2", priority=None, assignee=None, column=None, operation_id=None)
        resolve_args = argparse.Namespace(task="TC-1", resolution="fixed", duplicate_of=None, note=None, operation_id=None)
        with mock.patch.object(helper.uuid, "uuid4", return_value=uuid.UUID(fixed)):
            helper.cmd_bug_report(StubClient(), report_args)  # type: ignore[arg-type]
            helper.cmd_bug_triage(StubClient(), triage_args)  # type: ignore[arg-type]
            helper.cmd_bug_resolve(StubClient(), resolve_args)  # type: ignore[arg-type]
        report = next(entry for entry in calls if entry[1] == "/projects/project-1/tasks")
        self.assertEqual(report[2]["body"]["kind"], "bug")
        self.assertEqual(report[2]["body"]["bug"]["actual_behavior"], "It exits")
        self.assertEqual(report[2]["idempotency_key"], fixed)
        triage = next(entry for entry in calls if entry[1] == "/tasks/bug-1/triage")
        self.assertEqual(triage[2]["if_match"], 2)
        self.assertEqual(triage[2]["body"], {"severity": "s2"})
        resolve = next(entry for entry in calls if entry[1] == "/tasks/bug-1/resolve")
        self.assertEqual(resolve[2]["body"], {"resolution": "fixed"})

    def test_bug_duplicate_and_reopen_send_structured_payloads(self) -> None:
        calls: list[tuple[str, str, dict[str, object]]] = []
        fixed = "44444444-4444-4444-8444-444444444444"

        class StubClient:
            def call(self, method: str, path: str, **kwargs):  # type: ignore[no-untyped-def]
                calls.append((method, path, kwargs))
                if method == "GET":
                    return {"id": "bug-1", "version": 8, "kind": "bug"}, {}
                return {"id": "bug-1", "version": 9, "kind": "bug"}, {}

        duplicate_args = argparse.Namespace(
            task="TC-2",
            duplicate_of="TC-3",
            note="Same regression",
            operation_id=None,
        )
        reopen_args = argparse.Namespace(
            task="TC-2",
            reason="The regression remains reproducible",
            operation_id=None,
        )
        with mock.patch.object(helper.uuid, "uuid4", return_value=uuid.UUID(fixed)):
            duplicate = helper.cmd_bug_duplicate(StubClient(), duplicate_args)  # type: ignore[arg-type]
            reopen = helper.cmd_bug_reopen(StubClient(), reopen_args)  # type: ignore[arg-type]

        self.assertEqual(duplicate["operation_id"], fixed)
        self.assertEqual(reopen["operation_id"], fixed)
        self.assertEqual(calls[1][0:2], ("POST", "/tasks/bug-1/resolve"))
        self.assertEqual(
            calls[1][2]["body"],
            {"resolution": "duplicate", "duplicate_of": "TC-3", "note": "Same regression"},
        )
        self.assertEqual(calls[1][2]["if_match"], 8)
        self.assertEqual(calls[3][0:2], ("POST", "/tasks/bug-1/reopen"))
        self.assertEqual(calls[3][2]["body"], {"reason": "The regression remains reproducible"})
        self.assertEqual(calls[3][2]["if_match"], 8)
