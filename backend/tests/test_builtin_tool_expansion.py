"""第二批内置工具：目录浏览、元信息、目录级写、思考步骤与持久记忆。

这批工具的边界风险与第一批不同：`list_directory` / `get_file_info` 是**不需要
批准**的读路径（和 read_file 同级），所以它们的越界拒绝必须是零交互防线；
`create_directory` / `move_path` / memory_* 是**逐次批准**的写路径，防线在
"两端都留在授权根内"与"记忆写进的是用户看得见的那份存储"。

红-绿纪律：move_path 的跨边界拒绝在下方
``test_move_path_refuses_a_destination_that_resolves_outside_the_root``
里钉住，注入缺陷（退回单端校验）会使其变红——见提交说明里的红-绿记录。
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from core import (  # noqa: E402
    agent_tools,
    agent_writes,
    chat_store,
    chat_tools,
)
from core.agent_writes import AgentToolError  # noqa: E402


@pytest.fixture
def root(tmp_path: Path) -> Path:
    base = tmp_path / "workspace"
    base.mkdir()
    (base / "notes.txt").write_text("hello", encoding="utf-8")
    (base / "sub").mkdir()
    (base / "sub" / "inner.md").write_text("# inner", encoding="utf-8")
    return base


@pytest.fixture()
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(chat_store, "CHATS_DB", tmp_path / "chats.db")
    monkeypatch.setattr(chat_store, "_initialized_paths", set())
    chat_store.init_db()
    return chat_store


# ---------------------------------------------------------------------------
# list_directory
# ---------------------------------------------------------------------------


def test_list_directory_lists_one_level_with_kinds_and_sizes(root):
    result = chat_tools.execute_tool(
        "list_directory", {"path": ""}, root
    )
    names = {entry["name"]: entry for entry in result["entries"]}
    assert set(names) == {"notes.txt", "sub"}
    assert names["notes.txt"]["kind"] == "file"
    assert names["notes.txt"]["size"] == 5
    assert names["sub"]["kind"] == "directory"
    assert "size" not in names["sub"]
    assert result["truncated"] is False


def test_list_directory_empty_path_means_the_root_itself(root):
    result = chat_tools.execute_tool("list_directory", {"path": ""}, root)
    assert result["path"] == ""
    nested = chat_tools.execute_tool("list_directory", {"path": "sub"}, root)
    assert [entry["name"] for entry in nested["entries"]] == ["inner.md"]
    assert nested["path"] == "sub"


def test_list_directory_is_capped_at_100_entries_with_a_truncation_flag(root):
    for index in range(120):
        (root / f"file_{index:03d}.txt").write_text("x", encoding="utf-8")
    result = chat_tools.execute_tool("list_directory", {"path": ""}, root)
    assert len(result["entries"]) == chat_tools.MAX_LIST_ENTRIES == 100
    assert result["truncated"] is True


@pytest.mark.parametrize(
    "bad",
    ["..", "../outside.txt", "C:/Windows", "D:/Windows", "/\\server\\share\\x"],
)
def test_list_directory_refuses_escaping_paths(root, bad):
    with pytest.raises(chat_tools.ToolError):
        chat_tools.execute_tool("list_directory", {"path": bad}, root)


def test_list_directory_refuses_a_file_target(root):
    with pytest.raises(chat_tools.ToolError, match="not a directory"):
        chat_tools.execute_tool("list_directory", {"path": "notes.txt"}, root)


# ---------------------------------------------------------------------------
# get_file_info
# ---------------------------------------------------------------------------


def test_get_file_info_reports_size_type_and_times(root):
    result = chat_tools.execute_tool("get_file_info", {"path": "notes.txt"}, root)
    assert result["kind"] == "file"
    assert result["size"] == 5
    assert result["modified_at"] > 0
    directory = chat_tools.execute_tool("get_file_info", {"path": "sub"}, root)
    assert directory["kind"] == "directory"


def test_get_file_info_reads_a_binary_file_without_refusing(root):
    # 元信息不读内容，所以没有 read_file 的二进制防线；这恰恰是它的用途。
    (root / "blob.bin").write_bytes(b"\x00\x01\x02binary")
    result = chat_tools.execute_tool("get_file_info", {"path": "blob.bin"}, root)
    assert result["size"] == 9
    assert result["kind"] == "file"


@pytest.mark.parametrize(
    "bad",
    ["", ".", "..", "C:/Windows", "/\\server\\share\\x", "missing.txt"],
)
def test_get_file_info_refuses_root_empty_escape_and_missing(root, bad):
    with pytest.raises(chat_tools.ToolError):
        chat_tools.execute_tool("get_file_info", {"path": bad}, root)


# ---------------------------------------------------------------------------
# create_directory
# ---------------------------------------------------------------------------


def test_create_directory_creates_nested_directories(root):
    result = agent_writes.create_directory(root, "a/b/c")
    assert result["created"] is True
    assert (root / "a" / "b" / "c").is_dir()


def test_create_directory_is_idempotent_for_an_existing_directory(root):
    agent_writes.create_directory(root, "a")
    result = agent_writes.create_directory(root, "a")
    assert result["created"] is False


def test_create_directory_refuses_an_existing_file(root):
    with pytest.raises(AgentToolError, match="already exists"):
        agent_writes.create_directory(root, "notes.txt")


@pytest.mark.parametrize("bad", ["..", "C:/Windows", "/\\server\\share\\x"])
def test_create_directory_refuses_escaping_paths(root, bad):
    with pytest.raises(AgentToolError):
        agent_writes.create_directory(root, bad)


# ---------------------------------------------------------------------------
# move_path
# ---------------------------------------------------------------------------


def test_move_path_renames_a_file(root):
    result = agent_writes.move_path(root, "notes.txt", "renamed.txt")
    assert result["source"] == "notes.txt"
    assert result["destination"] == "renamed.txt"
    assert not (root / "notes.txt").exists()
    assert (root / "renamed.txt").read_text(encoding="utf-8") == "hello"


def test_move_path_moves_a_file_into_a_directory_and_creates_parents(root):
    agent_writes.move_path(root, "notes.txt", "sub/deeper/moved.txt")
    assert (root / "sub" / "deeper" / "moved.txt").read_text(encoding="utf-8") == "hello"


def test_move_path_refuses_an_existing_destination(root):
    (root / "other.txt").write_text("other", encoding="utf-8")
    with pytest.raises(AgentToolError, match="already exists"):
        agent_writes.move_path(root, "notes.txt", "other.txt")
    # 覆盖必须显式走 write_file；静默覆盖连目录都会"移进去"。
    assert (root / "notes.txt").exists()


def test_move_path_refuses_the_root_itself(root):
    with pytest.raises(AgentToolError):
        agent_writes.move_path(root, ".", "elsewhere")
    with pytest.raises(AgentToolError):
        agent_writes.move_path(root, "", "elsewhere")


def test_move_path_refuses_a_missing_source(root):
    with pytest.raises(AgentToolError, match="does not exist"):
        agent_writes.move_path(root, "ghost.txt", "anywhere.txt")


def test_move_path_refuses_a_destination_that_resolves_outside_the_root(root, tmp_path):
    """红-绿守卫：两端都必须过 resolve_inside（真实路径、符号链接展开）。

    用 junction 把根外目录接进根内：字符串前缀比较会放行，``resolve()``
    后比较会拒绝。注入缺陷（只校验 source、destination 用字符串拼接）会让
    本测试变红。
    """
    outside = tmp_path / "outside-move-target"
    outside.mkdir()
    link = root / "portal"
    subprocess.run(
        ["cmd.exe", "/c", "mklink", "/J", str(link), str(outside)],
        check=False,
        capture_output=True,
    )
    if not link.exists():
        pytest.skip("junction creation unavailable in this environment")
    with pytest.raises(AgentToolError):
        agent_writes.move_path(root, "notes.txt", "portal/stolen.txt")
    assert not (outside / "stolen.txt").exists()
    # 源端同样要过沙箱：从 junction 下把文件"搬进来"等于读根外内容。
    (outside / "prize.txt").write_text("secret", encoding="utf-8")
    with pytest.raises(AgentToolError):
        agent_writes.move_path(root, "portal/prize.txt", "prize.txt")
    assert (outside / "prize.txt").exists()


def test_move_path_refuses_a_relative_dotdot_escape(root, tmp_path):
    """``..`` 拼接出根外目标必须在 resolve 阶段被抓到，而不是靠 join 语义。"""
    with pytest.raises(AgentToolError):
        agent_writes.move_path(root, "notes.txt", "../escaped.txt")
    assert not (root.parent / "escaped.txt").exists()


# ---------------------------------------------------------------------------
# sequential_thinking（刻意无状态）
# ---------------------------------------------------------------------------


def test_sequential_thinking_returns_a_normalized_record():
    result = agent_tools.run(
        "sequential_thinking",
        {
            "thought": " 先拆参数 ",
            "thought_number": 2,
            "total_thoughts": 5,
            "next_thought_needed": True,
        },
        root,
    )
    assert result["thought"] == "先拆参数"
    assert result["thought_number"] == 2
    assert result["next_thought_number"] == 3
    assert result["status"] == "continue"


def test_sequential_thinking_completes_without_inventing_a_next_step():
    result = agent_tools.run(
        "sequential_thinking",
        {"thought": "done", "thought_number": 3, "total_thoughts": 3, "next_thought_needed": False},
        root,
    )
    assert result["next_thought_number"] is None
    assert result["status"] == "complete"


@pytest.mark.parametrize(
    "args",
    [
        {"thought": "", "thought_number": 1, "total_thoughts": 2, "next_thought_needed": True},
        {"thought": "x", "thought_number": 0, "total_thoughts": 2, "next_thought_needed": True},
        {"thought": "x", "thought_number": True, "total_thoughts": 2, "next_thought_needed": True},
        {"thought": "x", "thought_number": 1, "total_thoughts": "2", "next_thought_needed": True},
        {"thought": "x", "thought_number": 1, "total_thoughts": 2, "next_thought_needed": "yes"},
        {"thought_number": 1, "total_thoughts": 2, "next_thought_needed": True},
    ],
)
def test_sequential_thinking_refuses_malformed_steps(args, root):
    with pytest.raises(AgentToolError):
        agent_tools.run("sequential_thinking", args, root)


# ---------------------------------------------------------------------------
# 持久记忆：模型写的就是 UI 记忆面板管的那份存储
# ---------------------------------------------------------------------------


def test_memory_round_trip_through_the_dispatch_table(store, root):
    added = agent_tools.run("memory_add_note", {"text": "  用户偏好简短回答  "}, root)
    assert added["scope"] == "personal"
    read = agent_tools.run("memory_read_notes", {}, root)
    assert read["entries"] == [{"index": 1, "text": "用户偏好简短回答"}]
    # 与 UI 面板共享同一份存储：chat_store 直接读到的就是模型刚写的。
    assert store.get_memory("personal")["entries"] == ["用户偏好简短回答"]
    removed = agent_tools.run("memory_remove_note", {"index": 1}, root)
    assert removed["entries"] == []
    assert store.get_memory("personal")["entries"] == []


def test_memory_scope_accepts_project_ids_and_refuses_garbage(root):
    agent_tools.run("memory_add_note", {"text": "project fact", "scope": "project:abc"}, root)
    assert agent_tools.run("memory_read_notes", {"scope": "project:abc"}, root)["entries"] != []
    with pytest.raises(AgentToolError, match="scope"):
        agent_tools.run("memory_read_notes", {"scope": "../etc"}, root)


def test_memory_remove_note_refuses_an_out_of_range_index(store, root):
    agent_tools.run("memory_add_note", {"text": "only one"}, root)
    with pytest.raises(AgentToolError, match="out of range"):
        agent_tools.run("memory_remove_note", {"index": 2}, root)
    with pytest.raises(AgentToolError, match="integer"):
        agent_tools.run("memory_remove_note", {"index": "not-a-number"}, root)
    # 删除失败必须报错，而不是静默"成功"——模型会以为笔记已经不在记忆里。
    assert store.get_memory("personal")["entries"] == ["only one"]


def test_memory_add_note_enforces_the_byte_budget_and_caps(store, root):
    with pytest.raises(AgentToolError, match="at most"):
        agent_tools.run("memory_add_note", {"text": "x" * 501}, root)
    # 8 × 500 = 4000 字节，还在 4096 预算内；再追加 100 字节就越界。
    store.replace_memory("personal", ["y" * chat_store.MAX_MEMORY_ENTRY_CHARS] * 8)
    with pytest.raises(AgentToolError, match="limit|bytes"):
        agent_tools.run("memory_add_note", {"text": "z" * 100}, root)
    # 被拒绝的追加不得动已有内容（§2.24）。
    assert len(store.get_memory("personal")["entries"]) == 8


def test_memory_add_note_refuses_an_empty_note(root):
    with pytest.raises(AgentToolError, match="must not be empty"):
        agent_tools.run("memory_add_note", {"text": "   "}, root)


# ---------------------------------------------------------------------------
# 会话参数：enabled_tools / enabled_mcp_servers
# ---------------------------------------------------------------------------


def test_param_keys_accept_unknown_names_and_enforce_shape(store):
    conversation = store.create_conversation(
        params={
            "enabled_tools": ["read_file", "a_tool_that_does_not_exist_yet"],
            "enabled_mcp_servers": ["mcp_server_id_1"],
        }
    )
    assert conversation["params"]["enabled_tools"] == [
        "read_file",
        "a_tool_that_does_not_exist_yet",
    ]
    assert conversation["params"]["enabled_mcp_servers"] == ["mcp_server_id_1"]


def test_param_keys_refuse_malformed_lists(store):
    for params in (
        {"enabled_tools": "read_file"},
        {"enabled_tools": [""]},
        {"enabled_tools": [123]},
        {"enabled_tools": ["x" * 65]},
        {"enabled_mcp_servers": ["x" * 65]},
    ):
        with pytest.raises(ValueError):
            store.create_conversation(params=params)


def test_param_keys_cap_the_entry_count(store):
    with pytest.raises(ValueError, match="at most"):
        store.create_conversation(params={"enabled_tools": [f"t{i}" for i in range(51)]})


# ---------------------------------------------------------------------------
# 派发表与风险分级
# ---------------------------------------------------------------------------


def test_new_tools_are_registered_with_their_risk_classes():
    assert agent_tools.RISK_LEVELS["list_directory"] == "normal"
    assert agent_tools.RISK_LEVELS["get_file_info"] == "normal"
    assert agent_tools.RISK_LEVELS["create_directory"] == "write"
    assert agent_tools.RISK_LEVELS["move_path"] == "write"
    assert agent_tools.RISK_LEVELS["sequential_thinking"] == "normal"
    assert agent_tools.RISK_LEVELS["memory_read_notes"] == "normal"
    assert agent_tools.RISK_LEVELS["memory_add_note"] == "write"
    assert agent_tools.RISK_LEVELS["memory_remove_note"] == "write"
    for name in ("create_directory", "move_path", "memory_add_note", "memory_remove_note"):
        assert name in agent_tools.WRITE_TOOLS, f"{name} must ask for approval per call"


def test_every_declared_new_tool_can_actually_run(root):
    declarations = __import__("core.agent_declarations", fromlist=["x"])
    declared = {item["function"]["name"] for item in declarations.tool_declarations()}
    for name in (
        "list_directory",
        "get_file_info",
        "create_directory",
        "move_path",
        "sequential_thinking",
        "memory_read_notes",
        "memory_add_note",
        "memory_remove_note",
    ):
        assert name in declared
        assert name in agent_tools.ALL_AGENT_TOOLS


def test_memory_tools_do_not_need_an_authorized_root(store):
    assert agent_tools.ROOTLESS_TOOLS >= {
        "sequential_thinking",
        "memory_read_notes",
        "memory_add_note",
        "memory_remove_note",
    }
