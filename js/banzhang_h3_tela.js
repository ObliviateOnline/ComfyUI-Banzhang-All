import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";
import { openTreePopup } from "./banzhang_lora_loader.js";

const TYPE = "BanZhang_H3TelaEngine";
const KEY = "bzTelaSettings";
const W_KEY = "bzTelaWidth";
const THEME_KEY = "bzTelaTheme";
const DEFAULT_W = 580;
const MIN_W = 300;
const NARROW_BP = 480;
const STAGES = ["一采", "二采", "三采"];
const RUN_EVENT = "banzhang.tela.run";
const RUNTIME_API = "/banzhang/tela_runtime";
const RECOMMENDED_RUNTIME = "v0.5.18";
const ACTIVE = new Set(["preparing", "running"]);
const TERMINAL = new Set(["success", "error", "cancelled"]);
const MAX_LORAS = 10;
const PROG_SEGMENTS = 20;

const CORE_FIELDS = {
  opt_mode: "优化模式（提速/显存/画质）",
  sampler: "采样器",
  scheduler: "调度器",
  steps: "采样步数",
  vram_budget: "显存预算",
  noise_seed_value: "随机种子",
  spark_topk: "稀疏保留比例",
  spark_warmup: "稀疏热身比例",
};
const STAGE_FIELDS = {
  scale_2: "倍率",
  denoise_2: "重绘",
  steps_2: "步数",
  scale_3: "倍率",
  denoise_3: "重绘",
  steps_3: "步数",
};
const ADV_FIELDS = {
  relay_mode: "阶段接力方式",
  cuda_graph: "CUDA Graph 加速",
  attn_quant: "注意力量化",
  qkv_chunk: "QKV 分片",
  upscaler: "内置超分（终采 2×）",
  quant_dit: "DiT 量化精度",
  window_frames: "长视频窗口帧数",
  window_overlap: "窗口重叠帧",
  window_blend: "窗口接缝融合",
  ref_tokens: "参考编码压缩",
  ref_cache: "参考特征缓存",
  facefix: "修脸增强（FaceFix）",
  spectral: "谱扩散提速（Spectral）",
  step_cache: "步缓存加速（Step Cache）",
  guidance: "画质引导（Guidance）",
  latent_upscaler: "潜空间放大（终采）",
  video_codec: "成片编码器（NVENC）",
};
const SIGMA_PRESETS = [
  ["", "自动调度（留空跟随步数）"],
  ["1.000, 0.890, 0.699, 0.392, 0.0", "4步 · 常用电影高清"],
  ["1.0, 0.972973, 0.923077, 0.8, 0.571429, 0.333333, 0.0", "6步 · Pika H3 Flex"],
  ["1.0, 0.968944, 0.905660, 0.705882, 0.0", "4步 · AnyFlow 2.0 Ref2VA"],
  ["1.0, 0.967742, 0.900000, 0.666667, 0.0", "4步 · AnyFlow 2.0 T2VA"],
  ["1.0, 0.990476, 0.965243, 0.923077, 0.8, 0.631579, 0.0", "6步 · Viggle Remake"],
];
const ASSETS = [
  ["text_encoder", "文本编码器（CLIP）", "text_encoders"],
  ["video_vae", "视频 VAE", "vae"],
  ["audio_vae", "音频 VAE", "vae"],
];

function element(tag, className, text) {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (text !== undefined && text !== "") el.textContent = text;
  return el;
}

function svgEl(tag, attrs = {}) {
  const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, String(v));
  return el;
}

function installStyle() {
  const existing = document.getElementById("bz-tela-style");
  if (existing) existing.remove();
  const style = element("style");
  style.id = "bz-tela-style";
  style.textContent = `
  .bz-tela-ui.bz-tela-ui {
    box-sizing:border-box; width:100%; height:auto; padding:10px;
    border-radius:12px; background:var(--bz-bg); color:var(--bz-ink);
    font:12.5px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
    color-scheme:light;
    --bz-bg:#f2f4f9; --bz-card:#ffffff; --bz-deep:#f5f7fc; --bz-surf:#ffffff; --bz-surf2:#f8f9fd;
    --bz-ink:#16181f; --bz-ink2:#4b5565; --bz-ink3:#768094;
    --bz-line:#e5e8f0; --bz-line2:#d5dbe7; --bz-shadow:0 1px 3px rgba(18,24,40,.05);
    --bz-accent:#5b6bff; --bz-accent-hi:#4a5af5; --bz-accent-soft:rgba(91,107,255,.10);
    --bz-accent-line:rgba(91,107,255,.45);
    --bz-lime:#a3e635; --bz-lime-ink:#1a2e05; --bz-lime-dot:#22c55e;
    --bz-dark:#16181f; --bz-dark-ink:#ffffff;
    --bz-ok:#16a34a; --bz-run:#d97706; --bz-err:#dc2626;
    --bz-seg-off:#e7ebf3;
  }
  .bz-tela-ui.bz-tela-ui[data-theme="dark"] {
    color-scheme:dark;
    --bz-bg:#14161d; --bz-card:#1d202a; --bz-deep:#171922; --bz-surf:#242836; --bz-surf2:#2a2f3f;
    --bz-ink:#f2f4f8; --bz-ink2:#a6afbf; --bz-ink3:#7e8799;
    --bz-line:rgba(255,255,255,.08); --bz-line2:rgba(255,255,255,.15); --bz-shadow:0 2px 6px rgba(0,0,0,.22);
    --bz-accent:#6366f1; --bz-accent-hi:#818cf8; --bz-accent-soft:rgba(99,102,241,.18);
    --bz-accent-line:rgba(99,102,241,.55);
    --bz-lime:#a3e635; --bz-lime-ink:#142605; --bz-lime-dot:#4ade80;
    --bz-dark:#6366f1; --bz-dark-ink:#ffffff;
    --bz-ok:#4ade80; --bz-run:#fbbf24; --bz-err:#f87171;
    --bz-seg-off:#282c3a;
  }
  .bz-tela-ui * { box-sizing:border-box; }
  .bz-tela-ui [hidden] { display:none !important; }
  .bz-tela-ui :focus-visible { outline:2px solid var(--bz-accent); outline-offset:1px; }

  /* 顶栏 */
  .bz-tela-head { display:flex; align-items:center; justify-content:space-between; gap:8px;
    padding:0 2px 9px; flex-wrap:wrap; }
  .bz-tela-head-l, .bz-tela-head-r { display:flex; align-items:center; gap:6px; min-width:0; flex-wrap:wrap; }
  .bz-tela-pill { display:inline-flex; align-items:center; gap:5px; min-height:26px; padding:3px 10px;
    border:1px solid var(--bz-line2); border-radius:999px; background:var(--bz-card);
    color:var(--bz-ink2); font:inherit; font-size:11.5px; cursor:pointer;
    box-shadow:var(--bz-shadow); transition:border-color .15s, background .15s; }
  .bz-tela-pill:hover { border-color:var(--bz-accent-line); color:var(--bz-ink); }
  .bz-tela-pill b { color:var(--bz-ink); font-weight:650; }
  .bz-tela-pill-hex { color:var(--bz-accent); font-size:12px; line-height:1; }
  .bz-tela-pill-caret { color:var(--bz-ink3); font-size:10px; }
  .bz-tela-state-pill { display:inline-flex; align-items:center; gap:5px; min-height:26px; padding:3px 10px;
    border-radius:999px; font-size:11.5px; font-weight:600; white-space:nowrap;
    background:var(--bz-card); border:1px solid var(--bz-line2); color:var(--bz-ink2); }
  .bz-tela-state-pill::before { content:""; width:6px; height:6px; border-radius:50%; background:var(--bz-ink3); }
  .bz-tela-state-pill[data-ready="true"] { background:var(--bz-lime); border-color:transparent; color:var(--bz-lime-ink); }
  .bz-tela-state-pill[data-ready="true"]::before { background:#15803d; }
  .bz-tela-theme-btn { display:inline-flex; align-items:center; gap:4px; min-height:26px; padding:3px 9px;
    border:1px solid var(--bz-line2); border-radius:999px; background:var(--bz-card);
    color:var(--bz-ink2); font:inherit; font-size:11.5px; cursor:pointer; box-shadow:var(--bz-shadow); }
  .bz-tela-theme-btn:hover { border-color:var(--bz-accent-line); color:var(--bz-ink); }

  /* 卡片与双栏布局 */
  .bz-tela-card { background:var(--bz-card); border:1px solid var(--bz-line); border-radius:12px;
    padding:10px 11px; box-shadow:var(--bz-shadow); min-width:0; }
  .bz-tela-card-h { display:flex; align-items:center; justify-content:space-between; gap:6px;
    margin-bottom:8px; }
  .bz-tela-card-t { font-size:12px; font-weight:700; color:var(--bz-ink); letter-spacing:.01em; }
  .bz-tela-card-sub { font-size:11px; color:var(--bz-ink3); }
  .bz-tela-cols { display:grid; grid-template-columns:minmax(0,1.06fr) minmax(0,.94fr); gap:10px; align-items:stretch; }
  .bz-tela-ui.is-narrow .bz-tela-cols { grid-template-columns:minmax(0,1fr); align-items:start; }
  .bz-tela-col { display:flex; flex-direction:column; gap:10px; min-width:0; }
  .bz-tela-ui:not(.is-narrow) .bz-tela-col > .bz-tela-card:last-child { flex:1; display:flex; flex-direction:column; }

  /* 引擎与配置体检卡（呼应参考图右下角健康卡） */
  .bz-tela-health-pill { display:inline-flex; align-items:center; padding:1px 8px; border-radius:999px;
    font-size:10.5px; font-weight:700; white-space:nowrap;
    background:var(--bz-deep); border:1px solid var(--bz-line2); color:var(--bz-ink2); }
  .bz-tela-health-pill[data-tone="ok"] { background:var(--bz-lime); border-color:transparent; color:var(--bz-lime-ink); }
  .bz-tela-health-pill[data-tone="warn"] { background:rgba(220,38,38,.14); border-color:rgba(220,38,38,.38); color:var(--bz-err); }
  .bz-tela-health-rows { display:grid; gap:6px; }
  .bz-tela-health-row { display:grid; grid-template-columns:auto minmax(0,1fr); align-items:baseline; gap:8px;
    font-size:11.5px; line-height:1.4; }
  .bz-tela-health-k { color:var(--bz-ink3); white-space:nowrap; }
  .bz-tela-health-v { color:var(--bz-ink); font-weight:600; text-align:right; overflow:hidden;
    text-overflow:ellipsis; white-space:nowrap; font-variant-numeric:tabular-nums; }
  .bz-tela-health-v[data-tone="ok"] { color:var(--bz-ok); }
  .bz-tela-health-v[data-tone="warn"] { color:var(--bz-err); }
  .bz-tela-health-v[data-tone="muted"] { color:var(--bz-ink3); font-weight:500; }
  .bz-tela-health-warn { margin-top:8px; padding:6px 8px; border-radius:8px; font-size:11px; line-height:1.45;
    background:rgba(220,38,38,.10); border:1px solid rgba(220,38,38,.32); color:var(--bz-err); }
  .bz-tela-health-foot { margin-top:auto; padding-top:8px; border-top:1px solid var(--bz-line);
    font-size:10.5px; color:var(--bz-ink3); line-height:1.4; }

  /* 引擎管理抽屉 */
  .bz-tela-mgr { margin-bottom:10px; background:var(--bz-card); border:1px solid var(--bz-line2);
    border-radius:12px; padding:10px 11px; box-shadow:var(--bz-shadow); }
  .bz-tela-runtime-tools { display:flex; flex-wrap:wrap; gap:6px; align-items:center; margin:6px 0 4px; }
  .bz-tela-runtime-info { color:var(--bz-ink2); font-size:11px; overflow-wrap:anywhere; }
  .bz-tela-runtime-info[data-error="true"] { color:var(--bz-err); }
  .bz-tela-runtime-progress { width:100%; height:6px; accent-color:var(--bz-accent); margin-top:4px; }
  .bz-tela-manual { margin:6px 0 2px; padding:6px 9px; background:var(--bz-deep);
    border:1px solid var(--bz-line); border-radius:8px; }
  .bz-tela-manual-body { display:grid; gap:6px; padding-top:4px; }
  .bz-tela-manual-url { color:var(--bz-accent); font-size:11px; overflow-wrap:anywhere; text-decoration:none; }
  .bz-tela-manual-url:hover { text-decoration:underline; }
  .bz-tela-manual-tools { display:flex; flex-wrap:wrap; gap:6px; }
  .bz-tela-manual-steps { margin:0; padding-left:17px; display:grid; gap:3px; color:var(--bz-ink2); font-size:11px; }

  /* 三采管线阶梯块 */
  .bz-tela-track { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:6px; }
  .bz-tela-cell { position:relative; min-width:0; padding:11px 6px 9px; text-align:center; cursor:pointer;
    background:var(--bz-deep); border:1px solid var(--bz-line2); border-radius:10px; color:var(--bz-ink2);
    font:inherit; transition:background .15s, border-color .15s, color .15s, transform .1s; overflow:hidden; }
  .bz-tela-cell:hover:not(:disabled) { border-color:var(--bz-accent-line); }
  .bz-tela-cell-nm { display:block; font-size:13.5px; font-weight:700; color:var(--bz-ink); margin-bottom:2px; }
  .bz-tela-cell-meta { display:block; font-size:10.5px; color:var(--bz-ink3); white-space:nowrap;
    overflow:hidden; text-overflow:ellipsis; font-variant-numeric:tabular-nums; }
  .bz-tela-cell.on { background:var(--bz-accent-soft); border-color:var(--bz-accent-line); }
  .bz-tela-cell.on .bz-tela-cell-nm { color:var(--bz-accent-hi); }
  .bz-tela-cell.cut { background:var(--bz-accent); border-color:var(--bz-accent); color:#ffffff;
    box-shadow:0 3px 10px rgba(91,107,255,.28); }
  .bz-tela-cell.cut .bz-tela-cell-nm,
  .bz-tela-cell.cut .bz-tela-cell-meta { color:#ffffff; }
  .bz-tela-cell.cut .bz-tela-cell-meta { opacity:.88; }
  .bz-tela-cell.off { opacity:.46; }
  .bz-tela-cell:disabled { cursor:default; }
  .bz-tela-cell-prog { position:absolute; left:0; bottom:0; height:3px; width:0; background:var(--bz-lime); }
  .bz-tela-cell-tag { position:absolute; top:2px; right:3px; font-size:8.5px; font-weight:700; line-height:1.2;
    padding:0 4px; border-radius:4px; background:var(--bz-lime); color:var(--bz-lime-ink); }

  /* 二/三采参数双仓 */
  .bz-tela-stage-params { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:6px; margin-top:8px; }
  .bz-tela-sp { min-width:0; background:var(--bz-deep); border:1px solid var(--bz-line); border-radius:9px;
    padding:7px 8px; }
  .bz-tela-sp-h { display:flex; align-items:center; justify-content:space-between; gap:4px;
    font-size:11px; font-weight:700; color:var(--bz-ink2); margin-bottom:5px; }
  .bz-tela-sp-mult { font-size:10.5px; font-weight:600; color:var(--bz-accent); font-variant-numeric:tabular-nums; }
  .bz-tela-sp-grid { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:4px; }
  .bz-tela-sp-item { display:flex; flex-direction:column; gap:2px; min-width:0; }
  .bz-tela-sp-item > span { font-size:10px; color:var(--bz-ink3); }
  .bz-tela-sp-item input { width:100%; min-width:0; padding:3px 2px; text-align:center; font-size:11.5px;
    font-variant-numeric:tabular-nums; background:var(--bz-card); color:var(--bz-ink);
    border:1px solid var(--bz-line2); border-radius:6px; font-family:inherit; -moz-appearance:textfield; appearance:textfield; }
  .bz-tela-sp-item input::-webkit-outer-spin-button,
  .bz-tela-sp-item input::-webkit-inner-spin-button { -webkit-appearance:none; margin:0; }

  /* 模型与 LoRA */
  .bz-tela-file-btn { display:grid; grid-template-columns:minmax(0,1fr) auto; align-items:center; gap:6px;
    width:100%; min-width:0; min-height:32px; padding:6px 10px; text-align:left; color:var(--bz-ink);
    background:var(--bz-deep); border:1px solid var(--bz-line2); border-radius:8px; font:inherit; cursor:pointer; }
  .bz-tela-file-btn:hover { border-color:var(--bz-accent-line); }
  .bz-tela-file-btn.primary { background:var(--bz-surf2); border-color:var(--bz-accent-line); font-weight:600; }
  .bz-tela-file-name { min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
  .bz-tela-file-arrow { color:var(--bz-ink3); font-size:11px; }
  .bz-tela-lora-list { display:grid; gap:6px; margin-top:8px; }
  .bz-tela-lora-row { display:grid; grid-template-columns:auto minmax(0,1fr) 50px 24px; align-items:center; gap:6px;
    padding:4px 6px; border:1px solid var(--bz-line); border-radius:9px; background:var(--bz-deep); }
  .bz-tela-switch { appearance:none; -webkit-appearance:none; width:30px; height:17px; border-radius:999px;
    background:var(--bz-line2); position:relative; cursor:pointer; margin:0; transition:background .15s; flex-shrink:0; }
  .bz-tela-switch::after { content:""; position:absolute; top:2px; left:2px; width:13px; height:13px;
    border-radius:50%; background:#ffffff; box-shadow:0 1px 2px rgba(0,0,0,.22); transition:transform .15s; }
  .bz-tela-switch:checked { background:var(--bz-accent); }
  .bz-tela-switch:checked::after { transform:translateX(13px); }
  .bz-tela-lora-row .bz-tela-file-btn { min-height:26px; padding:3px 7px; font-size:11.5px;
    background:var(--bz-card); border-color:transparent; }
  .bz-tela-lora-row .bz-tela-file-btn:hover { border-color:var(--bz-accent-line); }
  .bz-tela-lora-row input[type="number"] { width:50px; padding:3px 5px; text-align:right; font-size:11.5px;
    font-variant-numeric:tabular-nums; background:var(--bz-card); color:var(--bz-ink);
    border:1px solid var(--bz-line2); border-radius:6px; font-family:inherit; }
  .bz-tela-lora-del { width:24px; height:24px; padding:0; border:0; border-radius:6px; background:transparent;
    color:var(--bz-ink3); font-size:15px; line-height:1; cursor:pointer; }
  .bz-tela-lora-del:hover { color:var(--bz-err); background:rgba(220,38,38,.12); }
  .bz-tela-asset-bar { display:flex; align-items:center; justify-content:space-between; gap:6px; margin-top:8px; }
  .bz-tela-add { padding:4px 10px; border:1px dashed var(--bz-accent-line); border-radius:999px;
    background:transparent; color:var(--bz-accent); font:inherit; font-size:11.5px; font-weight:600; cursor:pointer; }
  .bz-tela-add:hover:not(:disabled) { background:var(--bz-accent-soft); }
  .bz-tela-add:disabled { opacity:.45; cursor:default; }
  .bz-tela-disclose { display:inline-flex; align-items:center; justify-content:space-between; gap:6px;
    padding:4px 8px; border:1px solid var(--bz-line); border-radius:8px; background:var(--bz-deep);
    color:var(--bz-ink2); font:inherit; font-size:11.5px; cursor:pointer; }
  .bz-tela-disclose:hover { border-color:var(--bz-accent-line); color:var(--bz-ink); }
  .bz-tela-disclose.full { width:100%; margin-top:8px; padding:6px 9px; }
  .bz-tela-sub-body { display:grid; gap:7px; margin-top:8px; padding-top:8px; border-top:1px solid var(--bz-line); }
  .bz-tela-model-fld { display:grid; gap:4px; min-width:0; }
  .bz-tela-model-fld > span { font-size:11px; color:var(--bz-ink3); }

  /* 采样核心与控件 */
  .bz-tela-grid { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:7px 8px; }
  .bz-tela-fld { display:flex; flex-direction:column; gap:3px; min-width:0; }
  .bz-tela-fld > span { font-size:11px; color:var(--bz-ink3); }
  .bz-tela-full { grid-column:1 / -1; }
  .bz-tela-fld select, .bz-tela-fld input {
    width:100%; min-width:0; padding:5px 8px; font:inherit; font-size:12px;
    font-variant-numeric:tabular-nums; background:var(--bz-deep); color:var(--bz-ink);
    border:1px solid var(--bz-line2); border-radius:8px; text-overflow:ellipsis; }
  .bz-tela-fld select:hover, .bz-tela-fld input:hover { border-color:var(--bz-accent-line); }
  .bz-tela-fld input:disabled { opacity:.6; cursor:not-allowed; }
  .bz-tela-seed-wrap { display:grid; grid-template-columns:minmax(0,1fr) auto; gap:5px; align-items:center; }
  .bz-tela-seed-btn { min-width:28px; height:28px; padding:0 7px; border:1px solid var(--bz-line2);
    border-radius:8px; background:var(--bz-deep); color:var(--bz-ink2); font:inherit; font-size:12px; cursor:pointer; }
  .bz-tela-seed-btn:hover { border-color:var(--bz-accent-line); color:var(--bz-accent); }
  .bz-tela-segment { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:3px; padding:3px;
    background:var(--bz-deep); border:1px solid var(--bz-line); border-radius:9px; }
  .bz-tela-segment button { min-height:25px; padding:3px 6px; border:0; border-radius:7px;
    background:transparent; color:var(--bz-ink2); font:inherit; font-size:11.5px; font-weight:600;
    cursor:pointer; white-space:nowrap; transition:background .15s, color .15s; }
  .bz-tela-segment button[aria-pressed="true"] { background:var(--bz-dark); color:var(--bz-dark-ink); }
  .bz-tela-action { min-height:26px; padding:3px 9px; border:1px solid var(--bz-line2); border-radius:7px;
    color:var(--bz-ink); background:var(--bz-deep); font:inherit; font-size:11.5px; cursor:pointer; }
  .bz-tela-action:hover:not(:disabled) { border-color:var(--bz-accent-line); }
  .bz-tela-action:disabled { opacity:.45; cursor:default; }

  /* Sigma 真实衰减曲线微图 */
  .bz-tela-sigma-box { display:grid; gap:7px; }
  .bz-tela-chart-wrap { position:relative; background:var(--bz-deep); border:1px solid var(--bz-line);
    border-radius:9px; padding:6px 8px 4px; }
  .bz-tela-chart-head { display:flex; align-items:center; justify-content:space-between; gap:6px;
    font-size:10.5px; color:var(--bz-ink3); margin-bottom:2px; font-variant-numeric:tabular-nums; }
  .bz-tela-chart-head b { color:var(--bz-accent); font-weight:650; }
  .bz-tela-chart-head[data-err="true"] b { color:var(--bz-err); }
  .bz-tela-chart-svg { display:block; width:100%; height:62px; overflow:visible; }

  /* 底部通栏：渲染控制台 */
  .bz-tela-run { margin-top:10px; background:var(--bz-card); border:1px solid var(--bz-line);
    border-radius:12px; padding:9px 11px; box-shadow:var(--bz-shadow); }
  .bz-tela-run-top { display:flex; align-items:center; justify-content:space-between; gap:8px; flex-wrap:wrap; }
  .bz-tela-run-l { display:flex; align-items:center; gap:7px; min-width:0; }
  .bz-tela-run-prompt { display:inline-flex; align-items:center; gap:5px; font-size:12px;
    font-weight:700; color:var(--bz-ink); white-space:nowrap; }
  .bz-tela-run-prompt code { font-family:ui-monospace,SFMono-Regular,Consolas,monospace;
    font-size:11.5px; color:var(--bz-accent); font-weight:700; }
  .bz-tela-run-badge { display:inline-flex; align-items:center; padding:1px 8px; border-radius:999px;
    font-size:11px; font-weight:650; background:var(--bz-deep); color:var(--bz-ink2);
    border:1px solid var(--bz-line2); white-space:nowrap; }
  .bz-tela-run[data-state="running"] .bz-tela-run-badge,
  .bz-tela-run[data-state="preparing"] .bz-tela-run-badge { background:var(--bz-lime); border-color:transparent; color:var(--bz-lime-ink); }
  .bz-tela-run[data-state="success"] .bz-tela-run-badge { background:rgba(22,163,74,.14); border-color:rgba(22,163,74,.35); color:var(--bz-ok); }
  .bz-tela-run[data-state="error"] .bz-tela-run-badge { background:rgba(220,38,38,.14); border-color:rgba(220,38,38,.35); color:var(--bz-err); }
  .bz-tela-run-times { display:flex; align-items:baseline; gap:10px; flex-wrap:wrap;
    font-size:11px; color:var(--bz-ink3); font-variant-numeric:tabular-nums; }
  .bz-tela-run-times strong { color:var(--bz-ink); font-weight:650; margin-left:3px; }
  .bz-tela-segbar { display:grid; grid-template-columns:repeat(20,minmax(0,1fr)); gap:3px; margin:8px 0 6px; }
  .bz-tela-seg { height:7px; border-radius:2.5px; background:var(--bz-seg-off); transition:background .2s; }
  .bz-tela-seg.lit-g { background:#22c55e; }
  .bz-tela-seg.lit-b { background:#5b6bff; }
  .bz-tela-seg.lit-c { background:#38bdf8; }
  .bz-tela-seg.lit-o { background:#f59e0b; }
  .bz-tela-seg.lit-err { background:#ef4444; }
  .bz-tela-log { font-family:ui-monospace,SFMono-Regular,Consolas,monospace; font-size:11px;
    color:var(--bz-ink3); white-space:nowrap; overflow:hidden; text-overflow:ellipsis; min-height:16px; }
  `;
  document.head.append(style);
}

function fieldControl(name, widget) {
  const options = widget.options?.values;
  if (Array.isArray(options)) {
    const select = element("select");
    for (const value of options) {
      const text = String(value);
      const label = name === "scheduler" ? `位移 ${text}` : text;
      const opt = element("option", "", label);
      opt.value = text;
      opt.title = text;
      select.append(opt);
    }
    return select;
  }
  const input = element("input");
  if (name === "custom_sigmas") {
    input.type = "text";
    input.placeholder = "自定义序列，如 1, 0.8, 0.4, 0";
    input.title = "严格递减，以 0 结尾。自定义曲线决定基础采样步数。";
    return input;
  }
  input.type = "number";
  for (const key of ["min", "max"]) {
    if (Number.isFinite(widget.options?.[key])) input[key] = widget.options[key];
  }
  const step = widget.options?.step2;
  const isInt = name === "steps" || name === "steps_2" || name === "steps_3"
    || name === "noise_seed_value" || name === "window_frames" || name === "window_overlap";
  input.step = isInt ? "1" : Number.isFinite(step) && step > 0 ? String(step) : "any";
  if (name === "steps_2" || name === "steps_3") {
    input.placeholder = "0";
    input.title = "0 表示跟随一采步数与 Sigma 曲线；填正整数则本采按该步数独立运行。";
  } else if (name === "window_frames") {
    input.placeholder = "0=自动";
    input.title = "0 表示由引擎自动决定；长视频可填窗口帧数（如 124）以平稳显存生成。";
  }
  return input;
}

function filePicker(widget, readValue, onPick, { label, emptyValue, folder, accessibleName, hideExtension, emptyLabel }) {
  const button = element("button", "bz-tela-file-btn");
  button.type = "button";
  button.setAttribute("aria-label", accessibleName || `选择${label}`);
  const name = element("span", "bz-tela-file-name");
  const arrow = element("span", "bz-tela-file-arrow", "▾");
  arrow.setAttribute("aria-hidden", "true");
  button.append(name, arrow);
  let close = () => {};
  const files = () => widget.options?.values || [];
  button.onclick = event => {
    const options = files();
    close = openTreePopup(button, options.some(value => value !== emptyValue) ? options : [], readValue(), value => {
      onPick(value);
      paint();
      button.focus();
    }, event, {
      placeholder: `搜索${label}名称或目录`,
      emptyMessage: `未找到${label}，请检查 ComfyUI 的 models/${folder} 目录。`,
      labels: new Map([[emptyValue, emptyLabel || "清除选择"]]),
      wrapFileNames: true,
    });
  };
  function paint() {
    const path = readValue();
    const selected = path && path !== emptyValue;
    const filename = selected ? path.split(/[\\/]/).at(-1) : (emptyLabel || `选择${label}`);
    const display = hideExtension ? filename.replace(/\.safetensors$/i, "") : filename;
    const missing = selected && !files().includes(path);
    name.textContent = missing ? `文件缺失：${display}` : display;
    button.title = selected ? path : (emptyLabel || `选择${label}`);
  }
  return { button, paint, close: () => close() };
}

function modelPicker(widget, onPick, { label = "底模", emptyValue = "关闭", folder = "diffusion_models",
  emptyLabel, primary = false, hideLabel = false } = {}) {
  const view = element("div", "bz-tela-model-fld");
  const picker = filePicker(widget, () => widget.value, onPick, {
    label, emptyValue, folder, hideExtension: true, emptyLabel,
  });
  if (primary) picker.button.classList.add("primary");
  if (!hideLabel) view.append(element("span", "", label));
  view.append(picker.button);
  return { view, paint: picker.paint, close: picker.close };
}

function loraPanel(widgets, write, assetsToggle) {
  const list = element("div", "bz-tela-lora-list");
  list.setAttribute("aria-label", "LoRA 列表");
  const bar = element("div", "bz-tela-asset-bar");
  const add = element("button", "bz-tela-add", "＋ 添加 LoRA");
  add.type = "button";
  bar.append(add, assetsToggle);

  let rows = [], renderedRaw;
  const pickers = [];
  const close = () => pickers.forEach(picker => picker.close());
  const rawValue = key => widgets.get(key).value;
  function save(rebuild = false) {
    const value = JSON.stringify(rows);
    if (!rebuild) renderedRaw = value;
    write("lora_stack", value);
  }
  add.onclick = () => {
    if (rows.length >= MAX_LORAS) return;
    rows.push({ on: false, file: "无", strength: 1 });
    save(true);
  };
  function paint() {
    const raw = rawValue("lora_stack");
    const displayKey = raw || JSON.stringify([rawValue("lora"), rawValue("strength")]);
    if (renderedRaw === displayKey) return;
    renderedRaw = displayKey;
    if (raw) {
      try {
        const parsed = JSON.parse(raw);
        rows = Array.isArray(parsed) ? parsed.filter(row => row && typeof row === "object") : [];
      } catch {
        rows = [];
      }
    } else {
      const file = rawValue("lora");
      rows = file && file !== "无" ? [{ on: true, file, strength: rawValue("strength") }] : [];
    }
    close();
    pickers.length = 0;
    list.replaceChildren();
    list.hidden = rows.length === 0;
    add.disabled = rows.length >= MAX_LORAS;
    rows.forEach((row, index) => {
      const item = element("div", "bz-tela-lora-row");
      const on = element("input", "bz-tela-switch");
      on.type = "checkbox";
      on.checked = Boolean(row.on);
      on.setAttribute("aria-label", `启用第 ${index + 1} 条 LoRA`);
      on.onchange = () => { row.on = on.checked; save(); };
      const file = filePicker(widgets.get("lora"), () => row.file, value => {
        if (!row.file || row.file === "无" || value === "无") {
          row.on = on.checked = value !== "无";
        }
        row.file = value;
        save();
      }, { label: "LoRA", emptyValue: "无", folder: "loras",
           accessibleName: `第 ${index + 1} 条 LoRA 文件` });
      file.paint();
      pickers.push(file);
      const strength = fieldControl("strength", widgets.get("strength"));
      strength.step = "any";
      strength.value = row.strength;
      strength.setAttribute("aria-label", `第 ${index + 1} 条 LoRA 强度`);
      strength.onchange = () => {
        if (Number.isFinite(strength.valueAsNumber) && strength.checkValidity()) {
          row.strength = strength.valueAsNumber;
          save();
        } else strength.value = row.strength;
      };
      strength.onkeydown = e => { if (e.key === "Enter") strength.blur(); };
      const remove = element("button", "bz-tela-lora-del", "×");
      remove.type = "button";
      remove.setAttribute("aria-label", `删除第 ${index + 1} 条 LoRA`);
      remove.onclick = () => { rows.splice(index, 1); save(true); };
      item.append(on, file.button, strength, remove);
      list.append(item);
    });
  }
  return { list, bar, paint, close };
}

function shortTime(value) {
  if (!Number.isFinite(value)) return "—";
  const seconds = Math.max(0, Math.floor(value));
  return Math.floor(seconds / 60) + ":" + String(seconds % 60).padStart(2, "0");
}

function inspectModelFormat(name) {
  const s = String(name || "").trim();
  if (!s || s === "关闭" || s === "无") {
    return { label: "未选择底模", tone: "muted", warn: "" };
  }
  const low = s.toLowerCase();
  if (/(?:^|[_\-.])w6a8(?:$|[_\-.])|6bit/.test(low) || (/gptq/.test(low) && !/w4|int4|nvfp4/.test(low))) {
    return {
      label: "W6A8 · Tela 暂不支持",
      tone: "warn",
      warn: "当前底模为 W6A8 6-bit 打包格式，Tela 原生暂不支持，请更换 INT8 / BF16 / W4A8 / NVFP4 底模。",
    };
  }
  if (/nvfp4a8/.test(low)) return { label: "NVFP4A8 · 原生兼容", tone: "ok", warn: "" };
  if (/nvfp4/.test(low)) return { label: "NVFP4 · 原生兼容", tone: "ok", warn: "" };
  if (/w4a8/.test(low)) return { label: "W4A8 · 原生兼容", tone: "ok", warn: "" };
  if (/w4a4/.test(low)) return { label: "W4A4 · 原生兼容", tone: "ok", warn: "" };
  if (/(?:^|[_\-.])int4(?:$|[_\-.])/.test(low)) return { label: "INT4 · 原生兼容", tone: "ok", warn: "" };
  if (/(?:^|[_\-.])(int8|w8a8)(?:$|[_\-.])/.test(low)) return { label: "INT8 · 原生兼容", tone: "ok", warn: "" };
  if (/(?:^|[_\-.])bf16(?:$|[_\-.])/.test(low)) return { label: "BF16 · 原生兼容", tone: "ok", warn: "" };
  return { label: "自动识别（默认 INT8）", tone: "ok", warn: "" };
}

function parseCustomSigmas(raw) {
  const text = String(raw || "").trim();
  if (!text) return { mode: "auto", values: null, valid: true };
  const values = text.split(/[\s,，]+/).filter(Boolean).map(Number);
  const valid = values.length >= 2 && values.length <= 81 && values.at(-1) === 0
    && values.every((v, i) => Number.isFinite(v) && v >= 0 && v <= 1 && (!i || v < values[i - 1]));
  return { mode: "custom", values, valid };
}

function computeAutoSigmas(steps, scheduler) {
  const n = Math.max(1, Math.min(80, Math.round(Number(steps) || 4)));
  const shiftStr = String(scheduler || "12/3");
  const m = shiftStr.match(/^(\d+(?:\.\d+)?)\s*\/\s*(\d+(?:\.\d+)?)$/);
  const shift = m ? Math.max(0.2, Number(m[1]) / Math.max(0.1, Number(m[2]))) : 3.0;
  const out = [];
  for (let i = 0; i <= n; i++) {
    const t = 1 - i / n;
    const s = t === 0 ? 0 : (shift * t) / (1 + (shift - 1) * t);
    out.push(Number(s.toFixed(4)));
  }
  return out;
}

function sigmaChart() {
  const wrap = element("div", "bz-tela-chart-wrap");
  const head = element("div", "bz-tela-chart-head");
  const left = element("span", "", "Sigma 衰减曲线");
  const badge = element("b", "", "");
  head.append(left, badge);
  const svg = svgEl("svg", { class: "bz-tela-chart-svg", viewBox: "0 0 220 62", preserveAspectRatio: "none" });
  wrap.append(head, svg);

  function paint(customRaw, steps, scheduler) {
    const parsed = parseCustomSigmas(customRaw);
    svg.replaceChildren();
    const padL = 22, padR = 6, padT = 6, padB = 10;
    const W = 220 - padL - padR;
    const H = 62 - padT - padB;

    // 淡参考网格
    for (const frac of [0, 0.5, 1]) {
      const y = padT + H * frac;
      svg.append(svgEl("line", {
        x1: padL, y1: y, x2: padL + W, y2: y,
        stroke: "currentColor", "stroke-opacity": "0.10", "stroke-width": "1",
      }));
      const lbl = svgEl("text", {
        x: padL - 4, y: y + 3, "text-anchor": "end",
        fill: "currentColor", "fill-opacity": "0.45", "font-size": "8",
      });
      lbl.textContent = (1 - frac).toFixed(1);
      svg.append(lbl);
    }

    if (parsed.mode === "custom" && !parsed.valid) {
      head.dataset.err = "true";
      badge.textContent = "格式无效（需递减并以 0 结尾）";
      return;
    }
    head.dataset.err = "false";
    const values = parsed.mode === "custom" ? parsed.values : computeAutoSigmas(steps, scheduler);
    const stepCount = Math.max(1, values.length - 1);
    badge.textContent = parsed.mode === "custom"
      ? `自定义 · ${stepCount} 步`
      : `位移 ${scheduler} · ${stepCount} 步`;

    const pts = values.map((v, i) => {
      const x = padL + (i / stepCount) * W;
      const y = padT + (1 - Math.max(0, Math.min(1, v))) * H;
      return [x, y];
    });

    const gradId = `bz-sg-${Math.random().toString(36).slice(2, 8)}`;
    const defs = svgEl("defs");
    const lg = svgEl("linearGradient", { id: gradId, x1: "0", y1: "0", x2: "0", y2: "1" });
    lg.append(svgEl("stop", { offset: "0%", "stop-color": "var(--bz-accent)", "stop-opacity": "0.28" }));
    lg.append(svgEl("stop", { offset: "100%", "stop-color": "var(--bz-accent)", "stop-opacity": "0.02" }));
    defs.append(lg);
    svg.append(defs);

    const areaPath = `M ${pts[0][0]},${padT + H} `
      + pts.map(([x, y]) => `L ${x.toFixed(1)},${y.toFixed(1)}`).join(" ")
      + ` L ${pts.at(-1)[0].toFixed(1)},${padT + H} Z`;
    svg.append(svgEl("path", { d: areaPath, fill: `url(#${gradId})` }));

    const linePath = pts.map(([x, y], i) => `${i ? "L" : "M"} ${x.toFixed(1)},${y.toFixed(1)}`).join(" ");
    svg.append(svgEl("path", {
      d: linePath, fill: "none", stroke: "var(--bz-accent)",
      "stroke-width": "2", "stroke-linecap": "round", "stroke-linejoin": "round",
    }));

    if (pts.length <= 16) {
      for (const [x, y] of pts) {
        svg.append(svgEl("circle", {
          cx: x.toFixed(1), cy: y.toFixed(1), r: "2.3",
          fill: "var(--bz-card)", stroke: "var(--bz-accent)", "stroke-width": "1.5",
        }));
      }
    }
  }
  return { view: wrap, paint };
}

function engineManager() {
  const chip = element("button", "bz-tela-pill");
  chip.type = "button";
  chip.setAttribute("aria-expanded", "false");
  chip.setAttribute("aria-label", "Tela 引擎版本与管理");
  const versionTag = element("b", "", "");
  const versionState = element("span", "", "读取中");
  chip.append(
    element("span", "bz-tela-pill-hex", "⬡"),
    versionTag,
    versionState,
    element("span", "bz-tela-pill-caret", "▾"),
  );

  const view = element("section", "bz-tela-mgr");
  view.hidden = true;
  const tools = element("div", "bz-tela-runtime-tools");
  const install = element("button", "bz-tela-action", "安装 Tela");
  const check = element("button", "bz-tela-action", "检查更新");
  for (const button of [install, check]) button.type = "button";
  tools.append(install, check);

  const manual = element("section", "bz-tela-manual");
  const manualToggle = element("button", "bz-tela-disclose full");
  manualToggle.type = "button";
  const manualCaret = element("span", "", "▾");
  manualToggle.append(element("span", "", "手动下载（网络慢时更稳）"), manualCaret);
  const manualBody = element("div", "bz-tela-manual-body");
  const manualLink = element("a", "bz-tela-manual-url");
  manualLink.target = "_blank";
  manualLink.rel = "noreferrer";
  const manualMeta = element("div", "bz-tela-runtime-info");
  const manualTools = element("div", "bz-tela-manual-tools");
  const copy = element("button", "bz-tela-action", "复制地址");
  copy.type = "button";
  manualTools.append(copy);
  const steps = element("ol", "bz-tela-manual-steps");
  for (const text of [
    "用浏览器或下载工具取这个官方安装包，下载工具能断点续传，比节点内下载更抗断网。",
    "把 zip 解压到上方「安装位置」目录里的版本号文件夹（例如 v0.5.25，内含 bin/tela.exe）。",
    "点「检查更新」或刷新页面后即自动启用最新版。",
  ]) steps.append(element("li", "", text));
  manualBody.append(manualLink, manualMeta, manualTools, steps);
  manual.append(manualToggle, manualBody);
  manual.hidden = manualBody.hidden = true;

  const status = element("div", "bz-tela-runtime-info");
  status.setAttribute("role", "status");
  const installDir = element("div", "bz-tela-runtime-info");
  installDir.setAttribute("aria-label", "引擎安装位置");
  const progress = element("progress", "bz-tela-runtime-progress");
  progress.setAttribute("aria-label", "Tela 安装进度");
  view.append(installDir, tools, manual, progress, status);

  let data, busy = false, disposed = false, timer, error = "";
  let expanded = false, lastAlarm = false;
  let manualOpen = false, lastFailed = false, copyTimer;

  function setExpanded(value) {
    expanded = value;
    view.hidden = !value;
    chip.setAttribute("aria-expanded", String(value));
    chip.lastElementChild.textContent = value ? "▴" : "▾";
  }
  chip.onclick = () => setExpanded(!expanded);
  manualToggle.onclick = () => { manualOpen = !manualOpen; paint(); };
  copy.onclick = async () => {
    const url = data?.release?.asset?.url || "";
    if (!url) return;
    try {
      await navigator.clipboard.writeText(url);
      copy.textContent = "已复制";
    } catch {
      copy.textContent = "复制失败，请手动选中地址";
    }
    clearTimeout(copyTimer);
    copyTimer = setTimeout(() => { copy.textContent = "复制地址"; }, 1800);
  };

  function paint() {
    const active = data?.active;
    const job = data?.job;
    const running = job?.status === "running";
    const installed = data?.installed || [];
    const target = active ? data?.release?.tag : installed.length ? null : RECOMMENDED_RUNTIME;
    const available = target && !installed.includes(target);
    const tag = active || "";
    versionTag.textContent = tag;
    versionTag.hidden = !tag;
    versionTag.title = "";
    versionState.textContent = !data ? (error ? "读取失败" : "读取中")
      : active ? (running ? "更新中" : "就绪") : "未安装";
    const alarm = running || Boolean(error) || job?.status === "error";
    if (alarm && !lastAlarm) setExpanded(true);
    lastAlarm = alarm;
    const dir = data?.install_dir || "";
    installDir.textContent = dir ? `安装位置：${dir}` : "";
    installDir.title = dir ? "更新到最新版后会自动启用并清理旧版本目录" : "";
    installDir.hidden = !dir;
    install.hidden = !data || !available;
    install.disabled = busy || running;
    install.textContent = active ? `更新到 ${target}` : `安装 Tela ${target || ""}`;
    check.disabled = busy || running;
    const download = running && job.total > 0 && job.received < job.total;
    progress.hidden = !download;
    if (download) {
      progress.max = job.total;
      progress.value = job.received;
    }
    const size = bytes => (bytes / 1024 ** 2).toFixed(0);
    const transfer = download ? ` · ${size(job.received)} / ${size(job.total)} MB` : "";
    const releaseNote = target ? available ? `可更新到 ${target}` : `已是最新版 ${target}` : "";
    status.textContent = error || (running || job?.status === "error" || job?.status === "done"
      ? [job.message + transfer, running ? "" : releaseNote].filter(Boolean).join(" ") : releaseNote);
    status.dataset.error = String(Boolean(error || job?.status === "error"));
    status.hidden = !status.textContent;
    install.onclick = () => request("install", { version: target });
    const asset = data?.release?.asset;
    const failed = job?.status === "error";
    manual.hidden = !asset?.url || !(available || failed);
    if (failed && !lastFailed) manualOpen = true;
    lastFailed = failed;
    manualBody.hidden = !manualOpen;
    manualToggle.setAttribute("aria-expanded", String(manualOpen));
    manualCaret.textContent = manualOpen ? "▴" : "▾";
    if (asset?.url) {
      manualLink.href = asset.url;
      manualLink.textContent = asset.url;
      manualMeta.textContent = [asset.name,
        asset.size ? `${(asset.size / 1024 ** 2).toFixed(0)} MB` : "大小未知"].join(" · ");
    }
  }

  async function request(action, payload = {}) {
    clearTimeout(timer);
    const mutate = Boolean(action);
    if (mutate) busy = true;
    error = "";
    paint();
    try {
      const response = await api.fetchApi(RUNTIME_API + (mutate ? "/manage" : "/status"), mutate ? {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action, ...payload }),
      } : undefined);
      if (response.status === 404) throw new Error("请重启 ComfyUI 载入 Tela 引擎管理。");
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || "引擎管理请求失败");
      data = result;
    } catch (cause) {
      error = String(cause.message || cause);
    } finally {
      busy = false;
      if (!disposed) {
        paint();
        if (data?.job?.status === "running") timer = setTimeout(() => request(), error ? 3000 : 900);
      }
    }
  }

  check.onclick = () => request("check");
  request();
  return { view, chip, dispose() { disposed = true; clearTimeout(timer); clearTimeout(copyTimer); } };
}

function segColorClass(index, state) {
  if (state === "error") return "lit-err";
  if (index < 5) return "lit-g";
  if (index < 11) return "lit-b";
  if (index < 16) return "lit-c";
  return "lit-o";
}

function runtimePanel(node, isEnabled, onState) {
  const view = element("section", "bz-tela-run");
  const top = element("div", "bz-tela-run-top");
  const left = element("div", "bz-tela-run-l");
  const badge = element("span", "bz-tela-run-badge", "等待运行");
  badge.setAttribute("role", "status");
  const promptLabel = element("span", "bz-tela-run-prompt");
  promptLabel.append(element("code", "", ">_"), element("span", "", "渲染控制台"));
  left.append(promptLabel, badge);

  const times = element("div", "bz-tela-run-times");
  const timeFields = ["本采", "总耗时", "剩余"].map(label => {
    const item = element("span", "", label);
    const val = element("strong", "", "—");
    item.append(val);
    times.append(item);
    return val;
  });
  top.append(left, times);

  const segBar = element("div", "bz-tela-segbar");
  segBar.setAttribute("aria-label", "渲染进度");
  const segs = Array.from({ length: PROG_SEGMENTS }, () => {
    const seg = element("i", "bz-tela-seg");
    segBar.append(seg);
    return seg;
  });

  const log = element("div", "bz-tela-log");
  view.append(top, segBar, log);

  let current = null;
  let receivedAt = 0;
  let interval = 0;
  let readingQueue = false;

  function paint() {
    const data = current;
    const active = ACTIVE.has(data?.state);
    if (active && !interval) interval = setInterval(paint, 500);
    if (!active && interval) { clearInterval(interval); interval = 0; }
    const state = data?.state || "idle";
    view.dataset.state = state;
    badge.textContent = ({
      idle: "等待运行",
      queued: "队列等待中",
      preparing: "准备素材与模型",
      running: `${STAGES[(data?.stage || 1) - 1]}运行中`,
      success: "已出片",
      cancelled: "已停止",
      error: "运行失败",
    })[state];

    const since = active ? (performance.now() - receivedAt) / 1000 : 0;
    timeFields[0].textContent = data?.stage > 0
      ? shortTime(data.stage_elapsed + (data.durations?.[data.stage - 1] == null ? since : 0)) : "—";
    timeFields[1].textContent = data?.elapsed == null ? "—" : shortTime(data.elapsed + since);
    const eta = data?.eta == null ? NaN : Number(data.eta);
    timeFields[2].textContent = state === "success" ? "0:00"
      : Number.isFinite(eta) ? shortTime(eta) : "—";

    const progress = data?.progress == null ? NaN : Number(data.progress);
    const ratio = state === "success" ? 1
      : state === "error" ? Math.max(0.15, Number.isFinite(progress) ? Math.min(progress, 1) : 0.2)
      : Number.isFinite(progress) ? Math.max(0, Math.min(progress, 1))
      : data?.stage > 0 ? Math.max(0.05, (data.stage - 1) / (data.total_stages || 1))
      : state === "queued" || state === "preparing" ? 0.05 : 0;
    const litCount = ratio > 0 ? Math.max(1, Math.round(ratio * PROG_SEGMENTS)) : 0;
    segs.forEach((seg, i) => {
      seg.className = "bz-tela-seg" + (i < litCount ? ` ${segColorClass(i, state)}` : "");
    });

    const fallbackMsg = state === "success"
      ? "已完成 · 本规格耗时已记入估算库"
      : "提交入口：导演台 · 运行当前段 / 全部渲染";
    log.textContent = data?.message || fallbackMsg;
    log.title = log.textContent;
    onState?.(data);
  }

  function wake(data) {
    current = data;
    receivedAt = performance.now();
    paint();
  }

  function onRun({ detail }) {
    if (String(detail?.node) === String(node.id) && node.graph === app.graph) wake(detail);
  }

  function onEnd({ type, detail }) {
    if (!current || TERMINAL.has(current.state) || current.prompt_id !== detail?.prompt_id) return;
    wake({
      ...current,
      state: type === "execution_error" ? "error" : "cancelled",
      message: detail.exception_message || "任务已停止",
    });
  }

  async function onQueue() {
    if (!isEnabled() || node.graph !== app.graph || readingQueue || ACTIVE.has(current?.state)) return;
    readingQueue = true;
    try {
      const result = await api.fetchApi("/queue");
      if (!result.ok) return;
      const queue = await result.json();
      const entries = [...(queue.queue_running ?? []), ...(queue.queue_pending ?? [])];
      const match = entries.find(row => row[3]?.client_id === api.clientId
        && row[2]?.[node.id]?.class_type === "BanZhang_H3TelaRender");
      if (!ACTIVE.has(current?.state) && match && current?.prompt_id !== match[1]) {
        wake({
          state: "queued",
          prompt_id: match[1],
          total_stages: match[2][node.id].inputs.stage_count || 3,
        });
      }
    } catch (_) {
      // 队列读取不可用时仍可通过实际执行事件同步。
    } finally { readingQueue = false; }
  }

  const subscriptions = [
    [RUN_EVENT, onRun],
    ["promptQueued", onQueue],
    ["execution_error", onEnd],
    ["execution_interrupted", onEnd],
  ];
  for (const [event, listener] of subscriptions) api.addEventListener(event, listener);
  return {
    view,
    paint,
    dispose() {
      clearInterval(interval);
      for (const [event, listener] of subscriptions) api.removeEventListener(event, listener);
    },
  };
}

function attachPanel(node) {
  if (node._bzTelaPanel || typeof node.addDOMWidget !== "function") return;
  installStyle();

  const coreNames = new Set([
    "sampler", "scheduler", "steps", "noise_seed_value", "vram_budget",
    "spark_topk", "spark_warmup", "custom_sigmas",
    "scale_2", "denoise_2", "scale_3", "denoise_3",
    "enabled", "stage_count", "model", "lora", "strength", "lora_stack",
    "text_encoder", "video_vae", "audio_vae", "spark",
  ]);
  const optionalNames = new Set(["opt_mode", "steps_2", "steps_3", "plato_key", ...Object.keys(ADV_FIELDS)]);
  const names = new Set([...coreNames, ...optionalNames]);
  const widgets = new Map(node.widgets.filter(w => names.has(w.name)).map(w => [w.name, w]));
  if ([...coreNames].some(k => !widgets.has(k))) return;

  const defaults = Object.fromEntries([...widgets].map(([key, w]) => [key, w.value]));
  for (const widget of widgets.values()) {
    widget.hidden = true;
    widget.computeSize = () => [0, -4];
    widget.draw = () => {};
    widget.mouse = () => {};
  }

  const wrap = element("div", "bz-tela-ui");
  for (const event of ["pointerdown", "mousedown", "keydown"]) {
    wrap.addEventListener(event, e => e.stopPropagation());
  }

  const count = () => widgets.get("stage_count").value;
  const enabled = () => widgets.get("enabled").value === true;
  const manager = engineManager();

  // 顶栏：引擎版本胶囊 + 状态丸 + 浅色/暗室一键切换
  const header = element("div", "bz-tela-head");
  const headL = element("div", "bz-tela-head-l");
  const headR = element("div", "bz-tela-head-r");
  const status = element("span", "bz-tela-state-pill");
  status.setAttribute("role", "status");
  const themeBtn = element("button", "bz-tela-theme-btn");
  themeBtn.type = "button";
  themeBtn.title = "切换浅色白瓷 / 星夜暗室外观";
  function applyTheme(mode) {
    const dark = mode === "dark";
    wrap.dataset.theme = dark ? "dark" : "light";
    themeBtn.textContent = dark ? "☀ 白瓷" : "☾ 暗室";
    themeBtn.setAttribute("aria-pressed", String(dark));
  }
  themeBtn.onclick = () => {
    const next = wrap.dataset.theme === "dark" ? "light" : "dark";
    node.properties[THEME_KEY] = next;
    applyTheme(next);
    node.setDirtyCanvas?.(true, true);
  };
  applyTheme(node.properties?.[THEME_KEY] === "dark" ? "dark" : "light");
  headL.append(manager.chip);
  headR.append(status, themeBtn);
  header.append(headL, headR);

  // 主体双栏容器
  const cols = element("div", "bz-tela-cols");
  const colLeft = element("div", "bz-tela-col");
  const colRight = element("div", "bz-tela-col");
  cols.append(colLeft, colRight);

  // 左栏卡 1：出片到 · 三采管线
  const pipeCard = element("section", "bz-tela-card");
  const pipeHead = element("div", "bz-tela-card-h");
  pipeHead.append(
    element("span", "bz-tela-card-t", "出片到 · 三采管线"),
    element("span", "bz-tela-card-sub", "点击设定终点"),
  );
  const track = element("div", "bz-tela-track");
  track.setAttribute("aria-label", "出片到");
  const cellReadout = [];
  const limitButtons = STAGES.map((label, i) => {
    const button = element("button", "bz-tela-cell");
    button.type = "button";
    button.onclick = () => write("stage_count", i + 1);
    const meta = element("span", "bz-tela-cell-meta");
    if (i === 0) {
      meta.textContent = "画面＋音频";
    } else {
      const scale = element("b");
      const denoise = element("b");
      meta.append(scale, " · ", denoise);
      cellReadout[i + 1] = { meta, scale, denoise };
    }
    const tag = element("span", "bz-tela-cell-tag", "运行");
    tag.hidden = true;
    button.append(
      element("span", "bz-tela-cell-nm", label),
      meta,
      tag,
      element("i", "bz-tela-cell-prog"),
    );
    track.append(button);
    return button;
  });

  const stageParams = element("div", "bz-tela-stage-params");
  const stageMults = {};
  const stageGrids = {};
  const groups = Object.fromEntries([2, 3].map(stage => {
    const box = element("div", "bz-tela-sp");
    const head = element("div", "bz-tela-sp-h");
    stageMults[stage] = element("span", "bz-tela-sp-mult", "");
    head.append(element("span", "", `${STAGES[stage - 1]}参数`), stageMults[stage]);
    const g = element("div", "bz-tela-sp-grid");
    stageGrids[stage] = g;
    box.append(head, g);
    stageParams.append(box);
    return [stage, box];
  }));
  pipeCard.append(pipeHead, track, stageParams);

  function paintTrack(data) {
    const running = data?.state === "running";
    const stage = data?.stage || 0;
    const progress = Number(data?.progress);
    limitButtons.forEach((cell, i) => {
      const active = running && stage === i + 1;
      cell.querySelector(".bz-tela-cell-tag").hidden = !active;
      cell.querySelector(".bz-tela-cell-prog").style.width = active
        ? `${Math.min(Number.isFinite(progress) ? progress : 0, 1) * 100}%` : "0";
    });
  }
  const monitor = runtimePanel(node, enabled, paintTrack);

  // 左栏卡 2：模型与 LoRA 资产
  const assetCard = element("section", "bz-tela-card");
  const assetHead = element("div", "bz-tela-card-h");
  assetHead.append(element("span", "bz-tela-card-t", "模型与 LoRA 资产"));
  const model = modelPicker(widgets.get("model"), value => write("model", value), {
    primary: true, hideLabel: true,
  });
  const assets = ASSETS.map(([key, label, folder]) => modelPicker(widgets.get(key), value => write(key, value), {
    label, folder, emptyValue: "自动", emptyLabel: "自动（引擎默认）",
  }));
  const assetsToggle = element("button", "bz-tela-disclose");
  assetsToggle.type = "button";
  assetsToggle.setAttribute("aria-expanded", "false");
  const assetsLabel = element("span", "", "编码器 / VAE · 自动");
  const assetsCaret = element("span", "", "▾");
  assetsToggle.append(assetsLabel, assetsCaret);
  const assetsBody = element("div", "bz-tela-sub-body");
  assetsBody.hidden = true;
  assetsBody.append(...assets.map(a => a.view));
  assetsToggle.onclick = () => {
    assetsBody.hidden = !assetsBody.hidden;
    assetsToggle.setAttribute("aria-expanded", String(!assetsBody.hidden));
    assetsCaret.textContent = assetsBody.hidden ? "▾" : "▴";
  };
  const loras = loraPanel(widgets, write, assetsToggle);
  assetCard.append(assetHead, model.view, loras.list, loras.bar, assetsBody);

  // 左栏卡 3：引擎与配置体检（消除左栏底部空洞，并与右栏底边对齐）
  const healthCard = element("section", "bz-tela-card");
  const healthHead = element("div", "bz-tela-card-h");
  const healthPill = element("span", "bz-tela-health-pill", "待检查");
  healthHead.append(element("span", "bz-tela-card-t", "引擎与配置体检"), healthPill);
  const healthRows = element("div", "bz-tela-health-rows");
  function makeHealthRow(label) {
    const row = element("div", "bz-tela-health-row");
    const val = element("span", "bz-tela-health-v", "—");
    row.append(element("span", "bz-tela-health-k", label), val);
    healthRows.append(row);
    return val;
  }
  const healthModelVal = makeHealthRow("底模格式");
  const healthPipeVal = makeHealthRow("管线规格");
  const healthAssetVal = makeHealthRow("资产装载");
  const healthAccelVal = makeHealthRow("加速精度");
  const healthWarn = element("div", "bz-tela-health-warn");
  healthWarn.hidden = true;
  const healthFoot = element("div", "bz-tela-health-foot", "独立引擎子进程 · 任务结束自动释放显存");
  healthCard.append(healthHead, healthRows, healthWarn, healthFoot);

  colLeft.append(pipeCard, assetCard, healthCard);

  // 右栏卡 3：采样核心
  const sampleCard = element("section", "bz-tela-card");
  const sampleHead = element("div", "bz-tela-card-h");
  sampleHead.append(element("span", "bz-tela-card-t", "采样核心"));
  const sampleGrid = element("div", "bz-tela-grid");
  sampleCard.append(sampleHead, sampleGrid);

  // 右栏卡 4：Sigma 曲线与高级
  const sigmaCard = element("section", "bz-tela-card");
  const sigmaHead = element("div", "bz-tela-card-h");
  sigmaHead.append(element("span", "bz-tela-card-t", "Sigma 曲线与高级"));
  const sigmaBox = element("div", "bz-tela-sigma-box");
  const presetRow = element("label", "bz-tela-fld");
  const presetSelect = element("select");
  for (const [val, label] of SIGMA_PRESETS) {
    const opt = element("option", "", label);
    opt.value = val;
    presetSelect.append(opt);
  }
  presetSelect.onchange = () => write("custom_sigmas", presetSelect.value);
  presetRow.append(element("span", "", "Sigma 预设"), presetSelect);
  const chart = sigmaChart();
  sigmaBox.append(presetRow, chart.view);

  const advToggle = element("button", "bz-tela-disclose full");
  advToggle.type = "button";
  advToggle.setAttribute("aria-expanded", "false");
  const advLabel = element("span", "", "高级引擎选项 · 自动");
  const advCaret = element("span", "", "▾");
  advToggle.append(advLabel, advCaret);
  const advBody = element("div", "bz-tela-sub-body");
  advBody.hidden = true;
  const advGrid = element("div", "bz-tela-grid");
  const platoPicker = widgets.has("plato_key")
    ? modelPicker(widgets.get("plato_key"), value => write("plato_key", value), {
      label: "Plato Key（轻量编码投影）",
      folder: "plato_keys",
      emptyValue: "无",
      emptyLabel: "无（使用默认编码器）",
    }) : null;
  if (platoPicker) advBody.append(platoPicker.view);
  advBody.append(advGrid);
  advToggle.onclick = () => {
    advBody.hidden = !advBody.hidden;
    advToggle.setAttribute("aria-expanded", String(!advBody.hidden));
    advCaret.textContent = advBody.hidden ? "▾" : "▴";
  };
  const hasAdv = Boolean(platoPicker) || Object.keys(ADV_FIELDS).some(k => widgets.has(k));
  sigmaCard.append(sigmaHead, sigmaBox);
  if (hasAdv) sigmaCard.append(advToggle, advBody);
  colRight.append(sampleCard, sigmaCard);

  wrap.append(header, manager.view, cols, monitor.view);

  const controls = new Map();
  const fieldRows = new Map();

  // 注意力分段切换
  const attentionRow = element("div", "bz-tela-fld bz-tela-full");
  const attention = element("div", "bz-tela-segment");
  attention.setAttribute("aria-label", "注意力");
  const attentionButtons = [[false, "密集"], [true, "稀疏 Spark"]].map(([value, label]) => {
    const button = element("button", "", label);
    button.type = "button";
    button.onclick = () => write("spark", value);
    attention.append(button);
    return button;
  });
  attentionRow.append(element("span", "", "注意力"), attention);

  function addField(key, label, targetGroup, rowClass) {
    if (!widgets.has(key)) return;
    const row = element("label", rowClass);
    if (key === "noise_seed_value" || key === "opt_mode") row.classList.add("bz-tela-full");
    const widget = widgets.get(key);
    const control = fieldControl(key, widget);
    controls.set(key, control);
    const commitControl = () => {
      if (control.tagName === "SELECT" || control.type === "text") return write(key, control.value);
      const value = control.valueAsNumber;
      if (Number.isFinite(value) && control.checkValidity()) write(key, value);
      else refresh();
    };
    control.onchange = commitControl;
    if (control.tagName === "INPUT" && control.type === "number") {
      // 未失焦直接按快捷键运行时，避免仍按旧种子/旧数值提交；不触发 refresh 以免打断输入光标。
      control.oninput = () => {
        const value = control.valueAsNumber;
        if (!Number.isFinite(value) || !control.checkValidity()) return;
        const w = widgets.get(key);
        if (w.value === value) return;
        w.value = value;
        node.properties[KEY] = Object.fromEntries([...widgets].map(([name, item]) => [name, item.value]));
        w.callback?.(value, app.canvas, node);
      };
    }
    if (control.tagName === "INPUT") {
      control.onkeydown = e => {
        if (e.key === "Enter") {
          e.preventDefault();
          commitControl();
          control.blur();
        }
      };
    }
    if (key === "noise_seed_value") {
      const seedWrap = element("div", "bz-tela-seed-wrap");
      const randBtn = element("button", "bz-tela-seed-btn", "🎲");
      randBtn.type = "button";
      randBtn.title = "随机生成新种子";
      randBtn.setAttribute("aria-label", "随机生成新种子");
      randBtn.onclick = () => {
        const nextSeed = Math.floor(Math.random() * 0x7fffffff);
        write("noise_seed_value", nextSeed);
      };
      seedWrap.append(control, randBtn);
      row.append(element("span", "", label), seedWrap);
    } else {
      row.append(element("span", "", label), control);
    }
    if (key === "spark_topk") targetGroup.append(attentionRow);
    fieldRows.set(key, row);
    targetGroup.append(row);
  }

  for (const [key, label] of Object.entries(STAGE_FIELDS)) {
    const stage = Number(key.match(/_([23])$/)?.[1]);
    addField(key, label, stageGrids[stage], "bz-tela-sp-item");
  }
  for (const [key, label] of Object.entries(CORE_FIELDS)) {
    addField(key, label, sampleGrid, "bz-tela-fld");
  }
  addField("custom_sigmas", "自定义 Sigma（可选）", sigmaBox, "bz-tela-fld");
  for (const [key, label] of Object.entries(ADV_FIELDS)) {
    addField(key, label, advGrid, "bz-tela-fld");
  }

  const connected = () => (node.outputs?.[0]?.links?.length || 0) > 0;

  function refresh() {
    const selected = enabled();
    const ready = selected && connected() && widgets.get("model").value !== "关闭";
    status.dataset.ready = String(ready);
    status.textContent = !connected() ? "未接导演台" : !selected ? "已接导演台" : ready ? "Tela 已启用" : "请选择底模";
    const cut = count();
    for (const [i, button] of limitButtons.entries()) {
      button.setAttribute("aria-pressed", String(i + 1 === cut));
      button.disabled = !selected;
      button.classList.toggle("on", i + 1 <= cut);
      button.classList.toggle("off", i + 1 > cut);
      button.classList.toggle("cut", i + 1 === cut);
      button.title = `出片到${STAGES[i]}`;
    }
    for (const stage of [2, 3]) {
      const scale = widgets.get(`scale_${stage}`).value;
      const denoise = widgets.get(`denoise_${stage}`).value;
      const readout = cellReadout[stage];
      readout.scale.textContent = `×${scale}`;
      readout.denoise.textContent = String(denoise);
      readout.meta.title = `放大 ${scale} 倍 · 重绘强度 ${denoise}`;
      stageMults[stage].textContent = `×${scale}`;
    }
    cols.hidden = !selected;
    stageParams.hidden = !selected || cut < 2;
    groups[2].hidden = !selected || cut < 2;
    groups[3].hidden = !selected || cut < 3;
    assetsLabel.textContent = ASSETS.some(([key]) => widgets.get(key).value !== "自动")
      ? "编码器 / VAE · 已自定义" : "编码器 / VAE · 自动";
    const advCustom = (widgets.has("plato_key") && widgets.get("plato_key").value !== "无")
      || (widgets.has("relay_mode") && widgets.get("relay_mode").value !== "潜空间优先（推荐）")
      || (widgets.has("cuda_graph") && widgets.get("cuda_graph").value !== "自动")
      || (widgets.has("attn_quant") && widgets.get("attn_quant").value !== "自动")
      || (widgets.has("qkv_chunk") && widgets.get("qkv_chunk").value !== "自动")
      || (widgets.has("upscaler") && widgets.get("upscaler").value !== "关闭")
      || (widgets.has("quant_dit") && widgets.get("quant_dit").value !== "自动")
      || (widgets.has("window_frames") && Number(widgets.get("window_frames").value) > 0)
      || (widgets.has("ref_tokens") && widgets.get("ref_tokens").value !== "full")
      || (widgets.has("ref_cache") && widgets.get("ref_cache").value !== "auto")
      || (widgets.has("facefix") && widgets.get("facefix").value !== "关闭")
      || (widgets.has("spectral") && widgets.get("spectral").value !== "关闭")
      || (widgets.has("step_cache") && widgets.get("step_cache").value !== "关闭")
      || (widgets.has("guidance") && widgets.get("guidance").value !== "关闭")
      || (widgets.has("latent_upscaler") && widgets.get("latent_upscaler").value !== "关闭")
      || (widgets.has("video_codec") && widgets.get("video_codec").value !== "自动");
    advLabel.textContent = advCustom ? "高级引擎选项 · 已自定义" : "高级引擎选项 · 自动";
    if (fieldRows.has("window_overlap") && fieldRows.has("window_blend")) {
      const winOn = widgets.has("window_frames") && Number(widgets.get("window_frames").value) > 0;
      fieldRows.get("window_overlap").hidden = fieldRows.get("window_blend").hidden = !winOn;
    }
    monitor.paint();
    model.paint();
    for (const asset of assets) asset.paint();
    platoPicker?.paint();
    const sparkOn = widgets.get("spark").value === true;
    for (const [i, button] of attentionButtons.entries()) {
      button.setAttribute("aria-pressed", String(Boolean(i) === sparkOn));
    }
    fieldRows.get("spark_topk").hidden = fieldRows.get("spark_warmup").hidden = !sparkOn;
    if (!selected) {
      model.close();
      for (const asset of assets) asset.close();
      platoPicker?.close();
      loras.close();
    }
    loras.paint();
    for (const [key, control] of controls) {
      control.value = String(widgets.get(key).value ?? "");
      if (key !== "custom_sigmas") control.title = control.value;
    }
    const custom = widgets.get("custom_sigmas").value.trim();
    const normSig = s => s.split(/[\s,，]+/).filter(Boolean).map(Number).join(",");
    const matchedPreset = custom
      ? SIGMA_PRESETS.find(([v]) => v && normSig(v) === normSig(custom))?.[0] || ""
      : "";
    presetSelect.value = matchedPreset;
    const stepsCtrl = controls.get("steps");
    stepsCtrl.disabled = Boolean(custom);
    let effectiveSteps = Number(widgets.get("steps").value) || 0;
    let sigmaErr = "";
    if (custom) {
      const parsed = parseCustomSigmas(custom);
      stepsCtrl.value = parsed.valid ? String(parsed.values.length - 1) : "";
      stepsCtrl.title = parsed.valid ? "步数由自定义 Sigma 曲线决定" : "请检查自定义 Sigma";
      if (parsed.valid) effectiveSteps = parsed.values.length - 1;
      else sigmaErr = "自定义 Sigma 须严格递减并以 0 结尾，请检查数值格式。";
    }
    chart.paint(custom, widgets.get("steps").value, widgets.get("scheduler").value);

    // 同步左栏底部「引擎与配置体检」卡
    const fmt = inspectModelFormat(widgets.get("model").value);
    healthModelVal.textContent = fmt.label;
    healthModelVal.dataset.tone = fmt.tone;
    healthModelVal.title = String(widgets.get("model").value || "");

    const totalScale = cut === 1 ? ""
      : cut === 2 ? ` ×${widgets.get("scale_2").value}`
      : ` ×${Number((Number(widgets.get("scale_2").value) * Number(widgets.get("scale_3").value)).toFixed(2))}`;
    const vram = widgets.get("vram_budget")?.value || "自动";
    healthPipeVal.textContent = `${STAGES[cut - 1]}${totalScale} · ${effectiveSteps}步 · ${vram}`;
    healthPipeVal.dataset.tone = "";

    let loraCount = 0;
    try {
      const parsedLoras = JSON.parse(widgets.get("lora_stack")?.value || "[]");
      if (Array.isArray(parsedLoras)) loraCount = parsedLoras.filter(r => r && r.on && r.file && r.file !== "无").length;
    } catch { /* ignore */ }
    const encCustom = ASSETS.some(([key]) => widgets.get(key).value !== "自动");
    healthAssetVal.textContent = `LoRA ${loraCount} 条 · 编码器${encCustom ? "自定义" : "自动"}`;
    healthAssetVal.dataset.tone = "";

    const topkPct = Math.round((Number(widgets.get("spark_topk")?.value) || 0) * 100);
    const quantDit = widgets.get("quant_dit")?.value || "自动";
    healthAccelVal.textContent = `${sparkOn ? `稀疏 Spark ${topkPct}%` : "密集注意力"} · DiT ${quantDit}`;
    healthAccelVal.dataset.tone = "";

    const warnMsg = fmt.warn || sigmaErr;
    healthWarn.hidden = !warnMsg;
    healthWarn.textContent = warnMsg ? `⚠ ${warnMsg}` : "";
    if (warnMsg) {
      healthPill.textContent = "存在告警";
      healthPill.dataset.tone = "warn";
    } else if (fmt.tone === "muted") {
      healthPill.textContent = "待选底模";
      healthPill.dataset.tone = "";
    } else {
      healthPill.textContent = "全部就绪";
      healthPill.dataset.tone = "ok";
    }
  }

  function write(key, value) {
    const widget = widgets.get(key);
    if (widget.value === value) {
      refresh();
      return;
    }
    node.graph?.beforeChange();
    widget.value = value;
    node.properties[KEY] = Object.fromEntries([...widgets].map(([name, w]) => [name, w.value]));
    widget.callback?.(value, app.canvas, node);
    node.graph?.afterChange();
    node.setDirtyCanvas?.(true, true);
    refresh();
  }

  let height = 240;
  const dom = node.addDOMWidget("tela_panel", "tela_panel", wrap, {
    serialize: false,
    getMinHeight: () => height,
    getMaxHeight: () => height,
  });
  dom.computeSize = () => [node.size[0], height];
  dom.computeLayoutSize = () => ({ minHeight: height, maxHeight: height, minWidth: MIN_W });
  node._bzTelaPanel = dom;

  const wantWidth = () => {
    const saved = Number(node.properties[W_KEY]);
    if (Number.isFinite(saved) && saved >= MIN_W) return saved;
    return Math.max(node.size[0] || 0, DEFAULT_W);
  };

  function syncNarrow(widthPx) {
    const narrow = widthPx < NARROW_BP;
    if (wrap.classList.contains("is-narrow") !== narrow) {
      wrap.classList.toggle("is-narrow", narrow);
    }
  }

  function applySize() {
    if (node._bz_fixingW) return;
    node._bz_fixingW = true;
    node.setSize([wantWidth(), node.computeSize()[1]]);
    node._bz_fixingW = false;
    node.setDirtyCanvas?.(true, true);
  }

  const resize = new ResizeObserver(() => {
    // 首次实测布局时落宽度真值（新建节点默认宽 580 呈现双栏），此后 Alt 复制 / Vue 覆盖有据可回。
    if (!Number.isFinite(Number(node.properties[W_KEY]))) {
      node.properties[W_KEY] = Math.max(DEFAULT_W, Math.round(node.size[0] || 0));
    }
    const w = wrap.clientWidth || node.size[0] || DEFAULT_W;
    syncNarrow(w);
    const measured = Math.ceil(wrap.scrollHeight);
    if (measured > 0 && height !== measured) {
      height = measured;
      // 用户亲手拖边角时不抢尺寸写入口，松手后由 onResize 按内容高对齐。
      if (app.canvas?.resizing_node === node) node.setDirtyCanvas?.(true, true);
      else applySize();
    }
  });
  resize.observe(wrap);

  // onResize 是尺寸唯一写入口：用户拖边角记宽度真值（高度保持推导），
  // Vue 覆盖 / Alt 复制 / configure 改宽则立即拉回，_bz_fixingW 防重入。
  const previousResize = node.onResize;
  node.onResize = function (size) {
    previousResize?.call(this, size);
    syncNarrow(size[0]);
    if (app.canvas?.resizing_node === this) {
      this.properties[W_KEY] = Math.max(MIN_W, Math.round(size[0]));
      return;
    }
    const wantW = wantWidth();
    if (Math.abs(size[0] - wantW) > 1 && !this._bz_fixingW) {
      this._bz_fixingW = true;
      this.setSize([wantW, this.computeSize()[1]]);
      this._bz_fixingW = false;
      return;
    }
    const wantH = this.computeSize()[1];
    if (Math.abs(size[1] - wantH) > 1) size[1] = wantH;
  };

  const previousConfigure = node.onConfigure;
  node.onConfigure = function (info) {
    previousConfigure?.call(this, info);
    const old = info.widgets_values;
    const saved = this.properties[KEY] || (Array.isArray(old) && old.length > names.size
      ? { enabled: old[0], model: old[1], lora: old[2], strength: old[3], steps: old[4], noise_seed_value: old[5] }
      : null);
    const values = {};
    for (const [key, w] of widgets) {
      const candidate = saved ? saved[key] ?? defaults[key] : w.value;
      const list = w.options?.values;
      const valid = Array.isArray(list) ? list.includes(candidate)
        : key === "stage_count" ? Number.isInteger(candidate) && candidate >= 1 && candidate <= 3
          : typeof defaults[key] === "number" ? Number.isFinite(candidate)
            : typeof candidate === typeof defaults[key];
      values[key] = valid ? candidate : defaults[key];
      w.value = values[key];
    }
    this.properties[KEY] = values;
    applyTheme(this.properties[THEME_KEY] === "dark" ? "dark" : "light");
    if (this.outputs?.[0]) this.outputs[0].label = "引擎配置";
    refresh();
    const savedW = Number(this.properties[W_KEY]);
    if (Number.isFinite(savedW) && savedW >= MIN_W && Math.abs(this.size[0] - savedW) > 1) {
      syncNarrow(savedW);
      this.setSize([savedW, this.computeSize()[1]]);
    } else {
      syncNarrow(this.size[0] || DEFAULT_W);
    }
  };

  const previousConnection = node.onConnectionsChange;
  node.onConnectionsChange = function (...args) {
    previousConnection?.apply(this, args);
    refresh();
  };

  const previousRemoved = node.onRemoved;
  node.onRemoved = function (...args) {
    resize.disconnect();
    monitor.dispose();
    manager.dispose();
    model.close();
    for (const asset of assets) asset.close();
    platoPicker?.close();
    loras.close();
    previousRemoved?.apply(this, args);
  };

  if (node.outputs?.[0]) node.outputs[0].label = "引擎配置";
  syncNarrow(wantWidth());
  refresh();
  // 新建节点时将初始宽度设为 580px（若当前小于 DEFAULT_W）
  if (!Number.isFinite(Number(node.properties[W_KEY])) && (node.size[0] || 0) < DEFAULT_W) {
    node.properties[W_KEY] = DEFAULT_W;
    applySize();
  }
}

app.registerExtension({
  name: "banzhang.telaPanel",
  nodeCreated(node) {
    if (node.comfyClass === TYPE) attachPanel(node);
  },
});
