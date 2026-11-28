# -*- coding: utf-8 -*-
"""🎭 H3 角色替换一体机（v1.1 傻瓜版）

把官方 Character Swap v1.1 的完整一采链路集成进一个极简全中文节点：
  自动帧网格对齐(17n+5) → 自动画布适配(32倍数) → 自动套用 body_swap v1.1 模板
  → MiniMaxH3ReferenceToVideo(参考图条件 + AV 潜空间)
  → MiniMaxH3AddGuide(frame_idx=0，原视频对齐引导)
  → 自动 SigmaShift(12/3) + 可选内置加速/换人 LoRA
  → 自动零负条件 + 采样出潜空间

输出「纯净模型」不含换人 LoRA，直接连二采放大防人脸漂移。
"""

import math
import torch

import comfy.model_management
import comfy.sample
import comfy.samplers
import comfy.utils
import folder_paths
import latent_preview
from comfy_extras.nodes_custom_sampler import Noise_RandomNoise
from comfy_extras.nodes_minimax_h3 import (
    MiniMaxH3AddGuide,
    MiniMaxH3ReferenceToVideo,
    MiniMaxH3SigmaShift,
)

from ..core import banzhang_schedulers as _bz_sched
from ..core.banzhang_h3_sample_core import resolve_input_frames
from .banzhang_lora_loader import _apply_lora_to_model


LORA_OFF = "🚫 关闭（外接LoRA）"

# 官方 Character Swap v1.1 单行模板（训练原版格式）
_BODY_SWAP_V11_TEMPLATE = (
    "body_swap: subject_definitions: <Subject 1> is the {details} shown in <Picture 1>, "
    "whose identity, face, head, hair or fur, skin, body shape, proportions and clothing "
    "define the character in the target video. The guide video provides the scene and the "
    "performance: its background, environment, lighting, camera, framing, body pose, hand "
    "and arm movement, head rotation, gaze direction, lip movement and facial expression, "
    "frame by frame; only the main subject of the guide video is replaced: its face, hair, "
    "body and clothing become <Subject 1>.  summary: [video generation + reference] Replace "
    "the guide subject with <Subject 1>, keeping the scene, camera and the complete motion "
    "and performance of the guide video.  detailed_description: [Shot 1] <Subject 1> takes "
    "the exact place of the guide subject and moves with the same timing, body pose, "
    "gestures, head motion, gaze, speech and facial expressions, while keeping the complete "
    "identity from <Picture 1>: facial structure, hair or fur, skin, body shape and clothing "
    "stay stable in every frame. The background, lighting, colors and camera of the guide "
    "video are preserved. Prevent identity drift, clothing changes, texture crawling and "
    "flicker."
)


def _unpack_node_output(out):
    if hasattr(out, "args"):
        return out.args
    if isinstance(out, tuple):
        return out
    return (out,)


def _list_loras_prioritized(keywords):
    all_loras = list(folder_paths.get_filename_list("loras"))
    kws = tuple(k.lower() for k in keywords)
    preferred = [f for f in all_loras if any(k in f.lower() for k in kws)]
    others = [f for f in all_loras if f not in preferred]
    return [LORA_OFF] + preferred + others


def _round32(v):
    return max(64, int(round(v / 32.0)) * 32)


def _compute_canvas_size(src_w, src_h, mode):
    if mode.startswith("跟随原视频"):
        return _round32(src_w), _round32(src_h)

    if mode.startswith("省显存"):
        max_area = 672 * 384
    else:
        max_area = 768 * 1344

    area = float(src_w * src_h)
    scale = 1.0
    if area > max_area:
        scale = math.sqrt(max_area / area)
    if not mode.startswith("省显存"):
        short_edge = min(src_w, src_h) * scale
        if short_edge > 768.0:
            scale *= 768.0 / short_edge

    return _round32(src_w * scale), _round32(src_h * scale)


def _align_guide_frames(frames):
    n = int(frames.shape[0])
    if n < 5:
        raise ValueError(
            "原视频有效帧数不足 5 帧（当前 {} 帧），H3 角色替换至少需要 5 帧。".format(n)
        )
    aligned = ((n - 5) // 17) * 17 + 5
    return frames[:aligned], aligned


def _resize_frames_bhwc(frames, tw, th):
    if int(frames.shape[2]) == tw and int(frames.shape[1]) == th:
        return frames
    x = frames.movedim(-1, 1)
    x = comfy.utils.common_upscale(x, tw, th, "lanczos", "disabled")
    return x.movedim(1, -1)


def _build_swap_prompt(desc):
    text = (desc or "").strip()
    if not text:
        text = "person"
    if "body_swap:" in text.lower():
        return text
    clean_details = " ".join(text.splitlines()).strip().rstrip(".。")
    if not clean_details:
        clean_details = "person"
    return _BODY_SWAP_V11_TEMPLATE.format(details=clean_details)


def _apply_named_lora(model, lora_name, strength=1.0):
    if not lora_name or lora_name == LORA_OFF:
        return model, 0
    lora_path = folder_paths.get_full_path_or_raise("loras", lora_name)
    lora_sd = comfy.utils.load_torch_file(lora_path, safe_load=True)
    return _apply_lora_to_model(model, lora_sd, float(strength))


def _zero_out_cond(positive):
    out = []
    for t, d in positive:
        nd = d.copy()
        if "pooled_output" in nd and nd["pooled_output"] is not None:
            nd["pooled_output"] = torch.zeros_like(nd["pooled_output"])
        out.append([torch.zeros_like(t), nd])
    return out


def _sample_h3(model, positive, negative, latent, seed, steps, sampler_name, scheduler, sigmas=None):
    latent_image = comfy.sample.fix_empty_latent_channels(model, latent["samples"])
    noise = Noise_RandomNoise(int(seed))

    if sigmas is None:
        sched_name = _bz_sched.resolve(scheduler) if hasattr(_bz_sched, "resolve") else scheduler
        model_sampling = model.get_model_object("model_sampling")
        sigmas_t = comfy.samplers.calculate_sigmas(model_sampling, sched_name, int(steps)).cpu()
    else:
        sigmas_t = sigmas

    sampler = comfy.samplers.sampler_object(sampler_name)
    guider = comfy.samplers.CFGGuider(model)
    guider.set_conds(positive, negative)
    guider.set_cfg(1.0)

    noise_mask = latent.get("noise_mask", None)
    x0_output = {}
    callback = latent_preview.prepare_callback(model, max(1, int(sigmas_t.shape[-1]) - 1), x0_output)
    disable_pbar = not comfy.utils.PROGRESS_BAR_ENABLED

    samples = guider.sample(
        noise.generate_noise({"samples": latent_image}),
        latent_image,
        sampler,
        sigmas_t,
        denoise_mask=noise_mask,
        callback=callback,
        disable_pbar=disable_pbar,
        seed=noise.seed,
    )
    samples = samples.to(comfy.model_management.intermediate_device())

    out_latent = latent.copy()
    out_latent["samples"] = samples
    return out_latent


class BanZhang_H3CharSwapOneClick:
    """🎭 H3 角色替换一体机（v1.1 傻瓜版）"""

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "模型": ("MODEL", {"tooltip": "H3 底模（ref2va 或 hybrid）"}),
                "CLIP": ("CLIP", {"tooltip": "H3 文本编码器"}),
                "视频VAE": ("VAE", {"tooltip": "H3 视频 VAE"}),
                "新角色图": ("IMAGE", {"tooltip": "要换上去的新角色参考图（<Picture 1>）"}),
                "角色描述": ("STRING", {
                    "default": "young woman, slender build, oval face, long black hair, wearing a white dress",
                    "multiline": True,
                    "tooltip": "填新角色外貌特征（建议英文，留空也能跑），自动套用官方 v1.1 模板。\n"
                               "若自己写了 body_swap: 开头的完整提示词则直接原样使用。",
                }),
                "换人LoRA": (_list_loras_prioritized(("character_swap", "body_swap", "角色替换")), {
                    "default": LORA_OFF,
                    "tooltip": "推荐选 minimax_h3_character_swap_v1.1_ref2va_fro.safetensors（权重固定 1.0）。\n"
                               "只作用于一采，不污染「纯净模型」输出。",
                }),
                "加速LoRA": (_list_loras_prioritized(("turbo", "dmd", "4步", "8步", "高清化")), {
                    "default": LORA_OFF,
                    "tooltip": "可选 8步 DMD 或 4步加速 LoRA（权重固定 1.0）；若已外接多LoRA管理器则保持关闭。",
                }),
                "画质档位": ([
                    "均衡推荐（自动匹配画布）",
                    "省显存快速（672×384档）",
                    "跟随原视频（仅对齐32网格）",
                ], {
                    "default": "均衡推荐（自动匹配画布）",
                    "tooltip": "自动保持原视频宽高比并对齐 32 网格，不拉伸变形。",
                }),
                "步数": ("INT", {
                    "default": 8, "min": 1, "max": 50, "step": 1,
                    "tooltip": "配 8步 DMD 填 8，配 4步 LoRA 填 4；若接了「自定义Sigmas」则以 Sigmas 为准。",
                }),
                "采样器": (comfy.samplers.KSampler.SAMPLERS, {"default": "euler"}),
                "调度器": (_bz_sched.schedulers(), {"default": "simple"}),
                "随机种子": ("INT", {
                    "default": 1, "min": 0, "max": 0xffffffffffffffff,
                    "control_after_generate": True,
                }),
            },
            "optional": {
                "原视频": ("VIDEO", {"tooltip": "接官方 LoadVideo 或视频合并（与「原视频帧」二选一）"}),
                "原视频帧": ("IMAGE", {"tooltip": "接图像帧序列，如 BZ_RippleClip（与「原视频」二选一）"}),
                "音频VAE": ("VAE", {"tooltip": "可选：H3 音频 VAE"}),
                "自定义Sigmas": ("SIGMAS", {"tooltip": "可选：接外部 ManualSigmas 时自动覆盖步数"}),
            },
        }

    RETURN_TYPES = ("LATENT", "CONDITIONING", "MODEL", "IMAGE")
    RETURN_NAMES = ("潜空间", "正条件", "纯净模型", "对齐原帧")
    OUTPUT_TOOLTIPS = (
        "一采换人完成后的 AV 潜空间：直接接解码出片或二采放大",
        "带参考图与对齐 Guide 的正条件",
        "不含换人 LoRA 的纯净模型（含 SigmaShift + 加速 LoRA），直接连二采防人脸漂移",
        "对齐分辨率与帧数后的原视频帧，可直接连「图像对比」",
    )
    FUNCTION = "run"
    CATEGORY = "👨‍🏫班长/MiniMax H3"

    def run(self, 模型, CLIP, 视频VAE, 新角色图, 角色描述,
            换人LoRA, 加速LoRA, 画质档位, 步数, 采样器, 调度器, 随机种子,
            原视频=None, 原视频帧=None, 音频VAE=None, 自定义Sigmas=None):
        # 1) 取原视频帧 + 自动对齐 H3 帧周期 (17n+5) 与 32 像素网格
        raw_frames = resolve_input_frames(原视频帧, 原视频)
        aligned_frames, frame_count = _align_guide_frames(raw_frames)
        src_h, src_w = int(aligned_frames.shape[1]), int(aligned_frames.shape[2])
        tw, th = _compute_canvas_size(src_w, src_h, 画质档位)
        guide_px = _resize_frames_bhwc(aligned_frames, tw, th)

        # 2) 自动套用 v1.1 官方模板
        prompt = _build_swap_prompt(角色描述)
        print("🎭 [H3角色替换一体机] 画布 {}x{} | 帧数 {} (原 {} 帧)".format(
            tw, th, frame_count, int(raw_frames.shape[0])
        ))

        # 3) 官方 MiniMaxH3ReferenceToVideo + MiniMaxH3AddGuide(frame_idx=0)
        r2v_out = _unpack_node_output(
            MiniMaxH3ReferenceToVideo.execute(
                clip=CLIP,
                prompt=prompt,
                width=tw,
                height=th,
                length=frame_count,
                ref_image_size="match",
                vae=视频VAE,
                audio_vae=音频VAE,
                ref_images={"image1": 新角色图},
            )
        )
        positive, av_latent = r2v_out[0], r2v_out[1]

        guide_out = _unpack_node_output(
            MiniMaxH3AddGuide.execute(
                positive=positive,
                latent=av_latent,
                frame_idx=0,
                vae=视频VAE,
                audio_vae=音频VAE,
                image=guide_px,
                audio=None,
            )
        )
        positive = guide_out[0]

        # 4) 模型准备：内置 SigmaShift(12/3) → 加速LoRA(纯净模型) → 换人LoRA(一采用)
        shift_out = _unpack_node_output(
            MiniMaxH3SigmaShift.execute(模型, shift_video=12.0, shift_audio=3.0)
        )
        work_model = shift_out[0]

        clean_model, n_turbo = _apply_named_lora(work_model, 加速LoRA, 1.0)
        if n_turbo:
            print("🎭 [H3角色替换一体机] 已加载加速LoRA: {} (补丁层数={})".format(加速LoRA, n_turbo))

        swap_model, n_swap = _apply_named_lora(clean_model, 换人LoRA, 1.0)
        if n_swap:
            print("🎭 [H3角色替换一体机] 已加载换人LoRA: {} (补丁层数={})".format(换人LoRA, n_swap))

        # 5) 零负条件 + 采样（cfg=1.0）
        negative = _zero_out_cond(positive)
        out_latent = _sample_h3(
            model=swap_model,
            positive=positive,
            negative=negative,
            latent=av_latent,
            seed=随机种子,
            steps=步数,
            sampler_name=采样器,
            scheduler=调度器,
            sigmas=自定义Sigmas,
        )

        return (out_latent, positive, clean_model, guide_px)


NODE_CLASS_MAPPINGS = {
    "BanZhang_H3CharSwapOneClick": BanZhang_H3CharSwapOneClick,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "BanZhang_H3CharSwapOneClick": "🎭 H3 角色替换一体机（v1.1 傻瓜版）",
}
