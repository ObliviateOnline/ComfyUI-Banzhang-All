"""导演台 Tela 三采：配置节点只保存选择，执行节点由导演台提交时装配。"""
import base64
import codecs
import io
import json
import math
import os
from pathlib import Path
import queue
import re
import shutil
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
    MIN_REF_FRAMES, REF_IMAGE_SHORT_EDGE, _archive_state_stamp, _audio_driver_stamp,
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
MAX_LORAS = 10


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
    if cfg["mode"] == "fl2va":
        tags, _ = build_tag_map(cfg, "--first-frame" in keyframes, "--last-frame" in keyframes)
        flags = list(keyframes)
    else:
        _, over = _filter_refs_by_prompt(cfg, prompt)
        if over:
            raise ValueError("Tela 本段引用的素材超过导演台单段上限，请减少提示词中的引用。")
        flags, tags = _rack_args(cfg, work)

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
        for line in lines:
            if line.strip():
                _console_line(self.label, line)
                if self.log_file:
                    self.log_file.write(line + "\n")
                    self.log_file.flush()
        if on_line:
            line = next((line for line in reversed(lines) if line.strip()), None)
            if line:
                on_line(line)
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
        lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
        raise RuntimeError("Tela 执行失败，完整日志：%s\n%s" % (log, "\n".join(lines[-7:])))


def _verify_clip(file, width, height, frames):
    ffprobe = find_ffprobe()
    if not ffprobe:
        raise RuntimeError("找不到 ffprobe，无法校验 Tela 成片。")
    data = json.loads(subprocess.check_output(
        [ffprobe, "-v", "error", "-show_entries",
         "stream=codec_type,width,height,nb_frames,duration,r_frame_rate", "-of", "json", str(file)],
        timeout=20, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0))
    streams = {s["codec_type"]: s for s in data["streams"]}
    v, a = streams.get("video", {}), streams.get("audio", {})
    if ((v.get("width"), v.get("height"), int(v.get("nb_frames") or 0), v.get("r_frame_rate"))
            != (width, height, frames, "24/1")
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


def _asset_args(settings):
    args = []
    for key, flag, category, label in (
            ("text_encoder", "--text-encoder", "text_encoders", "文本编码器"),
            ("video_vae", "--video-vae", "vae", "视频 VAE"),
            ("audio_vae", "--audio-vae", "vae", "音频 VAE")):
        name = settings.get(key, AUTO)
        if name == AUTO:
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


def _extra_options(settings):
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
    record = {
        "upscaler": upscaler, "plato_key": plato_key or NONE, "quant_dit": quant_dit,
        "window_frames": window_frames, "window_overlap": window_overlap,
        "window_blend": window_blend, "ref_tokens": ref_tokens, "ref_cache": ref_cache,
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


def _cont_first_frame(cfg, name, cid, work, has_first_frame):
    """多段续接桥接：将上一段成片尾帧抽为本段首帧（Tela 走视觉续接，非潜空间续拍）。"""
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
    tail = _load_video_tail(cont_file, 1, float(cont.get("start") or 0.0))
    if tail is None or len(tail) == 0:
        raise ValueError(f"Tela 无法读取上一段成片尾帧：{cont_file}")
    path = _save_frame(tail[-1:], work / "cont_first.png")
    _console_line("续接", "已取上一段成片尾帧作为本段首帧进行视觉续接（Tela 不使用潜空间续拍）。")
    return ["--first-frame", str(path)]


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
                   name="", cid=""):
    sampler, scheduler, steps, sigmas = _sampling_options(settings)
    model, loras, lora_notes = _stage_options(settings, work)
    for note in lora_notes:
        print("[Tela · LoRA]", note)
        run.emit("preparing", note, force=True)
    spark_args, spark_record = _spark_options(settings)
    vram_args, vram_record = _vram_options(settings)
    extra_args, upscaler, extra_record = _extra_options(settings)
    opt_args, opt_record, opt_summary = build_optimizer_args(settings)
    relay_mode = opt_record["relay_mode"]
    _console_line("优化", opt_summary)
    asset_args = _asset_args(settings)
    keyframes = _keyframe_args(cfg, first_frame, last_frame, work) if cfg["mode"] == "fl2va" else []
    ref_args, prompt = _reference_args(cfg, work, keyframes)
    width = max(32, int(cfg["width"]) // 32 * 32)
    height = max(32, int(cfg["height"]) // 32 * 32)
    frames = int(cfg["length"])
    if frames < 5 or (frames - 5) % 17:
        raise ValueError("Tela 三采要求导演台帧数符合 17n+5，请检查段落时长。")
    # 导演台三大能力桥接：多段尾帧续接 / 图片轴关键帧 / 音频轴驱动
    ref_args = list(ref_args)
    ref_args += _cont_first_frame(cfg, name, cid, work, "--first-frame" in ref_args)
    ref_args += _board_pin_args(name, cid, frames, ref_args, work)
    driver_wav = _driver_audio_path(name, cid, work)
    prompt_path = work / "prompt.txt"
    prompt_path.write_text(prompt or "A continuous cinematic shot.", encoding="utf-8")
    env = media_env()
    seed = settings["noise_seed_value"]
    lora_mode = _lora_apply_mode(settings)
    mm.unload_all_models()
    mm.soft_empty_cache()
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
    for stage in range(1, run.total + 1):
        is_final = stage == run.total
        use_latent = should_use_latent_relay(relay_mode, stage, run.total, bool(driver_wav))
        output = work / (f"s{stage}.safetensors" if use_latent else f"s{stage}.mp4")
        st_steps, st_sigmas = _stage_steps(settings, stage, steps, sigmas)
        # 潜空间接力直出 safetensors 省去中间 VAE 往返损耗；否则中间阶段用无损 4:4:4 视频接力，终采保持通用 yuv420p。
        codec_args = [] if use_latent else (["--crf", "10"] if is_final else ["--crf", "0", "--pix-fmt", "yuv444p"])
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
        if stage == 1:
            audio_arg = str(driver_wav) if driver_wav else "generate"
            cmd += ["--audio", audio_arg, *ref_args]
        else:
            scale = settings[f"scale_{stage}"]
            width = max(width, round(width * scale / 32) * 32)
            height = max(height, round(height * scale / 32) * 32)
            audio_arg = str(driver_wav) if driver_wav else str(outputs[0])
            cmd += ["--canvas", str(outputs[-1]), "--audio", audio_arg,
                    "--denoise", str(settings[f"denoise_{stage}"])]
        verify_w, verify_h = width, height
        if is_final and upscaler != OFF:
            cmd += ["--upscaler", upscaler]
            verify_w, verify_h = width * 2, height * 2
        label = ("一采", "二采", "三采")[stage - 1]
        denoise = 1.0 if stage == 1 else settings[f"denoise_{stage}"]
        relay_kind = "latent" if use_latent else ("final_mp4" if is_final else "lossless_444")
        record["stages"].append({
            "stage": label, "width": verify_w, "height": verify_h, "frames": frames,
            "requested_steps": st_steps, "denoise": denoise, "relay": relay_kind,
            **({"upscaler": upscaler} if is_final and upscaler != OFF else {}),
        })
        log_path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        up_note = f" + {upscaler} 2×" if is_final and upscaler != OFF else ""
        relay_note = " · 潜空间接力" if use_latent else ""
        detail = (f"{width}×{height}{up_note} / {frames} 帧 / {sampler} / "
                  f"基础 {st_steps} 步 / 重绘强度 {denoise:g}{relay_note}")
        _console_line(label, detail)
        run.begin_stage(stage, detail)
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
            _run([*cmd, "--size", f"{width}x{height}", "-o", str(output)], work, preview_env,
                 log_dir / f"s{stage}.log", label, lambda line: run.emit("running", line),
                 heartbeat=run.tick, on_preview=_push_preview)
            if use_latent:
                _verify_latent_file(output)
            else:
                _verify_clip(output, verify_w, verify_h, frames)
        except Exception as exc:
            if use_latent and not isinstance(exc, mm.InterruptProcessingException):
                _console_line(label, f"潜空间接力未通过，自动回退无损 4:4:4 视频接力：{exc}")
                fallback_out = work / f"s{stage}.mp4"
                fallback_cmd = [*cmd, "--crf", "0", "--pix-fmt", "yuv444p",
                                "--size", f"{width}x{height}", "-o", str(fallback_out)]
                try:
                    _run(fallback_cmd, work, preview_env, log_dir / f"s{stage}_fallback.log", label,
                         lambda line: run.emit("running", line), heartbeat=run.tick,
                         on_preview=_push_preview)
                    _verify_clip(fallback_out, verify_w, verify_h, frames)
                except Exception as fb_exc:
                    raise RuntimeError(f"Tela {label}失败：{fb_exc}") from fb_exc
                output = fallback_out
                record["stages"][-1]["relay"] = "lossless_444_fallback"
            else:
                raise RuntimeError(f"Tela {label}失败：{exc}") from exc
        elapsed = run.finish_stage()
        record["stages"][-1]["elapsed_seconds"] = elapsed
        run.remember(stage, elapsed)
        log_path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        outputs.append(output)
        progress.update_absolute(stage)
    return outputs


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
                stamps.append(_archive_state_stamp(director_raw))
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
        route = cfg.get("chain") or identity
        if route.get("pin_head") or route.get("pin_tail"):
            _console_line("准备", "Tela 不支持潜空间头尾保留重拍，将按正常整段生成。")
        if cfg["mode"] == "ref2va" and (first_frame is not None or last_frame is not None
                                       or cfg.get("first") or cfg.get("last")):
            _console_line("准备", "当前导演台为多参考模式，首尾帧约束在「首/尾帧」模式下生效。")
        for key, label in (("push_whole", "整片"), ("push_film_latent", "整片潜空间"),
                           ("resume_first_take", "沿用一采档案"), ("resume_face_batch", "沿用修脸"),
                           ("push_facefix_batch", "修脸整片潜空间")):
            if cfg.get(key):
                raise ValueError(f"当前 Tela 不支持导演台的「{label}」。")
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
                                   first_frame, last_frame, name=name, cid=cid)
            for file in clips:
                shutil.move(file, dest / file.name)
        return {"ui": {"videos": [
            {"filename": file.name, "subfolder": f"tela/{suffix}", "type": "output",
             "bz_name": name, "bz_cid": cid, "bz_role": "segment", "bz_stage": file.stem,
             "bz_stage_why": "Tela 三采"} for file in clips]}}


NODE_CLASS_MAPPINGS = {CONFIG: H3TelaEngine, RENDER: H3TelaRender}
NODE_DISPLAY_NAME_MAPPINGS = {CONFIG: "🎬 Tela 三采引擎", RENDER: "Tela 三采执行"}
