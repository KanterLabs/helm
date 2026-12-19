"""Audit discovery, evidence and verdicts."""

from __future__ import annotations

import argparse
import json

import helm as helper


class AuditCases:
    def test_audit_parser_supports_default_and_repeatable_semantic_states(self) -> None:
        default = helper.build_parser().parse_args(["audit", "--project", "TC"])
        self.assertIsNone(default.states)
        self.assertEqual(default.page_size, 200)
        self.assertEqual(default.evidence_limit, helper.AUDIT_MAX_EVIDENCE_ITEMS)

        selected = helper.build_parser().parse_args(
            [
                "audit",
                "--project",
                "TC",
                "--state",
                "ready",
                "--semantic-state",
                "blocked",
                "--limit",
                "2",
                "--evidence-limit",
                "1",
            ]
        )
        self.assertEqual(selected.states, ["ready", "blocked"])
        self.assertEqual(selected.page_size, 2)
        self.assertEqual(selected.evidence_limit, 1)

    def test_audit_terminal_lifecycle_precedes_historical_work_signals(self) -> None:
        completed = helper._audit_classification(
            "completed",
            {"status": "unclaimed"},
            {"state": "verifying"},
            "stale",
            "2026-09-17T00:00:00Z",
        )
        self.assertEqual(completed[:3], ("correct", "completed", 0.95))

        blocked = helper._audit_classification(
            "blocked",
            {"status": "unclaimed"},
            {"state": "handoff"},
            "stale",
            None,
        )
        self.assertEqual(blocked[:3], ("correct", "blocked", 0.92))

    def test_audit_follows_every_task_page_and_uses_get_only(self) -> None:
        calls: list[tuple[str, str, dict[str, object]]] = []
        backlog_one = {"id": "backlog-1", "key": "TC-1", "column_id": "column-backlog", "version": 3, "title": "One", "description": "Goal: one", "priority": "normal"}
        backlog_two = {"id": "backlog-2", "key": "TC-2", "column_id": "column-backlog", "version": 4, "title": "Two", "description": "Goal: two", "priority": "high"}
        active = {"id": "active-1", "key": "TC-3", "column_id": "column-active", "version": 5, "title": "Three", "description": "Goal: three", "priority": "urgent"}

        class StubClient:
            def call(self, method: str, path: str, **kwargs):  # type: ignore[no-untyped-def]
                calls.append((method, path, kwargs))
                if path == "/projects?limit=200":
                    return {"data": [{"id": "project-1", "key": "TC"}]}, {}
                if path == "/projects/project-1/columns?limit=1":
                    return {
                        "data": [
                            {"id": "column-backlog", "project_id": "project-1", "name": "Backlog", "semantic_state": "backlog"},
                            {"id": "column-active", "project_id": "project-1", "name": "In Progress", "semantic_state": "active"},
                        ]
                    }, {}
                if "state=backlog" in path and "cursor=" not in path:
                    return {"data": [backlog_one], "next_cursor": "backlog-page-2"}, {}
                if "state=backlog" in path and "cursor=backlog-page-2" in path:
                    return {"data": [backlog_two], "next_cursor": ""}, {}
                if "state=active" in path:
                    return {"data": [active], "next_cursor": ""}, {}
                if path.startswith("/tasks/") and "/comments" in path:
                    return {"data": [], "next_cursor": ""}, {}
                raise AssertionError(f"unexpected audit path: {path}")

        result = helper.cmd_audit(
            StubClient(), argparse.Namespace(project="TC", states=None, page_size=1, evidence_limit=0)  # type: ignore[arg-type]
        )
        self.assertEqual([item["key"] for item in result["tasks"]], ["TC-1", "TC-2", "TC-3"])
        self.assertEqual(result["states"], ["backlog", "active"])
        self.assertTrue(result["read_only"])
        self.assertTrue(any("cursor=backlog-page-2" in path for _, path, _ in calls))
        self.assertTrue(calls)
        self.assertTrue(all(method == "GET" for method, _path, _kwargs in calls))

    def test_audit_redacts_and_bounds_task_and_comment_evidence(self) -> None:
        calls: list[str] = []
        secret = "super-secret-token-value"
        task = {
            "id": "task-1",
            "key": "TC-1",
            "column_id": "column-active",
            "version": 9,
            "title": "Inspect credentials",
            "description": "Goal: Bearer " + secret + "\n\nAcceptance criteria\n- [ ] password=" + secret + "\n" + ("x" * 5000),
            "priority": "normal",
            "agent_work": {
                "operation_id": "audit-1",
                "actor_id": "agent-1",
                "state": "working",
                "summary": "Authorization: Bearer " + secret,
                "updated_at": "2026-01-01T00:00:00Z",
                "stale": True,
                "checkpoint_refs": ["safe-ref"],
            },
        }
        comments = [
            {"id": f"comment-{index}", "actor_id": "agent-1", "created_at": f"2026-01-01T00:00:{index:02d}Z", "body": secret if index == 6 else f"evidence {index}"}
            for index in range(7)
        ]

        class StubClient:
            def call(self, method: str, path: str, **kwargs):  # type: ignore[no-untyped-def]
                if method != "GET":
                    raise AssertionError(f"audit used non-GET method: {method}")
                calls.append(path)
                if path == "/projects?limit=200":
                    return {"data": [{"id": "project-1", "key": "TC"}]}, {}
                if path == "/projects/project-1/columns?limit=2":
                    return {"data": [{"id": "column-active", "project_id": "project-1", "name": "In Progress", "semantic_state": "active"}]}, {}
                if "state=backlog" in path:
                    return {"data": [], "next_cursor": ""}, {}
                if "state=active" in path:
                    return {"data": [task], "next_cursor": ""}, {}
                if path.startswith("/tasks/task-1/comments?limit=2") and "cursor=" not in path:
                    return {"data": comments[:2], "next_cursor": "comment-page-2"}, {}
                if "cursor=comment-page-2" in path:
                    return {"data": comments[2:4], "next_cursor": "comment-page-3"}, {}
                if "cursor=comment-page-3" in path:
                    return {"data": comments[4:], "next_cursor": ""}, {}
                raise AssertionError(f"unexpected audit path: {path}")

        result = helper.cmd_audit(
            StubClient(), argparse.Namespace(project="TC", states=None, page_size=2, evidence_limit=2)  # type: ignore[arg-type]
        )
        audited = result["tasks"][0]
        encoded = json.dumps(audited)
        self.assertNotIn(secret, encoded)
        self.assertNotIn("Authorization", encoded)
        self.assertLessEqual(len(audited["evidence"]), helper.AUDIT_MAX_EVIDENCE_ITEMS)
        self.assertLessEqual(len(audited["description"]), helper.AUDIT_MAX_TEXT)
        self.assertLessEqual(len(audited["goal"]), helper.AUDIT_MAX_TEXT)
        self.assertLessEqual(len(audited["acceptance_criteria"]), helper.AUDIT_MAX_EVIDENCE_REFS)
        self.assertEqual(audited["liveness"]["state"], "stale")
        self.assertIn("warning only", " ".join(audited["warnings"]))
        self.assertTrue(calls)

    def test_audit_rubric_states_and_conservative_liveness_verdicts(self) -> None:
        future = "2999-01-01T00:00:00Z"
        tasks = [
            {
                "id": "backlog-claimed",
                "key": "TC-1",
                "column_id": "column-backlog",
                "version": 1,
                "title": "Claimed",
                "description": "Goal: claimed",
                "priority": "high",
                "claimed_by": "agent-1",
                "claim_expires_at": future,
                "agent_work": {"operation_id": "run-1", "actor_id": "agent-1", "state": "working", "summary": "Working", "updated_at": future, "stale": False},
            },
            {
                "id": "active-stale",
                "key": "TC-2",
                "column_id": "column-active",
                "version": 2,
                "title": "Stale",
                "description": "Goal: stale",
                "priority": "normal",
                "agent_work": {"operation_id": "run-2", "actor_id": "agent-2", "state": "working", "summary": "Old", "updated_at": "2026-01-01T00:00:00Z", "stale": True},
            },
            {
                "id": "active-missing",
                "key": "TC-3",
                "column_id": "column-active",
                "version": 3,
                "title": "Missing",
                "description": "Goal: missing",
                "priority": "normal",
            },
        ]

        class StubClient:
            def call(self, method: str, path: str, **kwargs):  # type: ignore[no-untyped-def]
                if method != "GET":
                    raise AssertionError(f"audit used non-GET method: {method}")
                if path == "/projects?limit=200":
                    return {"data": [{"id": "project-1", "key": "TC"}]}, {}
                if path == "/projects/project-1/columns?limit=200":
                    return {
                        "data": [
                            {"id": "column-backlog", "name": "Backlog", "semantic_state": "backlog"},
                            {"id": "column-active", "name": "In Progress", "semantic_state": "active"},
                        ]
                    }, {}
                if "state=backlog" in path:
                    return {"data": [tasks[0]], "next_cursor": ""}, {}
                if "state=active" in path:
                    return {"data": tasks[1:], "next_cursor": ""}, {}
                raise AssertionError(f"unexpected audit path: {path}")

        result = helper.cmd_audit(
            StubClient(), argparse.Namespace(project="TC", states=None, page_size=200, evidence_limit=0)  # type: ignore[arg-type]
        )
        by_key = {task["key"]: task for task in result["tasks"]}
        self.assertEqual(by_key["TC-1"]["verdict"], "move_proposed")
        self.assertEqual(by_key["TC-1"]["suggested_semantic_state"], "active")
        self.assertEqual(by_key["TC-2"]["verdict"], "needs_attention")
        self.assertEqual(by_key["TC-2"]["suggested_semantic_state"], "active")
        self.assertEqual(by_key["TC-3"]["verdict"], "needs_attention")
        self.assertEqual(by_key["TC-3"]["suggested_semantic_state"], "active")
        self.assertEqual(result["rubric"]["allowed_verdicts"], ["correct", "needs_attention", "move_proposed"])
        self.assertTrue(any("stale or missing" in constraint.lower() for constraint in result["rubric"]["constraints"]))
