"""Custom-endpoint search transport, plus the shared validation the providers use.

**Read `core/web_search_providers.py` first**: it owns the provider catalogue
(`bing` / `wikipedia` / `duckduckgo` / `searxng` / `tavily` / `custom`), and it is
the tool path the model actually calls (`api/chat.py` → `web_search_providers.search`).
Since 2026-11-30 the product ships a key-free default provider; since 2026-12-30
that default is the general-web Bing RSS provider, not an encyclopaedic index.

What still lives here, and why the module is not deleted:

- ``validate_endpoint`` — the loopback/remote endpoint rules, imported by
  ``web_search_providers`` (custom + searxng) and by ``web_fetch``. One
  implementation, three callers.
- ``MIN/MAX/DEFAULT_TIMEOUT_SECONDS`` and ``MAX_QUERY_CHARS`` — the shared
  clamps. ``web_fetch`` imports them on purpose so two modules reading one config
  key cannot grow two different ceilings.
- ``search`` — the transport for a **user-configured endpoint** (the ``custom``
  provider delegates here). It is no longer the top-level entry point.

The rules this transport enforces:

1. ``validate_endpoint`` decides reachability: loopback by default, remote only
   with the explicit opt-in env var.
2. It is a plain GET to that one host with ``follow_redirects=False`` — a redirect
   would silently change where the user's text goes.
3. ``trust_env=False`` **because this endpoint is user-supplied and loopback by
   default** (AGENTS §2.10/§2.48). Remote public providers take the opposite
   setting and do honour the system proxy — see
   ``web_search_providers``'s remote client.
4. Read-only calls run silently by default and are recorded in the transcript
   (`tool_call` / `tool_result`). With `web_tools_auto_approve=false` every call
   asks at every level and the approval card shows the query.

The response is bounded by both bytes and result count: a hostile or broken
endpoint must not be able to fill the message budget that the tool result has to
fit into.
"""
from __future__ import annotations

import ipaddress
import logging
from typing import Any
from urllib.parse import urlparse

import httpx

LOGGER = logging.getLogger("lunarshroud.backend.web_search")

MAX_RESPONSE_BYTES = 1024 * 1024
MAX_QUERY_CHARS = 512
MAX_RESULTS = 10
MAX_TITLE_CHARS = 200
MAX_SNIPPET_CHARS = 500
DEFAULT_TIMEOUT_SECONDS = 10.0
# Bounds for the user-configured timeout (`web_search_timeout_seconds`). A zero or
# negative value would make every search fail instantly; a very large one would pin
# a chat turn on a dead endpoint. The config validator checks the range too — this is
# the second guard, because the file is hand-editable.
MIN_TIMEOUT_SECONDS = 1.0
MAX_TIMEOUT_SECONDS = 60.0
# Loopback-only by default: a search endpoint on another machine is allowed only
# with the same opt-in the engine registry uses.
ALLOW_REMOTE_ENV = "LUNARSHROUD_ALLOW_REMOTE_ENGINES"


class WebSearchError(RuntimeError):
    """A readable reason the search could not run."""


def _allow_remote() -> bool:
    import os

    return os.environ.get(ALLOW_REMOTE_ENV, "").strip() in ("1", "true", "yes")


def _is_loopback(host: str) -> bool:
    if host in {"localhost", "::1"}:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def validate_endpoint(value: Any, *, allow_remote: bool = False) -> str:
    """Normalise and check the configured search endpoint.

    Refuses everything that is not a plain http(s) URL to an allowed host. Query
    strings and fragments are refused too: the endpoint is a base, and a base with
    `?format=json` already in it would collide with the parameters we append.
    """
    if not isinstance(value, str) or not value.strip():
        raise WebSearchError("no search endpoint is configured")
    text = value.strip()
    try:
        parsed = httpx.URL(text)
    except Exception as error:  # noqa: BLE001 - httpx.InvalidURL is not an HTTPError
        raise WebSearchError(f"the search endpoint is not a valid URL: {error}") from error
    if parsed.scheme not in ("http", "https"):
        raise WebSearchError("the search endpoint must start with http:// or https://")
    host = parsed.host or ""
    if not host:
        raise WebSearchError("the search endpoint has no host")
    if parsed.userinfo:
        raise WebSearchError("credentials must not be part of the endpoint URL")
    if parsed.query or parsed.fragment:
        raise WebSearchError("the search endpoint must not contain a query or fragment")
    if not allow_remote and not _is_loopback(host):
        raise WebSearchError(
            "only a loopback search endpoint is allowed; set "
            f"{ALLOW_REMOTE_ENV}=1 to permit a remote one"
        )
    return text.rstrip("/")


def search(
    query: Any,
    endpoint: str,
    *,
    limit: int = 5,
    timeout: float | None = None,
) -> dict[str, Any]:
    """Run one query against the configured endpoint.

    The endpoint is expected to be a SearXNG-compatible JSON API
    (`GET <endpoint>/search?q=…&format=json`). A different server is fine as long
    as it answers `{"results": [{"title", "url", "content"}]}` — the shape is read
    defensively and anything else reads as "no results", not a crash.

    ``timeout`` is the configured `web_search_timeout_seconds`. It used to be
    ignored: the route passed `limit` but not a timeout, so this module always used
    its own `DEFAULT_TIMEOUT_SECONDS`. The setting was rendered in Settings, saved
    to `config.json`, and read by nothing — the user's "5 seconds" was silently
    10. Clamped where it is used, because the config is hand-editable.
    """
    text = str(query or "").strip()
    if not text:
        raise WebSearchError("the search query is empty")
    if len(text) > MAX_QUERY_CHARS:
        raise WebSearchError(f"the search query is longer than {MAX_QUERY_CHARS} characters")

    base = validate_endpoint(endpoint, allow_remote=_allow_remote())
    count = max(1, min(MAX_RESULTS, int(limit) if isinstance(limit, int) else 5))
    effective_timeout = DEFAULT_TIMEOUT_SECONDS
    if isinstance(timeout, (int, float)) and timeout > 0:
        # Same floor/ceiling reasoning as `limit`: a 0 or negative timeout turns
        # every search into an instant failure, and an enormous one pins the turn.
        effective_timeout = max(MIN_TIMEOUT_SECONDS, min(MAX_TIMEOUT_SECONDS, float(timeout)))

    try:
        with httpx.Client(
            timeout=effective_timeout,
            # A search query is user text. It must not travel through a proxy the
            # user did not configure for this app (Clash/V2Ray leftovers are the
            # common case on Windows), and a redirect must not silently move it.
            trust_env=False,
            follow_redirects=False,
        ) as client:
            response = client.get(
                f"{base}/search",
                params={"q": text, "format": "json"},
                headers={"Accept": "application/json"},
            )
    except httpx.HTTPError as error:
        raise WebSearchError(f"the search endpoint could not be reached: {error}") from error

    if response.status_code != 200:
        raise WebSearchError(
            f"the search endpoint returned HTTP {response.status_code}"
        )
    raw = response.content
    if len(raw) > MAX_RESPONSE_BYTES:
        raise WebSearchError("the search endpoint returned an oversized response")

    try:
        payload = response.json()
    except ValueError as error:
        raise WebSearchError("the search endpoint did not return JSON") from error
    if not isinstance(payload, dict):
        raise WebSearchError("the search endpoint returned an unexpected document")

    results: list[dict[str, Any]] = []
    for item in payload.get("results") or []:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            # A `javascript:` or `file:` "result" would be rendered as a link.
            continue
        results.append(
            {
                "title": str(item.get("title") or url)[:MAX_TITLE_CHARS],
                "url": url[:2048],
                "snippet": str(item.get("content") or "")[:MAX_SNIPPET_CHARS],
            }
        )
        if len(results) >= count:
            break

    return {
        "tool": "web_search",
        "query": text,
        "endpoint_host": urlparse(base).hostname or "",
        "results": results,
        "truncated": len(results) >= count,
    }


def declaration() -> dict[str, Any]:
    """The tool schema, offered only when the feature is enabled."""
    return {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": (
                "Search the web for current facts, news and release details. You may "
                "call this repeatedly with different, focused queries; when the "
                "returned results are empty or insufficient, try a shorter query or "
                "follow up with web_fetch on a relevant source URL."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "The search query.",
                    }
                },
                "required": ["query"],
            },
        },
    }
