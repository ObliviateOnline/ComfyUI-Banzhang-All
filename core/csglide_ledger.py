# -*- coding: utf-8 -*-
"""H3 帧账单一计算的纯函数模块（内部地基，不是节点，也不注册 ComfyUI）。

常量来源：banzhang_producer.py:43-46 / csglide_cast.py:267-323 / AGENTS.md。
当前只被 csglide_ticket 使用；后续 film_summary / 装配侧统一 import 这里，
消灭「导演台 124 / 中枢 360-379 / 合并节点 widget 帧率」三套口径。
"""
from __future__ import annotations

from dataclasses import dataclass

FPS = 24
FIRST_CLIP_LENGTH = 360
NEXT_CLIP_LENGTH = 379
CONT_HEAD_FRAMES = 22
FRAME_GRID = 17
FRAME_BASE = 5
MIN_FRAMES = 5


class LedgerError(ValueError):
    """帧账非法。"""


def align_frame_count(n):
    """向上吸附到 H3 合法格点 17k+5（与 csglide_cast.py:309 同口径）。"""
    n = max(MIN_FRAMES, int(n))
    while n % FRAME_GRID != FRAME_BASE:
        n += 1
    return n


def video_latent_t(frame_count):
    if frame_count <= MIN_FRAMES:
        return 2
    return ((frame_count - FRAME_BASE) // FRAME_GRID) * 5 + 2


AUDIO_LATENT_FPS = 40   # 音频潜空间格率：1 格 = 800 样本 @32kHz = 25ms


def audio_latent_t(frame_count):
    """画面帧数 → 音频潜空间格数（**单段**口径，与存量档案逐值一致）。

    比例是常量 40/24 = 5/3，与画布宽高无关。不要再用「音频总格数 / 画面总帧数」
    反推比例：那个总格数本身就是本函数取整出来的，反推等于拿被污染的值当尺子，
    误差会二次传播（banzhang_h3_pin.pin_extent_T 20261123 前就是这么算的）。

    5/3 不是整数，单段边界必然有 ±1/3 格量化差 —— 这个差**不允许跨段累积**，
    多段拼接 / 裁头尾一律走 audio_span()。
    """
    return int(round(int(frame_count) * AUDIO_LATENT_FPS / float(FPS)))


def audio_span(from_frames, to_frames):
    """画面区间 [from, to) 对应的音频格数 —— 拼接与裁头尾的唯一换算口。

    每段各自取整再相加会漂移：8 段 ×107 帧 = 1424 格，精确值 1426.67，按累积
    帧数取整应是 1427 —— 差 2.67 格 = 66.7ms。表现就是接缝一个脉冲 + 越往后
    音画越不同步。先累积再取整，误差不跨段传递：总长永远对齐，单段边界最多差 1 格。
    """
    return max(0, audio_latent_t(to_frames) - audio_latent_t(from_frames))


@dataclass(frozen=True)
class FrameSpec:
    """一段的帧账：gross = 模型实际生成，net = 进整片的净长。"""
    gross_frames: int
    trim_head: int = 0
    trim_tail: int = 0
    fps: int = FPS

    def __post_init__(self):
        errs = []
        if int(self.fps) <= 0:
            errs.append("帧率必须为正")
        g = int(self.gross_frames)
        if g < MIN_FRAMES or align_frame_count(g) != g:
            errs.append("总帧数 %d 不在 %dk+%d 格点上" % (g, FRAME_GRID, FRAME_BASE))
        th, tt = int(self.trim_head), int(self.trim_tail)
        if th < 0 or tt < 0 or th + tt >= g:
            errs.append("剪头 / 剪尾越界")
        if errs:
            raise LedgerError("帧账非法：" + "；".join(errs))

    @property
    def net_frames(self):
        return int(self.gross_frames) - int(self.trim_head) - int(self.trim_tail)

    @property
    def seconds(self):
        return self.gross_frames / float(self.fps)

    @property
    def latent_t(self):
        return video_latent_t(int(self.gross_frames))


def frame_spec_for(length, is_first=False, overlap=CONT_HEAD_FRAMES):
    """按段序算帧账。首段不剪承接头；续段剪掉 overlap 帧重叠。"""
    gross = align_frame_count(length)
    if is_first or int(overlap) <= 0:
        trim = 0
    else:
        trim = min(int(overlap), gross - 1)
    return FrameSpec(gross, trim, 0, FPS)


def drift_prefix_steps(trim_head):
    """漂移控制 prefix_steps = video_latent_t(承接头帧数)。

    banzhang_h3_drift.py 注释里的对照表 5→2 / 22→7 / 39→12 / 56→17
    正好就是这个函数，说明 prefix_steps 是帧账派生值、不是独立参数。
    """
    n = int(trim_head or 0)
    return 0 if n <= 0 else video_latent_t(n)
