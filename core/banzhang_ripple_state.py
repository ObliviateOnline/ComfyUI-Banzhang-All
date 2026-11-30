# -*- coding: utf-8 -*-
"""涟漪编辑：三个节点共用的端口约定、控件定义与复用缓存。"""

from __future__ import annotations

import json
import weakref

import torch

from . import banzhang_ripple_core as rc
from . import banzhang_ripple_video as vd

# 「涟漪数据」不再是独立输出口：整包挂进官方 VIDEO 的内部属性，随 🎬 视频口传给
# 应用编辑 / 输出成片。属性名全包唯一，避免与核心 VIDEO 自带字段撞名。
RIPPLE_ATTR = "_banzhang_ripple"
CATEGORY = "👨‍🏫班长/MiniMax H3"


def make_ripple_video(content, fps, audio, ripple: dict):
    """把内容区帧包成官方 VIDEO（与核心 CreateVideo 同构造），挂上涟漪数据后返回。"""
    content = content.detach().cpu()
    if not content.is_contiguous():   # 裁剪出来的窗口帧常是切片视图，编码链路要求连续内存
        content = content.contiguous()
    try:
        from .banzhang_dlss5_fg_media import _video_from_components
        video, _ = _video_from_components(content, fps, audio)
    except Exception as error:
        raise ValueError(f"构造官方 VIDEO 对象失败：{error}") from error
    if video is None:
        raise ValueError("当前 ComfyUI 版本没有 VIDEO 类型，请升级 ComfyUI 后再使用涟漪。")
    setattr(video, RIPPLE_ATTR, ripple)
    return video


def unwrap_ripple(ripple):
    """从 🎬 视频口取回涟漪数据字典；误接普通 VIDEO 时给出中文提示。"""
    data = getattr(ripple, RIPPLE_ATTR, None)
    if not isinstance(data, dict) or "window" not in data or "geometry" not in data:
        raise ValueError("「🎬 视频」口必须接「H3 涟漪 · 时间轴选段」的视频输出口；普通 VIDEO 里没有涟漪数据。")
    return data


def empty_av_latent(width: int, height: int, length: int, audio_vae=None, log=None):
    """涟漪链的空白 AV 底片，返回 (latent, frame_count, 提示行)。

    为什么不直接用官方 _empty_av_latent：它的声音流是 torch.zeros，而零 latent
    经音频 VAE 解码出来**不是静音**，是一段固定低频底噪（听感＝脉冲／铺底），
    还会当条件喂给模型把整条音轨带偏 —— 本包 20261123 已给导演台那条链根治过，
    唯一构造口是 core/csglide_audio_io.silence_audio_latent。这里补上涟漪这条链
    缺的同一个入口（PROJECT.md L10711 挂的「同病未修」就是它）。
    拿不到 audio_vae 时如实打警告并保留 zeros，不假装那是静音。
    """
    import torch
    from comfy_extras.nodes_minimax_h3 import temporal_shape

    frame_count, latent_t, audio_t = temporal_shape(length)
    if frame_count != length:
        raise ValueError(f"窗口长度 {length} 不是合法的 H3 长度（应吸附到 17n+5 帧网格）。")
    try:
        import comfy.model_management
        import comfy.nested_tensor
    except Exception as error:                       # noqa: BLE001
        raise ValueError(f"当前 ComfyUI 版本缺少 H3 音视频潜空间支持：{error}") from error
    device = comfy.model_management.intermediate_device()
    video = torch.zeros([1, 24, latent_t, max(1, height // 16), max(1, width // 16)], device=device)
    audio = torch.zeros([1, 32, 2, audio_t], device=device)
    note = ""
    if audio_vae is None:
        note = ("⚠ 没接「音频 VAE」：声音底片暂用零 latent，解码出来是低频底噪而不是真静音。"
                "把模型的音频 VAE 接到「🔉 音频 VAE」口再跑即为静音。")
    else:
        try:
            from .csglide_audio_io import silence_audio_latent

            silent = silence_audio_latent(audio_vae, log=log)
        except Exception as error:                   # noqa: BLE001
            silent = None
            note = "⚠ 静音编码异常（%s）：声音底片回退零 latent。" % type(error).__name__
        if silent is not None and int(silent.shape[-1]) > 0:
            grid = int(silent.shape[-1])
            # 静音 latent 循环多少格都还是静音，不会像循环旋律那样「又唱一遍」。
            audio = silent.repeat(1, 1, 1, (audio_t + grid - 1) // grid)[..., :audio_t].to(
                device=device, dtype=video.dtype)
        elif not note:
            note = ("⚠ 音频 VAE 不可用或静音编码失败：声音底片回退零 latent（低频底噪）。"
                    "换成本包其它节点同款音频 VAE 再试。")
    return {"samples": comfy.nested_tensor.NestedTensor((video, audio))}, frame_count, note


def framing_inputs() -> dict:
    return {
        "crop": ("STRING", {"default": "", "tooltip": "归一化裁剪框 [x, y, 宽, 高]，留空为整幅画面。"}),
        "allow_upscale": ("BOOLEAN", {"default": False, "tooltip": "允许把裁剪后的画面放大。"}),
        "resize_method": (list(rc.RESIZE_METHODS), {"default": "lanczos", "tooltip": "缩放算法，默认 Lanczos 画质最好。"}),
        "output_width": ("INT", {"default": 0, "min": 0, "max": 16384, "step": 32,
                                 "tooltip": "适配宽度上限，需与高度同时填写；留 0 则按百万像素计算。"}),
        "output_height": ("INT", {"default": 0, "min": 0, "max": 16384, "step": 32,
                                  "tooltip": "适配高度上限，需与宽度同时填写；留 0 则按百万像素计算。"}),
        "uint8_stream": ("BOOLEAN", {"default": False,
                                     "tooltip": "开启后「source_window」直接输出 uint8 帧包（仅占 float32 的 1/4 内存），"
                                                "配合「MoGe 分块法线」与「H3 多角色替换」全链路省 75% 内存。"}),
    }


def _weak(obj):
    try:
        return weakref.ref(obj)
    except TypeError:
        return None


def _same(ref, obj) -> bool:
    return ref is not None and ref() is obj


# 每类缓存只留最近一项；用弱引用持有模型，避免阻止显存释放。
_window_cache: dict = {}
_prompt_cache: dict = {}
_source_cache: dict = {}


def _uint8_to_float32(frames, chunk: int = 64) -> torch.Tensor:
    """分块把 uint8 [N,H,W,3] 转为 float32 [0..1]，避免一次性中间张量峰值。"""
    out = torch.empty(frames.shape, dtype=torch.float32)
    total = int(frames.shape[0])
    for i in range(0, total, chunk):
        end = min(total, i + chunk)
        dst = out[i:end]
        dst.copy_(torch.from_numpy(frames[i:end]))
        dst.mul_(1.0 / 255.0)
    return out


def load_window(path, info: dict, start: int, length: int, geometry: dict, as_uint8: bool = False,
                align_tail: bool = True) -> dict:
    """重跑同一窗口时不重复解码；as_uint8=True 直接返回 uint8 张量（省 75% 内存）；
    否则大窗口仅常驻 uint8、小窗口直接缓存 float32。"""
    stat = path.stat()
    key = (str(path), stat.st_size, stat.st_mtime_ns, start, length, json.dumps(geometry, sort_keys=True), align_tail)
    if _window_cache.get("key") == key:
        cached = _window_cache["value"]
        if as_uint8 and cached.get("frames_u8") is not None:
            return {"window": torch.from_numpy(cached["frames_u8"]), "length": cached["length"],
                    "window_time": cached["window_time"], "audio": cached["audio"],
                    "notes": cached["notes"], "key": key}
        if not as_uint8:
            if cached.get("window") is not None:
                return cached
            win_ref = cached.get("window_ref")
            window = win_ref() if win_ref is not None else None
            if window is None and cached.get("frames_u8") is not None:
                window = _uint8_to_float32(cached["frames_u8"])
                cached["window_ref"] = _weak(window)
            if window is not None:
                return {"window": window, "length": cached["length"], "window_time": cached["window_time"],
                        "audio": cached["audio"], "notes": cached["notes"], "key": key}
    # 解码新窗口前先清掉旧缓存，避免新旧两份大张量叠加内存峰值。
    _window_cache.clear()
    frames, window_time = vd.decode_grid_window(path, start, length, geometry)
    notes = []
    if len(frames) < length:
        shorter = 17 * ((len(frames) - 5) // 17) + 5 if align_tail else len(frames)
        if shorter < 5:
            raise ValueError(f"第 {start} 帧起只解出 {len(frames)} 帧，H3 至少需要 5 帧。")
        notes.append(f"此处只解出 {len(frames)} 帧，已改用 {shorter} 帧。")
        frames, length = frames[:shorter], shorter
    audio = vd.decode_audio(path, window_time, length / rc.FPS) if info.get("audio") else None
    if as_uint8:
        window = torch.from_numpy(frames)
        _window_cache.update(key=key, value={
            "window": None, "window_ref": None, "frames_u8": frames,
            "length": length, "window_time": window_time, "audio": audio, "notes": notes, "key": key,
        })
        return {"window": window, "length": length, "window_time": window_time, "audio": audio,
                "notes": notes, "key": key}
    window = _uint8_to_float32(frames)
    value = {"window": window, "length": length, "window_time": window_time, "audio": audio, "notes": notes,
             "key": key}
    est_bytes = rc.window_bytes(length, geometry["width"], geometry["height"])
    if est_bytes > rc.WINDOW_SOFT_BYTES:
        # 大窗口（>2GB）：只常驻 uint8（1/4 内存），float32 靠弱引用按需复用，用完即释放。
        _window_cache.update(key=key, value={
            "window": None, "window_ref": _weak(window), "frames_u8": frames,
            "length": length, "window_time": window_time, "audio": audio, "notes": notes, "key": key,
        })
    else:
        del frames
        _window_cache.update(key=key, value=value)
    return value


def encode_prompt(clip, prompt: str):
    if _same(_prompt_cache.get("clip"), clip) and _prompt_cache.get("prompt") == prompt:
        return _prompt_cache["value"]
    value = clip.encode_from_tokens_scheduled(clip.tokenize(prompt))
    _prompt_cache.clear()
    _prompt_cache.update(clip=_weak(clip), prompt=prompt, value=value)
    return value


def encode_source(vae, ripple: dict):
    key = ripple.get("window_key")
    if key is not None and _same(_source_cache.get("vae"), vae) and _source_cache.get("key") == key:
        return _source_cache["value"]
    value = vae.encode(ripple["window"][..., :3])
    _source_cache.clear()
    _source_cache.update(vae=_weak(vae), key=key, value=value)
    return value
