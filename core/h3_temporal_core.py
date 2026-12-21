"""MiniMax H3 时间去拖影与潜空间增强共用核心。

职责：
1. H3 17k+5 时间栅格算术（膨胀映射 + 潜空间还原压缩，保证多段续接帧账与音频不变）
2. 零解码潜空间运动打分与自适应 1x/2x/3x/4x 分块倍率
3. 潜空间保范数 3D 非锐化掩蔽（不偏色、不漂移亮度）
4. DMAD Re-Noise 随机 x0 重加噪采样器（匹配蒸馏/混合 H3 分布）
5. V1/V2 DeGhostTemporalBridge 时间放大器加载与安全容错
"""

import bisect
from collections import OrderedDict
import math
import os
from pathlib import Path

import torch
from torch import nn
import torch.nn.functional as F

import comfy.model_management
import comfy.model_patcher
import comfy.ops
import comfy.samplers
import comfy.utils
try:
    from comfy.nested_tensor import NestedTensor
except ImportError:
    NestedTensor = None

LEGAL_STEP = 17  # H3 合法帧长满足 17k + 5（对应 5k + 2 个视频潜空间 token）
AUDIO_LATENT_FPS = 40.0

_RESIZER_CACHE = OrderedDict()
_MAX_CACHED_RESIZERS = 1


# ============================================================
# 1. H3 17k+5 时间栅格算术（膨胀与还原）
# ============================================================

def tok_start_frame(token_idx):
    group, offset = divmod(token_idx, 5)
    return group * LEGAL_STEP + (0 if offset == 0 else 4 * (offset - 1) + 1)


def token_frame_spans(t_lat):
    return [(tok_start_frame(t), tok_start_frame(t + 1) - 1) for t in range(t_lat)]


def token_centers(t_lat):
    return [(first + last) / 2.0 for first, last in token_frame_spans(t_lat)]


def legal_ceil(frames):
    k = max(2, -(-(int(frames) - 5) // LEGAL_STEP))
    return LEGAL_STEP * k + 5


def snap_holds(holds):
    snapped = [int(h) for h in holds]
    snapped[-1] += legal_ceil(sum(snapped)) - sum(snapped)
    return snapped


def audio_latent_t(frames):
    try:
        from comfy_extras.nodes_minimax_h3 import temporal_shape
        return int(temporal_shape(frames)[2])
    except Exception:
        return int(round(frames / 24.0 * AUDIO_LATENT_FPS))


def temporal_insert_map(holds):
    """计算膨胀后每个 token 对应的原始源时间坐标与插值区间。"""
    holds = snap_holds(holds)
    n_base = len(holds)
    if (n_base - 5) % LEGAL_STEP != 0 or n_base < 5:
        raise ValueError(
            f"视频潜空间对应 {n_base} 帧，不符合 MiniMax H3 的 17k+5 合法帧网格。"
        )
    dilated = sum(holds)
    frame_map = [frame_idx for frame_idx, hold in enumerate(holds) for _ in range(hold)]
    t_base = (n_base - 5) // LEGAL_STEP * 5 + 2
    t_dil = (dilated - 5) // LEGAL_STEP * 5 + 2
    base_centers = token_centers(t_base)

    plan = []
    for first, last in token_frame_spans(t_dil):
        covered = frame_map[first:last + 1]
        target_t = sum(covered) / float(len(covered))
        pos = bisect.bisect_left(base_centers, target_t)
        if pos < len(base_centers) and base_centers[pos] == target_t:
            plan.append((target_t, pos, pos, 0.0, pos))
        elif pos <= 0:
            plan.append((target_t, 0, 0, 0.0, 0))
        elif pos >= len(base_centers):
            last_tok = len(base_centers) - 1
            plan.append((target_t, last_tok, last_tok, 0.0, last_tok))
        else:
            weight = (target_t - base_centers[pos - 1]) / (base_centers[pos] - base_centers[pos - 1])
            plan.append((target_t, pos - 1, pos, weight, -1))
    return holds, dilated, t_base, t_dil, plan


def temporal_insert_fill(video, plan, t_dil):
    out_v = torch.empty(
        video.shape[0], video.shape[1], t_dil, video.shape[3], video.shape[4],
        device=video.device, dtype=video.dtype,
    )
    copied, inserted = [], []
    for dst_tok, (_t, lo, hi, weight, exact) in enumerate(plan):
        if exact >= 0:
            out_v[:, :, dst_tok] = video[:, :, exact]
            copied.append(dst_tok)
        else:
            inserted.append(dst_tok)
            out_v[:, :, dst_tok] = (
                (1.0 - weight) * video[:, :, lo].float() + weight * video[:, :, hi].float()
            ).to(video.dtype)
    return out_v, copied, inserted


def compress_dilated_video_to_base(dilated_video, holds, orig_video=None):
    """潜空间闭环核心：把膨胀并去拖影后的视频潜空间按 hold_map 精确还原回原 t_base 帧数。

    未膨胀（1x）的块若提供 orig_video 则逐字透传，避免任何不必要插值损耗；
    膨胀块按原始帧中心坐标在膨胀时间轴上做精确单调线性重采样。
    """
    snapped, _dilated, t_base, t_dil, plan = temporal_insert_map(holds)
    if int(dilated_video.shape[2]) != t_dil:
        raise ValueError(
            f"膨胀视频潜空间 token 数不匹配：期望 {t_dil}，实际 {int(dilated_video.shape[2])}。"
        )
    src_times = [float(item[0]) for item in plan]
    base_centers = token_centers(t_base)

    # 标记每个原始 token 是否完全落在 1x 区域
    base_spans = token_frame_spans(t_base)
    out = torch.empty(
        (dilated_video.shape[0], dilated_video.shape[1], t_base, dilated_video.shape[3], dilated_video.shape[4]),
        device=dilated_video.device,
        dtype=dilated_video.dtype,
    )
    for dst_tok in range(t_base):
        f0, f1 = base_spans[dst_tok]
        if orig_video is not None and all(snapped[min(f, len(snapped) - 1)] == 1 for f in range(f0, f1 + 1)):
            out[:, :, dst_tok] = orig_video[:, :, dst_tok].to(device=out.device, dtype=out.dtype)
            continue
        target_t = base_centers[dst_tok]
        pos = bisect.bisect_left(src_times, target_t)
        if pos <= 0:
            out[:, :, dst_tok] = dilated_video[:, :, 0]
        elif pos >= t_dil:
            out[:, :, dst_tok] = dilated_video[:, :, t_dil - 1]
        elif abs(src_times[pos] - target_t) < 1e-6:
            out[:, :, dst_tok] = dilated_video[:, :, pos]
        else:
            lo = pos - 1
            hi = pos
            span = max(1e-6, src_times[hi] - src_times[lo])
            w = (target_t - src_times[lo]) / span
            out[:, :, dst_tok] = (
                (1.0 - w) * dilated_video[:, :, lo].float() + w * dilated_video[:, :, hi].float()
            ).to(dilated_video.dtype)
    return out


def stretch_audio_latent(src_audio, holds, target_len):
    if src_audio is None:
        return None
    if int(src_audio.shape[-1]) == int(target_len):
        return src_audio
    snapped = snap_holds(holds)
    cum = []
    acc = 0
    for h in snapped:
        acc += h
        cum.append(acc)
    total_dil = max(1, acc)
    n_base = len(snapped)
    src_len = int(src_audio.shape[-1])
    pos = torch.empty(target_len, dtype=torch.float32, device=src_audio.device)
    for i in range(target_len):
        dil_f = (i + 0.5) / float(target_len) * total_dil
        bf = bisect.bisect_right(cum, dil_f)
        if bf >= n_base:
            bf = n_base - 1
        prev_c = cum[bf - 1] if bf > 0 else 0
        frac = (dil_f - prev_c) / float(max(1, snapped[bf]))
        src_f = (bf + frac) / float(max(1, n_base))
        pos[i] = min(max(src_f * src_len - 0.5, 0.0), max(0.0, float(src_len - 1)))

    lo = pos.floor().long().clamp(0, src_len - 1)
    hi = (lo + 1).clamp(0, src_len - 1)
    w = (pos - lo.float()).to(src_audio.dtype)
    view_shape = [1] * (src_audio.ndim - 1) + [target_len]
    w = w.view(*view_shape)
    return src_audio.index_select(-1, lo) * (1.0 - w) + src_audio.index_select(-1, hi) * w


# ============================================================
# 2. 潜空间零解码运动打分与自适应分块倍率
# ============================================================

def auto_block_metrics(video):
    vid = video.detach().float()
    token_count = int(vid.shape[2])
    world_len = (token_count - 2) // 5 * 17 + 5
    block_count = (token_count - 2) // 5 + 1
    scores, peak_steps, global_means = [], [], []
    for block_idx in range(block_count):
        base = 5 * block_idx
        if block_idx < block_count - 1:
            diff_4f = (vid[:, :, base + 2:base + 5] - vid[:, :, base + 1:base + 4]).pow(2).mean(dim=1).sqrt()
            step_scores = [
                float(torch.quantile(diff_4f[:, step].flatten(), 0.98) - torch.quantile(diff_4f[:, step].flatten(), 0.50))
                for step in range(3)
            ]
            if block_idx > 0:
                diff_seam = (vid[:, :, base + 1:base + 2] - vid[:, :, base - 1:base]).pow(2).mean(dim=1).sqrt() * (4.0 / 5.0)
                seam_flat = diff_seam.flatten()
                step_scores.append(float(torch.quantile(seam_flat, 0.98) - torch.quantile(seam_flat, 0.50)))
                gmean = float(0.75 * diff_4f.mean() + 0.25 * diff_seam.mean())
            else:
                gmean = float(diff_4f.mean())
            excess = sorted(step_scores, reverse=True)
            peak_steps.append(excess[0])
            scores.append(0.60 * excess[0] + 0.40 * excess[1])
            global_means.append(gmean)
        else:
            if base == 0:
                if token_count >= 2:
                    diff_tail = (vid[:, :, 1:2] - vid[:, :, 0:1]).pow(2).mean(dim=1).sqrt() * (4.0 / 2.5)
                else:
                    scores.append(0.0)
                    peak_steps.append(0.0)
                    global_means.append(0.0)
                    continue
            else:
                diff_tail = (vid[:, :, base + 1:base + 2] - vid[:, :, base - 1:base]).pow(2).mean(dim=1).sqrt() * (4.0 / 5.0)
            flat = diff_tail.flatten()
            tail_score = float(torch.quantile(flat, 0.98) - torch.quantile(flat, 0.50))
            peak_steps.append(tail_score)
            scores.append(tail_score)
            global_means.append(float(diff_tail.mean()))
    return world_len, scores, peak_steps, global_means


def auto_adaptive_block_dilations(
    video, low_thresh=0.45, high_thresh=0.82, rel_ratio=0.55, max_dilation=4, mid_thresh=0.65
):
    world_len, scores, peak_steps, global_means = auto_block_metrics(video)
    clip_peak = max(peak_steps) if peak_steps else 0.0
    low_gate = max(low_thresh, clip_peak * rel_ratio)
    if max_dilation >= 4:
        mid_base = 0.65 if mid_thresh is None else mid_thresh
        mid_gate = max(mid_base, low_gate + 0.08)
        high_gate = max(high_thresh, mid_gate + 0.12)
    else:
        mid_gate = None
        high_gate = max(high_thresh, low_gate + 0.10)

    block_dilations, windows = [], []
    last_block = len(scores) - 1
    for block_idx, (score, peak_step, gmean) in enumerate(zip(scores, peak_steps, global_means)):
        is_short_tail = block_idx == last_block and (world_len - block_idx * 17) <= 5
        score_low = max(low_gate, 0.55) if is_short_tail else low_gate
        gmean_low = 1.05 if is_short_tail else 0.90
        if max_dilation >= 4:
            peak_mid = max(mid_gate, 0.75) if is_short_tail else mid_gate
            peak_high = max(high_gate, 0.92) if is_short_tail else high_gate
            gmean_mid = 1.18 if is_short_tail else 1.05
            gmean_high = 1.32 if is_short_tail else 1.20
            if peak_step >= peak_high or gmean >= gmean_high:
                dil = 4
            elif peak_step >= peak_mid or gmean >= gmean_mid:
                dil = 3
            elif score >= score_low or gmean >= gmean_low:
                dil = 2
            else:
                dil = 1
        else:
            peak_high = max(high_gate, 0.85) if is_short_tail else high_gate
            gmean_high = 1.25 if is_short_tail else 1.10
            if peak_step >= peak_high or gmean >= gmean_high:
                dil = 3
            elif score >= score_low or gmean >= gmean_low:
                dil = 2
            else:
                dil = 1
        block_dilations.append(dil)
        if dil > 1:
            start = block_idx * 17
            end = min(world_len, (block_idx + 1) * 17)
            if windows and windows[-1][1] == start:
                windows[-1] = (windows[-1][0], end)
            else:
                windows.append((start, end))

    gates = (
        (round(low_gate, 3), round(mid_gate, 3), round(high_gate, 3))
        if mid_gate is not None
        else (round(low_gate, 3), round(high_gate, 3))
    )
    return block_dilations, windows, [round(s, 3) for s in scores], gates


# ============================================================
# 3. 潜空间保范数 3D 非锐化掩蔽（不偏色、不漂移亮度）
# ============================================================

def latent_norm_preserving_unsharp(video, strength=0.0):
    """对 [B, C, T, H, W] 视频潜空间做空间非锐化掩蔽，并保持每帧每通道 L2 范数严格不变。"""
    s = float(strength or 0.0)
    if s <= 1e-6 or video.ndim != 5 or video.shape[-2] < 3 or video.shape[-1] < 3:
        return video
    b, c, t, h, w = video.shape
    x = video.float().permute(0, 2, 1, 3, 4).reshape(b * t, c, h, w)
    orig_norm = x.flatten(2).norm(dim=-1, keepdim=True).unsqueeze(-1).clamp(min=1e-6)
    blur = F.avg_pool2d(F.pad(x, (1, 1, 1, 1), mode="reflect"), kernel_size=3, stride=1)
    sharp = x + s * (x - blur)
    new_norm = sharp.flatten(2).norm(dim=-1, keepdim=True).unsqueeze(-1).clamp(min=1e-6)
    sharp = sharp * (orig_norm / new_norm)
    return sharp.reshape(b, t, c, h, w).permute(0, 2, 1, 3, 4).to(video.dtype).contiguous()


# ============================================================
# 4. DMAD Re-Noise 随机 x0 重加噪采样器
# ============================================================

def _dmad_blend_renoise(denoised, noise, sigma_next, s_noise=1.0):
    if NestedTensor is not None and getattr(denoised, "is_nested", False):
        return NestedTensor(tuple(_dmad_blend_renoise(d, n, sigma_next, s_noise) for d, n in zip(denoised.unbind(), noise.unbind())))
    s = float(sigma_next)
    return (1.0 - s) * denoised + (s * float(s_noise)) * noise


def _dmad_randn_like(x, generator):
    if NestedTensor is not None and getattr(x, "is_nested", False):
        return NestedTensor(tuple(_dmad_randn_like(t, generator) for t in x.unbind()))
    if generator is None:
        return torch.randn_like(x)
    return torch.randn(x.shape, dtype=x.dtype, device=x.device, generator=generator)


@torch.no_grad()
def sample_dmad_renoise(model, x, sigmas, extra_args=None, callback=None, disable=None, s_noise=1.0):
    """匹配 DMAD/DMD2 训练分布的随机 x0 重加噪采样器。"""
    extra_args = {} if extra_args is None else extra_args
    s_in = x.new_ones([x.shape[0]]) if not getattr(x, "is_nested", False) else x.unbind()[0].new_ones([x.unbind()[0].shape[0]])
    generator = None
    seed = extra_args.get("seed", None)
    if seed is not None:
        dev = x.device if not getattr(x, "is_nested", False) else x.unbind()[0].device
        try:
            generator = torch.Generator(device=dev).manual_seed(int(seed) + 1337)
        except Exception:
            generator = None

    for i in range(len(sigmas) - 1):
        sigma = sigmas[i]
        sigma_next = sigmas[i + 1]
        denoised = model(x, sigma * s_in, **extra_args)
        if callback is not None:
            callback({"x": x, "i": i, "sigma": sigma, "sigma_hat": sigma, "denoised": denoised})
        if float(sigma_next) <= 0.0:
            x = denoised
        else:
            noise = _dmad_randn_like(denoised, generator)
            x = _dmad_blend_renoise(denoised, noise, sigma_next, s_noise=s_noise)
    return x


def build_dmad_renoise_sampler(s_noise=1.0):
    return comfy.samplers.KSAMPLER(sample_dmad_renoise, extra_options={"s_noise": float(s_noise)})


def register_dmad_renoise_sampler():
    """纯插件内运行时注册 dmad_renoise，不修改任何 ComfyUI 官方文件。

    注册后，官方 KSampler / KSamplerSelect 与所有引用 KSampler.SAMPLERS 的节点
    均可直接识别并调用 dmad_renoise；函数完全幂等，可安全重复调用。
    """
    from comfy.k_diffusion import sampling as k_diffusion_sampling

    if getattr(k_diffusion_sampling, "sample_dmad_renoise", None) is not sample_dmad_renoise:
        setattr(k_diffusion_sampling, "sample_dmad_renoise", sample_dmad_renoise)

    for container in (
        getattr(comfy.samplers, "KSAMPLER_NAMES", None),
        getattr(comfy.samplers, "SAMPLER_NAMES", None),
        getattr(getattr(comfy.samplers, "KSampler", None), "SAMPLERS", None),
    ):
        if isinstance(container, list) and "dmad_renoise" not in container:
            container.append("dmad_renoise")
    return True


# ============================================================
# 5. V1/V2 DeGhostTemporalBridge 时间放大器（按需导入核心模块）
# ============================================================

def _compute_in_phase_features(t_in, device, dtype):
    idx = torch.arange(t_in, device=device)
    mod5 = idx % 5
    oh = F.one_hot(mod5, 5).float()
    is_single = (mod5 == 0).float()[:, None]
    ang = (2.0 * math.pi / 5.0) * mod5.float()[:, None]
    return torch.cat((oh, is_single, torch.sin(ang), torch.cos(ang)), dim=1).to(dtype)


def _compute_out_phase_features(source_times, target_times, device, dtype):
    src_t = torch.as_tensor(source_times, dtype=torch.float64, device=device)
    dst_t = torch.as_tensor(target_times, dtype=torch.float64, device=device).clamp(src_t[0], src_t[-1])
    hi = torch.searchsorted(src_t, dst_t, right=True).clamp(1, src_t.numel() - 1)
    lo = hi - 1
    span = (src_t[hi] - src_t[lo]).clamp_min(1e-6)
    frac = ((dst_t - src_t[lo]) / span).float()[:, None]
    span_norm = (span / 4.0).float()[:, None]

    t_out = dst_t.numel()
    out_idx = torch.arange(t_out, device=device)
    out_oh = F.one_hot(out_idx % 5, 5).float()
    lo_oh = F.one_hot(lo % 5, 5).float()

    block_pos = torch.remainder(dst_t, 17.0).float()[:, None]
    harmonics = []
    for k in (1.0, 2.0, 4.0):
        a = (2.0 * math.pi * k / 17.0) * block_pos
        harmonics.extend((torch.sin(a), torch.cos(a)))
    sub4 = torch.remainder(block_pos - 1.0, 4.0) / 4.0
    sub4_ang = 2.0 * math.pi * sub4
    feats = torch.cat((out_oh, lo_oh, frac, span_norm, *harmonics, sub4, torch.sin(sub4_ang), torch.cos(sub4_ang)), dim=1)
    return feats.to(dtype)


def _strip_sd_prefix(sd):
    for key in ("state_dict", "model", "upscaler"):
        if isinstance(sd, dict) and key in sd and isinstance(sd[key], dict):
            sd = sd[key]
            break
    for prefix in ("model.", "upscaler.", "module."):
        if any(k.startswith(prefix) for k in sd):
            sd = {k[len(prefix):] if k.startswith(prefix) else k: v for k, v in sd.items()}
    return sd


def _resample_temporal(features, source_times, target_times, slabs_fn):
    device = features.device
    src_t = torch.as_tensor(source_times, dtype=torch.float64)
    dst_t = torch.as_tensor(target_times, dtype=torch.float64).clamp(src_t[0], src_t[-1])
    hi = torch.searchsorted(src_t, dst_t, right=True).clamp(1, src_t.numel() - 1)
    lo = hi - 1
    fraction = ((dst_t - src_t[lo]) / (src_t[hi] - src_t[lo])).to(device=device, dtype=features.dtype)
    lo_dev = lo.to(device)
    hi_dev = hi.to(device)
    n, c, _, h, w = features.shape
    out_t = dst_t.numel()
    out = torch.empty((n, c, out_t, h, w), dtype=features.dtype, device=device, memory_format=torch.channels_last_3d)
    for t0, t1, _, _ in slabs_fn(out_t, 0):
        w_slab = fraction[t0:t1].view(1, 1, -1, 1, 1)
        out[:, :, t0:t1] = features.index_select(2, lo_dev[t0:t1]).lerp_(
            features.index_select(2, hi_dev[t0:t1]), w_slab
        )
    return out


class DeGhostTemporalBridge(nn.Module):
    """V2 多膨胀率残差时间去重影桥。"""

    def __init__(self, channels=512, mid_ch=128, emb_dim=64, dtype=None, device=None, operations=None):
        super().__init__()
        ops = operations or nn
        self.norm = ops.GroupNorm(32, channels, eps=1e-6, dtype=dtype, device=device)
        self.in_proj = ops.Conv3d(channels, mid_ch, 1, dtype=dtype, device=device)
        self.dw_d1 = ops.Conv3d(
            mid_ch, mid_ch, (5, 3, 3), padding=(2, 1, 1), dilation=(1, 1, 1), groups=mid_ch, dtype=dtype, device=device
        )
        self.dw_d2 = ops.Conv3d(
            mid_ch, mid_ch, (5, 3, 3), padding=(4, 1, 1), dilation=(2, 1, 1), groups=mid_ch, dtype=dtype, device=device
        )
        self.fuse = ops.Conv3d(mid_ch * 2, mid_ch, 1, dtype=dtype, device=device)
        self.emb_proj = ops.Linear(emb_dim, mid_ch * 2, dtype=dtype, device=device)
        self.out_proj = ops.Conv3d(mid_ch, channels, 1, dtype=dtype, device=device)

    def forward(self, x, out_emb):
        h = self.in_proj(F.silu(self.norm(x)))
        d1 = self.dw_d1(h)
        d2 = self.dw_d2(h)
        f = self.fuse(torch.cat((d1, d2), dim=1))
        emb_out = self.emb_proj(F.silu(out_emb))
        if emb_out.shape[0] == 1:
            scale, shift = emb_out.view(1, -1, 1, 1, 1).chunk(2, dim=1)
        else:
            scale, shift = emb_out.transpose(0, 1).contiguous().view(1, -1, emb_out.shape[0], 1, 1).chunk(2, dim=1)
        f = F.silu(f * (1.0 + scale.to(f.dtype)) + shift.to(f.dtype))
        return x + self.out_proj(f)


def _import_h3_upscaler_core():
    try:
        from comfy.ldm.minimax.latent_upscaler import (
            MiniMaxH3LatentUpscaler,
            ResBlockEmb3D,
            clip_stats,
            conv3d_cl,
            norm_silu,
            slabs,
        )
        from comfy.ldm.minimax.vae import LATENTS_MEAN, LATENTS_STD
        return MiniMaxH3LatentUpscaler, ResBlockEmb3D, clip_stats, conv3d_cl, norm_silu, slabs, LATENTS_MEAN, LATENTS_STD
    except Exception as exc:
        raise RuntimeError(
            "当前 ComfyUI 版本缺少 MiniMax H3 核心组件（comfy.ldm.minimax.latent_upscaler），"
            "请升级 ComfyUI 至 v0.48+ 后再使用「🎬 H3 时间去拖影」节点。"
        ) from exc


def load_temporal_resizer(checkpoint_path):
    """按需加载并缓存 V1/V2 时间放大器（仅保留 1 份防大众机器内存上涨）。"""
    path_str = str(Path(checkpoint_path).resolve())
    mtime = os.path.getmtime(path_str)
    cache_key = (path_str, mtime)
    cached = _RESIZER_CACHE.get(cache_key)
    if cached is not None:
        _RESIZER_CACHE.move_to_end(cache_key)
        return cached

    BaseCls, ResBlockEmb3D, clip_stats, conv3d_cl, norm_silu, slabs_fn, LATENTS_MEAN, LATENTS_STD = _import_h3_upscaler_core()
    sd = _strip_sd_prefix(comfy.utils.load_torch_file(path_str, safe_load=True))

    in_channels = int(sd["conv_in.weight"].shape[1])
    channels = int(sd["conv_in.weight"].shape[0])
    in_blocks = sum(1 for k in sd if k.startswith("in_blocks.") and k.endswith(".in_layers.2.weight"))
    out_blocks = sum(1 for k in sd if k.startswith("out_blocks.") and k.endswith(".in_layers.2.weight"))
    has_temporal = "t_embed.0.weight" in sd
    has_phase = "in_phase_mlp.0.weight" in sd and "out_phase_mlp.0.weight" in sd
    has_deghost = "deghost_bridge.in_proj.weight" in sd
    sample_t_k = 5
    for k, v in sd.items():
        if k.endswith(".dwconv.weight") and v.ndim == 5:
            sample_t_k = int(v.shape[2])
            break
    dtype = sd["conv_in.weight"].dtype
    if dtype not in (torch.float16, torch.bfloat16, torch.float32):
        dtype = torch.bfloat16

    class _TemporalResizer(BaseCls):
        def __init__(self):
            super().__init__(
                in_channels=in_channels,
                channels=channels,
                in_blocks=in_blocks,
                out_blocks=out_blocks,
                temporal_kernel=sample_t_k,
                dtype=dtype,
                device="cpu",
                operations=comfy.ops.disable_weight_init,
            )
            self.has_temporal = has_temporal
            self.has_phase = has_phase
            self.has_deghost = has_deghost
            self.max_t_embed = 3.0 if has_deghost else 2.0
            self.t_embed = (
                nn.Sequential(
                    comfy.ops.disable_weight_init.Linear(1, 64, dtype=dtype, device="cpu"),
                    nn.SiLU(),
                    comfy.ops.disable_weight_init.Linear(64, 64, dtype=dtype, device="cpu"),
                )
                if has_temporal
                else None
            )
            self.in_phase_mlp = (
                nn.Sequential(
                    comfy.ops.disable_weight_init.Linear(8, 64, dtype=dtype, device="cpu"),
                    nn.SiLU(),
                    comfy.ops.disable_weight_init.Linear(64, 64, dtype=dtype, device="cpu"),
                )
                if has_phase
                else None
            )
            self.out_phase_mlp = (
                nn.Sequential(
                    comfy.ops.disable_weight_init.Linear(21, 128, dtype=dtype, device="cpu"),
                    nn.SiLU(),
                    comfy.ops.disable_weight_init.Linear(128, 64, dtype=dtype, device="cpu"),
                )
                if has_phase
                else None
            )
            self.deghost_bridge = (
                DeGhostTemporalBridge(
                    channels=channels, mid_ch=128, emb_dim=64, dtype=dtype, device="cpu",
                    operations=comfy.ops.disable_weight_init,
                )
                if has_deghost
                else None
            )

        @staticmethod
        def _run_resblock_per_token(block, x, emb):
            emb_out = block.emb_layers(emb)
            scale, shift = emb_out.transpose(0, 1).contiguous().view(1, -1, emb_out.shape[0], 1, 1).chunk(2, dim=1)
            h = torch.empty_like(x)
            stats = clip_stats(x, block.in_layers[0])
            for t0, t1, a, b in slabs_fn(x.shape[2], 1):
                h[:, :, t0:t1] = conv3d_cl(block.in_layers[2], norm_silu(x[:, :, a:b], block.in_layers[0], stats))[:, :, t0 - a:t1 - a]

            norm = block.out_norm
            g = norm.num_groups
            n, c, t, hh, ww = h.shape
            out_stats = clip_stats(h, norm)
            mean = out_stats[:, :, 0].float().view(n, g, 1, 1, 1, 1)
            rstd = out_stats[:, :, 1].float().view(n, g, 1, 1, 1, 1)
            weight, bias, offload_stream = comfy.ops.cast_bias_weight(norm, h, offloadable=True)
            try:
                w_v = weight.float().view(1, c, 1, 1, 1)
                b_v = bias.float().view(1, c, 1, 1, 1)
                for t0, t1, a, b in slabs_fn(t, 1):
                    slab = h[:, :, a:b].float().view(n, g, c // g, b - a, hh, ww)
                    normed = ((slab - mean) * rstd).view(n, c, b - a, hh, ww) * w_v + b_v
                    mod = F.silu(normed * (1.0 + scale[:, :, a:b].float()) + shift[:, :, a:b].float()).to(h.dtype)
                    mod = mod.contiguous(memory_format=torch.channels_last_3d)
                    x[:, :, t0:t1] += conv3d_cl(block.out_layers[2], mod)[:, :, t0 - a:t1 - a]
            finally:
                comfy.ops.uncast_bias_weight(norm, weight, bias, offload_stream)
            return x

        def _run_blocks_with_emb(self, blocks, x, emb):
            if emb.shape[0] == 1:
                return self.run_blocks(blocks, x, emb)
            for block in blocks:
                x = self._run_resblock_per_token(block, x, emb) if isinstance(block, ResBlockEmb3D) else block(x)
            return x

        @torch.no_grad()
        def forward_temporal(self, x, ratio, source_times, target_times):
            mean = torch.tensor(LATENTS_MEAN, device=x.device, dtype=x.dtype).view(1, -1, 1, 1, 1)
            std = torch.tensor(LATENTS_STD, device=x.device, dtype=x.dtype).view(1, -1, 1, 1, 1)
            x = (x - mean) / std
            spatial = self.embed(torch.zeros((1, 1), device=x.device, dtype=x.dtype))
            if self.t_embed is not None:
                embed_val = min(float(ratio) - 1.0, self.max_t_embed)
                emb = spatial + self.t_embed(torch.full((1, 1), embed_val, device=x.device, dtype=x.dtype))
            else:
                emb = spatial
            if self.in_phase_mlp is not None:
                in_emb = emb + self.in_phase_mlp(_compute_in_phase_features(x.shape[2], x.device, x.dtype))
                out_emb = emb + self.out_phase_mlp(_compute_out_phase_features(source_times, target_times, x.device, x.dtype))
            else:
                in_emb = emb
                out_emb = emb

            x = self.conv_in(x).contiguous(memory_format=torch.channels_last_3d)
            x = self._run_blocks_with_emb(self.in_blocks, x, in_emb)
            x = _resample_temporal(x, source_times, target_times, slabs_fn)
            if self.deghost_bridge is not None:
                x = self.deghost_bridge(x, out_emb).contiguous(memory_format=torch.channels_last_3d)
            x = self._run_blocks_with_emb(self.out_blocks, x, out_emb)

            out = torch.empty((x.shape[0], self.conv_out.out_channels) + tuple(x.shape[2:]), device=x.device, dtype=x.dtype)
            stats = clip_stats(x, self.norm_out)
            for t0, t1, a, b in slabs_fn(x.shape[2], 1):
                out[:, :, t0:t1] = conv3d_cl(
                    self.conv_out, norm_silu(x[:, :, a:b], self.norm_out, stats)
                )[:, :, t0 - a:t1 - a]
            del x
            return torch.addcmul(mean, out, std)

    model = _TemporalResizer()
    model.load_state_dict(sd, strict=False, assign=True)
    model.eval()
    patcher = comfy.model_patcher.ModelPatcher(
        model,
        load_device=comfy.model_management.get_torch_device(),
        offload_device=comfy.model_management.unet_offload_device(),
    )
    _RESIZER_CACHE[cache_key] = patcher
    while len(_RESIZER_CACHE) > _MAX_CACHED_RESIZERS:
        _RESIZER_CACHE.popitem(last=False)
    return patcher


def run_temporal_dilate(video, holds, checkpoint_path):
    """使用 V1/V2 时间放大器对视频潜空间执行时间膨胀（保持原空间分辨率）。"""
    snapped, _dilated, t_base, t_dil, plan = temporal_insert_map(holds)
    if int(video.shape[2]) != t_base:
        raise ValueError(f"输入视频潜空间 token 数 {int(video.shape[2])} 与期望 {t_base} 不符。")
    source_times = token_centers(t_base)
    target_times = [float(item[0]) for item in plan]
    ratio = max(1.0, float(sum(snapped)) / float(len(snapped)))

    patcher = load_temporal_resizer(checkpoint_path)
    device = comfy.model_management.get_torch_device()
    comfy.model_management.load_models_gpu([patcher])
    try:
        model = patcher.model
        x = video.to(device=device, dtype=model.conv_in.weight.dtype)
        with torch.inference_mode():
            out = model.forward_temporal(x, ratio=ratio, source_times=source_times, target_times=target_times)
        result = out.to(device=video.device, dtype=video.dtype).contiguous()
    finally:
        # 用完立即摘出显存账本并归位 CPU（权重留在内存缓存供复用），避免与后续主模型抢 DynamicVRAM
        comfy.model_management.unload_model_and_clones(patcher, unload_additional_models=False)
        if not patcher.is_dynamic():
            patcher.model.to("cpu")
        elif any((not getattr(p, "is_meta", False)) and p.device.type != "cpu"
                 for p in patcher.model.parameters()):
            patcher.model.to("cpu")
        if device.type == "cuda":
            comfy.model_management.soft_empty_cache()
    return result, snapped, plan


# ============================================================
# 6. 局部动作窗口切片（同步切片 conditioning 关键帧）
# ============================================================

def slice_h3_conditioning_for_crop(conditioning, f0, f1, a0=0, a1=0):
    if conditioning is None:
        return None
    out = []
    for tensor, meta in conditioning:
        nm = dict(meta)
        kfs = nm.get("minimax_keyframes")
        if kfs:
            kept = []
            for kf in kfs:
                idx = int(kf.get("resolved_frame_index", 0))
                if f0 <= idx <= f1:
                    nk = dict(kf)
                    nk["resolved_frame_index"] = max(0, idx - f0)
                    kept.append(nk)
            if kept:
                nm["minimax_keyframes"] = kept
            else:
                nm.pop("minimax_keyframes", None)
        out.append([tensor, nm])
    return out


# ============================================================
# 7. 傻瓜式潜空间闭环去拖影（融合进「H3 终极放大参数 / 终极放大」）
# ============================================================

DESMEAR_MODE_OFF = "关闭"
DESMEAR_MODE_AUTO = "智能去拖影（推荐）"
DESMEAR_MODE_STRONG = "强力去拖影"

DESMEAR_MODES = [
    DESMEAR_MODE_OFF,
    DESMEAR_MODE_AUTO,
    DESMEAR_MODE_STRONG,
]

_DESMEAR_PRESETS = {
    DESMEAR_MODE_AUTO: {
        "low_thresh": 0.45,
        "mid_thresh": 0.65,
        "high_thresh": 0.82,
        "steps": 2,
        "strength": 0.42,
        "handle_blocks": 1,
    },
    DESMEAR_MODE_STRONG: {
        "low_thresh": 0.35,
        "mid_thresh": 0.55,
        "high_thresh": 0.72,
        "steps": 2,
        "strength": 0.48,
        "handle_blocks": 1,
    },
}

_MODEL_FOLDER_KEY = "h3_temporal_models"
_RECOMMENDED_MODEL_FILE = "minimax_h3_temporal_upscaler_4x_desmear_v2_bf16.safetensors"
DESMEAR_MODEL_AUTO = "自动（优先V2）"
DESMEAR_MODEL_EMPTY = "自动（需放 models/h3_temporal_models/）"


def _scan_temporal_model_names():
    import folder_paths

    target_dir = os.path.join(folder_paths.models_dir, _MODEL_FOLDER_KEY)
    try:
        folder_paths.add_model_folder_path(_MODEL_FOLDER_KEY, target_dir)
        items = folder_paths.get_filename_list(_MODEL_FOLDER_KEY)
    except Exception:
        items = []
    valid = [f for f in items if f.lower().endswith((".safetensors", ".pt", ".pth", ".bin"))]
    if not valid and os.path.isdir(target_dir):
        valid = [
            f for f in os.listdir(target_dir)
            if f.lower().endswith((".safetensors", ".pt", ".pth", ".bin"))
        ]
    valid.sort(key=lambda name: (0 if "v2" in name.lower() else 1, name.lower()))
    return valid, target_dir


def list_temporal_models():
    """返回「去拖影模型」下拉选项：有文件时列 自动（优先V2）+ 全部文件，空目录给出放模型提示。"""
    valid, _target_dir = _scan_temporal_model_names()
    if not valid:
        return [DESMEAR_MODEL_EMPTY]
    return [DESMEAR_MODEL_AUTO, *valid]


def resolve_temporal_model(selection=None):
    """解析用户手动选择或自动挑选的时间放大模型路径；未找到返回 (None, 目录路径)。"""
    import folder_paths

    valid, target_dir = _scan_temporal_model_names()
    sel = str(selection or "").strip()
    is_auto = (not sel) or sel in (DESMEAR_MODEL_AUTO, DESMEAR_MODEL_EMPTY) or sel.startswith("自动")
    chosen = None
    if not is_auto:
        chosen = sel
    elif valid:
        chosen = valid[0]
    if not chosen:
        return None, target_dir

    full = None
    try:
        full = folder_paths.get_full_path(_MODEL_FOLDER_KEY, chosen)
    except Exception:
        full = None
    if not full or not os.path.isfile(full):
        cand = os.path.join(target_dir, chosen)
        full = cand if os.path.isfile(cand) else None
    return full, target_dir


def auto_find_temporal_model():
    """自动在 models/h3_temporal_models/ 中优先寻找 V2 时间放大器权重；未找到返回 (None, 目录路径)。"""
    return resolve_temporal_model(DESMEAR_MODEL_AUTO)


def _build_desmear_sigmas(steps, strength):
    n = max(1, int(steps))
    s0 = max(0.05, min(0.95, float(strength)))
    if n == 1:
        return torch.tensor([s0, 0.0], dtype=torch.float32)
    vals = [s0 * (1.0 - float(i) / float(n)) for i in range(n)] + [0.0]
    return torch.tensor(vals, dtype=torch.float32)


def _crop_window_bounds(mask_1d, total_tokens, handle_blocks=1):
    active = [i for i, v in enumerate(mask_1d) if v > 0.5]
    if not active:
        return None
    first_blk = max(0, active[0] // 5 - int(handle_blocks))
    last_blk = (active[-1] // 5) + int(handle_blocks)
    tok_start = first_blk * 5
    tok_end = min(total_tokens, (last_blk + 1) * 5 + 2)
    span = tok_end - tok_start
    rem = (span - 2) % 5
    if rem != 0:
        tok_end = min(total_tokens, tok_end + (5 - rem))
        span = tok_end - tok_start
        rem = (span - 2) % 5
        if rem != 0 and tok_start >= rem:
            tok_start -= rem
    if tok_end - tok_start < 7:
        tok_start = 0
        tok_end = total_tokens
    return tok_start, tok_end


def _run_dmad_crop_repair(model, conditioning, dilated_video, dilated_audio,
                          dilated_mask_v, tok_start, tok_end,
                          steps, strength, seed):
    import comfy.sample

    total_t = int(dilated_video.shape[2])
    crop_v = dilated_video[:, :, tok_start:tok_end].contiguous()
    crop_mask_v = dilated_mask_v[:, :, tok_start:tok_end].contiguous()
    f0 = tok_start_frame(tok_start)
    f1 = tok_start_frame(tok_end) - 1
    crop_frames = max(5, f1 - f0 + 1)

    if dilated_audio is not None:
        a_total = int(dilated_audio.shape[-1])
        a0 = int(round(float(tok_start) / float(max(1, total_t)) * a_total))
        a_len = audio_latent_t(crop_frames)
        a0 = max(0, min(a0, max(0, a_total - a_len)))
        a1 = min(a_total, a0 + a_len)
        crop_a = dilated_audio[..., a0:a1].contiguous()
        if int(crop_a.shape[-1]) < a_len:
            crop_a = F.pad(crop_a, (0, a_len - int(crop_a.shape[-1])), mode="replicate")
        crop_mask_a = torch.zeros(
            (crop_a.shape[0], 1) + tuple(crop_a.shape[2:]),
            device=crop_a.device, dtype=crop_a.dtype,
        )
        crop_latent = NestedTensor((crop_v, crop_a))
        denoise_mask = NestedTensor((crop_mask_v, crop_mask_a))
    else:
        a0, a1 = 0, 0
        crop_latent = crop_v
        denoise_mask = crop_mask_v

    crop_cond = slice_h3_conditioning_for_crop(conditioning, f0, f1, a0, a1)
    sigmas = _build_desmear_sigmas(steps, strength)
    sampler = build_dmad_renoise_sampler(s_noise=1.0)

    guider = comfy.samplers.CFGGuider(model)
    guider.set_conds(crop_cond or [], [])
    guider.set_cfg(1.0)

    inter_dev = comfy.model_management.intermediate_device()
    if getattr(crop_latent, "is_nested", False):
        dev_lat = NestedTensor(tuple(t.to(inter_dev) for t in crop_latent.unbind()))
        noise = NestedTensor(tuple(
            comfy.sample.prepare_noise(t, int(seed) + idx) for idx, t in enumerate(dev_lat.unbind())
        ))
        mask_dev = NestedTensor(tuple(t.to(inter_dev) for t in denoise_mask.unbind()))
    else:
        dev_lat = crop_latent.to(inter_dev)
        noise = comfy.sample.prepare_noise(dev_lat, int(seed))
        mask_dev = denoise_mask.to(inter_dev)

    repaired = guider.sample(
        noise, dev_lat, sampler, sigmas,
        denoise_mask=mask_dev, callback=None, disable_pbar=False, seed=int(seed),
    )
    repaired_v = repaired.unbind()[0] if getattr(repaired, "is_nested", False) else repaired
    return repaired_v.to(device=dilated_video.device, dtype=dilated_video.dtype)


def run_latent_closed_loop_desmear(model, conditioning, video, audio, mode=DESMEAR_MODE_OFF, seed=0, model_selection=None):
    """全自动潜空间闭环去拖影（供「H3 终极放大」在内置放大前调用）。

    返回 (处理后的 video, 是否已执行/标记完成, 说明文本)。
    设计原则：
    - 缺模型或旧版 ComfyUI 缺核心接口时绝不红框阻断出片，打印中文指引后优雅跳过；
    - 平静镜头 0 步直接跳过（零耗时、不加载模型）；
    - 高速镜头局部膨胀 2 步 DMAD 修复后立即还原回原帧数，完美兼容后续放大与多段续接。
    """
    if not mode or mode == DESMEAR_MODE_OFF:
        return video, False, "未开启"

    preset = _DESMEAR_PRESETS.get(mode, _DESMEAR_PRESETS[DESMEAR_MODE_AUTO])
    t_base = int(video.shape[2])
    if t_base < 7 or (t_base - 2) % 5 != 0:
        msg = f"[H3去拖影] 当前时间 token={t_base} 不符合 H3 5k+2 栅格，已安全跳过。"
        print(msg)
        return video, False, msg

    world_len = (t_base - 2) // 5 * 17 + 5
    block_dilations, _windows, scores, gates = auto_adaptive_block_dilations(
        video,
        low_thresh=preset["low_thresh"],
        mid_thresh=preset["mid_thresh"],
        high_thresh=preset["high_thresh"],
        max_dilation=4,
    )
    if not any(d > 1 for d in block_dilations):
        msg = f"[H3去拖影] 平静镜头（全 1x，块分={scores}）→ 0 步自动跳过，直接进入放大。"
        print(msg)
        return video, True, msg

    ckpt_path, model_dir = resolve_temporal_model(model_selection)
    if not ckpt_path:
        want = (
            str(model_selection)
            if model_selection and not str(model_selection).startswith("自动")
            else _RECOMMENDED_MODEL_FILE
        )
        msg = (
            f"[H3去拖影] ⚠ 未在 {model_dir} 找到时间放大模型（需要 {want}），"
            "已自动跳过本次去拖影并继续正常放大出片。"
        )
        print(msg)
        return video, False, msg

    holds = []
    for b_idx, dil in enumerate(block_dilations):
        holds.extend([dil] * min(17, world_len - b_idx * 17))

    try:
        dilated_video, snapped_holds, _plan = run_temporal_dilate(video, holds, ckpt_path)
    except RuntimeError as exc:
        msg = f"[H3去拖影] ⚠ 时间放大器不可用（{exc}），已自动跳过并继续正常放大出片。"
        print(msg)
        return video, False, msg

    t_dil = int(dilated_video.shape[2])
    dilated_frames = sum(snapped_holds)
    dilated_audio = stretch_audio_latent(audio, snapped_holds, audio_latent_t(dilated_frames))

    dil_spans = token_frame_spans(t_dil)
    frame_map = [f_idx for f_idx, h in enumerate(snapped_holds) for _ in range(h)]
    mask_1d = []
    mask_v = torch.zeros(
        (dilated_video.shape[0], 1, t_dil, dilated_video.shape[3], dilated_video.shape[4]),
        device=dilated_video.device, dtype=dilated_video.dtype,
    )
    for tok_i, (f0, f1) in enumerate(dil_spans):
        covered = frame_map[f0:f1 + 1]
        is_dilated = any(snapped_holds[min(f, len(snapped_holds) - 1)] > 1 for f in covered)
        mask_1d.append(1.0 if is_dilated else 0.0)
        if is_dilated:
            mask_v[:, :, tok_i] = 1.0

    bounds = _crop_window_bounds(mask_1d, t_dil, handle_blocks=preset["handle_blocks"])
    crop_desc = "整段"
    if bounds is not None:
        tok_start, tok_end = bounds
        repaired_crop = _run_dmad_crop_repair(
            model, conditioning, dilated_video, dilated_audio, mask_v,
            tok_start, tok_end, preset["steps"], preset["strength"], seed,
        )
        local_m = mask_v[:, :, tok_start:tok_end]
        merged = dilated_video[:, :, tok_start:tok_end] * (1.0 - local_m) + repaired_crop * local_m
        dilated_video = dilated_video.clone()
        dilated_video[:, :, tok_start:tok_end] = merged
        crop_desc = f"局部窗口[{tok_start}:{tok_end}]/{t_dil}"

    restored_video = compress_dilated_video_to_base(dilated_video, snapped_holds, orig_video=video)
    msg = (
        f"[H3去拖影] {mode} 完成（倍率={block_dilations}，{world_len}f→{dilated_frames}f，"
        f"{crop_desc}，{preset['steps']} 步 DMAD）→ 已闭环还原至 {world_len}f。"
    )
    print(msg)
    return restored_video, True, msg

