# -*- coding: utf-8 -*-
"""涟漪编辑：读视频、抽 24fps 网格帧、取音轨、出缩略图条与波形条。

抽帧口径必须和 js/banzhang_ripple_timeline.mjs 的 seekTime 完全一致，
否则时间轴上看到的帧与实际抽帧不是同一张。取样点位（thumb_frames）、格数档位
（thumb_count_for）同样双端各一份，由 tests/py/_selftest_ripple.py 用 node 对撞，
漂了就 FAIL。
"""

from __future__ import annotations

import hashlib
import itertools
import json
import math
import os
import time
from io import BytesIO
from pathlib import Path

import av
import numpy as np
import torch
from PIL import Image

from . import banzhang_ripple_core as rc

VIDEO_EXTENSIONS = {".mp4", ".webm", ".mkv", ".mov", ".avi", ".m4v", ".gif"}
_list_cache: dict = {}
_info_cache: dict = {}
_thumb_cache: dict = {}
_wave_cache: dict = {}
CACHE_KEEP = 60          # 磁盘缓存最多留多少个文件，超了删最旧的
CACHE_DIR_NAME = "banzhang_ripple"


def _input_root() -> Path:
    import folder_paths

    return Path(folder_paths.get_input_directory()).resolve()


def list_videos() -> list[str]:
    """输入目录下的视频相对路径。缓存几秒，避免每次排队都扫盘。"""
    root = str(_input_root())
    now = time.monotonic()
    cached = _list_cache.get(root)
    if cached and now - cached[0] < 3.0:
        return list(cached[1])
    found, pending = [], [("", root)]
    while pending:
        prefix, folder = pending.pop()
        try:
            entries = os.scandir(folder)
        except OSError:
            continue
        with entries as items:
            for entry in items:
                if entry.name.startswith("."):
                    continue
                relative = f"{prefix}{entry.name}"
                if entry.is_dir(follow_symlinks=False):
                    pending.append((f"{relative}/", entry.path))
                elif Path(entry.name).suffix.lower() in VIDEO_EXTENSIONS:
                    found.append(relative)
    found.sort()
    _list_cache[root] = (now, found)
    return found or [""]


def video_path(video: str) -> Path:
    import folder_paths

    root = _input_root()
    path = Path(folder_paths.get_annotated_filepath(video)).resolve()
    if not path.is_relative_to(root):
        raise ValueError("视频必须放在 ComfyUI 的 input 文件夹内。")
    if path.suffix.lower() not in VIDEO_EXTENSIONS or not path.is_file():
        raise ValueError(f"找不到视频或格式不支持：{video}")
    return path


def probe(path: Path) -> dict:
    """时长、旋转后尺寸、原始帧率、首帧时间与 24fps 网格总帧数。"""
    stat = path.stat()
    key = (str(path), stat.st_size, stat.st_mtime_ns)
    if key in _info_cache:
        return dict(_info_cache[key])
    with av.open(str(path)) as container:
        if not container.streams.video:
            raise ValueError("这个文件没有视频流。")
        stream = container.streams.video[0]
        rate = stream.average_rate or stream.guessed_rate
        if not rate:
            raise ValueError("读不到视频帧率。")
        start = (stream.start_time or 0) * stream.time_base
        if stream.duration:
            duration = float(stream.duration * stream.time_base)
        elif container.duration:
            duration = container.duration / av.time_base
        else:
            duration = (stream.frames or 0) / float(rate)
        first = next(container.decode(stream), None)
        width, height, rotation, first_time = stream.width, stream.height, 0, 0.0
        if first is not None:
            width, height, rotation = first.width, first.height, first.rotation
            if first.pts is not None:
                first_time = float(first.pts * first.time_base - start)
        if rotation % 180:
            width, height = height, width
        has_audio = bool(container.streams.audio)
    info = {
        "width": int(width), "height": int(height), "rotation": int(rotation), "fps": float(rate),
        "duration": float(duration), "first_time": first_time,
        # 视频流在容器里的起点（秒）。画波形时要与音频起点相减，否则两条轨不同基准。
        "video_start": float(start),
        "grid_frames": rc.grid_frame_count(max(0.0, duration - first_time)),
        "audio": has_audio,
        # 版本令牌让缩略图缓存随源文件变化自动失效。
        "version": f"{stat.st_size:x}-{stat.st_mtime_ns:x}",
    }
    if len(_info_cache) > 64:
        _info_cache.clear()
    _info_cache[key] = info
    return dict(info)


_SWS_FLAGS = {
    "lanczos": "lanczos",
    "bicubic": "bicubic",
    "bilinear": "bilinear",
    "nearest-exact": "neighbor",
    "area": "area",
}


def _write_padded(dst: np.ndarray, content: np.ndarray, geometry: dict) -> None:
    """把内容区写入预分配的画布槽位，并用边缘像素原地补边（零额外整帧分配）。"""
    left, top, cw, ch = geometry["content_rect"]
    canvas_h, canvas_w = geometry["height"], geometry["width"]
    bottom = top + ch
    right = left + cw
    dst[top:bottom, left:right] = content
    if top > 0:
        dst[:top, left:right] = content[0:1, :]
    if bottom < canvas_h:
        dst[bottom:, left:right] = content[-1:, :]
    if left > 0:
        dst[:, :left] = dst[:, left:left + 1]
    if right < canvas_w:
        dst[:, right:] = dst[:, right - 1:right]


def transform_pixels(pixels: np.ndarray, geometry: dict) -> np.ndarray:
    """先裁剪缩放再补边，窗口帧一次性转换完再进内存，避免逐帧重复算。"""
    x, y, w, h = geometry["source_rect"]
    left, top, cw, ch = geometry["content_rect"]
    cropped = pixels[y:y + h, x:x + w]
    if w == cw and h == ch:
        content = cropped
    else:
        filters = {"lanczos": Image.Resampling.LANCZOS, "bicubic": Image.Resampling.BICUBIC,
                   "bilinear": Image.Resampling.BILINEAR, "nearest-exact": Image.Resampling.NEAREST,
                   "area": Image.Resampling.BOX}
        image = Image.fromarray(np.ascontiguousarray(cropped))
        content = np.asarray(image.resize((cw, ch), filters[geometry["resize_method"]]))
    if left == 0 and top == 0 and cw == geometry["width"] and ch == geometry["height"]:
        return np.ascontiguousarray(content)
    out = np.empty((geometry["height"], geometry["width"], 3), dtype=np.uint8)
    _write_padded(out, content, geometry)
    return out


def trim_content(images: torch.Tensor, geometry: dict | None) -> torch.Tensor:
    x, y, w, h = geometry["content_rect"]
    if x == 0 and y == 0 and w == images.shape[2] and h == images.shape[1]:
        return images
    return images[:, y:y + h, x:x + w]


def decode_grid_window(path: Path, start: int, length: int, geometry=None) -> tuple[np.ndarray, float]:
    """取 24fps 网格的第 start..start+length-1 帧，返回 uint8 [N,H,W,3] 与窗口起始秒。"""
    with av.open(str(path)) as container:
        stream = container.streams.video[0]
        stream.thread_type = "AUTO"
        tb = stream.time_base
        stream_start = (stream.start_time or 0) * tb
        first_pts = None
        for frame in container.decode(stream):
            first_pts = frame.pts
            break
        if first_pts is None:
            raise ValueError("视频没有可解码的帧。")
        seek_seconds = start / rc.FPS - 1.0
        container.seek(0, stream=stream) if seek_seconds <= 0 else container.seek(
            max(0, math.floor((stream_start + seek_seconds) / tb)), stream=stream, backward=True
        )
        graph = None
        use_ff_transform = False
        buf: np.ndarray | None = (
            np.empty((length, geometry["height"], geometry["width"], 3), dtype=np.uint8)
            if geometry is not None else None
        )
        count = 0
        rotation = 0
        for frame in itertools.chain(container.decode(stream), (None,)):
            if frame is not None:
                if frame.pts is None:
                    raise ValueError("视频帧缺少时间戳。")
                rotation = frame.rotation
            if graph is None:
                if frame is None:
                    break
                graph = av.filter.Graph()
                nodes = [
                    graph.add_buffer(width=frame.width, height=frame.height, format=frame.format, time_base=frame.time_base),
                    graph.add("setpts", f"PTS-{first_pts}"),
                    graph.add("fps", f"fps={rc.FPS}:start_time=0:round=near"),
                ]
                # 无旋转且给了 geometry 时，把裁剪与缩放在 YUV 域交给 FFmpeg 多线程 swscale，
                # 避开 Python + PIL 逐帧转换与缩放；有旋转时走后处理分支保证坐标系一致。
                if geometry is not None and not rotation:
                    sx, sy, sw, sh = geometry["source_rect"]
                    _, _, cw, ch = geometry["content_rect"]
                    if sx != 0 or sy != 0 or sw != frame.width or sh != frame.height:
                        nodes.append(graph.add("crop", f"{sw}:{sh}:{sx}:{sy}"))
                    if sw != cw or sh != ch:
                        sws_flag = _SWS_FLAGS.get(geometry["resize_method"], "lanczos")
                        nodes.append(graph.add("scale", f"{cw}:{ch}:flags={sws_flag}"))
                    use_ff_transform = True
                nodes.append(graph.add("buffersink"))
                graph.link_nodes(*nodes)
                graph.configure()
            graph.push(frame)
            while count < length:
                try:
                    out = graph.pull()
                except (av.error.BlockingIOError, av.error.EOFError):
                    break
                index = int(out.pts)
                if index < start:
                    continue
                pixels = out.to_ndarray(format="rgb24")
                if geometry is not None:
                    if use_ff_transform:
                        left, top, cw, ch = geometry["content_rect"]
                        if left == 0 and top == 0 and cw == geometry["width"] and ch == geometry["height"]:
                            buf[count] = pixels
                        else:
                            _write_padded(buf[count], pixels, geometry)
                    else:
                        if rotation:
                            pixels = np.rot90(pixels, rotation // 90)
                        buf[count] = transform_pixels(pixels, geometry)
                else:
                    if rotation:
                        pixels = np.rot90(pixels, rotation // 90)
                    if buf is None:
                        buf = np.empty((length, *pixels.shape), dtype=np.uint8)
                    buf[count] = pixels
                count += 1
            if count >= length:
                break
    if count == 0 or buf is None:
        raise ValueError(f"24fps 网格第 {start} 帧之后没有画面，窗口已越过片尾。")
    window_time = float((first_pts * tb - stream_start)) + start / rc.FPS
    return (buf if count == length else buf[:count]), window_time


def decode_sample_frames(path: Path, indices) -> dict:
    """一遍解码把要的那几个 24fps 网格帧取齐，返回 {网格帧号: uint8 [H,W,3]}。

    为什么不逐格调 decode_grid_window：那条路每格都要重开容器 + 重新 seek + 重建
    滤镜图，实测单格 55~100ms、24 格 3.0 秒、64 格 6.5 秒；而缩略图格数随缩放变，
    用户感受就是「一放大就白等六秒」。网格帧号本来就是升序的，单遍扫描一次到位。

    口径必须与 decode_grid_window 一致（同一个 setpts=PTS-first_pts、同一个
    fps=24:start_time=0:round=near），由 tests/py/_selftest_ripple.py 逐像素对撞。
    这里刻意不改 decode_grid_window —— 出片走的是它，动它就是动生产路径。
    """
    wanted = sorted({int(i) for i in indices if int(i) >= 0})
    if not wanted:
        return {}
    limit = wanted[-1]
    need = set(wanted)
    found: dict[int, np.ndarray] = {}
    with av.open(str(path)) as container:
        stream = container.streams.video[0]
        stream.thread_type = "AUTO"
        first_pts = None
        for frame in container.decode(stream):
            first_pts = frame.pts
            break
        if first_pts is None:
            raise ValueError("视频没有可解码的帧。")
        container.seek(0, stream=stream)
        graph = None
        for frame in container.decode(stream):
            if frame.pts is None:
                raise ValueError("视频帧缺少时间戳。")
            rotation = frame.rotation
            if graph is None:
                graph = av.filter.Graph()
                graph.link_nodes(
                    graph.add_buffer(width=frame.width, height=frame.height, format=frame.format,
                                     time_base=frame.time_base),
                    graph.add("setpts", f"PTS-{first_pts}"),
                    graph.add("fps", f"fps={rc.FPS}:start_time=0:round=near"),
                    graph.add("buffersink"),
                )
                graph.configure()
            graph.push(frame)
            while True:
                try:
                    out = graph.pull()
                except (av.error.BlockingIOError, av.error.EOFError):
                    break
                index = int(out.pts)
                if index > limit:
                    return found
                if index in need:
                    pixels = out.to_ndarray(format="rgb24")
                    if rotation:
                        pixels = np.rot90(pixels, rotation // 90)
                    found[index] = np.ascontiguousarray(pixels)
                    need.discard(index)
                    if not need:
                        return found
    return found


def decode_audio(path: Path, start_seconds: float, duration: float) -> dict | None:
    with av.open(str(path)) as container:
        if not container.streams.audio:
            return None
        stream = container.streams.audio[0]
        rate = stream.codec_context.sample_rate
        channels = stream.codec_context.channels
        stream_start = float((stream.start_time or 0) * stream.time_base)
        first, count = round((start_seconds + stream_start) * rate), round(duration * rate)
        waveform = np.zeros((channels, count), dtype=np.float32)
        resampler = av.AudioResampler(format="fltp", layout=stream.codec_context.layout, rate=rate)
        if start_seconds > 0.5:
            container.seek(int((stream_start + start_seconds - 0.5) / stream.time_base), stream=stream, backward=True)
        for frame in itertools.chain(container.decode(stream), (None,)):
            for samples in resampler.resample(frame):
                if samples.pts is None:
                    continue
                offset = round(samples.pts * samples.time_base * rate) - first
                if offset >= count:
                    return {"waveform": torch.from_numpy(waveform).unsqueeze(0), "sample_rate": rate}
                lo, hi = max(0, offset), min(count, offset + samples.samples)
                if hi > lo:
                    waveform[:, lo:hi] = samples.to_ndarray()[:, lo - offset:hi - offset]
        return {"waveform": torch.from_numpy(waveform).unsqueeze(0), "sample_rate": rate}


def query_geometry(query) -> dict:
    return {"megapixels": float(query.get("megapixels", rc.DEFAULT_MEGAPIXELS)),
            "crop": query.get("crop", ""),
            "allow_upscale": str(query.get("allow_upscale", "false")).lower() in ("1", "true", "yes"),
            "resize_method": query.get("resize_method", "lanczos"),
            "output_width": int(query.get("output_width", 0)), "output_height": int(query.get("output_height", 0))}


# ---------------------------------------------------------------------------
# 面板素材：缩略图横条 + 波形峰值
#
# 两者都只跟「源文件」有关，与当前选区无关 —— 所以一次生成、拖动窗口时零开销。
# 缓存键里带 size+mtime 指纹，换素材自动失效，不需要手动清缓存。
# ---------------------------------------------------------------------------

def int_arg(query, name: str, default: int, low: int, high: int) -> int:
    """把 URL 参数读成一个被夹紧的整数。

    为什么不直接 int()：前端算出来的是像素推出来的格数，出现 "8.5"、"NaN"、空串
    都是可能的；裸 int() 一律 ValueError → 404，而 404 喂给 <img> 只会变成
    「永远转圈」，用户看不到原因。这里按「能救就救、救不了用默认值」处理，
    真正读不出来的（比如根本没有这个参数）交给调用方决定。
    """
    raw = query.get(name)
    if raw is None or str(raw).strip() == "":
        return int(default)
    try:
        value = float(str(raw).strip())
    except (TypeError, ValueError):
        return int(default)
    if not math.isfinite(value):
        return int(default)
    return int(max(low, min(high, round(value))))


def version_token(path: Path) -> str:
    stat = path.stat()
    return "%x-%x" % (stat.st_size, stat.st_mtime_ns)


def _digest(*parts) -> str:
    h = hashlib.sha1()
    for part in parts:
        h.update(str(part).encode("utf-8", "replace"))
        h.update(b"|")
    return h.hexdigest()[:20]


def _cache_root() -> Path:
    import folder_paths

    # 自测走私有目录（BZ_RIPPLE_CACHE_DIR）：上一轮自测直接写进 ComfyUI 公共 temp，
    # 留下十几个合成素材的缩略图/波形，既污染真实缓存，又让「缓存命中」这类断言
    # 在真机上看起来对、其实命中的是测试垃圾。
    override = os.environ.get("BZ_RIPPLE_CACHE_DIR", "").strip()
    if override:
        root = Path(override)
        root.mkdir(parents=True, exist_ok=True)
        return root
    root = Path(folder_paths.get_temp_directory()) / CACHE_DIR_NAME
    root.mkdir(parents=True, exist_ok=True)
    return root


def _prune_cache(root: Path) -> None:
    """缓存目录封顶：留最新 CACHE_KEEP 个，其余删掉（temp 目录不该越长越大）。"""
    try:
        files = [p for p in root.iterdir() if p.is_file()]
    except OSError:
        return
    if len(files) <= CACHE_KEEP:
        return
    files.sort(key=lambda p: p.stat().st_mtime_ns)
    for stale in files[:len(files) - CACHE_KEEP]:
        try:
            stale.unlink()
        except OSError:
            pass


def _remember(cache: dict, key: str, value) -> None:
    """每类素材只留最近一项：面板同一时刻只关心一个文件，缓存多了就是白占内存。"""
    cache.clear()
    cache.update(key=key, value=value)


def thumb_strip(path: Path, count: int = rc.THUMB_DEFAULT, tile_w: int = rc.THUMB_TILE_W,
                tile_h: int = rc.THUMB_TILE_H) -> bytes:
    """整片均匀取样，拼成一张横条 PNG（雪碧图）。前端按同一公式定位第几格。

    尾部取样点常因为解码到片尾拿不到帧而失败 —— 那种格子沿用上一张，
    条带仍然等宽，不会出现「最后几格空白，看着像视频被截了」。
    """
    info = probe(path)
    available = max(1, int(info["grid_frames"]))
    count = max(rc.THUMB_MIN, min(int(count), rc.THUMB_MAX, available))
    tile_w = max(16, min(int(tile_w), 512))
    tile_h = max(9, min(int(tile_h), 512))
    indices = rc.thumb_frames(available, count)
    key = _digest("t", str(path), version_token(path), count, tile_w, tile_h)
    if _thumb_cache.get("key") == key:
        return _thumb_cache["value"]
    file = _cache_root() / ("thumbs_%s.png" % key)
    if file.is_file():
        data = file.read_bytes()
        _remember(_thumb_cache, key, data)
        return data
    strip = Image.new("RGB", (tile_w * len(indices), tile_h), (18, 18, 22))
    try:
        frames = decode_sample_frames(path, indices)
    except (ValueError, OSError, av.error.FFmpegError) as error:
        raise ValueError(f"缩略图取样失败：{error}") from error
    last, painted, missing = None, 0, 0
    for slot, frame in enumerate(indices):
        picked = frames.get(int(frame))
        if picked is not None:
            last = picked
        if last is None:
            missing += 1             # 片头就取不到帧：这格留底色
            continue
        tile = Image.fromarray(last).resize((tile_w, tile_h), Image.Resampling.BILINEAR)
        strip.paste(tile, (slot * tile_w, 0))
        painted += 1
    if not painted:
        # 一格都没画出来还返回一张纯色 PNG，就是「看起来成功、实际全黑」——
        # 前端拿到 200 只会一直转「生成中」，永远不知道原因。如实抛错。
        raise ValueError(f"缩略图一格都没取到（取样点 {len(indices)} 个全部落空），"
                         f"素材可能已损坏或只有音频流：{path.name}")
    buffer = BytesIO()
    strip.save(buffer, format="PNG", optimize=True)
    data = buffer.getvalue()
    try:
        file.write_bytes(data)
        _prune_cache(file.parent)
    except OSError:
        pass                    # 缓存写不进去不影响出图，下次重算就是
    _remember(_thumb_cache, key, data)
    return data


def thumb_meta(path: Path, count: int = rc.THUMB_DEFAULT) -> dict:
    """给前端对表用：这条雪碧图每格对应 24fps 网格的第几帧。"""
    available = max(1, int(probe(path)["grid_frames"]))
    count = max(rc.THUMB_MIN, min(int(count), rc.THUMB_MAX, available))
    return {"count": count, "frames": rc.thumb_frames(available, count), "grid_frames": available}


def waveform_peaks(path: Path, buckets: int = rc.WAVE_BUCKETS) -> dict:
    """音轨峰值（0..1，已按全片最大声归一），供时间轴画波形。

    归一而不是原样输出：手机录的素材峰值常只有 0.1，不拉满的话波形看着就是一条
    直线，用户会以为没声音。无音轨如实返回 audio=False，前端整条轨隐藏。
    """
    info = probe(path)
    buckets = max(64, min(int(buckets), 8000))
    key = _digest("w", str(path), version_token(path), round(float(info["duration"]), 4), buckets)
    if _wave_cache.get("key") == key:
        return dict(_wave_cache["value"])
    file = _cache_root() / ("wave_%s.json" % key)
    if file.is_file():
        try:
            payload = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            payload = None
        if isinstance(payload, dict):
            _remember(_wave_cache, key, payload)
            return dict(payload)
    payload = {"buckets": buckets, "peaks": [], "audio": bool(info.get("audio")),
               "video_duration": float(info["duration"]), "duration": float(info["duration"]),
               # 音频流在容器里的起点（秒）。前端画波形时用 (audio_start - video_start)
               # 补这一截 —— decode_audio 早就在补同一个量（它把 stream_start 加进了
               # 取样偏移），不补的话两条轨不同基准，波形会与缩略图/刻度整体错位。
               "audio_start": 0.0, "video_start": float(info.get("video_start") or 0.0)}
    if info.get("audio"):
        chunks, total = [], 0
        with av.open(str(path)) as container:
            if container.streams.audio:
                stream = container.streams.audio[0]
                payload["audio_start"] = float((stream.start_time or 0) * stream.time_base)
                rate = float(stream.codec_context.sample_rate or 0) or 48000.0
                channels = int(stream.codec_context.channels or 1)
                for frame in container.decode(stream):
                    arr = np.asarray(frame.to_ndarray(), dtype=np.float32)
                    if arr.ndim == 2 and arr.shape[0] == channels:
                        mono = arr.mean(axis=0)
                    elif arr.ndim == 2 and arr.shape[1] == channels:
                        mono = arr.mean(axis=1)
                    else:
                        mono = arr.reshape(-1)
                    chunks.append(np.abs(mono))
                    total += int(mono.size)
        if total and chunks:
            data = np.concatenate(chunks)
            size = max(1, int(math.ceil(total / float(buckets))))
            pad = (-total) % size
            if pad:
                data = np.pad(data, (0, pad))
            peaks = data.reshape(-1, size).max(axis=1)[:buckets]
            top = float(peaks.max()) if peaks.size else 0.0
            if top > 0:
                peaks = peaks / top
            payload["peaks"] = [round(float(v), 4) for v in peaks]
            payload["duration"] = round(total / rate, 4)
    try:
        file.write_text(json.dumps(payload), encoding="utf-8")
        _prune_cache(file.parent)
    except OSError:
        pass
    _remember(_wave_cache, key, payload)
    return dict(payload)
