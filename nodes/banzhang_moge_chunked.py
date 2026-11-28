# -*- coding: utf-8 -*-
"""📐 班长 · MoGe 分块法线（傻瓜版）：流式分块跑 MoGe 并直接渲染法线图，内存从 25GB+ 压到 1.9GB。"""

from __future__ import annotations

import torch
import comfy.utils
import comfy.model_management as model_management
from comfy_extras.nodes_moge import _normals_from_points, _render_normal

_DETAIL_PRESETS = {
    "快速(省时)": 2,
    "均衡(推荐)": 4,
    "精细(较慢)": 7,
}

_BATCH_PRESETS = {
    "极致省内存(1帧/批)": 1,
    "均衡推荐(4帧/批)": 4,
    "极速(8帧/批)": 8,
}


class BanZhang_MoGeChunkedNormal:
    CATEGORY = "👨‍🏫班长/MiniMax H3"
    FUNCTION = "run"
    RETURN_TYPES = ("IMAGE",)
    RETURN_NAMES = ("📐 法线图",)
    DESCRIPTION = (
        "傻瓜式分块法线生成节点：接上 MoGe 模型与视频画面即可直接输出法线图，"
        "每批算完立即释放中间内存，彻底告别 25GB+ 内存暴涨。"
        "默认开启省内存帧流（占普通画面 1/4 内存），直连 H3 多角色替换节点。"
    )

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "📐 法线模型": ("MOGE_MODEL", {"tooltip": "接官方 LoadMoGeModel 输出。"}),
                "🖼️ 视频画面": ("IMAGE", {"tooltip": "接「班长视频加载器」的「🖼️ 画面」输出口。"}),
                "🎚️ 精细度": (list(_DETAIL_PRESETS.keys()), {
                    "default": "均衡(推荐)",
                    "tooltip": "法线细节精细度：角色替换选「均衡(推荐)」即可，速度与质量最平衡。",
                }),
                "⚡ 省内存档位": (list(_BATCH_PRESETS.keys()), {
                    "default": "均衡推荐(4帧/批)",
                    "tooltip": "每批同时推理的帧数；显存紧张选「极致省内存(1帧/批)」，显存大可选「极速(8帧/批)」。",
                }),
            },
            "optional": {
                "💾 省内存帧流": (["开(推荐·省75%内存)", "关(标准画面)"], {
                    "default": "开(推荐·省75%内存)",
                    "tooltip": "开启后以轻量 uint8 帧流输出法线图（仅占 1/4 内存），直连 H3 多角色替换；若接其它不支持的第三方节点请选「关」。",
                }),
            },
        }

    def run(self, **kwargs):
        moge_model = kwargs["📐 法线模型"]
        image: torch.Tensor = kwargs["🖼️ 视频画面"]
        detail_label = kwargs.get("🎚️ 精细度", "均衡(推荐)")
        batch_label = kwargs.get("⚡ 省内存档位", "均衡推荐(4帧/批)")
        stream_label = kwargs.get("💾 省内存帧流", "开(推荐·省75%内存)")

        resolution_level = _DETAIL_PRESETS.get(detail_label, 4)
        batch_size = _BATCH_PRESETS.get(batch_label, 4)
        uint8_output = str(stream_label).startswith("开")

        total, height, width = int(image.shape[0]), int(image.shape[1]), int(image.shape[2])
        out_dtype = torch.uint8 if uint8_output else torch.float32
        result = torch.empty((total, height, width, 3), dtype=out_dtype, device="cpu")
        pbar = comfy.utils.ProgressBar(total)

        for start in range(0, total, batch_size):
            model_management.throw_exception_if_processing_interrupted()
            end = min(total, start + batch_size)
            chunk = image[start:end, ..., :3]
            if chunk.dtype == torch.uint8:
                chunk_f = chunk.to(dtype=torch.float32).mul_(1.0 / 255.0)
            else:
                chunk_f = chunk.float()
            bchw = chunk_f.movedim(-1, -3).contiguous()
            del chunk_f

            pred = moge_model.infer(
                bchw,
                resolution_level=int(resolution_level),
                fov_x=None,
                force_projection=True,
                apply_mask=False,
                refine_steps=3,
            )
            del bchw

            normal = pred.get("normal")
            if normal is None:
                normal = _normals_from_points(pred["points"])
            rendered = _render_normal(normal, False).detach().cpu()
            del pred, normal

            if uint8_output:
                result[start:end] = rendered.mul_(255.0).round_().clamp_(0, 255).to(torch.uint8)
            else:
                result[start:end] = rendered
            del rendered
            pbar.update_absolute(end)

        return (result,)


NODE_CLASS_MAPPINGS = {
    "BanZhang_MoGeChunkedNormal": BanZhang_MoGeChunkedNormal,
}
NODE_DISPLAY_NAME_MAPPINGS = {
    "BanZhang_MoGeChunkedNormal": "📐 班长 · MoGe 分块法线",
}
