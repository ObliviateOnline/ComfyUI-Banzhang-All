"""
班长视频合并 · 电影级调色与质感引擎（后端 PyTorch GPU 管线）

设计原则：
1. 与前端 WebGL2 实时预览引擎（js/bz_video_grader.js）使用完全相同的数学公式与阶段顺序，
   保证预览所见即导出所得。
2. 阶段顺序：
   一级校色（曝光→色温色调→对比度→高光阴影→自然饱和度→饱和度）
   → 3D LUT（.cube 三线性 GPU 插值）
   → 光学氛围（泛光 Bloom → 暖晕 Halation → 柔雾 Mist + 独立灰雾 Haze）
   → 电影质感（反锐化掩模 → 35mm 亮度加权时序胶片颗粒 → 自然暗角）
3. 零改动旧键名，新增参数均有安全零效果默认值，旧工作流 100% 兼容。
"""

import os
import math
import torch
import torch.nn.functional as F

# 调色参数的键名与默认值（前后端共用契约，勿单侧改名）
TUNE_DEFAULTS = {
    # ── 一级校色 ──
    "☀️ 曝光": 0.0,
    "🌗 对比度": 0.0,
    "🔆 高光": 0.0,
    "🌑 阴影": 0.0,
    "🌡️ 色温": 0.0,
    "🧪 色调": 0.0,
    "🌈 自然饱和度": 0.0,
    "🎨 饱和度": 1.0,
    # ── 3D LUT 风格 ──
    "🎞️ LUT文件": "",
    "🎞️ LUT强度": 1.0,
    # ── 光学氛围 ──
    "✨ 泛光强度": 0.0, "✨ 泛光起点": 0.75, "✨ 泛光范围": 4.0,
    "🔥 暖晕强度": 0.0, "🔥 暖晕起点": 0.70, "🔥 暖晕范围": 5.0,
    "🌫️ 柔雾强度": 0.0, "🌫️ 柔焦范围": 4.0, "🌫️ 灰雾浓度": 0.0,
    # ── 电影质感（去 AI 塑料感） ──
    "🔎 细节锐化": 0.0,
    "🎞️ 胶片颗粒": 0.0, "🎞️ 颗粒粗细": 1.5,
    "⭕ 暗角强度": 0.0,
}

_FLOAT_BOUNDS = {
    "☀️ 曝光": (-2.0, 2.0),
    "🌗 对比度": (-1.0, 1.0),
    "🔆 高光": (-1.0, 1.0),
    "🌑 阴影": (-1.0, 1.0),
    "🌡️ 色温": (-1.0, 1.0),
    "🧪 色调": (-1.0, 1.0),
    "🌈 自然饱和度": (-1.0, 1.0),
    "🎨 饱和度": (0.0, 2.0),
    "🎞️ LUT强度": (0.0, 1.0),
    "✨ 泛光强度": (0.0, 1.0),
    "✨ 泛光起点": (0.0, 0.95),
    "✨ 泛光范围": (1.0, 10.0),
    "🔥 暖晕强度": (0.0, 1.0),
    "🔥 暖晕起点": (0.0, 0.95),
    "🔥 暖晕范围": (1.0, 10.0),
    "🌫️ 柔雾强度": (0.0, 1.0),
    "🌫️ 柔焦范围": (1.0, 10.0),
    "🌫️ 灰雾浓度": (0.0, 1.0),
    "🔎 细节锐化": (0.0, 1.0),
    "🎞️ 胶片颗粒": (0.0, 1.0),
    "🎞️ 颗粒粗细": (1.0, 4.0),
    "⭕ 暗角强度": (0.0, 1.0),
}

# 3D LUT 解析缓存：key = (abs_path, mtime_ns, size_bytes) → dict(size, dmin, dmax, table_cpu)
_LUT_CACHE = {}


def get_luts_dir():
    """返回插件根目录下的 luts/ 绝对路径。"""
    pkg_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(pkg_root, "luts")


def list_lut_files():
    """扫描 luts/ 目录（含子目录）下的 .cube 文件，返回排序后的相对正斜杠路径列表。"""
    root = get_luts_dir()
    if not os.path.isdir(root):
        return []
    found = []
    for dirpath, _, filenames in os.walk(root):
        for fn in filenames:
            if fn.lower().endswith(".cube"):
                rel = os.path.relpath(os.path.join(dirpath, fn), root)
                found.append(rel.replace("\\", "/"))
    found.sort(key=lambda s: (s.startswith("_"), s.lower()))
    return found


def resolve_lut_path(name):
    """安全解析 luts/ 下的 .cube 文件路径，阻断路径穿越与非 .cube 扩展名。"""
    if not name or not isinstance(name, str):
        return None
    clean = name.strip().replace("\\", "/")
    if not clean or clean.startswith("/") or ".." in clean.split("/"):
        return None
    if not clean.lower().endswith(".cube"):
        return None
    root = os.path.abspath(get_luts_dir())
    full = os.path.abspath(os.path.join(root, clean))
    if not (full == root or full.startswith(root + os.sep)):
        return None
    if not os.path.isfile(full):
        return None
    return full


def load_cube_lut(name):
    """解析标准 Adobe/Iridas .cube 3D LUT 文件，返回带缓存的 CPU 张量字典。

    标准 .cube 存储顺序：R 变化最快、G 次之、B 最慢，共 N^3 行，每行 (r, g, b)。
    reshape 为 (N, N, N, 3) 后轴序为 [B, G, R, C]，恰好匹配 PyTorch F.grid_sample
    的 5D 输入 (1, 3, D=B, H=G, W=R) 且采样坐标最后一维为 (x=R, y=G, z=B)。
    """
    path = resolve_lut_path(name)
    if not path:
        return None
    try:
        st = os.stat(path)
        key = (path, st.st_mtime_ns, st.st_size)
    except OSError:
        return None
    cached = _LUT_CACHE.get(key)
    if cached is not None:
        return cached

    size = 0
    dmin = [0.0, 0.0, 0.0]
    dmax = [1.0, 1.0, 1.0]
    rows = []
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            for raw in f:
                line = raw.strip()
                if not line or line.startswith("#"):
                    continue
                upper = line.upper()
                if upper.startswith("TITLE"):
                    continue
                if upper.startswith("LUT_3D_SIZE"):
                    parts = line.split()
                    if len(parts) >= 2:
                        size = int(parts[1])
                    continue
                if upper.startswith("DOMAIN_MIN"):
                    parts = line.split()
                    if len(parts) >= 4:
                        dmin = [float(parts[1]), float(parts[2]), float(parts[3])]
                    continue
                if upper.startswith("DOMAIN_MAX"):
                    parts = line.split()
                    if len(parts) >= 4:
                        dmax = [float(parts[1]), float(parts[2]), float(parts[3])]
                    continue
                parts = line.split()
                if len(parts) >= 3:
                    try:
                        rows.append((float(parts[0]), float(parts[1]), float(parts[2])))
                    except ValueError:
                        continue
    except Exception as e:
        print(f"[Banzhang] 解析 LUT 失败 ({name}): {e}")
        return None

    if size < 2 or len(rows) != size * size * size:
        print(f"[Banzhang] LUT 格式无效 ({name}): size={size}, rows={len(rows)}")
        return None

    # (D=B, H=G, W=R, 3) → (1, 3, D=B, H=G, W=R) 方便 grid_sample 直接查表
    table = torch.tensor(rows, dtype=torch.float32).view(size, size, size, 3)
    table = table.permute(3, 0, 1, 2).unsqueeze(0).contiguous()
    info = {
        "size": size,
        "dmin": dmin,
        "dmax": dmax,
        "table": table,
    }
    # 最多缓存 8 个 LUT，防止长期运行堆积内存
    if len(_LUT_CACHE) >= 8:
        _LUT_CACHE.clear()
    _LUT_CACHE[key] = info
    return info


def read_tune(kwargs):
    """从 kwargs 读全部调色参数：旧工作流缺控件时取默认值，越界自动夹紧。"""
    src = kwargs if isinstance(kwargs, dict) else {}
    tune = {}
    for name, default in TUNE_DEFAULTS.items():
        if isinstance(default, str):
            val = src.get(name, default)
            tune[name] = str(val).strip() if val is not None else ""
            continue
        try:
            v = float(src.get(name, default))
        except Exception:
            v = float(default)
        if not math.isfinite(v):
            v = float(default)
        lo, hi = _FLOAT_BOUNDS[name]
        tune[name] = min(hi, max(lo, v))
    return tune


def tune_text(tune):
    """详情面板的调色摘要行：只列出真正生效的项。"""
    lines = []
    if abs(tune.get("☀️ 曝光", 0.0)) > 1e-4:
        lines.append(f"☀️ 曝光 : {tune['☀️ 曝光']:+.2f} EV")
    if abs(tune.get("🌗 对比度", 0.0)) > 1e-4:
        lines.append(f"🌗 对比度 : {tune['🌗 对比度']:+.2f}")
    if abs(tune.get("🔆 高光", 0.0)) > 1e-4 or abs(tune.get("🌑 阴影", 0.0)) > 1e-4:
        lines.append(f"🔆 高光/阴影 : {tune.get('🔆 高光', 0.0):+.2f} / {tune.get('🌑 阴影', 0.0):+.2f}")
    if abs(tune.get("🌡️ 色温", 0.0)) > 1e-4 or abs(tune.get("🧪 色调", 0.0)) > 1e-4:
        lines.append(f"🌡️ 色温/色调 : {tune.get('🌡️ 色温', 0.0):+.2f} / {tune.get('🧪 色调', 0.0):+.2f}")
    if abs(tune.get("🌈 自然饱和度", 0.0)) > 1e-4:
        lines.append(f"🌈 自然饱和度 : {tune['🌈 自然饱和度']:+.2f}")
    if abs(tune.get("🎨 饱和度", 1.0) - 1.0) > 1e-4:
        lines.append(f"🎨 饱和度 : {tune['🎨 饱和度']:g}")
    if tune.get("🎞️ LUT文件") and tune.get("🎞️ LUT强度", 1.0) > 1e-4:
        lines.append(f"🎞️ LUT : {tune['🎞️ LUT文件']} ({int(round(tune['🎞️ LUT强度'] * 100))}%)")
    if tune.get("✨ 泛光强度", 0.0) > 1e-4:
        lines.append(f"✨ 泛光 : {tune['✨ 泛光强度']:g} / 起点 {tune['✨ 泛光起点']:g} / 范围 {tune['✨ 泛光范围']:g}")
    if tune.get("🔥 暖晕强度", 0.0) > 1e-4:
        lines.append(f"🔥 暖晕 : {tune['🔥 暖晕强度']:g} / 起点 {tune['🔥 暖晕起点']:g} / 范围 {tune['🔥 暖晕范围']:g}")
    if tune.get("🌫️ 柔雾强度", 0.0) > 1e-4 or tune.get("🌫️ 灰雾浓度", 0.0) > 1e-4:
        lines.append(f"🌫️ 柔雾 : {tune['🌫️ 柔雾强度']:g} / 范围 {tune['🌫️ 柔焦范围']:g} / 灰雾 {tune['🌫️ 灰雾浓度']:g}")
    if tune.get("🔎 细节锐化", 0.0) > 1e-4:
        lines.append(f"🔎 锐化 : {tune['🔎 细节锐化']:g}")
    if tune.get("🎞️ 胶片颗粒", 0.0) > 1e-4:
        lines.append(f"🎞️ 胶片颗粒 : {tune['🎞️ 胶片颗粒']:g} (粗细 {tune['🎞️ 颗粒粗细']:g})")
    if tune.get("⭕ 暗角强度", 0.0) > 1e-4:
        lines.append(f"⭕ 暗角 : {tune['⭕ 暗角强度']:g}")
    return ("\n".join(lines) + "\n") if lines else ""


def _blur_direct(x, s):
    """原尺寸可分离高斯：横向一遍、纵向一遍。x: NCHW"""
    r = max(1, int(3 * s))
    k = torch.arange(-r, r + 1, dtype=x.dtype, device=x.device)
    kern = torch.exp(-0.5 * (k / s) ** 2)
    kern = kern / kern.sum()
    n, c, h, w = x.shape
    t = x.reshape(n * c, 1, h, w)
    t = F.conv2d(F.pad(t, (r, r, 0, 0), mode="replicate"), kern.view(1, 1, 1, -1))
    t = F.conv2d(F.pad(t, (0, 0, r, r), mode="replicate"), kern.view(1, 1, -1, 1))
    return t.reshape(n, c, h, w)


def _blur(x, s, ds_min=6.0, short_min=192):
    """下采样可分离高斯模糊，replicate 填充避免边缘发黑。x: NCHW"""
    ds = max(1, int(s // ds_min))
    ds = min(ds, max(1, min(x.shape[-2], x.shape[-1]) // short_min))
    h, w = x.shape[-2] // ds, x.shape[-1] // ds
    if ds > 1 and h >= 2 and w >= 2:
        small = F.interpolate(x, size=(h, w), mode="area")
        small = _blur_direct(small, s / ds)
        return F.interpolate(small, size=(x.shape[-2], x.shape[-1]),
                             mode="bilinear", align_corners=False)
    return _blur_direct(x, s)


def _smoothstep(edge0, edge1, x):
    t = torch.clamp((x - edge0) / max(1e-6, edge1 - edge0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _bright_pass(x, thr):
    """提取亮部：用亮度做 mask 但保留原色，低于 thr 的全部压成 0。x: NCHW"""
    lum = x[:, 0:1] * 0.299 + x[:, 1:2] * 0.587 + x[:, 2:3] * 0.114
    mask = torch.clamp((lum - thr) / max(1e-4, 1.0 - thr), 0.0, 1.0)
    return x * mask


def _apply_lut_nchw(x, lut_info, strength):
    """用 F.grid_sample 在 GPU 上做 3D LUT 三线性插值。x: NCHW ∈ [0,1]"""
    n, _, h, w = x.shape
    table = lut_info["table"].to(device=x.device, dtype=x.dtype)
    dmin = torch.tensor(lut_info["dmin"], device=x.device, dtype=x.dtype).view(1, 3, 1, 1)
    dmax = torch.tensor(lut_info["dmax"], device=x.device, dtype=x.dtype).view(1, 3, 1, 1)
    span = torch.clamp(dmax - dmin, min=1e-5)
    norm = torch.clamp((x - dmin) / span, 0.0, 1.0)
    # 映射到 [-1, 1]，align_corners=True 精确对齐 LUT 端点
    grid = (norm * 2.0 - 1.0).permute(0, 2, 3, 1).view(1, n, h, w, 3)
    mapped = F.grid_sample(
        table, grid, mode="bilinear", padding_mode="border", align_corners=True
    )
    # mapped: (1, 3, n, h, w) → (n, 3, h, w)
    mapped = mapped.squeeze(0).permute(1, 0, 2, 3)
    if strength < 0.9999:
        return torch.clamp(x * (1.0 - strength) + mapped * strength, 0.0, 1.0)
    return torch.clamp(mapped, 0.0, 1.0)


def _apply_film_grain(x, amount, grain_size, frame_offset=0):
    """35mm 电影胶片颗粒（亮度加权 + RGB 三通道独立层 + 帧间平滑演进）。

    借鉴 ColoristFilmGrain / ProPost 思路：
    1. 亮度权重：中间调（lum≈0.45）颗粒最清晰，纯黑与高光处平滑衰减，避免脏影与死白噪点；
    2. 三通道结构：R/G 细腻、B 通道感光乳剂略粗（1.25x），保留真实胶片色彩微粒感；
    3. 按帧号独立设确定性种子，确保单帧稳定且视频帧间自然流动无周期闪烁。
    """
    n, _, h, w = x.shape
    scale = max(1.0, float(grain_size))
    gh = max(4, int(round(h / scale)))
    gw = max(4, int(round(w / scale)))
    # 蓝通道更粗一层，模拟真实卤化银乳剂结构
    gh_b = max(4, int(round(h / (scale * 1.25))))
    gw_b = max(4, int(round(w / (scale * 1.25))))

    gen = torch.Generator(device=x.device)
    gen.manual_seed((frame_offset * 2654435761 + 1337) & 0x7FFFFFFF)

    # 亮度颗粒基底（占 70%）+ 独立通道色度微粒（占 30%）
    luma_noise = torch.randn((n, 1, gh, gw), generator=gen, device=x.device, dtype=x.dtype)
    rg_noise = torch.randn((n, 2, gh, gw), generator=gen, device=x.device, dtype=x.dtype)
    b_noise = torch.randn((n, 1, gh_b, gw_b), generator=gen, device=x.device, dtype=x.dtype)

    if gh != h or gw != w:
        luma_noise = F.interpolate(luma_noise, size=(h, w), mode="bilinear", align_corners=False)
        rg_noise = F.interpolate(rg_noise, size=(h, w), mode="bilinear", align_corners=False)
    if gh_b != h or gw_b != w:
        b_noise = F.interpolate(b_noise, size=(h, w), mode="bilinear", align_corners=False)

    chroma_noise = torch.cat([rg_noise, b_noise], dim=1)
    noise = luma_noise * 0.72 + chroma_noise * 0.28

    # 钟形亮度响应曲线：阴影(<0.05)与高光(>0.92)衰减，中间调最大
    lum = x[:, 0:1] * 0.299 + x[:, 1:2] * 0.587 + x[:, 2:3] * 0.114
    lum_weight = torch.clamp(4.0 * lum * (1.0 - lum), 0.12, 1.0)
    strength = amount * 0.065
    return torch.clamp(x + noise * (strength * lum_weight), 0.0, 1.0)


def _apply_vignette(x, strength):
    """自然径向暗角（宽高比自适应椭圆，平滑羽化，不压黑中心画面）。"""
    _, _, h, w = x.shape
    ys = torch.linspace(-1.0, 1.0, h, device=x.device, dtype=x.dtype).view(1, 1, h, 1)
    xs = torch.linspace(-1.0, 1.0, w, device=x.device, dtype=x.dtype).view(1, 1, 1, w)
    dist2 = xs * xs + ys * ys
    # 从半径 0.55 开始柔和衰减到四角 (dist2≈2.0)
    falloff = _smoothstep(0.32, 1.95, dist2)
    mask = 1.0 - strength * 0.65 * falloff
    return torch.clamp(x * mask, 0.0, 1.0)


def is_tune_active(tune):
    """判断是否至少有一项调色参数偏离默认无效果态。"""
    if abs(tune.get("☀️ 曝光", 0.0)) > 1e-4:
        return True
    if abs(tune.get("🌗 对比度", 0.0)) > 1e-4:
        return True
    if abs(tune.get("🔆 高光", 0.0)) > 1e-4 or abs(tune.get("🌑 阴影", 0.0)) > 1e-4:
        return True
    if abs(tune.get("🌡️ 色温", 0.0)) > 1e-4 or abs(tune.get("🧪 色调", 0.0)) > 1e-4:
        return True
    if abs(tune.get("🌈 自然饱和度", 0.0)) > 1e-4:
        return True
    if abs(tune.get("🎨 饱和度", 1.0) - 1.0) > 1e-4:
        return True
    if tune.get("🎞️ LUT文件") and tune.get("🎞️ LUT强度", 1.0) > 1e-4:
        return True
    if tune.get("✨ 泛光强度", 0.0) > 1e-4 or tune.get("🔥 暖晕强度", 0.0) > 1e-4:
        return True
    if tune.get("🌫️ 柔雾强度", 0.0) > 1e-4 or tune.get("🌫️ 灰雾浓度", 0.0) > 1e-4:
        return True
    if tune.get("🔎 细节锐化", 0.0) > 1e-4:
        return True
    if tune.get("🎞️ 胶片颗粒", 0.0) > 1e-4 or tune.get("⭕ 暗角强度", 0.0) > 1e-4:
        return True
    return False


@torch.inference_mode()
def apply_tuning(images, tune, frame_offset=0):
    """全管线电影调色：在单次遍历内完成全部 4 阶段处理，零改动时直接返回原张量。

    images: NHWC float32 张量，值域 [0, 1]
    frame_offset: 当前批次首帧在整片中的帧号，用于胶片颗粒时序种子
    """
    if not is_tune_active(tune):
        return images

    exp = tune.get("☀️ 曝光", 0.0)
    con = tune.get("🌗 对比度", 0.0)
    hi = tune.get("🔆 高光", 0.0)
    sh = tune.get("🌑 阴影", 0.0)
    temp = tune.get("🌡️ 色温", 0.0)
    tint = tune.get("🧪 色调", 0.0)
    vib = tune.get("🌈 自然饱和度", 0.0)
    sat = tune.get("🎨 饱和度", 1.0)

    lut_name = tune.get("🎞️ LUT文件", "")
    lut_str = tune.get("🎞️ LUT强度", 1.0)
    lut_info = load_cube_lut(lut_name) if (lut_name and lut_str > 1e-4) else None

    bloom_i = tune.get("✨ 泛光强度", 0.0)
    bloom_t = min(0.99, max(0.0, float(tune.get("✨ 泛光起点", 0.75))))
    bloom_r = min(10.0, max(1.0, float(tune.get("✨ 泛光范围", 4.0))))

    warm_i = tune.get("🔥 暖晕强度", 0.0)
    warm_t = min(0.99, max(0.0, float(tune.get("🔥 暖晕起点", 0.70))))
    warm_r = min(10.0, max(1.0, float(tune.get("🔥 暖晕范围", 5.0))))
    warm_tint = (1.35, 0.60, 0.28)

    soft_i = tune.get("🌫️ 柔雾强度", 0.0)
    soft_mix = soft_i * 0.5
    soft_r = min(10.0, max(1.0, float(tune.get("🌫️ 柔焦范围", 4.0))))
    haze = min(1.0, max(0.0, float(tune.get("🌫️ 灰雾浓度", 0.0))))
    haze_contrast = 1.0 - haze * 0.18
    haze_lift = haze * 0.055

    sharp = tune.get("🔎 细节锐化", 0.0)
    grain = tune.get("🎞️ 胶片颗粒", 0.0)
    grain_size = tune.get("🎞️ 颗粒粗细", 1.5)
    vig = tune.get("⭕ 暗角强度", 0.0)

    need_exp = abs(exp) > 1e-4
    need_wb = abs(temp) > 1e-4 or abs(tint) > 1e-4
    need_con = abs(con) > 1e-4
    need_hlsh = abs(hi) > 1e-4 or abs(sh) > 1e-4
    need_vib = abs(vib) > 1e-4
    need_sat = abs(sat - 1.0) > 1e-4
    need_lut = lut_info is not None and lut_str > 1e-4
    need_bloom = bloom_i > 1e-4
    need_warm = warm_i > 1e-4
    need_soft = soft_i > 1e-4
    need_haze = haze > 1e-4
    need_sharp = sharp > 1e-4
    need_grain = grain > 1e-4
    need_vig = vig > 1e-4

    if not any((need_exp, need_wb, need_con, need_hlsh, need_vib, need_sat,
                need_lut, need_bloom, need_warm, need_soft, need_haze,
                need_sharp, need_grain, need_vig)):
        return images

    exp_mul = 2.0 ** exp
    wb_r = 1.0 + temp * 0.18 + tint * 0.07
    wb_g = 1.0 - tint * 0.14
    wb_b = 1.0 - temp * 0.18 + tint * 0.07
    con_slope = 1.0 + con * 0.85

    def _batch(t):
        n, h, w, _ = t.shape
        step = 4
        if t.is_cuda:
            try:
                free, _ = torch.cuda.mem_get_info()
                step = max(1, min(16, int(free * 0.4) // max(1, h * w * 3 * 4 * 6)))
            except Exception:
                pass
        out = torch.empty((n, h, w, 3), dtype=t.dtype, device=t.device)
        wb_vec = torch.tensor([wb_r, wb_g, wb_b], device=t.device, dtype=t.dtype).view(1, 3, 1, 1) if need_wb else None

        for s in range(0, n, step):
            e = min(s + step, n)
            x = t[s:e, :, :, :3].permute(0, 3, 1, 2).contiguous()  # NHWC → NCHW

            # ── 阶段 1：一级校色 ──
            if need_exp:
                x = torch.clamp(x * exp_mul, 0.0, 1.0)
            if need_wb:
                x = torch.clamp(x * wb_vec, 0.0, 1.0)
            if need_con:
                x = torch.clamp((x - 0.5) * con_slope + 0.5, 0.0, 1.0)
            if need_hlsh:
                lum = x[:, 0:1] * 0.299 + x[:, 1:2] * 0.587 + x[:, 2:3] * 0.114
                delta = 0.0
                if abs(hi) > 1e-4:
                    m_hi = _smoothstep(0.45, 1.0, lum)
                    delta = delta + hi * 0.35 * m_hi
                if abs(sh) > 1e-4:
                    m_sh = 1.0 - _smoothstep(0.0, 0.55, lum)
                    delta = delta + sh * 0.32 * m_sh * (1.0 - lum)
                x = torch.clamp(x + delta, 0.0, 1.0)
            if need_vib:
                gray = x[:, 0:1] * 0.299 + x[:, 1:2] * 0.587 + x[:, 2:3] * 0.114
                cmax = x.max(dim=1, keepdim=True).values
                cmin = x.min(dim=1, keepdim=True).values
                px_sat = cmax - cmin
                # 低饱和优先提升，自动保护高饱和肤色不过曝
                vib_fac = 1.0 + vib * (1.0 - px_sat) * 0.85
                x = torch.clamp(gray + (x - gray) * vib_fac, 0.0, 1.0)
            if need_sat:
                gray = x[:, 0:1] * 0.299 + x[:, 1:2] * 0.587 + x[:, 2:3] * 0.114
                x = torch.clamp(gray + (x - gray) * sat, 0.0, 1.0)

            # ── 阶段 2：3D LUT 风格 ──
            if need_lut:
                x = _apply_lut_nchw(x, lut_info, lut_str)

            # ── 阶段 3：光学氛围（泛光 → 暖晕 → 柔雾 + 独立灰雾） ──
            if need_bloom:
                glow = _blur(_bright_pass(x, bloom_t), max(1.0, bloom_r * 0.005 * w))
                x = torch.clamp(x + glow * bloom_i, 0.0, 1.0)
            if need_warm:
                glow = _blur(_bright_pass(x, warm_t), max(1.0, warm_r * 0.005 * w))
                glow = torch.cat([
                    glow[:, 0:1] * warm_tint[0],
                    glow[:, 1:2] * warm_tint[1],
                    glow[:, 2:3] * warm_tint[2],
                ], dim=1)
                x = torch.clamp(x + glow * warm_i, 0.0, 1.0)
            if need_soft:
                x = x * (1.0 - soft_mix) + _blur(x, max(0.5, soft_r * 0.0022 * w)) * soft_mix
            if need_haze:
                # 独立灰雾：柔雾强度为 0 时也能独立抬黑位/降对比，前后端完全一致
                x = torch.clamp((x - 0.5) * haze_contrast + 0.5 + haze_lift, 0.0, 1.0)

            # ── 阶段 4：电影质感（锐化 → 35mm 胶片颗粒 → 自然暗角） ──
            if need_sharp:
                blurred = _blur_direct(x, max(0.8, 0.0012 * w))
                x = torch.clamp(x + (x - blurred) * (sharp * 1.15), 0.0, 1.0)
            if need_grain:
                x = _apply_film_grain(x, grain, grain_size, frame_offset=frame_offset + s)
            if need_vig:
                x = _apply_vignette(x, vig)

            out[s:e, :, :, :] = x.permute(0, 2, 3, 1)  # NCHW → NHWC
        return out

    try:
        return _batch(images)
    except Exception as e:
        print(f"[Banzhang] 调色 GPU 处理失败，回退 CPU: {e}")
        try:
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except Exception:
            pass
        return _batch(images.detach().cpu())
