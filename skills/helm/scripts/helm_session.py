#!/usr/bin/env python3
"""Private, retry-safe local state for the Helm Codex hooks.

The state file is intentionally a very small coordination record. It is not a
transcript cache: narrative progress, phases, next actions, working
directories, raw session identifiers, and credentials are rejected at the
serialization boundary.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import stat
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping

# Keep the original state types and validators available to hook and CLI callers.
from helm_session_schema import (
    MAX_OPERATION_ID_LENGTH,
    MAX_TEXT_LENGTH,
    MAX_TIMESTAMP_LENGTH,
    SCHEMA_VERSION,
    SessionState,
    SessionStateError,
    _safe_identifier,
    _safe_text,
    _timestamp,
    _validate_state,
)


STATE_DIR_ENV = "HELM_STATE_DIR"
ALT_STATE_DIR_ENV = "HELM_HOOK_STATE_DIR"
LEGACY_STATE_DIR_ENV = "TC_ROADMAP_STATE_DIR"
LEGACY_ALT_STATE_DIR_ENV = "TC_ROADMAP_HOOK_STATE_DIR"
MAX_STATE_BYTES = 64 * 1024
HEARTBEAT_INTERVAL_SECONDS = 8 * 60


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def timestamp(value: datetime | None = None) -> str:
    return (value or utc_now()).astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def session_identifier(environ: Mapping[str, str] | None = None) -> str | None:
    """Get a raw session identifier without ever persisting it."""

    environ = os.environ if environ is None else environ
    value = str(environ.get("CODEX_SESSION_ID", "")).strip()
    if value:
        return value
    value = str(environ.get("CODEX_THREAD_ID", "")).strip()
    return value or None


def hook_identifier(event: Mapping[str, Any]) -> str | None:
    """Extract a hook session/thread identifier from event JSON.

    Codex hook payloads have used both snake_case and camelCase names. A small
    amount of nested lookup keeps the parser tolerant without storing any of
    the identifiers.
    """

    if not isinstance(event, Mapping):
        return None
    containers: list[Mapping[str, Any]] = [event]
    for key in ("session", "context", "payload"):
        nested = event.get(key)
        if isinstance(nested, Mapping):
            containers.append(nested)
    for container in containers:
        for key in ("session_id", "sessionId", "thread_id", "threadId"):
            value = container.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return None


def session_key(identifier: str) -> str:
    """Hash a session/thread ID for use as a filename."""

    if not isinstance(identifier, str) or not identifier.strip():
        raise SessionStateError("session identifier is missing")
    return hashlib.sha256(identifier.strip().encode("utf-8")).hexdigest()


def default_state_dir(environ: Mapping[str, str] | None = None) -> Path:
    environ = os.environ if environ is None else environ
    configured = (
        str(environ.get(STATE_DIR_ENV, "")).strip()
        or str(environ.get(ALT_STATE_DIR_ENV, "")).strip()
        or str(environ.get(LEGACY_STATE_DIR_ENV, "")).strip()
        or str(environ.get(LEGACY_ALT_STATE_DIR_ENV, "")).strip()
    )
    if configured:
        return Path(configured).expanduser()
    codex_home = str(environ.get("CODEX_HOME", "")).strip()
    base = Path(codex_home).expanduser() if codex_home else Path.home() / ".codex"
    # The state root is a private compatibility contract. Existing sessions
    # must remain visible to the canonical hook after the skill is renamed.
    return base / "hook-state" / "tc-roadmap"


def _check_directory(path: Path, *, create: bool) -> None:
    """Create/check a private state directory and reject unsafe paths."""

    # ``absolute`` normalizes a relative test override without resolving
    # symlinks. Every component is then inspected with lstat below.
    path = path.expanduser().absolute()
    # Validate every existing path component before creating descendants. A
    # single ``mkdir(parents=True)`` would otherwise follow a symlinked parent
    # and place private state in an unexpected location.
    missing: list[Path] = []
    current = path
    while True:
        try:
            info = current.lstat()
        except FileNotFoundError:
            missing.append(current)
            if current.parent == current:
                break
            current = current.parent
            continue
        except OSError as exc:
            raise SessionStateError("local state directory is unavailable") from exc
        if stat.S_ISLNK(info.st_mode):
            raise SessionStateError("local state directory is a symlink")
        if not stat.S_ISDIR(info.st_mode):
            raise SessionStateError("local state path is not a directory")
        if current.parent == current:
            break
        current = current.parent
    if missing and create:
        for child in reversed(missing):
            try:
                child.mkdir(mode=0o700)
            except FileExistsError:
                pass
            except OSError as exc:
                raise SessionStateError("local state directory is unavailable") from exc
    if missing and not create:
        return

    # Recheck the complete chain after creation. Besides validating ordinary
    # pre-existing parents, this closes the race where a missing intermediate
    # component is replaced with a symlink between the first inspection and
    # mkdir.
    current = path
    while True:
        try:
            component = current.lstat()
        except OSError as exc:
            raise SessionStateError("local state directory is unavailable") from exc
        if stat.S_ISLNK(component.st_mode):
            raise SessionStateError("local state directory is a symlink")
        if not stat.S_ISDIR(component.st_mode):
            raise SessionStateError("local state path is not a directory")
        if current.parent == current:
            break
        current = current.parent
    try:
        info = path.stat()
    except OSError as exc:
        raise SessionStateError("local state directory is unavailable") from exc
    if not stat.S_ISDIR(info.st_mode):
        raise SessionStateError("local state path is not a directory")
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise SessionStateError("local state directory permissions are unsafe")
    # chmod can be affected by a caller's umask. Keep the required mode
    # explicit for newly created directories, while refusing broader modes.
    if stat.S_IMODE(info.st_mode) != 0o700:
        try:
            path.chmod(0o700)
        except OSError as exc:
            raise SessionStateError("local state directory permissions are unsafe") from exc


def _check_file(path: Path, expected_mode: int = 0o600) -> None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    except OSError as exc:
        raise SessionStateError("local state file is unavailable") from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise SessionStateError("local state file is unsafe")
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != expected_mode:
        raise SessionStateError("local state file permissions are unsafe")


@contextmanager
def _locked(lock_path: Path) -> Iterator[int]:
    _check_file(lock_path)
    flags = os.O_RDWR | os.O_CREAT
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(lock_path, flags | nofollow, 0o600)
    except OSError as exc:
        raise SessionStateError("local state lock is unavailable") from exc
    try:
        os.fchmod(fd, 0o600)
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
            raise SessionStateError("local state lock permissions are unsafe")
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield fd
    except OSError as exc:
        raise SessionStateError("local state lock is unavailable") from exc
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _read_path(path: Path) -> SessionState | None:
    _check_file(path)
    if not path.exists():
        return None
    try:
        with path.open("rb") as stream:
            raw = stream.read(MAX_STATE_BYTES + 1)
    except OSError as exc:
        raise SessionStateError("local state file is unavailable") from exc
    if len(raw) > MAX_STATE_BYTES:
        raise SessionStateError("local state file is too large")
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SessionStateError("local state file is invalid") from exc
    return SessionState.from_dict(value)


def _atomic_write(path: Path, state: SessionState) -> None:
    encoded = json.dumps(state.to_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    if len(encoded) > MAX_STATE_BYTES:
        raise SessionStateError("local state is too large")
    _check_file(path)
    temp_name: str | None = None
    fd = -1
    try:
        fd, temp_name = tempfile.mkstemp(prefix=".helm-", suffix=".tmp", dir=path.parent)
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as stream:
            fd = -1
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        # Recheck before replace so an unsafe pre-existing target is never
        # silently accepted. os.replace itself is atomic within this directory.
        _check_file(path)
        os.replace(temp_name, path)
        temp_name = None
        try:
            dir_fd = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            # The data replacement already succeeded; directory fsync is a
            # durability best effort on filesystems that do not support it.
            pass
    except OSError as exc:
        raise SessionStateError("local state write failed") from exc
    finally:
        if fd >= 0:
            os.close(fd)
        if temp_name:
            try:
                os.unlink(temp_name)
            except OSError:
                pass


@dataclass
class HeartbeatResult:
    attempted: bool
    state: SessionState | None = None
    response: Any = None


@dataclass
class StateStore:
    """A keyed state file with atomic updates and per-session locking."""

    identifier: str
    directory: Path | str | None = None
    now_fn: Callable[[], datetime] = field(default=utc_now, repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.identifier, str) or not self.identifier.strip():
            raise SessionStateError("session identifier is missing")
        self.identifier = self.identifier.strip()
        self.directory = Path(self.directory).expanduser() if self.directory is not None else default_state_dir()
        # Keep a stable path across CLI and hook invocations even when a test
        # or development override is relative. Do not resolve symlinks here;
        # _check_directory must be able to reject them component by component.
        self.directory = Path(self.directory).absolute()
        self.key = session_key(self.identifier)

    @classmethod
    def from_env(cls, *, directory: Path | str | None = None, environ: Mapping[str, str] | None = None, now_fn: Callable[[], datetime] = utc_now) -> "StateStore | None":
        identifier = session_identifier(environ)
        if not identifier:
            return None
        if directory is None:
            directory = default_state_dir(environ)
        return cls(identifier, directory=directory, now_fn=now_fn)

    @classmethod
    def from_event(cls, event: Mapping[str, Any], *, directory: Path | str | None = None, now_fn: Callable[[], datetime] = utc_now) -> "StateStore | None":
        identifier = hook_identifier(event)
        return cls(identifier, directory=directory, now_fn=now_fn) if identifier else None

    @property
    def path(self) -> Path:
        return self.directory / f"{self.key}.json"

    @property
    def lock_path(self) -> Path:
        return self.directory / f"{self.key}.lock"

    def _prepare(self) -> None:
        _check_directory(Path(self.directory), create=True)

    @contextmanager
    def _lock(self) -> Iterator[None]:
        self._prepare()
        with _locked(self.lock_path):
            yield

    def load(self) -> SessionState | None:
        with self._lock():
            return _read_path(self.path)

    def save(self, state: SessionState | Mapping[str, Any]) -> SessionState:
        normalized = state if isinstance(state, SessionState) else SessionState.from_dict(state)
        # Round-trip through validation even for a SessionState supplied by a
        # caller that manually changed an attribute.
        normalized = SessionState.from_dict(normalized.to_dict())
        with self._lock():
            _atomic_write(self.path, normalized)
        return normalized

    def update(self, **changes: Any) -> SessionState:
        with self._lock():
            current = _read_path(self.path)
            if current is None:
                raise SessionStateError("local state is not initialized")
            value = current.to_dict()
            value.update(changes)
            updated = SessionState.from_dict(value)
            _atomic_write(self.path, updated)
            return updated

    def clear_matching(self, *, task_id: str, operation_id: str | None = None) -> bool:
        task_id = _safe_identifier(task_id, "task_id", required=True)
        operation_id = _safe_identifier(operation_id, "operation_id", max_length=MAX_OPERATION_ID_LENGTH, required=False) if operation_id is not None else None
        with self._lock():
            current = _read_path(self.path)
            if current is None or current.task_id != task_id or (operation_id is not None and current.operation_id != operation_id):
                return False
            _check_file(self.path)
            try:
                self.path.unlink()
            except FileNotFoundError:
                return False
            except OSError as exc:
                raise SessionStateError("local state cleanup failed") from exc
            return True

    def heartbeat_if_due(
        self,
        send: Callable[[str, str], Any],
        *,
        interval_seconds: float = HEARTBEAT_INTERVAL_SECONDS,
        now: datetime | None = None,
    ) -> HeartbeatResult:
        """Send one heartbeat while holding the lock, then atomically record it.

        Keeping the lock through the network call means concurrent PostToolUse
        and PreCompact hooks cannot both observe the same due timestamp and
        send duplicate heartbeats. A failed send leaves the old timestamp in
        place so a later hook can retry.
        """

        if interval_seconds < 0:
            raise SessionStateError("heartbeat interval is invalid")
        observed = (now or self.now_fn()).astimezone(timezone.utc)
        with self._lock():
            current = _read_path(self.path)
            if current is None or not current.snapshot_ready or current.agent_state not in {"working", "verifying"}:
                return HeartbeatResult(False, current)
            timestamps = [value for value in (current.last_progress_at, current.last_heartbeat_at) if value]
            if timestamps:
                try:
                    previous = max(
                        datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
                        for value in timestamps
                    )
                except ValueError as exc:
                    raise SessionStateError("local state heartbeat timestamp is invalid") from exc
                if (observed - previous).total_seconds() < interval_seconds:
                    return HeartbeatResult(False, current)
            response = send(current.task_id, current.operation_id)
            updated = SessionState.from_dict({**current.to_dict(), "last_heartbeat_at": timestamp(observed)})
            _atomic_write(self.path, updated)
            return HeartbeatResult(True, updated, response)

    def stop_decision(self) -> tuple[bool, SessionState | None]:
        """Return whether active work should block the current Stop event.

        The hook protocol's ``stop_hook_active`` flag guards the immediate
        continuation after a block. No persistent marker is needed (or
        desirable): a later, independent Stop event should be checked again if
        the agent still reports working/verifying.
        """

        with self._lock():
            current = _read_path(self.path)
            return bool(current and current.agent_state in {"working", "verifying"}), current


def warning(exc: BaseException) -> str:
    """Return a sanitized warning without path, identifier, or credentials."""

    return f"helm: local session state unavailable ({type(exc).__name__}); continuing"


__all__ = [
    "HEARTBEAT_INTERVAL_SECONDS",
    "SCHEMA_VERSION",
    "SessionState",
    "SessionStateError",
    "StateStore",
    "HeartbeatResult",
    "default_state_dir",
    "hook_identifier",
    "session_identifier",
    "session_key",
    "timestamp",
    "utc_now",
    "warning",
]
