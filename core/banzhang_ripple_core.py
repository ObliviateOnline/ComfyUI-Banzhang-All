# -*- coding: utf-8 -*-
"""涟漪编辑：帧网格、画面几何、时间轴视图、资源护栏的共用规则。

前后端各有一份同规则实现：本文件供后端使用，js/banzhang_ripple_timeline.mjs 供面板使用。
改任何一条规则必须两边同改 —— 现在由两道闸立着，不再靠「记得两边同改」这种注释：
  · tests/py/_selftest_ripple.py：用 node 把 .mjs 的真函数拉起来，与本文件逐条对撞
    （帧数/几何/视图/吸附/缩略图档位/波形桶），漂了就 FAIL；
  · tests/js/_selftest_ripple_render.mjs：在假 DOM 里真跑面板的 draw()/mouse()，
    专抓「语法没错、跑起来就崩」和「错误不上屏」（上一轮 drawWave 引用未定义的
    step 就是这么漏掉的，node --check 与纯函数闸都抓不到它）。
"""

from __future__ import annotations

import json
import math

FPS = 24
CANVAS_MULTIPLE = 32
H3_MIN_FRAMES = 5      # H3 一个音视频块至少 5 帧（17n+5 的下限）
DEFAULT_DURATION = 107 / FPS
DEFAULT_MEGAPIXELS = 0.25

# 原生 MiniMax H3 最长按 3600 帧算，3592 是能整除到 17n+5 格点的最后一档。
# duration 控件的上限、前端视图夹紧（clampView）都用它，两边必须同值（自测里对撞）。
MAX_TOTAL_FRAMES = 3592
MAX_DURATION_SECONDS = MAX_TOTAL_FRAMES / FPS

# 面板上「片段时长」的预设档位（秒）；其余靠数字框手填，一律吸附 17n+5。
DURATION_PRESETS = (1, 2, 3, 5, 8, 10, 15, 20, 30, 45, 60, 90)

# ---- 时间轴缩略图 / 波形条 ----
# 缩略图按整条源片均匀取样（与选区无关），所以一次生成、拖动窗口时零开销。
THUMB_TILE_W = 128
THUMB_TILE_H = 72
THUMB_MIN = 6          # 少于这个张数轨道上铺不满
THUMB_MAX = 64         # 再多就是白花钱：轨道宽度用不到
THUMB_DEFAULT = 24
THUMB_TILE_PX = 56       # 屏幕上每 56px 摆一格（前端算 on_screen 格数的基准）
# 请求格数只准落在这几档：不量化的话节点宽度每变 1px 就换一档、雪碧图整条重解码
# （实测 64 格冷启动 6.5 秒）。量化后同样的缩放档复用同一张图。
THUMB_LADDER = (6, 8, 12, 16, 24, 32, 48, 64)
WAVE_BUCKETS = 2000    # 波形峰值桶数：按 2000 存，前端按像素宽再降采样

# ---- 资源提示 ----
# 窗口张量是 float32 [N,H,W,3]，帧数与画布较大时内存占用偏高；
# 不再做硬性拦截，超过软阈值仅返回一行中文提醒，仍正常放行。
BYTES_PER_PIXEL = 12   # float32 三通道 = 3 × 4 字节/像素
WINDOW_SOFT_BYTES = 2_000_000_000   # 超过只提醒，仍可跑
WINDOW_HARD_BYTES = None            # 不设硬上限

# 默认生成指令：纯文字描述想要的内容即可。
DEFAULT_PROMPT = "按参考帧的画面与提示词生成一段连贯的视频。"
RESIZE_METHODS = ("lanczos", "bicubic", "bilinear", "nearest-exact", "area")


def snap_frames(n: int) -> int:
    """把任意帧数吸到 H3 的 17n+5 格点（就近），下限 5 帧。"""
    frames = int(n)
    if frames < 5:
        return 5
    return 5 + 17 * ((frames - 5 + 8) // 17)


def duration_frames(duration: float) -> int:
    if not math.isfinite(float(duration)) or duration <= 0:
        raise ValueError("剪辑时长必须是有限的正数（秒）。")
    return max(5, 5 + 17 * math.floor((duration * FPS - 5) / 17 + 0.5))


def frames_to_seconds(frames: int) -> float:
    return int(frames) / FPS


def window_bytes(length: int, width: int, height: int) -> int:
    """这段窗口进内存要占多少字节（float32 RGB，即 [N,H,W,3] × 4 字节）。"""
    return max(0, int(length)) * max(0, int(width)) * max(0, int(height)) * BYTES_PER_PIXEL


def guard_memory(length: int, width: int, height: int) -> str:
    """不设硬上限；超软阈值返回一行中文提示，未超返回空串。"""
    size = window_bytes(length, width, height)
    if size > WINDOW_SOFT_BYTES:
        return "这段窗口约 %.1f GB（%d 帧，%d×%d），解码偏慢属正常；想省内存可缩短时长或降 MP。" % (
            size / 1e9, length, width, height)
    return ""


def normalized_crop(crop="") -> list[float]:
    if crop is None or crop == "":
        return [0.0, 0.0, 1.0, 1.0]
    values = json.loads(crop) if isinstance(crop, str) else crop
    if not isinstance(values, (list, tuple)) or len(values) != 4:
        raise ValueError("裁剪框必须是 [x, y, 宽, 高] 四个归一化坐标。")
    x, y, w, h = map(float, values)
    if not all(math.isfinite(v) for v in (x, y, w, h)) or w <= 0 or h <= 0:
        raise ValueError("裁剪框坐标必须是有限数，且宽高为正。")
    x, y = max(0.0, min(1.0, x)), max(0.0, min(1.0, y))
    w, h = min(w, 1.0 - x), min(h, 1.0 - y)
    if w <= 0 or h <= 0:
        raise ValueError("裁剪框必须与原画面有重叠区域。")
    return [round(v, 8) for v in (x, y, w, h)]


def geometry(width: int, height: int, megapixels=DEFAULT_MEGAPIXELS, crop="", allow_upscale=False,
             resize_method="lanczos", output_width=0, output_height=0) -> dict:
    """源裁剪区、可见内容区、补齐到 32 倍数的模型画布，三者分开记。"""
    if width < 1 or height < 1:
        raise ValueError("视频尺寸必须为正数。")
    if resize_method not in RESIZE_METHODS:
        raise ValueError(f"未知的缩放算法：{resize_method}")
    mp = float(megapixels)
    if not math.isfinite(mp) or mp <= 0 or output_width < 0 or output_height < 0:
        raise ValueError("百万像素必须为正；适配宽高必须同时为 0 或同时为正。")
    if bool(output_width) != bool(output_height):
        raise ValueError("适配宽与适配高必须同时填写，或同时留 0。")
    selected_crop = normalized_crop(crop)
    x, y, w, h = selected_crop
    left = min(width - 1, math.floor(x * width + 0.5))
    top = min(height - 1, math.floor(y * height + 0.5))
    right = min(width, max(left + 1, math.floor((x + w) * width + 0.5)))
    bottom = min(height, max(top + 1, math.floor((y + h) * height + 0.5)))
    sw, sh = right - left, bottom - top
    scale = math.sqrt(mp * 1_000_000 / (sw * sh)) if mp else 1.0
    if output_width and output_height:
        scale = min(output_width / sw, output_height / sh)
    if not allow_upscale:
        scale = min(1.0, scale)
    cw, ch = max(2, 2 * math.floor(sw * scale / 2)), max(2, 2 * math.floor(sh * scale / 2))
    canvas_w, canvas_h = math.ceil(cw / 32) * 32, math.ceil(ch / 32) * 32
    return {"crop": selected_crop, "source_rect": [left, top, sw, sh],
            "width": canvas_w, "height": canvas_h,
            "content_rect": [(canvas_w - cw) // 2, (canvas_h - ch) // 2, cw, ch],
            "resize_method": resize_method}


def grid_frame_count(duration: float, fps: float = FPS) -> int:
    """与 FFmpeg 的 fps 滤镜同一取整口径，避免预览和实际抽帧差一帧。"""
    return max(0, math.floor(duration * fps + 0.5))


def fit_window(available: int, window_start: int, length: int) -> tuple[int, int, list[str]]:
    """窗口能放就保持长度，放不下就从片尾往前挪；绝不补帧或循环帧。"""
    notes = []
    if available < 5:
        raise ValueError(f"视频按 24 fps 只有 {available} 帧，H3 至少需要 5 帧。")
    if length > available:
        shorter = 17 * ((available - 5) // 17) + 5
        notes.append(f"视频短于 {length} 帧，已改用 {shorter} 帧。")
        length = shorter
    start = min(max(0, int(window_start)), available - length)
    if start != window_start:
        notes.append(f"窗口已移到第 {start} 帧，以便完整放下。")
    return start, length, notes


# ---- 时间轴视图（缩放 / 平移）----

MIN_VIEW_FRAMES = 12      # 放大上限：一屏少于 12 帧就没法看格点了
MIN_PX_PER_FRAME = 0.0    # 0 = 全片铺满（缩小的下限就是整条源片）


def clamp_view(available: int, view_start: float, view_frames: float) -> tuple[float, float]:
    """把可见帧区间夹回 [0, available]，并保证最少帧数与整帧对齐。

    返回 (view_start, view_frames)。view_frames 直接取可见帧数（浮点无所谓，
    前端按它做像素映射；真值边界由前端再取整）。
    """
    available = max(1, int(available))
    span = min(max(float(view_frames), float(min(MIN_VIEW_FRAMES, available))), float(available))
    start = min(max(float(view_start), 0.0), float(available - span))
    return round(start, 6), round(span, 6)


def view_for_zoom(available: int, view_start: float, view_frames: float, anchor_frame: float,
                  new_frames: float) -> tuple[float, float]:
    """以 anchor_frame 为不动点缩放：它在旧视图里的相对位置，缩放后保持不变。

    不这么做的话，滚轮每格都会把视野甩到别处，用户根本没法连续放大到某一秒。
    先把传入视图夹紧再算 —— 调用方给什么脏值都不影响结果（前后端必须同序，
    否则自测在随机用例上就会对不上，这条闸已经抓到过一次）。
    """
    old_start, old_span = clamp_view(available, view_start, view_frames)
    anchor = min(max(float(anchor_frame), old_start), old_start + old_span)
    ratio = (anchor - old_start) / max(1.0, old_span)
    return clamp_view(available, anchor - ratio * max(1.0, float(new_frames)), new_frames)


def frame_at_pixel(available: int, view_start: float, view_frames: float, left: float, width: float,
                   pixel: float) -> float:
    """像素 → 帧（视图内线性映射）。与前端 makeLayout 同一条公式。"""
    span = max(1.0, float(view_frames))
    w = max(1.0, float(width))
    return float(view_start) + ((float(pixel) - float(left)) / w) * span


def pixel_at_frame(available: int, view_start: float, view_frames: float, left: float, width: float,
                   frame: float) -> float:
    """帧 → 像素，与 frame_at_pixel 严格互逆。"""
    span = max(1.0, float(view_frames))
    return float(left) + (float(frame) - float(view_start)) / span * max(1.0, float(width))


def thumb_frames(available: int, count: int = THUMB_DEFAULT) -> list[int]:
    """整条源片均匀取 count 个 24fps 网格帧号（含头不含尾的均匀撒点）。"""
    available = max(1, int(available))
    count = max(THUMB_MIN, min(int(count), THUMB_MAX, available))
    if available <= count:
        return list(range(available))
    return [int(math.floor(i * available / count)) for i in range(count)]


def thumb_count_for(available: int, view_start: float, view_frames: float, track_width: float,
                    tile_px: int = THUMB_TILE_PX) -> int:
    """这一档缩放该要几张缩略图：屏幕上每 tile_px 宽要有一格，放大后按比例加密。

    真值只在这里给一份，前端 `thumbCountFor` 是它的镜像（自测逐条对撞）。
    上一轮我把这条公式只写在 JS 里，闸门就抓不到「参数到底发给后端第几档」——
    这次连档位阶梯一起收进规则层，前后端算出来的 count 必须一字不差。
    """
    available = max(1, int(available))
    start, span = clamp_view(available, view_start, view_frames)
    # 用 floor(x+0.5) 而不是 round(x)：Python 的 round 是「四舍六入五成双」，
    # JS 的 Math.round 是「五入」，正好卡在 .5 上时两边会差 1 格（本函数就是这种
    # 会撞 .5 的除法），差 1 格 → count 不同 → 雪碧图整条重解码。
    on_screen = max(2, int(math.floor(max(1.0, float(track_width)) / max(8.0, float(tile_px)) + 0.5)))
    need = int(math.ceil(on_screen * available / max(1.0, float(span))))
    count = max(THUMB_MIN, min(need, THUMB_MAX, available))
    # 档位量化：不量化的话，节点宽度每变 1px 就换一档 count → 雪碧图 digest 变 →
    # 整条重新解码（实测 64 格要 6.5 秒）。量化到阶梯后，微调宽度不触发重做。
    for step in THUMB_LADDER:
        if step >= count:
            return min(step, available)
    return min(THUMB_LADDER[-1], available)


def wave_bands(available: int, view_start: float, view_frames: float, width: float,
               first_time: float, duration: float, count: int, lead: float = 0.0) -> list:
    """每个轨道像素该取哪几个峰值桶：返回**扁平**数组 [i0, i1, i0, i1, ...]，
    长度 = 2 * ceil(width)，第 px 对像素取 bands[2*px] 与 bands[2*px+1]。

    刻意与前端 `waveBands` 保持同一种扁平结构（而不是 tuple 列表），自测才能
    `py == js` 逐值直接比，不用中间再翻译一层 —— 翻译层本身就是会出错的地方。

    桶是按「音频秒」均分的，像素是按「24fps 网格帧」线性映射的，两套刻度必须
    在这里换算一次；前端只准调这条函数，不许在 draw 里自己推（上一轮就是自己推，
    顺手引用了刻度行的 step，波形一到就 ReferenceError，整个时间轴画不出来）。
      - available/view_start/view_frames：轨道显示源片的哪一段
      - width：轨道像素宽（原点left 在线性映射里自相抵消，故不必传）
      - first_time：源片首帧时间（视频流的 pts 起点）
      - duration：音频总秒数（waveform_peaks 返回的 duration）
      - count：峰值桶数
      - lead：音频相对视频的起点差（秒）
    """
    span = max(1.0, float(clamp_view(max(1, int(available)), view_start, view_frames)[1]))
    start = float(clamp_view(max(1, int(available)), view_start, view_frames)[0])
    total = max(1.0, float(duration))
    n = max(1, int(count))
    px_w = max(1.0, float(width))
    bands = []
    for px in range(max(0, int(math.ceil(px_w)))):
        # 像素原点 left 在这条式子里自相抵消（轨道就是 0..width），所以直接按
        # px/width 线性映射；前后端必须用同一条式子，否则波形与刻度会差半个像素级
        # 的漂移 —— 上一轮就是前端自己另推了一份。
        f0 = start + (float(px) / px_w) * span
        f1 = start + (float(px + 1) / px_w) * span
        t0 = float(lead) + float(first_time) + f0 / FPS
        t1 = float(lead) + float(first_time) + f1 / FPS
        if t1 <= t0:
            t1 = t0 + 1.0 / FPS
        i0 = min(max(0, int(math.floor(t0 / total * n))), n - 1)
        i1 = min(max(i0 + 1, int(math.ceil(t1 / total * n))), n)
        bands.extend((i0, i1))
    return bands
