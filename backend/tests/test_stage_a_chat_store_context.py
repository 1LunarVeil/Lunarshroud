"""Stage A A1 tests: tool-pairing atomicity, 500-row whole-turn admission,
import/export/branch field preservation and strict bool query/body flags.
"""
from __future__ import annotations

import asyncio
import json
from contextlib import closing

import pytest
from api import chats as chats_api
from api import skills as skills_api
from core import agent_state, agent_transcript, chat_context, chat_store
from fastapi import FastAPI
from fastapi.testclient import TestClient


def assert_strict_pairing(messages: list[dict]) -> None:
    """OpenAI/llama.cpp pairing invariant on both OpenAI- and DB-shaped dicts."""
    i = 0
    n = len(messages)
    while i < n:
        msg = messages[i]
        role = msg.get("role")
        if role == "tool":
            raise AssertionError(f"orphan tool row at index {i}: {msg}")
        calls = msg.get("tool_calls")
        if role == "assistant" and calls:
            ids = [c.get("id") for c in calls if isinstance(c, dict)]
            assert len(ids) == len(calls) and all(ids), f"bad tool_calls ids: {calls}"
            assert len(set(ids)) == len(ids), f"duplicate call ids: {ids}"
            for call in calls:
                json.loads(call["function"]["arguments"])
            expected = ids
            got = []
            for j in range(i + 1, i + 1 + len(expected)):
                assert j < n, f"missing tool rows for {expected}: only {n - i - 1} left"
                row = messages[j]
                assert row.get("role") == "tool", f"non-tool row after tool_calls: {row}"
                got.append(row.get("tool_call_id"))
            assert got == expected, f"tool_call_id mismatch: got {got}, expected {expected}"
            i += 1 + len(expected)
            continue
        i += 1


def to_openai_history(db_messages: list[dict]) -> list[dict]:
    out = []
    for m in db_messages:
        item = {"role": m["role"], "content": m["content"]}
        stats = m.get("stats") or {}
        if m["role"] == "assistant" and stats.get("tool_calls"):
            item["tool_calls"] = stats["tool_calls"]
        if m["role"] == "tool":
            item["tool_call_id"] = m["tool_call_id"]
        out.append(item)
    return out


def make_rich_history() -> list[dict]:
    msgs: list[dict] = [{"role": "system", "content": "be precise"}]
    for r in range(3):
        msgs.append({"role": "user", "content": f"question {r}"})
        calls = [
            {
                "id": f"call_{r}_a",
                "type": "function",
                "function": {"name": "read_file", "arguments": json.dumps({"path": f"a{r}.py"})},
            },
            {
                "id": f"call_{r}_b",
                "type": "function",
                "function": {"name": "read_file", "arguments": json.dumps({"path": f"b{r}.py"})},
            },
        ]
        msgs.append({"role": "assistant", "content": f"calling tools for {r}", "tool_calls": calls})
        msgs.append({"role": "tool", "content": f"body a{r}", "tool_call_id": f"call_{r}_a"})
        msgs.append({"role": "tool", "content": f"body b{r}", "tool_call_id": f"call_{r}_b"})
        msgs.append({"role": "assistant", "content": f"final answer {r}"})
    return msgs


@pytest.fixture
def isolated_chats_db(monkeypatch, tmp_path):
    db_file = tmp_path / "chats.db"
    monkeypatch.setattr(chat_store, "CHATS_DB", db_file)
    monkeypatch.setattr(chat_store, "_initialized_paths", set())
    chat_store.init_db()
    yield db_file
    chat_store._initialized_paths.discard(str(db_file))


# ---------------------------------------------------------------------------
# sanitize_tool_pairing / context atomicity
# ---------------------------------------------------------------------------


def test_sanitize_tool_pairing_removes_orphans_and_keeps_content():
    raw = [
        {"role": "tool", "content": "lead orphan", "tool_call_id": "c0"},
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "u1"},
        {
            "role": "assistant",
            "content": "partial call",
            "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "read_file", "arguments": "{}"}},
                {"id": "c2", "type": "function", "function": {"name": "read_file", "arguments": "{}"}},
            ],
        },
        {"role": "tool", "content": "res1", "tool_call_id": "c1"},
        {"role": "tool", "content": "unrelated orphan", "tool_call_id": "c999"},
        {
            "role": "assistant",
            "content": "all unanswered",
            "tool_calls": [
                {"id": "c3", "type": "function", "function": {"name": "write_file", "arguments": "{}"}}
            ],
        },
        {"role": "user", "content": "u2"},
    ]
    snapshot = json.dumps(raw, sort_keys=True)
    clean = chat_context.sanitize_tool_pairing(raw)
    # Pure function: input untouched, dicts shallow-copied.
    assert json.dumps(raw, sort_keys=True) == snapshot
    assert_strict_pairing(clean)
    roles_contents = [(m["role"], m["content"]) for m in clean]
    assert ("system", "sys") in roles_contents
    assert ("user", "u1") in roles_contents
    assert ("user", "u2") in roles_contents
    assert not any(m.get("tool_call_id") in {"c0", "c999"} for m in clean)
    partial_assistant = next(m for m in clean if m["content"] == "partial call")
    assert [c["id"] for c in partial_assistant["tool_calls"]] == ["c1"]
    stripped = next(m for m in clean if m["content"] == "all unanswered")
    assert "tool_calls" not in stripped


def test_limit_messages_atomic_at_every_cut():
    raw = make_rich_history()
    for cap in range(1, len(raw) + 5):
        kept, dropped = chat_context.limit_messages(raw, cap)
        assert_strict_pairing(kept)
        assert kept[-1] == raw[-1]
        if cap >= 2:
            assert kept[0].get("role") == "system"
        assert dropped == len(raw) - len(kept)


def test_split_for_compression_and_compress_keep_pairs():
    raw = make_rich_history()

    async def summarize(older: list[dict]) -> str:
        assert_strict_pairing(older)
        return "earlier summary"

    async def empty_summary(older: list[dict]) -> str:
        return "   "

    for keep_recent in range(1, len(raw) + 4):
        split = chat_context.split_for_compression(raw, keep_recent=keep_recent)
        if split is None:
            continue
        leading, older, recent = split
        assert all(m["role"] != "system" for m in older + recent)
        if leading:
            assert leading[0]["role"] == "system"
        assert_strict_pairing(older)
        assert_strict_pairing(recent)

    async def run_compress():
        out = await chat_context.compress_messages(raw, summarize, keep_recent=4)
        assert out is not None
        assert_strict_pairing(out)
        assert "earlier summary" in out[0]["content"]
        assert out[0]["role"] == "system"
        assert sum(1 for m in out if m["role"] == "system") == 1
        assert await chat_context.compress_messages(raw, empty_summary, keep_recent=4) is None

    asyncio.run(run_compress())


def test_fit_messages_to_context_atomic_tool_groups():
    raw = make_rich_history()

    async def count_tokens(text: str) -> int:
        return max(1, len(text) // 4)

    async def run_fit():
        for budget in range(5, 400, 7):
            kept, dropped, _ = await chat_context.fit_messages_to_context(raw, budget, count_tokens)
            assert_strict_pairing(kept)
            assert kept[-1] == raw[-1]
            assert dropped == len(raw) - len(kept)

    asyncio.run(run_fit())


# ---------------------------------------------------------------------------
# 500-row whole-turn admission via RunState.record
# ---------------------------------------------------------------------------


def test_message_cap_allows_open_tool_turn_then_rejects_new_user(isolated_chats_db, tmp_path):
    conv_id = chat_store.create_conversation("cap-test")["id"]
    now = chat_store.time.time()
    with closing(chat_store._connect()) as conn:
        with conn:
            rows = []
            for i in range(499):
                role = "user" if i % 2 == 0 else "assistant"
                rows.append((conv_id, role, f"msg {i}", "{}", now, None))
            # 499 alternating rows ending in assistant (all turns closed).
            conn.executemany(
                "INSERT INTO messages (conversation_id, role, content, reasoning, stats_json, created_at, tool_call_id)"
                " VALUES (?, ?, ?, '', ?, ?, ?)",
                rows,
            )

    # Row 500: user turn starts right at the boundary.
    chat_store.append_message(conv_id, "user", "boundary question")  # 500
    with closing(chat_store._connect()) as conn:
        assert conn.execute("SELECT COUNT(*) FROM messages WHERE conversation_id=?", (conv_id,)).fetchone()[0] == 500

    state = agent_state.RunState(
        id="run_cap500",
        conversation_id=conv_id,
        root=str(tmp_path),
        params={},
        instance_id="inst-1",
        persist=True,
        transcript=[agent_transcript.user_turn("boundary question")],
    )
    calls = [
        {"id": "cap_a", "type": "function", "function": {"name": "read_file", "arguments": '{"path":"a"}'}},
        {"id": "cap_b", "type": "function", "function": {"name": "read_file", "arguments": '{"path":"b"}'}},
    ]
    # Past 500: assistant(tool_calls), its two tool rows and final assistant must ALL persist.
    state.record(
        agent_transcript.assistant_turn("", "", calls),
        role="assistant",
        content="",
        stats={"tool_calls": calls},
    )
    for cid in ("cap_a", "cap_b"):
        state.record(
            agent_transcript.tool_turn(cid, f"result {cid}"),
            role="tool",
            content=f"result {cid}",
            tool_call_id=cid,
        )
    state.record(
        agent_transcript.assistant_turn("done past cap", "", []),
        role="assistant",
        content="done past cap",
    )

    detail = chat_store.get_conversation(conv_id)
    assert len(detail["messages"]) == 504
    history = to_openai_history(detail["messages"])
    assert_strict_pairing(history)
    final_row = detail["messages"][-1]
    assert final_row["content"] == "done past cap"
    assert state.last_message_id == final_row["id"]
    # In-memory transcript matches persisted assistant/tool turns + seed user turn.
    assert len(state.transcript) == 5

    # Turn is closed now: new user turn and unmatched tool rows are refused.
    with pytest.raises(ValueError, match="message limit"):
        chat_store.append_message(conv_id, "user", "next user turn")
    with pytest.raises(ValueError, match="message limit"):
        chat_store.append_message(conv_id, "tool", "rogue", tool_call_id="call_nonexistent")
    # And RunState.record surfaces that cap rejection as RunPersistError (not silent).
    with pytest.raises(agent_state.RunPersistError):
        state.record(
            agent_transcript.user_turn("overflow"),
            role="user",
            content="overflow",
        )


# ---------------------------------------------------------------------------
# BP-07 export/import/bundle/branch preservation
# ---------------------------------------------------------------------------


def _seed_metadata_conversation(tmp_path) -> tuple[dict, dict]:
    proj_dir = tmp_path / "proj-work"
    proj_dir.mkdir(exist_ok=True)
    project = chat_store.create_project("My Proj", working_folder=str(proj_dir))
    params = {"enabled_tools": ["read_file", "write_file"], "skill_id": "skill_demo", "temperature": 0.3}
    conv = chat_store.create_conversation(
        title="Rich meta",
        model="my-model.gguf",
        model_key="local:my-model",
        knowledge_base_ids=["kb-alpha", "kb-beta"],
        project_id=project["id"],
        params=params,
    )
    assert conv["tool_root"] == str(proj_dir)
    chat_store.append_message(conv["id"], "user", "run two reads")
    calls = [
        {"id": "b1", "type": "function", "function": {"name": "read_file", "arguments": '{"path":"a"}'}},
        {"id": "b2", "type": "function", "function": {"name": "read_file", "arguments": '{"path":"b"}'}},
    ]
    chat_store.append_message(conv["id"], "assistant", "reading", stats={"tool_calls": calls})
    chat_store.append_message(conv["id"], "tool", "A", tool_call_id="b1")
    chat_store.append_message(conv["id"], "tool", "B", tool_call_id="b2")
    chat_store.append_message(conv["id"], "assistant", "both read")
    return conv, project


def _assert_meta_matches(actual: dict, source: dict, *, project_id):
    assert actual["knowledge_base_ids"] == source["knowledge_base_ids"] == ["kb-alpha", "kb-beta"]
    assert actual["knowledge_base_id"] == "kb-alpha"
    assert actual["model_key"] == source["model_key"] == "local:my-model"
    assert actual["model"] == source["model"] == "my-model.gguf"
    assert actual["params"]["enabled_tools"] == ["read_file", "write_file"]
    assert actual["params"]["skill_id"] == "skill_demo"
    assert actual["params"]["temperature"] == pytest.approx(0.3)
    assert actual["project_id"] == project_id
    assert actual["tool_root"] == source["tool_root"]


def test_single_and_bundle_export_import_preserve_fields(isolated_chats_db, tmp_path, monkeypatch):
    conv, project = _seed_metadata_conversation(tmp_path)
    cid = conv["id"]

    # 1. Single export -> import into a second database where project exists.
    single = chat_store.export_conversation(cid)
    second_db = tmp_path / "second" / "chats.db"
    monkeypatch.setattr(chat_store, "CHATS_DB", second_db)
    monkeypatch.setattr(chat_store, "_initialized_paths", set())
    chat_store.init_db()
    with closing(chat_store._connect()) as conn:
        with conn:
            conn.execute(
                "INSERT INTO projects (id, name, working_folder, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                (project["id"], project["name"], project["working_folder"], project["created_at"], project["updated_at"]),
            )
    imported = chat_store.import_conversation(single)
    _assert_meta_matches(imported, conv, project_id=project["id"])
    assert_strict_pairing(to_openai_history(chat_store.get_conversation(imported["id"])["messages"]))

    # Nonexistent project in target DB -> project_id set to None instead of dangling.
    orphan_payload = json.loads(json.dumps(single))
    orphan_payload["conversation"]["project_id"] = "proj_does_not_exist"
    orphan = chat_store.import_conversation(orphan_payload)
    assert orphan["project_id"] is None
    assert orphan["tool_root"] == conv["tool_root"]
    assert orphan["knowledge_base_ids"] == ["kb-alpha", "kb-beta"]
    assert orphan["model_key"] == "local:my-model"

    # 2. Bundle export -> import into a third DB (both existing and missing project cases).
    bundle = chat_store.export_all_conversations()
    third_db = tmp_path / "third" / "chats.db"
    monkeypatch.setattr(chat_store, "CHATS_DB", third_db)
    monkeypatch.setattr(chat_store, "_initialized_paths", set())
    chat_store.init_db()
    result = chat_store.import_all_conversations(bundle)
    assert result["created"] == 1, result
    listed = [c for c in chat_store.list_conversations() if c["title"] == conv["title"]]
    assert len(listed) == 1
    restored = chat_store.get_conversation(listed[0]["id"])
    assert restored["project_id"] is None  # project row absent in third DB
    assert restored["knowledge_base_ids"] == ["kb-alpha", "kb-beta"]
    assert restored["knowledge_base_id"] == "kb-alpha"
    assert restored["model_key"] == "local:my-model"
    assert restored["model"] == "my-model.gguf"
    assert restored["tool_root"] == conv["tool_root"]
    assert restored["params"]["skill_id"] == "skill_demo"
    assert restored["params"]["enabled_tools"] == ["read_file", "write_file"]


def test_branch_preserves_fields_and_aligns_every_cutoff(isolated_chats_db, tmp_path):
    conv, project = _seed_metadata_conversation(tmp_path)
    cid = conv["id"]
    # Second tool round to have more cut positions.
    calls2 = [
        {"id": "c2x", "type": "function", "function": {"name": "read_file", "arguments": '{"path":"x"}'}},
        {"id": "c2y", "type": "function", "function": {"name": "read_file", "arguments": '{"path":"y"}'}},
    ]
    chat_store.append_message(cid, "user", "second question")
    m_a2 = chat_store.append_message(cid, "assistant", "calling again", stats={"tool_calls": calls2})
    chat_store.append_message(cid, "tool", "X", tool_call_id="c2x")
    chat_store.append_message(cid, "tool", "Y", tool_call_id="c2y")
    chat_store.append_message(cid, "assistant", "second done")

    source = chat_store.get_conversation(cid)
    for idx, target in enumerate(source["messages"]):
        branch = chat_store.branch_conversation(cid, target["id"], title=f"cut {target['id']}")
        try:
            _assert_meta_matches(branch, source, project_id=project["id"])
            assert_strict_pairing(to_openai_history(branch["messages"]))
            # Never copy rows beyond the cutoff (branch re-inserts fresh message ids).
            assert len(branch["messages"]) <= idx + 1
        finally:
            chat_store.delete_conversation(branch["id"])

    # Cut right after assistant(tool_calls) of round 2: its unanswered tool_calls stripped, no orphan tool.
    b_mid = chat_store.branch_conversation(cid, m_a2["id"])
    msgs = b_mid["messages"]
    assert msgs[-1]["content"] == "calling again"
    assert "tool_calls" not in (msgs[-1].get("stats") or {})
    assert not any(m["role"] == "tool" and m["tool_call_id"] in {"c2x", "c2y"} for m in msgs)


# ---------------------------------------------------------------------------
# Strict bool validation on HTTP endpoints
# ---------------------------------------------------------------------------


def test_truncate_after_strict_bool_over_http(isolated_chats_db):
    app = FastAPI()
    app.include_router(chats_api.router)
    client = TestClient(app)

    cid = chat_store.create_conversation("bool-test")["id"]
    m1 = chat_store.append_message(cid, "user", "hello")
    chat_store.append_message(cid, "assistant", "world")
    chat_store.append_message(cid, "user", "later")

    for bad in ("false", "true", 0, 1, None):
        resp = client.patch(
            f"/api/chats/{cid}/messages/{m1['id']}",
            json={"content": "edited", "truncate_after": bad},
        )
        assert resp.status_code == 400, (bad, resp.text)
        unchanged = chat_store.get_conversation(cid)["messages"]
        assert len(unchanged) == 3
        assert unchanged[0]["content"] == "hello"

    # Default (omitted) and explicit True truncate following rows.
    ok_true = client.patch(f"/api/chats/{cid}/messages/{m1['id']}", json={"content": "edited", "truncate_after": True})
    assert ok_true.status_code == 200, ok_true.text
    assert len(chat_store.get_conversation(cid)["messages"]) == 1

    # Rebuild and check False keeps trailing messages, omitted defaults True.
    chat_store.append_message(cid, "assistant", "reply2")
    chat_store.append_message(cid, "user", "tail")
    ok_false = client.patch(f"/api/chats/{cid}/messages/{m1['id']}", json={"content": "edited2", "truncate_after": False})
    assert ok_false.status_code == 200
    assert len(chat_store.get_conversation(cid)["messages"]) == 3

    ok_default = client.patch(f"/api/chats/{cid}/messages/{m1['id']}", json={"content": "edited3"})
    assert ok_default.status_code == 200
    assert len(chat_store.get_conversation(cid)["messages"]) == 1


def test_skills_enabled_strict_bool_over_http(isolated_chats_db):
    app = FastAPI()
    app.include_router(skills_api.router)
    client = TestClient(app)

    for bad in ("false", "true", 0, 1, None, []):
        resp = client.post("/api/skills", json={"name": f"skill-bad-{len(str(bad))}", "enabled": bad})
        assert resp.status_code == 400, (bad, resp.text)
    assert chat_store.list_skills() == []

    t = client.post("/api/skills", json={"name": "skill-true", "enabled": True})
    assert t.status_code == 200 and t.json()["enabled"] is True
    f = client.post("/api/skills", json={"name": "skill-false", "enabled": False})
    assert f.status_code == 200 and f.json()["enabled"] is False
    d = client.post("/api/skills", json={"name": "skill-default"})
    assert d.status_code == 200 and d.json()["enabled"] is True
