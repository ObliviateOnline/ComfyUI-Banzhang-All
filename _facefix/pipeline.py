# -*- coding: utf-8 -*-
"""修复管线编排（像素域）：SAM3 检测追踪 → 稳定裁剪渲染 → 前后对比缩略图。

节点定位是【成片后处理】：吃解码后的像素帧序列，吐修好的帧序列。
裁剪/渲染/贴回的真正逻辑在 render.py（MaskVid 式稳定裁剪内核）；
本文件只做检测、编排、报告与缩略图。
"""

import os
import time

import numpy as np
import torch

from . import confirm, detection, frames, preview, render

# [引擎时间戳] 进成本行 .py 的加载时间戳 —— 「改了没生效」十有八九是旧进程
# 还在跑：状态行直接报引擎版本，和磁盘 mtime 对不上就是没重启。
_ENGINE_STAMP = time.strftime("%m%d-%H%M", time.localtime(os.path.getmtime(__file__)))

# [条件清洗] H3 的 positive 里带着 ref2va / 首帧条件的 latent，那些是按「主画布」
# （官方面布短边 768）编码出来的，随主工作流一路传到这里。裁剪序列尺寸不同，
# PackedLayout 会按这些参考块的原尺寸预留序列段，与裁剪序列的 video 行数对不上，
# 采样时在 _embed_and_pack 的 h[a:b] = video_embed[...] 处炸成
# 「The size of tensor a (768) must match ...」。
# 裁剪重渲染保留文本语义（cross_attn / minimax_token_tags），主画布参考块必须剥掉；
# 且必须浅拷贝 —— model / positive 是工作流共享对象，原地改会污染上游节点。
_STRIP_COND_KEYS = (
    "minimax_refs",
    "minimax_keyframes",
    "minimax_visual_cond_noise_aug",
    "minimax_audio_cond_noise_aug",
)


def clean_conditioning(positive):
    """剥掉绑定主画布尺寸的 H3 条件块，返回 (洗净的条件, 剥掉的键数)。"""
    if not positive:
        return positive, 0
    out, removed = [], 0
    for item in positive:
        if isinstance(item, (list, tuple)) and len(item) >= 2 and isinstance(item[1], dict):
            d = dict(item[1])
            for k in _STRIP_COND_KEYS:
                if k in d:
                    d.pop(k)
                    removed += 1
            out.append([item[0], d])
        else:
            out.append(item)
    return out, removed


def _before_after_thumbs(images, out, faces):
    """前后对比缩略图：同一框同一比例，分别在原帧与修后帧上裁。

    [按需解码] 只转用到的那一帧，别把整段 T 帧全部转成 uint8 就为了裁小图；
    同一帧被多张脸复用时走缓存。
    [后图兜底] 绝不无条件覆盖：裁剪失败时保留检测阶段已生成的那张。
    """
    n = int(images.shape[0])
    src_cache, dst_cache = {}, {}

    def pick(tensor, cache, idx):
        if idx not in cache:
            cache[idx] = np.clip(
                tensor[idx].detach().cpu().float().numpy() * 255.0, 0, 255
            ).astype(np.uint8)
        return cache[idx]

    for f in faces:
        box = f.get("box")
        if box is None:
            f.setdefault("thumb_after", f.get("thumb"))
            continue
        ratio = min(1.0, max(0.0, float(f.get("ratio", 0.0))))
        idx = min(n - 1, max(0, int(round(ratio * (n - 1)))))
        before = f.get("thumb") or frames.make_thumb(pick(images, src_cache, idx), box)
        f["thumb"] = before
        f["thumb_after"] = frames.make_thumb(pick(out, dst_cache, idx), box) or before


def _repack_av_latent(fixed_frames, av_latent, vae, node_id=None, log=None):
    """把修好脸的像素帧重新用视频 VAE 编码，并与原 AV 潜空间里的音频流无损打包。

    仅在用户接入可选端口 av_latent 时调用；未接时返回 None，零额外开销。
    """
    if av_latent is None or vae is None:
        return av_latent
    samples = av_latent.get("samples") if isinstance(av_latent, dict) else None
    if samples is None:
        return av_latent
    import comfy.nested_tensor as nt
    is_nested = bool(getattr(samples, "is_nested", False))
    if is_nested:
        streams = list(samples.unbind())
        orig_v = streams[0]
        rest = streams[1:]
    else:
        orig_v = samples
        rest = []

    preview.stage(node_id, "重编码回 AV 潜空间")
    seq = fixed_frames[..., :3]
    n_src = int(seq.shape[0])
    try:
        from comfy_extras.nodes_minimax_h3 import align_frame_count
        fc = int(align_frame_count(max(5, n_src)))
        if fc > n_src:
            seq = torch.cat([seq, seq[-1:].expand(fc - n_src, -1, -1, -1)], dim=0)
    except ImportError:
        pass

    new_v = vae.encode(seq)
    if new_v.ndim == 4:
        new_v = new_v.unsqueeze(0).movedim(1, 2)
    # 严格对齐原视频潜空间的时间长度与空间尺寸，避免与二采/音频流错位
    exp_t = int(orig_v.shape[2])
    cur_t = int(new_v.shape[2])
    if cur_t > exp_t:
        new_v = new_v[:, :, :exp_t, :, :]
    elif cur_t < exp_t:
        pad = new_v[:, :, -1:, :, :].expand(-1, -1, exp_t - cur_t, -1, -1)
        new_v = torch.cat([new_v, pad], dim=2)
    if (int(new_v.shape[-2]), int(new_v.shape[-1])) != (int(orig_v.shape[-2]), int(orig_v.shape[-1])):
        b, c, t_len = int(new_v.shape[0]), int(new_v.shape[1]), int(new_v.shape[2])
        flat = new_v.movedim(2, 1).reshape(b * t_len, c, int(new_v.shape[-2]), int(new_v.shape[-1]))
        flat = torch.nn.functional.interpolate(
            flat, size=(int(orig_v.shape[-2]), int(orig_v.shape[-1])),
            mode="bilinear", align_corners=False)
        new_v = flat.reshape(b, t_len, c, int(orig_v.shape[-2]), int(orig_v.shape[-1])).movedim(1, 2)
    new_v = new_v.to(device=orig_v.device, dtype=orig_v.dtype)

    out_lat = dict(av_latent)
    out_lat.pop("noise_mask", None)
    if is_nested:
        out_lat["samples"] = nt.NestedTensor(tuple([new_v] + rest))
    else:
        out_lat["samples"] = new_v
    if log is not None:
        log.append("已重编码为 AV 潜空间 %s（音频流原样透传）" % (tuple(new_v.shape),))
    return out_lat


def execute(images, model=None, positive=None, vae=None,
            sam3_model=None, sam3_clip=None,
            sam3_prompt=detection.DEFAULT_PROMPT,
            sam3_threshold=detection.SAM3_THRESHOLD,
            crop_mode="auto", crop_scale=1.4, megapixels=0.5,
            steps=4, denoise=0.3, feather=8, node_id=None, fps=24.0,
            crop_padding=None, crop_long_edge=None, redraw_scope="per_face",
            disabled_faces=None, confirm_before_sample=True, av_latent=None):
    """返回 (修好的帧, info)。info 含 backend/faces/report/log。

    node_id：面板事件的目标（来自 UNIQUE_ID 隐藏输入）；为空时预览整体静默，
    主流程一个字不变。fps：原片帧率，只用来把「帧数」换成「秒」让循环动画
    与成片同速。
    """
    seg_sec = (int(images.shape[0]) / float(fps or 24.0)) \
        if isinstance(images, torch.Tensor) and images.ndim == 4 else 0.0
    # 预览只服务「检出的人」：整片画面不在这里推（用户明确要的是每张脸的裁剪画面）。
    preview.stage(node_id, "准备中")

    if model is None or positive is None or vae is None:
        preview.stage(node_id, "缺输入")
        return images, {
            "backend": "none", "faces": [], "coverage": 0.0, "av_latent": av_latent,
            "report": "❌ 像素精修需要「H3模型」「正条件」「编解码VAE」三口，缺一口无法运行",
        }

    sam3_cond, cond_note = detection.encode_prompt(sam3_clip, sam3_prompt)
    if sam3_cond is None:
        preview.stage(node_id, "提示词未生效")
        return images, {
            "backend": "none", "faces": [], "coverage": 0.0, "av_latent": av_latent,
            "report": "⚠️ %s —— 帧序列原样透传" % cond_note,
        }

    preview.stage(node_id, "SAM3.1 追踪人脸")
    det = detection.detect_faces(images, None, vae=None,
                                 sam3_model=sam3_model, sam3_cond=sam3_cond,
                                 sam3_threshold=sam3_threshold,
                                 sam3_clip=sam3_clip)
    faces = det.get("faces", [])
    backend = det.get("backend", "none")
    base_info = {"backend": backend, "faces": faces, "coverage": 0.0, "av_latent": av_latent}

    if not faces:
        info = dict(base_info)
        info["report"] = "⚠️ %s —— 未检出人脸，帧序列原样透传" % det.get("note", "")
        preview.stage(node_id, "未检出人脸")
        return images, info

    info = dict(base_info)
    clean_positive, stripped = clean_conditioning(positive)
    info["cond_stripped"] = stripped
    log = info.setdefault("log", [])
    # 检出是谁 → 立刻给每个人推一路「修复前」小视频。编码 112 秒 + 采样几分钟里
    # 每格都在动：既看得见跟的是哪张脸，也分得清「在跑」和「卡住」。
    preview.stage(node_id, "推送各脸原片预览")
    n_pv = preview.faces(node_id, images, faces, kind="before", fps=fps)
    if n_pv:
        log.append("已推 %d 路修复前小视频（每人 12 帧、边长 128）" % n_pv)
    # 「为什么是这几个人」的证据：每个人由哪几段追踪合并、在各段里活了多少帧。
    for f in faces:
        tr = f.get("tracks") or [f.get("index")]
        log.append("人#%s ← 追踪段 %s（有效 %s 帧，最佳框 %.0f×%.0f）" % (
            f.get("index"), "/".join(str(t) for t in tr),
            f.get("frames_valid", "?"),
            float(f["box"][2]) - float(f["box"][0]),
            float(f["box"][3]) - float(f["box"][1])))
    if confirm_before_sample and node_id:
        preview._send(node_id, {
            "kind": "await_confirm",
            "faces": [
                {"index": int(f.get("index", i)), "thumb": f.get("thumb")}
                for i, f in enumerate(faces)
            ],
            "disabled_faces": [int(x) for x in (disabled_faces or []) if isinstance(x, (int, float))],
        })
        disabled_faces = confirm.wait_for_confirm(node_id, disabled_faces)
    info["disabled_faces"] = [int(x) for x in (disabled_faces or []) if isinstance(x, (int, float))]

    disabled_set = set(info["disabled_faces"])
    active_faces = [f for f in faces if int(f.get("index", -1)) not in disabled_set]
    if not active_faces:
        _before_after_thumbs(images, images, faces)
        info["report"] = "⚠️ %s —— 所有人脸已被手动跳过，帧序列原样透传" % det.get("note", "")
        preview.stage(node_id, "已跳过")
        return images, info

    active_frame_masks = det.get("frame_masks")
    if len(active_faces) < len(faces) and all(f.get("mask_low") is not None for f in active_faces):
        H, W = int(images.shape[1]), int(images.shape[2])
        union_low = torch.zeros_like(active_faces[0]["mask_low"], dtype=torch.bool)
        for f in active_faces:
            union_low |= f["mask_low"]
        active_frame_masks = torch.nn.functional.interpolate(
            union_low.float()[:, None], size=(H, W), mode="nearest-exact")[:, 0]
        log.append("手动跳过 %d 张脸，本次仅修复 %d 张脸" % (len(faces) - len(active_faces), len(active_faces)))

    try:
        out, rinfo = render.execute(
            images, active_faces, model, clean_positive, vae,
            crop_mode=crop_mode, crop_scale=crop_scale, megapixels=megapixels,
            steps=steps, denoise=denoise, feather=feather, log=log,
            node_id=node_id, seg_sec=seg_sec,
            crop_padding=crop_padding, crop_long_edge=crop_long_edge,
            frame_masks=active_frame_masks, redraw_scope=redraw_scope,
            shots=det.get("shots"))
        ok = True
    except Exception as e:
        import traceback
        traceback.print_exc()
        why = str(e).splitlines()[0][:110]
        first = (info.get("log") or [""])[0]
        # 失败必须继续显性报错，但保持一行：前端按「｜」拆行，这里用「·」连接。
        info["report"] = "⚠️ %s；精修失败已回退（%s%s）" % (
            det.get("note", ""), why, ("·" + first) if first else "")
        info["detail"] = "｜".join(x for x in (info.get("log") or []) if x)
        out, ok = images, False
        preview.stage(node_id, "已回退原片")

    # 失败也要出对比图：左右都等于原帧，面板看得出「没变化」而不是「没出图」
    _before_after_thumbs(images, out, faces)
    if not ok:
        return images, info

    if av_latent is not None:
        try:
            info["av_latent"] = _repack_av_latent(out, av_latent, vae, node_id=node_id, log=log)
        except Exception as e:
            log.append("⚠️ 重编码 AV 潜空间失败，已透传原潜空间：%s" % str(e)[:100])
            info["av_latent"] = av_latent

    mode_zh = {"auto": "智能自动", "combined": "静止大框",
               "tracked": "恒尺寸跟随", "zoomed": "变焦跟随"}.get(crop_mode, crop_mode)
    # [面板只留一行] 用户要求：底部只出现「✅ 已用 SAM3.1 记忆追踪…；N 张脸」这一条
    # 结论。前端把报告按「｜」拆成多行全文直显（js/banzhang_facefix.js showReport），
    # 所以参数明细/规划简报/逐行日志一律不进 report，改存 info["detail"]，
    # 由节点写进工程 JSON 的 last_detail：排查时从「工程JSON」输出口或存档里取。
    info["report"] = "✅ %s；%d 个修复目标" % (det.get("note", ""), len(faces))
    detail = ["%s、包边 %.2f、放大 %.2fMP、%d 步、降噪 %.2f、阈值 %.2f、羽化 %d、"
              "引擎 %s" % (mode_zh, float(crop_scale), float(megapixels),
                           int(steps), float(denoise), float(sam3_threshold),
                           int(feather), _ENGINE_STAMP)]
    if stripped:
        detail.append("剥掉 %d 个主画布条件" % stripped)
    if float(denoise) >= 0.5:
        detail.append("⚠️降噪≥0.5 高频伪影风险增大")
    if rinfo.get("plan_report"):
        detail.append(rinfo["plan_report"])
    detail.extend(x for x in log if x)
    # 收尾把每个人的「修复后」小视频推上去：格子右半换成成片循环，
    # 不用接预览节点、也不用打开输出文件就能左右对着看同一张脸。
    n_af = preview.faces(node_id, out, faces, kind="after", fps=fps)
    if n_af:
        detail.append("已推 %d 路修复后小视频" % n_af)
    info["detail"] = "｜".join(detail)
    preview.stage(node_id, "完成")
    return out, info
