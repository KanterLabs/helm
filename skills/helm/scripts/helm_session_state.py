"""Best-effort local lifecycle state persistence."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import argparse
import hashlib
import json
import math
import os
import re
import stat
import sys
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib import error, parse, request

import helm_session



_active_config = ContextVar("helm_active_config", default=None)


def _profile_store(config: Config, identifier: str) -> helm_session.StateStore:
    """Keep each actor and installation's hook recovery data independent."""
    session_id = _agent_session_id(fallback=helm_session.session_key(identifier))
    directory = helm_session.default_state_dir() / "profiles" / _admission_state_path(config, session_id).stem
    store = helm_session.StateStore(identifier, directory=directory)
    # Legacy state lacks an origin. Only adopt it when the private admission
    # for this exact profile, runtime and task proves its provenance offline.
    legacy = helm_session.StateStore(identifier)
    if not store.path.exists() and legacy.path.exists():
        old = legacy.load()
        if old and _read_agent_fence(config, session_id, old.task_id):
            store.save(old)
            legacy.clear_matching(task_id=old.task_id, operation_id=old.operation_id)
    return store


@contextmanager
def _session_operation(config: Config, session_id: str):
    """Serialize read/version/write with renewal. The state lock stays separate."""
    if not session_id:
        yield
        return
    path = _admission_state_path(config, session_id).with_suffix(".execution.lock")
    try:
        helm_session._check_directory(path.parent, create=True)
        with helm_session._locked(path):
            yield
    except helm_session.SessionStateError as exc:
        raise HelmError("Cannot lock the private Helm session. Check owner-only state storage and retry",
                        error_code="admission_state_unavailable") from exc


@contextmanager
def _command_session(config: Config, command: str):
    token = _active_config.set(config)
    try:
        if command in {
            "progress", "complete", "block", "renew", "release", "unclaim", "heartbeat", "resume", "start",
            "comment", "notes", "agent-notes", "attachments", "dependencies", "dependency", "dependency-add",
            "dependency-remove", "bug", "bugs", "bug-resolve", "bug-triage", "bug-duplicate", "bug-reopen",
        }:
            session = _agent_session_id()
            # On a first admission, the server's one-live-admission check is
            # authoritative. Preserve recovery of a committed POST if the
            # local state directory proves unwritable afterwards.
            if command in {"start", "resume"} and not _admission_state_path(config, session).is_file():
                session = ""
            with _session_operation(config, session):
                yield
        else:
            yield
    finally:
        _active_config.reset(token)


def _session_store() -> helm_session.StateStore | None:
    """Return the current session store, or ``None`` when no ID is exposed."""

    try:
        config = _active_config.get()
        identifier = helm_session.session_identifier()
        if config and identifier:
            return _profile_store(config, identifier)
        return helm_session.StateStore.from_env()
    except helm_session.SessionStateError as exc:
        _state_warning(exc)
        return None


def _state_warning(exc: BaseException) -> None:
    # Storage is advisory for the network CLI. Never turn an otherwise
    # successful Helm mutation into a failure, and never print a path or
    # caller-provided metadata in the warning.
    print(helm_session.warning(exc), file=sys.stderr)


def _task_identity(task: Any, project_id: str = "") -> tuple[str, str, str] | None:
    if not isinstance(task, dict):
        return None
    task_id = task.get("id")
    if not isinstance(task_id, str) or not task_id.strip():
        return None
    task_key = task.get("key", "")
    if not isinstance(task_key, str):
        task_key = ""
    resolved_project = task.get("project_id")
    if not isinstance(resolved_project, str) or not resolved_project.strip():
        resolved_project = project_id
    if not isinstance(resolved_project, str) or not resolved_project.strip():
        return None
    return task_id.strip(), task_key.strip(), resolved_project.strip()


def _record_session_start(task: Any, project_id: str, operation_id: str, *, snapshot_ready: bool = False) -> None:
    store = _session_store()
    if store is None:
        return
    identity = _task_identity(task, project_id)
    if identity is None:
        _state_warning(helm_session.SessionStateError("task identity is unavailable"))
        return
    task_id, task_key, resolved_project = identity
    try:
        store.save(
            helm_session.SessionState(
                task_id=task_id,
                task_key=task_key,
                project_id=resolved_project,
                operation_id=operation_id,
                agent_state="working",
                last_progress_at=helm_session.timestamp(),
                snapshot_ready=snapshot_ready,
            )
        )
    except helm_session.SessionStateError as exc:
        _state_warning(exc)


def _record_session_progress(task: Any, previous: Any, payload: dict[str, Any]) -> None:
    store = _session_store()
    if store is None:
        return
    project_id = ""
    if isinstance(task, dict) and isinstance(task.get("project_id"), str):
        project_id = task["project_id"]
    if not project_id and isinstance(previous, dict) and isinstance(previous.get("project_id"), str):
        project_id = previous["project_id"]
    identity = _task_identity(task, project_id) or _task_identity(previous, project_id)
    if identity is None:
        return
    task_id, task_key, resolved_project = identity
    try:
        store.save(
            helm_session.SessionState(
                task_id=task_id,
                task_key=task_key,
                project_id=resolved_project,
                operation_id=str(payload.get("operation_id", "")),
                agent_state=str(payload.get("state", "working")),
                checkpoint_completed=payload.get("checkpoint_completed"),
                checkpoint_total=payload.get("checkpoint_total"),
                last_progress_at=helm_session.timestamp(),
                snapshot_ready=True,
            )
        )
    except helm_session.SessionStateError as exc:
        _state_warning(exc)


def _record_session_heartbeat(task: Any, args: argparse.Namespace) -> None:
    store = _session_store()
    if store is None:
        return
    try:
        current = store.load()
        if current is None or current.operation_id != args.operation_id.strip():
            return
        response_task = task
        if isinstance(task, dict) and isinstance(task.get("task"), dict):
            response_task = task["task"]
        response_id = response_task.get("id") if isinstance(response_task, dict) else None
        reference = str(args.task).strip()
        if isinstance(response_id, str) and response_id.strip():
            if current.task_id != response_id.strip():
                return
        elif reference not in {current.task_id, current.task_key}:
            return
        store.update(last_heartbeat_at=helm_session.timestamp())
    except helm_session.SessionStateError as exc:
        _state_warning(exc)


def _clear_matching_session(task: Any, operation_id: str | None = None) -> None:
    store = _session_store()
    if store is None:
        return
    if not isinstance(task, dict) or not isinstance(task.get("id"), str):
        return
    try:
        store.clear_matching(task_id=task["id"], operation_id=operation_id)
    except helm_session.SessionStateError as exc:
        _state_warning(exc)
