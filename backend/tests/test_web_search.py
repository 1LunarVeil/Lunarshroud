"""Optional web search.

The feature is an explicitly opted-in network call in an offline-first product, so
the tests are mostly about the **guards**: disabled means "no tool", a remote
endpoint is refused by default, a redirect is not followed, and the response is
bounded in both bytes and results.
"""
from __future__ import annotations

import json

import httpx
import pytest
from core import web_search


class _FakeResponse:
    def __init__(self, status: int, payload: object, *, oversized: bool = False):
        self.status_code = status
        self._payload = payload
        self.content = b"x" * (web_search.MAX_RESPONSE_BYTES + 10) if oversized else json.dumps(payload).encode()

    def json(self):
        return self._payload


def test_the_configured_timeout_is_actually_used(monkeypatch):
    """`web_search_timeout_seconds` must reach the HTTP client.

    It was rendered in Settings, validated by the backend, saved to `config.json`
    — and read by nothing. The route passed `limit` but not a timeout, so this
    module always used its own 10-second constant: a user who set 3 seconds got 10
    and had no way to tell. Found 2026-11-27 by scanning for config keys with no
    backend reader.
    """
    captured: dict[str, object] = {}

    original_init = httpx.Client.__init__

    def fake_init(self, *args, **kwargs):
        captured["timeout"] = kwargs.get("timeout")
        return original_init(self, *args, **kwargs)

    def fake_get(self, url, params=None, headers=None):
        return _FakeResponse(200, {"results": []})

    monkeypatch.setattr(httpx.Client, "__init__", fake_init)
    monkeypatch.setattr(httpx.Client, "get", fake_get)

    web_search.search("hi", "http://127.0.0.1:8080", timeout=3)
    assert captured["timeout"] == 3.0

    # No argument keeps the historical default rather than becoming "no timeout".
    web_search.search("hi", "http://127.0.0.1:8080")
    assert captured["timeout"] == web_search.DEFAULT_TIMEOUT_SECONDS


def test_a_nonsense_timeout_is_clamped_not_passed_through(monkeypatch):
    """The config file is hand-editable, so 0 or -1 must not reach httpx.

    A zero timeout makes every search fail instantly, which reads as "the feature
    is broken" rather than "the value is invalid"; a huge one pins a chat turn.
    """
    captured: dict[str, object] = {}
    original_init = httpx.Client.__init__

    def fake_init(self, *args, **kwargs):
        captured["timeout"] = kwargs.get("timeout")
        return original_init(self, *args, **kwargs)

    monkeypatch.setattr(httpx.Client, "__init__", fake_init)
    monkeypatch.setattr(
        httpx.Client,
        "get",
        lambda self, url, params=None, headers=None: _FakeResponse(200, {"results": []}),
    )

    for bad in (0, -5, None, "soon"):
        web_search.search("hi", "http://127.0.0.1:8080", timeout=bad)
        assert captured["timeout"] == web_search.DEFAULT_TIMEOUT_SECONDS, bad

    web_search.search("hi", "http://127.0.0.1:8080", timeout=10_000)
    assert captured["timeout"] == web_search.MAX_TIMEOUT_SECONDS


def test_validate_refuses_a_remote_endpoint_by_default():
    with pytest.raises(web_search.WebSearchError, match="loopback"):
        web_search.validate_endpoint("http://192.168.1.20:8080", allow_remote=False)
    assert web_search.validate_endpoint("http://192.168.1.20:8080", allow_remote=True)


def test_validate_refuses_credentials_query_and_bad_scheme():
    for bad in (
        "http://user:pw@127.0.0.1:8080",
        "http://127.0.0.1:8080/?format=json",
        "ftp://127.0.0.1:8080",
        "not a url",
        "http://127.0.0.1:abc",
    ):
        with pytest.raises(web_search.WebSearchError):
            web_search.validate_endpoint(bad, allow_remote=True)


def test_search_returns_bounded_normalised_results(monkeypatch):
    payload = {
        "results": [
            {"title": "A", "url": "https://example.com/a", "content": "alpha"},
            {"title": "B", "url": "javascript:alert(1)", "content": "dropped"},
            {"title": "C", "url": "https://example.com/c", "content": "gamma"},
        ]
    }

    def fake_get(self, url, params=None, headers=None):
        assert url == "http://127.0.0.1:8080/search"
        assert params["q"] == "hello" and params["format"] == "json"
        return _FakeResponse(200, payload)

    monkeypatch.setattr(httpx.Client, "get", fake_get)
    result = web_search.search("hello", "http://127.0.0.1:8080", limit=5)

    assert result["tool"] == "web_search"
    assert result["endpoint_host"] == "127.0.0.1"
    assert [hit["url"] for hit in result["results"]] == [
        "https://example.com/a",
        "https://example.com/c",
    ], "a javascript: URL must never be returned as a result"


def test_search_never_follows_a_redirect(monkeypatch):
    seen = {}

    def fake_get(self, url, params=None, headers=None):
        seen["follow_redirects"] = self.follow_redirects
        return _FakeResponse(302, {})

    monkeypatch.setattr(httpx.Client, "get", fake_get)
    with pytest.raises(web_search.WebSearchError, match="302"):
        web_search.search("q", "http://127.0.0.1:8080")
    assert seen["follow_redirects"] is False


def test_search_never_uses_an_environment_proxy(monkeypatch):
    seen = {}

    def fake_get(self, url, params=None, headers=None):
        seen["trust_env"] = self.trust_env
        return _FakeResponse(200, {"results": []})

    monkeypatch.setattr(httpx.Client, "get", fake_get)
    web_search.search("q", "http://127.0.0.1:8080")
    assert seen["trust_env"] is False, "a search query must not travel through an unconfigured proxy"


def test_search_refuses_an_oversized_response(monkeypatch):
    monkeypatch.setattr(
        httpx.Client, "get", lambda self, url, params=None, headers=None: _FakeResponse(200, {}, oversized=True)
    )
    with pytest.raises(web_search.WebSearchError, match="oversized"):
        web_search.search("q", "http://127.0.0.1:8080")


def test_search_refuses_an_empty_or_huge_query():
    with pytest.raises(web_search.WebSearchError, match="empty"):
        web_search.search("   ", "http://127.0.0.1:8080")
    with pytest.raises(web_search.WebSearchError, match="longer"):
        web_search.search("x" * (web_search.MAX_QUERY_CHARS + 1), "http://127.0.0.1:8080")


def test_the_declaration_is_only_offered_when_enabled():
    from core import agent_declarations

    off = {tool["function"]["name"] for tool in agent_declarations.tool_declarations()}
    on = {
        tool["function"]["name"]
        for tool in agent_declarations.tool_declarations(web_search_enabled=True)
    }
    assert "web_search" not in off
    assert "web_search" in on


def test_the_execute_route_refuses_search_when_the_setting_is_off(monkeypatch):
    """A model can echo a tool name from an earlier turn; config must still win."""
    import asyncio

    import config as backend_config
    from api import chat as chat_api
    from fastapi import HTTPException

    monkeypatch.setitem(backend_config.get_config(), "web_search_enabled", False)
    with pytest.raises(HTTPException) as caught:
        asyncio.run(
            chat_api.api_execute_chat_tool(
                {"name": "web_search", "arguments": {"query": "x"}, "root": ""}
            )
        )
    assert caught.value.status_code == 400
    # 与 web_fetch 共用 `web_fetch.gate_reason` 的同一句可读原因——两把锁
    # 一把钥匙，报错文案也必须同源，否则"为什么 search 报 A、fetch 报 B"
    # 会让人以为它们是两个开关。
    #
    # 文案在 2026-11-30 改过一次：开关不再是"联网总闸"（默认开着），而是
    # "应用内是否启用搜索"，所以措辞要说明是设置里的开关。
    assert caught.value.detail == "联网搜索已在设置里关闭"


def test_search_is_usable_out_of_the_box_with_a_keyless_provider():
    """A fresh install must be able to search **without configuring anything**.

    The earlier contract asserted the opposite (``web_search_enabled is False``).
    That was reverted at the user's direction: it shipped a headline capability that
    could only be switched on by standing up a SearXNG instance and pasting its URL.
    The safety gate is the per-call approval card, not a dead default.

    What must still hold for the defaults: the selected provider needs no key and no
    endpoint, and no credential is shipped.
    """
    import config as backend_config

    defaults = backend_config.DEFAULT_CONFIG
    assert defaults["web_search_enabled"] is True
    assert defaults["web_search_provider"] == "bing"
    assert defaults["web_tools_auto_approve"] is True
    assert defaults["web_search_endpoint"] == ""
    assert defaults["web_search_api_key"] == ""


def test_the_general_search_default_reaches_an_existing_wikipedia_config_once():
    """The old shipped default no longer returns useful web results.

    `DEFAULT_CONFIG` alone only reaches new installs: every existing config.json
    already stores `"web_search_provider": "wikipedia"`. Marker 4 moves only that
    exact old default to Bing, once — a later deliberate choice of Wikipedia stays.
    """
    import config as backend_config

    stale = {
        **backend_config.DEFAULT_CONFIG,
        "web_search_provider": "wikipedia",
        "_default_migrations": [1, 2, 3],
    }
    moved = backend_config._apply_one_time_default_updates(stale)
    assert moved["web_search_provider"] == "bing"
    assert 4 in moved["_default_migrations"]
    assert {1, 2, 3}.issubset(moved["_default_migrations"])

    # A later explicit choice must survive the next load.
    chosen = {**moved, "web_search_provider": "wikipedia"}
    again = backend_config._apply_one_time_default_updates(chosen)
    assert again["web_search_provider"] == "wikipedia"
    assert again["_default_migrations"] == moved["_default_migrations"]

    # A fresh config already carries the new default; marker 4 is recorded anyway.
    fresh = backend_config._apply_one_time_default_updates(
        dict(backend_config.DEFAULT_CONFIG)
    )
    assert fresh["web_search_provider"] == "bing"
    assert 4 in fresh["_default_migrations"]


def test_bing_rss_parses_titles_links_and_plain_snippets(monkeypatch):
    """Bing's RSS shape: markup in description must not reach the model raw."""
    from core import web_search_providers as providers

    rss = (
        '<?xml version="1.0" encoding="utf-8"?><rss version="2.0"><channel>'
        "<title>Bing</title>"
        "<item><title>Kimi 最新发布</title>"
        "<link>https://www.kimi.com/</link>"
        "<description><![CDATA[<b>Kimi</b> &amp; Moonshot 发布新模型]]></description></item>"
        "<item><title>Second</title><link>https://example.com/a</link>"
        "<description>plain</description></item>"
        "<item><title>Bad</title><link>javascript:alert(1)</link>"
        "<description>dropped</description></item>"
        "</channel></rss>"
    ).encode()
    seen: dict[str, object] = {}

    class _RssResponse:
        status_code = 200
        content = rss

    original_init = httpx.Client.__init__

    def fake_init(self, *args, **kwargs):
        seen.update(kwargs)
        return original_init(self, *args, **kwargs)

    def fake_get(self, url, params=None, headers=None):
        seen["url"] = url
        seen["params"] = params
        return _RssResponse()

    monkeypatch.setattr(httpx.Client, "__init__", fake_init)
    monkeypatch.setattr(httpx.Client, "get", fake_get)

    result = providers.search("Kimi 最新模型", provider="bing", limit=2)
    assert seen["url"] == "https://www.bing.com/search"
    assert seen["params"] == {"q": "Kimi 最新模型", "format": "rss", "setlang": "zh-Hans"}
    headers = seen.get("headers") or {}
    assert "rss" in str(headers.get("Accept", "")).lower()
    assert result["provider"] == "bing"
    assert result["results"] == [
        {
            "title": "Kimi 最新发布",
            "url": "https://www.kimi.com/",
            "snippet": "Kimi & Moonshot 发布新模型",
        },
        {"title": "Second", "url": "https://example.com/a", "snippet": "plain"},
    ]


def test_bing_invalid_xml_and_empty_results_are_readable(monkeypatch):
    from core import web_search_providers as providers

    class _Response:
        def __init__(self, status_code, content):
            self.status_code = status_code
            self.content = content

    monkeypatch.setattr(
        httpx.Client,
        "get",
        lambda self, url, params=None, headers=None: _Response(200, b"<html>not rss"),
    )
    with pytest.raises(providers.WebSearchError, match="not valid XML"):
        providers.search("q", provider="bing")

    monkeypatch.setattr(
        httpx.Client,
        "get",
        lambda self, url, params=None, headers=None: _Response(
            200, b'<?xml version="1.0"?><rss><channel></channel></rss>'
        ),
    )
    empty = providers.search("q", provider="bing", limit=3)
    assert empty["results"] == []
    assert "no results" in empty["hint"]
    assert empty["provider"] == "bing"

    monkeypatch.setattr(
        httpx.Client,
        "get",
        lambda self, url, params=None, headers=None: _Response(503, b""),
    )
    with pytest.raises(providers.WebSearchError, match="HTTP 503"):
        providers.search("q", provider="bing")


def test_an_empty_provider_id_uses_the_default_general_provider(monkeypatch):
    from core import web_search_providers as providers

    seen_provider: list[str] = []

    def fake_bing(query, *, count, timeout):
        seen_provider.append("bing")
        return [{"title": "R", "url": "https://example.com/", "snippet": "s"}]

    monkeypatch.setattr(providers, "_search_bing", fake_bing)
    result = providers.search("q", provider="")
    assert seen_provider == ["bing"]
    assert result["provider"] == "bing"
    assert result["endpoint_host"] == "bing.com"
    assert providers.normalize_provider("") == "bing"


def test_the_frontend_provider_list_matches_the_backend_closed_set():
    """A provider offered in the UI that the backend refuses is a dead option.

    The settings dropdown is a hand-written list (`SEARCH_PROVIDERS` in
    `SystemTab.tsx`) because it also needs a label key and two boolean prerequisites
    per row. That duplication is only safe if it is **reconciled in both
    directions**: a provider added on one side alone would either 400 on save or
    never appear in the picker.
    """
    from pathlib import Path

    import config as backend_config
    from core import web_search_providers

    # The two backend sources of truth must agree with each other first.
    assert set(backend_config.WEB_SEARCH_PROVIDERS) == set(web_search_providers.PROVIDERS)
    assert [item.id for item in web_search_providers.PROVIDER_INFO] == list(
        web_search_providers.PROVIDERS
    )

    tab = Path(__file__).resolve().parents[2] / "ui" / "src" / "features" / "settings" / "tabs" / "SystemTab.tsx"
    source = tab.read_text(encoding="utf-8")
    block = source.split("const SEARCH_PROVIDERS = [", 1)
    assert len(block) == 2, "cannot find SEARCH_PROVIDERS in SystemTab.tsx"
    offered = set()
    for line in block[1].split("] as const", 1)[0].splitlines():
        stripped = line.strip()
        if stripped.startswith("{ id: '"):
            offered.add(stripped.split("'")[1])
    assert offered, "SEARCH_PROVIDERS parsed as empty; the scan is not seeing it"
    assert offered == set(web_search_providers.PROVIDERS), (
        "the settings dropdown and the backend closed set disagree: "
        f"ui-only={sorted(offered - set(web_search_providers.PROVIDERS))}, "
        f"backend-only={sorted(set(web_search_providers.PROVIDERS) - offered)}"
    )


def _capture_client_kwargs(monkeypatch, payload):
    """Record every `httpx.Client(...)` the provider layer builds."""
    from core import web_search_providers as providers

    seen: list[dict[str, object]] = []
    original_init = httpx.Client.__init__

    def fake_init(self, *args, **kwargs):
        seen.append(dict(kwargs))
        return original_init(self, *args, **kwargs)

    monkeypatch.setattr(httpx.Client, "__init__", fake_init)
    monkeypatch.setattr(
        httpx.Client,
        "get",
        lambda self, url, params=None, headers=None: _FakeResponse(200, payload),
    )
    monkeypatch.setattr(
        httpx.Client,
        "post",
        lambda self, url, params=None, headers=None, json=None: _FakeResponse(200, payload),
    )
    assert providers is not None
    return seen


def test_remote_providers_honour_the_system_proxy_while_loopback_endpoints_do_not(monkeypatch):
    """§2.10 is about **loopback**; getting the polarity backwards breaks search.

    Measured 2026-11-30 on this machine: it reaches the internet only through
    `https_proxy=http://127.0.0.1:7890`. The provider layer forced
    `trust_env=False` on every client — the right rule for a local health probe and
    the wrong one for outbound internet access. A Wikipedia query died at the TLS
    handshake while `curl` through the same proxy returned 200, so every user whose
    browser works fine would have reported "search is broken".

    So a built-in public provider must let httpx use the configured proxy, while a
    user-supplied endpoint (loopback by default) must still bypass it.
    """
    from core import web_search_providers as providers

    seen = _capture_client_kwargs(monkeypatch, {"query": {"search": []}})
    providers.search("q", provider="wikipedia", timeout=5)
    assert seen, "the Wikipedia provider built no client"
    for kwargs in seen:
        assert kwargs.get("trust_env") is not False, (
            "a remote provider must not disable the environment proxy: on a "
            "proxy-only network that turns every search into a timeout"
        )
        assert kwargs.get("follow_redirects") is False, (
            "search must never follow a redirect to a host the approval card never named"
        )
        headers = kwargs.get("headers") or {}
        assert any(key.lower() == "user-agent" for key in headers), (
            "Wikimedia answers 403 to a client with no User-Agent; every provider "
            "request must identify itself"
        )

    seen.clear()
    providers.search("q", provider="custom", endpoint="http://127.0.0.1:8080", timeout=5)
    assert seen, "the custom-endpoint provider built no client"
    for kwargs in seen:
        assert kwargs.get("trust_env") is False, (
            "a user-supplied (loopback by default) endpoint must never travel "
            "through a system proxy"
        )


def test_the_provider_user_agent_is_a_contactable_identifier():
    """The header is not cosmetic: without it Wikimedia returns 403.

    Pins the reason it exists so a later "simplify the client" change cannot drop it
    and reintroduce a search that fails only against the real service.
    """
    from core import web_search_providers as providers

    assert "LunarShroud" in providers.USER_AGENT
    assert "http" in providers.USER_AGENT, (
        "provider policies ask for a contactable identifier, not a bare product name"
    )


# ---------------------------------------------------------------------------
# 可用性边界（2026-12 Task 1.1）：后端是唯一真相。
# ---------------------------------------------------------------------------


def _config_response(monkeypatch, **overrides):
    """直接调用 `GET /api/system/config` 的处理器，返回 (配置, 响应体)。

    用 monkeypatch 替换 `api.system.get_config`（模块级导入，patch `config`
    模块的函数打不到它），避免依赖 TestClient 的鉴权与磁盘配置。
    """
    import asyncio

    import config as backend_config
    from api import system as system_api

    candidate = dict(backend_config.DEFAULT_CONFIG)
    candidate.update(overrides)
    monkeypatch.setattr(system_api, "get_config", lambda: candidate)
    body = asyncio.run(system_api.api_get_config())
    return candidate, body


def test_the_config_endpoint_reports_the_web_search_gate(monkeypatch):
    """`web_search_available` / `web_search_unavailable_reason` == `gate_reason()`.

    前端曾用「端点是否非空」判断图标可用性，而默认服务商 wikipedia 免端点，
    于是搜索完全可用、图标却永久禁用。响应里的两个派生字段必须与
    `core.web_fetch.gate_reason()` 逐字一致 —— 判定只有一份。
    """
    from core import web_fetch

    # 默认（wikipedia）：免端点免密钥，可用。
    _, body = _config_response(monkeypatch)
    assert body["web_search_available"] is True
    assert body["web_search_unavailable_reason"] is None

    cases = {
        "wikipedia keeps working with an empty endpoint": {},
        "searxng needs an endpoint": {
            "web_search_provider": "searxng",
            "web_search_endpoint": "",
        },
        "tavily needs a key": {
            "web_search_provider": "tavily",
            "web_search_api_key": "",
        },
        "the global switch is off": {"web_search_enabled": False},
    }
    for label, overrides in cases.items():
        candidate, response = _config_response(monkeypatch, **overrides)
        expected = web_fetch.gate_reason(candidate)
        assert response["web_search_available"] is (expected is None), label
        assert response["web_search_unavailable_reason"] == expected, label

    # 三个不可用分支各自给出可执行的原因。
    _, blocked = _config_response(
        monkeypatch, web_search_provider="searxng", web_search_endpoint=""
    )
    assert blocked["web_search_available"] is False
    assert "端点" in blocked["web_search_unavailable_reason"]

    _, blocked = _config_response(
        monkeypatch, web_search_provider="tavily", web_search_api_key=""
    )
    assert blocked["web_search_available"] is False
    assert "API Key" in blocked["web_search_unavailable_reason"]

    _, blocked = _config_response(monkeypatch, web_search_enabled=False)
    assert blocked["web_search_available"] is False
    assert blocked["web_search_unavailable_reason"]


def test_the_config_endpoint_still_redacts_the_gateway_key(monkeypatch):
    """派生字段不得破坏网关密钥脱敏（`api_server_key` 永远为空串）。"""
    _, body = _config_response(monkeypatch, api_server_key="gateway-secret")
    assert body["api_server_key"] == ""
    assert "gateway-secret" not in json.dumps(body)
    assert "web_search_available" in body


def test_the_config_endpoint_redacts_the_web_search_key(monkeypatch):
    """联网搜索密钥同样不得回传（2026-12-04 审计 finding 2 / AGENTS §2.40）。

    README 早就承诺"API 密钥不出现在 API 响应"，但这条端点只清空了
    `api_server_key`，`web_search_api_key` 仍以明文进了 WebView 的 JS 内存。
    现在值被清空，只保留 `web_search_key_configured` 布尔。
    """
    secret = "tvly-" + "s" * 24
    _, body = _config_response(monkeypatch, web_search_api_key=secret)
    assert body["web_search_api_key"] == ""
    assert secret not in json.dumps(body)
    assert body["web_search_key_configured"] is True

    # 未配置与已配置必须可区分，否则页面无法显示状态。
    _, empty = _config_response(monkeypatch)
    assert empty["web_search_key_configured"] is False


def test_putting_an_empty_web_search_key_keeps_the_stored_one(monkeypatch):
    """空串 = 保持不变；输入新值才能替换。

    设置页把 GET 的脱敏响应整份播种进草稿再 PUT 回来，所以"空串"若被当成
    "清空"，改个别的设置就会静默删掉用户已配置的搜索密钥。清除必须走
    `DELETE /api/system/web-search/key`。
    """
    import asyncio

    import config as backend_config
    from api import system as system_api

    captured: dict[str, object] = {}

    def fake_update(updates):
        captured["updates"] = dict(updates)
        merged = dict(backend_config.DEFAULT_CONFIG)
        merged.update(updates)
        return merged

    monkeypatch.setattr(system_api, "update_config", fake_update)

    asyncio.run(
        system_api.api_update_config(
            {"theme": "dark", "web_search_api_key": "", "web_search_key_configured": True}
        )
    )
    updates = captured["updates"]
    assert "web_search_api_key" not in updates
    assert "web_search_key_configured" not in updates
    assert updates["theme"] == "dark"

    asyncio.run(system_api.api_update_config({"web_search_api_key": "tvly-new"}))
    assert captured["updates"]["web_search_api_key"] == "tvly-new"


def test_the_web_search_key_has_its_own_clear_route(monkeypatch):
    """清除是一个独立动作，不能依附在任何"保存设置"的路径上。"""
    import asyncio

    import config as backend_config
    from api import system as system_api

    captured: dict[str, object] = {}

    def fake_update(updates):
        captured["updates"] = dict(updates)
        merged = dict(backend_config.DEFAULT_CONFIG)
        merged.update(updates)
        return merged

    monkeypatch.setattr(system_api, "update_config", fake_update)
    result = asyncio.run(system_api.api_web_search_key_delete())
    assert result == {"cleared": True, "web_search_key_configured": False}
    assert captured["updates"] == {"web_search_api_key": ""}


def test_saving_the_settings_form_back_ignores_the_derived_fields(monkeypatch):
    """设置页把 GET 整份响应 PUT 回来：派生字段必须被忽略而不是 400。

    `update_config` 对未知键直接拒绝；`useConfigForm.save` 提交的是整份草稿，
    所以派生字段若不在这里剔除，"改个端口后保存"会立刻失败。

    这里喂进去的是 **`GET /api/system/config` 的真实响应**（含 `shortcuts`、
    `web_search_key_configured` 等四个派生字段），而不是手工挑的两个：只测
    手写字段会让"新增派生字段时忘了加进 `DERIVED_CONFIG_FIELDS`"重新变成
    线上 400 —— 2026-12 那次部署冒烟的同一个形状。
    """
    import asyncio

    import config as backend_config
    from api import system as system_api

    captured: dict[str, object] = {}

    def fake_update(updates):
        captured["updates"] = dict(updates)
        merged = dict(backend_config.DEFAULT_CONFIG)
        merged.update(updates)
        return merged

    monkeypatch.setattr(system_api, "update_config", fake_update)
    # 整份草稿里必然有 `llama_server_path`，它会触发注册表镜像；本测试只关心
    # 键的剔除，钉住镜像为 no-op，免得写到真实的 model-defaults。
    monkeypatch.setattr(
        system_api.runtime_registry,
        "sync_config_path_to_default_preference",
        lambda _path: None,
    )
    candidate = dict(backend_config.DEFAULT_CONFIG)
    monkeypatch.setattr(system_api, "get_config", lambda: candidate)
    body = asyncio.run(system_api.api_get_config())
    assert set(system_api.DERIVED_CONFIG_FIELDS) <= set(body)
    body["theme"] = "dark"
    asyncio.run(system_api.api_update_config(body))

    updates = captured["updates"]
    assert not (set(updates) & set(system_api.DERIVED_CONFIG_FIELDS))
    assert updates["theme"] == "dark"
    # 空串的两条凭据按"保持不变"剔除，其余真实配置键必须原样送达。
    assert "api_server_key" not in updates
    assert "web_search_api_key" not in updates
    for key, value in candidate.items():
        if key in {"api_server_key", "web_search_api_key", "theme"}:
            continue
        assert updates[key] == value, key


def test_the_chat_page_reads_web_search_availability_from_the_backend():
    """调用点门禁：聊天链路不得再用端点非空推断可用性。

    统一服务端 run 之后：
    - `ChatPage` 仍读后端 `web_search_available` 决定 pill 可用性，不出现 `web_search_endpoint`；
    - 发送透传会话 `params: s.params`，全局 `web_search_enabled` 与 `params.web_search is True`
      的 AND 由后端 `_resolved_tool_policy` 裁决（行为测试见
      `test_stage_b_agent_api.py::test_web_search_default_requires_global_and_conversation_opt_in`）；
    - `ChatInspector` / `chatTools` 都不再引用端点。
    """
    from pathlib import Path

    ui_src = Path(__file__).resolve().parents[2] / "ui" / "src"
    chat_page = (ui_src / "features" / "chat" / "ChatPage.tsx").read_text(encoding="utf-8")
    assert "web_search_available" in chat_page
    assert "web_search_endpoint" not in chat_page
    assert "params: s.params" in chat_page, "ChatPage must forward conversation params to the run"
    assert "webSearchAvailable={webSearchAvailable}" in chat_page

    for relative in (
        "features/chat/ChatInspector.tsx",
        "lib/ported/chatTools.ts",
    ):
        source = (ui_src / relative).read_text(encoding="utf-8")
        assert "web_search_endpoint" not in source, (
            f"{relative} still infers web-search availability from the endpoint"
        )


# ---------------------------------------------------------------------------
# web_fetch: the second egress. Its URL comes from the *model*, so the validator
# is the boundary — not a convenience check.
# ---------------------------------------------------------------------------


def test_fetch_refuses_cloud_metadata_and_link_local_addresses():
    """`169.254.169.254` is not a web page; it is this machine's cloud identity.

    Audit M4 (2026-11-29) noted that `web_fetch` accepts any http(s) host with only
    the approval card as a control. Loopback has to stay (a user runs local doc
    servers, and the card names the exact URL), but the link-local block has no
    legitimate use: on any cloud VM it answers with instance credentials, so "fetch
    a URL" would become "read the machine's cloud keys".

    Both directions are asserted: the refusals prove the guard exists, and the
    acceptances prove it is not a blanket "refuse anything unusual" — an over-broad
    guard would silently break the feature for everyone.
    """
    from core import web_fetch

    for refused in (
        "http://169.254.169.254/latest/meta-data/iam/security-credentials/",
        "http://169.254.0.1/",
        "http://169.254.255.255/",
        "http://metadata.google.internal/computeMetadata/v1/",
        "http://[fe80::1]/",
        # **Normalisation variants of the same addresses** (security audit,
        # 2026-12-08). Each reached the metadata service through a guard that
        # compared the *literal* string: `getaddrinfo` strips the trailing dot, and
        # `ipaddress` reports `::ffff:169.254.169.254` as non-link-local while its
        # `.ipv4_mapped` is the metadata address.
        "http://169.254.169.254./latest/meta-data/",
        "http://[::ffff:169.254.169.254]/latest/meta-data/",
        "http://metadata.google.internal./",
        "http://METADATA.GOOGLE.INTERNAL/",
    ):
        with pytest.raises(web_fetch.WebFetchError, match="metadata|link-local"):
            web_fetch.validate_url(refused)

    for accepted in (
        "http://127.0.0.1:8080/docs",  # loopback stays: local doc servers are real
        "https://example.com/page?q=1",
        "http://10.0.0.5:9000/",  # a private LAN address is not link-local
        # A trailing dot on a *public* host must stay legal — the fix strips dots to
        # find the address; it must not refuse every dotted hostname.
        "https://example.com./page",
    ):
        assert web_fetch.validate_url(accepted) == accepted


def test_fetch_honours_the_system_proxy_but_never_follows_a_redirect(monkeypatch):
    """Same polarity as search: outbound may use the proxy; a redirect is refused.

    `web_fetch` forced `trust_env=False`, which is §2.10 applied to the wrong
    traffic — the rule protects *loopback* health probes, while a fetch targets a
    public page. On a proxy-only network that made every fetch time out while the
    user's browser worked (measured 2026-11-30).
    """
    from core import web_fetch

    captured: dict[str, object] = {}
    original_init = httpx.Client.__init__

    def fake_init(self, *args, **kwargs):
        captured.update(kwargs)
        return original_init(self, *args, **kwargs)

    class _Response:
        status_code = 200
        headers = {"content-type": "text/html"}

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def iter_bytes(self):
            yield b"<html><body>ok</body></html>"

    monkeypatch.setattr(httpx.Client, "__init__", fake_init)
    monkeypatch.setattr(
        httpx.Client, "stream", lambda self, *a, **k: _Response(), raising=False
    )
    web_fetch.fetch("https://example.com/")

    assert captured.get("trust_env") is not False, (
        "a public fetch must honour the configured system proxy"
    )
    assert captured.get("follow_redirects") is False


# ---------------------------------------------------------------------------
# Provider result semantics: real service responses and readable failures.
# ---------------------------------------------------------------------------


def test_duckduckgo_accepts_a_202_response_with_a_valid_instant_answer(monkeypatch):
    """DuckDuckGo's Instant Answer API currently answers `202` with valid JSON.

    Measured 2026-12-28 against api.duckduckgo.com: status 202,
    `Content-Type: application/x-javascript`, body `{Abstract, RelatedTopics, ...}`.
    The old 200-only check turned a working answer into
    "DuckDuckGo returned HTTP 202", so the selected provider could never succeed on
    this machine. 202 must be parsed, not accepted blindly: a non-JSON body still
    fails as a readable provider error.
    """
    from core import web_search_providers as providers

    payload = {
        "Heading": "Python",
        "AbstractText": "Python is a high-level programming language.",
        "AbstractURL": "https://en.wikipedia.org/wiki/Python_(programming_language)",
        "RelatedTopics": [
            {
                "FirstURL": "https://example.com/ddg-topic",
                "Text": "A related DuckDuckGo topic",
            }
        ],
    }

    class _AcceptedResponse:
        status_code = 202
        content = json.dumps(payload).encode("utf-8")
        headers = {"content-type": "application/x-javascript"}

        def json(self):
            return payload

    monkeypatch.setattr(
        httpx.Client,
        "get",
        lambda self, url, params=None, headers=None: _AcceptedResponse(),
    )
    result = providers.search("Python programming language", provider="duckduckgo", limit=3)
    assert result["provider"] == "duckduckgo"
    assert result["tool"] == "web_search"
    assert [hit["url"] for hit in result["results"]] == [
        "https://en.wikipedia.org/wiki/Python_(programming_language)",
        "https://example.com/ddg-topic",
    ]
    assert "high-level programming language" in result["results"][0]["snippet"]


def test_a_provider_transport_error_is_a_readable_web_search_error(monkeypatch):
    """A timeout/connect error must be a WebSearchError, not an httpx exception.

    The execute route only maps WebSearchError to a 400 with the provider's sentence.
    When the provider's HTTP client raised httpx.ReadTimeout / ConnectTimeout, that
    exception escaped the API unchanged (500) and the agent loop recorded a raw
    transport string. The failure has to name the selected provider and say what
    happened, so a blocked/unreachable provider is distinguishable from a parser
    bug or a tool that was never loaded.
    """
    from core import web_search_providers as providers

    def fail(self, url, params=None, headers=None):
        raise httpx.ConnectTimeout("timed out")

    monkeypatch.setattr(httpx.Client, "get", fail)
    with pytest.raises(providers.WebSearchError) as caught:
        providers.search("python", provider="duckduckgo", timeout=5)
    message = str(caught.value)
    assert "DuckDuckGo" in message, message
    assert "timed out" in message, message


def test_provider_validation_errors_use_the_public_error_type():
    """An invalid custom endpoint must reach callers as `WebSearchError`.

    `_search_searxng` delegates to `web_search.validate_endpoint`, which raises
    `web_search.WebSearchError` — a different class. The execute route (and
    `web_tools.execute`) only catch the providers module's error, so the raw
    exception previously escaped as a 500 instead of a readable 400.
    """
    from core import web_search_providers as providers

    with pytest.raises(providers.WebSearchError, match="loopback"):
        providers.search("q", provider="custom", endpoint="http://192.168.1.20:8080")


# ---------------------------------------------------------------------------
# web_fetch body decoding: GBK/GB18030 pages must not arrive as mojibake.
# ---------------------------------------------------------------------------


class _EncodedPage:
    """Minimal streaming response for `web_fetch.fetch` encoding tests."""

    status_code = 200

    def __init__(self, headers: dict[str, str], body: bytes):
        self.headers = headers
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def iter_bytes(self):
        yield self._body


def _fetch_bytes(monkeypatch, headers: dict[str, str], body: bytes) -> dict:
    from core import web_fetch

    monkeypatch.setattr(
        httpx.Client,
        "stream",
        lambda self, *args, **kwargs: _EncodedPage(headers, body),
        raising=False,
    )
    return web_fetch.fetch("https://example.com/page")


def test_fetch_decodes_the_charset_declared_in_the_content_type_header(monkeypatch):
    """HTTP charset wins: a GBK page declared in the header must read as Chinese."""
    html = (
        "<html><head><title>中文标题</title></head>"
        "<body><h1>你好，世界</h1><p>这是 GBK 编码的正文。</p></body></html>"
    )
    fetched = _fetch_bytes(
        monkeypatch,
        {"content-type": "text/html; charset=gbk"},
        html.encode("gbk"),
    )
    assert "你好，世界" in fetched["content"], fetched["content"][:200]
    assert "这是 GBK 编码的正文" in fetched["content"]
    assert "\ufffd" not in fetched["content"], "GBK bytes were decoded as UTF-8"


def test_fetch_decodes_the_charset_declared_in_a_meta_tag(monkeypatch):
    """No HTTP charset: the HTML `<meta charset>` is the next authority."""
    html = (
        '<html><head><meta charset="gbk"><title>页面标题</title></head>'
        "<body><p>元数据里声明了 GBK 编码。</p></body></html>"
    )
    fetched = _fetch_bytes(
        monkeypatch,
        {"content-type": "text/html"},
        html.encode("gbk"),
    )
    assert "元数据里声明了 GBK 编码" in fetched["content"], fetched["content"][:200]
    assert "\ufffd" not in fetched["content"]


def test_fetch_falls_back_to_gb18030_when_utf8_and_meta_are_absent(monkeypatch):
    """A GB18030 page with no declaration at all still decodes after strict UTF-8 fails."""
    html = "<html><head><title>无声明</title></head><body><p>国标扩展字符：𠀀</p></body></html>"
    fetched = _fetch_bytes(
        monkeypatch,
        {"content-type": "text/html"},
        html.encode("gb18030"),
    )
    assert "国标扩展字符：𠀀" in fetched["content"], fetched["content"][:200]
    assert "\ufffd" not in fetched["content"]


def test_fetch_still_prefers_utf8_when_no_charset_is_declared(monkeypatch):
    """The fallback must not corrupt already-correct UTF-8 pages."""
    html = "<html><body><p>UTF-8 正文没有问题。</p></body></html>"
    fetched = _fetch_bytes(
        monkeypatch,
        {"content-type": "text/html"},
        html.encode("utf-8"),
    )
    assert "UTF-8 正文没有问题。" in fetched["content"]
    assert "\ufffd" not in fetched["content"]
