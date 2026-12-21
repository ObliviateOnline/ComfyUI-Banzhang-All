# -*- coding: utf-8 -*-
"""
📦 万能模型中枢（Omni Model Hub）
================================================================================
将 ComfyUI 原生「UNet加载器」「加载CLIP」「视频VAE」「音频VAE」「Checkpoint加载器（简易）」
五合一：
  - 不限制模型是否齐全，任意单模型可独立运行，未启用或未选文件的槽位零显存跳过；
  - 固定 4 个核心输出口（模型 / CLIP / 视频VAE / 音频VAE），Checkpoint 自动补齐空缺，
    独立槽位优先覆盖，增删扩展槽不破坏既有连线；
  - 支持动态追加最多 8 个扩展槽位（UNet / CLIP / VAE / Checkpoint）；
  - CLIP 架构支持自动识别（覆盖当前 ComfyUI 全部 CLIPType）与手动覆写；
  - 底层 100% 委托 ComfyUI 原生加载器与显存管理，兼容 W6A8 / INT8 / FP8 / BF16 / TAESD。
================================================================================
"""

import json
import os

import comfy.sd
import folder_paths
import nodes as comfy_nodes

try:
    from aiohttp import web
    from server import PromptServer
except Exception:
    web = None
    PromptServer = None


MAX_EXTRA_SLOTS = 8
TOTAL_OUTPUTS = 4 + MAX_EXTRA_SLOTS

WEIGHT_DTYPES = ("default", "fp8_e4m3fn", "fp8_e4m3fn_fast", "fp8_e5m2")
CLIP_DEVICES = ("default", "cpu")

DEFAULT_SLOTS_CONFIG = json.dumps(
    [
        {"id": "core_unet", "port": 0, "kind": "unet", "on": True, "file": "", "dtype": "default"},
        {"id": "core_clip", "port": 1, "kind": "clip", "on": True, "file": "", "clip_type": "auto", "device": "default"},
        {"id": "core_vae1", "port": 2, "kind": "vae", "on": True, "file": "", "label": "视频VAE"},
        {"id": "core_vae2", "port": 3, "kind": "vae", "on": True, "file": "", "label": "音频VAE"},
    ],
    ensure_ascii=False,
)


class _AnyType(str):
    """ComfyUI 标准通配端口类型：允许动态扩展槽位接入任意下游端口类型。"""

    def __ne__(self, _other):
        return False


ANY_TYPE = _AnyType("*")


def get_available_clip_types():
    """读取当前 ComfyUI 运行时支持的全部 CLIPType（小写名称列表）。"""
    try:
        types = [e.name.lower() for e in comfy.sd.CLIPType]
        if types:
            return types
    except Exception:
        pass
    return [
        "stable_diffusion", "stable_cascade", "sd3", "stable_audio",
        "flux", "mochi", "ltxv", "hunyuan_video", "pixart", "cosmos",
        "lumina2", "wan", "hidream", "chroma", "ace", "omnigen2",
        "qwen_image", "hunyuan_image", "flux2", "minimax",
    ]


def infer_clip_type(filename, available_types=None):
    """根据 CLIP 文件名智能推断 ComfyUI CLIPType。"""
    avail = set(available_types or get_available_clip_types())
    low = os.path.basename(str(filename or "")).lower()
    full_low = str(filename or "").replace("\\", "/").lower()

    def _pick(name):
        return name if name in avail else None

    # 优先匹配强特征架构
    if "minimax" in full_low or ("qwen3" in low and "h3" in low) or ("h3" in full_low and "qwen" in low):
        hit = _pick("minimax")
        if hit:
            return hit
    if "umt5" in low or "/wan" in full_low or "wan2" in low or "wan_" in low:
        hit = _pick("wan")
        if hit:
            return hit
    if "flux3" in full_low:
        hit = _pick("flux3")
        if hit:
            return hit
    if "flux2" in full_low:
        hit = _pick("flux2")
        if hit:
            return hit
    if "fibo2" in full_low:
        hit = _pick("fibo2")
        if hit:
            return hit
    if "joyimage" in full_low:
        hit = _pick("joyimage")
        if hit:
            return hit
    if "omnigen2" in full_low:
        hit = _pick("omnigen2")
        if hit:
            return hit
    if "qwen" in low and ("image" in full_low or "2.5" in low or "25" in low or "vl" in low):
        hit = _pick("qwen_image")
        if hit:
            return hit
    if "ltx" in full_low:
        hit = _pick("ltxv")
        if hit:
            return hit
    if "hunyuan" in full_low:
        if "15" in full_low or "1.5" in full_low:
            hit = _pick("hunyuan_video_15")
            if hit:
                return hit
        if "image" in full_low:
            hit = _pick("hunyuan_image")
            if hit:
                return hit
        if "video" in full_low:
            hit = _pick("hunyuan_video")
            if hit:
                return hit
        hit = _pick("hunyuan_dit")
        if hit:
            return hit
    if "lumina" in full_low:
        hit = _pick("lumina2")
        if hit:
            return hit
    if "pixeldit" in full_low:
        hit = _pick("pixeldit")
        if hit:
            return hit
    if "gemma" in low:
        hit = _pick("lumina2")
        if hit:
            return hit
    if "chroma" in full_low:
        hit = _pick("chroma")
        if hit:
            return hit
    if "hidream" in full_low or "llama" in low:
        hit = _pick("hidream")
        if hit:
            return hit
    if "cosmos" in full_low:
        hit = _pick("cosmos")
        if hit:
            return hit
    if "cogvideo" in full_low:
        hit = _pick("cogvideox")
        if hit:
            return hit
    if "mochi" in full_low:
        hit = _pick("mochi")
        if hit:
            return hit
    if "pixart" in full_low:
        hit = _pick("pixart")
        if hit:
            return hit
    if "flux" in full_low:
        hit = _pick("flux")
        if hit:
            return hit
    if "sd3" in full_low or "t5xxl" in low or "t5_xxl" in low:
        hit = _pick("sd3")
        if hit:
            return hit
    if "stable_audio" in full_low or "t5_base" in low or "t5-base" in low:
        hit = _pick("stable_audio")
        if hit:
            return hit
    if "cascade" in full_low:
        hit = _pick("stable_cascade")
        if hit:
            return hit
    if "ace" in full_low and ("step" in full_low or "audio" in full_low):
        hit = _pick("ace")
        if hit:
            return hit

    return "stable_diffusion" if "stable_diffusion" in avail else next(iter(avail), "stable_diffusion")


def _safe_file_list(folder_name):
    try:
        items = folder_paths.get_filename_list(folder_name)
        return list(items) if isinstance(items, (list, tuple)) else []
    except Exception:
        return []


def _safe_vae_list():
    try:
        return list(comfy_nodes.VAELoader.vae_list(comfy_nodes.VAELoader))
    except Exception:
        return _safe_file_list("vae")


def build_catalog():
    """汇总前端选模弹窗所需的全部模型清单与选项枚举。"""
    return {
        "unet": _safe_file_list("diffusion_models"),
        "clip": _safe_file_list("text_encoders"),
        "vae": _safe_vae_list(),
        "checkpoint": _safe_file_list("checkpoints"),
        "clip_types": get_available_clip_types(),
        "weight_dtypes": list(WEIGHT_DTYPES),
        "clip_devices": list(CLIP_DEVICES),
    }


def _parse_slots(raw):
    if isinstance(raw, list):
        return [s for s in raw if isinstance(s, dict)]
    if not raw or not isinstance(raw, str):
        return json.loads(DEFAULT_SLOTS_CONFIG)
    try:
        data = json.loads(raw)
        if isinstance(data, list):
            return [s for s in data if isinstance(s, dict)]
    except Exception:
        pass
    return json.loads(DEFAULT_SLOTS_CONFIG)


def _is_empty_file(name):
    s = str(name or "").strip()
    return (not s) or s.lower() in ("none", "未选择", "关闭")


def _load_unet(file_name, dtype="default"):
    dtype_val = dtype if dtype in WEIGHT_DTYPES else "default"
    loader = comfy_nodes.UNETLoader()
    return loader.load_unet(file_name, dtype_val)[0]


def _load_clip(file_name, clip_type="auto", device="default"):
    avail = get_available_clip_types()
    resolved_type = infer_clip_type(file_name, avail) if (not clip_type or clip_type == "auto") else str(clip_type).lower()
    if resolved_type not in avail:
        resolved_type = infer_clip_type(file_name, avail)
    dev = device if device in CLIP_DEVICES else "default"
    loader = comfy_nodes.CLIPLoader()
    return loader.load_clip(file_name, type=resolved_type, device=dev)[0], resolved_type


def _load_vae(file_name):
    loader = comfy_nodes.VAELoader()
    return loader.load_vae(file_name)[0]


def _load_checkpoint(file_name):
    loader = comfy_nodes.CheckpointLoaderSimple()
    return loader.load_checkpoint(file_name)


def execute_omni_slots(slots, loaders=None):
    """按槽位配置路由并加载模型，返回长度为 TOTAL_OUTPUTS 的输出元组。

    规则：
    - 索引 0..3 为固定核心输出口：模型(MODEL)、CLIP(CLIP)、视频/主VAE(VAE)、音频/副VAE(VAE)。
    - 索引 4..11 为动态扩展输出口。
    - 关闭开关或未选文件的槽位零显存跳过，输出 None。
    - Checkpoint 槽自动填充未被独立槽位占用的核心 0/1/2 口；独立槽位优先覆盖。
    """
    fn_unet = (loaders or {}).get("unet", _load_unet)
    fn_clip = (loaders or {}).get("clip", _load_clip)
    fn_vae = (loaders or {}).get("vae", _load_vae)
    fn_ckpt = (loaders or {}).get("checkpoint", _load_checkpoint)

    outputs = [None] * TOTAL_OUTPUTS
    occupied = set()
    active_ckpts = []
    next_extra = 4

    # 第一遍：加载所有启用的独立模型槽（UNet / CLIP / VAE），记录实际占用的核心端口
    for slot in slots:
        if not slot.get("on", True):
            continue
        kind = str(slot.get("kind", "")).strip().lower()
        file_name = str(slot.get("file", "")).strip()
        if _is_empty_file(file_name):
            continue

        if kind == "checkpoint":
            active_ckpts.append(slot)
            continue

        raw_port = slot.get("port", None)
        if isinstance(raw_port, int) and 0 <= raw_port < TOTAL_OUTPUTS:
            port = raw_port
        else:
            # 兼容未显式指定 port 的旧/手写配置
            if kind == "unet" and 0 not in occupied:
                port = 0
            elif kind == "clip" and 1 not in occupied:
                port = 1
            elif kind == "vae" and 2 not in occupied:
                port = 2
            elif kind == "vae" and 3 not in occupied:
                port = 3
            else:
                port = next_extra
                while port in occupied and port < TOTAL_OUTPUTS:
                    port += 1

        if port < 0 or port >= TOTAL_OUTPUTS:
            continue

        if kind == "unet":
            outputs[port] = fn_unet(file_name, slot.get("dtype", "default"))
            occupied.add(port)
        elif kind == "clip":
            clip_res = fn_clip(file_name, slot.get("clip_type", "auto"), slot.get("device", "default"))
            outputs[port] = clip_res[0] if isinstance(clip_res, tuple) else clip_res
            occupied.add(port)
        elif kind == "vae":
            outputs[port] = fn_vae(file_name)
            occupied.add(port)

        if port >= next_extra:
            next_extra = port + 1

    # 第二遍：加载启用的 Checkpoint 整包，按「独立槽优先、Checkpoint 补齐空缺」写入 0/1/2
    for slot in active_ckpts:
        file_name = str(slot.get("file", "")).strip()
        if _is_empty_file(file_name):
            continue
        ckpt_model, ckpt_clip, ckpt_vae = fn_ckpt(file_name)
        if 0 not in occupied:
            outputs[0] = ckpt_model
            occupied.add(0)
        if 1 not in occupied:
            outputs[1] = ckpt_clip
            occupied.add(1)
        if 2 not in occupied:
            outputs[2] = ckpt_vae
            occupied.add(2)
        # 若用户在扩展槽位也放了 Checkpoint，端口只走 0/1/2 整包语义，避免单口类型歧义

    return tuple(outputs)


class BanzhangOmniModelLoader:
    """📦 万能模型中枢（UNet / CLIP / 视频VAE / 音频VAE / Checkpoint 五合一）"""

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "slots_config": (
                    "STRING",
                    {
                        "default": DEFAULT_SLOTS_CONFIG,
                        "multiline": False,
                        "tooltip": "由前端万能模型中枢面板自动维护的 JSON 槽位配置",
                    },
                ),
            }
        }

    RETURN_TYPES = ("MODEL", "CLIP", "VAE", "VAE") + (ANY_TYPE,) * MAX_EXTRA_SLOTS
    RETURN_NAMES = (
        "模型",
        "CLIP",
        "视频 VAE",
        "音频 VAE",
        "扩展 1",
        "扩展 2",
        "扩展 3",
        "扩展 4",
        "扩展 5",
        "扩展 6",
        "扩展 7",
        "扩展 8",
    )
    FUNCTION = "load_models"
    CATEGORY = "👨‍🏫班长/模型优化"
    DESCRIPTION = (
        "五合一万能模型加载中枢：整合 UNet、CLIP（支持全部架构自动识别）、视频 VAE、音频 VAE "
        "与 Checkpoint 简易整包。任意单模型可独立运行，未启用槽位零显存跳过，支持随时动态追加扩展槽位。"
    )

    def load_models(self, slots_config):
        slots = _parse_slots(slots_config)
        return execute_omni_slots(slots)


# ── 单读 HTTP 目录接口（单路径单 method，符合路由冲突铁律） ──
if PromptServer is not None and web is not None:
    _routes = getattr(getattr(PromptServer, "instance", None), "routes", None)
    if _routes is not None and not getattr(_routes, "_bz_omni_loader_registered", False):
        @_routes.get("/banzhang/omni_loader/catalog")
        async def _bz_omni_loader_catalog(_request):
            try:
                return web.json_response(build_catalog())
            except Exception as err:
                return web.json_response({"error": str(err)}, status=500)

        try:
            _routes._bz_omni_loader_registered = True
        except Exception:
            pass


NODE_CLASS_MAPPINGS = {
    "BanzhangOmniModelLoader": BanzhangOmniModelLoader,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "BanzhangOmniModelLoader": "📦 万能模型中枢 (UNet/CLIP/VAE/CKPT)",
}
