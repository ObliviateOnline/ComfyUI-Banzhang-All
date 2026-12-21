"""MiniMax H3 终极放大（2 节点整合版）—— 移植自 LBH-123-AI 的
Minimax H3 Latent Upscaler (3D) + MMH3 Split Upscale，合并回「内置放大 + 空间分块重采样」形态。

- 放大：神经网络潜空间放大（3D，三模式：按倍数/目标尺寸/兆像素）
- 空间分块重采样：沿长边单轴切条，重采样后按「核心区独占」融合（每个像素只由唯一一块生成）
  - Euler 采样器：逐步同步——每 sigma 步算完所有 tile 融合成全局再推进，消除接缝
  - 非 Euler：逐块完整采样 + 核心区窗口融合
  - 音频恒透传（不参与空间分块）：2026-11-08 起移除「音频重绘强度」控件，
    重采样算出的联合音频一律丢弃，输出始终用一采原始音频（不稀释时间轴驱动音频）
  - 简化：overlap/fade 百分比参数

════════════════════════════════════════════════════════════════════════════════
  关键机制备忘（务必先读，勿乱改）
════════════════════════════════════════════════════════════════════════════════

【干净上下文机制】—— 本节点消除「接缝 / 分身（小人）」的核心，模型档与插值档共用。
  - 分块采样时，每块用「核心区二值掩码」作为 denoise_mask 注入采样：
      1 区 = 核心区（本块唯一负责生成、且唯一被采纳的像素范围）；
      0 区 = overlap 边带（保留放大后的原始像素，t≈0.999，只作上下文条件喂给模型）。
  - 融合窗口与掩码完全同形（核心区二值）：相邻块核心区严格互补覆盖 → 每个像素只由
    唯一一块生成，既不会把静态底图混进接缝（重影），也不会让相邻两块在同一处各生成
    一遍（接缝处多余重复画面）。
  - Euler 路径额外做「干净上下文画布」：块外余量每步换成静态底图按视觉条件时间步
    （t≈0.999）重加噪注入，让相邻块边界两侧看到同一份内容逐步收敛（防接缝/防分身）。

【1.5x 分块奇数起点/宽度 → 接缝错位】
  - H3 模型按 2×2 patch 网格工作（坐标、offset 均以 latent 格 // 2 计）。
  - tile 起点与 stride 必须对齐到 2 的倍数（ALIGN=2），否则 patch 坐标错位半格，
    非整数倍放大（如 1.5x）时相邻块接缝处出现重影/错位。
  - 已修：_compute_tile_starts 里 stride/overlap 均按 ALIGN 对齐偶数。

【三线性插值档「整幅糊 + 重影」根因 与 预显影（已移除）】—— 历史，勿复活
  问题：
    模型档底图是神经网络放大产物，含高频、符合真实 latent 分布；插值档底图是
    F.interpolate 三线性插值的纯数学拉伸，缺高频、偏离真实分布（糊）。
    干净上下文机制默认「底图 = 可信干净内容」，模型档成立、插值档不成立：
    把模糊插值底图当干净参照钉进 overlap 边带 → 模型被告知"周围就是这么糊" →
    核心区也照着糊底图重绘 → 整幅糊 + 生成内容与模糊带对不上（重影）。
  关键澄清：高起始 sigma（如 0.93）下，底图进入采样的「唯一反复通道」是干净上下文
    （每步每块把底图切片按 t≈0.999 钉进重叠带），不是一次性的初始混合。所以整幅发糊
    的主导污染源是干净上下文，而非初始 x 里底图占比低（0.93 下底图仅 ~7%）。

  错误尝试（已否决，勿重蹈）：
    方案一「插值档禁用干净上下文」→ 糊/重影虽减，但干净上下文的防接缝/防分身作用
    被一并砍掉 → 接缝、分身（小人）回归。故干净上下文不能一刀切禁用。

  过渡方案 —— 预显影（develop），2026-11-08 已整体移除：
    曾经在放大之后、分块重绘之前做一次「整幅、低强度、少步数」采样，把插值底图
    磨出高频再进干净上下文；由参数节点「预显影步数 / 预显影强度」控制。
    移除原因：2026-10 免模型档换成最近邻精确 / 区域平均 / 最近邻（过渡带 0 格），
    底图本就无模糊带，预显影只剩「把边缘再重绘一遍」的副作用，反而诱发轮廓双线
    重影。参数节点已无这两个控件，主节点对应的执行分支已删，pre_steps 恒 0。
    保留上面 33~45 行的根因分析，是为了别再把「禁用干净上下文」当解法捡回来。

【轮廓重影：根因 = 底图自带过渡带】—— 2026-10 定论，务必先读
  现象：非整数倍（50→64、64→88 等）时物体轮廓出现跟轮廓走线的重影；
        预显影步数 0 时遍布、1 时只剩零星；倍数越大越严重。
  根因：底图若自带 1~2 格模糊带，后续重采样的「锐化」只能在模糊边旁另画一条
        新边 = 轮廓双线重影。边缘原样保留（过渡带 0 格）则只会更清晰、不分叉。
  用户实测确认（最高优先级，压倒任何理论推断）：
    画面效果最好的是 最近邻精确、区域平均、最近邻 —— 正是过渡带 0 格的那三项。
    球面(1 格)、双线性/三线性/双三次(2 格) 实测都更差，双三次最差，
    故这四种已从下拉移除，只保留上述三项 + 真实模型档。
  已证伪的假说一（勿再沿用）：「非整数倍最近邻产生 1x/2x 条纹 → 16 像素轮廓错位」。
    该假说曾驱动一次改版（按倍数自动切最近邻/三线性），被直接实测推翻：圆盘轮廓
    逐行跳变 3 vs 2 格、竖直/水平硬边位置 0 错位；所谓「27 处错位」只是源索引
    统计量，不产生可见轮廓位移。改用三线性并未解决问题。
  已证伪的判断二（勿再沿用）：在把全部方式列成可选项后，又按「零过冲 + 常数保真」
    把球面(bislerp) 标成「实测最优、建议先试」。用户实跑发现它不如那三个零过渡带的。
    → 「过冲 / 常数偏差」不是决定画面观感的指标，「过渡带宽度」才是。
  当时的选型结论：免模型档的判据 = 过渡带 0 格，只留最近邻精确 / 区域平均 /
    最近邻三项 + 真实模型档（自动切换两次都选错，故不再按倍数切换）。
    2026-11-08 更新：⚡ 免模型插值档**整体从「放大模型」下拉移除**，只留真实模型；
    预显影此前也已移除。下方 139 行起的历史标签与插值实现仅为老工作流兼容保留，
    不再是可选路线，别照着这段去加新档位。
  仍存疑、需继续分离的两个方向（不要凭推理下结论）：
    A) 后续重采样的去噪强度过高 → 模型在原有边缘旁重新画一条边；
    B) 干净上下文边带钉住旧底图（t≈0.999）而核心区已重绘 → 同一轮廓两个版本。
    分离方法：把倍数改成整数倍（×2）跑一次；若重影仍在，则根因在重采样而非插值。

════════════════════════════════════════════════════════════════════════════════
"""
import math
import os
import glob
import gc
import re
from collections import OrderedDict
import torch
import torch.nn as nn
import torch.nn.functional as F
from einops import rearrange

import folder_paths
import comfy.conds
import comfy.model_management
import comfy.model_patcher
import comfy.ops
import comfy.sample
import comfy.samplers
import comfy.utils
import comfy.nested_tensor
import latent_preview
from comfy_extras.nodes_custom_sampler import Noise_RandomNoise
from comfy.k_diffusion.sampling import to_d
from comfy.ldm.minimax.model import VISUAL_COND_TIMESTEP as _VISUAL_COND_TIMESTEP

from ..core.banzhang_h3_tile_pos import (
    install as _install_tile_pos,
    set_tile_offset as _set_tile_offset,
    clear_tile_offset as _clear_tile_offset,
)

# 导演台的「放大重绘条件未升级」标记：条件与一采逐字相同时，二采三采纯属
# 白跑，本节点据此直通。口径与导演台/csglide_assets 共用一份。
from ..core.csglide_assets import hd_upgraded as _hd_upgraded

# 内置调度器（bong_tangent / beta57）：选项只取「真的能算」的集合，
# 未知名字由 resolve 回退 —— 见 banzhang_schedulers 里 20261101 的说明。
from ..core import banzhang_schedulers as _bz_sched
from ..core.h3_lbh_upscale_2d import LBHVideoUpscaler2D, upscale_video_2d

# 自定义参数类型（legacy 直接使用类型名字符串）
H3_UPSCALE_PARAM = "H3_UPSCALE_PARAM"
H3_SPATIAL_PARAM = "H3_SPATIAL_PARAM"
H3_TEMPORAL_PARAM = "H3_TEMPORAL_PARAM"

VAE_DOWNSAMPLE = 16
ALIGN = 2
# 放大模型目录
_LATENT_UPSCALE_FOLDER = "latent_upscale_models"

# ============================================================
# ⚡ 免模型插值档 —— 2026-11-08 已从「放大模型」下拉移除
# ------------------------------------------------------------
# 下拉现在只列 latent_upscale_models 目录里的真实模型（见 scan_models）。
# 本段保留的是**历史标签常量 + 运行时兼容识别**：已保存工作流里仍存着 "⚡ ..."
# 字符串（含更早的三线性档），删掉识别会让老工程一跑就报错。前缀判定见
# _is_free_model，界面不再提供、运行时仍认，与 LEGACY_TRILINEAR_LABEL 同一口径。
# ⚠ 这些标签不能以 "(" 开头，否则会被 _run_upscale 当作缺模型占位符拦截。
#
# 【历史选型依据（2026-10-02 实测），留档勿重蹈】
#   只保留实测最好的三项，共同点 = 硬边过渡带 0 格（边缘原样保留、不被抹开）：
#     · 最近邻精确  · 区域平均  · 最近邻
#   机理：后续重采样要在原边缘上「锐化」。底图若自带 1~2 格模糊带，锐化时
#   只能在模糊边旁另画一条新边 = 轮廓双线重影；边缘若原样保留，锐化只会让
#   这条边更清晰，不会分叉出第二条。故判据是「过渡带是否为 0」。
#
#   已删（实测不如上面三项，故不再提供）：
#     · 球面 bislerp  过渡带 1 格 —— 曾被误标「实测最优」，实跑证明不如三项
#     · 双线性/三线性 过渡带 2 格 —— 边缘被抹开
#     · 双三次        过渡带 2 格 + 值域过冲 72 格 —— 还会造出分布外值
#     · lanczos       不可用：官方实现内部转 uint8 并按多波段处理，24 通道报错
#   （删前实测数据，28x50 -> 36x64，latent 1 格 = 16 像素：
#      最近邻精确/区域平均/最近邻 过渡带 0 格；球面 1 格；双线性·三线性·双三次 2 格；
#      双三次过冲 72 格；lanczos TypeError。）
#
# 区域平均的已知代价：非整数倍下 adaptive_avg_pool 会把边界格算两遍
# （实测均值偏移 1.55e-2）。实测画面上这个代价可接受，故仍保留。
# ============================================================
FREE_MODEL_LABEL_PREFIX = "⚡ "

NEAREST_MODEL_NAME = "⚡ 最近邻插值（免模型）"
AREA_MODEL_NAME = "⚡ 区域平均插值（免模型）"
NEAREST_EXACT_MODEL_NAME = "⚡ 最近邻精确（免模型）"

# 三个标签只用于 _free_model_interpolate 的分支判定，不再拼进任何下拉。
# 已从下拉移除、但仍需识别的历史标签：早期版本提供过「⚡ 三线性插值（免模型）」，
# 已保存的工作流里存的仍是这个字符串。保留识别与执行分支，否则老工作流会报错。
LEGACY_TRILINEAR_LABEL = "⚡ 三线性插值（免模型）"

if _LATENT_UPSCALE_FOLDER not in folder_paths.folder_names_and_paths:
    folder_paths.add_model_folder_path(
        _LATENT_UPSCALE_FOLDER,
        os.path.join(folder_paths.models_dir, _LATENT_UPSCALE_FOLDER)
    )


def _is_free_model(model_name):
    """是否免模型插值档（按前缀识别，新方式无需再登记）。"""
    return isinstance(model_name, str) and model_name.startswith(FREE_MODEL_LABEL_PREFIX)



# ============================================================
# 放大模型归一化统计（24 通道）
# ============================================================
LATENTS_MEAN = [
    0.858090341091156, -0.9606591463088989, 1.0661640167236328, -0.5090325474739075,
    -0.2727581858634949, -1.3675414323806763, -0.2553254961967468, -0.26907554268836975,
    -0.5376840829849243, -0.0464097298681736, 0.6657370328903198, 0.19690127670764923,
    -0.5460608005523682, -0.4035342037677765, -0.23683024942874908, 0.25928452610969543,
    -0.30133944749832153, 0.211341992020607, -1.1206848621368408, 0.3581933379173279,
    -0.04225143790245056, 0.2604829967021942, 0.22864092886447906, 0.7056031823158264,
]
LATENTS_STD = [
    1.2223774194717407, 1.2767263650894165, 1.6831774711608887, 1.7549455165863037,
    1.5636216402053833, 2.194143533706665, 0.9653137922286987, 1.0569885969161987,
    0.841948926448822, 0.7729952931404114, 1.8955937623977661, 0.946841835975647,
    0.7996809482574463, 0.44988900423049927, 0.7197399735450745, 0.6936293244361877,
    2.961095094680786, 2.7694199085235596, 3.0496184825897217, 2.1088054180145264,
    3.276226282119751, 3.1627357006073, 2.2816812992095947, 2.6127843856811523,
]


def _make_norm_tensors(device, dtype):
    mean = torch.tensor(LATENTS_MEAN, dtype=dtype, device=device).view(1, -1, 1, 1, 1)
    std = torch.tensor(LATENTS_STD, dtype=dtype, device=device).view(1, -1, 1, 1, 1)
    return mean, std


def _resolve_device(backend):
    if backend == "cpu":
        return torch.device("cpu")
    if backend == "cuda":
        return torch.device("cuda" if torch.cuda.is_available() else "cpu")
    raise ValueError(f"不支持的设备：{backend}")


# ============================================================
# 3D 放大网络组件
# ============================================================
# 放大器的层一律用 comfy.ops 的等价物（而不是 torch.nn 原生层）。
# 原因：ModelPatcherDynamic 只对带 comfy_cast_weights 标记的层做动态换入换出，
# 原生 nn.Conv3d / nn.Linear / nn.GroupNorm 没有这个标记，会被整体常驻在显存里
# —— 包了 Dynamic 也享受不到动态显存。换成 comfy.ops 后权重才真正可换出。
# 没被 Dynamic 接管时（比如 CPU 模式），这些层的 comfy_cast_weights 保持 False，
# forward 走原生实现，行为与 torch.nn 逐位一致。
_DWI = comfy.ops.disable_weight_init


def normalization(channels):
    return _DWI.GroupNorm(32, channels)


def zero_module(module):
    for p in module.parameters():
        if not getattr(p, "is_meta", False):
            p.detach().zero_()
    return module


class AttnBlock3D(nn.Module):
    def __init__(self, in_channels):
        super().__init__()
        self.norm = normalization(in_channels)
        self.q = _DWI.Conv3d(in_channels, in_channels, 1)
        self.k = _DWI.Conv3d(in_channels, in_channels, 1)
        self.v = _DWI.Conv3d(in_channels, in_channels, 1)
        self.proj_out = _DWI.Conv3d(in_channels, in_channels, 1)

    def forward(self, x):
        h = self.norm(x)
        q = rearrange(self.q(h), "b c t h w -> b 1 (t h w) c")
        k = rearrange(self.k(h), "b c t h w -> b 1 (t h w) c")
        v = rearrange(self.v(h), "b c t h w -> b 1 (t h w) c")
        h = F.scaled_dot_product_attention(q, k, v)
        h = rearrange(h, "b 1 (t h w) c -> b c t h w", t=x.shape[2], h=x.shape[3], w=x.shape[4])
        return x + self.proj_out(h)


class ResBlockEmb3D(nn.Module):
    def __init__(self, channels, emb_channels, dropout=0, out_channels=None):
        super().__init__()
        self.out_channels = out_channels or channels
        self.in_layers = nn.Sequential(
            normalization(channels), nn.SiLU(),
            _DWI.Conv3d(channels, self.out_channels, 3, padding=1),
        )
        self.emb_layers = nn.Sequential(
            nn.SiLU(), _DWI.Linear(emb_channels, 2 * self.out_channels),
        )
        self.out_norm = normalization(self.out_channels)
        self.out_layers = nn.Sequential(
            nn.SiLU(), nn.Dropout(p=dropout),
            zero_module(_DWI.Conv3d(self.out_channels, self.out_channels, 3, padding=1)),
        )
        self.skip = (
            _DWI.Conv3d(channels, self.out_channels, 1)
            if self.out_channels != channels else nn.Identity()
        )

    def forward(self, x, emb):
        h = self.in_layers(x)
        emb_out = self.emb_layers(emb).type(h.dtype)
        while len(emb_out.shape) < len(h.shape):
            emb_out = emb_out[..., None]
        scale, shift = torch.chunk(emb_out, 2, dim=1)
        h = self.out_norm(h) * (1 + scale) + shift
        h = self.out_layers(h)
        return self.skip(x) + h


class TemporalConv(nn.Module):
    def __init__(self, channels, kernel_size=5):
        super().__init__()
        padding = kernel_size // 2
        self.norm = normalization(channels)
        self.dwconv = _DWI.Conv3d(channels, channels,
                                kernel_size=(kernel_size, 1, 1),
                                padding=(padding, 0, 0),
                                groups=channels)
        self.pwconv = _DWI.Conv3d(channels, channels, kernel_size=1)
        if not getattr(self.pwconv.weight, "is_meta", False):
            nn.init.zeros_(self.pwconv.weight)
        if self.pwconv.bias is not None and not getattr(self.pwconv.bias, "is_meta", False):
            nn.init.zeros_(self.pwconv.bias)

    def forward(self, x):
        identity = x
        h = self.norm(x)
        h = F.silu(h)
        h = self.dwconv(h)
        h = self.pwconv(h)
        return identity + h


class LatentResizer3D(nn.Module):
    def __init__(self, in_channels=24, in_blocks=12, out_blocks=12,
                 channels=512, dropout=0.1, attn=False,
                 temporal_every=2, temporal_kernel=5):
        super().__init__()
        self.conv_in = _DWI.Conv3d(in_channels, channels, 3, padding=1)
        embed_dim = 64
        self.embed = nn.Sequential(
            _DWI.Linear(1, embed_dim), nn.SiLU(), _DWI.Linear(embed_dim, embed_dim))

        self.in_blocks = nn.ModuleList()
        for b in range(in_blocks):
            if (b == 1 or b == in_blocks - 1) and attn:
                self.in_blocks.append(AttnBlock3D(channels))
            self.in_blocks.append(ResBlockEmb3D(channels, embed_dim, dropout))
            if temporal_every > 0 and b % temporal_every == 0:
                self.in_blocks.append(TemporalConv(channels, temporal_kernel))

        self.out_blocks = nn.ModuleList()
        for b in range(out_blocks):
            if (b == 1 or b == out_blocks - 1) and attn:
                self.out_blocks.append(AttnBlock3D(channels))
            self.out_blocks.append(ResBlockEmb3D(channels, embed_dim, dropout))
            if temporal_every > 0 and b % temporal_every == 0:
                self.out_blocks.append(TemporalConv(channels, temporal_kernel))

        self.norm_out = normalization(channels)
        self.conv_out = _DWI.Conv3d(channels, in_channels, 3, padding=1)

    def forward(self, x, scale=None, target_size=None, enable_chunking=True, chunk=None,
                compute_device=None, compute_dtype=None):
        if target_size is not None:
            size = target_size
        elif scale is not None:
            size = tuple(int(round(s * scale)) for s in x.shape[-3:])
        else:
            return x

        if size == x.shape[-3:]:
            return x

        B, C, T, H, W = x.shape

        # 时间维切块：3D 卷积网络处理长 T 时整段前向会爆显存，按 32 段切块 + 重叠
        # 融合（确定性，无重影——这跟采样阶段的时间分块是两码事）。
        tk = 0
        for b in self.in_blocks:
            if isinstance(b, TemporalConv):
                tk = b.dwconv.weight.shape[2]
                break
        overlap = tk
        # 块长原本写死 32。3D 卷积的激活随块长线性增长，8GB 卡在 32 上会在 Conv3D
        # 处 OOM（上游 issue/PR #46 实测：降到 12 就能跑完，峰值约 3.9GB）。
        # 现在块长由外部给定（自动按显存，或用户手选）。
        chunk = int(chunk) if chunk else 32
        chunk = max(overlap * 2 + 1, min(chunk, T))

        # 计算设备优先取调用方显式指定或 ModelPatcher 挂载的 self.device；
        # 动态显存（ModelPatcherDynamic）下原始权重留在 CPU，conv_in.weight.device
        # 是 cpu，不能拿它决定前向设备，否则整个 3D 卷积会误退到 CPU 上跑。
        calc_dev = (compute_device if compute_device is not None
                    else getattr(self, "device", None) or self.conv_in.weight.device)
        calc_dtype = compute_dtype if compute_dtype is not None else self.conv_in.weight.dtype
        if not enable_chunking or T <= chunk:
            seg = x.to(device=calc_dev, dtype=calc_dtype)
            return self._forward_seg(seg, scale, size).to(device=x.device, dtype=x.dtype)

        print(f"[H3放大] 时间分块：T={T} 块长={chunk} 块数={(T + chunk - 1) // chunk} 重叠={overlap}")

        # 整条输入 / 输出缓冲一律留在 x 所在设备：x 在 CPU 时它们不占显存，
        # 峰值只与当前段有关，不再随片长线性增长。
        x_padded = F.pad(x, (0, 0, 0, 0, overlap, overlap), mode='replicate')

        out_full = torch.zeros(B, C, T, size[-2], size[-1], device=x.device, dtype=x.dtype)
        weight_full = torch.zeros(1, 1, T, 1, 1, device=x.device, dtype=x.dtype)

        start = 0
        while start < T:
            seg_start = start
            seg_end = min(T, start + chunk)
            out_start = max(0, seg_start - overlap)
            out_end = min(T, seg_end + overlap)
            lo = max(0, out_start - overlap)
            hi = min(T + 2 * overlap, out_end + overlap)

            seg = x_padded[:, :, lo:hi].contiguous().to(device=calc_dev, dtype=calc_dtype)
            seg_size = (hi - lo, size[-2], size[-1])
            seg_out = self._forward_seg(seg, scale, seg_size)

            s0 = (out_start + overlap) - lo
            s1 = s0 + (out_end - out_start)
            valid_out = seg_out[:, :, s0:s1]
            n_valid = out_end - out_start

            weight = torch.ones(n_valid, device=x.device, dtype=x.dtype)
            if seg_start > out_start:
                blend_len = seg_start - out_start
                weight[:blend_len] = torch.arange(1, blend_len + 1, device=x.device, dtype=x.dtype) / (blend_len + 1)
            if out_end > seg_end:
                blend_len = out_end - seg_end
                weight[-blend_len:] = torch.arange(blend_len, 0, -1, device=x.device, dtype=x.dtype) / (blend_len + 1)

            # 段输出在 GPU 上算完立刻搬回 x 的设备累加，GPU 上不留下整条结果。
            w_dev = weight.view(1, 1, n_valid, 1, 1).to(device=valid_out.device, dtype=valid_out.dtype)
            out_full[:, :, out_start:out_end] += (valid_out * w_dev).to(device=x.device, dtype=x.dtype)
            weight_full[:, :, out_start:out_end] += weight.view(1, 1, n_valid, 1, 1)

            start += chunk
            del seg, seg_out, valid_out, w_dev
            if start % (chunk * 4) == 0:
                gc.collect()

        del x_padded
        out_full.div_(weight_full.clamp_(min=1e-8))
        return out_full

    def _forward_seg(self, x, scale, size):
        scale_emb = torch.tensor(
            [scale - 1 if scale is not None else 0.0],
            dtype=x.dtype, device=x.device).unsqueeze(0)
        emb = self.embed(scale_emb)

        x = self.conv_in(x)
        for b in self.in_blocks:
            if isinstance(b, ResBlockEmb3D):
                emb_t = emb.expand(x.shape[0], -1)
                x = b(x, emb_t)
            else:
                x = b(x)

        x = F.interpolate(x, size=size, mode="trilinear", align_corners=False)

        for b in self.out_blocks:
            if isinstance(b, ResBlockEmb3D):
                emb_t = emb.expand(x.shape[0], -1)
                x = b(x, emb_t)
            else:
                x = b(x)

        x = self.norm_out(x)
        x = F.silu(x)
        x = self.conv_out(x)
        return x


# ============================================================
# 放大模型加载
# ============================================================
MODEL_CACHE = OrderedDict()

# 放大模型常驻上限。缓存无上限时，换过的模型会一直占着内存/显存到进程结束，
# 表现就是「跑的队列越多越卡，重启才好」。上限 2 覆盖「来回切两个模型」的常态。
MODEL_CACHE_LIMIT = 2


def _release_patcher(patcher):
    """把放大器从 ComfyUI 的显存账本里摘掉，并确保权重回到 CPU。

    不摘的话 ComfyUI 会一直以为它还占着那份显存 —— 账本对不上，该腾的时候不腾，
    最后变成「放大器早就不用了，扩散模型却加载不进来」。
    """
    comfy.model_management.unload_model_and_clones(
        patcher, unload_additional_models=False)
    # 权重原本即留在 CPU（DynamicVRAM 按需换入 VBAR，普通模式由 patcher 搬移）；
    # unload/detach 完成后兜底确认无残留参数滞留 GPU，防止显存泄漏。
    if not patcher.is_dynamic():
        patcher.model.to("cpu")
    else:
        if any((not getattr(p, "is_meta", False)) and p.device.type != "cpu"
               for p in patcher.model.parameters()):
            patcher.model.to("cpu")
    patcher.model.device = torch.device("cpu")


def _cache_put(key, patcher):
    """放入缓存并淘汰最久未用的，超上限的模型被丢弃后由 gc 回收。"""
    MODEL_CACHE[key] = patcher
    MODEL_CACHE.move_to_end(key)
    while len(MODEL_CACHE) > MODEL_CACHE_LIMIT:
        evicted_key, evicted = MODEL_CACHE.popitem(last=False)
        _release_patcher(evicted)
        print(f"[H3放大] 缓存超限，已释放放大模型: {evicted_key}")
    gc.collect()


def clear_model_cache():
    """彻底清空放大模型缓存（供卸载/清理类节点调用）。"""
    if MODEL_CACHE:
        print(f"[H3放大] 清空放大模型缓存（{len(MODEL_CACHE)} 个）")
        for patcher in MODEL_CACHE.values():
            _release_patcher(patcher)
    MODEL_CACHE.clear()
    gc.collect()


def scan_models():
    """下拉列表 = latent_upscale_models 目录里的真实放大模型（2026-11-08 起只列真模型）。

    ⚡ 免模型插值档已从下拉移除，但下方 _is_free_model / _free_model_interpolate
    与那几个历史标签常量**必须保留**：已保存工作流里存着这些字符串（含更早的
    「⚡ 三线性插值（免模型）」），删掉识别会让老工程一跑就报错。
    即「界面不再提供、运行时仍兼容」，与 LEGACY_TRILINEAR_LABEL 的既有做法一致。
    """
    names = [
        name for name in folder_paths.get_filename_list(_LATENT_UPSCALE_FOLDER)
        if os.path.splitext(name)[1].lower() in (".pth", ".safetensors")
    ]
    if names:
        return names
    return [f"(请将模型放入: {folder_paths.get_folder_paths(_LATENT_UPSCALE_FOLDER)[0]})"]


# ============================================================
# 免模型插值执行（2026-11-08 起仅为老工作流兼容，不再是可选放大路线）
# ------------------------------------------------------------
# 【两次判断错误留下的教训，勿重蹈】
#   错误一（条纹论）：曾按「非整数倍最近邻的 1x/2x 条纹造成 16 像素轮廓错位」把
#     非整数倍改走三线性。该结论被直接实测推翻——圆盘轮廓逐行跳变 3 vs 2 格、
#     竖直/水平硬边位置 0 错位，所谓「27 处错位」只是源索引统计量，不产生可见位移。
#   错误二（本轮）：在已把全部方式列成可选项后，又按「零过冲 + 常数保真」把
#     bislerp 排到首位、标注「实测最优」。用户实际跑完发现最好的是
#     最近邻精确 / 区域平均 / 最近邻（即过渡带 0 格的那三项），bislerp 反而不如它们。
#     → 我用来排序的指标（过冲、常数偏差）根本不是决定画面观感的那个。
#
# 【真正的判据】过渡带宽度，而非过冲或拉伸均匀性
#   后续重采样要在原边缘上「锐化」。底图若自带 1~2 格模糊带，锐化时只能在
#   模糊边旁另画一条新边 = 轮廓双线重影；边缘若原样保留，锐化只会让这条边
#   更清晰，不会分叉出第二条。故「过渡带 0 格」才是好底图的标准。
#   这也解释了为何带插值的方式（双线性/三线性/双三次）实测都更差。
#
# 各选项一律走各自纯粹的算子，不再按倍数自动切换——自动切换两次都选错了。
# ============================================================
def _free_model_interpolate(s, t, h_out, w_out, model_name):
    """按标签执行对应的免模型插值。s 为 (B, C, T, H, W)。"""
    size = (t, h_out, w_out)
    if model_name == NEAREST_MODEL_NAME:
        return F.interpolate(s, size=size, mode="nearest")
    if model_name == NEAREST_EXACT_MODEL_NAME:
        return F.interpolate(s, size=size, mode="nearest-exact")
    if model_name == AREA_MODEL_NAME:
        return F.adaptive_avg_pool3d(s, (t, h_out, w_out))
    if model_name == LEGACY_TRILINEAR_LABEL:
        # 仅老工作流的旧标签保留历史的自动切换行为（整数倍最近邻 / 非整数倍三线性），
        # 以免改变既有工作流的结果基线。该标签已从下拉移除，此处只做兼容识别。
        if (h_out % s.shape[3] == 0) and (w_out % s.shape[4] == 0):
            return F.interpolate(s, size=size, mode="nearest")
        return F.interpolate(s, size=size, mode="trilinear", align_corners=False)
    # 老工作流里可能残留的其它历史标签（双线性/双三次/球面等曾短暂提供过），
    # 或新增方式时漏了登记：统一退回最近邻，不崩掉。
    return F.interpolate(s, size=size, mode="nearest")


def _load_raw_sd(path):
    if path.endswith('.safetensors'):
        try:
            from safetensors import safe_open
            with safe_open(path, framework="pt", device="cpu") as f:
                sd = {k: f.get_tensor(k) for k in f.keys()}
        except ImportError:
            from safetensors.torch import load_file
            sd = load_file(path, device='cpu')
    else:
        sd = torch.load(path, map_location='cpu', weights_only=False)
    if isinstance(sd, dict) and 'model' in sd:
        sd = sd['model']
    sd = {k: v.to(torch.float16) if v.dtype == torch.float8_e4m3fn else v
          for k, v in sd.items()}
    return sd


def _extract_upscaler_sd(sd):
    if any(k.startswith("upscaler.") for k in sd):
        return {k[len("upscaler."):]: v for k, v in sd.items() if k.startswith("upscaler.")}
    return sd


def _detect_arch(sd):
    cfg = {
        "in_channels": 24, "in_blocks": 12, "out_blocks": 12, "channels": 512,
        "dropout": 0.1, "attn": False, "temporal_every": 2, "temporal_kernel": 5,
    }
    if 'conv_in.weight' in sd:
        cfg["in_channels"] = sd['conv_in.weight'].shape[1]
        cfg["channels"] = sd['conv_in.weight'].shape[0]
    in_ids, out_ids = set(), set()
    temporal_seen = False
    for k in sd.keys():
        m = re.match(r'in_blocks\.(\d+)\.in_layers\.', k)
        if m:
            in_ids.add(int(m.group(1)))
        m = re.match(r'out_blocks\.(\d+)\.in_layers\.', k)
        if m:
            out_ids.add(int(m.group(1)))
        if 'dwconv.weight' in k:
            temporal_seen = True
    if in_ids:
        cfg["in_blocks"] = len(in_ids)
    if out_ids:
        cfg["out_blocks"] = len(out_ids)
    if temporal_seen:
        cfg["temporal_every"] = 2
        for k in sd.keys():
            if k.endswith('dwconv.weight'):
                cfg["temporal_kernel"] = sd[k].shape[2]
                break
    else:
        cfg["temporal_every"] = 0
    cfg["attn"] = any(k.endswith(".proj_out.weight") for k in sd.keys())
    return cfg


def _sd_native_dtype(sd):
    """取权重文件的原生精度（fp8 已在 _load_raw_sd 里转成 fp16）。"""
    t = sd.get("conv_in.weight")
    if t is None:
        t = next(iter(sd.values()), None)
    if t is None or not t.is_floating_point():
        return torch.float32
    if t.dtype in (torch.float8_e4m3fn, torch.float8_e5m2):
        return torch.float16
    return t.dtype


def _resolve_compute_dtype(native, device):
    """放大器的计算精度：跟随 ComfyUI 的全局 dtype 策略，只降不升。

    权重是 fp32、而全局策略是 fp16/bf16（多数卡的默认）时，按原生精度跑会让放大器
    独占一份 fp32 权重 + fp32 激活：显存翻倍、速度减半，还跟扩散模型的 dtype 策略
    打架。这里取「原生」与「全局」中更低的那个 —— 省显存省时间，且绝不升精度。
    CPU 一律 fp32（fp16 在 CPU 上既慢、算子又不全）—— 把 device 传进去，
    ComfyUI 自己就会对 CPU / MPS 给出 fp32，无需在这里另判。
    """
    mm = comfy.model_management
    if mm.should_use_bf16(device):
        policy = torch.bfloat16
    elif mm.should_use_fp16(device):
        policy = torch.float16
    else:
        policy = torch.float32
    _RANK = {torch.float16: 0, torch.bfloat16: 1, torch.float32: 2}
    return native if _RANK.get(native, 2) <= _RANK[policy] else policy


def _is_mixed_dtype(up_sd):
    """checkpoint 是否混了多种浮点精度。

    混合精度的放大器（典型：主体 BF16 + 上百个 FP16 fallback 张量）**不能**统一
    cast —— bf16 只有 8 位尾数、fp16 有 10 位，把 fp16 张量 cast 成 bf16 等于把它的
    值舍掉一截（上游 PR #53 修的就是这个：统一 cast 会 round away 那 150 个 FP16
    张量）。遇到这种 ckpt 必须保持每个张量自己的 dtype，否则放大器会带上精度损伤。
    """
    seen = {v.dtype for v in up_sd.values() if v.is_floating_point()}
    return len(seen) > 1


def load_model(name, device):
    """加载放大模型，返回一个包住它的 ComfyUI ModelPatcher。

    精度不再由用户选：按 ComfyUI 全局策略对齐（见 _resolve_compute_dtype）。
    包 ModelPatcher 是为了让放大器进 ComfyUI 的显存账本 —— 内核看得见它，才会
    在显存紧张时把它和别的模型一起排队驱逐，而不是像裸 nn.Module 那样谁也看不见、
    只能靠手工 .to("cpu") 碰运气。取用通过 load_models_gpu，卸载通过 _release_patcher。
    """
    # 先查缓存：命中就直接复用，不再白白读一遍 1GB 级的权重文件
    cache_key = f"{name}::{device.type}"
    hit = MODEL_CACHE.get(cache_key)
    if hit is not None:
        MODEL_CACHE.move_to_end(cache_key)
        return hit

    try:
        path = folder_paths.get_full_path_or_raise(_LATENT_UPSCALE_FOLDER, name)
    except Exception as e:
        raise FileNotFoundError(f"模型文件未找到：{name}") from e
    raw_sd = _load_raw_sd(path)
    up_sd = _extract_upscaler_sd(raw_sd)
    del raw_sd
    conv_2d = up_sd.get("resizer.conv_in.weight")
    is_lbh_2d = conv_2d is not None and conv_2d.ndim == 4
    native = _sd_native_dtype(up_sd)
    # 混合精度 ckpt 一个字节都不能统一 cast（见 _is_mixed_dtype），保持原生；
    # 单一精度的才按 ComfyUI 全局策略降精度省显存。
    mixed = _is_mixed_dtype(up_sd)
    compute_dtype = torch.float32 if is_lbh_2d and device.type == "cpu" else _resolve_compute_dtype(native, device)
    dtype = native if mixed else compute_dtype
    if not mixed:
        # 在 CPU 上按需原地转换单精度权重，不保留旧 state_dict 副本
        for k in list(up_sd.keys()):
            v = up_sd[k]
            if v.is_floating_point() and v.dtype != dtype:
                up_sd[k] = v.to(dtype=dtype)
    # 在 meta 设备上建空骨架 + assign=True 直接接管 CPU 张量：
    # 避免先分配 ~2.6GB 的 FP32 临时空权重再拷贝（RAM 峰值立省一半以上），
    # 同时保留混合精度 ckpt 每个张量各自的 dtype。
    with torch.device("meta"):
        if is_lbh_2d:
            model = LBHVideoUpscaler2D(up_sd)
        else:
            cfg = _detect_arch(up_sd)
            model = LatentResizer3D(
                in_channels=cfg["in_channels"], in_blocks=cfg["in_blocks"], out_blocks=cfg["out_blocks"],
                channels=cfg["channels"], dropout=cfg["dropout"], attn=cfg["attn"],
                temporal_every=cfg["temporal_every"], temporal_kernel=cfg["temporal_kernel"],
            )
    try:
        model.load_state_dict(up_sd, strict=True, assign=True)
    except RuntimeError as exc:
        if not is_lbh_2d:
            raise
        raise RuntimeError(f"无法加载 LBH 2D 放大权重「{name}」，请确认是 LBH 2D Conv v1。") from exc
    del up_sd
    gc.collect()
    # 关键：保持原始权重在 CPU（offload_device），绝不在包 CoreModelPatcher 之前
    # .to(device)！否则 DynamicVRAM（ModelPatcherDynamic）下权重会永久钉死在 GPU，
    # 卸载释放不了且与 VBAR / CPU Pinned HostBuffer 多重占坑。
    # 实际搬上 GPU 由 _run_upscale 里的 load_models_gpu([patcher]) 统一按账本管理。
    model.eval().requires_grad_(False)
    model.device = torch.device("cpu")
    model._bz_compute_dtype = compute_dtype
    load_dev = device
    if load_dev.type == "cuda" and load_dev.index is None:
        load_dev = comfy.model_management.get_torch_device()
    patcher = comfy.model_patcher.CoreModelPatcher(
        model, load_device=load_dev, offload_device=torch.device("cpu"),
        size=sum(p.numel() * p.element_size() for p in model.parameters()))
    _cache_put(cache_key, patcher)
    arch = "LBH 2D" if is_lbh_2d else "3D"
    print(f"[H3放大] 已加载放大模型：{name} | 网络：{arch} | 计算精度：{compute_dtype}"
          f"（权重原生 {native}"
          f"{'｜混合精度 ckpt，保持各张量原生精度' if mixed else '，已按 ComfyUI 全局精度策略对齐'}）| "
          f"参数量：{sum(p.numel() for p in model.parameters()):,} | "
          f"显存托管：{'动态（按层换入换出，权重常驻 CPU）' if patcher.is_dynamic() else '普通（按需进出显存）'}")
    return patcher


def _run_upscale(video, param, out_device=None):
    """内置执行 3D 放大（只放大视频，返回放大后的 video tensor）。"""
    model_name = param["model_name"]
    if model_name.startswith('('):
        raise ValueError("请先将模型文件放入 latent_upscale_models 目录")
    mode = param["mode_code"]
    device = param.get("device", "cuda")
    orig_dtype = video.dtype
    orig_device = video.device
    dev = _resolve_device(device)

    force_unload = param.get("force_unload", "auto")
    if force_unload == "auto":
        # 优化 1：显存充裕（≥6GB 空闲）时留 ComfyUI 账本自然托管与多段热复用，吃紧时再立即卸载
        if dev.type == "cuda":
            try:
                _free_u = comfy.model_management.get_free_memory(dev)
                force_unload = (_free_u < 6 * 1024 ** 3)
            except Exception:
                force_unload = True
        else:
            force_unload = False

    # C1：加载 658MB 权重之前不把整条 latent 搬上显卡，只读形状。
    b, c, t, h_in, w_in = video.shape
    downsample = VAE_DOWNSAMPLE

    if mode == "scale":
        scale_val = param["scale"]
        w_pixel_target = w_in * downsample * scale_val
        h_pixel_target = h_in * downsample * scale_val
        effective_scale = scale_val
    elif mode == "target":
        w_pixel_target = float(param["width"])
        h_pixel_target = float(param["height"])
        effective_scale = (w_pixel_target / (w_in * downsample) + h_pixel_target / (h_in * downsample)) / 2.0
    elif mode == "megapixels":
        target_pixels = param["megapixels"] * 1024 * 1024
        aspect_ratio = w_in / h_in
        h_pixel_target = (target_pixels / aspect_ratio) ** 0.5
        w_pixel_target = h_pixel_target * aspect_ratio
        effective_scale = (w_pixel_target / (w_in * downsample) + h_pixel_target / (h_in * downsample)) / 2.0
    else:
        raise ValueError(f"不支持的放大模式：{mode}")

    # 宽高严格等比：先定唯一 scale 算高，再用「实际高度比例」回推宽度。
    # 原实现对 w/h 各自做 round(像素/32)*32，非整数倍时横竖缩放比例必然不同
    # （实测 50x28：@1.1x 差 4.34%、@1.25x 差 3.56%、@1.75x 差 2.60%）
    # → 画面被非均匀拉伸，垂直边与水平边位移量不同。
    # 现改为只对齐到 2（H3 patch_size=(1,2,2)，model.py:477；不对齐时模型
    # pad_to_patch_size 会自动补零，故无需 16/32 对齐），且宽度由实际高度比例
    # 反推而非独立取整 → 两方向共用同一比例。
    # 实测误差：@1.1x 4.34%→0.79%、@1.25x 3.56%→1.18%、@1.75x 2.60%→0.33%，
    # 整数倍仍为 0%。残余误差仅来自末位对齐到 2，在 latent 尺度下不可见。
    scale_out = float(effective_scale)
    h_out = max(2, int(round(h_in * scale_out)) // 2 * 2)
    w_out = max(2, int(round(w_in * (h_out / h_in))) // 2 * 2)

    if effective_scale < 1.0 and (w_out < w_in or h_out < h_in):
        raise ValueError("该模型仅支持放大（有效倍数 >= 1.0）。")
    if w_out == w_in and h_out == h_in:
        return video

    print(f"[H3放大] 潜空间 {w_in}x{h_in} -> {w_out}x{h_out} | "
          f"像素 {w_out * downsample}x{h_out * downsample} | 倍数={scale_out:.3f} | "
          f"实际宽×{w_out / w_in:.4f} 高×{h_out / h_in:.4f}")

    # ⚡ 免模型插值档：2026-11-08 已不再出现在下拉里，这里只服务**老工作流兼容**。
    # 已保存工程里存着 "⚡ ..." 字符串（含早期的三线性档），仍按各自的历史算子执行，
    # 保证重开旧工程的结果基线不变。新工程走不到这个分支。
    if _is_free_model(model_name):
        int_multiple = (h_out % h_in == 0) and (w_out % w_in == 0)
        s_free = video.to(device=dev, copy=True)
        with torch.inference_mode():
            out = _free_model_interpolate(s_free, t, h_out, w_out, model_name)
        out = out.to(device=orig_device, dtype=orig_dtype)
        # 区域平均在非整数倍下会把边界格算两遍（均值偏移，实测 1.55e-2），如实提示
        warn = ""
        if model_name == AREA_MODEL_NAME and not int_multiple:
            warn = (" ⚠ 区域平均在非整数倍下会把边界格重复计入，"
                    "均值可能轻微偏移；整数倍时该方式等价纯复制、无此问题。")
        print(f"[H3放大] ✅ 免模型插值完成：{model_name} | "
              f"{'整数倍' if int_multiple else f'非整数倍 ×{w_out / w_in:.3f}'}"
              f"{warn}")
        return out

    if dev.type == "cuda":
        comfy.model_management.soft_empty_cache()
    # 读 1GB 级权重 + 实例化可能要好几秒，取消时不必再等下去
    comfy.model_management.throw_exception_if_processing_interrupted()
    patcher = load_model(model_name, dev)
    # 经 ComfyUI 账本加载：显存放得下就原地放（不惊动别的模型），放不下时由
    # ComfyUI 按真实体积挑该卸的卸 —— 比手工 free_memory 估得准。
    # 动态显存模式交由 VBAR 按层换入换出；普通模式保持 force_full_load 避免逐层慢搬。
    comfy.model_management.load_models_gpu(
        [patcher], force_full_load=(not patcher.is_dynamic()))
    model = patcher.model
    # 按已解析的计算精度跑（见 _resolve_compute_dtype）
    compute_dtype = getattr(model, "_bz_compute_dtype", None) or next(model.parameters()).dtype
    calc_dev = patcher.load_device if dev.type == "cuda" else dev
    if isinstance(model, LBHVideoUpscaler2D):
        target_dev = orig_device if out_device is None else out_device
        mean, std = _make_norm_tensors(calc_dev, compute_dtype)
        chunk = 32
        if calc_dev.type == "cuda":
            free = comfy.model_management.get_free_memory(calc_dev)
            # 同时留出卷积工作区。时间上下文是感受野要求，显存紧张时只缩短块的有效部分。
            bytes_per_frame = b * model.channels * h_out * w_out * compute_dtype.itemsize * 6
            chunk = max(1, min(chunk, int(free * 0.65) // bytes_per_frame - 2 * model.context))
        print(f"[H3放大] LBH 2D | 锐度 1 | 每块 {chunk} 个潜空间帧，单侧上下文 {model.context}")
        try:
            with torch.inference_mode():
                return upscale_video_2d(model, video, (h_out, w_out), mean, std, chunk, target_dev)
        finally:
            if force_unload:
                _release_patcher(patcher)
                if calc_dev.type == "cuda":
                    comfy.model_management.soft_empty_cache()

    if dev.type == "cuda":
        # 峰值 ≈ 权重 + 单块激活：整条输入 / 输出 latent 留在内存，峰值与片长解耦。
        _w_bytes = sum(p.numel() * p.element_size() for p in model.parameters())
        _loaded_bytes = int(patcher.loaded_size()) if hasattr(patcher, "loaded_size") else 0
        _unloaded_w = max(0, _w_bytes - _loaded_bytes)
        _per_frame = c * h_out * w_out * compute_dtype.itemsize
        _est = int(_unloaded_w + _per_frame * _UP_ACT_PER_STEP * _UP_CHUNK_DEFAULT)
        _free = comfy.model_management.get_free_memory(calc_dev)
        print(f"[H3放大] 显存预估（单块口径）：待载权重 {_fmt_mem(_unloaded_w)}（总 {_fmt_mem(_w_bytes)}） + "
              f"默认块激活约 {_fmt_mem(_est - _unloaded_w)} = {_fmt_mem(_est)} / "
              f"当前空闲 {_fmt_mem(_free)}；整条 latent 在内存，峰值与片长解耦")
    # C2：整条 latent 与归一化都放内存，显卡上只留权重和当前时间块。
    # 用 fp32 在 CPU 侧累加，比原来 GPU fp16 累加更稳，不会引入新伪影。
    cpu = torch.device("cpu")
    s = video.to(device=cpu, dtype=torch.float32, copy=True)
    norm_mean, norm_std = _make_norm_tensors(cpu, torch.float32)
    # 放大器的时间分块长度：0 = 按空闲显存自动挑（见 _auto_upscale_chunk）。
    # 这是放大器内部 3D 卷积的切块，与主节点的「时间分块参数」（重采样分段）无关。
    # 2026-11-08 起参数节点不再暴露手动档，temporal_chunk 恒为 0；自动档是按
    # 8GB 卡实测标定的（块长 32 会 OOM、12 能跑完），是必要的防 OOM 能力，不是可删的摆设。
    _tk = 5
    for _b in model.in_blocks:
        if isinstance(_b, TemporalConv):
            _tk = int(_b.dwconv.weight.shape[2])
            break
    _chunk = int(param.get("temporal_chunk", 0) or 0)
    if _chunk <= 0:
        _w_bytes_all = sum(p.numel() * p.element_size() for p in model.parameters())
        _loaded_bytes_all = int(patcher.loaded_size()) if hasattr(patcher, "loaded_size") else 0
        _w_remain = max(0, _w_bytes_all - _loaded_bytes_all)
        _free_for_chunk = (comfy.model_management.get_free_memory(calc_dev)
                           if dev.type == "cuda" else 0)
        _chunk = _auto_upscale_chunk(
            _free_for_chunk, _tk, c, h_out, w_out,
            compute_dtype.itemsize, _w_remain)
        print(f"[H3放大] 时间分块：自动档按空闲显存取块长 {_chunk}（上限 {_UP_CHUNK_DEFAULT}）"
              f" | 单块预算约 {_fmt_mem(int(c * h_out * w_out * compute_dtype.itemsize * _UP_ACT_PER_STEP * _chunk))}"
              f" | 整条 latent 在内存")
        if _chunk <= _UP_CHUNK_MIN:
            print(f"[H3放大] ⚠ 当前显存只够块长 {_UP_CHUNK_MIN} —— 这已经是最碎的一档：\n"
                  "        再省只能降低「放大倍数」，或先释放其它模型占用的显存。")
    with torch.inference_mode():
        # 原地归一化与反归一化：避免在 CPU 上再复制 2 份全尺寸 FP32 潜空间
        s.sub_(norm_mean).div_(norm_std)
        out = model(s, scale=effective_scale, target_size=(t, h_out, w_out),
                    chunk=_chunk, compute_device=calc_dev, compute_dtype=compute_dtype)
        del s
        out.mul_(norm_std).add_(norm_mean)
    if force_unload:
        # 显存吃紧时立即从 ComfyUI 账本摘掉，避免跟扩散模型抢显存
        _release_patcher(patcher)
        print("[H3放大] ✅ 放大模型已移出显存（权重留在 CPU 缓存供复用）。")
        if dev.type == "cuda":
            comfy.model_management.soft_empty_cache()
            gc.collect()
    else:
        print("[H3放大] ⚡ 显存充裕，放大模型交由 ComfyUI 账本热复用（显存紧张时自动换出）。")

    # 放大器移出显存之后才把成品搬回目标设备，避免「权重 + 整条输出」同时占卡；
    # 若调用方指定 out_device=cpu（如后续开启时间分块），则直接留在内存不再上卡。
    target_dev = orig_device if out_device is None else out_device
    return out.to(device=target_dev, dtype=orig_dtype)


def is_h3_av_latent(samples):
    return (samples is not None and samples.is_nested and len(samples.tensors) == 2
            and samples.tensors[0].ndim == 5 and samples.tensors[0].shape[1] == 24
            and samples.tensors[1].ndim == 4 and samples.tensors[1].shape[1] == 32)


def px_to_lat(px):
    return max(ALIGN, (round(px / VAE_DOWNSAMPLE) // ALIGN) * ALIGN)


def snap_align(v):
    return max(0, int(round(v / ALIGN)) * ALIGN)


# ============================================================
# 采样
# ============================================================
def build_guider(model, cond):
    guider = comfy.samplers.CFGGuider(model)
    guider.inner_set_conds({"positive": cond})
    return guider


def _build_sigmas(model, scheduler, steps, denoise):
    if denoise is not None and float(denoise) <= 0.0:
        return torch.FloatTensor([])
    total_steps = int(steps)
    if denoise is not None and denoise < 1.0:
        total_steps = max(int(steps), int(steps / denoise))
    sigmas = comfy.samplers.calculate_sigmas(
        model.get_model_object("model_sampling"), _bz_sched.resolve(scheduler),
        total_steps).cpu()
    return sigmas[-(int(steps) + 1):]


def sample_piece(piece, cond, model, noise_tensor, seed, sampler, sigmas, callback=None,
                 denoise_mask=None):
    """采样一块。denoise_mask 语义 1=生成 0=保留（干净上下文）：
    分块时把 overlap 边带标成 0，让模型在边带读到放大后的原始像素（t≈0.999），
    块外真实内容从第一步可见 → 空背景块不凭空补主体（防小人）、边界两侧看到
    同一份内容逐步收敛（防接缝）。"""
    latent = dict(piece)
    latent_image = latent["samples"]
    latent_image = comfy.sample.fix_empty_latent_channels(
        model, latent_image,
        latent.get("downscale_ratio_spacial", None),
        latent.get("downscale_ratio_temporal", None),
    )
    latent["samples"] = latent_image
    noise_mask = latent.get("noise_mask")
    if denoise_mask is not None:
        noise_mask = denoise_mask
    guider = build_guider(model, cond)
    if callback is None:
        x0_output = {}
        callback = latent_preview.prepare_callback(guider.model_patcher, sigmas.shape[-1] - 1, x0_output)
    disable_pbar = not comfy.utils.PROGRESS_BAR_ENABLED
    samples = guider.sample(
        noise_tensor, latent_image, sampler, sigmas,
        denoise_mask=noise_mask, callback=callback,
        disable_pbar=disable_pbar, seed=seed,
    )
    return samples.to(comfy.model_management.intermediate_device())


# ============================================================
# 参数整合节点
# ============================================================
# 显存预设 → 空间瓦片尺寸（tile 像素宽）
# tile 越小 = 切块越多 = 峰值显存越低，但接缝风险与总耗时上升。
# 4/6 GB 档按等比外推补上（4G 沿用放大器侧 4G 档的 8 条同量级思路），
# 供小显存卡使用；实际峰值仍由 _fit_n_tiles_to_free_vram 按空闲显存兜底。
# 每档可单独指定重叠带（格）。不指定时退回 _OVERLAP_MIN_CELLS。
# 8GB 档刻意把 tile 调小、重叠压到 6 格：该档原本 tile=352（22 格）在 72 格画布上
# 只切 3 块，而每块实际宽度 = stride(24) + 2×重叠(8) = 40 格 —— 重叠带吃掉 40%，
# 单块 token 反而比一采整幅还多。压到 20 格 tile / 6 格重叠后：切 4 块、每块 30 格、
# token 降 25%。6 格（96 像素）仍高于会出亮条的 4 格下限，接缝风险可控。
_VRAM_PRESETS = {
    "4 GB":  {"tile": 224, "overlap": 6},
    "6 GB":  {"tile": 288, "overlap": 6},
    "8 GB":  {"tile": 320, "overlap": 6},
    "12 GB": {"tile": 448, "overlap": 8},
    "16 GB": {"tile": 512, "overlap": 8},
    "24 GB": {"tile": 640, "overlap": 10},
}
# 空间分块固定推荐值（对应 LBH 官方默认，普通用户无需调整）
_OVERLAP_RATIO = 0.25
# 重叠带绝对下限（格）：小瓦片（4G/6G）按 0.25 比例算出的重叠带只有 4 格，接缝两侧
# 互相"看不到"对方 → 对不齐 → 亮条、随画面闪。给重叠带设绝对下限，保证任何瓦片都有
# 足够边界上下文（8 格 = 12G/16G 档的水平）。只加宽边带，不改块数与核心区宽度。
_OVERLAP_MIN_CELLS = 8
_MIN_TILE = 256

# ── 放大阶段的时间分块（放大器内部 3D 卷积的切块，与重采样阶段的「每块帧数」是两码事）
# 块长原本写死 32：3D 卷积的激活随块长线性增长，8GB 卡在 32 上会在 Conv3D 处 OOM
# （上游 PR #46 实测：降到 12 就能跑完，峰值约 3.9GB；块越小越省显存、越慢）。
# 下限 12：块长必须大于 2×overlap（temporal kernel 通常 5，即 10）才有核心区可言，
# 再小只会被 forward 夹回 11，等于没调。12 也正是上游实测救活 8GB 卡的那个值。
# 2026-11-08：手动档下拉（"32"/"24"/"16"/"12"）已从参数节点移除，
# temporal_chunk 恒 0 = 自动按空闲显存挑块长，故不再需要 _UP_CHUNK_CHOICES。
_UP_CHUNK_DEFAULT = 32
_UP_CHUNK_MIN = 12
# 标定依据：上游那组实测（4060 8GB / bf16 / 块长 12 / 输出 latent 44×76，峰值 3.9GB）。
# 扣掉权重后，「块长 + 2×overlap」这段在 3D 网络里的激活 ≈ 单步输出体积的 900 倍
# （22 步 × 0.153MB × 900 ≈ 3.0GB，加权重约 3.9GB，与实测吻合）。
_UP_ACT_PER_STEP = 900
_UP_BUDGET_RATIO = 0.8


def _auto_upscale_chunk(free_bytes, overlap, c, h_out, w_out, itemsize, weight_bytes=0):
    """按空闲显存挑放大器的时间分块长度；拿不到显存信号就用默认块长（不猜小）。

    C3 口径：整条输入 / 输出 latent 已留在内存，显卡常驻只有
    「放大器权重 + 当前一个时间块（含两端重叠）+ 该块的激活」，
    因此预算按单块算，片长翻倍不应改变块长。
    weight_bytes 仍保守扣一次：不同 ComfyUI 版本的账本读数口径不一致，
    多扣只会让块长偏小变慢，不会把余量算厚导致 OOM。
    """
    if not free_bytes or free_bytes <= 0:
        return _UP_CHUNK_DEFAULT
    per_step = max(1, c * h_out * w_out * itemsize)
    act_per_step = per_step * _UP_ACT_PER_STEP
    usable = free_bytes - int(weight_bytes)
    if usable <= 0:
        return _UP_CHUNK_MIN
    chunk = int((usable * _UP_BUDGET_RATIO) // act_per_step) - 2 * int(overlap)
    return max(_UP_CHUNK_MIN, min(_UP_CHUNK_DEFAULT, chunk))
# 显存兜底的估算常数（见 _fit_n_tiles_to_free_vram）：
#   _ATT_BYTES_PER_TOKEN：单个注意力 token 的隐藏态字节数（H3 hidden × fp16 的量级）
#   _ATT_ACT_FACTOR：同时存活的激活倍数，与放大器侧 act_factor=12 同量级，保守取
_ATT_BYTES_PER_TOKEN = 4096
_ATT_ACT_FACTOR = 12


class BanZhang_MMH3_UpscaleParams:
    """把「放大 / 空间分块」两组参数打包进一个节点。
    界面已简化：放大给核心参数，空间分块用「显存预设」一键搞定。"""

    @classmethod
    def INPUT_TYPES(cls):
        from ..core.h3_temporal_core import list_temporal_models
        return {
            "required": {
                # ---- 放大 ----
                "放大模型": (scan_models(), {"tooltip":
                                                   "latent_upscale_models 目录下的 H3 放大模型。"
                                                   "自动识别原有 3D 权重与 LBH 2D Conv v1 权重，2D 使用上游默认锐度 1。\n"
                                                   "2026-11-08 起下拉只列真实模型文件：⚡ 免模型插值档已移除，"
                                                   "不再作为可选放大方式。\n"
                                                   "老工程里若仍存着 ⚡ 标签，运行时按历史方式兼容执行，"
                                                   "但下拉不再显示它；建议手动改选一个真实模型。\n"
                                                   "目录为空时请先把 .safetensors / .pth 权重放进去再刷新节点定义。"}),
                "放大倍数": ("FLOAT", {"default": 2.0, "min": 1.0, "max": 4.0, "step": 0.05,
                                      "tooltip": "输出尺寸 = 输入尺寸 × 本倍率（等比，横竖共用同一比例）。"
                                                 "下限 1.0 = 只能放大不能缩小；"
                                                 "填 1.0 等于不放大（节点会原样返回，等同空跑）。\n"
                                                 "2026-11-08 起本节点只保留倍率一种尺寸口径，"
                                                 "「放大模式 / 目标尺寸 / 兆像素」已移除。"}),
                # ---- 分块预设 ----
                "显存预设": (list(_VRAM_PRESETS.keys()), {"default": "24 GB",
                             "tooltip": "一键设置空间分块瓦片尺寸。显存越大瓦片越大、切块越少、拼贴感越轻。"}),
                # ---- 时间分块（与空间分块独立：连了才生效，互不干扰）----
                "每块帧数": ("INT", {"default": 73, "min": 5, "max": 2000, "step": 17,
                                    "tooltip": "时间分块的单块长度（解码后的视频帧）。73 帧 ≈ 3 秒 @24fps。\n"
                                               "H3 的时间轴只能按 5+17n 帧切（17 帧 = 1 个完整时间周期），"
                                               "填其它值会自动吸附到最近的合法档位（…39 / 56 / 73 / 90…）。\n"
                                               "块越短显存越省，但块数越多、耗时越长。\n"
                                               "⚠ 只有把「时间分块参数」接到「H3 终极放大」才生效。"}),
                "重叠帧数": ("INT", {"default": 22, "min": 5, "max": 1000, "step": 17,
                                    "tooltip": "相邻时间块之间重叠的帧数，同样吸附到 5+17n 档位，"
                                               "且必须小于「每块帧数」（22 帧 ≈ 1 秒）。\n"
                                               "重叠区给相邻窗口提供共同上下文，避免窗口边缘的画面"
                                               "预测比中心弱；给得越大越连贯，但每块重复计算越多。"}),
                "去拖影": (["关闭", "智能去拖影（推荐）", "强力去拖影"], {
                    "default": "关闭",
                    "tooltip": "全自动高速动作去拖影（潜空间闭环，兼容三采与导演台多段续接）：\n"
                               "· 关闭：原样执行（默认，旧工作流零变化）\n"
                               "· 智能去拖影（推荐）：自动检测高速动作，平静镜头 0 步跳过；"
                               "高速段局部膨胀 2 步修完立刻还原回原帧数\n"
                               "· 强力去拖影：更灵敏阈值，专治重度武打/急甩镜\n"
                               "（三采自动防重复执行；缺模型时优雅跳过不报错）",
                }),
                "去拖影模型": (list_temporal_models(), {
                    "tooltip": "从 ComfyUI/models/h3_temporal_models/ 读取的时间放大模型\n"
                               "（推荐下载 minimax_h3_temporal_upscaler_4x_desmear_v2_bf16.safetensors 放入该目录）。\n"
                               "选「自动（优先V2）」或手动指定具体模型；本机未放模型时不会红框报错，运行时自动跳过。",
                }),
                # ⚠ 2026-11-08 精简：本字典从 12 项降到 5 项，2026-12-15 末尾新增「去拖影」「去拖影模型」成 7 项。
                #   ComfyUI 的已保存工作流按 widgets_values 的**位置**回填；
                #   迁移由 js/banzhang_h3_upscale_params.js 的 onConfigure 按旧索引重映射完成
                #   （5 项 / 6 项 / 9 项 / 12 项老布局），新增参数一律追加到本字典**末尾**并同步更新迁移表。
            },
            "optional": {
                # 纯连接口（不生成 widget，不影响 widgets_values 位置与旧工作流迁移）。
                "🔗 顺序等待": ("*", {
                    "tooltip": "可选：接前一阶段最后完成的节点（如一采的「视频合并」）的任意输出，"
                               "强制等它跑完再放行二采；不读取数据、不改参数，不连则按默认顺序执行。",
                }),
            },
        }

    RETURN_TYPES = (H3_UPSCALE_PARAM, H3_SPATIAL_PARAM, H3_TEMPORAL_PARAM)
    RETURN_NAMES = ("放大参数", "空间分块参数", "时间分块参数")
    FUNCTION = "build"
    CATEGORY = "👨‍🏫班长/MiniMax H3"

    @classmethod
    def VALIDATE_INPUTS(cls, 放大模型=None, 去拖影模型=None):
        """接管「放大模型」与「去拖影模型」校验：
        - 放行老工作流遗留的 ⚡ 免模型插值标签；
        - 始终放行「去拖影模型」（即便别人电脑没下该模型也不红框阻断，运行时优雅跳过）。"""
        _ = 去拖影模型
        if not isinstance(放大模型, str) or not 放大模型.strip():
            return "请先选择有效的放大模型。"
        if _is_free_model(放大模型):
            return True
        avail = scan_models()
        if 放大模型 in avail:
            return True
        return (f"放大模型未找到：{放大模型}\n"
                "请确认文件位于 models/latent_upscale_models 目录并刷新节点定义。")

    def build(self, 放大模型, 放大倍数=2.0, 显存预设="24 GB",
              每块帧数=73, 重叠帧数=22, 去拖影="关闭", 去拖影模型="", **kwargs):
        # 「🔗 顺序等待」只用于生成 ComfyUI 拓扑依赖（由 kwargs 接住但不读取）
        _ = kwargs.get("🔗 顺序等待")
        # 2026-11-08 起界面只留 5 项，2026-12-15 末尾追加「去拖影」「去拖影模型」。
        放大 = {
            "model_name": 放大模型,
            "mode_code": "scale",
            "scale": float(放大倍数), "width": 0, "height": 0, "megapixels": 0.0,
            "force_unload": True, "device": "cuda",
            "pre_steps": 0, "pre_denoise": 0.4,
            "temporal_chunk": 0,
            "desmear_mode": str(去拖影 or "关闭"),
            "desmear_model": str(去拖影模型 or ""),
        }

        # 老工作流的 widgets_values 若因控件增删错位，可能把别的值塞进「显存预设」；
        # 前端 onConfigure 已做重映射，这里再兜一层，避免整个节点红框崩掉。
        p = _VRAM_PRESETS.get(显存预设) or _VRAM_PRESETS["24 GB"]

        tw = th = px_to_lat(p["tile"])
        # 重叠取「本档预设值」与「比例算出的值」的较大者，再用 tw-ALIGN 封顶。
        # 小瓦片由此获得与大瓦片同量级的边界上下文 → 接缝两侧对得齐，亮条/闪消失。
        # 未给档位配 overlap 时退回 _OVERLAP_MIN_CELLS（各档现有取值已逐一核对不变）。
        _ov_preset = snap_align(p.get("overlap", _OVERLAP_MIN_CELLS))
        ol_w = min(tw - ALIGN, max(_ov_preset, snap_align(tw * _OVERLAP_RATIO)))
        ol_h = min(th - ALIGN, max(_ov_preset, snap_align(th * _OVERLAP_RATIO)))
        mt = min(px_to_lat(_MIN_TILE), th, tw)
        # 不带 fw/fh/feather：两条消费路径（主节点核心区独占融合、SelfLift 满分辨率
        # 收尾）都只用 tw/ol_*/mt，其余字段无人消费，故不产出。
        空间 = {"tw": tw, "th": th, "ol_w": ol_w, "ol_h": ol_h, "mt": mt}
        # 时间分块只带两个用户意图值；合法档位吸附与窗口划分放在主节点做——
        # 那里才拿得到 latent 的真实长度。
        cf, of = int(每块帧数), int(重叠帧数)
        if of >= cf:
            print(f"[H3放大参数] ⚠ 重叠帧数({of}) ≥ 每块帧数({cf})，"
                  "主节点会自动将重叠吸附到严格小于块长的合法 5+17k 档位。")
        时间 = {"chunk_frames": cf, "overlap_frames": of}
        return (放大, 空间, 时间)


# ============================================================
# 空间长边单轴分块（对齐 ComfyUI-MiniMax-H3-Block-based-sampler）
# ------------------------------------------------------------
# 原自研 2D 网格 + 颜色匹配补偿链因与 H3 条件网格冲突而弃用，
# 全部改为以第三方成功实现为准：
#   - 只沿长边（H 或 W）单轴切条，避免二维网格造成条件几何错位
#   - Euler 采样器：逐步同步——每 sigma 步算完所有 tile 并按核心区窗口融合成
#     全局 denoised 再推进一次，消除接缝与块颜色漂移（显存仍=单瓦片）
#   - 非 Euler：逐块完整采样后核心区窗口融合
#   - 关键帧：与画布尺寸一致则整幅应用（不逐块裁）；低清则停止硬注入
#   - 音频随模型联合采样（不参与空间分块），同步/逐块时取各块均值；
#     输出恒透传一采原始音频：主节点会整条丢弃这里的联合采样音频（2026-11-08）
# ============================================================
# 硬约束（勿改）：本节点的分块融合窗口必须与「干净上下文掩码」完全相同，即核心区二值。
# 依据（H3 原生语义）：forward 会做 out = out * denoise_mask。
#   · 融合窗口比掩码宽（羽化>0）→ 窗口内落在掩码 0 区的像素被回填成静态底图，
#     底图与生成内容半透明叠加 = 接缝重影；
#   · 把掩码也一起扩宽让羽化区透明 → 相邻两块在过渡带各自完整生成一遍，高起始 sigma
#     下两者结果不一致 = 接缝处出现多余的重复画面。
# 唯一自洽做法：每个像素只由唯一一块生成（核心区独占、零羽化重叠）。
#
# 上游实证（LBH 仓库 issue #51，第三方实测）：Split Upscale 用「接缝带渐变 ramp +
# 重采样」的策略（seam_denoise < 1.0），实测出**每 17 帧一次的亮度脉冲**——17 帧正是
# H3 VAE 的一个时间块（17 像素帧 / 5 latent 步）。根因不在瓦片尺寸、也不在颜色匹配，
# 而在 ramp 本身：ComfyUI 的 inpaint wrapper 会按 (1 - mask) 把源底图混进每一步和
# 最终结果，ramp 区于是变成「精修 latent 与放大器底图的逐体素混合」，解码后在每个
# 时间块开头留一个台阶；新鲜区相对 ramp 越窄，脉冲越强（实测 0.91 vs 原生 0.05）。
# 该 issue 的修复值正是 seam_denoise = 1.0。
# 我们的掩码是二值的（没有 ramp 区），等价于它的 1.0 —— 不受影响。
# **这条是「别再把羽化 / 渐变 ramp 加回来」的外部证据，勿改。**
#
# 说明：`_make_core_window_1d`（余弦羽化窗）仍供 SelfLift 满分辨率收尾使用——
# 那里的掩码是整幅的（非逐块核心区），窗口与会话外的掩码无同形要求，故不受本约束限制。


def _make_core_window_1d(size, c_lo, c_hi, feather, dtype, device):
    """核心区独占窗：本 tile 只在核心 [c_lo, c_hi) 内取值（=1），核心边界做
    feather 宽余弦过渡，核心区外的 overlap 余量全为 0（由相邻 tile 的核心覆盖）。

    相邻 tile 的过渡带区间相同、方向相反（一个 1→0、一个 0→1），权重和恒为 1，
    因此融合不会把两份预测半透明叠加——从机制上消除接缝重影。
    """
    w = torch.zeros(size, dtype=dtype, device=device)
    lo = max(0, int(c_lo))
    hi = min(size, int(c_hi))
    if hi <= lo:
        w.fill_(1.0)
        return w
    half = max(1, min(int(feather) // 2, (hi - lo) // 2))
    w[lo:hi] = 1.0
    if lo > 0:
        a = max(0, lo - half)
        b = min(size, lo + half)
        t = torch.linspace(0.0, 1.0, b - a, dtype=dtype, device=device)
        w[a:b] = 0.5 - 0.5 * torch.cos(t * math.pi)
    if hi < size:
        a = max(0, hi - half)
        b = min(size, hi + half)
        t = torch.linspace(0.0, 1.0, b - a, dtype=dtype, device=device)
        w[a:b] = 0.5 - 0.5 * torch.cos((1.0 - t) * math.pi)
    return w


def _estimate_full_attention_bytes(H, W, T):
    """估算单次整幅前向的 Transformer 注意力激活显存（与 _fit_n_tiles_to_free_vram 同口径）。"""
    long_cells = max(1, max(int(H), int(W)) // ALIGN)
    short_cells = max(1, min(int(H), int(W)) // ALIGN)
    return int(long_cells * short_cells * max(1, int(T)) * _ATT_BYTES_PER_TOKEN * _ATT_ACT_FACTOR)


def _auto_temporal_windows_for_vram(T, H, W, device):
    """未连「时间分块参数」时的全自动防 CPU 换页兜底：显存够返回 None（整条跑），
    不够则按显存预算反推最少时间段数，吸附到 5+17k 合法档位。"""
    if device is None or getattr(device, "type", "") != "cuda" or T <= 1:
        return None
    try:
        comfy.model_management.soft_empty_cache()
        free_bytes, _ = torch.cuda.mem_get_info(device)
    except Exception:
        return None
    budget = free_bytes - 1024 * 1024 * 1024  # 留 1GB 余量防触发动态换页
    if budget <= 0:
        return None
    act_full = _estimate_full_attention_bytes(H, W, T)
    if act_full <= budget:
        return None
    need_segs = max(2, int(math.ceil(act_full / float(budget))))
    total_frames = _frame_offsets(T)[-1]
    target_frames = max(22.0, total_frames / float(need_segs))
    legal = [5 + 17 * k for k in range((total_frames - 5) // 17 + 1)]
    chunk_f = int(min(legal, key=lambda n2: abs(n2 - target_frames))) if legal else int(target_frames)
    chunk_f = max(22, chunk_f)
    overlap_f = 22 if chunk_f > 22 else 5
    windows, _ov = _h3_temporal_windows(T, chunk_f, overlap_f)
    if len(windows) <= 1:
        return None
    print(f"[H3自动防换页] 整幅激活估算 {_fmt_mem(act_full)} > 可用预算 {_fmt_mem(budget)}，"
          f"自动启用时间分块（{len(windows)} 段，块长 {chunk_f} 帧），避免触发 CPU 换页")
    return windows


def _fit_n_tiles_to_free_vram(n_tiles, H, W, T, device, model_patcher=None, overlap=0):
    """按实际空闲显存给分块数兜底加切，逻辑与放大器侧 _smart_tile_count 同构。

    「显存预设」是用户对显卡档位的静态声明，但同一次运行里别的节点可能正占着
    显存（VAE、上一个模型的残留），按预设满打满算就会 OOM。故测一次真实空闲，
    不够就往上加切。

    估算式与放大器侧**故意不同**：那里估的是卷积特征激活（∝ 面积×通道×并行特征图），
    这里是 Transformer 注意力激活，随每块的 token 数（长边格数 × 另一维格数 × T）
    增长，且每步都对全幅反复计算。系数 _ATT_ACT_FACTOR 是按经验取的保守并行倍数，
    与 _smart_tile_count 的 act_factor=12 同一量级；宁可多切也不要 OOM。

    预设与实际空闲取小：预设是上限（用户可能特意要小 tile），实际空闲是兜底。
    """
    if device is None or getattr(device, "type", "") != "cuda":
        return n_tiles
    try:
        comfy.model_management.soft_empty_cache()
    except Exception:
        pass
    try:
        free_bytes, _total = torch.cuda.mem_get_info(device)
    except Exception:
        return n_tiles
    # ── 主模型权重：只提示，不参与预算 ────────────────────────────────────
    # 采样是懒加载的，此刻主模型常不在卡上，mem_get_info 量到的空闲比采样时真实
    # 可用多出一整个权重。曾经把这部分从预算里扣掉，结果预算一变小就触发「自动
    # 加切」，块数被推到 8~16 → 二采耗时成倍上涨，表现为「卡住不动」（用户反馈
    # 大面积二采变慢即由此而来）。切块根本减不了权重，扣它只会误伤。故改为只提示。
    missing = 0
    if model_patcher is not None:
        try:
            missing = max(0, int(model_patcher.model_size()) - int(model_patcher.loaded_size()))
        except Exception:
            missing = 0
    if missing > 0:
        print(f"[H3空间] ⓘ 主模型还有 {_fmt_mem(missing)} 权重未进显存（采样时才加载），"
              f"当前空闲 {_fmt_mem(free_bytes)}。若二采偏慢，优先连「时间分块参数」降 T。")
    # 512MB 余量：融合画布是整幅尺寸、每步还要落一块全幅 fp32 中间量。
    budget = free_bytes - 512 * 1024 * 1024
    if budget <= 0:
        print(f"[H3空间] ⚠ 实际空闲显存仅 {_fmt_mem(free_bytes)}，分块数维持 {n_tiles}")
        return n_tiles

    long_cells = max(H, W) // ALIGN
    short_cells = min(H, W) // ALIGN

    def est(n):
        """n 块时每块的注意力激活估算。n<=1 视作整幅，返回整幅值（不是 None，
        否则调用方打印当前块数时会拿到 None）。

        注：这里按 long_cells/n 估（不含两侧重叠带），是**有意**偏松的口径。
        曾改成与 _compute_tile_starts 同口径（stride + 2×overlap，每块实际宽
        1.67 倍），结果预算一紧就触发自动加切，块数从 3 被推到 8~16，二采耗时
        成倍上涨 —— 用户大面积反馈「二采卡住不动」。宁可估松一点少切块：
        真不够时由 ComfyUI 的显存管理兜底，也比把块数推爆更划算。
        """
        seg_long = math.ceil(long_cells / max(1, n))
        tokens = seg_long * short_cells * max(1, T)
        return tokens * _ATT_BYTES_PER_TOKEN * _ATT_ACT_FACTOR

    # 现有块数装得下就直接维持，不再往上加。原先这里无条件从 n_tiles+1 开始找，导致
    # 每次都比预设多切一块（多一条接缝，是分身/蠕动的诱因之一），且日志里打出
    # 「按 N 块估算≈X GB 超出」是固定文案、并不代表真的超出。
    _w = f" − 待加载权重 {_fmt_mem(missing)}" if missing else ""
    if est(n_tiles) <= budget:
        print(f"[H3空间] 显存兜底：空闲={_fmt_mem(free_bytes)}{_w} → 预算 {_fmt_mem(budget)} | "
              f"按 {n_tiles} 块估算≈{_fmt_mem(est(n_tiles))} 装得下 → 维持 {n_tiles} 块")
        return n_tiles

    # 加切上限从 16 降到 8：块数越多，每块两侧重叠带占比越高，总 token 不降反升
    # ——单次 forward 是小了，但次数成倍涨，总账更慢；而且窄块上下文不足会出
    # 分身/蠕动。实测切到 16 块时二采慢到像卡死（用户大面积反馈）。宁可到 8 为止。
    for cand in (n_tiles + 1, n_tiles + 2, n_tiles + 4, 6, 8):
        if cand <= n_tiles:
            continue
        e = est(cand)
        if e <= budget:
            print(f"[H3空间] 显存兜底：空闲={_fmt_mem(free_bytes)}{_w} → 预算 {_fmt_mem(budget)} | "
                  f"按 {n_tiles} 块估算≈{_fmt_mem(est(n_tiles))} 超出 → 自动切 {cand} 块"
                  f"（每块≈{_fmt_mem(e)}）")
            return cand
    print(f"[H3空间] ⚠ 空闲={_fmt_mem(free_bytes)}{_w} | 预算={_fmt_mem(budget)} 仍不足"
          f"（{n_tiles} 块估算≈{_fmt_mem(est(n_tiles))}）→ 最多切 8 块，不再往上。"
          f"若二采很慢或显存吃紧，优先连「时间分块参数」降 T（比加切空间块有效得多）。")
    return n_tiles if n_tiles >= 8 else 8


def _fmt_mem(n):
    if n is None:
        return "n/a"
    if n >= 2 ** 30:
        return f"{n / 2**30:.1f} GB"
    return f"{n / 2**20:.0f} MB"


def _tail_health_check(out_v, tag="[H3尾部体检]"):
    """采样后对「尾部」做一次统计体检，把「最后几帧花屏」定位在潜空间层还是别处。

    判据只有一条：干净的视频 latent 在时间维是**平滑**的，相邻两步高度相关；
    而「未采样 / 崩坏」的那几步是高频噪声，相邻差值和自身方差都会离群。

    只看相邻差值（jump）的离群程度，用中位数 + MAD 做参考 —— 正常片尾哪怕换
    场景，也是**整段**一起变，不会只让某一两步的 jump 尖得离谱（那是孤立帧 /
    花屏的签名）。只打印，不改任何数据。
    """
    try:
        v = out_v.detach()
        if v.dim() != 5 or v.shape[2] < 3:
            return
        # 每步对空间/通道直接归约成标量（不把整条潜空间复制成 FP32），再搬回 CPU 算统计量
        prof = v.mean(dim=(0, 1, 3, 4), dtype=torch.float32).cpu()  # [T]
        jump = (prof[1:] - prof[:-1]).abs()                         # [T-1]
        med = torch.median(jump)
        mad = torch.median((jump - med).abs()) + 1e-6
        thr = med + 8.0 * mad
        outliers = (jump > thr)
        tail_bad = bool(outliers[-3:].any()) if outliers.numel() >= 3 else bool(outliers.any())
        tail_vals = [round(float(x), 3) for x in jump[-3:]]
        print("%s 尾部相邻差分（末3）= %s ｜ 中位 %.3f / 阈值 %.3f ｜ %s"
              % (tag, tail_vals, float(med), float(thr),
                 "⚠ 尾部疑似崩坏（孤立离群，先排查采样/锚点）" if tail_bad
                 else "正常（潜空间层干净，若画面仍花则查 VAE 解码 / 合并端）"))
        if bool(torch.isnan(v).any()) or bool(torch.isinf(v).any()):
            print("%s ⚠ 潜空间含 NaN/Inf —— 这是硬故障，采样数值崩了。" % tag)
    except Exception as e:                                    # 体检本身绝不影响出片
        print("%s 跳过（%s: %s）" % (tag, type(e).__name__, e))


def _compute_tile_starts(total, n_tiles, overlap):
    """单轴分块：整除 stride + 两侧 overlap，末尾补足，去重加固尾。

    H3 模型按 2×2 patch 网格工作（坐标、offset 均以 latent 格 // 2 计），
    因此 tile 起点与 stride 必须对齐到 2 的倍数，否则 patch 坐标错位半格，
    相邻块接缝处出现重影/错位（1.5x 等非整数倍放大时尤其明显）。
    """
    if n_tiles <= 1:
        return [0], total
    # 对齐到偶数（patch 网格）；ALIGN=2
    stride = int(round(total / n_tiles))
    stride = max(ALIGN, (stride // ALIGN) * ALIGN)
    overlap = (overlap // ALIGN) * ALIGN
    tile_size = stride + 2 * overlap
    # 核心区边界按画布全长均分，而不是用 stride 累加：stride 向下取偶会累积零头，按 stride
    # 累加时末块窗口盖不到画布末端，末端几列不属于任何核心区 → 融合权值为 0 → 被合并除法
    # 压成 0（解码后即画面边缘的脏条）。均分边界可在「块数不变、块尺寸不变（显存不变）」
    # 的前提下让末段核心恰好收在画布末端：既不多切一块（多一块就多一条接缝），也不会把末块
    # 挤成窄条（窄块上下文不足，采样时会凭空造出分身 / 蠕动的一团）。向上取偶保持起点偶数。
    starts = []
    for i in range(n_tiles):
        b = ((int(round(i * total / n_tiles)) + ALIGN - 1) // ALIGN) * ALIGN
        starts.append(max(0, b - overlap))
    dedup = []
    for s in starts:
        if not dedup or s > dedup[-1]:
            dedup.append(s)
    return dedup, tile_size


# ============================================================
# 时间分块（沿时间轴切块。与空间分块正交：外层切时间、内层切空间，互不干扰）
# ------------------------------------------------------------
# H3 的时间轴不是任意可切的：每个 latent 步覆盖的像素帧按 1,4,4,4,4 循环，
# 5 个 latent 步 = 17 帧才是一个完整周期。因此：
#   · 合法窗口帧数只有 5 + 17k（对应 latent 步 5k+2）；
#   · 每个窗口的起点必须落在周期相位 0（latent 步索引为 5 的倍数），否则模型
#     看到的时间相位与整条不一致，跨块的运动会对不上。
# 取 stride = chunk_t - overlap_t：两者都是 5k+2，差恒为 5 的倍数 → 每个窗口
# 起点自动落在相位 0，不需要任何额外对齐，也不必注入全局时间坐标（H3 的
# 时间 RoPE 只看相对差，相位对齐后块内相对差与整条逐位相同）。
# 块间接力：上一块的真实输出锁进本块开头（denoise_mask=0，不重绘），丢弃这段
# 重叠后拼接 → 核心区严格连续覆盖整条，每帧只由唯一一块生成，无缝且零漂移。
# ============================================================

# 每个 latent 步覆盖的像素帧（与 comfy.ldm.minimax.model.FRAME_PER_TOKEN 一致）
_FRAME_PER_TOKEN = (1, 4, 4, 4, 4)


def _frame_offsets(total_t):
    """每个 latent 步起始的像素帧索引，长度 total_t + 1。"""
    out = [0]
    for k in range(total_t):
        out.append(out[-1] + _FRAME_PER_TOKEN[k % len(_FRAME_PER_TOKEN)])
    return out


def _steps_for_frames(n):
    """从周期相位 0 起，覆盖 n 个像素帧需要几个 latent 步；不整则返回 None。"""
    k, covered = 0, 0
    while covered < n:
        covered += _FRAME_PER_TOKEN[k % len(_FRAME_PER_TOKEN)]
        k += 1
    return k if covered == n else None


def _h3_temporal_windows(total_t, chunk_frames, overlap_frames):
    """按 H3 帧网格规划时间窗口。返回 (windows, overlap_t)。

    windows 为 latent 步区间 [(start, end)]。需要分块时才返回多段，否则返回
    单段 [(0, total_t)] —— 调用方据此决定走分块还是整条。
    """
    offsets = _frame_offsets(total_t)
    total_frames = offsets[-1]
    legal = []
    k = 0
    while True:
        n = 5 + 17 * k
        if n > total_frames:
            break
        legal.append(n)
        k += 1
    if len(legal) < 2:
        return [(0, total_t)], 0
    chunk_f = min(legal, key=lambda n: abs(n - int(chunk_frames)))
    chunk_t = _steps_for_frames(chunk_f)
    # 重叠必须严格小于块长，否则 stride 为 0；块长已是最小档则无法分块。
    smaller = [n for n in legal if n < chunk_f]
    if not smaller or chunk_t is None or chunk_t >= total_t:
        return [(0, total_t)], 0
    overlap_f = min(smaller, key=lambda n: abs(n - int(overlap_frames)))
    overlap_t = _steps_for_frames(overlap_f)
    stride = chunk_t - overlap_t
    last = total_t - chunk_t
    starts = list(range(0, last + 1, stride))
    if not starts or starts[-1] != last:
        starts.append(last)
    # 控件步进已是 17，但手输或老存档仍可能不是合法档位；吸附结果必须说出来，
    # 否则用户以为在用自己填的数。
    snapped = []
    if chunk_f != int(chunk_frames):
        snapped.append("块长 %d→%d" % (int(chunk_frames), chunk_f))
    if overlap_f != int(overlap_frames):
        snapped.append("重叠 %d→%d" % (int(overlap_frames), overlap_f))
    print("[H3时间分块] 块长 %d 帧 / 重叠 %d 帧 / 共 %d 块%s"
          % (chunk_f, overlap_f, len(starts),
             "（已吸附到 5+17k 合法档位：%s）" % "，".join(snapped) if snapped else ""))
    return [(s, min(total_t, s + chunk_t)) for s in starts], overlap_t


def _temporal_clean_mask(T, lock_steps, device):
    """时间块掩码：头部 lock_steps 步（上一块已精修、接过来的尾部）置 0 = 锁定不重绘。

    与空间分块的干净上下文掩码同一条链路：0 区由 denoise_mask 一路钉住（guider 侧
    回填原值 + H3 forward 侧把 timestep 乘 0），模型只把它当上下文读、不重新生成。
    与空间掩码叠加时直接相乘即可（空间维为 1，广播自动生效）。
    """
    m = torch.ones((1, 1, int(T), 1, 1), dtype=torch.float32, device=device)
    if lock_steps > 0:
        m[:, :, :int(lock_steps)] = 0.0
    return m


def _temporal_lock_masks(video, audio, lock_steps, a_lock, device):
    """时间分块的锁定掩码：视频 + 音频**一起**锁。

    只给视频那一条不行 —— ComfyUI 会给缺失的流补一张全 1 掩码
    （comfy/samplers.py:1304 `torch.ones(latent_shapes[i])`），音频就在重叠段被
    重新生成一遍、与上一段对不上。H3 是音视频联合注意力，音频不一致会反向拉扯
    画面，表现就是偶发花屏。

    音频通道维必须是 1（同 banzhang_h3_pin.py:245）：给 C 会被 reshape_mask 的
    三线性插值压回时间维，锁定信息直接被平均掉。
    """
    n_v, n_a = int(lock_steps), max(0, int(a_lock))
    v = _temporal_clean_mask(video.shape[2], n_v, device)
    # 音频 latent 可能比 [B,C,T] 多一维（实测 4 维），所以不能写死通道位置：
    # 只保证「通道维 = 1」+「尾轴前 n_a 格为 0」，其余交给广播。
    a = torch.ones((audio.shape[0], 1) + tuple(audio.shape[2:]),
                   dtype=torch.float32, device=device)
    if n_a > 0:
        a[..., :n_a] = 0.0
    # 自检两条，都是"钉住失效"的真实成因：
    # ① 通道维给成 C → reshape_mask 的三线性插值把锁定信息平均掉（banzhang_h3_pin.py:245）
    # ② 锁定区没被完整置 0 → 那几步照常重画，接力等于没做
    if v.shape[1] != 1 or a.shape[1] != 1:
        raise ValueError(
            "[H3时间] 锁定掩码的通道维必须是 1（给 C 会被三线性插值平均掉），"
            "当前视频 %d / 音频 %d。视频 %s，音频 %s"
            % (v.shape[1], a.shape[1], tuple(v.shape), tuple(a.shape)))
    if n_v and not (bool((v[:, :, :n_v] == 0).all()) and bool((v[:, :, n_v:] == 1).all())):
        raise ValueError(
            "[H3时间] 视频锁定掩码没写对：应为前 %d 步 0、其余 1，实际 %s"
            % (n_v, tuple(v.shape)))
    if n_a and not (bool((a[..., :n_a] == 0).all()) and bool((a[..., n_a:] == 1).all())):
        raise ValueError(
            "[H3时间] 音频锁定掩码没写对：应为尾轴前 %d 格 0、其余 1，实际 %s"
            % (n_a, tuple(a.shape)))
    return comfy.nested_tensor.NestedTensor((v, a))


def _mask_to(mask, device):
    """掩码搬到推理设备。NestedTensor 没有 .to，得逐流搬。"""
    if mask is None:
        return None
    if getattr(mask, "is_nested", False):
        return comfy.nested_tensor.NestedTensor(
            tuple(t.to(device) for t in mask.unbind()))
    return mask.to(device)


def _merge_masks(a, b):
    """两个 denoise_mask 取交集（语义 1=生成，逐元素取小 = 谁更保守听谁的）。

    上游（人脸修复台）标好的保留区不该被本节点的分块掩码改成重绘区，反之亦然。
    a 若是 NestedTensor（时间锁掩码：视频+音频两条），**只把视频那支与 b 取交集，
    音频支原样保留** —— 否则时间分块的音频锁定会被这一步悄悄丢掉。
    任一为 None 直接返回另一个；两边都没有就是 None（= 全重绘，保持老行为）。
    """
    if a is None:
        return b
    if b is None:
        return a
    if getattr(a, "is_nested", False):
        members = list(a.unbind())
        bv = b.unbind()[0] if getattr(b, "is_nested", False) else b
        members[0] = torch.minimum(members[0].to(bv.dtype), bv.to(members[0].dtype))
        return comfy.nested_tensor.NestedTensor(tuple(members))
    bv = b.unbind()[0] if getattr(b, "is_nested", False) else b
    return torch.minimum(a.to(bv.dtype), bv)


def _fit_prev_mask(mask, video):
    """把上游掩码对齐到当前 video 的网格。内置放大改了 H/W，掩码要跟着缩放。"""
    if mask is None:
        return None
    if getattr(mask, "is_nested", False):
        mask = mask.unbind()[0]
    m = mask
    if m.dim() == 4:
        m = m.unsqueeze(1)
    m = m[:1, :1].float()
    t, h, w = int(video.shape[2]), int(video.shape[3]), int(video.shape[4])
    if tuple(m.shape[2:]) != (t, h, w):
        m = torch.nn.functional.interpolate(
            m, size=(t, h, w), mode="trilinear", align_corners=False)
    return m.clamp(0.0, 1.0)


def _slice_cond_time(cond, frame_start, frame_end, total_frames):
    """只保留落在本时间窗内的关键帧，并把时间索引改成本块内的相对值。

    不筛会把片头的首帧锚注入每一块 —— 模型会理解成「本块的第 0 帧就是片头」，
    于是每一块开头都被拉回第一帧的画面。末块额外放行尾帧锚（帧号 == 总帧数）。
    """
    if cond is None:
        return cond
    out = []
    for tensor, d in cond:
        nd = dict(d)
        kfs = nd.get("minimax_keyframes")
        if kfs:
            local = []
            for kf in kfs:
                f = int(kf.get("resolved_frame_index", 0))
                last_window = frame_end >= total_frames
                if frame_start <= f < frame_end or (last_window and f == total_frames):
                    item = dict(kf)
                    item["resolved_frame_index"] = max(0, f - frame_start)
                    local.append(item)
            if local:
                nd["minimax_keyframes"] = local
            else:
                nd.pop("minimax_keyframes", None)
        out.append([tensor, nd])
    return out


def _tile_clean_mask(tile_h, tile_w, T, core_lo, core_hi, axis, device):
    """构建单块的干净上下文 mask（1=生成，0=保留）——它同时就是本块的融合窗口。

    1 区 = 核心区 [core_lo, core_hi)，也就是本块唯一负责生成、且唯一被采纳的像素范围；
    0 区 = 核心区外的 overlap 余量（保留放大后的原始像素、t≈0.999），只作为上下文条件
    喂给模型，不参与融合。返回 [1, 1, T, tile_h, tile_w] 的 mask。

    「掩码与融合窗口同形」是本节点消除接缝异常的根本机制（见文件头硬约束注释）：
    1 区二值、相邻块核心区严格互补覆盖 → 每个像素只由唯一一块生成，既不会把静态底图
    混进接缝（重影），也不会让相邻两块在同一处各生成一遍（接缝处多余重复画面）；
    同时块外余量恒为 t≈0.999 的干净条件行 → 高起始 sigma 下模型知道边界之外是什么。
    """
    size = tile_h if axis == "H" else tile_w
    lo = max(0, int(core_lo))
    hi = min(size, int(core_hi))
    w1d = torch.zeros(size, dtype=torch.float32, device=device)
    if hi > lo:
        w1d[lo:hi] = 1.0
    else:
        w1d.fill_(1.0)
    mask = w1d.view(1, 1, 1, -1, 1) if axis == "H" else w1d.view(1, 1, 1, 1, -1)
    # 保持零拷贝 expand 视图，避免把所有 tile 的 1D 掩码在 GPU 上物理展开成多份完整 5D FP32 张量
    return mask.expand(1, 1, T, tile_h, tile_w)


def _adapt_keyframes_cond(cond, h, w):
    """关键帧尺寸与画布一致 → 保留为高清硬关键帧（逐块采样时按 tile 裁切）；
    尺寸不一致 → 去掉 minimax_keyframes（停止硬注入），避免低清锚点拖影/发糊。

    返回 (cond, has_hard_kf)。has_hard_kf=True 表示存在高清硬关键帧（尺寸==画布），
    此时逐步同步 Euler 会因关键帧空间网格与 tile 错位而失效，必须走逐块采样。
    """
    if cond is None:
        return cond, False
    out = []
    removed = False
    has_hard_kf = False
    for tensor, d in cond:
        nd = dict(d)
        kfs = nd.get("minimax_keyframes")
        if kfs:
            ok = True
            for kf in kfs:
                lt = kf.get("latent")
                if lt is not None and (lt.shape[3] != h or lt.shape[4] != w):
                    ok = False
                    break
            if not ok:
                nd.pop("minimax_keyframes", None)
                removed = True
            else:
                has_hard_kf = True
        out.append([tensor, nd])
    if removed:
        print("[H3分块] ⚠ 检测到低清首/尾帧（尺寸≠画布），本次停止其硬注入，避免拖影/发糊")
    return out, has_hard_kf


def _crop_kf_axis(cond, axis, start, end):
    """按当前 tile 沿单轴裁剪 keyframe，并补齐 H3 的 2×2 patch 网格。

    对应参考插件 _apply_minimax_keyframe_region：顺序采样时高清 keyframe 必须
    与当前 tile 用同一个空间网格，否则 model forward 触发 shape mismatch。
    """
    out = []
    for tensor, d in cond:
        nd = dict(d)
        kfs = nd.get("minimax_keyframes")
        if kfs:
            tiled = []
            for kf in kfs:
                item = dict(kf)
                lt = item.get("latent")
                if lt is not None:
                    if axis == "H":
                        region = lt[:, :, :, start:end, :].contiguous()
                    else:
                        region = lt[:, :, :, :, start:end].contiguous()
                    # H3 forward 会把目标视频补到偶数 H/W；条件需同步补齐避免少一行/列 token
                    pad_h = (-region.shape[-2]) % 2
                    pad_w = (-region.shape[-1]) % 2
                    if pad_h or pad_w:
                        region = F.pad(region, (0, pad_w, 0, pad_h, 0, 0), mode="replicate")
                    item["latent"] = region
                tiled.append(item)
            nd["minimax_keyframes"] = tiled
        out.append([tensor, nd])
    return out


def _sample_synchronized_euler(model, cond, full_nested, full_noise, seed, sampler,
                               sigmas, axis, starts, tile_size, overlap, H, W, audio,
                               time_mask=None):
    """逐步同步 Euler 单轴分块（第三方机制）。

    每次 guider.sample 内：每 sigma 步依次预测全部 tile，再按「核心区独占」合并成
    全局 denoised——融合窗口就是该块的干净上下文掩码（核心区二值），相邻块核心区
    严格互补覆盖，因此每个像素只由唯一一块生成、不存在任何交叉淡化；音频取各块均值，
    最后只推进一次 Euler。所有块共享同一条全局轨迹；重叠区只作上下文不作融合，
    接缝与重复画面从机制上消除；显存峰值仍只等于单块。
    """
    full_shapes = [tuple(full_nested.tensors[0].shape), tuple(full_nested.tensors[1].shape)]
    axis_dim = 3 if axis == "H" else 4
    axis_total = H if axis == "H" else W
    last = len(starts) - 1

    regions = []
    T = full_nested.tensors[0].shape[2]
    # 外部掩码（时间分块锁定 / 上游人脸 2D 局部掩码 / 跨段接力软羽化）与「空间分块核心区归属」
    # 必须解耦：
    #   · tile_core_mask（纯 1D 二值）只管空间分块的核心区归属与融合权重，确保全幅 weights 恒为 1；
    #   · ext_mask（完整 5D 或可广播）只管模型侧 denoise_mask 交集与输出侧 (1-ext_mask)*lock_ref 回混。
    # 否则 2D 局部掩码会被 1D 边缘切片毁掉、软掩码会被分子/分母约分抵消、时间锁定会误报 uncovered。
    ext_mask = None
    lock_ref_full = None
    if time_mask is not None:
        ext_mask = time_mask.to(device=audio.device, dtype=torch.float32)
        lock_ref_full = full_nested.tensors[0].to(device=audio.device, copy=True)

    for tile_idx, ax_start in enumerate(starts):
        ax_end = min(ax_start + tile_size, axis_total)
        actual_size = ax_end - ax_start
        # 核心区边界：与下一块的交界 = 下一块起点 + overlap（任意分块几何下均为完整划分）；
        # 首块核心从 0 起，末块核心延伸到画布末端
        c_lo = 0 if tile_idx == 0 else min(axis_total, ax_start + overlap) - ax_start
        c_hi = (axis_total - ax_start if tile_idx == last
                else min(axis_total, starts[tile_idx + 1] + overlap) - ax_start)
        tile_h = actual_size if axis == "H" else H
        tile_w = actual_size if axis == "W" else W
        tile_core_mask = _tile_clean_mask(tile_h, tile_w, T, c_lo, c_hi, axis, audio.device)
        regions.append((ax_start, ax_end, tile_core_mask))

    # 空间融合权重只沿分块轴计算（纯核心区二值覆盖，不受外部掩码干扰）
    weight_shape = (1, 1, 1, axis_total, 1) if axis == "H" else (1, 1, 1, 1, axis_total)
    weights = torch.zeros(weight_shape, dtype=torch.float32, device=audio.device)
    for ax_start, ax_end, core_mask in regions:
        if axis == "H":
            weights[:, :, :, ax_start:ax_end, :] += core_mask[:, :, :1, :, :1]
        else:
            weights[:, :, :, :, ax_start:ax_end] += core_mask[:, :, :1, :1, :]
    weights = weights.clamp(min=1e-8)
    uncovered_mask = weights < 1e-6
    uncovered = bool(uncovered_mask.any())
    if uncovered:
        print(f"[H3空间] ⚠ {int(uncovered_mask.sum())} 列未被任何分块覆盖，逐步由上下文底图留守")

    # 活动上下文画布：直接用原 dtype（bf16/fp16）常驻，不额外保留一份死占显存的 FP32 x0_init；
    # 噪声同样保持原 dtype，仅在单块切片上参与运算，大幅减少全幅 GPU 显存驻留。
    aug = float(_VISUAL_COND_TIMESTEP)
    print(f"[H3空间] 干净上下文画布已启用（{len(regions)} 块，边带按 t≈0.999 注入 + 原生 denoise_mask）")

    ctx_state = full_nested.tensors[0].to(device=audio.device, copy=True)
    noise_full = full_noise.tensors[0].to(device=audio.device)

    guider = build_guider(model, cond)
    x0_output = {}
    callback = latent_preview.prepare_callback(guider.model_patcher, sigmas.shape[-1] - 1, x0_output)
    disable_pbar = not comfy.utils.PROGRESS_BAR_ENABLED
    original_extra = dict(getattr(sampler, "extra_options", {}) or {})
    original_inpaint = dict(getattr(sampler, "inpaint_options", {}) or {})
    _is_dmad_sync = getattr(getattr(sampler, "sampler_function", None), "__name__", "") == "sample_dmad_renoise"
    _dmad_s_noise = float(original_extra.get("s_noise", 1.0))

    @torch.no_grad()
    def synchronized_euler(model_k, x, step_sigmas, extra_args=None, callback=None, disable=None,
                           s_churn=0.0, s_tmin=0.0, s_tmax=float("inf"), s_noise=1.0, **_unused):
        extra_args = {} if extra_args is None else extra_args
        _dmad_gen = None
        # denoise_mask=None 时 KSamplerX0Inpaint 不会访问 latent_image/noise，
        # 立即释放这两份由 outer_sample 搬上卡的整幅 FP32 显存。
        model_k.latent_image = None
        model_k.noise = None
        s_in = x.new_ones([x.shape[0]])
        prepared_model = model_k.inner_model.inner_model
        saved_model_shapes = getattr(prepared_model, "latent_shapes", None)
        saved_conds = {}
        added_mask_keys = []
        # 【A】ctx_state 在外层定义、内层每步写回 → 必须声明 nonlocal
        nonlocal ctx_state

        def set_tile_shapes(tile_shapes, clean_mask=None):
            prepared_model.latent_shapes = tile_shapes
            for cond_group in getattr(model_k.inner_model, "conds", {}).values():
                if cond_group is None:
                    continue
                for cd in cond_group:
                    model_conds = cd.get("model_conds", {}) if isinstance(cd, dict) else {}
                    sc = model_conds.get("latent_shapes")
                    if sc is not None and hasattr(sc, "cond"):
                        saved_conds.setdefault(id(sc), (sc, sc.cond))
                        sc.cond = tile_shapes
                    # 干净上下文掩码注入 model_conds：经 get_area_and_mult→process_cond
                    # →cond_cat→apply_model kwargs 直达 H3 forward 的 denoise_mask，
                    # 与逐块路径（sample_piece 的 denoise_mask=）同一条模型侧链路。
                    if clean_mask is not None:
                        dm = model_conds.get("denoise_mask")
                        if dm is None:
                            model_conds["denoise_mask"] = comfy.conds.CONDRegular(clean_mask)
                            added_mask_keys.append(model_conds)
                        else:
                            saved_conds.setdefault(id(dm), (dm, dm.cond))
                            dm.cond = clean_mask

        # 循环外预分配一次累加缓冲，每步复用 .zero_()，避免反复申请/释放导致显存碎片
        _init_streams = comfy.utils.unpack_latents(x, full_shapes)
        video_denoised = torch.zeros_like(_init_streams[0], dtype=torch.float32)
        audio_denoised = (torch.zeros_like(_init_streams[1], dtype=torch.float32)
                          if len(_init_streams) > 1 else None)
        del _init_streams

        try:
            for step_idx in comfy.utils.model_trange(len(step_sigmas) - 1, disable=disable):
                if s_churn > 0:
                    gamma = min(s_churn / (len(step_sigmas) - 1), 2 ** 0.5 - 1) \
                        if s_tmin <= step_sigmas[step_idx] <= s_tmax else 0.0
                else:
                    gamma = 0.0
                sigma_hat = step_sigmas[step_idx] * (gamma + 1)
                if gamma > 0:
                    eps = torch.randn_like(x) * s_noise
                    x = x + eps * (sigma_hat ** 2 - step_sigmas[step_idx] ** 2) ** 0.5
                    del eps

                streams = comfy.utils.unpack_latents(x, full_shapes)
                video_x = streams[0]
                audio_x = streams[1] if len(streams) > 1 else None
                video_denoised.zero_()
                if audio_denoised is not None:
                    audio_denoised.zero_()

                for ax_start, ax_end, tile_core_mask in regions:
                    # 逐步同步路径：每步每块一次前向，块间检查取消（同步路径块数多、
                    # 步数多，是最容易点完取消还在干等的地方）
                    comfy.model_management.throw_exception_if_processing_interrupted()
                    if axis == "H":
                        video_tile = video_x[:, :, :, ax_start:ax_end, :]
                        ctx_t = ctx_state[:, :, :, ax_start:ax_end, :]
                        eps_t = noise_full[:, :, :, ax_start:ax_end, :]
                    else:
                        video_tile = video_x[:, :, :, :, ax_start:ax_end]
                        ctx_t = ctx_state[:, :, :, :, ax_start:ax_end]
                        eps_t = noise_full[:, :, :, :, ax_start:ax_end]

                    if ext_mask is not None:
                        if axis == "H":
                            ext_t = ext_mask[:, :, :, ax_start:ax_end, :] if ext_mask.shape[3] > 1 else ext_mask
                            ref_t = lock_ref_full[:, :, :, ax_start:ax_end, :]
                        else:
                            ext_t = ext_mask[:, :, :, :, ax_start:ax_end] if ext_mask.shape[4] > 1 else ext_mask
                            ref_t = lock_ref_full[:, :, :, :, ax_start:ax_end]
                        # 块外用活动上下文 ctx_state，外部保留/锁定区锚定在原始底图 lock_ref_full
                        model_mask = tile_core_mask * ext_t
                        ext_cast = ext_t.to(video_tile.dtype)
                        ctx_base = ctx_t.to(video_tile.dtype) * ext_cast + ref_t.to(video_tile.dtype) * (1.0 - ext_cast)
                        del ext_cast
                    else:
                        model_mask = tile_core_mask
                        ctx_base = ctx_t.to(video_tile.dtype)

                    clean_ctx = ctx_base * aug + eps_t.to(video_tile.dtype) * (1.0 - aug)
                    cm_cast = model_mask.to(video_tile.dtype)
                    tile_v_in = (video_tile * cm_cast + clean_ctx * (1.0 - cm_cast)).contiguous()
                    del clean_ctx, cm_cast, ctx_base
                    tile_streams = [tile_v_in]
                    if audio_x is not None:
                        tile_streams.append(audio_x)
                    tile_x, tile_shapes = comfy.utils.pack_latents(tile_streams)
                    del tile_v_in, tile_streams
                    set_tile_shapes(tile_shapes, model_mask)
                    # 全局坐标注入：把本块 video 段空间坐标换成整幅坐标系下的真实位置，
                    # 模型才知道自己处理的是画面第几块（防分身/防接缝）。
                    _mo = extra_args.get("model_options") or {}
                    _to = _mo.setdefault("transformer_options", {})
                    if axis == "H":
                        _set_tile_offset(_to, H, W, ax_end - ax_start, W,
                                         ax_start // 2, 0)
                    else:
                        _set_tile_offset(_to, H, W, H, ax_end - ax_start,
                                         0, ax_start // 2)
                    try:
                        tile_pred = model_k(tile_x, sigma_hat * s_in, **extra_args)
                    finally:
                        _clear_tile_offset(_to)
                    pred_streams = comfy.utils.unpack_latents(tile_pred, tile_shapes)
                    pred_video = pred_streams[0].float()
                    # 空间融合只用纯二值 tile_core_mask，避免外部 2D/软掩码破坏分块权重
                    if axis == "H":
                        video_denoised[:, :, :, ax_start:ax_end, :] += pred_video * tile_core_mask
                    else:
                        video_denoised[:, :, :, :, ax_start:ax_end] += pred_video * tile_core_mask
                    if audio_denoised is not None:
                        audio_denoised += pred_streams[1].float()
                    del tile_x, tile_pred, pred_streams, pred_video, model_mask

                video_denoised.div_(weights)
                if uncovered:
                    video_denoised = torch.where(uncovered_mask, ctx_state.float(), video_denoised)
                # 外部掩码（时间锁定 / 人脸 2D 局部掩码 / 跨段软过渡）统一在全幅输出侧回混，
                # 与 KSamplerX0Inpaint 语义逐位一致，绝不被分块除法约分抵消。
                if ext_mask is not None and lock_ref_full is not None:
                    video_denoised.mul_(ext_mask).addcmul_(lock_ref_full.float(), 1.0 - ext_mask)
                # 【A】本次融合结果回灌为下一步的边带上下文源（原地 copy_ 避免多占一份全幅显存）
                ctx_state.copy_(video_denoised.to(ctx_state.dtype))
                merged = [video_denoised.to(dtype=video_x.dtype)]
                if audio_denoised is not None:
                    audio_denoised.div_(float(len(regions)))
                    merged.append(audio_denoised.to(dtype=audio_x.dtype))
                denoised, _ = comfy.utils.pack_latents(merged)
                del merged

                prepared_model.latent_shapes = full_shapes
                if callback is not None:
                    callback({"x": x, "i": step_idx, "sigma": step_sigmas[step_idx],
                              "sigma_hat": sigma_hat, "denoised": denoised})
                if _is_dmad_sync:
                    _sn = float(step_sigmas[step_idx + 1].item())
                    if _sn <= 0.0:
                        x = denoised
                    else:
                        if _dmad_gen is None:
                            try:
                                _dmad_gen = torch.Generator(device=denoised.device).manual_seed(int(seed) + 1337)
                            except Exception:
                                _dmad_gen = None
                        if _dmad_gen is not None:
                            _n_step = torch.randn(denoised.shape, dtype=denoised.dtype, device=denoised.device, generator=_dmad_gen)
                        else:
                            _n_step = torch.randn_like(denoised)
                        x = (1.0 - _sn) * denoised + (_sn * _dmad_s_noise) * _n_step
                        del _n_step
                    del denoised
                else:
                    d = to_d(x, sigma_hat, denoised)
                    x = x + d * (step_sigmas[step_idx + 1] - sigma_hat)
                    del denoised, d
            return x
        finally:
            del video_denoised, audio_denoised
            prepared_model.latent_shapes = saved_model_shapes
            for cond_obj, old_value in saved_conds.values():
                cond_obj.cond = old_value
            # 本次新建的 denoise_mask 键：整幅/其它 tile 路径不该看到，删除还原
            for model_conds in added_mask_keys:
                model_conds.pop("denoise_mask", None)

    sync_sampler = comfy.samplers.KSAMPLER(synchronized_euler, extra_options=original_extra,
                                           inpaint_options=original_inpaint)
    samples = guider.sample(full_noise, full_nested, sync_sampler, sigmas,
                            denoise_mask=None, callback=callback, disable_pbar=disable_pbar, seed=seed)
    out_a = None
    if getattr(samples, "is_nested", False) and len(samples.tensors) > 1:
        out_a = samples.tensors[1].to(audio.device, audio.dtype)
    out_v = (samples.tensors[0] if getattr(samples, "is_nested", False) else samples)
    out_v = out_v.to(audio.device, audio.dtype)
    del ctx_state, noise_full, weights, regions, uncovered_mask, samples, ext_mask, lock_ref_full
    if audio.device.type == "cuda":
        comfy.model_management.soft_empty_cache()
    return out_v, out_a


def _sample_tiles_sequential(model, cond, full_nested, full_noise, seed, sampler, sigmas,
                             axis, starts, tile_size, overlap, H, W, audio,
                             time_mask=None, prev_mask=None):
    """非 Euler 的逐块完整采样 + 核心区独占融合（融合窗口 = 核心区二值，CPU 侧累加防爆显存）。"""
    axis_total = H if axis == "H" else W
    cpu = torch.device("cpu")
    work_dev = comfy.model_management.get_torch_device()
    v_dtype = full_nested.tensors[0].dtype
    a_dtype = audio.dtype

    # 整幅输入 / 噪声 / 累加缓冲全部留在 CPU，每块仅将当前单瓦片搬上 GPU，
    # 算完后立刻搬回 CPU 累加，GPU 峰值严格锁定在单瓦片（省去 4 份全幅 GPU 潜空间）。
    video_cpu = full_nested.tensors[0].detach().to(cpu)
    audio_cpu = audio.detach().to(cpu)
    video_noise_cpu = full_noise.tensors[0].detach().to(cpu)
    audio_noise_cpu = full_noise.tensors[1].detach().to(cpu)
    time_mask_cpu = None if time_mask is None else time_mask.detach().to(cpu, dtype=torch.float32)
    prev_mask_cpu = None if prev_mask is None else prev_mask.detach().to(cpu, dtype=torch.float32)

    output = torch.zeros_like(video_cpu, dtype=torch.float32, device=cpu)
    wshape = (1, 1, 1, axis_total, 1) if axis == "H" else (1, 1, 1, 1, axis_total)
    weights = torch.zeros(wshape, dtype=torch.float32, device=cpu)
    audio_out = torch.zeros_like(audio_cpu, dtype=torch.float32, device=cpu)

    starts_, tile_size_ = starts, tile_size
    for tile_idx, ax_start in enumerate(starts_):
        # 逐块路径每块都要跑完整条 sigma 曲线，块与块之间必须能响应取消
        comfy.model_management.throw_exception_if_processing_interrupted()
        ax_end = min(ax_start + tile_size_, axis_total)
        if axis == "H":
            tile_latent = video_cpu[:, :, :, ax_start:ax_end, :].to(work_dev).contiguous()
            tile_vn = video_noise_cpu[:, :, :, ax_start:ax_end, :].to(work_dev).contiguous()
            tile_prev = (None if prev_mask_cpu is None else
                         (prev_mask_cpu[:, :, :, ax_start:ax_end, :] if prev_mask_cpu.shape[3] > 1 else prev_mask_cpu)
                         .to(work_dev).contiguous())
        else:
            tile_latent = video_cpu[:, :, :, :, ax_start:ax_end].to(work_dev).contiguous()
            tile_vn = video_noise_cpu[:, :, :, :, ax_start:ax_end].to(work_dev).contiguous()
            tile_prev = (None if prev_mask_cpu is None else
                         (prev_mask_cpu[:, :, :, :, ax_start:ax_end] if prev_mask_cpu.shape[4] > 1 else prev_mask_cpu)
                         .to(work_dev).contiguous())

        has_prev = tile_idx > 0
        has_next = tile_idx < len(starts_) - 1
        # 核心区边界：与下一块的交界 = 下一块起点 + overlap；末块核心延伸到画布末端
        c_lo = 0 if not has_prev else min(axis_total, ax_start + overlap) - ax_start
        c_hi = (axis_total - ax_start if not has_next
                else min(axis_total, starts_[tile_idx + 1] + overlap) - ax_start)

        tile_audio = audio_cpu.to(work_dev)
        tile_an = audio_noise_cpu.to(work_dev)
        piece = {"samples": comfy.nested_tensor.NestedTensor((tile_latent, tile_audio))}
        tn = comfy.nested_tensor.NestedTensor((tile_vn, tile_an))
        # 高清 keyframe 必须按当前 tile 精确裁切并补齐 2×2 网格，避免 model forward shape mismatch
        tile_cond = _crop_kf_axis(cond, axis, ax_start, ax_end)
        # 空间核心区二值掩码（用于融合）与外部时间锁定掩码（仅注入模型）分离：
        # sample_piece 内部 KSamplerX0Inpaint 已对锁定区严格回填，不再污染空间 weights。
        tile_h = tile_latent.shape[3]
        tile_w = tile_latent.shape[4]
        T = tile_latent.shape[2]
        tile_core_mask = _tile_clean_mask(tile_h, tile_w, T, c_lo, c_hi, axis, work_dev)
        model_mask = tile_core_mask
        if time_mask_cpu is not None:
            model_mask = model_mask * time_mask_cpu.to(work_dev)
        # 全局坐标注入：把本块的空间坐标换成整幅坐标系下的真实位置。
        _to = model.model_options.setdefault("transformer_options", {})
        if axis == "H":
            _set_tile_offset(_to, H, W, ax_end - ax_start, W, ax_start // 2, 0)
        else:
            _set_tile_offset(_to, H, W, H, ax_end - ax_start, 0, ax_start // 2)
        try:
            out = sample_piece(piece, tile_cond, model, tn, seed, sampler, sigmas,
                               denoise_mask=_merge_masks(model_mask, tile_prev))
        finally:
            _clear_tile_offset(_to)
        tile_v = (out.tensors[0] if getattr(out, "is_nested", False) else out).detach().to(cpu, dtype=torch.float32)
        if getattr(out, "is_nested", False) and len(out.tensors) > 1:
            audio_out.add_(out.tensors[1].detach().to(cpu, dtype=torch.float32))

        core_cpu = _tile_clean_mask(tile_h, tile_w, T, c_lo, c_hi, axis, cpu)
        if axis == "H":
            output[:, :, :, ax_start:ax_end, :].addcmul_(tile_v, core_cpu)
            weights[:, :, :, ax_start:ax_end, :].add_(core_cpu[:, :, :1, :, :1])
        else:
            output[:, :, :, :, ax_start:ax_end].addcmul_(tile_v, core_cpu)
            weights[:, :, :, :, ax_start:ax_end].add_(core_cpu[:, :, :1, :1, :])
        del tile_latent, tile_vn, tile_audio, tile_an, tile_prev, tile_v, out, tile_core_mask, model_mask, core_cpu
        if work_dev.type == "cuda":
            comfy.model_management.soft_empty_cache()

    output.div_(weights.clamp_(min=1e-8))
    uncovered = weights < 1e-6
    if bool(uncovered.any()):
        print(f"[H3空间] ⚠ {int(uncovered.sum())} 列未被任何分块覆盖，已用放大底图回填")
        output = torch.where(uncovered, video_cpu.float(), output)
    audio_out.div_(max(1, len(starts_)))

    out_dev = comfy.model_management.intermediate_device()
    return output.to(out_dev, v_dtype), audio_out.to(out_dev, a_dtype)


def _sample_spatial_tiled(chunk_v, chunk_a, cond, model, seed, sampler, sigmas,
                          chunk_noise_v, chunk_noise_a, n_tiles, overlap, time_mask=None,
                          prev_mask=None):
    """空间长边单轴分块采样总入口。采样器 Euler 走逐步同步；否则走逐块融合。

    time_mask 是外层时间分块给的「锁定本块头部 N 步」掩码，视频+音频两条一起给
    （NestedTensor，视频 [1,1,T,1,1] 空间维为 1）。它与空间分块正交：不分块时直接
    作为 denoise_mask 下发；分块时只取视频那一路与每块核心区掩码相乘（广播即可）。

    prev_mask 是上游 latent 自带的局部掩码（视频单流，与本 chunk 同 T）。它同样
    只与视频那一路取交集：本节点只负责放大，没有权限把别人标好的保留区改成重绘区。
    返回 (视频, 音频)：音频为模型联合采样的结果，主节点恒透传原始音频、一律不采用它。
    """
    H, W = chunk_v.shape[3], chunk_v.shape[4]
    # 关键帧适配（与画布一致 → 高清硬关键帧，需逐块裁切；否则停硬注入）
    ccond, has_hard_kf = _adapt_keyframes_cond(cond, H, W)

    # ── 设备统一 ─────────────────────────────────────────────────────
    # video 常已在 cuda（放大 / 预显影搬过去的），而 audio 可能还留在 cpu（上游接了
    # 显存净化把张量卸回 cpu，或本来就没上过卡）。NestedTensor 只做逻辑分组、不做
    # 设备对齐，guider.sample 内部 comfy.utils.pack_latents 会把两个张量 torch.cat
    # 成一个 → 跨设备直接抛
    #   "Expected all tensors to be on the same device, but found at least two
    #    devices, cuda:0 and cpu!"
    #
    # 分两种情况：
    # ① 分块路径（n_tiles>1，逐步同步 / 逐块融合）：内部把 audio.device 当推理设备用
    #    来生成 clean_mask/weights 等，而采样时 latent 必然被搬到 cuda —— 这里**必须
    #    强制统一到推理设备**，否则 clean_mask 留在 cpu、与 cuda 的 video_tile 相乘
    #    直接炸（就是本次用户报的那个错）。
    # ② 不分块路径（n_tiles<=1）：只在 video/audio 真跨设备时才统一（修 pack_latents
    #    的跨设备报错）；两者同设备时保持原样，交给 ComfyUI 按需搬 —— 小显存卡靠
    #    「整条 latent 留在 cpu、只让当前这段上卡」省显存。
    need_dev = comfy.model_management.get_torch_device()
    _sampler_fn_name = getattr(getattr(sampler, "sampler_function", None), "__name__", "")
    euler = _sampler_fn_name in ("sample_euler", "sample_dmad_renoise")
    will_sync_euler = (n_tiles > 1 and euler and not has_hard_kf)
    dev_v, dev_a = chunk_v.device, chunk_a.device
    # 仅「逐步同步 Euler」或「音视频跨设备」时才在入口统一到 GPU；
    # 逐块路径（非 Euler / 高清硬关键帧）保持整条在 CPU、逐块上卡，省去全幅 GPU 占坑。
    if will_sync_euler or (n_tiles <= 1 and dev_v != dev_a):
        device = need_dev
        if chunk_v.device != device:
            chunk_v = chunk_v.to(device)
        if chunk_a.device != device:
            chunk_a = chunk_a.to(device)
        if chunk_noise_v.device != device:
            chunk_noise_v = chunk_noise_v.to(device)
        if chunk_noise_a.device != device:
            chunk_noise_a = chunk_noise_a.to(device)
    else:
        device = dev_v if dev_v == dev_a else torch.device("cpu")
        if chunk_v.device != device:
            chunk_v = chunk_v.to(device)
        if chunk_a.device != device:
            chunk_a = chunk_a.to(device)
        if chunk_noise_v.device != device:
            chunk_noise_v = chunk_noise_v.to(device)
        if chunk_noise_a.device != device:
            chunk_noise_a = chunk_noise_a.to(device)
    time_mask = _mask_to(time_mask, device)
    # 上游局部掩码只留视频那一路（音频不参与空间掩码，与 time_mask 同一口径）
    if prev_mask is not None:
        prev_mask = _mask_to(prev_mask, device)
        if getattr(prev_mask, "is_nested", False):
            prev_mask = prev_mask.unbind()[0]
        prev_mask = prev_mask.to(torch.float32)
    v_dtype, a_dtype = chunk_v.dtype, chunk_a.dtype
    full_nested = comfy.nested_tensor.NestedTensor((chunk_v, chunk_a))
    full_noise = comfy.nested_tensor.NestedTensor((chunk_noise_v, chunk_noise_a))

    if n_tiles <= 1:
        piece = {"samples": full_nested}
        out = sample_piece(piece, ccond, model, full_noise, seed, sampler, sigmas,
                           denoise_mask=_merge_masks(time_mask, prev_mask))
        if getattr(out, "is_nested", False):
            return (out.tensors[0].to(device, v_dtype),
                    out.tensors[1].to(device, a_dtype))
        return out.to(device, v_dtype), chunk_a

    axis = "H" if H >= W else "W"
    axis_size = H if axis == "H" else W
    starts, tile_size = _compute_tile_starts(axis_size, n_tiles, overlap)
    if len(starts) <= 1 or tile_size >= axis_size * 0.9:
        print(f"[H3空间] ⓘ 画布长边 {axis_size} 格 / 单瓦片 {tile_size} 格（≥90%），"
              "切分无收益，自动退回整幅一次性采样")
        piece = {"samples": full_nested}
        out = sample_piece(piece, ccond, model, full_noise, seed, sampler, sigmas,
                           denoise_mask=_merge_masks(time_mask, prev_mask))
        if getattr(out, "is_nested", False):
            return (out.tensors[0].to(device, v_dtype),
                    out.tensors[1].to(device, a_dtype))
        return out.to(device, v_dtype), chunk_a

    # 空间分块路径只吃视频那一路掩码：音频不参与空间切块，锁定在这里无处安放
    #（要锁得把掩码注入 synchronized_euler 的 model_conds，未做）。
    # 2026-11-09：主节点收尾会把本节点返回的音频整条丢弃、恒透传一采原始音频
    #（见 enhance 里 out_a = audio），所以这里重生成的重叠段音频不进成片；
    # 别再把「音频锁定不生效」报成会影响出片的问题。
    if getattr(time_mask, "is_nested", False):
        time_mask = time_mask.unbind()[0]
        print("[H3时间] 空间分块下音频锁定不生效（重叠段音频会重生成）；"
              "重绘音频收尾被整条丢弃，成片恒用一采原始音频，不影响出片。")

    # 块数多又没有图像锚（首帧参考图）时，把「主体被每块各生成一遍」的风险先说出来，
    # 免得用户对着好几个莫名其妙的人不知道该调哪个参数。
    if len(starts) >= 4 and not has_hard_kf:
        print(f"[H3空间] 提示：{len(starts)} 块、且没有与画布同网格的首帧参考图 —— "
              "每块面对的都是完整提示词，主体可能被每块各生成一遍"
              "（一个人说话 → 好几个人说话）。\n"
              "        若出现：① 降低「去噪强度」（底图约束变强）；"
              "② 接首帧参考图（分块会按块裁切）；"
              "③ 把「显存预设」往上调一档（块更少）。")

    combined_tmask = _merge_masks(time_mask, prev_mask)
    if will_sync_euler:
        print(f"[H3空间] ⚡ Euler 逐步同步分块（长边{axis} 共{len(starts)}块）")
        return _sample_synchronized_euler(model, ccond, full_nested, full_noise, seed,
                                          sampler, sigmas, axis, starts, tile_size, overlap,
                                          H, W, chunk_a.to(device), time_mask=combined_tmask)
    if has_hard_kf:
        print(f"[H3空间] 🔀 检测到高清硬关键帧，改用逐块采样 + 按 tile 裁切关键帧（长边{axis} 共{len(starts)}块）")
    else:
        print(f"[H3空间] 🔀 逐块采样 + 核心区独占融合（长边{axis} 共{len(starts)}块）")
    return _sample_tiles_sequential(model, ccond, full_nested, full_noise, seed,
                                    sampler, sigmas, axis, starts, tile_size, overlap, H, W,
                                    chunk_a, time_mask=time_mask, prev_mask=prev_mask)


# ------------------------------------------------------------
# 时间轴同步轨迹采样（整条共享一条轨迹，消除段边界画面突变）
# ------------------------------------------------------------
# 逐段接力的接缝是机制性的，不是参数没调好：段 N 一路收敛到 sigma=0 的成品，
# 段 N+1 再从同一个去噪强度重新起噪，两条独立轨迹在边界硬切。锁定前若干帧只
# 能让"值"对得上，对不上的是"两条轨迹的中间态"—— 边界一侧是终态画面，另一侧
# 是从噪声重新长出来的画面，内容/亮度/细节量必然有落差，拼接处就是突变。
# 这里换成整条时间轴共享一条轨迹：每个 sigma 步依次前向所有窗口，只把各窗口的
# 核心区写进同一份全局 denoised，再统一推进一次 Euler。所有窗口处于同一噪声
# 水平、互相看到的是同一份中间态 → 不存在"成品 vs 新生成"的落差。
# 原理与空间分块 _sample_synchronized_euler 相同，只是融合轴从 H/W 换成 T；
# 计算量不变（步数×段数 次前向，与逐段各跑一遍曲线相同）。
# ------------------------------------------------------------
def _temporal_segments(T, audio_total, windows):
    """窗口 → (视频起点, 视频终点, 丢弃的头部步数, 音频起, 音频止, 音频锁定格)。

    核心区 = 去掉头部重叠步的部分：那几步由上一窗口负责输出，本窗口只把它们当
    上下文读。核心区在各窗口间严格不重叠、合起来覆盖整条时间轴。

    重叠步数按**实际窗口边界**算（lock = 上一窗口终点 - 本窗口起点），不能用
    设定值：末尾那段是为贴合片尾补的窗口，起点可能紧贴上一段，重叠远大于设定值。
    """
    offsets = _frame_offsets(T)
    total_frames = offsets[-1]
    segs = []
    prev_end = None
    for s, e in windows:
        lock = 0 if prev_end is None else max(0, prev_end - s)
        a0 = min(audio_total, int(round(offsets[s] * audio_total / total_frames)))
        a1 = min(audio_total, int(round(offsets[e] * audio_total / total_frames)))
        if a1 <= a0:
            a1 = min(audio_total, a0 + 1)
        a_lock = 0
        if lock:
            a_lock = max(0, min(a1 - a0,
                                int(round(offsets[s + lock] * audio_total / total_frames)) - a0))
        segs.append((s, e, lock, a0, a1, a_lock))
        prev_end = e
    return segs


def _sample_temporal_sync(video, audio, cond, model, seed, sampler, sigmas,
                          noise_v, noise_a, windows, prev_mask=None):
    """整条时间轴共享一条去噪轨迹：每步遍历全部窗口，重叠区羽化加权融合。

    2026-11-26 方案4（防爆显存）：全局缓冲（x / v_den / a_den / 权重表 / 锁定参考）
    一律驻留 CPU 内存，每步遍历窗口时只把当前单个窗口 [s:e] 搬上 GPU 前向，算完立刻
    搬回 CPU 累加。GPU 显存峰值严格恒定为「单窗口」，长片 / 整片潜空间不再随段数 OOM。
    同时支持 prev_mask（跨段二采锁头 / 人脸局部掩码）在每步 CPU 侧按权重回混钉住。
    """
    T = int(video.shape[2])
    audio_total = int(audio.shape[-1])
    segs = _temporal_segments(T, audio_total, windows)
    offsets = _frame_offsets(T)
    total_frames = offsets[-1]

    # 覆盖自检：窗口并集必须盖满整条时间轴。羽化融合下每个位置都要有权重，
    # 漏一段就会归一化到 0（黑段），比播放时才发现强。
    cover = torch.zeros(T, dtype=torch.bool)
    a_cover = torch.zeros(audio_total, dtype=torch.bool)
    for s, e, lock, a0, a1, a_lock in segs:
        cover[s:e] = True
        a_cover[a0:a1] = True
    if not bool(cover.all()):
        raise RuntimeError("[H3时间] 窗口核心区未覆盖整条时间轴（缺 %d 步），已中止"
                           % int((~cover).sum()))
    if audio_total and not bool(a_cover.all()):
        raise RuntimeError("[H3时间] 窗口核心区未覆盖整条音频（缺 %d 格），已中止"
                           % int((~a_cover).sum()))

    H, W = int(video.shape[3]), int(video.shape[4])
    # 低清首/尾帧锚在这里同样要拦掉（尺寸≠画布时硬注入会拖影），与其它路径同一条规矩
    ccond, _has_hard_kf = _adapt_keyframes_cond(cond, H, W)

    # 关键帧条件按窗口裁：不裁的话片头锚会被注入每个窗口，模型把每个窗口的第 0 帧
    # 都当成片头 → 每段都被拉回第一帧画面。
    seg_kf = []
    for s, e, _lock, _a0, _a1, _a_lock in segs:
        kfs = None
        for _t, nd in _slice_cond_time(ccond, offsets[s], offsets[e], total_frames):
            if nd.get("minimax_keyframes"):
                kfs = nd["minimax_keyframes"]
                break
        seg_kf.append(kfs)

    device = comfy.model_management.get_torch_device()
    cpu = torch.device("cpu")
    # 真正 CPU 驻留流式滑窗：不把整条全长潜空间塞进 guider.sample()（否则 ComfyUI
    # CFGGuider.outer_sample 会强制把整条 latent + noise + x 全搬上 GPU 常驻）。
    # 只用「单个最大窗口」尺寸的哑占位驱动 guider.sample() 走完 ComfyUI 原生生命周期与
    # 单窗显存预算，整条潜空间 0 次整体上 GPU，CPU 侧预分配复写 + 分片原地 Euler 更新。
    _cpu_mb = (video.numel() * video.element_size() + video.numel() * 4) / (1024 ** 2)
    print(f"[H3时间] CPU 驻留流式滑窗（整条驻留内存约 {_cpu_mb:.0f} MB，"
          "GPU 峰值严格锁定在单窗口，整条 0 次上卡）")
    video_cpu = video.detach().to(cpu).contiguous()
    audio_cpu = audio.detach().to(cpu).contiguous()
    noise_v_cpu = noise_v.detach().to(cpu).contiguous()
    noise_a_cpu = noise_a.detach().to(cpu).contiguous()
    lock_mask_cpu = None
    if prev_mask is not None:
        pm = prev_mask.unbind()[0] if getattr(prev_mask, "is_nested", False) else prev_mask
        lock_mask_cpu = pm.detach().to(cpu, dtype=torch.float32)

    # 哑占位：取最大单窗口尺寸，确保 prepare_sampling 按单窗口估算显存、
    # 且 outer_sample / KSamplerX0Inpaint 在 GPU 上最多只占 1 个窗口大小。
    max_vt = max(e - s for s, e, *_ in segs)
    max_at = max(max(1, a1 - a0) for _s, _e, _lk, a0, a1, _al in segs)
    dummy_v = torch.zeros((video_cpu.shape[0], video_cpu.shape[1], max_vt, H, W),
                          dtype=video_cpu.dtype, device=cpu)
    dummy_a = torch.zeros(audio_cpu.shape[:-1] + (max_at,),
                          dtype=audio_cpu.dtype, device=cpu)
    dummy_nested = comfy.nested_tensor.NestedTensor((dummy_v, dummy_a))
    dummy_noise = comfy.nested_tensor.NestedTensor(
        (torch.zeros_like(dummy_v), torch.zeros_like(dummy_a)))

    # 羽化权重：三角窗，中心 1、两端递降到 ~0（留在 CPU 与累加缓冲同设备）。
    def _feather(n):
        i = torch.arange(n, device=cpu, dtype=torch.float32) + 0.5
        return torch.minimum(i, n - i) / (n * 0.5)

    seg_wv = [_feather(e - s) for s, e, *_ in segs]
    seg_wa = [_feather(max(1, a1 - a0)) for _s, _e, _lk, a0, a1, _al in segs]

    guider = build_guider(model, ccond)
    x0_output = {}
    callback = latent_preview.prepare_callback(guider.model_patcher, sigmas.shape[-1] - 1, x0_output)
    disable_pbar = not comfy.utils.PROGRESS_BAR_ENABLED
    original_extra = dict(getattr(sampler, "extra_options", {}) or {})
    original_inpaint = dict(getattr(sampler, "inpaint_options", {}) or {})
    _is_dmad_t_sync = getattr(getattr(sampler, "sampler_function", None), "__name__", "") == "sample_dmad_renoise"
    _dmad_t_s_noise = float(original_extra.get("s_noise", 1.0))
    result_holder = [None, None]

    @torch.no_grad()
    def temporal_sync_euler(model_k, x, step_sigmas, extra_args=None, callback=None, disable=None,
                            s_churn=0.0, s_tmin=0.0, s_tmax=float("inf"), s_noise=1.0, **_unused):
        extra_args = {} if extra_args is None else extra_args
        _dmad_t_gen = None
        # 立即释放哑占位挂在 KSamplerX0Inpaint 上的 GPU 引用
        model_k.latent_image = None
        model_k.noise = None
        x_orig_dtype = x.dtype
        s_in = torch.ones([x.shape[0]], device=device, dtype=x_orig_dtype)
        step_sigmas_cpu = step_sigmas.detach().to(cpu)

        prepared_model = model_k.inner_model.inner_model
        saved_shapes = getattr(prepared_model, "latent_shapes", None)
        saved_conds = {}
        added_mask_keys = []
        aug = float(_VISUAL_COND_TIMESTEP)

        # 在 CPU 上精确执行 process_latent_in + noise_scaling，整条潜空间不碰 GPU
        has_nonzero = bool(torch.count_nonzero(video_cpu).item() > 0
                           or torch.count_nonzero(audio_cpu).item() > 0)
        if has_nonzero:
            lat_in = prepared_model.process_latent_in(
                comfy.nested_tensor.NestedTensor((video_cpu.float(), audio_cpu.float())))
            v_in_cpu, a_in_cpu = lat_in.unbind()
            del lat_in
        else:
            v_in_cpu = video_cpu.float()
            a_in_cpu = audio_cpu.float()

        lock_ref_cpu = v_in_cpu.clone() if lock_mask_cpu is not None else None
        max_denoise = sync_sampler.max_denoise(model_k.inner_model, step_sigmas_cpu)
        ms = prepared_model.model_sampling
        x_v = ms.noise_scaling(step_sigmas_cpu[0], noise_v_cpu.float(), v_in_cpu, max_denoise).to(x_orig_dtype)
        x_a = ms.noise_scaling(step_sigmas_cpu[0], noise_a_cpu.float(), a_in_cpu, max_denoise).to(x_orig_dtype)
        del v_in_cpu, a_in_cpu

        def iter_model_conds():
            for group in getattr(model_k.inner_model, "conds", {}).values():
                if not group:
                    continue
                for cd in group:
                    if isinstance(cd, dict):
                        mc = cd.get("model_conds")
                        if isinstance(mc, dict):
                            yield mc

        def bind_seg(idx):
            """只把当前单个窗口切片搬上 GPU，组装 latent_shapes、局部关键帧与局部锁定掩码。"""
            s, e, lock, a0, a1, a_lock = segs[idx]
            xv_win = x_v[:, :, s:e].to(device=device, dtype=x_orig_dtype, non_blocking=False).contiguous()
            xa_win = x_a[..., a0:a1].to(device=device, dtype=x_orig_dtype, non_blocking=False).contiguous()

            # 若本窗口存在外部锁定/局部保留区（跨段接力锁头或人脸修复掩码），
            # 在单窗输入侧注入 t≈0.999 干净上下文，并把掩码写入 model_conds["denoise_mask"]，
            # 让模型前向真正感知到锁定区，而不仅仅是 CPU 事后硬混。
            win_mask_dev = None
            if lock_mask_cpu is not None and lock_ref_cpu is not None:
                lm_cpu = lock_mask_cpu[:, :, s:e] if lock_mask_cpu.shape[2] > 1 else lock_mask_cpu
                if float(lm_cpu.amin().item()) < 1.0 - 1e-3:
                    win_mask_dev = lm_cpu.to(device=device, dtype=torch.float32)
                    if win_mask_dev.shape[2] == 1 and (e - s) > 1:
                        win_mask_dev = win_mask_dev.expand(1, 1, e - s, win_mask_dev.shape[3], win_mask_dev.shape[4])
                    if win_mask_dev.shape[3] == 1 or win_mask_dev.shape[4] == 1:
                        win_mask_dev = win_mask_dev.expand(1, 1, e - s, H, W)
                    ref_win = lock_ref_cpu[:, :, s:e].to(device=device, dtype=x_orig_dtype)
                    eps_win = noise_v_cpu[:, :, s:e].to(device=device, dtype=x_orig_dtype)
                    clean_win = ref_win * aug + eps_win * (1.0 - aug)
                    m_cast = win_mask_dev.to(x_orig_dtype)
                    xv_win = (xv_win * m_cast + clean_win * (1.0 - m_cast)).contiguous()
                    del ref_win, eps_win, clean_win, m_cast

            tile_x, tile_shapes = comfy.utils.pack_latents([xv_win, xa_win])
            del xv_win, xa_win
            prepared_model.latent_shapes = tile_shapes
            for mc in iter_model_conds():
                sc = mc.get("latent_shapes")
                if sc is not None and hasattr(sc, "cond"):
                    saved_conds.setdefault(id(sc), (sc, sc.cond))
                    sc.cond = tile_shapes
                kf = mc.get("minimax_keyframes")
                if kf is not None and hasattr(kf, "cond"):
                    saved_conds.setdefault(id(kf), (kf, kf.cond))
                    kf.cond = seg_kf[idx]
                if win_mask_dev is not None:
                    dm = mc.get("denoise_mask")
                    if dm is None:
                        mc["denoise_mask"] = comfy.conds.CONDRegular(win_mask_dev)
                        added_mask_keys.append(mc)
                    else:
                        saved_conds.setdefault(id(dm), (dm, dm.cond))
                        dm.cond = win_mask_dev
                elif mc in added_mask_keys:
                    mc.pop("denoise_mask", None)
            return tile_x, tile_shapes, s, e, lock, a0, a1, a_lock

        # 循环外预分配一次累加缓冲，每步复用 .zero_()，不再反复分配/拷贝整条 FP32
        v_den = torch.empty_like(x_v, dtype=torch.float32)
        a_den = torch.empty_like(x_a, dtype=torch.float32)
        v_wsum = torch.empty(T, device=cpu, dtype=torch.float32)
        a_wsum = torch.empty(audio_total, device=cpu, dtype=torch.float32)
        vw_shape = (1, 1, -1) + (1,) * (x_v.dim() - 3)

        try:
            for step_idx in comfy.utils.model_trange(len(step_sigmas_cpu) - 1, disable=disable):
                if s_churn > 0:
                    gamma = min(s_churn / (len(step_sigmas_cpu) - 1), 2 ** 0.5 - 1) \
                        if s_tmin <= step_sigmas_cpu[step_idx] <= s_tmax else 0.0
                else:
                    gamma = 0.0
                sigma_hat_cpu = step_sigmas_cpu[step_idx] * (gamma + 1)
                sigma_hat_dev = sigma_hat_cpu.to(device=device, dtype=x_orig_dtype)
                if gamma > 0:
                    churn_scale = float((sigma_hat_cpu ** 2 - step_sigmas_cpu[step_idx] ** 2) ** 0.5) * float(s_noise)
                    x_v.add_(torch.randn_like(x_v), alpha=churn_scale)
                    x_a.add_(torch.randn_like(x_a), alpha=churn_scale)

                v_den.zero_()
                a_den.zero_()
                v_wsum.zero_()
                a_wsum.zero_()

                for si in range(len(segs)):
                    comfy.model_management.throw_exception_if_processing_interrupted()
                    tile_x, tile_shapes, s, e, lock, a0, a1, a_lock = bind_seg(si)
                    pred = model_k(tile_x, sigma_hat_dev * s_in, **extra_args)
                    ps = comfy.utils.unpack_latents(pred, tile_shapes)
                    wv = seg_wv[si].view(vw_shape)
                    v_den[:, :, s:e].addcmul_(ps[0].detach().to(cpu, dtype=torch.float32), wv)
                    v_wsum[s:e].add_(seg_wv[si])
                    if len(ps) > 1:
                        wa = seg_wa[si]
                        a_den[..., a0:a1].addcmul_(ps[1].detach().to(cpu, dtype=torch.float32), wa)
                        a_wsum[a0:a1].add_(wa)
                    del tile_x, pred, ps

                prepared_model.latent_shapes = saved_shapes
                v_den.div_(v_wsum.clamp_(min=1e-6).view(vw_shape))
                if lock_mask_cpu is not None and lock_ref_cpu is not None:
                    v_den.mul_(lock_mask_cpu).addcmul_(lock_ref_cpu, 1.0 - lock_mask_cpu)
                a_den.div_(a_wsum.clamp_(min=1e-6))

                if callback is not None:
                    try:
                        # 仅用单窗口尺寸传预览回调，既匹配 dummy_shapes 又避免整条 pack_latents
                        pv_x = x_v[:, :, :max_vt]
                        pa_x = x_a[..., :max_at]
                        pv_d = v_den[:, :, :max_vt].to(x_orig_dtype)
                        pa_d = a_den[..., :max_at].to(x_orig_dtype)
                        px_pack, _ = comfy.utils.pack_latents([pv_x, pa_x])
                        pd_pack, _ = comfy.utils.pack_latents([pv_d, pa_d])
                        callback({"x": px_pack, "i": step_idx, "sigma": step_sigmas_cpu[step_idx],
                                  "sigma_hat": sigma_hat_cpu, "denoised": pd_pack})
                        del px_pack, pd_pack
                    except Exception:
                        pass

                # 分片原地更新：同时支持 Euler 与 DMAD 重加噪（共享确定性噪声，零跨块接缝）
                if _is_dmad_t_sync:
                    _sn_t = float(step_sigmas_cpu[step_idx + 1].item())
                    if _sn_t <= 0.0:
                        for t0 in range(0, T, 32):
                            t1 = min(T, t0 + 32)
                            x_v[:, :, t0:t1].copy_(v_den[:, :, t0:t1].to(x_orig_dtype))
                        x_a.copy_(a_den.to(x_orig_dtype))
                    else:
                        if _dmad_t_gen is None:
                            _dmad_t_gen = torch.Generator(device=cpu).manual_seed(int(seed) + 1337)
                        _keep = 1.0 - _sn_t
                        _ns = _sn_t * _dmad_t_s_noise
                        for t0 in range(0, T, 32):
                            t1 = min(T, t0 + 32)
                            _nv = torch.randn(v_den[:, :, t0:t1].shape, dtype=torch.float32, device=cpu, generator=_dmad_t_gen)
                            x_v[:, :, t0:t1].copy_((_keep * v_den[:, :, t0:t1] + _ns * _nv).to(x_orig_dtype))
                            del _nv
                        _na = torch.randn(a_den.shape, dtype=torch.float32, device=cpu, generator=_dmad_t_gen)
                        x_a.copy_((_keep * a_den + _ns * _na).to(x_orig_dtype))
                        del _na
                else:
                    dt = float((step_sigmas_cpu[step_idx + 1] - sigma_hat_cpu).item())
                    inv_s = 1.0 / max(1e-8, float(sigma_hat_cpu.item()))
                    step_k = dt * inv_s
                    for t0 in range(0, T, 32):
                        t1 = min(T, t0 + 32)
                        xv_s = x_v[:, :, t0:t1].float()
                        xv_s.add_(xv_s - v_den[:, :, t0:t1], alpha=step_k)
                        x_v[:, :, t0:t1].copy_(xv_s.to(x_orig_dtype))
                        del xv_s
                    xa_f = x_a.float()
                    xa_f.add_(xa_f - a_den, alpha=step_k)
                    x_a.copy_(xa_f.to(x_orig_dtype))
                    del xa_f

            # 在 CPU 上完成 process_latent_out，结果写入闭包，哑占位留在返回路径
            prepared_model.latent_shapes = saved_shapes
            lat_out = prepared_model.process_latent_out(
                comfy.nested_tensor.NestedTensor((x_v.float(), x_a.float())))
            ov, oa = lat_out.unbind()
            result_holder[0] = ov.to(cpu, video.dtype)
            result_holder[1] = oa.to(cpu, audio.dtype)
            del lat_out, ov, oa
            return x
        finally:
            del v_den, a_den, v_wsum, a_wsum, x_v, x_a, lock_ref_cpu
            prepared_model.latent_shapes = saved_shapes
            for obj, old_value in saved_conds.values():
                obj.cond = old_value
            for mc in added_mask_keys:
                mc.pop("denoise_mask", None)

    sync_sampler = comfy.samplers.KSAMPLER(temporal_sync_euler, extra_options=original_extra,
                                           inpaint_options=original_inpaint)
    print(f"[H3时间] ⚡ 整条共享轨迹（真 CPU 驻留）：{len(segs)} 段同步去噪 + 重叠区羽化融合"
          "（每帧都有完整上下文：无硬切、无边缘台阶、单窗显存）")
    # 共享轨迹每步遍览全部窗口；自适应 tau 按每个窗口自己的分数分布选块，
    # 重叠区两份预测会分叉。固定 top-k 让各窗口预算一致，不改工作流也不换内核。
    try:
        from ..sla.patch import set_shared_window as _set_sla_shared
    except Exception:
        _set_sla_shared = None
    if _set_sla_shared is not None:
        _set_sla_shared(True)
        print("[H3时间] SLA：共享轨迹窗口改用固定 top-k（预算一致）")
    try:
        _dummy_out = guider.sample(dummy_noise, dummy_nested, sync_sampler, sigmas,
                                   denoise_mask=None, callback=callback,
                                   disable_pbar=disable_pbar, seed=seed)
        del _dummy_out
    finally:
        if _set_sla_shared is not None:
            _set_sla_shared(False)
    out_v, out_a = result_holder[0], result_holder[1]
    del dummy_nested, dummy_noise, dummy_v, dummy_a, video_cpu, audio_cpu, noise_v_cpu, noise_a_cpu
    if device.type == "cuda":
        comfy.model_management.soft_empty_cache()
    if out_v is None:
        out_v = video.detach().to(cpu, video.dtype)
    if out_a is None:
        out_a = audio.detach().to(cpu, audio.dtype)
    return out_v, out_a


def _sample_temporal_windows(video, audio, cond, model, seed, sampler, sigmas,
                             noise_v, noise_a, windows, n_tiles=1, overlap=8,
                             prev_mask=None):
    """沿时间轴逐段重采样，段间用「上一段的真实输出锁定」接力。

    每段 = [上一段尾部（锁定，只读不重画）] + [本段核心（唯一生成）]。锁定段由
    _temporal_clean_mask 置 0 后经 denoise_mask 链路钉住：guider 侧回填原值、
    H3 forward 侧把 timestep 乘 0，模型只把它当上下文读。生成后丢弃锁定段再拼接，
    各段核心严格连续、无缝覆盖整条时间轴 —— 每帧只由唯一一段生成，既不重影也不漂移。

    关键帧按时间窗裁剪：不筛的话片头的首帧锚会被注入每一段，模型会理解成「本段的
    第 0 帧就是片头」，于是每段开头都被拉回第一帧的画面。

    噪声取整条噪声的对应切片（不是每段重新生成），保证各段噪声互不重复。
    """
    # 分派：euler + 单空间块时走「整条共享轨迹」。下面这条逐段接力在段边界是硬切
    # （段 N 已收敛到成片、段 N+1 从同一去噪强度重新起噪），两条轨迹的中间态不同，
    # 拼接处就是画面突变 —— 锁定前若干帧只能对齐数值，对不齐中间态。
    _sampler_fn_name = getattr(getattr(sampler, "sampler_function", None), "__name__", "")
    _is_euler = _sampler_fn_name in ("sample_euler", "sample_dmad_renoise")
    if len(windows) > 1 and _is_euler and n_tiles <= 1:
        return _sample_temporal_sync(video, audio, cond, model, seed, sampler, sigmas,
                                     noise_v, noise_a, windows, prev_mask=prev_mask)
    if len(windows) > 1:
        print("[H3时间] ⚠ 采样器不是 euler、或同时开了空间分块 → 退回逐段接力，"
              "段边界可能有画面突变。要消除突变：采样器用 euler，并断开「空间分块参数」。")
    T = int(video.shape[2])
    offsets = _frame_offsets(T)
    total_frames = offsets[-1]
    # 注意：这里刻意不把整条 video/audio/噪声搬到 cuda。时间分块的全部意义就是
    # 「整条 latent 留在 cpu，只有当前这一段上卡」——整条先上卡会让长片白白多占
    # 几份 latent 显存。故只在循环里切片，由 _sample_spatial_tiled 入口统一每段设备。
    audio_total = int(audio.shape[-1])
    # 打一次形状：音频 latent 的维数与视频不同（实测多出维度），锁定掩码要按它造，
    # 出问题时这行是唯一能对上号的信息。
    print(f"[H3时间] 视频 latent {tuple(video.shape)} / 音频 latent {tuple(audio.shape)}")
    v_parts, a_parts = [], []
    prev_out = None
    prev_a_out = None
    prev_end = None
    for wi, (s, e) in enumerate(windows):
        # 每段之间检查一次取消：长片切成十几段时，不检查的话点完取消还得干等好几段
        comfy.model_management.throw_exception_if_processing_interrupted()
        lock = max(0, prev_end - s) if prev_end is not None else 0
        v_in = video[:, :, s:e].clone()
        if lock:
            # 接力：上一段的真实输出原样放进本段开头，随后由掩码钉住，不重画。
            # 钉住只是"别改这几步"，内容必须自己先写进去；写不进去那几步就停在
            # 未采样 latent 上，VAE 解码成红褐编织纹 = 花屏（csglide_cast.py:2418 同款坑）。
            if prev_out is None or prev_out.shape[2] < lock:
                raise ValueError(
                    "[H3时间] 段间接力失败：上一段只有 %s 步，本段要锁 %d 步。"
                    "请把「重叠帧数」调小，或检查 windows 规划。"
                    % (None if prev_out is None else prev_out.shape[2], lock))
            v_in[:, :, :lock] = prev_out[:, :, -lock:].to(v_in.device, v_in.dtype)
        a0 = min(audio_total, int(round(offsets[s] * audio_total / total_frames)))
        a1 = min(audio_total, int(round(offsets[e] * audio_total / total_frames)))
        if a1 <= a0:
            a1 = min(audio_total, a0 + 1)
        a_in = audio[..., a0:a1].clone()
        # 音频锁定段取与视频同一处时间边界，并从上一段重绘音频尾部接力，拼接后无跳变
        a_lock = 0
        if lock:
            a_lock = max(0, min(a1 - a0,
                                int(round(offsets[s + lock] * audio_total / total_frames)) - a0))
            if a_lock > 0 and prev_a_out is not None and prev_a_out.shape[-1] >= a_lock:
                a_in[..., :a_lock] = prev_a_out[..., -a_lock:].to(a_in.device, a_in.dtype)
        t_mask = _temporal_lock_masks(v_in, a_in, lock, a_lock, v_in.device)
        local_cond = _slice_cond_time(cond, offsets[s], offsets[e], total_frames)
        chunk_v, chunk_a = _sample_spatial_tiled(
            v_in, a_in, local_cond, model, seed, sampler, sigmas,
            noise_v[:, :, s:e], noise_a[..., a0:a1],
            n_tiles=n_tiles, overlap=overlap, time_mask=t_mask,
            prev_mask=(None if prev_mask is None
                       else prev_mask[:, :, s:e, :, :].contiguous()))
        v_parts.append(chunk_v[:, :, lock:].detach().to("cpu"))
        a_parts.append(chunk_a[..., a_lock:].detach().to("cpu"))
        prev_out, prev_end = chunk_v, e
        prev_a_out = chunk_a
        del v_in, chunk_v, chunk_a
        print(f"[H3时间] 第 {wi + 1}/{len(windows)} 段完成"
              f"（锁定 {lock} 步 / 核心 {e - s - lock} 步 / 音频锁 {a_lock} 格）")

    # 输出统一到 video 所在设备：audio 可能还在 cpu（上游显存净化卸回 / 本来没上卡），
    # 若各按各的设备拼回去，输出的 NestedTensor 又是一个 cuda 一个 cpu，下游节点内部
    # 再 cat 一次就又炸同一个错。以 video 设备为准，保证两个张量同设备。
    out_dev = video.device
    out_v = torch.cat(v_parts, dim=2).to(device=out_dev, dtype=video.dtype)
    out_a = torch.cat(a_parts, dim=-1).to(device=out_dev, dtype=audio.dtype)
    del v_parts, a_parts
    if int(out_v.shape[2]) != T:
        raise RuntimeError(f"[H3时间] 拼接后 {out_v.shape[2]} latent 步、原片 {T} 步 —— "
                           "窗口未覆盖整条时间轴，已中止以免输出跳帧")
    return out_v, out_a


# ============================================================
# 跨段二采接力（方案1 + 方案2 · 2026-11-26）
# ------------------------------------------------------------
# 让「段1(1→2→3) → 段2(1→2→3)」逐段执行时，二采也能无缝衔接上一段二采尾部，
# 不必把全片所有段拼成一条巨型潜空间再统一二采（彻底消除整片二采爆显存/内存）：
#   1) 方案1A（3D 放大垫头消边）：3D 潜空间放大前从上一段 s1 取末尾 pad_t 步垫头，
#      放大完裁掉，消除 TemporalConv(k=5) 在段首 replicate 补边造成的边界偏移；
#   2) 方案1B（跨段 s2 锁头 + 软羽化）：从上一段 s2 存档取末尾 lock 步替换本段头部，
#      前 hard_end 步硬锁（mask=0），交界末 feather 步软过渡（0→1），让模型沿上一段
#      已经精修好的高清纹理/肤质/曝光自然延展到本段；
#   3) 方案2（高去噪单向微窗桥接）：当起始 sigma >= 0.45 或用户选「锁头+桥接」时，
#      对本段头部 39~56 帧极短窗口补跑 2 步低强度桥接去噪（钉死左右两端、只平滑
#      交界 2~4 步），不回改上一段，兼顾立即出三采与高去噪 0 台阶。
# ============================================================
CROSS_SEG_RELAY_MODES = [
    "自动（推荐）",
    "仅锁头（快）",
    "锁头+桥接（高去噪）",
    "关闭",
]
_CROSS_SEG_AUTO_BRIDGE_SIGMA = 0.45


def _load_latent_video_cpu(path):
    """安全读取 .cont.safetensors 里的视频潜空间流到 CPU，失败返回 None。"""
    if not path or not os.path.isfile(path):
        return None
    try:
        from safetensors.torch import load_file
        data = load_file(path, device="cpu")
        v = data.get("video")
        if v is None and data:
            v = next(iter(data.values()))
        if v is not None and getattr(v, "dim", lambda: 0)() == 5:
            return v.detach().to("cpu")
    except Exception as exc:
        print(f"[H3跨段接力] 读取潜空间档失败（{os.path.basename(path)}）：{exc}")
    return None


def _is_cont_temporal_only_mask(latent_dict, mask):
    """判断 prev_video_mask 是否为一采潜空间续接透传下来的纯时间头锁掩码。

    一采续接（CSGlideCast._continuation_latent）会在输入潜空间上打 `_bz_cont_seeded=True`
    并用 build_pin_mask 生成空间处处相等的整帧掩码（前 N 帧=0，其余=1）。
    原生 KSampler 会把该 noise_mask 原样透传给二采/三采；若不剥离，一旦上段缺少对应阶段档
    导致跨段接力跳过（relay_lock_steps=0），二采/三采就会把前 N 帧锁死在未重绘的 2D 放大
    模糊图上并继续透传。人脸修复台的局部掩码不带 `_bz_cont_seeded` 且空间非均匀，绝不误伤。
    """
    if not isinstance(latent_dict, dict) or not latent_dict.get("_bz_cont_seeded"):
        return False
    if mask is None or not hasattr(mask, "ndim") or mask.ndim != 5:
        return False
    try:
        if int(mask.shape[3]) == 1 and int(mask.shape[4]) == 1:
            return True
        span = (mask.amax(dim=(-2, -1)) - mask.amin(dim=(-2, -1))).abs().max().item()
        return span < 1e-6
    except Exception:
        return False


def _resolve_cross_seg_relay(prompt, unique_id, mode_label):
    """通过 Ticket 识别本次是否为「导演台续接单段的二采/三采」，返回上一段对应阶段档案路径。

    复用 core.csglide_ticket.decode_stage 判定本放大节点的输入/输出阶段：
      · 二采节点（上游 0 个放大 → 输入 s1，输出 s2）：垫头取上段 s1，锁头取上段 s2；
      · 三采节点（上游 ≥1 个放大 → 输入 s2，输出 s3）：垫头取上段 s2，锁头取上段 s3。
    普通工作流、整片推送（push_film_latent=True）、首段、断链（unlink）、
    承接帧数=0 一律返回 None，绝不误触发。
    """
    if not mode_label or mode_label == "关闭" or not isinstance(prompt, dict):
        return None
    import json
    try:
        from ..core.csglide_ticket import CAST_TYPES, decode_stage
    except Exception:
        return None
    has_cast = False
    for spec in prompt.values():
        if not isinstance(spec, dict) or spec.get("class_type") not in CAST_TYPES:
            continue
        has_cast = True
        raw = (spec.get("inputs") or {}).get("h3_data")
        if isinstance(raw, str) and raw.strip():
            try:
                if json.loads(raw).get("push_film_latent") is True:
                    return None
            except Exception:
                pass
    if not has_cast:
        return None
    try:
        from .. import banzhang_h3mc_archive as _arc
        from .. import csglide_chain as _chain
        name, cid, _ticket = _arc._ticket_identity(prompt, unique_id)
    except Exception:
        return None
    if not name or not cid:
        return None
    try:
        prev_cid = _chain.head_parent(name, cid, fallback_prev=True)
        if not prev_cid or prev_cid == cid:
            return None
        _frm, _to, trim_frames = _chain._span_of(name, cid)
        trim_frames = int(trim_frames or 0)
        if trim_frames <= 0:
            return None
        in_stage = decode_stage(prompt, unique_id) if unique_id is not None else "s1"
        if in_stage == "s1":
            prev_in_stage, prev_out_stage = "s1", "s2"
        else:
            # 上游已有放大节点（二采 → 三采）：垫头取上段 s2，锁头取上段 s3
            prev_in_stage, prev_out_stage = "s2", "s3"
        prev_in = _chain.clip_cont_resolve(name, prev_cid, prev_in_stage) or ""
        prev_out = _chain.clip_cont_resolve(name, prev_cid, prev_out_stage) or ""
        if not prev_in and not prev_out:
            return None
        return {
            "name": name,
            "cid": cid,
            "prev_cid": prev_cid,
            "trim_frames": trim_frames,
            "in_stage": prev_in_stage,
            "out_stage": prev_out_stage,
            "prev_in_path": prev_in,
            "prev_out_path": prev_out,
            # 保留旧键名兼容外部读取方
            "prev_s1_path": prev_in,
            "prev_s2_path": prev_out,
        }
    except Exception as exc:
        print(f"[H3跨段接力] 档案查询跳过：{exc}")
        return None


def _build_relay_soft_mask(total_t, lock_steps, feather_steps, device):
    """构造跨段二采时间软掩码 [1, 1, T, 1, 1]（0=硬锁上段 s2，0→1 软过渡，1=自由生成）。"""
    m = torch.ones((1, 1, int(total_t), 1, 1), dtype=torch.float32, device=device)
    lock = max(0, min(int(lock_steps), int(total_t) - 1))
    if lock <= 0:
        return m
    fw = max(0, min(int(feather_steps), max(0, lock - 2)))
    hard_end = lock - fw
    if hard_end > 0:
        m[:, :, :hard_end] = 0.0
    for j in range(fw):
        m[:, :, hard_end + j] = float(j + 1) / float(fw + 1)
    return m


def _run_seam_bridge_window(out_v, audio, prev_s2_tail, lock_steps, cond, model,
                            seed, sampler, scheduler_name, n_tiles, tile_overlap):
    """方案2（单向微窗桥接）：只针对本段头部交界极短窗口（39~56 帧）补跑 2 步低强度桥接。

    左端硬钉上一段 s2 尾部，右端硬钉本段已生成主体，仅对正交界 2~5 步做钟形软掩码重绘，
    不回改上一段文件，兼顾高去噪 0 台阶与立即出三采。
    """
    T = int(out_v.shape[2])
    if T < lock_steps + 5 or lock_steps < 2:
        return out_v
    # 选覆盖 [0, lock_steps + 5) 的最小合法 H3 步数（5k + 2，最小 12 步 = 39 帧）
    want_t = max(12, lock_steps + 5)
    k = max(2, (want_t - 2 + 4) // 5)
    bridge_t = min(T, 5 * k + 2)
    while bridge_t > T and k > 1:
        k -= 1
        bridge_t = 5 * k + 2
    if bridge_t <= lock_steps + 2 or bridge_t > T:
        return out_v

    offsets = _frame_offsets(T)
    total_frames = max(1, offsets[-1])
    audio_total = int(audio.shape[-1])
    a_end = max(1, min(audio_total, int(round(offsets[bridge_t] * audio_total / total_frames))))

    v_win = out_v[:, :, :bridge_t].clone()
    a_win = audio[..., :a_end].contiguous()
    # 钟形桥接掩码：左锚 [0, left_pin) = 0，右锚 [right_pin, bridge_t) = 0，中间平滑过渡
    left_pin = max(1, lock_steps - 2)
    right_pin = min(bridge_t - 2, lock_steps + 3)
    if right_pin <= left_pin:
        return out_v
    bmask = torch.zeros((1, 1, bridge_t, 1, 1), dtype=torch.float32, device=v_win.device)
    span = right_pin - left_pin
    for idx in range(span):
        # 钟形曲线 sin(pi * (idx+0.5) / span)，峰值 0.75，边界自然回落到 0
        w = 0.75 * math.sin(math.pi * (idx + 0.5) / float(span))
        bmask[:, :, left_pin + idx] = float(w)

    bridge_sigmas = _build_sigmas(model, scheduler_name, 2, 0.25)
    bridge_noise = Noise_RandomNoise(int(seed) + 17)
    nv = bridge_noise.generate_noise({"samples": torch.empty(v_win.shape, dtype=v_win.dtype, device="cpu")})
    na = bridge_noise.generate_noise({"samples": torch.empty(a_win.shape, dtype=a_win.dtype, device="cpu")})
    local_cond = _slice_cond_time(cond, 0, offsets[bridge_t], total_frames)

    print(f"[H3跨段接力] 方案2 微窗桥接：头部 {bridge_t} 步（{offsets[bridge_t]} 帧）"
          f"｜左锚 0..{left_pin} / 桥接 {left_pin}..{right_pin} / 右锚 {right_pin}..{bridge_t}")
    bridged_v, _ = _sample_spatial_tiled(
        v_win, a_win, local_cond, model, bridge_noise.seed, sampler, bridge_sigmas,
        nv, na, n_tiles=n_tiles, overlap=tile_overlap, prev_mask=bmask,
    )
    bridged_v = bridged_v.to(device=out_v.device, dtype=out_v.dtype)
    # 左锚硬保位对位，与上一段 s2 尾部逐位一致
    if prev_s2_tail is not None and prev_s2_tail.shape[2] >= left_pin:
        bridged_v[:, :, :left_pin] = prev_s2_tail[:, :, :left_pin].to(out_v.device, out_v.dtype)
    out_v[:, :, :bridge_t] = bridged_v
    del v_win, a_win, nv, na, bmask, bridged_v
    return out_v


# ============================================================
# 主节点（内置放大 + 分块重采样）
# ============================================================
def _detect_audio_driver(latent_dict, prompt):
    """智能判断当前潜空间是否带有外部音频驱动/锁噪。

    返回 (has_driver: bool, reason: str)：
      1) 潜空间 noise_mask 音频流存在锁噪（min < 0.5）→ 保护原音；
      2) 导演台对应工程在状态库 bzsa.tracks 中挂有未静音外部音轨 → 保护原音；
      3) 其余情况视为纯 AI 生成音画，允许二采联合精修音频。
    """
    try:
        nm = latent_dict.get("noise_mask") if isinstance(latent_dict, dict) else None
        if nm is not None and getattr(nm, "is_nested", False):
            parts = nm.unbind()
            if len(parts) >= 2 and parts[1] is not None and parts[1].numel() > 0:
                if float(parts[1].min().item()) < 0.5:
                    return True, "潜空间音频流已锁噪"
    except Exception:
        pass

    try:
        if isinstance(prompt, dict):
            import json as _json
            for spec in prompt.values():
                if not isinstance(spec, dict):
                    continue
                if spec.get("class_type") not in ("CSGlideCastCS", "CSGlideCastLegacyCS"):
                    continue
                raw = (spec.get("inputs") or {}).get("h3_data")
                if not isinstance(raw, str) or not raw.strip():
                    continue
                data = _json.loads(raw)
                proj_name = str(((data.get("chain") or {}).get("name")) or "").strip()
                if not proj_name:
                    continue
                from .. import csglide_store as _st
                d = _st.chain_dir(proj_name)
                if _st.ensure_db(d) == "db":
                    conn = _st._connect(d, create=False)
                    if conn is not None:
                        tracks = _st._meta_get(conn, "bzsa.tracks", []) or []
                        active = [t for t in tracks
                                  if isinstance(t, dict) and t.get("文件") and not t.get("静音")]
                        if active:
                            return True, "时间轴挂载了 %d 条外部驱动音轨" % len(active)
                break
    except Exception:
        pass
    return False, "纯 AI 生成音画"


def _is_spatial_param(val):
    """判定「空间分块参数」两用口传入的是否为有效的空间分块参数字典。"""
    if not isinstance(val, dict):
        return False
    # 排除其它节点常见的字典输出（LATENT / AUDIO / 放大参数 / 时间分块参数等）
    if any(k in val for k in ("samples", "waveform", "model_name", "chunk_frames")):
        return False
    has_tile = False
    for key in ("tw", "th"):
        if key in val:
            num = val[key]
            if isinstance(num, bool) or not isinstance(num, (int, float)) or num <= 0:
                return False
            has_tile = True
    if not has_tile:
        return False
    for key in ("ol_w", "ol_h", "mt"):
        if key in val:
            num = val[key]
            if isinstance(num, bool) or not isinstance(num, (int, float)) or num < 0:
                return False
    return True


class BanZhang_MMH3_Upscale:
    """终极放大主节点：内置放大（可选）+ 可选的时间分块 / 空间分块重采样。
    视频始终采用重采样结果；音频恒透传一采原始音频（2026-11-08 起移除
    「音频重绘强度」控件，永久等价于旧的 0 档，避免稀释时间轴驱动音频）。"""

    @classmethod
    def INPUT_TYPES(cls):
        from ..core.h3_temporal_core import list_temporal_models
        _samplers = list(comfy.samplers.KSampler.SAMPLERS)
        if "dmad_renoise" not in _samplers:
            _samplers.append("dmad_renoise")
        return {
            "required": {
                "模型": ("MODEL", {"tooltip": "用于重采样每个分块/瓦片的扩散模型。"}),
                "条件": ("CONDITIONING", {"tooltip": "用于生成该潜变量的 conditioning。"}),
                "潜空间": ("LATENT", {"tooltip": "待增强的 MiniMax H3 AV 潜变量。"}),
                "随机种子": ("INT", {"default": 0, "min": 0, "max": 18446744073709551615,
                                    "control_after_generate": True,
                                    "tooltip": "内置噪声的种子。"}),
                # 默认 euler：逐步同步分块路径只认 sample_euler（见 _sample_spatial_tiled
                # 的判定）。其它采样器会退化成「逐块独立跑完整条 sigma 曲线」，
                # 小瓦片下各块各自为政，容易出现分身小人 / 接缝。
                "采样器": (_samplers, {"default": "euler"}),
                "调度器": (_bz_sched.schedulers(), {"default": "simple"}),
                "步数": ("INT", {"default": 1, "min": 1, "max": 10000, "step": 1}),
                "去噪强度": ("FLOAT", {"default": 0.2, "min": 0.0, "max": 1.0, "step": 0.01}),
            },
            "optional": {
                "sigmas": ("SIGMAS", {"tooltip": "可选外部 sigma 调度，连接后内置调度器/步数/去噪失效。"}),
                "放大参数": (H3_UPSCALE_PARAM, {"tooltip": "「H3 终极放大参数」的放大输出。不连则跳过放大。"}),
                "空间分块参数": ("*", {"tooltip": "两用口：① 接「H3 终极放大参数」的「空间分块参数」输出 → 走空间分块路线；\n"
                                                    "② 接其它节点的任意输出（如一采的「视频合并」）→ 走「🔗 顺序等待」路线，"
                                                    "强制等它跑完再执行本节点，不读取数据、不强制空间分块；\n"
                                                    "不连则按默认顺序执行（显存不足时仍自动兜底）。"}),
                "时间分块参数": (H3_TEMPORAL_PARAM, {"tooltip": "「H3 终极放大参数」的时间分块输出。不连则整条一次性重采样。\n"
                                                              "连上后按 H3 的时间帧网格切成若干段逐段重采样，"
                                                              "显存峰值只与单段长度有关（长片必备）。\n"
                                                              "与「空间分块参数」完全独立：可只连一个，也可两个都连"
                                                              "（先切时间、每段内再切空间）。\n"
                                                              "段与段之间靠「上一段的真实输出锁进下一段开头」接力，"
                                                              "那段只读不重画，所以内容不会漂移、接缝不会重影。"}),
                "音频重绘强度": ("FLOAT", {
                    "default": 0.0, "min": 0.0, "max": 1.0, "step": 0.05,
                    "tooltip": "控制本轮放大重绘对音频的重绘程度：0.0 = 完全透传一采原音（保护原声与口型）；"
                               "1.0 = 完全采纳重绘后的音频；0~1 之间按比例与原音融合（如 0.5）。",
                }),
                "潜空间锐化": ("FLOAT", {
                    "default": 0.0, "min": 0.0, "max": 0.5, "step": 0.02,
                    "tooltip": "放大后的保范数 3D 潜空间锐化（0.0 = 关闭，推荐 0.06~0.15），"
                               "只提升细节清晰度、不漂移画面亮度与色彩。",
                }),
            },
            "hidden": {"prompt": "PROMPT", "unique_id": "UNIQUE_ID"},
        }

    RETURN_TYPES = ("LATENT",)
    RETURN_NAMES = ("潜空间",)
    FUNCTION = "enhance"
    CATEGORY = "👨‍🏫班长/MiniMax H3"

    def enhance(self, 潜空间, 条件, 模型, sigmas=None, 随机种子=0, 采样器="euler",
                调度器="simple", 步数=1, 去噪强度=0.2,
                放大参数=None, 空间分块参数=None, 时间分块参数=None,
                音频重绘强度=0.0, 潜空间锐化=0.0, 跨段接力="自动（推荐）", prompt=None, unique_id=None):
        samples = 潜空间["samples"]
        if not is_h3_av_latent(samples):
            raise ValueError("期望 MiniMax H3 AV 潜变量（嵌套 视频+音频）")
        video, audio = samples.tensors[0], samples.tensors[1]
        if video.shape[0] != 1:
            raise ValueError("仅支持 Batch 1")

        # 提前直通判断：条件未升级且确定不放大时，在读跨段档案前直接返回，零额外开销。
        _will_not_upscale = (
            放大参数 is None
            or (放大参数.get("mode_code", "scale") == "scale"
                and float(放大参数.get("scale", 1.0)) <= 1.0)
        )
        if not _hd_upgraded(潜空间) and _will_not_upscale:
            print("[H3终极放大] 条件未升级（与一采逐字相同）且画布尺寸未变 —— "
                  "提前跳过重采样，潜空间原样输出")
            return (潜空间,)

        noise = Noise_RandomNoise(int(随机种子))
        if 采样器 == "dmad_renoise":
            from ..core.h3_temporal_core import build_dmad_renoise_sampler
            sampler = build_dmad_renoise_sampler(s_noise=1.0)
        else:
            sampler = comfy.samplers.sampler_object(采样器)
        if sigmas is None:
            sigmas = _build_sigmas(模型, 调度器, 步数, 去噪强度)
        # 上游局部掩码（人脸修复台的 noise_mask）：只取视频那一路，放大后再对齐尺寸。
        # 没有就一路保持 None —— 老工作流行为逐字不变（不写掩码 = 全重绘）。
        # 注意：一采续接透传下来的纯时间头锁掩码不能带进二采/三采，否则缺上段档时会把
        # 2D 放大后的模糊头锁死不重绘，必须在此剥离（人脸修复空间掩码不受影响）。
        prev_video_mask = (潜空间.get("noise_mask") if isinstance(潜空间, dict) else None)
        if getattr(prev_video_mask, "is_nested", False):
            prev_video_mask = prev_video_mask.unbind()[0]
        if _is_cont_temporal_only_mask(潜空间, prev_video_mask):
            prev_video_mask = None
            print("[H3跨段接力] 已剥离一采承接纯时间掩码（避免二采/三采锁死 2D 放大模糊头），"
                  "交由本阶段同分辨率跨段接力或正常重绘处理")

        # 0. 跨段二采/三采接力解析（方案1 + 方案2，始终保持默认自动开启，不在节点界面暴露）
        跨段接力 = "自动（推荐）"
        relay_info = _resolve_cross_seg_relay(prompt, unique_id, 跨段接力)
        relay_in_stage = (relay_info.get("in_stage") if relay_info else None) or "s1"
        relay_out_stage = (relay_info.get("out_stage") if relay_info else None) or "s2"
        relay_stage_cn = "三采" if relay_out_stage == "s3" else "二采"
        relay_lock_steps = 0
        relay_feather_steps = 0
        relay_s2_tail = None

        # 0.5 傻瓜式潜空间闭环去拖影（由「H3 终极放大参数 -> 去拖影」触发；
        #     只在首次进入阶段执行，通过 _bz_desmeared 标记避免三采重复跑）
        desmeared_flag = bool(潜空间.get("_bz_desmeared", False)) if isinstance(潜空间, dict) else False
        desmear_mode = (放大参数.get("desmear_mode", "关闭") if isinstance(放大参数, dict) else "关闭")
        desmear_model = (放大参数.get("desmear_model", "") if isinstance(放大参数, dict) else "")
        if desmear_mode and desmear_mode != "关闭":
            if desmeared_flag:
                print("[H3去拖影] 上游阶段已完成去拖影，本阶段自动跳过（避免重复计算）。")
            else:
                from ..core.h3_temporal_core import run_latent_closed_loop_desmear
                video, did_desmear, _ = run_latent_closed_loop_desmear(
                    模型, 条件, video, audio, mode=desmear_mode, seed=noise.seed,
                    model_selection=desmear_model,
                )
                if did_desmear:
                    desmeared_flag = True

        # 1. 内置放大（方案1A：续接段从上一段输入阶段取末尾垫头进 3D 放大，消除时间卷积边界效应）
        # 仅在显存极度紧张时才把放大结果暂放 CPU；显存充裕时全程留 GPU，消除无意义 CPU 往返。
        keep_video_cpu = False
        if 时间分块参数 is not None:
            _tdev = comfy.model_management.get_torch_device()
            if getattr(_tdev, "type", "") == "cuda":
                try:
                    _free_v, _ = torch.cuda.mem_get_info(_tdev)
                    _scale_est = float(放大参数.get("scale", 1.0)) if 放大参数 is not None else 1.0
                    _est_lat_bytes = int(video.numel() * video.element_size() * (_scale_est ** 2))
                    keep_video_cpu = (_free_v < _est_lat_bytes * 4 + 2 * 1024 ** 3)
                except Exception:
                    keep_video_cpu = False
        h0, w0 = video.shape[3], video.shape[4]
        if 放大参数 is not None:
            pad_t = 0
            video_for_up = video
            prev_in_path = (relay_info.get("prev_in_path") or relay_info.get("prev_s1_path")) if relay_info else ""
            if relay_info and prev_in_path:
                prev_s1_v = _load_latent_video_cpu(prev_in_path)
                if prev_s1_v is not None and tuple(prev_s1_v.shape[:2]) == tuple(video.shape[:2]) \
                        and tuple(prev_s1_v.shape[3:]) == tuple(video.shape[3:]):
                    from .banzhang_h3_pin import _steps_covering
                    # 从 prev_s1_v 尾部倒扣与本段重叠的步数，必须按 from_tail=True 换算
                    ov_steps, _ = _steps_covering(
                        relay_info["trim_frames"], int(prev_s1_v.shape[2]), from_tail=True)
                    avail_before = int(prev_s1_v.shape[2]) - int(ov_steps)
                    if avail_before > 0:
                        pad_t = min(6, avail_before)
                        cat_dev = torch.device("cpu") if keep_video_cpu else video.device
                        pad_head = prev_s1_v[:, :, avail_before - pad_t:avail_before].to(
                            device=cat_dev, dtype=video.dtype)
                        video_for_up = torch.cat([pad_head, video.to(device=cat_dev)], dim=2)
                        del pad_head
                        print(f"[H3跨段接力] 方案1A 3D放大垫头：取上段 {relay_info['prev_cid']} {relay_in_stage} "
                              f"前序 {pad_t} 步防卷积边界偏移")
                del prev_s1_v
            video = _run_upscale(
                video_for_up, 放大参数,
                out_device=(torch.device("cpu") if keep_video_cpu else None))
            if pad_t > 0:
                video = video[:, :, pad_t:].contiguous()
            del video_for_up
        elif keep_video_cpu and video.device.type != "cpu":
            video = video.detach().to("cpu")

        if float(潜空间锐化 or 0.0) > 1e-6:
            from ..core.h3_temporal_core import latent_norm_preserving_unsharp
            video = latent_norm_preserving_unsharp(video, float(潜空间锐化))
            print(f"[H3终极放大] 已应用保范数潜空间锐化（强度={float(潜空间锐化):.2f}）")

        B, C, T, H, W = video.shape
        upscaled = (H, W) != (h0, w0)

        # 去噪强度=0（或空 sigmas）：跳过重采样，直接输出放大后的潜空间（不除零崩溃）
        if sigmas is None or sigmas.numel() <= 1:
            print("[H3终极放大] 去噪强度为 0（或 sigmas 为空）—— 跳过重采样，直接输出当前潜空间")
            out_dev = comfy.model_management.intermediate_device()
            latent_skip = {"samples": comfy.nested_tensor.NestedTensor(
                (video.to(device=out_dev), audio.to(device=out_dev)))}
            # Bug 1 修复：仅放大不去噪提前返回时同步透传 _bz_desmeared，防止三采重复去拖影
            if desmeared_flag:
                latent_skip["_bz_desmeared"] = True
            if prev_video_mask is not None:
                pm_fit = _fit_prev_mask(prev_video_mask, video)
                latent_skip["noise_mask"] = comfy.nested_tensor.NestedTensor(
                    (pm_fit.to(device=out_dev, dtype=video.dtype),
                     torch.zeros_like(audio[:, :1].to(device=out_dev))))
            return (latent_skip,)

        # 1.1 方案1B：读上一段同阶段（s2 或 s3）潜空间末尾替换本段头部，并叠加硬锁+软过渡掩码
        prev_out_path = (relay_info.get("prev_out_path") or relay_info.get("prev_s2_path")) if relay_info else ""
        if relay_info and prev_out_path:
            prev_s2_v = _load_latent_video_cpu(prev_out_path)
            if prev_s2_v is not None:
                if (int(prev_s2_v.shape[1]), int(prev_s2_v.shape[3]), int(prev_s2_v.shape[4])) == (C, H, W):
                    from .banzhang_h3_pin import _steps_covering
                    lock_s, _ = _steps_covering(relay_info["trim_frames"], T, from_tail=False)
                    lock_s = min(int(lock_s), int(prev_s2_v.shape[2]), max(0, T - 2))
                    if lock_s >= 2:
                        relay_lock_steps = lock_s
                        relay_feather_steps = min(2, max(0, lock_s - 2))
                        relay_s2_tail = prev_s2_v[:, :, -lock_s:].clone()
                        video = video.clone()
                        video[:, :, :lock_s] = relay_s2_tail.to(device=video.device, dtype=video.dtype)
                        relay_mask = _build_relay_soft_mask(T, lock_s, relay_feather_steps, video.device)
                        prev_video_mask = _merge_masks(prev_video_mask, relay_mask)
                        print(f"[H3跨段接力] 方案1B 锁头接力：承接上段 {relay_info['prev_cid']} {relay_stage_cn}({relay_out_stage})末 "
                              f"{lock_s} 步（对应 {relay_info['trim_frames']} 帧｜硬锁 {lock_s - relay_feather_steps} 步"
                              f" + 软羽化 {relay_feather_steps} 步）")
                else:
                    print(f"[H3跨段接力] ⚠ 上段 {relay_info['prev_cid']} {relay_stage_cn}({relay_out_stage})网格 "
                          f"{tuple(prev_s2_v.shape[3:])} 与本段放大后 {(H, W)} 不一致，已安全跳过锁头")
            del prev_s2_v

        # 1.2 「条件未升级」只说明导演台那份重采样条件与一采逐字相同（面板倍数 ≤ 1、
        # 无参考素材、首尾帧模式），它描述的是**条件**，不是**这次要不要干活**。
        # 画布一旦被放大，重采样就是必经步骤——哪怕条件没重建，也得在新尺寸上
        # 跑一遍，否则放大白做、输出尺寸退回一采。
        # 故只有「条件未升级」且「画布确实没变大」时才真的等于白跑，才直通。
        if not _hd_upgraded(潜空间) and not upscaled:
            print("[H3终极放大] 条件未升级（与一采逐字相同）且画布尺寸未变 —— "
                  "跳过本次重采样，潜空间原样输出")
            return (潜空间,)
        if not _hd_upgraded(潜空间):
            print(f"[H3终极放大] 条件未升级（导演台那份重采样条件与一采逐字相同："
                  f"面板倍数 ≤ 1 / 无参考素材 / 首尾帧模式），但画布已从 "
                  f"{w0}x{h0} 放大到 {W}x{H} —— 照常重采样。注意：参考素材没有按"
                  f"新画布重建，主体一致性可能偏弱；如需一致，把导演台"
                  f"「放大重绘倍数」调成与本节点「放大倍数」相同。")

        # 1.5 预显影（2026-11-08 已移除）：曾经在放大后、分块重绘前做一次整幅低强度
        # 采样打磨插值底图。参数节点的「预显影步数 / 预显影强度」控件已删，触发条件
        # 不再可达，执行分支一并删除。此处不再有任何采样，video 直接进分块规划。

        # 2. 分块规划：时间分块（外层，可选）与空间分块（内层，可选）彼此独立。
        #    两者都连时先切时间、每段内再切空间；只连一个就只切那一维。
        #    放大先用自身的时间感受野处理整条，再划分重绘窗口，避免在窗口边缘重复填充。
        # Bug 3 修复：统一以实际 sigmas[0] 为有效去噪强度真相源，避免外接/自定义 Sigma 时误读界面残留去噪值
        effective_denoise = (
            float(sigmas[0].item())
            if (sigmas is not None and sigmas.numel() > 0)
            else float(去噪强度)
        )
        temporal_windows = None
        if 时间分块参数 is not None:
            temporal_windows, _ov = _h3_temporal_windows(
                T, 时间分块参数.get("chunk_frames", 73),
                时间分块参数.get("overlap_frames", 22))
            if len(temporal_windows) <= 1:
                print("[H3时间] 全片短于一个时间块 —— 不切时间块，整条一次性采样")
                temporal_windows = None
        elif effective_denoise < 0.99:
            # 未连时间分块参数时，自动检测整幅激活是否超显存，超限则优先切时间块（无画面接缝）
            temporal_windows = _auto_temporal_windows_for_vram(
                T, H, W, comfy.model_management.get_torch_device())
        chunk_t = (temporal_windows[0][1] - temporal_windows[0][0]) if temporal_windows else T
        if temporal_windows:
            print(f"[H3时间] {len(temporal_windows)} 个时间块 × 每块 {chunk_t} latent 步"
                  f"（总 {T} 步）；块间靠上一段真实输出锁定接力")
            if effective_denoise >= 0.99:
                print("[H3时间] ⚠ 去噪强度=1.00（一采 / 从零生成）时不建议用时间分块：\n"
                      "        每段的核心区都是从噪声重新生成，而块内时间相位都从片头算起，\n"
                      "        模型容易每段都生成相似的「开头运动」→ 画面按块循环（像 GIF 循环）。\n"
                      "        长片一采请改用导演台的「潜空间续写」（专为段间衔接设计）；\n"
                      "        或把「每块帧数」加到超过总帧数（= 退化成不切时间块）。")

        # 空间分块（长边单轴，对齐第三方；「空间分块参数」为两用口，接其它输出时走顺序等待）
        n_tiles, tile_overlap = 1, 8
        if 空间分块参数 is not None and _is_spatial_param(空间分块参数):
            sp = 空间分块参数
            tile_px = sp.get("tw", sp.get("th", 40))
            long_edge = max(H, W)
            # 预设给出的块数作下限（不再硬顶 8：显存兜底可能需要切更多）
            n_tiles = max(2, int(round(long_edge / max(1, tile_px))))
            tile_overlap = max(0, min(32, int(sp.get("ol_w", sp.get("ol_h", 8)))))
            if long_edge <= sp.get("mt", 24):
                n_tiles = 1
            else:
                # 预设是静态查表（按显卡档位），不反映本次运行的实际占用。
                # 测一次真实空闲显存，不够就往上加切——小显存卡的唯一补救。
                # 时间分块时按单块长度估（显存只与同时进模型的那一段有关）。
                n_tiles = _fit_n_tiles_to_free_vram(
                    n_tiles, H, W, chunk_t, comfy.model_management.get_torch_device(),
                    model_patcher=模型, overlap=tile_overlap)
        else:
            if 空间分块参数 is not None:
                print("[H3终极放大] 「空间分块参数」口接入非空间分块输出，已走「🔗 顺序等待」路线（仅等待上游执行完成，不强制空间分块）")
            # 未连空间分块参数（或作为顺序等待口使用）时，若单段整幅激活仍超空闲显存，自动兜底切最少空间块防 CPU 换页。
            _tdev = comfy.model_management.get_torch_device()
            if getattr(_tdev, "type", "") == "cuda" and max(H, W) > 24:
                try:
                    comfy.model_management.soft_empty_cache()
                    _free_sp, _ = torch.cuda.mem_get_info(_tdev)
                    _act_sp = _estimate_full_attention_bytes(H, W, chunk_t)
                    if _act_sp > max(0, _free_sp - 512 * 1024 * 1024):
                        n_tiles = _fit_n_tiles_to_free_vram(
                            2, H, W, chunk_t, _tdev, model_patcher=模型, overlap=tile_overlap)
                        print(f"[H3自动防换页] 单段激活估算 {_fmt_mem(_act_sp)} 仍超空闲显存 "
                              f"{_fmt_mem(_free_sp)}，自动叠加空间分块 {n_tiles} 块以防 CPU 换页")
                except Exception:
                    pass

        # 「一个人说话变成好几个人」的分身，根因就在这里：每一块拿到的是**完整提示词**，
        # 而它自己只是画面的一个小条带。「一个人在说话」这个语义对每块都成立，于是每块
        # 各自生成了一个人。干净上下文（边带钉底图）只在 overlap 那一圈有效，核心区仍是
        # 自由生成；去噪强度越高（越接近从噪声重来），核心区越不受底图约束，分身越明显。
        # 真正能压住的是图像锚：接了首帧参考图（keyframe）后分块会按块裁切，每块只看到
        # 自己那一段画面（见 _sample_spatial_tiled 的 has_hard_kf 分支）。
        if n_tiles > 1 and effective_denoise >= 0.99:
            print("[H3空间] ⚠ 去噪强度=1.00（一采 / 从零生成）且已开启空间分块：\n"
                  "        每块只看得见自己那一条，却都面对完整的提示词 ——\n"
                  "        「一个人在说话」会被每块各生成一遍，出来就是好几个人在说话。\n"
                  "        建议按这个顺序试：\n"
                  "        ① 先用整幅一采（本节点不连「空间分块参数」）出小图，\n"
                  "           再用本节点低去噪强度（0.1~0.2）分块放大重绘；\n"
                  "        ② 接上首帧参考图（keyframe），分块会自动按块裁切，\n"
                  "           每块只看到自己那段画面（要求与画布同网格）；\n"
                  "        ③ 显存允许时把「显存预设」往上调一档：瓦片更大 → 块更少。")

        # 在 CPU 上按形状生成噪声，不再在 GPU 上先分配整条 FP32 全零张量再生成整条 GPU 噪声
        noise_v = noise.generate_noise({"samples": torch.empty(video.shape, dtype=video.dtype, device="cpu")})
        noise_a = noise.generate_noise({"samples": torch.empty(audio.shape, dtype=audio.dtype, device="cpu")})

        # 分块开启（n_tiles>1）或模型挂有 SelfLift 补丁时先 clone：
        # 1) 避免预加载原模型后又因 clone 触发 detach 再重装一次；
        # 2) SelfLift 多级/单级渐进只适用于一采完整轨迹，放大重绘与时空分块同步采样
        #    会与 SelfLift 的 sampler_function 校验冲突，在 clone 副本上剥离，不影响一采。
        _selflift_keys = ("banzhang_selflift_progressive", "banzhang_selflift_multistage")
        _wt_sample = None
        _has_selflift = False
        if hasattr(模型, "get_wrappers"):
            from comfy.patcher_extension import WrappersMP as _WrappersMP
            _wt_sample = _WrappersMP.SAMPLER_SAMPLE
            _has_selflift = any(模型.get_wrappers(_wt_sample, _k) for _k in _selflift_keys)
        if n_tiles > 1 or _has_selflift:
            模型 = 模型.clone()
            if _has_selflift and _wt_sample is not None:
                for _k in _selflift_keys:
                    模型.remove_wrappers_with_key(_wt_sample, _k)
                print("[H3终极放大] 检测到模型挂有 SelfLift 补丁，已在放大重绘阶段自动绕过（不影响一采）")
            if n_tiles > 1:
                _install_tile_pos(模型)

        # ── 主模型加载策略：尊重 ComfyUI 动态显存与真实显存预算 ─────────────
        # 不再无条件 force_full_load=True（否则小显存/非 DynamicVRAM 下会绕过预算把
        # 十几 GB 主模型硬塞进显存，顶爆 Windows 共享显存 / 系统 RAM）。
        # DynamicVRAM 由 guider.sample 按需动态加载；普通模式仅在空闲显存充裕时预加载。
        try:
            _ms = int(模型.model_size())
            _dyn = bool(getattr(模型, "is_dynamic", lambda: False)())
            if _dyn:
                _ls = int(模型.loaded_size())
                print(f"[H3终极放大] 动态权重加载：当前驻留 {_fmt_mem(_ls)} / 全模型 {_fmt_mem(_ms)}"
                      f"（按需搬入显存，交由采样器按单窗预算调度）")
            else:
                _dev = comfy.model_management.get_torch_device()
                _free = comfy.model_management.get_free_memory(_dev) if _dev.type == "cuda" else 0
                if _free > _ms + 2 * (1024 ** 3):
                    comfy.model_management.load_models_gpu([模型])
                    _ls = int(模型.loaded_size())
                    _low = bool(getattr(getattr(模型, "model", None), "model_lowvram", False))
                    if _low:
                        print(f"[H3终极放大] ⚠ 显存吃紧：当前驻留 {_fmt_mem(_ls)} / {_fmt_mem(_ms)}"
                              f"（{_ls * 100 // max(1, _ms)}%），已启用部分换出以防爆显存。")
                    else:
                        print(f"[H3终极放大] 模型已进显存：{_fmt_mem(_ms)} ✓")
                else:
                    print(f"[H3终极放大] 空闲显存 {_fmt_mem(_free)} / 模型 {_fmt_mem(_ms)}，"
                          "跳过强制全量预加载，交由采样器按预算按需调度。")
        except Exception as exc:
            print(f"[H3终极放大] ⚠ 预加载检查跳过（{exc}），交由采样器自行加载")

        # 掩码对齐到放大后的网格：内置放大改了 H/W，原掩码尺寸不再匹配
        prev_video_mask = _fit_prev_mask(prev_video_mask, video)

        if temporal_windows is None:
            out_v, out_a = _sample_spatial_tiled(
                video, audio, 条件, 模型, noise.seed, sampler, sigmas,
                noise_v, noise_a,
                n_tiles=n_tiles, overlap=tile_overlap,
                prev_mask=prev_video_mask,
            )
        else:
            out_v, out_a = _sample_temporal_windows(
                video, audio, 条件, 模型, noise.seed, sampler, sigmas,
                noise_v, noise_a, temporal_windows,
                n_tiles=n_tiles, overlap=tile_overlap,
                prev_mask=prev_video_mask,
            )
        del noise_v, noise_a

        # 方案1B 收尾兜底：确保硬锁区与上段 s2 逐位一致，软羽化区平滑衔接
        if relay_lock_steps >= 2 and relay_s2_tail is not None:
            out_v = out_v.clone()
            hard_end = relay_lock_steps - relay_feather_steps
            tail_dev = relay_s2_tail.to(device=out_v.device, dtype=out_v.dtype)
            if hard_end > 0:
                out_v[:, :, :hard_end] = tail_dev[:, :, :hard_end]
            for j in range(relay_feather_steps):
                alpha = float(j + 1) / float(relay_feather_steps + 1)
                idx = hard_end + j
                out_v[:, :, idx] = (
                    tail_dev[:, :, idx].float() * (1.0 - alpha)
                    + out_v[:, :, idx].float() * alpha
                ).to(out_v.dtype)
            # 方案2 自适应单向微窗桥接：高起始 sigma 或用户选「锁头+桥接」时执行
            start_sigma = float(sigmas[0].item()) if sigmas is not None and len(sigmas) > 0 else float(去噪强度)
            need_bridge = (
                跨段接力 == "锁头+桥接（高去噪）"
                or (跨段接力 == "自动（推荐）" and start_sigma >= _CROSS_SEG_AUTO_BRIDGE_SIGMA)
            )
            if need_bridge:
                try:
                    out_v = _run_seam_bridge_window(
                        out_v, audio, relay_s2_tail, relay_lock_steps,
                        条件, 模型, noise.seed, sampler, 调度器,
                        n_tiles=n_tiles, tile_overlap=tile_overlap,
                    )
                except Exception as exc:
                    print(f"[H3跨段接力] ⚠ 微窗桥接跳过（保留锁头结果）：{exc}")

        # 音频重绘强度（用户可调）：0.0 = 透传原音，1.0 = 完全采纳重绘音频，(0, 1) = 按比例融合。
        audio_w = max(0.0, min(1.0, float(音频重绘强度)))
        if audio_w <= 0.0 or out_a is None or tuple(out_a.shape) != tuple(audio.shape):
            out_a = audio
            why = "用户设为 0.00（透传原音）" if audio_w <= 0.0 else "重绘音频不可用"
            print(f"[H3混] 音频透传原音（{why}）")
        else:
            has_drv, drv_reason = _detect_audio_driver(潜空间, prompt)
            if has_drv:
                print(f"[H3混] ⚠ 检测到外部音频驱动（{drv_reason}），当前音频重绘强度={audio_w:.2f}；"
                      "若出现原音色漂移或口型失配，请将「音频重绘强度」调回 0.0")
            if audio_w >= 1.0:
                print("[H3混] 音频重绘强度 1.00 → 完全采纳重绘音频")
            else:
                out_a = (
                    audio.float().to(out_a.device) * (1.0 - audio_w) + out_a.float() * audio_w
                ).to(dtype=audio.dtype)
                print(f"[H3混] 音频重绘强度 {audio_w:.2f} → 原音 {(1.0 - audio_w) * 100:.0f}% + 重绘 {audio_w * 100:.0f}% 融合")
        # 输出设备统一：遵循 ComfyUI intermediate_device（默认 CPU）惯例，
        # 避免把放大 4 倍后的整条长视频潜空间硬搬回 GPU 常驻；同时保证 out_v / out_a 同设备。
        out_dev = comfy.model_management.intermediate_device()
        out_v = out_v.to(device=out_dev)
        out_a = out_a.to(device=out_dev)
        _tail_health_check(out_v)

        # 不再粗暴调用 unload_model_and_clones(模型) 把十几 GB 的基础主模型整模踢出显存
        # （避免三采/下段反复重载导致内存抖动）；仅清缓存碎片，clone 随作用域结束由 ComfyUI 自然回收。
        comfy.model_management.soft_empty_cache()
        latent_out = {"samples": comfy.nested_tensor.NestedTensor((out_v, out_a))}
        if desmeared_flag:
            latent_out["_bz_desmeared"] = True
        if prev_video_mask is not None and relay_lock_steps == 0:
            # 掩码保留契约：上游标好的局部保留区原样带下去，音频整段保留。
            # 跨段接力自己的临时锁头掩码不往外透传，避免干扰下游。
            latent_out["noise_mask"] = comfy.nested_tensor.NestedTensor(
                (prev_video_mask.to(device=out_dev, dtype=out_v.dtype),
                 torch.zeros_like(out_a[:, :1])))
        return (latent_out,)


def _parse_custom_sigmas_str(raw_text):
    """解析自定义 Sigma 文本（支持逗号/空格/分号/换行或 JSON 数组），返回 1D float32 Tensor。
    空文本返回 None（交由自动调度）；单值 0 或仅放大返回空 Tensor 触发跳过重采样。"""
    text = str(raw_text or "").strip()
    if not text:
        return None
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1]
    tokens = [tok.strip() for tok in re.split(r"[\s,，;；、|/]+", text) if tok.strip()]
    if not tokens:
        return None
    vals = []
    for tok in tokens:
        try:
            v = float(tok)
        except ValueError as exc:
            raise ValueError(f"自定义 Sigmas 含无效数值：{tok}") from exc
        if not math.isfinite(v):
            raise ValueError(f"自定义 Sigmas 含非有限数值：{tok}")
        vals.append(max(0.0, min(1.0, v)))
    if len(vals) == 1 and vals[0] <= 0.0:
        return torch.FloatTensor([])
    if vals[-1] > 0.0:
        vals.append(0.0)
    if len(vals) < 2:
        return torch.FloatTensor([])
    for i in range(1, len(vals)):
        if vals[i] >= vals[i - 1]:
            raise ValueError(f"自定义 Sigmas 必须严格递减（第 {i} 项 {vals[i - 1]} -> {vals[i]}）")
    return torch.tensor(vals, dtype=torch.float32)


def _emit_h3up_status(unique_id, state, progress=0.0, message="", elapsed=0.0, vram_gb=None):
    """轻量推送节点执行遥测给前端白瓷双栏控制台，推送失败静默跳过不影响采样。"""
    if unique_id is None:
        return
    try:
        from server import PromptServer
        srv = getattr(PromptServer, "instance", None)
        if srv is not None:
            payload = {
                "node": str(unique_id),
                "state": str(state),
                "progress": float(progress),
                "message": str(message),
                "elapsed": float(elapsed),
            }
            if vram_gb is not None:
                payload["vram_gb"] = round(float(vram_gb), 2)
            srv.send_sync("banzhang.h3up.status", payload)
    except Exception:
        pass


class BanZhang_MMH3_UpscalePro:
    """🎬 H3 终极放大 Pro（三合一一体化节点）：
    将「自定义 Sigmas + 终极放大参数 + 终极放大主执行」融合为 4 进 1 出节点，
    复用既有底层放大/时空分块引擎，旧节点完整保留以兼容历史工作流与模板。"""

    @classmethod
    def INPUT_TYPES(cls):
        from ..core.h3_temporal_core import list_temporal_models
        _samplers = list(comfy.samplers.KSampler.SAMPLERS)
        if "dmad_renoise" not in _samplers:
            _samplers.append("dmad_renoise")
        return {
            "required": {
                "模型": ("MODEL", {"tooltip": "用于重采样每个分块/瓦片的扩散模型。"}),
                "条件": ("CONDITIONING", {"tooltip": "用于生成该潜变量的 conditioning。"}),
                "潜空间": ("LATENT", {"tooltip": "待增强的 MiniMax H3 AV 潜变量。"}),
                "放大模型": (scan_models(), {"tooltip": "latent_upscale_models 目录下的 H3 放大模型。"}),
                "放大倍数": ("FLOAT", {"default": 1.20, "min": 1.0, "max": 4.0, "step": 0.05}),
                "去拖影": (["关闭", "智能去拖影（推荐）", "强力去拖影"], {"default": "关闭"}),
                "去拖影模型": (list_temporal_models(),),
                "Sigma模式": (["自定义序列", "自动调度"], {"default": "自定义序列"}),
                "自定义Sigmas": ("STRING", {"default": "0.636, 0.318, 0.000"}),
                "采样器": (_samplers, {"default": "dmad_renoise"}),
                "调度器": (_bz_sched.schedulers(), {"default": "beta"}),
                "步数": ("INT", {"default": 2, "min": 1, "max": 10000, "step": 1}),
                "去噪强度": ("FLOAT", {"default": 0.50, "min": 0.0, "max": 1.0, "step": 0.01}),
                "随机种子": ("INT", {"default": 0, "min": 0, "max": 18446744073709551615,
                                    "control_after_generate": True}),
                "空间分块": ("BOOLEAN", {"default": True, "label_on": "开启", "label_off": "关闭"}),
                "显存预设": (list(_VRAM_PRESETS.keys()), {"default": "12 GB"}),
                "时间分块": ("BOOLEAN", {"default": True, "label_on": "开启", "label_off": "关闭"}),
                "每块帧数": ("INT", {"default": 124, "min": 5, "max": 2000, "step": 17}),
                "重叠帧数": ("INT", {"default": 22, "min": 5, "max": 1000, "step": 17}),
                "音频重绘强度": ("FLOAT", {"default": 0.0, "min": 0.0, "max": 1.0, "step": 0.05}),
                "潜空间锐化": ("FLOAT", {"default": 0.10, "min": 0.0, "max": 0.5, "step": 0.02}),
            },
            "optional": {
                "🔗 顺序等待": ("*", {"tooltip": "可选：接前一阶段最后完成的节点，强制等它跑完再执行本节点。"}),
            },
            "hidden": {"prompt": "PROMPT", "unique_id": "UNIQUE_ID"},
        }

    RETURN_TYPES = ("LATENT",)
    RETURN_NAMES = ("潜空间",)
    FUNCTION = "run"
    CATEGORY = "👨‍🏫班长/MiniMax H3"

    @classmethod
    def VALIDATE_INPUTS(cls, 放大模型=None, 去拖影模型=None):
        return BanZhang_MMH3_UpscaleParams.VALIDATE_INPUTS(放大模型=放大模型, 去拖影模型=去拖影模型)

    def run(self, 模型, 条件, 潜空间, 放大模型, 放大倍数=1.20, 去拖影="关闭", 去拖影模型="",
            Sigma模式="自定义序列", 自定义Sigmas="0.636, 0.318, 0.000",
            采样器="dmad_renoise", 调度器="beta", 步数=2, 去噪强度=0.50, 随机种子=0,
            空间分块=True, 显存预设="12 GB", 时间分块=True, 每块帧数=124, 重叠帧数=22,
            音频重绘强度=0.0, 潜空间锐化=0.10, prompt=None, unique_id=None, **kwargs):
        import time as _time
        _ = kwargs.get("🔗 顺序等待")
        t0 = _time.perf_counter()

        def _vram_now():
            try:
                dev = comfy.model_management.get_torch_device()
                if getattr(dev, "type", "") == "cuda":
                    return torch.cuda.memory_allocated(dev) / (1024 ** 3)
            except Exception:
                pass
            return None

        _emit_h3up_status(unique_id, "running", 0.15,
                          f"准备 {float(放大倍数):.2f}× 放大与分块规划...", 0.0, _vram_now())
        try:
            params_builder = BanZhang_MMH3_UpscaleParams()
            up_param, sp_param, tm_param = params_builder.build(
                放大模型=放大模型,
                放大倍数=放大倍数,
                显存预设=显存预设,
                每块帧数=每块帧数,
                重叠帧数=重叠帧数,
                去拖影=去拖影,
                去拖影模型=去拖影模型,
            )
            eff_sigmas = _parse_custom_sigmas_str(自定义Sigmas) if Sigma模式 == "自定义序列" else None
            _emit_h3up_status(unique_id, "running", 0.45,
                              f"执行放大与 {采样器} 重绘...", _time.perf_counter() - t0, _vram_now())
            runner = BanZhang_MMH3_Upscale()
            res = runner.enhance(
                潜空间=潜空间,
                条件=条件,
                模型=模型,
                sigmas=eff_sigmas,
                随机种子=随机种子,
                采样器=采样器,
                调度器=调度器,
                步数=步数,
                去噪强度=去噪强度,
                放大参数=up_param,
                空间分块参数=(sp_param if 空间分块 else None),
                时间分块参数=(tm_param if 时间分块 else None),
                音频重绘强度=音频重绘强度,
                潜空间锐化=潜空间锐化,
                prompt=prompt,
                unique_id=unique_id,
            )
            _emit_h3up_status(unique_id, "success", 1.0,
                              f"已完成 {float(放大倍数):.2f}× 终极放大", _time.perf_counter() - t0, _vram_now())
            return res
        except Exception as exc:
            _emit_h3up_status(unique_id, "error", 0.25,
                              f"运行失败：{exc}", _time.perf_counter() - t0, _vram_now())
            raise


NODE_CLASS_MAPPINGS = {
    "BanZhang_MMH3_UpscaleParams": BanZhang_MMH3_UpscaleParams,
    "BanZhang_MMH3_Upscale": BanZhang_MMH3_Upscale,
    "BanZhang_MMH3_UpscalePro": BanZhang_MMH3_UpscalePro,
}
NODE_DISPLAY_NAME_MAPPINGS = {
    "BanZhang_MMH3_UpscaleParams": "🎬 H3 终极放大参数",
    "BanZhang_MMH3_Upscale": "🎬 H3 终极放大",
    "BanZhang_MMH3_UpscalePro": "🎬 H3 终极放大 Pro",
}
