"""显存占用预估。

**定位：相对比较，不是绝对精确。** 用户拿它回答"8K 升到 16K 会多占多少"、
"99 层全卸载放不放得下"。所以公式要满足两件事：

1. **单调正确** —— ctx 翻倍则 KV 部分翻倍，层数比例变大则权重部分变大；
2. **诚实** —— 给的是下界 + 经验常数，界面上必须写"估算"。

三块组成：

======================  ================================================
权重                     GGUF 文件字节数 × 上 GPU 的层数占比
KV cache                2 份（K/V）× 层数 × ctx × KV 头数 × 头维度 × 每元素字节
                        再乘并行槽位数
运行开销                CUDA context + 计算图缓冲等经验值（见下方常数）
======================  ================================================

llama.cpp 的真实占用还包含 compute buffer（随 batch/ubatch 变化）、
mmproj 编码器、驱动预留等，这里都没有精确建模 —— 所以别把它当"够不够"的
唯一判据，它更适合看**变化量**。
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from core.gguf_probe import probe_gguf_cached

GIB = 1024 ** 3

# K/V cache 每种量化类型每元素的字节数（含 scale/min 的摊薄）。
# 数值来源：ggml 块大小（每 32 个元素）—— q8_0 = 34，q4_0 = 18，
# q4_1 多一个 min = 20；q5_0 = d+qs+qh = 2+16+4 = 22，
# q5_1 再多一个 min = 2+2+16+4 = 24（原先误写 22，漏了 m 字段，
# 会让 q5_1 的 KV 估算偏低约 9%）。iq4_nl 与 q4_0 同块大小。
# f32/f16/bf16 是裸类型。
_CACHE_TYPE_BYTES = {
    "f32": 4.0,
    "f16": 2.0,
    "bf16": 2.0,
    "q8_0": 34 / 32,
    "q4_0": 18 / 32,
    "q4_1": 20 / 32,
    "q5_0": 22 / 32,
    "q5_1": 24 / 32,
    "iq4_nl": 18 / 32,
}

# CUDA 上下文 + 计算图/临时缓冲的开销（GiB）。
#
# 这块最难估，历史上有过两次系统性错误，值得写清楚：
#
# 1) 最初是一个固定 0.5。问题是计算缓冲要等计算图建立才分配（首次推理那一刻），
#    尺寸随**层数**增长 —— 固定值在大模型下系统性低估，而低估的方向恰好是
#    崩得最难看的那个方向。
# 2) 后来改成"随 ctx **线性**增长"。实测（Qwen3.5-4B，131072 上下文，-fa on）：
#    llama.cpp 报 compute buffer = 207.02 + 148.02 MiB ≈ 0.35 GiB，而线性公式
#    给出 2.0 GiB（还撞了上限）—— 又变成高估 6 倍。
#
# 根因：compute buffer 主要由**单次前向的 batch/ubatch** 决定（默认 2048/512），
# 而不是由 ctx 决定。128K 上下文并不需要 128K 个 token 同时进计算图。ctx 只
# 影响 attention 的临时空间，那部分相对很小。
#
# 所以现在：以层数为主（每层都有激活/归约缓冲），ctx 的贡献用一个**很缓**的
# 系数并设小上限。宁可略高，也不能再出现"6 倍"这种量级的偏差。
_COMPUTE_BASE_GIB = 0.20           # CUDA/Vulkan 上下文 + 与规模无关的固定 scratch
_COMPUTE_PER_16_LAYERS_GIB = 0.06  # 每 16 层的激活/归约缓冲
_COMPUTE_PER_32K_CTX_GIB = 0.05    # 每 32768 token 的 attention 临时空间（缓增长）
_COMPUTE_MAX_GIB = 1.5


def fit_verdict(gpu_gib: float, devices: list[dict[str, Any]]) -> dict[str, Any]:
    """把估算值与真实显存对照，给出分级结论。

    刻意**只告警、不阻断**：估算精度只到数量级（±10% 很正常），拿它硬拦会把
    本来能跑的配置一起拦掉；而且最贵的那块计算缓冲要到首次推理才申请，加载时
    根本量不准。所以这里给的是"风险信号"，决定权留给用户。

    两个独立判据：
      - `over`  : 估算 > 所有卡的显存**总量** → 物理上不可能装下，首次推理必崩
      - `tight` : 估算 > 当前**可用量** → 有别的进程占着，装不装得下看运气
    拿不到 GPU 数据时返回 `unknown`，前端此时不要显示任何告警。
    """
    totals = [d.get("memory_total_mb") for d in devices if d.get("memory_total_mb")]
    if not totals or not gpu_gib:
        return {"level": "unknown", "gpu_total_gib": None, "gpu_free_gib": None}
    total_gib = sum(totals) / 1024.0          # 多卡时 llama.cpp 会分摊，按合计算
    # Prefer the driver's real `memory.free` (nvidia-smi / NVML). `total - used`
    # overstates headroom by the WDDM-reserved MB (measured: 8063 vs 7812 MiB on
    # the 8 GB RTX 5060 here); devices without the field keep the old fallback.
    free_values = [d.get("memory_free_mb") for d in devices if d.get("memory_free_mb") is not None]
    if free_values:
        free_gib = sum(free_values) / 1024.0
    else:
        used = [d.get("memory_used_mb") for d in devices if d.get("memory_used_mb") is not None]
        free_gib = total_gib - (sum(used) / 1024.0) if used else total_gib
    if gpu_gib > total_gib:
        level = "over"
    elif gpu_gib > free_gib:
        level = "tight"
    elif gpu_gib > total_gib * 0.95:
        # 空闲显卡时 free == total，光靠上一条会漏掉"装得下但零余量"这种
        # 最危险的情况 —— Bonsai-27B 当时资源管理器还显示约 1 GB 盈余，
        # 实际首次分配就死了。余量不足 5% 一律按 tight 提示。
        level = "tight"
    else:
        level = "ok"
    return {
        "level": level,
        "gpu_total_gib": round(total_gib, 2),
        "gpu_free_gib": round(free_gib, 2),
    }


def _scalar_head_count(value: Any) -> float | None:
    """Turn `attention.head_count_kv` into a usable number.

    Some architectures store this as a **per-layer array** (BailingMoE / Ling 3.0
    writes 24 entries). Treating the list as a single number made the KV term
    meaningless — it multiplied by a Python list, so the caller saw either a
    TypeError or a wildly wrong figure while the panel stayed confident.

    For an array we use the **mean**, because KV size is linear in head count and
    summing would multiply by the layer count a second time (the estimator already
    multiplies by `kv_layers`). The mean keeps `kv_gib` in the right ballpark for
    uniform arrays (the common case) and stays monotonic for mixed ones.
    """
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        numbers = []
        for item in value:
            try:
                number = float(item)
            except (TypeError, ValueError):
                continue
            if number > 0:
                numbers.append(number)
        if not numbers:
            return None
        return sum(numbers) / len(numbers)
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _positive_head_counts(value: Any) -> list[float]:
    """Per-layer KV head counts, keeping only layers that actually hold KV.

    ``[0, 0, 0, 1, 0, ...]`` means only the non-zero layers allocate a KV cache
    (Ling 3.0: 6 of 24 blocks). The count of non-zero entries is the KV layer
    count; the mean of the non-zero entries is the effective head count.
    """
    if isinstance(value, (list, tuple)):
        numbers: list[float] = []
        for item in value:
            try:
                number = float(item)
            except (TypeError, ValueError):
                continue
            if number > 0:
                numbers.append(number)
        return numbers
    scalar = _scalar_head_count(value)
    return [scalar] if scalar is not None else []


def moe_weight_fraction(
    *,
    expert_count: Any = None,
    expert_used_count: Any = None,
    expert_shared_count: Any = None,
    leading_dense_block_count: Any = None,
    block_count: int | None = None,
) -> dict[str, Any]:
    """How much of the *file* participates in one forward pass, for MoE models.

    Why this exists (measured 2026-11-29 on Ling-3.0-tiny, `bailingmoe3`):
    the GGUF is 4.5 GiB because it stores **128 experts**, but a single token only
    routes through **8** of them (`expert_used_count=8`) plus the shared expert.
    Loading the model therefore does *not* need the whole file in VRAM at once at
    the level the old formula assumed — while the old formula multiplied the full
    file size by the `-ngl` ratio and reported **70.98 GiB** for a 4.5 GiB model
    with a 131k context. The number was not "slightly off"; it was unusable.

    What is returned:
      - `active_fraction`: the share of expert weights read per token
        (`used / total`, clamped to (0, 1]). Dense models → 1.0.
      - `dense_blocks` / `moe_blocks`: how the layers split. A model can have a
        few dense leading layers (`leading_dense_block_count`), whose weights are
        always resident.
      - `is_moe`: whether any expert metadata was present.

    **Residency vs. working set.** When every layer is offloaded (`-ngl 99` and
    ``--n-cpu-moe 0``), llama.cpp keeps **all** expert weights resident on the
    GPU; the CUDA model buffer equals the whole file minus the CPU-mapped token
    embedding (measured: Ling 4464.7 MiB). The active fraction is only the
    per-token *working set* — useful to explain CPU/offload behaviour, not to
    size GPU weights. `estimate_vram` therefore charges the full model weights
    (minus the token embedding) to the GPU and keeps these fields for the UI's
    explanation of MoE sparsity.
    """
    def _num(value: Any) -> float:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return 0.0
        return max(0.0, number)

    total_experts = _num(expert_count)
    if total_experts <= 0:
        return {"is_moe": False, "active_fraction": 1.0, "dense_blocks": block_count or 0, "moe_blocks": 0}

    used = _num(expert_used_count)
    shared = _num(expert_shared_count)
    # `used` may legitimately exceed `total` in malformed files; clamp instead of
    # producing a fraction above 1 (which would inflate the estimate).
    effective = min(total_experts, used + shared) if used > 0 else total_experts
    fraction = effective / total_experts if total_experts else 1.0
    fraction = max(0.0, min(1.0, fraction))

    dense = int(_num(leading_dense_block_count))
    blocks = int(block_count or 0)
    moe_blocks = max(0, blocks - dense) if blocks else 0
    return {
        "is_moe": True,
        "active_fraction": fraction,
        "dense_blocks": dense,
        "moe_blocks": moe_blocks,
        "expert_count": int(total_experts),
        "expert_used_count": int(used),
        "expert_shared_count": int(shared),
    }


def compute_overhead_gib(ctx_size: int | None, block_count: int | None = None) -> float:
    """计算缓冲 + CUDA 上下文的估算（GiB）。

    层数是主项：每层都有激活/归约缓冲，层数翻倍这部分也翻倍。ctx 只贡献一小块
    attention 临时空间（32768 token 一个台阶），**不是**线性主导项 —— 详见上方
    常数的注释（线性版本实测高估 6 倍）。
    """
    def _as_number(value: Any) -> float:
        try:
            number = float(value or 0)
        except (TypeError, ValueError, OverflowError):
            # int 可以任意大（`?ctx_size=<401 位数字>`），float() 会抛
            # OverflowError；这类请求属于非法输入，按 0 处理即可，
            # 但绝不能让它变成接口的 500。
            return 0.0
        return max(0.0, number)

    scaled = (
        _COMPUTE_BASE_GIB
        + (_as_number(block_count) / 16.0) * _COMPUTE_PER_16_LAYERS_GIB
        + (_as_number(ctx_size) / 32768.0) * _COMPUTE_PER_32K_CTX_GIB
    )
    return min(scaled, _COMPUTE_MAX_GIB)


def _bytes_per_element(cache_type: Any) -> float:
    return _CACHE_TYPE_BYTES.get(str(cache_type or "f16").lower(), 2.0)


def resolve_gpu_ratio(n_gpu_layers: Any, block_count: int | None) -> float:
    """把 `-ngl` 的取值换算成"上 GPU 的层数占比"。

    `99` / `all` 是惯用的"全部层"写法（99 通常大于实际层数）；
    `auto` 由 llama.cpp 自己决定，我们按"全部"乐观估计并让调用方标注；
    具体数字按 block_count 取比例。
    """
    if not block_count or block_count <= 0:
        return 1.0
    text = str(n_gpu_layers).strip().lower()
    if text in ("all", "auto", ""):
        return 1.0
    try:
        layers = int(float(text))
    except (TypeError, ValueError):
        return 1.0
    if layers < 0:
        # -1 是哨兵："交给 llama-server 判断" —— 未知，按全部乐观估计
        return 1.0
    return max(0.0, min(1.0, layers / block_count))


def estimate_vram(
    *,
    model_bytes: int,
    block_count: int | None,
    ctx_size: int,
    n_gpu_layers: Any = "99",
    cache_type_k: Any = "f16",
    cache_type_v: Any = "f16",
    parallel: int = 1,
    head_count: int | None = None,
    head_count_kv: int | None = None,
    key_length: int | None = None,
    value_length: int | None = None,
    embedding_length: int | None = None,
    kv_offload: bool = True,
    extra_weights_bytes: int = 0,
    attn_layer_count: int | None = None,
    expert_count: Any = None,
    expert_used_count: Any = None,
    expert_shared_count: Any = None,
    leading_dense_block_count: Any = None,
    kv_lora_rank: Any = None,
    key_length_mla: Any = None,
    value_length_mla: Any = None,
    mmproj_offload: bool = True,
    token_embedding_bytes: int = 0,
    cpu_moe: bool = False,
    n_cpu_moe: int = 0,
    expert_weight_bytes: int = 0,
    expert_layer_bytes: dict[int, int] | None = None,
) -> dict[str, Any]:
    """返回显存估算（单位 GiB）。所有输入都来自 GGUF 元数据与当前参数值。

    ``attn_layer_count`` 是**真正持有 KV cache 的层数**，来自张量名扫描
    （见 ``gguf_probe._scan_tensor_names``）。混合架构（Qwen3.5 / Mamba）
    只有部分层是 dense attention，其余层用循环状态、不占 KV。

    这个参数不是可选优化，是正确性前提：实测 Qwen3.5-4B 有 32 个 block，
    但只有 8 层进 KV。按 32 层算出的 KV 是 16 GiB（超过 8 GiB 显卡 2 倍），
    而 llama.cpp 实际只分配 4 GiB —— 那条"必然爆显存"的告警纯属误报，
    用户会为了一个不存在的问题去砍上下文、降层数、换量化。

    ``None`` / 0 表示数不出来（没扫张量），此时回落到 ``block_count``
    **并标注** ``kv_layers_source = "block-count"``，让界面能说明这是保守上界。

    ``cpu_moe`` / ``n_cpu_moe`` mirror llama.cpp's ``--cpu-moe`` and
    ``--n-cpu-moe N``: all expert tensors, or the expert tensors of the first N
    layers, stay in host RAM instead of occupying VRAM. ``expert_weight_bytes``
    and the optional per-layer map come from the tensor table in the GGUF probe
    (the same spans the engine offloads); only ``ffn_*exps`` tensors count.
    """
    ratio = resolve_gpu_ratio(n_gpu_layers, block_count)
    slots = max(1, int(parallel or 1))

    model_bytes = max(0, int(model_bytes))
    extra_bytes = max(0, int(extra_weights_bytes))
    # The token embedding stays in llama.cpp's CPU_Mapped buffer even when every
    # layer is on the GPU. Subtracting it (from tensor offsets, so custom fork
    # quants work too) matches the measured CUDA model buffers to within ~10 MiB.
    token_bytes = min(max(0, int(token_embedding_bytes or 0)), model_bytes)
    weights_gib = (model_bytes + extra_bytes) / GIB

    # ---- MoE weight accounting ----
    # A sparse model's file holds every expert; one token reads a few. Multiplying
    # the whole file by the `-ngl` ratio is what produced 70.98 GiB for a 4.5 GiB
    # model (measured 2026-11-29). The estimator now reports the **working set**:
    # dense layers keep all their weights, sparse layers keep `used/total`.
    moe = moe_weight_fraction(
        expert_count=expert_count,
        expert_used_count=expert_used_count,
        expert_shared_count=expert_shared_count,
        leading_dense_block_count=leading_dense_block_count,
        block_count=block_count,
    )
    if moe["is_moe"] and block_count:
        dense_share = moe["dense_blocks"] / block_count
        sparse_share = moe["moe_blocks"] / block_count
        # Fraction of the file that is actually touched per forward pass.
        active_share = dense_share + sparse_share * moe["active_fraction"]
    else:
        active_share = 1.0
    active_weights_gib = weights_gib * active_share
    # GPU residency uses the full offloaded weights, NOT the MoE active fraction:
    # all expert weights stay resident when their layer is offloaded.
    # ---- MoE expert CPU offload ----
    # --cpu-moe keeps every expert tensor on the CPU; --n-cpu-moe N keeps the
    # expert tensors of layers 0..N-1 there. The probe measures those tensors from
    # the tensor table, so the GPU weights follow the same structure llama.cpp
    # actually offloads (a 4.49 GiB Ling file loses ~3.8 GiB from VRAM).
    expert_bytes = max(0, int(expert_weight_bytes or 0))
    cpu_expert_bytes = 0
    if moe["is_moe"] and expert_bytes > 0 and (cpu_moe or n_cpu_moe):
        if cpu_moe:
            cpu_expert_bytes = expert_bytes
        else:
            try:
                limit = max(0, int(n_cpu_moe or 0))
            except (TypeError, ValueError):
                limit = 0
            if limit > 0:
                layer_map = expert_layer_bytes or {}
                if layer_map:
                    cpu_expert_bytes = sum(
                        max(0, int(size or 0))
                        for layer, size in layer_map.items()
                        if int(layer) < limit
                    )
                else:
                    # No per-layer map (e.g. an older cache): assume the MoE blocks
                    # carry equal expert weight and the first N layers include the
                    # dense leading blocks that have none.
                    moe_blocks = max(1, int(moe.get("moe_blocks") or 0))
                    dense_blocks = max(0, int(moe.get("dense_blocks") or 0))
                    first_moe = max(0, min(moe_blocks, limit - dense_blocks))
                    cpu_expert_bytes = int(expert_bytes * first_moe / moe_blocks)
        cpu_expert_bytes = min(cpu_expert_bytes, expert_bytes)
    gpu_weights_gib = (
        (max(0, model_bytes - token_bytes - cpu_expert_bytes) / GIB) * ratio
    )
    if mmproj_offload and ratio > 0:
        # --mmproj-offload is independent of -ngl; without it the projector stays
        # on the CPU (Bonsai: 629 MB not counted on GPU).
        gpu_weights_gib += extra_bytes / GIB

    # ---- KV cache ----
    # **MLA first.** DeepSeek-style latent attention (and BailingMoE copy of it)
    # does not store K and V per head: it stores one compressed latent vector per
    # token whose width is `kv_lora_rank` (+ the rope half, `key_length_mla`).
    # Multiplying `head_count × key_length` there is wrong by an order of
    # magnitude — measured on Ling-3.0-tiny (bailingmoe3, 131k ctx, q8_0 cache):
    # the per-head formula said **35 GiB** of KV for a 4.5 GiB model.
    mla_rank = _scalar_head_count(kv_lora_rank)
    mla_rope = _scalar_head_count(key_length_mla)
    kv_heads = 0.0
    k_dim = v_dim = None
    head_dim = None
    kv_kind = "head"
    kv_head_counts = _positive_head_counts(head_count_kv)
    if mla_rank or mla_rope:
        # MLA stores ONE latent K per token (K-only; V is reconstructed from it,
        # so llama.cpp allocates 0 bytes of V). Its width is `attention.key_length`
        # when declared (Ling 3.0: 576 = 512 latent + 64 rope; measured KV =
        # 131072 × 6 layers × 576 × 2 bytes = 864 MiB), otherwise latent+rope.
        kv_kind = "mla-latent"
        kv_heads = 1.0
        latent = float(key_length) if key_length else (mla_rank or 0.0) + (mla_rope or 0.0)
        if latent > 0:
            k_dim = latent
            v_dim = 0.0
        else:
            kv_heads = 0.0
    if kv_kind == "head":
        # GQA 模型只有少量 KV 头；没有 KV 头信息时退回 head_count（会偏大，属保守估计）。
        if kv_head_counts:
            kv_heads = sum(kv_head_counts) / len(kv_head_counts)
        else:
            kv_heads = _scalar_head_count(head_count) or 0.0
        if key_length and value_length:
            k_dim, v_dim = key_length, value_length
        elif head_count and embedding_length:
            head_dim = embedding_length / head_count
            k_dim = v_dim = head_dim
        else:
            k_dim = v_dim = None

    # KV 层数：优先用真实 attention 层数，否则回落 block_count（保守）。
    # 两者都拿不到时 kv_layers 保持 None、来由标成 unavailable —— 不能留一个
    # 未赋值的局部变量让整个估算接口 500。
    kv_layers = None
    kv_layers_source = "unavailable"
    if isinstance(head_count_kv, (list, tuple)) and kv_head_counts:
        # A per-layer array says exactly which layers allocate KV (zeros = none).
        # Prefer it over the tensor-name scan, which counts attention layers that
        # may use linear/recurrent attention without a KV cache (Ling: 24 vs 6).
        kv_layers = len(kv_head_counts)
        kv_layers_source = "head-count-kv-array"
    elif isinstance(attn_layer_count, int) and attn_layer_count > 0:
        kv_layers = attn_layer_count
        kv_layers_source = "attention-tensors"
    elif block_count:
        kv_layers = block_count
        kv_layers_source = "block-count"

    # KV 估算的三种可信度：声明的元数据 / 回退推算 / 完全算不出。
    # 混成一个 partial 会把"偏保守"和"只有权重"说成同一件事。
    kv_gib = 0.0
    if kv_layers and ctx_size and kv_heads and k_dim:
        k_bytes = kv_layers * ctx_size * kv_heads * k_dim * _bytes_per_element(cache_type_k)
        v_bytes = (
            kv_layers * ctx_size * kv_heads * (v_dim or 0.0) * _bytes_per_element(cache_type_v)
        )
        kv_gib = (k_bytes + v_bytes) * slots / GIB
        declared = bool(kv_head_counts or mla_rank or mla_rope) and bool(
            key_length or value_length or mla_rank or mla_rope
        )
        kv_source = "declared" if declared else "derived"
    else:
        kv_source = "unavailable"

    # KV 是否算进 GPU：llama.cpp 的 KV offload 是全局开关（-nkvo 才关）
    gpu_kv_gib = kv_gib if (kv_offload and ratio > 0) else 0.0

    compute_gib = compute_overhead_gib(ctx_size, block_count) if ratio > 0 else 0.0

    gpu_total = gpu_weights_gib + gpu_kv_gib + compute_gib
    # CPU side is the weights that stayed on the host (non-offloaded layers,
    # CPU-mapped token embedding and, when disabled, mmproj). MoE active fraction
    # is intentionally not used here either: one file, two residency sides.
    cpu_total = max(0.0, weights_gib - gpu_weights_gib)

    return {
        "weights_gib": round(weights_gib, 2),
        "gpu_weights_gib": round(gpu_weights_gib, 2),
        "cpu_weights_gib": round(cpu_total, 2),
        "kv_cache_gib": round(kv_gib, 2),
        "compute_gib": round(compute_gib, 2),
        "gpu_gib": round(gpu_total, 2),
        "cpu_gib": round(cpu_total, 2),
        "total_gib": round(gpu_total + cpu_total, 2),
        "gpu_ratio": round(ratio, 3),
        "mmproj_offload": bool(mmproj_offload),
        "token_embedding_gib": round(token_bytes / GIB, 3),
        "slots": slots,
        "kv_heads": kv_heads or None,
        "head_dim": round(k_dim, 1) if k_dim else None,
        # KV 层数及其来源：界面据此说明"这是实测层数"还是"按总层数的保守上界"
        "kv_layers": kv_layers,
        "kv_layers_source": kv_layers_source,
        # 界面据此决定提示哪一档（见前端 params.vramPartial*）
        "kv_source": kv_source,
        "kv_kind": kv_kind,
        "partial": kv_source != "declared",
        # MoE facts the panel needs to explain its own number: a 4.5 GiB file that
        # estimates ~6 GiB is only credible if the reader can see "8 of 128 experts
        # are active". `is_moe` false means the dense path (active_share == 1).
        "is_moe": moe["is_moe"],
        "active_weight_fraction": round(active_share, 4),
        "active_weights_gib": round(active_weights_gib, 2),
        "expert_count": moe.get("expert_count"),
        "expert_used_count": moe.get("expert_used_count"),
        "expert_shared_count": moe.get("expert_shared_count"),
        "dense_blocks": moe.get("dense_blocks"),
        "moe_blocks": moe.get("moe_blocks"),
    }


def estimate_for_model(
    model_path: str | Path,
    *,
    ctx_size: int = 8192,
    n_gpu_layers: Any = "99",
    cache_type_k: Any = "f16",
    cache_type_v: Any = "f16",
    parallel: int = 1,
    mmproj_path: str | Path | None = None,
    mmproj_offload: bool = True,
    kv_offload: bool = True,
    cpu_moe: bool = False,
    n_cpu_moe: int = 0,
) -> dict[str, Any]:
    """按当前参数值估算某个模型的显存占用（供接口调用）。

    mmproj counts as weights: on the GPU when ``mmproj_offload`` is true (the
    llama.cpp default), otherwise on the CPU (``--no-mmproj-offload``).
    ``kv_offload=False`` (``--no-kv-offload``) leaves the KV cache on the host, so
    it no longer counts against the GPU. ``cpu_moe`` / ``n_cpu_moe`` keep expert
    tensors in host RAM (``--cpu-moe`` / ``--n-cpu-moe N``).
    """
    path = Path(model_path)
    # scan_tensors=True 是为了拿到 attn_layer_count（KV 层数）。代价是几十毫秒，
    # 换来的是混合架构模型不再被高估 4 倍 —— 这个交换非常划算。
    info = probe_gguf_cached(
        path, scan_tensors=True, stop_at_tokenizer=True
    )
    if info is None:
        return {"probed": False, "error": "不是一个可解析的 GGUF 文件"}

    try:
        model_bytes = os.path.getsize(path)
    except OSError:
        model_bytes = 0

    extra_bytes = 0
    mmproj = str(mmproj_path or "").strip()
    if mmproj:
        try:
            extra_bytes = os.path.getsize(mmproj)
        except OSError:
            extra_bytes = 0

    estimate = estimate_vram(
        model_bytes=model_bytes,
        block_count=info["block_count"],
        ctx_size=int(ctx_size or 0),
        n_gpu_layers=n_gpu_layers,
        cache_type_k=cache_type_k,
        cache_type_v=cache_type_v,
        parallel=parallel,
        head_count=info["head_count"],
        head_count_kv=info["head_count_kv"],
        key_length=info["key_length"],
        value_length=info["value_length"],
        embedding_length=info["embedding_length"],
        extra_weights_bytes=extra_bytes,
        mmproj_offload=mmproj_offload,
        token_embedding_bytes=int(info.get("token_embedding_bytes") or 0),
        attn_layer_count=info.get("attn_layer_count"),
        expert_count=info.get("expert_count"),
        expert_used_count=info.get("expert_used_count"),
        expert_shared_count=info.get("expert_shared_count"),
        leading_dense_block_count=info.get("leading_dense_block_count"),
        kv_lora_rank=info.get("kv_lora_rank"),
        key_length_mla=info.get("key_length_mla"),
        value_length_mla=info.get("value_length_mla"),
        kv_offload=kv_offload,
        cpu_moe=cpu_moe,
        n_cpu_moe=n_cpu_moe,
        expert_weight_bytes=int(info.get("expert_weight_bytes") or 0),
        expert_layer_bytes=info.get("expert_layer_bytes") or None,
    )
    estimate.update({
        "probed": True,
        "error": None,
        "model": str(path),
        "model_bytes": model_bytes,
        "mmproj_bytes": extra_bytes,
        "mmproj_offload": bool(mmproj_offload),
        "token_embedding_bytes": int(info.get("token_embedding_bytes") or 0),
        "ctx_size": int(ctx_size or 0),
        "cache_type_k": str(cache_type_k),
        "cache_type_v": str(cache_type_v),
        # The model's native context ceiling, from the GGUF the probe above already
        # opened — so it costs nothing extra.
        #
        # It belongs in *this* reply because the VRAM panel is where the user sets
        # `ctx_size`, and "is this above what the model was trained for" is a
        # property of the same estimate. Before this field existed the frontend read
        # `native_context` / `n_ctx_train` off this response; neither name has ever
        # been sent by any route, so the ceiling check was permanently false and the
        # context field's `max` never engaged (found 2026-11-26).
        #
        # `None` means the probe could not read it (truncated metadata, unusual
        # architecture). Callers must treat that as "unknown", never as zero.
        "context_length": info.get("context_length"),
    })
    return estimate
