"""Interactive lease verification. The Docker worker has an independent permit."""

from __future__ import annotations

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import hashlib
import time
from urllib.parse import quote, urlencode

import helm
import helm_session


class AuthorityLost(helm.HelmError):
    """Only a definitive server rejection or mismatch ends local authority."""


def _denied(exc: helm.HelmError) -> bool:
    # A gateway can return its own 401/403/404, including HTML login pages.
    # Such errors must pause execution without discarding recovery metadata.
    return exc.status_code in {403, 404, 409} and exc.error_code in {
        "agent_admission_not_found", "agent_admission_lost", "claim_lost",
    }


def current(client: helm.Client, state: helm_session.SessionState, record: dict) -> tuple[dict, float]:
    session = client.agent_session_id
    path = helm._admission_project_path(state.project_id) + "/admit?" + urlencode({"session_id": session})
    start = time.monotonic()
    try:
        payload, headers = client.call("GET", path)
    except helm.HelmError as exc:
        if _denied(exc):
            raise AuthorityLost("The agent no longer has a live admission") from exc
        raise
    admitted = helm._admission_data(payload)
    task = admitted.get("task")
    if (not admitted.get("session_id") or not admitted.get("fence")
            or not helm._task_identity(task) or type(task.get("version")) is not int):
        raise helm.HelmError("The server did not supply a complete admission")
    if (admitted.get("session_id") != session or admitted.get("fence") != record["fence"]
            or helm._task_identity(task) != (state.task_id, state.task_key, state.project_id)
            or not task.get("claimed_by")):
        raise AuthorityLost("Admission changed")
    try:
        expires = datetime.fromisoformat(task["claim_expires_at"].replace("Z", "+00:00"))
        clock = parsedate_to_datetime(headers["date"])
        remaining = (expires - clock).total_seconds() - (time.monotonic() - start)
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError) as exc:
        raise helm.HelmError("Cannot verify the server lease deadline") from exc
    if remaining <= 0:
        raise AuthorityLost("Admission expired")
    return task, remaining


def _fresh_tool(event: dict, record: dict) -> bool:
    # A progress timestamp, SessionStart, hook replay or poll by itself does
    # not prove new interactive activity. Keep only hashes of recent tool IDs.
    value = event.get("tool_use_id") or event.get("toolUseId")
    if not isinstance(value, str) or not value.strip() or event.get("replayed") or event.get("is_replay"):
        return False
    if "timestamp" in event:
        try:
            stamp = datetime.fromisoformat(str(event["timestamp"]).replace("Z", "+00:00"))
            if abs((datetime.now(timezone.utc) - stamp).total_seconds()) > 120:
                return False
        except (TypeError, ValueError, OverflowError):
            return False
    digest = hashlib.sha256(value.encode()).hexdigest()[:24]
    recent = record.get("recent_tools", [])
    if digest in recent:
        return False
    record["recent_tools"] = recent[-63:] + [digest]
    return True


def check_activity(client: helm.Client, state: helm_session.SessionState, event: dict, *, interval: float) -> bool:
    """Check fresh activity under the session lock. Return whether liveness may be sent."""
    session = client.agent_session_id
    record = helm._admission_record(client.config, session, state.task_id)
    if not record:
        return True
    if not _fresh_tool(event, record):
        return False
    seconds = record.get("lease_seconds", 1800)
    if type(seconds) is not int or not 30 <= seconds <= 604800:
        raise helm.HelmError("Invalid interactive lease duration")
    now = time.monotonic()
    # The local clock only throttles traffic. All lease decisions use the
    # server clock, with a smaller renewal window for explicit short leases.
    gap = now - record.get("checked_at", 0)
    due = not 0 <= gap < min(120, interval, seconds / 6) or "checked_at" not in record
    if due:
        record["checked_at"] = now
    helm._write_admission_record(client.config, session, record)
    if not due:
        return True
    for attempt in range(2):
        live, remaining = current(client, state, record)
        if remaining > min(600, seconds / 3):
            return True
        task = helm._task(client, state.task_id)
        work = task.get("agent_work") or {}
        if (task.get("claimed_by") != live["claimed_by"] or task.get("claim_expires_at") != live["claim_expires_at"]
                or work.get("operation_id") != state.operation_id or work.get("actor_id") != live["claimed_by"]
                or work.get("state") != state.agent_state or work.get("state") not in {"working", "verifying"}
                or (task.get("work_status") or {}).get("request") or task.get("completed_at")):
            return False
        key = helm._derived_uuid4("\0".join(("interactive-renew", record["fence"], live["claim_expires_at"])))
        try:
            updated, _ = client.call("POST", "/tasks/" + quote(state.task_id, safe="") + "/renew",
                                     body={"lease_seconds": seconds}, if_match=task["version"], idempotency_key=key)
        except helm.HelmError as exc:
            if attempt == 0 and exc.status_code in {409, 412}:
                continue
            if _denied(exc):
                raise AuthorityLost("Admission was revoked") from exc
            raise
        if not isinstance(updated, dict) or updated.get("id") != state.task_id or updated.get("claimed_by") != live["claimed_by"]:
            raise helm.HelmError("Cannot confirm the renewed claim")
        # The next command reads its version while holding this same lock.
        return True
    return False
