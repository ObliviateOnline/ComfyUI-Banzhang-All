"""RelayVSR 流式视频解码与编码：按时间块读帧、收集音轨、后台写回文件。

从 Comfyui-Relay-VSR 的 streaming.py 按职责拆出，逻辑未改动。
"""
import os
import queue
import threading
from collections import deque
from fractions import Fraction

import numpy as np
import torch

# PyAV 是可选依赖（requirements.txt 里 av>=12），ComfyUI 不会自动安装。
# 导入期软失败保证节点仍注册；真要读写视频时再给中文安装提示。
try:
    import av
    from av.video.reformatter import Interpolation
except Exception as _PyAV异常:  # noqa: BLE001 - 允许未装 PyAV 的环境加载节点
    av, Interpolation = None, None
    _PyAV原因 = str(_PyAV异常)
else:
    _PyAV原因 = None


def _需要PyAV():
    """只在真正要解码/编码时调用，不影响节点注册与权重扫描。"""
    if av is None:
        raise RuntimeError(
            "视频读写需要 PyAV（av>=12）。请用 ComfyUI 所在环境的 python 执行"
            "「pip install av>=12.0.0」后重启 ComfyUI"
            f"（导入错误：{_PyAV原因}）。"
        )

import comfy.utils
import folder_paths

from .tiling import axis_alphas, axis_tiles, stitch

PRESETS = ["ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow", "slower", "veryslow"]

# codec -> (encoder, container, crf max)
CODECS = {
    "h264": ("libx264", "mp4", 51),
    "h265": ("libx265", "mp4", 51),
    "av1": ("libsvtav1", "webm", 63),
}

# 硬件编码器优先探测表：离容器实测 open() 成功后才启用，失败无缝回退到软件编码器。
_NVENC_CODECS = {
    "h264": "h264_nvenc",
    "h265": "hevc_nvenc",
    "av1": "av1_nvenc",
}
_NVENC_PROBE_CACHE = {}


def _nvenc_options(crf):
    """NVENC 画质对齐 libx264 crf=18：收紧 cq 并开启空时自适应量化，避免抹平细腻纹理。"""
    cq = max(12, int(crf) - 3)
    return {
        "preset": "p6",
        "rc": "vbr",
        "cq": str(cq),
        "b": "0",
        "spatial-aq": "1",
        "temporal-aq": "1",
        "aq-strength": "8",
    }


def _probe_nvenc(codec, width, height, fps, crf):
    """在独立 CodecContext 里探测 NVENC 是否支持当前编码器与分辨率，结果按规格缓存。"""
    nvenc = _NVENC_CODECS.get(codec)
    if not nvenc or not torch.cuda.is_available():
        return None
    key = (nvenc, int(width), int(height))
    cached = _NVENC_PROBE_CACHE.get(key)
    if cached is not None:
        return nvenc if cached else None
    prev_level = av.logging.get_level()
    av.logging.set_level(av.logging.PANIC)
    try:
        ctx = av.CodecContext.create(nvenc, "w")
        ctx.width = int(width)
        ctx.height = int(height)
        ctx.pix_fmt = "yuv420p"
        ctx.time_base = Fraction(1, max(1, int(round(float(fps)))))
        ctx.options = _nvenc_options(crf)
        ctx.open()
        del ctx
        _NVENC_PROBE_CACHE[key] = True
        return nvenc
    except Exception:
        _NVENC_PROBE_CACHE[key] = False
        return None
    finally:
        av.logging.set_level(prev_level)

# Source audio codecs that each output container can remux untouched.
COPYABLE_AUDIO = {
    "mp4": {"aac", "mp3", "ac3", "eac3", "alac"},
    "webm": {"opus", "vorbis"},
}

# AAC only opens on its standard rate table; anything else has to be resampled.
AAC_RATES = {96000, 88200, 64000, 48000, 44100, 32000, 24000, 22050, 16000, 12000, 11025, 8000, 7350}


def _transcode_audio(stream, container):
    """Pick a layout and rate that the output audio encoder accepts."""
    channels = stream.layout.nb_channels
    if container == "webm":  # libopus only takes mono/stereo at 48 kHz here.
        return ("mono" if channels == 1 else "stereo"), 48000
    rate = int(stream.sample_rate)
    return {1: "mono", 2: "stereo", 6: "5.1"}.get(channels, "stereo"), rate if rate in AAC_RATES else 48000


def _rotation_quadrant(frame):
    return int(round(frame.rotation // 90)) % 4 if frame.rotation else 0


def _frame_to_tensor(frame):
    pixels = frame.to_ndarray(format="rgb24")
    quadrant = _rotation_quadrant(frame)
    if quadrant:
        pixels = np.rot90(pixels, k=quadrant, axes=(0, 1)).copy()
    return torch.from_numpy(np.ascontiguousarray(pixels)).permute(2, 0, 1)


def _video_crop(video):
    """ComfyUI 没有公开的 crop 读取接口，VideoFromFile 把它存在私有字段里。"""
    return getattr(video, "_VideoFromFile__crop", None)


def _normalize_crop(crop, width, height):
    x, y, crop_width, crop_height = (int(value) for value in crop)
    x = max(0, min(x, width - 1)) & ~1
    y = max(0, min(y, height - 1)) & ~1
    crop_width = min(crop_width, width - x) & ~1
    crop_height = min(crop_height, height - y) & ~1
    if crop_width <= 0 or crop_height <= 0 or (x, y, crop_width, crop_height) == (0, 0, width, height):
        return None
    return x, y, crop_width, crop_height


class VideoReader:
    """按时间顺序交出 uint8 (3,H,W) 帧，同时收集音轨。

    能与输出容器直接兼容的音频保留为压缩包，交给编码线程原样复用；否则解码成
    PCM，由编码线程重新编码。
    """

    def __init__(self, video, audio_container):
        _需要PyAV()
        self.crop = _video_crop(video)
        self._crop_rect = None
        self._crop_resolved = False
        self.source = video.get_stream_source()
        self.container = av.open(self.source, mode="r")
        if not self.container.streams.video:
            self.container.close()
            raise ValueError("RelayVSR: 输入视频没有视频流")
        self.stream = self.container.streams.video[0]
        self.stream.thread_type = "AUTO"
        self.fps = Fraction(self.stream.average_rate) if self.stream.average_rate else Fraction(24)

        self.start_time, self.duration = video.get_active_trim_window()
        self._start_pts = int(self.start_time / self.stream.time_base)
        self._end_pts = int((self.start_time + self.duration) / self.stream.time_base) if self.duration else None
        if self._start_pts:
            self.container.seek(self._start_pts, stream=self.stream)

        self.audio_stream = next(
            (stream for stream in reversed(self.container.streams.audio) if stream.codec_context is not None), None
        )
        self.audio_layout = self.audio_stream.layout.name if self.audio_stream is not None else None
        self.audio_rate = int(self.audio_stream.sample_rate) if self.audio_stream is not None else 0
        self.audio_copy = (
            self.audio_stream is not None
            and not self.start_time
            and self.audio_stream.codec_context.name in COPYABLE_AUDIO[audio_container]
        )
        if self.audio_stream is not None and not self.audio_copy:
            self.audio_layout, self.audio_rate = _transcode_audio(self.audio_stream, audio_container)
        self._audio_resampler = (
            av.audio.resampler.AudioResampler(format="fltp", layout=self.audio_layout, rate=self.audio_rate)
            if self.audio_stream is not None and not self.audio_copy
            else None
        )

        streams = [self.stream] + ([self.audio_stream] if self.audio_stream is not None else [])
        self._packets = iter(self.container.demux(*streams))
        self._video = deque()
        self._audio = []
        self._eof = False

        # 容器里的真实帧数比「时长×帧率」准：VFR 源或时长元数据缺失时后者会偏，进度条就走不准。
        # 有裁剪时 stream.frames 是整文件的帧数，只能退回按时长估。
        if not self.start_time and not self.duration and self.stream.frames:
            self.frame_estimate = int(self.stream.frames)
        else:
            if self.duration:
                seconds = self.duration
            elif self.stream.duration is not None and self.stream.time_base:
                seconds = float(self.stream.duration * self.stream.time_base) - self.start_time
            elif self.container.duration is not None:
                seconds = float(self.container.duration / av.time_base) - self.start_time
            else:
                seconds = 0.0
            self.frame_estimate = max(0, int(round(seconds * float(self.fps))))

        if self.stream.duration is not None and self.stream.time_base:
            raw_end = float(self.stream.duration * self.stream.time_base)
        elif self.container.duration is not None:
            raw_end = float(self.container.duration / av.time_base)
        else:
            raw_end = None
        if self.duration:
            end = self.start_time + self.duration
            self._audio_end = min(end, raw_end) if raw_end is not None else end
        else:
            self._audio_end = raw_end

    def read_chunk(self, count):
        frames = []
        while len(frames) < count:
            while not self._video and not self._eof:
                self._pump()
            if not self._video:
                break
            frames.append(self._video.popleft())
        audio, self._audio = self._audio, []
        return frames, audio

    def _pump(self):
        packet = next(self._packets, None)
        if packet is None:
            self._eof = True
            self._收尾音频()
            return
        if packet.stream is self.stream:
            for frame in packet.decode():
                if frame.pts is not None and frame.pts < self._start_pts:
                    continue
                if self._end_pts is not None and frame.pts >= self._end_pts:
                    self._eof = True
                    self._收尾音频()
                    return
                tensor = _frame_to_tensor(frame)
                if self.crop is not None:
                    if not self._crop_resolved:
                        self._crop_rect = _normalize_crop(self.crop, tensor.shape[2], tensor.shape[1])
                        self._crop_resolved = True
                    if self._crop_rect is not None:
                        x, y, width, height = self._crop_rect
                        tensor = tensor[:, y:y + height, x:x + width].contiguous()
                self._video.append(tensor)
        elif packet.stream is self.audio_stream:
            if self.audio_copy:
                self._collect_audio_packet(packet)
            else:
                self._decode_audio(packet)

    def _collect_audio_packet(self, packet):
        pts = packet.pts if packet.pts is not None else packet.dts
        if pts is None:
            return
        if self._audio_end is not None and pts * self.audio_stream.time_base >= self._audio_end:
            return
        self._audio.append(packet)

    def _decode_audio(self, packet):
        for frame in packet.decode():
            for resampled in self._audio_resampler.resample(frame):
                self._append_audio(resampled)

    def _收尾音频(self):
        """重采样器内部还压着尾部样本，不主动吐出来就会少掉一小段音频（实测 17~35 个样本）。"""
        if self._audio_resampler is not None:
            for resampled in self._audio_resampler.resample(None):
                self._append_audio(resampled)

    def _append_audio(self, frame):
        start = frame.time
        if start is None:
            return
        samples = frame.to_ndarray()
        rate = frame.sample_rate
        if start + samples.shape[1] / rate <= self.start_time:
            return
        if start < self.start_time:
            skip = int((self.start_time - start) * rate)
            samples = samples[:, skip:]
            start += skip / rate
        if self._audio_end is not None:
            remaining = self._audio_end - start
            if remaining <= 0:
                return
            samples = samples[:, :int(remaining * rate)]
        if samples.shape[1]:
            self._audio.append(np.ascontiguousarray(samples))

    def close(self):
        self.container.close()


class FrameSequenceReader:
    """把内存里的连续帧（Tensor / H3帧流 / uint8 帧序列）按时间块惰性读取。

    走「图像」入口时没有容器，所以也没有音轨：音频四件套留空，写入器据此只建视频流。
    只在 read_chunk() 时把当前这一小块转成 uint8 (3,H,W) CPU 张量，避免一次性在内存里
    多拷贝一整段副本。
    """

    def __init__(self, frames, fps):
        # 分数化帧率，避免 29.97 这类值写成 29.970029 让时间戳累计漂移。
        self.fps = Fraction(max(1.0, float(fps))).limit_denominator(1001)
        self.audio_stream = None
        self.audio_layout = None
        self.audio_rate = 0
        self.audio_copy = False
        self._tensor = None
        self._batch_iter = None
        self._seq_iter = None
        self._buf = deque()
        self._index = 0

        if hasattr(frames, "批次"):
            # 兼容本包 H3帧流（鸭子类型）：直接按批取 uint8，避免整段转 float32。
            stream = frames.解() if hasattr(frames, "解") else frames
            self.frame_estimate = int(getattr(stream, "帧数", 0))
            self._batch_iter = iter(stream.批次(16))
        elif isinstance(frames, torch.Tensor):
            self._tensor = frames
            self.frame_estimate = int(frames.shape[0])
        else:
            try:
                self.frame_estimate = len(frames)
            except TypeError:
                self.frame_estimate = 0
            self._seq_iter = iter(frames)

    @staticmethod
    def _to_chw_u8(frame):
        if isinstance(frame, np.ndarray):
            arr = frame if frame.dtype == np.uint8 else np.clip(np.rint(frame * 255.0), 0, 255).astype(np.uint8)
            t = torch.from_numpy(np.ascontiguousarray(arr))
            return t.permute(2, 0, 1).contiguous() if t.ndim == 3 and t.shape[-1] in (3, 4) else t
        if frame.ndim == 3 and frame.shape[-1] in (3, 4) and frame.shape[0] not in (3, 4):
            frame = frame[..., :3].permute(2, 0, 1)
        if frame.dtype != torch.uint8:
            frame = frame.mul(255).round().clamp(0, 255).to(torch.uint8)
        return frame.cpu().contiguous()

    def read_chunk(self, count):
        out = []
        if self._tensor is not None:
            total = int(self._tensor.shape[0])
            if self._index < total:
                end = min(total, self._index + count)
                sub = self._tensor[self._index:end]
                self._index = end
                if sub.ndim == 4 and sub.shape[-1] >= 3:
                    sub = sub[..., :3]
                if sub.dtype != torch.uint8:
                    sub = sub.mul(255).round().clamp(0, 255).to(torch.uint8)
                sub = sub.movedim(-1, 1).cpu().contiguous()
                out = [sub[i] for i in range(sub.shape[0])]
            return out, []

        if self._batch_iter is not None:
            while len(self._buf) < count:
                arr = next(self._batch_iter, None)
                if arr is None:
                    break
                arr_u8 = arr if arr.dtype == np.uint8 else np.clip(np.rint(arr * 255.0), 0, 255).astype(np.uint8)
                t = torch.from_numpy(np.ascontiguousarray(arr_u8[..., :3])).permute(0, 3, 1, 2).contiguous()
                for i in range(t.shape[0]):
                    self._buf.append(t[i])
            while len(out) < count and self._buf:
                out.append(self._buf.popleft())
            return out, []

        if self._seq_iter is not None:
            for _ in range(count):
                item = next(self._seq_iter, None)
                if item is None:
                    break
                out.append(self._to_chw_u8(item))
        return out, []

    def close(self):
        self._tensor = None
        self._batch_iter = None
        self._seq_iter = None
        self._buf.clear()


class VideoWriter:
    """PyAV 编码器 + 有界队列 + 独立线程，GPU 处理下一块时同时压缩。

    输出容器和流在主线程创建，编码线程只负责编码与 mux；兼容的音轨由
    ``add_stream_from_template`` 建流后直接复用输入包。
    """

    def __init__(
        self, path, width, height, fps, codec, crf, preset,
        audio_layout=None, audio_rate=0, audio_template=None, queue_depth=2,
    ):
        _需要PyAV()
        encoder, container, crf_max = CODECS[codec]
        self.path = path
        self.width = width + width % 2
        self.height = height + height % 2
        self.audio_copy = audio_template is not None
        self.audio_layout = audio_layout
        self.audio_rate = audio_rate or 48000
        self.audio_samples = 0
        self._queue = queue.Queue(maxsize=max(1, int(queue_depth)))
        self._error = None
        self._stop = False
        self.output = None

        try:
            self.output = av.open(path, mode="w", format=container)
            crf = int(round(min(max(crf, 0), crf_max)))
            hw_encoder = _probe_nvenc(codec, self.width, self.height, fps, crf)
            actual_encoder = hw_encoder or encoder
            self.video_stream = self.output.add_stream(actual_encoder, rate=fps)
            self.video_stream.thread_type = "AUTO"
            self.video_stream.width = self.width
            self.video_stream.height = self.height
            self.video_stream.pix_fmt = "yuv420p"
            if hw_encoder:
                nv_opts = _nvenc_options(crf)
                self.video_stream.options = nv_opts
                print(f"⚡ [班长 RelayVSR] 已启用硬件编码：{hw_encoder} ({self.width}×{self.height}, p6, cq={nv_opts['cq']}, AQ)")
            elif actual_encoder == "libsvtav1":
                speed = max(0, min(13, 12 - PRESETS.index(preset)))
                self.video_stream.options = {"preset": str(speed), "crf": str(crf), "svtav1-params": "tune=0"}
            elif actual_encoder == "libx265":
                self.video_stream.options = {"preset": preset, "crf": str(crf), "x265-params": "log-level=error"}
            else:
                self.video_stream.options = {"preset": preset, "crf": str(crf)}

            self.audio_stream = None
            if audio_template is not None:
                self.audio_stream = self.output.add_stream_from_template(audio_template, opaque=True)
            elif audio_layout:
                self.audio_stream = self.output.add_stream(
                    "libopus" if container == "webm" else "aac",
                    rate=self.audio_rate,
                    layout=audio_layout,
                )
        except BaseException:
            if self.output is not None:
                self.output.close()
            try:
                os.remove(path)
            except OSError:
                pass
            raise

        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def write(self, frames, audio):
        if not frames and not audio:
            return
        payload = (frames, audio)
        while self._thread.is_alive():
            if self._error is not None:
                raise RuntimeError("RelayVSR: 视频编码失败") from self._error
            try:
                self._queue.put(payload, timeout=0.2)
                return
            except queue.Full:
                continue
        if self._error is not None:
            raise RuntimeError("RelayVSR: 视频编码失败") from self._error

    def finish(self):
        while self._thread.is_alive():
            try:
                self._queue.put(None, timeout=0.2)
                break
            except queue.Full:
                continue
        self._thread.join()
        if self._error is not None:
            raise RuntimeError("RelayVSR: 视频编码失败") from self._error

    def abort(self):
        self._stop = True
        while self._thread.is_alive():
            try:
                self._queue.put(None, timeout=0.2)
                break
            except queue.Full:
                continue
        self._thread.join()
        try:
            os.remove(self.path)
        except OSError:
            pass

    def _run(self):
        try:
            while True:
                payload = self._queue.get()
                if payload is None or self._stop:
                    break
                frames, audio = payload
                for idx in range(len(frames)):
                    frame = frames[idx]
                    frames[idx] = None
                    video_frame = av.VideoFrame.from_ndarray(frame, format="rgb24")
                    if frame.shape[0] != self.height or frame.shape[1] != self.width:
                        video_frame = video_frame.reformat(
                            width=self.width, height=self.height, format="yuv420p",
                            interpolation=Interpolation.LANCZOS,
                        )
                    else:
                        video_frame = video_frame.reformat(format="yuv420p")
                    self.output.mux(self.video_stream.encode(video_frame))
                    del frame, video_frame
                if self.audio_stream is not None:
                    if self.audio_copy:
                        self._mux_audio(audio)
                    else:
                        self.audio_samples = self._write_audio(audio, self.audio_samples)

            if not self._stop:
                self.output.mux(self.video_stream.encode(None))
                if self.audio_stream is not None and not self.audio_copy:
                    self.output.mux(self.audio_stream.encode(None))
        except BaseException as error:
            self._error = error
        finally:
            try:
                self.output.close()
            except Exception as error:
                if self._error is None:
                    self._error = error

    def _mux_audio(self, packets):
        for packet in packets:
            packet.stream = self.audio_stream
            self.output.mux(packet)

    def _write_audio(self, arrays, samples):
        frames = []
        for array in arrays:
            frame = av.AudioFrame.from_ndarray(array, format="fltp", layout=self.audio_layout)
            frame.sample_rate = self.audio_rate
            frames.append(frame)

        for frame in frames:
            frame.pts = samples
            frame.time_base = Fraction(1, self.audio_rate)
            samples += frame.samples
            self.output.mux(self.audio_stream.encode(frame))
        return samples


