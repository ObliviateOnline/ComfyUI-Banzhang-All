# -*- coding: utf-8 -*-
"""🪞 人脸修复台新内核（MaskVid 式）：稳定裁剪 → 整段重渲染 → 羽化贴回。

取代旧「拼贴画布 + 高频残差」内核（refine.py 已归档）。旧内核的问题是
几何环节太多：逐脸框平滑（仍逐帧跟随）→ 逐帧拼格 → 逐格贴回 + 残差治理链
（亮度投影/块匹配光流/纹理加权/软钳制），任何一环抖动都进成片。

新内核把裁剪几何整段交给 MaskVid 线性规划器（core/banzhang_subject_redraw_planner）：
  1) SAM3 保留逐帧人脸分割并集，框只用于人物预览
  2) tracked 规划：恒定尺寸裁剪框整段联合求解 —— 遮罩抖动/丢帧/遮挡框不动，
     只有持续运动才最小移动；脸部在裁剪序列里不再逐帧缩放
  3) 裁剪序列放大到目标像素量 → VAE 编码 → H3 低降噪重渲染（保留区上下文环带
     每步被 KSamplerX0Inpaint 混回原 latent，保留遮罩外上下文）
  4) 解码 → 按分割遮罩和裁剪边界羽化贴回原帧（MaskVid Uncrop 方式）
"""

import os
import time

import numpy as np
import torch
import torch.nn.functional as F

from ..core.banzhang_subject_redraw_core import plan_and_crop, resize_image, uncrop
from ..core.banzhang_mask_to_latent import mask_to_latent

from . import detection, inpaint, preview

_DEBUG_DIR = None  # 占位：调试图目录在 _save_debug 里惰性取

# [逐步预览档位] 采样每一步解几格、长边多大。导演台那条链是全解（实测 72 格
# → TAE 314 毫秒 + WebP 755 毫秒），本节点裁剪序列常有 90+ 格，全解一档更贵；
# 抽 24 格按比例 ≈ 110 毫秒解码 + 260 毫秒编码，4 步合计 <1 秒（整轮约十分钟，0.2%）。
PREVIEW_STEP_FRAMES = 24
PREVIEW_STEP_RES = 480


def _save_debug(img, name):
    """把 [H,W,3] 0-1 张量存成 PNG：仅在设置 BZ_FACEFIX_DEBUG=1 时落盘。"""
    if not os.environ.get("BZ_FACEFIX_DEBUG"):
        return
    try:
        import cv2
        out_dir = os.path.join(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))), "_selftest_out", "facefix_debug")
        os.makedirs(out_dir, exist_ok=True)
        arr = (img.detach().clamp(0.0, 1.0).cpu().numpy() * 255.0).astype(np.uint8)
        cv2.imwrite(os.path.join(out_dir, name),
                    cv2.cvtColor(arr, cv2.COLOR_RGB2BGR))
    except Exception:
        pass


def _encode_sample_decode(images_crop, model, positive, vae, dm, steps, denoise, log,
                          node_id=None, seg_sec=0.0, seed=0):
    """裁剪序列 → H3 重渲染。返回与输入同帧数的像素序列 [T,ch,cw,3]。

    帧对齐/哑音频/解码尺寸护栏沿用旧 refine 的验证过的管线骨架；
    帧数补齐只在尾部（因果 VAE 解码帧与输入帧逐帧对应）。

    node_id 非空时顺带做两件事：每个阶段往前端推进度字幕；给模型装
    「H3 预览覆盖」让每一步都有一段循环动画（见 preview.py / 预览覆盖节点）。
    """
    device = torch.device("cpu")
    import comfy.model_management as mg
    device = mg.get_torch_device()

    seq = images_crop
    n_src = int(seq.shape[0])
    try:
        from comfy_extras.nodes_minimax_h3 import (
            align_frame_count, temporal_shape)
        fc = int(align_frame_count(max(5, n_src)))
        if fc > n_src:
            seq = torch.cat(
                [seq, seq[-1:].expand(fc - n_src, -1, -1, -1)], dim=0)
        _fc, _exp_t, a_len = temporal_shape(fc)
    except ImportError:
        _exp_t = None
        a_len = max(1, int(round(n_src * 40.0 / 25.0)))
    # 补帧后的序列长度：遮罩补齐与调试取帧都以它为准（编码吃的就是补齐后的帧）
    n_seq = int(seq.shape[0])

    preview.stage(node_id, "VAE 编码裁剪序列")
    latent = vae.encode(seq[..., :3])
    if latent.ndim == 4:
        latent = latent.unsqueeze(0).movedim(1, 2)
    latent = latent.to(device=device, dtype=torch.float32)
    if _exp_t is not None and int(latent.shape[2]) != int(_exp_t):
        lt = int(latent.shape[2])
        if lt > _exp_t:
            latent = latent[..., :_exp_t, :, :]
        else:
            pad = latent[..., :1, :, :].expand(-1, -1, _exp_t - lt, -1, -1)
            latent = torch.cat([latent, pad], dim=2)

    # H3 forward 里 audio_src = x[1]，必须喂「视频+音频」双流；哑音频只用来
    # 满足 pack/layout，采完只取回视频流。
    import comfy.nested_tensor
    dummy_audio = torch.zeros(1, 32, 2, a_len, device=device, dtype=torch.float32)
    latent_av = comfy.nested_tensor.NestedTensor((latent, dummy_audio))

    # 重绘掩码：按 VAE 真实几何降到 latent 分辨率（H3 的 1,4,4,4,4 帧循环
    # 分组 + 2x2 token 块内 max），与模型实际读写区严格一致——替代旧版
    # 「均匀分组 + nearest 拉伸」的近似。先按补帧后的序列长度补齐遮罩
    # （编码吃的就是补齐后的帧），再降采样；脸缺席的帧组 max=0 不放开重绘。
    if int(dm.shape[0]) < n_seq:
        dm = torch.cat([dm, dm[-1:].expand(n_seq - int(dm.shape[0]), -1, -1)],
                       dim=0)
    dm_lat = mask_to_latent(dm, vae)                 # [L,lh,lw]
    T_lat = int(latent.shape[2])
    lh, lw = int(latent.shape[-2]), int(latent.shape[-1])
    if (int(dm_lat.shape[-2]), int(dm_lat.shape[-1])) != (lh, lw):
        dm_lat = F.interpolate(dm_lat[:, None], size=(lh, lw),
                               mode="nearest-exact")[:, 0]
    L = int(dm_lat.shape[0])
    if L > T_lat:
        dm_lat = dm_lat[:T_lat]
    elif L < T_lat:
        pad = dm_lat[-1:].expand(T_lat - L, -1, -1)
        dm_lat = torch.cat([dm_lat, pad], dim=0)
    # 构造双流 NestedTensor 掩码（视频用脸区掩码，音频严格置 0），与 MiniMaxH3 严格对齐
    dm_audio = torch.zeros_like(dummy_audio)
    dm_nested = comfy.nested_tensor.NestedTensor((dm_lat[None, None].to(device=device, dtype=torch.float32), dm_audio))

    # [运行时逐步动画] 装「H3 预览覆盖」——与导演台内置预览同一个实现：
    # 每一步采样后用官方 MiniMax-H3-TAE 小解码器解出 PREVIEW_STEP_FRAMES 格，
    # 交给后台线程编成动画（NVENC 可用则 MP4，否则 animated WebP）广播给面板。
    # 只允许 tiny 解码器是那个模块写死的规矩：每步跑完整 VAE 会在 DiT 常驻显存时炸。
    preview.stage(node_id, "局部重绘采样")
    if node_id:
        try:
            from ..nodes.banzhang_mmh3_preview import apply_h3_preview_override
            model = apply_h3_preview_override(
                model, str(node_id),
                max_resolution=PREVIEW_STEP_RES, jpeg_quality=60,
                suppress_default_preview=False,
                preview_frames=PREVIEW_STEP_FRAMES, lite_animation=True,
                segment_seconds=seg_sec)
            log.append("逐步动画预览已装（H3 TAE %d 格/步，长边 %d）"
                       % (PREVIEW_STEP_FRAMES, PREVIEW_STEP_RES))
        except Exception as exc:
            log.append("逐步动画预览未挂上（不影响出片）：%s" % str(exc)[:80])

    res = inpaint.sample_inpaint(
        model, positive, {"samples": latent_av}, dm_nested,
        steps=steps, denoise=denoise, seed=int(seed or 0))
    res_samples = res["samples"]
    if getattr(res_samples, "is_nested", False):
        res_video = list(res_samples.unbind())[0]
    else:
        res_video = res_samples
    pixels = vae.decode(res_video)
    if pixels.ndim == 5:
        if pixels.shape[-1] not in (1, 3):
            pixels = pixels.movedim(1, -1)
        pixels = pixels[0]
    pixels = pixels.clamp(0.0, 1.0).float()

    # 尺寸护栏：解码尺寸与裁剪尺寸不一致时拉回，否则贴回必然 shape 冲突
    ch, cw = int(images_crop.shape[1]), int(images_crop.shape[2])
    if pixels.ndim == 4 and (int(pixels.shape[1]), int(pixels.shape[2])) != (ch, cw):
        pixels = F.interpolate(
            pixels.permute(0, 3, 1, 2), size=(ch, cw),
            mode="bilinear", align_corners=False).permute(0, 2, 3, 1)
    n_out = int(pixels.shape[0])

    _save_debug(images_crop[0], "crop_in_first.png")
    _save_debug(pixels[0], "crop_out_first.png")
    _mid = min(n_src, n_out) // 2
    _save_debug(images_crop[_mid], "crop_in_mid.png")
    _save_debug(pixels[_mid], "crop_out_mid.png")

    # 只裁掉因果 VAE 的尾部补帧；缺帧不能按比例拉伸，否则五官运动会错帧。
    T = int(images_crop.shape[0])
    if n_out >= T:
        sampled = pixels[:T]
    else:
        raise ValueError("解码仅 %d 帧，少于输入 %d 帧，拒绝错帧贴回" % (n_out, T))
    return sampled


# 小脸在采样画布里的短边低于此像素（H3 16× 压缩 + 2×2 token = 32px/token，
# 128px 仅 4 个 token）时，统一大框会把小脸压糊，自动拆成按人独立重绘。
MIN_CROP_FACE_SIDE = 128.0


def _median_face_side(face):
    """返回该人脸在原片中的中位短边（像素）。"""
    sides = []
    for b in face.get("boxes") or []:
        if b is not None:
            sides.append(min(max(1.0, float(b[2]) - float(b[0])),
                             max(1.0, float(b[3]) - float(b[1]))))
    return float(np.median(sides)) if sides else 64.0


def _detect_scene_cuts(images):
    """复用 detection.detect_scene_cuts，确保检测与渲染使用完全一致的剪辑点。"""
    return detection.detect_scene_cuts(images)


def _extract_active_segments(mask_thw, shots, max_gap=6):
    """在每个单镜头内，仅提取掩码非空的连续有效帧段 [(seg_s, seg_e, fade_in, fade_out), ...]。

    双重兜底：单镜头开头/结尾若仅差 1~2 帧即贴齐剪辑点边界，自动对齐到镜头边界
    （再由 _fill_short_mask_gaps 用最近有效帧补齐这 1~2 帧掩码），确保剪辑点一帧不漏。
    """
    has_fg = (mask_thw > 0.1).any(dim=(1, 2)).cpu().numpy()
    segs = []
    for s, e in shots:
        valid = [t for t in range(s, e) if has_fg[t]]
        if not valid:
            continue
        shot_segs = []
        cur_s = valid[0]
        cur_e = valid[0] + 1
        for t in valid[1:]:
            if t - (cur_e - 1) <= max_gap:
                cur_e = t + 1
            else:
                shot_segs.append([cur_s, cur_e])
                cur_s = t
                cur_e = t + 1
        shot_segs.append([cur_s, cur_e])
        # 贴齐镜头首尾 1~2 帧微小空档
        if shot_segs[0][0] - s <= 2:
            shot_segs[0][0] = s
        if e - shot_segs[-1][1] <= 2:
            shot_segs[-1][1] = e
        for ss, se in shot_segs:
            segs.append((ss, se, ss > s, se < e))
    return segs


def _fill_short_mask_gaps(seg_mask):
    """单镜头连续段内，若个别帧因 SAM3 短暂漏检导致掩码全空，
    用最近的有效帧掩码补齐，彻底消灭贴回时单帧闪回原片糊脸的问题。"""
    n = int(seg_mask.shape[0])
    has_fg = (seg_mask > 0.1).any(dim=(1, 2)).cpu().numpy()
    if has_fg.all() or not has_fg.any():
        return seg_mask
    out = seg_mask.clone()
    valid_idx = np.nonzero(has_fg)[0]
    for i in range(n):
        if not has_fg[i]:
            nearest = int(valid_idx[np.argmin(np.abs(valid_idx - i))])
            out[i] = seg_mask[nearest]
    return out


def _send_layout(node_id, target_faces, boxes, T, seg_sec):
    """把原片脸框映射到采样裁剪画布；前端逐脸播放每步解码的动画。"""
    layout = []
    n_boxes = len(boxes)
    for face in target_faces:
        regions = []
        for t, b in enumerate(face.get("boxes", [])[:min(T, n_boxes)]):
            if b is None:
                regions.append(None)
                continue
            crop = boxes[t][0]
            cw = max(1.0, float(crop["width"]))
            ch = max(1.0, float(crop["height"]))
            regions.append([(b[0] - crop["x"]) / cw,
                            (b[1] - crop["y"]) / ch,
                            (b[2] - crop["x"]) / cw,
                            (b[3] - crop["y"]) / ch])
        layout.append({"index": int(face["index"]), "regions": regions})
    preview._send(node_id, {"kind": "layout", "faces": layout,
                            "duration": float(seg_sec or T / 24.0)})


def _slice_faces(faces, s, e):
    """切出 [s, e) 帧区间对应的脸框子集，供单镜头片段的羽化与预览使用。"""
    out = []
    for f in faces:
        nf = dict(f)
        boxes = f.get("boxes") or []
        nf["boxes"] = boxes[s:e]
        out.append(nf)
    return out


def _align_bg_scalar_drift(sampled, ref, crop_masks):
    """保留区时间平滑纯标量等比例平移：只测非脸区保留带（crop_masks <= 0.1）的
    全局 RGB 均值漂移，经 5 帧三角核时间平滑后，整帧加上同一个常数向量 (dR, dG, dB)。

    为什么不会出重影、不会偏色、不会单帧闪：
    1) 全图加同一个常数 → 零空间滤波、零对比度拉伸、五官结构 100% 不动（零重影）；
    2) 5 帧时间平滑 → 过滤单帧背景遮挡/门帘移动波动，只消 3D VAE 慢色漂（零单帧跳闪）；
    3) 三通道等比例限幅（不各自 clamp）→ 零通道比例失真（零偏色）。
    """
    try:
        dev = sampled.device
        bg = (crop_masks <= 0.1).to(device=dev)
        out = sampled.float().clone()
        ref_f = ref.to(device=dev, dtype=torch.float32)
        t_len = int(out.shape[0])
        shifts = torch.zeros((t_len, 3), device=dev, dtype=torch.float32)
        valid = torch.zeros(t_len, device=dev, dtype=torch.bool)
        for i in range(t_len):
            m = bg[i]
            if int(m.sum()) < 64:
                continue
            shifts[i] = ref_f[i][m].mean(dim=0) - out[i][m].mean(dim=0)
            valid[i] = True
        if not bool(valid.any()):
            return sampled
        # 缺帧用最近有效帧补齐，避免零值拉扯平滑曲线
        if not bool(valid.all()):
            v_idx = torch.nonzero(valid, as_tuple=False)[:, 0]
            for i in range(t_len):
                if not bool(valid[i]):
                    nearest = v_idx[torch.argmin(torch.abs(v_idx - i))]
                    shifts[i] = shifts[nearest]
        # 5 帧三角核时间平滑：消除逐帧跳变（远景背景高反差边缘引起的单帧波动）
        if t_len >= 3:
            k = torch.tensor([1.0, 2.0, 3.0, 2.0, 1.0], device=dev, dtype=torch.float32)
            k = (k / k.sum()).view(1, 1, 5)
            s_t = shifts.transpose(0, 1).unsqueeze(1)  # [3, 1, T]
            s_t = F.pad(s_t, (2, 2), mode="replicate")
            shifts = F.conv1d(s_t, k).squeeze(1).transpose(0, 1)
        for i in range(t_len):
            sh = shifts[i]
            max_abs = float(sh.abs().max().item())
            if max_abs > 0.08:
                sh = sh * (0.08 / max_abs)
            out[i] = (out[i] + sh).clamp(0.0, 1.0)
        return out.to(sampled.dtype)
    except Exception:
        return sampled


def _pyr_down(x):
    h, w = int(x.shape[-2]), int(x.shape[-1])
    return F.interpolate(x, size=(max(1, (h + 1) // 2), max(1, (w + 1) // 2)),
                         mode="bilinear", align_corners=False)


def _pyr_up(x, size):
    return F.interpolate(x, size=size, mode="bilinear", align_corners=False)


def _multiband_uncrop(original_images, cropped_images, bboxes, feather):
    """3 层拉普拉斯金字塔框边多频段融合贴回。

    脸中心区域所有频段 alpha 严格为 1.0（100% 纯净输出重绘脸，零重影）；
    裁剪框四条非画面边界边上，低频色温/亮度差用 4× 宽软过渡吸收，高频细节紧致衔接，
    消除线性窄羽化导致的矩形框边闪动。
    """
    if int(feather) <= 0:
        return uncrop(original_images, cropped_images, bboxes, None, 0, "auto",
                      feather_mask=False)
    n = min(int(original_images.shape[0]), int(cropped_images.shape[0]), len(bboxes))
    out = original_images[:n].clone()
    img_h, img_w = int(out.shape[1]), int(out.shape[2])
    base_f = max(int(feather), 10)
    for i in range(n):
        b = bboxes[i][0]
        x, y, w, h = (int(round(b[k])) for k in ("x", "y", "width", "height"))
        x = max(0, min(x, img_w - 1))
        y = max(0, min(y, img_h - 1))
        w = max(1, min(w, img_w - x))
        h = max(1, min(h, img_h - y))
        crop = resize_image(cropped_images[i], w, h, "auto").to(out)
        region = out[i, y:y + h, x:x + w, :]

        # 大上下文框自动放宽四边过渡带（最多 24px 且不超短边 1/4），远离人脸的背景无痕融入
        f_px = max(base_f, min(24, min(w, h) // 4))
        alpha = torch.ones((h, w), dtype=torch.float32, device=out.device)
        fx, fy = min(f_px, w // 3), min(f_px, h // 3)
        if fy > 0:
            ramp = torch.linspace(0.0, 1.0, fy + 2, dtype=torch.float32, device=out.device)[1:-1]
            if y > 0:
                alpha[:fy, :] *= ramp[:, None]
            if y + h < img_h:
                alpha[h - fy:, :] *= ramp.flip(0)[:, None]
        if fx > 0:
            ramp = torch.linspace(0.0, 1.0, fx + 2, dtype=torch.float32, device=out.device)[1:-1]
            if x > 0:
                alpha[:, :fx] *= ramp[None, :]
            if x + w < img_w:
                alpha[:, w - fx:] *= ramp.flip(0)[None, :]

        if min(h, w) < 32 or float(alpha.min().item()) >= 0.999:
            a3 = alpha[..., None].to(region.dtype)
            out[i, y:y + h, x:x + w, :] = crop * a3 + region * (1.0 - a3)
            continue

        # [1, 3, h, w] / [1, 1, h, w] 3 层拉普拉斯金字塔融合
        gc0 = crop.float().permute(2, 0, 1).unsqueeze(0)
        go0 = region.float().permute(2, 0, 1).unsqueeze(0)
        m0 = alpha.unsqueeze(0).unsqueeze(0)

        gc1, go1, m1 = _pyr_down(gc0), _pyr_down(go0), _pyr_down(m0)
        gc2, go2, m2 = _pyr_down(gc1), _pyr_down(go1), _pyr_down(m1)

        s0 = (h, w)
        s1 = (int(gc1.shape[-2]), int(gc1.shape[-1]))
        lc0 = gc0 - _pyr_up(gc1, s0)
        lo0 = go0 - _pyr_up(go1, s0)
        lc1 = gc1 - _pyr_up(gc2, s1)
        lo1 = go1 - _pyr_up(go2, s1)

        b2 = gc2 * m2 + go2 * (1.0 - m2)
        b1 = (lc1 * m1 + lo1 * (1.0 - m1)) + _pyr_up(b2, s1)
        b0 = (lc0 * m0 + lo0 * (1.0 - m0)) + _pyr_up(b1, s0)
        out[i, y:y + h, x:x + w, :] = b0[0].permute(1, 2, 0).clamp(0.0, 1.0).to(region.dtype)
    return out


def _mask_face_stats(seg_mask):
    """测量当前单镜头片段内人脸边界框的统计指标，供智能模式与远景上下文保护复用。"""
    m = (seg_mask > 0.1).cpu().numpy()
    bws, bhs, x0s, y0s, x1s, y1s = [], [], [], [], [], []
    for t in range(int(m.shape[0])):
        ys, xs = np.nonzero(m[t])
        if len(xs) == 0:
            continue
        x0, x1 = int(xs.min()), int(xs.max())
        y0, y1 = int(ys.min()), int(ys.max())
        x0s.append(x0); x1s.append(x1)
        y0s.append(y0); y1s.append(y1)
        bws.append(max(1.0, float(x1 - x0 + 1)))
        bhs.append(max(1.0, float(y1 - y0 + 1)))
    if not bws:
        return {"count": 0, "face_side": 64.0, "med_w": 64.0, "med_h": 64.0,
                "bw_lo": 64.0, "bw_hi": 64.0, "bh_lo": 64.0, "bh_hi": 64.0,
                "union_w": 64.0, "union_h": 64.0}
    med_w, med_h = float(np.median(bws)), float(np.median(bhs))
    return {
        "count": len(bws),
        "face_side": min(med_w, med_h),
        "med_w": med_w,
        "med_h": med_h,
        "bw_lo": float(np.percentile(bws, 5)),
        "bw_hi": float(np.percentile(bws, 95)),
        "bh_lo": float(np.percentile(bhs, 5)),
        "bh_hi": float(np.percentile(bhs, 95)),
        "union_w": float(max(x1s) - min(x0s) + 1),
        "union_h": float(max(y1s) - min(y0s) + 1),
    }


def _choose_auto_crop_mode(stats, min_ctx_side=0):
    """按当前单镜头片段内人脸边界框的真实缩放与位移幅度，自动择优裁剪模式：
    - 推拉/走近走远：不仅看比例变化 >= 1.35，还要求绝对像素变化 >= 24px（防止远景小脸
      3~5px 的 SAM3 抖动误触发 zoomed 变焦模式）；
    - 原地活动：全程并集相对单帧参考框（含远景最小上下文视野）膨胀 <= 1.35 → combined（静止大框，零框移动）；
    - 明显平移但大小较稳 → tracked（恒尺寸跟随）。
    """
    if stats["count"] < 2:
        return "combined"
    bw_lo, bw_hi = stats["bw_lo"], stats["bw_hi"]
    bh_lo, bh_hi = stats["bh_lo"], stats["bh_hi"]
    size_ratio = max(bw_hi / max(1.0, bw_lo), bh_hi / max(1.0, bh_lo))
    abs_delta = max(bw_hi - bw_lo, bh_hi - bh_lo)
    if size_ratio >= 1.35 and abs_delta >= 24.0:
        return "zoomed"
    ref_w = max(bw_hi, float(min_ctx_side))
    ref_h = max(bh_hi, float(min_ctx_side))
    union_ratio = max(stats["union_w"] / max(1.0, ref_w),
                      stats["union_h"] / max(1.0, ref_h))
    if union_ratio <= 1.35:
        return "combined"
    return "tracked"


def _render_single_pass(cur_images, mask, target_faces, model, positive, vae,
                        crop_mode, crop_scale, megapixels, steps, denoise, feather,
                        log, node_id, seg_sec, crop_padding, crop_long_edge,
                        tag="", seed=0, fade_in=False, fade_out=False):
    """执行单次 稳定裁剪 → 重渲染 → 多频段框边融合贴回，返回 (out, plan_report)。"""
    T, H, W = int(cur_images.shape[0]), int(cur_images.shape[1]), int(cur_images.shape[2])
    seg_mask = _fill_short_mask_gaps(mask)
    stats = _mask_face_stats(seg_mask)
    face_side = stats["face_side"]
    prefix = (tag + " ") if tag else ""

    # [远景小脸最小上下文保护]
    # 远景小脸（如 16×21、29×36）若仅按 1.4× 包边，每边只留 3~6px 背景：
    # 1) 放大到 512px 达 8×（面积 64×），原片只有色块马赛克，H3 每 4 帧盲猜不同肤色和五官；
    # 2) 缺少头肩与静止背景锚点，导致脸部整体来回抖动、保留区色漂测量失效。
    # 未手动指定固定外扩（crop_padding < 0）时，保证规划裁剪框至少有 min_ctx 视野
    # （如 576×320 下 ≥128px，放大倍率封顶 ≤4× 且四周含完整头肩背景锚点）；近景脸不受影响。
    min_ctx = min(min(H, W), max(128, min(H, W) // 3))
    eff_padding = crop_padding
    auto_pad = 0
    if (crop_padding is None or int(crop_padding) < 0) and face_side < min_ctx:
        auto_pad = max(0, int((min_ctx - face_side) // 2))
        if auto_pad > 0:
            eff_padding = auto_pad
            log.append("%s远景小脸 %.0fpx → 自动上下文外扩 %dpx（锚定视野 ≥%dpx）"
                       % (prefix, face_side, auto_pad, min_ctx))

    # [远景极小脸降噪护栏] 原片人脸短边 <48px 时像素信息稀薄，适度收紧降噪避免 H3 自由脑补抖五官
    eff_denoise = float(denoise)
    if face_side < 48.0:
        dn_scale = 0.72 + 0.28 * max(0.0, (face_side - 16.0) / 32.0)
        eff_denoise = round(min(eff_denoise, max(0.18, eff_denoise * dn_scale)), 3)
        if eff_denoise < float(denoise) - 1e-3:
            log.append("%s远景小脸防抖保护：降噪 %.2f → %.2f"
                       % (prefix, float(denoise), eff_denoise))

    eff_mode = _choose_auto_crop_mode(stats, min_ctx if auto_pad > 0 else 0) \
        if str(crop_mode or "auto") == "auto" else str(crop_mode)
    if str(crop_mode or "auto") == "auto":
        mode_zh = {"combined": "静止大框", "tracked": "恒尺寸跟随", "zoomed": "变焦跟随"}.get(eff_mode, eff_mode)
        log.append("%s智能模式 → %s" % (prefix, mode_zh))

    # 与 H3ReplaceSample / MaskVidExperiments 严格对齐：
    # 1) 像素网格步长恒为 32（H3 16× VAE + 2×2 DiT patch）；
    # 2) 遮罩原样（二值）进稳定裁剪与潜空间采样，不做像素柔边（避免边缘 token 半透明混入旧脸重影）；
    # 3) 采样解码后只做保留区时间平滑纯标量等比例漂移对齐（零重影、零偏色、零单帧跳闪），
    #    再走 3 层金字塔多频段框边融合贴回。
    crop_frames, crop_masks, boxes, plan_report = plan_and_crop(
        cur_images, seg_mask, eff_mode, crop_scale, 0.0, 32,
        megapixels, "auto", crop_padding=eff_padding, long_edge=crop_long_edge)
    _send_layout(node_id, target_faces, boxes, T, seg_sec)

    sampled = _encode_sample_decode(
        crop_frames, model, positive, vae, crop_masks, steps, eff_denoise, log,
        node_id=node_id, seg_sec=seg_sec, seed=seed)
    sampled = _align_bg_scalar_drift(sampled, crop_frames, crop_masks)

    import comfy.model_management as mg
    device = mg.get_torch_device()
    preview.stage(node_id, ("%s多频段融合贴回" % tag) if tag else "多频段融合贴回")
    start = time.perf_counter()
    box_feather = max(int(feather), 10) if int(feather) > 0 else 0
    out = _multiband_uncrop(cur_images, sampled, boxes, box_feather)
    # 仅在同一镜头中途追踪断开的一侧做 3 帧时间淡入/淡出；真正的剪辑点首尾 100% 清晰直出。
    fade = min(3, T // 3)
    if fade >= 2 and (fade_in or fade_out):
        ramp = torch.linspace(0.25, 1.0, fade, dtype=out.dtype, device=out.device)[:, None, None, None]
        src = cur_images.to(out)
        if fade_in:
            out[:fade] = out[:fade] * ramp + src[:fade] * (1.0 - ramp)
        if fade_out:
            out[-fade:] = out[-fade:] * ramp.flip(0) + src[-fade:] * (1.0 - ramp.flip(0))
    if device.type == "cuda":
        torch.cuda.synchronize(device)
    prefix = (tag + " ") if tag else ""
    log.append("%s裁剪序列 %s → 重渲染 → 框边羽化贴回（%dpx，%.2f 秒）"
               % (prefix, "x".join(str(v) for v in sampled.shape[1:3]),
                  box_feather, time.perf_counter() - start))
    return out, plan_report


def _render_by_segments(cur_images, full_mask, target_faces, shots, model, positive, vae,
                        crop_mode, crop_scale, megapixels, steps, denoise, feather,
                        log, node_id, fps, crop_padding, crop_long_edge, tag_prefix=""):
    """严格按单镜头连续有效片段切片重绘并写回，彻底隔离切镜与缺席帧。"""
    segs = _extract_active_segments(full_mask, shots)
    if not segs:
        return cur_images, []
    out = cur_images.clone()
    reports = []
    for k, (s, e, fade_in, fade_out) in enumerate(segs):
        seg_tag = "%s段%d/%d[%d-%d]" % (tag_prefix, k + 1, len(segs), s, e - 1)
        preview.stage(node_id, "%s 精修中" % seg_tag)
        sub_img = out[s:e]
        sub_mask = full_mask[s:e]
        sub_faces = _slice_faces(target_faces, s, e)
        sub_sec = float(e - s) / float(fps or 24.0)
        fixed_seg, rep = _render_single_pass(
            sub_img, sub_mask, sub_faces, model, positive, vae,
            crop_mode, crop_scale, megapixels, steps, denoise, feather,
            log, node_id, sub_sec, crop_padding, crop_long_edge,
            tag=seg_tag, seed=0, fade_in=fade_in, fade_out=fade_out)
        out[s:e] = fixed_seg.to(out)
        reports.append("[%s] %s" % (seg_tag, rep))
    return out, reports


def execute(images, faces, model, positive, vae,
            crop_mode="zoomed", crop_scale=1.4, megapixels=0.5,
            steps=4, denoise=0.3, feather=8, log=None,
            node_id=None, seg_sec=0.0, crop_padding=None, crop_long_edge=None,
            frame_masks=None, redraw_scope="per_face", shots=None):
    """新内核主入口。返回 (修好的帧 [T,H,W,3], info dict)。

    info 含 plan_report（规划简报）/ boxes 摘要 / log（逐行证据）。
    node_id / seg_sec 只服务预览（进度字幕 + 逐步动画），为空时全流程一字不变。
    """
    T, H, W = int(images.shape[0]), int(images.shape[1]), int(images.shape[2])
    fps = float(T) / float(seg_sec) if seg_sec and seg_sec > 0 else 24.0
    info = {"log": log if log is not None else []}
    log = info["log"]

    preview.stage(node_id, "检测切镜并规划裁剪框")
    if frame_masks is None or tuple(frame_masks.shape) != (T, H, W):
        raise ValueError("缺少与原片逐帧对齐的 SAM3 分割遮罩")
    mask = frame_masks.to(device="cpu", dtype=torch.float32)

    shots = shots if shots else _detect_scene_cuts(images)
    if len(shots) > 1:
        log.append("检测到 %d 个镜头切段：%s（按单镜头隔离精修）"
                   % (len(shots), " / ".join("%d-%d" % (s, e - 1) for s, e in shots)))

    if crop_padding is not None and crop_padding >= 0:
        log.append("裁剪外扩 %d px/边" % crop_padding)

    use_per_face = (
        str(redraw_scope or "per_face") == "per_face"
        and len(faces) > 1
        and all(f.get("mask_low") is not None for f in faces)
    )
    if use_per_face:
        log.append("按用户选择「逐人单独修」（共 %d 人）" % len(faces))
        cur = images
        all_reports = []
        for idx, face in enumerate(faces):
            tag_prefix = "人#%d/%d·" % (idx + 1, len(faces))
            fmask_low = face["mask_low"]
            fmask = F.interpolate(
                fmask_low.float()[:, None], size=(H, W),
                mode="bilinear", align_corners=False)[:, 0]
            cur, reps = _render_by_segments(
                cur, fmask, [face], shots, model, positive, vae,
                crop_mode, crop_scale, megapixels, steps, denoise, feather,
                log, node_id, fps, crop_padding, crop_long_edge,
                tag_prefix=tag_prefix)
            all_reports.extend(reps)
        info["plan_report"] = "\n".join(all_reports)
        return cur, info

    out, reports = _render_by_segments(
        images, mask, faces, shots, model, positive, vae,
        crop_mode, crop_scale, megapixels, steps, denoise, feather,
        log, node_id, fps, crop_padding, crop_long_edge,
        tag_prefix="")
    info["plan_report"] = "\n".join(reports)
    return out, info
