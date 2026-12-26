"""Bounded, redacted debug capture of gateway and Chat requests (developer mode).

Why this is a separate ring from the gateway metadata log: the normal
`/api/api-server/logs` is visible without developer mode and only ever contains
status/model/ms metadata. Full bodies may contain user prompts, documents and
credentials embedded in MCP JSON, so they are captured only while
`developer_mode` is on and are exposed only behind that gate.
"""
from __future__ import annotations

import json
import re
import threading
import time
from collections import deque
from typing import Any

from core.param_builder import REDACTED_VALUE

#: Keep the ring small: each entry can be up to DEBUG_BODY_CHARS characters.
DEBUG_REQUEST_CAPACITY = 50
#: Bodies larger than this are stored as a sanitised preview plus its size.
DEBUG_BODY_CHARS = 32_768

_SECRET_KEY_NAMES = frozenset({
    "token", "authtoken", "accesstoken", "refreshtoken", "bearertoken", "xauthtoken",
    "apikey", "xapikey", "secret", "clientsecret", "password", "passwd",
    "credential", "credentials", "authorization", "auth", "cookie", "cookies",
    "setcookie", "session", "sessionid", "sessiontoken",
})
_SECRET_KEY_SUFFIXES = (
    "apikey", "token", "secret", "password", "passwd", "credential", "credentials",
    "authorization",
)
_BEARER_RE = re.compile(r"(?i)\b(Bearer\s+)[A-Za-z0-9._~+/=-]+")
_URL_SECRET_RE = re.compile(
    r"(?i)([?&](?:api[_-]?key|access[_-]?token|refresh[_-]?token|token|key|secret|password)=)[^&\s]+"
)
_LONG_SECRET_RE = re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b")


def _normalise_key(key: object) -> str:
    return re.sub(r"[^a-z0-9]", "", str(key).lower())


def _is_secret_key(key: object) -> bool:
    """True for credential-looking field names, without eating `max_tokens`."""
    normalised = _normalise_key(key)
    if not normalised:
        return False
    if normalised in _SECRET_KEY_NAMES:
        return True
    return normalised.endswith(_SECRET_KEY_SUFFIXES)


def _redact_text(value: str) -> str:
    text = _BEARER_RE.sub(lambda match: match.group(1) + REDACTED_VALUE, value)
    text = _URL_SECRET_RE.sub(lambda match: match.group(1) + REDACTED_VALUE, text)
    return _LONG_SECRET_RE.sub(REDACTED_VALUE, text)


def sanitize(value: Any) -> Any:
    """Recursively redact credential-looking keys and token-shaped strings."""
    if isinstance(value, dict):
        clean: dict[str, Any] = {}
        for key, item in value.items():
            clean[str(key)] = REDACTED_VALUE if _is_secret_key(key) else sanitize(item)
        return clean
    if isinstance(value, (list, tuple)):
        return [sanitize(item) for item in value]
    if isinstance(value, str):
        return _redact_text(value)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return _redact_text(str(value))


def _bounded_body(body: Any) -> tuple[Any, int, bool]:
    cleaned = sanitize(body) if body is not None else None
    try:
        serialised = json.dumps(cleaned, ensure_ascii=False, separators=(",", ":"), default=str)
    except (TypeError, ValueError):
        serialised = json.dumps({"unserialisable": REDACTED_VALUE})
    if len(serialised) <= DEBUG_BODY_CHARS:
        return cleaned, len(serialised), False
    return {
        "_truncated": True,
        "preview": serialised[:DEBUG_BODY_CHARS],
        "original_chars": len(serialised),
    }, len(serialised), True


class DebugRequestLog:
    """Thread-safe ring of redacted requests; sequence numbers stay monotonic."""

    def __init__(self, capacity: int = DEBUG_REQUEST_CAPACITY) -> None:
        self._entries: deque[dict[str, Any]] = deque(maxlen=capacity)
        self._lock = threading.Lock()
        self._seq = 0

    def append(self, entry: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._seq += 1
            stored = {"seq": self._seq, **entry}
            self._entries.append(stored)
            return dict(stored)

    def snapshot(self, source: str | None = None, limit: int | None = None) -> list[dict[str, Any]]:
        with self._lock:
            rows = list(self._entries)
        if source:
            rows = [row for row in rows if row.get("source") == source]
        if limit is not None:
            rows = rows[-max(1, int(limit)):]
        return [dict(row) for row in reversed(rows)]

    def clear(self, source: str | None = None) -> None:
        with self._lock:
            if source:
                self._entries = deque(
                    (row for row in self._entries if row.get("source") != source),
                    maxlen=self._entries.maxlen,
                )
            else:
                self._entries.clear()


DEBUG_REQUEST_LOG = DebugRequestLog()


def developer_capture_enabled() -> bool:
    try:
        from config import get_config

        return bool(get_config().get("developer_mode", False))
    except Exception:  # noqa: BLE001 - capture must never break the request path
        return False


def capture_request(
    *,
    source: str,
    method: str,
    path: str,
    body: Any = None,
    status: int | None = None,
    duration_ms: int | None = None,
    instance_id: str | None = None,
    instance_name: str | None = None,
    require_developer: bool = True,
) -> dict[str, Any] | None:
    """Store one bounded, redacted request. No-op while developer mode is off."""
    if require_developer and not developer_capture_enabled():
        return None
    bounded, body_chars, truncated = _bounded_body(body)
    entry: dict[str, Any] = {
        "at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime()),
        "source": str(source)[:24],
        "method": str(method)[:16],
        "path": _redact_text(str(path))[:300],
        "status": int(status) if isinstance(status, int) else None,
        "ms": int(duration_ms) if isinstance(duration_ms, (int, float)) else None,
        "instance_id": str(instance_id)[:80] if instance_id else None,
        "instance_name": _redact_text(str(instance_name))[:120] if instance_name else None,
        "body": bounded,
        "body_chars": body_chars,
        "truncated": truncated,
    }
    return DEBUG_REQUEST_LOG.append(entry)
