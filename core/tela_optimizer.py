"""Tela 三采引擎硬件自适应优化与潜空间接力策略模块。"""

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


def detect_gpu_profile():
    """读取本机主 CUDA 显卡算力（如 3090 -> 86）与总显存（GiB），失败安全兜底。"""
    try:
        import torch
        if not torch.cuda.is_available():
            return {"cc": 0, "vram_gb": 0.0, "name": "cpu"}
        idx = torch.cuda.current_device()
        major, minor = torch.cuda.get_device_capability(idx)
        props = torch.cuda.get_device_properties(idx)
        total_gb = round(float(props.total_memory) / (1024 ** 3), 2)
        return {
            "cc": int(major) * 10 + int(minor),
            "vram_gb": total_gb,
            "name": str(props.name or "cuda"),
        }
    except Exception:
        return {"cc": 0, "vram_gb": 0.0, "name": "unknown"}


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


def build_optimizer_args(settings, gpu=None):
    """根据优化模式、用户高级覆盖与显卡规格生成 Tela 原生 CLI 参数。"""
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

    profile = gpu if isinstance(gpu, dict) else detect_gpu_profile()
    cc = int(profile.get("cc") or 0)
    vram_gb = float(profile.get("vram_gb") or 0.0)
    spark_on = settings.get("spark") is True
    user_vram = settings.get("vram_budget", AUTO)

    args = []
    notes = []
    applied = {
        "opt_mode": opt_mode,
        "relay_mode": relay_mode,
        "gpu": profile.get("name", "unknown"),
        "gpu_cc": cc,
        "gpu_vram_gb": vram_gb,
    }

    # 1. CUDA Graph
    if cuda_graph_req != AUTO:
        cg = cuda_graph_req
    elif opt_mode == OPT_SPEED:
        cg = "on"
    elif opt_mode == OPT_VRAM:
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

    # 4. 注意力量化（手动覆盖优先，否则按模式与算力分级）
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

    # 6. 编码器/VAE 精度与预载策略
    if opt_mode == OPT_VRAM or (opt_mode == OPT_SMART and 0 < vram_gb < 12.0):
        vae_q = "int4" if (opt_mode == OPT_VRAM and 0 < vram_gb < 10.0) else "int8"
        args += ["--preload-codecs", "off", "--quant", "text=int4", "--quant", f"vae-video-dec={vae_q}"]
        applied["preload_codecs"] = "off"
        applied["text_quant"] = "int4"
        applied["vae_video_dec"] = vae_q
        notes.append(f"省显存编码(text=int4,vae={vae_q})")
    elif opt_mode == OPT_SPEED and vram_gb >= 16.0:
        args += ["--preload-codecs", "on"]
        applied["preload_codecs"] = "on"
        notes.append("预载编解码器")
    elif opt_mode == OPT_QUALITY:
        args += ["--quant", "vae-video-dec=int8:bf16"]
        applied["vae_video_dec"] = "int8:bf16"
        notes.append("高精度BF16解码")

    # 7. 显存优先档位下的自动显存上限保护（仅当用户未手选显存预算时）
    if opt_mode == OPT_VRAM and user_vram == AUTO:
        tier = _auto_vram_tier(vram_gb)
        if tier:
            args += ["--vram-budget", tier]
            applied["auto_vram_budget"] = tier
            notes.append(f"自动显存上限={tier}")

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
