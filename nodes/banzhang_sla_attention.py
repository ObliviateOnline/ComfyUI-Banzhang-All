# -*- coding: utf-8 -*-
"""
👨‍🏫 班长 H3 注意力加速节点

让 MiniMax-H3 生成得更快：注意力只重点算真正重要的部分，画质基本不变。
内部用的是 ComfyUI 官方 comfy-kitchen 的 sol-attn 内核（自适应挑块：画面
复杂的地方多留、简单的地方少留）；显卡或环境不支持时自动回退到自带的
Triton 内核，节点照常工作。

MiniMax-H3 走的是官方那条「块级替换」路子：QKV 每 4096 个 token 现算一小片
直接喂内核，完整 QKV 从头到尾不存在。比"先把完整 QKV 算出来再稀疏"省掉约
1.9 GB 显存（47135 长度实测 2.40G vs 4.28G），在大分辨率 / 分块放大时不容易
顶到显存上限，加速也就不会忽有忽无。

接在 MODEL 线上：放在 LoRA 加载器之后、采样器之前即可。
分辨率 / 时长越高，提速越明显。

「画面多长才值得加速」由节点首次使用时在本机实测一次并缓存，不用手填。
运行报告只打印在后台控制台（不看也不影响出图）。
"""

import logging

log = logging.getLogger("BanzhangSLA")

# 傻瓜式预设档位：(省计算比例, 开头完整比例/步数, 末尾精修比例/步数, 稳速固定top-k, 触发加速最少步数)
# · 音频保护与计算块大小(64)全部内置锁定为最优值，不再暴露给用户防误操作。
# · 开头/末尾采用总步数比例（0.20 = 前 20%、0.10 = 后 10%，至少 1 步），
#   自动适配 4 步 / 6 步 / 8 步 / 20 步等任意步数，无需手调。
# · 除「全程狂飙」外，其余档位在总步数 <= 2（如 2 步二采精修）时自动走完整算，
#   确保即使挂在总线上也不会误伤二采画质。
SLA_PRESET_OFF = "🚫 关闭（不加速）"
_PRESETS = {
    SLA_PRESET_OFF: (0.0, 0, 0, False, 0),
    "🛡️ 稳画质（省80%·首尾精修）": (0.80, 0.20, 0.10, True, 3),
    "⚖️ 均衡推荐（省85%·稳速）": (0.85, 0.20, 0, True, 3),
    "⚡ 极速（省90%·稳速）": (0.90, 0.20, 0, True, 3),
    "🚀 全程狂飙（省90%·无首尾保护）": (0.90, 0, 0, True, 0),
}
SLA_PRESETS = _PRESETS
_DEFAULT_PRESET = "⚖️ 均衡推荐（省85%·稳速）"


def apply_sla_preset(model, preset_name=_DEFAULT_PRESET):
    """按预设档位给 H3 模型挂上 SLA 加速（供独立节点与 H3 显存优化节点共用）。"""
    sparsity, first_steps, last_steps, fixed_topk, min_steps = _PRESETS.get(
        preset_name, _PRESETS[_DEFAULT_PRESET]
    )
    if sparsity <= 0.0:
        log.info("[班长SLA] 当前档位「%s」，跳过加速（原速完整算）", preset_name)
        return model
    try:
        from ..sla import engine_status, patch_h3_sla

        log.info("[班长SLA] 档位：%s | 本机加速档位：%s", preset_name, engine_status())
        return patch_h3_sla(
            model,
            sparsity_ratio=sparsity,
            block_size=64,
            min_seq_len=0,
            dense_first_steps=first_steps,
            dense_last_steps=last_steps,
            protect_audio=True,          # 音频始终强制保护
            protect_cap=0,
            fixed_topk=fixed_topk,       # 稳速固定 top-k，告别时快时慢
            min_steps_to_accel=min_steps, # 2步及以下二采精修自动跳过保画质
        )
    except Exception as exc:
        log.warning(
            "[班长SLA] 加速没挂上，这次按不加速跑（不影响出图）。原因：%s: %s\n"
            "  常见情况：① ComfyUI 版本偏旧，没自带 comfy_kitchen（官方内核）"
            "② 显卡算力低于 sm_80 ③ ComfyUI 内部接口变了。",
            type(exc).__name__, exc)
        log.debug("[班长SLA] 挂载失败详情", exc_info=True)
        return model


class BanZhang_SLABlockSparseAttention:
    """H3 注意力加速（傻瓜版）：一键选档，内置音频保护与稳速模式。"""

    DESCRIPTION = (
        "让 MiniMax-H3 生成更快：拖出来接在「LoRA 之后、一采采样器之前」即可，无需调参。\n"
        "· 声音全程自动保护，不会把人声/配乐搞怪\n"
        "· 内置稳速模式，每步耗时稳定，不再忽快忽慢\n"
        "· 总步数 ≤ 2（如 2 步二采精修）自动走完整算保画质（全程狂飙档除外）\n"
        "\n【怎么选档】\n"
        "· 新手直接用默认「均衡推荐」即可\n"
        "· 想要更稳的细节 → 选「稳画质」\n"
        "· 赶时间/预览 → 选「极速」或「全程狂飙」\n"
        "（也可直接在「💾 H3 显存优化」节点里一站式开启，本节点保留供旧工作流兼容）"
    )

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "模型": ("MODEL",),
                "加速档位": (
                    list(_PRESETS.keys()),
                    {
                        "default": _DEFAULT_PRESET,
                        "tooltip": (
                            "一键选择加速强度（声音已自动全程保护，速度恒定不漂移）：\n"
                            "· 关闭：完全不加速，用于对比画质\n"
                            "· 稳画质：省 80%，开头+结尾完整算，最保细节（≤2步自动跳过）\n"
                            "· 均衡推荐（默认）：省 85%，第 1 步完整保构图（≤2步自动跳过）\n"
                            "· 极速：省 90%，第 1 步完整保构图，对齐官方加速档（≤2步自动跳过）\n"
                            "· 全程狂飙：省 90%，从头加速到尾，2步也强行加速"
                        ),
                    },
                ),
            },
        }

    RETURN_TYPES = ("MODEL",)
    FUNCTION = "apply_sla"
    CATEGORY = "👨‍🏫班长/模型优化"

    def apply_sla(self, 模型, 加速档位=_DEFAULT_PRESET, **kwargs):
        return (apply_sla_preset(模型, 加速档位),)


# ============================================================
# 节点注册
# ============================================================
NODE_CLASS_MAPPINGS = {
    "BanZhang_SLABlockSparseAttention": BanZhang_SLABlockSparseAttention,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "BanZhang_SLABlockSparseAttention": "🧠 H3 SLA 注意力加速",
}
