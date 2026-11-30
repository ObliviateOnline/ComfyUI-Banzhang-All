# -*- coding: utf-8 -*-
"""🎬 H3 涟漪 · 时间轴选段：从视频里选一段，按生成画布输出视频 / 画面 / 音频，供生成与保存链路使用。"""

from __future__ import annotations

import asyncio

import av
from aiohttp import web
from server import PromptServer

from ..core import banzhang_ripple_core as rc
from ..core import banzhang_ripple_state as st
from ..core import banzhang_ripple_video as vd


class BZ_RippleClip:
    CATEGORY = st.CATEGORY
    FUNCTION = "select"
    RETURN_TYPES = ("VIDEO", "IMAGE", "AUDIO", "IMAGE", "IMAGE", "FLOAT", "FLOAT", "INT")
    RETURN_NAMES = ("🎬 视频", "🖼️ 画面", "🎵 音频", "🖼️ 首帧", "🖼️ 尾帧",
                    "🎞️ 帧率", "⏱️ 时长", "🔢 总帧数")
    OUTPUT_TOOLTIPS = (
        "选中片段的官方 VIDEO（带原声，可直接接「保存视频」）；「应用编辑」「输出成片」也接这里。",
        "窗口原始画面，已按生成尺寸准备好。",
        "这段窗口的音频；源片无音轨时为空。",
        "选区的第一帧（内容区，无补边）。",
        "选区的最后一帧——时间轴手动设置那段的末尾，不是整部源片的最后一帧。",
        "输出视频的帧率：涟漪链路固定按 24fps 出片。",
        "这段选区的实际时长（秒）；源片不足或网格对齐时会自动缩短。",
        "这段选区的总帧数（已对齐 17n+5 帧网格，含补齐帧）。",
    )
    DESCRIPTION = (
        "选一段视频，在时间轴上拖动蓝色窗口决定要生成的范围；时间轴带缩略图与声音波形，"
        "Ctrl+滚轮缩放、拖底部游标平移，Shift+方向键也能挪窗口。"
        "点击预览画面即可播放 / 暂停选区（带原声，音画同步）。"
        "输出口是这段选区的官方 VIDEO：可直连「保存视频」，或接「应用编辑」组成 H3 生成条件。"
        "另有首帧 / 尾帧两个图像口，取的都是选区窗口的头尾。"
        "「原片裁剪」选手动裁剪后，预览画面上会出现可拖动的裁剪框。"
    )

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "video": (vd.list_videos(), {"video_upload": True,
                          "tooltip": "放在 ComfyUI/input 里的视频，可在节点上直接上传。"}),
                "duration": ("FLOAT", {"default": rc.DEFAULT_DURATION, "min": 0.0,
                                       "max": round(rc.MAX_DURATION_SECONDS, 2), "step": 0.01,
                                       "tooltip": "时间轴选区长度。0 表示全片。"
                                                  "这里是你要的长度；源片尾部放不下时，实际出片会自动缩短，"
                                                  "缩短多少会写在节点上。"}),
                "megapixels": ("FLOAT", {"default": rc.DEFAULT_MEGAPIXELS, "min": 0.001,
                                         "max": 268.435456, "step": 0.01,
                                         "tooltip": "输出画面的百万像素数，默认 0.25。"}),
                "window_start": ("INT", {"default": 0, "min": 0, "max": 10_000_000,
                                 "tooltip": "窗口在 24fps 时间轴上的起始帧，由下方时间轴自动设置。"}),
            },
            "optional": st.framing_inputs(),
            "hidden": {"prompt": "PROMPT", "unique_id": "UNIQUE_ID"},
        }

    @classmethod
    def VALIDATE_INPUTS(cls, video, duration, megapixels, window_start=0, crop="",
                        allow_upscale=False, resize_method="lanczos", output_width=0, output_height=0, **_):
        try:
            vd.video_path(video)
            if duration != 0:
                rc.duration_frames(duration)
            rc.geometry(1920, 1080, megapixels, crop, allow_upscale, resize_method,
                        output_width, output_height)
        except (ValueError, IndexError, TypeError) as error:
            return str(error)
        return True

    @classmethod
    def IS_CHANGED(cls, video, prompt=None, unique_id=None, **kwargs):
        stat = vd.video_path(video).stat()
        connected = cls._connected_outputs(prompt, unique_id)
        return (video, stat.st_size, stat.st_mtime_ns, tuple(sorted(kwargs.items())),
                sorted(connected) if connected is not None else None, cls._shot_frames_only(prompt, unique_id))

    @staticmethod
    def _connected_outputs(prompt, unique_id) -> set[int] | None:
        """扫描当前工作流图，找出本节点实际被下游连线的输出槽位索引；拿不到图时返回 None（全量构建）。"""
        if not isinstance(prompt, dict) or unique_id is None:
            return None
        uid = str(unique_id)
        used: set[int] = set()
        for node in prompt.values():
            if not isinstance(node, dict):
                continue
            inputs = node.get("inputs")
            if not isinstance(inputs, dict):
                continue
            for val in inputs.values():
                if isinstance(val, (list, tuple)) and len(val) == 2 and str(val[0]) == uid:
                    try:
                        used.add(int(val[1]))
                    except (TypeError, ValueError):
                        pass
        return used

    @staticmethod
    def _shot_frames_only(prompt, unique_id):
        if not isinstance(prompt, dict) or unique_id is None:
            return False
        link = [str(unique_id), 1]
        consumers = [node["class_type"] for node in prompt.values()
                     if link in node.get("inputs", {}).values()]
        return bool(consumers) and all(kind == "BanZhang_ShotSlicer" for kind in consumers)

    def select(self, video, duration, megapixels, window_start, crop="", allow_upscale=False,
               resize_method=None, output_width=0, output_height=0, uint8_stream=None,
               prompt=None, unique_id=None):
        path = vd.video_path(video)
        info = vd.probe(path)
        shot_frames_only = self._shot_frames_only(prompt, unique_id)
        whole_clip = duration == 0
        connected = self._connected_outputs(prompt, unique_id)
        need_video = connected is None or 0 in connected
        slicer_owns_alignment = whole_clip and shot_frames_only and not need_video
        if slicer_owns_alignment and info["grid_frames"] >= 5:
            start, frames_n, notes = 0, info["grid_frames"], []
        elif whole_clip:
            end = min(info["grid_frames"], rc.MAX_TOTAL_FRAMES)
            start, frames_n, notes = rc.fit_window(info["grid_frames"], 0, max(5, 5 + 17 * ((end - 5) // 17)))
        else:
            start, frames_n, notes = rc.fit_window(info["grid_frames"], window_start, rc.duration_frames(duration))
        geometry = rc.geometry(info["width"], info["height"], megapixels, crop, allow_upscale,
                               "lanczos" if resize_method is None else resize_method, output_width, output_height)
        if resize_method is None and geometry["content_rect"][2] > geometry["source_rect"][2]:
            geometry["resize_method"] = "bicubic"
        width, height = geometry["width"], geometry["height"]
        need_first = connected is None or 3 in connected
        need_last = connected is None or 4 in connected
        # 只在能确认下游支持时自动输出 uint8，保留旧工作流的显式取值。
        use_u8 = not need_video and (shot_frames_only if uint8_stream is None else uint8_stream)
        if not use_u8 and (warning := rc.guard_memory(frames_n, width, height)):
            notes.append(warning)
        loaded = st.load_window(path, info, start, frames_n, geometry, as_uint8=use_u8, align_tail=not slicer_owns_alignment)
        window, frames_n, audio = loaded["window"], loaded["length"], loaded["audio"]
        notes += loaded.get("notes") or []      # 解码实际比网格少给多少帧，必须让用户看见
        content = vd.trim_content(window, geometry) if (need_video or need_first or need_last) else None
        if need_video:
            ripple = {
                "window": window, "length": frames_n, "width": width, "height": height,
                "fps": rc.FPS, "audio": audio, "window_key": loaded["key"], "geometry": geometry,
                "notes": list(notes),
            }
            clip_video = st.make_ripple_video(content, rc.FPS, audio, ripple)
        else:
            clip_video = None
        if need_first:
            f0 = content[0:1]
            first_frame = f0.float().mul_(1.0 / 255.0) if not f0.is_floating_point() else f0.clone()
        else:
            first_frame = None
        if need_last:
            f1 = content[-1:]
            last_frame = f1.float().mul_(1.0 / 255.0) if not f1.is_floating_point() else f1.clone()
        else:
            last_frame = None
        result = (clip_video, window, audio, first_frame, last_frame,
                  float(rc.FPS), frames_n / rc.FPS, int(frames_n))
        if not notes:
            return result
        return {"ui": {"text": list(notes)}, "result": result}


# 接口必须在模块导入时挂到 routes：ComfyUI 在加载完全部自定义节点之后才把
# routes 装进 app，改成函数延后调用就赶不上这一步（项目里 csglide_adopt.py 同写法）。
# 时间轴面板靠它读源片时长与尺寸，删了面板就只剩转圈。
# 规矩：同一条路径只准挂一个 method（见 _selftest_routes.py）—— 所以缩略图、波形
# 各起一条独立只读路径，不与 /info 复用，也不挂 POST。
# 三条都是阻塞式解码，一律丢线程池：在事件循环里开文件 / 解音频，整个 ComfyUI
# 后端（含正在跑的队列）会一起卡住。

@PromptServer.instance.routes.get("/banzhang/ripple/info")
async def ripple_info(request):
    try:
        path = vd.video_path(request.query.get("video", ""))
    except (OSError, ValueError, av.error.FFmpegError) as error:
        # 没选文件时 video_path 报的是「找不到视频或格式不支持：」—— 冒号后面是空的，
        # 用户看不出「还没选」和「文件坏了」的区别，这里补全成一句中文。
        return web.json_response({"error": str(error) or "还没有选择视频文件。"}, status=404)
    try:
        info = await asyncio.to_thread(vd.probe, path)
    except (OSError, ValueError, av.error.FFmpegError) as error:
        return web.json_response({"error": "读不出这个视频：%s" % (error or type(error).__name__)}, status=500)
    except Exception as error:                       # noqa: BLE001  绝不让前端只看到裸 500
        return web.json_response({"error": "读视频异常：%s：%s" % (type(error).__name__, error)}, status=500)
    # 注意：这里不再顺手算 geometry —— 面板每改一次参数都要重算，走 HTTP 反而慢，
    # 前端那份镜像由 tests/py/_selftest_ripple.py 与后端对撞定值（20261124）。
    return web.json_response(info)


@PromptServer.instance.routes.get("/banzhang/ripple/thumbs")
async def ripple_thumbs(request):
    """整片均匀取样的缩略图横条（PNG 雪碧图）。URL 带素材指纹，可让浏览器长期缓存。"""
    try:
        path = vd.video_path(request.query.get("video", ""))
    except (OSError, ValueError, av.error.FFmpegError) as error:
        return web.json_response({"error": str(error) or "还没有选择视频文件。"}, status=404)
    # 参数一律走 vd.int_arg：裸 int() 遇到 "8.5" / "NaN" / 空串就是 ValueError → 404，
    # 而 404 的 JSON 喂给 <img> 只会触发 onerror，界面变成「永远生成中」。
    count = vd.int_arg(request.query, "count", rc.THUMB_DEFAULT, rc.THUMB_MIN, rc.THUMB_MAX)
    tile_w = vd.int_arg(request.query, "w", rc.THUMB_TILE_W, 16, 512)
    tile_h = vd.int_arg(request.query, "h", rc.THUMB_TILE_H, 9, 512)
    try:
        body = await asyncio.to_thread(vd.thumb_strip, path, count, tile_w, tile_h)
    except (OSError, ValueError, av.error.FFmpegError) as error:
        return web.json_response({"error": "缩略图没做出来：%s" % (error or type(error).__name__)}, status=500)
    except Exception as error:                       # noqa: BLE001
        return web.json_response({"error": "缩略图出图异常：%s：%s" % (type(error).__name__, error)}, status=500)
    return web.Response(body=body, content_type="image/png",
                        headers={"Cache-Control": "public, max-age=31536000, immutable"})


@PromptServer.instance.routes.get("/banzhang/ripple/wave")
async def ripple_wave(request):
    """音轨峰值（0..1，全片归一）。无音轨返回 audio=false，前端整条波形轨隐藏。"""
    try:
        path = vd.video_path(request.query.get("video", ""))
    except (OSError, ValueError, av.error.FFmpegError) as error:
        return web.json_response({"error": str(error) or "还没有选择视频文件。"}, status=404)
    buckets = vd.int_arg(request.query, "buckets", rc.WAVE_BUCKETS, 64, 8000)
    try:
        payload = await asyncio.to_thread(vd.waveform_peaks, path, buckets)
    except (OSError, ValueError, av.error.FFmpegError) as error:
        return web.json_response({"error": "波形没读出来：%s" % (error or type(error).__name__)}, status=500)
    except Exception as error:                       # noqa: BLE001
        return web.json_response({"error": "波形读取异常：%s：%s" % (type(error).__name__, error)}, status=500)
    payload["version"] = vd.version_token(path)
    return web.json_response(payload)


NODE_CLASS_MAPPINGS = {"BZ_RippleClip": BZ_RippleClip}
NODE_DISPLAY_NAME_MAPPINGS = {"BZ_RippleClip": "🎬 班长视频加载器"}
