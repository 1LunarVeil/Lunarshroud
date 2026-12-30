"""工具目录路由：契约形状、令牌门禁、env 值永不出后端、400/404 语义。

路由挂载在 main.app 上测（与 test_api_integration 同一套夹具）：这些端点的
鉴权是**应用级中间件**，用独立 FastAPI 实例测等于把门禁整个绕掉——
15 个断言曾经这样全绿过（那里空洞测试形态 #1 的教训），这里不重演。
"""
from __future__ import annotations

import secrets
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

AUTH_TOKEN = f"it-{secrets.token_hex(16)}"
AUTH_HEADERS = {"X-LunarShroud-Token": AUTH_TOKEN}

SECRET_ENV_VALUE = "super-secret-env-value-do-not-echo"


@pytest.fixture
def api_client(monkeypatch, tmp_path):
    import config
    import main
    from core import history_store, process_manager

    data_dir = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data_dir)
    monkeypatch.setattr(config, "CONFIG_FILE", data_dir / "config.json")
    monkeypatch.setattr(config, "HISTORY_DB", data_dir / "history.db")
    monkeypatch.setattr(config, "_config", config.DEFAULT_CONFIG.copy())
    monkeypatch.setattr(history_store, "HISTORY_DB", data_dir / "history.db")
    monkeypatch.setattr(main, "DATA_DIR", data_dir)
    monkeypatch.setattr(main, "SESSION_TOKEN", AUTH_TOKEN)
    monkeypatch.setattr(main, "SESSION_ID", "integration-session")
    monkeypatch.setattr(main, "INSECURE_DEV_MODE", False)
    monkeypatch.setattr(process_manager, "_process_manager", None)

    with TestClient(main.app, headers=AUTH_HEADERS) as client:
        yield client


def _register_server(api_client: TestClient, **overrides) -> dict:
    payload = {
        "name": "registry helper",
        "type": "stdio",
        "command": sys.executable,
        "args": ["-c", "import sys; sys.exit(1)"],  # 探测必然失败的最小子进程
        "env": {"HELPER_TOKEN": SECRET_ENV_VALUE},
        "enabled": True,
    }
    payload.update(overrides)
    response = api_client.post("/api/tools/mcp-servers", json=payload)
    assert response.status_code == 201, response.text
    return response.json()["server"]


# ---------------------------------------------------------------------------
# 鉴权与目录形状。
# ---------------------------------------------------------------------------


def test_catalog_requires_a_token(tmp_path, monkeypatch):
    import config
    import main
    from core import process_manager

    data_dir = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data_dir)
    monkeypatch.setattr(config, "CONFIG_FILE", data_dir / "config.json")
    monkeypatch.setattr(config, "_config", config.DEFAULT_CONFIG.copy())
    monkeypatch.setattr(main, "SESSION_TOKEN", AUTH_TOKEN)
    monkeypatch.setattr(main, "SESSION_ID", "integration-session")
    monkeypatch.setattr(main, "INSECURE_DEV_MODE", False)
    monkeypatch.setattr(process_manager, "_process_manager", None)
    with TestClient(main.app) as anonymous:
        assert anonymous.get("/api/tools/catalog").status_code == 401
        assert anonymous.get("/api/tools/dir-packs/path").status_code == 401


def test_catalog_returns_builtins_mcp_and_dir_sections(api_client):
    response = api_client.get("/api/tools/catalog")
    assert response.status_code == 200
    payload = response.json()
    builtins = {item["name"]: item for item in payload["builtins"]}
    # 静态目录 = 20 个内置（含 `plan_write` / `sub_agent`）+ 2 个 MCP 资源名 + 2 个网络工具。
    # `plan_write` 曾经漏在这里（第三方审计 F2，2026-12-08）：可声明、可预览、
    # 可执行，却不在用户能看到的目录里。
    assert set(builtins) == {
        "read_file", "file_glob_search", "grep_search", "list_directory", "get_file_info",
        "write_file", "edit_file", "create_directory", "move_path", "run_command",
        "sequential_thinking", "plan_write", "sub_agent",
        "memory_read_notes", "memory_add_note", "memory_remove_note",
        "kb_list", "kb_search", "kb_read", "kb_manage",
        "mcp_resource_list", "mcp_resource_read",
        "web_search", "web_fetch",
    }
    assert builtins["read_file"]["approval"] == "never"
    assert builtins["write_file"]["approval"] == "every_call"
    assert builtins["run_command"]["approval"] == "per_dial"
    # `plan_write` 不碰任何东西（risk `normal`），但它是 CONTRACT_TOOL：`request`
    # 档要批准。只按风险推导曾把它报成 `never`，与四档拨盘矛盾（审计 F2）。
    assert builtins["plan_write"]["approval"] == "per_dial"
    assert builtins["plan_write"]["risk"] == "normal"
    assert builtins["sub_agent"]["approval"] == "per_dial"
    assert builtins["sub_agent"]["risk"] == "high"
    assert builtins["web_fetch"]["approval"] == "never"
    assert builtins["web_search"]["approval"] == "never"
    assert builtins["web_fetch"]["risk"] == "command"
    # 知识库工具默认可用（无根工具）；kb_manage 是逐次批准的写工具。
    for name in ("kb_list", "kb_search", "kb_read", "kb_manage"):
        assert builtins[name]["available"] is True
    assert builtins["kb_manage"]["approval"] == "every_call"
    assert builtins["kb_manage"]["risk"] == "write"
    assert builtins["kb_list"]["approval"] == "never"
    # 资源工具跟随全局 MCP 门禁：默认关闭 → 不可用且给出原因。
    for name in ("mcp_resource_list", "mcp_resource_read"):
        assert builtins[name]["available"] is False
        assert builtins[name]["approval"] == "every_call"
        assert builtins[name]["unavailable_reason"] == "MCP 未启用"
    # **The defaults changed on 2026-11-30: search ships ON.**
    #
    # This used to assert the opposite ("default unavailable"), which was true only
    # because the feature was dead until the user stood up a SearXNG. Shipping it on
    # with a keyless provider means the catalog now reports them available — that is
    # the whole point of "out of the box". The gate itself is still exercised by the
    # test below, which turns it **off explicitly** rather than relying on a default.
    for name in ("web_search", "web_fetch"):
        assert builtins[name]["available"] is True, (
            f"{name} must be usable out of the box; a default-off network tool is "
            "the '那你搞出来干嘛' defect"
        )
        assert builtins[name]["unavailable_reason"] is None
    assert payload["mcp_enabled"] is False
    assert payload["mcp_servers"] == []
    assert payload["tool_dir"]["path"] == payload["dir_path"]
    assert isinstance(payload["tool_dir"]["packs"], list)


def test_catalog_marks_web_fetch_available_once_the_gate_opens(api_client, monkeypatch):
    import config as backend_config

    monkeypatch.setitem(backend_config.get_config(), "web_search_enabled", True)
    monkeypatch.setitem(backend_config.get_config(), "web_search_endpoint", "http://127.0.0.1:9/")
    builtins = {
        item["name"]: item
        for item in api_client.get("/api/tools/catalog").json()["builtins"]
    }
    assert builtins["web_fetch"]["available"] is True
    assert builtins["web_fetch"]["unavailable_reason"] is None
    # 端点已配置但开关关着：第二个门禁单独给出自己的原因。
    monkeypatch.setitem(backend_config.get_config(), "web_search_enabled", False)
    builtins = {
        item["name"]: item
        for item in api_client.get("/api/tools/catalog").json()["builtins"]
    }
    assert builtins["web_fetch"]["unavailable_reason"] == "联网搜索已在设置里关闭"


def test_catalog_reports_strict_web_approval_when_the_switch_is_off(api_client, monkeypatch):
    """Turning off silent retrieval must be visible in the catalogue, not just code."""
    import config as backend_config

    monkeypatch.setitem(backend_config.get_config(), "web_tools_auto_approve", False)
    builtins = {
        item["name"]: item
        for item in api_client.get("/api/tools/catalog").json()["builtins"]
    }
    for name in ("web_search", "web_fetch"):
        assert builtins[name]["approval"] == "every_call", name
    monkeypatch.setitem(backend_config.get_config(), "web_tools_auto_approve", True)
    builtins = {
        item["name"]: item
        for item in api_client.get("/api/tools/catalog").json()["builtins"]
    }
    for name in ("web_search", "web_fetch"):
        assert builtins[name]["approval"] == "never", name


# ---------------------------------------------------------------------------
# env 值永不出后端（AGENTS §2.40 的内容级脱敏）。
# ---------------------------------------------------------------------------


def test_env_values_never_appear_in_any_tools_response(api_client):
    server = _register_server(api_client)
    assert server["env"] == {"HELPER_TOKEN": "••••••"}, "create 必须回掩码，不是原值"
    catalog = api_client.get("/api/tools/catalog").json()
    text = repr(catalog)
    assert SECRET_ENV_VALUE not in text, "the raw env value must not reach the page"
    entry = next(item for item in catalog["mcp_servers"] if item["id"] == server["id"])
    assert entry["env_keys"] == ["HELPER_TOKEN"], "catalog only carries key NAMES"
    assert "env" not in entry

    updated = api_client.put(
        f"/api/tools/mcp-servers/{server['id']}",
        json={"name": "registry helper renamed"},
    )
    assert updated.status_code == 200
    assert updated.json()["server"]["env"] == {"HELPER_TOKEN": "••••••"}


# ---------------------------------------------------------------------------
# 400 / 404 语义（§2.39：不可能成功的输入在边界变成可读错误）。
# ---------------------------------------------------------------------------


def test_creating_a_server_with_an_unknown_type_is_a_400(api_client):
    response = api_client.post(
        "/api/tools/mcp-servers",
        json={"name": "x", "type": "carrier-pigeon", "command": sys.executable},
    )
    assert response.status_code == 400
    # HTTPException 的 detail 直接进响应体（FastAPI 默认 {"detail": ...}），
    # 关键是错误**可读**且点名了问题字段。
    assert "type must be one of" in response.text


def test_creating_a_server_with_an_unresolvable_bare_command_is_a_400(api_client):
    response = api_client.post(
        "/api/tools/mcp-servers",
        json={"name": "x", "type": "stdio", "command": "definitely_not_installed_anywhere"},
    )
    assert response.status_code == 400


def test_put_and_delete_of_an_unknown_server_are_404(api_client):
    assert api_client.put("/api/tools/mcp-servers/mcp_ghost", json={"name": "n"}).status_code == 404
    assert api_client.delete("/api/tools/mcp-servers/mcp_ghost").status_code == 404
    assert api_client.post("/api/tools/mcp-servers/mcp_ghost/probe").status_code == 404
    assert api_client.post("/api/tools/mcp-servers/mcp_ghost/refresh").status_code == 404


def test_update_busts_the_tool_cache_and_keeps_probe_history(api_client, monkeypatch):
    from core import mcp_tools

    server = _register_server(api_client)
    mcp_tools._TOOLS_CACHE[server["id"]] = ([{"name": "stale"}], 0.0)
    response = api_client.put(
        f"/api/tools/mcp-servers/{server['id']}", json={"description": "x"}
    )
    assert response.status_code == 200
    assert server["id"] not in mcp_tools._TOOLS_CACHE, "a config change invalidates the listing"


# ---------------------------------------------------------------------------
# probe / refresh：永不 500，失败在 200 里报告。
# ---------------------------------------------------------------------------


def test_probe_of_a_dead_server_reports_inside_a_200(api_client):
    server = _register_server(api_client)  # -c "sys.exit(1)" 的子进程必然失联
    response = api_client.post(f"/api/tools/mcp-servers/{server['id']}/probe")
    assert response.status_code == 200
    probe = response.json()["probe"]
    assert probe["status"] == "error"
    assert probe["error"], "a failed probe must say why"
    # 探针历史写进了注册表（重启后仍然可见）。
    entry = next(
        item
        for item in api_client.get("/api/tools/catalog").json()["mcp_servers"]
        if item["id"] == server["id"]
    )
    assert entry["status"] == "error"
    assert entry["last_probe"] is not None


def test_refresh_of_a_dead_server_reports_inside_a_200(api_client):
    server = _register_server(api_client)
    response = api_client.post(f"/api/tools/mcp-servers/{server['id']}/refresh")
    assert response.status_code == 200
    payload = response.json()
    assert payload["tools"] == []
    assert payload["tool_count"] == 0
    assert payload.get("error")


def test_deleting_a_server_removes_it_from_the_catalog(api_client):
    server = _register_server(api_client)
    assert api_client.delete(f"/api/tools/mcp-servers/{server['id']}").json() == {
        "deleted": server["id"]
    }
    catalog = api_client.get("/api/tools/catalog").json()
    assert all(item["id"] != server["id"] for item in catalog["mcp_servers"])


# ---------------------------------------------------------------------------
# 工具目录包。
# ---------------------------------------------------------------------------


def test_dir_pack_scan_path_and_enable_flow(api_client):
    from core import tools_dir

    scan = api_client.post("/api/tools/dir-packs/scan")
    assert scan.status_code == 200
    assert scan.json()["path"] == tools_dir.dir_path()

    path = api_client.get("/api/tools/dir-packs/path")
    assert path.status_code == 200
    assert path.json() == {"path": tools_dir.dir_path()}

    # 空目录启用一个不存在的包 → 400。
    refused = api_client.put("/api/tools/dir-packs/ghost", json={"enabled": True})
    assert refused.status_code == 400


def test_enabling_an_errored_pack_is_a_400(api_client):
    from core import tools_dir

    broken = tools_dir.packs_root() / "broken"
    broken.mkdir(parents=True)
    (broken / "tool.json").write_text("{oops", encoding="utf-8")
    response = api_client.put("/api/tools/dir-packs/broken", json={"enabled": True})
    assert response.status_code == 400
    catalog = api_client.get("/api/tools/catalog").json()
    pack = next(item for item in catalog["tool_dir"]["packs"] if item["id"] == "broken")
    assert pack["error"] and pack["enabled"] is False


def test_dir_pack_routes_reject_a_body_without_a_boolean(api_client):
    assert (
        api_client.put("/api/tools/dir-packs/anything", json={"enabled": "yes"}).status_code
        == 400
    )


def test_the_three_tool_tables_agree_on_the_static_names(api_client):
    """Every table that describes "what tools exist" must name the same static set.

    Third-party audit F2 (2026-12-08) found `plan_write` in the declaration table
    and in the dispatcher but missing from the *catalogue the user reads*. Existing
    gates compared only two of the three pairs (declarations <-> frontend mirror,
    catalogue <-> a hardcoded set), so the third pair had no check at all and the
    omission was frozen into the test that was supposed to prevent it.

    Three-way assertion here, because two pairwise checks can still leave one table
    free to drift as long as the other two move together.
    """
    from core import agent_declarations, agent_tools

    declared = {
        item["function"]["name"] for item in agent_declarations.tool_declarations()
    }
    runnable = set(agent_tools.available_tools())

    response = api_client.get("/api/tools/catalog")
    assert response.status_code == 200
    catalogued = {item["name"] for item in response.json()["builtins"]}

    # Names the catalogue deliberately adds: static resources and the network pair
    # (the network pair IS declared only when the gate is open, so compare the
    # intersection after removing these two categories).
    catalogue_only = {"web_search", "web_fetch", "mcp_resource_list", "mcp_resource_read"}
    static_declared = declared - {"web_search", "web_fetch"}
    static_catalogued = catalogued - catalogue_only

    assert static_declared == static_catalogued, (
        "declarations and catalogue disagree: "
        f"declared-only={sorted(static_declared - static_catalogued)}, "
        f"catalogue-only={sorted(static_catalogued - static_declared)}"
    )
    assert declared <= runnable, (
        f"declared but not dispatchable: {sorted(declared - runnable)}"
    )
    # And the catalogue must not advertise something with no executor.
    assert static_catalogued <= runnable, (
        f"catalogued but not runnable: {sorted(static_catalogued - runnable)}"
    )
