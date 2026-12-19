"""Bounded JSON HTTP transport and safe diagnostics."""

from __future__ import annotations

import argparse
from http.client import HTTPException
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
from helm_config import MAX_TRANSIENT_RETRIES



class _NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        return None


def _origin_opener(config: Config):
    """HTTP loopback is trusted only for a direct connection."""
    if parse.urlsplit(config.base_url).hostname in {"127.0.0.1", "localhost", "::1"}:
        return request.build_opener(request.ProxyHandler({}), _NoRedirect)
    return request.build_opener(_NoRedirect)


class Client:
    def __init__(self, config: Config, *, agent_session_id: str = "", timeout: float = 15,
                 retries: int = MAX_TRANSIENT_RETRIES) -> None:
        self.config = config
        self.agent_session_id = agent_session_id
        self._capabilities = None
        self.timeout = timeout
        self.retries = retries

    def capabilities(self) -> dict[str, Any]:
        if self._capabilities is not None:
            return self._capabilities
        payload, _ = self.call("GET", "/")
        if not isinstance(payload, dict) or payload.get("name") != "helm" or payload.get("version") != "v1":
            raise HelmError("Helm returned an unexpected API discovery response")
        self._capabilities = payload
        return payload

    def supports(self, capability: str) -> bool:
        advertised = self.capabilities().get(capability, False)
        if type(advertised) is not bool:
            raise HelmError("Helm advertised an invalid capability. Verify the server version")
        return advertised

    def agent_work_admission(self) -> bool:
        payload = self.capabilities()
        if "agent_work_admission" not in payload:
            return False
        if payload["agent_work_admission"] is not True:
            raise HelmError("Helm advertised an unsupported agent admission capability", error_code="admission_unavailable")
        return True

    def task_headers(self, method: str, path: str) -> dict[str, str]:
        """Send authority only on writes to the exact admitted task."""
        if method.upper() not in {"POST", "PUT", "PATCH", "DELETE"}:
            return {}
        parts = parse.urlsplit(path).path.split("/")
        if len(parts) < 3 or parts[:2] != ["", "tasks"]:
            return {}
        session = self.agent_session_id or _agent_session_id()
        if not session:
            return {}
        fence = _read_agent_fence(self.config, session, parse.unquote(parts[2]))
        return {"X-Helm-Agent-Session": session, "X-Helm-Agent-Fence": fence} if fence else {}

    @staticmethod
    def _retry_safe(method: str, path: str, idempotency_key: str | None) -> bool:
        """Return whether a request can be replayed after a transient error.

        GET is naturally replayable. Normal writes are replayable only when
        they carry the helper's deterministic idempotency key. Heartbeat is a
        deliberately idempotent server-side timestamp touch and therefore is
        safe even though it intentionally has no idempotency key.
        """

        if method.upper() in {"GET", "HEAD", "OPTIONS"}:
            return True
        return bool(idempotency_key) or (
            method.upper() == "POST" and path.rstrip("/").endswith("/heartbeat")
        )

    @staticmethod
    def _retry_delay(headers: dict[str, str], attempt: int) -> float:
        """Choose a bounded delay while preserving the server's hint.

        ``Retry-After`` can be either a number of seconds or an HTTP date. A
        malformed/far-future value falls back to a small exponential delay;
        no caller is ever made to sleep for more than five seconds.
        """

        raw = headers.get("retry-after", "").strip()
        delay: float | None = None
        if raw:
            try:
                delay = max(0.0, float(raw))
            except ValueError:
                try:
                    retry_at = datetime.strptime(raw, "%a, %d %b %Y %H:%M:%S GMT").replace(tzinfo=timezone.utc)
                    delay = max(0.0, (retry_at - datetime.now(timezone.utc)).total_seconds())
                except ValueError:
                    delay = None
        if delay is None:
            delay = min(0.5 * (2**attempt), MAX_RETRY_DELAY_SECONDS)
        return min(delay, MAX_RETRY_DELAY_SECONDS)

    def call(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        if_match: int | None = None,
        idempotency_key: str | None = None,
    ) -> tuple[Any, dict[str, str]]:
        data = None
        if body is not None:
            data = json.dumps(body, separators=(",", ":")).encode("utf-8")
        target = self.config.base_url + "/api/v1" + path
        retry_safe = self._retry_safe(method, path, idempotency_key)
        # A lost reply after a commit is different from a transient HTTP
        # rejection. Only verified atomic endpoints can replay ambiguous writes.
        caps = self._capabilities or {}
        retry_disconnect = method.upper() == "GET" or (
            method.upper() == "POST" and (
                path.endswith("/agent-work/admit") and caps.get("agent_work_admission") is True
                or path.endswith("/handoff") and caps.get("agent_workflow_v2") is True
                or path.endswith("/tasks") and caps.get("atomic_task_creation") is True
            )
        )
        task_headers = self.task_headers(method, path)
        for attempt in range(self.retries + 1):
            headers = {
                "Accept": "application/json",
                "Authorization": f"Bearer {self.config.token}",
                "User-Agent": "helm-skill/1",
            }
            if self.config.cf_access_client_id:
                headers["CF-Access-Client-Id"] = self.config.cf_access_client_id
                headers["CF-Access-Client-Secret"] = self.config.cf_access_client_secret
            if body is not None:
                headers["Content-Type"] = "application/json"
            if if_match is not None:
                headers["If-Match"] = f'"v{if_match}"'
            if idempotency_key:
                headers["Idempotency-Key"] = idempotency_key
            headers.update(task_headers)
            req = request.Request(target, method=method, headers=headers, data=data)
            try:
                with _origin_opener(self.config).open(req, timeout=self.timeout) as response:
                    raw = response.read(MAX_RESPONSE_BYTES + 1)
                    response_headers = {key.lower(): value for key, value in response.headers.items()}
            except error.HTTPError as exc:
                response_headers = (
                    {key.lower(): value for key, value in exc.headers.items()}
                    if exc.headers is not None
                    else {}
                )
                try:
                    raw = exc.read(MAX_RESPONSE_BYTES + 1)
                finally:
                    exc.close()
                if exc.code in {429, 503} and retry_safe and attempt < self.retries:
                    time.sleep(self._retry_delay(response_headers, attempt))
                    continue
                message, error_code = _error_details(raw)
                secrets = (self.config.token, self.config.cf_access_client_id, self.config.cf_access_client_secret, *task_headers.values())
                message = _redact_secrets(message, secrets)
                retry = response_headers.get("retry-after")
                raise HelmError(
                    f"Helm returned HTTP {exc.code}: {message}",
                    status_code=exc.code,
                    error_code=_redact_secrets(error_code, secrets),
                    retry_after=_redact_secrets(retry, secrets) if retry else None,
                    details=_work_error_details(raw, secrets) if exc.code == 409 else None,
                ) from exc
            except (error.URLError, TimeoutError, OSError, HTTPException) as exc:
                if retry_disconnect and retry_safe and attempt < self.retries:
                    time.sleep(self._retry_delay({}, attempt))
                    continue
                raise HelmError(f"cannot reach Helm: {type(exc).__name__}", error_code="transport_error") from exc
            if len(raw) > MAX_RESPONSE_BYTES:
                raise HelmError("Helm response exceeded the safe size limit")
            if not raw:
                return None, response_headers
            try:
                return json.loads(raw), response_headers
            except (json.JSONDecodeError, UnicodeError) as exc:
                raise HelmError("Helm returned a non-JSON response") from exc


def _work_error_details(raw: bytes, secrets: tuple[str, ...]) -> dict[str, Any]:
    """Only bounded, scoped recovery fields are safe for diagnostics."""
    try:
        details = json.loads(raw[:MAX_RESPONSE_BYTES])["error"]["details"]
    except (ValueError, TypeError, KeyError):
        return {}
    if not isinstance(details, dict):
        return {}
    safe = {k: v for k, v in details.items() if k in {"active_count", "limit", "exits_needed", "free_slots"}
            and type(v) is int and 0 <= v <= 2**31}
    for field in ("priority", "recommendation"):
        value = details.get(field)
        if isinstance(value, str) and re.fullmatch(r"[a-z_]{1,64}", value):
            safe[field] = _redact_secrets(value, secrets)
    keys = details.get("task_keys")
    if isinstance(keys, list):
        safe["task_keys"] = [_redact_secrets(key, secrets) for key in keys[:20]
                             if isinstance(key, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}-[0-9]{1,20}", key)]
    if "active_count" in safe and "limit" in safe:
        safe.update(_capacity_summary(safe["active_count"], safe["limit"]))
    elif safe.get("task_keys"):
        safe["next_action"] = "Inspect the suggested tasks with select-next. Resume only matching work."
    return safe


def _error_message(raw: bytes) -> str:
    return _error_details(raw)[0]


def _error_details(raw: bytes) -> tuple[str, str]:
    try:
        payload = json.loads(raw[:MAX_RESPONSE_BYTES])
    except (json.JSONDecodeError, UnicodeError):
        return "request failed", ""
    if isinstance(payload, dict):
        error_value = payload.get("error")
        if isinstance(error_value, dict):
            message = error_value.get("message")
            code = error_value.get("code")
            if isinstance(message, str):
                return message[:300], code[:120] if isinstance(code, str) else ""
    return "request failed", ""


def _redact_secrets(value: str, secrets: tuple[str, ...]) -> str:
    """Remove configured credential values from user-visible text."""

    result = value
    for secret in secrets:
        if secret:
            result = result.replace(secret, "[redacted]")
    return result[:MAX_RESPONSE_BYTES]


def _safe_error_for_client(exc: HelmError, client: Client) -> dict[str, Any]:
    payload = exc.as_dict()
    config = getattr(client, "config", None)
    secrets = (
        str(getattr(config, "token", "") or ""),
        str(getattr(config, "cf_access_client_id", "") or ""),
        str(getattr(config, "cf_access_client_secret", "") or ""),
    )
    for field in ("code", "message", "retry_after"):
        value = payload.get(field)
        if isinstance(value, str):
            payload[field] = _redact_secrets(value, secrets)[:300 if field == "message" else 120]
    return payload
