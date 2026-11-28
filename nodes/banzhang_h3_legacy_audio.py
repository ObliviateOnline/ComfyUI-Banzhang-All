# -*- coding: utf-8 -*-
"""🔊 H3 经典音频采样：把音频那一路的采样换算退回 ComfyUI v0.30 的做法。

为什么要这个节点
----------------
H3 一次去噪同时算画面和声音，两者节奏表不同（画面 shift=12、声音 shift=3），
而采样器只认一条 sigma，所以必须把音频折算到画面的时间轴上。两代做法不同：

  v0.30（旧）：音频 latent 原样不动，只在模型输出上乘一个导数系数 dσa/dσv。
  v0.31（新）：音频 latent 整体乘 σv/σa 缩放携带（carry），输出再做线性组合还原。

新法是为「支持更多采样器」（官方提交 bdcb886a），代价是 carry 用的是常数
audio_scale = shift/audio_shift = 4.0，而真实比值 σv/σa = 4 − 1.67·σv 是随 sigma
变化的曲线。多步链路每步跨度小，误差被后续步平均掉；四步链路每步跨度极大
（σ 直接从 1 → 0.75 → 0.5 → 0.25），差距没有步数去平均，直接落到成品音频上。

本节点不改 ComfyUI 任何源文件，只用 ModelPatcher 给「从这个节点接出去的模型」
打两个补丁，二者合起来等价于 v0.30 的行为：
  ① 把 model_sampling 换成 audio_scale 恒等于 1.0 的类
     → comfy/model_base.py 的 _scale_audio_slice 命中 `if scale == 1.0: return latent`
       → carry 缩放整段不执行
  ② 挂一个 diffusion_model wrapper，在模型输出后把 dσa/dσv 乘回音频那一路
     → 还原 v0.30 的速度换算

许可说明
--------
_slope() 里的公式取自 ComfyUI 官方 git 历史 bdcb886a 的删除行（ComfyUI 为
GPL-3.0，与本包 GPL-3.0-or-later 兼容），**不是复制第三方插件代码**。
"""

import torch

WRAPPER_KEY = "bzsa_h3_legacy_audio_slope"

# 一次性提示用的登记表：同一条链路反复采样时不要刷屏
_warned = set()


def _slope(sigma, from_shift, to_shift):
    """dσa/dσv —— 声音节奏曲线对画面节奏曲线的导数。

    σa = to_shift·b / (1 + (to_shift-1)·b)，其中 b 是 σ 反解回基准网格的值。
    对 b 求导再乘链式法则，化简即下面这个闭式。sigma 可以是标量或张量。
    """
    base = sigma / (from_shift + sigma * (1.0 - from_shift))
    num = to_shift * (1.0 + (from_shift - 1.0) * base) ** 2
    den = from_shift * (1.0 + (to_shift - 1.0) * base) ** 2
    return num / den


def _make_slope_wrapper(node_id):
    """造出往 diffusion_model 上挂的 wrapper（闭包带节点号，方便日志定位）。"""

    def legacy_slope(executor, *args, **kwargs):
        out = executor(*args, **kwargs)

        # out 必须是 [画面速度, 声音速度] 两路，不是这个形状就说明上游模型不是
        # H3 的 packed 输出，此时什么都不该做。
        if not isinstance(out, (list, tuple)) or len(out) < 2:
            return out

        opts = None
        for a in args:
            if isinstance(a, dict) and "minimax_h3_sigma_shift_video" in a:
                opts = a
                break
        if opts is None:
            for v in kwargs.values():
                if isinstance(v, dict) and "minimax_h3_sigma_shift_video" in v:
                    opts = v
                    break
        if opts is None:
            opts = kwargs.get("transformer_options") or {}

        # 防呆①：上游已经有节点登记过 shift，就沿用它，不让本节点悄悄改采样节奏
        sv = float(opts.get("minimax_h3_sigma_shift_video", 12.0))
        sa = float(opts.get("minimax_h3_sigma_shift_audio", 3.0))

        # 防呆②：若官方 ModelSamplingMiniMaxH3 被接在本节点【下游】，它会重新
        # 打开 carry，此时 forward 自己已经把闭环做完了，我们再乘 slope 就是
        # 双重变换 —— 宁可本节点无效，也绝不能把音频算得更坏。
        payload = kwargs.get("minimax_payload")
        if isinstance(payload, dict):
            carried = float(payload.get("audio_scale", 1.0))
            if carried != 1.0:
                key = (node_id, "carry_reopened")
                if key not in _warned:
                    _warned.add(key)
                    print(
                        "⚠️ [班长·H3经典音频采样] 本节点【下游】又有节点打开了 carry"
                        "（audio_scale=%.3f），slope 换算已自动跳过，避免双重变换。"
                        "请把「H3 经典音频采样」放到 ModelSamplingMiniMaxH3 / "
                        "ModelSamplingAV 之后才有效。" % carried
                    )
                return out

        timestep = None
        if len(args) >= 2:
            timestep = args[1]
        else:
            timestep = kwargs.get("timestep")
        if timestep is None:
            return list(out)
        sigma_v = (timestep.flatten()[0] / 1000.0).to(out[1].device).float().clamp(min=1e-6)

        s = _slope(sigma_v, sv, sa).to(out[1].dtype)
        return [out[0], out[1] * s]

    return legacy_slope


class BanZhangH3LegacyAudioSampling:
    """🔊 H3 经典音频采样：退回 v0.30 的音频换算，专治四步链路音频退化。

    串在 LoRA / SageAttention 这类模型补丁【之后】，输出的 MODEL 同时接给
    BasicGuider 和 BasicScheduler。不要与官方 ModelSamplingMiniMaxH3 串联。
    """

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "model": ("MODEL",),
                "enabled": ("BOOLEAN", {
                    "default": True,
                    "label_on": "启用",
                    "label_off": "关闭（原样透传）",
                    "tooltip": "关掉就原样透传，方便同 seed 挂/不挂 A/B 对比，"
                               "不用拔线、不用删节点。",
                }),
                "shift_video": ("FLOAT", {
                    "default": 12.0, "min": 0.01, "max": 100.0, "step": 0.01,
                    "label": "画面节奏 shift",
                    "tooltip": "画面节奏 shift，H3 出厂标定 12.0。这是扩散节奏参数，"
                               "不是音量或音质旋钮，保持默认。",
                }),
                "shift_audio": ("FLOAT", {
                    "default": 3.0, "min": 0.01, "max": 100.0, "step": 0.01,
                    "label": "声音节奏 shift",
                    "tooltip": "声音节奏 shift，H3 出厂标定 3.0。同上，改动会让采样器"
                               "施加的缩放与模型 undo 的数值对不上，保持默认。",
                }),
            },
            "hidden": {"unique_id": "UNIQUE_ID"},
        }

    RETURN_TYPES = ("MODEL",)
    RETURN_NAMES = ("模型",)
    FUNCTION = "patch"
    CATEGORY = "👨‍🏫班长/风格控制"
    DESCRIPTION = (
        "把 H3 音频那一路的采样换算退回 ComfyUI v0.30 的做法（关闭 v0.31 引入的 "
        "audio-carry 缩放，恢复 dσa/dσv 速度换算）。四步链路音频发闷/退化可试。"
        "放在 LoRA 等模型补丁之后；不要与 ModelSamplingMiniMaxH3 串联。"
    )

    def patch(self, model, enabled=True, shift_video=12.0, shift_audio=3.0, unique_id=None):
        if not enabled:
            print("ℹ️ [班长·H3经典音频采样] 开关已关闭，模型原样透传（未打补丁）。")
            return (model,)

        # 依赖全部延迟导入：老版本 ComfyUI 缺模块时要明确报错，
        # 不能在 import 期把整包带崩（本包 __init__ 每组 try/except 会静默置空）。
        try:
            import comfy.model_sampling as ms
            import comfy.patcher_extension as pe
            from comfy.ldm.minimax.model import MiniMaxH3Model
        except Exception as e:
            raise RuntimeError(
                "当前 ComfyUI 缺少 MiniMax H3 相关模块（comfy.ldm.minimax / "
                "comfy.model_sampling），无法打这个补丁：%s" % e
            )

        inner = getattr(model, "model", None)
        dm = getattr(inner, "diffusion_model", None) if inner is not None else None
        if not isinstance(dm, MiniMaxH3Model):
            raise ValueError("「H3 经典音频采样」只适用于 MiniMax H3 模型，"
                             "接进来的模型不是 H3（%s）" % type(dm).__name__)

        type_name = str(getattr(getattr(inner, "model_type", None), "name", ""))
        if type_name and type_name != "FLOW_AV":
            raise ValueError("H3 经典音频采样只适用于音视频(FLOW_AV)模型，"
                             "当前是 %s" % type_name)

        patched = model.clone()
        if not callable(getattr(patched, "add_object_patch", None)):
            raise RuntimeError("当前 ComfyUI 不支持模型对象补丁（add_object_patch）")
        if not callable(getattr(patched, "add_wrapper_with_key", None)):
            raise RuntimeError("当前 ComfyUI 不支持模型输出 wrapper（add_wrapper_with_key）")

        # ① 关掉 carry：audio_scale 恒 1.0
        class _LegacyAudioSampling(ms.ModelSamplingDiscreteFlow, ms.CONST):
            @property
            def audio_scale(self):
                return 1.0

        original = patched.get_model_object("model_sampling")
        new_sampling = _LegacyAudioSampling(getattr(inner, "model_config", None))
        new_sampling.set_parameters(shift=float(shift_video))
        if hasattr(original, "noise_scale") and callable(getattr(new_sampling, "set_noise_scale", None)):
            new_sampling.set_noise_scale(original.noise_scale)
        patched.add_object_patch("model_sampling", new_sampling)

        # ② 还原 v0.30 的 slope 换算（按 key 幂等，重复执行只覆盖不叠加）
        patched.remove_wrappers_with_key(pe.WrappersMP.DIFFUSION_MODEL, WRAPPER_KEY)
        patched.add_wrapper_with_key(
            pe.WrappersMP.DIFFUSION_MODEL, WRAPPER_KEY, _make_slope_wrapper(unique_id)
        )

        # 把 shift 值登记给 DiT：forward 要靠它反推每步的 σa
        opts = patched.model_options.setdefault("transformer_options", {})
        opts["minimax_h3_sigma_shift_video"] = float(shift_video)
        opts["minimax_h3_sigma_shift_audio"] = float(shift_audio)

        old_name = type(original).__name__
        print(
            "✅ [班长·H3经典音频采样] 已退回 v0.30 音频换算：carry 关闭"
            "（%s → %s，audio_scale 1.0），slope dσa/dσv 已挂上；"
            "shift 画面 %.2f / 声音 %.2f。注意画面可能随之轻微变化。"
            % (old_name, _LegacyAudioSampling.__name__, float(shift_video), float(shift_audio))
        )
        return (patched,)

    @classmethod
    def IS_CHANGED(cls, enabled=True, shift_video=12.0, shift_audio=3.0):
        return "on=%s|sv=%.4f|sa=%.4f" % (enabled, float(shift_video), float(shift_audio))


NODE_CLASS_MAPPINGS = {
    "BanZhang_H3_LegacyAudioSampling": BanZhangH3LegacyAudioSampling,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "BanZhang_H3_LegacyAudioSampling": "🔊 H3 经典音频采样（v0.30 换算）",
}
