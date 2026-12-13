"""MiniMax H3 显存优化补丁：前馈分块 + 低显存注意力。

移植自 ComfyUI-KJNodes 的 MiniMaxChunkFeedForward / MiniMaxLowVRAMAttention
（nodes/minimax_nodes.py）。两者都只改变计算顺序与释放时机，不改数学，
输出与不打补丁的模型等价：

· 前馈分块（SwiGLU 分块）
    packed 序列的每一行互相独立，int8 激活量化也是逐行做的，所以把两层线性
    沿 token 维切成 n 段分别算，结果与整段算完全一致，峰值显存更低。

· 低显存注意力
    ① qkv GEMM 之后立刻释放 norm 后的 h 和融合的 qkv 缓冲，让 out_proj
       分配时它们已经不在显存里；
    ② 可选按"头分组"把注意力拆成多次调用，核函数内部的临时张量（int8 的
       q/k 拷贝、fp32 累加器）随分组数下降；头之间互相独立，结果不变。

头分组会让每一层注意力被 optimized_attention 调用 n 次（n = 分组数），
这一点对任何按"调用次数"记账的上层补丁都成立，需要它们自行折算。

· 分头组 QKV 投影（minimax_grouped_proj，默认关）
    头分组开启时可选：不再先算整头 QKV，而是按头组直接切片常驻量化权重
    投影→norm/RoPE→注意力→写回，全程不产生整头 QKV 中间量。
    只切打包数据与逐行参数，绝不整块反量化；不能安全切片的层自动回退整层原路。
"""

import dataclasses
import logging
import types
from contextlib import contextmanager
from contextvars import ContextVar

import torch

import comfy.model_management as mm
import comfy.ops
import comfy.quant_ops
from comfy.ldm.modules.attention import optimized_attention
from comfy.ldm.minimax.model import _mod_scale_shift, _mod_gate
from comfy.patcher_extension import WrappersMP
from comfy.quant_ops import QuantizedTensor

log = logging.getLogger("BanzhangSelfLift")

if __package__ and "." in __package__:
    from ..core.h3_memory_status import record
else:
    def record(*args):
        pass  # 单独加载本模块的离线测试没有节点面板。

_GP_KEY = "banzhang_h3_grouped_proj"
_gp_task = ContextVar(_GP_KEY, default=None)


def _make_mlp_chunked_forward(num_chunks, seq_threshold):
    """生成分块版 SwiGLU 前馈的 forward（绑定到 block.mlp 上）。"""

    def chunked_mlp_forward(self, x):
        # 短序列分块只会白白增加开销，所以只有超过阈值才切
        if x.shape[0] > seq_threshold and num_chunks > 1:
            out = torch.empty_like(x)
            offset = 0
            parts = torch.chunk(x, num_chunks, dim=0)
            record("chunks", len(parts))
            for c in parts:
                out[offset:offset + c.shape[0]] = comfy.ops.linear_input_act(
                    self.fc2, self.fc1(c), "swiglu")
                offset += c.shape[0]
            return out
        return comfy.ops.linear_input_act(self.fc2, self.fc1(x), "swiglu")

    return chunked_mlp_forward


def _row_slice(t, a, b):
    """按输出行切常驻量化权重：只切打包数据与逐行参数，绝不整块反量化。

    W6A8 快速内核要求行区间 16 对齐（起点与行数都是 16 的倍数），
    违反会算错值甚至 CUDA 地址崩溃；头维 128 的分组边界天然满足。
    """
    if a % 16 != 0 or (b - a) % 16 != 0:
        raise ValueError(f"行区间 [{a}:{b}] 不满足 16 对齐")
    p = t._params
    if t._layout_cls == "TensorWiseINT8Layout":
        scale = p.scale if p.scale.numel() == 1 else p.scale[a:b]
        params = dataclasses.replace(p, scale=scale, orig_shape=(b - a, p.orig_shape[1]))
        return QuantizedTensor(t._qdata[a:b], t._layout_cls, params)
    corr = p.correction[:, a:b] if p.correction is not None else None
    np = dataclasses.replace(p, scale=p.scale[a:b], s_channel=p.s_channel[a:b],
                             correction=corr, orig_shape=(b - a, p.orig_shape[1]))
    return QuantizedTensor(t._qdata[a:b], t._layout_cls, np)


def _slice_supported(w, dtype, extended):
    if not isinstance(w, QuantizedTensor):
        return (extended and type(w) in (torch.Tensor, torch.nn.Parameter)
                and w.dtype == dtype and dtype in (torch.float16, torch.bfloat16)
                and w.ndim == 2 and w.is_contiguous())
    p = w._params
    if getattr(p, "transposed", False):
        return False
    if extended and w._layout_cls == "TensorWiseINT8Layout":
        return (getattr(p, "is_weight", False) and not getattr(p, "tiled", True)
                and not getattr(p, "convrot", True) and tuple(w._qdata.shape) == tuple(p.orig_shape)
                and (p.scale.numel() == 1 or p.scale.shape in ((p.orig_shape[0],), (p.orig_shape[0], 1))))
    return (w._layout_cls == "AsymW4A8Int8Layout" and not p.mma_packed
            and p.correction is None and p.codebook is None)


def _project_rows(x, w, bias, start, end):
    part_bias = None if bias is None else bias[start:end]
    if isinstance(w, QuantizedTensor):
        return _row_slice(w, start, end).linear_input_act(x, part_bias)
    return torch.nn.functional.linear(x, w[start:end], part_bias)


def _grouped_proj_out(self, x, s, device, dtype, rope_freqs, n, attn_kw):
    """分头组 QKV 投影：每组直接切片常驻量化权重投影→norm/RoPE→注意力→写回。

    全程不产生整头 QKV 中间量；不能安全切片的层返回 None，由调用方走整层原路。
    """
    state = _gp_task.get()

    def miss(reason):
        record("miss")
        record("reason", reason)
        if state is not None:
            state["miss"][reason] = state["miss"].get(reason, 0) + 1
        return None

    qkv_mod = self.qkv_proj
    extended = attn_kw["transformer_options"].get("bz_h3_smart_memory", False)
    if not hasattr(qkv_mod, "weight_function") or not hasattr(qkv_mod, "bias_function"):
        return miss("非宿主线性层")
    if extended and isinstance(qkv_mod.weight, QuantizedTensor) and qkv_mod.weight._layout_cls not in (
            "AsymW4A8Int8Layout", "TensorWiseINT8Layout"):
        return miss("保留原生量化投影")
    if extended and (getattr(qkv_mod, "pre_quant_scale", None) is not None
                     or "forward" in vars(qkv_mod) or getattr(qkv_mod, "_forward_hooks", None)
                     or getattr(qkv_mod, "_forward_pre_hooks", None)):
        return miss("保留投影层自定义处理")
    if (mm.in_training or getattr(qkv_mod, "comfy_force_forward", False)
            or getattr(qkv_mod, "_full_precision_mm", False) or self.head_dim % 16 != 0):
        return miss("训练/全精度强制/头维非16对齐")
    inner = self.heads * self.head_dim
    with comfy.ops.CastBiasWeightContext(qkv_mod, x, offloadable=True,
                                         compute_dtype=dtype, want_requant=True) as (w, b):
        if (isinstance(qkv_mod.weight, QuantizedTensor) and not isinstance(w, QuantizedTensor)
                or not _slice_supported(w, dtype, extended)):
            return miss("当前权重布局不可安全切片")
        out = torch.empty((s, inner), dtype=dtype, device=device)
        qw = kw = None
        rot = 0
        if rope_freqs is not None:
            qw = mm.cast_to(self.q_norm.weight, device=device)
            kw = mm.cast_to(self.k_norm.weight, device=device)
            rot = rope_freqs.shape[-3] * 2
        hs = 0
        for i in range(n):
            size = self.heads // n + (1 if i < self.heads % n else 0)
            he = hs + size
            r0, r1 = hs * self.head_dim, he * self.head_dim
            comfy.ops.run_every_op()
            q = _project_rows(x, w, b, r0, r1)
            k = _project_rows(x, w, b, inner + r0, inner + r1)
            v = _project_rows(x, w, b, 2 * inner + r0, 2 * inner + r1)
            if q is NotImplemented or k is NotImplemented or v is NotImplemented:
                return miss("量化内核拒绝分片")
            v = v.view(s, size, self.head_dim)
            if rope_freqs is not None:
                q = q.view(1, s, size, self.head_dim)
                k = k.view(1, s, size, self.head_dim)
                comfy.quant_ops.ck.rms_rope_split_half_(
                    q, k, rope_freqs, qw, kw, epsilon=self.q_norm.eps, rot_dim=rot)
                q, k = q[0], k[0]
            else:
                q = self.q_norm(q.view(s, size, self.head_dim))
                k = self.k_norm(k.view(s, size, self.head_dim))
            q = q.transpose(0, 1).unsqueeze(0)
            k = k.transpose(0, 1).unsqueeze(0)
            v = v.transpose(0, 1).unsqueeze(0)
            o = optimized_attention(q, k, v, size, **attn_kw)
            out[:, r0:r1] = o.squeeze(0)
            del q, k, v, o
            hs = he
        if state is not None:
            state["hit"] += 1
        record("hit")
        return out


def _gp_outer(executor, *a, **kw):
    """采样范围统计：结束时汇报分组投影生效/回退的调用数。"""
    state = {"hit": 0, "miss": {}}
    token = _gp_task.set(state)
    try:
        return executor(*a, **kw)
    finally:
        _gp_task.reset(token)
        if state["hit"] or state["miss"]:
            misses = sum(state["miss"].values())
            detail = "，".join(f"{r}×{c}" for r, c in state["miss"].items())
            log.info("[班长·H3显存] 分组投影本次采样：%d 次调用生效，%d 次整层回退%s",
                     state["hit"], misses, f"（{detail}）" if detail else "")


def _attn_lowmem_forward(self, x, rope_freqs=None, transformer_options={}):
    """低显存版 Attention.forward。

    原版会把 norm 后的 h 和 (S, 3*inner) 的 qkv 缓冲一直留到 out_proj 分配之后；
    这里在 qkv GEMM 之后立刻释放两者。头分组由 transformer_options 里的
    minimax_head_chunks 控制，未设置时与一次全量调用等价。
    """
    if isinstance(x, list):
        x = x.pop()
    s = x.shape[0]
    device = x.device
    dtype = x.dtype
    n = min(transformer_options.get("minimax_head_chunks", 1), self.heads) if isinstance(transformer_options, dict) else 1
    record("groups", n)
    attn_kw = {"mask": None, "skip_reshape": True, "transformer_options": transformer_options}
    pref_attn = getattr(self, "comfy_attention", None)
    if pref_attn is not None:
        attn_kw["preferred_attention"] = pref_attn
    if n > 1 and isinstance(transformer_options, dict) and transformer_options.get("minimax_grouped_proj"):
        out = _grouped_proj_out(self, x, s, device, dtype, rope_freqs, n, attn_kw)
        if out is not None:
            del x
            return self.out_proj(out)
    qkv = self.qkv_proj(x)
    del x
    q, k, v = qkv.split(self.heads * self.head_dim, dim=-1)
    v = v.view(s, self.heads, self.head_dim)
    if rope_freqs is not None:
        q = q.view(1, s, self.heads, self.head_dim)
        k = k.view(1, s, self.heads, self.head_dim)
        qw = mm.cast_to(self.q_norm.weight, device=device)
        kw = mm.cast_to(self.k_norm.weight, device=device)
        rot = rope_freqs.shape[-3] * 2
        if mm.in_training:
            q, k = comfy.quant_ops.ck.rms_rope_split_half(
                q, k, rope_freqs, qw, kw, epsilon=self.q_norm.eps, rot_dim=rot)
        else:
            comfy.quant_ops.ck.rms_rope_split_half_(
                q, k, rope_freqs, qw, kw, epsilon=self.q_norm.eps, rot_dim=rot)
        q = q[0]
        k = k[0]
    else:
        q = self.q_norm(q.view(s, self.heads, self.head_dim))
        k = self.k_norm(k.view(s, self.heads, self.head_dim))
    q = q.transpose(0, 1).unsqueeze(0)
    k = k.transpose(0, 1).unsqueeze(0)
    v = v.transpose(0, 1).unsqueeze(0)
    if n <= 1:
        out = optimized_attention(q, k, v, self.heads, **attn_kw).squeeze(0)
    else:
        # 头之间互相独立，所以按组算与整体算结果一致；核函数内部临时量随每组头数下降
        out = torch.empty((s, self.heads * self.head_dim), dtype=dtype, device=device)
        hs = 0
        for size in ([self.heads // n + (1 if i < self.heads % n else 0) for i in range(n)]):
            he = hs + size
            o = optimized_attention(q[:, hs:he], k[:, hs:he], v[:, hs:he], size, **attn_kw)
            out[:, hs * self.head_dim:he * self.head_dim] = o.squeeze(0)
            hs = he
    del q, k, v, qkv
    return self.out_proj(out)


# 告诉其它注意力补丁：本 forward 内部已经走 optimized_attention，
# 所以基于 optimized_attention_override 的补丁照常生效，无需再包一层
_attn_lowmem_forward._uses_optimized_attention = True


@contextmanager
def _shared_mlp_weights(mlp, device, spare):
    """只在本层的分块循环中共用宿主搬运缓冲，不跨层缓存或接管外部预取。"""
    native = getattr(comfy, "model_prefetch", None)
    modules = [getattr(mlp, name, None) for name in ("fc1", "fc2")]
    if (not spare or not hasattr(native, "pin_modules") or not hasattr(native, "cleanup_prefetched_modules")
            or any(not hasattr(m, "_v") or hasattr(m, "_prefetch") or "forward" in vars(m)
                   or getattr(m, "_combined_linear", None) is not None
                   or getattr(m, "_forward_hooks", None) or getattr(m, "_forward_pre_hooks", None)
                   or not isinstance(m.weight, QuantizedTensor) for m in modules)):
        yield
        return
    size = sum(comfy.memory_management.vram_aligned_size([m.weight, m.bias]) for m in modules)
    for m in modules:
        for name in ("weight_lowvram_function", "bias_lowvram_function"):
            patch = getattr(m, name, None)
            if patch is not None:
                size += patch.memory_required()
    if size > spare:
        yield
        return
    stream = None
    try:
        stream, _ = native.pin_modules(modules, device)
        yield
    finally:
        try:
            if stream is not None:
                stream.wait_stream(mm.current_stream(device))
        finally:
            native.cleanup_prefetched_modules(mlp, modules)


def _block_lowmem_forward(self, x, t_emb, mod_segments, rope_freqs, transformer_options={}, attention=None):
    """DiTBlock.forward，唯一区别：仅当目标注意力认得 list 释放协议时，才把 h 装在 list 里交给它。"""
    shift_msa, scale_msa, gate_msa, shift_mlp, scale_mlp, gate_mlp = self.adaln_proj(t_emb)
    h = _mod_scale_shift(self.norm1(x), shift_msa, scale_msa, mod_segments)
    if attention is None:
        attention = self.attn
    # 只有确认调用的是 _attn_lowmem_forward 才装进 list 提前释放；
    # self.attn 是 nn.Module（补丁挂在 self.attn.forward 上），需同时检查两者；
    # 第三方注意力补丁不认 list，直接传张量避免 AttributeError 崩溃。
    _target_fn = getattr(attention, "forward", attention)
    if getattr(_target_fn, "__func__", _target_fn) is _attn_lowmem_forward:
        h = [h]
    x = _mod_gate(x, gate_msa, attention(h, rope_freqs=rope_freqs, transformer_options=transformer_options), mod_segments)
    h = _mod_scale_shift(self.norm2(x), shift_mlp, scale_mlp, mod_segments)
    chunks = transformer_options.get("bz_h3_ff_chunks", 1)
    if chunks > 1:
        record("chunks", chunks)
        # 与宿主长序列路径一致，复用调制后的临时张量，避免再分配整段输出。
        with _shared_mlp_weights(self.mlp, h.device, transformer_options.get("bz_h3_ff_spare", 0)):
            for part in h.tensor_split(chunks):
                part.copy_(self.mlp(part))
        return _mod_gate(x, gate_mlp, h, mod_segments)
    return _mod_gate(x, gate_mlp, self.mlp(h), mod_segments)


def _blocks_of(patcher):
    """取 diffusion_model.blocks；取不到返回 None（说明不是 H3 结构）。"""
    try:
        blocks = getattr(patcher.get_model_object("diffusion_model"), "blocks", None)
    except Exception:
        return None
    return blocks if blocks else None


def apply(patcher, ff_chunks=1, ff_seq_threshold=4096, head_chunks=1, grouped_proj=False):
    """在同一个 ModelPatcher 上叠加显存补丁，返回同一个 patcher。"""
    blocks = _blocks_of(patcher)
    if blocks is None:
        log.warning("[班长·H3显存] 模型结构不像 MiniMax H3（取不到 diffusion_model.blocks），已跳过显存补丁")
        return patcher
    if grouped_proj and head_chunks <= 1:
        log.warning("[班长·H3显存] 分组投影需要「注意力头分组」≥2，本次未启用")

    # ---- 前馈分块 ----
    if ff_chunks > 1:
        if hasattr(blocks[0], "mlp") and hasattr(blocks[0].mlp, "fc1"):
            fwd = _make_mlp_chunked_forward(ff_chunks, ff_seq_threshold)
            for idx, block in enumerate(blocks):
                patcher.add_object_patch(f"diffusion_model.blocks.{idx}.mlp.forward",
                                         types.MethodType(fwd, block.mlp))
        else:
            log.warning("[班长·H3显存] 找不到 blocks[*].mlp.fc1/fc2，前馈分块已跳过")

    # ---- 低显存注意力 ----
    if head_chunks > 1:
        if not (hasattr(blocks[0], "attn") and hasattr(blocks[0].attn, "qkv_proj")):
            log.warning("[班长·H3显存] 找不到 blocks[*].attn.qkv_proj，低显存注意力已跳过")
            return patcher

        try:
            total_heads = int(blocks[0].attn.heads)
        except Exception:
            total_heads = 56
        group_count = max(1, min(int(head_chunks), total_heads))

        opts = patcher.model_options.get("transformer_options", {}).copy()
        # 注意力 forward 每次调用都会读这个键，所以串联顺序不影响分组生效
        opts["minimax_head_chunks"] = group_count
        # 让 Sol-Attn 之类的组合逻辑走这条低显存路径
        opts["sol_take_forward"] = _attn_lowmem_forward
        patcher.remove_wrappers_with_key(WrappersMP.OUTER_SAMPLE, _GP_KEY)
        if grouped_proj:
            opts["minimax_grouped_proj"] = True
            patcher.add_wrapper_with_key(WrappersMP.OUTER_SAMPLE, _GP_KEY, _gp_outer)
        else:
            opts.pop("minimax_grouped_proj", None)
        patcher.model_options["transformer_options"] = opts

        composed = False
        for idx, block in enumerate(blocks):
            patcher.add_object_patch(f"diffusion_model.blocks.{idx}.forward",
                                     types.MethodType(_block_lowmem_forward, block))
            attn_key = f"diffusion_model.blocks.{idx}.attn.forward"
            existing = patcher.object_patches.get(attn_key)
            if existing is not None and getattr(existing, "__func__", None) is not _attn_lowmem_forward:
                # 别的注意力补丁（sage / mem eff 等）已经占了这个键：保留它，
                # 只补 block 层的 h 释放
                composed = True
                continue
            patcher.add_object_patch(attn_key, types.MethodType(_attn_lowmem_forward, block.attn))

        if composed:
            log.info("[班长·H3显存] 检测到已存在的注意力补丁，保留其 forward，只叠加 block 层显存释放")

    return patcher
