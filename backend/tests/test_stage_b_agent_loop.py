"""Stage B B1: tool defaults, rootless gating, batch pre-registration and streak break.

Pins the shared contract in `.workbuddy/stage-b-contracts.md` §2.1-§2.2 without a
live model. Uses the same `FakeModel` / registry patterns as `test_agent_tools.py`.
"""
from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Any

import pytest
from core import (
    agent_approvals,
    agent_batch,
    agent_declarations,
    agent_preview,
    agent_progress,
    agent_registry,
    agent_state,
    agent_tools,
    agent_transcript,
    agent_turn,
    agent_writes,
    chat_store,
    mcp_tools,
)

EXPECTED_ROOT_REQUIRED = {
    "read_file",
    "file_glob_search",
    "grep_search",
    "list_directory",
    "get_file_info",
    "write_file",
    "edit_file",
    "create_directory",
    "move_path",
    "run_command",
    "kb_manage",
}
EXPECTED_CORE_DEFAULT = [
    "read_file",
    "grep_search",
    "file_glob_search",
    "list_directory",
    "write_file",
    "edit_file",
    "run_command",
]
KB_READ_DEFAULT = ["kb_list", "kb_search", "kb_read"]
WEB_DEFAULT = ["web_search", "web_fetch"]


@pytest.fixture(autouse=True)
def clean_registries():
    agent_approvals.get_registry().reset()
    agent_registry.reset_runs()
    yield
    agent_approvals.get_registry().reset()
    agent_registry.reset_runs()


@pytest.fixture
def registry():
    previous = agent_approvals.get_registry()
    fresh = agent_approvals.ApprovalRegistry(timeout_seconds=10.0)
    agent_approvals.set_registry(fresh)
    yield fresh
    agent_approvals.set_registry(previous)


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    root.mkdir()
    (root / "data.txt").write_text("hello world", encoding="utf-8")
    return root


def make_call(name: str, arguments: Any, call_id: str | None = None) -> dict[str, Any]:
    raw = arguments if isinstance(arguments, str) else json.dumps(arguments)
    return {
        "id": call_id or ("call_" + uuid.uuid4().hex[:10]),
        "type": "function",
        "function": {"name": name, "arguments": raw},
    }


def make_reply(content: str = "", calls: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {"content": content, "reasoning": "", "tool_calls": calls or []}


class FakeModel:
    def __init__(self, replies: list[dict[str, Any]]) -> None:
        self.replies = list(replies)
        self.seen: list[list[dict[str, Any]]] = []

    def complete(self, history: list[dict[str, Any]], params: dict[str, Any]) -> dict[str, Any]:
        self.seen.append(list(history))
        if self.replies:
            return self.replies.pop(0)
        return make_reply("fallback done")


def make_state(root: Any, **kwargs: Any) -> agent_state.RunState:
    kwargs.setdefault("id", "run_" + uuid.uuid4().hex[:10])
    kwargs.setdefault("conversation_id", "conv_" + uuid.uuid4().hex[:8])
    return agent_state.RunState(
        root=root,
        params={},
        instance_id="inst",
        **kwargs,
    )


def run_direct(state: agent_state.RunState, calls: list[dict[str, Any]]) -> None:
    """Mirror RunProgress: record assistant tool_calls then execute the batch."""
    state.add_turns(agent_transcript.assistant_turn("", "", calls))
    agent_batch.run_batch(state, calls)


def assert_all_tool_calls_paired(state: agent_state.RunState, expected_count: int) -> None:
    assistant_ids = [
        item["id"]
        for turn in state.transcript
        if turn.role == "assistant"
        for item in turn.tool_calls
    ]
    tool_ids = [turn.tool_call_id for turn in state.transcript if turn.role == "tool"]
    assert len(assistant_ids) == expected_count
    assert len(set(assistant_ids)) == expected_count
    assert len(tool_ids) == expected_count
    assert set(assistant_ids) == set(tool_ids)


# ---------------------------------------------------------------------------
# Declarations and defaults (contract §2.1)
# ---------------------------------------------------------------------------


def test_root_required_and_core_default_constants():
    assert agent_declarations.ROOT_REQUIRED_BUILTIN_TOOLS == EXPECTED_ROOT_REQUIRED
    assert isinstance(agent_declarations.ROOT_REQUIRED_BUILTIN_TOOLS, frozenset)
    assert list(agent_declarations.CORE_DEFAULT_ROOT_TOOLS) == EXPECTED_CORE_DEFAULT
    assert "kb_manage" not in agent_declarations.CORE_DEFAULT_ROOT_TOOLS


@pytest.mark.parametrize(
    ("has_root", "kb_ids", "web_enabled", "expected"),
    [
        (False, None, False, []),
        (False, [], False, []),
        (True, None, False, EXPECTED_CORE_DEFAULT),
        (True, [], False, EXPECTED_CORE_DEFAULT),
        (True, None, True, EXPECTED_CORE_DEFAULT + WEB_DEFAULT),
        (True, ["kb-1"], False, EXPECTED_CORE_DEFAULT + KB_READ_DEFAULT),
        (
            True,
            ["kb-1", "kb-2"],
            True,
            EXPECTED_CORE_DEFAULT + KB_READ_DEFAULT + WEB_DEFAULT,
        ),
        (False, ["kb-1"], True, KB_READ_DEFAULT + WEB_DEFAULT),
        (False, None, True, WEB_DEFAULT),
        # Blank-only KB ids count as unbound; never default kb_search without a KB.
        (True, ["", "   "], False, EXPECTED_CORE_DEFAULT),
        (False, ["", None], False, []),
    ],
)
def test_default_chat_enabled_tools_matrix(has_root, kb_ids, web_enabled, expected):
    result = agent_declarations.default_chat_enabled_tools(
        has_root=has_root,
        knowledge_base_ids=kb_ids,
        web_search_enabled=web_enabled,
    )
    assert result == expected
    assert len(result) == len(set(result)), "defaults must be deduplicated"
    for forbidden in (
        "sequential_thinking",
        "plan_write",
        "memory_read_notes",
        "memory_add_note",
        "memory_remove_note",
        "sub_agent",
        "kb_manage",
    ):
        assert forbidden not in result
    if not kb_ids or not [item for item in kb_ids if item and str(item).strip()]:
        assert "kb_search" not in result
        assert "kb_list" not in result


def test_write_file_auto_creates_parent_dirs_justifying_seven_default(tmp_path: Path):
    # Contract §2.1.1 allows 7 instead of 8 because write_file builds parents.
    result = agent_writes.write_file(tmp_path, "brand/new/sub/note.md", "content")
    assert result["created"] is True
    assert (tmp_path / "brand" / "new" / "sub" / "note.md").read_text(encoding="utf-8") == "content"
    assert "create_directory" not in agent_declarations.CORE_DEFAULT_ROOT_TOOLS


def test_tool_declarations_has_root_false_filters_explicit_root_tools():
    explicit = sorted(EXPECTED_ROOT_REQUIRED | {"sub_agent"}) + [
        "sequential_thinking",
        "kb_list",
        "web_search",
    ]
    names = [
        item["function"]["name"]
        for item in agent_declarations.tool_declarations(
            enabled_tools=explicit,
            web_search_enabled=True,
            sub_agent_allowed=True,
            has_root=False,
        )
    ]
    assert set(names) == {"sequential_thinking", "kb_list", "web_search"}
    assert not (set(names) & (EXPECTED_ROOT_REQUIRED | {"sub_agent"}))

    # allowed_tools whitelist cannot smuggle root tools back in either.
    names_allowed = [
        item["function"]["name"]
        for item in agent_declarations.tool_declarations(
            enabled_tools=None,
            allowed_tools=["read_file", "run_command", "kb_manage", "sub_agent"],
            has_root=False,
        )
    ]
    assert names_allowed == []


def test_tool_declarations_has_root_false_keeps_rootless_and_default_true_unchanged():
    all_default = agent_declarations.tool_declarations(has_root=True)
    legacy = agent_declarations.tool_declarations()
    assert all_default == legacy
    assert len(legacy) == 20  # static builtin declaration table unchanged

    rootless = {
        item["function"]["name"]
        for item in agent_declarations.tool_declarations(
            has_root=False, web_search_enabled=True
        )
    }
    for name in (
        "sequential_thinking",
        "plan_write",
        "memory_read_notes",
        "memory_add_note",
        "memory_remove_note",
        "kb_list",
        "kb_search",
        "kb_read",
        "web_search",
        "web_fetch",
    ):
        assert name in rootless
    assert not (rootless & (EXPECTED_ROOT_REQUIRED | {"sub_agent"}))


def test_request_body_and_reply_thread_has_root(project: Path, monkeypatch):
    body = agent_turn.request_body(
        [agent_transcript.user_turn("hi")],
        {},
        enabled_tools=["read_file", "kb_list", "sub_agent"],
        sub_agent_allowed=True,
        has_root=False,
    )
    assert [t["function"]["name"] for t in body["tools"]] == ["kb_list"]

    # Explicit enabled_tools that are all root-required -> no `tools` key at all.
    body_empty = agent_turn.request_body(
        [agent_transcript.user_turn("hi")],
        {},
        enabled_tools=["read_file", "run_command"],
        has_root=False,
    )
    assert "tools" not in body_empty and "tool_choice" not in body_empty

    seen_kwargs: list[dict[str, Any]] = []
    real_tool_declarations = agent_declarations.tool_declarations

    def spy_tool_declarations(**kwargs: Any):
        seen_kwargs.append(kwargs)
        return real_tool_declarations(**kwargs)

    monkeypatch.setattr(agent_declarations, "tool_declarations", spy_tool_declarations)
    model = FakeModel([make_reply("ok")])
    agent_turn.request_reply(
        "inst", [agent_transcript.user_turn("hi")], {}, client=model, has_root=False
    )
    agent_turn.request_reply_with_retry(
        "inst", [agent_transcript.user_turn("hi")], {}, client=model, has_root=False
    )
    assert len(seen_kwargs) == 2
    assert all(kwargs.get("has_root") is False for kwargs in seen_kwargs)
    # Default stays True for callers that do not pass it.
    agent_turn.request_reply("inst", [agent_transcript.user_turn("hi")], {}, client=model)
    assert seen_kwargs[-1].get("has_root") is True


@pytest.mark.parametrize("root_value", ["", "   "])
def test_run_progress_passes_rootless_has_root_and_disables_sub_agent(
    root_value: str, monkeypatch
):
    seen_kwargs: list[dict[str, Any]] = []
    real_tool_declarations = agent_declarations.tool_declarations

    def spy_tool_declarations(**kwargs: Any):
        seen_kwargs.append(kwargs)
        return real_tool_declarations(**kwargs)

    monkeypatch.setattr(agent_declarations, "tool_declarations", spy_tool_declarations)
    state = make_state(
        root_value,
        sub_agent_allowed=True,
        enabled_tools=["read_file", "sub_agent", "sequential_thinking"],
    )
    model = FakeModel([make_reply("plain answer")])
    progress = agent_progress.RunProgress(state, client=model)
    assert progress.take_turn() is False
    progress.settle()
    assert state.status == "done"
    assert seen_kwargs and seen_kwargs[0]["has_root"] is False
    assert seen_kwargs[0]["sub_agent_allowed"] is False


def test_run_progress_rooted_keeps_sub_agent_flag(project: Path, monkeypatch):
    seen_kwargs: list[dict[str, Any]] = []
    real_tool_declarations = agent_declarations.tool_declarations

    def spy_tool_declarations(**kwargs: Any):
        seen_kwargs.append(kwargs)
        return real_tool_declarations(**kwargs)

    monkeypatch.setattr(agent_declarations, "tool_declarations", spy_tool_declarations)
    state = make_state(str(project), sub_agent_allowed=True)
    progress = agent_progress.RunProgress(state, client=FakeModel([make_reply("ok")]))
    assert progress.take_turn() is False
    assert seen_kwargs[0]["has_root"] is True
    assert seen_kwargs[0]["sub_agent_allowed"] is True


# ---------------------------------------------------------------------------
# Batch pre-registration (contract §2.2.2)
# ---------------------------------------------------------------------------


def test_three_writes_all_registered_before_first_wait_and_one_followup_turn(
    project: Path, registry
):
    model = FakeModel([
        make_reply(
            calls=[
                make_call("write_file", {"path": "one.txt", "content": "1"}, "c1"),
                make_call("write_file", {"path": "two.txt", "content": "2"}, "c2"),
                make_call("write_file", {"path": "three.txt", "content": "3"}, "c3"),
            ]
        ),
        make_reply("wrote all three"),
    ])
    run = agent_registry.start_run(
        conversation_id="conv-batch-3",
        instance_id="i",
        root=str(project),
        transcript=[agent_transcript.user_turn("write three files")],
        params={},
        client=model,
    )
    # While the worker is still parked on the FIRST registry.wait, all three
    # approvals must already be pending and emitted, and nothing executed yet.
    deadline = time.time() + 5.0
    pending: list[Any] = []
    while time.time() < deadline:
        pending = registry.pending_for_run(run.state.id)
        if len(pending) == 3:
            break
        time.sleep(0.02)
    assert len(pending) == 3, f"expected 3 pre-registered approvals, got {len(pending)}"

    summary_pending = run.state.summary()["pending_approvals"]
    assert len(summary_pending) == 3
    assert {item["approval_id"] for item in summary_pending} == {p.id for p in pending}
    event_types = [event.type for event in run.state.events]
    assert event_types.count("approval_requested") == 3
    assert "tool_started" not in event_types
    for name in ("one.txt", "two.txt", "three.txt"):
        assert not (project / name).exists(), "tool ran before batch approval"
    time.sleep(0.1)
    assert not run.finished(), "run did not stay parked awaiting consent"

    # One batch decision resolves the whole card set.
    for item in pending:
        assert registry.resolve(item.id, "allow_once") is True

    deadline = time.time() + 10.0
    while time.time() < deadline and not run.finished():
        time.sleep(0.02)
    assert run.state.status == "done"
    assert (project / "one.txt").read_text(encoding="utf-8") == "1"
    assert (project / "two.txt").read_text(encoding="utf-8") == "2"
    assert (project / "three.txt").read_text(encoding="utf-8") == "3"

    # Exactly one follow-up model reply after the whole batch executed, and that
    # request already carries all three tool results.
    assert len(model.seen) == 2, f"expected 2 model turns, got {len(model.seen)}"
    second_history_tool_rows = [m for m in model.seen[1] if m.get("role") == "tool"]
    assert len(second_history_tool_rows) == 3
    assert_all_tool_calls_paired(run.state, 3)
    assert registry.pending_for_run(run.state.id) == []


def test_preregistration_capped_by_remaining_tool_budget_and_cleaned_up(
    project: Path, registry, monkeypatch
):
    monkeypatch.setattr(registry, "wait", lambda aid, timeout=None: "allow_once")
    state = make_state(str(project), tool_call_limit=2)
    calls = [
        make_call("write_file", {"path": f"b{i}.txt", "content": str(i)}, f"cb{i}")
        for i in range(4)
    ]
    with pytest.raises(agent_batch.ToolBudgetExceeded):
        run_direct(state, calls)

    # Only the 2 calls that fit remaining budget headroom got an approval card.
    approvals_events = [e for e in state.events if e.type == "approval_requested"]
    assert len(approvals_events) == 2
    assert (project / "b0.txt").exists() and (project / "b1.txt").exists()
    assert not (project / "b2.txt").exists() and not (project / "b3.txt").exists()
    assert_all_tool_calls_paired(state, 4)
    # Pre-registered leftovers from an aborting batch must not linger as cards.
    assert registry.pending_for_run(state.id) == []


def test_preregistration_skips_policy_and_preview_refusals(project: Path, registry, monkeypatch):
    waited: list[str] = []

    def deny_wait(aid, timeout=None):
        waited.append(aid)
        return "deny"

    monkeypatch.setattr(registry, "wait", deny_wait)
    state = make_state(str(project), enabled_tools=["write_file", "read_file"])
    calls = [
        make_call("read_file", {"path": "data.txt"}, "cp0"),          # allowed policy, read: no gate
        make_call("write_file", {"path": "../escape.txt", "content": "x"}, "cp1"),  # preview refusal
        make_call("run_command", {"argv": ["echo", "hi"]}, "cp2"),    # policy refusal
        make_call("write_file", {"path": "ok.txt", "content": "y"}, "cp3"),  # prompts
    ]
    run_direct(state, calls)
    events = [e for e in state.events if e.type == "approval_requested"]
    assert len(events) == 1
    assert len(waited) == 1
    assert not (project / "ok.txt").exists()
    assert_all_tool_calls_paired(state, 4)


def test_needs_consent_network_forced_and_session_trust(project: Path, registry, monkeypatch):
    import config as backend_config

    state = make_state(str(project), permission_level="auto")
    # Read-only retrieval is silent by default, with or without session trust.
    monkeypatch.setitem(backend_config.get_config(), "web_tools_auto_approve", True)
    web_preview = {"ok": True, "risk": "command", "summary": "q", "query": "q"}
    registry.mark_session_allowed(state.id, "web_search", web_preview)
    assert agent_batch._needs_consent(state, registry, "web_search", web_preview) is False

    # Strict mode never honours session trust for the network pair.
    monkeypatch.setitem(backend_config.get_config(), "web_tools_auto_approve", False)
    assert agent_batch._needs_consent(state, registry, "web_search", web_preview) is True

    request_state = make_state(str(project), permission_level="request")
    write_preview = {"ok": True, "risk": "write", "path": str(project / "a.txt"), "summary": "a"}
    assert agent_batch._needs_consent(request_state, registry, "write_file", write_preview) is True
    registry.mark_session_allowed(request_state.id, "write_file", write_preview)
    assert agent_batch._needs_consent(request_state, registry, "write_file", write_preview) is False

    # Forced MCP tool asks even with a matching session allowance.
    mcp_preview = {
        "ok": True,
        "risk": "high",
        "server": "srv",
        "mcp_tool": "do",
        "arguments": {"a": 1},
    }
    monkeypatch.setattr(mcp_tools, "auto_approve_blocked", lambda name: True)
    registry.mark_session_allowed(request_state.id, "mcp__srv__do", mcp_preview)
    assert agent_batch._needs_consent(request_state, registry, "mcp__srv__do", mcp_preview) is True


# ---------------------------------------------------------------------------
# Consecutive failure streak (contract §2.2.3)
# ---------------------------------------------------------------------------


def test_four_consecutive_errors_fail_run_and_pair_all_calls(project: Path):
    model = FakeModel([
        make_reply(
            calls=[
                make_call("read_file", {"path": f"missing_{i}.txt"}, f"cm{i}")
                for i in range(6)
            ]
        ),
        make_reply("model should never be asked again"),
    ])
    state = make_state(str(project), transcript=[agent_transcript.user_turn("read files")])
    progress = agent_progress.RunProgress(state, client=model)
    while progress.allowed() and progress.take_turn():
        pass
    progress.settle()

    assert state.status == "failed"
    assert state.error and "consecutive tool errors" in state.error
    assert state.consecutive_tool_errors == agent_batch.MAX_CONSECUTIVE_TOOL_ERRORS == 4
    assert len(model.seen) == 1, "model was re-queried after the failure streak tripped"
    assert_all_tool_calls_paired(state, 6)
    # The 4th failing result landed normally; 5th and 6th are paired refusals.
    tool_turns = [t for t in state.transcript if t.role == "tool"]
    assert "consecutive tool errors" in tool_turns[4].content
    assert "consecutive tool errors" in tool_turns[5].content
    assert state.error  # non-empty failure reason


def test_four_consecutive_errors_persist_every_tool_row_to_db(project: Path, tmp_path, monkeypatch):
    db = tmp_path / "chats.db"
    monkeypatch.setattr(chat_store, "CHATS_DB", db)
    monkeypatch.setattr(chat_store, "_initialized_paths", set())
    chat_store.init_db()
    conversation = chat_store.create_conversation("streak persist")
    state = make_state(
        str(project),
        conversation_id=conversation["id"],
        persist=True,
        enabled_tools=["read_file"],
    )
    state.record(agent_transcript.user_turn("read"), role="user", content="read")
    model = FakeModel([
        make_reply(
            calls=[
                make_call("read_file", {"path": f"absent_{i}.txt"}, f"cd{i}")
                for i in range(5)
            ]
        )
    ])
    agent_run = agent_progress.AgentRun(state, client=model)
    agent_run.execute()

    assert state.status == "failed"
    assert_all_tool_calls_paired(state, 5)
    rows = chat_store.get_conversation(conversation["id"])["messages"]
    db_tool_ids = {row["tool_call_id"] for row in rows if row["role"] == "tool"}
    assert len(db_tool_ids) == 5
    assert db_tool_ids == {
        t.tool_call_id for t in state.transcript if t.role == "tool"
    }


def test_success_resets_streak_counter_and_avoids_false_trip(project: Path, monkeypatch):
    state = make_state(str(project), permission_level="auto")

    def fake_run(tool, arguments, root_arg, **kwargs):
        if arguments["path"].startswith("bad"):
            raise RuntimeError("simulated tool failure")
        return {"tool": tool, "path": arguments["path"]}

    monkeypatch.setattr(agent_tools, "run", fake_run)

    def read_call(label: str) -> dict[str, Any]:
        return make_call("read_file", {"path": label + ".txt"})

    # 3 errors -> 1 success (resets to 0) -> 3 errors -> 1 success: never hits 4.
    mixed = [
        read_call("bad1"), read_call("bad2"), read_call("bad3"),
        read_call("good1"),
        read_call("bad4"), read_call("bad5"), read_call("bad6"),
        read_call("good2"),
    ]
    run_direct(state, mixed)
    assert state.consecutive_tool_errors == 0

    # Across separate batches too: 3 fails in batch A, success in batch B, 3 fails in batch C.
    run_direct(state, [read_call("bad_b1"), read_call("bad_b2"), read_call("bad_b3")])
    assert state.consecutive_tool_errors == 3
    run_direct(state, [read_call("ok_between")])
    assert state.consecutive_tool_errors == 0
    run_direct(state, [read_call("bad_c1"), read_call("bad_c2"), read_call("bad_c3")])
    assert state.consecutive_tool_errors == 3

    # Now a real 4th consecutive failure still trips, even with a 5th call in batch.
    with pytest.raises(agent_batch.ToolFailureStreak):
        run_direct(state, [read_call("bad_z1"), read_call("bad_z2"), read_call("bad_z3"), read_call("bad_z4"), read_call("bad_z5")])
    assert state.consecutive_tool_errors == 4
    assert_all_tool_calls_paired(state, 8 + 3 + 1 + 3 + 5)


def test_mixed_error_sources_count_and_user_denial_does_not(project: Path, registry, monkeypatch):
    # Four distinct failure sources in sequence: bad JSON -> policy refusal ->
    # preview refusal -> execution exception. A 5th call is refused for pairing.
    def fail_exec(tool, arguments, root_arg, **kwargs):
        raise agent_writes.AgentToolError("cannot read")

    monkeypatch.setattr(agent_tools, "run", fail_exec)
    state = make_state(str(project), web_search_enabled=False)
    calls = [
        make_call("read_file", "{not valid json", "m0"),
        make_call("web_search", {"query": "x"}, "m1"),           # policy: web disabled
        make_call("read_file", {"path": "../escape.txt"}, "m2"),  # preview refusal
        make_call("read_file", {"path": "data.txt"}, "m3"),       # exec error
        make_call("read_file", {"path": "data.txt"}, "m4"),       # paired leftover
    ]
    with pytest.raises(agent_batch.ToolFailureStreak):
        run_direct(state, calls)
    assert state.consecutive_tool_errors == 4
    assert_all_tool_calls_paired(state, 5)
    # Nothing in this batch needed approval, so no cards were emitted.
    assert not [e for e in state.events if e.type == "approval_requested"]

    # A human denial between errors neither increments the streak nor resets it:
    # 3 errors + 1 denial stays at 3; the next real error makes 4 and trips.
    monkeypatch.setattr(registry, "wait", lambda aid, timeout=None: "deny")
    deny_state = make_state(str(project), id="run_deny_streak")
    deny_calls = [
        make_call("read_file", {"path": "a1.txt"}),
        make_call("read_file", {"path": "a2.txt"}),
        make_call("read_file", {"path": "a3.txt"}),
        make_call("write_file", {"path": "denied.txt", "content": "x"}),  # user deny
        make_call("read_file", {"path": "a4.txt"}),
        make_call("read_file", {"path": "a5.txt"}),
    ]
    with pytest.raises(agent_batch.ToolFailureStreak):
        run_direct(deny_state, deny_calls)
    assert deny_state.consecutive_tool_errors == 4
    assert_all_tool_calls_paired(deny_state, 6)
    assert not (project / "denied.txt").exists()
    # 3 errors + 1 denial alone does NOT trip.
    calm_state = make_state(str(project), id="run_deny_calm")
    run_direct(calm_state, deny_calls[:4])
    assert calm_state.consecutive_tool_errors == 3
    assert calm_state.status == "running"


def test_run_progress_recovers_and_finishes_done_when_errors_reset(project: Path, monkeypatch):
    real_tools_run = agent_tools.run
    calls_seen = {"n": 0}

    def flaky_then_ok(tool, arguments, root_arg, **kwargs):
        calls_seen["n"] += 1
        if calls_seen["n"] <= 3:
            raise RuntimeError("transient boom")
        return real_tools_run(tool, arguments, root_arg, **kwargs)

    monkeypatch.setattr(agent_tools, "run", flaky_then_ok)
    model = FakeModel([
        make_reply(calls=[
            make_call("read_file", {"path": "data.txt"}, "t1c0"),
            make_call("read_file", {"path": "data.txt", "note": "b"}, "t1c1"),
        ]),
        make_reply(calls=[
            make_call("read_file", {"path": "data.txt"}, "t2c0"),
            make_call("read_file", {"path": "data.txt"}, "t2c1"),
        ]),
        make_reply("recovered"),
    ])
    state = make_state(str(project), permission_level="auto")
    progress = agent_progress.RunProgress(state, client=model)
    assert progress.take_turn() is True
    assert state.consecutive_tool_errors == 2
    assert progress.take_turn() is True
    # 3rd consecutive error then a success -> counter reset to 0, run not failed.
    assert state.consecutive_tool_errors == 0
    assert progress.take_turn() is False
    progress.settle()
    assert state.status == "done"


# ---------------------------------------------------------------------------
# Rootless execution safety (contract §2.2.1 and §2.2.4)
# ---------------------------------------------------------------------------


def test_rootless_policy_refusal_blocks_root_tools_without_cards_or_preview(registry, monkeypatch):
    preview_calls: list[str] = []
    real_describe = agent_preview.describe

    def spy_describe(name, arguments, root, permission_level="request"):
        preview_calls.append(name)
        return real_describe(name, arguments, root, permission_level=permission_level)

    monkeypatch.setattr(agent_preview, "describe", spy_describe)
    state = make_state("", enabled_tools=None, sub_agent_allowed=True, permission_level="full")
    calls = [
        make_call("read_file", {"path": "a.txt"}, "r1"),
        make_call("write_file", {"path": "b.txt", "content": "x"}, "r2"),
        make_call("run_command", {"argv": ["echo", "hi"]}, "r3"),
        make_call("kb_manage", {"action": "create", "name": "k"}, "r4"),
        make_call("sub_agent", {"task": "inspect"}, "r5"),
    ]
    # 5 consecutive policy refusals trip the 4-error streak on #4 and pair #5 via
    # _refuse_remaining; none of them ever reach agent_preview or a consent card.
    with pytest.raises(agent_batch.ToolFailureStreak):
        run_direct(state, calls)
    assert state.consecutive_tool_errors == 4
    assert_all_tool_calls_paired(state, 5)
    assert not [e for e in state.events if e.type == "approval_requested"]
    assert preview_calls == [], "root-required tools must be refused before preview"
    first_error = json.loads([t for t in state.transcript if t.role == "tool"][0].content)
    assert first_error["error"] == "tool 'read_file' requires an authorized folder"


def test_rootless_policy_refusal_messages_without_streak_when_mixed():
    state = make_state("", enabled_tools=None, sub_agent_allowed=True, permission_level="full")
    calls = [
        make_call("read_file", {"path": "a.txt"}, "x0"),
        make_call("sequential_thinking", {"thought": "ok 1", "thought_number": 1, "total_thoughts": 1, "next_thought_needed": False}, "x1"),
        make_call("run_command", {"argv": ["echo", "hi"]}, "x2"),
        make_call("kb_manage", {"action": "create", "name": "k"}, "x3"),
        make_call("kb_list", {}, "x4"),
        make_call("sub_agent", {"task": "inspect"}, "x5"),
        make_call("sequential_thinking", {"thought": "ok 2", "thought_number": 2, "total_thoughts": 2, "next_thought_needed": False}, "x6"),
    ]
    run_direct(state, calls)
    tool_rows = [t for t in state.transcript if t.role == "tool"]
    assert len(tool_rows) == 7
    by_id = {t.tool_call_id: json.loads(t.content) for t in tool_rows}
    for cid, tool in (("x0", "read_file"), ("x2", "run_command"), ("x3", "kb_manage"), ("x5", "sub_agent")):
        assert by_id[cid]["error"] == f"tool '{tool}' requires an authorized folder"
    assert not [e for e in state.events if e.type == "approval_requested"]
    assert state.consecutive_tool_errors == 0  # last call was ok=True


def test_rootless_run_executes_sequential_thinking_and_kb_list_with_empty_root():
    state = make_state("", enabled_tools=None, permission_level="request")
    calls = [
        make_call("sequential_thinking", {
            "thought": "rootless reasoning works",
            "thought_number": 1,
            "total_thoughts": 1,
            "next_thought_needed": False,
        }, "rt0"),
        make_call("kb_list", {}, "rt1"),
    ]
    run_direct(state, calls)
    tool_rows = [t for t in state.transcript if t.role == "tool"]
    assert len(tool_rows) == 2
    assert json.loads(tool_rows[0].content)["status"] == "complete"
    assert "bases" in json.loads(tool_rows[1].content)
    assert state.consecutive_tool_errors == 0
    assert not [e for e in state.events if e.type == "tool_result" and not e.data.get("ok")]
    assert_all_tool_calls_paired(state, 2)


def test_full_rootless_progress_loop_runs_cleanly():
    model = FakeModel([
        make_reply(calls=[make_call("sequential_thinking", {
            "thought": "think without folder",
            "thought_number": 1,
            "total_thoughts": 1,
            "next_thought_needed": False,
        }, "fr0")]),
        make_reply("all done without a folder"),
    ])
    state = make_state("", enabled_tools=["sequential_thinking"], sub_agent_allowed=True)
    progress = agent_progress.RunProgress(state, client=model)
    while progress.allowed() and progress.take_turn():
        pass
    progress.settle()
    assert state.status == "done"
    assert state.turns == 2
    assert_all_tool_calls_paired(state, 1)
