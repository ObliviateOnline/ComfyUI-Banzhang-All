"""Tela 三采引擎硬件自适应优化与潜空间接力策略模块。"""

import ctypes
import os

AUTO = "自动"
OPT_SMART = "智能自动"
OPT_SPEED = "速度优先"
OPT_VRAM = "显存优先"
OPT_QUALITY = "画质优先"
OPT_OFF = "关闭"

OPT_MODES = (OPT_SMART, OPT_SPEED, OPT_VRAM, OPT_QUALITY, OPT_OFF)
RELAY_LATENT = "潜空间优先（推荐）"
RELAY_VIDEO = "无损视频（4:4:4）"
RELAY_MODES = (RELAY_LATENT, RELAY_VIDEO)
CUDA_GRAPHS = (AUTO, "on", "off")
ATTN_QUANTS = (AUTO, "f16", "int8", "fp8", "fp4")
QKV_CHUNKS = (AUTO, "off", "1024", "2048", "4096")


class _MemoryStatusEx(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def detect_gpu_profile():
    """读取本机主 CUDA 显卡算力、总显存及实时空闲显存，失败安全兜底。"""
    try:
        import torch
        if not torch.cuda.is_available():
            return {"cc": 0, "vram_gb": 0.0, "vram_free_gb": 0.0,
                    "vram_total_mb": 0, "vram_free_mb": 0, "name": "cpu"}
        idx = torch.cuda.current_device()
        major, minor = torch.cuda.get_device_capability(idx)
        props = torch.cuda.get_device_properties(idx)
        total_mb = int(props.total_memory // (1024 * 1024))
        try:
            free_bytes, total_bytes = torch.cuda.mem_get_info(idx)
            free_mb = int(free_bytes // (1024 * 1024))
            if total_bytes > 0:
                total_mb = int(total_bytes // (1024 * 1024))
        except Exception:
            free_mb = total_mb
        free_mb = max(0, min(total_mb, free_mb))
        return {
            "cc": int(major) * 10 + int(minor),
            "vram_gb": round(total_mb / 1024.0, 2),
            "vram_free_gb": round(free_mb / 1024.0, 2),
            "vram_total_mb": total_mb,
            "vram_free_mb": free_mb,
            "name": str(props.name or "cuda"),
        }
    except Exception:
        return {"cc": 0, "vram_gb": 0.0, "vram_free_gb": 0.0,
                "vram_total_mb": 0, "vram_free_mb": 0, "name": "unknown"}


def detect_ram_profile():
    """读取本机系统总内存、实时可用物理内存与剩余提交额度（MiB），零外部依赖。"""
    try:
        if os.name == "nt":
            status = _MemoryStatusEx()
            status.dwLength = ctypes.sizeof(_MemoryStatusEx)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                total_mb = int(status.ullTotalPhys // (1024 * 1024))
                avail_mb = int(status.ullAvailPhys // (1024 * 1024))
                commit_mb = int(status.ullAvailPageFile // (1024 * 1024))
                eff_mb = min(avail_mb, commit_mb) if commit_mb > 0 else avail_mb
                return {
                    "ram_total_mb": total_mb,
                    "ram_avail_mb": avail_mb,
                    "ram_commit_avail_mb": commit_mb,
                    "ram_eff_avail_mb": max(0, eff_mb),
                    "ram_total_gb": round(total_mb / 1024.0, 2),
                    "ram_avail_gb": round(max(0, eff_mb) / 1024.0, 2),
                }
        elif os.path.isfile("/proc/meminfo"):
            info = {}
            with open("/proc/meminfo", "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    parts = line.split()
                    if len(parts) >= 2 and parts[0].endswith(":"):
                        info[parts[0][:-1]] = int(parts[1])
            total_mb = int(info.get("MemTotal", 0) // 1024)
            avail_mb = int(info.get("MemAvailable", info.get("MemFree", 0)) // 1024)
            return {
                "ram_total_mb": total_mb,
                "ram_avail_mb": avail_mb,
                "ram_commit_avail_mb": avail_mb,
                "ram_eff_avail_mb": max(0, avail_mb),
                "ram_total_gb": round(total_mb / 1024.0, 2),
                "ram_avail_gb": round(max(0, avail_mb) / 1024.0, 2),
            }
    except Exception:
        pass
    return {
        "ram_total_mb": 0, "ram_avail_mb": 0, "ram_commit_avail_mb": 0,
        "ram_eff_avail_mb": 0, "ram_total_gb": 0.0, "ram_avail_gb": 0.0,
    }


def _safe_attn_quant(requested, cc):
    """按显卡算力校验注意力量化档位，避免 30/40 系误发不支持的 FP8/FP4 报错。"""
    if requested == "fp4" and 0 < cc < 100:
        return ("fp8" if cc >= 89 else "int8"), True
    if requested == "fp8" and 0 < cc < 89:
        return "int8", True
    return requested, False


def _auto_vram_tier(vram_gb):
    if vram_gb <= 0:
        return None
    if vram_gb <= 8.5:
        return "6gb"
    if vram_gb <= 12.5:
        return "8gb"
    if vram_gb <= 16.5:
        return "12gb"
    return None


def _calc_smart_vram_budget_mb(total_mb, free_mb, *, conservative=False):
    """基于实时剩余显存计算安全且最大化的 MiB 预算：吃满可用空间同时保留系统防爆护栏。"""
    if total_mb <= 0:
        return None
    eff_free = min(total_mb, free_mb) if free_mb > 0 else total_mb
    if total_mb <= 8704:
        reserve = max(768, int(total_mb * 0.12))
    elif total_mb <= 16896:
        reserve = 1024
    else:
        reserve = 1280
    if conservative:
        reserve += 512
    max_cap = ((max(0, total_mb - reserve)) // 256) * 256
    budget = ((max(0, eff_free - reserve)) // 256) * 256
    budget = min(budget, max_cap) if max_cap >= 3072 else budget
    return max(3072, budget)


def _calc_smart_ram_budget_mb(total_mb, eff_avail_mb, *, conservative=False):
    """基于实时可用物理内存与提交额度计算 MiB 预算：大内存吃满缓存、小内存死守不爆。"""
    if total_mb <= 0 or eff_avail_mb <= 0:
        return None
    reserve = min(4096, max(2560, int(total_mb * 0.12)))
    if conservative:
        reserve += 1024
    budget = ((max(0, eff_avail_mb - reserve)) // 512) * 512
    return max(4096, budget)


def _normalize_gpu(profile):
    cc = int(profile.get("cc") or 0)
    vram_gb = float(profile.get("vram_gb") or 0.0)
    total_mb = int(profile.get("vram_total_mb") or round(vram_gb * 1024))
    if "vram_free_mb" in profile and profile.get("vram_free_mb") is not None:
        free_mb = int(profile["vram_free_mb"])
    elif "vram_free_gb" in profile and profile.get("vram_free_gb") is not None:
        free_mb = int(round(float(profile["vram_free_gb"]) * 1024))
    else:
        free_mb = total_mb
    if total_mb > 0:
        free_mb = max(0, min(total_mb, free_mb))
    return {
        "name": str(profile.get("name") or "unknown"),
        "cc": cc,
        "vram_total_mb": total_mb,
        "vram_free_mb": free_mb,
        "vram_gb": round(total_mb / 1024.0, 2) if total_mb else vram_gb,
        "vram_free_gb": round(free_mb / 1024.0, 2) if total_mb else vram_gb,
    }


def _normalize_ram(profile):
    total_mb = int(profile.get("ram_total_mb") or round(float(profile.get("ram_total_gb") or 0.0) * 1024))
    if "ram_eff_avail_mb" in profile and profile.get("ram_eff_avail_mb") is not None:
        eff_mb = int(profile["ram_eff_avail_mb"])
    else:
        avail_mb = int(profile.get("ram_avail_mb") or round(float(profile.get("ram_avail_gb") or 0.0) * 1024))
        commit_mb = int(profile.get("ram_commit_avail_mb") or 0)
        eff_mb = min(avail_mb, commit_mb) if (avail_mb > 0 and commit_mb > 0) else avail_mb
    eff_mb = max(0, eff_mb)
    return {
        "ram_total_mb": total_mb,
        "ram_eff_avail_mb": eff_mb,
        "ram_total_gb": round(total_mb / 1024.0, 2),
        "ram_avail_gb": round(eff_mb / 1024.0, 2),
    }


def build_optimizer_args(settings, gpu=None, ram=None, *, supports_refiner_host=True):
    """根据优化模式、用户高级覆盖与实时显卡/内存余量生成 Tela 原生 CLI 参数。"""
    opt_mode = settings.get("opt_mode", OPT_SMART)
    if opt_mode not in OPT_MODES:
        raise ValueError("Tela 优化模式选项无效。")
    relay_mode = settings.get("relay_mode", RELAY_LATENT)
    if relay_mode not in RELAY_MODES:
        raise ValueError("Tela 阶段接力方式选项无效。")
    cuda_graph_req = settings.get("cuda_graph", AUTO)
    if cuda_graph_req not in CUDA_GRAPHS:
        raise ValueError("Tela CUDA Graph 选项无效。")
    attn_quant_req = settings.get("attn_quant", AUTO)
    if attn_quant_req not in ATTN_QUANTS:
        raise ValueError("Tela 注意力量化选项无效。")
    qkv_chunk_req = settings.get("qkv_chunk", AUTO)
    if qkv_chunk_req not in QKV_CHUNKS:
        raise ValueError("Tela QKV 分片选项无效。")

    g = _normalize_gpu(gpu if isinstance(gpu, dict) else detect_gpu_profile())
    r = _normalize_ram(ram if isinstance(ram, dict) else detect_ram_profile())
    cc = g["cc"]
    vram_gb = g["vram_gb"]
    vram_free_gb = g["vram_free_gb"]
    ram_total_gb = r["ram_total_gb"]
    ram_avail_gb = r["ram_avail_gb"]
    spark_on = settings.get("spark") is True
    user_vram = settings.get("vram_budget", AUTO)

    args = []
    notes = []
    applied = {
        "opt_mode": opt_mode,
        "relay_mode": relay_mode,
        "gpu": g["name"],
        "gpu_cc": cc,
        "gpu_vram_gb": vram_gb,
        "gpu_vram_free_gb": vram_free_gb,
        "ram_total_gb": ram_total_gb,
        "ram_avail_gb": ram_avail_gb,
    }

    if opt_mode in (OPT_SMART, OPT_VRAM) and vram_gb > 0:
        hw = f"{g['name']} 余{vram_free_gb:.1f}G/{vram_gb:.1f}G"
        if ram_total_gb > 0:
            hw += f" · 内存余{ram_avail_gb:.1f}G/{ram_total_gb:.1f}G"
        notes.append(hw)

    # 1. CUDA Graph（小显存/低余量/老卡 sm_75 小显存关闭以省出录图显存，防临门 OOM）
    low_vram_tight = (0 < vram_free_gb <= 7.5) or (0 < cc <= 75 and 0 < vram_gb <= 8.5)
    if cuda_graph_req != AUTO:
        cg = cuda_graph_req
    elif opt_mode == OPT_SPEED:
        cg = "on"
    elif opt_mode == OPT_VRAM or (opt_mode == OPT_SMART and low_vram_tight):
        cg = "off"
    elif opt_mode in (OPT_SMART, OPT_QUALITY):
        cg = "auto"
    else:
        cg = None
    if cg:
        args += ["--cuda-graph", cg]
        applied["cuda_graph"] = cg
        notes.append(f"CUDA图={cg}")

    # 2. Spark 分块复用（仅开启 Spark 且为智能/速度档时启用）
    if spark_on and opt_mode in (OPT_SMART, OPT_SPEED):
        args += ["--spark-reblock-reuse", "on"]
        applied["spark_reblock_reuse"] = "on"
        notes.append("Spark分块复用")

    # 3. SwiGLU 量化
    if opt_mode == OPT_SPEED:
        args += ["--swiglu-quant", "on"]
        applied["swiglu_quant"] = "on"
        notes.append("SwiGLU量化")
    elif opt_mode == OPT_QUALITY:
        args += ["--swiglu-quant", "off"]
        applied["swiglu_quant"] = "off"

    # 4. 注意力量化（手动覆盖优先，激进档只在速度优先触发，默认智能档不做画质/架构冒险）
    attn_flag = None
    if attn_quant_req != AUTO:
        safe_q, downgraded = _safe_attn_quant(attn_quant_req, cc)
        attn_flag = "attn-dense=f16" if safe_q == "f16" else f"attn={safe_q}"
        if downgraded:
            notes.append(f"注意力量化自动降级为{safe_q}")
        else:
            notes.append(f"注意力={safe_q}")
    elif opt_mode == OPT_SPEED:
        if cc >= 89:
            attn_flag = "attn=fp8"
            notes.append("注意力=fp8")
        elif cc >= 80:
            attn_flag = "attn=int8"
            notes.append("注意力=int8")
    elif opt_mode == OPT_QUALITY:
        attn_flag = "attn-dense=f16"
        notes.append("注意力=f16")
    if attn_flag:
        args += ["--quant", attn_flag]
        applied["attn_quant"] = attn_flag

    # 5. QKV 分片（防大分辨率/长视频三采爆显存）
    if qkv_chunk_req != AUTO:
        qkv = qkv_chunk_req
    elif opt_mode in (OPT_SMART, OPT_VRAM):
        qkv = "auto"
    else:
        qkv = None
    if qkv:
        args += ["--qkv-chunk", qkv]
        applied["qkv_chunk"] = qkv
        if qkv != "off":
            notes.append(f"QKV分片={qkv}")

    # 6. 编码器/VAE 精度与预载策略（按实时剩余显存 + 实时可用内存动态决策）
    # --quant text=int4 是磁盘资产约束，不可脱离文件存在性盲发，文本编码器交由资产解析按真实文件匹配。
    if opt_mode == OPT_VRAM:
        vae_q = "int4" if (0 < vram_free_gb < 10.0) else "int8"
        args += ["--preload-codecs", "off", "--quant", f"vae-video-dec={vae_q}"]
        applied["preload_codecs"] = "off"
        applied["vae_video_dec"] = vae_q
        notes.append(f"省显存编码(不预载,vae={vae_q})")
    elif opt_mode == OPT_SMART:
        vram_tight = 0 < vram_free_gb < 10.0
        ram_tight = 0 < ram_avail_gb < 16.0
        if vram_tight or ram_tight:
            args += ["--preload-codecs", "off"]
            applied["preload_codecs"] = "off"
            if vram_tight:
                args += ["--quant", "vae-video-dec=int8"]
                applied["vae_video_dec"] = "int8"
                notes.append("省显存编码(不预载,vae=int8)")
            else:
                notes.append("省内存(不预载编解码器)")
        elif vram_free_gb >= 14.0 and ram_avail_gb >= 24.0:
            args += ["--preload-codecs", "on"]
            applied["preload_codecs"] = "on"
            notes.append("预载编解码器")
    elif opt_mode == OPT_SPEED and vram_free_gb >= 14.0 and (ram_avail_gb == 0 or ram_avail_gb >= 20.0):
        args += ["--preload-codecs", "on"]
        applied["preload_codecs"] = "on"
        notes.append("预载编解码器")
    elif opt_mode == OPT_QUALITY:
        args += ["--quant", "vae-video-dec=int8:bf16"]
        applied["vae_video_dec"] = "int8:bf16"
        notes.append("高精度BF16解码")

    # 7. 动态实时显存预算与内存预算（最大化利用剩余资源，同时守住防爆护栏）
    if opt_mode in (OPT_SMART, OPT_VRAM):
        conservative = (opt_mode == OPT_VRAM)
        if user_vram == AUTO:
            vram_mb = _calc_smart_vram_budget_mb(
                g["vram_total_mb"], g["vram_free_mb"], conservative=conservative
            )
            if vram_mb:
                val = f"{vram_mb}mb"
                args += ["--vram-budget", val]
                applied["auto_vram_budget"] = val
                notes.append(f"显存预算={val}")
            elif conservative:
                tier = _auto_vram_tier(vram_gb)
                if tier:
                    args += ["--vram-budget", tier]
                    applied["auto_vram_budget"] = tier
                    notes.append(f"显存预算={tier}")
        ram_mb = _calc_smart_ram_budget_mb(
            r["ram_total_mb"], r["ram_eff_avail_mb"], conservative=conservative
        )
        if ram_mb:
            rval = f"{ram_mb}mb"
            args += ["--ram-budget", rval]
            applied["auto_ram_budget"] = rval
            notes.append(f"内存预算={rval}")

    # 8. H3 Refiner 常驻系统内存（v0.5.25+，仅占约 1.5GB 内存即可腾出显存防爆）
    if supports_refiner_host and opt_mode in (OPT_SMART, OPT_VRAM):
        need_offload = (
            (opt_mode == OPT_SMART and 0 < vram_free_gb < 14.0 and (ram_avail_gb == 0 or ram_avail_gb >= 12.0))
            or (opt_mode == OPT_VRAM and 0 < vram_free_gb < 16.0 and (ram_avail_gb == 0 or ram_avail_gb >= 10.0))
        )
        if need_offload:
            args += ["--refiner-residency", "host"]
            applied["refiner_residency"] = "host"
            notes.append("Refiner放内存")

    summary = f"{opt_mode}（" + (" · ".join(notes) if notes else "原生默认") + "）"
    return args, applied, summary


def should_use_latent_relay(relay_mode, stage, total_stages, has_driver_audio):
    """判定当前阶段是否可安全使用 latent.safetensors 潜空间接力。

    规则：
    - 终采必须输出成片视频（mp4）。
    - 自由生成音轨（无驱动音频）的一采必须输出 s1.mp4，以保留生成的音轨供后续阶段复用。
    - 有驱动音频的所有中间阶段，以及自由生成音轨的二采→三采，均可安全潜空间接力。
    """
    if stage >= total_stages:
        return False
    if relay_mode != RELAY_LATENT:
        return False
    if stage == 1 and not has_driver_audio:
        return False
    return True
