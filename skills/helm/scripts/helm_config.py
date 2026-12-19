"""Credential loading and safe client error types."""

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
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib import error, parse, request

import helm_session



DEFAULT_CONFIG = Path("~/.config/helm/credentials.json").expanduser()
LEGACY_CONFIG = Path("~/.config/tc-roadmap/credentials.json").expanduser()
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_TRANSIENT_RETRIES = 2
MAX_RETRY_DELAY_SECONDS = 5.0
# A queue cursor is a snapshot token. If a task, claim, dependency, or
# release changes while following pages, the server asks the caller to start
# over. Keep this bounded so a busy board cannot make a read command loop
# forever.
MAX_RELEASE_QUEUE_RESTARTS = 2
UUID4_PATTERN = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-4[0-9a-fA-F]{3}-[89abAB][0-9a-fA-F]{3}-[0-9a-fA-F]{12}$"
)

# Board Audit is intentionally a client-side, read-only projection. Keep the
# limits here independent from the API's larger collection limits so one audit
# result remains useful as agent context even on a busy board.
AUDIT_DEFAULT_STATES = ("backlog", "active")
AUDIT_SEMANTIC_STATES = ("backlog", "ready", "active", "blocked", "completed")
AUDIT_AGENT_STATES = ("working", "waiting", "verifying", "handoff")
AUDIT_PULSE_STALE_SECONDS = 15 * 60
AUDIT_MAX_TEXT = 4000
AUDIT_MAX_AGENT_TEXT = 600
AUDIT_MAX_CRITERION_TEXT = 800
AUDIT_MAX_EVIDENCE_TEXT = 280
AUDIT_MAX_EVIDENCE_ITEMS = 5
AUDIT_MAX_EVIDENCE_REFS = 12


class HelmError(RuntimeError):
    """A safe-to-display Helm client error.

    HTTP failures retain a small amount of structured, non-sensitive context so
    callers can make safe retry decisions without parsing human-facing text.
    """

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        error_code: str = "",
        retry_after: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        # ``status``/``http_code`` preserve the HTTP status while
        # ``error_code``/``api_code`` preserve the server's machine code.
        self.status = status_code
        self.http_code = status_code
        self.error_code = error_code
        self.api_code = error_code
        self.code = status_code
        self.retry_after = retry_after
        self.details = details or {}

    def as_dict(self) -> dict[str, Any]:
        """Return a bounded, machine-readable error without credential data."""

        payload: dict[str, Any] = {
            "code": self.error_code or "client_error",
            "message": str(self)[:300],
        }
        if self.status_code is not None:
            payload["status"] = self.status_code
        if self.retry_after:
            payload["retry_after"] = self.retry_after[:120]
        if self.details:
            payload["details"] = self.details
        return payload


# The old exception name is retained for callers that imported the helper
# directly; the canonical public name is HelmError.
RoadmapError = HelmError


@dataclass(frozen=True)
class Config:
    base_url: str
    token: str = field(repr=False)
    cf_access_client_id: str = field(default="", repr=False)
    cf_access_client_secret: str = field(default="", repr=False)
    url_source: str = "provided"
    config_source: str = "provided"


def _credential_path() -> Path:
    canonical = os.environ.get("HELM_CONFIG", "").strip()
    legacy = os.environ.get("TC_ROADMAP_CONFIG", "").strip()
    if canonical and legacy and Path(canonical).expanduser() != Path(legacy).expanduser():
        raise HelmError("conflicting Helm and legacy credential file settings")
    if canonical or legacy:
        return Path(canonical or legacy).expanduser()
    if DEFAULT_CONFIG.exists():
        return DEFAULT_CONFIG
    # Keep the old credential location as a read-only migration fallback.
    return LEGACY_CONFIG


def _unique_config_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    values = dict(pairs)
    if len(values) != len(pairs):
        raise HelmError("Remove duplicate fields from the selected Helm credential file")
    return values


def _read_config_file(path: Path) -> dict[str, Any]:
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        with os.fdopen(descriptor, encoding="utf-8") as stream:
            info = os.fstat(stream.fileno())
            if info.st_uid != os.getuid():
                raise HelmError("credential file is not owned by the current user")
            if stat.S_IMODE(info.st_mode) & 0o077:
                raise HelmError("credential file permissions are too broad. Use mode 0600")
            if not stat.S_ISREG(info.st_mode) or info.st_size > 65536:
                raise HelmError("credential file must be a regular file of at most 64 KiB")
            value = json.load(stream, object_pairs_hook=_unique_config_fields)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, RecursionError) as exc:
        raise HelmError("cannot read the selected Helm credential file. Check permissions and JSON") from exc
    if not isinstance(value, dict):
        raise HelmError("credential file must contain a JSON object")
    return value


def _origin(value: str) -> str:
    """Accept only one absolute HTTP origin. Never echo unvalidated input."""
    if not value.isascii() or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise HelmError("HELM_URL must contain an ASCII origin without whitespace or control characters")
    try:
        parsed = parse.urlsplit(value)
        hostname, port = parsed.hostname, parsed.port
    except ValueError:
        raise HelmError("HELM_URL must contain a valid HTTP(S) origin") from None
    if (parsed.scheme not in {"http", "https"} or not hostname or parsed.username is not None
            or parsed.password is not None or port == 0 or parsed.netloc.endswith(":")
            or not re.fullmatch(r"[A-Za-z0-9.-]+(?::[0-9]+)?|\[[0-9a-fA-F:.]+\](?::[0-9]+)?", parsed.netloc)):
        raise HelmError("HELM_URL must contain a valid HTTP(S) origin without credentials")
    if parsed.path not in {"", "/"} or "?" in value or "#" in value:
        raise HelmError("HELM_URL must not contain a path, query, or fragment")
    if parsed.scheme != "https" and hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise HelmError("Helm URL must use HTTPS except on loopback")
    return parsed.scheme + "://" + parsed.netloc.lower()


def _env_alias(environ: dict[str, str] | None, names: tuple[str, ...], label: str) -> str:
    """Resolve one canonical setting while rejecting conflicting aliases."""

    source = os.environ if environ is None else environ
    values: list[tuple[str, str]] = []
    for name in names:
        raw = str(source.get(name, "")).strip()
        if raw:
            # URL aliases commonly differ only by a trailing slash. Treat
            # those as the same origin before checking for a conflict.
            if name.endswith("URL"):
                raw = _origin(raw)
            values.append((name, raw))
    distinct = {value for _name, value in values}
    if len(distinct) > 1:
        raise HelmError(f"conflicting Helm and legacy {label} settings")
    return values[0][1] if values else ""


def _config_value(values: dict[str, Any], names: tuple[str, ...], label: str) -> str:
    """Read canonical/legacy file keys with the same fail-closed rule."""

    present = []
    for name in names:
        value = values.get(name)
        if value is not None and not isinstance(value, str):
            raise HelmError(f"Helm credential field {label} must be text")
        if value and value.strip():
            present.append((name, _origin(value.strip()) if name.endswith("url") else value.strip()))
    distinct = {value for _name, value in present}
    if len(distinct) > 1:
        raise HelmError(f"conflicting Helm and legacy {label} settings")
    return present[0][1] if present else ""


def load_config() -> Config:
    try:
        path = _credential_path()
    except HelmError:
        raise
    except (OSError, ValueError, RuntimeError) as exc:
        raise HelmError("cannot resolve the selected Helm credential file") from exc
    values = _read_config_file(path)
    configured_url = _env_alias(None, ("HELM_URL", "TC_ROADMAP_URL"), "URL")
    configured_token = _env_alias(None, ("HELM_TOKEN", "TC_ROADMAP_TOKEN", "ROADMAP_TOKEN"), "token")
    file_url = _config_value(values, ("helm_url", "base_url", "tc_roadmap_url"), "URL")
    file_token = _config_value(values, ("helm_token", "token", "tc_roadmap_token", "roadmap_token"), "token")
    configured_client_id = _env_alias(
        None, ("HELM_CF_ACCESS_CLIENT_ID", "TC_CF_ACCESS_CLIENT_ID"), "Cloudflare client ID"
    )
    configured_client_secret = _env_alias(
        None, ("HELM_CF_ACCESS_CLIENT_SECRET", "TC_CF_ACCESS_CLIENT_SECRET"), "Cloudflare client secret"
    )
    file_client_id = _config_value(
        values, ("helm_cf_access_client_id", "cf_access_client_id", "tc_cf_access_client_id"), "Cloudflare client ID"
    )
    file_client_secret = _config_value(
        values,
        ("helm_cf_access_client_secret", "cf_access_client_secret", "tc_cf_access_client_secret"),
        "Cloudflare client secret",
    )
    override = next((name for name in ("HELM_CONFIG", "TC_ROADMAP_CONFIG") if os.environ.get(name, "").strip()), "")
    source = "env:" + override if override else ("canonical-file" if path == DEFAULT_CONFIG else "legacy-file")
    if not configured_url and not file_url:
        raise HelmError("Set HELM_URL together with HELM_TOKEN or select a credentials file containing base_url and token",
                        error_code="origin_required")
    if bool(configured_client_id) != bool(configured_client_secret) or bool(file_client_id) != bool(file_client_secret):
        raise HelmError("both Cloudflare Access credential fields must be configured together in one profile")
    if not configured_url and (configured_token or configured_client_id):
        # Selecting a file is not consent to bind inherited secrets to its
        # origin. Only redundant copies of its own values are unambiguous.
        if (not override or (configured_token and configured_token != file_token)
                or (configured_client_id and (configured_client_id, configured_client_secret)
                    != (file_client_id, file_client_secret))):
            raise HelmError("Unset inherited authentication settings before selecting a file, or pair credentials with HELM_URL")
    # A destination change selects a complete new environment profile. No
    # file credentials, including edge authentication, can cross that boundary.
    if configured_url and configured_url != file_url:
        if not configured_token:
            raise HelmError("A new HELM_URL requires its own HELM_TOKEN. Select a complete profile with HELM_CONFIG")
        file_token = file_client_id = file_client_secret = ""
        source = "environment"
    token = configured_token or file_token
    client_id = configured_client_id or file_client_id
    client_secret = configured_client_secret or file_client_secret
    if not token:
        raise HelmError("Helm agent token is not configured. Set HELM_TOKEN with HELM_URL or add token to the selected profile")
    if any(not value.isascii() or not value.isprintable() for value in (token, client_id, client_secret)):
        raise HelmError("Helm credentials must use printable ASCII")
    if configured_url:
        url_source = "env:" + next(name for name in ("HELM_URL", "TC_ROADMAP_URL") if os.environ.get(name, "").strip())
    else:
        url_source = "file:" + next(name for name in ("helm_url", "base_url", "tc_roadmap_url") if isinstance(values.get(name), str) and values[name].strip())
    return Config(configured_url or file_url, token, client_id, client_secret, url_source, source)


def profile_configured() -> bool:
    """An unconfigured hook is disabled. Invalid explicit settings still warn."""
    return any(os.environ.get(name, "").strip() for name in (
        "HELM_CONFIG", "TC_ROADMAP_CONFIG", "HELM_URL", "TC_ROADMAP_URL", "HELM_TOKEN",
        "ROADMAP_TOKEN", "TC_ROADMAP_TOKEN", "HELM_CF_ACCESS_CLIENT_ID", "HELM_CF_ACCESS_CLIENT_SECRET",
        "TC_CF_ACCESS_CLIENT_ID", "TC_CF_ACCESS_CLIENT_SECRET",
    )) or DEFAULT_CONFIG.exists() or LEGACY_CONFIG.exists()
