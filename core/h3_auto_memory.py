"""简版 H3 按当前前向的真实序列规划显存，旧版固定档独立保留。"""
import inspect
import logging
from contextvars import ContextVar
from typing import NamedTuple
from types import MethodType

import torch
from comfy.patcher_extension import WrappersMP

from ..selflift import h3_mem
from . import h3_prefetch_policy as policy
from . import h3_smart_budget as smart
from .h3_diffusion_cache import (
    H3DiffusionCache,
    extract_sampling_steps,
    select_auto_cache_preset,
)
from .h3_memory_status import record

LOG = logging.getLogger("班长 H3 智能显存")
KEY = "bz_h3_smart_memory"
RUN = "diffusion_model._run_blocks"
MIB = policy.MIB


class Plan(NamedTuple):
    chunks: int
    groups: int
    projection: bool
    reserve: int
    limit: int


def plan(rows, width, itemsize, heads, head_dim, total, free, small=False):
    """容量单位 MiB。预留是工作区估计，不是对整卡峰值的保证。"""
    capacity = min(total, 6144) if small else total
    # 延续原有五份激活的估计，同时覆盖完整 QKV 回退时更宽的注意力内维。
    work = (rows * itemsize * max(5 * width, 2 * width + 3 * heads * head_dim) + MIB - 1) // MIB
    margin = min(1536, max(512, capacity // 8))
    reserve = work + margin
    # 短序列限制拆分次数，避免把小矩阵再切成几十份。
    pressure = max(0, reserve - free)
    # 事前流式判据：扣掉激活预留后留给常驻权重的物理空间不足完整模型（~16 GiB）且激活可观时，
    # 第 1 步开局就主动开启流式权重上限，避免跑到中后层才撞爆显存掉进 Windows 共享内存。
    proactive_stream = (capacity - reserve < 16384 and work >= capacity // 6)
    if capacity < 7168 or reserve >= capacity:
        chunks, groups = 16, 8
    elif capacity < 10240 or pressure > capacity // 4:
        chunks, groups = 8, 8
    elif capacity < 14336 or pressure or work > capacity // 3:
        chunks, groups = 4, 4
    elif capacity < 20480 or reserve * 2 > free or proactive_stream:
        chunks, groups = 2, 2
    else:
        return Plan(1, 1, False, reserve, 0)
    if work > capacity // 2:
        chunks, groups = min(32, chunks * 2), min(16, groups * 2)
    chunks = min(chunks, max(1, rows // 512))
    groups = min(groups, heads, max(1, rows // 512))
    # 小卡始终保留搬运空间；大卡在余量不足或事前预判装不下完整模型+激活时即刻开启流式上限。
    limit = 0
    if capacity < 14336 or pressure or proactive_stream:
        ceiling = capacity
        if capacity < 10240:
            ceiling //= 3 if capacity < 7168 else 2
        pad = 1024 if (proactive_stream and capacity >= 14336 and not pressure) else 0
        limit = max(policy.PAGE // MIB, min(ceiling, capacity - reserve - pad))
    return Plan(chunks, groups, groups > 1 and (chunks >= 4 or pressure > 0), reserve, limit)


def _block(block, original, index):
    def forward(x, t_emb, mod_segments, rope_freqs, transformer_options=None, attention=None):
        opts = transformer_options or {}
        # 仅在采样内抽查几个层边界。预取已开始，不在层内改动正被使用的页；
        # 但跌破安全底线时可无同步调大后续层前馈分块，零竞态压低本步剩余峰值。
        watch = opts.get("bz_h3_free_samples")
        if watch is not None and index in (0, 12, 25, 41, 49):
            free, total = torch.cuda.mem_get_info(x.device)
            probe = opts.get("bz_h3_gpu_probe")
            avail_mib = (probe.available(free, total) if probe else free) // MIB
            watch.append(avail_mib)
            floor_mib = opts.get("bz_h3_floor_mib", 0)
            if floor_mib and avail_mib < floor_mib:
                max_chunks = min(32, max(1, x.shape[0] // 512))
                cur_chunks = opts.get("bz_h3_ff_chunks", 1)
                new_chunks = min(max_chunks, max(4, cur_chunks * 2))
                if new_chunks > cur_chunks:
                    opts[KEY] = True
                    opts["bz_h3_ff_chunks"] = new_chunks
                    opts.setdefault("minimax_head_chunks", 1)
                    if not opts.get("bz_h3_step_fallback_logged"):
                        opts["bz_h3_step_fallback_logged"] = True
                        LOG.warning("智能显存：第 %d 层实测余量仅 %d MiB（低于底线 %d MiB），"
                                    "本步剩余层前馈分块临时增至 %d 块保底。",
                                    index, avail_mib, floor_mib, new_chunks)
        routes = opts.get("bz_h3_attention")
        if routes and attention is None and rope_freqs is not None and "forward" not in vars(block.attn):
            attention = routes[index]
        # 原生 Spark 或其他插件提供了注意力时，只分块前馈，保留其计算路径。
        if attention is None and opts.get(KEY) and opts["minimax_head_chunks"] > 1 and "forward" not in vars(block.attn):
            attention = MethodType(h3_mem._attn_lowmem_forward, block.attn)
        monitor = opts.get("bz_h3_measure")
        if monitor and index in monitor and rope_freqs is not None:
            attention = monitor[index](attention or block.attn)
        if not opts.get(KEY):
            record("native", True)
            return original(x, t_emb, mod_segments, rope_freqs, transformer_options=opts, attention=attention)
        return h3_mem._block_lowmem_forward(block, x, t_emb, mod_segments, rope_freqs, opts, attention)
    return forward


def _budget(state, model, p, device, elastic=False):
    budget = state.get("budget")
    if not p.limit or not state["dynamic"]:
        if budget is not None:
            budget.restore()
            state["budget"] = None
        return
    if budget is None:
        budget = policy._Budget(device, p.limit, p.reserve)
        state["budget"] = budget
    budget.limit, budget.headroom = p.limit * MIB, p.reserve * MIB
    if elastic:
        budget.probe = state.get("probe")
        budget.returned = state.get("returned", 0)
    try:
        budget.apply(model, adaptive=True, elastic=elastic)
    except torch.cuda.OutOfMemoryError:
        raise
    except (OSError, RuntimeError, AttributeError) as exc:
        budget.restore()
        state["dynamic"] = False
        LOG.warning("无法设置权重驻留预算，本次改用原生权重管理：%s", exc)


def _transfer_mib(model):
    """按实际动态层与低显存补丁估算单块搬运空间，只读尺寸，不触碰权重数据。"""
    largest = 0
    for block in model.blocks:
        size = 0
        for module in block.modules():
            region = getattr(module, "_v", None)
            if region is None:
                continue
            size += region[2]
            for name in ("weight_lowvram_function", "bias_lowvram_function"):
                patch = getattr(module, name, None)
                if patch is not None:
                    size += patch.memory_required()
        largest = max(largest, size)
    return (largest + MIB - 1) // MIB


def _smart_plan(state, model, h, options, total, free):
    mm = policy.mm
    if "arenas" not in state:
        arenas = ()
        if state["dynamic"]:
            arenas = tuple(dict.fromkeys(m._v[0] for b in model.blocks for m in b.modules()
                                         if getattr(m, "_v", None) is not None))
        state["arenas"] = arenas
        try:
            state["block_mib"] = _transfer_mib(model) if arenas else 0
        except (AttributeError, IndexError, OSError, TypeError, ValueError) as exc:
            state["block_mib"] = 0
            LOG.warning("无法估算原生块预取余量，按层搬运：%s", exc)
    arenas = state["arenas"] if state["dynamic"] else ()
    page = policy.PAGE
    # VBAR 的 max_size 是虚拟地址上限，实际分配到 offset。缺少 offset 时保守走预算。
    weights = sum(((getattr(a, "offset", 0) or a.max_size) + page - 1) // page
                  for a in arenas) * (page // MIB)
    loaded = sum(a.loaded_size() for a in arenas) // MIB
    if state.get("probe") and arenas:
        state["returned"] = state["probe"].observe(mm, arenas)
    block = state["block_mib"] if arenas else 0
    ram = smart.system_memory()
    streams = getattr(mm, "NUM_STREAMS", 0)
    if (not options.get("prefetch_dynamic_vbars") or not streams
            or getattr(mm, "DISABLE_PINNED_MEMORY", False)
            or not getattr(mm, "device_supports_non_blocking", lambda _: False)(h.device)):
        streams = 0
    host = int(getattr(mm, "extra_reserved_memory", lambda: 0)() // MIB)
    # 一次采样内记录低水位：遇压立即清零回收余量并加罚，实测宽裕则按比例快速回补（适配 4 步短采样）。
    samples = state.get("free_samples")
    penalty = state.get("penalty", 0)
    slack = state.get("slack", 0)
    floor = max(host, 512)
    if samples:
        lowest = min(samples)
        if lowest < floor:
            slack = 0
            penalty = min(total // 4, penalty + floor - lowest + 128)
        elif lowest > floor + 256:
            surplus = (lowest - floor - 128) * 3 // 4
            if penalty > 0:
                cut = min(penalty, surplus)
                penalty -= cut
                surplus -= cut
            if surplus > 0:
                slack = min(total // 4, slack + surplus)
    state["penalty"] = penalty
    state["slack"] = slack
    state["free_samples"] = []
    attn = model.blocks[0].attn
    fc1 = getattr(getattr(model.blocks[0], "mlp", None), "fc1", None)
    ff_width = getattr(fc1, "out_features", None) or 6 * h.shape[1]
    prefer_vram = state.get("mode") == "显存优先"
    no_nvml_pad = min(1024, max(256, total // 16)) if state.get("no_nvml") else 0
    d = smart.decide(h.shape[0], h.shape[1], h.element_size(), attn.heads, attn.head_dim,
                     ff_width, total, free, loaded, weights, block, streams, ram,
                     host, penalty, page // MIB,
                     prefer_vram=prefer_vram, no_nvml_pad=no_nvml_pad, slack=slack,
                     peak_work=state.get("peak_work_mib", 0))
    state["tight"] = d.tight
    state["ram"] = ram
    state["floor_mib"] = floor
    state["weights_mib"] = weights
    state["loaded_mib"] = loaded
    if ram.total > 0 and ram.spare == 0 and not state.get("ram_warned"):
        state["ram_warned"] = True
        LOG.warning("智能显存：系统物理可用内存偏紧（可用 %d / 总量 %d MiB），"
                    "已自动关闭预取与步间缓存；请关闭其他高内存程序。",
                    ram.available, ram.total)
    elif ram.total > 0 and ram.commit_spare == 0 and not state.get("commit_warned"):
        state["commit_warned"] = True
        LOG.warning("智能显存：Windows 虚拟内存提交额度偏紧（剩余提交 %d MiB，物理可用 %d MiB），"
                    "已自动停用步间缓存但保留只读权重预取；若需步间缓存请增大页面文件。",
                    ram.commit_available, ram.available)
    if not state["dynamic"] and d.tight and not state.get("static_warned"):
        state["static_warned"] = True
        LOG.warning("智能显存：当前未启用动态显存（静态加载），仅可分块降低计算峰值，"
                    "无法限制权重常驻；小显存建议开启 ComfyUI 动态显存。")
    p = Plan(d.chunks, d.groups, d.groups > 1 and (d.groups >= 4 or d.tight), d.reserve, d.limit)
    return p, d


def _prepare(state, model, h, options, small):
    free, total = torch.cuda.mem_get_info(h.device)
    adaptive = state.get("smart", False)
    if adaptive:
        # 先清池再算账：上游刚卸载大模型时 PyTorch 缓存池常攥着数 GB 空闲块，
        # mem_get_info 看不到它们，先归还再测余量可避免把大/中卡误判成小卡限速。
        mem_res = getattr(torch.cuda, "memory_reserved", None)
        mem_alloc = getattr(torch.cuda, "memory_allocated", None)
        if callable(mem_res) and callable(mem_alloc):
            cached_free = max(0, mem_res(h.device) - mem_alloc(h.device))
            first_step = state.get("last") is None
            if (first_step and cached_free >= 2 * policy.PAGE) or (
                    cached_free >= 4 * policy.PAGE and free < total - 256 * MIB):
                soft_empty = getattr(policy.mm, "soft_empty_cache", None)
                if callable(soft_empty):
                    soft_empty()
                    free, total = torch.cuda.mem_get_info(h.device)
        probe = state.get("probe")
        if probe:
            free = probe.available(free, total)
        p, decision = _smart_plan(state, model, h, options, total // MIB, free // MIB)
    else:
        attn = model.blocks[0].attn
        p = plan(h.shape[0], h.shape[1], h.element_size(), attn.heads, attn.head_dim,
                 total // MIB, free // MIB, small)
        previous = state.get("last")
        if previous and previous.limit and previous.reserve == p.reserve and not p.limit:
            p = previous
    if state.get("last") != p:
        target = f"{p.limit} MiB" if p.limit and state["dynamic"] else "原生管理"
        LOG.info("智能显存：序列 %d，可用 %d MiB，前馈 %d 块，注意力最多 %d 组，"
                 "分组投影%s，预计预留 %d MiB，权重上限 %s。",
                 h.shape[0], free // MIB, p.chunks, p.groups,
                 "按层尝试" if p.projection else "关闭", p.reserve, target)
        if p.limit and not state["dynamic"]:
            LOG.warning("动态显存管理不可用，仅调整计算分块，权重由宿主管理。")
        state["last"] = p
    _budget(state, model, p, h.device, adaptive)
    opts = dict(options)
    if adaptive:
        opts["bz_h3_free_samples"] = state["free_samples"]
        opts["bz_h3_floor_mib"] = state.get("floor_mib", 512)
        if probe:
            opts["bz_h3_gpu_probe"] = probe
        budget = state.get("budget")
        shares = budget.shares if budget and state["dynamic"] else {}
        # 扣除还未填入的权重，不能将它们当作可分配给搬运的显存。
        if shares:
            available = torch.cuda.mem_get_info(h.device)[0]
            if probe:
                available = probe.available(available, total)
            available -= sum(max(0, cap - a.loaded_size()) for a, cap in shares.items())
        else:
            available = free - max(0, state["weights_mib"] - state["loaded_mib"]) * MIB
        # p.reserve 已包含 decision.transfer；留出一页对齐容差，避免 32 MiB 页边界误差误杀原生预取。
        min_safe = (state["floor_mib"] + state["block_mib"]) * MIB
        allow = bool(decision.transfer and state["dynamic"]
                     and available >= min_safe
                     and available + policy.PAGE >= p.reserve * MIB)
        opts["prefetch_dynamic_vbars"] = allow
        if not allow and p.chunks > 1 and state["dynamic"]:
            opts["bz_h3_ff_spare"] = max(0, available - (p.reserve - state["block_mib"]) * MIB)
        cap = sum(shares.values()) // MIB
        status = (cap, allow, state["tight"])
        if state.get("stream_status") != status:
            state["stream_status"] = status
            ram = state["ram"]
            LOG.info("智能显存：显存 %d MiB，已驻留 %d MiB，预算 %s，内存可用/总量 %d/%d MiB，"
                     "内存预留 %d MiB，宿主锁页 %.0f MiB，%s。",
                     total // MIB, state["loaded_mib"], f"{cap} MiB" if cap else "宿主管理",
                     ram.available, ram.total, ram.floor, getattr(policy.mm, "TOTAL_PINNED_MEMORY", 0) / MIB,
                     "允许原生块预取" if allow else "按层搬运")
    elif p.limit and (small or total < 10 * 1024 * MIB):
        opts["prefetch_dynamic_vbars"] = False
        if state["dynamic"] and p.chunks > 1:
            opts["bz_h3_ff_spare"] = max(0, torch.cuda.mem_get_info(h.device)[0] - p.reserve * MIB)
    if p.chunks > 1 or p.groups > 1:
        opts.update({KEY: True, "bz_h3_ff_chunks": p.chunks, "minimax_head_chunks": p.groups,
                     "minimax_grouped_proj": p.projection})
    return opts


def _sampling_scope(task, mode=None, small=False):
    def outer(executor, *args, **kwargs):
        current = executor.class_obj.model_patcher
        n_steps = extract_sampling_steps(args, kwargs)
        cache_preset = select_auto_cache_preset(mode=mode, small=small, total_steps=n_steps)
        cache_obj = H3DiffusionCache(preset=cache_preset) if cache_preset else None
        is_smart = mode in ("智能自动", "显存优先", "画质优先", "速度优先")
        if cache_obj is not None and is_smart:
            cache_obj.memory_guard = smart.system_memory
        state = {"dynamic": getattr(current, "is_dynamic", lambda: False)(),
                 "smart": is_smart,
                 "mode": mode,
                 "weights": getattr(current, "patches_uuid", None),
                 "cache": cache_obj,
                 "cache_steps": n_steps}
        token = task.set(state)
        try:
            if state["smart"] and not torch.version.hip:
                probe = smart.GpuProbe(torch.cuda, getattr(current, "load_device", None))
                state["probe"] = probe
                if probe.nv is None and getattr(getattr(smart, "sys", None), "platform", "") == "win32":
                    state["no_nvml"] = True
                    LOG.info("智能显存：未检测到 NVML 驱动接口，已自动增加安全显存余量以防后台程序抢占。")
                if state["dynamic"]:
                    probe.observe(policy.mm)
            result = executor(*args, **kwargs)
            if "save_timing" in state:
                state["save_timing"]()
            if cache_obj is not None and (cache_obj.skip_count > 0 or cache_obj.run_count > 0):
                total_calls = cache_obj.run_count + cache_obj.skip_count
                LOG.info(
                    "步间缓存（%s，%d 步任务）：命中跳过 %d / %d 次前向（3×3 防重影保护已生效）。",
                    cache_obj.preset, n_steps, cache_obj.skip_count, total_calls,
                )
            return result
        except torch.cuda.OutOfMemoryError as exc:
            # 保留 OOM 类型，宿主依赖该类型卸载模型；不重放已经执行的采样步骤。
            p = state.get("last")
            if p is None:
                hint = "显存不足，尚未进入 H3 分块计算。请先检查模型加载和参考素材占用。"
            else:
                hint = (f"H3 采样显存不足，最近一次前馈分为 {p.chunks} 块。"
                        "请先关闭其他占用显存的程序，尝试显存优先，仍不足时缩短视频或降低分辨率。")
            exc.args = (hint + "\n" + str(exc),)
            raise
        finally:
            try:
                if state.get("budget") is not None:
                    state["budget"].restore()
            finally:
                task.reset(token)
                if state.get("probe"):
                    state["probe"].close()
    return outer


def _can_grouped_proj(model):
    # 与 selflift/h3_mem._grouped_proj_out 的前置拦截对齐：挂了 LoRA 等自定义投影时
    # 分组投影会全量回退，不应继续以此拦截稀疏加速。
    qkv = getattr(getattr(model.blocks[0], "attn", None), "qkv_proj", None)
    if qkv is None or not hasattr(qkv, "weight_function") or not hasattr(qkv, "bias_function"):
        return False
    return not (getattr(qkv, "pre_quant_scale", None) is not None
                or "forward" in vars(qkv)
                or getattr(qkv, "_forward_hooks", None)
                or getattr(qkv, "_forward_pre_hooks", None))


def attach(patcher, small=False, *, mode=None, selector=None):
    model = patcher.get_model_object("diffusion_model")
    blocks = getattr(model, "blocks", None)
    if (not blocks or not hasattr(model, "_run_blocks") or not hasattr(model, "latents_dim")
            or not all(hasattr(getattr(blocks[0], "attn", None), k)
                       for k in ("heads", "head_dim", "qkv_proj", "out_proj"))):
        LOG.warning("未识别到原生 H3 计算层，保留原模型。")
        return
    if RUN in patcher.object_patches or any(
            f"diffusion_model.blocks.{i}.forward" in patcher.object_patches for i in range(len(blocks))):
        LOG.warning("已有计算层补丁，保留上游设置，智能显存不重复叠加。")
        return
    original = patcher.get_model_object(RUN)
    if (list(inspect.signature(original).parameters) !=
            ["h", "t_emb", "mod_segments", "layout", "transformer_options"]
            or "attention" not in inspect.signature(type(blocks[0]).forward).parameters):
        LOG.warning("当前 H3 计算接口不兼容，保留原模型。")
        return
    task = ContextVar(KEY, default=None)

    def run(h, t_emb, mod_segments, layout, transformer_options):
        state = task.get()
        if state is not None and h.is_cuda and not torch.version.hip and not h3_mem.mm.in_training:
            transformer_options = _prepare(state, model, h, transformer_options, small)
            if selector is not None:
                p = state["last"]
                # 分片 SLA/Spark 本身不构建完整 QKV，同样压低注意力峰值显存；
                # 仅在「显存优先」或 6G 级极限卡时强制保留分组投影，8G/12G+ 允许同时省显存与加速。
                total_mib = torch.cuda.mem_get_info(h.device)[1] // MIB
                protect = (p.projection and _can_grouped_proj(model)
                           and (small or total_mib < 7168))
                if state.get("tight"):
                    record("dense", "显存余量不足，停止额外试算")
                else:
                    selector(state, model, h, transformer_options, mode, protect)
        elif state is not None and not state.get("warned"):
            state["warned"] = True
            record("dense", "当前设备沿用原生计算")
            LOG.warning("智能显存当前仅适用于 NVIDIA CUDA 推理，本次沿用原生计算。")
        cache_obj = state.get("cache") if state is not None else None
        if cache_obj is not None and state.get("tight"):
            cache_obj.windows.clear()
            cache_obj = None
        track_peak = bool(state is not None and state.get("smart") and h.is_cuda and not torch.version.hip)
        alloc_before = 0
        if track_peak:
            try:
                alloc_before = torch.cuda.memory_allocated(h.device)
                torch.cuda.reset_peak_memory_stats(h.device)
            except (RuntimeError, AttributeError):
                track_peak = False
        try:
            if cache_obj is not None and getattr(cache_obj, "enabled", False):
                def _run_core(_dm, _h, _t_emb, _mod_seg, _layout, _opts):
                    return original(_h, _t_emb, _mod_seg, _layout, _opts)
                return cache_obj.run_blocks(model, _run_core, h, t_emb, mod_segments, layout, transformer_options)
            return original(h, t_emb, mod_segments, layout, transformer_options)
        finally:
            if track_peak:
                try:
                    peak_delta = max(0, torch.cuda.max_memory_allocated(h.device) - alloc_before) // MIB
                    if peak_delta > 0:
                        prev_peak = state.get("peak_work_mib", 0)
                        state["peak_work_mib"] = max(prev_peak, peak_delta) if prev_peak else peak_delta
                except (RuntimeError, AttributeError):
                    pass

    patcher.add_object_patch(RUN, run)
    for index, block in enumerate(blocks):
        name = f"diffusion_model.blocks.{index}.forward"
        patcher.add_object_patch(name, _block(block, patcher.get_model_object(name), index))
    patcher.add_wrapper_with_key(WrappersMP.OUTER_SAMPLE, KEY, _sampling_scope(task, mode=mode, small=small))
    patcher.add_wrapper_with_key(WrappersMP.OUTER_SAMPLE, h3_mem._GP_KEY, h3_mem._gp_outer)
    return True
