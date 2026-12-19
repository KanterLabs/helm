"""Allowlisted session metadata and validation shared by the CLI and hooks."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Mapping


SCHEMA_VERSION = 1
MAX_TEXT_LENGTH = 256
MAX_OPERATION_ID_LENGTH = 128
MAX_TIMESTAMP_LENGTH = 64

_AGENT_STATES = frozenset(("working", "waiting", "verifying", "handoff"))
_SAFE_IDENTIFIER_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_.:/")
_STATE_FIELDS = frozenset(
    {
        "schema",
        "task_id",
        "task_key",
        "project_id",
        "operation_id",
        "agent_state",
        "checkpoint_completed",
        "checkpoint_total",
        "last_progress_at",
        "last_heartbeat_at",
        "snapshot_ready",
    }
)


class SessionStateError(RuntimeError):
    """A local state error safe for callers to report without sensitive data."""


@dataclass
class SessionState:
    """The allowlisted state persisted for one Codex session."""

    schema: int = SCHEMA_VERSION
    task_id: str = ""
    task_key: str = ""
    project_id: str = ""
    operation_id: str = ""
    agent_state: str = "working"
    checkpoint_completed: int | None = None
    checkpoint_total: int | None = None
    last_progress_at: str | None = None
    last_heartbeat_at: str | None = None
    # A heartbeat is valid only after the server has a matching structured
    # snapshot. This remains safe metadata and prevents an early hook pulse
    # from being rejected by the heartbeat endpoint.
    snapshot_ready: bool = False

    def to_dict(self) -> dict[str, Any]:
        return _validate_state(
            {
                "schema": self.schema,
                "task_id": self.task_id,
                "task_key": self.task_key,
                "project_id": self.project_id,
                "operation_id": self.operation_id,
                "agent_state": self.agent_state,
                "checkpoint_completed": self.checkpoint_completed,
                "checkpoint_total": self.checkpoint_total,
                "last_progress_at": self.last_progress_at,
                "last_heartbeat_at": self.last_heartbeat_at,
                "snapshot_ready": self.snapshot_ready,
            }
        )

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "SessionState":
        normalized = _validate_state(value)
        return cls(**normalized)


def _safe_text(value: Any, field_name: str, *, max_length: int = MAX_TEXT_LENGTH, required: bool = False) -> str:
    if not isinstance(value, str):
        raise SessionStateError(f"local state field {field_name} is invalid")
    value = value.strip()
    if required and not value:
        raise SessionStateError(f"local state field {field_name} is missing")
    if len(value) > max_length or any(ord(char) < 0x20 or ord(char) == 0x7F for char in value):
        raise SessionStateError(f"local state field {field_name} is invalid")
    return value


def _safe_identifier(value: Any, field_name: str, *, max_length: int = MAX_TEXT_LENGTH, required: bool = False) -> str:
    value = _safe_text(value, field_name, max_length=max_length, required=required)
    if value and any(char not in _SAFE_IDENTIFIER_CHARS for char in value):
        raise SessionStateError(f"local state field {field_name} is invalid")
    return value


def _timestamp(value: Any, field_name: str) -> str | None:
    if value is None or value == "":
        return None
    value = _safe_text(value, field_name, max_length=MAX_TIMESTAMP_LENGTH)
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise SessionStateError(f"local state field {field_name} is invalid") from exc
    if parsed.tzinfo is None:
        raise SessionStateError(f"local state field {field_name} is invalid")
    return value


def _validate_state(value: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise SessionStateError("local state must contain an object")
    unknown = set(value) - _STATE_FIELDS
    if unknown:
        # Do not echo field names: a future caller might accidentally supply a
        # sensitive key and even the key itself should not reach hook output.
        raise SessionStateError("local state contains unsupported metadata")
    schema = value.get("schema", SCHEMA_VERSION)
    if schema != SCHEMA_VERSION:
        raise SessionStateError("local state schema is unsupported")
    task_id = _safe_identifier(value.get("task_id", ""), "task_id", required=True)
    task_key = _safe_identifier(value.get("task_key", ""), "task_key", required=False)
    project_id = _safe_identifier(value.get("project_id", ""), "project_id", required=True)
    operation_id = _safe_identifier(value.get("operation_id", ""), "operation_id", max_length=MAX_OPERATION_ID_LENGTH, required=True)
    agent_state = _safe_identifier(value.get("agent_state", "working"), "agent_state", required=True)
    if agent_state not in _AGENT_STATES:
        raise SessionStateError("local state agent state is unsupported")

    completed = value.get("checkpoint_completed")
    total = value.get("checkpoint_total")
    if completed is not None and (isinstance(completed, bool) or not isinstance(completed, int)):
        raise SessionStateError("local state checkpoint count is invalid")
    if total is not None and (isinstance(total, bool) or not isinstance(total, int)):
        raise SessionStateError("local state checkpoint count is invalid")
    if (completed is None) != (total is None):
        raise SessionStateError("local state checkpoint counts must be paired")
    if total is not None and (total < 1 or total > 100 or completed < 0 or completed > total):
        raise SessionStateError("local state checkpoint count is invalid")

    snapshot_ready = value.get("snapshot_ready", False)
    if not isinstance(snapshot_ready, bool):
        raise SessionStateError("local state flag is invalid")
    if snapshot_ready and agent_state not in {"working", "waiting", "verifying", "handoff"}:
        raise SessionStateError("local state snapshot flag is invalid")

    return {
        "schema": SCHEMA_VERSION,
        "task_id": task_id,
        "task_key": task_key,
        "project_id": project_id,
        "operation_id": operation_id,
        "agent_state": agent_state,
        "checkpoint_completed": completed,
        "checkpoint_total": total,
        "last_progress_at": _timestamp(value.get("last_progress_at"), "last_progress_at"),
        "last_heartbeat_at": _timestamp(value.get("last_heartbeat_at"), "last_heartbeat_at"),
        "snapshot_ready": snapshot_ready,
    }
