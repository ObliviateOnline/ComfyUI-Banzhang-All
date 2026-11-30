"""图像对比器的 CUDA 流水线。原生文件视频由 NVDEC 逐帧解码，NVENC 写两个成片。"""

from contextlib import ExitStack
import ctypes
from fractions import Fraction
from itertools import chain, islice, repeat
from pathlib import Path
import io
import os

import av
from av.codec.hwaccel import HWAccel
import torch
import torch.nn.functional as F


def _batch_limit(width, height):
    return max(1, min(8, 3_000_000 // max(1, width * height)))


def _tensor_frames(images):
    if isinstance(images, torch.Tensor) and images.ndim == 3:
        images = images.unsqueeze(0)
    if not isinstance(images, torch.Tensor) or images.ndim != 4 or not images.numel():
        raise ValueError("没有可用画面，预期 IMAGE 形状为 [N,H,W,C]。")
    channels = images.shape[-1]
    if channels < 3:
        images = images[..., :1].expand(*images.shape[:-1], 3)
    return images[..., :3]


def _file_frames(stack, source, device, start=0, duration=0, crop=None):
    if isinstance(source, io.BytesIO):
        source = io.BytesIO(source.getbuffer())
    elif isinstance(source, Path):
        source = str(source)
    # CUDA 已由 PyTorch 初始化。复用当前 context，DLPack 跨库共享显存。
    hwaccel = HWAccel("cuda", device=str(device.index), allow_software_fallback=False,
                      is_hw_owned=True, options={"current_ctx": "1", "primary_ctx": "0"})
    container = stack.enter_context(av.open(source, hwaccel=hwaccel))
    if not container.streams.video:
        raise ValueError("视频中没有画面轨。")
    stream = container.streams.video[0]
    width, height = crop[2:] if crop is not None else (stream.width, stream.height)
    # 解码器自带重排池；额外表面只覆盖当前批次及迭代器留住的少量帧。
    stream.codec_context.options = {"extra_hw_frames": str(_batch_limit(width, height) + 3)}
    fps = stream.average_rate or Fraction(1)
    count = stream.frames if stream.frames and not (start or duration) else None

    def frames():
        start_pts = int(start / stream.time_base)
        end_pts = int((start + duration) / stream.time_base) if duration else None
        if start_pts:
            container.seek(start_pts, stream=stream)
        for frame in container.decode(stream):
            if frame.pts is not None:
                if frame.pts < start_pts:
                    continue
                if end_pts is not None and frame.pts >= end_pts:
                    break
            if frame.format.name != "cuda":
                raise RuntimeError("解码器没有返回 CUDA 画面。")
            yield frame, crop

    return iter(frames()), Fraction(fps), count, False


def _source(stack, image, video, side, device):
    from comfy_api import latest

    if (image is None) == (video is None):
        raise ValueError(f"图像对比器：{side} 侧请选择一路图像或视频。")
    try:
        if isinstance(video, (str, Path)):
            return _file_frames(stack, video, device)
        if isinstance(video, latest.VideoFromFile):
            start, duration = video.get_active_trim_window()
            # ComfyUI 暂无公开裁剪坐标读取方法。原生裁切结果已规范化。
            crop = getattr(video, "_VideoFromFile__crop", None)
            return _file_frames(stack, video.get_stream_source(), device, start, duration, crop)
        if isinstance(video, getattr(latest, "VideoFromList", ())):
            fps = video.get_frame_rate()

            def segments():
                for clip in video.videos:
                    with ExitStack() as segment:
                        frames, clip_fps, _, _ = _source(segment, None, clip, side, device)
                        yield from _conform(frames, clip_fps, fps)

            return iter(segments()), fps, None, False
        fps = None
        if video is not None:
            if not isinstance(video, latest.VideoFromComponents):
                raise TypeError("需要原生文件视频或由 Create Video 构建的图像视频。")
            components = video.get_components()
            image = components.images
            fps = Fraction(components.frame_rate)
            if fps <= 0:
                raise ValueError("视频帧率必须大于零。")
        images = _tensor_frames(image)
        return iter(images), fps, len(images), fps is None and len(images) == 1
    except Exception as exc:
        raise ValueError(f"图像对比器：无法读取 {side} 侧。{exc}") from exc


def _conform(frames, source_fps, target_fps):
    if source_fps == target_fps:
        yield from frames
        return
    # 匹配 ComfyUI 拼接视频的取整规则，按段流式重采样。
    from comfy_api.latest._input_impl.video_types import conformed_output_slot
    step = Fraction(target_fps) / source_fps
    previous, written, end = None, 0, 0
    for index, frame in enumerate(frames):
        end = (index + 1) * step
        slot = conformed_output_slot(index * step, end, written - 1)
        if slot is not None:
            yield from repeat(previous, slot - written)
            yield frame
            previous, written = frame, slot + 1
    if previous is not None:
        yield from repeat(previous, int(end + Fraction(1, 2)) - written)


def _rgb(raw, device):
    if isinstance(raw, torch.Tensor):
        pixels = raw.to(device=device, dtype=torch.float32)
        return pixels.div_(255) if raw.dtype == torch.uint8 else pixels
    frame, crop = raw
    name = frame.sw_format.name
    if name not in ("nv12", "p010le", "p016le", "yuv444p", "yuv444p16le"):
        raise ValueError(f"图像对比器：暂不支持 CUDA 像素格式 {name}。")
    planes = [torch.from_dlpack(plane.__dlpack__()).float() for plane in frame.planes]
    y = planes[0]
    if len(planes) == 2:
        chroma = planes[1].repeat_interleave(2, 0).repeat_interleave(2, 1)
        u, v = chroma[:frame.height, :frame.width].unbind(-1)
    else:
        _, u, v = planes
    scale = 1 if name in ("nv12", "yuv444p") else 256
    if frame.color_range == 2:
        y = y / (255 * scale)
        u = (u - 128 * scale) / (255 * scale)
        v = (v - 128 * scale) / (255 * scale)
    else:
        y = (y - 16 * scale) / (219 * scale)
        u = (u - 128 * scale) / (224 * scale)
        v = (v - 128 * scale) / (224 * scale)
    kr, kb = {1: (0.2126, 0.0722), 9: (0.2627, 0.0593)}.get(frame.colorspace, (0.299, 0.114))
    kg = 1 - kr - kb
    red = y + (2 - 2 * kr) * v
    blue = y + (2 - 2 * kb) * u
    green = (y - kr * red - kb * blue) / kg
    rgb = torch.stack((red, green, blue), -1).clamp_(0, 1)
    if frame.rotation:
        rgb = rgb.rot90(int(round(frame.rotation // 90)) % 4, (0, 1))
    if crop is not None:
        x, y, w, h = crop
        rgb = rgb[y:y + h, x:x + w]
    return rgb


def _pairs(a, b, ratio, still_a, still_b):
    current_b = next(b, None)
    if current_b is None:
        raise ValueError("图像对比器：B 侧没有可解码画面。")
    if still_a:
        first_a = next(a)
        if still_b:
            yield first_a, current_b
            return
        a = repeat(first_a)
    b_index = 0
    for i, current_a in enumerate(a):
        target = 0 if still_b else i * ratio.numerator // ratio.denominator
        while b_index < target:
            current_b = next(b, None)
            if current_b is None:
                return
            b_index += 1
        yield current_a, current_b


def _resize(batch, height, width):
    if batch.shape[1:3] == (height, width):
        return batch
    return F.interpolate(batch.movedim(-1, 1), (height, width), mode="bilinear",
                         align_corners=False).movedim(1, -1)


class _EncodeMemory:
    """NVENC 需要可注册的连续 NV12，Torch 的 cudaMallocAsync 池内存不支持注册。"""

    def __init__(self, shape):
        self.driver = ctypes.WinDLL("nvcuda.dll") if os.name == "nt" else ctypes.CDLL("libcuda.so.1")
        self.pointer = ctypes.c_uint64()
        elements = shape[0] * shape[1] * shape[2]
        status = self.driver.cuMemAlloc_v2(ctypes.byref(self.pointer), ctypes.c_size_t(elements))
        if status:
            raise RuntimeError(f"无法分配 NVENC 显存，CUDA 错误 {status}。")
        # torch.as_tensor 持有此对象，DLPack 的编码帧也由同一份存储管理生命周期。
        self.__cuda_array_interface__ = {
            "version": 3, "shape": shape, "typestr": "|u1", "data": (self.pointer.value, False),
        }

    def __del__(self):
        if getattr(self, "pointer", None) and self.pointer.value:
            self.driver.cuMemFree_v2(self.pointer)


class _Nvenc:
    def __init__(self, stack, path, height, width, fps, batch_size, device, preview=False):
        self.height = max(144, (height + 1) & ~1)
        self.width = max(160, (width + 1) & ~1)
        pitch = (self.width + 31) // 32 * 32
        storage = _EncodeMemory((batch_size, self.height * 3 // 2, pitch))
        self.buffer = torch.as_tensor(storage, device=device)
        self.index = 0
        codec = "hevc_nvenc" if max(self.width, self.height) > 4096 else "h264_nvenc"
        self.container = stack.enter_context(av.open(str(path), "w", options={"movflags": "+faststart"}))
        self.stream = self.container.add_stream(codec, rate=fps, options={
            "preset": "p1" if preview else "p4", "tune": "ll", "rc": "constqp",
            "qp": "19" if preview else "15", "bf": "0", "zerolatency": "1", "delay": "0",
            "g": str(max(1, round(fps / 2) if preview else round(fps * 2))),
        })
        self.stream.width = self.width
        self.stream.height = self.height
        self.stream.pix_fmt = "cuda"
        ctx = self.stream.codec_context
        ctx.colorspace, ctx.color_primaries, ctx.color_trc, ctx.color_range = 1, 1, 1, 1

    def planes(self, batch):
        if batch.shape[1:3] != (self.height, self.width):
            pad = (0, self.width - batch.shape[2], 0, self.height - batch.shape[1])
            batch = F.pad(batch.movedim(-1, 1), pad, mode="replicate").movedim(1, -1)
        r, g, b = batch.clamp(0, 1).unbind(-1)
        y = 0.2126 * r + 0.7152 * g + 0.0722 * b
        uv = torch.stack(((b - y) / 1.8556, (r - y) / 1.5748), 1)
        uv = F.avg_pool2d(uv, 2).movedim(1, -1)
        y_out = self.buffer[:len(batch), :self.height, :self.width]
        uv_out = self.buffer[:len(batch), self.height:, :self.width].unflatten(-1, (self.width // 2, 2))
        y_out.copy_(y.mul_(219).add_(16).round_())
        uv_out.copy_(uv.mul_(224).add_(128).round_())
        return y_out, uv_out

    def write(self, planes):
        for y, uv in zip(*planes):
            frame = av.VideoFrame.from_dlpack((y, uv), width=self.width, height=self.height,
                                              current_ctx=True)
            frame.pts = self.index
            self.index += 1
            packets = self.stream.encode(frame)
            if not packets:
                raise RuntimeError("NVENC 未按零延迟模式返回数据，无法安全复用编码显存。")
            for packet in packets:
                self.container.mux(packet)

    def finish(self):
        for packet in self.stream.encode():
            self.container.mux(packet)


@torch.no_grad()
def compare_cuda(image_a, image_b, video_a, video_b, mode, directory, keep_images, device, output_device,
                 *, keep_video=True):
    if device.type != "cuda" or not torch.cuda.is_available():
        raise RuntimeError("图像对比器需要启用 NVIDIA CUDA 的 ComfyUI。")
    if device.index is None:
        device = torch.device("cuda", torch.cuda.current_device())
    directory = Path(directory)
    with torch.cuda.device(device), ExitStack() as stack:
        # 在打开 NVDEC/NVENC 前确保当前线程已有 PyTorch CUDA context。
        cuda_stream = torch.cuda.current_stream(device)
        torch.empty(0, device=device)
        a, fps_a, na, still_a = _source(stack, image_a, video_a, "A", device)
        b, fps_b, nb, still_b = _source(stack, image_b, video_b, "B", device)
        fps = fps_a or fps_b or Fraction(24)
        ratio = fps_b / fps_a if fps_a and fps_b else Fraction(1)
        pairs = _pairs(a, b, ratio, still_a, still_b)
        first = next(pairs, None)
        if first is None:
            raise ValueError("图像对比器：A 侧没有可解码画面。")
        first_a, first_b = (_rgb(frame, device) for frame in first)
        h, w = first_a.shape[:2]
        pairs = chain((first,), pairs)
        # 大画幅缩小批次，避免解码、缩放、拼图和编码同时持有整段显存。
        batch_size = min(_batch_limit(w, h), _batch_limit(first_b.shape[1], first_b.shape[0]))
        result_h = h * 2 if mode == "上下拼接" else h
        result_w = w if mode in ("上下拼接", "差异图") else w * 2
        limit = min(1, 720 / max(h, w))
        preview_h = max(2, round(h * limit / 2) * 2)
        preview_w = max(2, round(w * limit / 2) * 2)
        preview = _Nvenc(stack, directory / "preview.mp4", preview_h, preview_w * 2,
                         fps, batch_size, device, preview=True)
        result_video = None
        if keep_video:
            result_video = _Nvenc(stack, directory / "result.mp4", result_h, result_w, fps, batch_size, device)
        estimate = 0
        if keep_images:
            b_on_timeline = -(-nb // ratio) if nb is not None else 0
            estimate = b_on_timeline if still_a else na or 0
            if not still_b and b_on_timeline:
                estimate = min(estimate, b_on_timeline) if estimate else b_on_timeline
        images = torch.empty((estimate, result_h, result_w, 3), device=output_device) if estimate else None
        overflow = []
        count = 0
        rgb_cache = {id(first[0]): first_a, id(first[1]): first_b}
        del first, first_a, first_b
        while raw := list(islice(pairs, batch_size)):
            for entry in raw:
                for frame in entry:
                    if id(frame) not in rgb_cache:
                        rgb_cache[id(frame)] = _rgb(frame, device)
            left = torch.stack([rgb_cache[id(x)] for x, _ in raw])
            right = _resize(torch.stack([rgb_cache[id(y)] for _, y in raw]), h, w)
            compared = None
            if keep_images or keep_video:
                if mode == "差异图":
                    compared = (left - right).abs_()
                else:
                    compared = torch.cat((left, right), 1 if mode == "上下拼接" else 2)
            packed = torch.cat((_resize(left, preview_h, preview_w),
                                _resize(right, preview_h, preview_w)), dim=2)
            preview_planes = preview.planes(packed)
            result_planes = result_video.planes(compared) if result_video is not None else None
            # PyAV 的 CUDA DLPack 共享需要在 NVENC 读取前完成本批 CUDA 运算。
            cuda_stream.synchronize()
            preview.write(preview_planes)
            if result_video is not None:
                result_video.write(result_planes)
            if keep_images:
                fit = min(len(raw), max(0, estimate - count))
                if fit:
                    images[count:count + fit].copy_(compared[:fit])
                if fit < len(raw):
                    overflow.append(compared[fit:].to(output_device, copy=True))
            count += len(raw)
            # 复用跨批仍停留在同一帧的 B 或静态 A；只保留最后一对。
            # 缓存同时持有源帧，避免 Python 在下一批复用旧对象的 id。
            last = raw[-1]
            rgb_cache = {id(source): rgb_cache[id(source)] for source in last}
            del raw, entry, frame, left, right, compared, packed
        preview.finish()
        if result_video is not None:
            result_video.finish()
        if overflow:
            images = torch.cat(([images] if images is not None else []) + overflow)
        elif images is not None:
            images = images[:count]
        return images, count, fps, (w, h), (preview_w, preview_h)
