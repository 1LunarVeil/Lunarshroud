"""工具目录：manifest 扫描、启用门禁与执行边界。

工具包是"用户手写 manifest → 启动器执行"的最短通道，所以这里的测试盯三件
事：坏 manifest 变成 ``error`` 字段而不是异常；错误包拒绝启用（红-绿守卫，
注入缺陷会使其变红）；执行路径复检命令解析、环境清洗与输出上限。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import config as backend_config  # noqa: E402
from core import agent_commands, tools_dir  # noqa: E402
from core.tools_dir import ToolPackError  # noqa: E402


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setattr(backend_config, "DATA_DIR", tmp_path)
    return tmp_path


def _write_pack(data_dir: Path, pack_id: str, manifest: dict, *, raw: str | None = None) -> Path:
    pack_dir = data_dir / "tools" / pack_id
    pack_dir.mkdir(parents=True, exist_ok=True)
    (pack_dir / "tool.json").write_text(
        raw if raw is not None else json.dumps(manifest, ensure_ascii=False),
        encoding="utf-8",
    )
    return pack_dir


def _executable_pack_manifest(
    args: list[str] | None = None,
    env: dict | None = None,
    name: str = "print hello",
) -> dict:
    manifest = {
        "name": name,
        "description": "A pack that prints.",
        "command": sys.executable,
        "args": args if args is not None else ["-c", "print('pack hello')"],
    }
    if env is not None:
        manifest["env"] = env
    return manifest


def _wire_for(pack_id: str) -> str:
    """包 id 与 manifest 同名时的 wire 名（``tool_<slug>``）。"""
    return tools_dir.pack_wire_name(pack_id)


# ---------------------------------------------------------------------------
# 扫描与校验。
# ---------------------------------------------------------------------------


def test_a_valid_pack_scans_with_a_wire_name_and_command_display(data_dir):
    _write_pack(data_dir, "hello", _executable_pack_manifest())
    packs = tools_dir.list_packs()
    assert len(packs) == 1
    pack = packs[0]
    assert pack["id"] == "hello"
    assert pack["error"] is None
    assert pack["command_display"] == f"{sys.executable} -c print('pack hello')"
    assert pack["enabled"] is False, "a fresh pack starts disabled"


def test_a_missing_or_unparsable_manifest_becomes_an_error_not_an_exception(data_dir):
    (data_dir / "tools" / "no_manifest").mkdir(parents=True)
    _write_pack(data_dir, "bad_json", {}, raw="{not json")
    _write_pack(data_dir, "not_object", {}, raw="[1, 2, 3]")
    packs = {pack["id"]: pack for pack in tools_dir.list_packs()}
    assert "no_manifest" in packs and "tool.json" in packs["no_manifest"]["error"]
    assert packs["bad_json"]["error"]
    assert packs["not_object"]["error"]
    # 错误包永远呈现为停用。
    assert all(pack["enabled"] is False for pack in packs.values())


@pytest.mark.parametrize(
    ("manifest", "fragment"),
    [
        ({"name": "", "command": "x"}, "name"),
        ({"name": "n"}, "command"),
        ({"name": "n", "command": ""}, "command"),
        ({"name": "n", "command": "x", "args": "not-a-list"}, "args"),
        ({"name": "n", "command": "x", "args": [1, 2]}, "args"),
        ({"name": "n", "command": "x", "env": {"K": ["list"]}}, "env"),
        ({"name": "n", "command": "x", "env": []}, "env"),
    ],
)
def test_malformed_manifest_fields_are_listed_with_an_error(data_dir, manifest, fragment):
    _write_pack(data_dir, "broken", manifest)
    packs = tools_dir.list_packs()
    assert packs[0]["error"] and fragment in packs[0]["error"]


def test_a_bare_command_that_is_nowhere_on_path_is_listed_with_an_error(data_dir):
    _write_pack(
        data_dir,
        "bare",
        {"name": "bare", "command": "definitely_not_on_path_xyz_helper", "args": []},
    )
    pack = tools_dir.list_packs()[0]
    assert pack["error"] and "PATH" in pack["error"]


def test_a_command_planted_in_the_working_directory_is_refused(data_dir, monkeypatch):
    """AGENTS §2.37④ 在工具包路径上的复刻：CWD 里的同名文件绝不会被捡起。"""
    planted = Path.cwd() / "definitely_planted_in_cwd_helper.exe"
    planted.write_bytes(b"MZ fake")
    try:
        _write_pack(
            data_dir,
            "planted",
            {"name": "planted", "command": "definitely_planted_in_cwd_helper.exe", "args": []},
        )
        pack = tools_dir.list_packs()[0]
        assert pack["error"], "a bare name must not resolve to the launcher's CWD"
    finally:
        planted.unlink(missing_ok=True)


def test_a_missing_absolute_command_is_listed_with_an_error(data_dir):
    missing = data_dir / "nowhere" / "ghost.exe"
    _write_pack(data_dir, "ghost", {"name": "ghost", "command": str(missing), "args": []})
    pack = tools_dir.list_packs()[0]
    assert pack["error"] and "不存在" in pack["error"]


# ---------------------------------------------------------------------------
# 启用门禁（红-绿守卫）。
# ---------------------------------------------------------------------------


def test_enabling_an_errored_pack_is_refused(data_dir):
    _write_pack(data_dir, "broken", {}, raw="{oops")
    with pytest.raises(ValueError, match="errors"):
        tools_dir.set_pack_enabled("broken", True)
    assert tools_dir.list_packs()[0]["enabled"] is False


def test_enabling_an_unknown_pack_is_refused(data_dir):
    with pytest.raises(ValueError, match="unknown"):
        tools_dir.set_pack_enabled("ghost-pack", True)


def test_enable_state_lives_in_the_side_file_and_survives_a_rescan(data_dir):
    _write_pack(data_dir, "toggle", _executable_pack_manifest())
    tools_dir.set_pack_enabled("toggle", True)
    # manifest 从未被改写（docstring 第 1 条）。
    manifest = json.loads((data_dir / "tools" / "toggle" / "tool.json").read_text(encoding="utf-8"))
    assert manifest["name"] == "print hello"  # 未被启动器改写
    state = json.loads((data_dir / "tools-state.json").read_text(encoding="utf-8"))
    assert state == {"version": 1, "enabled": {"toggle": True}}
    # 重新扫描后仍是启用态。
    assert tools_dir.list_packs()[0]["enabled"] is True


def test_a_corrupt_state_file_reads_as_all_disabled(data_dir):
    _write_pack(data_dir, "safe", _executable_pack_manifest())
    (data_dir / "tools-state.json").write_text("{corrupt", encoding="utf-8")
    assert tools_dir.list_packs()[0]["enabled"] is False
    # 重新启用即可恢复：坏状态文件按"全部停用"处理，不是永久损坏。
    tools_dir.set_pack_enabled("safe", True)
    assert tools_dir.list_packs()[0]["enabled"] is True


def test_disabling_removes_the_declaration(data_dir):
    _write_pack(data_dir, "decl", _executable_pack_manifest())
    tools_dir.set_pack_enabled("decl", True)
    assert [item["function"]["name"] for item in tools_dir.pack_tool_declarations()]
    tools_dir.set_pack_enabled("decl", False)
    assert tools_dir.pack_tool_declarations() == []


def test_pack_wire_names_are_sanitized_and_capped(data_dir):
    _write_pack(data_dir, "cjk", {"name": "打印 工具", "command": sys.executable, "args": []})
    tools_dir.set_pack_enabled("cjk", True)
    names = [item["function"]["name"] for item in tools_dir.pack_tool_declarations()]
    assert names == ["tool_pack"], "a fully non-ASCII name falls back to the vocabulary root"
    long_pack = data_dir / "tools" / "longname"
    long_pack.mkdir(parents=True)
    (long_pack / "tool.json").write_text(
        json.dumps({"name": "L" * 60, "command": sys.executable, "args": []}),
        encoding="utf-8",
    )
    tools_dir.set_pack_enabled("longname", True)
    for item in tools_dir.pack_tool_declarations():
        assert len(item["function"]["name"]) <= tools_dir.MAX_WIRE_NAME_CHARS


def test_pack_declarations_take_no_model_arguments(data_dir):
    _write_pack(data_dir, "fixed", _executable_pack_manifest())
    tools_dir.set_pack_enabled("fixed", True)
    declaration = tools_dir.pack_tool_declarations()[0]
    assert declaration["function"]["parameters"] == {"type": "object", "properties": {}}


# ---------------------------------------------------------------------------
# 执行。
# ---------------------------------------------------------------------------


def test_execute_runs_the_fixed_command_and_captures_output(data_dir):
    _write_pack(data_dir, "run_me", _executable_pack_manifest(name="run-me"))
    tools_dir.set_pack_enabled("run_me", True)
    result = tools_dir.execute_pack_tool(_wire_for("run-me"))
    assert result["exit_code"] == 0
    assert "pack hello" in result["stdout"]
    assert result["timed_out"] is False


def test_execute_rejects_unknown_or_non_pack_names(data_dir):
    with pytest.raises(ToolPackError, match="unknown tool pack"):
        tools_dir.execute_pack_tool("tool_ghost")
    with pytest.raises(ToolPackError, match="not a tool-pack name"):
        tools_dir.execute_pack_tool("read_file")


def test_execute_refuses_a_pack_disabled_after_the_scan(data_dir):
    _write_pack(data_dir, "onoff", _executable_pack_manifest(name="onoff"))
    tools_dir.set_pack_enabled("onoff", True)
    tools_dir.set_pack_enabled("onoff", False)
    with pytest.raises(ToolPackError, match="unknown tool pack"):
        tools_dir.execute_pack_tool(_wire_for("onoff"))


def test_execute_resolves_the_command_again_and_refuses_a_deleted_program(data_dir, monkeypatch):
    """执行时复检（docstring 第 3 条）：扫描与执行之间命令消失必须可读拒绝。

    正常流程里 `execute_pack_tool` 每次重新扫描，删除的命令会在扫描阶段就被
    打成错误包、按"unknown tool pack"拒绝（同样 fail closed）。这里伪造一份
    陈旧的扫描结果来直接钉住执行路径自己的 `_resolve_command`——那道防线
    存在的理由是竞态窗口与手编状态，不是常态流程。
    """
    fake_exe = data_dir / "tools" / "vanish" / "pack_helper.exe"
    fake_exe.parent.mkdir(parents=True)
    fake_exe.write_bytes(b"MZ")
    _write_pack(
        data_dir,
        "vanish",
        {"name": "vanish", "command": str(fake_exe), "args": []},
    )
    tools_dir.set_pack_enabled("vanish", True)
    stale_pack = dict(tools_dir.list_packs()[0])
    assert stale_pack["error"] is None
    monkeypatch.setattr(
        tools_dir,
        "list_packs",
        lambda: [stale_pack],
    )
    fake_exe.unlink()
    with pytest.raises(ToolPackError, match="无法解析"):
        tools_dir.execute_pack_tool("tool_vanish")


def test_the_pack_child_gets_the_allow_listed_env_plus_its_own(data_dir, monkeypatch):
    (data_dir / "tools" / "envpack").mkdir(parents=True)
    (data_dir / "tools" / "envpack" / "tool.json").write_text(
        json.dumps(
            {
                "name": "envpack",
                "command": sys.executable,
                "args": [
                    "-c",
                    "import os; print(os.environ.get('PACK_MARKER','missing'),"
                    " os.environ.get('LUNARSHROUD_TOKEN','stripped'),"
                    " os.environ.get('SOME_USER_SECRET','stripped'))",
                ],
                "env": {"PACK_MARKER": "present"},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("LUNARSHROUD_TOKEN", "session-token")
    monkeypatch.setenv("SOME_USER_SECRET", "leak-me")
    tools_dir.set_pack_enabled("envpack", True)
    result = tools_dir.execute_pack_tool("tool_envpack")
    marker, lunarshroud, user_secret = result["stdout"].strip().split()
    assert marker == "present", "the manifest env wins for its own keys"
    assert lunarshroud == "stripped", "LUNARSHROUD_* must never reach a pack child (AGENTS §2.4)"
    assert user_secret == "stripped", "the allow-list, not the whole environment, reaches the child"


def test_execute_caps_the_output_and_reports_truncation(data_dir):
    big = ["-c", "import sys; sys.stdout.write('x' * 200000)"]
    _write_pack(data_dir, "noisy", _executable_pack_manifest(args=big, name="noisy"))
    tools_dir.set_pack_enabled("noisy", True)
    result = tools_dir.execute_pack_tool(_wire_for("noisy"))
    assert len(result["stdout"]) <= agent_commands.MAX_COMMAND_OUTPUT_BYTES + 200
    assert result["truncated"] is True


def test_execute_caps_the_wall_clock(data_dir):
    _write_pack(
        data_dir,
        "slow",
        _executable_pack_manifest(args=["-c", "import time; time.sleep(30)"], name="slowpack"),
    )
    tools_dir.set_pack_enabled("slow", True)
    result = tools_dir.execute_pack_tool(_wire_for("slowpack"), timeout_seconds=1)
    assert result["timed_out"] is True
    assert result["exit_code"] is None


def test_execute_rejects_an_invalid_timeout(data_dir):
    _write_pack(data_dir, "to", _executable_pack_manifest(name="timeout-pack"))
    tools_dir.set_pack_enabled("to", True)
    with pytest.raises(ToolPackError, match="positive"):
        tools_dir.execute_pack_tool(_wire_for("timeout-pack"), timeout_seconds=0)


def test_the_state_file_write_is_atomic_json(data_dir):
    _write_pack(data_dir, "atomic", _executable_pack_manifest())
    tools_dir.set_pack_enabled("atomic", True)
    text = (data_dir / "tools-state.json").read_text(encoding="utf-8")
    # atomic_write_json 产出的 JSON 必须能原样解析，且不残留临时文件。
    assert json.loads(text)["enabled"]["atomic"] is True
    leftovers = [p for p in data_dir.iterdir() if p.name.startswith(".tools-state") and p.suffix == ".tmp"]
    assert leftovers == []


def test_a_batch_launcher_is_refused_by_the_pack_resolver(tmp_path):
    """A `.bat`/`.cmd` command must not be runnable through a pack.

    Measured 2026-12-08 (security audit): `CreateProcess` hands `.bat` to `cmd.exe`,
    so the manifest's `args` become **shell syntax** — a batch whose body only
    echoes `%1` created a file from a payload embedded in its argument. The pack
    contract is "command and args are fixed by the manifest, the model supplies
    neither", and shell expansion silently breaks that.

    The guard is shared with `run_command` (`agent_commands.assert_executable_image`)
    so the three spawn channels cannot drift into three different suffix tables.
    """
    batch = tmp_path / "run.bat"
    batch.write_text("@echo off\necho %1\n", encoding="utf-8")

    with pytest.raises(tools_dir.ToolPackError) as caught:
        tools_dir._resolve_command(str(batch))
    assert "cmd.exe" in str(caught.value), (
        f"the refusal must say why, got: {caught.value}"
    )


def test_a_powershell_launcher_is_still_accepted(tmp_path):
    """The guard must not become "refuse every script".

    `powershell` is the shipped `folder-inventory` pack's command, and PowerShell
    does not expand `%VAR%` in its argv the way `cmd.exe` does — so a `.ps1` command
    is a legitimate pack. A suite that only asserted the refusal could not tell
    "the batch guard works" from "scripts are banned".
    """
    script = tmp_path / "run.ps1"
    script.write_text("Write-Output hi\n", encoding="utf-8")

    assert tools_dir._resolve_command(str(script)) == str(script)

