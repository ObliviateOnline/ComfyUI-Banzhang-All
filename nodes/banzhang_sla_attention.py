# -*- coding: utf-8 -*-
"""
👨‍🏫 班长 H3 注意力加速节点

让 MiniMax-H3 生成得更快：注意力只重点算真正重要的部分，画质基本不变。
内部用的是 ComfyUI 官方 comfy-kitchen 的 sol-attn 内核（自适应挑块：画面
复杂的地方多留、简单的地方少留）；显卡或环境不支持时自动回退到自带的
Triton 内核，节点照常工作。

MiniMax-H3 走的是官方那条「块级替换」路子：QKV 每 4096 个 token 现算一小片
直接喂内核，完整 QKV 从头到尾不存在。比"先把完整 QKV 算出来再稀疏"省掉约
1.9 GB 显存（47135 长度实测 2.40G vs 4.28G），在大分辨率 / 分块放大时不容易
顶到显存上限，加速也就不会忽有忽无。

接在 MODEL 线上：放在 LoRA 加载器之后、采样器之前即可。
分辨率 / 时长越高，提速越明显。

「画面多长才值得加速」由节点首次使用时在本机实测一次并缓存，不用手填。
运行报告只打印在后台控制台（不看也不影响出图）。
"""

import logging

log = logging.getLogger("BanzhangSLA")

# 傻瓜式预设档位：(省计算比例, 开头完整比例/步数, 末尾精修比例/步数, 稳速固定top-k, 触发加速最少步数)
# · 音频保护与计算块大小(64)全部内置锁定为最优值，不再暴露给用户防误操作。
# · 开头/末尾采用总步数比例（0.20 = 前 20%、0.10 = 后 10%，至少 1 步），
#   自动适配 4 步 / 6 步 / 8 步 / 20 步等任意步数，无需手调。
# · 除「全程狂飙」外，其余档位在总步数 <= 2（如 2 步二采精修）时自动走完整算，
#   确保即使挂在总线上也不会误伤二采画质。
SLA_PRESET_OFF = "🚫 关闭（不加速）"
_PRESETS = {
    SLA_PRESET_OFF: (0.0, 0, 0, False, 0),
    "🛡️ 稳画质（省80%·首尾精修）": (0.80, 0.20, 0.10, True, 3),
    "⚖️ 均衡推荐（省85%·稳速）": (0.85, 0.20, 0, True, 3),
    "⚡ 极速（省90%·稳速）": (0.90, 0.20, 0, True, 3),
    "🚀 全程狂飙（省90%·无首尾保护）": (0.90, 0, 0, True, 0),
}
SLA_PRESETS = _PRESETS
_DEFAULT_PRESET = "⚖️ 均衡推荐（省85%·稳速）"

# 每档为（精确计算的块比例，保留完整注意力的末尾步数）。
_SPARK_PRESETS = {
    "🛡️ Spark 稳画质（首尾保护）": (0.30, 1),
    "⚖️ Spark 均衡（推荐）": (0.20, 0),
    "⚡ Spark 极速（预览）": (0.15, 0),
}
H3_ACCEL_PRESETS = [*_PRESETS, *_SPARK_PRESETS]
H3_ACCEL_TOOLTIP = (
    "· Spark 稳画质：30% 的块精确计算，首尾各保留 1 步完整注意力，优先保细节。\n"
    "· Spark 均衡：20% 的块精确计算，首步保留完整注意力，建议从这档开始。\n"
    "· Spark 极速：15% 的块精确计算，首步保留完整注意力，适合预览。\n"
    "· Spark 三档均保护参考和音频，1～2 步精修、短序列自动用完整注意力。\n"
    "· 无 Spark 前缀的档位沿用 SLA；SLA「全程狂飙」也会加速短步数。"
)


# 原生 Spark 最小序列是 12288 行，门槛以上按本机持久化分桶档案或实测选择。
_PROBES = (8, 25, 41)
_DENSE = (None, None, None)


def _strategy(mode, rows, projection, step, count):
    if mode in ("显存优先", "画质优先"):
        return None, mode
    if projection:
        return None, "保留分组投影"
    if step is None or count <= 2:
        return None, "精修保护"
    if mode == "速度优先":
        if step == 1 or rows < 12288:
            return None, "首步或短序列保护"
        return "fast", None
    if rows < 12288:
        return None, "短序列"
    if count >= 8 and step == count:
        return None, "尾步精修保护"
    return "auto", None


def _profile_key(h, opts, state):
    import torch
    from ..core import h3_accel_profile as profile
    try:
        gpu = torch.cuda.get_device_name(h.device)
    except Exception:
        gpu = str(h.device)
    override = opts.get("optimized_attention_override")
    backend = getattr(override, "__qualname__", None) or getattr(override, "__name__", None) or (
        type(override).__name__ if override is not None else "native"
    )
    return profile.bucket_key(gpu, h.dtype, h.shape[0], state.get("dynamic", False), backend)


def _timed(fn, h, rope, opts):
    import torch
    stream = torch.cuda.current_stream(h.device)
    start = torch.cuda.Event(enable_timing=True)
    end = torch.cuda.Event(enable_timing=True)
    start.record(stream)
    y = fn(h, rope_freqs=rope, transformer_options=opts)
    end.record(stream)
    end.synchronize()
    return y, start.elapsed_time(end)


def _monitor(index, samples, candidates, observed, reserve):
    def wrap(original):
        def attention(h, rope_freqs=None, transformer_options=None):
            import torch
            import comfy.model_management as mm
            import comfy.model_prefetch as prefetch
            ref, cold_ms = _timed(original, h, rope_freqs, transformer_options)
            if candidates is None:
                observed.setdefault(index, []).append(cold_ms)
                return ref
            # 仅在参考输出仍驻留时余量充足才额外测量，不重试整层或采样步骤。
            if mm.get_free_memory(h.device) < reserve:
                mm.soft_empty_cache()
                if mm.get_free_memory(h.device) < reserve:
                    return ref
            scores = {}
            full_ms = cold_ms
            with prefetch.pause_malloc_graph():
                # 先在同热态下重测一次完整注意力基准，排除首次权重加载/内核预热污染。
                try:
                    warm, warm_ms = _timed(original, h, rope_freqs, transformer_options)
                    del warm
                    if warm_ms > 0:
                        full_ms = warm_ms
                except torch.cuda.OutOfMemoryError:
                    log.warning("H3 第 %d 层热态基准试算余量不足，停止本次测量，保留完整输出。", index)
                    candidates.clear()
                    return ref
                norm = torch.linalg.vector_norm(ref, dtype=torch.float32)
                for name, funcs in candidates.items():
                    if funcs is None:
                        continue
                    try:
                        # 首个抽测层（第 8 层）先热身一次候选内核，消除首次 CUDA 初始化导致的假慢。
                        if index == _PROBES[0]:
                            warm_cand = funcs[index](h, rope_freqs=rope_freqs, transformer_options=transformer_options)
                            del warm_cand
                        y, duration = _timed(funcs[index], h, rope_freqs, transformer_options)
                        delta = torch.linalg.vector_norm(y.sub_(ref), dtype=torch.float32)
                        scores[name] = (duration, float(delta / norm))
                        del y
                    except torch.cuda.OutOfMemoryError:
                        # 仅可选的试算可放弃。已经算好的完整输出可直接用，正式计算的异常照常传递。
                        log.warning("H3 第 %d 层试算余量不足，停止本次测量，保留完整输出。", index)
                        candidates.clear()
                        return ref
            samples[index] = (full_ms, scores)
            return ref
        return attention
    return wrap


def _adaptive(state, model, h, opts, step, count, patch):
    from ..selflift import h3_mem
    from ..core import h3_accel_profile as profile
    # 按本机显卡+精度+8K 序列分桶复用持久化性能档案，换提示词/重启无需重复抽测。
    key = _profile_key(h, opts, state)
    if state.get("measure_key", key) != key:
        return _DENSE, "任务分桶变化"
    if "measure_key" not in state:
        samples, uses = profile.lookup(key)
        observed = {}
        state.update(measure_key=key, samples=samples, observed=observed)
        state["save_timing"] = lambda: profile.record_result(key, samples, observed, uses)
    samples = state["samples"]
    # 建档试算余量按单层输出张量的 4 倍动态估算（至少 1536 MiB），防止超巨序列（如 15 万行、
    # 单输出 1.5 GB）在试算时叠加多份大张量把显卡推入 Windows 共享内存换页假死。
    out_bytes = h.shape[0] * h.shape[1] * h.element_size()
    probe_reserve = max(1536 * 1024 ** 2, out_bytes * 4)
    try:
        total_bytes = h3_mem.mm.get_total_memory(h.device)
    except Exception:
        total_bytes = 0
    # 激活预留已超过总显存 35% 的超巨序列禁止多份张量并存试算。
    giant_seq = (h.shape[0] >= 65536 and total_bytes > 0
                 and state["last"].reserve * 1024 ** 2 > total_bytes * 0.35)
    if step == 1:
        # 已命中有效分桶档案或超巨序列跳过在线试算。
        if not samples and not state.get("probed") and not giant_seq:
            if h3_mem.mm.get_free_memory(h.device) < probe_reserve:
                h3_mem.mm.soft_empty_cache()
            if h3_mem.mm.get_free_memory(h.device) >= probe_reserve:
                state["probed"] = True
                candidates = {name: _auto_routes(model.blocks, (name,) * 3, patch, lambda _: None)
                              for name in ("sla", "spark")}
                opts["bz_h3_measure"] = {i: _monitor(i, samples, candidates, None, probe_reserve) for i in _PROBES}
        return _DENSE, "首步保护"
    missing = [i for i in _PROBES if i not in samples]
    if missing:
        # 超巨序列（>=65536 行）完整注意力呈平方级爆炸，无法安全试算时直接走分片 SLA 既省显存又避免卡死。
        if giant_seq:
            return ("sla",) * 3, None
        # 首步因动态加载权重导致后层余量不足跳过抽测时，在后续中间步补齐缺失层。
        if step < count and not state.get("reprobed"):
            if h3_mem.mm.get_free_memory(h.device) < probe_reserve:
                h3_mem.mm.soft_empty_cache()
            if h3_mem.mm.get_free_memory(h.device) >= probe_reserve:
                state["reprobed"] = True
                candidates = {name: _auto_routes(model.blocks, (name,) * 3, patch, lambda _: None)
                              for name in ("sla", "spark")}
                opts["bz_h3_measure"] = {i: _monitor(i, samples, candidates, None, probe_reserve) for i in missing}
        return _DENSE, "测量不足"
    selection = profile.choose(samples)
    if selection == _DENSE:
        return selection, "实测优先完整计算"
    # 动态权重换页期间单层耗时混杂 PCIe 搬运抖动，不拿它去和纯热态基准做熔断对比，避免误杀有效加速。
    if not (state.get("dynamic") and state.get("budget")):
        opts["bz_h3_measure"] = {
            i: _monitor(i, samples, None, state["observed"], probe_reserve)
            for i, name in zip(_PROBES, selection) if name
        }
    return selection, None


def _auto_routes(blocks, selection, patch, record):
    # 每次采样独立持有量化统计，不把两套覆盖补丁同时挂到同一层。
    spark = None
    if 'spark' in selection:
        try:
            from comfy_extras import nodes_sparse_attention as native
        except ImportError:
            return None
        cls = getattr(native, "SparseAttnPatch", None)
        if (not cls or not hasattr(native, "h3_sparse_attention")
                or "spark_attn" not in cls.__init__.__code__.co_varnames):
            return None
        spark = cls(tau=1.3, topk_ratio=0.20, vsa=False, spark_attn=True,
                    sigma_start=float("inf"), sigma_end=0.0, min_tokens=12288,
                    dense_blocks=set(), sink_conditioning="exact_kv_and_rows",
                    extra_tokens=0, verbose=False)
    stats = patch._new_state()
    tau = patch._tau_for(0.85)

    def bind(i, attn):
        choice = selection[min(range(3), key=lambda j: abs(i - _PROBES[j]))]
        if choice is None:
            return None

        def attention(h, rope_freqs=None, transformer_options=None):
            if choice == 'spark':
                y = native.h3_sparse_attention(attn, h, rope_freqs, transformer_options, spark, i)
                record("spark")
            else:
                y = patch._h3_producer_attention(attn, h, rope_freqs, transformer_options,
                                                  stats, i, tau, 0.15, patch._SOL_TOKEN_AUG,
                                                  2, 64, fixed_topk=True)
                record("sla")
            return y
        return attention

    return tuple(bind(i, block.attn) for i, block in enumerate(blocks))


def select_attention(state, model, h, opts, mode, protect):
    from ..core.h3_memory_status import record
    from ..sla import patch
    import torch

    rows = h.shape[0]
    step, count, _ = patch._resolve_sigma_step(opts) if (
        mode in ("智能自动", "速度优先") and rows >= 12288 and not protect
    ) else (None, 0, None)
    route, reason = _strategy(mode, rows, protect, step, count)
    if not route:
        record("dense", reason)
        return
    dit_replace = opts.get("patches_replace", {}).get("dit") or {}
    if (any(not getattr(fn, "_bz_interrupt_only", False) for fn in dit_replace.values())
            or any("forward" in vars(b.attn) for b in model.blocks)):
        record("dense", "沿用上游注意力")
        return
    if (not patch._H3_BLOCK_OK or not isinstance(model, patch.MiniMaxH3Model)
            or len(model.blocks) != 50 or h.dtype != torch.bfloat16
            or model.blocks[0].attn.head_dim != patch._H3_HEAD_DIM
            or getattr(opts.get("minimax_h3_layout"), "seq_len", None) != rows
            or not hasattr(patch.ck, "sol_attn_chunked")
            or not patch.ck.sol_attn_is_available(h.device)):
        record("dense", "模型或显卡暂不支持加速")
        return
    if route == "auto":
        route, reason = _adaptive(state, model, h, opts, step, count, patch)
        if route == _DENSE:
            record("dense", reason)
            return
    else:
        from ..core import h3_accel_profile as profile
        samples, _ = profile.lookup(_profile_key(h, opts, state))
        route = profile.fastest_sparse(samples)
    # 分块、条件或形状变化时丢弃上一组统计，避免串用和随瓦片数量增长。
    key = (route, h.device, rows, tuple(opts.get("uuids", ())), opts.get("banzhang_tile_offset"))
    if state.get("route_key") != key:
        state["routes"] = _auto_routes(model.blocks, route, patch, record)
        state["route_key"] = key
    if state["routes"]:
        opts["bz_h3_attention"] = state["routes"]
    else:
        record("dense", "当前版本缺少混合加速接口")


def apply_h3_accel_preset(model, preset_name):
    """由现有下拉框选择一种加速方式，兼容保存过的 SLA 档位。"""
    if preset_name in _SPARK_PRESETS:
        return _apply_spark_preset(model, preset_name)
    if preset_name and preset_name != SLA_PRESET_OFF:
        return apply_sla_preset(model, preset_name)
    return model


def _apply_spark_preset(model, preset_name):
    from ..core.h3_memory_status import record
    try:
        from comfy_extras import nodes_sparse_attention as native
        from comfy.patcher_extension import CallbacksMP, WrappersMP
        if "spark_attn" not in native.SparseAttnPatch.__init__.__code__.co_varnames:
            raise ImportError("当前原生稀疏注意力未提供 Spark")
    except (ImportError, AttributeError) as exc:
        raise RuntimeError("Spark 档需要带原生 Spark-Attn 的 ComfyUI（如 v0.48.0）。") from exc

    from ..sla.patch import _resolve_sigma_step

    diffusion = model.get_model_object("diffusion_model")
    if not isinstance(diffusion, native.MiniMaxH3Model):
        raise ValueError("Spark 档需要连接原生 MiniMax H3 模型。")
    keep_ratio, last_dense = _SPARK_PRESETS[preset_name]
    key = "banzhang_h3_spark"

    class SparkPatch(native.SparseAttnPatch):
        def sol_attn_chunked(self, *args, **kwargs):
            result = super().sol_attn_chunked(*args, **kwargs)
            record("spark")
            return result

        def dense_reason(self, transformer_options, tokens, block_index):
            if transformer_options.get(key, True):
                record("dense", "保护步骤")
                return "班长 Spark 档保留完整注意力"
            reason = super().dense_reason(transformer_options, tokens, block_index)
            if reason:
                record("dense", "序列较短" if tokens < self.min_tokens else "原生完整计算")
            return reason

    def protect_steps(executor, x, timestep, context, transformer_options=None, **kwargs):
        options = (transformer_options or {}).copy()
        step, count, _ = _resolve_sigma_step(options)
        options[key] = step is None or count <= 2 or step == 1 or step > count - last_dense
        return executor(x, timestep, context, transformer_options=options, **kwargs)

    # 只接原生 H3 分片路径。完整注意力继续使用当前 MODEL 选定的后端。
    patch = SparkPatch(tau=1.3, topk_ratio=keep_ratio, vsa=False, spark_attn=True,
                       sigma_start=float("inf"), sigma_end=0.0, min_tokens=12288,
                       dense_blocks=set(), sink_conditioning="exact_kv_and_rows",
                       extra_tokens=0, verbose=False)
    import torch

    def wrap_block_patch(block, index):
        inner = native.make_h3_block_patch(block, index, patch)
        head_dim = getattr(native, "HEAD_DIM", 128)
        ck = getattr(native, "ck", None)

        def block_patch(args, extra):
            x = args.get("img")
            if (args.get("rope_freqs") is None or x is None or x.dtype != torch.bfloat16
                    or x.device.type != "cuda" or block.attn.head_dim != head_dim):
                record("dense", "模型精度或设备暂不支持 Spark")
                return extra["original_block"](args)
            if ck is not None and not ck.sol_attn_is_available(x.device):
                record("dense", "显卡没有可用 Spark 内核")
                return extra["original_block"](args)
            return inner(args, extra)

        return block_patch

    for index, block in enumerate(diffusion.blocks):
        model.set_model_patch_replace(wrap_block_patch(block, index),
                                      "dit", "double_block", index)
    model.remove_wrappers_with_key(WrappersMP.DIFFUSION_MODEL, key)
    model.add_wrapper_with_key(WrappersMP.DIFFUSION_MODEL, key, protect_steps)
    model.add_callback_with_key(CallbacksMP.ON_CLEANUP, key, lambda _: patch.reset())
    log.info("[班长Spark] %s，精确块 %.0f%%，1～2 步精修使用完整注意力。", preset_name, keep_ratio * 100)
    return model


def apply_sla_preset(model, preset_name=_DEFAULT_PRESET):
    """按原有预设给 H3 模型挂上 SLA 加速。"""
    sparsity, first_steps, last_steps, fixed_topk, min_steps = _PRESETS.get(
        preset_name, _PRESETS[_DEFAULT_PRESET]
    )
    if sparsity <= 0.0:
        log.info("[班长SLA] 当前档位「%s」，跳过加速（原速完整算）", preset_name)
        return model
    try:
        from ..sla import engine_status, patch_h3_sla

        log.info("[班长SLA] 档位：%s | 本机加速档位：%s", preset_name, engine_status())
        return patch_h3_sla(
            model,
            sparsity_ratio=sparsity,
            block_size=64,
            min_seq_len=0,
            dense_first_steps=first_steps,
            dense_last_steps=last_steps,
            protect_audio=True,          # 音频始终强制保护
            protect_cap=0,
            fixed_topk=fixed_topk,       # 稳速固定 top-k，告别时快时慢
            min_steps_to_accel=min_steps, # 2步及以下二采精修自动跳过保画质
        )
    except Exception as exc:
        log.warning(
            "[班长SLA] 加速没挂上，这次按不加速跑（不影响出图）。原因：%s: %s\n"
            "  常见情况：① ComfyUI 版本偏旧，没自带 comfy_kitchen（官方内核）"
            "② 显卡算力低于 sm_80 ③ ComfyUI 内部接口变了。",
            type(exc).__name__, exc)
        log.debug("[班长SLA] 挂载失败详情", exc_info=True)
        return model


class BanZhang_SLABlockSparseAttention:
    """H3 注意力加速（傻瓜版）：一键选档，内置音频保护与稳速模式。"""

    DESCRIPTION = (
        "让 MiniMax-H3 生成更快：拖出来接在「LoRA 之后、一采采样器之前」即可，无需调参。\n"
        "· 声音全程自动保护，不会把人声/配乐搞怪\n"
        "· 内置稳速模式，每步耗时稳定，不再忽快忽慢\n"
        "· 总步数 ≤ 2（如 2 步二采精修）自动走完整算保画质（全程狂飙档除外）\n"
        "\n【怎么选档】\n"
        "· 新手直接用默认「均衡推荐」即可\n"
        "· 想要更稳的细节 → 选「稳画质」\n"
        "· 赶时间/预览 → 选「极速」或「全程狂飙」\n"
        "（也可直接在「💾 H3 显存优化」节点里一站式开启，本节点保留供旧工作流兼容）"
    )

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "模型": ("MODEL",),
                "加速档位": (
                    list(_PRESETS.keys()),
                    {
                        "default": _DEFAULT_PRESET,
                        "tooltip": (
                            "一键选择加速强度（声音已自动全程保护，速度恒定不漂移）：\n"
                            "· 关闭：完全不加速，用于对比画质\n"
                            "· 稳画质：省 80%，开头+结尾完整算，最保细节（≤2步自动跳过）\n"
                            "· 均衡推荐（默认）：省 85%，第 1 步完整保构图（≤2步自动跳过）\n"
                            "· 极速：省 90%，第 1 步完整保构图，对齐官方加速档（≤2步自动跳过）\n"
                            "· 全程狂飙：省 90%，从头加速到尾，2步也强行加速"
                        ),
                    },
                ),
            },
        }

    RETURN_TYPES = ("MODEL",)
    FUNCTION = "apply_sla"
    CATEGORY = "👨‍🏫班长/模型优化"

    def apply_sla(self, 模型, 加速档位=_DEFAULT_PRESET, **kwargs):
        return (apply_sla_preset(模型, 加速档位),)


# ============================================================
# 节点注册
# ============================================================
NODE_CLASS_MAPPINGS = {
    "BanZhang_SLABlockSparseAttention": BanZhang_SLABlockSparseAttention,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "BanZhang_SLABlockSparseAttention": "🧠 H3 SLA 注意力加速",
}
