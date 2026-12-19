#!/usr/bin/env python3
"""Codex lifecycle hooks for the Helm agent-work pulse.

Hooks are deliberately conservative: they read/write only the private,
allowlisted session state and may verify and renew a live admission. They never
invent progress, comments, completion, or block actions on behalf of an agent.
Screenshot evidence is an explicit CLI action; hooks never capture or upload
images. This script updates with the complete skill from GitHub main; its
configured command path remains stable.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from typing import Any, Callable, Mapping
from urllib.parse import quote

import helm_session
import helm
import helm_lease


FOCUS_REMINDER = (
    "For substantive project work, use Helm's Focus discovery guidance before "
    "proposing new Backlog work; preserve the user's explicit task scope."
)


def _startup_output(context: str = FOCUS_REMINDER) -> dict[str, Any]:
    return {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": context}}


_EVENT_ALIASES = {
    "session_start": "SessionStart",
    "sessionstart": "SessionStart",
    "post_tool_use": "PostToolUse",
    "posttooluse": "PostToolUse",
    "pre_compact": "PreCompact",
    "precompact": "PreCompact",
    "stop": "Stop",
}


def _event_name(event: Mapping[str, Any], explicit: str | None = None) -> str:
    raw = explicit
    if raw is None:
        for key in ("hook_event_name", "hookEventName", "event_name", "event", "type", "name"):
            candidate = event.get(key)
            if isinstance(candidate, str) and candidate.strip():
                raw = candidate
                break
    normalized = str(raw or "").strip().replace("-", "_").replace(" ", "_").casefold()
    return _EVENT_ALIASES.get(normalized, str(raw or "").strip())


def parse_event(raw: str | bytes) -> dict[str, Any]:
    """Parse one hook JSON object without retaining the raw payload."""

    try:
        value = json.loads(raw)
    except (TypeError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("hook event is not valid JSON") from exc
    if not isinstance(value, dict):
        raise ValueError("hook event must be a JSON object")
    return value


def _is_compact(event: Mapping[str, Any]) -> bool:
    for key in ("source", "reason", "trigger", "compact_reason"):
        value = event.get(key)
        if isinstance(value, str) and value.strip().casefold() in {"compact", "compaction", "precompact"}:
            return True
    return False


def _context(state: helm_session.SessionState, *, compact: bool = False) -> str:
    task = state.task_key or state.task_id
    project = f" in project {state.project_id}" if state.project_id else ""
    checkpoint = ""
    if state.checkpoint_completed is not None and state.checkpoint_total is not None:
        checkpoint = f"; checkpoints {state.checkpoint_completed}/{state.checkpoint_total}"
    prefix = "Recovered" if compact else "Active"
    reminder = "; publish the initial structured progress snapshot before heartbeat" if not state.snapshot_ready else ""
    return f"{prefix} Helm task {task}{project}: agent state {state.agent_state}{checkpoint}; operation {state.operation_id}{reminder}."


def _agent_notes_context(state: helm_session.SessionState, config: helm.Config | None = None) -> str:
    """Fetch fresh bounded task memory without persisting note bodies locally."""

    client = helm.Client(config or helm.load_config(), timeout=2, retries=0)
    payload, _ = client.call("GET", f"/tasks/{quote(state.task_id, safe='')}/agent-notes")
    notes = payload.get("data", []) if isinstance(payload, dict) else []
    if not isinstance(notes, list):
        raise ValueError("unexpected agent note collection")
    labels = {"known_issue": "Known issue", "rejected_approach": "Rejected approach", "constraint": "Constraint", "workaround": "Workaround"}
    lines: list[str] = []
    for note in notes[:6]:
        if not isinstance(note, Mapping):
            continue
        body = str(note.get("body", "")).strip().replace("\r", " ").replace("\n", " ")[:500]
        if body:
            lines.append(f"- [{labels.get(str(note.get('category', '')), 'Agent note')}] {body}")
    return "Active agent notes (review before continuing):\n" + "\n".join(lines) if lines else "Active agent notes: none."


def _safe_empty() -> dict[str, Any]:
    return {}


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().casefold() in {"1", "true", "yes", "on"}
    return False


def _interval_seconds(environ: Mapping[str, str] | None = None) -> float:
    environ = os.environ if environ is None else environ
    for key in (
        "HELM_HEARTBEAT_INTERVAL_SECONDS",
        "HELM_HEARTBEAT_INTERVAL",
        "TC_ROADMAP_HEARTBEAT_INTERVAL_SECONDS",
        "TC_ROADMAP_HEARTBEAT_INTERVAL",
    ):
        raw = str(environ.get(key, "")).strip()
        if not raw:
            continue
        try:
            value = float(raw)
        except ValueError:
            break
        if value >= 0:
            return value
        break
    return helm_session.HEARTBEAT_INTERVAL_SECONDS


def _warning(exc: BaseException) -> None:
    print(helm_session.warning(exc), file=sys.stderr)


def _heartbeat(store: helm_session.StateStore, *, now: datetime | None = None, config: helm.Config | None = None) -> helm_session.HeartbeatResult:
    """Run a due liveness heartbeat with the client built only after state is ready."""

    def send(task_id: str, operation_id: str) -> Any:
        client = helm.Client(config or helm.load_config(), agent_session_id=helm._agent_session_id(fallback=store.key),
                             timeout=2, retries=0)
        # Heartbeat is intentionally no-If-Match and no-idempotency. The
        # endpoint only touches an agent-work liveness timestamp and is safe to
        # replay.
        return client.call(
            "POST",
            "/tasks/" + quote(task_id, safe="") + "/heartbeat",
            body={"operation_id": operation_id},
        )

    return store.heartbeat_if_due(
        send,
        interval_seconds=_interval_seconds(),
        now=now,
    )


def _task_is_terminal_and_unclaimed(task: Any) -> bool:
    if not isinstance(task, Mapping):
        return False
    semantic = task.get("semantic_state")
    column = task.get("column")
    if not isinstance(semantic, str) and isinstance(column, Mapping):
        semantic = column.get("semantic_state")
    if semantic not in {"completed", "blocked"} or task.get("claimed_by"):
        return False
    claim = task.get("claim")
    return not isinstance(claim, Mapping) or claim.get("status") != "active"


def _reconcile_terminal_state(store: helm_session.StateStore, state: helm_session.SessionState, config: helm.Config | None = None) -> bool:
    """Clear stale local state when the server already finalized its task."""

    session = helm._agent_session_id(fallback=store.key)
    client = helm.Client(config or helm.load_config(), agent_session_id=session, timeout=2, retries=0)
    record = helm._admission_record(config, session, state.task_id) if config else {}
    if record:
        try:
            helm_lease.current(client, state, record)
        except helm_lease.AuthorityLost:
            return store.clear_matching(task_id=state.task_id)
        return False
    payload, _ = client.call("GET", "/tasks/" + quote(state.task_id, safe=""))
    if not _task_is_terminal_and_unclaimed(payload) and (not config or helm._active_claim(payload)):
        return False
    return store.clear_matching(task_id=state.task_id, operation_id=None)


def handle_event(
    event: Mapping[str, Any],
    *,
    event_name: str | None = None,
    now: datetime | None = None,
    config: helm.Config | None = None,
    store_factory: Callable[[Mapping[str, Any]], helm_session.StateStore | None] | None = None,
    heartbeat_fn: Callable[[helm_session.StateStore], helm_session.HeartbeatResult] | None = None,
    notes_fn: Callable[[helm_session.SessionState], str] | None = None,
    reconcile_fn: Callable[[helm_session.StateStore, helm_session.SessionState], bool] | None = None,
) -> dict[str, Any]:
    """Handle a parsed hook event and return protocol JSON.

    Every error is intentionally fail-open. The hook must never prevent the
    user from continuing because credentials, the local state directory, or
    the Helm service is unavailable.
    """

    if not isinstance(event, Mapping):
        return _safe_empty()
    name = _event_name(event, event_name)
    if name not in {"SessionStart", "PostToolUse", "PreCompact", "Stop"}:
        return _safe_empty()
    if name == "Stop" and _truthy(event.get("stop_hook_active")):
        return _safe_empty()
    # The static reminder is independent of local task mapping and credentials.
    # Preserve it even when private recovery metadata cannot be loaded.
    fallback = _startup_output() if name == "SessionStart" else _safe_empty()
    try:
        store = (store_factory or helm_session.StateStore.from_event)(event)
    except Exception as exc:
        _warning(exc)
        return fallback
    if store is None:
        return fallback

    try:
        if name == "SessionStart":
            state = store.load()
            if state is None:
                return fallback
            context = FOCUS_REMINDER + "\n" + _context(state, compact=_is_compact(event))
            if config and state.agent_state in {"working", "verifying"}:
                try:
                    if _reconcile_terminal_state(store, state, config):
                        return _startup_output(FOCUS_REMINDER + "\nPrevious Helm admission ended. Check the task before fresh admission.")
                except (helm.HelmError, OSError):
                    return _startup_output(context + "\nHelm authority is unverified. Confirm live admission before continuing.")
            try:
                context += "\n" + (notes_fn(state) if notes_fn else _agent_notes_context(state, config))
            except Exception as exc:
                _warning(exc)
                context += "\nAgent notes could not be refreshed; check the task before continuing."
            return _startup_output(context)

        if name in {"PostToolUse", "PreCompact"}:
            state = store.load()
            if state is None:
                return _safe_empty()
            # A waiting/handoff state is a deliberate pause/handoff and should
            # not be kept alive by automatic hook activity. Before the initial
            # structured snapshot, expose only a concise reminder at events
            # that can accept context; never send a rejected heartbeat.
            if not state.snapshot_ready:
                if name == "PostToolUse":
                    return {
                        "hookSpecificOutput": {
                            "hookEventName": "PostToolUse",
                            "additionalContext": _context(state),
                        }
                    }
                return _safe_empty()
            if state.agent_state not in {"working", "verifying"}:
                return _safe_empty()
            if heartbeat_fn is not None:
                # Test/integration doubles represent the network send. Keep
                # the real locked due-check around them so injected clients
                # observe the same concurrency/throttle behavior.
                store.heartbeat_if_due(
                    lambda _task, _operation: heartbeat_fn(store),
                    interval_seconds=_interval_seconds(),
                    now=now,
                )
            else:
                if name == "PostToolUse" and config:
                    session = helm._agent_session_id(fallback=store.key)
                    client = helm.Client(config, agent_session_id=session, timeout=2, retries=0)
                    try:
                        if not helm_lease.check_activity(client, state, event, interval=_interval_seconds()):
                            return _safe_empty()
                    except helm_lease.AuthorityLost:
                        store.clear_matching(task_id=state.task_id)
                        return {"hookSpecificOutput": {"hookEventName": name,
                                "additionalContext": "Helm authority ended. Stop work and verify fresh admission."}}
                    except helm.HelmError:
                        print("helm: could not verify the lease. Check the deadline before continuing", file=sys.stderr)
                        return _safe_empty()
                _heartbeat(store, now=now, config=config)
            return _safe_empty()

        state = store.load()
        if state is not None and state.agent_state in {"working", "verifying"}:
            reconciled = reconcile_fn(store, state) if reconcile_fn else _reconcile_terminal_state(store, state, config)
            if reconciled:
                return _safe_empty()
        should_block, state = store.stop_decision()
        if should_block and state is not None:
            task = state.task_key or state.task_id
            return {
                "decision": "block",
                "reason": f"Helm task {task} is still marked {state.agent_state}; complete it, block it, or publish structured waiting/handoff progress before stopping.",
            }
        return _safe_empty()
    except (helm_session.SessionStateError, helm.HelmError, OSError) as exc:
        _warning(exc)
        return fallback
    except Exception as exc:  # pragma: no cover - final fail-open boundary
        # Hook integrations should never expose a traceback, credential, or
        # event payload if an unexpected library failure occurs.
        _warning(exc)
        return fallback


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--event", help="Override the event name in the JSON payload")
    return parser


def _profile_warning(identifier: str | None, *, broken: bool) -> None:
    """Deduplicate startup warnings across compaction and hook restarts."""
    if identifier:
        try:
            directory = helm_session.default_state_dir() / "profile-warnings"
            marker = directory / (helm_session.session_key(identifier) + ".lock")
            if not broken and not marker.exists():
                return
            helm_session._check_directory(directory, create=True)
            with helm_session._locked(marker) as descriptor:
                if not broken:
                    os.ftruncate(descriptor, 0)
                elif os.fstat(descriptor).st_size:
                    return
                else:
                    os.write(descriptor, b"1")
        except (helm_session.SessionStateError, OSError):
            pass
    if broken:
        print("helm: invalid credential profile. Run helm.py config-check offline. Hooks are paused", file=sys.stderr)


def _configured_event(event: Mapping[str, Any], explicit: str | None) -> dict[str, Any]:
    """Unconfigured hooks do nothing. Report a broken profile once at startup."""
    if _truthy(os.environ.get("HELM_HOOKS_DISABLED")) or not helm.profile_configured():
        return {}
    name = _event_name(event, explicit)
    identifier = helm_session.hook_identifier(event)
    try:
        config = helm.load_config()
    except helm.HelmError:
        if name == "SessionStart":
            _profile_warning(identifier, broken=True)
        return {}
    if name == "SessionStart":
        _profile_warning(identifier, broken=False)
    if not identifier:
        return _startup_output() if name == "SessionStart" else {}
    runtime = helm_session.session_identifier()
    if runtime and identifier != runtime:
        return {}
    session_id = helm._agent_session_id(fallback=helm_session.session_key(identifier))
    with helm._session_operation(config, session_id):
        store = helm._profile_store(config, identifier)
        return handle_event(event, event_name=name, store_factory=lambda _event: store, config=config)


def main(argv: list[str] | None = None) -> int:
    try:
        args = build_parser().parse_args(argv)
        value = parse_event(sys.stdin.buffer.read())
        result = _configured_event(value, args.event)
    except Exception as exc:
        _warning(exc)
        result = _safe_empty()
    json.dump(result, sys.stdout, ensure_ascii=False, separators=(",", ":"))
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
