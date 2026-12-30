"""One executor for the two network tools (`web_search` / `web_fetch`).

Both callers that can run a tool must go through the same gate and the same
provider dispatch:

* the unified agent loop dispatches every model tool call through
  `agent_tools.run()`;
* the legacy execute route (`POST /api/chat/tools/execute`) still serves callers
  that execute one declared tool directly.

Before this module existed the web branches lived only in the execute route. The
agent loop received the declarations (so the model called `web_search` and
`web_fetch`) but `agent_tools.run()` had no executor and raised
`unknown tool: web_search` for every call. Keeping the config gate, argument
handling and error mapping here is what prevents the two paths from drifting
again: there is one gate (`web_fetch.gate_reason`) and one readable error type
(`WebToolError`).
"""
from __future__ import annotations

from typing import Any


class WebToolError(RuntimeError):
    """A network tool could not run; the message is safe to show verbatim."""


def execute(tool: str, arguments: dict[str, Any] | None, *, config: Any | None = None) -> dict[str, Any]:
    """Run `web_search` or `web_fetch` with the current config, or raise readably.

    The gate is re-checked on every call, not taken from the declaration: a model
    can echo a tool name from an earlier turn, and the user may have turned the
    switch off since. The arguments still go through the provider/validator
    functions (`web_search_providers.search` / `web_fetch.fetch`), so an empty
    query/URL or a forbidden link-local target is refused before any request.
    """
    name = str(tool or "").strip()
    if name not in ("web_search", "web_fetch"):
        raise WebToolError(f"unknown network tool: {name}")

    from core import web_fetch, web_search_providers

    if config is None:
        from config import get_config

        config = get_config()

    gate = web_fetch.gate_reason(config)
    if gate:
        raise WebToolError(gate)

    args = arguments if isinstance(arguments, dict) else {}
    try:
        if name == "web_search":
            return web_search_providers.search(
                args.get("query"),
                provider=config.get("web_search_provider") or "bing",
                endpoint=str(config.get("web_search_endpoint") or ""),
                api_key=str(config.get("web_search_api_key") or ""),
                limit=int(config.get("web_search_max_results") or 5),
                timeout=config.get("web_search_timeout_seconds"),
            )
        return web_fetch.fetch(
            args.get("url"),
            timeout=config.get("web_search_timeout_seconds"),
        )
    except (web_search_providers.WebSearchError, web_fetch.WebFetchError) as error:
        raise WebToolError(str(error)) from error
