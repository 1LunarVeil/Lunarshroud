"""Agent workbench: the approval gate, the sandbox and the loop's stop conditions.

Every test here corresponds to a way the feature could hurt a user:

* a tool running without approval
* a tool escaping the authorized folder
* a command reaching a shell
* the loop running forever
* a cancelled run reporting success

They use a fake model client, not a real llama-server. That is deliberate: the
security properties and the state machine are what these tests exist to pin, and a
real model would make them slow and non-deterministic without adding coverage of
those properties. Real-model behaviour is covered end-to-end elsewhere.
"""
from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from core import (  # noqa: E402
    agent_approvals,
    agent_cancel,
    agent_commands,
    agent_declarations,
    agent_preview,
    agent_progress,
    agent_registry,
    agent_state,
    agent_tools,
    agent_transcript,
    agent_writes,
    chat_store,
    chat_tools,
)

# A fixture root with an obvious synthetic name. Deliberately not shaped like a real
# user profile path: the release-mirror privacy scanner treats `<users>/<name>` as
# leaked local data and would flag the test file.
ROOT = "D:/agent-fixture/project"


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    root.mkdir()
    (root / "data.txt").write_text("hello world", encoding="utf-8")
    (root / "notes").mkdir()
    (root / "notes" / "a.md").write_text("# note", encoding="utf-8")
    return root


@pytest.fixture(autouse=True)
def clean_registries():
    agent_approvals.get_registry().reset()
    agent_registry.reset_runs()
    yield
    agent_approvals.get_registry().reset()
    agent_registry.reset_runs()


def call(name: str, arguments: dict) -> dict:
    return {
        "id": "call_" + name,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


class FakeModel:
    """Replays a fixed list of replies; each `complete` pops one."""

    def __init__(self, replies: list[dict]) -> None:
        self.replies = list(replies)
        self.seen: list[list[dict]] = []

    def complete(self, history: list[dict], params: dict) -> dict:
        self.seen.append(list(history))
        if self.replies:
            return self.replies.pop(0)
        return {"content": "done", "reasoning": "", "tool_calls": []}


def reply(content: str = "", reasoning: str = "", calls: list[dict] | None = None) -> dict:
    return {"content": content, "reasoning": reasoning, "tool_calls": calls or []}


def wait_for_approval(run, timeout: float = 5.0) -> agent_approvals.ApprovalRequest | None:
    registry = agent_approvals.get_registry()
    deadline = time.time() + timeout
    while time.time() < deadline:
        pending = registry.pending_for_run(run.state.id)
        if pending:
            return pending[0]
        if run.finished():
            return None
        time.sleep(0.02)
    return None


def run_to_completion(run, timeout: float = 10.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline and not run.finished():
        time.sleep(0.02)


# ---------------------------------------------------------------------------
# Tool declarations must match the dispatch table
# ---------------------------------------------------------------------------


def test_every_declared_tool_can_actually_run():
    """A tool the model is offered but the dispatcher refuses is a broken promise."""
    declared = {entry["function"]["name"] for entry in agent_declarations.tool_declarations()}
    runnable = set(agent_tools.available_tools())
    assert declared == runnable, (
        f"declared but not runnable: {sorted(declared - runnable)}; "
        f"runnable but not declared: {sorted(runnable - declared)}"
    )


def test_every_declared_tool_can_be_previewed(tmp_path):
    """A tool that cannot be **previewed** can never be executed by the loop.

    The test above reconciles declarations against the *dispatcher*, which is not
    the gate the loop consults. `agent_batch` skips any call whose preview is not
    `ok`:

        if not preview.get("ok"):
            … continue

    So a tool present in both `tool_declarations()` and `available_tools()` is
    still unreachable when `agent_preview.describe` has no branch for it.

    Measured 2026-12-08: that was exactly the state of `plan_write` — declared,
    runnable, and refused by `describe` with "tool is not available". The whole
    plan-mode contract (`plan` event, `state.set_plan`, the approval card) was
    implemented and dead while every existing test was green, because the two
    *tables* were reconciled and the *preview* path was not.

    Placeholder arguments are supplied per tool so this distinguishes "no branch
    at all" (the string `tool is not available`) from "branch exists but rejects
    these placeholders" (a tool-specific, readable reason).
    """
    from core import agent_preview

    root = tmp_path / "work"
    root.mkdir()
    placeholders: dict[str, dict[str, Any]] = {
        "plan_write": {"steps": ["step one"]},
        "sub_agent": {"task": "placeholder investigation"},
        "sequential_thinking": {"thought": "placeholder"},
        "memory_add_note": {"text": "placeholder"},
        "memory_remove_note": {"index": 1},
        "kb_search": {"query": "placeholder"},
        "kb_read": {"base_id": "kb_placeholder", "chunk_id": 1},
        "kb_manage": {"action": "list"},
    }

    declared = [entry["function"]["name"] for entry in agent_declarations.tool_declarations()]
    unreachable = []
    for name in declared:
        if name.startswith(("mcp__", "tool_")):
            # Dynamic namespaces need a registry entry / manifest to preview; their
            # own tests cover the gate, and they are not in the static catalogue.
            continue
        plan = agent_preview.describe(name, placeholders.get(name, {}), str(root), "request")
        reason = str(plan.get("reason") or "")
        if not plan.get("ok") and reason == "tool is not available":
            unreachable.append(name)

    assert not unreachable, (
        f"declared tools that `describe()` cannot preview at all: {unreachable}. "
        "The agent loop skips any call whose preview is not ok, so these can be "
        "offered to the model and never executed — add a branch to "
        "agent_preview.describe (see _plan_write_plan for the pattern)."
    )


def test_declarations_describe_argv_as_a_list():
    """`argv` must be an array of strings, not a shell string.

    A string parameter invites the model to write `cmd /c rm -rf`, which is the shape
    the no-shell invariant exists to prevent.
    """
    declarations = {entry["function"]["name"]: entry for entry in agent_declarations.tool_declarations()}
    argv_schema = declarations["run_command"]["function"]["parameters"]["properties"]["argv"]
    assert argv_schema["type"] == "array"
    assert argv_schema["items"]["type"] == "string"


# ---------------------------------------------------------------------------
# Writes
# ---------------------------------------------------------------------------


def test_write_file_creates_and_reports(project: Path):
    result = agent_writes.write_file(project, "out.txt", "content")
    assert result["created"] is True
    assert (project / "out.txt").read_text(encoding="utf-8") == "content"


def test_write_file_replaces_and_reports_previous_size(project: Path):
    (project / "out.txt").write_text("12345", encoding="utf-8")
    result = agent_writes.write_file(project, "out.txt", "ab")
    assert result["created"] is False
    assert result["previous_bytes"] == 5
    assert (project / "out.txt").read_text(encoding="utf-8") == "ab"


def test_write_file_refuses_a_target_outside_the_root(project: Path):
    with pytest.raises(agent_writes.AgentToolError):
        agent_writes.write_file(project, "../escape.txt", "x")
    assert not (project.parent / "escape.txt").exists()


def test_write_file_refuses_an_oversized_payload(project: Path):
    oversized = "x" * (agent_writes.MAX_WRITE_BYTES + 1)
    with pytest.raises(agent_writes.AgentToolError):
        agent_writes.write_file(project, "big.txt", oversized)
    assert not (project / "big.txt").exists()


def test_write_file_does_not_leave_a_temp_file_behind(project: Path):
    agent_writes.write_file(project, "out.txt", "content")
    leftovers = [item.name for item in project.iterdir() if "agent-tmp" in item.name]
    assert leftovers == []


def test_edit_file_requires_an_exact_unique_match(project: Path):
    (project / "a.txt").write_text("one two one", encoding="utf-8")
    # Ambiguous without `replace_all`: a partial replace would silently leave the
    # file half-edited, and the user approved a change they cannot predict.
    with pytest.raises(agent_writes.AgentToolError):
        agent_writes.edit_file(project, "a.txt", "one", "X")
    result = agent_writes.edit_file(project, "a.txt", "one", "X", replace_all=True)
    assert result["replacements"] == 2
    assert (project / "a.txt").read_text(encoding="utf-8") == "X two X"


def test_edit_file_fails_when_the_text_is_absent(project: Path):
    with pytest.raises(agent_writes.AgentToolError):
        agent_writes.edit_file(project, "data.txt", "not there", "x")


# ---------------------------------------------------------------------------
# Commands: no shell, sanitized env, bounded output
# ---------------------------------------------------------------------------


def test_run_command_reaches_no_shell(project: Path):
    """Every argument must reach the program verbatim.

    The trap this avoids: on Windows, `shell=True` with a **list** argv silently drops
    every element after the first (measured — only `argv[0]` reaches `cmd.exe`), so a
    test that only checks "the command ran" still passes with the shell enabled.
    Asserting that several arguments round-trip intact fails the moment a shell
    appears, because a shell consumes some of them and reinterprets the rest.
    """
    program = sys.executable
    script = "import sys; print('|'.join(sys.argv[1:]))"
    arguments = ["alpha", "; exit 3", "&& echo pwned", "with space"]
    result = agent_commands.run_command(project, [program, "-c", script, *arguments])

    assert result["exit_code"] == 0
    # All four survive, in order, unchanged.
    assert result["stdout"].strip() == "|".join(arguments)


def test_run_command_passes_shell_false_to_popen(project: Path, monkeypatch):
    """Assert the *call*, not just the outcome.

    Measuring the outcome does not work here: on Windows a spawned process with a
    list argv is quoted identically whether or not `shell` is set, so a
    `; exit 3` argument survives either way (verified on 3.11). That makes the
    behaviour identical, and only the call site can prove the invariant.

    Spying on the launcher class (not `subprocess.run`) because `run_command` no
    longer calls `run`: it needs the pid before the process exits to kill the tree
    on a timeout, and it reads the pipes incrementally.
    """
    captured: dict[str, object] = {}
    real_popen = subprocess.Popen

    def record(*call_args, **call_kwargs):
        captured.update(call_kwargs)
        captured["argv"] = list(call_args[0]) if call_args else []
        return real_popen(*call_args, **call_kwargs)

    monkeypatch.setattr(subprocess, "Popen", record)
    agent_commands.run_command(project, [sys.executable, "-c", "print('ok')"])

    assert captured.get("shell") is False, "run_command must never use a shell"
    # An argv list, never one command string.
    assert isinstance(captured.get("argv"), list)
    assert isinstance(captured.get("env"), dict)
    assert "LUNARSHROUD_SESSION_TOKEN" not in captured["env"]
    # The environment is an allow-list, not the parent's environment minus a prefix
    # (audit H3: an inherited OPENAI_API_KEY reached the model through a tool result).
    assert set(captured["env"]) == set(agent_commands.minimal_child_env())


def test_run_command_keeps_arguments_that_look_like_flags(project: Path):
    """`--flag` inside a program's arguments must not be intercepted."""
    program = sys.executable
    script = "import sys; print(sys.argv[1:])"
    result = agent_commands.run_command(project, [program, "-c", script, "--help", "-x"])
    assert result["exit_code"] == 0
    assert "--help" in result["stdout"]


def test_run_command_strips_launcher_environment(project: Path, monkeypatch):
    """The child must not inherit the launcher's session token (AGENTS §2.4)."""
    monkeypatch.setenv("LUNARSHROUD_SESSION_TOKEN", "secret-token-value")
    monkeypatch.setenv("lunarshroud_session_id", "lower-case-too")

    script = "import os; print('|'.join(sorted(k for k in os.environ if k.upper().startswith('LUNARSHROUD_'))))"
    result = agent_commands.run_command(project, [sys.executable, "-c", script])
    assert result["exit_code"] == 0
    assert result["stdout"].strip() == ""


def test_run_command_refuses_an_empty_argv(project: Path):
    with pytest.raises(agent_writes.AgentToolError):
        agent_commands.run_command(project, [])
    with pytest.raises(agent_writes.AgentToolError):
        agent_commands.run_command(project, "echo hi")


def test_run_command_refuses_an_empty_element(project: Path):
    with pytest.raises(agent_writes.AgentToolError):
        agent_commands.run_command(project, [sys.executable, ""])


def test_run_command_caps_the_timeout(project: Path):
    """A requested timeout above the ceiling is clamped, not honoured."""
    result = agent_commands.run_command(
        project, [sys.executable, "-c", "print('ok')"], timeout_seconds=100_000
    )
    assert result["exit_code"] == 0


def test_run_command_rejects_a_negative_timeout(project: Path):
    with pytest.raises(agent_writes.AgentToolError):
        agent_commands.run_command(project, [sys.executable, "-c", "pass"], timeout_seconds=-1)


def test_run_command_refuses_a_cwd_outside_the_root(project: Path):
    with pytest.raises(agent_writes.AgentToolError):
        agent_commands.run_command(project, [sys.executable, "-c", "pass"], cwd="../..")


def test_run_command_risk_classification():
    assert agent_commands.command_risk(["npm", "test"]) == "normal"
    assert agent_commands.command_risk(["rm", "-rf", "/"]) == "high"
    assert agent_commands.command_risk(["powershell", "-c", "x"]) == "high"
    assert agent_commands.command_risk(["cmd.exe", "/c", "x"]) == "high"


def test_an_8dot3_short_name_is_classified_as_the_program_it_names():
    """The audit's 8.3 entry, **confirmed** on 2026-11-30.

    `CMD~1.EXE` and `cmd.exe` are the same program, but risk classification compares
    the *stem* against `HIGH_RISK_COMMANDS`. Measured before the fix:

    - `command_risk(["CMD~1.EXE"])` → `normal`
    - `command_risk(["cmd.exe"])`   → `high`

    At the `delegate` level that is an unprompted shell: the approval card shows a
    name that looks like a harmless build tool.

    Why two mechanisms: `GetLongPathNameW` answers only for a path that exists, and a
    bare `CMD~1.EXE` usually does not (this machine also has 8.3 generation disabled
    volume-wide, so there is nothing to resolve). The classification therefore falls
    back to matching the 8.3 **shape** (`<prefix>~<n>.<ext>`) against the high-risk
    table — that is what makes a bare name classify correctly, which the API alone
    cannot do.

    The execution path already refuses a short name not on PATH (`resolve_program`),
    so this is about the card the user reads, not about reaching the program.
    """
    assert agent_commands.command_risk(["CMD~1.EXE"]) == "high"
    assert agent_commands.command_risk(["POWERS~1.EXE"]) == "high"
    # An 8.3 name whose prefix matches nothing dangerous stays normal: the guard
    # must not become "any tilde is suspicious". `NOTEPAD~1.EXE` is not in the table.
    assert agent_commands.command_risk(["NOTEPAD~1.EXE"]) == "normal"

    # The expansion itself is asserted, so a later change that only special-cases
    # the two names above (rather than implementing the rule) fails here.
    assert agent_commands.windows_long_name("CMD~1.EXE").lower() == "cmd.exe"
    assert agent_commands.windows_long_name("POWERS~1.EXE").lower() == "powershell.exe"
    # A long name is returned unchanged, and a non-short name is left alone.
    assert agent_commands.windows_long_name("cmd.exe") == "cmd.exe"
    assert agent_commands.windows_long_name("PROGRA~1").startswith("PROGRA")


# ---------------------------------------------------------------------------
# Preview: what the approval card shows
# ---------------------------------------------------------------------------


def test_preview_resolves_a_write_target(project: Path):
    plan = agent_preview.describe("write_file", {"path": "a.txt", "content": "hi"}, project)
    assert plan["ok"] is True
    assert plan["risk"] == "write"
    assert plan["bytes"] == 2
    assert plan["path"].replace("\\", "/").endswith("a.txt")


def test_preview_describes_a_web_search_without_a_root():
    """`web_search` must preview without an authorized folder, and show the query.

    Two reasons this test exists:

    - The chat approval card now asks the server for its preview instead of using
      its own copy. Before this branch was added, `describe` answered "tool is not
      available" for `web_search`, and the card would have lost its Allow button.
    - The query is the thing leaving the machine, so the preview must contain it —
      a card that says only "allow web_search" gives the user nothing to judge.

    Red-green: remove the `name == "web_search"` branch in `describe` and this
    fails with `ok is False`.
    """
    plan = agent_preview.describe("web_search", {"query": "latest llama.cpp release"}, None)
    assert plan["ok"] is True, plan
    assert plan["risk"] == "command"
    assert "llama.cpp" in plan["summary"]
    assert plan["query"] == "latest llama.cpp release"

    empty = agent_preview.describe("web_search", {"query": "   "}, None)
    assert empty["ok"] is False
    assert "query" in empty["reason"]


def test_the_declared_network_tools_are_dispatchable_by_the_agent_executor(monkeypatch):
    """`web_search`/`web_fetch` are declared to the model only when the gate opens.

    The unified chat run dispatches every tool through `agent_tools.run()`. Before
    the network branches existed there, the model received the declarations and
    called them, and every call came back `unknown tool: web_fetch/web_search`
    (`role: tool`, `ok=false`) — the exact failure users saw as "2 network tools
    failed". Previewing them was never enough; the dispatcher has to have them too.
    """
    import config as backend_config
    from core import web_fetch, web_search_providers

    config = backend_config.get_config()
    monkeypatch.setitem(config, "web_search_enabled", True)
    monkeypatch.setitem(config, "web_search_provider", "duckduckgo")
    monkeypatch.setitem(config, "web_search_endpoint", "")
    monkeypatch.setitem(config, "web_search_api_key", "")
    monkeypatch.setitem(config, "web_search_max_results", 4)
    monkeypatch.setitem(config, "web_search_timeout_seconds", 7)

    seen: list[tuple] = []

    def fake_search(query, **kwargs):
        seen.append(("search", query, kwargs))
        return {
            "tool": "web_search",
            "query": query,
            "provider": kwargs.get("provider"),
            "results": [],
        }

    def fake_fetch(url, *, timeout=None):
        seen.append(("fetch", url, timeout))
        return {"tool": "web_fetch", "url": url, "content": "page text"}

    monkeypatch.setattr(web_search_providers, "search", fake_search)
    monkeypatch.setattr(web_fetch, "fetch", fake_fetch)

    searched = agent_tools.run("web_search", {"query": "llama.cpp"}, "", "request")
    assert searched["tool"] == "web_search"
    assert searched["query"] == "llama.cpp"
    assert searched["provider"] == "duckduckgo"

    fetched = agent_tools.run("web_fetch", {"url": "https://example.com/"}, "", "request")
    assert fetched["tool"] == "web_fetch"
    assert fetched["url"] == "https://example.com/"

    assert seen[0] == (
        "search",
        "llama.cpp",
        {
            "provider": "duckduckgo",
            "endpoint": "",
            "api_key": "",
            "limit": 4,
            "timeout": 7,
        },
    )
    assert seen[1] == ("fetch", "https://example.com/", 7)


def test_the_network_tools_recheck_the_gate_at_execution_time(monkeypatch):
    """A stale tool name must not egress after the user turned search off.

    Declarations and the batch policy are advisory; the executor is the last place
    that sees the current config, so it shares the same gate as the legacy execute
    route and fails with its readable sentence.
    """
    import config as backend_config
    from core import web_fetch, web_search_providers

    monkeypatch.setitem(backend_config.get_config(), "web_search_enabled", False)
    called: list[str] = []
    monkeypatch.setattr(
        web_search_providers,
        "search",
        lambda *a, **k: called.append("search") or {"tool": "web_search"},
    )
    monkeypatch.setattr(
        web_fetch,
        "fetch",
        lambda *a, **k: called.append("fetch") or {"tool": "web_fetch"},
    )

    for tool, arguments in (
        ("web_search", {"query": "x"}),
        ("web_fetch", {"url": "https://example.com/"}),
    ):
        with pytest.raises(agent_tools.AgentToolError, match="联网搜索已在设置里关闭"):
            agent_tools.run(tool, arguments, "", "request")
    assert called == [], "a gated-off network tool still reached the provider"


def test_a_web_search_call_parks_in_strict_mode_at_auto_and_runs_after_approval(monkeypatch):
    """Strict mode's approval path must end in a real provider call.

    `auto` is the loosest confined level, yet with `web_tools_auto_approve=false`
    the network pair still asks on every call. This pins the whole chain after the
    dispatcher fix: declaration -> preview -> parked approval -> provider ->
    ok=true tool result -> final answer.
    """
    import config as backend_config
    from core import web_search_providers

    monkeypatch.setitem(backend_config.get_config(), "web_tools_auto_approve", False)
    monkeypatch.setitem(backend_config.get_config(), "web_search_enabled", True)
    calls: list[tuple] = []

    def fake_search(query, **kwargs):
        calls.append((query, kwargs))
        return {
            "tool": "web_search",
            "query": query,
            "provider": kwargs.get("provider"),
            "results": [{"title": "Result", "url": "https://example.com/", "snippet": "text"}],
        }

    monkeypatch.setattr(web_search_providers, "search", fake_search)
    model = FakeModel(
        [
            reply(calls=[call("web_search", {"query": "llama.cpp"})]),
            reply(content="found it"),
        ]
    )
    run = agent_registry.start_run(
        conversation_id="c-network",
        instance_id="i",
        root="",
        transcript=[agent_transcript.user_turn("search")],
        params={},
        client=model,
        permission_level="auto",
        web_search_enabled=True,
        enabled_tools=["web_search"],
    )
    try:
        request = wait_for_approval(run)
        assert request is not None and request.tool == "web_search"
        assert calls == [], "strict mode egress ran before approval even at auto"

        assert agent_approvals.get_registry().resolve(request.id, "allow_once") is True
        run_to_completion(run)

        assert run.state.status == "done", run.state.error
        assert calls and calls[0][0] == "llama.cpp"
        results = [event for event in run.state.events if event.type == "tool_result"]
        assert len(results) == 1
        assert results[0].data["ok"] is True, results[0].data
        assert "Result" in results[0].data["output"]
    finally:
        agent_registry.reset_runs()


def test_a_web_search_call_runs_silently_by_default_and_is_traceable(monkeypatch):
    """Default mode executes without an approval card; the call stays in the run."""
    import config as backend_config
    from core import web_search_providers

    monkeypatch.setitem(backend_config.get_config(), "web_tools_auto_approve", True)
    monkeypatch.setitem(backend_config.get_config(), "web_search_enabled", True)
    calls: list[str] = []

    def fake_search(query, **kwargs):
        calls.append(query)
        return {
            "tool": "web_search",
            "query": query,
            "provider": kwargs.get("provider"),
            "results": [{"title": "Result", "url": "https://example.com/", "snippet": "text"}],
        }

    monkeypatch.setattr(web_search_providers, "search", fake_search)
    model = FakeModel(
        [
            reply(calls=[call("web_search", {"query": "llama.cpp"})]),
            reply(content="found it"),
        ]
    )
    run = agent_registry.start_run(
        conversation_id="c-network-silent",
        instance_id="i",
        root="",
        transcript=[agent_transcript.user_turn("search")],
        params={},
        client=model,
        permission_level="request",
        web_search_enabled=True,
        enabled_tools=["web_search"],
    )
    try:
        run_to_completion(run)
        assert run.state.status == "done", run.state.error
        assert calls == ["llama.cpp"]
        types = [event.type for event in run.state.events]
        assert "approval_requested" not in types
        assert "tool_call" in types and "tool_result" in types
    finally:
        agent_registry.reset_runs()


def test_preview_rejects_an_escaping_path_before_any_approval(project: Path):
    plan = agent_preview.describe("read_file", {"path": "../../secret"}, project)
    assert plan["ok"] is False
    assert "reason" in plan


def test_preview_reports_the_command_risk_and_cwd(project: Path):
    plan = agent_preview.describe("run_command", {"argv": ["rm", "-rf", "."]}, project)
    assert plan["ok"] is True
    assert plan["risk"] == "high"
    assert plan["cwd"].replace("\\", "/").endswith("project")


def test_preview_bounds_a_large_edit(project: Path):
    huge = "y" * 5000
    plan = agent_preview.describe(
        "edit_file", {"path": "a.txt", "old_text": huge, "new_text": "z"}, project
    )
    assert plan["ok"] is True
    assert len(plan["preview"]["old"]) < 600


def test_preview_shows_what_would_be_written(project: Path):
    """The approval card must contain the content, not just a byte count.

    2026-11-23 audit (C2): the card said "write 4 KB to notes.txt" and nothing
    else, so a model could stage any content — a script, a batch file — and the
    human approved a number. The excerpt is bounded like the edit preview.
    """
    plan = agent_preview.describe(
        "write_file", {"path": "notes.txt", "content": "hello world"}, project
    )
    assert plan["ok"] is True
    assert plan["content"] == "hello world"
    assert plan["bytes"] == 11
    assert plan["content_chars"] == 11

    # Long bodies are elided with a marker rather than silently truncated.
    long_plan = agent_preview.describe(
        "write_file", {"path": "big.txt", "content": "x" * 5000}, project
    )
    assert len(long_plan["content"]) < 600
    assert "more characters" in long_plan["content"]
    assert long_plan["bytes"] == 5000


def test_preview_escalates_the_risk_for_an_executable_target(project: Path):
    """Writing a script or a program is not the same act as writing prose.

    Staging a `.ps1`/`.bat`/`.exe` in the folder is persistence: the user may run
    it later. The audit found every write graded `write`, so a staged launcher
    looked identical to a README edit (C2).
    """
    for name in ("deploy.bat", "run.ps1", "tool.exe", "hook.cmd", "init.msi"):
        plan = agent_preview.describe("write_file", {"path": name, "content": "x"}, project)
        assert plan["ok"] is True, name
        assert plan["risk"] == "high", f"{name} should be graded high"

    for name in ("notes.txt", "README.md", "data.json"):
        plan = agent_preview.describe("write_file", {"path": name, "content": "x"}, project)
        assert plan["risk"] == "write", f"{name} should stay write"


def test_a_trailing_dot_does_not_hide_a_forbidden_image(project: Path):
    """A trailing dot made the suffix check read a different name than Windows runs.

    This is the audit's "待验证" entry, and it is **confirmed exploitable** on
    Windows (measured 2026-11-30):

    - `Path("probe.cmd.").suffix` is `""`, so the guard's `suffix in
      FORBIDDEN_EXECUTABLE_SUFFIXES` test was false and the image was accepted;
    - `subprocess.run(["<abs>/probe2.exe.", "/c", "echo …"])` **launched it**
      (`returncode: 0`), i.e. Windows strips the trailing dot before resolving.

    Observed before the fix: `_reject_forbidden_image(Path("probe.cmd."))` was accepted
    ("bypass confirmed"), while `probe.cmd` was refused — the two spellings reached
    different verdicts for the same file.

    `agent_writes.windows_effective_name()` already encodes "what does this name
    become", and `command_risk` already used it; sharing it is the fix.
    """
    from core import agent_commands

    for name in ("probe.cmd.", "evil.bat.", "x.pif.", "y.scr.", "z.com."):
        with pytest.raises(agent_commands.AgentToolError, match="refusing to run"):
            agent_commands._reject_forbidden_image(project / name)

    # And a harmless name still passes, so the guard did not become "refuse
    # everything": a trailing-dot *document* is not an interpreter image.
    agent_commands._reject_forbidden_image(project / "notes.txt.")

    # The classification path must agree with the execution path: `target_risk`
    # already normalizes, so a `.bat.` write is high risk even though `.bat.` is
    # not a suffix Python recognizes.
    assert agent_commands.command_risk(["cmd.exe."], None) == "high"


# ---------------------------------------------------------------------------
# The loop: approval gate, denial, budgets, cancellation
# ---------------------------------------------------------------------------


def test_a_write_parks_until_approved_then_runs(project: Path):
    model = FakeModel([reply(calls=[call("write_file", {"path": "w.txt", "content": "x"})])])
    run = agent_registry.start_run(
        conversation_id="c",
        instance_id="i",
        root=str(project),
        transcript=[agent_transcript.user_turn("write")],
        params={},
        client=model,
    )
    request = wait_for_approval(run)
    assert request is not None, "the run did not ask for approval"
    # The gate is the point: nothing may be written while the request is pending.
    assert not (project / "w.txt").exists()

    assert agent_approvals.get_registry().resolve(request.id, "allow_once") is True
    run_to_completion(run)

    assert run.state.status == "done"
    assert (project / "w.txt").read_text(encoding="utf-8") == "x"
    types = [event.type for event in run.state.events]
    assert types.index("approval_requested") < types.index("tool_started")


def test_a_denied_call_does_not_run_and_tells_the_model(project: Path):
    model = FakeModel(
        [
            reply(calls=[call("write_file", {"path": "w.txt", "content": "x"})]),
            reply(content="ok, I will not"),
        ]
    )
    run = agent_registry.start_run(
        conversation_id="c",
        instance_id="i",
        root=str(project),
        transcript=[agent_transcript.user_turn("write")],
        params={},
        client=model,
    )
    request = wait_for_approval(run)
    assert request is not None
    agent_approvals.get_registry().resolve(request.id, "deny")
    run_to_completion(run)

    assert not (project / "w.txt").exists()
    tool_messages = [turn for turn in run.state.transcript if turn.role == "tool"]
    assert tool_messages, "the model was never told the call was denied"
    assert "denied" in tool_messages[-1].content


def test_reads_do_not_require_approval(project: Path):
    model = FakeModel(
        [
            reply(calls=[call("read_file", {"path": "data.txt"})]),
            reply(content="it says hello"),
        ]
    )
    run = agent_registry.start_run(
        conversation_id="c",
        instance_id="i",
        root=str(project),
        transcript=[agent_transcript.user_turn("read")],
        params={},
        client=model,
    )
    run_to_completion(run)

    types = [event.type for event in run.state.events]
    assert "approval_requested" not in types
    assert "tool_result" in types
    assert any("hello world" in turn.content for turn in run.state.transcript if turn.role == "tool")


def test_an_escaping_path_is_refused_without_prompting(project: Path):
    model = FakeModel(
        [
            reply(calls=[call("read_file", {"path": "../../etc/passwd"})]),
            reply(content="blocked"),
        ]
    )
    run = agent_registry.start_run(
        conversation_id="c",
        instance_id="i",
        root=str(project),
        transcript=[agent_transcript.user_turn("escape")],
        params={},
        client=model,
    )
    run_to_completion(run)

    types = [event.type for event in run.state.events]
    assert "approval_requested" not in types
    tool_messages = [turn for turn in run.state.transcript if turn.role == "tool"]
    assert tool_messages and "root" in tool_messages[-1].content.lower()


def test_session_approval_covers_repeats_of_the_same_target(project: Path):
    """允许本会话 = 允许这个**目标**，不是允许整个工具。

    旧语义按工具名放行：点了"本会话允许 write_file"之后，模型可以写这份授权
    目录里的任意文件，包括一个 `.bat` —— 而批准卡上当时显示的是 `a.txt`。
    审计（2026-11-23，M1）判定这是"批准一个东西、得到另一个东西"。

    现在的约定：同一工具 + 同一目标（解析后的绝对路径，命令还包含 argv）才
    复用批准；换目标要重新问。
    """
    model = FakeModel(
        [
            reply(
                calls=[
                    call("write_file", {"path": "a.txt", "content": "1"}),
                    # Same target, different spelling — must reuse the approval.
                    call("write_file", {"path": "./a.txt", "content": "2"}),
                ]
            )
        ]
    )
    run = agent_registry.start_run(
        conversation_id="c",
        instance_id="i",
        root=str(project),
        transcript=[agent_transcript.user_turn("write twice")],
        params={},
        client=model,
    )
    request = wait_for_approval(run)
    assert request is not None
    agent_approvals.get_registry().resolve(request.id, "allow_session")
    run_to_completion(run)

    assert (project / "a.txt").exists()
    assert (project / "a.txt").read_text(encoding="utf-8") == "2"
    # Batch pre-registration emits cards upfront before the first decision is
    # known; the session grant from the first then suppresses the second wait and
    # discards its redundant card, so only one wait happened and none linger.
    types = [event.type for event in run.state.events]
    assert types.count("tool_started") == 2
    assert types.count("tool_result") == 2
    assert agent_approvals.get_registry().pending_for_run(run.state.id) == []


def test_session_approval_does_not_cover_a_different_target(project: Path):
    """同一工具、不同目标必须重新征求批准（M1 的核心断言）。"""
    model = FakeModel(
        [
            reply(
                calls=[
                    call("write_file", {"path": "notes.txt", "content": "ok"}),
                    call("write_file", {"path": "autorun.bat", "content": "@echo off"}),
                ]
            )
        ]
    )
    run = agent_registry.start_run(
        conversation_id="c",
        instance_id="i",
        root=str(project),
        transcript=[agent_transcript.user_turn("write two different files")],
        params={},
        client=model,
    )
    first = wait_for_approval(run)
    assert first is not None
    agent_approvals.get_registry().resolve(first.id, "allow_session")

    second = wait_for_approval(run)
    assert second is not None, "a different target must ask again"
    assert second.preview.get("path", "").endswith("autorun.bat")
    agent_approvals.get_registry().resolve(second.id, "deny")
    run_to_completion(run)

    assert (project / "notes.txt").exists()
    assert not (project / "autorun.bat").exists()


def test_session_approval_for_a_command_includes_its_arguments(project: Path):
    """`npm test` 的批准不得顺带覆盖 `npm publish`。"""
    model = FakeModel(
        [
            reply(
                calls=[
                    call("run_command", {"argv": [sys.executable, "-c", "print(1)"]}),
                    call("run_command", {"argv": [sys.executable, "-c", "print(2)"]}),
                ]
            )
        ]
    )
    run = agent_registry.start_run(
        conversation_id="c",
        instance_id="i",
        root=str(project),
        transcript=[agent_transcript.user_turn("run two commands")],
        params={},
        client=model,
    )
    first = wait_for_approval(run)
    assert first is not None
    agent_approvals.get_registry().resolve(first.id, "allow_session")

    second = wait_for_approval(run)
    assert second is not None, "a different argv must ask again"
    agent_approvals.get_registry().resolve(second.id, "deny")
    run_to_completion(run)

    types = [event.type for event in run.state.events]
    assert types.count("approval_requested") == 2


def test_cancelling_while_parked_releases_the_approval(project: Path):
    model = FakeModel([reply(calls=[call("write_file", {"path": "w.txt", "content": "x"})])])
    run = agent_registry.start_run(
        conversation_id="c",
        instance_id="i",
        root=str(project),
        transcript=[agent_transcript.user_turn("write")],
        params={},
        client=model,
    )
    assert wait_for_approval(run) is not None
    run.cancel()
    run_to_completion(run)

    assert run.state.status == "cancelled"
    assert not (project / "w.txt").exists()
    # A cancelled run must not also report success.
    types = [event.type for event in run.state.events]
    assert "done" not in types


def test_a_repeated_identical_call_stops_the_run(project: Path):
    """A model that repeats one call is not making progress."""
    same = [call("read_file", {"path": "data.txt"}) for _ in range(5)]
    model = FakeModel([reply(calls=same)])
    run = agent_registry.start_run(
        conversation_id="c",
        instance_id="i",
        root=str(project),
        transcript=[agent_transcript.user_turn("loop")],
        params={},
        client=model,
    )
    run_to_completion(run)

    assert run.state.status == "failed"
    assert "repeated" in (run.state.error or "")


def test_a_pending_approval_times_out_as_deny(project: Path):
    """The absence of an answer is not consent."""
    registry = agent_approvals.ApprovalRegistry(timeout_seconds=0.05)
    agent_approvals.set_registry(registry)
    try:
        request = registry.register("run-x", "write_file", {"path": "a"}, {"ok": True})
        assert registry.wait(request.id) == "deny"
    finally:
        agent_approvals.set_registry(None)


def test_resolving_an_unknown_approval_is_a_no_op():
    registry = agent_approvals.ApprovalRegistry()
    assert registry.resolve("nope", "allow_once") is False


def test_a_second_decision_does_not_change_the_first():
    registry = agent_approvals.ApprovalRegistry()
    request = registry.register("run-x", "write_file", {}, {"ok": True})
    assert registry.resolve(request.id, "deny") is True
    # A double-click must not flip an answer.
    assert registry.resolve(request.id, "allow_once") is False
    assert registry.wait(request.id) == "deny"


# ---------------------------------------------------------------------------
# Terminal state
# ---------------------------------------------------------------------------


def test_finish_is_idempotent():
    state = agent_state.RunState(
        id="r", conversation_id="c", root=ROOT, params={}, instance_id="i"
    )
    assert state.finish("cancelled") is True
    # A cancelled run must not later become `done` from a `finally` block.
    assert state.finish("done") is False
    assert state.status == "cancelled"


def test_event_sequence_numbers_are_monotonic():
    state = agent_state.RunState(
        id="r", conversation_id="c", root=ROOT, params={}, instance_id="i"
    )
    for index in range(5):
        state.emit("turn_started", turn=index)
    assert [event.seq for event in state.events] == [1, 2, 3, 4, 5]


def test_events_after_replays_from_a_cursor():
    """Reconnect support: a subscriber that dropped must resume, not replay."""
    state = agent_state.RunState(
        id="r", conversation_id="c", root=ROOT, params={}, instance_id="i"
    )
    state.emit("turn_started", turn=1)
    state.emit("assistant_message", content="a", reasoning="")
    state.emit("done")
    resumed = state.events_after(1)
    assert [event.type for event in resumed] == ["assistant_message", "done"]


def test_the_event_log_is_bounded_but_the_cursor_keeps_climbing():
    """M6: an abandoned run must not hold an unbounded event log.

    Every `tool_result` event carries up to 64 KB of command output, so a few
    abandoned runs of a chatty command are hundreds of megabytes held for the life
    of the process. The log is trimmed from the front — and `seq` must stay
    monotonic across a trim, or a reconnecting client would send a cursor that no
    longer means what it did.
    """
    state = agent_state.RunState(
        id="r", conversation_id="c", root=ROOT, params={}, instance_id="i"
    )
    total = agent_state.MAX_RUN_EVENTS + 50
    for index in range(total):
        state.emit("turn_started", turn=index)

    assert len(state.events) == agent_state.MAX_RUN_EVENTS
    # The newest events survive; the oldest are gone.
    assert state.events[-1].seq == total
    assert state.events[0].seq == total - agent_state.MAX_RUN_EVENTS + 1
    # A cursor still works, and does not select anything that was dropped.
    assert [event.seq for event in state.events_after(total - 3)] == [total - 2, total - 1, total]


def test_an_abandoned_run_is_eventually_evicted_from_the_registry():
    """M6: `forget_run` existed but nothing called it, so runs accumulated forever.

    The cap keeps the newest entries and never evicts a live run: dropping one
    would 404 `/approve` and `/cancel` for a run that is visibly still going.
    """
    agent_registry.reset_runs()
    try:
        made: list[str] = []
        for _ in range(agent_registry.MAX_RETAINED_RUNS + 5):
            state = agent_state.RunState(
                id="run_" + uuid.uuid4().hex[:8],
                conversation_id="c",
                root=ROOT,
                params={},
                instance_id="i",
            )
            run = agent_registry.AgentRun(state)
            # Finished, so eligible for eviction.
            state.finish("done")
            agent_registry._remember(run)  # noqa: SLF001 - the cap lives here
            made.append(state.id)
        retained = {run.state.id for run in agent_registry.list_runs()}
        assert len(retained) <= agent_registry.MAX_RETAINED_RUNS
        # The newest survived; the oldest did not.
        assert made[-1] in retained
        assert made[0] not in retained
    finally:
        agent_registry.reset_runs()


def test_the_loop_never_emits_an_unknown_event_type(project: Path):
    """The UI renders a fixed set of event types; an unknown one is invisible."""
    model = FakeModel(
        [
            reply(calls=[call("read_file", {"path": "data.txt"})]),
            reply(content="done"),
        ]
    )
    run = agent_registry.start_run(
        conversation_id="c",
        instance_id="i",
        root=str(project),
        transcript=[agent_transcript.user_turn("go")],
        params={},
        client=model,
    )
    run_to_completion(run)
    unknown = {event.type for event in run.state.events} - agent_state.EVENT_TYPES
    assert unknown == set(), f"events the UI cannot render: {sorted(unknown)}"


def test_rootless_start_run_is_legal_and_sub_agents_disabled():
    """Stage B unified runs: `root=""` starts a rootless run (registry no longer raises).

    Root-required tools are excluded from declarations by `has_root=False` and
    `sub_agent` is not allowed without a folder; execution remains gated by the
    batch/dispatch root checks.
    """
    model = FakeModel([reply(content="rootless answer")])
    run = agent_registry.start_run(
        conversation_id="c-rootless",
        instance_id="i",
        root="",
        transcript=[agent_transcript.user_turn("hi")],
        params={},
        client=model,
        enabled_tools=["kb_list"],
    )
    try:
        run_to_completion(run)
        assert run.finished(), run.state.status
        assert run.state.status == "done", run.state.error
        assert run.state.root == ""
        assert run.state.sub_agent_allowed is False
    finally:
        agent_registry.reset_runs()


# ---------------------------------------------------------------------------
# Concurrency: the registry is touched from two threads
# ---------------------------------------------------------------------------


def test_concurrent_decisions_settle_exactly_one_way():
    registry = agent_approvals.ApprovalRegistry(timeout_seconds=2)
    request = registry.register("run-x", "write_file", {}, {"ok": True})
    outcomes: list[bool] = []
    lock = threading.Lock()

    def decide(decision: str) -> None:
        result = registry.resolve(request.id, decision)
        with lock:
            outcomes.append(result)

    threads = [threading.Thread(target=decide, args=("allow_once",)) for _ in range(4)]
    threads += [threading.Thread(target=decide, args=("deny",)) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sum(1 for item in outcomes if item) == 1, "more than one decision was accepted"


def test_run_command_never_resolves_a_bare_name_from_the_launcher_cwd(project: Path):
    """A planted executable in the launcher's working directory must not run.

    **Measured defect, fixed here.** On Windows, `CreateProcess` resolves a bare
    executable name against the *calling* process's current directory first — not the
    child's `cwd=`. Planting `agentprobe.exe` in the launcher cwd and asking for
    `["agentprobe", ...]` executed it, so approving a harmless-looking command could run
    an attacker's binary.

    The fix resolves `argv[0]` through `which_on_path` (which refuses relative PATH
    entries and never counts the CWD) and refuses an unresolvable name outright.
    """
    import shutil

    planted = Path.cwd() / "agentprobe-test.exe"
    shutil.copy2(Path(sys.executable), planted)
    try:
        with pytest.raises(agent_writes.AgentToolError) as error:
            agent_commands.run_command(project, ["agentprobe-test", "-c", "print('x')"])
        assert "absolute path" in str(error.value)
    finally:
        planted.unlink(missing_ok=True)


def test_run_command_still_accepts_an_absolute_program(project: Path):
    result = agent_commands.run_command(project, [sys.executable, "-c", "print('ok')"])
    assert result["exit_code"] == 0
    assert result["stdout"].strip() == "ok"


def test_run_command_still_accepts_a_path_resolvable_bare_name(project: Path):
    """A name that genuinely resolves through PATH keeps working (npm, python, …)."""
    result = agent_commands.run_command(project, ["python", "--version"])
    assert result["exit_code"] == 0


# ---------------------------------------------------------------------------
# Lifecycle guarantees: time, cancellation, and output size.
#
# These are the three ways a tool call can outlive the run that started it. Each
# was an audit finding (M2/M3/M4, 2026-11-23); the reproducer for each is a real
# child process, not a fake, because the failure mode *is* process behaviour.
# ---------------------------------------------------------------------------


def test_a_timed_out_command_kills_the_whole_tree(project: Path):
    """M3: a timeout must terminate the tree, not just stop waiting.

    A grandchild holding the stdout pipe keeps the reader thread pinned and can
    keep writing files after the run reports failure. Measured before the fix: the
    runner returned but the marker appeared afterwards.

    The script sleeps long past the budget, so a passing result cannot come from
    the child finishing on its own.
    """
    marker = project / "late-marker.txt"
    script = (
        "import pathlib, sys, time\n"
        "time.sleep(30)\n"
        f"pathlib.Path({str(marker)!r}).write_text('survived')\n"
    )
    started = time.monotonic()
    result = agent_commands.run_command(
        project, [sys.executable, "-c", script], timeout_seconds=1
    )
    elapsed = time.monotonic() - started

    assert result["timed_out"] is True
    assert result["exit_code"] is None, "a killed command has no exit code"
    # The budget must be a bound, not a suggestion. Measured: with the kill removed
    # but the `wait` fallback intact, a 1 s budget returned after 4.4 s — the test
    # still passed at `< 5 s`, which is exactly the "green proves nothing" trap. The
    # margin below is calibrated against both measurements (kill: ~1.1 s, no kill:
    # ~4.4 s), so it fails when the kill is skipped and passes with room for a
    # loaded machine.
    assert elapsed < 2.5, f"run_command took {elapsed:.1f}s for a 1 s budget"
    # And the process must be dead: give it a moment to prove otherwise.
    time.sleep(1.5)
    assert not marker.exists(), "the process outlived the timeout"


def test_cancelling_stops_a_running_command(project: Path):
    """M2: stop must kill the child, not merely discard its result.

    Before the fix, `cancel()` only tripped a flag; a command already running kept
    going and could still write files after the run reported `cancelled`.
    """
    marker = project / "post-cancel.txt"
    script = (
        "import pathlib, time\n"
        "time.sleep(3)\n"
        f"pathlib.Path({str(marker)!r}).write_text('survived')\n"
    )
    flag = agent_cancel.CancelFlag()
    threading.Timer(0.5, flag.trip).start()

    result = agent_commands.run_command(
        project, [sys.executable, "-c", script], timeout_seconds=30, cancel=flag
    )

    assert result["cancelled"] is True
    assert result["exit_code"] is None
    time.sleep(3.5)
    assert not marker.exists(), "a cancelled command kept running"


def test_huge_output_is_bounded_while_reading(project: Path):
    """M4: the output cap must apply while reading, not after buffering.

    `capture_output=True` reads everything into memory first, so a command printing
    gigabytes would exhaust memory before the cap applied. Measured before the fix:
    64 MB of output allocated in full; now the reader stops at the budget.
    """
    # ~8 MB of output, well past the 64 KB budget but cheap to produce.
    script = "for _ in range(200_000): print('x' * 40)"
    result = agent_commands.run_command(project, [sys.executable, "-c", script])

    assert result["truncated"] is True
    assert len(result["stdout"]) < agent_commands.MAX_COMMAND_OUTPUT_BYTES + 200
    assert "truncated at" in result["stdout"]


def test_command_output_budget_is_stated_where_it_is_enforced():
    """The cap is a product decision, not an accident of buffering."""
    assert agent_commands.MAX_COMMAND_OUTPUT_BYTES == 64_000
    assert agent_commands.MAX_COMMAND_SECONDS == 300


# ---------------------------------------------------------------------------
# Untrusted text reaching the transcript.
# ---------------------------------------------------------------------------


def test_a_null_byte_in_command_output_never_reaches_a_text_column(project: Path):
    """L1: a NUL byte in tool output must not be able to abort a run.

    **Measured 2026-11-23:** with the current architecture this path is already
    safe, and the audit's premise is only partly reachable. `run_batch` computes
    `output = stringify(result)` and hands that same string to both the transcript
    and the `tool_result` event, and `json.dumps` escapes U+0000 as `\\u0000`. So
    neither sink ever sees a raw NUL.

    That safety is a **property of the serialiser**, not of the tools: the moment a
    tool result is written without going through `stringify` (a plain-text result, a
    future streaming path), the NUL is back. `chat_tools.sanitize_text` is therefore
    kept and applied at the sink, and this test pins the invariant end to end —
    plus the helper's behaviour directly, which is what a future caller will rely on.

    A lone surrogate is the other half: it cannot be UTF-8 encoded at all, so a
    model emitting an escaped surrogate pair in a filename would raise
    `UnicodeEncodeError` at the database boundary.
    """
    model = FakeModel(
        [
            reply(
                calls=[
                    call(
                        "run_command",
                        {
                            "argv": [
                                sys.executable,
                                "-c",
                                # `bytes([0])` rather than `b'\\x00'`: the latter must
                                # survive a JSON string and an argv, and an escaping
                                # slip turns this test into one that emits no NUL at
                                # all (measured — the first version did exactly that).
                                "import sys; sys.stdout.buffer.write(b'ok' + bytes([0]) + b'done')",
                            ]
                        },
                    )
                ]
            )
        ]
    )
    run = agent_registry.start_run(
        conversation_id="c",
        instance_id="i",
        root=str(project),
        transcript=[agent_transcript.user_turn("run it")],
        params={},
        client=model,
    )
    request = wait_for_approval(run)
    assert request is not None
    agent_approvals.get_registry().resolve(request.id, "allow_once")
    run_to_completion(run)

    assert run.state.status == "done", run.state.error
    tool_turns = [turn for turn in run.state.transcript if turn.role == "tool"]
    assert tool_turns, "the command result must reach the transcript"
    result_events = [event for event in run.state.events if event.type == "tool_result"]
    assert result_events

    for payload in (tool_turns[-1].content, str(result_events[-1].data.get("output", ""))):
        assert "\x00" not in payload, "a raw NUL reached a TEXT/JSON boundary"
        assert "ok" in payload and "done" in payload

    # The sanitiser itself — the layer that survives a future non-JSON sink.
    assert "\x00" not in chat_tools.sanitize_text("ok\x00done")
    assert chat_tools.sanitize_text("ok\x00done") == "ok\ufffddone"
    assert chat_tools.sanitize_text("ok \ud800 end") == "ok \ufffd end"
    # A valid astral character (a real emoji) must survive untouched.
    assert chat_tools.sanitize_text("ok \U0001f600 end") == "ok \U0001f600 end"


def test_rejecting_a_binary_file_is_a_readable_error_not_a_crash(project: Path):
    """The earlier NUL check still refuses binaries with an actionable message."""
    (project / "bin.txt").write_bytes(b"line one\x00line two")
    with pytest.raises(chat_tools.ToolError) as error:
        chat_tools.read_file(project, "bin.txt")
    assert "binary" in str(error.value)


def test_an_undecodable_filename_does_not_abort_a_search(project: Path):
    """A stray file type must not end the whole search."""
    (project / "ok.txt").write_text("needle here", encoding="utf-8")
    (project / "blob.bin").write_bytes(b"\x00\x01\x02needle")
    result = chat_tools.grep_search(project, "needle")
    # The binary file is skipped by the NUL check; the text file still matches.
    assert [hit["path"] for hit in result["matches"]] == ["ok.txt"]


def test_an_absolute_path_inside_the_authorized_folder_works(project: Path):
    """A model names paths absolutely; refusing the *spelling* broke every file tool.

    Measured 2026-11-29, on the packaged build: a conversation whose authorized
    folder was `D:\\aimisi`, asked to look at `D:\\aimisi`, answered
    `list_directory` and got "absolute paths are not allowed" — the same folder the
    user had just authorized, refused because it was spelled with a drive letter.
    The model then apologised and asked the user to move the files, which is what a
    broken capability looks like from the outside.

    The boundary is "inside the authorized folder or not", decided on **resolved**
    paths. An absolute spelling inside the root must be accepted, because otherwise
    every tool is unusable against any path the user names in their own prompt.
    """
    inside = project / "nested"
    inside.mkdir()
    (inside / "note.txt").write_text("inside the folder", encoding="utf-8")

    verdict = chat_tools.path_verdict(project, str(inside / "note.txt"))
    assert verdict["ok"] is True, verdict
    assert verdict["path"] == str((inside / "note.txt").resolve())

    # …and the read actually returns the content.
    result = chat_tools.read_file(project, str(inside / "note.txt"))
    assert result["content"] == "inside the folder"

    # The directory itself (an absolute spelling of the root) is still "is-root".
    assert chat_tools.path_verdict(project, str(project))["reason"] == "is-root"

    # An absolute path **outside** stays refused, and the reason says why: it
    # escapes, it is not merely absolute.
    outside = project.parent / "elsewhere.txt"
    outside.write_text("outside", encoding="utf-8")
    escaped = chat_tools.path_verdict(project, str(outside))
    assert escaped["ok"] is False
    assert escaped["reason"] == "outside-root"


def test_a_rename_to_an_executable_is_graded_like_writing_one(project: Path):
    """`move_path` must grade its **destination**, not a constant `write`.

    Audit M13 (2026-11-29): the preview returned `risk: "write"` for every move, so
    at the `delegate` level `write a.txt` (no prompt) + `move_path a.txt run.bat` (no
    prompt) staged a double-clickable batch file with zero approvals — the exact
    bypass `agent_writes.RISKY_WRITE_SUFFIXES` exists to close for `write_file`.
    The same route plants `.git/hooks/pre-commit`.
    """
    from core import agent_preview

    (project / "a.txt").write_text("harmless", encoding="utf-8")
    plan = agent_preview.describe(
        "move_path", {"source": "a.txt", "destination": "run.bat"}, project
    )
    assert plan["ok"] is True
    assert plan["risk"] == "high", (
        "renaming a text file to .bat must be graded as staging an executable"
    )

    # A plain rename stays ordinary: the grade follows the target's nature.
    plan = agent_preview.describe(
        "move_path", {"source": "a.txt", "destination": "notes.txt"}, project
    )
    assert plan["risk"] == "write"


def test_a_session_grant_without_a_resolved_target_stays_one_call_only(project: Path):
    """A tool whose preview names nothing must not become a name-wide pass.

    Audit M15 (2026-11-29): `approval_scope` was built from `preview["path"]` only,
    so `memory_add_note`, `move_path` and every `mcp__*` call produced `""` — the
    same key for every set of arguments. One "always allow this session" click then
    granted the whole tool: unlimited persistent memory writes (injected into every
    later request) and unlimited moves, while `api/tools.py` advertises those tools
    as approve-every-call.
    """
    from core import agent_approvals, agent_preview

    approvals = agent_approvals.ApprovalRegistry()

    # A memory write resolves no path: the scope must still be non-empty (it falls
    # back to the arguments) so two different notes are two different scopes.
    first = agent_preview.describe(
        "memory_add_note", {"text": "the first note", "scope": "personal"}, project
    )
    second = agent_preview.describe(
        "memory_add_note", {"text": "a completely different note", "scope": "personal"}, project
    )
    first_scope = agent_approvals.approval_scope(first)
    second_scope = agent_approvals.approval_scope(second)
    assert first_scope, "a memory write produced an empty scope"
    assert first_scope != second_scope, (
        "two different memory writes share a scope; one grant would cover both"
    )

    # A preview that resolved nothing at all must NOT be rememberable, and a
    # `allow_session` decision on it degrades to this-call-only.
    request = approvals.register("run_x", "mystery_tool", {}, {})
    assert approvals._rememberable({}) is False
    assert approvals.resolve(request.id, "allow_session") is True
    assert request.decision == "allow_once", (
        "an unresolvable call was granted a session-wide pass"
    )


def test_cancelling_a_run_reaches_the_running_command(project: Path):
    """Stop must kill the process, not merely stop waiting for it.

    Audit M14 (2026-11-29): `run_command` polls a `cancel` flag and kills the tree
    when it trips, but the only production caller never passed one. Pressing Stop
    marked the run cancelled while the command kept running (up to its 300 s
    timeout), still writing files. The existing tests call `run_command` directly
    with the flag, so they stayed green through it.

    This asserts the **wiring**: the flag handed to `agent_tools.run` is the same
    object the command handler polls. Spying on the handler is the only way to see
    the difference — a real kill test would take seconds and be flaky under load.
    """
    from core import agent_commands

    seen: dict[str, object] = {}
    original = agent_commands.run_command

    def spy(
        root,
        argv,
        timeout_seconds=None,
        cwd=None,
        cancel=None,
        *,
        deadline=None,
        confined=True,
        program_confined=None,
    ):
        seen["cancel"] = cancel
        seen["deadline"] = deadline
        seen["program_confined"] = program_confined
        return {"exit_code": 0, "stdout": "", "stderr": "", "cancelled": False}

    agent_commands.run_command = spy  # type: ignore[assignment]
    try:
        flag = object()
        agent_tools.run(
            "run_command",
            {"argv": [sys.executable, "-c", "print(1)"]},
            project,
            "request",
            cancel=flag,
        )
    finally:
        agent_commands.run_command = original  # type: ignore[assignment]

    assert seen["cancel"] is flag, (
        "the cancel flag never reached run_command; Stop would leave the process "
        "running until its own timeout"
    )

def test_mixed_separator_unc_is_refused_before_touching_the_filesystem(project: Path):
    r"""A mixed-separator share spelling must be rejected by the **string** check.

    Audit M7 (2026-11-29): `resolve_inside` only tested the two canonical prefixes
    (`\\host\share` and `//host/share`), so a mixed spelling such as
    `/\host\share\x` reached `Path.resolve()`. On Windows that call normalises the
    value into a real UNC path, which means the OS may already have been asked to
    interpret a network location — refusing afterwards is too late, because
    resolving an SMB path can itself trigger an outbound connection. The read tools
    need no approval, so the boundary has to hold at the string level.
    """
    for spelling in (
        "/" + chr(92) + "server" + chr(92) + "share" + chr(92) + "x",
        chr(92) + "/server/share/x",
        "//server/share/x",
        chr(92) * 2 + "server" + chr(92) + "share" + chr(92) + "x",
    ):
        with pytest.raises(chat_tools.ToolError, match="UNC"):
            chat_tools.resolve_inside(project, spelling)
        verdict = chat_tools.path_verdict(project, spelling)
        assert verdict["ok"] is False
        assert verdict["reason"] == "unc-path", (spelling, verdict)


def test_a_persisting_run_writes_both_sides_of_every_turn(project: Path):
    """A run that persists must leave the same turns on disk that the model saw.

    The loop's transcript used to be memory-only: when the run ended, everything it
    did disappeared with it. The event log is not a substitute — it is trimmed at
    `MAX_RUN_EVENTS` and dies with the process.

    Two failures this pins, and they are different bugs:
    - nothing is written at all (the run is invisible after it ends), and
    - the model's view and the database drift (a turn the model saw but the user
      cannot, or the reverse). Writing both from one call site (`RunState.record`)
      is what makes the second impossible; this test checks the observable result.

    `persist=False` must stay the default — the unit suite drives this loop with
    throwaway conversation ids, and writing from there would target a row that does
    not exist (`test_a_non_persisting_run_writes_nothing` below).
    """
    model = FakeModel([reply(calls=[call("read_file", {"path": "data.txt"})]), reply("done")])

    # Create the row the run will append to. The store owns id generation, so the
    # id comes back rather than being chosen here.
    conversation = chat_store.create_conversation(title="persist probe")["id"]

    run = agent_registry.start_run(
        conversation_id=conversation,
        instance_id="instance:stub",
        root=str(project),
        transcript=[agent_transcript.Turn(role="user", content="read data.txt")],
        params={},
        client=model,
        permission_level="auto",
        persist=True,
    )
    run_to_completion(run)
    assert run.state.status in ("done",), run.state.error

    stored = chat_store.get_conversation(conversation)
    messages = stored["messages"]
    roles = [row["role"] for row in messages]
    # One assistant turn that asked for a tool, one tool result, one final answer.
    assert "assistant" in roles, roles
    assert "tool" in roles, roles

    # The assistant content the model produced is on disk verbatim.
    assistant_rows = [row for row in messages if row["role"] == "assistant"]
    assert any(row["content"] for row in assistant_rows), "assistant row has no content"
    # And the tool row is tied to its call, which is what lets the UI pair them.
    tool_rows = [row for row in messages if row["role"] == "tool"]
    assert all(row.get("tool_call_id") for row in tool_rows), tool_rows


def test_a_non_persisting_run_writes_nothing(project: Path):
    """The default must not touch `chats.db`.

    The loop is exercised by dozens of tests and by e2e scripts with synthetic
    conversation ids. If `persist` defaulted to on, those runs would either fail on
    a missing row (noise in every suite) or — far worse — append rows to a real
    user's conversation whose id happened to be passed in.

    Asserted directly on the store rather than on a flag, because the flag being
    False while something else writes would still be a defect.
    """
    conversation = chat_store.create_conversation(title="no persist probe")["id"]
    before = len(chat_store.get_conversation(conversation)["messages"])

    model = FakeModel([reply("hello")])
    run = agent_registry.start_run(
        conversation_id=conversation,
        instance_id="instance:stub",
        root=str(project),
        transcript=[agent_transcript.Turn(role="user", content="hi")],
        params={},
        client=model,
        permission_level="auto",
        # persist omitted on purpose: this is the default every test relies on.
    )
    run_to_completion(run)

    after = len(chat_store.get_conversation(conversation)["messages"])
    assert after == before, (
        "a run without `persist` wrote to chats.db; the default must be off so "
        "tests and e2e scripts cannot append to a real conversation"
    )


def test_a_plan_becomes_a_run_level_contract():
    """`plan_write` must land on the run, not just in a transcript row.

    Plan mode exists because "the agent did seven things I did not ask for" is a real
    failure: the loop acted as it thought, with no artifact a human could approve
    first. A plan is that artifact — and it is a **contract**, so it has to live on
    the run where the event stream, a reconnecting client, and a resumed run can all
    read it.

    Keeping it only inside the tool result would mean every consumer parses JSON out
    of a transcript row to render a plan card, and a reconnect would have to replay
    the transcript to find it.

    The validation rules are asserted too, because a plan the loop cannot honour is
    worse than no plan: an empty step or a 41st step is refused at the boundary.
    """
    from core import agent_state, agent_tools

    # Valid plans normalise and start fully pending.
    result = agent_tools.run(
        "plan_write",
        {"goal": "整理仓库", "steps": ["读目录结构", "列出重复文件", "给出建议"]},
        "",
        permission_level="auto",
    )
    assert result["total_steps"] == 3
    assert result["status"] == "pending_approval"

    state = agent_state.RunState(
        id="run_t",
        conversation_id="c",
        root="",
        params={},
        instance_id="i",
    )
    state.set_plan(goal=result["goal"], steps=result["steps"])
    snapshot = state.plan_snapshot()
    assert snapshot == {
        "goal": "整理仓库",
        "steps": ["读目录结构", "列出重复文件", "给出建议"],
        "status": ["pending", "pending", "pending"],
        "done": 0,
        "total": 3,
    }

    # Advancing is idempotent and bounded: retrying a tool must not error, and an
    # out-of-range index must not silently extend the plan.
    assert state.mark_step_done(0) is True
    assert state.mark_step_done(0) is True, "marking the same step twice must be a no-op"
    assert state.mark_step_done(9) is False
    assert state.plan_snapshot()["done"] == 1

    # No plan ⇒ None, so the UI renders nothing rather than an empty card.
    assert agent_state.RunState(
        id="run_u", conversation_id="c", root="", params={}, instance_id="i"
    ).plan_snapshot() is None

    # Boundary refusals.
    for bad in (
        {},
        {"steps": []},
        {"steps": ["ok", "  "]},
        {"steps": ["x"] * 41},
        {"steps": ["y" * 401]},
    ):
        with pytest.raises(agent_tools.AgentToolError):
            agent_tools.run("plan_write", bad, "", permission_level="auto")


def test_a_second_run_on_the_same_conversation_is_refused():
    """One conversation, one run.

    Without this guard, two sends while a run is in flight start two loops against
    the same conversation: both append turns to the same rows, both stream deltas
    into the same page state, and the single stop button cancels only one of them —
    the user sees interleaved text and a transcript that cannot be reconstructed.

    Found by the P5 audit (2026-12-06): the UI's send guard tests the **chat
    stream's** `streaming` flag, not `activeRunId`, so a second send during a project
    run really did reach `POST /api/agent/runs`.

    Refused rather than queued: the caller asked to start a run, and silently
    serialising it behind an existing one would make the second send appear to do
    nothing for up to fifteen minutes.
    """
    from core import agent_registry

    conversation = "chat_" + uuid.uuid4().hex[:12]

    class HangingClient:
        def complete(self, _history: list[dict], _params: dict) -> dict:
            time.sleep(0.02)
            return {"content": "still here", "reasoning": "", "tool_calls": []}

    first = agent_registry.start_run(
        conversation_id=conversation,
        instance_id="i",
        root=str(Path(ROOT)),
        transcript=[agent_transcript.user_turn("one")],
        params={},
        client=HangingClient(),
    )
    try:
        with pytest.raises(agent_progress.AgentLoopError, match="already has a run"):
            agent_registry.start_run(
                conversation_id=conversation,
                instance_id="i",
                root=str(Path(ROOT)),
                transcript=[agent_transcript.user_turn("two")],
                params={},
                client=HangingClient(),
            )
    finally:
        first.cancel()
        run_to_completion(first)

    # Once finished, the conversation is free again — the guard is "in flight", not
    # "ever used". A permanent block would make a conversation unusable after its
    # first Agent run.
    again = agent_registry.start_run(
        conversation_id=conversation,
        instance_id="i",
        root=str(Path(ROOT)),
        transcript=[],
        params={},
        client=FakeModel([reply("ok")]),
    )
    run_to_completion(again)
    assert again.state.status == "done"


def test_a_4xx_hidden_inside_a_turn_error_is_still_not_retried():
    """The retry classifier has to unwrap `TurnError` to see the status.

    `request_reply` wraps every failure in a `TurnError` so the loop has one
    exception type to report — which also hid the HTTP status. `chat_collect` raises
    `HTTPException(502)` upstream and the wrapper turned it into an opaque string, so
    "4xx does not retry" was **dead code**: every failure looked retryable and a bad
    request really would be sent three times.

    Asserted through the real wrap (`raise ... from error`), not a hand-built object:
    a test that constructs the chain itself would pass even if production stopped
    chaining.
    """
    from core import agent_turn
    from starlette.exceptions import HTTPException as StarletteHTTPException

    def make(error: BaseException) -> agent_turn.TurnError:
        try:
            raise agent_turn.TurnError("model request failed") from error
        except agent_turn.TurnError as wrapped:
            return wrapped

    assert agent_turn._is_retryable(make(StarletteHTTPException(400, "bad"))) is False
    assert agent_turn._is_retryable(make(StarletteHTTPException(404, "missing"))) is False
    assert agent_turn._is_retryable(make(StarletteHTTPException(503, "busy"))) is True
    # A TurnError with no cause stays retryable: that is an unknown transport fault.
    assert agent_turn._is_retryable(agent_turn.TurnError("no cause")) is True


def test_context_overflow_and_4xx_are_not_retried_even_as_opaque_text(monkeypatch):
    """Audit G7: an upstream 400/context overflow must never be retried 3 times.

    ctx-fit preserves the upstream 4xx status on the HTTPException cause, which the
    existing status check already treats as non-retryable. As a second line of
    defense, an error whose text names the llama.cpp context-overflow code (even
    without a status code attached) must also fail fast.
    """
    from core import agent_turn
    from starlette.exceptions import HTTPException as StarletteHTTPException

    def make(error: BaseException) -> agent_turn.TurnError:
        try:
            raise agent_turn.TurnError("model request failed") from error
        except agent_turn.TurnError as wrapped:
            return wrapped

    assert agent_turn._is_retryable(
        make(RuntimeError("exceed_context_size_error: prompt exceeds context"))
    ) is False
    assert agent_turn._is_retryable(
        make(RuntimeError("the request exceeds the available context size"))
    ) is False
    # The opaque wrapper message itself is inspected too.
    assert agent_turn._is_retryable(
        agent_turn.TurnError("llama-server returned 400: exceed_context_size_error")
    ) is False
    # 5xx remains retryable.
    assert agent_turn._is_retryable(make(StarletteHTTPException(502, "bad gateway"))) is True

    # Through the retry driver: a 400 / overflow raises on the first attempt with
    # no retry event and no sleep.
    calls: list[int] = []
    retries: list[int] = []

    def fail(*_args, **_kwargs):
        calls.append(1)
        raise make(StarletteHTTPException(400, "exceed_context_size_error"))

    monkeypatch.setattr(agent_turn, "request_reply", fail)
    monkeypatch.setattr(
        agent_turn,
        "time",
        SimpleNamespace(sleep=lambda _seconds: retries.append(1)),
    )
    with pytest.raises(agent_turn.TurnError):
        agent_turn.request_reply_with_retry(
            "inst", [], {}, "", on_retry=lambda *_a, **_k: retries.append(1)
        )
    assert len(calls) == 1
    assert retries == []


def test_a_live_run_appears_in_the_listing_without_its_event_log():
    """The listing route is what makes a run survivable across a page reload.

    The loop runs in a backend worker thread, so reloading the page does not stop it —
    it keeps spending the model's time and the run's 900 s budget. Without a way to
    *find* it, the UI showed nothing running and offered no way to stop it. The P5
    audit (2026-12-06) called this the largest capability gap between the native loop
    and the pi integration it replaces.

    Two properties, and the second makes the route usable rather than merely present:
    a live run appears, and the summary does **not** carry the event log —
    `as_snapshot` returns up to 400 events per run, so listing with that shape would
    ship megabytes to answer "is anything running?".
    """
    from core import agent_registry

    conversation = "chat_" + uuid.uuid4().hex[:12]

    class HangingClient:
        def complete(self, _history: list[dict], _params: dict) -> dict:
            time.sleep(0.02)
            return {"content": "working", "reasoning": "", "tool_calls": []}

    run = agent_registry.start_run(
        conversation_id=conversation,
        instance_id="i",
        root=str(Path(ROOT)),
        transcript=[agent_transcript.user_turn("go")],
        params={},
        client=HangingClient(),
        permission_level="auto",
    )
    try:
        summary = run.state.summary()
        assert summary["conversation_id"] == conversation
        assert summary["status"] == "running"
        assert "events" not in summary, (
            "the summary carries the event log; a handful of runs would ship megabytes"
        )
        assert "last_seq" in summary, (
            "without the newest sequence number a reconnecting client cannot resume "
            "`followRun` without replaying everything"
        )
    finally:
        run.cancel()
        run_to_completion(run)

    # A finished run is not attached to: the listing's default filter is
    # `active_only`, and history is read from `chats.db` instead.
    assert run.finished()
    assert run.state.summary()["status"] != "running"


def test_the_run_summary_does_not_deadlock_on_its_own_lock():
    """`summary()` must not take `self.lock` twice.

    `self.lock` is a plain `threading.Lock`, not an RLock. The first version of
    `summary()` called `plan_snapshot()`, which acquires it again — a guaranteed
    deadlock the moment a run had a plan, and a silent one: the request hangs with no
    error and only a timeout eventually fires.

    Run in a thread with a join timeout so a regression fails instead of hanging the
    suite.
    """
    import threading

    from core import agent_state

    state = agent_state.RunState(
        id="run_deadlock", conversation_id="c", root="", params={}, instance_id="i"
    )
    state.set_plan(goal="g", steps=["a", "b"])

    result: list[dict] = []
    worker = threading.Thread(target=lambda: result.append(state.summary()), daemon=True)
    worker.start()
    worker.join(2.0)
    assert not worker.is_alive(), (
        "summary() deadlocked on its own lock; a run with a plan would hang every "
        "listing request"
    )
    assert result and result[0]["plan"]["total"] == 2



def test_the_run_route_accepts_only_a_running_local_instance():
    """2026-12-07 产品收窄：多引擎通道移除，Agent 运行只接受本机实例。

    这替换了此前两条测试（`EngineTarget` 形状、route 接受 `engine_id`），
    它们断言的能力已经不存在。**反向**断言是必要的：如果只是删掉旧测试，一个
    仍然接受 `engine_id` 的 route 也能全绿，而那条分支背后的注册表已经不存在
    ——运行会在第一次请求时以 404 或 KeyError 收场。

    同时断言 llama.cpp 那条路径仍在：删测试时最容易连带删掉"实例仍然可用"的
    证据，而那是现在唯一的模型来源。
    """
    source = (BACKEND_DIR / "api" / "agent.py").read_text(encoding="utf-8")
    # Assert on the *code*, not on the word: the module docstring still explains
    # what was removed (and must, or the next reader re-proposes it), so a plain
    # `"engine_id" not in source` would fail on a correct file.
    assert 'body.get("engine_id")' not in source, (
        "the run route still reads engine_id; the engine registry is gone, so that "
        "branch can only fail at runtime"
    )
    assert "chat_proxy.EngineTarget(" not in source, (
        "the route still adapts an engine to the proxy's instance shape"
    )
    # The surviving path must be explicit, not merely "not deleted".
    assert "instance_id is required" in source
    assert "get_instance(instance_id)" in source
    assert "the instance is not running" in source


def test_a_dead_model_service_produces_an_actionable_message():
    """`[Errno 10061]` is not something a user can act on.

    The P5 audit (2026-12-06) contrasted pi's crashed-process reporting
    (`restart_count`, stderr tail) with the native loop, which surfaced whatever
    `httpx` said. A connection refused after three retries means "your llama-server
    exited", but the raw socket error names neither the cause nor the next step.

    Both directions are asserted: a connection failure gets the hint, and an HTTP
    error keeps its own message — relabelling a 400 as "the service stopped
    responding" would send the user to check a process that is running fine.
    """
    import httpx
    from core import agent_turn

    for dead in (
        httpx.ConnectError("refused"),
        httpx.ConnectTimeout("timed out"),
        httpx.ReadError("pipe closed"),
        ConnectionRefusedError("10061"),
    ):
        hint = agent_turn._unavailable_hint(dead)
        assert "stopped responding" in hint, dead
        assert "saved" in hint, (
            "the message must say the conversation is not lost; otherwise the user "
            "assumes the whole run has to be redone"
        )

    # An HTTP status error is NOT a connection failure: the service answered.
    request = httpx.Request("POST", "http://127.0.0.1:8080/v1/chat/completions")
    response = httpx.Response(400, request=request)
    status_error = httpx.HTTPStatusError("bad request", request=request, response=response)
    assert agent_turn._unavailable_hint(status_error) == "", (
        "a 400 was relabelled as a dead service; the user would go check a process "
        "that is running correctly"
    )


def test_plan_write_needs_no_authorized_folder():
    """Planning is read-only, so it must be declared without a root.

    `ROOTLESS_TOOLS` decides what a root-less conversation may declare. A plan is
    exactly what read-only exploration produces, so leaving it out would remove the
    one structuring tool precisely when the run is least structured.
    """
    from core import agent_tools

    assert "plan_write" in agent_tools.ROOTLESS_TOOLS
    assert agent_tools.RISK_LEVELS["plan_write"] == "normal"
    # And it is executable with an empty root, not merely listed.
    out = agent_tools.run(
        "plan_write", {"steps": ["a"]}, "", permission_level="auto"
    )
    assert out["total_steps"] == 1


def test_transient_failures_retry_and_structural_ones_do_not():
    """Retrying the wrong thing is worse than not retrying.

    A llama-server that is still loading a model, or a dropped connection, recovers on
    a second attempt. A **4xx** — wrong model, malformed payload — does not: retrying
    it burns the run's 900 s budget and turns one readable error into three.

    Both directions are asserted, because a guard that retried everything would pass a
    one-sided test while making every bad request three times slower.
    """
    from core import agent_turn
    from starlette.exceptions import HTTPException as StarletteHTTPException

    # 4xx: not retryable.
    assert agent_turn._is_retryable(StarletteHTTPException(400, "bad payload")) is False
    assert agent_turn._is_retryable(StarletteHTTPException(404, "no such model")) is False
    assert agent_turn._is_retryable(StarletteHTTPException(422, "nope")) is False
    # 5xx: retryable — a server that was warming up.
    assert agent_turn._is_retryable(StarletteHTTPException(502, "upstream")) is True
    assert agent_turn._is_retryable(StarletteHTTPException(503, "busy")) is True
    # Unknown exceptions (connection errors) are transient by nature.
    assert agent_turn._is_retryable(ConnectionResetError("pipe closed")) is True

    # The wrapper actually retries, and stops at the cap.
    calls: list[int] = []

    def flaky(*_args: object, **_kwargs: object) -> dict:
        calls.append(1)
        raise StarletteHTTPException(503, "busy")

    original = agent_turn.request_reply
    agent_turn.request_reply = flaky  # type: ignore[assignment]
    delays: list[float] = []
    original_sleep = agent_turn.time.sleep
    agent_turn.time.sleep = lambda seconds: delays.append(seconds)  # type: ignore[assignment]
    try:
        with pytest.raises(StarletteHTTPException):
            agent_turn.request_reply_with_retry("i", [], {}, on_retry=lambda *_a: None)
    finally:
        agent_turn.request_reply = original  # type: ignore[assignment]
        agent_turn.time.sleep = original_sleep  # type: ignore[assignment]

    assert len(calls) == agent_turn.MAX_TURN_ATTEMPTS, (
        f"expected {agent_turn.MAX_TURN_ATTEMPTS} attempts, got {len(calls)}"
    )
    # Backoff happened between attempts (not before the first, not after the last).
    assert len(delays) == agent_turn.MAX_TURN_ATTEMPTS - 1


def test_an_injected_client_is_never_retried():
    """The stub-client seam must stay single-attempt.

    Dozens of tests raise deterministically from a stub to prove a failure path.
    Retrying those would sleep through the real backoff and then fail anyway — every
    such test slower, asserting nothing new.
    """
    from core import agent_turn

    class Boom:
        def __init__(self) -> None:
            self.calls = 0

        def complete(self, _history: list[dict], _params: dict) -> dict:
            self.calls += 1
            raise RuntimeError("stub failure")

    client = Boom()
    with pytest.raises(RuntimeError):
        agent_turn.request_reply_with_retry("i", [], {}, client=client)
    assert client.calls == 1, (
        "the retry wrapper retried the injected client; that makes every failure test "
        "wait through the backoff for no new information"
    )


def test_the_agent_turn_fits_the_payload_to_the_context_window():
    """The loop must trim before it sends, not after the model rejects.

    Before this, `agent_turn.request_reply` called `chat_collect.collect_reply`
    directly, so a long run grew the request without bound: 24 turns of tool output,
    each up to `tool_output_max_chars`, is megabytes of prompt. The chat proxy has
    always trimmed (`chat_proxy.fit_payload_to_context`); the agent path simply never
    called it.

    Asserted on the call site, not on the helper: a unit test of
    `fit_payload_to_context` passes whether or not the agent loop invokes it, which
    is exactly how the omission survived.
    """
    source = (BACKEND_DIR / "core" / "agent_turn.py").read_text(encoding="utf-8")
    assert "fit_payload_to_context" in source, (
        "the agent turn no longer fits the payload; a long run will grow until the "
        "model rejects it"
    )
    # It has to run **before** the collect call, or the trimmed payload never leaves.
    fit_at = source.index("await chat_proxy.fit_payload_to_context")
    collect_at = source.index("await chat_collect.collect_reply")
    assert fit_at < collect_at, (
        "the payload is fitted after it was already collected; the trimming has no effect"
    )
    # And a failure there must not kill the run: trimming is an optimisation.
    region = source[fit_at:collect_at]
    assert "except Exception" in region, (
        "a failure inside the fitter propagates; a run should not die because the "
        "context estimator hiccuped"
    )
    # ...but it must surface as a readable TurnError instead of sending an
    # unfitted (possibly over-window) payload to the model.
    assert "sending as-is" not in source, (
        "fit failures must not fall back to sending the payload as-is"
    )
    assert "raise TurnError" in region, (
        "a fit failure has to become a readable TurnError before collect_reply"
    )


def test_streamed_text_is_published_as_it_arrives():
    """The loop must emit `assistant_delta` while generating, not only the final message.

    This is the precondition for moving the chat page onto this loop at all. The
    browser path parses SSE and renders token by token; the agent loop used to
    publish one complete `assistant_message` per turn. Swapping the two without
    deltas would replace streaming with "stall, then the whole answer appears" — a
    visible regression, so the deltas came first.

    Two properties are asserted, and both matter:
    - the fragments arrive **in order** and reassemble into the final content (a
      renderer appends them, so order is the whole contract), and
    - a caller that passes no callback is unaffected, because every existing
      consumer of `collect_reply` relies on the return value alone.
    """
    import asyncio

    from core import chat_collect

    class FakeResponse:
        status_code = 200

        def __init__(self, lines):
            self._lines = lines

        async def aread(self):
            return b""

        async def aiter_lines(self):
            for line in self._lines:
                yield line

        async def aclose(self):
            pass

    class FakeClient:
        async def aclose(self):
            pass

    async def fake_open(inst, body):
        return FakeClient(), FakeResponse(
            [
                'data: {"choices":[{"delta":{"content":"你"}}]}',
                'data: {"choices":[{"delta":{"content":"好"}}]}',
                'data: {"choices":[{"delta":{"reasoning_content":"想"}}]}',
                'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}',
                "data: [DONE]",
            ]
        )

    original = chat_collect.chat_proxy.open_chat_upstream
    chat_collect.chat_proxy.open_chat_upstream = fake_open
    try:
        seen: list[tuple[str, str]] = []
        out = asyncio.run(
            chat_collect.collect_reply(
                object(),
                {"messages": []},
                on_delta=lambda kind, text: seen.append((kind, text)),
            )
        )
        assert seen == [("content", "你"), ("content", "好"), ("reasoning", "想")], seen
        # Reassembly must equal what the caller without a callback gets, or the
        # streamed view and the stored row would disagree.
        assert out["content"] == "你好"
        assert out["reasoning"] == "想"

        plain = asyncio.run(chat_collect.collect_reply(object(), {"messages": []}))
        assert plain["content"] == out["content"], (
            "passing a delta callback changed the final result"
        )
    finally:
        chat_collect.chat_proxy.open_chat_upstream = original

    # And the loop must actually wire it: a callback that exists but is never passed
    # would leave the delta test above passing while the product still stalls.
    progress = (BACKEND_DIR / "core" / "agent_progress.py").read_text(encoding="utf-8")
    assert 'emit("assistant_delta"' in progress, (
        "the loop never emits assistant_delta; a consumer would see no text until "
        "the turn completes"
    )
    assert "on_delta=on_delta" in progress, (
        "the loop builds a callback but does not pass it to request_reply"
    )


def test_the_loop_passes_the_keyword_request_reply_actually_accepts():
    """`include_tool_packs` vs `include_packs` — a mismatch that hid behind the test seam.

    `agent_progress` called `request_reply(..., include_tool_packs=...)` while the
    function's parameter is named `include_packs`. Python raises `TypeError` on the
    call, so **the server-side loop could never complete a real turn** — every
    attempt failed with "internal error: request_reply() got an unexpected keyword
    argument".

    It survived because every existing test injects `client=`, and... no: the
    keyword is resolved at call time regardless of the client. The reason it went
    unnoticed is that the loop has **no UI caller**, so nobody exercised it outside
    these tests, and the tests that do run with a stub client were written before
    the pack binding was added. This gate reads the signature and compares it to the
    call site, so a future rename cannot silently break the real path again.
    """
    import inspect

    from core import agent_turn

    accepted = set(inspect.signature(agent_turn.request_reply).parameters)
    for name in ("include_packs", "mcp_server_ids", "on_delta"):
        assert name in accepted, f"request_reply lost the `{name}` parameter"

    progress = (BACKEND_DIR / "core" / "agent_progress.py").read_text(encoding="utf-8")
    # The loop now goes through the retry wrapper, which forwards `**kwargs` to
    # `request_reply`. The keyword check therefore has to follow the same path: find
    # the wrapper's call site in the loop and validate its keywords against the inner
    # signature (which the wrapper passes through verbatim).
    call_at = progress.index("agent_turn.request_reply_with_retry(")
    call_block = progress[call_at : progress.index(")", call_at)]
    import re

    passed = set(re.findall(r"(\w+)\s*=", call_block))
    unknown = passed - accepted - {"self"}
    assert not unknown, (
        "agent_progress passes keyword arguments request_reply does not accept: "
        + ", ".join(sorted(unknown))
    )
    # And the wrapper must exist and forward to the real function — a wrapper with a
    # typo inside would make the keyword check above pass while nothing ran.
    wrapper_source = inspect.getsource(agent_turn.request_reply_with_retry)
    assert "request_reply(*args, **kwargs)" in wrapper_source, (
        "the retry wrapper does not forward to request_reply; the loop would call "
        "nothing"
    )


# ---------------------------------------------------------------------------
# Usage reaches the persisted stats
# ---------------------------------------------------------------------------


def test_an_agent_run_records_usage_on_the_assistant_turn(project: Path):
    """`usage_stats.summarize` reads `messages.stats_json`; the loop used to drop it.

    The keys are the ones the summariser reads (`prompt_tokens` /
    `completion_tokens` / `total_tokens`, plus `predicted_per_second` when timings
    exist), so a run's tokens were invisible on the usage page while the identical
    request counted for chat.
    """
    from core import agent_progress, agent_state

    recorded: list[dict] = []

    class _RecordingState(agent_state.RunState):
        def record(self, *turns, role: str, content: str, **kwargs):  # noqa: ANN001
            recorded.append({"role": role, "stats": kwargs.get("stats")})
            return super().record(*turns, role=role, content=content, **kwargs)

    model_reply = reply(content="hi")
    model_reply["usage"] = {
        "prompt_tokens": 11,
        "completion_tokens": 7,
        "total_tokens": 18,
        "predicted_per_second": 42.5,
    }

    state = _RecordingState(
        id="run-usage",
        conversation_id="c",
        instance_id="i",
        root=str(project),
        transcript=[agent_transcript.user_turn("hi")],
        params={},
    )
    agent_progress.RunProgress(state, FakeModel([model_reply])).take_turn()

    assistant_rows = [row for row in recorded if row["role"] == "assistant"]
    assert assistant_rows, "the assistant turn was never recorded"
    assert assistant_rows[0]["stats"] == {
        "prompt_tokens": 11,
        "completion_tokens": 7,
        "total_tokens": 18,
        "predicted_per_second": 42.5,
    }


def test_request_reply_forwards_the_usage_it_was_given(monkeypatch):
    """`chat_collect` already measures usage; `request_reply` used to drop it."""
    from core import agent_turn, chat_proxy

    monkeypatch.setattr(chat_proxy, "normalize_chat_payload", lambda body: body)

    async def fake_collect(instance, validated, on_delta=None):  # noqa: ANN001
        return {
            "content": "x",
            "reasoning": "",
            "tool_calls": [],
            "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
            "finish_reason": "stop",
        }

    monkeypatch.setattr(agent_turn, "_collect_within_context", fake_collect)

    out = agent_turn.request_reply(
        "ignored",
        [agent_transcript.user_turn("hi")],
        {},
        instance=object(),
    )

    assert out["usage"] == {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}


def test_run_state_summary_and_snapshot_expose_the_message_boundary_only():
    run_id = "run_resumable_state"
    for status, boundary in (
        ("failed", None),
        ("failed", 7),
        ("done", 7),
        ("running", 7),
    ):
        state = agent_state.RunState(
            id=run_id,
            conversation_id="conv_resume_flag",
            instance_id="inst",
            root="",
            transcript=[],
            params={},
            status=status,
            last_message_id=boundary,
        )
        summary = state.summary()
        snapshot = state.as_snapshot()
        assert summary["last_message_id"] == boundary
        assert snapshot["last_message_id"] == boundary
        # `/resume` also validates the transcript; state alone cannot claim it.
        assert "resumable" not in summary
        assert "resumable" not in snapshot


def test_tool_pack_run_policy_refuses_without_grant_and_honours_allowlist(monkeypatch):
    from core import agent_batch, tools_dir

    index = {
        "tool_somepack": {"id": "somepack", "name": "Some"},
        "tool_other": {"id": "other", "name": "Other"},
    }
    monkeypatch.setattr(tools_dir, "_build_index", lambda: index)
    state = agent_state.RunState(
        id="run_pack_policy",
        conversation_id="conv_pack_policy",
        instance_id="inst",
        root="",
        transcript=[],
        params={},
        enabled_tools=None,
    )
    # Rootless built-in defaults no longer imply free access to tool-dir packs.
    assert agent_batch._tool_policy_refusal(state, "tool_somepack")
    assert agent_batch._tool_policy_refusal(state, "tool_other")

    state.include_tool_packs = True
    assert agent_batch._tool_policy_refusal(state, "tool_somepack") is None

    state.enabled_tool_packs = ["somepack"]
    assert agent_batch._tool_policy_refusal(state, "tool_somepack") is None
    assert agent_batch._tool_policy_refusal(state, "tool_other")

    state.enabled_tool_packs = ["tool_other"]
    assert agent_batch._tool_policy_refusal(state, "tool_other") is None
    assert agent_batch._tool_policy_refusal(state, "tool_somepack")

    state.enabled_tool_packs = []
    assert agent_batch._tool_policy_refusal(state, "tool_somepack")
    assert agent_batch._tool_policy_refusal(state, "tool_other")

    state.enabled_tool_packs = ["somepack"]
    assert agent_batch._tool_policy_refusal(state, "tool_unknown")

    # An explicit empty `enabled_tools` selection still forbids every tool.
    state.enabled_tool_packs = None
    state.enabled_tools = []
    assert agent_batch._tool_policy_refusal(state, "tool_somepack")


def test_tool_pack_dispatch_requires_run_grant_and_forwards_allowlist(monkeypatch):
    from core import tools_dir

    calls: list[tuple[Any, ...]] = []

    def fake_execute(name, timeout_seconds=None, *, bound_pack_ids=None):
        calls.append((name, timeout_seconds, bound_pack_ids))
        return {"ok": True, "tool": name}

    monkeypatch.setattr(tools_dir, "execute_pack_tool", fake_execute)
    with pytest.raises(agent_tools.AgentToolError, match="not enabled for this run"):
        agent_tools.run("tool_somepack", {}, "")
    assert calls == []

    result = agent_tools.run(
        "tool_somepack",
        {},
        "",
        include_tool_packs=True,
        bound_tool_pack_ids=["somepack"],
    )
    assert result["ok"] is True
    assert calls == [("tool_somepack", None, ["somepack"])]

    agent_tools.run(
        "tool_somepack",
        {},
        "",
        include_tool_packs=True,
        bound_tool_pack_ids=[],
    )
    assert calls[-1] == ("tool_somepack", None, [])

    with pytest.raises(agent_tools.AgentToolError, match="not enabled for this run"):
        agent_tools.run(
            "tool_somepack",
            {},
            "",
            include_tool_packs=False,
            bound_tool_pack_ids=["somepack"],
        )


def test_execute_pack_tool_enforces_bound_pack_ids(monkeypatch):
    from core import tools_dir

    pack = {"id": "somepack", "name": "Some", "command": "python", "args": [], "env": {}}
    monkeypatch.setattr(tools_dir, "_build_index", lambda: {"tool_somepack": pack})
    with pytest.raises(tools_dir.ToolPackError, match="not enabled for this run"):
        tools_dir.execute_pack_tool("tool_somepack", bound_pack_ids=[])
    with pytest.raises(tools_dir.ToolPackError, match="not enabled for this run"):
        tools_dir.execute_pack_tool("tool_somepack", bound_pack_ids=["other"])


def test_tool_declarations_filter_packs_to_run_allowlist(monkeypatch):
    from core import agent_turn, tools_dir

    packs = [
        {"id": "p1", "name": "Alpha", "description": "first"},
        {"id": "p2", "name": "Beta", "description": "second"},
    ]
    monkeypatch.setattr(tools_dir, "_enabled_packs", lambda: packs)

    selected = agent_declarations.tool_declarations(
        include_packs=True, enabled_tool_packs=["p1"]
    )
    selected_names = {item["function"]["name"] for item in selected}
    assert "tool_Alpha" in selected_names
    assert "tool_Beta" not in selected_names

    all_packs = agent_declarations.tool_declarations(include_packs=True)
    assert {"tool_Alpha", "tool_Beta"} <= {
        item["function"]["name"] for item in all_packs
    }
    none_selected = agent_declarations.tool_declarations(
        include_packs=True, enabled_tool_packs=[]
    )
    assert not any(
        item["function"]["name"].startswith("tool_") for item in none_selected
    )

    body = agent_turn.request_body(
        [agent_transcript.user_turn("hi")],
        {},
        include_packs=True,
        enabled_tool_packs=["p2"],
    )
    body_names = {item["function"]["name"] for item in body.get("tools", [])}
    assert "tool_Beta" in body_names
    assert "tool_Alpha" not in body_names
