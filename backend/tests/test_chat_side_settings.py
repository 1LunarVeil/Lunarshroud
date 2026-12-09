"""聊天侧设置：全局系统提示、上下文管理、首字超时、工具输出上限。

这些用例只碰纯函数与可注入的边界（分词器、摘要回调、假上游流），不需要真实
llama-server。路由如何调用这些函数由 ``test_chat_api.py`` 的端到端用例覆盖。
"""
from __future__ import annotations

import asyncio
import base64
import json
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import config as backend_config  # noqa: E402
from core import chat_context, chat_proxy, tool_output  # noqa: E402


def run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------------------
# 配置键：默认值 + 校验
# ---------------------------------------------------------------------------


def test_each_new_key_has_a_default_and_a_chinese_documented_purpose():
    defaults = backend_config.DEFAULT_CONFIG
    assert defaults["global_system_prompt"] == ""
    assert defaults["context_max_messages"] == 0
    assert defaults["context_truncate_percent"] == 0
    # 2026-12-07: `"auto"` is the shipped default — compression uses the model the
    # instance is already serving. An empty default meant the feature existed and
    # never fired, so "long conversations lose the beginning" had no remedy.
    assert defaults["context_compress_model"] == "auto"
    assert defaults["context_compress_threshold"] == 80
    assert defaults["first_token_timeout_ms"] == 120000
    assert defaults["tool_output_max_chars"] == 20000
    # validate_config 必须接受默认值本身。
    assert backend_config.validate_config(dict(defaults))


@pytest.mark.parametrize(
    "key, value",
    [
        ("global_system_prompt", 42),
        ("global_system_prompt", "x" * 20001),
        ("global_system_prompt", "bad\x00prompt"),
        ("context_max_messages", -1),
        ("context_max_messages", 501),
        ("context_max_messages", True),
        ("context_truncate_percent", 91),
        ("context_truncate_percent", "many"),
        ("context_compress_model", 7),
        ("context_compress_model", "x" * 257),
        ("context_compress_model", "bad\nmodel"),
        ("context_compress_threshold", 0),
        ("context_compress_threshold", 101),
        ("first_token_timeout_ms", -1),
        ("first_token_timeout_ms", 600001),
        ("tool_output_max_chars", -1),
        ("tool_output_max_chars", 200001),
    ],
)
def test_invalid_values_are_rejected(key, value):
    cfg = {**backend_config.DEFAULT_CONFIG, key: value}
    with pytest.raises(ValueError):
        backend_config.validate_config(cfg)


def test_valid_values_are_accepted():
    cfg = {
        **backend_config.DEFAULT_CONFIG,
        "global_system_prompt": "Be concise.\nPrefer tables.",
        "context_max_messages": 40,
        "context_truncate_percent": 25,
        "context_compress_model": "qwen3.5-4b",
        "context_compress_threshold": 60,
        "first_token_timeout_ms": 5000,
        "tool_output_max_chars": 8000,
    }
    validated = backend_config.validate_config(cfg)
    assert validated["context_max_messages"] == 40
    assert validated["context_compress_model"] == "qwen3.5-4b"


# ---------------------------------------------------------------------------
# 全局系统提示：后端是唯一组装者
# ---------------------------------------------------------------------------


def _patch_config(monkeypatch, **overrides):
    cfg = {**backend_config.DEFAULT_CONFIG, **overrides}
    monkeypatch.setattr(backend_config, "get_config", lambda: cfg)
    return cfg


def test_global_prompt_is_prepended_before_the_conversation_prompt(monkeypatch):
    from api import chat as chat_api

    _patch_config(monkeypatch, global_system_prompt="Global rules.")
    payload = {
        "messages": [
            {"role": "system", "content": "Conversation rules."},
            {"role": "user", "content": "hi"},
        ]
    }
    assert chat_api._inject_global_system_prompt(payload) is True
    # 全局在前、会话自己的在后：越具体的越靠后，冲突时后者生效。
    assert payload["messages"][0] == {
        "role": "system",
        "content": "Global rules.\n\nConversation rules.",
    }
    assert len(payload["messages"]) == 2


def test_empty_global_prompt_changes_nothing(monkeypatch):
    from api import chat as chat_api

    _patch_config(monkeypatch, global_system_prompt="")
    payload = {"messages": [{"role": "user", "content": "hi"}]}
    assert chat_api._inject_global_system_prompt(payload) is False
    assert payload["messages"] == [{"role": "user", "content": "hi"}]


# ---------------------------------------------------------------------------
# 条数截断 + 压缩
# ---------------------------------------------------------------------------


def test_limit_messages_keeps_the_system_prompt_and_the_last_message():
    messages = [{"role": "system", "content": "s"}] + [
        {"role": "user", "content": str(index)} for index in range(9)
    ]
    kept, dropped = chat_context.limit_messages(messages, 4)
    assert kept[0]["role"] == "system"
    assert kept[-1]["content"] == "8"
    assert len(kept) == 4
    assert dropped == 6
    # 0 = 不限
    same, none_dropped = chat_context.limit_messages(messages, 0)
    assert same == messages and none_dropped == 0


def test_limit_messages_always_keeps_the_prompt_that_was_just_sent():
    messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "q"}]
    kept, dropped = chat_context.limit_messages(messages, 1)
    assert kept == [{"role": "user", "content": "q"}]
    assert dropped == 1


def test_global_prompt_plus_compression_keeps_one_leading_system():
    messages = [{"role": "system", "content": "global + conversation"}] + [
        {"role": "user", "content": f"question {index}"} for index in range(8)
    ] + [{"role": "assistant", "content": "answer"}]

    async def summarize(older):
        return "the user asked eight things"

    compressed = run(chat_context.compress_messages(messages, summarize, keep_recent=4))
    assert compressed is not None
    systems = [message for message in compressed if message["role"] == "system"]
    assert len(systems) == 1, "chat templates expect a single leading system message"
    assert "global + conversation" in systems[0]["content"]
    assert "the user asked eight things" in systems[0]["content"]
    assert compressed[-1] == {"role": "assistant", "content": "answer"}
    assert len(compressed) < len(messages)


def test_compression_is_skipped_when_nothing_is_old_enough():
    async def summarize(older):  # pragma: no cover - must not run
        raise AssertionError("summarize must not be called")

    messages = [{"role": "user", "content": "a"}, {"role": "user", "content": "b"}]
    assert run(chat_context.compress_messages(messages, summarize, keep_recent=4)) is None


def test_fit_payload_applies_the_message_cap(monkeypatch):
    _patch_config(monkeypatch, context_max_messages=4)

    from core import chat_context as context_module

    async def count_tokens(client, base, inst, text):
        return max(1, len(text) // 4) if text else 0

    monkeypatch.setattr(chat_proxy, "count_chat_tokens", count_tokens)

    class Inst:
        params = {"ctx_size": 4096}
        host = "127.0.0.1"
        port = 8080

    messages = [{"role": "user", "content": "hi"} for _ in range(10)]
    payload = {"messages": list(messages)}
    dropped = run(chat_proxy.fit_payload_to_context(Inst(), payload))
    assert len(payload["messages"]) == 4
    assert dropped == 6
    assert context_module.context_size_of(Inst()) == 4096


def test_truncate_percent_shrinks_the_budget_actually_used(monkeypatch):
    async def count_tokens(client, base, inst, text):
        return max(1, len(text) // 4) if text else 0

    monkeypatch.setattr(chat_proxy, "count_chat_tokens", count_tokens)

    class Inst:
        params = {"ctx_size": 4096}
        host = "127.0.0.1"
        port = 8080

    # 11 条 200 字符 ≈ 550 token：远小于预算，但大于 10% 的裁剪预算。
    messages = [{"role": "user", "content": "x" * 200} for _ in range(11)]

    _patch_config(monkeypatch, context_truncate_percent=0)
    untouched = {"messages": list(messages)}
    assert run(chat_proxy.fit_payload_to_context(Inst(), untouched)) == 0

    _patch_config(monkeypatch, context_truncate_percent=90)
    trimmed = {"messages": list(messages)}
    assert run(chat_proxy.fit_payload_to_context(Inst(), trimmed)) > 0
    assert len(trimmed["messages"]) < len(messages)


def test_no_compression_model_reports_a_visible_reason(monkeypatch):
    from api import chat as chat_api

    cfg = _patch_config(monkeypatch, context_compress_model="")
    header = chat_api._context_note_header(2, cfg)
    assert "X-LunarShroud-Context-Note" in header
    encoded = header["X-LunarShroud-Context-Note"]
    padded = encoded + "=" * (-len(encoded) % 4)
    decoded = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
    assert decoded == {"notes": ["no-compression-model"]}
    # 没有裁剪就没有提示；配置了压缩模型也不该声称"没有模型"。
    assert chat_api._context_note_header(0, cfg) == {}
    assert chat_api._context_note_header(2, {**cfg, "context_compress_model": "m"}) == {}


# ---------------------------------------------------------------------------
# 首字超时
# ---------------------------------------------------------------------------


class _SlowUpstream:
    async def aiter_raw(self):
        await asyncio.sleep(0.5)
        yield b"late"


class _FastUpstream:
    async def aiter_raw(self):
        yield b"first"
        yield b"second"


def test_first_token_timeout_raises_a_readable_504():
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as excinfo:
        run(chat_proxy.read_first_stream_chunk(_SlowUpstream(), 20))
    assert excinfo.value.status_code == 504
    assert "first token" in str(excinfo.value.detail)
    assert "first_token_timeout_ms" in str(excinfo.value.detail)


def test_first_chunk_is_returned_without_losing_it():
    async def scenario():
        iterator, first = await chat_proxy.read_first_stream_chunk(_FastUpstream(), 5000)
        second = await iterator.__anext__()
        return first, second

    first, second = run(scenario())
    assert first == b"first"
    assert second == b"second"


def test_zero_first_token_timeout_waits_for_the_chunk():
    iterator, first = run(chat_proxy.read_first_stream_chunk(_FastUpstream(), 0))
    assert first == b"first"
    assert iterator is not None


# ---------------------------------------------------------------------------
# 工具输出上限
# ---------------------------------------------------------------------------


def test_truncate_counts_the_notice_inside_the_budget():
    text = "a" * 100
    capped = tool_output.truncate(text, 50)
    assert len(capped) == 50
    assert capped.endswith("[tool output truncated at 50 characters]")
    assert tool_output.truncate(text, 0) == text


def test_cap_tool_result_preserves_shape_when_it_fits_and_serialises_when_it_does_not():
    small = {"content": "hello", "path": "a.txt"}
    assert tool_output.cap_tool_result(small, 1000) is small
    huge = {"content": "x" * 5000}
    capped = tool_output.cap_tool_result(huge, 100)
    assert isinstance(capped, str)
    assert len(capped) == 100


def test_execution_envelope_applies_the_cap(monkeypatch):
    from api import chat as chat_api

    monkeypatch.setattr(tool_output, "configured_limit", lambda: 120)
    envelope = chat_api._tool_execution_envelope({"content": "y" * 5000})
    assert envelope["ok"] is True
    assert isinstance(envelope["result"], str)
    assert len(envelope["result"]) == 120

    # 已带 ok 的包结果同样受限；错误文本也受限。
    packed = chat_api._tool_execution_envelope({"ok": True, "result": "z" * 5000})
    assert len(packed["result"]) == 120
    failed = chat_api._tool_execution_envelope({"ok": False, "error": "e" * 5000})
    assert isinstance(failed["error"], str) and len(failed["error"]) == 120


def test_auto_compression_uses_the_model_the_instance_already_serves():
    """`context_compress_model: "auto"` must resolve to a real name, not the literal.

    The default used to be an empty string, which meant compression was built,
    tested, and never fired. Changing the default to `"auto"` would be a different
    kind of no-op if the literal were forwarded: the upstream would answer 404 for a
    model called "auto", `_try_compress` would swallow it, and every long
    conversation would silently fall back to truncation — the exact behaviour the
    setting was supposed to replace.

    Three signals are checked in order, and each is a case a shipped setup actually
    hits: the request's own `model`, the instance record's `model`, and the
    instance's `params.model`.
    """
    from core import chat_proxy

    class Instance:
        def __init__(self, model=None, params=None):
            self.model = model
            self.params = params or {}

    # 1) the request names the model — the common path (the UI always sends one).
    assert (
        chat_proxy._resolve_compress_model("auto", {"model": "ling-3.0-tiny"}, Instance("x"))
        == "ling-3.0-tiny"
    )
    # 2) the request does not, but the instance record does.
    assert (
        chat_proxy._resolve_compress_model("auto", {}, Instance("qwen3-4b"))
        == "qwen3-4b"
    )
    # 3) neither does; fall back to the params the instance was launched with.
    assert (
        chat_proxy._resolve_compress_model(
            "auto", {}, Instance(None, {"model": "from-params"})
        )
        == "from-params"
    )
    # Nothing to go on: return empty so the caller skips compression rather than
    # sending a request that can only 404.
    assert chat_proxy._resolve_compress_model("auto", {}, Instance()) == ""

    # A concrete name is used verbatim; empty stays empty (compression off).
    assert chat_proxy._resolve_compress_model("my-alias", {}, Instance("x")) == "my-alias"
    assert chat_proxy._resolve_compress_model("", {}, Instance("x")) == ""
