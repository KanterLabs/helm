"""Structured progress, legacy comments, and terminal actions."""

from __future__ import annotations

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



def _handoff_intent(client: Client, args: argparse.Namespace) -> dict[str, str]:
    fields = ("intent", "reviewer_id", "finish_condition")
    explicit = any(getattr(args, field, None) is not None for field in fields)
    if getattr(args, "state", None) != "handoff":
        if explicit:
            raise HelmError("--intent, --reviewer-id and --finish-condition require --state handoff")
        return {}
    if not client.supports("agent_workflow_v2"):
        session = _agent_session_id()
        if session and _admission_record(client.config, session, args.task).get("handoff"):
            raise HelmError("A previous handoff is unresolved. Verify its result before using legacy progress",
                            error_code="handoff_reconciliation_required")
        if explicit:
            raise HelmError("Server supports legacy handoff progress only. Omit transfer options and release separately",
                            error_code="handoff_unavailable")
        return {}
    result = {"intent": getattr(args, "intent", None) or "review"}
    for field in ("reviewer_id", "finish_condition"):
        value = getattr(args, field, None)
        if value is not None:
            if not value.strip():
                raise HelmError("Handoff fields cannot be blank")
            result[field] = value.strip()
    if result["intent"] == "continuation" and "reviewer_id" in result:
        raise HelmError("--reviewer-id requires review intent")
    # Omitted values must remain omitted on replay. The server resolves
    # defaults from the admission inside the original submission transaction.
    return result


def _pending_handoff(client: Client, args: argparse.Namespace, current: dict, payload: dict,
                     provided_id: str | None) -> tuple[dict, int]:
    """Keep replay metadata in the private fence file, never the draft itself."""
    session = _agent_session_id()
    record = _admission_record(client.config, session, current["id"]) if session else {}
    if not record:
        return {}, current["version"]
    draft = {key: val for key, val in payload.items() if key != "operation_id"}
    # Save only a digest of the options. Confirmed upload IDs can be
    # referenced on retry after the original claim has already ended.
    for field in ("images", "attachment_ids", "captions", "commit_sha", "build", "viewport_width", "viewport_height"):
        draft[field] = getattr(args, field, None)
    digest = hashlib.sha256(_canonical_json(draft).encode()).hexdigest()
    pending = record.get("handoff") or {}
    if pending.get("digest") == digest and (not provided_id or args.operation_id == pending["operation_id"]):
        args.operation_id = payload["operation_id"] = _validate_operation_id(pending["operation_id"])
        if pending.get("attachment_ids"):
            payload["attachment_ids"] = pending["attachment_ids"]
        return record, pending["version"]
    record["handoff"] = {"digest": digest, "operation_id": payload["operation_id"], "version": current["version"]}
    _write_admission_record(client.config, session, record)
    return record, current["version"]


def cmd_progress(client: Client, args: argparse.Namespace) -> Any:
    provided_id = getattr(args, "operation_id", None)
    intent = _handoff_intent(client, args)
    args.operation_id = _command_operation_id(getattr(args, "operation_id", None))
    current = _task(client, args.task)
    if (getattr(args, "images", None) or getattr(args, "attachment_ids", None)) and not _structured_progress_supplied(args):
        raise HelmError("images require structured progress; supply --state or use comment")
    if _structured_progress_supplied(args):
        if not intent and not _active_claim(current):
            raise HelmError("structured progress requires an actively claimed task")
        payload = {**_structured_progress_payload(args), **intent}
        version = current["version"]
        record = {}
        if intent:
            record, version = _pending_handoff(client, args, current, payload, provided_id)
        images = [] if payload.get("attachment_ids") else _update_images(client, args, current["id"])
        if images:
            payload["attachment_ids"] = [item["id"] for item in images]
            if record:
                record["handoff"]["attachment_ids"] = payload["attachment_ids"]
                _write_admission_record(client.config, _agent_session_id(), record)
        path = "/tasks/" + parse.quote(str(current["id"]), safe="") + ("/handoff" if intent else "/progress")
        try:
            updated, _ = client.call(
                "POST", path, body=payload, if_match=version,
                idempotency_key=_command_mutation_id(args.operation_id, "POST", path, "" if intent else payload),
            )
        except HelmError as exc:
            if payload.get("attachment_ids"):
                raise AttachmentError(str(exc), payload["attachment_ids"], args.operation_id) from None
            raise
        if not isinstance(updated, dict) or not isinstance(updated.get("version"), int):
            raise HelmError("Helm returned an unexpected updated task")
        if intent:
            request_info = (updated.get("work_status") or {}).get("request") or {}
            if updated.get("id") != current["id"] or request_info.get("kind") != intent["intent"]:
                raise HelmError(f"Cannot verify handoff. Reconcile operation {args.operation_id} before continuing",
                                error_code="handoff_reconciliation_required")
        result = {"task": updated, "operation_id": args.operation_id}
        if payload["state"] == "handoff":
            held = bool(updated.get("claimed_by"))
            result.update(intent=intent.get("intent", "legacy"), release_required=held)
            if held:
                result["next_action"] = "Claim remains held. Run release --task " + str(updated.get("key") or current["id"])
            elif intent:
                if not current.get("claimed_by") or current["version"] == version:
                    _clear_matching_session(current)
                if record:
                    record.pop("handoff", None)
                    _write_admission_record(client.config, _agent_session_id(), record)
                return result
        _record_session_progress(updated, current, payload)
        return result
    message = _progress_message(args)
    path = "/tasks/" + parse.quote(str(current["id"]), safe="") + "/comments"
    comment_body = {"body": message}
    comment, _ = client.call(
        "POST",
        path,
        body=comment_body,
        idempotency_key=_command_mutation_id(args.operation_id, "POST", path, comment_body),
    )
    return {"task": current.get("key", current["id"]), "comment": comment}


def cmd_heartbeat(client: Client, args: argparse.Namespace) -> Any:
    """Refresh agent-work liveness without changing the task version.

    Heartbeats deliberately omit both If-Match and Idempotency-Key. The server
    operation is an inherently idempotent timestamp touch, and persisting an
    idempotency row for every hook pulse would create unnecessary write load.
    """

    args.operation_id = _validate_operation_id(args.operation_id)
    task_id = parse.quote(str(args.task), safe="")
    path = "/tasks/" + task_id + "/heartbeat"
    body = {"operation_id": args.operation_id}
    payload, _ = client.call("POST", path, body=body)
    current = payload if isinstance(payload, dict) else {"id": args.task}
    _record_session_heartbeat(current, args)
    return {"task": payload, "operation_id": args.operation_id}


def _structured_progress_supplied(args: argparse.Namespace) -> bool:
    """Return whether the caller selected the structured progress API."""

    for field in ("state", "phase", "completed", "total", "next_step"):
        if getattr(args, field, None) is not None:
            return True
    refs = getattr(args, "checkpoint_refs", ())
    return isinstance(refs, (list, tuple)) and bool(refs)


def _active_claim(task: dict[str, Any]) -> bool:
    """Check the claim data available in a task response before posting."""

    claimed_by = task.get("claimed_by")
    if not isinstance(claimed_by, str) or not claimed_by.strip():
        return False
    # Older task representations may expose the claimant without the lease
    # timestamp. Let the progress endpoint remain authoritative in that case,
    # while rejecting an explicitly absent, malformed, or expired lease.
    if "claim_expires_at" not in task:
        return True
    expires_at = task.get("claim_expires_at")
    if not isinstance(expires_at, str) or not expires_at.strip():
        return False
    try:
        expires = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
    except ValueError:
        return False
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    return expires > datetime.now(timezone.utc)


def _structured_progress_payload(args: argparse.Namespace) -> dict[str, Any]:
    completed = getattr(args, "completed", None)
    total = getattr(args, "total", None)
    if (completed is None) != (total is None):
        raise HelmError("completed and total must be provided together")
    if completed is not None and (total < 1 or total > 100 or completed < 0 or completed > total):
        raise HelmError("progress must satisfy 0 <= completed <= total <= 100")

    operation_id = _validate_operation_id(getattr(args, "operation_id", ""))
    state = getattr(args, "state", None)
    message = getattr(args, "message", "")
    payload: dict[str, Any] = {
        "operation_id": operation_id.strip(),
        "state": state or "working",
        "summary": message.strip(),
    }
    phase = getattr(args, "phase", None)
    if phase is not None:
        phase = phase.strip()
        if not phase:
            raise HelmError("phase must not be empty")
        payload["phase"] = phase
    next_step = getattr(args, "next_step", None)
    if next_step is not None:
        next_step = next_step.strip()
        if not next_step:
            raise HelmError("next action must not be empty")
        payload["next_action"] = next_step
    if completed is not None:
        payload["checkpoint_completed"] = completed
        payload["checkpoint_total"] = total

    refs = getattr(args, "checkpoint_refs", ())
    if not isinstance(refs, (list, tuple)):
        refs = ()
    if refs:
        normalized_refs = [ref.strip() if isinstance(ref, str) else "" for ref in refs]
        if any(not isinstance(ref, str) or not ref for ref in normalized_refs):
            raise HelmError("checkpoint references must be non-empty")
        if len(normalized_refs) > 100:
            raise HelmError("checkpoint references must contain at most 100 items")
        if len(set(normalized_refs)) != len(normalized_refs):
            raise HelmError("checkpoint references must not contain duplicates")
        if any(len(ref) > 128 for ref in normalized_refs):
            raise HelmError("checkpoint references must be at most 128 characters")
        if completed is None:
            raise HelmError("checkpoint counts are required when checkpoint refs are provided")
        if len(normalized_refs) != total:
            raise HelmError("checkpoint refs must match checkpoint total")
        payload["checkpoint_refs"] = normalized_refs
    return payload


def _canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _progress_message(args: argparse.Namespace) -> str:
    completed = args.completed
    total = args.total
    if (completed is None) != (total is None):
        raise HelmError("completed and total must be provided together")
    if completed is not None and (total < 1 or completed < 0 or completed > total):
        raise HelmError("progress must satisfy 0 <= completed <= total and total >= 1")
    if not any((args.state, args.phase, args.next_step, completed is not None)):
        return args.message.strip()
    heading = ["Agent update"]
    if args.state:
        heading.append(args.state.capitalize())
    if args.phase:
        heading.append(args.phase.strip())
    if completed is not None:
        heading.append(f"{completed}/{total}")
    lines = [" · ".join(heading), "", args.message.strip()]
    if args.next_step:
        lines.extend(("", "Next: " + args.next_step.strip()))
    return "\n".join(lines)


def _action(client: Client, args: argparse.Namespace, action: str, field: str) -> Any:
    args.operation_id = _command_operation_id(getattr(args, "operation_id", None))
    current = _task(client, args.task)
    value = getattr(args, field)
    path = "/tasks/" + parse.quote(str(current["id"]), safe="") + "/" + action
    body = {field: value.strip()}
    payload, _ = client.call(
        "POST",
        path,
        body=body,
        if_match=current["version"],
        idempotency_key=_command_mutation_id(args.operation_id, "POST", path, body),
    )
    # Terminal actions use a fresh operation ID after progress may have
    # written a different one locally. Match the task only so successful
    # completion/block actions always clear that task's recovery record.
    if action in {"complete", "block"}:
        _clear_matching_session(current, operation_id=None)
    else:
        _clear_matching_session(current, args.operation_id)
    return {"task": payload, "operation_id": args.operation_id}


def cmd_config_check(client: Client, _args: argparse.Namespace) -> dict[str, Any]:
    """Describe validated local configuration without making a request."""

    config = client.config
    return {
        "origin": config.base_url,
        "url_source": config.url_source,
        "config_source": config.config_source,
        "application_token_present": bool(config.token),
        "cloudflare_pair_present": bool(config.cf_access_client_id and config.cf_access_client_secret),
    }
