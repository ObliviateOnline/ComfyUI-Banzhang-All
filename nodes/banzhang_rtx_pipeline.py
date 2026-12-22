# -*- coding: utf-8 -*-
"""ComfyUI 节点：🔍 RTX 多级精修（单节点三步 GPU 显存直通流水线）

将「去模糊 → 降噪 → 超分放大」等最多 3 步 RTX 处理收口为单个节点：
- 图像输入：默认 10 位高精度，单次上卡，逐帧在 GPU 显存内连续穿过全部启用步骤；
- 视频输入：单次解码 → GPU 显存内逐帧直通多步 RTX 效果器 → NVENC 显卡硬件编码
  （解码/GPU/编码三路并行，零中间压缩，原音轨自动直拷）。
"""
from fractions import Fraction
import gc
from pathlib import Path
import subprocess
import threading
import uuid

import numpy as np
import torch

from ..banzhang_dlss5_fg_engine import as_fps
from ..banzhang_ffmpeg import find_ffmpeg as _find_ffmpeg
from ..banzhang_nvidia_vfx_engine import (
    AUTO_QUALITY,
    NvidiaVFXError,
    QUALITY_LEVELS,
    STAGE_OFF,
    _sample_indices,
    ensure_sdk,
    plan_pipeline_stages,
    super_resolution_pipeline,
    super_resolution_pipeline_stream,
)
from ..core.banzhang_dlss5_fg_media import (
    ChunkedVideoReader,
    StreamEncoder,
    _audio_to_wav,
    audio_source_path,
    build_video,
    resolve_video_path,
    video_from_file,
)
from .banzhang_nvidia_vfx import _vfx_log, _video_fps, run_guarded, 进度回调

CAT_IMAGE = "👨‍🏫班长/图像处理"
STAGE_CHOICES = [STAGE_OFF] + list(QUALITY_LEVELS)

_NVENC_CAPS_CACHE = None


def _detect_nvenc_encoders(ffmpeg_path: str) -> set:
    """探测本机 ffmpeg 可用的 NVENC 硬件编码器集合（结果缓存，仅探测一次）。"""
    global _NVENC_CAPS_CACHE
    if _NVENC_CAPS_CACHE is not None:
        return _NVENC_CAPS_CACHE
    found = set()
    try:
        out = subprocess.check_output(
            [ffmpeg_path, "-hide_banner", "-encoders"],
            text=True, stderr=subprocess.DEVNULL, timeout=10,
        )
        for line in out.splitlines():
            if "h264_nvenc" in line:
                found.add("h264_nvenc")
            if "hevc_nvenc" in line:
                found.add("hevc_nvenc")
    except Exception:
        pass
    _NVENC_CAPS_CACHE = found
    return found


class _GpuStreamEncoder(StreamEncoder):
    """优先使用 H.264 NVENC 硬编，超过 4096（5K/8K）自动切高速 H.264（libx264 veryfast），
    保证全分辨率输出均为浏览器与 ComfyUI 预览 100% 兼容的 H.264，同时保持 memoryview 零拷贝写入。"""

    def __init__(self, width: int, height: int, fps, audio_input=None,
                 source_video=None, n_frames=None) -> None:
        ffmpeg = _find_ffmpeg()
        if not ffmpeg:
            self.codec_label = "PyAV(兜底)"
            super().__init__(width, height, fps, audio_input, source_video, n_frames)
            return

        fps_frac = Fraction(fps)
        # 每秒 1 个关键帧 + 禁用 B 帧重排（无负 DTS），防止 2.8K~5K 高分辨率视频在浏览器预览黑屏或卡死
        gop = str(max(12, min(48, int(round(float(fps_frac) or 24.0)))))
        caps = _detect_nvenc_encoders(ffmpeg)
        # H.264 NVENC 硬件上限 4096x4096；超过 4K 改用高速 libx264（避免 H.265 在浏览器预览黑屏）
        if max(int(width), int(height)) <= 4096 and "h264_nvenc" in caps:
            codec_label = "h264_nvenc(GPU硬编)"
            v_args = [
                "-c:v", "h264_nvenc", "-preset", "p4", "-profile:v", "high",
                "-rc", "vbr", "-cq", "20", "-b:v", "0",
                "-maxrate", "20M", "-bufsize", "40M",
                "-g", gop, "-bf", "0", "-forced-idr", "1",
            ]
        else:
            codec_label = "libx264_veryfast(H.264高速)"
            v_args = [
                "-c:v", "libx264", "-preset", "veryfast", "-profile:v", "high",
                "-crf", "18", "-maxrate", "30M", "-bufsize", "60M",
                "-g", gop, "-bf", "0",
            ]

        self.width = int(width)
        self.height = int(height)
        self.source = None
        self._audio_wav = None
        self._av = None
        self._av_stream = None
        self._av_index = 0
        self.codec_label = codec_label
        from folder_paths import get_temp_directory

        self.path = Path(get_temp_directory()) / f"banzhang_rtxpipe_{uuid.uuid4().hex}.mp4"
        command = [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-f", "rawvideo", "-pix_fmt", "rgb24",
            "-video_size", f"{self.width}x{self.height}",
            "-framerate", f"{fps_frac.numerator}/{fps_frac.denominator}",
            "-i", "-",
        ]
        if audio_input is not None or source_video is not None:
            source = audio_source_path(audio_input, source_video)
            if source:
                self.source = source
                command += ["-i", source, "-map", "0:v:0", "-map", "1:a?", "-c:a", "copy"]
            elif audio_input is not None:
                self._audio_wav = _audio_to_wav(audio_input)
                if self._audio_wav is not None:
                    command += ["-i", str(self._audio_wav), "-map", "0:v:0", "-map", "1:a",
                                "-c:a", "aac", "-af", "apad", "-shortest"]
        command += v_args + ["-pix_fmt", "yuv420p", "-movflags", "+faststart"]
        if n_frames:
            command += ["-frames:v", str(int(n_frames)),
                        "-t", f"{(int(n_frames) + 0.5) / float(fps_frac):.6f}"]
        command += [str(self.path)]
        self._proc = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            bufsize=self.width * self.height * 3 * 2,
        )
        self._errors = []
        self._drain = threading.Thread(target=self._drain_stderr, daemon=True)
        self._drain.start()

    def write(self, rgb) -> None:
        if self._av_stream is not None:
            super().write(rgb)
            return
        frame = np.ascontiguousarray(rgb, dtype=np.uint8)
        if frame.ndim != 3 or frame.shape[0] != self.height or frame.shape[1] != self.width \
                or frame.shape[2] != 3:
            raise RuntimeError(f"编码器收到形状不对的帧 {tuple(frame.shape)}，"
                               f"期望 ({self.height}, {self.width}, 3)")
        try:
            # memoryview 直写管道，省去每帧 50MB 的 frame.tobytes() 内存拷贝
            self._proc.stdin.write(memoryview(frame))
        except (BrokenPipeError, OSError) as exc:
            raise RuntimeError(f"ffmpeg 编码进程中途挂了:\n{self._error_tail()}\n{exc}")


def _need_auto_sample(stages) -> bool:
    for item in stages:
        label = str(item or "").strip()
        if label == AUTO_QUALITY or QUALITY_LEVELS.get(label) == "AUTO":
            return True
    return False


def _open_fast_video_iter(source_path: str):
    """优先用 PyAV（ComfyUI 内置多线程 C 库，零管道拷贝，实测比 Windows ffmpeg 管道快 50+ 倍）
    顺序解码输出 uint8 RGB 帧；不可用时自动返回 None 回退 ChunkedVideoReader。"""
    try:
        import av
        container = av.open(source_path)
        if not container.streams.video:
            container.close()
            return None
        stream = container.streams.video[0]
        stream.thread_type = "AUTO"
        w = int(stream.codec_context.width or stream.width or 0)
        h = int(stream.codec_context.height or stream.height or 0)
        fps = float(stream.average_rate) if stream.average_rate else 24.0
        total = int(stream.frames or 0)
        if total <= 0 and stream.duration and stream.time_base and fps > 0:
            total = int(round(float(stream.duration * stream.time_base) * fps))
        if w <= 0 or h <= 0 or total <= 0:
            container.close()
            return None

        def _gen():
            try:
                for fr in container.decode(video=0):
                    yield fr.to_ndarray(format="rgb24")
            finally:
                try:
                    container.close()
                except Exception:
                    pass

        return w, h, fps, total, _gen()
    except Exception:
        return None


def _sample_video_frames(source_path, frame_iter, total_in):
    """均匀抽最多 5 帧用于智能自动档位分析，返回 (samples, prefetched)。"""
    samples = []
    prefetched = []
    if source_path:
        try:
            import cv2
            cap = cv2.VideoCapture(source_path)
            if cap.isOpened():
                for idx in _sample_indices(total_in, 5):
                    cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
                    ok, bgr = cap.read()
                    if ok and bgr is not None:
                        samples.append(bgr[:, :, ::-1])
                cap.release()
        except Exception:
            samples = []
    if not samples and total_in > 0 and frame_iter is not None:
        for _ in range(min(5, total_in)):
            item = next(frame_iter, None)
            if item is None:
                break
            rgb = item[1] if isinstance(item, tuple) else item
            prefetched.append(rgb.copy())
        samples = prefetched
    return samples, prefetched


class BanZhang_RTX_MultiStagePipeline:
    """单节点 1~3 步 RTX GPU 显存直通流水线（默认：去模糊·极致 → 降噪·极致 → 常规放大·极致）。"""

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "步骤1_处理档位": (STAGE_CHOICES, {
                    "default": "去模糊·极致",
                    "tooltip": "第 1 步执行档位（默认「去模糊·极致」）。"
                               "选「关闭」可跳过本步；去模糊/降噪均在原尺寸下执行。",
                }),
                "步骤2_处理档位": (STAGE_CHOICES, {
                    "default": "降噪·极致",
                    "tooltip": "第 2 步执行档位（默认「降噪·极致」）。"
                               "直接在 GPU 显存中承接第 1 步输出，零中间压缩；选「关闭」跳过。",
                }),
                "步骤3_处理档位": (STAGE_CHOICES, {
                    "default": "常规放大·极致",
                    "tooltip": "第 3 步执行档位（默认「常规放大·极致」）。"
                               "按下方缩放参数输出最终尺寸；若只想原尺寸修复可选「关闭」。",
                }),
                "缩放方式": (["按倍数放大", "指定输出尺寸"], {
                    "default": "按倍数放大",
                    "tooltip": "作用于流水线中启用缩放的放大档位；"
                               "若启用步骤全是去模糊/降噪，则保持原尺寸（对齐到 8 的倍数）。",
                }),
                "放大倍数": ("FLOAT", {
                    "default": 2.0, "min": 1.0, "max": 4.0, "step": 0.01,
                    "tooltip": "仅「按倍数放大」时有效。即使多步选了放大档位，"
                               "也只会按此目标放大一次，避免误操作连乘爆显存。",
                }),
                "输出宽度": ("INT", {
                    "default": 1920, "min": 64, "max": 8192, "step": 8,
                    "tooltip": "仅「指定输出尺寸」时有效，最终输出宽度（对齐到 8 的倍数）。",
                }),
                "输出高度": ("INT", {
                    "default": 1080, "min": 64, "max": 8192, "step": 8,
                    "tooltip": "仅「指定输出尺寸」时有效，最终输出高度（对齐到 8 的倍数）。",
                }),
                "放大强度": ("FLOAT", {
                    "default": 1.0, "min": 0.0, "max": 1.0, "step": 0.01,
                    "tooltip": "作用于放大档位的效果强弱（1.0 拉满）。"
                               "去模糊与降噪档位在 RTX SDK 底层不吃强度参数。",
                }),
            },
            "optional": {
                "图像": ("IMAGE", {
                    "tooltip": "要处理的图片或视频帧批次；与「视频」至少接一个。"
                               "图像入口默认采用 10 位高精度计算并自动按「序列源帧率」封装视频。",
                }),
                "视频": ("VIDEO", {
                    "tooltip": "推荐入口：单次解码 → GPU 显存内连续跑完 1~3 步 → NVENC 显卡硬编，"
                               "避免串联多节点带来的重复有损压缩，原音轨自动直拷。",
                }),
                "序列源帧率": ("INT", {
                    "default": 24, "min": 1, "max": 240, "step": 1,
                    "tooltip": "仅「图像」输入时有效：封装输出视频所使用的帧率。",
                }),
            },
        }

    RETURN_TYPES = ("IMAGE", "VIDEO")
    RETURN_NAMES = ("图像", "视频")
    FUNCTION = "run"
    CATEGORY = CAT_IMAGE

    def run(self, 步骤1_处理档位, 步骤2_处理档位, 步骤3_处理档位,
            缩放方式, 放大倍数, 输出宽度, 输出高度, 放大强度,
            图像=None, 视频=None, 序列源帧率=24):
        if 图像 is None and 视频 is None:
            _vfx_log("多级精修两个输入口本次都是空的 —— 跳过（不报错）。")
            from comfy_execution.graph import ExecutionBlocker
            return ExecutionBlocker(None)

        stages = [步骤1_处理档位, 步骤2_处理档位, 步骤3_处理档位]
        out_image, out_video = None, None

        if 图像 is not None:
            out_image, img_note = run_guarded("多级精修", lambda: super_resolution_pipeline(
                图像, stages, resize_type=缩放方式, scale=放大倍数,
                width=输出宽度, height=输出高度, strength=放大强度,
                encoding="10位(更精细)", progress=进度回调()))
            _vfx_log(img_note)
            if 视频 is None:
                src_fps = as_fps(max(1, int(序列源帧率 or 24)))
                video_obj, vnote = build_video(out_image, src_fps, None, None)
                if video_obj is not None:
                    out_video = video_obj
                _vfx_log(vnote)

        if 视频 is not None:
            if all(str(s or "").strip() in ("", STAGE_OFF) for s in stages):
                _vfx_log("多级精修 3 个步骤均为「关闭」，原视频直接透传（零重编码）。")
                out_video = 视频
            else:
                try:
                    out_video, vid_note, first_frame = run_guarded("多级精修", lambda: self._run_video(
                        视频, stages=stages, resize_type=缩放方式, scale=放大倍数,
                        width=输出宽度, height=输出高度, strength=放大强度,
                        progress=进度回调()))
                    _vfx_log(vid_note)
                    if out_image is None and first_frame is not None:
                        out_image = first_frame
                except NvidiaVFXError as exc:
                    _vfx_log(f"⚠ 当前环境无法运行 RTX 多级精修，已自动跳过并透传原视频保底出片：{exc}")
                    out_video = 视频

        return out_image, out_video

    def _run_video(self, video, *, stages, resize_type, scale, width, height,
                   strength, progress):
        """单次解码 → GPU 显存内逐帧串联 1~3 步 RTX → NVENC 显卡硬编，原音直拷。"""
        encoding = "8位"
        source_path = resolve_video_path(video, log=_vfx_log)
        source_video_for_copy = source_path or video
        fast_dec = _open_fast_video_iter(source_path) if source_path else None
        reader = None
        if fast_dec is None and source_path:
            try:
                reader = ChunkedVideoReader(source_path, log=_vfx_log)
            except Exception as exc:
                _vfx_log(f"分块解码不可用({exc})，回退到内存视频解码")

        def run_stream(frames_iter, total, src_w, src_h, fps, audio, planned, out_w, out_h):
            encoder = _GpuStreamEncoder(out_w, out_h, fps, audio, source_video_for_copy, total)
            captured = []

            def sink(rgb):
                if not captured:
                    captured.append(np.ascontiguousarray(rgb).copy())
                encoder.write(rgb)

            try:
                out_w, out_h, _ = super_resolution_pipeline_stream(
                    frames_iter, total, src_w, src_h, sink, stages,
                    resize_type=resize_type, scale=scale, width=width, height=height,
                    strength=strength, encoding=encoding, progress=progress, planned=planned)
                encoder.close()
            except BaseException:
                encoder.abort()
                raise
            return encoder, out_w, out_h, (captured[0] if captured else None)

        if fast_dec is not None or reader is not None:
            if fast_dec is not None:
                src_w, src_h, raw_fps, total_in, raw_iter = fast_dec
                src_fps = as_fps(raw_fps if raw_fps > 0 else 24)
            else:
                src_fps = as_fps(reader.fps if reader.fps > 0 else 24)
                total_in, src_h, src_w = int(reader.count), int(reader.height), int(reader.width)
                raw_iter = (rgb for _, rgb in reader.iter_frames())
            samples, prefetched = (
                _sample_video_frames(source_path, raw_iter, total_in)
                if _need_auto_sample(stages) else (None, [])
            )
            planned, out_w, out_h, auto_notes = plan_pipeline_stages(
                src_h, src_w, resize_type, scale, width, height, stages, sample_frames=samples
            )
            chain_desc = " → ".join(label for label, _, _, _ in planned)
            _vfx_log(f"多级流式解码 {total_in} 帧 {src_w}x{src_h} → {out_w}x{out_h} "
                     f"@{float(src_fps):g}fps，链路：{chain_desc}")

            def frames():
                for rgb in prefetched:
                    yield rgb
                for rgb in raw_iter:
                    yield rgb

            encoder, out_w, out_h, first = run_stream(
                frames(), total_in, src_w, src_h, src_fps, None, planned, out_w, out_h
            )
            mode = f"全GPU并行流式({encoder.codec_label})"
        else:
            components_getter = getattr(video, "get_components", None)
            if not callable(components_getter):
                raise NvidiaVFXError(
                    "视频输入拿不到可读文件路径，也不是内存 VIDEO 对象，无法处理；"
                    "请改接「加载视频」或上游视频节点的 VIDEO 输出。")
            components = components_getter()
            tensor = components.images
            src_fps = _video_fps(components)
            total_in, src_h, src_w = int(tensor.shape[0]), int(tensor.shape[1]), int(tensor.shape[2])
            audio = components.audio
            samples = (
                [tensor[i] for i in _sample_indices(total_in, 5)]
                if _need_auto_sample(stages) else None
            )
            planned, out_w, out_h, auto_notes = plan_pipeline_stages(
                src_h, src_w, resize_type, scale, width, height, stages, sample_frames=samples
            )
            chain_desc = " → ".join(label for label, _, _, _ in planned)

            def frames():
                for i in range(total_in):
                    f = tensor[i].detach().cpu().mul(255.0).round_().clamp_(0.0, 255.0)
                    yield f.to(torch.uint8).numpy()[..., :3]

            encoder, out_w, out_h, first = run_stream(
                frames(), total_in, src_w, src_h, src_fps, audio, planned, out_w, out_h
            )
            mode = f"流式多级精修({encoder.codec_label})"

        gc.collect()
        out = video_from_file(encoder.path)
        audio_note = "音轨从源视频直拷" if encoder.source else "无音轨"
        auto_suffix = ("（" + "；".join(auto_notes) + "）") if auto_notes else ""
        note = (f"{src_w}x{src_h} → {out_w}x{out_h}，{total_in} 帧 @{float(src_fps):g}fps，"
                f"{mode}，{audio_note}，链路：{chain_desc}{auto_suffix}")
        image_out = None
        if first is not None:
            image_out = torch.from_numpy(first).to(torch.float32).div_(255.0).unsqueeze(0)
        return out, note, image_out


NODE_CLASS_MAPPINGS = {}
NODE_DISPLAY_NAME_MAPPINGS = {}

if ensure_sdk():
    NODE_CLASS_MAPPINGS = {
        "BanZhang_RTX_MultiStagePipeline": BanZhang_RTX_MultiStagePipeline,
    }
    NODE_DISPLAY_NAME_MAPPINGS = {
        "BanZhang_RTX_MultiStagePipeline": "🔍 RTX 多级精修",
    }
