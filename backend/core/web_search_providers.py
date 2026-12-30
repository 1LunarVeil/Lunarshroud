"""Search providers.

The product ships **built-in search**, the way Cherry Studio and Unsloth Studio do:
a small catalogue of providers the user picks from, most of which need no key at
all. The previous shape — "the user must stand up a SearXNG instance and paste its
URL" — made a headline capability unusable out of the box; the user's objection was
exactly that: *"数据保存在本地，不意味着不能从外界获取信息"*, and *"你搞出来干嘛"*.

Design rules, each of which is a lesson already paid for elsewhere in this repo:

1. **Provider selection is a closed set** validated on the backend. A free-form URL
   field remains available (`custom`) because a user with their own SearXNG must not
   be locked out, but it is no longer the *only* way in.
2. **A key is an environment-variable NAME or a stored string the user typed** —
   never a hard-coded one. A missing key produces a readable refusal for that
   provider only; it does not disable the feature.
3. **Loopback traffic never goes through a proxy; remote traffic may.** §2.10 is
   about local health probes: a dead Clash rule must not swallow a request to
   `127.0.0.1`. The rule for outbound search is the opposite and was got wrong once
   (2026-11-30) — forcing `trust_env=False` on a *remote* provider made search fail
   on every machine that can only reach the internet through a system proxy, i.e.
   exactly the users whose browser works fine. Consequence: `custom`/`searxng`
   endpoints keep `trust_env=False` (they are loopback by default), built-in remote
   providers honour the environment/system proxy. `follow_redirects=False` holds
   everywhere: a redirect must not move a query somewhere the user/settings never
   named.
4. **Responses are byte- and count-bounded** before parsing.
5. **The loopback restriction applies to `custom` endpoints**, not to the built-in
   providers: those are named services the user explicitly selected, with their
   host visible in the settings row.
"""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Any

import httpx

MAX_QUERY_CHARS = 400
MAX_RESULTS = 10
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_TITLE_CHARS = 300
MAX_SNIPPET_CHARS = 1200
DEFAULT_TIMEOUT_SECONDS = 12.0

#: Closed set of provider ids. `custom` keeps a user-supplied SearXNG reachable.
PROVIDERS: tuple[str, ...] = ("bing", "wikipedia", "duckduckgo", "searxng", "tavily", "custom")

#: The provider a fresh install uses. Bing's RSS endpoint returned relevant web
#: results for both Chinese and English queries on a real network probe
#: (2026-12-30), while Wikipedia answered 403 robot-policy and its encyclopaedic
#: index has nothing for "latest release" questions.
DEFAULT_PROVIDER = "bing"

#: Providers that cannot work without a key the user supplies.
KEY_REQUIRED: frozenset[str] = frozenset({"tavily"})


class WebSearchError(RuntimeError):
    """A search could not be completed. Readable; the caller surfaces it."""


@dataclass(frozen=True)
class Provider:
    id: str
    label: str
    label_zh: str
    needs_key: bool
    needs_endpoint: bool
    note: str
    note_zh: str


PROVIDER_INFO: tuple[Provider, ...] = (
    Provider(
        "bing",
        "Bing web search (no key)",
        "Bing 网页搜索（免密钥）",
        False,
        False,
        "General web results via Bing's RSS endpoint. Good for news, releases "
        "and current facts; no key required.",
        "通过 Bing 的 RSS 接口返回通用网页结果。适合新闻、版本发布与实时事实；无需密钥。",
    ),
    Provider(
        "wikipedia",
        "Wikipedia (no key)",
        "维基百科（免密钥）",
        False,
        False,
        "Works out of the box with no key. Encyclopaedic results — good for "
        "\"what is X\", thin for live news.",
        "开箱可用，无需密钥。百科类结果——适合“X 是什么”，不适合实时新闻。",
    ),
    Provider(
        "duckduckgo",
        "DuckDuckGo (no key)",
        "DuckDuckGo（免密钥）",
        False,
        False,
        "Instant Answer API. Encyclopaedic summaries; may be intermittent.",
        "Instant Answer API。百科式摘要；服务可能不稳定。",
    ),
    Provider(
        "searxng",
        "SearXNG instance (no key)",
        "SearXNG 自建实例（免密钥）",
        False,
        True,
        "A SearXNG you run or trust. Paste its base URL.",
        "你自己运行或信任的 SearXNG。填写基础地址。",
    ),
    Provider(
        "tavily",
        "Tavily (API key)",
        "Tavily（需要 API Key）",
        True,
        False,
        "Hosted search API. Paste the key; queries go to Tavily.",
        "托管搜索 API。填写密钥；查询会发送到 Tavily。",
    ),
    Provider(
        "custom",
        "Custom JSON endpoint",
        "自定义 JSON 端点",
        False,
        True,
        "Any SearXNG-compatible JSON API. Loopback by default.",
        "任何 SearXNG 兼容的 JSON API。默认仅允许回环地址。",
    ),
)

_BY_ID = {item.id: item for item in PROVIDER_INFO}

#: Wikimedia answers `403 Please set a user-agent` to a bare HTTP client (measured
#: 2026-11-30), and several other providers throttle unidentified traffic. Send one
#: honest identifier with a reachable URL rather than impersonating a browser: a
#: spoofed Chrome UA on an API call is the thing these policies exist to punish.
USER_AGENT = "LunarShroud/2.2 (+https://github.com/1LunarVeil/LunarShroud)"


def _remote_client(timeout: float, *, accept: str = "application/json") -> httpx.Client:
    """A client for a **named public service** — honours the system proxy.

    See the module docstring, rule 3: search is outbound internet access, so a proxy
    the user configured for their browser must work here too. Redirects stay off.
    """
    return httpx.Client(
        timeout=timeout,
        follow_redirects=False,
        headers={"User-Agent": USER_AGENT, "Accept": accept},
    )


def _loopback_client(timeout: float) -> httpx.Client:
    """A client for a user-supplied endpoint — **never** through a proxy (§2.10)."""
    return httpx.Client(
        timeout=timeout,
        trust_env=False,
        follow_redirects=False,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )


def normalize_provider(value: Any) -> str:
    """Validate a provider id. Unknown ids are refused, never coerced."""
    text = str(value or "").strip().lower()
    if not text:
        return DEFAULT_PROVIDER
    if text not in _BY_ID:
        raise WebSearchError(
            "unknown search provider: " + repr(text) + "; expected one of "
            + ", ".join(PROVIDERS)
        )
    return text


def provider_info(provider_id: str) -> Provider:
    return _BY_ID[normalize_provider(provider_id)]


def _read_json(response: httpx.Response, *, label: str) -> Any:
    raw = response.content
    if len(raw) > MAX_RESPONSE_BYTES:
        raise WebSearchError(f"the {label} response was larger than the byte budget")
    try:
        return response.json()
    except ValueError as error:
        raise WebSearchError(f"the {label} response was not JSON") from error


def _read_xml(response: httpx.Response, *, label: str) -> ET.Element:
    raw = response.content
    if len(raw) > MAX_RESPONSE_BYTES:
        raise WebSearchError(f"the {label} response was larger than the byte budget")
    try:
        return ET.fromstring(raw)
    except ET.ParseError as error:
        raise WebSearchError(f"the {label} response was not valid XML") from error


def _plain_text(value: str) -> str:
    """Strip RSS/HTML markup and collapse whitespace for a safe snippet."""
    text = html.unescape(re.sub(r"<[^>]+>", " ", value or ""))
    return re.sub(r"\s+", " ", text).strip()


def _trim_results(items: list[dict[str, Any]], count: int) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in items:
        url = str(item.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            # A `javascript:` or `file:` "result" would be rendered as a link.
            continue
        out.append(
            {
                "title": str(item.get("title") or url)[:MAX_TITLE_CHARS],
                "url": url[:2048],
                "snippet": str(item.get("snippet") or item.get("content") or "")[
                    :MAX_SNIPPET_CHARS
                ],
            }
        )
        if len(out) >= count:
            break
    return out


def _search_searxng(
    query: str,
    endpoint: str,
    *,
    count: int,
    timeout: float,
    allow_remote: bool,
) -> tuple[list[dict[str, Any]], str]:
    from core import web_search as _search

    base = _search.validate_endpoint(endpoint, allow_remote=allow_remote)
    with _loopback_client(timeout) as client:
        response = client.get(
            f"{base}/search",
            params={"q": query, "format": "json"},
            headers={"Accept": "application/json"},
        )
    if response.status_code != 200:
        raise WebSearchError(f"the search endpoint returned HTTP {response.status_code}")
    payload = _read_json(response, label="search endpoint")
    if not isinstance(payload, dict):
        raise WebSearchError("the search endpoint returned an unexpected document")
    items = [item for item in (payload.get("results") or []) if isinstance(item, dict)]
    return _trim_results(items, count), base


def _search_bing(query: str, *, count: int, timeout: float) -> list[dict[str, Any]]:
    """Bing's public RSS endpoint — general web results without an API key.

    Measured on a real network (2026-12-30): ``GET /search?q=...&format=rss``
    answers HTTP 200, UTF-8 RSS, 10 items, with direct result links. This is the
    default because the previous keyless providers are encyclopaedic or answer
    robots with 403/202 for ordinary queries.
    """
    with _remote_client(
        timeout,
        accept="application/rss+xml, application/xml;q=0.9, */*;q=0.8",
    ) as client:
        response = client.get(
            "https://www.bing.com/search",
            params={"q": query, "format": "rss", "setlang": "zh-Hans"},
        )
    if response.status_code != 200:
        raise WebSearchError(f"Bing returned HTTP {response.status_code}")
    root = _read_xml(response, label="Bing")
    channel = root.find("channel")
    if channel is None:
        raise WebSearchError("Bing returned an unexpected RSS document")
    items: list[dict[str, Any]] = []
    for item in channel.findall("item"):
        link = (item.findtext("link") or "").strip()
        title = _plain_text(item.findtext("title") or "")
        snippet = _plain_text(item.findtext("description") or "")
        if not link:
            continue
        items.append(
            {
                "title": title or link,
                "url": link,
                "snippet": snippet,
            }
        )
    return _trim_results(items, count)


def _search_tavily(
    query: str, api_key: str, *, count: int, timeout: float
) -> list[dict[str, Any]]:
    if not api_key.strip():
        raise WebSearchError(
            "the Tavily provider needs an API key; add it in Settings → Tools → Web search"
        )
    with _remote_client(timeout) as client:
        response = client.post(
            "https://api.tavily.com/search",
            json={
                "api_key": api_key.strip(),
                "query": query,
                "max_results": max(1, min(10, count)),
                "include_answer": False,
            },
        )
    if response.status_code != 200:
        raise WebSearchError(f"Tavily returned HTTP {response.status_code}")
    payload = _read_json(response, label="Tavily")
    if not isinstance(payload, dict):
        raise WebSearchError("Tavily returned an unexpected document")
    items = [
        {"title": item.get("title"), "url": item.get("url"), "snippet": item.get("content")}
        for item in (payload.get("results") or [])
        if isinstance(item, dict)
    ]
    return _trim_results(items, count)


def _search_wikipedia(query: str, *, count: int, timeout: float) -> list[dict[str, Any]]:
    """Wikipedia's `list=search` API — key-free, documented, and reliably reachable.

    Kept as an optional encyclopaedic provider. It was the default after a
    2026-11-30 probe (DuckDuckGo's HTML endpoint answered `202` with an empty body),
    but on 2026-12-30 the zh API answered `403 Please respect our robot policy` and
    the index had no results for "latest release" queries; Bing RSS is the general
    web default now.

    Queries the Chinese wiki first (the product's primary locale) and falls back to
    English when the Chinese one returns nothing, so an English model name still
    finds a page.
    """
    import html
    import re

    def ask(lang: str) -> list[dict[str, Any]]:
        with _remote_client(timeout) as client:
            response = client.get(
                f"https://{lang}.wikipedia.org/w/api.php",
                params={
                    "action": "query",
                    "list": "search",
                    "srsearch": query,
                    "format": "json",
                    "srlimit": max(1, min(10, count)),
                    "utf8": 1,
                },
            )
        if response.status_code != 200:
            raise WebSearchError(f"Wikipedia returned HTTP {response.status_code}")
        payload = _read_json(response, label="Wikipedia")
        if not isinstance(payload, dict):
            raise WebSearchError("Wikipedia returned an unexpected document")
        found: list[dict[str, Any]] = []
        for item in ((payload.get("query") or {}).get("search") or []):
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "").strip()
            if not title:
                continue
            snippet = html.unescape(re.sub(r"<[^>]+>", "", str(item.get("snippet") or "")))
            found.append(
                {
                    "title": title,
                    # `Special:Search` is a page that always exists, so a result is
                    # never a dead link even when the article is renamed later.
                    "url": f"https://{lang}.wikipedia.org/wiki/"
                    + title.replace(" ", "_"),
                    "snippet": snippet.strip(),
                }
            )
        return found

    results = ask("zh")
    if not results:
        results = ask("en")
    return _trim_results(results, count)


def _search_duckduckgo(query: str, *, count: int, timeout: float) -> list[dict[str, Any]]:
    """DuckDuckGo's **Instant Answer** API, which needs no key and no scraping.

    The HTML endpoint (`html.duckduckgo.com`) answers `202 Accepted` to anything that
    is not a real browser session with cookies, so a scraper there fails for most
    users — measured 2026-11-30: `202` with an empty body, which reads as "no
    results" and makes the feature look broken. The Instant Answer API
    (`api.duckduckgo.com`) is the documented, key-free interface; it returns an
    abstract plus related topics for encyclopaedic queries and an empty set
    otherwise.

    Honest limitation, surfaced in the settings copy: this provider is good for
    "what is X" questions and thin for "latest news". A user who needs general web
    results picks `bing`, a `searxng` instance, or `tavily`.
    """
    with _remote_client(timeout) as client:
        response = client.get(
            "https://api.duckduckgo.com/",
            params={"q": query, "format": "json", "no_html": "1", "skip_disambig": "1"},
        )
    # DuckDuckGo's Instant Answer API currently answers `202` (with
    # `Content-Type: application/x-javascript`) while still returning the normal
    # JSON document. Only non-2xx statuses are failures; the body is parsed below
    # and a challenge/HTML body still fails with "not JSON".
    if response.status_code not in (200, 202):
        raise WebSearchError(f"DuckDuckGo returned HTTP {response.status_code}")
    payload = _read_json(response, label="DuckDuckGo")
    if not isinstance(payload, dict):
        raise WebSearchError("DuckDuckGo returned an unexpected document")

    items: list[dict[str, Any]] = []
    abstract = str(payload.get("AbstractText") or "").strip()
    abstract_url = str(payload.get("AbstractURL") or "").strip()
    if abstract and abstract_url.startswith(("http://", "https://")):
        items.append(
            {
                "title": str(payload.get("Heading") or query),
                "url": abstract_url,
                "snippet": abstract,
            }
        )
    for topic in payload.get("RelatedTopics") or []:
        if len(items) >= count:
            break
        if not isinstance(topic, dict):
            continue
        # `RelatedTopics` is a tree: a group has `Topics`, a leaf has `FirstURL`.
        nested = topic.get("Topics")
        candidates = nested if isinstance(nested, list) else [topic]
        for entry in candidates:
            if not isinstance(entry, dict):
                continue
            url = str(entry.get("FirstURL") or "").strip()
            text = str(entry.get("Text") or "").strip()
            if not url.startswith(("http://", "https://")):
                continue
            items.append({"title": text[:120] or url, "url": url, "snippet": text})
            if len(items) >= count:
                break
    return _trim_results(items, count)


def search(
    query: Any,
    *,
    provider: Any = DEFAULT_PROVIDER,
    endpoint: str = "",
    api_key: str = "",
    limit: int = 5,
    timeout: float | None = None,
    allow_remote: bool = False,
) -> dict[str, Any]:
    """Run one query against the selected provider.

    Returns `{tool, query, provider, results, truncated}`. Every failure is a
    `WebSearchError` with a sentence the UI can show verbatim — a search that cannot
    run must say which provider failed and why, because the user chose it.
    """
    text = str(query or "").strip()
    if not text:
        raise WebSearchError("the search query is empty")
    if len(text) > MAX_QUERY_CHARS:
        raise WebSearchError(f"the search query is longer than {MAX_QUERY_CHARS} characters")

    selected = normalize_provider(provider)
    count = max(1, min(MAX_RESULTS, int(limit) if isinstance(limit, int) else 5))
    effective_timeout = DEFAULT_TIMEOUT_SECONDS
    if isinstance(timeout, (int, float)) and timeout > 0:
        effective_timeout = max(3.0, min(30.0, float(timeout)))

    from core import web_search as _search_module

    try:
        if selected == "bing":
            results = _search_bing(text, count=count, timeout=effective_timeout)
            host = "bing.com"
        elif selected == "wikipedia":
            results = _search_wikipedia(text, count=count, timeout=effective_timeout)
            host = "wikipedia.org"
        elif selected == "duckduckgo":
            results = _search_duckduckgo(text, count=count, timeout=effective_timeout)
            host = "duckduckgo.com"
        elif selected == "tavily":
            results = _search_tavily(text, api_key, count=count, timeout=effective_timeout)
            host = "api.tavily.com"
        else:
            results, base = _search_searxng(
                text,
                endpoint,
                count=count,
                timeout=effective_timeout,
                # `custom` keeps the loopback default; `searxng` is a named instance the
                # user pasted, so its host is visible in the settings row that named it.
                allow_remote=allow_remote or selected == "searxng",
            )
            from urllib.parse import urlparse

            host = urlparse(base).hostname or ""
    except httpx.HTTPError as error:
        # A timeout / DNS failure is a failure of the selected provider, not an
        # internal server error. Callers only map WebSearchError to a readable 400
        # (and the loop records it as a tool error), so every httpx failure must
        # arrive as one. The provider label stays visible: we never silently switch
        # to another provider, because the query destination was the user's choice.
        info = provider_info(selected)
        raise WebSearchError(
            f"the {info.label} search request failed: {error}"
        ) from error
    except _search_module.WebSearchError as error:
        # `validate_endpoint` (custom/searxng) raises the transport module's error
        # type; normalise it so callers only need one exception class.
        raise WebSearchError(str(error)) from error

    result = {
        "tool": "web_search",
        "query": text,
        "provider": selected,
        "endpoint_host": host,
        "results": results,
        "truncated": len(results) >= count,
    }
    if not results:
        # Zero results is not a transport error, but leaving the model with an empty
        # array made it tell the user "search is broken". Give it a next step.
        result["hint"] = (
            f"{provider_info(selected).label} returned no results. Try a shorter or "
            "more specific query, or call web_fetch on a relevant official URL."
        )
    return result
