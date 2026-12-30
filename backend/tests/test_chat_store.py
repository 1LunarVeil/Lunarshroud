from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing

import pytest
from core import chat_store


@pytest.fixture
def chats(monkeypatch, tmp_path):
    db = tmp_path / "chats.db"
    monkeypatch.setattr(chat_store, "CHATS_DB", db)
    monkeypatch.setattr(chat_store, "_initialized_paths", set())
    chat_store.init_db()
    return chat_store


def test_conversation_crud_and_param_allow_list(chats):
    conversation = chats.create_conversation(
        title="  Hello  ",
        instance_id="inst-1",
        model="D:/models/a.gguf",
        params={
            "system": "be concise",
            "temperature": 0.6,
            "not_allowed": "ignored",
        },
    )
    assert conversation["title"] == "Hello"
    assert conversation["params"] == {"system": "be concise", "temperature": 0.6}
    assert conversation["message_count"] == 0

    listed = chats.list_conversations()
    assert [item["id"] for item in listed] == [conversation["id"]]

    detail = chats.get_conversation(conversation["id"])
    assert detail["messages"] == []

    updated = chats.update_conversation(
        conversation["id"], {"title": "Renamed", "params": {"max_tokens": 128}}
    )
    assert updated["title"] == "Renamed"
    assert updated["params"] == {"max_tokens": 128}

    assert chats.delete_conversation(conversation["id"]) is True
    assert chats.list_conversations() == []
    with pytest.raises(KeyError):
        chats.get_conversation(conversation["id"])


def test_messages_auto_title_order_and_delete(chats):
    conversation = chats.create_conversation()
    user = chats.append_message(conversation["id"], "user", "  explain   SQLite  ")
    assistant = chats.append_message(
        conversation["id"], "assistant", "SQLite is...", {"predicted_n": 12}
    )

    detail = chats.get_conversation(conversation["id"])
    assert detail["title"] == "explain SQLite"
    assert [message["id"] for message in detail["messages"]] == [user["id"], assistant["id"]]
    assert detail["messages"][1]["stats"] == {"predicted_n": 12}

    assert chats.delete_message(conversation["id"], assistant["id"]) is True
    assert chats.delete_message(conversation["id"], assistant["id"]) is False
    assert [message["role"] for message in chats.get_conversation(conversation["id"])["messages"]] == ["user"]


def test_message_cap_refuses_new_message_without_deleting_old(chats, monkeypatch):
    monkeypatch.setattr(chat_store, "MAX_MESSAGES_PER_CONVERSATION", 3)
    conversation = chats.create_conversation(title="bounded")
    for index in range(3):
        chats.append_message(conversation["id"], "user", f"m{index}")

    with pytest.raises(ValueError, match="message limit"):
        chats.append_message(conversation["id"], "user", "overflow")

    messages = chats.get_conversation(conversation["id"])["messages"]
    assert [message["content"] for message in messages] == ["m0", "m1", "m2"]


def test_conversation_cap_refuses_new_conversation_without_deleting_old(chats, monkeypatch):
    monkeypatch.setattr(chat_store, "MAX_CONVERSATIONS", 2)
    first = chats.create_conversation(title="first")
    second = chats.create_conversation(title="second")

    with pytest.raises(ValueError, match="conversation limit"):
        chats.create_conversation(title="third")

    ids = {item["id"] for item in chats.list_conversations()}
    assert ids == {first["id"], second["id"]}


def test_edit_message_truncates_later_turns(chats):
    conversation = chats.create_conversation(title="edit")
    user = chats.append_message(conversation["id"], "user", "original")
    assistant = chats.append_message(conversation["id"], "assistant", "answer")
    chats.append_message(conversation["id"], "user", "follow up")

    result = chats.update_message(conversation["id"], user["id"], "edited")
    assert result["message"]["content"] == "edited"
    assert result["deleted"] == 2
    detail = chats.get_conversation(conversation["id"])
    assert [message["content"] for message in detail["messages"]] == ["edited"]

    # Without truncation the later assistant turn is kept (assistant fix-ups).
    kept = chats.append_message(conversation["id"], "assistant", "second")
    result = chats.update_message(
        conversation["id"], kept["id"], "second edited", truncate_after=False
    )
    assert result["deleted"] == 0
    assert len(chats.get_conversation(conversation["id"])["messages"]) == 2
    with pytest.raises(KeyError):
        chats.update_message(conversation["id"], assistant["id"], "missing")
    with pytest.raises(ValueError):
        chats.update_message(conversation["id"], kept["id"], 42)

    auto = chats.create_conversation()
    first = chats.append_message(auto["id"], "user", "old automatic title")
    result = chats.update_message(auto["id"], first["id"], "new automatic title")
    assert result["conversation_title"] == "new automatic title"
    assert chats.get_conversation(auto["id"])["title"] == "new automatic title"

    manual = chats.create_conversation(title="keep me")
    first = chats.append_message(manual["id"], "user", "message")
    result = chats.update_message(manual["id"], first["id"], "changed message")
    assert result["conversation_title"] == "keep me"
    assert chats.get_conversation(manual["id"])["title"] == "keep me"


def test_branch_conversation_copies_prefix(chats):
    source = chats.create_conversation(
        title="source", model="m.gguf", params={"temperature": 0.4}
    )
    first = chats.append_message(source["id"], "user", "one")
    second = chats.append_message(source["id"], "assistant", "two", {"predicted_n": 2})
    chats.append_message(source["id"], "user", "three")

    branch = chats.branch_conversation(source["id"], second["id"])
    assert branch["id"] != source["id"]
    assert branch["title"] == "source · 分支"
    assert branch["model"] == "m.gguf"
    assert branch["params"] == {"temperature": 0.4}
    assert [message["content"] for message in branch["messages"]] == ["one", "two"]
    assert branch["messages"][1]["stats"] == {"predicted_n": 2}
    assert branch["messages"][0]["id"] != first["id"]

    # The source thread is untouched.
    assert len(chats.get_conversation(source["id"])["messages"]) == 3

    full = chats.branch_conversation(source["id"], title="custom")
    assert full["title"] == "custom"
    assert len(full["messages"]) == 3
    with pytest.raises(KeyError):
        chats.branch_conversation(source["id"], 999_999)


def test_attachments_persist_branch_edit_and_cascade(chats):
    conversation = chats.create_conversation()
    message = chats.append_message(
        conversation["id"],
        "user",
        "",
        attachments=[
            {"name": "logs\\app.log", "content": "line one\nline two", "size": 999},
        ],
    )
    assert message["attachments"][0]["name"] == "app.log"
    assert message["attachments"][0]["size"] == len(b"line one\nline two")
    # Attachment-only first turns still get a useful automatic title.
    assert chats.get_conversation(conversation["id"])["title"] == "app.log"

    detail = chats.get_conversation(conversation["id"])
    assert len(detail["messages"][0]["attachments"]) == 1
    branch = chats.branch_conversation(conversation["id"], message["id"])
    assert branch["messages"][0]["attachments"][0]["content"] == "line one\nline two"

    edited = chats.update_message(conversation["id"], message["id"], "look at this")
    assert edited["message"]["attachments"][0]["name"] == "app.log"
    assert edited["conversation_title"] == "look at this"

    chats.delete_conversation(conversation["id"])
    with closing(sqlite3.connect(chats._db_path())) as conn:
        assert conn.execute("SELECT COUNT(*) FROM attachments").fetchone()[0] == 1


def test_attachment_limits_and_validation(chats, monkeypatch):
    conversation = chats.create_conversation(title="limits")
    assert (
        chats.append_message(
            conversation["id"], "user", "ok", attachments=[{"name": "a.txt", "content": "x"}]
        )["attachments"][0]["name"]
        == "a.txt"
    )
    with pytest.raises(ValueError):
        chats.append_message(
            conversation["id"], "assistant", "x", attachments=[{"name": "a", "content": "x"}]
        )
    with pytest.raises(ValueError):
        chats.append_message(conversation["id"], "user", "x", attachments="bad")
    with pytest.raises(ValueError):
        chats.append_message(
            conversation["id"], "user", "x", attachments=[{"name": "", "content": "x"}]
        )
    with pytest.raises(ValueError):
        chats.append_message(
            conversation["id"], "user", "x", attachments=[{"name": "a", "content": "a\x00b"}]
        )
    with pytest.raises(ValueError):
        chats.append_message(
            conversation["id"], "user", "x", attachments=[{"name": "a", "content": "\ud800"}]
        )

    monkeypatch.setattr(chat_store, "MAX_ATTACHMENTS_PER_MESSAGE", 2)
    with pytest.raises(ValueError):
        chats.append_message(
            conversation["id"],
            "user",
            "x",
            attachments=[{"name": f"{i}.txt", "content": "x"} for i in range(3)],
        )
    monkeypatch.setattr(chat_store, "MAX_ATTACHMENT_CHARS", 4)
    with pytest.raises(ValueError):
        chats.append_message(
            conversation["id"], "user", "x", attachments=[{"name": "a", "content": "12345"}]
        )
    monkeypatch.setattr(chat_store, "MAX_MESSAGE_ATTACHMENT_CHARS", 6)
    with pytest.raises(ValueError):
        chats.append_message(
            conversation["id"],
            "user",
            "x",
            attachments=[
                {"name": "a", "content": "1234"},
                {"name": "b", "content": "5678"},
            ],
        )
    monkeypatch.setattr(chat_store, "MAX_CONVERSATION_ATTACHMENT_CHARS", 3)
    with pytest.raises(ValueError):
        chats.append_message(
            conversation["id"], "user", "x", attachments=[{"name": "a", "content": "1234"}]
        )


def test_search_conversations_titles_messages_and_attachments(chats):
    deploy = chats.create_conversation(title="Deploy notes")
    chats.append_message(deploy["id"], "user", "alpha beta gamma")
    attachment_message = chats.append_message(
        deploy["id"],
        "user",
        "",
        attachments=[{"name": "error.log", "content": "segfault at 0x42"}],
    )
    other = chats.create_conversation(title="Other")
    chats.append_message(other["id"], "assistant", "unrelated answer")

    by_title = chats.search_conversations("Deploy")
    assert [item["id"] for item in by_title] == [deploy["id"]]
    assert by_title[0]["match_type"] == "title"

    by_message = chats.search_conversations("alpha")
    assert by_message[0]["id"] == deploy["id"]
    assert by_message[0]["match_type"] == "message"
    assert by_message[0]["role"] == "user"
    assert "alpha beta" in by_message[0]["snippet"]

    by_attachment = chats.search_conversations("segfault")
    assert by_attachment[0]["match_type"] == "attachment"
    assert by_attachment[0]["attachment_name"] == "error.log"
    assert by_attachment[0]["message_id"] == attachment_message["id"]
    assert "segfault" in by_attachment[0]["snippet"]

    by_name = chats.search_conversations("error.log")
    assert by_name[0]["attachment_name"] == "error.log"
    assert by_name[0]["snippet"].startswith("error.log: ")
    assert "segfault" in by_name[0]["snippet"]

    assert chats.search_conversations("missing") == []
    assert chats.search_conversations("   ") == []
    assert len(chats.search_conversations("Deploy", limit=1)) == 1


def test_search_treats_like_wildcards_literally(chats):
    percent = chats.create_conversation(title="percent")
    chats.append_message(percent["id"], "user", "100% done")
    underscore = chats.create_conversation(title="underscore")
    chats.append_message(underscore["id"], "user", "alpha_beta")
    wildcard = chats.create_conversation(title="wildcard")
    chats.append_message(wildcard["id"], "user", "alphaXbeta")

    assert [item["id"] for item in chats.search_conversations("%")] == [percent["id"]]
    assert [item["id"] for item in chats.search_conversations("_")] == [underscore["id"]]


def test_the_prompt_library_store_functions_are_gone(chats):
    """The prompt library was removed whole on 2026-11-30.

    It solved a problem the product does not have — reusable text has projects,
    per-conversation system prompts and the model's own memory notes — while it
    occupied a permanent strip under every transcript. Retiring it means retiring
    the **store layer** too: leaving `create_prompt` alive next to a deleted route
    is how a repository accumulates a feature museum (§2.49).

    The `prompts` table stays in the schema on purpose (destroying rows helps
    nobody), so the assertion is about the functions, not the table.
    """
    for name in (
        "list_prompts",
        "create_prompt",
        "update_prompt",
        "delete_prompt",
    ):
        assert not hasattr(chats, name), (
            f"chat_store.{name} still exists; the prompt library was deleted and a "
            "half-removed channel is what this gate exists to catch"
        )


def test_validation_rejects_bad_input(chats):
    conversation = chats.create_conversation()
    with pytest.raises(ValueError):
        chats.append_message(conversation["id"], "tool", "x")
    with pytest.raises(ValueError):
        chats.append_message(conversation["id"], "user", 123)
    with pytest.raises(ValueError):
        chats.append_message(conversation["id"], "user", "x" * 200_001)
    with pytest.raises(ValueError):
        chats.create_conversation(params={"temperature": "hot"})
    with pytest.raises(ValueError):
        chats.create_conversation(params="bad")
    with pytest.raises(KeyError):
        chats.append_message("missing", "user", "x")


def test_assistant_can_complete_a_user_turn_at_the_message_cap(chats, monkeypatch):
    """The last user turn must be answerable even when the cap is reached.

    Otherwise a 500-message conversation accepts the user prompt and then drops
    the generated answer because the assistant append is rejected.
    """
    monkeypatch.setattr(chat_store, "MAX_MESSAGES_PER_CONVERSATION", 3)
    conversation = chats.create_conversation(title="paired")
    chats.append_message(conversation["id"], "user", "u0")
    chats.append_message(conversation["id"], "assistant", "a0")
    chats.append_message(conversation["id"], "user", "u1")

    answer = chats.append_message(conversation["id"], "assistant", "a1")

    messages = chats.get_conversation(conversation["id"])["messages"]
    assert [message["content"] for message in messages] == ["u0", "a0", "u1", "a1"]
    assert messages[-1]["id"] == answer["id"]


def test_pinned_conversations_sort_first_without_losing_recency(chats):
    """置顶优先，其次才是最近更新。

    顺序错了不会报错，只会让用户每天多点几下滑动 —— 所以必须由测试钉住。
    """
    old = chats.create_conversation(title="old")
    new = chats.create_conversation(title="new")
    # 让 new 明确比 old 新
    with closing(sqlite3.connect(chats._db_path())) as conn:
        with conn:
            conn.execute(
                "UPDATE conversations SET updated_at = ? WHERE id = ?", (1000.0, old["id"])
            )
            conn.execute(
                "UPDATE conversations SET updated_at = ? WHERE id = ?", (2000.0, new["id"])
            )

    assert [item["title"] for item in chats.list_conversations()] == ["new", "old"]
    assert chats.get_conversation(old["id"])["pinned"] is False

    pinned = chats.update_conversation(old["id"], {"pinned": True})
    assert pinned["pinned"] is True
    # 置顶不改 updated_at：否则"取消置顶"会偷偷把它提到最前
    assert pinned["updated_at"] == 1000.0
    assert [item["title"] for item in chats.list_conversations()] == ["old", "new"]

    unpinned = chats.update_conversation(old["id"], {"pinned": False})
    assert unpinned["pinned"] is False
    assert [item["title"] for item in chats.list_conversations()] == ["new", "old"]


def test_pinned_only_accepts_real_booleans(chats):
    conversation = chats.create_conversation(title="strict")
    for bad in ("true", 1, 0, None, []):
        with pytest.raises(ValueError, match="pinned must be a boolean"):
            chats.update_conversation(conversation["id"], {"pinned": bad})


def test_existing_database_gains_the_pinned_column(chats):
    """旧库没有 pinned 列：惰性迁移必须补上，且老会话默认不置顶。

    没有这条，升级后的第一次 ``SELECT *`` 读不了 pinned，列表排序直接抛错。
    """
    path = chats._db_path()
    with closing(sqlite3.connect(path)) as conn:
        with conn:
            conn.execute("DROP TABLE conversations")
            conn.execute(
                """
                CREATE TABLE conversations (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL DEFAULT '',
                    instance_id TEXT,
                    model TEXT,
                    params_json TEXT NOT NULL DEFAULT '{}',
                    knowledge_base_id TEXT,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                "INSERT INTO conversations (id, title, created_at, updated_at) "
                "VALUES ('legacy', 'legacy chat', 1.0, 1.0)"
            )
    chats._initialized_paths.clear()
    chats.init_db()

    listed = chats.list_conversations()
    assert [item["id"] for item in listed] == ["legacy"]
    assert listed[0]["pinned"] is False
    assert chats.update_conversation("legacy", {"pinned": True})["pinned"] is True


def test_purge_by_age_and_count_never_deletes_pinned(chats):
    """按时间/数量清理必须跳过置顶：钉住就是为了不被自动规则带走。"""
    now = time.time()
    ids = {}
    # 40 天前（置顶）/ 45 天前（未置顶）/ 1 天前。用真实 now 做基准，避免把
    # time.time patch 掉之后连 append_message 里的自动 updated_at 一起失真。
    for name, age_days in (("pinned-old", 40), ("stale", 45), ("recent", 1)):
        created = chats.create_conversation(title=name)
        ids[name] = created["id"]
        with closing(sqlite3.connect(chats._db_path())) as conn:
            with conn:
                conn.execute(
                    "UPDATE conversations SET updated_at = ? WHERE id = ?",
                    (now - age_days * 86_400, created["id"]),
                )
    chats.update_conversation(ids["pinned-old"], {"pinned": True})

    # 超过 30 天的有两条，但置顶那条必须留下 → 只删 stale 一个
    assert chats.purge_conversations(older_than_days=30)["deleted"] == 1
    assert {item["title"] for item in chats.list_conversations()} == {
        "pinned-old",
        "recent",
    }

    # 数量：只留最近 1 个未置顶会话；置顶项无论如何保留
    assert chats.purge_conversations(keep=1)["deleted"] == 0
    assert {item["title"] for item in chats.list_conversations()} == {
        "pinned-old",
        "recent",
    }


def test_purge_requires_at_least_one_rule(chats):
    chats.create_conversation(title="keep me")
    with pytest.raises(ValueError, match="older_than_days or keep"):
        chats.purge_conversations()
    # 清空全部必须走 clear_conversations，而不是"两个参数都不传"
    assert len(chats.list_conversations()) == 1
    for bad in (-1, "30", True):
        with pytest.raises(ValueError):
            chats.purge_conversations(older_than_days=bad)
    with pytest.raises(ValueError):
        chats.purge_conversations(keep=-1)
    with pytest.raises(ValueError):
        chats.purge_conversations(keep="5")


def test_export_round_trips_through_import(chats):
    """导出再导入必须得到一条内容相同的会话，且是一份**新**记录。"""
    source = chats.create_conversation(
        title="round trip",
        model="m.gguf",
        params={"temperature": 0.3},
    )
    user = chats.append_message(
        source["id"],
        "user",
        "",
        attachments=[{"name": "notes.txt", "content": "attachment body"}],
    )
    chats.append_message(
        source["id"],
        "assistant",
        "answer",
        {"predicted_n": 7, "sources": [{"number": 1, "title": "doc"}]},
        reasoning="thought process",
    )

    payload = chats.export_conversation(source["id"])
    assert payload["format"] == "lunarshroud-chat"
    assert payload["version"] == 1

    imported = chats.import_conversation(payload)
    assert imported["id"] != source["id"]
    assert imported["title"] == "round trip"
    assert imported["model"] == "m.gguf"
    assert imported["params"] == {"temperature": 0.3}
    assert imported["pinned"] is False
    assert imported["message_count"] == 2
    assert imported["messages"][0]["attachments"][0]["content"] == "attachment body"
    assert imported["messages"][1]["reasoning"] == "thought process"
    assert imported["messages"][1]["stats"]["sources"][0]["title"] == "doc"
    # 原会话不受影响
    assert len(chats.get_conversation(source["id"])["messages"]) == 2
    # user 变量只是确保自动标题规则没有因为导入而改变
    assert user["id"] != imported["messages"][0]["id"]

    # 空标题 + 第一条是用户消息 → 用消息内容自动取标题（与 append_message 一致）
    payload["conversation"]["title"] = ""
    again = chats.import_conversation(payload)
    assert again["title"] == "notes.txt"


def test_import_rejects_malformed_payloads_without_partial_writes(chats):
    """畸形导入必须整段拒绝，绝不留下半截会话。"""
    base = {
        "format": "lunarshroud-chat",
        "version": 1,
        "conversation": {
            "title": "x",
            "messages": [
                {"role": "user", "content": "ok"},
                {"role": "assistant", "content": "fine"},
            ],
        },
    }
    before = len(chats.list_conversations())
    for payload, match in (
        ({"format": "other", "version": 1, "conversation": {}}, "unsupported import format"),
        ({"format": "lunarshroud-chat", "version": 0, "conversation": {}}, "version"),
        ({"format": "lunarshroud-chat", "version": 1}, "no conversation"),
        (
            {"format": "lunarshroud-chat", "version": 1, "conversation": {"messages": []}},
            "no messages",
        ),
        (
            {
                "format": "lunarshroud-chat",
                "version": 1,
                "conversation": {"messages": [{"role": "robot", "content": "x"}]},
            },
            "role",
        ),
        (
            # `tool` 是合法角色（export 会导出工具调用链），但必须带配对键。
            # 这条以前用 role="tool" 来断言"非法角色"，把"工具消息导不回来"
            # 这个真实缺陷钉成了正确行为（见下面的往返测试）。
            {
                "format": "lunarshroud-chat",
                "version": 1,
                "conversation": {"messages": [{"role": "tool", "content": "x"}]},
            },
            "tool_call_id",
        ),
        (
            {
                "format": "lunarshroud-chat",
                "version": 1,
                "conversation": {"messages": [{"role": "user", "content": 5}]},
            },
            "content",
        ),
        (
            {
                "format": "lunarshroud-chat",
                "version": 1,
                "conversation": {
                    "messages": [
                        {"role": "user", "content": "a"},
                        {"role": "user", "content": "b", "attachments": "nope"},
                    ]
                },
            },
            "attachments",
        ),
    ):
        with pytest.raises(ValueError, match=match):
            chats.import_conversation(payload)
    assert len(chats.list_conversations()) == before
    # 合法的那份仍然能导入（证明上面的拒绝不是因为把 base 改坏了）
    assert chats.import_conversation(base)["message_count"] == 2


def test_import_caps_message_count_before_writing(chats, monkeypatch):
    monkeypatch.setattr(chat_store, "MAX_MESSAGES_PER_CONVERSATION", 2)
    payload = {
        "format": "lunarshroud-chat",
        "version": 1,
        "conversation": {
            "title": "too many",
            "messages": [{"role": "user", "content": f"m{index}"} for index in range(3)],
        },
    }
    before = len(chats.list_conversations())
    with pytest.raises(ValueError, match="too many messages"):
        chats.import_conversation(payload)
    assert len(chats.list_conversations()) == before


def test_thinking_param_persists_and_is_validated(chats):
    """会话级的"思考模式"必须能存下来，且只接受三个哨兵值。

    为什么需要这条：它是 2026-10-30 那个"同一模型在 chat 页变笨"缺陷的修复
    的一部分 —— 用户的选则要能持久化，否则刷新后又回到默认，用户以为设置
    没生效。而放任任意字符串会让前端拿到不认识的值、静默回落默认。
    """
    conversation = chats.create_conversation(title="thinking")

    for value in ("on", "off", "auto"):
        updated = chats.update_conversation(conversation["id"], {"params": {"thinking": value}})
        assert updated["params"]["thinking"] == value

    for bad in ("maybe", "ON", 1, True, []):
        with pytest.raises(ValueError, match="thinking"):
            chats.update_conversation(conversation["id"], {"params": {"thinking": bad}})

    # 空值等同"没设置"，不写进 params（避免存一个空串让前端困惑）
    cleared = chats.update_conversation(conversation["id"], {"params": {"thinking": ""}})
    assert "thinking" not in cleared["params"]


# ---------------------------------------------------------------------------
# 2026-11-03 审计回归：非有限数、工具消息往返、图片额度
# ---------------------------------------------------------------------------


def test_non_finite_stats_are_refused_instead_of_poisoning_the_conversation(chats):
    """`stats` 里的 inf/NaN 必须被拒，而不是写进去再把整个会话变成 500。

    根因：`json.dumps` 默认 `allow_nan=True`，`Infinity` 能写进 `stats_json`、
    `json.loads` 也能读回来，但 Starlette 的 `JSONResponse.render` 用
    `allow_nan=False` → `ValueError: Out of range float values are not JSON
    compliant`。一条消息就能让 GET/PATCH/export/branch 永久 500，而界面上
    没有删除这条"有毒消息"的入口。

    红-绿：把 `_json_text` 的 `allow_nan=False` 去掉，本测试必红。
    """
    from fastapi.responses import JSONResponse

    conversation = chats.create_conversation(title="nan")
    for bad in (float("inf"), float("-inf"), float("nan")):
        with pytest.raises(ValueError, match="JSON-serializable"):
            chats.append_message(
                conversation["id"], "assistant", "hi", stats={"pps": bad}
            )

    # 正常数值仍然可以写，并且整条会话可以被 JSONResponse 渲染。
    chats.append_message(conversation["id"], "assistant", "ok", stats={"pps": 1.5})
    detail = chats.get_conversation(conversation["id"])
    assert detail["messages"][0]["stats"]["pps"] == 1.5
    JSONResponse(detail).render(detail)  # 不抛就算通过


def test_params_reject_numbers_that_cannot_be_floats(chats):
    """`10**400` 是合法 JSON 整数，但 `math.isfinite` 转 float 时抛 OverflowError。

    路由只捕获 ValueError，所以 OverflowError 会变成 500。红-绿：把
    `_normalize_params` 里的 try/except 去掉，本测试必红。
    """
    conversation = chats.create_conversation(title="huge")
    with pytest.raises(ValueError, match="finite"):
        chats.update_conversation(
            conversation["id"], {"params": {"temperature": 10**400}}
        )


def test_web_search_is_persisted_as_a_real_boolean(chats):
    """The conversation-level switch must survive a reload, and must be a real bool.

    This test used to cover `agent_mode` alongside `web_search`. `agent_mode` was
    **removed** on 2026-11-30: `chatToolDeclarations` had stopped reading it when
    the project model landed ("an authorized folder IS the Agent capability"), so
    the checkbox promised write/command access while changing nothing. The lesson
    it taught is still pinned: a conversation param that the UI writes must be in
    the `PARAM_KEYS` allow-list, or it is silently dropped ("check it, save, refresh,
    gone"), and a string `"false"` must never become an authorization decision
    because it is truthy in Python.

    The removal half matters too: `agent_mode` must now be *dropped* rather than
    persisted, so an old conversation cannot resurrect a switch no code reads.
    """
    conversation = chats.create_conversation(title="tools")
    updated = chats.update_conversation(
        conversation["id"], {"params": {"agent_mode": True, "web_search": False}}
    )
    assert updated["params"]["web_search"] is False
    assert "agent_mode" not in updated["params"], (
        "agent_mode is no longer a PARAM_KEY; it must not be persisted again"
    )

    # Read back through a fresh query: persistence, not just the return value.
    detail = chats.get_conversation(conversation["id"])
    assert detail["params"]["web_search"] is False

    with pytest.raises(ValueError, match="must be a boolean"):
        chats.update_conversation(
            conversation["id"], {"params": {"web_search": "false"}}
        )


def test_export_import_round_trip_preserves_tool_messages(chats):
    """导出再导入必须保住 `role="tool"` 与其配对键。

    浏览器端的工具调用链会落成 assistant(tool_calls) + tool(tool_call_id)。
    `import_conversation` 以前只认 system/user/assistant，于是"任何含工具调用
    的会话都导不回来"，而旧测试恰好用 role="tool" 来验证"非法角色"，把这个
    缺陷钉成了正确行为。

    红-绿：把导入的 role 集合改回 ROLES，本测试必红。
    """
    conversation = chats.create_conversation(title="tools")
    chats.append_message(conversation["id"], "user", "read a file")
    chats.append_message(
        conversation["id"],
        "assistant",
        "",
        stats={
            "tool_calls": [
                {"id": "call_1", "type": "function", "function": {"name": "read_file"}}
            ]
        },
    )
    chats.append_message(conversation["id"], "tool", "file body", tool_call_id="call_1")

    exported = chats.export_conversation(conversation["id"])
    roles = [m["role"] for m in exported["conversation"]["messages"]]
    assert roles == ["user", "assistant", "tool"]

    imported = chats.import_conversation(exported)
    imported_roles = [m["role"] for m in imported["messages"]]
    assert imported_roles == ["user", "assistant", "tool"]
    assert imported["messages"][-1]["tool_call_id"] == "call_1"
    assert imported["messages"][1]["stats"]["tool_calls"][0]["id"] == "call_1"


def test_branching_preserves_tool_call_id(chats):
    """分支必须复制 `tool_call_id`，否则回放时工具结果没有归属。

    红-绿：把 branch 的 INSERT 列去掉 tool_call_id，本测试必红。
    """
    conversation = chats.create_conversation(title="branch")
    chats.append_message(conversation["id"], "user", "hi")
    chats.append_message(
        conversation["id"],
        "assistant",
        "",
        stats={
            "tool_calls": [
                {"id": "call_1", "type": "function", "function": {"name": "read_file"}}
            ]
        },
    )
    chats.append_message(conversation["id"], "tool", "body", tool_call_id="call_1")

    source = chats.get_conversation(conversation["id"])
    last_id = source["messages"][-1]["id"]
    branch = chats.branch_conversation(conversation["id"], last_id)
    assert branch["messages"][-1]["tool_call_id"] == "call_1"


def test_a_normal_image_attachment_fits_even_though_it_exceeds_the_text_budget(chats):
    """图片额度必须与文本额度分开计算。

    `MAX_CONVERSATION_ATTACHMENT_CHARS`（2,000,000 字符）是**文本**额度；
    图片的声明上限是单图 8 MiB、单条消息 16 MiB，而前端允许 4 MiB 原图
    （base64 后约 5.34M 字符）。会话级检查以前把两者求和，于是**第一张
    正常照片**就被 "text attachments are too large" 拒掉，两条图片常量
    成了死代码。

    红-绿：把会话级检查改回对全部附件求和，本测试必红。
    """
    conversation = chats.create_conversation(title="img")
    payload = "data:image/png;base64," + "A" * 2_100_000
    assert len(payload) < chats.MAX_IMAGE_ATTACHMENT_CHARS

    chats.append_message(
        conversation["id"],
        "user",
        "look",
        attachments=[{"name": "a.png", "content": payload}],
    )
    detail = chats.get_conversation(conversation["id"])
    assert detail["messages"][0]["attachments"][0]["name"] == "a.png"


def test_oversized_image_attachment_is_refused_with_an_image_specific_message(chats):
    """超过单图上限时必须拒绝，且错误文案要说"图片"，不能笼统说"附件"。"""
    conversation = chats.create_conversation(title="img-big")
    payload = "data:image/png;base64," + "A" * (chats.MAX_IMAGE_ATTACHMENT_CHARS + 1)
    with pytest.raises(ValueError, match="image"):
        chats.append_message(
            conversation["id"],
            "user",
            "look",
            attachments=[{"name": "a.png", "content": payload}],
        )


def test_a_null_param_means_unset_and_must_not_block_conversation_creation(chats):
    """`params` 里的 `None` 是"没设置"，不是"类型错误"。

    2026-11-03 实测缺陷：前端 `DEFAULT_PARAMS.seed = null` 被原样提交，而
    `_normalize_params` 对所有数值键只做类型检查 —— `None` 不是 (int, float)，
    于是抛 `seed must be a number`。**新建会话 100% 失败**，而前端那条宽泛的
    i18n 正则把它翻译成"知识库设置无效"，用户根本没有知识库。

    红-绿：把 `_normalize_params` 里的 `elif value is None: continue` 删掉，
    本测试必红。
    """
    conversation = chats.create_conversation(
        title="",
        params={
            "system": "",
            "temperature": 0.7,
            "max_tokens": 2048,
            "top_p": 0.95,
            "top_k": 40,
            "repeat_penalty": 1.1,
            "seed": None,
            "thinking": "off",
        },
    )
    assert conversation["id"]
    # None 不落库，其余数值保留。
    assert "seed" not in conversation["params"]
    assert conversation["params"]["temperature"] == 0.7
    assert conversation["params"]["max_tokens"] == 2048

    # 真正的类型错误仍然必须拒绝（不能把 None 的豁免扩大成"什么都收"）。
    with pytest.raises(ValueError, match="must be an integer"):
        chats.create_conversation(title="bad", params={"seed": "abc"})


def test_conversation_params_validate_ranges_and_integers(chats):
    """Dirty sampling values must be refused at the boundary, never stored.

    P3 audit: max_tokens:-5 / temperature:99 / top_p:-3 were accepted with 200
    and forwarded to llama-server; once stored they also locked the inspector's
    save button. Conversation params now share chat_presets' range table.
    """
    conversation = chats.create_conversation(title="ranges")
    original = conversation["params"]
    cases = [
        ({"max_tokens": -5}, "max_tokens must be between"),
        ({"max_tokens": 0}, "max_tokens must be between"),
        ({"max_tokens": 1.5}, "max_tokens must be an integer"),
        ({"max_tokens": 1_048_577}, "max_tokens must be between"),
        ({"temperature": 99}, "temperature must be between"),
        ({"temperature": -0.1}, "temperature must be between"),
        ({"temperature": float("nan")}, "finite"),
        ({"temperature": float("inf")}, "finite"),
        ({"temperature": True}, "temperature must be a number"),
        ({"top_p": -3}, "top_p must be between"),
        ({"top_p": 1.1}, "top_p must be between"),
        ({"top_k": 2.5}, "top_k must be an integer"),
        ({"top_k": -1}, "top_k must be between"),
        ({"top_k": 1001}, "top_k must be between"),
        ({"min_p": 4.0}, "min_p must be between"),
        ({"repeat_penalty": 0.05}, "repeat_penalty must be between"),
        ({"repeat_penalty": 5.01}, "repeat_penalty must be between"),
        ({"seed": -999}, "seed must be between"),
        ({"seed": 2**53}, "seed must be between -1 and 9007199254740991"),
        ({"seed": 1.5}, "seed must be an integer"),
        ({"seed": True}, "seed must be an integer"),
        ({"thinking": "maybe"}, "thinking must be"),
    ]
    for params, fragment in cases:
        with pytest.raises(ValueError, match=fragment):
            chats.update_conversation(conversation["id"], {"params": params})
        assert chats.get_conversation(conversation["id"])["params"] == original

    # The same validation applies on create (no row is written on failure).
    with pytest.raises(ValueError, match="max_tokens must be between"):
        chats.create_conversation(title="bad", params={"max_tokens": -5})
    assert [item["title"] for item in chats.list_conversations()] == ["ranges"]

    # Valid boundaries remain accepted, including the long-system and seed
    # limits that presets promise.
    lower = {
        "temperature": 0,
        "top_p": 0,
        "top_k": 0,
        "min_p": 0,
        "repeat_penalty": 0.1,
        "max_tokens": 1,
        "seed": -1,
        "system": "中" * 20_000,
    }
    saved = chats.update_conversation(conversation["id"], {"params": lower})
    assert saved["params"]["temperature"] == 0
    assert saved["params"]["top_k"] == 0
    assert saved["params"]["seed"] == -1
    assert saved["params"]["system"] == "中" * 20_000

    upper = {
        "temperature": 5,
        "top_p": 1,
        "top_k": 1000,
        "min_p": 1,
        "repeat_penalty": 5,
        "max_tokens": 1_048_576,
        "seed": 2**53 - 1,
    }
    saved = chats.update_conversation(conversation["id"], {"params": upper})
    assert saved["params"]["temperature"] == 5
    assert saved["params"]["top_p"] == 1
    assert saved["params"]["top_k"] == 1000
    assert saved["params"]["min_p"] == 1
    assert saved["params"]["repeat_penalty"] == 5
    assert saved["params"]["max_tokens"] == 1_048_576
    assert saved["params"]["seed"] == 2**53 - 1


def test_long_system_limit_and_params_byte_budget_reject_without_truncation(
    chats, monkeypatch
):
    with pytest.raises(ValueError, match="system must be at most 20000"):
        chats.create_conversation(title="long", params={"system": "s" * 20_001})
    assert chats.list_conversations() == []

    conversation = chats.create_conversation(
        title="ok", params={"system": "中" * 20_000}
    )
    assert conversation["params"]["system"] == "中" * 20_000

    with pytest.raises(ValueError, match="system must be at most 20000"):
        chats.update_conversation(
            conversation["id"], {"params": {"system": "s" * 20_001}}
        )
    assert (
        chats.get_conversation(conversation["id"])["params"]["system"]
        == "中" * 20_000
    )

    monkeypatch.setattr(chat_store, "MAX_PARAMS_BYTES", 1024)
    with pytest.raises(ValueError, match="params is too large"):
        chats.update_conversation(
            conversation["id"], {"params": {"system": "s" * 2000}}
        )
    with pytest.raises(ValueError, match="params is too large"):
        chats.create_conversation(title="too big", params={"system": "s" * 2000})
    assert [item["title"] for item in chats.list_conversations()] == ["ok"]


def test_worst_case_allowed_params_fit_the_256k_budget(chats):
    """The session budget must cover every legal combination of allowed fields.

    20,000 NUL characters expand to 6 bytes each in JSON; the three whitelists
    at their individual maxima add ~77 KB more. 128 KiB would not hold this,
    256 KiB does — and it is still a hard per-conversation bound.
    """
    params = {
        "system": "\x00" * 20_000,
        "enabled_tools": ["\x00" * chats.MAX_ENABLED_TOOL_NAME_CHARS] * chats.MAX_ENABLED_TOOL_ENTRIES,
        "enabled_mcp_servers": ["\x00" * chats.MAX_ENABLED_TOOL_NAME_CHARS] * chats.MAX_ENABLED_TOOL_ENTRIES,
        "enabled_tool_packs": ["\x00" * 128] * chats.MAX_ENABLED_TOOL_ENTRIES,
        "skill_id": "\x00" * 64,
        "temperature": 5,
        "top_p": 1,
        "top_k": 1000,
        "min_p": 1,
        "repeat_penalty": 5,
        "max_tokens": 1_048_576,
        "seed": 2**53 - 1,
        "thinking": "on",
    }
    serialized = json.dumps(params, ensure_ascii=False).encode("utf-8")
    assert 128 * 1024 < len(serialized) < chats.MAX_PARAMS_BYTES
    assert chats.MAX_PARAMS_BYTES == 256 * 1024

    conversation = chats.create_conversation(title="worst case")
    saved = chats.update_conversation(conversation["id"], {"params": params})
    assert saved["params"]["system"] == params["system"]
    assert len(saved["params"]["enabled_tool_packs"]) == chats.MAX_ENABLED_TOOL_ENTRIES
    assert chats.get_conversation(conversation["id"])["params"] == saved["params"]


def test_existing_dirty_params_do_not_block_unrelated_updates(chats):
    """A legacy row with out-of-range values stays readable and title-editable.

    PATCH without ``params`` never re-validates the stored object; saving a new
    params object replaces the dirty values rather than being locked out.
    """
    conversation = chats.create_conversation(title="dirty")
    dirty = '{"max_tokens": -5, "temperature": 99, "top_p": -3}'
    with closing(sqlite3.connect(str(chats.CHATS_DB))) as conn:
        conn.execute(
            "UPDATE conversations SET params_json = ? WHERE id = ?",
            (dirty, conversation["id"]),
        )
        conn.commit()

    detail = chats.get_conversation(conversation["id"])
    assert detail["params"] == {"max_tokens": -5, "temperature": 99, "top_p": -3}

    renamed = chats.update_conversation(conversation["id"], {"title": "still editable"})
    assert renamed["title"] == "still editable"
    assert renamed["params"] == detail["params"]

    replaced = chats.update_conversation(
        conversation["id"], {"params": {"temperature": 0.5}}
    )
    assert replaced["params"] == {"temperature": 0.5}


# ---------------------------------------------------------------------------
# 多知识库绑定
# ---------------------------------------------------------------------------


def test_knowledge_base_ids_validation_matrix(chats):
    """畸形绑定必须在写入前变成可读 ValueError（路由翻成 400），不是 500。

    矩阵覆盖每个分支：非列表 / 非字符串项 / 超长 / 非法字符 / 超过上限。
    上限是 8（`MAX_KNOWLEDGE_BASES`），理由写在常量旁边：每库一次检索与一份
    提示预算，8 个 2k-token 的库已经吃掉典型本地模型上下文的一半。
    """
    conversation = chats.create_conversation(title="matrix")
    for bad, match in (
        (["kb_a"], None),  # 合法基线
        ("kb_a", "list of strings"),
        ({"a": 1}, "list of strings"),
        ([1], "only strings"),
        ([None], "only strings"),
        ([["kb_a"]], "only strings"),
        (["kb_" + "x" * 62], "1-64 characters"),
        (["kb_a!"], "1-64 characters"),
        (["kb a"], "1-64 characters"),
        ([""], "1-64 characters"),
        ([f"kb_{index}" for index in range(9)], "at most 8"),
    ):
        if match is None:
            chats.update_conversation(conversation["id"], {"knowledge_base_ids": bad})
            continue
        with pytest.raises(ValueError, match=match):
            chats.update_conversation(conversation["id"], {"knowledge_base_ids": bad})
    # 失败写入不改变已有绑定：8 个合法 id 仍然完整。
    eight = [f"kb_{index}" for index in range(8)]
    chats.update_conversation(conversation["id"], {"knowledge_base_ids": eight})
    assert chats.get_conversation(conversation["id"])["knowledge_base_ids"] == eight


def test_knowledge_base_ids_collapse_duplicates_in_first_occurrence_order(chats):
    conversation = chats.create_conversation(title="dedupe")
    updated = chats.update_conversation(
        conversation["id"],
        {"knowledge_base_ids": ["kb_b", "kb_a", "kb_b", "kb_c", "kb_a"]},
    )
    assert updated["knowledge_base_ids"] == ["kb_b", "kb_a", "kb_c"]
    # 主绑定 = 第一个出现项（镜像规则的下半截）。
    assert updated["knowledge_base_id"] == "kb_b"


def test_knowledge_binding_mirrors_both_ways(chats):
    """`knowledge_base_ids[0]` ⇄ `knowledge_base_id` 双向镜像。

    这条规则是旧客户端（只认单字符串）与新 UI（只认列表）**不会各说各话**的
    唯一原因。红-绿：把 `_conversation_knowledge_columns` 里的列表分支改成
    `primary = ids[-1]`，或删掉单字段分支的列表推导，本测试必红。
    """
    # 列表 → 单列镜像
    listed = chats.create_conversation(
        title="list first", knowledge_base_ids=["kb_one", "kb_two"]
    )
    assert listed["knowledge_base_ids"] == ["kb_one", "kb_two"]
    assert listed["knowledge_base_id"] == "kb_one"

    # 单字段 → 列表镜像
    single = chats.create_conversation(title="single first", knowledge_base_id="kb_solo")
    assert single["knowledge_base_ids"] == ["kb_solo"]
    assert single["knowledge_base_id"] == "kb_solo"

    # PATCH 单字段：列表跟着变成一项（不是保留旧的两项）
    patched = chats.update_conversation(listed["id"], {"knowledge_base_id": "kb_three"})
    assert patched["knowledge_base_id"] == "kb_three"
    assert patched["knowledge_base_ids"] == ["kb_three"]

    # PATCH 列表：单列跟着变成第一项
    patched = chats.update_conversation(listed["id"], {"knowledge_base_ids": ["kb_x", "kb_y"]})
    assert patched["knowledge_base_ids"] == ["kb_x", "kb_y"]
    assert patched["knowledge_base_id"] == "kb_x"

    # 解绑：空列表与空串都清空两列
    for clearing in ({"knowledge_base_ids": []}, {"knowledge_base_id": ""}, {"knowledge_base_id": None}):
        cleared = chats.update_conversation(listed["id"], clearing)
        assert cleared["knowledge_base_ids"] == []
        assert cleared["knowledge_base_id"] is None


def test_legacy_rows_read_as_a_single_element_list(chats):
    """旧库只有单列：读出来必须是 `[knowledge_base_id]`，不能是 `[]`。

    升级后用户已有的单库绑定不能凭空消失。红-绿：把
    `_conversation_knowledge_ids` 的回落分支删掉（只读新列），本测试必红。
    """
    conversation = chats.create_conversation(title="legacy", knowledge_base_id="kb_old")
    with closing(sqlite3.connect(chats._db_path())) as conn:
        with conn:
            conn.execute(
                "UPDATE conversations SET knowledge_base_ids = NULL WHERE id = ?",
                (conversation["id"],),
            )
    detail = chats.get_conversation(conversation["id"])
    assert detail["knowledge_base_id"] == "kb_old"
    assert detail["knowledge_base_ids"] == ["kb_old"]

    # 两列都空 → 空数组（"永远是数组"契约，前端不需要判空值）。
    bare = chats.create_conversation(title="bare")
    assert bare["knowledge_base_id"] is None
    assert bare["knowledge_base_ids"] == []


def test_existing_database_gains_the_knowledge_base_ids_column(chats):
    """旧 chats.db 没有 `knowledge_base_ids` 列：惰性迁移必须补上。

    用真实旧表结构（只有单列）重建 conversations 表、写入一条旧会话，再
    清掉初始化缓存让 `init_db()` 重跑迁移。断言 ALTER 真的执行了（新列可查），
    且旧行读出来是 `[单列值]`。
    """
    path = chats._db_path()
    with closing(sqlite3.connect(path)) as conn:
        with conn:
            conn.execute("DROP TABLE conversations")
            conn.execute(
                """
                CREATE TABLE conversations (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL DEFAULT '',
                    instance_id TEXT,
                    model TEXT,
                    params_json TEXT NOT NULL DEFAULT '{}',
                    knowledge_base_id TEXT,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                "INSERT INTO conversations "
                "(id, title, knowledge_base_id, created_at, updated_at) "
                "VALUES ('legacy', 'legacy chat', 'kb_pre_column', 1.0, 1.0)"
            )
    chats._initialized_paths.clear()
    chats.init_db()

    with closing(sqlite3.connect(path)) as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(conversations)")}
    assert "knowledge_base_ids" in columns

    listed = chats.list_conversations()
    assert [item["id"] for item in listed] == ["legacy"]
    assert listed[0]["knowledge_base_id"] == "kb_pre_column"
    assert listed[0]["knowledge_base_ids"] == ["kb_pre_column"]

    # 迁移后 PATCH 走列表：两列一起更新，旧值被替换而不是并存。
    updated = chats.update_conversation(
        "legacy", {"knowledge_base_ids": ["kb_new_a", "kb_new_b"]}
    )
    assert updated["knowledge_base_ids"] == ["kb_new_a", "kb_new_b"]
    assert updated["knowledge_base_id"] == "kb_new_a"
