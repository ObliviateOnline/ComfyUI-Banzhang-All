"""👨‍🏫 班长 RelayVSR 大小模型接力视频超分（3 节点，自包含）。

算法层在 _relayvsr/，移植自 bbaudio-2025/Comfyui-Relay-VSR（Apache-2.0），
原始算法来自 kopperx/RelayVSR 与 ModelTC/LightX2V（均 Apache-2.0）。
本文件只做节点装配、中文界面、权重目录注册与模型缓存，不含算法。
"""

import os
import time
import weakref
from pathlib import Path

import numpy as np
import comfy.model_management as mm
import comfy.utils
import folder_paths
import torch
# VIDEO 对象 API 只有较新的 ComfyUI 才有。这里必须软导入：缺它时整组节点仍要注册，
# 否则 __init__.py 会把 RelayVSR 三节点静默置空，前端只显示「节点未注册」。
try:
    from comfy_api.latest import VideoFromFile, io, ui
except Exception as _视频API异常:  # noqa: BLE001 - 兼容旧版 ComfyUI
    VideoFromFile, io, ui = None, None, None
    _视频API原因 = str(_视频API异常)
else:
    _视频API原因 = None


def _需要视频对象API():
    """导入期不拦、执行期才拦：缺 VIDEO API 时给出可操作的中文提示。"""
    if VideoFromFile is None:
        raise RuntimeError(
            "当前 ComfyUI 缺少 comfy_api.latest 的 VideoFromFile / io / ui，"
            "无法输出 VIDEO 对象。请升级 ComfyUI 到带 VIDEO 端口的版本"
            f"（导入错误：{_视频API原因}）。"
        )

from .._relayvsr.checkpoints import inspect_bundle
from .._relayvsr.runtime import RelayVSREngine
from .._relayvsr.streaming import (
    CODECS,
    iter_upscaled_chunks,
    open_image_source,
    open_video_source,
    reference_count,
    stream_upscale,
    upscale_chunk,
)
from .._relayvsr.tiling import axis_alphas, axis_tiles

_模型类型 = "RELAYVSR_MODEL"
_权重目录名 = "relayvsr"
_占位 = "（未找到 RelayVSR 权重）"
_类别 = "👨‍🏫班长/RelayVSR"

# 按本包所在位置算一个兜底根目录，不依赖 ComfyUI 启动时 models_dir 的最终状态。
_包内权重目录 = str(Path(__file__).resolve().parents[3] / "models" / _权重目录名)
folder_paths.add_model_folder_path(_权重目录名, os.path.join(folder_paths.models_dir, _权重目录名))

# 下拉列表是已保存工作流的稳定契约：safetensors 读取可能被瞬时的文件占用打断，
# 一次扫空不能让整个下拉塌成占位符、把整张图的校验打断。成功扫描会刷新这份缓存。
_权重包缓存 = {}
# INPUT_TYPES 只是声明界面，不该每次重开权重文件。目录指纹只 stat（文件名+大小+修改时间）、
# 不读内容，比开 safetensors 便宜几个数量级；指纹没变就复用上次扫描结果。
_上次指纹 = None
_上次列表 = None


def _候选权重根目录():
    roots = list(folder_paths.get_folder_paths(_权重目录名))
    for candidate in (_包内权重目录, os.path.join(folder_paths.models_dir, _权重目录名)):
        if candidate not in roots:
            roots.append(candidate)
    return roots


def _是量化包(info):
    """查权重内部有没有 comfy_quant 标记，不靠目录名。"""
    from safetensors import safe_open

    with safe_open(str(info.wan_path), framework="pt", device="cpu") as handle:
        return any(key.endswith(".comfy_quant") for key in handle.keys())


def _目录指纹():
    """只看文件名/大小/修改时间，不读内容。扫描只看根目录与一层子目录，这里取同一范围。"""
    条目 = []
    for root_str in _候选权重根目录():
        root = Path(root_str)
        if not root.is_dir():
            continue
        for path in [*sorted(root.glob("*.safetensors")), *sorted(root.glob("*/*.safetensors"))]:
            try:
                状态 = path.stat()
            except OSError:
                continue
            条目.append((str(path), 状态.st_size, 状态.st_mtime_ns))
    return tuple(条目)


def _扫描权重包():
    """按目录找配对的 wan / flash，倍数读 safetensors 内部标记，不靠文件名。"""
    found, checked, quantized = {}, [], {}
    for root_str in _候选权重根目录():
        root = Path(root_str)
        if not root.is_dir():
            checked.append(f"{root}（不存在）")
            continue
        checked.append(str(root))
        try:
            dirs = sorted((p for p in root.iterdir() if p.is_dir()), key=lambda p: p.name)
        except OSError:
            dirs = []
        for candidate in [root, *dirs]:
            # 权重正被复制/杀毒占用时读不到就跳过这一包。异常绝不能冒出去：本函数在
            # import 和 INPUT_TYPES 里都会跑，抛错会让 3 个节点整个从列表里消失。
            # found 与 quantized 必须同进同出，否则下面排序取 quantized 会 KeyError。
            try:
                info = inspect_bundle(candidate)
                if info is None:
                    continue
                是量化 = _是量化包(info)
            except Exception:
                continue
            label = candidate.name if candidate != root else root.name
            key = f"{label}（{info.scale}倍）"
            found[key] = info
            quantized[key] = 是量化
    if found:
        # 下拉第一项就是默认值，量化包画质有损失，必须排在原版权重后面。
        顺序 = dict(sorted(found.items(), key=lambda item: (quantized[item[0]], item[0])))
        _权重包缓存.clear()
        _权重包缓存.update(顺序)
        return 顺序
    if _权重包缓存:
        print(f"⚠️ [班长 RelayVSR] 本次没扫到权重（检查过：{'；'.join(checked)}），"
              f"沿用上次成功的列表，已保存的工作流不受影响。")
    else:
        print(f"⚠️ [班长 RelayVSR] 没找到权重包，检查过：{'；'.join(checked)}。"
              f"请确认目录下有配对的 wan/flash .safetensors。")
    return {}


def _权重列表():
    """下拉与执行共用入口。扫空时沿用上次成功列表但不记账，下次仍会重试（占用是瞬时的）。"""
    global _上次指纹, _上次列表
    指纹 = _目录指纹()
    if _上次列表 is not None and 指纹 == _上次指纹:
        return _上次列表
    结果 = _扫描权重包()
    if 结果:
        _上次指纹, _上次列表 = 指纹, 结果
        return 结果
    return dict(_权重包缓存)


# 启动时先扫一次给缓存播种；真扫不到时，上面那行日志会直接指出检查过哪些路径。
_权重列表()


def _权重签名(info):
    """缓存认文件真值：原地覆盖权重（重新量化 / 换回原版）后必须认出是新权重。"""
    return tuple((path.stat().st_size, path.stat().st_mtime_ns)
                 for path in (info.wan_path, info.flash_path))


def _取权重信息(权重包):
    info = _权重列表().get(权重包)
    if info is not None and not (info.wan_path.is_file() and info.flash_path.is_file()):
        info = None
    if info is None:
        raise ValueError(
            f"未找到 RelayVSR 权重。请把 wan / flash 两个 .safetensors 放进 "
            f"{os.path.join(folder_paths.models_dir, _权重目录名)} 下的子目录（例如 RelayVSR_X4）。"
        )
    return info


def _校验倍率(模型, 倍率):
    if 模型.scale == 2 and 倍率 != 2:
        raise ValueError("选中的是 2 倍权重，只能输出 2 倍；要 4 倍请在「权重包」里选带 4 倍的那一项。")


def _取视频对象(视频):
    # 包内 FlashVSR 等节点输出的是路径字符串，ComfyUI「加载视频」输出的是 VideoFromFile，两种都要能接。
    if hasattr(视频, "get_stream_source"):
        return 视频
    _需要视频对象API()
    return VideoFromFile(str(视频))


def _图像转帧(图像):
    """IMAGE (B,H,W,3) 浮点 0~1 → 逐帧 uint8 (3,H,W)，与解码器交出的帧同格式。"""
    return [f.mul(255).round().clamp(0, 255).to(torch.uint8).cpu() for f in 图像.movedim(-1, 1)]


def _打开帧源(视频, 图像, 帧率, 编码器):
    """两个入口只能二选一：视频带音轨且帧率取文件本身，图像按时间块惰性读取（兼容 Tensor 与 H3帧流）。"""
    if 视频 is not None:
        return open_video_source(_取视频对象(视频), 编码器)
    if 图像 is not None:
        return open_image_source(图像, 帧率)
    raise ValueError("RelayVSR：「视频」和「图像」至少接一个——整段视频接「视频」，帧序列接「图像」。")


# 支持按帧流消费的下游视频合并节点：遇到它们时「图像超分」自动吐惰性帧流，
# 彻底省掉整段 40GB float32 RAM，用户无需改工作流或拨开关。
_流式下游类型 = frozenset({"VHS_VideoCombine", "banzhangVideoCombine"})


def _下游支持帧流(prompt, node_id):
    """仅当本节点有下游且全部直接下游都支持流式迭代/帧包协议时返回 True。"""
    if not prompt or node_id is None:
        return False
    me = str(node_id)
    found = False
    try:
        for nid, node in prompt.items():
            if str(nid) == me or not isinstance(node, dict):
                continue
            for v in (node.get("inputs") or {}).values():
                if isinstance(v, list) and len(v) == 2 and str(v[0]) == me and v[1] == 0:
                    found = True
                    if node.get("class_type") not in _流式下游类型:
                        return False
    except Exception:
        return False
    return found


def _探知帧源尺寸(图像):
    """返回 (总帧数, 源高, 源宽)，兼容标准 IMAGE Tensor 与 H3帧流。"""
    if hasattr(图像, "批次"):
        st = 图像.解() if hasattr(图像, "解") else 图像
        return int(getattr(st, "帧数", 0)), int(getattr(st, "高", 0)), int(getattr(st, "宽", 0))
    if isinstance(图像, torch.Tensor) and 图像.ndim >= 3:
        if 图像.ndim == 4:
            return int(图像.shape[0]), int(图像.shape[1]), int(图像.shape[2])
        return 1, int(图像.shape[0]), int(图像.shape[1])
    total = len(图像)
    if total <= 0:
        return 0, 0, 0
    first = 图像[0]
    if hasattr(first, "shape") and len(first.shape) == 3:
        return total, int(first.shape[0]), int(first.shape[1])
    return total, 0, 0


class RelayVSRFrameStream:
    """惰性流式超分帧对象：同时兼容 VHS_VideoCombine 与班长「🎥 视频合并」。

    - 对接 VHS_VideoCombine：实现 __len__ / __getitem__(0) / __iter__，边按时间块超分边
      逐帧产出单帧 float32 Tensor，用完即弃，彻底消除整段 40GB float32 RAM 与 SWAP 抖动。
    - 对接班长「🎥 视频合并」：实现 解() / 批次(batch) / pull_all() 鸭子类型协议，
      直接吐 uint8 帧批给 ffmpeg 管道，连单帧 float32 转换也省掉。
    """

    def __init__(self, 模型, 图像, 放大倍率, 时间块帧数, 空间块数, 总帧数, 源高, 源宽):
        self._model = 模型
        self._source = 图像
        self._scale = int(放大倍率)
        self._chunk_len = int(时间块帧数)
        self._grid = int(空间块数)
        self.帧数 = int(总帧数)
        self.高 = int(源高) * self._scale
        self.宽 = int(源宽) * self._scale
        self._gen = None
        self._prefetched = []
        self._first_u8 = None

    def __len__(self):
        return self.帧数

    def _ensure_gen(self):
        if self._gen is None:
            if self._source is None:
                raise RuntimeError("RelayVSR 帧流已消费完毕，不能重复迭代；请重新运行节点。")
            engine = self._model.取引擎()
            reader = open_image_source(self._source, 24.0)
            self._gen = iter_upscaled_chunks(
                engine, reader, self._scale, self._chunk_len, _固定种子,
                _固定时间重叠, self._grid, self._grid, _固定空间重叠,
                mm.throw_exception_if_processing_interrupted,
                show_progress=True,
            )

    def _iter_u8_frames(self):
        try:
            self._ensure_gen()
            if self._prefetched:
                buf = self._prefetched
                self._prefetched = []
                for idx in range(len(buf)):
                    frame = buf[idx]
                    buf[idx] = None
                    yield frame
            for ready, _ in self._gen:
                for idx in range(len(ready)):
                    frame = ready[idx]
                    ready[idx] = None
                    yield frame
        finally:
            if self._gen is not None:
                self._gen.close()
                self._gen = None
            self._prefetched = []
            self._source = None

    def __getitem__(self, idx):
        if idx == 0:
            if self._first_u8 is None:
                self._ensure_gen()
                for ready, _ in self._gen:
                    if ready:
                        self._prefetched = ready
                        self._first_u8 = ready[0]
                        break
                if self._first_u8 is None:
                    raise IndexError("RelayVSR 帧流为空")
            return torch.from_numpy(self._first_u8).float().div_(255.0)
        return self.pull_all()[idx]

    def __iter__(self):
        for frame_u8 in self._iter_u8_frames():
            yield torch.from_numpy(frame_u8).float().div_(255.0)

    def 解(self):
        """兼容班长「🎥 视频合并」帧流协议：保持惰性，不整段预解。"""
        return self

    def 批次(self, batch):
        """按批产出 uint8 [n, 高, 宽, 3]，直写 ffmpeg 管道。"""
        batch = max(1, int(batch))
        buf = []
        for frame_u8 in self._iter_u8_frames():
            buf.append(frame_u8)
            if len(buf) >= batch:
                yield np.stack(buf, axis=0)
                buf.clear()
        if buf:
            yield np.stack(buf, axis=0)
            buf.clear()

    def pull_all(self):
        """兜底给必须整段持有的通路（如动图 GIF/WEBP）：预分配单份 Tensor 就地写入。"""
        out = None
        written = 0
        for frame_u8 in self._iter_u8_frames():
            if out is None:
                h, w = frame_u8.shape[0], frame_u8.shape[1]
                out = torch.empty((max(self.帧数, 1), h, w, 3), dtype=torch.float32)
            if written >= out.shape[0]:
                # 兜底防帧数估计偏小
                extra = torch.empty((out.shape[0] * 2, out.shape[1], out.shape[2], 3), dtype=torch.float32)
                extra[:written].copy_(out[:written])
                out = extra
            out[written].copy_(torch.from_numpy(frame_u8)).div_(255.0)
            written += 1
        if out is None:
            return torch.empty((0, self.高, self.宽, 3), dtype=torch.float32)
        return out[:written]

    def _comfy_cache_tensors(self):
        """惰性流不持有整段像素，不占 ComfyUI 内存缓存配额。"""
        return []


def _有下游消费(prompt, node_id):
    """任何下游节点把本节点任一输出当输入。判不出来（拿不到 prompt / 找不到自己）
    一律按「有人接」返回：宁可保留原来的报错，也不能把真接错静默吞成跳过。
    与「视频合并」的 _有下游消费 同口径。"""
    if not prompt or node_id is None:
        return True
    me = str(node_id)
    try:
        for nid, node in prompt.items():
            if str(nid) == me or not isinstance(node, dict):
                continue
            for v in (node.get("inputs") or {}).values():
                if isinstance(v, list) and len(v) == 2 and str(v[0]) == me and isinstance(v[1], int):
                    return True
    except Exception:
        return True
    return False


def _解析注意力后端(启用):
    """加速开 → 把 ComfyUI 的 int8 注意力包成 SDPA 同签名；关或不可用 → None（原生 SDPA）。

    不可用只回退注意力内核，KV 仍按 int8 存（那只是存储编码，任何卡都能用），
    免得老卡一被回退就把显存翻倍。
    """
    if not 启用:
        return None
    try:
        import comfy_kitchen
        from comfy.ldm.modules.attention import (
            COMFY_KITCHEN_INT8_ATTENTION_IS_AVAILABLE,
            get_attention_function,
        )

        if not (COMFY_KITCHEN_INT8_ATTENTION_IS_AVAILABLE
                and comfy_kitchen.int8_attention_is_available(mm.get_torch_device())):
            raise RuntimeError("当前设备没有可用的 int8 注意力内核")
        fn = get_attention_function("comfy_kitchen_int8")
        if fn is None:
            raise RuntimeError("未注册 int8 注意力函数")
    except Exception as error:
        print(f"⚠️ [班长 RelayVSR] int8 注意力不可用（{error}），本次改用 pytorch 注意力"
              f"（KV 仍按 int8 存）。")
        return None

    def 调用(q, k, v, attn_mask=None, enable_gqa=False):
        return fn(q, k, v, heads=q.shape[1], mask=attn_mask,
                  skip_reshape=True, skip_output_reshape=True,
                  enable_gqa=bool(enable_gqa))

    print("✨ [班长 RelayVSR] 加速已开启：int8 注意力 + KV int8")
    return 调用


class _模型句柄:
    """加载器输出：只持权重路径，第一次超分时才把模型搬进显存。"""

    def __init__(self, info, dtype, attn_fn, kv_int8):
        self.info = info
        self.dtype = dtype
        self.scale = info.scale
        self.attn_fn = attn_fn
        self.kv_int8 = bool(kv_int8)
        self.engine = None

    def 取引擎(self):
        if self.engine is None:
            device = mm.get_torch_device()
            # 本引擎不在 ComfyUI 的模型管理器里，它不会主动给我们腾地方。装之前先按权重
            # 文件体积请它把别的模型卸下去，否则两套权重挤在一起会被 WDDM 挪到共享内存：
            # 不报错，只慢一个数量级。
            mm.free_memory(
                self.info.wan_path.stat().st_size + self.info.flash_path.stat().st_size, device
            )
            engine = RelayVSREngine(
                self.info, self.dtype, device, self.attn_fn, self.kv_int8,
            )
            engine.load()
            self.engine = engine
        return self.engine

    def 释放(self):
        if self.engine is not None:
            self.engine.free()
            self.engine = None


# 执行器输出缓存会私藏句柄：字典被净化清空后，下一轮加载器命中缓存不执行，
# 交回的旧句柄已不在字典里，取引擎() 又把显存装回来 —— 净化只清字典就永远
# 摸不到它（20261118 日志「出片后自动净化 释放 0.00 GB」的根因）。
# 弱引用登记册跟踪所有活句柄：句柄被缓存藏在哪都能释放，被 GC 时自动除名。
_活句柄 = weakref.WeakSet()


class _可释放缓存(dict):
    """清空时先释放每个引擎的显存，再断引用。

    净化器按既有约定只对模块级字典调 clear()，所以释放职责放在容器里，不在净化器加分支。
    释放范围是登记册里的全部活句柄，不只是字典内的 —— 字典外的泄漏句柄同样要收。
    """

    def clear(self):
        for handle in list(_活句柄):
            # 一个释放失败不能让其余的跟着泄漏，也不能让净化器整条链断在这里。
            try:
                handle.释放()
            except Exception as error:
                print(f"⚠️ [班长 RelayVSR] 有个模型释放失败（继续释放其余）：{error}")
        super().clear()


# 同一个字典的两个入口：类变量供节点用，模块级名供净化器按既有约定取。
_模型缓存 = _可释放缓存()


def unload_all():
    """供外部显式卸载；净化器走的是 _模型缓存.clear()。"""
    _模型缓存.clear()


class BanZhangRelayVSRLoader:
    _模型缓存 = _模型缓存

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "权重包": (list(_权重列表()) or [_占位], {
                    "tooltip": "models/relayvsr 下配对好 wan / flash 权重的目录，括号里是它的原生倍率。\n"
                               "带 _W4A8 的是量化包，体积小但画质有损失；原版权重排在最前面。\n"
                               "整套权重会常驻显存：原版约 9.6G，W4A8 约 3.1G。"
                               "显存不足不会报错，只会被系统挪到共享内存而变慢，"
                               "8~12G 显卡请直接用 W4A8 包。\n"
                               "装权重前会自动请 ComfyUI 卸掉别的模型腾显存；跑完超分要接着跑大模型时，"
                               "请先点「🧹 全能系统净化」的全卸载，把这份常驻权重收回去。",
                }),
                "精度": (["bf16（推荐）", "fp16"], {
                    "default": "bf16（推荐）",
                    "tooltip": "权重计算精度。Wan 权重原生 BF16、Flash 权重原生 FP32，都会统一转成这里选的精度。\n"
                               "Ampere 及以上（RTX 30/40/50、A100 等）：选 bf16，原生格式、数值最稳，官方默认。\n"
                               "Turing 及更早（GTX 10/16、RTX 20 系等 6G 老卡）：选 fp16，这些卡没有 bf16 硬件，"
                               "硬跑 bf16 会走软件模拟慢很多。\n"
                               "⚠ 两种都是 2 字节，换精度不省显存。实测 fp16 无 NaN、平均像素差 0.97/255。",
                }),
                "加速": ("BOOLEAN", {
                    "default": True,
                    "tooltip": "开：注意力走 ComfyUI 官方 int8 内核，KV 缓存也压成 int8。\n"
                               "1080p 3×3 实测峰值 13.0G → 10.2G、快约 1.7 倍，画质差约 1.3/255，"
                               "8~16G 显卡推荐。\n"
                               "关：全部走原生 pytorch，最稳最准，但更占显存、更慢。\n"
                               "显卡不支持 int8 时，注意力自动回退到 pytorch，KV 仍按 int8 存（不会爆显存）。",
                }),
            },
        }

    RETURN_TYPES = (_模型类型,)
    RETURN_NAMES = ("模型",)
    FUNCTION = "加载"
    CATEGORY = _类别

    def 加载(self, 权重包, 精度, 加速):
        info = _取权重信息(权重包)
        dtype = "bf16" if 精度.startswith("bf16") else "fp16"
        attn_fn = _解析注意力后端(加速)
        key = (str(info.directory), _权重签名(info), dtype, bool(加速))
        cache = type(self)._模型缓存
        if key not in cache:
            # 换权重（含原地覆盖文件）、精度或后端时先放掉旧模型，避免两套 10GB 权重同时占着显存。
            cache.clear()
            handle = _模型句柄(info, dtype, attn_fn, 加速)
            _活句柄.add(handle)
            cache[key] = handle
        return (cache[key],)


class BanZhangRelayVSR:
    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "模型": (_模型类型, {"tooltip": "接「班长 RelayVSR 模型加载」的输出"}),
                "图像": ("IMAGE", {"tooltip": "一整段连续帧，按帧顺序作为一个序列处理"}),
                "放大倍率": ([2, 4], {
                    "default": 2,
                    "tooltip": "2 倍权重只能用 2；4 倍权重可用 2 或 4",
                }),
                "时间块帧数": ("INT", {
                    "default": 16, "min": 2, "max": 64, "step": 1,
                    "tooltip": "每个时间窗口的帧数，越大窗口边界的重复计算越少。\n"
                               "显存只跟参考帧数有关：单张图 1 个 KV 槽，帧数越多槽位越多（最多 4 个），"
                               "1080p 每多一个槽约 2.8G。",
                }),
                "空间分块": (list(_空间分块), {
                    "default": "3×3（推荐，8G 卡）",
                    "tooltip": "横纵各切几块，分块顺序跑，峰值显存只按单块算——降显存最有效的一招。\n"
                               "实测（int8 后端 + KVint8）：1080p 单帧 3×3 约 1.35G。\n"
                               "16G 以上显卡可调到「2×2」或「不分块」换速度。",
                }),
            },
            "hidden": {"prompt": "PROMPT", "unique_id": "UNIQUE_ID"},
        }

    RETURN_TYPES = ("IMAGE",)
    RETURN_NAMES = ("图像",)
    FUNCTION = "超分"
    CATEGORY = _类别

    def 超分(self, 模型, 图像, 放大倍率, 时间块帧数, 空间分块, prompt=None, unique_id=None):
        _校验倍率(模型, 放大倍率)
        块数 = _空间分块[空间分块]
        总帧数, 源高, 源宽 = _探知帧源尺寸(图像)
        if 总帧数 > 1 and 源高 > 0 and 源宽 > 0 and _下游支持帧流(prompt, unique_id):
            print(
                f"🚀 [班长 RelayVSR] 检测到流式视频合并下游 → 自动启用零拷贝惰性帧流"
                f"（{总帧数} 帧 {源宽 * 放大倍率}×{源高 * 放大倍率}，省去整段 float32 内存）"
            )
            return (RelayVSRFrameStream(模型, 图像, 放大倍率, 时间块帧数, 块数, 总帧数, 源高, 源宽),)

        # 普通下游或单帧：仍按时间块 + 镜头硬切流式跑（KV 显存砍半），预分配单份 Tensor 就地写入
        # （避免 pixels + outputs + torch.stack 三份拷贝同时驻留内存）。
        engine = 模型.取引擎()
        reader = open_image_source(图像, 24.0)
        chunks = iter_upscaled_chunks(
            engine, reader, 放大倍率, 时间块帧数, _固定种子,
            _固定时间重叠, 块数, 块数, _固定空间重叠,
            mm.throw_exception_if_processing_interrupted,
            show_progress=True,
        )
        out = None
        written = 0
        try:
            for ready, _ in chunks:
                for idx in range(len(ready)):
                    pixel = ready[idx]
                    ready[idx] = None
                    if out is None:
                        h, w = pixel.shape[0], pixel.shape[1]
                        out = torch.empty((max(总帧数, 1), h, w, 3), dtype=torch.float32)
                    if written >= out.shape[0]:
                        extra = torch.empty((out.shape[0] * 2, out.shape[1], out.shape[2], 3), dtype=torch.float32)
                        extra[:written].copy_(out[:written])
                        out = extra
                    out[written].copy_(torch.from_numpy(pixel)).div_(255.0)
                    written += 1
        finally:
            chunks.close()
        if out is None:
            return (torch.empty((0, max(1, 源高 * 放大倍率), max(1, 源宽 * 放大倍率), 3), dtype=torch.float32),)
        return (out[:written],)


# 流式节点的固定项：这些参数调了收益极小，集中固定在这里，节点上不再暴露。
_固定输出宽度 = 0          # 0 = 源宽 × 放大倍率
_固定时间重叠 = 4          # stream_upscale 里会夹到「时间块帧数 - 1」
_固定空间重叠 = 64         # 64 是 wan_stride(16) 的整数倍，接缝融合够用
_固定CRF = 18.0
_编码预设 = "fast"         # 4K 下较 medium 编码快 1.6~2 倍，避免编码线程反压拖慢 GPU
_固定种子 = 0              # 只影响参考帧初始噪声；固定值保证同一视频两次输出一致

# 空间分块档位：列 = 行 = 档位。分块是唯一真正降显存的开关，合并成一个下拉。
_空间分块 = {
    "不分块（最快，吃显存）": 1,
    "2×2": 2,
    "3×3（推荐，8G 卡）": 3,
    "4×4": 4,
}


def _自动前缀():
    """按启动时间起名，两次跑不会互相覆盖。"""
    return "RelayVSR/upscaled_" + time.strftime("%Y%m%d_%H%M%S")


def _流式输入():
    return {
        "required": {
            "模型": (_模型类型, {"tooltip": "接「班长 RelayVSR 模型加载」的输出"}),
            "放大倍率": ([2, 4], {"default": 2, "tooltip": "2 倍权重只能用 2；4 倍权重可用 2 或 4"}),
            "时间块帧数": ("INT", {
                "default": 24, "min": 2, "max": 64, "step": 1,
                "tooltip": "每次处理的帧数，越大时间接缝越少、内存占用越高。\n"
                           "⚠ 不影响显存：流式每个窗口固定 2 个参考帧，块内逐帧算。"
                           "爆显存请调「空间分块」或降低输入分辨率。",
            }),
            "空间分块": (list(_空间分块), {
                "default": "3×3（推荐，8G 卡）",
                "tooltip": "横纵各切几块，分块顺序跑，峰值显存只按单块算——降显存最有效的一招。\n"
                           "实测（int8 后端 + KVint8）：1080p 3×3 单帧约 1.35G。\n"
                           "16G 以上显卡可调到「2×2」或「不分块」换速度；8G 卡跑 1080p 请保持 3×3。\n"
                           "分块越小耗时越长，但不会爆显存。",
            }),
            "编码器": (list(CODECS), {
                "default": "h264",
                "tooltip": "h264 兼容性最好；h265 同质量更小；av1 最小但最慢，输出 WebM",
            }),
            # 新控件只能追加在末尾：工作流的 widgets_values 按位置存，插中间会让旧图整排错位。
            "帧率": ("FLOAT", {
                "default": 24.0, "min": 1.0, "max": 240.0, "step": 0.01,
                "tooltip": "只在接「图像」口时生效：帧序列本身不带帧率，输出按这里填的帧率播放。\n"
                           "填错会让动作变快或变慢——源是 30fps 就填 30，29.97 就填 29.97。\n"
                           "接「视频」口时此项被忽略，帧率一律读视频文件自身。",
            }),
        },
        "optional": {
            "视频": ("VIDEO", {
                "tooltip": "接「加载视频」或本包 FlashVSR 的 VIDEO 输出。带音轨、帧率读文件自身，优先于「图像」。",
            }),
            "图像": ("IMAGE", {
                "tooltip": "接帧序列（VHS 类加载节点的图像输出）。没有音轨，输出为无声视频，帧率按上面的「帧率」控件。",
            }),
        },
        # 隐藏入口不占 widgets_values 位置（ComfyUI 注入、不当控件存），旧图不会错位。
        # 用来判「本节点是不是纯摆着」：输出节点没接线也会被执行，得自己挑掉。
        "hidden": {"prompt": "PROMPT", "unique_id": "UNIQUE_ID"},
    }


class BanZhangRelayVSRStreaming:
    @classmethod
    def INPUT_TYPES(cls):
        return _流式输入()

    RETURN_TYPES = ("VIDEO", "STRING")
    RETURN_NAMES = ("📹 视频对象", "📄 文件路径")
    FUNCTION = "流式超分"
    OUTPUT_NODE = True
    CATEGORY = _类别

    def 流式超分(self, 模型, 放大倍率, 时间块帧数, 空间分块, 编码器, 帧率,
               视频=None, 图像=None, prompt=None, unique_id=None):
        # 本节点 OUTPUT_NODE=True，ComfyUI 收执行入口只认标志不认连线：纯摆着、
        # 没接帧源的三采节点也会被送进来，「无输入」raise 会把整轮 prompt 打断，
        # 连真正要跑的一采一起停（20261112 用户报障）。
        # 20261117 方案甲：帧源为空一律跳过，不论有无下游。读档口改接会造出
        # 「接了导演台『本段二采视频』读档口、有下游、但本段尚无二采成片 → 口返回
        # None」的合法状态（读档口哲学就是缺档返回 None 不炸）；旧判定只在无下游
        # 时跳过，这种有下游缺档会硬崩整轮。有下游时响亮告警点名先跑二采（接线错误
        # 仍可查，不静默吞），无下游时维持静默跳过。
        if 视频 is None and 图像 is None:
            if _有下游消费(prompt, unique_id):
                print("⚠️ [RelayVSR 流式] 帧源为空（视频/图像都没拿到）但有下游 → 跳过本轮三采，不报错。"
                      "若「视频」接的是导演台「本段二采视频」读档口，说明本段还没有二采成片，"
                      "请先跑一轮二采出片；否则请检查帧源接线。")
            else:
                print("⏭️ [RelayVSR 流式] 未接帧源且无下游 → 跳过（不报错，不影响本轮其他节点）")
            return {"ui": {}, "result": (None, None)}
        _需要视频对象API()  # 早失败：别等跑完一整段才说版本不支持
        _校验倍率(模型, 放大倍率)
        reader = _打开帧源(视频, 图像, 帧率, 编码器)
        块数 = _空间分块[空间分块]
        out_path, file_name, subfolder = stream_upscale(
            模型.取引擎(), reader, _固定输出宽度, 放大倍率, 时间块帧数, _固定种子,
            _固定时间重叠, 块数, 块数, _固定空间重叠, 编码器, _固定CRF,
            _编码预设, _自动前缀(), mm.throw_exception_if_processing_interrupted,
        )
        preview = ui.PreviewVideo([ui.SavedResult(file_name, subfolder, io.FolderType.output)])
        # 视频口必须给对象：官方「保存视频」这类组件型下游调 get_dimensions / save_to，
        # 喂路径字符串会当场崩（同包「视频合并」已踩过并改过这个坑）。第二口仍给路径。
        return {"ui": preview.as_dict(), "result": (VideoFromFile(out_path), out_path)}


NODE_CLASS_MAPPINGS = {
    "BanZhangRelayVSRLoader": BanZhangRelayVSRLoader,
    "BanZhangRelayVSR": BanZhangRelayVSR,
    "BanZhangRelayVSRStreaming": BanZhangRelayVSRStreaming,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "BanZhangRelayVSRLoader": "👨‍🏫 班长 RelayVSR 模型加载",
    "BanZhangRelayVSR": "👨‍🏫 班长 RelayVSR 图像超分",
    "BanZhangRelayVSRStreaming": "👨‍🏫 班长 RelayVSR 视频流式超分",
}
