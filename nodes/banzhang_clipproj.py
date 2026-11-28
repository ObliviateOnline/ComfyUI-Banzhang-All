"""🎬 文本编码器投影（Plato's Key）：把原生加载的小编码器投进 H3 的 5120 维空间。

极简外挂：接原生「加载 CLIP」的 clip 口 + 选投影矩阵，输出可直接接 H3。
"""

import logging

from ..core.banzhang_clipproj_core import PlatosCLIP
from ..core.banzhang_clipproj_proj import (
    list_projections, load_platos_key, register_folder)

# 必须在 INPUT_TYPES 求值前注册目录，否则下拉列表看不到 models/clip_projections/ 里的文件。
register_folder()


class BanzhangClipProjLoader:
    """接原生 CLIP + 选 Plato's Key 矩阵，输出可直接接 H3 的 CLIP。"""

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "clip": ("CLIP", {
                    "tooltip": "接入原生「加载 CLIP」输出的编码器（如 Qwen3.5 / Qwen3.8 / Gemma 4）"}),
                "projection": (list_projections(), {
                    "tooltip": "Plato's Key 投影矩阵（.safetensors），放在 models/clip_projections/"}),
            },
        }

    RETURN_TYPES = ("CLIP",)
    RETURN_NAMES = ("clip",)
    FUNCTION = "load"
    CATEGORY = "👨‍🏫班长/MiniMax H3"
    DESCRIPTION = ("用 Plato's Key 把原生加载的小号文本编码器投影进 MiniMax H3 的 5120 维空间，"
                   "DiT 和采样器完全不动。")

    def load(self, clip, projection):
        """返回投影后的 CLIP，直接接 H3 的 clip 口。"""
        key = load_platos_key(projection)
        wrapped = PlatosCLIP(clip, key, strength=1.0)
        layer_desc = ("多层 %s" % key["layers"]) if key.get("layers") else ("第 %d 层" % int(key["tap"]))
        logging.info(
            "[班长·投影] Plato's Key %s | %s | %d -> %d 维",
            projection, layer_desc, key["d_in"], key["d_out"])
        return (wrapped,)


NODE_CLASS_MAPPINGS = {
    "BanzhangClipProjLoader": BanzhangClipProjLoader,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "BanzhangClipProjLoader": "🎬 文本编码器投影",
}
