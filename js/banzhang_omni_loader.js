import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";
import { openTreePopup } from "./banzhang_lora_loader.js";

// ═══════════════════════════════════════════════════════════════════════════════
//  📦 万能模型中枢 (BanzhangOmniModelLoader) — 方案 C：暗室极客高密度矩阵
//  · 默认深邃暗室，一键切换 Director Studio 白瓷（持久化至 node.properties）
//  · 固定 4 核心输出口（模型 / CLIP / 视频 VAE / 音频 VAE）+ 最多 8 动态扩展口
//  · 零抽屉单行内联矩阵 + 文件夹树形搜索选模 + 底部四键一步追加槽位
//  · 双通道尺寸声明 + onResize 宽度守卫（防 Alt 复制与 Vue 默认布局压窄）
// ═══════════════════════════════════════════════════════════════════════════════

const NODE_TYPE = "BanzhangOmniModelLoader";
const MAX_EXTRA_SLOTS = 8;
const TOTAL_OUTPUTS = 4 + MAX_EXTRA_SLOTS;
const DEFAULT_WIDTH = 520;
const MIN_WIDTH = 440;
const EMPTY_SENTINEL = "（不加载 · 跳过）";

const CORE_OUTPUT_META = [
    { name: "模型", type: "MODEL" },
    { name: "CLIP", type: "CLIP" },
    { name: "视频 VAE", type: "VAE" },
    { name: "音频 VAE", type: "VAE" },
];

const KIND_META = {
    unet: { label: "UNet", outType: "MODEL", cls: "k-unet", dot: "#8b5cf6", placeholder: "点击选择 UNet / DiT 底模…" },
    clip: { label: "CLIP", outType: "CLIP", cls: "k-clip", dot: "#eab308", placeholder: "点击选择 CLIP 文本编码器…" },
    vae: { label: "VAE", outType: "VAE", cls: "k-vae", dot: "#ef4444", placeholder: "点击选择 VAE 模型…" },
    checkpoint: { label: "CKPT", outType: "MODEL", cls: "k-ckpt", dot: "#06b6d4", placeholder: "点击选择 Checkpoint 整包（自动补齐空缺口）…" },
};

const FALLBACK_CLIP_TYPES = [
    "stable_diffusion", "stable_cascade", "sd3", "stable_audio", "hunyuan_dit",
    "flux", "mochi", "ltxv", "hunyuan_video", "pixart", "cosmos", "lumina2",
    "wan", "hidream", "chroma", "ace", "omnigen2", "qwen_image", "hunyuan_image",
    "hunyuan_video_15", "flux2", "minimax", "flux3",
];

const DEFAULT_WEIGHT_DTYPES = ["default", "fp8_e4m3fn", "fp8_e4m3fn_fast", "fp8_e5m2"];

function makeDefaultSlots() {
    return [
        { id: "core_unet", port: 0, kind: "unet", on: true, file: "", dtype: "default" },
        { id: "core_clip", port: 1, kind: "clip", on: true, file: "", clip_type: "auto", device: "default" },
        { id: "core_vae1", port: 2, kind: "vae", on: true, file: "", label: "视频VAE" },
        { id: "core_vae2", port: 3, kind: "vae", on: true, file: "", label: "音频VAE" },
    ];
}

// ── 前端智能识别 CLIP 类型（与后端 infer_clip_type 保持一致，供实时展示） ──
function inferClipType(filename, availList) {
    const avail = new Set(Array.isArray(availList) && availList.length ? availList : FALLBACK_CLIP_TYPES);
    const norm = String(filename || "").replace(/\\/g, "/");
    const fullLow = norm.toLowerCase();
    const low = (norm.split("/").pop() || "").toLowerCase();
    const pick = (n) => (avail.has(n) ? n : null);

    if (!low) return "auto";
    if (fullLow.includes("minimax") || (low.includes("qwen3") && low.includes("h3")) || (fullLow.includes("h3") && low.includes("qwen"))) {
        return pick("minimax") || "stable_diffusion";
    }
    if (low.includes("umt5") || fullLow.includes("/wan") || low.includes("wan2") || low.includes("wan_")) {
        return pick("wan") || "stable_diffusion";
    }
    if (fullLow.includes("flux3")) return pick("flux3") || "stable_diffusion";
    if (fullLow.includes("flux2")) return pick("flux2") || "stable_diffusion";
    if (fullLow.includes("fibo2")) return pick("fibo2") || "stable_diffusion";
    if (fullLow.includes("joyimage")) return pick("joyimage") || "stable_diffusion";
    if (fullLow.includes("omnigen2")) return pick("omnigen2") || "stable_diffusion";
    if (low.includes("qwen") && (fullLow.includes("image") || low.includes("2.5") || low.includes("25") || low.includes("vl"))) {
        return pick("qwen_image") || "stable_diffusion";
    }
    if (fullLow.includes("ltx")) return pick("ltxv") || "stable_diffusion";
    if (fullLow.includes("hunyuan")) {
        if (fullLow.includes("15") || fullLow.includes("1.5")) return pick("hunyuan_video_15") || "hunyuan_video";
        if (fullLow.includes("image")) return pick("hunyuan_image") || "hunyuan_dit";
        if (fullLow.includes("video")) return pick("hunyuan_video") || "hunyuan_dit";
        return pick("hunyuan_dit") || "stable_diffusion";
    }
    if (fullLow.includes("lumina")) return pick("lumina2") || "stable_diffusion";
    if (fullLow.includes("pixeldit")) return pick("pixeldit") || "stable_diffusion";
    if (low.includes("gemma")) return pick("lumina2") || "stable_diffusion";
    if (fullLow.includes("chroma")) return pick("chroma") || "stable_diffusion";
    if (fullLow.includes("hidream") || low.includes("llama")) return pick("hidream") || "stable_diffusion";
    if (fullLow.includes("cosmos")) return pick("cosmos") || "stable_diffusion";
    if (fullLow.includes("cogvideo")) return pick("cogvideox") || "stable_diffusion";
    if (fullLow.includes("mochi")) return pick("mochi") || "stable_diffusion";
    if (fullLow.includes("pixart")) return pick("pixart") || "stable_diffusion";
    if (fullLow.includes("flux")) return pick("flux") || "stable_diffusion";
    if (fullLow.includes("sd3") || low.includes("t5xxl") || low.includes("t5_xxl")) return pick("sd3") || "stable_diffusion";
    if (fullLow.includes("stable_audio") || low.includes("t5_base") || low.includes("t5-base")) return pick("stable_audio") || "stable_diffusion";
    if (fullLow.includes("cascade")) return pick("stable_cascade") || "stable_diffusion";
    if (fullLow.includes("ace") && (fullLow.includes("step") || fullLow.includes("audio"))) return pick("ace") || "stable_diffusion";
    return pick("stable_diffusion") || "stable_diffusion";
}

function detectFormatTag(filename) {
    const low = String(filename || "").toLowerCase();
    if (!low) return "自动";
    if (low.includes("nvfp4a8")) return "NVFP4A8";
    if (low.includes("nvfp4")) return "NVFP4";
    if (low.includes("w6a8")) return "W6A8";
    if (low.includes("w4a8")) return "W4A8";
    if (low.includes("w4a4")) return "W4A4";
    if (low.includes("int8") || low.includes("w8a8")) return "INT8";
    if (low.includes("fp8")) return "FP8";
    if (low.includes("bf16")) return "BF16";
    if (low.includes("fp16")) return "FP16";
    if (low.includes("fp32")) return "FP32";
    if (low.includes("gguf")) return "GGUF";
    if (low === "pixel_space") return "PIXEL";
    return "自动";
}

function shortFileName(path) {
    const s = String(path || "").replace(/\\/g, "/");
    if (!s) return "";
    const parts = s.split("/");
    return parts.length >= 2 ? `${parts[parts.length - 2]} / ${parts[parts.length - 1]}` : parts[0];
}

// ── 目录缓存（按需刷新） ──
let _catalogCache = null;
let _catalogPromise = null;

async function fetchCatalog(force = false) {
    if (_catalogCache && !force) return _catalogCache;
    if (_catalogPromise && !force) return _catalogPromise;
    _catalogPromise = (async () => {
        try {
            const resp = await api.fetchApi("/banzhang/omni_loader/catalog", { cache: "no-store" });
            if (resp.ok) {
                const data = await resp.json();
                if (data && !data.error) {
                    _catalogCache = data;
                    return data;
                }
            }
        } catch {
            // 降级到 ComfyUI 原生 /models/* 接口
        }
        const safeGet = async (url) => {
            try {
                const r = await api.fetchApi(url, { cache: "no-store" });
                if (!r.ok) return [];
                const j = await r.json();
                return Array.isArray(j) ? j : [];
            } catch {
                return [];
            }
        };
        const [unet, clip, vae, checkpoint] = await Promise.all([
            safeGet("/models/diffusion_models"),
            safeGet("/models/text_encoders"),
            safeGet("/models/vae"),
            safeGet("/models/checkpoints"),
        ]);
        _catalogCache = {
            unet,
            clip,
            vae,
            checkpoint,
            clip_types: FALLBACK_CLIP_TYPES,
            weight_dtypes: DEFAULT_WEIGHT_DTYPES,
            clip_devices: ["default", "cpu"],
        };
        return _catalogCache;
    })().finally(() => {
        _catalogPromise = null;
    });
    return _catalogPromise;
}

// ── 样式注入（方案 C：暗室极客高密度矩阵 + 一键切换 Director Studio 白瓷） ──
function injectCss() {
    const ID = "bz-omni-loader-css";
    if (document.getElementById(ID)) return;
    const style = document.createElement("style");
    style.id = ID;
    style.textContent = `
.bz-omni{
  --om-bg:#14161D;
  --om-card:#1C1F2A;
  --om-card-hover:#222634;
  --om-border:#2B3040;
  --om-border-strong:#3A4157;
  --om-text:#F1F5F9;
  --om-muted:#94A3B8;
  --om-dim:#64748B;
  --om-accent:#6373FF;
  --om-accent-soft:rgba(99,115,255,.16);
  --om-lime:#A3E635;
  --om-lime-text:#111827;
  --om-input-bg:#151822;
  --om-console-bg:#101218;
  --om-shadow:0 6px 20px rgba(0,0,0,.35);
  width:100%;
  box-sizing:border-box;
  padding:10px 11px 10px;
  border-radius:12px;
  background:var(--om-bg);
  border:1px solid var(--om-border);
  color:var(--om-text);
  font-family:'Segoe UI','PingFang SC','Microsoft YaHei',system-ui,sans-serif;
  font-size:12px;
  line-height:1.35;
  user-select:none;
}
.bz-omni.is-light{
  --om-bg:#F2F4F9;
  --om-card:#FFFFFF;
  --om-card-hover:#F8FAFC;
  --om-border:#E2E8F0;
  --om-border-strong:#CBD5E1;
  --om-text:#16181F;
  --om-muted:#64748B;
  --om-dim:#94A3B8;
  --om-accent:#5B6BFF;
  --om-accent-soft:rgba(91,107,255,.12);
  --om-lime:#A3E635;
  --om-lime-text:#1A2E05;
  --om-input-bg:#F8FAFC;
  --om-console-bg:#EAEFF6;
  --om-shadow:0 4px 14px rgba(15,23,42,.06);
}
.bz-omni *{box-sizing:border-box}

/* 顶栏 */
.bz-omni-top{
  display:flex;
  align-items:center;
  justify-content:space-between;
  gap:8px;
  margin-bottom:9px;
}
.bz-omni-brand{
  display:flex;
  align-items:center;
  gap:7px;
  min-width:0;
}
.bz-omni-logo{
  width:20px;height:20px;
  border-radius:6px;
  display:inline-flex;align-items:center;justify-content:center;
  background:var(--om-accent-soft);
  color:var(--om-accent);
  flex-shrink:0;
}
.bz-omni-title{
  font-size:13px;
  font-weight:700;
  letter-spacing:.2px;
  white-space:nowrap;
}
.bz-omni-subpill{
  font-size:10.5px;
  padding:2px 7px;
  border-radius:999px;
  background:var(--om-card);
  border:1px solid var(--om-border);
  color:var(--om-muted);
  white-space:nowrap;
}
.bz-omni-top-r{
  display:flex;
  align-items:center;
  gap:6px;
  flex-shrink:0;
}
.bz-omni-status{
  display:inline-flex;align-items:center;gap:5px;
  padding:3px 9px;
  border-radius:999px;
  background:var(--om-lime);
  color:var(--om-lime-text);
  font-size:11px;
  font-weight:700;
  white-space:nowrap;
}
.bz-omni-status.is-idle{
  background:var(--om-card);
  color:var(--om-muted);
  border:1px solid var(--om-border);
}
.bz-omni-status-dot{
  width:6px;height:6px;border-radius:50%;
  background:currentColor;
}
.bz-omni-theme{
  display:inline-flex;align-items:center;gap:4px;
  padding:3px 8px;
  border-radius:999px;
  background:var(--om-card);
  border:1px solid var(--om-border);
  color:var(--om-muted);
  font-size:11px;
  cursor:pointer;
  transition:border-color .15s,color .15s,background .15s;
}
.bz-omni-theme:hover{
  border-color:var(--om-accent);
  color:var(--om-text);
}

/* 矩阵行列表 */
.bz-omni-list{
  display:flex;
  flex-direction:column;
  gap:6px;
  margin-bottom:8px;
}
.bz-omni-row{
  display:flex;
  align-items:center;
  gap:6px;
  min-height:36px;
  padding:5px 7px;
  border-radius:9px;
  background:var(--om-card);
  border:1px solid var(--om-border);
  transition:border-color .15s,opacity .15s,background .15s;
}
.bz-omni-row:hover{
  border-color:var(--om-border-strong);
  background:var(--om-card-hover);
}
.bz-omni-row.is-off{
  opacity:.52;
}

/* 胶囊开关 */
.bz-omni-sw{
  position:relative;
  width:28px;height:16px;
  border-radius:999px;
  background:#374151;
  border:none;
  padding:0;
  cursor:pointer;
  flex-shrink:0;
  transition:background .15s;
}
.bz-omni.is-light .bz-omni-sw{background:#CBD5E1}
.bz-omni-sw::after{
  content:'';
  position:absolute;
  top:2px;left:2px;
  width:12px;height:12px;
  border-radius:50%;
  background:#FFFFFF;
  box-shadow:0 1px 2px rgba(0,0,0,.3);
  transition:transform .15s;
}
.bz-omni-sw.is-on,
.bz-omni.is-light .bz-omni-sw.is-on{
  background:var(--om-accent);
}
.bz-omni-sw.is-on::after{
  transform:translateX(12px);
}

/* 类型胶囊 */
.bz-omni-kind{
  display:inline-flex;align-items:center;justify-content:center;gap:3px;
  min-width:62px;
  height:22px;
  padding:0 7px;
  border-radius:999px;
  font-size:11px;
  font-weight:700;
  color:#FFFFFF;
  border:none;
  cursor:pointer;
  flex-shrink:0;
  white-space:nowrap;
  letter-spacing:.2px;
}
.bz-omni-kind.is-static{cursor:default}
.bz-omni-kind.k-unet{background:#7C3AED}
.bz-omni-kind.k-clip{background:#CA8A04}
.bz-omni-kind.k-vae{background:#DC2626}
.bz-omni-kind.k-vae-audio{background:#EA580C}
.bz-omni-kind.k-ckpt{background:#0891B2}
.bz-omni-kind-caret{font-size:9px;opacity:.85}

/* 模型选择按钮 */
.bz-omni-file{
  flex:1;
  min-width:0;
  height:24px;
  padding:0 8px;
  border-radius:6px;
  background:var(--om-input-bg);
  border:1px solid var(--om-border);
  color:var(--om-text);
  font-size:11.5px;
  font-family:inherit;
  text-align:left;
  overflow:hidden;
  text-overflow:ellipsis;
  white-space:nowrap;
  cursor:pointer;
  transition:border-color .15s;
}
.bz-omni-file:hover{border-color:var(--om-accent)}
.bz-omni-file.is-empty{color:var(--om-dim);font-style:normal}

/* 行内参数区 */
.bz-omni-params{
  display:flex;
  align-items:center;
  gap:4px;
  flex-shrink:0;
}
.bz-omni-sel{
  max-width:118px;
  height:24px;
  padding:0 6px;
  border-radius:6px;
  background:var(--om-input-bg);
  border:1px solid var(--om-border);
  color:var(--om-muted);
  font-size:11px;
  font-family:inherit;
  outline:none;
  cursor:pointer;
}
.bz-omni-sel:hover,.bz-omni-sel:focus{
  border-color:var(--om-accent);
  color:var(--om-text);
}
.bz-omni-dev{
  height:24px;
  padding:0 6px;
  border-radius:6px;
  background:var(--om-input-bg);
  border:1px solid var(--om-border);
  color:var(--om-muted);
  font-size:10.5px;
  font-weight:600;
  cursor:pointer;
  flex-shrink:0;
}
.bz-omni-dev:hover{border-color:var(--om-accent);color:var(--om-text)}
.bz-omni-dev.is-cpu{
  border-color:#F59E0B;
  color:#FBBF24;
  background:rgba(245,158,11,.12);
}
.bz-omni.is-light .bz-omni-dev.is-cpu{color:#B45309}
.bz-omni-tag{
  display:inline-flex;align-items:center;justify-content:center;
  height:22px;
  padding:0 7px;
  border-radius:6px;
  background:var(--om-input-bg);
  border:1px solid var(--om-border);
  color:var(--om-muted);
  font-size:10.5px;
  font-weight:600;
  white-space:nowrap;
}
.bz-omni-tag.is-ckpt-route{
  border-color:rgba(6,182,212,.45);
  color:#22D3EE;
}
.bz-omni.is-light .bz-omni-tag.is-ckpt-route{color:#0E7490}

/* 清空/删除按钮 */
.bz-omni-del{
  width:22px;height:22px;
  border-radius:6px;
  border:none;
  background:transparent;
  color:var(--om-dim);
  font-size:14px;
  line-height:1;
  display:inline-flex;align-items:center;justify-content:center;
  cursor:pointer;
  flex-shrink:0;
  padding:0;
  transition:background .15s,color .15s;
}
.bz-omni-del:hover{
  background:rgba(239,68,68,.15);
  color:#F87171;
}

/* 底部四键快加条 */
.bz-omni-addbar{
  display:grid;
  grid-template-columns:repeat(4,1fr);
  gap:6px;
  margin-bottom:8px;
}
.bz-omni-addbtn{
  height:28px;
  display:inline-flex;align-items:center;justify-content:center;gap:5px;
  border-radius:8px;
  background:var(--om-card);
  border:1px solid var(--om-border);
  color:var(--om-text);
  font-size:11.5px;
  font-weight:600;
  font-family:inherit;
  cursor:pointer;
  transition:border-color .15s,background .15s,transform .1s;
}
.bz-omni-addbtn:hover:not(:disabled){
  border-color:var(--om-accent);
  background:var(--om-card-hover);
}
.bz-omni-addbtn:active:not(:disabled){transform:translateY(1px)}
.bz-omni-addbtn:disabled{opacity:.42;cursor:not-allowed}
.bz-omni-dot{
  width:7px;height:7px;border-radius:50%;flex-shrink:0;
}

/* 底部等宽控制台 */
.bz-omni-console{
  display:flex;
  align-items:center;
  gap:7px;
  padding:6px 9px;
  border-radius:8px;
  background:var(--om-console-bg);
  border:1px solid var(--om-border);
  font-family:ui-monospace,'Cascadia Code','Consolas',monospace;
  font-size:11px;
  color:var(--om-muted);
  overflow:hidden;
}
.bz-omni-console-tag{
  color:var(--om-accent);
  font-weight:700;
  white-space:nowrap;
  flex-shrink:0;
}
.bz-omni-console-msg{
  overflow:hidden;
  text-overflow:ellipsis;
  white-space:nowrap;
  min-width:0;
  flex:1;
}
`;
    document.head.appendChild(style);
}

// ── 隐藏原生 slots_config widget（严禁修改 widget.type，符合铁律） ──
function hideNativeWidget(w) {
    if (!w) return;
    w.hidden = true;
    w.computeSize = () => [0, -4];
    w.draw = () => {};
    w.mouse = () => false;
}

// ── 计算面板高度（纯推导值，不存储不累加） ──
function calcPanelHeight(slotCount) {
    const rows = Math.max(1, Number(slotCount) || 4);
    // 顶栏(34) + 每行(42) + 底部四键(36) + 控制台(34) + 上下内边距(24)
    return 34 + rows * 42 + 36 + 34 + 24;
}

// ── 解析与规范化槽位数据 ──
function normalizeSlots(raw) {
    let arr = null;
    if (Array.isArray(raw)) {
        arr = raw;
    } else if (typeof raw === "string" && raw.trim()) {
        try {
            const parsed = JSON.parse(raw);
            if (Array.isArray(parsed)) arr = parsed;
        } catch {
            arr = null;
        }
    }
    if (!arr || !arr.length) return makeDefaultSlots();
    const out = [];
    for (let i = 0; i < arr.length; i++) {
        const s = arr[i];
        if (!s || typeof s !== "object") continue;
        const kind = KIND_META[s.kind] ? s.kind : "unet";
        const item = {
            id: String(s.id || `slot_${Date.now()}_${i}`),
            port: typeof s.port === "number" ? s.port : (kind === "checkpoint" ? -1 : i),
            kind,
            on: s.on !== false,
            file: String(s.file || ""),
        };
        if (kind === "unet") item.dtype = String(s.dtype || "default");
        if (kind === "clip") {
            item.clip_type = String(s.clip_type || "auto");
            item.device = s.device === "cpu" ? "cpu" : "default";
        }
        if (s.label) item.label = String(s.label);
        out.push(item);
    }
    return out.length ? out : makeDefaultSlots();
}

function getCoreOccupied(slots) {
    const occ = new Set();
    for (const s of slots) {
        if (!s.on || !s.file || s.kind === "checkpoint") continue;
        if (typeof s.port === "number" && s.port >= 0 && s.port <= 3) {
            occ.add(s.port);
        }
    }
    return occ;
}

function getExtraSlotsCount(slots) {
    return slots.filter((s) => typeof s.port === "number" && s.port >= 4).length;
}

function nextFreeExtraPort(slots) {
    const used = new Set(slots.map((s) => s.port).filter((p) => typeof p === "number" && p >= 4));
    for (let p = 4; p < TOTAL_OUTPUTS; p++) {
        if (!used.has(p)) return p;
    }
    return -1;
}

function getSlotBadgeText(slot) {
    if (slot.port === 2 && slot.kind === "vae") return slot.label || "视频VAE";
    if (slot.port === 3 && slot.kind === "vae") return slot.label || "音频VAE";
    if (slot.port >= 4) {
        const base = KIND_META[slot.kind]?.label || "槽位";
        return `${base} #${slot.port - 3}`;
    }
    return KIND_META[slot.kind]?.label || "UNet";
}

function getSlotBadgeClass(slot) {
    if (slot.port === 3 && slot.kind === "vae") return "k-vae-audio";
    return KIND_META[slot.kind]?.cls || "k-unet";
}

// ── 动态同步右侧输出端口（始终保留 0..3 核心口，按需维护 4..N 扩展口） ──
function syncNodeOutputs(node, slots) {
    if (!node || !Array.isArray(node.outputs)) return;

    // 计算当前实际需要的最大输出索引（至少 3，即 4 个核心口）
    let maxPort = 3;
    const extraByPort = new Map();
    for (const s of slots) {
        if (typeof s.port === "number" && s.port >= 4 && s.port < TOTAL_OUTPUTS) {
            extraByPort.set(s.port, s);
            if (s.port > maxPort) maxPort = s.port;
        }
    }
    // 如果某个更高序号的端口已有连线，保留它避免断线
    for (let i = node.outputs.length - 1; i > maxPort; i--) {
        const o = node.outputs[i];
        if (o && Array.isArray(o.links) && o.links.length > 0) {
            maxPort = i;
            break;
        }
    }
    const targetLen = maxPort + 1;

    // 补齐缺失的输出口
    while (node.outputs.length < targetLen) {
        const idx = node.outputs.length;
        if (idx < 4) {
            const m = CORE_OUTPUT_META[idx];
            node.addOutput(m.name, m.type);
        } else {
            const slot = extraByPort.get(idx);
            const meta = KIND_META[slot?.kind] || KIND_META.vae;
            const label = slot ? `扩展 ${meta.label} #${idx - 3}` : `扩展 ${idx - 3}`;
            node.addOutput(label, meta.outType);
        }
    }

    // 裁掉尾部未使用的空扩展口（仅裁无连线的尾部端口）
    while (node.outputs.length > targetLen) {
        const lastIdx = node.outputs.length - 1;
        const lastOut = node.outputs[lastIdx];
        if (lastOut && Array.isArray(lastOut.links) && lastOut.links.length > 0) break;
        node.removeOutput(lastIdx);
    }

    // 钉住所有端口的中文 label 与准确类型颜色
    for (let i = 0; i < node.outputs.length; i++) {
        const out = node.outputs[i];
        if (!out) continue;
        if (i < 4) {
            const m = CORE_OUTPUT_META[i];
            out.name = m.name;
            out.label = m.name;
            out.type = m.type;
        } else {
            const slot = extraByPort.get(i);
            const meta = KIND_META[slot?.kind] || KIND_META.vae;
            const lbl = slot ? `扩展 ${meta.label} #${i - 3}` : `扩展 ${i - 3}`;
            out.name = lbl;
            out.label = lbl;
            out.type = meta.outType;
        }
    }
}

// ── 安装面板 ──
function mountOmniPanel(node) {
    if (node._bzOmniMounted) return;
    node._bzOmniMounted = true;
    injectCss();

    const cfgWidget = node.widgets?.find((w) => w.name === "slots_config");
    hideNativeWidget(cfgWidget);

    node.properties = node.properties || {};
    if (typeof node.properties.bzOmniTheme !== "string") {
        node.properties.bzOmniTheme = "dark"; // 方案 C 默认暗室
    }
    if (typeof node.properties.bzOmniWidth !== "number" || node.properties.bzOmniWidth < MIN_WIDTH) {
        node.properties.bzOmniWidth = DEFAULT_WIDTH;
    }

    // 状态优先从 properties 恢复，回退 widget.value
    let slots = normalizeSlots(node.properties.bzOmniSlots ?? cfgWidget?.value);
    let catalog = {
        unet: [],
        clip: [],
        vae: [],
        checkpoint: [],
        clip_types: FALLBACK_CLIP_TYPES,
        weight_dtypes: DEFAULT_WEIGHT_DTYPES,
        clip_devices: ["default", "cpu"],
    };

    const root = document.createElement("div");
    root.className = "bz-omni";

    // ── 顶栏 ──
    const topBar = document.createElement("div");
    topBar.className = "bz-omni-top";

    const brand = document.createElement("div");
    brand.className = "bz-omni-brand";
    brand.innerHTML = `
      <span class="bz-omni-logo" aria-hidden="true">
        <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
          <path d="M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z"/>
          <polyline points="3.27 6.96 12 12.01 20.73 6.96"/>
          <line x1="12" y1="22.08" x2="12" y2="12"/>
        </svg>
      </span>
      <span class="bz-omni-title">万能模型中枢</span>
      <span class="bz-omni-subpill">智能兼容 CKPT</span>
    `;

    const topRight = document.createElement("div");
    topRight.className = "bz-omni-top-r";

    const statusPill = document.createElement("span");
    statusPill.className = "bz-omni-status";

    const themeBtn = document.createElement("button");
    themeBtn.type = "button";
    themeBtn.className = "bz-omni-theme";
    themeBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        node.properties.bzOmniTheme = node.properties.bzOmniTheme === "light" ? "dark" : "light";
        applyTheme();
        app.graph?.setDirtyCanvas?.(true, true);
    });

    topRight.append(statusPill, themeBtn);
    topBar.append(brand, topRight);

    // ── 槽位列表 ──
    const listEl = document.createElement("div");
    listEl.className = "bz-omni-list";

    // ── 底部四键快加条 ──
    const addBar = document.createElement("div");
    addBar.className = "bz-omni-addbar";

    const addDefs = [
        { kind: "unet", text: "+ UNet", dot: KIND_META.unet.dot },
        { kind: "clip", text: "+ CLIP", dot: KIND_META.clip.dot },
        { kind: "vae", text: "+ VAE", dot: KIND_META.vae.dot },
        { kind: "checkpoint", text: "+ Checkpoint", dot: KIND_META.checkpoint.dot },
    ];
    const addButtons = [];
    for (const def of addDefs) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "bz-omni-addbtn";
        btn.innerHTML = `<span class="bz-omni-dot" style="background:${def.dot}"></span><span>${def.text}</span>`;
        btn.addEventListener("click", (e) => {
            e.stopPropagation();
            addSlot(def.kind);
        });
        addButtons.push({ kind: def.kind, btn });
        addBar.appendChild(btn);
    }

    // ── 底部控制台 ──
    const consoleEl = document.createElement("div");
    consoleEl.className = "bz-omni-console";
    const consoleTag = document.createElement("span");
    consoleTag.className = "bz-omni-console-tag";
    consoleTag.textContent = ">_ 引擎路由";
    const consoleMsg = document.createElement("span");
    consoleMsg.className = "bz-omni-console-msg";
    consoleEl.append(consoleTag, consoleMsg);

    root.append(topBar, listEl, addBar, consoleEl);

    function applyTheme() {
        const isLight = node.properties.bzOmniTheme === "light";
        root.classList.toggle("is-light", isLight);
        themeBtn.textContent = isLight ? "☾ 暗室" : "☀ 白瓷";
    }

    function persistSlots() {
        const serialized = JSON.stringify(slots);
        node.properties.bzOmniSlots = serialized;
        if (cfgWidget) {
            cfgWidget.value = serialized;
            cfgWidget.callback?.(serialized);
        }
        syncNodeOutputs(node, slots);
        fitNodeSize();
        app.graph?.setDirtyCanvas?.(true, true);
    }

    function addSlot(kind) {
        if (kind === "checkpoint") {
            slots.push({
                id: `ckpt_${Date.now()}`,
                port: -1,
                kind: "checkpoint",
                on: true,
                file: "",
            });
        } else {
            const port = nextFreeExtraPort(slots);
            if (port < 0) return;
            const item = {
                id: `extra_${kind}_${Date.now()}`,
                port,
                kind,
                on: true,
                file: "",
            };
            if (kind === "unet") item.dtype = "default";
            if (kind === "clip") {
                item.clip_type = "auto";
                item.device = "default";
            }
            slots.push(item);
        }
        render();
        persistSlots();
    }

    function openModelPicker(slot, anchor, ev) {
        const listKey = slot.kind;
        const placeholderMap = {
            unet: "搜索 UNet / DiT 模型…",
            clip: "搜索 CLIP 文本编码器…",
            vae: "搜索 VAE 模型…",
            checkpoint: "搜索 Checkpoint 整包模型…",
        };
        const currentFiles = Array.isArray(catalog[listKey]) ? catalog[listKey] : [];
        const withEmpty = [EMPTY_SENTINEL, ...currentFiles];

        openTreePopup(
            anchor,
            withEmpty,
            slot.file || EMPTY_SENTINEL,
            (picked) => {
                slot.file = picked === EMPTY_SENTINEL ? "" : picked;
                if (slot.file) slot.on = true;
                render();
                persistSlots();
            },
            ev,
            {
                wrapFileNames: true,
                placeholder: placeholderMap[listKey] || "搜索模型…",
                loadFiles: async () => {
                    const fresh = await fetchCatalog(true);
                    catalog = fresh;
                    const arr = Array.isArray(fresh[listKey]) ? fresh[listKey] : [];
                    return { files: [EMPTY_SENTINEL, ...arr] };
                },
            }
        );
    }

    function cycleSlotKind(slot) {
        // 仅允许在扩展槽（port >= 4）原地切换 UNet / CLIP / VAE；
        // 核心 UNet（port 0）允许与 Checkpoint 互切，方便一键切简易整包模式。
        if (slot.port >= 4) {
            const order = ["unet", "clip", "vae"];
            const nextKind = order[(order.indexOf(slot.kind) + 1) % order.length];
            slot.kind = nextKind;
            slot.file = "";
            if (nextKind === "unet") slot.dtype = slot.dtype || "default";
            if (nextKind === "clip") {
                slot.clip_type = slot.clip_type || "auto";
                slot.device = slot.device || "default";
            }
            render();
            persistSlots();
        }
    }

    function render() {
        applyTheme();
        listEl.innerHTML = "";
        const coreOcc = getCoreOccupied(slots);
        let activeCount = 0;
        let autoClipNotes = [];
        let ckptActive = false;

        for (let idx = 0; idx < slots.length; idx++) {
            const slot = slots[idx];
            const isActive = Boolean(slot.on && slot.file);
            if (isActive) activeCount++;
            if (isActive && slot.kind === "checkpoint") ckptActive = true;

            const row = document.createElement("div");
            row.className = "bz-omni-row" + (slot.on ? "" : " is-off");

            // 1. 启用开关
            const sw = document.createElement("button");
            sw.type = "button";
            sw.className = "bz-omni-sw" + (slot.on ? " is-on" : "");
            sw.title = slot.on ? "点击禁用此槽（跳过加载、零显存）" : "点击启用此槽";
            sw.addEventListener("click", (e) => {
                e.stopPropagation();
                slot.on = !slot.on;
                render();
                persistSlots();
            });

            // 2. 类型徽章（扩展槽可点击切换类型）
            const canSwitchKind = slot.port >= 4;
            const kindBtn = document.createElement("button");
            kindBtn.type = "button";
            kindBtn.className = `bz-omni-kind ${getSlotBadgeClass(slot)}${canSwitchKind ? "" : " is-static"}`;
            kindBtn.textContent = getSlotBadgeText(slot);
            if (canSwitchKind) {
                const caret = document.createElement("span");
                caret.className = "bz-omni-kind-caret";
                caret.textContent = "▾";
                kindBtn.appendChild(caret);
                kindBtn.title = "点击循环切换槽位类型（UNet / CLIP / VAE）";
                kindBtn.addEventListener("click", (e) => {
                    e.stopPropagation();
                    cycleSlotKind(slot);
                });
            }

            // 3. 模型选择按钮
            const fileBtn = document.createElement("button");
            fileBtn.type = "button";
            fileBtn.className = "bz-omni-file" + (slot.file ? "" : " is-empty");
            const meta = KIND_META[slot.kind] || KIND_META.unet;
            fileBtn.textContent = slot.file ? shortFileName(slot.file) : (slot.on ? meta.placeholder : "已禁用 · 跳过不占显存");
            fileBtn.title = slot.file || meta.placeholder;
            fileBtn.addEventListener("click", (e) => {
                e.stopPropagation();
                openModelPicker(slot, fileBtn, e);
            });

            // 4. 行内参数区
            const paramsEl = document.createElement("div");
            paramsEl.className = "bz-omni-params";

            if (slot.kind === "unet") {
                const sel = document.createElement("select");
                sel.className = "bz-omni-sel";
                sel.title = "UNet 权重精度 / 剪枝类型";
                const dtypes = catalog.weight_dtypes || DEFAULT_WEIGHT_DTYPES;
                for (const dt of dtypes) {
                    const opt = document.createElement("option");
                    opt.value = dt;
                    opt.textContent = dt;
                    if ((slot.dtype || "default") === dt) opt.selected = true;
                    sel.appendChild(opt);
                }
                sel.addEventListener("change", (e) => {
                    e.stopPropagation();
                    slot.dtype = sel.value;
                    persistSlots();
                });
                paramsEl.appendChild(sel);
            } else if (slot.kind === "clip") {
                const sel = document.createElement("select");
                sel.className = "bz-omni-sel";
                sel.title = "CLIP 架构类型（默认自动识别）";
                const types = catalog.clip_types || FALLBACK_CLIP_TYPES;
                const guessed = slot.file ? inferClipType(slot.file, types) : "auto";
                if (isActive && (!slot.clip_type || slot.clip_type === "auto") && guessed !== "auto") {
                    autoClipNotes.push(guessed);
                }
                const autoOpt = document.createElement("option");
                autoOpt.value = "auto";
                autoOpt.textContent = guessed !== "auto" ? `自动·${guessed}` : "自动识别";
                if (!slot.clip_type || slot.clip_type === "auto") autoOpt.selected = true;
                sel.appendChild(autoOpt);

                for (const ct of types) {
                    const opt = document.createElement("option");
                    opt.value = ct;
                    opt.textContent = ct;
                    if (slot.clip_type === ct) opt.selected = true;
                    sel.appendChild(opt);
                }
                sel.addEventListener("change", (e) => {
                    e.stopPropagation();
                    slot.clip_type = sel.value;
                    render();
                    persistSlots();
                });

                const devBtn = document.createElement("button");
                devBtn.type = "button";
                const isCpu = slot.device === "cpu";
                devBtn.className = "bz-omni-dev" + (isCpu ? " is-cpu" : "");
                devBtn.textContent = isCpu ? "CPU" : "默认";
                devBtn.title = "点击切换 CLIP 加载设备（默认 / CPU）";
                devBtn.addEventListener("click", (e) => {
                    e.stopPropagation();
                    slot.device = isCpu ? "default" : "cpu";
                    render();
                    persistSlots();
                });

                paramsEl.append(sel, devBtn);
            } else if (slot.kind === "vae") {
                const tag = document.createElement("span");
                tag.className = "bz-omni-tag";
                tag.textContent = detectFormatTag(slot.file);
                paramsEl.appendChild(tag);
            } else if (slot.kind === "checkpoint") {
                const tag = document.createElement("span");
                tag.className = "bz-omni-tag is-ckpt-route";
                const fills = [];
                if (!coreOcc.has(0)) fills.push("模");
                if (!coreOcc.has(1)) fills.push("CLIP");
                if (!coreOcc.has(2)) fills.push("VAE");
                tag.textContent = fills.length ? `补齐 ${fills.join("/")}` : "已被独立覆盖";
                tag.title = "Checkpoint 自动补齐未被独立槽占用的核心输出口（模型 / CLIP / 视频VAE）";
                paramsEl.appendChild(tag);
            }

            // 5. 清空 / 删除按钮
            const isRemovable = slot.port >= 4 || slot.kind === "checkpoint";
            const delBtn = document.createElement("button");
            delBtn.type = "button";
            delBtn.className = "bz-omni-del";
            delBtn.textContent = "×";
            delBtn.title = isRemovable ? "移除此扩展槽" : "清空此槽已选模型";
            delBtn.addEventListener("click", (e) => {
                e.stopPropagation();
                if (isRemovable) {
                    slots.splice(idx, 1);
                } else {
                    slot.file = "";
                }
                render();
                persistSlots();
            });

            row.append(sw, kindBtn, fileBtn, paramsEl, delBtn);
            listEl.appendChild(row);
        }

        // 更新顶栏激活胶囊
        if (activeCount > 0) {
            statusPill.className = "bz-omni-status";
            statusPill.innerHTML = `<span class="bz-omni-status-dot"></span><span>${activeCount} 槽激活</span>`;
        } else {
            statusPill.className = "bz-omni-status is-idle";
            statusPill.innerHTML = `<span class="bz-omni-status-dot"></span><span>待选模型</span>`;
        }

        // 达到扩展上限时禁用非 Checkpoint 追加按钮
        const extraFull = getExtraSlotsCount(slots) >= MAX_EXTRA_SLOTS;
        for (const item of addButtons) {
            if (item.kind !== "checkpoint") {
                item.btn.disabled = extraFull;
                item.btn.title = extraFull ? `最多支持 ${MAX_EXTRA_SLOTS} 个扩展输出槽` : `追加一个扩展 ${KIND_META[item.kind].label} 槽位`;
            } else {
                item.btn.title = "追加 Checkpoint 整包槽（自动补齐空缺的模型 / CLIP / VAE 口）";
            }
        }

        // 更新底部控制台路由摘要
        const parts = [];
        if (activeCount === 0) {
            parts.push("点击任意槽位选择模型，可仅启 1 个独立运行，未选槽零显存跳过");
        } else {
            parts.push(`已就绪 ${activeCount} 槽`);
            if (autoClipNotes.length) parts.push(`智能识别 ${autoClipNotes[0]}`);
            if (ckptActive) parts.push("CKPT 自动补齐空缺口（独立槽优先覆盖）");
            const extraN = getExtraSlotsCount(slots);
            if (extraN > 0) parts.push(`含 ${extraN} 个扩展输出口`);
            parts.push("未启用槽位零显存跳过");
        }
        consoleMsg.textContent = parts.join(" · ");
    }

    // ── 双通道尺寸与高度推导（遵循节点开发铁律） ──
    const domWidget = node.addDOMWidget("omni_hub_ui", "omni_hub_ui", root, {
        serialize: false,
        hideOnZoom: false,
        getMinHeight: () => calcPanelHeight(slots.length),
    });

    domWidget.computeSize = (w) => [Math.max(MIN_WIDTH, w || DEFAULT_WIDTH), calcPanelHeight(slots.length)];
    domWidget.computeLayoutSize = () => {
        const h = calcPanelHeight(slots.length);
        return { minWidth: MIN_WIDTH, minHeight: h, maxHeight: h };
    };

    function fitNodeSize() {
        const targetW = Math.max(MIN_WIDTH, Number(node.properties.bzOmniWidth) || DEFAULT_WIDTH);
        const panelH = calcPanelHeight(slots.length);
        const slotCount = Math.max(4, node.outputs?.length || 4);
        const portHeaderH = Math.max(30, slotCount * 20 + 26);
        const targetH = Math.max(panelH + portHeaderH + 10, 280);
        node._bz_fixingW = true;
        try {
            node.setSize([targetW, targetH]);
        } finally {
            node._bz_fixingW = false;
        }
    }

    // onResize 宽度真值守卫（区分用户亲手拖边角 vs Vue/Alt复制压窄）
    const origOnResize = node.onResize;
    node.onResize = function (size) {
        if (origOnResize) origOnResize.apply(this, arguments);
        if (this._bz_fixingW) return;
        const isUserDragging = app.canvas?.resizing_node === this;
        if (isUserDragging) {
            const clampedW = Math.max(MIN_WIDTH, Math.round(size[0]));
            this.properties.bzOmniWidth = clampedW;
            if (size[0] < MIN_WIDTH) {
                this._bz_fixingW = true;
                try {
                    this.setSize([MIN_WIDTH, size[1]]);
                } finally {
                    this._bz_fixingW = false;
                }
            }
        } else {
            const wantW = Math.max(MIN_WIDTH, Number(this.properties.bzOmniWidth) || DEFAULT_WIDTH);
            if (Math.abs(size[0] - wantW) > 2) {
                fitNodeSize();
            }
        }
    };

    // onConfigure 刷新恢复（properties 优先，重算端口与高度）
    const origOnConfigure = node.onConfigure;
    node.onConfigure = function () {
        if (origOnConfigure) origOnConfigure.apply(this, arguments);
        const raw = this.properties?.bzOmniSlots ?? cfgWidget?.value;
        slots = normalizeSlots(raw);
        if (cfgWidget) cfgWidget.value = JSON.stringify(slots);
        syncNodeOutputs(this, slots);
        render();
        fitNodeSize();
        app.graph?.setDirtyCanvas?.(true, true);
    };

    // 初次挂载
    syncNodeOutputs(node, slots);
    render();
    fitNodeSize();

    // 异步拉取目录（拿到最新模型列表与全部 CLIPType 后静默刷新下拉）
    fetchCatalog(false).then((data) => {
        if (!data) return;
        catalog = data;
        render();
    });
}

app.registerExtension({
    name: "Banzhang.OmniModelLoader",
    async beforeRegisterNodeDef(nodeType, nodeData) {
        if (nodeData.name !== NODE_TYPE) return;
        const origOnNodeCreated = nodeType.prototype.onNodeCreated;
        nodeType.prototype.onNodeCreated = function () {
            const r = origOnNodeCreated?.apply(this, arguments);
            mountOmniPanel(this);
            return r;
        };
    },
});
