"""「取值等于默认值时能否省略」的三态裁决回归测试。

以前 ``build_argv`` 单方面相信 schema 上的 ``skip_when_default``。那个标记想
表达的是"这个值与 llama-server 自己的默认值一致，写出来是冗余的"，但**这句
话从来没被验证过** —— schema 里写什么就算什么。

现在裁决交给 ``capabilities.compare_param_default`` 的三态结论：

=============  ==========================  ===========================
``agrees``     含义                        行为（本文件逐条断言）
=============  ==========================  ===========================
``True``       schema 默认 == 上游默认      相等时可以省略
``False``      我们有意覆盖上游             **必须**写出来
``None``       上游没声明 / 本机构建不支持    写出来（不为上游代言）
不可用         探测拿不到结果                降级成旧行为，命令行不得变化
=============  ==========================  ===========================

测试里的 probe 一律用 ``build_probe_from_text`` 手工构造 —— 只有手工样本才能
钉死"某个选项到底声明了什么默认值"，靠跑真 exe 是测不准的。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import core.param_builder as param_builder  # noqa: E402
import core.server_probe as server_probe  # noqa: E402
from core.capabilities import compare_param_default  # noqa: E402
from core.param_builder import (  # noqa: E402
    DefaultGate,
    adjusted_params,
    build_argv,
    suppressed_params,
)
from core.param_schema import PARAM_DEFINITIONS, ParamGroup, ParamMeta, get_default_params  # noqa: E402
from core.server_probe import (  # noqa: E402
    MIN_COMPLETE_OPTIONS,
    ServerProbe,
    build_probe_from_text,
)

FAKE_EXE = "llama-server.exe"  # 不存在 → 探测必然不可用，用来验证降级


def probe_for(default_text: str) -> ServerProbe:
    """构造一个只声明了 --spec-draft-n-max 默认值的假探测结果。"""
    return build_probe_from_text(
        FAKE_EXE, f"--spec-draft-n-max N                     max draft tokens{default_text}\n"
    )


def complete_probe(*extra: str) -> ServerProbe:
    """选项数够多的 probe。

    "补一个上游反向名"这类**新增**输出只在探测完整时才敢做（`knows_flag`），
    否则猜错就是启动失败。所以测它必须喂够选项数量。
    """
    lines = [f"--filler-{i} N                          filler (default: 0)" for i in range(MIN_COMPLETE_OPTIONS + 5)]
    lines.extend(extra)
    return build_probe_from_text(FAKE_EXE, "\n".join(lines) + "\n")


def spec_params(**overrides) -> dict:
    """激活 draft-mtp 分支，让 --spec-draft-n-max 处于启用状态。"""
    base = get_default_params()
    base.update({"model": "D:/models/main.gguf", "spec_type": ["draft-mtp"], "spec_default": False})
    base.update(overrides)
    return base


def value_of(argv: list[str], flag: str):
    if flag not in argv:
        return None
    index = argv.index(flag)
    return argv[index + 1] if index + 1 < len(argv) else None


# ========== 降级：探测不可用必须与改动前完全一致 ==========


def test_no_probe_degrades_to_the_previous_behaviour():
    """这条是整个改动的**地基**：拿不到探测结果时命令行一个 token 都不能变。

    test_spec_decoding.py::test_defaults_are_not_written_to_the_command_line
    用的也是这个不存在的 exe 路径，它必须继续通过。
    """
    argv_default = build_argv(get_default_params(), FAKE_EXE)
    for flag in ("-s", "-n", "-t", "--rope-scale", "--yarn-orig-ctx", "--rope-scaling"):
        assert flag not in argv_default

    argv_spec = build_argv(spec_params(), FAKE_EXE)
    for flag in ("--spec-draft-n-max", "-ctkd", "-ctvd"):
        assert flag not in argv_spec


def test_golden_argv_is_token_stable_without_a_probe():
    """逐 token 钉住默认参数的命令行 —— 降级路径不允许漂移。"""
    argv = build_argv(get_default_params(), FAKE_EXE)
    # 只剩"我们有意覆盖上游"的那几个 + host/port（后者故意不省，理由见 schema）
    # + --cors-origins localhost（上游默认 * 会让任意网页读取本机输出）。
    # 注意这里**没有 -ngl**：n_gpu_layers 的默认值已改为哨兵 -1，即不写本参数、
    # 交给 llama-server 自己适配（显存不够时自动降层而不是崩）。把 -ngl 加回默认
    # 命令行等于重新关掉 llama.cpp 唯一的自救机制，需要显式的理由。
    #
    # **有 -c 8192**：ctx_size 的默认值是固定的 8192（2.3.1 曾把它改成哨兵 0，
    # 当天按用户决定改回）。0 仍是可选值：不写 -c，交给 `--fit` 从模型训练上限
    # 开始缩。它不是默认值，因为那会尽量占满显存，挤掉同样要显存的语音与知识库
    # 实例。见 test_auto_context_needs_a_build_with_fit。
    assert argv[1:] == [
        "--jinja", "-c", "8192", "-np", "1", "-fa", "on",
        "--host", "127.0.0.1", "--port", "9931", "--cors-origins", "localhost",
    ]


# ========== ctx_size=0（自动）依赖构建支持 --fit ==========


def context_build(*extra: str) -> ServerProbe:
    """一份声明了 `-c` 的完整构建。

    `complete_probe()` 只有填充选项，连 `-c` 都不认，`-c` 会被"本机构建不支持"规则
    丢掉 —— 那测的是丢弃规则，不是这里要测的替换规则。
    """
    return complete_probe("-c N   context size (default: 4096)", *extra)


def test_auto_context_is_pinned_on_a_build_without_fit():
    """`ctx_size=0` 的含义是"交给 --fit 决定"，构建没有 --fit 时这句话是空的。

    不写 -c 并不等于"自动适配"：`common/fit.cpp` 写明核心库会把未设置的上下文
    解析成训练上限（`llama_context would use only hp_nct in total for n_ctx == 0`），
    只有 `--fit` 负责放不下时往下缩。于是在没有 --fit 的构建上，0 的实际效果是
    "完整训练上下文、不缩" —— 比固定 8192 更容易起不来。
    所以这种构建上按 schema 默认值钉住，并把替换告诉调用方。
    """
    without_fit = context_build()
    with_fit = context_build("--fit [on|off]   whether to adjust unset arguments (default: on)")
    params = {**get_default_params(), "model": "D:/models/main.gguf", "ctx_size": 0}

    pinned = build_argv(params, FAKE_EXE, probe=without_fit)
    assert value_of(pinned, "-c") == "8192"
    assert adjusted_params(params, FAKE_EXE, probe=without_fit) == ["ctx_size"]

    kept = build_argv(params, FAKE_EXE, probe=with_fit)
    assert "-c" not in kept
    assert adjusted_params(params, FAKE_EXE, probe=with_fit) == []


def test_auto_context_is_left_alone_without_evidence():
    """探测不可用或结果不完整时，没有依据说"这个构建没有 --fit"，不许改写。"""
    params = {**get_default_params(), "model": "m.gguf", "ctx_size": 0}
    # 不存在的 exe → 没有缓存 → 降级（-c 本身也因无探测而照旧省略：0 是哨兵）
    assert "-c" not in build_argv(params, FAKE_EXE)
    partial = build_probe_from_text(FAKE_EXE, "-c N   context size (default: 4096)\n")
    assert "-c" not in build_argv(params, FAKE_EXE, probe=partial)
    assert adjusted_params(params, FAKE_EXE, probe=partial) == []


def test_a_fixed_context_is_never_rewritten():
    """只有哨兵 0 走这条规则；用户填的具体长度与 schema 默认值都原样写。"""
    without_fit = context_build()
    explicit = {**get_default_params(), "model": "m.gguf", "ctx_size": 4096}
    assert value_of(build_argv(explicit, FAKE_EXE, probe=without_fit), "-c") == "4096"
    assert adjusted_params(explicit, FAKE_EXE, probe=without_fit) == []
    # 键缺失 = schema 默认 8192，同样不是哨兵
    assert adjusted_params({"model": "m.gguf"}, FAKE_EXE, probe=without_fit) == []
    # 字符串形式的 "0" 与整数 0 是同一个哨兵
    text_zero = {**get_default_params(), "model": "m.gguf", "ctx_size": "0"}
    assert adjusted_params(text_zero, FAKE_EXE, probe=without_fit) == ["ctx_size"]


# ========== 已移除的选项：帮助里还列着，传进去就退出 ==========


def _removed_option_probe() -> ServerProbe:
    """A probe that lists one tombstone, and is far too short to be `complete`."""
    return build_probe_from_text(
        FAKE_EXE, "--draft-max N   the argument has been removed. use --spec-draft-n-max\n"
    )


def _ghost_param() -> ParamMeta:
    return ParamMeta(
        key="draft_max",
        label="draft",
        cli="--draft-max",
        group=ParamGroup.PERFORMANCE,
        type="number",
        default=8,
    )


def test_a_removed_option_is_dropped_without_waiting_for_a_complete_probe(monkeypatch):
    """墓碑是**正面证据**，不受"探测不完整就不敢拦"的约束。

    普通选项缺失时不敢拦，是因为 `--help` 可能被截断。而墓碑是构建自己印出来的
    一句"已移除"——它出现在解析结果里这件事本身就成了证据。
    """
    probe = _removed_option_probe()
    assert not probe.complete
    monkeypatch.setattr(param_builder, "PARAM_DEFINITIONS", [*PARAM_DEFINITIONS, _ghost_param()])
    params = {"model": "m.gguf", "draft_max": 8}

    assert "--draft-max" not in build_argv(params, FAKE_EXE, probe=probe)
    # 丢弃要留痕：与其它"本机构建不支持"的参数走同一条提示
    assert suppressed_params(params, FAKE_EXE, probe=probe) == ["draft_max"]


def test_a_removed_option_is_reported_as_unsupported_not_as_undecidable():
    """界面置灰与"探测不完整、无法判定"是两种提示，墓碑属于前者。"""
    result = compare_param_default(_ghost_param(), _removed_option_probe())

    assert result["agrees"] is None
    assert result["note"] == "本机构建已移除该选项"


# ========== 真实帮助样本：skip_when_default 必须证得出"与上游相等" ==========

# 照抄 `llama-server --help`（build 13127）里本轮新增选项的原文。
REAL_HELP_2_3_1 = """\
--swa-full                              use full-size SWA cache (default: false)
                                        [(more
                                        info)](https://github.com/ggml-org/llama.cpp/pull/13194#issuecomment-2868343055)
                                        (env: LLAMA_ARG_SWA_FULL)
--moe-cache-cpu-share F                 share of the MoE cache misses that the CPU computes from the host
                                        experts instead of uploading them to the GPU once the cache is full,
                                        from 0 to 1 (default: 0.00)
                                        (env: LLAMA_ARG_MOE_CACHE_CPU_SHARE)
-fit,  --fit [on|off]                   whether to adjust unset arguments to fit in device memory ('on' or
                                        'off', default: 'on')
                                        (env: LLAMA_ARG_FIT)
-fitt, --fit-target MiB0,MiB1,MiB2,...
                                        target margin per device for --fit, comma-separated list of values,
                                        single value is broadcast across all devices, default: 1024
                                        (env: LLAMA_ARG_FIT_TARGET)
-fitc, --fit-ctx N                      minimum ctx size that can be set by --fit option, default: 4096
                                        (env: LLAMA_ARG_FIT_CTX)
--ple, --shard FNAME,...                extra GGUF shards for the model, comma separated; may be given more
                                        than once
                                        paths may live anywhere, including on different drives; --ple is an
                                        alias for --shard
                                        (env: LLAMA_ARG_SHARD)
--offline                               Offline mode: forces use of cache, prevents network access
                                        (env: LLAMA_ARG_OFFLINE)
-kvo,  --kv-offload, -nkvo, --no-kv-offload
                                        whether to enable KV cache offloading (default: enabled)
                                        (env: LLAMA_ARG_KV_OFFLOAD)
--cache-idle-slots, --no-cache-idle-slots
                                        save idle slots to the prompt cache on new task, and clear them when
                                        using unified KV (default: enabled, requires cache-ram)
                                        (env: LLAMA_ARG_CACHE_IDLE_SLOTS)
-mmdev, --mmproj-device DEVICE          device to use for multimodal projector (none = don't offload, default:
                                        follows --device)
                                        use --list-devices to see a list of available devices
                                        (env: MTMD_BACKEND_DEVICE)
--reasoning-budget N                    token budget for thinking: -1 for unrestricted, 0 for immediate end,
                                        N>0 for token budget (default: -1)
                                        (env: LLAMA_ARG_THINK_BUDGET)
--reasoning-budget-message MESSAGE      message injected before the end-of-thinking tag when reasoning budget
                                        is exhausted (default: none)
                                        (env: LLAMA_ARG_THINK_BUDGET_MESSAGE)
--reasoning-preserve, --no-reasoning-preserve
                                        preserve reasoning trace in the full history, not just the last
                                        assistant message (default: enabled)
                                        compatible with certain templates having 'supports_preserve_reasoning'
                                        capability
-sps,  --slot-prompt-similarity SIMILARITY
                                        how much the prompt of a request must match the prompt of a slot in
                                        order to use that slot (default: 0.10, 0.0 = disabled)
"""

PARAMS_ADDED_IN_2_3_1 = (
    "moe_cache_cpu_share",
    "fit",
    "fit_target",
    "fit_ctx",
    "offline",
    "cache_idle_slots",
    "slot_prompt_similarity",
    "swa_full",
    "kv_offload",
    "ple",
    "mmproj_device",
    "reasoning_budget",
    "reasoning_budget_message",
    "reasoning_preserve",
)


@pytest.mark.parametrize("key", PARAMS_ADDED_IN_2_3_1)
def test_skip_when_default_is_provable_on_the_real_help(key):
    """`skip_when_default` 是一句断言："我的默认值等于上游默认值"。

    这条对账拿**真实帮助文本**当证据：标了它的参数必须证得出相等（`agrees is True`）。
    `False` 意味着默认值被当成"有意覆盖"每次都写出去 —— 若它还是上游不接受的值，
    每一次启动都失败。

    实测（2026-12-12）：`reasoning_budget` 的默认值写成了 -2，而上游 `value < -1`
    直接报 invalid value。真实构建上任何模型都起不来，全部单元测试却是绿的。
    """
    probe = build_probe_from_text(FAKE_EXE, REAL_HELP_2_3_1)
    meta = next(item for item in PARAM_DEFINITIONS if item.key == key)

    assert probe.supports(meta.cli), f"{meta.cli} is no longer in the recorded help"
    result = compare_param_default(meta, probe)
    if meta.skip_when_default:
        assert result["agrees"] is True, (key, meta.default, result)


def test_probe_with_probed_false_is_treated_as_unavailable():
    """probe 对象存在但 probed=False（解析失败/执行失败）也算不可用。"""
    argv = build_argv(spec_params(), FAKE_EXE, probe=ServerProbe(path="p", probed=False))
    assert "--spec-draft-n-max" not in argv


# ========== 三态：True / False / None ==========


def test_agreeing_default_is_omitted():
    """agrees=True：schema 默认与上游一致 → 写出来是冗余的。"""
    argv = build_argv(spec_params(), FAKE_EXE, probe=probe_for(" (default: 3)"))
    assert "--spec-draft-n-max" not in argv


def test_deliberate_override_is_always_written():
    """agrees=False：schema 默认 ≠ 上游默认，这是**有意的覆盖**，必须落进命令行。

    本机反例：flash_attn schema=`on` 而上游 `auto`；parallel schema=1 而上游 -1。
    这类参数即使保持 schema 默认值也必须显式传。
    """
    argv = build_argv(spec_params(), FAKE_EXE, probe=probe_for(" (default: 16)"))
    assert value_of(argv, "--spec-draft-n-max") == "3"


def test_undeclared_upstream_default_is_written():
    """agrees=None（选项存在但没写默认值）→ 不为上游代言，照写。"""
    argv = build_argv(spec_params(), FAKE_EXE, probe=probe_for(""))
    assert value_of(argv, "--spec-draft-n-max") == "3"


def test_option_missing_from_the_build_is_dropped_but_reported():
    """本机构建根本不认这个 flag → **不写**（写下去必崩），但必须留痕。

    这条改过一次，理由是实测出来的：llama.cpp build 10960 删掉了 ``--mlock``
    与 ``--mmap``，实测传进去就是 ``error: invalid argument: --mlock``。
    上一版规则是"不支持也照写，让失败显式发生"，但那会让用户在 UI 里勾的
    开关直接变成启动失败 —— 而这些开关是他从设置界面点的，看不到命令行。
    所以改为：丢弃 + 通过 ``suppressed_params`` 把名单交给调用方展示。
    静默丢弃才是那条永远不能碰的红线。
    """
    probe = _probe_without("--spec-draft-n-max")
    argv = build_argv(spec_params(), FAKE_EXE, probe=probe)
    assert "--spec-draft-n-max" not in argv
    # 同时确认没有被扩大化：该写的还得写
    assert value_of(argv, "--spec-type") == "draft-mtp"
    assert suppressed_params(spec_params(), FAKE_EXE, probe=probe) == ["spec_draft_n_max"]


def test_changed_value_is_written_in_every_state():
    """用户改过值 → 无论三态如何都必须写出来（裁决只在"值==默认值"时生效）。"""
    for probe in (None, probe_for(" (default: 3)"), probe_for(" (default: 16)"), probe_for("")):
        argv = build_argv(spec_params(spec_draft_n_max=7), FAKE_EXE, probe=probe)
        assert value_of(argv, "--spec-draft-n-max") == "7"


# ========== 迁移出硬编码的那几条 ==========


def test_migrated_params_keep_their_old_behaviour_when_upstream_agrees():
    """seed / yarn_orig_ctx / threads / n_predict 原先各有一条硬编码 if。

    本机实测上游确实声明了同样的默认值（`-s -1` / `--yarn-orig-ctx 0` /
    `-t -1` / `-n -1`），所以迁移后行为不变 —— 只是判据从"代码里写死"
    变成了"探测说相等"。
    """
    help_text = "\n".join([
        "-s N                                     seed (default: -1)",
        "--yarn-orig-ctx N                        yarn ctx (default: 0)",
        "-t N                                     threads (default: -1)",
        "-n N                                     predict (default: -1)",
    ])
    probe = build_probe_from_text(FAKE_EXE, help_text)
    params = {**get_default_params(), "rope_scaling": "yarn"}

    argv = build_argv(params, FAKE_EXE, probe=probe)
    for flag in ("-s", "--yarn-orig-ctx", "-t", "-n"):
        assert flag not in argv


def test_rope_scale_is_emitted_because_upstream_declares_no_default():
    """本机的 `--rope-scale` 在 `--help` 里**没写默认值**（实测 agrees=None）。

    旧代码按"看起来像上游默认"把它跳过；按三态规则 None 必须显式输出。
    这是本次**预期内**的命令行变化（llama-server 实测接受 `--rope-scale 1.0`）。
    """
    probe = build_probe_from_text(FAKE_EXE, "--rope-scale N     rope scale factor\n")
    params = {**get_default_params(), "rope_scaling": "yarn"}

    argv = build_argv(params, FAKE_EXE, probe=probe)
    assert value_of(argv, "--rope-scale") == "1.0"


def test_params_that_follow_upstream_are_omitted_when_the_probe_agrees():
    """B 组：schema 只是复刻了上游默认值 → 相等时可以省略。

    覆盖 batch/ubatch、采样组、KV 缓存类型、日志级别。判据不是"看起来像"，
    而是这里构造的 probe 明确声明了同样的默认值。
    """
    lines = [
        "-b N                          batch (default: 2048)",
        "-ub N                         ubatch (default: 512)",
        "--temp N                      temperature (default: 0.80)",
        "--top-k N                     top_k (default: 40)",
        "--top-p N                     top_p (default: 0.95)",
        "--min-p N                     min_p (default: 0.05)",
        "--repeat-penalty N            repeat (default: 1.00)",
        "--repeat-last-n N             repeat_n (default: 64)",
        "-ctk TYPE                     ctk (default: f16)",
        "-ctv TYPE                     ctv (default: f16)",
        "-lv N                         verbosity (default: 3)",
    ]
    probe = build_probe_from_text(FAKE_EXE, "\n".join(lines) + "\n")
    argv = build_argv(get_default_params(), FAKE_EXE, probe=probe)

    for flag in ("-b", "-ub", "--temp", "--top-k", "--top-p", "--min-p",
                 "--repeat-penalty", "--repeat-last-n", "-ctk", "-ctv", "-lv"):
        assert flag not in argv, flag

    # 改过值 → 必须写出来（省略只发生在"值 == 默认值"时）
    changed = {**get_default_params(), "top_k": 20, "cache_type_k": "q8_0"}
    argv_changed = build_argv(changed, FAKE_EXE, probe=probe)
    assert value_of(argv_changed, "--top-k") == "20"
    assert value_of(argv_changed, "-ctk") == "q8_0"


def test_host_and_port_are_written_even_when_the_probe_agrees():
    """host / port 即使探测到与上游一致也照写 —— 护栏，防止后人顺手补上 skip。

    理由：host 是安全边界（非回环必须配 api_key 的校验读的就是它），
    port 是实例身份（健康检查 / Chat iframe / 端口预留全读它）。
    """
    probe = build_probe_from_text(
        FAKE_EXE,
        "--host IP                     host (default: 127.0.0.1)\n"
        "--port N                      port (default: 9931)\n",
    )
    argv = build_argv({**get_default_params(), "model": "D:/m.gguf"}, FAKE_EXE, probe=probe)
    assert value_of(argv, "--host") == "127.0.0.1"
    assert value_of(argv, "--port") == "9931"


def test_sentinel_values_are_not_gated_by_the_default_comparison():
    """n_gpu_layers=-1 是哨兵（交给上游自动判断），不等于它的 schema 默认值 99。"""
    params = {**get_default_params(), "model": "D:/m.gguf", "n_gpu_layers": "-1"}
    assert "-ngl" not in build_argv(params, FAKE_EXE)

    # 关掉 fit 时 99 仍然是显式的"全部层"，必须照写。
    params["n_gpu_layers"] = "99"
    params["fit"] = "off"
    assert value_of(build_argv(params, FAKE_EXE), "-ngl") == "99"


def test_fit_on_emits_explicit_layer_requests_and_only_omits_auto():
    """99/all/auto are explicit GPU layer requests; only -1/empty means auto.

    Swallowing ``99`` under fit=on made llama.cpp fall back to its auto layer
    fitter: measured on the 8 GB RTX 5060, MiMo loaded only 21 of 33 layers on
    the GPU (the other 12 stayed on CPU, decode 14-17 tok/s instead of ~56).
    Explicit all-layer requests are now written as ``-ngl``; the launcher's
    VRAM-aware context fit (``core.gpu_fit``) is what keeps them safe.
    """
    for explicit in ("99", "all", "auto"):
        argv = build_argv(
            {**get_default_params(), "model": "D:/m.gguf", "fit": "on", "n_gpu_layers": explicit},
            FAKE_EXE,
        )
        assert value_of(argv, "-ngl") == explicit, f"{explicit!r} must stay explicit: {argv}"

    # -1 / empty keep meaning "let the engine decide" and stay omitted.
    for auto in ("-1", ""):
        argv = build_argv(
            {**get_default_params(), "model": "D:/m.gguf", "fit": "on", "n_gpu_layers": auto},
            FAKE_EXE,
        )
        assert "-ngl" not in argv, f"{auto!r} should be omitted: {argv}"

    # A concrete layer count is always respected.
    explicit = build_argv(
        {**get_default_params(), "model": "D:/m.gguf", "fit": "on", "n_gpu_layers": "20"},
        FAKE_EXE,
    )
    assert value_of(explicit, "-ngl") == "20"


# ========== 开关类：沉默必须由探测背书 ==========


def test_switch_that_upstream_defaults_on_can_actually_be_turned_off():
    """实测真 bug：`--jinja` 上游默认 enabled，而 schema 默认也是 True。

    用户把「启用 Jinja」关掉时，旧代码什么都不写 → 上游仍然是开的 → **开关失效**。
    有了反向名 `--no-jinja` 就必须显式写出来。
    """
    probe = complete_probe(
        "--jinja, --no-jinja                     enable jinja (default: enabled)",
        "--embeddings                            embed (default: disabled)",
    )
    params = {**get_default_params(), "model": "D:/m.gguf"}

    assert "--jinja" in build_argv(params, FAKE_EXE, probe=probe)

    off = build_argv({**params, "jinja": False}, FAKE_EXE, probe=probe)
    assert "--no-jinja" in off
    assert "--jinja" not in off

    # 上游默认就是关 → 沉默即可，不制造噪音
    assert "--embeddings" not in build_argv(params, FAKE_EXE, probe=probe)


def test_switch_stays_silent_when_upstream_never_declares_a_default():
    """上游没声明默认行为 → 保持沉默：不为它代言，也不凭空加 flag。"""
    probe = complete_probe("--mlock                                 lock memory")
    params = {**get_default_params(), "model": "D:/m.gguf", "mlock": False}
    assert "--mlock" not in build_argv(params, FAKE_EXE, probe=probe)


def test_switch_is_written_explicitly_when_upstream_default_is_conditional():
    """实测反例（真机启动才发现）：`--kv-unified` 的上游默认取决于槽位数是否 auto。

    它的 `--help` 只写 "default: enabled if number of slots is auto"，无法归一化成
    bool。而我们总是显式传 `-np 1`，llama-server 实际打印的是 `kv_unified = 'false'`
    —— 与界面显示的"开"分叉。所以上游没声明时要显式写出意图。
    """
    probe = complete_probe(
        "--kv-unified, --no-kv-unified           unified kv "
        "(default: enabled if number of slots is auto)"
    )
    params = {**get_default_params(), "model": "D:/m.gguf", "kv_unified": True}
    assert "--kv-unified" in build_argv(params, FAKE_EXE, probe=probe)


def test_switch_without_a_reverse_name_is_not_faked():
    """没有反向名时不许硬凑（`--flag off` 未必被接受）→ 保持沉默。"""
    probe = complete_probe("--spec-default                          spec (default: enabled)")
    params = {**get_default_params(), "model": "D:/m.gguf", "spec_default": False}
    argv = build_argv(params, FAKE_EXE, probe=probe)
    assert "--spec-default" not in argv
    assert "--no-spec-default" not in argv


def test_switch_never_invents_a_flag_when_the_probe_is_incomplete():
    """探测不完整时不补反向名 —— 猜错就是启动失败。"""
    probe = build_probe_from_text(
        FAKE_EXE, "--jinja, --no-jinja                     enable jinja (default: enabled)\n"
    )
    params = {**get_default_params(), "model": "D:/m.gguf", "jinja": False}
    argv = build_argv(params, FAKE_EXE, probe=probe)
    assert "--no-jinja" not in argv
    assert "--jinja" not in argv


def test_reverse_switch_turns_itself_on_when_upstream_defaults_off():
    """反向开关（--mmap 风格）：上游默认关而我们想要开 → 显式写正向名。"""
    probe = complete_probe("--mmap, --no-mmap                       memory map (default: disabled)")
    params = {**get_default_params(), "model": "D:/m.gguf", "mmap": True}
    assert "--mmap" in build_argv(params, FAKE_EXE, probe=probe)


# ========== 哨兵取值：声明在 schema 里，代码里没有按参数名的 if ==========


def test_sentinel_values_are_declared_not_hardcoded():
    """`n_gpu_layers=-1`、`rope_scaling=none` 这类"不写出去"的取值来自 schema 声明。

    build_argv 里不该再出现 `meta.key == "…"` 这种按参数名的判断：新增同类参数
    只需在 schema 上标 omit_values。
    """
    n_gpu = next(m for m in PARAM_DEFINITIONS if m.key == "n_gpu_layers")
    n_gpu_draft = next(m for m in PARAM_DEFINITIONS if m.key == "n_gpu_layers_draft")
    rope = next(m for m in PARAM_DEFINITIONS if m.key == "rope_scaling")
    for meta in (n_gpu, n_gpu_draft, rope):
        assert meta.omit_values, meta.key

    params = {**get_default_params(), "model": "D:/m.gguf", "rope_scaling": "yarn",
              "n_gpu_layers": "-1", "n_gpu_layers_draft": "-1"}
    argv = build_argv(params, FAKE_EXE)
    assert "-ngl" not in argv
    assert "-ngld" not in argv

    argv_default = build_argv({**get_default_params(), "model": "D:/m.gguf"}, FAKE_EXE)
    assert value_of(argv_default, "--rope-scaling") is None  # none = 不缩放，写出来是噪音


def test_sentinel_does_not_swallow_real_values():
    params = {**get_default_params(), "model": "D:/m.gguf", "rope_scaling": "yarn",
              "rope_scale": 4.0, "n_gpu_layers": "20"}
    argv = build_argv(params, FAKE_EXE)
    assert value_of(argv, "--rope-scaling") == "yarn"
    assert value_of(argv, "--rope-scale") == "4.0"
    assert value_of(argv, "-ngl") == "20"


# ========== 本机构建不支持的 flag：丢弃 + 留痕 ==========


def _probe_without(*missing: str) -> ServerProbe:
    """模拟一个构建：schema 里的 flag **除了 missing** 全都支持。

    两个约束：
    * 选项数要够（≥100）—— ``supported()`` 只在探测结果完整时才敢丢弃参数，
      否则 --help 解析被截断时会把整条命令行清空；
    * 除 missing 外的真实 flag 都要在 —— 否则它们也会被判"不支持"，
      测出来的就是"全丢"而不是"精准丢这一个"。
    """
    lines = [f"--opt-{index} N                          filler (default: 0)" for index in range(120)]
    for m in PARAM_DEFINITIONS:
        if m.cli and m.cli not in missing:
            lines.append(f"{m.cli} N                          flag for {m.key}")
    return build_probe_from_text(FAKE_EXE, "\n".join(lines) + "\n")


def _new_build_probe() -> ServerProbe:
    """模拟实测的那个新构建：--mmap / --no-mmap / --mlock 都被删掉了。"""
    return _probe_without("--mmap", "--no-mmap", "--mlock")


def test_switch_dropped_when_the_build_removed_it():
    """实测场景：用户勾了「锁定内存」，但指向的构建已经没有 --mlock。"""
    params = {**get_default_params(), "model": "D:/m.gguf", "mlock": True}
    probe = _new_build_probe()

    argv = build_argv(params, FAKE_EXE, probe=probe)
    assert "--mlock" not in argv
    assert suppressed_params(params, FAKE_EXE, probe=probe) == ["mlock"]


def test_reverse_switch_dropped_when_the_build_removed_it():
    """反向 flag 判的是真正会写出的那个名字（--mmap=False → --no-mmap）。"""
    params = {**get_default_params(), "model": "D:/m.gguf", "mmap": False}
    probe = _new_build_probe()

    argv = build_argv(params, FAKE_EXE, probe=probe)
    assert "--no-mmap" not in argv
    assert suppressed_params(params, FAKE_EXE, probe=probe) == ["mmap"]


def test_nothing_is_reported_when_the_value_would_not_be_written_anyway():
    """默认关闭的开关本来就不产出 flag —— 不该被误报成"被抑制"。"""
    params = {**get_default_params(), "model": "D:/m.gguf"}  # mlock=False / mmap=True
    assert suppressed_params(params, FAKE_EXE, probe=_new_build_probe()) == []


def test_supported_flags_are_untouched():
    """构建支持的 flag 不受这条规则影响（别把"不支持"判定扩大化）。"""
    params = {**get_default_params(), "model": "D:/m.gguf", "mlock": True}
    probe = _probe_without()  # 全都支持

    assert "--mlock" in build_argv(params, FAKE_EXE, probe=probe)
    assert suppressed_params(params, FAKE_EXE, probe=probe) == []


def test_incomplete_probe_never_drops_anything():
    """`--help` 解析被截断（选项很少）时不按"不支持"丢弃 —— 否则命令行会被清空。

    这是加丢弃逻辑时最容易忽略的一面：宁可不丢弃，也不能因为解析不全而
    把整条命令拆掉。
    """
    probe = build_probe_from_text(FAKE_EXE, "--ctx-size N                          ctx (default: 0)\n")
    params = {**get_default_params(), "model": "D:/m.gguf", "mlock": True}

    assert "--mlock" in build_argv(params, FAKE_EXE, probe=probe)
    assert suppressed_params(params, FAKE_EXE, probe=probe) == []


# ========== 高频路径：绝不能在命令预览里同步跑 --help ==========


def test_hot_path_never_runs_subprocess(monkeypatch):
    """命令预览接口每次输入都会调 build_argv —— 里面不许有同步子进程。

    调用方传进 probe（真实路径走 probe_server_cached_only 的缓存）后，重复
    调用不得再碰 subprocess。
    """
    calls: list[tuple] = []

    def fail(*args, **kwargs):
        calls.append(args)
        raise AssertionError(f"build_argv 触发了同步子进程：{args}")

    monkeypatch.setattr(server_probe.subprocess, "run", fail)

    probe = probe_for(" (default: 3)")
    for _ in range(3):
        build_argv(spec_params(), FAKE_EXE, probe=probe)

    assert calls == []


def test_cold_cache_never_runs_subprocess(tmp_path, monkeypatch):
    """缓存里没有结果时**不许自己补探** —— 这是本次改动最要紧的一条约束。

    反例已经真实发生过一次：e2e 冒烟测试把 llama_server_path 指向一个不会
    自行退出的假 server，只要 build_argv 同步跑一次 --help，每次调用都要等
    到 15s 超时（--help 与 --version 各一次），预览接口和真实启动一起被拖死。
    """
    from core.server_probe import clear_server_cache

    clear_server_cache()
    exe = tmp_path / "llama-server.exe"
    exe.write_bytes(b"fake")

    calls: list[tuple] = []

    def fail(*args, **kwargs):
        calls.append(args)
        raise AssertionError(f"build_argv 触发了同步子进程：{args}")

    monkeypatch.setattr(server_probe.subprocess, "run", fail)

    argv = build_argv(spec_params(), str(exe))

    assert calls == []
    # 缓存冷 → 降级 → 与改动前完全一致
    assert "--spec-draft-n-max" not in argv


def test_probe_run_uses_create_no_window(tmp_path, monkeypatch):
    """冷探测的子进程必须带 CREATE_NO_WINDOW。

    打包态 backend.exe 是无控制台程序（backend.spec console=False），探测
    不带这个 flag 时，每次启动预热（--help / --version 各一次）都会给
    llama-server 弹一个可见控制台窗口 —— 用户看到的就是"闪命令行"。

    接缝随超时修复后移到了 Popen（subprocess.run 的超时在 Windows 包装脚本
    场景下不构成时间上界）；断言对象相应改为 Popen 的 kwargs。
    """
    import os

    exe = tmp_path / "llama-server.exe"
    exe.write_bytes(b"fake")
    captured: list[dict] = []

    class FakePopen:
        def __init__(self, *args, **kwargs):
            captured.append(kwargs)
            self.pid = 4242
            self.returncode = 0
            self.stdout = None
            self.stderr = None

        def communicate(self, timeout=None):
            return b"usage: llama-server\n", b""

        def poll(self):
            return 0

        def kill(self):
            pass

    monkeypatch.setattr(server_probe.subprocess, "Popen", FakePopen)
    server_probe.probe_server(str(exe))

    assert len(captured) == 2  # --help 与 --version 各一次
    expected = getattr(server_probe.subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    for kwargs in captured:
        assert kwargs.get("creationflags") == expected
        assert kwargs.get("cwd") == str(tmp_path)


def test_agent_and_mcp_params_track_the_local_build():
    """agent / MCP / rerank 参数必须跟随本机构建：有这个 flag 才支持、没有就丢弃。

    llama.cpp 的 agent/MCP 能力是实验性且持续变动（b10709 才有 --agent/--tools），
    静态照抄会制造"界面能勾、命令里没有"的漂移 —— 这里钉住三态判定。
    """
    from core.param_schema import PARAM_DEFINITIONS, param_is_supported

    keys = {"agent", "tools", "tools_runtime", "ui_mcp_proxy", "mcp_servers_config", "mcp_servers_json", "rerank"}
    by_key = {m.key: m for m in PARAM_DEFINITIONS}
    assert keys <= set(by_key), f"缺参数定义: {keys - set(by_key)}"

    modern = complete_probe(
        "--agent, -ag, --no-agent               enable CORS proxy and all built-in tools",
        "--tools TOOL1,TOOL2,...                experimental built-in tools",
        "--tools-runtime OPTION                 runtime for tools",
        "--ui-mcp-proxy, --no-ui-mcp-proxy      enable MCP CORS proxy",
        "--mcp-servers-config PATH              path to JSON file with MCP server definitions",
        "--mcp-servers-json JSON                inline JSON with MCP server definitions",
        "--rerank, --reranking                  enable reranking endpoint",
    )
    for key in sorted(keys):
        assert param_is_supported(by_key[key], modern) is True, key

    legacy = complete_probe()  # 老构建：只有 filler 选项
    for key in sorted(keys):
        assert param_is_supported(by_key[key], legacy) is False, key


def test_official_build_alignment_params_track_the_build():
    """MoE / 规格解码 / 视频 / lazy-mode 参数族跟随本机构建。

    对官方 llama.cpp build 11630 对齐新增（先前快照来自 prism-ml fork，两者
    都带这些 flag）；老构建必须逐项判定为不支持。
    """
    from core.param_schema import PARAM_DEFINITIONS, param_is_supported

    keys = {
        "cpu_moe", "n_cpu_moe", "n_cpu_ffn", "moe_cache_mib",
        "spec_draft_n_ubatch", "spec_draft_sampling",
        "lazy_mode", "video_fps", "video_ffmpeg_dir", "video_timestamp_interval",
    }
    by_key = {m.key: m for m in PARAM_DEFINITIONS}
    assert keys <= set(by_key), f"缺参数定义: {keys - set(by_key)}"

    modern = complete_probe(
        "-cmoe, --cpu-moe                       keep all Mixture of Experts (MoE) weights in the CPU",
        "-ncmoe, --n-cpu-moe N                  keep the MoE expert weights of the first N layers in the CPU",
        "-ncffn, --n-cpu-ffn N                  keep the dense FFN weights of the first N layers in the CPU",
        "--moe-cache-mib N                      GPU cache size in MiB for the MoE experts kept in the CPU",
        "--spec-draft-n-ubatch N                physical maximum batch size of the draft context",
        "--spec-draft-sampling {greedy,probabilistic}   how the draft is sampled",
        "-lzm,  --lazy-mode MODE                on-demand reading of certain tensors",
        "--video-fps N                          target video frame rate",
        "--video-ffmpeg-dir DIR                 path to the directory containing ffmpeg and ffprobe",
        "--video-timestamp-interval N           interval in milliseconds between text timestamps",
    )
    for key in sorted(keys):
        assert param_is_supported(by_key[key], modern) is True, key

    legacy = complete_probe()
    for key in sorted(keys):
        assert param_is_supported(by_key[key], legacy) is False, key


def test_gate_decides_for_every_marked_param():
    """每个标了 skip_when_default 的参数都必须真的被裁决，一个都不能漏。

    两种情形都要覆盖：
    * 上游声明了同样的默认值 → 三态裁决为 True → 省略
    * 探测不可用 → 降级 → 与改动前完全一致（省略）
    """
    marked = [m for m in PARAM_DEFINITIONS if m.skip_when_default]
    assert len(marked) >= 9  # 原来的 9 条 + 本次从硬编码迁进来的几条

    def _literal(value, kind: str) -> str:
        """Render a default the way llama.cpp spells it **for this parameter type**.

        Two spellings matter and they differ:

        * a switch prints ``(default: enabled)`` / ``(default: disabled)`` — measured
          on a real build; that is what ``compare_param_default`` normalises;
        * numbers and text print the value itself.

        Python's ``str(True)`` is ``True``, which matches neither, so a naive
        fixture reports every boolean as "undecidable" — a limitation of the test
        data, not of the code.
        """
        if kind == "switch":
            return "enabled" if value else "disabled"
        if isinstance(value, bool):
            return "true" if value else "false"
        return str(value)

    lines = [
        f"{m.cli} N   something (default: {_literal(m.default, m.type)})" for m in marked
    ]
    probe = build_probe_from_text(FAKE_EXE, "\n".join(lines))

    gate = DefaultGate(FAKE_EXE, probe)
    assert gate.probes_available is True
    for m in marked:
        assert gate.omit(m, m.default) is True, m.key
        assert gate.omit(m, "changed-on-purpose") is False, m.key

    degraded = DefaultGate(FAKE_EXE, None)
    assert degraded.probes_available is False
    for m in marked:
        assert degraded.omit(m, m.default) is True, m.key
