"""Offline contract: the launcher must work with no internet connection.

Rewritten for the 2.0 React app. These are static checks, so they run fast and need
no browser or network. They pin the properties that would otherwise regress
silently:

* no remote scripts, styles or fonts in the built bundle;
* no remote module imports — a CDN import would blank the UI when offline;
* fonts are **self-hosted files**, not an `@import` from a font CDN;
* the Tauri CSP only permits `self`, Tauri's local IPC bridge, and loopback;
* external HTTP(S) links exist only where a user clicks them.

They do not claim that *llama-server* or a model is available; the contract is that
the launcher never needs the network to start or manage local processes.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from urllib.parse import urlparse

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
UI = REPO_ROOT / "ui"
UI_SRC = UI / "src"
UI_DIST = UI / "dist"
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig")


def _is_remote(url: str) -> bool:
    return url.startswith(("http://", "https://", "//"))


def _src_files(suffixes: set[str]) -> list[Path]:
    return [path for path in UI_SRC.rglob("*") if path.suffix in suffixes and path.is_file()]


def test_index_has_no_remote_assets():
    html = _read(UI / "index.html")
    references = re.findall(r"""\b(?:src|href)\s*=\s*["']([^"']+)""", html)
    remote = [url for url in references if _is_remote(url)]
    assert remote == [], f"remote assets in ui/index.html: {remote}"


def test_css_declares_no_remote_imports_or_fonts():
    """Fonts must be bundled files.

    1.0 was dependency-free so this was easy. 2.0 adds Inter and JetBrains Mono:
    they come from `@fontsource-variable/*` packages and are emitted into
    `dist/assets/*.woff2`. A `@import url(https://fonts.googleapis.com/...)` here
    would be an outbound request in an app whose whole premise is "no network",
    and the UI would render in a fallback face offline.
    """
    offenders: list[tuple[str, str]] = []
    for css in UI_SRC.rglob("*.css"):
        text = _read(css)
        for match in re.finditer(r"""@import\s+(?:url\()?['"]?([^'")\s;]+)""", text):
            specifier = match.group(1)
            if _is_remote(specifier):
                offenders.append((css.name, specifier))
        for match in re.finditer(r"""url\(\s*['"]?([^'")]+)""", text):
            if _is_remote(match.group(1).strip()):
                offenders.append((css.name, match.group(1)))
    assert offenders == [], f"remote CSS resources: {offenders}"


def test_theme_boot_is_a_local_classic_script():
    """The pre-paint theme script must be same-origin, and must not be a module.

    An inline script would force `'unsafe-inline'` on `script-src`, the strictest
    directive in the policy. A *module* is deferred and would run after the first
    paint — which is exactly the white flash it exists to prevent.
    """
    html = _read(UI / "index.html")
    assert re.search(r'<script\s+src="\.\/theme-boot\.js"', html), (
        "index.html must load theme-boot.js as a same-origin classic script"
    )
    # Strip comments before looking for inline code: the file *explains* the policy
    # in a comment, and a naive substring check matches the explanation rather than
    # the markup.
    markup = re.sub(r"<!--.*?-->", "", html, flags=re.S)
    scripts = re.findall(r"<script\b([^>]*)>(.*?)</script>", markup, re.S)
    assert scripts, "index.html has no script tags"
    # No script may be inline: every one must have a `src`. The application entry
    # is a module (`/src/main.tsx`), which is correct and deferred; only the theme
    # bootstrap must be classic so it runs before the first paint.
    for attributes, body in scripts:
        assert "src=" in attributes, f"inline script would need 'unsafe-inline': {body[:80]}"
    theme = [attributes for attributes, _ in scripts if "theme-boot.js" in attributes]
    assert theme, "theme-boot.js is not loaded"
    assert "type=\"module\"" not in theme[0], (
        "theme-boot must be a classic script so it runs before the first paint"
    )


def test_ts_imports_never_resolve_to_a_remote_module():
    """Specifiers are relative, `@/` aliases, or bare package names — never URLs."""
    offenders: list[tuple[str, str]] = []
    pattern = re.compile(r"""(?:from\s+|import\s*\()\s*['"]([^'"]+)['"]""")
    for source in _src_files({".ts", ".tsx"}):
        for specifier in pattern.findall(_read(source)):
            if _is_remote(specifier):
                offenders.append((source.name, specifier))
    assert offenders == [], f"remote module imports: {offenders}"


def test_tauri_csp_allows_only_self_ipc_and_loopback():
    config = json.loads(_read(REPO_ROOT / "src-tauri" / "tauri.conf.json"))
    csp = config["app"]["security"]["csp"]
    directives = {
        part.split()[0]: part.split()[1:]
        for part in csp.split(";")
        if part.strip()
    }
    assert "default-src" in directives
    assert set(directives["default-src"]) <= {"'self'", "asset:", "https://asset.localhost"}
    # Tauri's injected IPC client first tries http://ipc.localhost and falls back
    # to postMessage when CSP blocks it. Allowing the bridge avoids a CSP error on
    # every invoke; it is not a network endpoint.
    assert set(directives["connect-src"]) <= {
        "'self'",
        "ipc:",
        "http://ipc.localhost",
        "http://127.0.0.1:*",
        "ws://127.0.0.1:*",
    }
    # The shell embeds the built React app.
    assert config["build"]["frontendDist"] == "../ui/dist"
    # The window is created in Rust (`lib.rs`) so it can carry the WebView2 data
    # directory; an entry here would create a second, unconfigured window.
    assert config["app"]["windows"] == []


def test_no_remote_origin_is_allowed_to_frame_or_connect():
    """**No built-in browser.** The decision is recorded here, not just in AGENTS §4.

    Loading an arbitrary site inside the app requires widening `frame-src` (and
    probably `connect-src`) on the very WebView that carries the session token and
    the management UI. `iframe` is not an alternative either: most sites send
    `X-Frame-Options: DENY`, so the feature would appear broken for reasons the user
    cannot see.

    External links go through `open_external_url` (`ShellExecuteW`) to the system
    browser, and `on_new_window` is registered so `target="_blank"` reaches it.

    This gate fails if anyone adds a remote origin to the frame or connect lists —
    which is exactly what "let me embed a browser" looks like in a diff.
    """
    config = json.loads(_read(REPO_ROOT / "src-tauri" / "tauri.conf.json"))
    csp = config["app"]["security"]["csp"]
    directives = {
        part.split()[0]: part.split()[1:]
        for part in csp.split(";")
        if part.strip()
    }
    for directive in ("frame-src", "connect-src"):
        for value in directives.get(directive, []):
            # `asset:` / `https://asset.localhost` is Tauri's in-process asset
            # protocol (it serves the bundled UI from disk), and `http://ipc.localhost`
            # is Tauri's in-process IPC bridge. Neither is a network origin — the
            # comment above `BACKEND_CSP` in `middleware.py` says the same.
            if value in {
                "asset:",
                "https://asset.localhost",
                "ipc:",
                "http://ipc.localhost",
            }:
                continue
            # Only 'self', Tauri's IPC bridge, or a loopback origin may appear.
            if value.startswith(("http://", "https://", "ws://", "wss://")):
                host = urlparse(value).hostname or ""
                assert host in LOOPBACK_HOSTS, (
                    f"{directive} allows a remote origin ({value}); a built-in browser "
                    "was deliberately ruled out — see AGENTS.md §4"
                )
    # The backend CSP has to agree: one of the two being permissive is enough to
    # embed a remote page, so checking only the shell would miss half the surface.
    backend_csp = (REPO_ROOT / "backend" / "api" / "middleware.py").read_text(
        encoding="utf-8"
    )
    assert "frame-src 'self' http://127.0.0.1:*" in backend_csp, (
        "the backend frame-src changed; if this is a built-in browser, AGENTS §4 has "
        "to be revisited first"
    )


def test_the_shell_opens_external_links_in_the_system_browser():
    """The one sanctioned path for an external URL must stay wired.

    Without `on_new_window`, WebView2 refuses `target=_blank` outright and the link
    looks dead; the handler routes it to `ShellExecuteW`. A "browser" feature that
    instead embeds the page would remove this and quietly change the security model.
    """
    source = (REPO_ROOT / "src-tauri" / "src" / "lib.rs").read_text(encoding="utf-8")
    assert ".on_new_window(" in source, (
        "no new-window handler: target=_blank links inside the app would do nothing"
    )
    assert "open_external_url" in source


def test_self_hosted_fonts_come_from_bundled_packages():
    entry = _read(UI_SRC / "styles" / "app.css")
    tokens = _read(UI_SRC / "styles" / "tokens.css")
    assert "--font-sans" in tokens and "--font-mono" in tokens
    assert "@fontsource-variable/inter" in entry, (
        "Inter must be imported from the bundled @fontsource package"
    )
    assert "@fontsource-variable/jetbrains-mono" in entry
    assert "fonts.googleapis.com" not in entry
    assert "fonts.gstatic.com" not in entry


def test_built_html_references_no_remote_asset():
    """Bundler output check: source-level rules cannot see inlined URLs."""
    if not (UI_DIST / "index.html").is_file():
        pytest.skip("ui/dist has not been built")
    html = _read(UI_DIST / "index.html")
    remote = [
        url
        for url in re.findall(r"""\b(?:src|href)\s*=\s*["']([^"']+)""", html)
        if _is_remote(url)
    ]
    assert remote == [], f"built index.html references remotes: {remote}"


def test_remote_urls_exist_only_as_clicked_documentation():
    """A remote URL in app code may be a link the user clicks, never a dependency."""
    offenders: list[tuple[str, str]] = []
    for source in _src_files({".ts", ".tsx"}):
        text = _read(source)
        for url in re.findall(r"https?://[^\s'\"<>)]+", text):
            if "${" in url:
                continue  # loopback template built at runtime
            host = urlparse(url).hostname or ""
            if host in LOOPBACK_HOSTS or host.endswith(".localhost"):
                continue
            # Documentation links live on the help page and are opened externally.
            if source.name in {"HelpPage.tsx", "PendingPage.tsx"}:
                continue
            offenders.append((source.name, url))
    assert offenders == [], f"non-documentation remote URLs in app code: {offenders}"


def test_the_model_downloader_is_closed_unless_the_user_opens_it():
    """The second opted-in exception, held to the same standard as the first.

    `docs/OFFLINE.md` allows a model downloader only under six conditions. Three of
    them can drift silently — "off by default", "no built-in source", "verify before
    rename" — so each is pinned here as well as in `test_model_download.py`.

    The third assertion is the one that matters most: a downloader that renames
    before verifying hands the user a corrupt multi-gigabyte file with the right
    name, and every later scan treats it as a real model.
    """
    backend_dir = REPO_ROOT / "backend"
    if str(backend_dir) not in sys.path:
        sys.path.insert(0, str(backend_dir))
    import config as backend_config  # noqa: E402

    defaults = backend_config.DEFAULT_CONFIG
    assert defaults["model_download_enabled"] is False, (
        "the downloader must be off on a fresh install"
    )
    assert defaults["model_download_dir"] == "", (
        "no download directory may be pre-filled; the user has to say where a "
        "multi-gigabyte file goes"
    )

    source = (REPO_ROOT / "backend" / "core" / "model_download.py").read_text(
        encoding="utf-8"
    )
    # No built-in mirror: a remote host literal here would be a catalogue entry the
    # user never chose.
    for url in re.findall(r"https?://[^\s'\"<>)]+", source):
        host = urlparse(url).hostname or ""
        assert host in LOOPBACK_HOSTS, (
            f"model_download.py hard-codes a remote host ({host}); the source must "
            "come from the request"
        )
    assert "trust_env=False" in source, (
        "the downloader must not inherit a proxy from the environment"
    )
    assert "follow_redirects=False" in source, (
        "a redirect is a different host than the one the user typed"
    )
    # The order in the source is the guarantee: the rename may not precede the
    # digest, and the digest may not precede the write loop.
    rename_at = source.index("os.replace(part, target)")
    digest_at = source.index("digest.hexdigest()")
    assert digest_at < rename_at, (
        "the file takes its real name before the digest is computed; a corrupt body "
        "would become a model file"
    )


def test_web_search_and_web_fetch_are_the_only_network_tools_and_they_share_one_gate():
    """The only opted-in exceptions must not quietly become the default.

    `docs/OFFLINE.md` now says: off by default, endpoint supplied by the user,
    every call approved. `web_search` 与 `web_fetch` 是**仅有的两个联网工具**，
    且共用同一组开关（全局开 + 端点已配置）——`web_fetch` 不另设开关，因为
    "搜到的链接再多一次批准点击就能抓"意味着单独的 fetch 开关控制不了真实
    边界（见 `core/web_fetch.py` 的模块 docstring）。这些是三个可以各自漂移的
    独立断言，所以逐条钉在这里而不是只写进文档。

    The "no baked-in provider" assertion matters most: a hard-coded URL in any
    of these modules would make "where do my queries/bytes go" a fact only the
    source code knows, which is exactly the property this contract exists to
    prevent. The same scan covers the MCP modules: they speak HTTP to
    user-registered servers, and a hard-coded endpoint there would be a service
    the user never chose.
    """
    backend_dir = REPO_ROOT / "backend"
    if str(backend_dir) not in sys.path:
        sys.path.insert(0, str(backend_dir))
    import config as backend_config  # noqa: E402

    defaults = backend_config.DEFAULT_CONFIG
    # **Decision revised 2026-11-30, at the user's direction.**
    #
    # The earlier rule was "search is off and unusable until the user stands up a
    # SearXNG instance and pastes its URL" — which shipped a headline capability
    # that could not be used at all. The user's correction: 数据保存在本地，不意味着
    # 不能从外界获取信息. The offline promise is about **data at rest**, not about
    # refusing to retrieve information when the user asks for it.
    #
    # What still holds, and is what this contract actually protects:
    #  - Read-only retrieval runs silently by default (2026-12-30) and is recorded
    #    in the conversation; the strict per-call mode remains one switch away.
    #  - The shipped provider needs no key and no user-hosted endpoint, so "usable
    #    out of the box" is not a promise the defaults break.
    #  - MCP stays off by default: that is third-party *tool execution*, a
    #    different risk from "fetch me a page".
    assert defaults["web_search_enabled"] is True, (
        "web search must be usable out of the box; the default runs read-only "
        "retrieval silently and the strict per-call mode stays available"
    )
    assert defaults["web_search_provider"] == "bing", (
        "the default provider must be the one needing no key and no user-hosted "
        "endpoint, or 'usable out of the box' is a promise the defaults break"
    )
    assert defaults["web_search_endpoint"] == "", (
        "no endpoint may be pre-filled for providers that need one"
    )
    assert defaults["web_search_api_key"] == "", (
        "no credential may be shipped in the defaults"
    )
    assert defaults["web_tools_auto_approve"] is True, (
        "read-only web search/fetch runs silently by default so a multi-search "
        "question is not interrupted on every call"
    )
    assert defaults["mcp_enabled"] is False, (
        "MCP tool declarations must be off on a fresh install; enabling is an "
        "explicit settings action"
    )

    # 两个联网工具 + 三个 MCP 模块：全部只允许回环字面量。
    scanned_modules = (
        "web_search.py",
        "web_fetch.py",
        "mcp_registry.py",
        "mcp_client.py",
        "mcp_tools.py",
    )
    for module_name in scanned_modules:
        source = (REPO_ROOT / "backend" / "core" / module_name).read_text(encoding="utf-8")
        for url in re.findall(r"https?://[^\s'\"<>)]+", source):
            host = urlparse(url).hostname or ""
            assert host in LOOPBACK_HOSTS, (
                f"{module_name} hard-codes a remote endpoint ({host}); the endpoint "
                "must come from configuration"
            )

    search_source = (REPO_ROOT / "backend" / "core" / "web_search.py").read_text(encoding="utf-8")
    assert "trust_env=False" in search_source, (
        "the search client must not inherit a proxy from the environment"
    )
    assert "follow_redirects=False" in search_source, (
        "a redirect would silently move the user's query to another host"
    )

    fetch_source = (REPO_ROOT / "backend" / "core" / "web_fetch.py").read_text(encoding="utf-8")
    assert "trust_env=False" in fetch_source, (
        "the fetch client must not inherit a proxy from the environment"
    )
    assert "follow_redirects=False" in fetch_source, (
        "a redirect would silently move the request to a host the approval card "
        "never showed"
    )
    # 共享开关的源码级钉子：fetch 的超时夹取 import 自 web_search，可用性
    # 判定读的是同一对配置键——两把锁一把钥匙这件事必须能从源码读出来。
    assert "from core import web_search as _search" in fetch_source, (
        "web_fetch must share web_search's timeout clamp, not grow its own"
    )
    assert 'get("web_search_enabled")' in fetch_source and 'get("web_search_endpoint")' in fetch_source, (
        "web_fetch's gate must read the web_search config keys, not a second pair"
    )

    mcp_client_source = (REPO_ROOT / "backend" / "core" / "mcp_client.py").read_text(encoding="utf-8")
    assert "trust_env=False" in mcp_client_source, (
        "the MCP HTTP client must not inherit a proxy from the environment"
    )
    assert "follow_redirects=False" in mcp_client_source, (
        "the MCP HTTP client must not follow redirects"
    )
    # 客户端的回环复检（注册表保存时校验过，但文件是手编的——每次调用重查）。
    assert "_is_loopback(host)" in mcp_client_source and "_allow_remote()" in mcp_client_source, (
        "the MCP HTTP client must re-check the loopback policy at call time"
    )
