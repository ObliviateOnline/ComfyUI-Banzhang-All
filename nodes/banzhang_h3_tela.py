"""导演台 Tela 三采：配置节点只保存选择，执行节点由导演台提交时装配。"""
import base64
import codecs
import gc
import io
import json
import math
import os
from pathlib import Path
import queue
import re
import shutil
import struct
import subprocess
import tempfile
import threading
import time
from uuid import uuid4

from PIL import Image
import comfy.model_management as mm
from comfy.utils import ProgressBar
from comfy_execution.utils import get_executing_context
from server import PromptServer
import folder_paths

from ..banzhang_ffmpeg import find_ffmpeg, find_ffprobe
from ..core import csglide_store
from ..core.csglide_assets import load_image, resolve_asset
from ..core.h3_fast_encode import align_h3_frames, compress_ref_video_frames
from ..core.tela_runtime import media_env, resolve_executable
from ..core.tela_lora_compat import stage_compatible_lora
from ..core.tela_optimizer import (
    ATTN_QUANTS, CUDA_GRAPHS, OPT_MODES, QKV_CHUNKS, RELAY_LATENT, RELAY_MODES,
    build_optimizer_args, should_use_latent_relay,
)
from .csglide_cast import (
    MIN_REF_FRAMES, REF_IMAGE_SHORT_EDGE, _audio_driver_stamp,
    _filter_refs_by_prompt, _fit_long, _load_video_frames, _load_video_tail,
    _merge_db_authority, _ref_target_long, _resolve_wired_content, _round_canvas, _seg_dir_of,
    alias_table, build_tag_map, expand_aliases, normalize_refs, parse_h3_data,
)


OFF = "关闭"
NONE = "无"
AUTO = "自动"
CONFIG = "BanZhang_H3TelaEngine"
RENDER = "BanZhang_H3TelaRender"
SAMPLERS = ("euler", "lcm", "piflow", "euler_ancestral", "res_multistep",
            "dpmpp_2m", "dpmpp_2m_sde", "er_sde", "dpmpp_3m_sde")
SCHEDULERS = ("12/3", "6/3", "3/3", "1/1")
VRAM_BUDGETS = (AUTO, "6gb", "8gb", "12gb", "16gb", "24gb", "32gb")
UPSCALERS = (OFF, "relayvsr", "seedvr2", "seedvr2-7b")
QUANT_DITS = (AUTO, "int8", "bf16", "w4a8", "w4a4", "nvfp4", "nvfp4a8")
WINDOW_BLENDS = ("auto", "warmup", "pin", "average")
REF_TOKENS = ("full", "codec", "pcrg")
REF_CACHES = ("auto", "off", "dna")
FACEFIX_MODES = (OFF, "开启")
SPECTRAL_MODES = (OFF, "on", "speed")
STEP_CACHES = (OFF, "reuse", "tea", "taylor", "reuse+tea", "reuse+taylor", "liteca")
GUIDANCE_MODES = (OFF, "linear", "zero-star", "apg", "tcfg")
LATENT_UPSCALERS_BUILTIN = (OFF, "x2-detail")
VIDEO_CODECS = (AUTO, "h264_nvenc", "libx264")
MAX_LORAS = 10


_LATENT_UP_COMPAT_CACHE = {}


def _is_tela_latent_upscaler(name):
    """Tela 仅支持含 conv_in.weight 的 3D 潜空间放大模型；读取 safetensors 文件头快速判别。"""
    try:
        full = folder_paths.get_full_path("latent_upscale_models", name)
        if not full:
            return True
        path = Path(full)
        st = path.stat()
        key = (str(path), st.st_mtime_ns, st.st_size)
        cached = _LATENT_UP_COMPAT_CACHE.get(key)
        if cached is not None:
            return cached
        with path.open("rb") as fh:
            raw_len = fh.read(8)
            if len(raw_len) < 8:
                return True
            header_len = struct.unpack("<Q", raw_len)[0]
            if header_len <= 0 or header_len > 32 * 1024 * 1024:
                return True
            header = json.loads(fh.read(header_len).decode("utf-8"))
        ok = "conv_in.weight" in header
        _LATENT_UP_COMPAT_CACHE[key] = ok
        return ok
    except Exception:
        return True


def _latent_upscaler_choices():
    try:
        extra = [name for name in _choices("latent_upscale_models")
                 if _is_tela_latent_upscaler(name)]
    except Exception:
        extra = []
    return [*LATENT_UPSCALERS_BUILTIN, *extra]


def _resolve_latent_upscaler_arg(latent_up):
    if latent_up in LATENT_UPSCALERS_BUILTIN:
        return latent_up
    resolved = folder_paths.get_full_path("latent_upscale_models", latent_up)
    return str(resolved) if resolved else latent_up


def _choices(category):
    return sorted(name for name in folder_paths.get_filename_list(category)
                  if name.lower().endswith(".safetensors"))


def _plato_dir():
    return Path(folder_paths.models_dir).resolve() / "plato_keys"


def _plato_choices():
    root = _plato_dir()
    if not root.is_dir():
        return []
    return sorted(
        str(p.relative_to(root)) for p in root.rglob("*.safetensors") if p.is_file()
    )


def _plato_path(name):
    root = _plato_dir()
    rel = Path(name)
    if rel.is_absolute() or ".." in rel.parts:
        raise ValueError(f"Tela Plato Key 路径无效：{name}")
    full = (root / rel).resolve()
    if not full.is_relative_to(root) or not full.is_file():
        raise ValueError(f"Tela 找不到所选 Plato Key：{name}")
    return full


def _config_inputs():
    models = _choices("diffusion_models")
    loras = _choices("loras")
    fields = {
        "enabled": ("BOOLEAN", {"default": True, "label_on": "Tela", "label_off": "ComfyUI"}),
        "model": ([OFF, *models],),
        "lora": ([NONE, *loras],),
        "strength": ("FLOAT", {"default": 1.0, "min": 0.0, "max": 2.0, "step": 0.05}),
        "steps": ("INT", {"default": 4, "min": 1, "max": 80}),
        "noise_seed_value": ("INT", {"default": 0, "min": 0, "max": 0x7FFFFFFFFFFFFFFF}),
    }
    for stage in (2, 3):
        fields[f"scale_{stage}"] = ("FLOAT", {"default": 1.5, "min": 1.0, "max": 2.0, "step": 0.05})
        fields[f"denoise_{stage}"] = ("FLOAT", {"default": 0.5, "min": 0.05, "max": 1.0, "step": 0.05})
    fields["stage_count"] = ("INT", {"default": 3, "min": 1, "max": 3})
    return fields


def _sampling_inputs():
    # 新字段一律追加在末尾，旧工作流按位置恢复 widgets_values 时不受影响。
    return {
        "sampler": (list(SAMPLERS),),
        "scheduler": (list(SCHEDULERS),),
        "custom_sigmas": ("STRING", {"default": ""}),
        "lora_stack": ("STRING", {"default": ""}),
        "text_encoder": ([AUTO, *_choices("text_encoders")],),
        "video_vae": ([AUTO, *_choices("vae")],),
        "audio_vae": ([AUTO, *_choices("vae")],),
        "spark": ("BOOLEAN", {"default": False, "label_on": "稀疏 Spark", "label_off": "密集"}),
        "spark_topk": ("FLOAT", {"default": 0.2, "min": 0.05, "max": 0.95, "step": 0.05}),
        "spark_warmup": ("FLOAT", {"default": 0.2, "min": 0.0, "max": 1.0, "step": 0.05}),
        "vram_budget": (list(VRAM_BUDGETS),),
        "steps_2": ("INT", {"default": 0, "min": 0, "max": 80}),
        "steps_3": ("INT", {"default": 0, "min": 0, "max": 80}),
        "upscaler": (list(UPSCALERS),),
        "plato_key": ([NONE, *_plato_choices()],),
        "quant_dit": (list(QUANT_DITS),),
        "window_frames": ("INT", {"default": 0, "min": 0, "max": 600}),
        "window_overlap": ("INT", {"default": 22, "min": 0, "max": 120}),
        "window_blend": (list(WINDOW_BLENDS),),
        "ref_tokens": (list(REF_TOKENS),),
        "ref_cache": (list(REF_CACHES),),
        "opt_mode": (list(OPT_MODES),),
        "relay_mode": (list(RELAY_MODES),),
        "cuda_graph": (list(CUDA_GRAPHS),),
        "attn_quant": (list(ATTN_QUANTS),),
        "qkv_chunk": (list(QKV_CHUNKS),),
        "facefix": (list(FACEFIX_MODES),),
        "spectral": (list(SPECTRAL_MODES),),
        "step_cache": (list(STEP_CACHES),),
        "guidance": (list(GUIDANCE_MODES),),
        "latent_upscaler": (_latent_upscaler_choices(),),
        "video_codec": (list(VIDEO_CODECS),),
    }


class H3TelaEngine:
    CATEGORY = "👨‍🏫班长/视频处理"
    DESCRIPTION = ("从导演台运行当前段，使用文案台和媒体架当前段输入。"
                   "AnyFlow2 请选择已转换的 Tela safetensors。")
    FUNCTION = "configure"
    RETURN_TYPES = ("BZ_TELA_CONFIG",)
    RETURN_NAMES = ("引擎配置",)

    @classmethod
    def INPUT_TYPES(cls):
        return {"required": _config_inputs(), "optional": _sampling_inputs()}

    def configure(self, **settings):
        return (settings,)


def _weight_path(source, target):
    if not source or not Path(source).is_file():
        raise ValueError("Tela 找不到所选权重。")
    path = Path(source).resolve()
    try:
        os.link(path, target)
    except OSError:
        # 引擎、临时目录和模型可以分盘。无需复制权重。
        return path
    return target


def _save_frame(frame, path):
    rgb = frame[0, ..., :3].detach().clamp(0, 1).mul(255).round().byte().cpu().numpy()
    Image.fromarray(rgb).save(path)
    return path


def _keyframe_args(cfg, first_frame, last_frame, work):
    args = []
    for key, frame in (("first", first_frame), ("last", last_frame)):
        slot = cfg.get(key) or {}
        if frame is None and slot.get("file"):
            frame = load_image(slot["file"])
        if frame is not None:
            args.extend((f"--{key}-frame", str(_save_frame(frame, work / f"{key}.png"))))
    return args


def _reference_args(cfg, work, keyframes):
    prompt = cfg["prompt"]
    if cfg.get("alias") is not False:
        aliases, strict = alias_table(cfg)
        prompt = expand_aliases(prompt, aliases, strict)
    prompt = normalize_refs(prompt)
    has_first = "--first-frame" in keyframes
    has_last = "--last-frame" in keyframes
    if cfg["mode"] == "fl2va":
        tags, _ = build_tag_map(cfg, has_first, has_last)
        flags = list(keyframes)
    else:
        _, over = _filter_refs_by_prompt(cfg, prompt)
        if over:
            raise ValueError("Tela 本段引用的素材超过导演台单段上限，请减少提示词中的引用。")
        flags, tags = _rack_args(cfg, work)
        if keyframes:
            flags = [*flags, *keyframes]
            kf_tags, _ = build_tag_map(cfg, has_first, has_last)
            for k in ("@first", "@last"):
                if k in kf_tags and k not in tags:
                    tags[k] = kf_tags[k]

    def replace(match):
        token = match.group()
        if token not in tags:
            raise ValueError(f"Tela 无法解析参考标签 {token}，请核对本段的生成模式和素材槽位。")
        return tags[token]
    return flags, re.sub(r"@(?:视频音频|图片|视频|音频)\d+|@(?:first|last)\b", replace, prompt)


def _convert_media(args, label, frames=None):
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise RuntimeError("找不到 FFmpeg，无法准备 Tela 参考素材。")
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    command = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *args]
    if frames is None:
        result = subprocess.run(command, stdin=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                creationflags=flags, timeout=120)
    else:
        with tempfile.TemporaryFile() as errors:
            with subprocess.Popen(command, stdin=subprocess.PIPE, stderr=errors, creationflags=flags) as proc:
                try:
                    for frame in frames:
                        mm.throw_exception_if_processing_interrupted()
                        rgb = frame.clamp(0, 1).mul(255).round().byte().cpu().contiguous().numpy()
                        proc.stdin.write(memoryview(rgb).cast("B"))
                    proc.stdin.close()
                    code = proc.wait(timeout=120)
                except BrokenPipeError:
                    code = proc.wait(timeout=10)
                finally:
                    if proc.poll() is None:
                        proc.kill()
            errors.seek(0)
            result = subprocess.CompletedProcess(command, code, stderr=errors.read())
    if result.returncode:
        detail = result.stderr.decode("utf-8", "replace").strip()
        raise RuntimeError(f"Tela 无法准备 {label}：{detail}")


def _slot_trim(slot):
    start = float(slot.get("start") or 0)
    end = slot.get("end")
    stop = float(end) if end not in (None, "") else None
    if stop is not None and stop <= start:
        raise ValueError("媒体架素材的结束时间必须晚于开始时间。")
    return start, stop


def _prepare_video(slot, cfg, source, path, label):
    start, end = _slot_trim(slot)
    frames = _load_video_frames(
        slot["file"], start, end, cfg["length"], scale_to_canvas=True,
        size_mode=cfg["ref_video_size"], canvas_long=max(cfg["width"], cfg["height"]),
        fps=float(slot.get("fps") or cfg["ref_video_fps"]),
    )
    frames, _, count = compress_ref_video_frames(
        frames, mode=cfg["ref_video_compress"], min_frames=MIN_REF_FRAMES)
    count = align_h3_frames(count, MIN_REF_FRAMES)
    if count < MIN_REF_FRAMES:
        raise ValueError(f"Tela 的 {label} 裁剪和抽帧后只有 {count} 帧，至少需要 {MIN_REF_FRAMES} 帧。")
    _, height, width, _ = frames.shape
    args = ["-f", "rawvideo", "-pixel_format", "rgb24", "-video_size", f"{width}x{height}",
            "-framerate", "24", "-i", "pipe:0"]
    if slot.get("audio"):
        args.extend(("-ss", str(start)))
        if end is not None:
            args.extend(("-t", str(end - start)))
        args.extend(("-i", str(source), "-map", "1:a:0", "-c:a", "aac"))
    args.extend(("-map", "0:v:0", "-c:v", "libx264rgb", "-preset", "ultrafast", "-crf", "0", str(path)))
    _convert_media(args, label, frames[:count])
    return str(path)


def _prepare_image(slot, cfg, path):
    frame = load_image(slot["file"])
    _, height, width, _ = frame.shape
    mode = cfg["ref_image_size"]
    if mode == "raw":
        scale = min(1.0, REF_IMAGE_SHORT_EDGE / min(width, height))
        w, h = _round_canvas(width * scale), _round_canvas(height * scale)
    else:
        limit = _ref_target_long(mode, max(cfg["width"], cfg["height"]))
        scale = min(1.0, limit / max(width, height))
        w, h = _fit_long(width * scale), _fit_long(height * scale)
    return f"{_save_frame(frame, path)}:{w}x{h}"


def _rack_args(cfg, work):
    flags = []
    for kind, cn in (("images", "图片"), ("videos", "视频"), ("audios", "音频")):
        for index, slot in enumerate(cfg[kind], 1):
            if not slot:
                continue
            label = f"@{cn}{index}"
            stem = work / f"{kind}-{index}"
            source = resolve_asset(slot["file"])
            if source is None:
                raise ValueError(f"Tela 找不到媒体架素材 {label}。")
            if kind == "images":
                ref = _prepare_image(slot, cfg, stem.with_suffix(".png"))
            elif kind == "videos":
                ref = _prepare_video(slot, cfg, source, stem.with_suffix(".mp4"), label)
            else:
                start, end = _slot_trim(slot)
                ref = str(stem.with_suffix(".wav"))
                args = ["-ss", str(start), "-i", str(source), "-map", "0:a:0", "-vn"]
                if end is not None:
                    args.extend(("-t", str(end - start)))
                _convert_media([*args, "-c:a", "pcm_s16le", ref], label)
            flags.extend(("--ref", ref))
    tags, _ = build_tag_map(cfg, False, False)
    return flags, tags


def _console_line(label, line):
    if line.strip():
        print(f"[Tela · {label}] {line}", flush=True)


class _TelaRun:
    """为提交本次任务的浏览器提供阶段状态和实际时钟。"""

    event = "banzhang.tela.run"

    def __init__(self, count):
        self.context = get_executing_context()
        self.server = PromptServer.instance
        self.client_id = getattr(self.server, "client_id", None)
        self.total = count
        self.started = time.monotonic()
        self.stage_started = self.started
        self.stage = 0
        self.durations = []
        self.estimates = [None] * count
        self.keys = [None] * count
        self.history = {}
        self.last_message = ""
        self.last_update = 0

    def set_estimate(self, stage, key, seconds):
        self.keys[stage - 1] = key
        self.estimates[stage - 1] = seconds or None

    def remember(self, stage, seconds):
        key = self.keys[stage - 1]
        if key:
            self.history[key] = seconds
            _eta_save(self.history)

    def tick(self):
        # 引擎采样期间不打日志，靠心跳让进度条和剩余时间继续走。
        self.emit("running", self.last_message)

    def emit(self, state, message="", *, force=False):
        now = time.monotonic()
        if message:
            self.last_message = str(message)
        if not self.context or not self.client_id or (not force and now - self.last_update < .35):
            return
        self.last_update = now
        progress = eta = None
        if self.estimates and all(self.estimates):
            total_est = sum(self.estimates)
            done_est = sum(self.estimates[:max(self.stage - 1, 0)])
            current = self.estimates[self.stage - 1] if 0 < self.stage <= self.total else 0.0
            if current:
                done_est += min(now - self.stage_started, current)
            if state == "success":
                progress, eta = 1.0, 0.0
            else:
                progress = min(done_est / total_est, 0.999)
                eta = round(max(total_est - done_est, 0.0), 1)
        self.server.send_sync(self.event, {
            "node": str(self.context.node_id), "prompt_id": self.context.prompt_id,
            "state": state, "stage": self.stage, "total_stages": self.total,
            "elapsed": round(now - self.started, 2),
            "stage_elapsed": round(now - self.stage_started, 2),
            "durations": list(self.durations),
            "progress": progress, "eta": eta,
            "message": re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", str(message))[:480],
        }, self.client_id)

    def begin_stage(self, stage, detail):
        self.stage = stage
        self.stage_started = time.monotonic()
        self.emit("running", detail, force=True)

    def finish_stage(self):
        elapsed = round(time.monotonic() - self.stage_started, 2)
        self.durations.append(elapsed)
        self.emit("running", "成片已校验", force=True)
        return elapsed


_ANSI_CTRL_RE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[()][0-9A-Za-z]|[=>78cM])")


class _KittyPreviewStream:
    """从 Tela stderr 流中剥离 Kitty 图形协议预览帧并转码为 JPEG，保留干净日志文本。"""

    def __init__(self, on_frame=None):
        self.on_frame = on_frame
        self._buf = ""
        self._frame_w = 0
        self._frame_h = 0
        self._frame_fmt = 24
        self._chunks = []

    def _emit_frame(self):
        if not self.on_frame or not self._chunks:
            return
        payload = "".join(self._chunks)
        w, h, fmt = self._frame_w, self._frame_h, self._frame_fmt
        self._chunks = []
        try:
            raw = base64.b64decode(payload)
            if fmt == 100:
                img = Image.open(io.BytesIO(raw)).convert("RGB")
                w, h = img.size
            elif w > 0 and h > 0:
                bpp = 4 if fmt == 32 else 3
                need = w * h * bpp
                if len(raw) < need:
                    return
                mode = "RGBA" if bpp == 4 else "RGB"
                img = Image.frombytes(mode, (w, h), raw[:need])
                if mode == "RGBA":
                    img = img.convert("RGB")
            else:
                return
            out = io.BytesIO()
            img.save(out, format="JPEG", quality=82)
            self.on_frame(base64.b64encode(out.getvalue()).decode("ascii"), w, h)
        except Exception:
            pass

    def _handle_apc(self, body):
        if not body.startswith("G"):
            return
        head, sep, data = body[1:].partition(";")
        if not sep:
            return
        params = {}
        for part in head.split(","):
            k, eq, v = part.partition("=")
            if eq:
                params[k] = v
        if "s" in params or "v" in params or params.get("a") == "T":
            self._frame_w = int(params.get("s") or 0)
            self._frame_h = int(params.get("v") or 0)
            self._frame_fmt = int(params.get("f") or 24)
            self._chunks = []
        if data:
            self._chunks.append(data)
        if params.get("m", "0") != "1":
            self._emit_frame()

    def feed(self, text, *, final=False):
        buf = self._buf + text
        out = []
        pos = 0
        while True:
            idx = buf.find("\x1b_", pos)
            if idx < 0:
                tail = buf[pos:]
                if not final and tail.endswith("\x1b"):
                    out.append(tail[:-1])
                    self._buf = "\x1b"
                else:
                    out.append(tail)
                    self._buf = ""
                break
            out.append(buf[pos:idx])
            end = buf.find("\x1b\\", idx + 2)
            if end < 0:
                if final:
                    self._buf = ""
                else:
                    self._buf = buf[idx:]
                break
            self._handle_apc(buf[idx + 2:end])
            pos = end + 2
        cleaned = _ANSI_CTRL_RE.sub("", "".join(out))
        return cleaned


_HUD_BLOCK_PREFIX_RE = re.compile(r"^\s*[▀▄█▌▐]{4,}\s*")


def _clean_hud_line(line):
    """剥离 Tela 终端 Sfumato HUD 行首的半块字符画，保留右侧真实状态文本。"""
    cleaned = _HUD_BLOCK_PREFIX_RE.sub("", line).strip()
    if not cleaned or not (set(cleaned) - set("▀▄█▌▐░▒▓ ")):
        return ""
    return cleaned


class _LiveLog:
    """读取正在追加的原始输出，保留跨读取边界的 UTF-8 字符、剥离预览流并保留干净短行。"""

    def __init__(self, label, *, log_file=None, on_preview=None):
        self.label = label
        self.log_file = log_file
        self.decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self.preview = _KittyPreviewStream(on_preview)
        self.remainder = ""

    def forward_bytes(self, raw, *, final=False, on_line=None):
        decoded = self.decoder.decode(raw, final=final)
        cleaned = self.preview.feed(decoded, final=final)
        text = self.remainder + cleaned
        lines = re.split(r"[\r\n]+", text)
        self.remainder = "" if final else lines.pop()
        emitted = []
        for line in lines:
            clean_line = _clean_hud_line(line)
            if clean_line:
                emitted.append(clean_line)
                _console_line(self.label, clean_line)
                if self.log_file:
                    self.log_file.write(clean_line + "\n")
                    self.log_file.flush()
        if on_line and emitted:
            on_line(emitted[-1])
        return bool(raw)


def _run(command, cwd, env, log, label, report=None, heartbeat=None, on_preview=None):
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    chunks = queue.Queue()

    def _pump(pipe):
        try:
            while True:
                data = pipe.read(65536)
                if not data:
                    break
                chunks.put(data)
        finally:
            chunks.put(None)

    with log.open("w", encoding="utf-8", errors="replace") as log_file:
        live = _LiveLog(label, log_file=log_file, on_preview=on_preview)
        with subprocess.Popen(command, cwd=cwd, env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, creationflags=flags) as proc:
            reader_t = threading.Thread(target=_pump, args=(proc.stdout,), daemon=True)
            reader_t.start()
            started = last_report = last_beat = time.monotonic()
            eof = False
            try:
                while True:
                    now = time.monotonic()
                    got = False
                    while not eof:
                        try:
                            data = chunks.get_nowait()
                        except queue.Empty:
                            break
                        if data is None:
                            eof = True
                            break
                        if live.forward_bytes(data, on_line=report):
                            got = True
                    if got:
                        last_report = now
                    elif now - last_report >= 15:
                        _console_line(label, f"Tela 仍在运行，阶段已用 {now - started:.0f} 秒")
                        last_report = now
                    if heartbeat and now - last_beat >= 1:
                        heartbeat()
                        last_beat = now
                    mm.throw_exception_if_processing_interrupted()
                    try:
                        result = proc.wait(timeout=0.25)
                        break
                    except subprocess.TimeoutExpired:
                        continue
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
                reader_t.join(timeout=2)
                while not chunks.empty():
                    data = chunks.get_nowait()
                    if data:
                        live.forward_bytes(data, on_line=report)
                live.forward_bytes(b"", final=True, on_line=report)
    if result:
        lines = [line for line in log.read_text(encoding="utf-8", errors="replace").splitlines() if line.strip()]
        tail = "\n".join(lines[-7:])
        lower_tail = tail.lower()
        hint = ""
        if "text encoder not found" in lower_tail:
            hint = "\n提示：请在「Tela 三采引擎」节点中手动选择已有的文本编码器文件，或将官方 H3 文本编码器放入 text_encoders 目录。"
        elif "vae" in lower_tail and "not found" in lower_tail:
            hint = "\n提示：请在「Tela 三采引擎」节点中手动选择已有的视频/音频 VAE 文件，或将其放入 vae 目录。"
        raise RuntimeError("Tela 执行失败，完整日志：%s\n%s%s" % (log, tail, hint))


def _verify_clip(file, width, height, frames, *, flexible_size=False):
    ffprobe = find_ffprobe()
    if not ffprobe:
        raise RuntimeError("找不到 ffprobe，无法校验 Tela 成片。")
    data = json.loads(subprocess.check_output(
        [ffprobe, "-v", "error", "-show_entries",
         "stream=codec_type,width,height,nb_frames,duration,r_frame_rate", "-of", "json", str(file)],
        timeout=20, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0))
    streams = {s["codec_type"]: s for s in data["streams"]}
    v, a = streams.get("video", {}), streams.get("audio", {})
    vw, vh = int(v.get("width") or 0), int(v.get("height") or 0)
    size_ok = (vw >= width and vh >= height) if flexible_size else ((vw, vh) == (width, height))
    if (not size_ok
            or (int(v.get("nb_frames") or 0), v.get("r_frame_rate")) != (frames, "24/1")
            or abs(float(a.get("duration", 0)) - frames / 24) > 0.12):
        raise RuntimeError("Tela 成片尺寸、帧数或音轨时长校验失败。")


def _verify_latent_file(file):
    path = Path(file)
    if not path.is_file() or path.stat().st_size < 64:
        raise RuntimeError("Tela 潜空间接力文件缺失或内容为空。")
    with path.open("rb") as fh:
        header_len = int.from_bytes(fh.read(8), "little")
    if header_len <= 2 or header_len > path.stat().st_size:
        raise RuntimeError("Tela 潜空间接力文件头校验失败。")


def _lora_settings(settings):
    raw = settings.get("lora_stack", "")
    if raw == "":
        return [(settings["lora"], settings["strength"])] if (
            settings["lora"] != NONE and settings["strength"]) else []
    try:
        rows = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("Tela 的 LoRA 列表格式有误。") from exc
    if not isinstance(rows, list) or len(rows) > MAX_LORAS:
        raise ValueError(f"Tela 最多可设置 {MAX_LORAS} 条 LoRA。")
    jobs = []
    seen = set()
    for i, row in enumerate(rows, 1):
        if not isinstance(row, dict) or type(row.get("on")) is not bool:
            raise ValueError(f"Tela 第 {i} 条 LoRA 的启用状态无效。")
        if not row["on"]:
            continue
        strength = row.get("strength")
        if type(strength) not in (int, float) or not 0 <= strength <= 2:
            raise ValueError(f"Tela 第 {i} 条 LoRA 的强度必须在 0 至 2 之间。")
        if not strength:
            continue
        name = row.get("file")
        if not isinstance(name, str) or not name or name == NONE:
            raise ValueError(f"请给 Tela 第 {i} 条 LoRA 选择文件。")
        if name in seen:
            raise ValueError(f"Tela 的 LoRA 重复启用：{name}")
        seen.add(name)
        jobs.append((name, strength))
    return jobs


def _stage_options(settings, work):
    model = settings["model"]
    if model not in _choices("diffusion_models"):
        raise ValueError("请在 Tela 节点选择低模。")
    model_path = _weight_path(folder_paths.get_full_path("diffusion_models", model),
                       work / "checkpoint.safetensors")
    loras = []
    notes = []
    for i, (lora, strength) in enumerate(_lora_settings(settings), 1):
        if lora not in _choices("loras"):
            raise ValueError(f"Tela 找不到所选 LoRA：{lora}")
        path = _weight_path(folder_paths.get_full_path("loras", lora), work / f"lora-{i}.safetensors")
        path, skipped, examples, dequantized = stage_compatible_lora(
            path, work / f"lora-{i}-compat.safetensors")
        if skipped:
            notes.append(f"LoRA「{lora}」有 {skipped} 个目标 Tela 不支持（如 {examples[0]}），"
                         "已自动跳过，其余目标正常生效。")
        if dequantized:
            notes.append(f"LoRA「{lora}」为自家量化格式（NF4/int8），已按原生加载器同款公式"
                         "反量化成 fp16 供 Tela 使用，无新增损失。")
        loras.append((lora, strength, path))
    return model_path, loras, notes


def _sampling_options(settings):
    sampler = settings.get("sampler", SAMPLERS[0])
    scheduler = settings.get("scheduler", SCHEDULERS[0])
    if sampler not in SAMPLERS or scheduler not in SCHEDULERS:
        raise ValueError("Tela 的采样器或调度器无效，请重新选择。")
    raw = settings.get("custom_sigmas", "").strip()
    if not raw:
        return sampler, scheduler, settings["steps"], []
    try:
        sigmas = [float(value) for value in re.split(r"[\s,，]+", raw)]
    except ValueError as exc:
        raise ValueError("自定义 Sigma 只能填写数字，使用逗号或空格分隔。") from exc
    if (not 2 <= len(sigmas) <= 81 or sigmas[-1] != 0
            or any(not math.isfinite(v) or not 0 <= v <= 1 for v in sigmas)
            or any(a <= b for a, b in zip(sigmas, sigmas[1:]))):
        raise ValueError("自定义 Sigma 须填 2 至 81 个 0 到 1 的数，严格递减并以 0 结尾。")
    return sampler, scheduler, len(sigmas) - 1, sigmas


_OFFICIAL_TEXT_ENCODERS_LOW_VRAM = (
    "qwen3vl_32b_minimax_h3_int4.safetensors",
    "qwen3vl_32b_minimax_h3_int8_convrot.safetensors",
    "qwen3vl_32b_minimax_h3_bf16.safetensors",
)
_OFFICIAL_TEXT_ENCODERS_DEFAULT = (
    "qwen3vl_32b_minimax_h3_int8_convrot.safetensors",
    "qwen3vl_32b_minimax_h3_int4.safetensors",
    "qwen3vl_32b_minimax_h3_bf16.safetensors",
)
_OFFICIAL_VIDEO_VAES = (
    "minimax_h3_video_vae_int8_convrot.safetensors",
    "minimax_h3_video_vae_fp16.safetensors",
)
_OFFICIAL_AUDIO_VAES = (
    "minimax_h3_audio_vae_fp32.safetensors",
)


def _match_official_asset(category, whitelist):
    """在 ComfyUI 全量模型目录（含 extra-model-paths-config 与子目录）中仅按 Tela 官方精确文件名匹配。"""
    by_base = {}
    for rel in _choices(category):
        base = Path(rel).name.lower()
        if base not in by_base:
            by_base[base] = rel
    for target in whitelist:
        rel = by_base.get(target.lower())
        if rel:
            full = folder_paths.get_full_path(category, rel)
            if full and Path(full).is_file():
                return full
    return None


def _asset_args(settings, vram_gb=0.0):
    args = []
    text_whitelist = (
        _OFFICIAL_TEXT_ENCODERS_LOW_VRAM
        if 0 < float(vram_gb or 0.0) < 12.0
        else _OFFICIAL_TEXT_ENCODERS_DEFAULT
    )
    specs = (
        ("text_encoder", "--text-encoder", "text_encoders", "文本编码器", text_whitelist),
        ("video_vae", "--video-vae", "vae", "视频 VAE", _OFFICIAL_VIDEO_VAES),
        ("audio_vae", "--audio-vae", "vae", "音频 VAE", _OFFICIAL_AUDIO_VAES),
    )
    for key, flag, category, label, whitelist in specs:
        name = settings.get(key, AUTO)
        if name == AUTO:
            matched = _match_official_asset(category, whitelist)
            if matched:
                args += [flag, str(matched)]
            continue
        if name not in _choices(category):
            raise ValueError(f"Tela 找不到所选{label}：{name}")
        # 显式绝对路径绕过引擎的模型根搜索，子目录和中文路径都可直接加载。
        args += [flag, str(folder_paths.get_full_path(category, name))]
    return args


def _spark_options(settings):
    spark = settings.get("spark") is True
    topk = settings.get("spark_topk", 0.2)
    warmup = settings.get("spark_warmup", 0.2)
    if type(topk) not in (int, float) or not 0 < topk < 1:
        raise ValueError("Tela 稀疏保留比例必须在 0 到 1 之间（不含端点）。")
    if type(warmup) not in (int, float) or not 0 <= warmup <= 1:
        raise ValueError("Tela 稀疏热身比例必须在 0 到 1 之间。")
    args = ["--spark", "on" if spark else "off"]
    if spark:
        args += ["--spark-topk", str(topk), "--spark-warmup", str(warmup)]
    return args, {"spark": spark, "spark_topk": topk, "spark_warmup": warmup}


def _vram_options(settings):
    budget = settings.get("vram_budget", AUTO)
    if budget not in VRAM_BUDGETS:
        raise ValueError("Tela 显存预算档位无效。")
    args = [] if budget == AUTO else ["--vram-budget", budget]
    return args, {"vram_budget": budget}


def _extra_options(settings, exe=None):
    upscaler = settings.get("upscaler", OFF)
    if upscaler not in UPSCALERS:
        raise ValueError("Tela 内置超分选项无效。")
    quant_dit = settings.get("quant_dit", AUTO)
    if quant_dit not in QUANT_DITS:
        raise ValueError("Tela DiT 量化精度选项无效。")
    window_frames = int(settings.get("window_frames", 0) or 0)
    window_overlap = int(settings.get("window_overlap", 22) or 0)
    window_blend = settings.get("window_blend", "auto")
    if window_frames < 0 or window_overlap < 0 or window_blend not in WINDOW_BLENDS:
        raise ValueError("Tela 长视频窗口参数无效。")
    ref_tokens = settings.get("ref_tokens", "full")
    ref_cache = settings.get("ref_cache", "auto")
    if ref_tokens not in REF_TOKENS or ref_cache not in REF_CACHES:
        raise ValueError("Tela 参考压缩或缓存选项无效。")
    facefix = settings.get("facefix", OFF)
    if facefix not in FACEFIX_MODES:
        raise ValueError("Tela 修脸增强选项无效。")
    spectral = settings.get("spectral", OFF)
    if spectral not in SPECTRAL_MODES:
        raise ValueError("Tela 谱扩散提速选项无效。")
    step_cache = settings.get("step_cache", OFF)
    if step_cache not in STEP_CACHES:
        raise ValueError("Tela 步缓存加速选项无效。")
    guidance = settings.get("guidance", OFF)
    if guidance not in GUIDANCE_MODES:
        raise ValueError("Tela 画质引导选项无效。")
    latent_upscaler = settings.get("latent_upscaler", OFF)
    valid_lu = _latent_upscaler_choices()
    if latent_upscaler not in valid_lu:
        if latent_upscaler in _choices("latent_upscale_models") and not _is_tela_latent_upscaler(latent_upscaler):
            raise ValueError(
                f"所选潜空间放大模型「{latent_upscaler}」缺少 conv_in.weight（属于 2D 模型），"
                "Tela 仅支持 3D 潜空间放大模型，请改选 3D 模型或设为关闭。"
            )
        raise ValueError(f"Tela 找不到所选潜空间放大模型：{latent_upscaler}")
    if latent_upscaler != OFF and upscaler != OFF:
        raise ValueError("Tela 潜空间放大不能与像素超分（upscaler）同时开启，请关闭其中一项。")
    if latent_upscaler != OFF and facefix == "开启":
        raise ValueError("Tela 潜空间放大不能与修脸增强（facefix）同时开启，请关闭其中一项。")
    video_codec = settings.get("video_codec", AUTO)
    if video_codec not in VIDEO_CODECS:
        raise ValueError("Tela 成片编码器选项无效。")
    plato_key = settings.get("plato_key", NONE)
    args = []
    if quant_dit != AUTO:
        args += ["--quant", f"dit={quant_dit}"]
    if plato_key not in (None, "", NONE):
        args += ["--plato-key", str(_plato_path(plato_key))]
    if window_frames > 0:
        args += ["--window-frames", str(window_frames),
                 "--window-overlap", str(window_overlap),
                 "--window-blend", window_blend]
    if ref_tokens != "full":
        args += ["--ref-tokens", ref_tokens]
    if ref_cache != "auto":
        args += ["--ref-cache", ref_cache]
    if facefix == "开启":
        if exe is None or _tela_supports_flag(exe, "--facefix"):
            args.append("--facefix")
        else:
            _console_line("高级", "当前 Tela 版本不支持 --facefix，已自动忽略（请更新至最新版）。")
    if spectral != OFF:
        if exe is None or _tela_supports_flag(exe, "--spectral"):
            args += ["--spectral", spectral]
        else:
            _console_line("高级", "当前 Tela 版本不支持 --spectral，已自动忽略（请更新至最新版）。")
    if step_cache != OFF:
        if exe is None or _tela_supports_flag(exe, "--step-cache"):
            args += ["--step-cache", step_cache]
        else:
            _console_line("高级", "当前 Tela 版本不支持 --step-cache，已自动忽略（请更新至最新版）。")
    if guidance != OFF:
        if exe is None or _tela_supports_flag(exe, "--guidance"):
            args += ["--guidance", guidance]
        else:
            _console_line("高级", "当前 Tela 版本不支持 --guidance，已自动忽略（请更新至最新版）。")
    record = {
        "upscaler": upscaler, "plato_key": plato_key or NONE, "quant_dit": quant_dit,
        "window_frames": window_frames, "window_overlap": window_overlap,
        "window_blend": window_blend, "ref_tokens": ref_tokens, "ref_cache": ref_cache,
        "facefix": facefix, "spectral": spectral, "step_cache": step_cache,
        "guidance": guidance, "latent_upscaler": latent_upscaler, "video_codec": video_codec,
    }
    return args, upscaler, record


def _stage_steps(settings, stage, base_steps, base_sigmas):
    if stage == 1:
        return base_steps, base_sigmas
    override = int(settings.get(f"steps_{stage}", 0) or 0)
    if override > 0:
        return override, []
    return base_steps, base_sigmas


def _file_stamp(path):
    try:
        info = os.stat(path)
    except (OSError, TypeError):
        return "missing"
    return f"{info.st_mtime_ns}:{info.st_size}"


def _eta_key(frames, steps, width, height, sampler, scheduler, mode, spark, budget, denoise, stage):
    return "|".join(str(value) for value in (
        frames, steps, width, height, sampler, scheduler, mode, spark, budget, denoise, stage))


def _eta_file():
    return Path(folder_paths.get_user_directory()).resolve() / "tools" / "tela" / "eta_history.json"


def _eta_save(history):
    path = _eta_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(history, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def _eta_bootstrap():
    """历史耗时库为空时，从已有成片日志回填，让老规格首跑也有估算。"""
    root = Path(folder_paths.get_output_directory()) / "tela"
    try:
        directories = sorted((entry for entry in root.iterdir() if entry.is_dir()),
                             key=lambda entry: entry.stat().st_mtime, reverse=True)[:30]
    except OSError:
        return {}
    history = {}
    for directory in directories:
        try:
            record = json.loads((directory / "logs" / "采样参数.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(record, dict):
            continue
        for index, stage in enumerate(record.get("stages") or [], 1):
            seconds = stage.get("elapsed_seconds")
            if not isinstance(seconds, (int, float)) or seconds <= 0:
                continue
            key = _eta_key(stage.get("frames"), stage.get("requested_steps"), stage.get("width"),
                           stage.get("height"), record.get("sampler"), record.get("scheduler"),
                           record.get("director_mode"), bool(record.get("spark")),
                           record.get("vram_budget") or AUTO, stage.get("denoise"), index)
            history.setdefault(key, float(seconds))
    return history


def _eta_load():
    try:
        history = json.loads(_eta_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        history = {}
    if not isinstance(history, dict):
        history = {}
    history = {key: float(value) for key, value in history.items()
               if isinstance(value, (int, float)) and value > 0}
    if not history:
        history = _eta_bootstrap()
        if history:
            _eta_save(history)
    return history


def _driver_audio_path(name, cid, work):
    """读取导演台音频轴为当前段切好的驱动音频（meta['bzsa.driver'][cid]），转 WAV 供 --audio 使用。"""
    if not name or not cid:
        return None
    try:
        directory = csglide_store.chain_dir(name)
        if not directory or not csglide_store.has_db(directory):
            return None
        conn = csglide_store._connect(directory, create=False)
        if conn is None:
            return None
        info = (csglide_store._meta_get(conn, "bzsa.driver", {}) or {}).get(cid)
    except Exception as exc:
        _console_line("音频轴", f"读取驱动音频档案失败，回退自由生成音轨：{exc}")
        return None
    if not isinstance(info, dict) or int(info.get("v") or 0) != 1 or not info.get("file"):
        return None
    source = resolve_asset(str(info["file"]))
    if source is None:
        _console_line("音频轴", f"找不到驱动音频文件 {info['file']}，回退自由生成音轨。")
        return None
    wav = work / "driver.wav"
    _convert_media(["-i", str(source), "-map", "0:a:0", "-vn", "-c:a", "pcm_s16le", str(wav)], "音频轴驱动")
    _console_line("音频轴", f"已接入时间轴驱动音频：{Path(source).name}")
    return wav


_TELA_HELP_CACHE = {}


def _tela_help_text(exe):
    """缓存当前 Tela 可执行文件的 --help 输出，供各类新版参数按实际能力安全下发。"""
    key = str(exe)
    if key in _TELA_HELP_CACHE:
        return _TELA_HELP_CACHE[key]
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        out = subprocess.check_output(
            [key, "--help"], stderr=subprocess.STDOUT, timeout=10, creationflags=flags
        ).decode("utf-8", "replace")
    except Exception:
        out = ""
    _TELA_HELP_CACHE[key] = out
    return out


def _tela_supports_flag(exe, flag):
    return flag in _tela_help_text(exe)


def _tela_supports_extend(exe):
    """检测当前 Tela 可执行文件是否支持原生 --extend 参数（v0.5.25+）。"""
    return _tela_supports_flag(exe, "--extend")


def _video_has_audio(source_path):
    ffprobe = find_ffprobe()
    if not ffprobe:
        return False
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        out = subprocess.check_output(
            [ffprobe, "-v", "error", "-select_streams", "a",
             "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(source_path)],
            timeout=15, creationflags=flags,
        ).decode("utf-8", "replace").strip()
        return bool(out)
    except Exception:
        return False


def _resolve_video_source(ref):
    if not ref:
        return None
    direct = Path(str(ref))
    if direct.is_file():
        return direct
    found = resolve_asset(str(ref))
    return Path(found) if found and Path(found).is_file() else None


def _slice_extend_clip(source_ref, out_path, count, *, from_tail, include_audio, label, start_hint=0.0):
    """精确切出头部或尾部 count 帧标准 24fps 视频供 Tela --extend 使用，返回 (路径, 实际帧数, 是否含音轨)。"""
    source_path = _resolve_video_source(source_ref)
    if source_path is None:
        raise ValueError(f"Tela 找不到 {label} 所需的源视频：{source_ref}")
    count = max(1, int(count))
    has_audio = bool(include_audio) and _video_has_audio(source_path)
    if from_tail:
        tail = _load_video_tail(str(source_path), count, float(start_hint or 0.0))
        if tail is None or len(tail) == 0:
            raise ValueError(f"Tela 无法读取 {label} 尾部视频帧：{source_path}")
        actual_n = int(len(tail))
        _, height, width, _ = tail.shape
        dur = actual_n / 24.0
        args = ["-f", "rawvideo", "-pixel_format", "rgb24", "-video_size", f"{width}x{height}",
                "-framerate", "24", "-i", "pipe:0"]
        if has_audio:
            args.extend(("-sseof", f"-{dur:.4f}", "-i", str(source_path),
                         "-map", "0:v:0", "-map", "1:a:0",
                         "-t", f"{dur:.4f}", "-c:a", "aac", "-b:a", "192k"))
        else:
            args.extend(("-map", "0:v:0", "-an"))
        args.extend(("-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "fast", "-crf", "12", str(out_path)))
        _convert_media(args, label, tail[:actual_n])
        return out_path, actual_n, has_audio
    dur = count / 24.0
    args = ["-i", str(source_path), "-map", "0:v:0", "-frames:v", str(count), "-r", "24"]
    if has_audio:
        args.extend(("-map", "0:a:0", "-t", f"{dur:.4f}", "-c:a", "aac", "-b:a", "192k"))
    else:
        args.append("-an")
    args.extend(("-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "fast", "-crf", "12", str(out_path)))
    _convert_media(args, label)
    actual_n = _video_frame_count(out_path) or count
    return out_path, min(count, actual_n), has_audio


def _video_frame_count(path):
    ffprobe = find_ffprobe()
    if not ffprobe:
        return 0
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        out = subprocess.check_output(
            [ffprobe, "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=nb_frames", "-of", "csv=p=0", str(path)],
            timeout=15, creationflags=flags,
        ).decode("utf-8", "replace").strip()
        return int(out) if out.isdigit() else 0
    except Exception:
        return 0


def _cont_extend_args(cfg, name, cid, frames, work, exe, has_first_frame, has_driver_audio):
    """多段续接桥接：新版 Tela 使用原生 --extend 多帧运动+声音续写，旧版自动回退尾帧 --first-frame。"""
    cont = cfg.get("cont") or {}
    cont_file = str(cont.get("file") or "").strip()
    wants_cont = bool(cont_file or cont.get("latent_file"))
    if not wants_cont:
        return []
    if has_first_frame:
        _console_line("续接", "本段已显式指定首帧，保留用户首帧。")
        return []
    if not cont_file and name and cid:
        try:
            from .. import csglide_chain as chain
            rows = (chain.film_summary(name).get("clips") or [])
            idx = next((i for i, r in enumerate(rows) if str(r.get("id") or "") == str(cid)), -1)
            if idx > 0:
                prev = rows[idx - 1]
                cont_file = str(prev.get("file") or prev.get("path") or "").strip()
        except Exception:
            cont_file = ""
    if not cont_file:
        raise ValueError("Tela 多段续接找不到上一段成片视频，请先生成上一段或关闭续拍。")
    if _tela_supports_extend(exe):
        req_frames = int(cont.get("frames") or 0) or 19
        max_extend = max(1, int(frames) - 17)
        target_n = max(1, min(req_frames, max_extend))
        want_audio = bool(cont.get("audio")) and not has_driver_audio
        clip_path, actual_n, with_audio = _slice_extend_clip(
            cont_file, work / "cont_extend.mp4", target_n,
            from_tail=True, include_audio=want_audio, label="多段续接",
            start_hint=float(cont.get("start") or 0.0),
        )
        suffix = "" if with_audio else ":no-audio"
        audio_desc = "含音轨" if with_audio else "仅画面"
        _console_line("续接", f"已切取上一段尾部 {actual_n} 帧启用 Tela 原生运动续写（--extend，{audio_desc}）。")
        return ["--extend", f"{clip_path}:{actual_n}{suffix}"]
    tail = _load_video_tail(cont_file, 1, float(cont.get("start") or 0.0))
    if tail is None or len(tail) == 0:
        raise ValueError(f"Tela 无法读取上一段成片尾帧：{cont_file}")
    path = _save_frame(tail[-1:], work / "cont_first.png")
    _console_line("续接", "当前 Tela 版本不支持 --extend，已回退上一段尾帧作为首帧续接。")
    return ["--first-frame", str(path)]


def _current_clip_video(name, cid):
    """查找当前段在导演台档案中已生成的最新成片（优先 s3 -> s2 -> s1 -> 摘要行）。"""
    if not name or not cid:
        return None
    from .. import csglide_chain as chain
    for stage in ("s3", "s2", "s1"):
        p = chain.clip_film_resolve(name, cid, stage)
        if p and os.path.isfile(p):
            return Path(p)
    try:
        rows = (chain.film_summary(name).get("clips") or [])
        row = next((r for r in rows if str(r.get("id") or "") == str(cid)), None)
        if row:
            cand = str(row.get("file") or row.get("path") or "").strip()
            found = _resolve_video_source(cand)
            if found:
                return found
    except Exception:
        pass
    return None


def _pin_extend_args(cfg, name, cid, frames, work, exe, has_head_anchor, has_last_frame, has_driver_audio):
    """头尾保留重拍桥接：利用 Tela --extend 精确锚定本段既有成片的头部和/或尾部帧。"""
    route = cfg.get("chain") or {}
    pin_head = int(route.get("pin_head") or 0)
    pin_tail = int(route.get("pin_tail") or 0)
    if pin_head <= 0 and pin_tail <= 0:
        return []
    if not _tela_supports_extend(exe):
        _console_line("钉帧", "当前 Tela 版本不支持 --extend，头尾保留重拍将按正常整段生成（请更新 Tela）。")
        return []
    if pin_head + pin_tail >= frames:
        raise ValueError(f"头尾保留帧数之和（{pin_head} + {pin_tail}）必须小于本段总帧数（{frames}）。")
    src = _current_clip_video(name, cid)
    if src is None:
        raise ValueError("头尾保留重拍需要本段已有成片档案，请先正常生成一次本段。")
    flags = []
    notes = []
    if pin_head > 0:
        if has_head_anchor:
            _console_line("钉帧", "本段已有首帧或续拍锚定，跳过头部保留。")
        else:
            head_path, actual_h, with_audio = _slice_extend_clip(
                src, work / "pin_head.mp4", pin_head,
                from_tail=False, include_audio=not has_driver_audio, label="头保留重拍",
            )
            suffix = "" if with_audio else ":no-audio"
            flags.extend(("--extend", f"{head_path}:{actual_h}{suffix}"))
            notes.append(f"头保留 {actual_h} 帧")
    if pin_tail > 0:
        if has_last_frame:
            _console_line("钉帧", "本段已显式指定尾帧，跳过尾部保留。")
        else:
            tail_path, actual_t, with_audio = _slice_extend_clip(
                src, work / "pin_tail.mp4", pin_tail,
                from_tail=True, include_audio=not has_driver_audio, label="尾保留重拍",
            )
            at_idx = max(0, int(frames) - actual_t)
            suffix = "" if with_audio else ":no-audio"
            flags.extend(("--extend", f"{tail_path}:{actual_t}:at={at_idx}{suffix}"))
            notes.append(f"尾保留 {actual_t} 帧（@第 {at_idx} 帧）")
    if notes:
        _console_line("钉帧", "已启用 Tela 头尾保留重拍：" + " + ".join(notes))
    return flags


def _clear_tail_trim(name, cid):
    if not name or not cid:
        return
    try:
        from .. import csglide_chain as chain
        chain.update_clip(name, cid, {"tail_trim_frames": 0})
    except Exception:
        pass


def _tail_cont_extend_args(name, cid, frames, head_overlap, work, exe, has_tail_anchor, has_driver_audio):
    """夹心段尾锚定向前续拍：自动检测右侧紧邻已成片段，切取开头 N 帧传 --extend :at= 并同步 tail_trim_frames。"""
    if not name or not cid:
        return []
    try:
        from .. import csglide_chain as chain
        ch = chain.load_chain(name) or {}
        order = list(ch.get("order") or [])
        if cid not in order:
            return []
        idx = order.index(cid)
        if idx >= len(order) - 1:
            _clear_tail_trim(name, cid)
            return []
        next_cid = order[idx + 1]
        next_meta = chain.load_clip(name, next_cid) or {}
    except Exception:
        return []

    next_film = str(next_meta.get("film") or "").strip()
    if not next_film or not os.path.isfile(next_film) or bool(next_meta.get("unlink_prev")):
        _clear_tail_trim(name, cid)
        return []

    raw_tail = next_meta.get("trim_frames")
    if raw_tail is None or (int(raw_tail or 0) <= 0 and next_meta.get("source") == "imported"):
        tail_want = 22
    else:
        tail_want = int(raw_tail or 0)
    if tail_want <= 0:
        _clear_tail_trim(name, cid)
        return []

    if has_tail_anchor:
        _clear_tail_trim(name, cid)
        _console_line("向前续拍", "本段已显式指定尾帧或尾保留重拍，跳过右侧尾锚定。")
        return []

    if not _tela_supports_extend(exe):
        _clear_tail_trim(name, cid)
        _console_line("向前续拍", "当前 Tela 版本不支持 --extend，无法启用右侧尾锚定向前续拍（请更新 Tela）。")
        return []

    max_tail = max(0, int(frames) - int(head_overlap or 0) - 17)
    if max_tail < MIN_REF_FRAMES:
        _clear_tail_trim(name, cid)
        _console_line("向前续拍", "当前段剩余可生成帧数不足，跳过右侧尾锚定。")
        return []

    target_n = min(tail_want, max_tail)
    if target_n < MIN_REF_FRAMES:
        _clear_tail_trim(name, cid)
        return []

    clip_path, actual_n, with_audio = _slice_extend_clip(
        next_film, work / "tail_cont_extend.mp4", target_n,
        from_tail=False, include_audio=not has_driver_audio, label="尾锚定向前续拍",
    )
    if actual_n < MIN_REF_FRAMES:
        _clear_tail_trim(name, cid)
        _console_line("向前续拍", f"右侧段可用帧数不足 {MIN_REF_FRAMES} 帧，跳过尾锚定。")
        return []

    at_idx = max(0, int(frames) - actual_n)
    suffix = "" if with_audio else ":no-audio"
    try:
        from .. import csglide_chain as chain
        chain.update_clip(name, cid, {"tail_trim_frames": int(actual_n)})
    except Exception:
        pass
    audio_desc = "含音轨" if with_audio else "仅画面"
    _console_line("向前续拍", f"已锚定右侧段 {next_cid} 开头 {actual_n} 帧（@第 {at_idx} 帧，{audio_desc}），拼接时自动裁去尾部重叠。")
    return ["--extend", f"{clip_path}:{actual_n}:at={at_idx}{suffix}"]


def _resolve_first_take_archive(name, cid, take):
    """解析导演台指定 take 的一采成片档案路径，供沿用一采直接进入二采使用。"""
    from .. import csglide_chain as chain
    meta = chain.load_clip(name, cid) or {}
    tp = meta.get("take_params") or {}
    films = (tp.get(str(take)) or {}).get("films") or {}
    for key in ("s1", "1", "first"):
        cand = str(films.get(key) or "").strip()
        if cand and os.path.isfile(cand):
            return Path(cand)
    exact = chain.clip_film(name, cid, take, "s1")
    if exact and os.path.isfile(exact):
        return Path(exact)
    fallback = chain.clip_film_resolve(name, cid, "s1")
    if fallback and os.path.isfile(fallback):
        return Path(fallback)
    raise ValueError(f"找不到段 {cid}（take {take}）的一采成片档案，请先完整运行一次一采。")


def _board_pin_args(name, cid, frames, existing_flags, work):
    """图片轴桥接：把落在当前段 [clip_from, clip_to) 内的图片锚映射为首/尾帧或 --ref + --pins。"""
    if not name or not cid:
        return []
    try:
        from .. import csglide_chain as chain
        entries = chain.board_of(name)
        if not entries:
            return []
        rows = (chain.film_summary(name).get("clips") or [])
        row = next((r for r in rows if str(r.get("id") or "") == str(cid)), None)
        if row is None:
            return []
        cf = int(row.get("clip_from") or 0)
        ct = int(row.get("clip_to") or cf)
    except Exception as exc:
        _console_line("图片轴", f"读取分镜轨失败，本次不挂图片锚：{exc}")
        return []
    has_first = "--first-frame" in existing_flags
    has_last = "--last-frame" in existing_flags
    used = set()
    if has_first:
        used.add(0)
    if has_last:
        used.add(frames - 1)
    # 统计已有 --ref 的图片槽位数（--pins 与每个 --ref 图片按位置一一对应）
    existing_ref_imgs = 0
    for i, tok in enumerate(existing_flags):
        if tok == "--ref" and i + 1 < len(existing_flags):
            ref_val = existing_flags[i + 1].split(":")[0].lower()
            if ref_val.endswith((".png", ".jpg", ".jpeg", ".webp")):
                existing_ref_imgs += 1
    extra_flags = []
    pin_refs = []
    pin_indices = []
    for idx, ent in enumerate(entries, 1):
        at = int(ent.get("at") or 0)
        if not (cf <= at < ct):
            continue
        local = max(0, min(frames - 1, at - cf))
        if local in used:
            orig = local
            while local in used and local < frames:
                local += 1
            if local >= frames:
                local = orig - 1
                while local in used and local >= 0:
                    local -= 1
            if local < 0 or local >= frames:
                continue
        img_file = ent.get("file")
        if not img_file:
            continue
        try:
            frame = load_image(img_file)
            saved = _save_frame(frame, work / f"board-{idx}.png")
        except Exception as exc:
            _console_line("图片轴", f"跳过无法读取的分镜图 {img_file}：{exc}")
            continue
        used.add(local)
        if local == 0 and not has_first:
            extra_flags.extend(("--first-frame", str(saved)))
            has_first = True
        elif local == frames - 1 and not has_last:
            extra_flags.extend(("--last-frame", str(saved)))
            has_last = True
        else:
            pin_refs.extend(("--ref", str(saved)))
            pin_indices.append(str(local))
    if pin_indices:
        pins = ["none"] * existing_ref_imgs + pin_indices
        extra_flags.extend(pin_refs)
        extra_flags.extend(("--pins", ",".join(pins)))
    if extra_flags:
        total = (1 if (has_first and "--first-frame" in extra_flags) else 0) + (
            1 if (has_last and "--last-frame" in extra_flags) else 0) + len(pin_indices)
        _console_line("图片轴", f"已接入 {total} 张分镜关键帧锚点。")
    return extra_flags


def _lora_apply_mode(settings):
    """官方限制：预量化 INT4/NVFP4 底模与 w4a8/nvfp4 量化模式需使用 :branch，INT8/BF16 用 :fold。"""
    quant = settings.get("quant_dit", AUTO)
    if quant in ("w4a8", "w4a4", "nvfp4", "nvfp4a8"):
        return "branch"
    if re.search(r"[-_](?:int4|nvfp4)\b", str(settings.get("model") or ""), re.I):
        return "branch"
    return "fold"


def _render_stages(settings, cfg, work, exe, log_dir, run, first_frame, last_frame,
                   name="", cid="", resume_s1_path=None):
    sampler, scheduler, steps, sigmas = _sampling_options(settings)
    model, loras, lora_notes = _stage_options(settings, work)
    for note in lora_notes:
        print("[Tela · LoRA]", note)
        run.emit("preparing", note, force=True)
    spark_args, spark_record = _spark_options(settings)
    vram_args, vram_record = _vram_options(settings)
    extra_args, upscaler, extra_record = _extra_options(settings, exe=exe)
    keyframes = _keyframe_args(cfg, first_frame, last_frame, work)
    ref_args, prompt = _reference_args(cfg, work, keyframes)
    width = max(32, int(cfg["width"]) // 32 * 32)
    height = max(32, int(cfg["height"]) // 32 * 32)
    frames = int(cfg["length"])
    if frames < 5 or (frames - 5) % 17:
        raise ValueError("Tela 三采要求导演台帧数符合 17n+5，请检查段落时长。")
    # 导演台五大能力桥接：音频轴驱动 / 向后运动续接 / 头尾保留重拍 / 夹心段向前续拍 / 图片轴关键帧
    driver_wav = _driver_audio_path(name, cid, work)
    ref_args = list(ref_args)
    if not resume_s1_path:
        cont_flags = _cont_extend_args(
            cfg, name, cid, frames, work, exe, "--first-frame" in ref_args, bool(driver_wav)
        )
        ref_args += cont_flags
        head_overlap = 0
        if len(cont_flags) >= 2 and cont_flags[0] == "--extend":
            parts = cont_flags[1].rsplit(":", 2)
            for tok in reversed(parts):
                if tok.isdigit():
                    head_overlap = int(tok)
                    break
        has_head_anchor = ("--first-frame" in ref_args) or bool(cont_flags)
        pin_flags = _pin_extend_args(
            cfg, name, cid, frames, work, exe, has_head_anchor, "--last-frame" in ref_args, bool(driver_wav)
        )
        ref_args += pin_flags
        has_tail_anchor = ("--last-frame" in ref_args) or any(":at=" in tok for tok in pin_flags)
        ref_args += _tail_cont_extend_args(
            name, cid, frames, head_overlap, work, exe, has_tail_anchor, bool(driver_wav)
        )
        ref_args += _board_pin_args(name, cid, frames, ref_args, work)
    prompt_path = work / "prompt.txt"
    prompt_path.write_text(prompt or "A continuous cinematic shot.", encoding="utf-8")
    env = media_env()
    seed = settings["noise_seed_value"]
    lora_mode = _lora_apply_mode(settings)
    # 先卸载 ComfyUI 驻留模型再测量实时剩余显存与内存，确保智能预算吃满真实可用空间。
    mm.unload_all_models()
    mm.soft_empty_cache()
    opt_args, opt_record, opt_summary = build_optimizer_args(
        settings, supports_refiner_host=_tela_supports_flag(exe, "--refiner-residency")
    )
    relay_mode = opt_record["relay_mode"]
    _console_line("优化", opt_summary)
    asset_args = _asset_args(settings, vram_gb=float(opt_record.get("gpu_vram_free_gb") or opt_record.get("gpu_vram_gb") or 0.0))
    progress = ProgressBar(run.total)
    outputs = []
    log_path = log_dir / "采样参数.json"
    record = {"model": settings["model"], "seed": seed, "sampler": sampler,
              "scheduler": scheduler, "custom_sigmas": sigmas,
              "text_encoder": settings.get("text_encoder", AUTO),
              "video_vae": settings.get("video_vae", AUTO),
              "audio_vae": settings.get("audio_vae", AUTO),
              **spark_record,
              **vram_record,
              **extra_record,
              "optimizer": opt_record,
              "optimizer_summary": opt_summary,
              "loras": [{"file": name, "strength": strength} for name, strength, _ in loras],
              **({"lora_compat": lora_notes} if lora_notes else {}),
              "director_mode": cfg["mode"], "requested_ref_encode_mode": cfg["ref_encode_mode"],
              "requested_ref_scale_hd": cfg["ref_scale_hd"],
              "driver_audio": bool(driver_wav), "stages": []}
    run.history = _eta_load()
    est_w, est_h = width, height
    for stage in range(1, run.total + 1):
        if stage > 1:
            scale = settings[f"scale_{stage}"]
            est_w = max(est_w, round(est_w * scale / 32) * 32)
            est_h = max(est_h, round(est_h * scale / 32) * 32)
        denoise = 1.0 if stage == 1 else settings[f"denoise_{stage}"]
        st_steps, _ = _stage_steps(settings, stage, steps, sigmas)
        key = _eta_key(frames, st_steps, est_w, est_h, sampler, scheduler, cfg["mode"],
                       spark_record["spark"], vram_record["vram_budget"], denoise, stage)
        run.set_estimate(stage, key, run.history.get(key))
    preview_env = dict(env)
    preview_env["TELA_PREVIEW_PROTO"] = "kitty"
    start_stage = 1
    if resume_s1_path is not None:
        outputs.append(Path(resume_s1_path))
        start_stage = 2
        _console_line("一采", f"已沿用一采档案 {Path(resume_s1_path).name}，跳过一采直接进入二采。")
        record["stages"].append({
            "stage": "一采", "width": width, "height": height, "frames": frames,
            "requested_steps": 0, "denoise": 0.0, "relay": "resumed_s1",
            "elapsed_seconds": 0.0,
        })
        run.durations.append(0.0)
        progress.update_absolute(1)
    latent_up = extra_record.get("latent_upscaler", OFF)
    lu_supported = False
    if latent_up != OFF:
        if _tela_supports_flag(exe, "--latent-upscaler"):
            lu_supported = True
        else:
            _console_line("高级", "当前 Tela 版本不支持 --latent-upscaler，已自动忽略（请更新至最新版）。")
    if lu_supported and resume_s1_path is not None:
        _console_line("二采", "沿用一采档案模式下无法叠加潜空间放大，已自动按普通二采运行。")
    # 2/3 采且从一采起跑时，用 Tela 原生两阶段语法把一采+潜空间放大+二采精修合并在同一次进程中完成。
    fused_latent_s2 = lu_supported and run.total >= 2 and resume_s1_path is None
    stage = start_stage
    while stage <= run.total:
        fuse_now = fused_latent_s2 and stage == 1
        out_stage = 2 if fuse_now else stage
        is_final = out_stage == run.total
        use_latent = should_use_latent_relay(relay_mode, out_stage, run.total, bool(driver_wav))
        output = work / (f"s{out_stage}.safetensors" if use_latent else f"s{out_stage}.mp4")
        st_steps, st_sigmas = _stage_steps(settings, stage, steps, sigmas)
        # 潜空间接力直出 safetensors 省去中间 VAE 往返损耗；否则中间阶段用无损 4:4:4 视频接力，终采保持通用 yuv420p。
        if use_latent:
            codec_args = []
        elif is_final:
            codec_args = ["--crf", "10"]
            vcodec = extra_record.get("video_codec", AUTO)
            vcodec_cli = "auto" if vcodec == AUTO else vcodec
            if vcodec != AUTO and _tela_supports_flag(exe, "--video-codec"):
                codec_args += ["--video-codec", vcodec_cli]
            elif vcodec != AUTO:
                _console_line("高级", "当前 Tela 版本不支持 --video-codec，已回退默认编码器。")
        else:
            codec_args = ["--crf", "0", "--pix-fmt", "yuv444p"]
        cmd = [str(exe), "render", "--checkpoint", str(model), "--lora", "none",
               "--prompt", "@" + str(prompt_path), "--frames", str(frames), "--seed", str(seed),
               "--cfg", "1", "--shift", scheduler, "--sampler", sampler,
               "--preview", "on", "--preview-scale", "2",
               "--steps", str(st_steps), *spark_args, *vram_args, *extra_args, *opt_args,
               *codec_args, *asset_args]
        if st_sigmas:
            cmd += ["--knots", ",".join(str(value) for value in st_sigmas)]
        for _, strength, path in loras:
            cmd += ["--lora", f"{path}:{strength}:{lora_mode}"]
        run_w, run_h = width, height
        if stage == 1:
            audio_arg = str(driver_wav) if driver_wav else "generate"
            cmd += ["--audio", audio_arg, *ref_args]
        else:
            scale = settings[f"scale_{stage}"]
            width = max(width, round(width * scale / 32) * 32)
            height = max(height, round(height * scale / 32) * 32)
            run_w, run_h = width, height
            audio_arg = str(driver_wav) if driver_wav else str(outputs[0])
            cmd += ["--canvas", str(outputs[-1]), "--audio", audio_arg,
                    "--denoise", str(settings[f"denoise_{stage}"])]
        verify_w, verify_h = run_w, run_h
        flexible_size = False
        if fuse_now:
            scale2 = settings["scale_2"]
            target_w = max(run_w, round(run_w * scale2 / 32) * 32)
            target_h = max(run_h, round(run_h * scale2 / 32) * 32)
            denoise2 = float(settings["denoise_2"])
            lu_arg = _resolve_latent_upscaler_arg(latent_up)
            cmd += ["--latent-upscaler", f"{lu_arg}:denoise={denoise2:g}:size={target_w}x{target_h}"]
            verify_w, verify_h = target_w, target_h
            width, height = target_w, target_h
            flexible_size = True
        elif stage == 1 and is_final and lu_supported:
            lu_arg = _resolve_latent_upscaler_arg(latent_up)
            cmd += ["--latent-upscaler", lu_arg]
            flexible_size = True
        if is_final and upscaler != OFF:
            cmd += ["--upscaler", upscaler]
            verify_w, verify_h = verify_w * 2, verify_h * 2
        label = "一采+二采" if fuse_now else ("一采", "二采", "三采")[stage - 1]
        denoise = float(settings["denoise_2"]) if fuse_now else (1.0 if stage == 1 else settings[f"denoise_{stage}"])
        relay_kind = "latent" if use_latent else ("final_mp4" if is_final else "lossless_444")
        record["stages"].append({
            "stage": label, "width": verify_w, "height": verify_h, "frames": frames,
            "requested_steps": st_steps, "denoise": denoise, "relay": relay_kind,
            **({"latent_two_stage_from": f"{run_w}x{run_h}"} if fuse_now else {}),
            **({"upscaler": upscaler} if is_final and upscaler != OFF else {}),
        })
        log_path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        up_note = f" + {upscaler} 2×" if is_final and upscaler != OFF else ""
        relay_note = " · 潜空间接力" if use_latent else ""
        if fuse_now:
            detail = (f"{run_w}×{run_h} → {verify_w}×{verify_h}（潜空间放大二采） / {frames} 帧 / {sampler} / "
                      f"一采 {st_steps} 步 / 二采重绘 {denoise:g}{relay_note}")
        else:
            detail = (f"{run_w}×{run_h}{up_note} / {frames} 帧 / {sampler} / "
                      f"基础 {st_steps} 步 / 重绘强度 {denoise:g}{relay_note}")
        _console_line(label, detail)
        run.begin_stage(out_stage, detail)
        preview_step = 0

        def _push_preview(b64_jpeg, pw, ph):
            nonlocal preview_step
            preview_step += 1
            if not run.server:
                return
            try:
                run.server.send_sync("minimax_h3_preview_override", {
                    "node_id": "cast",
                    "image": b64_jpeg,
                    "mime": "image/jpeg",
                    "w": pw,
                    "h": ph,
                    "step": preview_step,
                    "total": st_steps,
                }, run.client_id)
            except Exception:
                pass

        try:
            _run([*cmd, "--size", f"{run_w}x{run_h}", "-o", str(output)], work, preview_env,
                 log_dir / f"s{out_stage}.log", label, lambda line: run.emit("running", line),
                 heartbeat=run.tick, on_preview=_push_preview)
            if use_latent:
                _verify_latent_file(output)
            else:
                _verify_clip(output, verify_w, verify_h, frames, flexible_size=flexible_size)
        except Exception as exc:
            if use_latent and not isinstance(exc, mm.InterruptProcessingException):
                _console_line(label, f"潜空间接力未通过，自动回退无损 4:4:4 视频接力：{exc}")
                fallback_out = work / f"s{out_stage}.mp4"
                fallback_cmd = [*cmd, "--crf", "0", "--pix-fmt", "yuv444p",
                                "--size", f"{run_w}x{run_h}", "-o", str(fallback_out)]
                try:
                    _run(fallback_cmd, work, preview_env, log_dir / f"s{out_stage}_fallback.log", label,
                         lambda line: run.emit("running", line), heartbeat=run.tick,
                         on_preview=_push_preview)
                    _verify_clip(fallback_out, verify_w, verify_h, frames, flexible_size=flexible_size)
                except Exception as fb_exc:
                    raise RuntimeError(f"Tela {label}失败：{fb_exc}") from fb_exc
                output = fallback_out
                record["stages"][-1]["relay"] = "lossless_444_fallback"
            else:
                raise RuntimeError(f"Tela {label}失败：{exc}") from exc
        elapsed = run.finish_stage()
        record["stages"][-1]["elapsed_seconds"] = elapsed
        run.remember(out_stage, elapsed)
        log_path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        outputs.append(output)
        progress.update_absolute(out_stage)
        stage = 3 if fuse_now else stage + 1
    # 沿用一采档案时 outputs[0] 是归档原件，只返回本次新生成的二采/三采，避免误移动归档文件。
    return outputs[1:] if resume_s1_path is not None else outputs


def _tela_archive_stamp(raw):
    """Tela 专用磁盘依赖指纹：只追踪实际读取的外部存档，不包含当前段自增的 current_take。

    普通运行结束后导演台收片会使当前段 current_take + 1，若把当前段版本号或当前段存档
    无条件拼进 IS_CHANGED，会导致同种子同参数再次点运行时缓存自破坏、永不跳过。
    """
    try:
        data = parse_h3_data(raw)
        ch = data.get("chain") or {}
        name = str(ch.get("name") or "").strip()
        if not name:
            return ""
        from .. import csglide_chain as _chain
        from ..core.csglide_ticket import resolve_clip_id
        cid = resolve_clip_id(name, ch.get("clip"), ch.get("shot"), _chain.film_summary)
        doc = _chain.load_chain(name) or {}
        order = [str(c) for c in (doc.get("order") or []) if c]
        tr = ((doc.get("transitions") or {}).get(cid) or {}) if cid else {}
        parts = ["T:" + str(tr.get("type") or "")]

        resume_take = data.get("resume_first_take")
        if resume_take and cid:
            try:
                s1_path = _resolve_first_take_archive(name, cid, int(resume_take))
                parts.append("R1:" + _file_stamp(s1_path))
            except Exception:
                parts.append("R1:missing")

        pin_head = int(ch.get("pin_head") or 0)
        pin_tail = int(ch.get("pin_tail") or 0)
        if cid and (pin_head > 0 or pin_tail > 0):
            cur_vid = _current_clip_video(name, cid)
            parts.append("PIN:" + (_file_stamp(cur_vid) if cur_vid else "missing"))

        cont = data.get("cont") or {}
        cont_file = str(cont.get("file") or "").strip()
        if cont_file:
            parts.append("CF:" + _file_stamp(cont_file))

        if cid and cid in order:
            idx = order.index(cid)
            if idx > 0:
                prev = order[idx - 1]
                pm = _chain.load_clip(name, prev) or {}
                ptk = int(pm.get("current_take") or 0)
                parts.append("P:%s:%d" % (prev, ptk))
                try:
                    cands = _chain.clip_continuation_candidates(name, prev, prefer_stage="s1")
                except Exception:
                    cands = []
                for cp in cands[:2]:
                    parts.append("pc=" + _file_stamp(cp))
                prev_film = str(pm.get("film") or "").strip()
                if prev_film:
                    parts.append("pf=" + _file_stamp(prev_film))
            if idx < len(order) - 1:
                nxt = order[idx + 1]
                nm = _chain.load_clip(name, nxt) or {}
                nxt_film = str(nm.get("film") or "").strip()
                parts.append(
                    "N:%s:%d:%s:%s:%s" % (
                        nxt,
                        1 if nm.get("unlink_prev") else 0,
                        str(nm.get("trim_frames") if nm.get("trim_frames") is not None else ""),
                        str(nm.get("source") or ""),
                        _file_stamp(nxt_film) if nxt_film else "0",
                    )
                )
        return "|".join(parts)
    except Exception:
        return ""


def _release_after_render():
    """Tela 运行结束后主动释放宿主内存、显存缓存与工作集，留足空间给下游节点。"""
    try:
        from .banzhang_vram_cleaner import 执行深度清理
        执行深度清理(卸载模型=True, 清理缓存=True, 裁工作集_=True)
        _console_line("清理", "已自动释放内存、显存缓存与工作集，供下游使用。")
        return
    except Exception:
        pass
    try:
        gc.collect()
        mm.unload_all_models()
        mm.soft_empty_cache()
        gc.collect()
        _console_line("清理", "已自动释放内存与显存缓存，供下游使用。")
    except Exception:
        pass


class H3TelaRender(H3TelaEngine):
    RETURN_TYPES = ()
    RETURN_NAMES = ()
    OUTPUT_NODE = True
    CATEGORY = "_internal"
    FUNCTION = "render"

    @classmethod
    def INPUT_TYPES(cls):
        fields = _config_inputs()
        fields.update({
            "director": ("STRING", {"forceInput": True}),
        })
        limit = fields.pop("stage_count")
        return {"required": fields, "optional": {
            **_sampling_inputs(),
            "refs": ("H3_REFS",), "stage_count": limit,
            "prompt_text": ("STRING", {"forceInput": True}),
            "h3_override": ("STRING", {"forceInput": True}),
            "first_frame": ("IMAGE",), "last_frame": ("IMAGE",),
        }}

    @classmethod
    def IS_CHANGED(cls, **kwargs):
        # 恒 NaN 会让同参数重跑永远不命中缓存。改为确定性指纹：
        # 全部 widget 设置＋底模/编码器/LoRA 源文件的 mtime/size，
        # 连线输入在 IS_CHANGED 时为 None，剔除后由上游祖先签名负责。
        settings = {key: value for key, value in kwargs.items() if value is not None}
        stamps = []
        for key, category in (("model", "diffusion_models"), ("text_encoder", "text_encoders"),
                              ("video_vae", "vae"), ("audio_vae", "vae")):
            name = settings.get(key)
            if name not in (None, OFF, AUTO):
                stamps.append(_file_stamp(folder_paths.get_full_path(category, name)))
        try:
            names = [name for name, _ in _lora_settings(settings)]
        except (ValueError, KeyError, TypeError):
            names = []
        for name in names:
            stamps.append(_file_stamp(folder_paths.get_full_path("loras", name)))
        plato = settings.get("plato_key")
        if plato not in (None, "", NONE):
            try:
                stamps.append(_file_stamp(_plato_path(plato)))
            except ValueError:
                stamps.append("missing")
        director_raw = settings.get("director")
        if isinstance(director_raw, str) and director_raw:
            try:
                stamps.append(_audio_driver_stamp(director_raw))
                stamps.append(_tela_archive_stamp(director_raw))
            except Exception:
                pass
        return json.dumps(settings, sort_keys=True, ensure_ascii=False) + "|" + "|".join(stamps)

    def render(self, director, prompt_text=None, refs=None, stage_count=3,
               h3_override=None, first_frame=None, last_frame=None, **settings):
        if type(stage_count) is not int or not 1 <= stage_count <= 3:
            raise ValueError("出片范围只能选一采、二采或三采。")
        run = _TelaRun(stage_count)
        run.emit("preparing", "检查模型、素材与段落", force=True)
        try:
            result = self._render(director, prompt_text, refs, settings, run,
                                  h3_override, first_frame, last_frame)
        except mm.InterruptProcessingException:
            run.emit("cancelled", "已停止", force=True)
            raise
        except Exception as exc:
            run.emit("error", str(exc).splitlines()[0], force=True)
            raise
        finally:
            _release_after_render()
        run.emit("success", "成片已生成", force=True)
        return result

    def _render(self, director, prompt_text, refs, settings, run,
                h3_override, first_frame, last_frame):
        from .. import csglide_chain as chain
        from ..core.csglide_ticket import resolve_clip_id

        if settings.get("enabled") is not True:
            raise ValueError("Tela 未开启，请用导演台提交。")
        submitted = parse_h3_data(director)
        identity = submitted.get("chain") or {}
        cfg = submitted
        if h3_override and str(h3_override).strip():
            cfg = parse_h3_data(h3_override)
            override_id = cfg.get("chain") or {}
            if any(override_id.get(key) and override_id[key] != identity.get(key)
                   for key in ("name", "clip", "shot")):
                raise ValueError("Tela 外接导演参数的段落与当前提交不一致。请切到同一段后再运行。")
            if refs is None:
                refs = {"slots": {kind: cfg[kind] for kind in ("images", "videos", "audios")}}
            if prompt_text is None:
                prompt_text = cfg["prompt"]
        elif not cfg.get("push_film_latent"):
            directory, saved_clip = _seg_dir_of(cfg)
            if directory and saved_clip.startswith("clip_"):
                try:
                    state = (csglide_store.load_clip_doc(directory, saved_clip) or {}).get("state")
                    if isinstance(state, dict) and state:
                        cfg = _merge_db_authority(cfg, state, saved_clip)
                except Exception as exc:
                    _console_line("准备", f"读取段落设置失败，使用本次提交设置：{exc}")
        _resolve_wired_content(cfg, refs, prompt_text, has_external_media=(
            first_frame is not None or last_frame is not None))
        name = identity.get("name") or ""
        shot = identity.get("shot") or ""
        if not name or not shot:
            raise ValueError("请先在导演台选中已登记的分段。")
        cid = resolve_clip_id(name, identity.get("clip") or "", shot, chain.film_summary)
        if not cid:
            raise ValueError("找不到导演台当前段的档案，请先刷新时间轴。")
        for key, label in (("push_whole", "整片"), ("push_film_latent", "整片潜空间"),
                           ("resume_face_batch", "沿用修脸"),
                           ("push_facefix_batch", "修脸整片潜空间")):
            if cfg.get(key):
                raise ValueError(f"当前 Tela 不支持导演台的「{label}」。")
        resume_s1_path = None
        if cfg.get("resume_first_take"):
            if run.total < 2:
                raise ValueError("沿用一采档案需要出片范围至少为「二采」或「三采」。")
            resume_s1_path = _resolve_first_take_archive(name, cid, int(cfg["resume_first_take"]))
        exe = resolve_executable()
        suffix = uuid4().hex[:16]
        dest = Path(folder_paths.get_output_directory()) / "tela" / suffix
        log_dir = dest / "logs"
        log_dir.mkdir(parents=True)
        print(f"[Tela 三采] 本次日志目录：{log_dir}", flush=True)
        temp_root = Path(folder_paths.get_temp_directory()).resolve()
        temp_root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="tela-job-", dir=temp_root) as directory:
            clips = _render_stages(settings, cfg, Path(directory), exe, log_dir, run,
                                   first_frame, last_frame, name=name, cid=cid,
                                   resume_s1_path=resume_s1_path)
            for file in clips:
                shutil.move(file, dest / file.name)
        return {"ui": {"videos": [
            {"filename": file.name, "subfolder": f"tela/{suffix}", "type": "output",
             "bz_name": name, "bz_cid": cid, "bz_role": "segment", "bz_stage": file.stem,
             "bz_stage_why": "Tela 三采"} for file in clips]}}


NODE_CLASS_MAPPINGS = {CONFIG: H3TelaEngine, RENDER: H3TelaRender}
NODE_DISPLAY_NAME_MAPPINGS = {CONFIG: "🎬 Tela 三采引擎", RENDER: "Tela 三采执行"}
