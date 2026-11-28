"""RelayVSR 局部矩形窗口注意力的 Triton 零 Gather 内核。

直接按 2D 空间块（8x8 query tile）在片上 SRAM 扫描各帧的窗口包围盒并做
FlashAttention-2 online softmax，彻底消除原 SDPA 路径的 index_select K/V
全局显存拷贝（最高 1GB）与布局掩码缓存（最高 1GB）。

本模块仅在检测到可用 Triton + CUDA 时被软加载；缺少 Triton 时自动回退到
原 PyTorch SDPA 路径，不影响任何无 Triton 环境的正常使用。
"""

import math
import os
import sys
from pathlib import Path

import torch

_TRITON_READY = None
_TRITON_INSTALL_TRIED = False
_KERNEL = None
_NO_AUTO_PIP_ENV = "BANZHANG_NO_AUTO_PIP"


def _package_root():
    return Path(__file__).resolve().parents[1]


def _try_auto_install_triton():
    """Windows + CUDA 环境缺少 triton 时，尝试本地 wheels/ 优先或在线自动安装 triton-windows。

    - 仅在首次真正执行 RelayVSR 时触发一次，绝不阻塞 ComfyUI 启动；
    - 设 BANZHANG_NO_AUTO_PIP=1 可关闭；
    - 任何失败均静默回退到原 SDPA 路径，绝不打断出片。
    """
    global _TRITON_INSTALL_TRIED
    if _TRITON_INSTALL_TRIED:
        return False
    _TRITON_INSTALL_TRIED = True
    if os.environ.get(_NO_AUTO_PIP_ENV, "").strip() in ("1", "true", "True", "yes"):
        return False
    if sys.platform != "win32" or not torch.cuda.is_available():
        return False

    wheels_dir = _package_root() / "wheels"
    local_whl = None
    if wheels_dir.is_dir():
        py_tag = f"cp{sys.version_info.major}{sys.version_info.minor}"
        candidates = sorted(wheels_dir.glob("triton_windows-*.whl"), reverse=True)
        for cand in candidates:
            if py_tag in cand.name:
                local_whl = cand
                break

    if local_whl is not None:
        cmd = [sys.executable, "-m", "pip", "install", "--no-deps", "--no-index", str(local_whl)]
        desc = f"本地 wheel ({local_whl.name})"
    else:
        cmd = [sys.executable, "-m", "pip", "install", "-U", "triton-windows"]
        desc = "PyPI (triton-windows)"

    print(f"📦 [班长 RelayVSR] 未检测到 Triton，正在尝试从 {desc} 自动安装以启用零 Gather 加速…")
    try:
        import subprocess
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        if res.returncode == 0:
            print("✅ [班长 RelayVSR] triton-windows 自动安装成功，已启用 Triton 零 Gather 注意力加速！")
            return True
        err_tail = (res.stderr or res.stdout or "").strip().splitlines()[-1:]
        print(f"⚠️ [班长 RelayVSR] triton-windows 自动安装未成功，将自动使用内置 SDPA 路径：{''.join(err_tail)}")
    except Exception as exc:
        print(f"⚠️ [班长 RelayVSR] triton-windows 自动安装跳过（{exc}），将自动使用内置 SDPA 路径。")
    return False


def _ensure_kernel():
    """延迟加载并定义 Triton 内核，保证算法层顶层零可选第三方依赖。"""
    global _TRITON_READY, _KERNEL
    if _TRITON_READY is not None:
        return _TRITON_READY

    try:
        import triton
        import triton.language as _tl
    except Exception:
        if _try_auto_install_triton():
            try:
                import triton
                import triton.language as _tl
            except Exception:
                _TRITON_READY = False
                return False
        else:
            _TRITON_READY = False
            return False

    # Triton 编译器在解析类型注解 (tl.constexpr) 和函数体时查找模块 globals()。
    globals()["tl"] = _tl

    @triton.jit
    def _local_window_attn_kernel(
        Q_ptr, K_ptr, V_ptr, Out_ptr,
        WH_ptr, WW_ptr,
        stride_qb, stride_qh, stride_qn, stride_qd,
        stride_kb, stride_kh, stride_kn, stride_kd,
        stride_vb, stride_vh, stride_vn, stride_vd,
        stride_ob, stride_oh, stride_on, stride_od,
        height, width, num_frames,
        num_heads, num_kv_heads,
        sm_scale,
        SHIFTED: tl.constexpr,
        TILE_H: tl.constexpr,
        TILE_W: tl.constexpr,
        BLOCK_N: tl.constexpr,
        HEAD_DIM: tl.constexpr,
        BLOCK_D: tl.constexpr,
    ):
        pid_tile = tl.program_id(0)
        pid_bh = tl.program_id(1)

        b_idx = pid_bh // num_heads
        h_idx = pid_bh % num_heads
        kv_h_idx = h_idx // (num_heads // num_kv_heads)

        tiles_w = (width + TILE_W - 1) // TILE_W
        ty = pid_tile // tiles_w
        tx = pid_tile % tiles_w
        y0 = ty * TILE_H
        x0 = tx * TILE_W

        BLOCK_M: tl.constexpr = TILE_H * TILE_W
        offs_m = tl.arange(0, BLOCK_M)
        qy = y0 + offs_m // TILE_W
        qx = x0 + offs_m % TILE_W
        q_valid = (qy < height) & (qx < width)
        q_tok = tl.where(q_valid, qy * width + qx, 0)

        offs_d = tl.arange(0, BLOCK_D)
        d_mask = offs_d < HEAD_DIM

        q_ptrs = (
            Q_ptr + b_idx * stride_qb + h_idx * stride_qh
            + q_tok[:, None] * stride_qn + offs_d[None, :] * stride_qd
        )
        q = tl.load(q_ptrs, mask=q_valid[:, None] & d_mask[None, :], other=0.0)

        k_base = K_ptr + b_idx * stride_kb + kv_h_idx * stride_kh
        v_base = V_ptr + b_idx * stride_vb + kv_h_idx * stride_vh
        frame_tokens = height * width

        m_i = tl.full([BLOCK_M], -float("inf"), dtype=tl.float32)
        l_i = tl.zeros([BLOCK_M], dtype=tl.float32)
        acc = tl.zeros([BLOCK_M, BLOCK_D], dtype=tl.float32)

        offs_n = tl.arange(0, BLOCK_N)
        y1 = tl.minimum(y0 + TILE_H - 1, height - 1)
        x1 = tl.minimum(x0 + TILE_W - 1, width - 1)

        for f in range(0, num_frames):
            wh = tl.load(WH_ptr + f)
            ww = tl.load(WW_ptr + f)
            half_h = wh // 2
            half_w = ww // 2

            if SHIFTED:
                max_top = tl.maximum(0, height - wh)
                max_left = tl.maximum(0, width - ww)
                qtop = tl.minimum(tl.maximum(qy - half_h, 0), max_top)
                qleft = tl.minimum(tl.maximum(qx - half_w, 0), max_left)
                ky_min = tl.minimum(tl.maximum(y0 - half_h, 0), max_top)
                kx_min = tl.minimum(tl.maximum(x0 - half_w, 0), max_left)
                ky_max = tl.minimum(height, tl.minimum(tl.maximum(y1 - half_h, 0), max_top) + wh)
                kx_max = tl.minimum(width, tl.minimum(tl.maximum(x1 - half_w, 0), max_left) + ww)
            else:
                qtop = qy - half_h
                qleft = qx - half_w
                ky_min = tl.maximum(0, y0 - half_h)
                kx_min = tl.maximum(0, x0 - half_w)
                ky_max = tl.minimum(height, y1 - half_h + wh)
                kx_max = tl.minimum(width, x1 - half_w + ww)

            box_h = tl.maximum(0, ky_max - ky_min)
            box_w = tl.maximum(0, kx_max - kx_min)
            box_n = box_h * box_w
            f_off = f * frame_tokens

            for start_n in range(0, box_n, BLOCK_N):
                idx = start_n + offs_n
                n_valid = idx < box_n
                safe_idx = tl.where(n_valid, idx, 0)
                ky = ky_min + safe_idx // tl.maximum(box_w, 1)
                kx = kx_min + safe_idx % tl.maximum(box_w, 1)
                k_tok = f_off + ky * width + kx

                k_ptrs = k_base + k_tok[:, None] * stride_kn + offs_d[None, :] * stride_kd
                v_ptrs = v_base + k_tok[:, None] * stride_vn + offs_d[None, :] * stride_vd
                k = tl.load(k_ptrs, mask=n_valid[:, None] & d_mask[None, :], other=0.0)
                v = tl.load(v_ptrs, mask=n_valid[:, None] & d_mask[None, :], other=0.0)

                qk = tl.dot(q, tl.trans(k)) * sm_scale
                in_win = (
                    n_valid[None, :]
                    & (ky[None, :] >= qtop[:, None])
                    & (ky[None, :] < qtop[:, None] + wh)
                    & (kx[None, :] >= qleft[:, None])
                    & (kx[None, :] < qleft[:, None] + ww)
                )
                qk = tl.where(in_win, qk, -float("inf"))

                m_ij = tl.max(qk, 1)
                m_new = tl.maximum(m_i, m_ij)
                # 防止整行全 -inf 时 (-inf) - (-inf) 产生 NaN
                has_any = m_new > -1e30
                alpha = tl.where(has_any, tl.exp(m_i - m_new), 1.0)
                p = tl.where(in_win, tl.exp(qk - tl.where(has_any, m_new, 0.0)[:, None]), 0.0)
                l_i = l_i * alpha + tl.sum(p, 1)
                acc = acc * alpha[:, None] + tl.dot(p.to(v.dtype), v)
                m_i = m_new

        inv_l = tl.where(l_i > 0.0, 1.0 / l_i, 0.0)
        out = (acc * inv_l[:, None]).to(Out_ptr.dtype.element_ty)
        o_ptrs = (
            Out_ptr + b_idx * stride_ob + h_idx * stride_oh
            + q_tok[:, None] * stride_on + offs_d[None, :] * stride_od
        )
        tl.store(o_ptrs, out, mask=q_valid[:, None] & d_mask[None, :])

    _KERNEL = _local_window_attn_kernel
    _TRITON_READY = True
    return True


_WIN_CACHE = {}


def _window_tensors(windows, device):
    key = (windows, device.type, device.index)
    cached = _WIN_CACHE.get(key)
    if cached is not None:
        return cached
    wh = torch.tensor([int(w[0]) for w in windows], dtype=torch.int32, device=device)
    ww = torch.tensor([int(w[1]) for w in windows], dtype=torch.int32, device=device)
    if len(_WIN_CACHE) > 64:
        _WIN_CACHE.clear()
    _WIN_CACHE[key] = (wh, ww)
    return wh, ww


def triton_local_attention(query, key, value, height, width, windows, shifted):
    """Triton 零 Gather 局部窗口注意力；不可用或失败时返回 None 由调用方无缝回退 SDPA。"""
    if query.device.type != "cuda" or query.dtype not in (torch.float16, torch.bfloat16):
        return None
    if not _ensure_kernel():
        return None

    import triton

    b, heads, tokens, dim = query.shape
    kv_heads = key.shape[1]
    if dim > 256:
        return None

    q = query.contiguous()
    k = key.contiguous()
    v = value.contiguous()
    out = torch.empty_like(q)

    wh_t, ww_t = _window_tensors(windows, q.device)
    tile_h, tile_w = 8, 8
    tiles_h = (height + tile_h - 1) // tile_h
    tiles_w = (width + tile_w - 1) // tile_w
    block_d = max(16, triton.next_power_of_2(dim))
    block_n = 64
    num_warps = 4 if dim <= 64 else 8

    grid = (tiles_h * tiles_w, b * heads)
    _KERNEL[grid](
        q, k, v, out,
        wh_t, ww_t,
        q.stride(0), q.stride(1), q.stride(2), q.stride(3),
        k.stride(0), k.stride(1), k.stride(2), k.stride(3),
        v.stride(0), v.stride(1), v.stride(2), v.stride(3),
        out.stride(0), out.stride(1), out.stride(2), out.stride(3),
        int(height), int(width), len(windows),
        int(heads), int(kv_heads),
        1.0 / math.sqrt(dim),
        SHIFTED=bool(shifted),
        TILE_H=tile_h,
        TILE_W=tile_w,
        BLOCK_N=block_n,
        HEAD_DIM=int(dim),
        BLOCK_D=int(block_d),
        num_warps=num_warps,
        num_stages=2,
    )
    return out
