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
    if capacity < 7168 or reserve >= capacity:
        chunks, groups = 16, 8
    elif capacity < 10240 or pressure > capacity // 4:
        chunks, groups = 8, 8
    elif capacity < 14336 or pressure:
        chunks, groups = 4, 4
    elif capacity < 20480 or reserve * 2 > free:
        chunks, groups = 2, 2
    else:
        return Plan(1, 1, False, reserve, 0)
    if work > capacity // 2:
        chunks, groups = min(32, chunks * 2), min(16, groups * 2)
    chunks = min(chunks, max(1, rows // 512))
    groups = min(groups, heads, max(1, rows // 512))
    # 小卡保留搬运空间，较大卡只在余量不足时限制驻留。
    limit = 0
    if capacity < 14336 or pressure:
        ceiling = capacity
        if capacity < 10240:
            ceiling //= 3 if capacity < 7168 else 2
        limit = max(policy.PAGE // MIB, min(ceiling, capacity - reserve))
    return Plan(chunks, groups, groups > 1 and (chunks >= 4 or pressure > 0), reserve, limit)


def _block(block, original, index):
    def forward(x, t_emb, mod_segments, rope_freqs, transformer_options=None, attention=None):
        opts = transformer_options or {}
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


def _budget(state, model, p, device):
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
    try:
        budget.apply(model, adaptive=True)
    except torch.cuda.OutOfMemoryError:
        raise
    except (OSError, RuntimeError, AttributeError) as exc:
        budget.restore()
        state["dynamic"] = False
        LOG.warning("无法设置权重驻留预算，本次改用原生权重管理：%s", exc)


def _prepare(state, model, h, options, small):
    free, total = torch.cuda.mem_get_info(h.device)
    attn = model.blocks[0].attn
    p = plan(h.shape[0], h.shape[1], h.element_size(), attn.heads, attn.head_dim,
             total // MIB, free // MIB, small)
    # 刚回收的权重页会使可用显存上升。同一规模下不因这次回收立即取消预算。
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
    _budget(state, model, p, h.device)
    opts = dict(options)
    if p.limit and (small or total < 10 * 1024 * MIB):
        opts["prefetch_dynamic_vbars"] = False
        if state["dynamic"] and p.chunks > 1:
            # 压低水位前读取的空闲显存不包含刚归还的页，按回收后的余量判断。
            available = torch.cuda.mem_get_info(h.device)[0]
            opts["bz_h3_ff_spare"] = max(0, available - p.reserve * MIB)
    if p.chunks > 1 or p.groups > 1:
        opts.update({KEY: True, "bz_h3_ff_chunks": p.chunks, "minimax_head_chunks": p.groups,
                     "minimax_grouped_proj": p.projection})
    return opts


def _sampling_scope(task):
    def outer(executor, *args, **kwargs):
        current = executor.class_obj.model_patcher
        state = {"dynamic": getattr(current, "is_dynamic", lambda: False)(),
                 "weights": getattr(current, "patches_uuid", None)}
        token = task.set(state)
        try:
            result = executor(*args, **kwargs)
            if "save_timing" in state:
                state["save_timing"]()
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
    return outer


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
                protect = p.projection
                if protect and not small and state.get("budget") and state["dynamic"]:
                    # 大卡的低余量可能来自可回收的常驻权重。降水位后重新核对，
                    # 包括宿主可复用的分配器缓存；低容量设备仍优先保留分组投影。
                    total = torch.cuda.mem_get_info(h.device)[1]
                    if total >= 14336 * MIB and h3_mem.mm.get_free_memory(h.device) >= p.reserve * MIB:
                        protect = False
                selector(state, model, h, transformer_options, mode, protect)
        elif state is not None and not state.get("warned"):
            state["warned"] = True
            record("dense", "当前设备沿用原生计算")
            LOG.warning("智能显存当前仅适用于 NVIDIA CUDA 推理，本次沿用原生计算。")
        return original(h, t_emb, mod_segments, layout, transformer_options)

    patcher.add_object_patch(RUN, run)
    for index, block in enumerate(blocks):
        name = f"diffusion_model.blocks.{index}.forward"
        patcher.add_object_patch(name, _block(block, patcher.get_model_object(name), index))
    patcher.add_wrapper_with_key(WrappersMP.OUTER_SAMPLE, KEY, _sampling_scope(task))
    patcher.add_wrapper_with_key(WrappersMP.OUTER_SAMPLE, h3_mem._GP_KEY, h3_mem._gp_outer)
    return True
