# -*- coding: utf-8 -*-
"""✂️ 班长 · 智能分镜切片 & 🎬 班长 · 分镜无缝合并

将长视频严格按镜头边界拆分（复用 🪞 人脸修复台 同款 PySceneDetect / HSV 帧差原理），
对超长单镜头在镜头内部按 H3 17n+5 帧网格细分并保留同镜头重叠帧；
不同镜头之间强制 0 帧硬切隔离，彻底避免跨镜头串脸与爆显存卡死。
"""

from __future__ import annotations

from collections import OrderedDict
import copy
import hashlib
import json
import os
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

import numpy as np
import torch
import torch.nn.functional as F


_SENSITIVITY_MAP = {
    "标准(27)": 27.0,
    "灵敏(20)": 20.0,
    "保守(35)": 35.0,
}

# 切镜检测结果 LRU 缓存：同一视频在第 2~N 段自动续跑时直接复用，跳过重复全片 HSV 计算
_SCENE_CUTS_CACHE: OrderedDict = OrderedDict()
_SCENE_CUTS_CACHE_MAX = 4


def _scene_cache_key(images: torch.Tensor, threshold: float, min_scene_len: int) -> tuple:
    T = int(images.shape[0])
    h = hashlib.sha1()
    h.update(f"{tuple(images.shape)}|{images.dtype}".encode("utf-8"))
    sample_n = min(8, T)
    idxs = sorted({int(round(i * (T - 1) / max(1, sample_n - 1))) for i in range(sample_n)})
    for idx in idxs:
        f = images[idx]
        step_y = max(1, int(f.shape[0]) // 16)
        step_x = max(1, int(f.shape[1]) // 16)
        h.update(f[::step_y, ::step_x, :3].detach().cpu().numpy().tobytes())
    return (h.hexdigest(), round(float(threshold), 3), int(min_scene_len))


def align_h3_frames(n: int) -> int:
    """向上对齐到 MiniMax-H3 帧网格 17n+5（最小 5 帧）。"""
    n = max(1, int(n))
    if n <= 5:
        return 5
    rem = (n - 5) % 17
    return n if rem == 0 else n + (17 - rem)


def floor_h3_frames(n: int) -> int:
    """向下对齐到 MiniMax-H3 帧网格 17n+5（最小 5 帧）。"""
    n = max(5, int(n))
    return 5 + ((n - 5) // 17) * 17


def _downsample_u8(images: torch.Tensor, chunk_size: int = 64) -> np.ndarray:
    """将任意 (T, H, W, C) 的 uint8 或 float32 张量分块缩放到 (T, 90, 160, 3) uint8，防内存暴涨。"""
    T = int(images.shape[0])
    out = np.empty((T, 90, 160, 3), dtype=np.uint8)
    is_float = images.is_floating_point()
    for start in range(0, T, chunk_size):
        end = min(T, start + chunk_size)
        sub = images[start:end, ..., :3].detach().to(device="cpu", dtype=torch.float32, copy=is_float)
        if is_float:
            sub.clamp_(0.0, 1.0).mul_(255.0)
        sub = F.interpolate(sub.permute(0, 3, 1, 2), size=(90, 160), mode="area")
        out[start:end] = sub.permute(0, 2, 3, 1).clamp_(0.0, 255.0).to(torch.uint8).numpy()
    return out


def detect_scene_cuts(images: torch.Tensor, threshold: float = 27.0, min_scene_len: int = 5) -> list[tuple[int, int]]:
    """单帧级精准切镜检测（与 🪞 人脸修复台 _facefix/detection.py 同源）：
    优先 PySceneDetect ContentDetector，无库时自动走 OpenCV HSV 帧差兜底，再无则走 RGB 帧差。
    返回精确覆盖 [0, T) 的单镜头区间列表 [(start, end), ...]。
    """
    T = int(images.shape[0])
    if T <= min_scene_len:
        return [(0, T)]

    ckey = _scene_cache_key(images, threshold, min_scene_len)
    cached = _SCENE_CUTS_CACHE.get(ckey)
    if cached is not None:
        _SCENE_CUTS_CACHE.move_to_end(ckey)
        return list(cached)

    small = _downsample_u8(images)
    cuts: list[int] = []
    used_scenedetect = False

    try:
        from scenedetect.detectors import ContentDetector
        try:
            from ..core.banzhang_stream_util import make_scenedetect_stepper
        except ImportError:
            from core.banzhang_stream_util import make_scenedetect_stepper
        det = ContentDetector(threshold=float(threshold), min_scene_len=int(min_scene_len))
        step = make_scenedetect_stepper(det)
        for i in range(T):
            bgr = small[i][:, :, ::-1]
            res = step(i, bgr)
            if res:
                cuts.extend(res)
        used_scenedetect = True
    except Exception:
        cuts = []
        used_scenedetect = False

    if not used_scenedetect:
        try:
            import cv2
            hsvs = [cv2.cvtColor(small[i], cv2.COLOR_RGB2HSV).astype(np.float32) for i in range(T)]
            last_cut = 0
            for i in range(1, T):
                dh = np.abs(hsvs[i][..., 0] - hsvs[i - 1][..., 0])
                dh = np.minimum(dh, 180.0 - dh) * (255.0 / 90.0)
                ds = np.abs(hsvs[i][..., 1] - hsvs[i - 1][..., 1])
                dv = np.abs(hsvs[i][..., 2] - hsvs[i - 1][..., 2])
                score = float((dh.mean() + ds.mean() + dv.mean()) / 3.0)
                if score >= threshold and (i - last_cut) >= min_scene_len:
                    cuts.append(i)
                    last_cut = i
        except Exception:
            diffs = np.abs(small[1:].astype(np.float32) - small[:-1].astype(np.float32)).mean(axis=(1, 2, 3))
            rgb_thresh = max(10.0, float(threshold) * (18.0 / 27.0))
            last_cut = 0
            for i, d in enumerate(diffs, start=1):
                if float(d) >= rgb_thresh and (i - last_cut) >= min_scene_len:
                    cuts.append(i)
                    last_cut = i

    bounds = [0] + sorted(set(c for c in cuts if 1 <= c < T)) + [T]
    shots = [(bounds[i], bounds[i + 1]) for i in range(len(bounds) - 1) if bounds[i + 1] > bounds[i]]
    _SCENE_CUTS_CACHE[ckey] = shots
    while len(_SCENE_CUTS_CACHE) > _SCENE_CUTS_CACHE_MAX:
        _SCENE_CUTS_CACHE.popitem(last=False)
    return list(shots)


def build_segments(
    shots: list[tuple[int, int]],
    max_seg_frames: int,
    overlap_frames: int,
) -> list[dict]:
    """按「先严切镜头，再细切超长单镜」规则生成分段清单。

    - 跨镜头边界：overlap_prev 强制为 0（精准硬切）
    - 同镜头内超长细分：保留 overlap_frames 重叠帧（余弦羽化融合）
    - 每段输出帧数向上对齐到 H3 17n+5 网格，记录 valid_len 以便合并时精准裁除补齐帧
    """
    max_seg = floor_h3_frames(max(22, int(max_seg_frames)))
    overlap = max(0, min(int(overlap_frames), max_seg // 3))
    segments: list[dict] = []

    for shot_idx, (s_start, s_end) in enumerate(shots, start=1):
        shot_len = s_end - s_start
        if shot_len <= max_seg:
            segments.append({
                "index": len(segments) + 1,
                "shot_index": shot_idx,
                "start": s_start,
                "end": s_end,
                "valid_len": shot_len,
                "aligned_len": align_h3_frames(shot_len),
                "overlap_prev": 0,
                "hard_cut_before": True,
            })
            continue

        # 超长单镜头内部滑窗细分
        cur = s_start
        sub_idx = 0
        while cur < s_end:
            sub_end = min(s_end, cur + max_seg)
            valid_len = sub_end - cur
            ov = 0 if sub_idx == 0 else overlap
            segments.append({
                "index": len(segments) + 1,
                "shot_index": shot_idx,
                "start": cur,
                "end": sub_end,
                "valid_len": valid_len,
                "aligned_len": align_h3_frames(valid_len),
                "overlap_prev": ov,
                "hard_cut_before": (sub_idx == 0),
            })
            if sub_end >= s_end:
                break
            cur = sub_end - overlap
            sub_idx += 1

    return segments


def _video_fingerprint(images: torch.Tensor, shots: list[tuple[int, int]], max_seg_frames: int, overlap: int) -> str:
    h = hashlib.sha1()
    T, H, W = int(images.shape[0]), int(images.shape[1]), int(images.shape[2])
    h.update(f"{T}x{H}x{W}|{shots}|{max_seg_frames}|{overlap}".encode("utf-8"))
    for idx in sorted({0, T // 2, max(0, T - 1)}):
        sample = images[idx, ::max(1, H // 16), ::max(1, W // 16), :3].detach().cpu().numpy()
        h.update(sample.tobytes())
    return h.hexdigest()[:12]


def _slice_audio(audio: dict | None, start_frame: int, end_frame: int, fps: float) -> dict | None:
    if not isinstance(audio, dict) or "waveform" not in audio or "sample_rate" not in audio:
        return None
    wf = audio["waveform"]
    sr = int(audio["sample_rate"])
    if wf is None or sr <= 0:
        return None
    s_samp = max(0, int(round((start_frame / fps) * sr)))
    e_samp = max(s_samp + 1, int(round((end_frame / fps) * sr)))
    total_samp = int(wf.shape[-1])
    if s_samp >= total_samp:
        return {"waveform": wf[..., :1].clone().zero_(), "sample_rate": sr}
    sliced = wf[..., s_samp:min(e_samp, total_samp)].clone()
    return {"waveform": sliced, "sample_rate": sr}


def _pad_to_aligned(frames: torch.Tensor, aligned_len: int) -> torch.Tensor:
    cur_len = int(frames.shape[0])
    if cur_len >= aligned_len:
        return frames[:aligned_len]
    pad_n = aligned_len - cur_len
    tail = frames[-1:].expand(pad_n, -1, -1, -1).clone()
    return torch.cat([frames, tail], dim=0)


def _to_u8_numpy(frames: torch.Tensor) -> np.ndarray:
    t = frames[..., :3].detach().cpu()
    if t.is_floating_point():
        return t.float().clamp(0.0, 1.0).mul_(255.0).round_().to(torch.uint8).numpy()
    return t.to(torch.uint8).numpy()


class BanZhang_ShotSlicer:
    CATEGORY = "👨‍🏫班长/MiniMax H3"
    FUNCTION = "slice_shots"
    RETURN_TYPES = ("IMAGE", "AUDIO", "SHOT_MANIFEST", "INT", "STRING")
    RETURN_NAMES = ("🖼️ 当前段画面", "🎵 当前段音频", "📦 分镜清单", "🔢 总段数", "📋 分镜报告")
    OUTPUT_TOOLTIPS = (
        "当前选定段落的画面（已按 H3 17n+5 帧网格对齐，保持 uint8 帧流省内存）。",
        "当前段落对应的切片音频。",
        "传给「🎬 班长 · 分镜无缝合并」的元数据清单。",
        "拆分后的总段数（可用作批量队列次数）。",
        "每个镜头与分段的起止时间、硬切/重叠明细。",
    )

    @classmethod
    def IS_CHANGED(cls, **kwargs):
        return "readonly-scene-detection"

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "🖼️ 视频画面": ("IMAGE", {"tooltip": "接「🎬 班长视频加载器」的画面输出（支持 uint8 帧流）。"}),
                "✂️ 拆分模式": (["按镜头自动拆分(推荐)", "仅按固定时长拆分"], {"default": "按镜头自动拆分(推荐)"}),
                    "⏱️ 单段上限(秒)": ("FLOAT", {"default": 0.0, "min": 0.0, "max": 30.0, "step": 0.5,
                                               "tooltip": "0 自动（标准 6 秒）。填写秒数可自定义上限，实际段长按 H3 帧网格对齐。"}),
                "🎚️ 切镜灵敏度": (["标准(27)", "灵敏(20)", "保守(35)"], {"default": "标准(27)",
                                                                          "tooltip": "复用人脸修复台同款切镜阈值；切得太碎选保守，漏切选灵敏。"}),
                    "🎞️ 同镜头重叠帧": ("INT", {"default": -1, "min": -1, "max": 33, "step": 1,
                                            "tooltip": "仅在超长单镜头内部细分时生效；不同镜头之间强制 0 帧硬切。"}),
                "🎯 当前段落": ("INT", {"default": 1, "min": 1, "max": 999, "step": 1,
                                        "tooltip": "当前要跑第几段（从 1 开始，逐段递增跑到「🔢 总段数」即自动合并）。"}),
            },
            "optional": {
                "🎵 完整音频": ("AUDIO",),
                "🎞️ 帧率": ("FLOAT", {"default": 24.0, "min": 1.0, "max": 120.0, "step": 0.01}),
                "🏷️ 任务批次名": ("STRING", {"default": "auto",
                                             "tooltip": "填 auto 自动按视频内容生成独立缓存目录；同视频断点续跑请保持一致。"}),
            },
            "hidden": {"unique_id": "UNIQUE_ID"},
        }

    def slice_shots(self, **kwargs):
        images: torch.Tensor = kwargs["🖼️ 视频画面"]
        mode: str = kwargs["✂️ 拆分模式"]
        max_sec: float = float(kwargs["⏱️ 单段上限(秒)"]) or 6.0
        sens_label: str = kwargs["🎚️ 切镜灵敏度"]
        overlap: int = int(kwargs["🎞️ 同镜头重叠帧"])
        cur_seg: int = int(kwargs["🎯 当前段落"])
        audio = kwargs.get("🎵 完整音频")
        fps: float = float(kwargs.get("🎞️ 帧率", 24.0))
        batch_name: str = str(kwargs.get("🏷️ 任务批次名", "auto")).strip()

        T = int(images.shape[0])
        threshold = _SENSITIVITY_MAP.get(sens_label, 27.0)

        if mode == "按镜头自动拆分(推荐)":
            shots = detect_scene_cuts(images, threshold=threshold, min_scene_len=5)
        else:
            shots = [(0, T)]

        max_seg_frames = max(22, int(round(max_sec * fps)))
        if overlap < 0:
            overlap = min(9, floor_h3_frames(max_seg_frames) // 3)
        segments = build_segments(shots, max_seg_frames=max_seg_frames, overlap_frames=overlap)
        total_segs = len(segments)
        job_id = _video_fingerprint(images, shots, max_seg_frames, overlap) if (not batch_name or batch_name == "auto") else batch_name
        cache_dir = os.path.join(tempfile.gettempdir(), "banzhang_shot_cache", job_id)
        os.makedirs(cache_dir, exist_ok=True)

        safe_idx = cur_seg if (1 <= cur_seg <= total_segs) else 1
        if safe_idx > 1 and not any(Path(cache_dir).glob("seg_*.npy")):
            print(f"[智能分镜切片] 检测到全新任务但隐藏段落停留在第 {safe_idx} 段，已自动复位从第 1 段顺序生成。")
            safe_idx = 1
        seg = segments[safe_idx - 1]

        seg_frames = images[seg["start"]:seg["end"]]
        seg_frames = _pad_to_aligned(seg_frames, seg["aligned_len"])
        seg_audio = _slice_audio(audio, seg["start"], seg["end"], fps)

        lines = [
            f"📌 检测到 {len(shots)} 个镜头，共拆分为 {total_segs} 段（当前运行：第 {safe_idx}/{total_segs} 段）",
            f"📁 缓存批次：{job_id}",
        ]
        for s in segments:
            mark = "👉" if s["index"] == safe_idx else "  "
            cut_tag = "硬切新镜头" if s["hard_cut_before"] else f"同镜续接(重叠{s['overlap_prev']}帧)"
            t0, t1 = s["start"] / fps, s["end"] / fps
            lines.append(
                f"{mark} 第{s['index']}段 [镜头{s['shot_index']}] {t0:.2f}s~{t1:.2f}s "
                f"({s['valid_len']}帧→对齐{s['aligned_len']}帧) | {cut_tag}"
            )
        report = "\n".join(lines)

        manifest = {
            "job_id": job_id,
            "cache_dir": cache_dir,
            "total_frames": T,
            "fps": fps,
            "current_index": safe_idx,
            "total_segments": total_segs,
            "segments": segments,
            "slicer_node_id": str(kwargs.get("unique_id")) if kwargs.get("unique_id") is not None else None,
        }
        status = f"第 {safe_idx}/{total_segs} 段 · {seg['valid_len']} 帧 · 全片 {len(shots)} 个镜头"
        return {"ui": {"text": [status]}, "result": (seg_frames, seg_audio, manifest, int(total_segs), report)}


def _enqueue_next_segment(prompt: dict | None, slicer_node_id: str | None, next_idx: int, extra_pnginfo=None) -> bool:
    """将下一段自动提交到 ComfyUI 本地队列，实现点一次运行自动跑完所有分段。"""
    if not isinstance(prompt, dict) or not slicer_node_id or slicer_node_id not in prompt:
        return False
    next_prompt = copy.deepcopy(prompt)
    for node in next_prompt.values():
        node.pop("is_changed", None)
    next_prompt[slicer_node_id]["inputs"]["🎯 当前段落"] = int(next_idx)

    port = 8188
    client_id = ""
    try:
        from server import PromptServer
        inst = getattr(PromptServer, "instance", None)
        if inst is not None:
            port = int(getattr(inst, "port", 8188) or 8188)
            client_id = str(getattr(inst, "client_id", "") or "")
    except Exception:
        pass

    payload = {"prompt": next_prompt}
    if client_id:
        payload["client_id"] = client_id
    if extra_pnginfo:
        payload["extra_data"] = {"extra_pnginfo": extra_pnginfo}

    data = json.dumps(payload).encode("utf-8")
    url = f"http://127.0.0.1:{port}/prompt"

    try:
        req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=10) as resp:
            queued = bool(json.load(resp).get("prompt_id"))
    except (OSError, ValueError) as error:
        print(f"⚠️ [分镜无缝合并] 自动排入第 {next_idx} 段失败：{error}")
        return False
    return queued


def _clear_segments_after_export(prompt, unique_id, segment_files):
    if not isinstance(prompt, dict) or unique_id is None:
        return
    from server import PromptServer

    queue = PromptServer.instance.prompt_queue
    exporters = [node_id for node_id, node in prompt.items()
                 if node["class_type"] == "banzhangVideoCombine"
                 and [str(unique_id), 0] in node["inputs"].values()]
    if not exporters:
        return
    running, _ = queue.get_current_queue_volatile()
    if len(running) != 1 or running[0][2].get(str(unique_id), {}).get("inputs") != prompt[str(unique_id)]["inputs"]:
        return
    prompt_id = running[0][1]
    stamps = {file: file.stat().st_mtime_ns for file in segment_files}

    def wait_for_export():
        deadline = time.monotonic() + 3600
        while time.monotonic() < deadline:
            finished = queue.get_history(prompt_id, map_function=lambda item: item).get(prompt_id)
            if finished:
                if (finished["status"]["status_str"] == "success"
                        and any(finished["outputs"].get(node_id, {}).get("painter_output") for node_id in exporters)):
                    for path, stamp in stamps.items():
                        try:
                            if path.stat().st_mtime_ns == stamp:
                                path.unlink()
                        except FileNotFoundError:
                            pass
                return
            time.sleep(1)

    threading.Thread(target=wait_for_export, daemon=True).start()


def _segment_matches(path, shape):
    try:
        frames = np.load(path, mmap_mode="r", allow_pickle=False)
        return frames.shape == shape and frames.dtype == np.uint8
    except (OSError, ValueError, EOFError):
        return False


def _compact_merge_output(prompt, unique_id):
    if not isinstance(prompt, dict) or unique_id is None:
        return False
    link = [str(unique_id), 0]
    consumers = [(node_id, node) for node_id, node in prompt.items()
                 if link in node["inputs"].values()]
    for node_id, node in consumers:
        if node["class_type"] != "banzhangVideoCombine" or node["inputs"].get("🖼️ 图像") != link:
            return False
        if any([node_id, 0] in downstream["inputs"].values() for downstream in prompt.values()):
            return False
    return bool(consumers)


def _reentry_prefix(path, prompt, slicer_id, frame_shape, max_frames):
    if not path.is_file() or not isinstance(prompt, dict):
        return None
    selection_keys = []
    for node in prompt.values():
        inputs = node["inputs"]
        if node["class_type"] == "BanZhang_H3MultiCharacterSwap" and inputs.get("shot_manifest") == [slicer_id, 2]:
            selection = json.loads(inputs.get("selection") or "{}")
            content = json.dumps(selection, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
            selection_keys.append(hashlib.sha256(content).hexdigest())
    if len(selection_keys) != 1:
        return None
    with np.load(path, allow_pickle=False) as data:
        if data["selection"].item() != selection_keys[0]:
            return None
        frames = data["frames"]
        if frames.dtype == np.uint8 and 0 < len(frames) <= max_frames and frames.shape[1:] == frame_shape:
            return frames
    return None


class BanZhang_ShotMerger:
    CATEGORY = "👨‍🏫班长/MiniMax H3"
    FUNCTION = "merge_shots"
    RETURN_TYPES = ("IMAGE", "AUDIO", "STRING")
    RETURN_NAMES = ("🖼️ 合并画面", "🎵 完整音频", "📋 合并状态")
    OUTPUT_TOOLTIPS = (
        "全部段落齐全后输出完整 IMAGE 帧序列。连接「视频合并」可获得带音频的 VIDEO 对象。",
        "原样透传的完整原音频，直连「🎥 视频合并」。",
        "显示已完成段数、缺失段号或合并完成提示。",
    )

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "🖼️ 当前段成片": ("IMAGE", {"tooltip": "接「🎬 H3 VAE 快速解码」或「🎥 视频合并」的图像透传口。"}),
                "📦 分镜清单": ("SHOT_MANIFEST", {"tooltip": "接「✂️ 班长 · 智能分镜切片」的分镜清单输出。"}),
                "🧹 合并后清理缓存": ("BOOLEAN", {"default": True,
                                                  "tooltip": "最终视频导出成功后清理分段缓存。"}),
            },
            "optional": {
                "🎵 完整音频": ("AUDIO", {"tooltip": "接「🎬 班长视频加载器」的完整原音频，合并后音画零漂移。"}),
                "🔄 自动连跑全部段": ("BOOLEAN", {"default": True,
                                                  "tooltip": "开启后点一次运行会自动依次跑完所有分镜段并合并出片。"}),
            },
            "hidden": {"prompt": "PROMPT", "extra_pnginfo": "EXTRA_PNGINFO", "unique_id": "UNIQUE_ID"},
        }

    def merge_shots(self, **kwargs):
        from comfy_execution.graph import ExecutionBlocker

        cur_frames = kwargs["🖼️ 当前段成片"]
        manifest: dict = kwargs["📦 分镜清单"]
        cleanup: bool = bool(kwargs["🧹 合并后清理缓存"])
        full_audio = kwargs.get("🎵 完整音频")
        auto_queue: bool = bool(kwargs.get("🔄 自动连跑全部段", True))
        prompt = kwargs.get("prompt")
        extra_pnginfo = kwargs.get("extra_pnginfo")

        cache_dir = Path(manifest["cache_dir"])
        cache_dir.mkdir(parents=True, exist_ok=True)
        segments: list[dict] = manifest["segments"]
        cur_idx: int = int(manifest["current_index"])
        total_segs: int = int(manifest["total_segments"])
        seg_meta = segments[cur_idx - 1]

        # 裁掉尾部网格补齐帧并转为 uint8 落盘
        if cur_frames is None:
            raise ValueError(
                "「🖼️ 当前段成片」收到了空画面(None)！请直接连接「🎬 H3 VAE 快速解码」或已更新的「🎥 视频合并」图像透传口。"
            )
        valid_len = int(seg_meta["valid_len"])
        if hasattr(cur_frames, "批次"):
            cur_u8 = np.concatenate(list(cur_frames.批次(valid_len)), axis=0)[:valid_len]
        else:
            cur_u8 = _to_u8_numpy(cur_frames[:valid_len])
        if cur_u8.ndim != 4 or cur_u8.shape[0] != valid_len:
            raise ValueError(f"第 {cur_idx} 段需要 {valid_len} 帧，实际收到 {cur_u8.shape[0]} 帧。")
        paths = [cache_dir / f"seg_{s['index']:04d}.npy" for s in segments]
        prefix_paths = [cache_dir / f"original_prefix_{s['index']:04d}.npz" for s in segments]
        prefix = _reentry_prefix(prefix_paths[cur_idx - 1], prompt, manifest.get("slicer_node_id"),
                                 cur_u8.shape[1:], valid_len)
        if prefix is not None:
            cur_u8 = cur_u8.copy()
            cur_u8[:len(prefix)] = prefix
        del prefix
        with tempfile.NamedTemporaryFile(dir=cache_dir, suffix=".npy", delete=False) as tmp:
            partial = Path(tmp.name)
        try:
            np.save(partial, cur_u8)
            os.replace(partial, paths[cur_idx - 1])
        finally:
            partial.unlink(missing_ok=True)

        # 检查是否所有段均已就绪
        frame_shape = cur_u8.shape[1:]
        missing = [s["index"] for s, path in zip(segments, paths)
                   if not _segment_matches(path, (s["valid_len"], *frame_shape))]
        if missing:
            done_n = total_segs - len(missing)
            next_idx = missing[0]
            queued = False
            if auto_queue:
                queued = _enqueue_next_segment(prompt, manifest.get("slicer_node_id"), next_idx, extra_pnginfo)
            if queued:
                status = (
                    f"⏳ 已缓存第 {cur_idx}/{total_segs} 段（总进度 {done_n}/{total_segs}），"
                    f"已自动排入第 {next_idx} 段继续运行（剩余：{missing}）。"
                )
            else:
                status = (
                    f"⏳ 已缓存第 {cur_idx}/{total_segs} 段（总进度 {done_n}/{total_segs}）。\n"
                    f"👉 下一步：把「✂️ 智能分镜切片」的「🎯 当前段落」设为 {next_idx} 继续运行（待跑：{missing}）。"
                )
            print(f"[分镜无缝合并] {status}")
            return {"ui": {"text": [status]}, "result": (ExecutionBlocker(None), ExecutionBlocker(None), status)}

        # 全部段落已齐：按顺序拼接（跨镜硬切 + 同镜重叠区余弦羽化）
        total_frames = int(manifest["total_frames"])
        merged = np.empty((total_frames, *frame_shape), dtype=np.uint8)
        cursor = 0

        for s, path, prefix_path in zip(segments, paths, prefix_paths):
            arr = np.load(path, mmap_mode="r", allow_pickle=False)
            ov = int(s["overlap_prev"])
            start, end = s["start"], s["end"]
            if start + ov != cursor or end - start != len(arr) or end > total_frames:
                raise ValueError(f"第 {s['index']} 段的帧范围与分镜清单不一致。")
            if ov:
                # 1) 同镜头重叠区通道均值/方差对齐：消除相邻段之间的轻微亮度/色温闪跳
                prev_slice = merged[cursor - ov:cursor].astype(np.float32)
                next_slice = arr[:ov].astype(np.float32)
                prev_mean = prev_slice.mean(axis=(0, 1, 2), keepdims=True)
                next_mean = next_slice.mean(axis=(0, 1, 2), keepdims=True)
                prev_std = prev_slice.std(axis=(0, 1, 2), keepdims=True)
                next_std = next_slice.std(axis=(0, 1, 2), keepdims=True)
                c_scale = np.clip(prev_std / (next_std + 1e-4), 0.92, 1.08)
                c_shift = np.clip(prev_mean - next_mean * c_scale, -18.0, 18.0)
                next_aligned = np.clip(next_slice * c_scale + c_shift, 0.0, 255.0)

                # 2) 短切口微过渡：仅在锚定重合度最高的前段做 3 帧极短余弦微切，
                #    避免在运动镜头里对全部 9 帧重叠区做长跨度 50/50 像素硬叠产生双脚/双帽重影
                if ov >= 5:
                    cut_start = 2
                    fade_len = min(3, ov - cut_start)
                else:
                    cut_start = 0
                    fade_len = ov
                alpha = np.zeros((ov, 1, 1, 1), dtype=np.float32)
                if fade_len > 0:
                    fade = 0.5 - 0.5 * np.cos(np.linspace(0.0, np.pi, fade_len + 2, dtype=np.float32)[1:-1])
                    alpha[cut_start:cut_start + fade_len, 0, 0, 0] = fade
                if cut_start + fade_len < ov:
                    alpha[cut_start + fade_len:, 0, 0, 0] = 1.0
                blended = np.clip(np.rint(prev_slice * (1.0 - alpha) + next_aligned * alpha), 0, 255).astype(np.uint8)
                merged[cursor - ov:cursor] = blended
                prefix = _reentry_prefix(prefix_path, prompt, manifest.get("slicer_node_id"),
                                         frame_shape, s["valid_len"])
                if prefix is not None:
                    count = min(ov, len(prefix))
                    merged[start:start + count] = prefix[:count]
                del prefix

                # 3) 对后段主体前 24 帧平滑衰减色温对齐，自然过渡到后段真实光影
                rest = arr[ov:]
                merged[cursor:end] = rest
                ramp = min(24, len(rest))
                if ramp > 0 and (np.abs(c_shift).max() > 0.5 or np.abs(c_scale - 1.0).max() > 0.005):
                    w = np.linspace(1.0, 0.0, ramp + 1, dtype=np.float32)[:-1][:, None, None, None]
                    eff_scale = 1.0 + (c_scale - 1.0) * w
                    eff_shift = c_shift * w
                    head_f = rest[:ramp].astype(np.float32)
                    merged[cursor:cursor + ramp] = np.clip(np.rint(head_f * eff_scale + eff_shift), 0, 255).astype(np.uint8)
            else:
                merged[cursor:end] = arr[ov:]
            cursor = end
            del arr
        if cursor != total_frames:
            raise ValueError(f"合并后只有 {cursor} 帧，原时间轴应有 {total_frames} 帧。")

        if cleanup:
            _clear_segments_after_export(prompt, kwargs.get("unique_id"),
                                         paths + [path for path in prefix_paths if path.is_file()]
                                         + list(cache_dir.glob("reentry/*/people.npz")))

        status = f"✅ 全部 {total_segs} 段已无缝合并完成（共 {cursor} 帧，跨镜头精准硬切，同镜头重叠区平滑羽化）！"
        images = torch.from_numpy(merged)
        if not _compact_merge_output(prompt, kwargs.get("unique_id")):
            images = images.float().div_(255)
        ui_payload = {"text": [status]}
        if manifest.get("slicer_node_id"):
            ui_payload["reset_slicer"] = [str(manifest["slicer_node_id"])]
        return {"ui": ui_payload, "result": (images, full_audio, status)}


NODE_CLASS_MAPPINGS = {
    "BanZhang_ShotSlicer": BanZhang_ShotSlicer,
    "BanZhang_ShotMerger": BanZhang_ShotMerger,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "BanZhang_ShotSlicer": "✂️ 班长 · 智能分镜切片",
    "BanZhang_ShotMerger": "🎬 班长 · 分镜无缝合并",
}
