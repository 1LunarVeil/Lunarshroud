"""MCP 接入层：声明命名、缓存、disabled 过滤、风险分级与门禁。

失败形态大多是"服务器行为"，所以复现器是**真实的 stdio 子进程**（与
`test_mcp_client.py` 同一套做法，AGENTS §6.4）：假服务器按 argv 里的 JSON
声明自己的工具名，让 sanitization / dedupe / disabled 过滤都能精确断言。

红-绿纪律：``disabled_tools`` 的双重过滤钉在
``test_a_disabled_tool_is_filtered_from_declarations_and_refused_at_execution``
——注入缺陷（执行路径跳过 disabled 复检）会使其变红，见提交说明。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import config as backend_config  # noqa: E402
from core import agent_preview, agent_tools, mcp_client, mcp_registry, mcp_tools  # noqa: E402

# ---------------------------------------------------------------------------
# 假 stdio MCP 服务器：initialize / tools/list / tools/call 的最小实现。
# 工具名清单来自 argv[1]（JSON 数组），所以每条测试可以精确控制声明内容。
# ---------------------------------------------------------------------------

FAKE_MCP_SERVER = r'''
"""A minimal MCP stdio server used only by the tests."""
import json
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stdin.reconfigure(encoding="utf-8")
except (AttributeError, OSError):
    pass

TOOL_NAMES = json.loads(sys.argv[1]) if len(sys.argv) > 1 else ["echo"]
WITH_SCHEMA = "--with-schema" in sys.argv

TOOLS = []
for name in TOOL_NAMES:
    tool = {"name": name, "description": f"Description of {name}."}
    if WITH_SCHEMA:
        tool["inputSchema"] = {
            "type": "object",
            "properties": {"x": {"type": "number"}},
        }
    TOOLS.append(tool)


def send(payload):
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


for line in sys.stdin:
    try:
        message = json.loads(line)
    except ValueError:
        continue
    method = message.get("method")
    if method == "initialize":
        send({
            "jsonrpc": "2.0", "id": message.get("id"),
            "result": {"protocolVersion": "2024-11-05", "capabilities": {}},
        })
    elif method == "tools/list":
        send({"jsonrpc": "2.0", "id": message.get("id"), "result": {"tools": TOOLS}})
    elif method == "tools/call":
        params = message.get("params") or {}
        send({
            "jsonrpc": "2.0", "id": message.get("id"),
            "result": {"content": [{"type": "text", "text": f"called {params.get('name')}"}]},
        })
'''


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setattr(backend_config, "DATA_DIR", tmp_path)
    # `execute_mcp_tool` re-checks the global switch at execution (audit H3,
    # 2026-11-29). These tests are about the transport and the wire names, so the
    # switch is on by default here; `test_execution_refuses_when_the_global_switch_is_off`
    # covers the off case explicitly.
    monkeypatch.setitem(backend_config.get_config(), "mcp_enabled", True)
    mcp_tools.bust_cache()
    yield tmp_path
    mcp_tools.bust_cache()


def _write_fake_server(directory: Path, tool_names: list[str], *, with_schema: bool = False) -> str:
    script = directory / "fake_mcp_server.py"
    script.write_text(FAKE_MCP_SERVER, encoding="utf-8")
    argv = [str(script), json.dumps(tool_names, ensure_ascii=False)]
    if with_schema:
        argv.append("--with-schema")
    return sys.executable + "|" + json.dumps(argv)


def _register_server(data_dir: Path, name: str, tool_names: list[str], **overrides: Any) -> dict[str, Any]:
    """注册一台启用的 stdio 服务器，返回注册表记录（供断言 id 等）。"""
    command_spec = _write_fake_server(data_dir, tool_names, with_schema=overrides.pop("with_schema", False))
    command, _, args_json = command_spec.partition("|")
    payload = {
        "name": name,
        "type": mcp_registry.TYPE_STDIO,
        "command": command,
        "args": json.loads(args_json),
        "enabled": True,
    }
    payload.update(overrides)
    server = mcp_registry.upsert(mcp_registry.validate_server(payload))
    return server.to_dict()


# ---------------------------------------------------------------------------
# 声明：命名 / 清洗 / 上限。
# ---------------------------------------------------------------------------


def test_declarations_use_ascii_slugs_and_the_server_prefix(data_dir):
    server = _register_server(data_dir, "My Server!", ["echo"])
    declarations = mcp_tools.mcp_tool_declarations([server["id"]])
    assert [item["function"]["name"] for item in declarations] == ["mcp__My-Server__echo"]
    description = declarations[0]["function"]["description"]
    assert description.startswith("[MCP:My Server!] "), (
        "the card must show which server a tool came from, by display name"
    )
    assert description.endswith("Description of echo.")


def test_non_ascii_names_fall_back_to_the_slug_vocabulary(data_dir):
    """CJK 名字清洗为空后回退固定词根（docstring 第 2 条的取舍）。"""
    server = _register_server(data_dir, "我的服务器", ["打印"])
    declarations = mcp_tools.mcp_tool_declarations([server["id"]])
    assert [item["function"]["name"] for item in declarations] == ["mcp__server__tool"]


def test_a_missing_input_schema_becomes_an_empty_object_schema(data_dir):
    server = _register_server(data_dir, "plain", ["no_schema_tool"], with_schema=False)
    schema = mcp_tools.mcp_tool_declarations([server["id"]])[0]["function"]["parameters"]
    assert schema == {"type": "object", "properties": {}}


def test_a_declared_object_schema_passes_through(data_dir):
    server = _register_server(data_dir, "schemaful", ["echo"], with_schema=True)
    schema = mcp_tools.mcp_tool_declarations([server["id"]])[0]["function"]["parameters"]
    assert schema["type"] == "object"
    assert "x" in schema["properties"]


def test_the_wire_name_is_capped_and_still_parseable(data_dir):
    # 注册表允许 64 字符的名字；55 字符的名字配上前缀后超过 63 上限。
    long_name = "S" * 55
    server = _register_server(data_dir, long_name, ["echo"])
    declarations = mcp_tools.mcp_tool_declarations([server["id"]])
    wire = declarations[0]["function"]["name"]
    assert len(wire) <= mcp_tools.MAX_WIRE_NAME_CHARS
    assert wire.startswith("mcp__")
    assert mcp_tools.is_mcp_tool(wire)


def test_same_named_servers_get_deterministic_suffixes(data_dir):
    first = _register_server(data_dir, "twin", ["echo"])
    second = _register_server(data_dir, "twin", ["echo"])
    assert first["id"] != second["id"]
    names = {
        item["function"]["name"]
        for item in mcp_tools.mcp_tool_declarations([first["id"], second["id"]])
    }
    assert len(names) == 2, "two servers with one name must not collide on the wire name"
    # 全局索引与声明路径必须给出同一映射（两次构建一致 = 执行能解析）。
    again = {
        item["function"]["name"]
        for item in mcp_tools.mcp_tool_declarations([first["id"], second["id"]])
    }
    assert names == again


def test_unbound_servers_do_not_appear_in_the_declarations(data_dir):
    bound = _register_server(data_dir, "bound", ["echo"])
    _register_server(data_dir, "unbound", ["echo"])
    names = {
        item["function"]["name"]
        for item in mcp_tools.mcp_tool_declarations([bound["id"]])
    }
    assert names == {"mcp__bound__echo"}


def test_a_disabled_server_is_skipped_silently(data_dir):
    server = _register_server(data_dir, "off", ["echo"], enabled=False)
    assert mcp_tools.mcp_tool_declarations([server["id"]]) == []


# ---------------------------------------------------------------------------
# disabled_tools 的双重过滤（红-绿守卫）。
# ---------------------------------------------------------------------------


def test_a_disabled_tool_is_filtered_from_declarations_and_refused_at_execution(data_dir):
    server = _register_server(
        data_dir, "guard", ["echo", "dangerous"], disabled_tools=["dangerous"]
    )
    declarations = mcp_tools.mcp_tool_declarations([server["id"]])
    names = {item["function"]["name"] for item in declarations}
    assert "mcp__guard__dangerous" not in names
    assert "mcp__guard__echo" in names
    # 执行路径独立复检：就算一个 stale 名字绕过了声明过滤，也必须在这里被拒。
    with pytest.raises(mcp_tools.McpToolError, match="disabled"):
        mcp_tools.execute_mcp_tool("mcp__guard__dangerous", {})


# ---------------------------------------------------------------------------
# 缓存：TTL 与显式清空。
# ---------------------------------------------------------------------------


def test_the_tool_listing_is_cached_within_the_ttl(data_dir, monkeypatch):
    _register_server(data_dir, "cached", ["echo"])
    calls = []
    original = mcp_client.initialize_and_list

    def counting(server, timeout=None):
        calls.append(server.id)
        return original(server, timeout)

    monkeypatch.setattr(mcp_client, "initialize_and_list", counting)
    mcp_tools.mcp_tool_declarations([_enabled_server_ids()[0]])
    mcp_tools.mcp_tool_declarations([_enabled_server_ids()[0]])
    assert len(calls) == 1, "the second call within the TTL must reuse the cache"
    mcp_tools.bust_cache()
    mcp_tools.mcp_tool_declarations([_enabled_server_ids()[0]])
    assert len(calls) == 2, "bust_cache must force a re-list"


def test_an_expired_cache_entry_is_refetched(data_dir, monkeypatch):
    _register_server(data_dir, "ttl", ["echo"])
    calls = []
    original = mcp_client.initialize_and_list

    def counting(server, timeout=None):
        calls.append(server.id)
        return original(server, timeout)

    monkeypatch.setattr(mcp_client, "initialize_and_list", counting)
    mcp_tools.mcp_tool_declarations([_enabled_server_ids()[0]])
    # 把缓存时间戳拨回 TTL 之前。
    for server_id, entry in list(mcp_tools._TOOLS_CACHE.items()):
        mcp_tools._TOOLS_CACHE[server_id] = (entry[0], entry[1] - mcp_tools.CACHE_TTL_SECONDS - 1)
    mcp_tools.mcp_tool_declarations([_enabled_server_ids()[0]])
    assert len(calls) == 2


def _enabled_server_ids() -> list[str]:
    return [server.id for server in mcp_registry.list_servers() if server.enabled]


def test_a_failed_listing_is_recorded_and_skipped(data_dir, monkeypatch):
    """失败写探针历史（"静默但有记录"），且不让其它服务器陪葬。"""
    good = _register_server(data_dir, "good", ["echo"])
    bad = _register_server(data_dir, "bad", ["echo"])
    # 先捕获真函数再打补丁：helper 里调的是捕获的引用，不是模块属性——
    # 后者已经被换成 helper 本身，再调它就是无限递归。
    original = mcp_client.initialize_and_list

    def failing(server, timeout=None):
        if getattr(server, "name", "") == "bad":
            raise mcp_client.McpError("simulated dead server")
        return original(server, timeout)

    monkeypatch.setattr(mcp_client, "initialize_and_list", failing)
    declarations = mcp_tools.mcp_tool_declarations([good["id"], bad["id"]])
    assert {item["function"]["name"] for item in declarations} == {"mcp__good__echo"}
    probed = mcp_registry.get_server(bad["id"])
    assert probed is not None and probed.last_probe is not None
    assert probed.last_probe["status"] == "error"


# ---------------------------------------------------------------------------
# 风险分级与派发表集成。
# ---------------------------------------------------------------------------


def test_mcp_calls_grade_high_and_are_gated_namespaces():
    assert mcp_tools.MCP_TOOL_RISK == "high"
    # agent_batch.needs_approval 读 COMMAND_TOOLS 的成员判定：动态名字必须
    # 进批准门，否则工作台里 MCP 调用会一次批准都不问。
    assert "mcp__anything__tool" in agent_tools.COMMAND_TOOLS
    assert "read_file" not in agent_tools.COMMAND_TOOLS


def test_the_preview_never_spawns_and_grades_high(data_dir, monkeypatch):
    server = _register_server(data_dir, "prev", ["echo"])
    # 声明一次让缓存预热。
    mcp_tools.mcp_tool_declarations([server["id"]])

    def exploding(server, timeout=None):
        raise AssertionError("preview must not spawn an MCP process")

    monkeypatch.setattr(mcp_client, "initialize_and_list", exploding)
    plan = agent_preview.describe(
        "mcp__prev__echo", {"path": "x"}, data_dir, permission_level="delegate"
    )
    assert plan["ok"] is True
    assert plan["risk"] == "high"
    assert "echo" in plan["summary"]


# ---------------------------------------------------------------------------
# wire 名解析与执行。
# ---------------------------------------------------------------------------


def test_execute_round_trips_through_the_wire_name(data_dir):
    server = _register_server(data_dir, "rt", ["echo"])
    mcp_tools.mcp_tool_declarations([server["id"]])
    result = mcp_tools.execute_mcp_tool("mcp__rt__echo", {"x": 1})
    assert result["server"] == "rt"
    assert result["mcp_tool"] == "echo"
    assert result["result"]["content"][0]["text"] == "called echo"


def test_an_unknown_wire_name_is_refused_readably(data_dir):
    with pytest.raises(mcp_tools.McpToolError, match="unknown MCP tool"):
        mcp_tools.execute_mcp_tool("mcp__nope__nope", {})
    with pytest.raises(mcp_tools.McpToolError, match="not an MCP tool"):
        mcp_tools.execute_mcp_tool("read_file", {})


def test_server_id_for_wire_maps_without_spawning(data_dir, monkeypatch):
    server = _register_server(data_dir, "mapper", ["echo"])

    def exploding(server, timeout=None):
        raise AssertionError("gate checks must not spawn an MCP process")

    monkeypatch.setattr(mcp_client, "initialize_and_list", exploding)
    assert mcp_tools.server_id_for_wire("mcp__mapper__echo") == server["id"]
    assert mcp_tools.server_id_for_wire("mcp__ghost__echo") is None
    assert mcp_tools.server_id_for_wire("read_file") is None


def test_describe_wire_uses_the_cache_only(data_dir, monkeypatch):
    server = _register_server(data_dir, "disc", ["echo"])
    calls = []
    original = mcp_client.initialize_and_list

    def counting(server, timeout=None):
        calls.append(server.id)
        return original(server, timeout)

    monkeypatch.setattr(mcp_client, "initialize_and_list", counting)
    # 缓存未命中：None（预览退回 wire 名），且**一次连接都没发起**。
    assert mcp_tools.describe_wire("mcp__disc__echo") is None
    assert calls == [], "a cache miss in describe_wire must not spawn the server"
    # 预热缓存后，describe_wire 命中缓存解析出真实名字。
    mcp_tools.mcp_tool_declarations([server["id"]])
    warmed = len(calls)
    resolved = mcp_tools.describe_wire("mcp__disc__echo")
    assert resolved == {"server": "disc", "tool": "echo"}
    assert len(calls) == warmed, "describe_wire must read the cache, never re-list"


def test_auto_approve_blocked_reflects_the_server_config(data_dir):
    server = _register_server(data_dir, "appr", ["echo"], disabled_auto_approve_tools=["echo"])
    mcp_tools.mcp_tool_declarations([server["id"]])
    assert mcp_tools.auto_approve_blocked("mcp__appr__echo") is True


# ---------------------------------------------------------------------------
# 聊天路径的三重门禁。
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("config_enabled", "params", "registered", "expected"),
    [
        (False, {"enabled_mcp_servers": ["s1"]}, True, False),
        (True, {}, True, False),
        (True, {"enabled_mcp_servers": []}, True, False),
        (True, {"enabled_mcp_servers": ["ghost"]}, True, False),
        (True, {"enabled_mcp_servers": ["s1"]}, True, True),
        (True, None, True, False),
    ],
)
def test_mcp_enabled_for_gates(config_enabled, params, registered, expected, data_dir, monkeypatch):
    if registered:
        server = _register_server(data_dir, "gate", ["echo"])
        bound_id = server["id"]
    else:
        bound_id = "s1"
    if params and "enabled_mcp_servers" in params and params["enabled_mcp_servers"] == ["s1"]:
        params = {"enabled_mcp_servers": [bound_id]}

    class _Cfg:
        def __init__(self, enabled: bool) -> None:
            self._enabled = enabled

        def get(self, key: str):
            return self._enabled if key == "mcp_enabled" else None

    assert mcp_tools.mcp_enabled_for(params, _Cfg(config_enabled)) is expected


def test_execution_refuses_when_the_global_switch_is_off(data_dir, monkeypatch):
    """Turning MCP off must stop **execution**, not only declaration.

    Audit H3 (2026-11-29): the workbench dispatch reached `execute_mcp_tool`
    directly, and the function checked only the registry and `disabled_tools`. So a
    run started while MCP was on kept executing MCP tools after the user switched it
    off — and a run that never bound MCP could name any enabled server.
    """
    server = _register_server(data_dir, "sw", ["echo"])
    mcp_tools.mcp_tool_declarations([server["id"]])
    monkeypatch.setitem(backend_config.get_config(), "mcp_enabled", False)
    with pytest.raises(mcp_tools.McpToolError, match="not enabled in settings"):
        mcp_tools.execute_mcp_tool("mcp__sw__echo", {"x": 1})


def test_execution_refuses_a_server_that_is_not_bound_to_this_run(data_dir):
    """A name the model was never offered must not run.

    `bound_server_ids` is the run's authorization. `mcp_tool_declarations([A])` never
    offers server B, but a model that was talked into naming `mcp__B__echo` would
    have executed it: the prefix dispatch found B in the global index and the
    function never compared against the run's binding.
    """
    bound = _register_server(data_dir, "bound", ["echo"])
    # Registered but deliberately **not** in the run's binding — the server the old
    # code would have executed purely because its name appeared in the global index.
    _register_server(data_dir, "unbound", ["echo"])
    mcp_tools.mcp_tool_declarations([bound["id"]])

    # Bound: runs.
    ok = mcp_tools.execute_mcp_tool(
        "mcp__bound__echo", {"x": 1}, bound_server_ids=[bound["id"]]
    )
    assert ok["server"] == "bound"

    # Unbound: refused, with a reason that says *which* server and why.
    with pytest.raises(mcp_tools.McpToolError, match="not bound to this run"):
        mcp_tools.execute_mcp_tool(
            "mcp__unbound__echo", {"x": 1}, bound_server_ids=[bound["id"]]
        )

    # `None` keeps the old meaning: "the caller enforced its own binding"
    # (the chat route checks the conversation's `enabled_mcp_servers` first).
    assert mcp_tools.execute_mcp_tool("mcp__unbound__echo", {"x": 1})["server"] == "unbound"


def test_a_double_underscore_in_a_server_name_cannot_reassign_its_tools(data_dir):
    """The audit's `server_id_for_wire` entry, **confirmed** on 2026-11-30.

    `__` separates the fields of a wire name (`mcp__<server>__<tool>`), but the slug
    regex used to keep `_` as an allowed character, so a server called `a__b` produced
    the slug `a__b` and the wire name `mcp__a__b__echo`. `server_id_for_wire` parses
    with `partition("__")`, which takes the **first** separator — so it read the
    server as `a`.

    Measured before the fix: `_slugify("a__b") == "a__b"`. The consequence is not
    cosmetic — the binding gate would ask "is server `a` bound to this run?" and
    answer for the wrong server.

    Two things are asserted, because either alone is a partial fix: the slug cannot
    contain `__`, **and** an ambiguous slug is refused rather than resolved to the
    first match.
    """
    # 1. The slug itself must not be able to contain the separator.
    assert "__" not in mcp_tools._slugify("a__b")
    assert "__" not in mcp_tools._slugify("x_y__z")
    assert mcp_tools._slugify("a__b") == "a-b"
    # Underscores elsewhere normalize the same way; the server's *display* name is
    # untouched, slugification only builds the wire identifier.
    assert mcp_tools._slugify("my_server") == "my-server"

    # 2. Even so, two different names can collapse to one slug (`a b` / `a-b` /
    #    `a__b` all become `a-b`). An ambiguous slug must be refused, not guessed.
    _register_server(data_dir, "a b", ["echo"])
    _register_server(data_dir, "a-b", ["echo"])
    assert mcp_tools.server_id_for_wire("mcp__a-b__echo") is None, (
        "an ambiguous server slug was resolved to one of the two servers; the "
        "binding gate would then check the wrong server"
    )
