import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";
import { openTreePopup } from "./banzhang_lora_loader.js";

const TYPE = "BanZhang_MMH3_UpscalePro";
const STATE_KEY = "bzH3UpProSettings";
const W_KEY = "bzH3UpProWidth";
const THEME_KEY = "bzH3UpProTheme";
const DEFAULT_W = 580;
const MIN_W = 310;
const NARROW_BP = 480;
const STATUS_EVENT = "banzhang.h3up.status";
const PROG_SEGMENTS = 20;

const SIGMA_PRESETS = [
  ["2步二采", "0.636, 0.318, 0.000"],
  ["3步精修", "0.750, 0.500, 0.250, 0.000"],
  ["4步高清", "0.850, 0.650, 0.400, 0.150, 0.000"],
  ["仅放大", "0.000"],
];

const SYNC_SAMPLERS = new Set(["euler", "dmad_renoise"]);

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== "") node.textContent = text;
  return node;
}

function svgEl(tag, attrs = {}) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, String(v));
  return node;
}

function snapH3Frames(v) {
  const n = Math.max(5, Math.round(Number(v) || 5));
  const k = Math.max(0, Math.round((n - 5) / 17));
  return 5 + k * 17;
}

function parseSigmas(raw) {
  const text = String(raw || "").trim();
  if (!text) return { valid: false, skip: true, values: [0], err: "留空将跳过重采样" };
  const cleaned = text.startsWith("[") && text.endsWith("]") ? text.slice(1, -1) : text;
  const parts = cleaned.split(/[\s,，;；、|/]+/).filter(Boolean);
  if (!parts.length) return { valid: false, skip: true, values: [0], err: "留空将跳过重采样" };
  const vals = [];
  for (const p of parts) {
    const num = Number(p);
    if (!Number.isFinite(num)) return { valid: false, skip: false, values: [], err: `无效数值：${p}` };
    vals.push(Math.max(0, Math.min(1, num)));
  }
  if (vals.length === 1 && vals[0] <= 0) {
    return { valid: true, skip: true, values: [0], err: "" };
  }
  if (vals.at(-1) > 0) vals.push(0);
  if (vals.length < 2) return { valid: true, skip: true, values: [0], err: "" };
  for (let i = 1; i < vals.length; i++) {
    if (vals[i] >= vals[i - 1]) {
      return { valid: false, skip: false, values: [], err: "需严格递减并以 0 结尾" };
    }
  }
  return { valid: true, skip: false, values: vals, err: "" };
}

function previewAutoSigmas(steps, denoise) {
  const n = Math.max(1, Math.min(32, Math.round(Number(steps) || 2)));
  const d = Math.max(0, Math.min(1, Number(denoise) || 0));
  if (d <= 0) return [0];
  const out = [];
  for (let i = 0; i <= n; i++) {
    const u = i / n;
    const v = i === n ? 0 : d * Math.pow(1 - u, 1.15);
    out.push(Number(v.toFixed(3)));
  }
  return out;
}

function formatTime(sec) {
  if (!Number.isFinite(sec) || sec <= 0) return "—";
  const s = Math.floor(sec);
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

function installStyle() {
  const old = document.getElementById("bz-h3up-pro-style");
  if (old) old.remove();
  const style = el("style");
  style.id = "bz-h3up-pro-style";
  style.textContent = `
  .bz-h3up-ui.bz-h3up-ui {
    box-sizing:border-box; width:100%; height:auto; padding:10px;
    border-radius:12px; background:var(--u-bg); color:var(--u-ink);
    font:12.5px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
    color-scheme:light;
    --u-bg:#f2f4f9; --u-card:#ffffff; --u-deep:#f5f7fc; --u-surf:#ffffff;
    --u-ink:#16181f; --u-ink2:#4b5565; --u-ink3:#768094;
    --u-line:#e4e8f1; --u-line2:#d3dae8; --u-shadow:0 1px 3px rgba(18,24,40,.05);
    --u-accent:#5b6bff; --u-accent-soft:rgba(91,107,255,.10); --u-accent-line:rgba(91,107,255,.45);
    --u-lime:#a3e635; --u-lime-ink:#1a2e05;
    --u-dark:#16181f; --u-dark-ink:#ffffff;
    --u-ok:#16a34a; --u-err:#dc2626; --u-seg-off:#e6eaf3;
  }
  .bz-h3up-ui.bz-h3up-ui[data-theme="dark"] {
    color-scheme:dark;
    --u-bg:#14161e; --u-card:#1e212c; --u-deep:#171a23; --u-surf:#252936;
    --u-ink:#f2f4f8; --u-ink2:#a6afbf; --u-ink3:#7e8799;
    --u-line:rgba(255,255,255,.08); --u-line2:rgba(255,255,255,.15); --u-shadow:0 2px 6px rgba(0,0,0,.24);
    --u-accent:#6366f1; --u-accent-soft:rgba(99,102,241,.18); --u-accent-line:rgba(99,102,241,.55);
    --u-lime:#a3e635; --u-lime-ink:#142605;
    --u-dark:#6366f1; --u-dark-ink:#ffffff;
    --u-ok:#4ade80; --u-err:#f87171; --u-seg-off:#282c3a;
  }
  .bz-h3up-ui * { box-sizing:border-box; }
  .bz-h3up-ui [hidden] { display:none !important; }
  .bz-h3up-ui :focus-visible { outline:2px solid var(--u-accent); outline-offset:1px; }

  .bz-h3up-head { display:flex; align-items:center; justify-content:space-between; gap:8px;
    padding:0 2px 9px; flex-wrap:wrap; }
  .bz-h3up-head-l, .bz-h3up-head-r { display:flex; align-items:center; gap:6px; flex-wrap:wrap; }
  .bz-h3up-badge { display:inline-flex; align-items:center; gap:5px; min-height:25px; padding:2px 9px;
    border-radius:999px; font-size:11px; font-weight:650; background:var(--u-card);
    border:1px solid var(--u-line2); color:var(--u-ink2); box-shadow:var(--u-shadow); }
  .bz-h3up-badge.pro { background:var(--u-accent-soft); border-color:var(--u-accent-line); color:var(--u-accent); }
  .bz-h3up-badge.lime { background:var(--u-lime); border-color:transparent; color:var(--u-lime-ink); }
  .bz-h3up-badge.lime::before { content:""; width:6px; height:6px; border-radius:50%; background:#15803d; }
  .bz-h3up-theme { display:inline-flex; align-items:center; gap:4px; min-height:25px; padding:2px 9px;
    border:1px solid var(--u-line2); border-radius:999px; background:var(--u-card);
    color:var(--u-ink2); font:inherit; font-size:11.5px; cursor:pointer; box-shadow:var(--u-shadow); }
  .bz-h3up-theme:hover { border-color:var(--u-accent-line); color:var(--u-ink); }

  .bz-h3up-cols { display:grid; grid-template-columns:minmax(0,1.04fr) minmax(0,.96fr); gap:10px; align-items:stretch; }
  .bz-h3up-ui.is-narrow .bz-h3up-cols { grid-template-columns:minmax(0,1fr); align-items:start; }
  .bz-h3up-col { display:flex; flex-direction:column; gap:10px; min-width:0; }

  .bz-h3up-card { background:var(--u-card); border:1px solid var(--u-line); border-radius:12px;
    padding:10px 11px; box-shadow:var(--u-shadow); min-width:0; }
  .bz-h3up-card-fill { display:flex; flex-direction:column; flex:1 1 auto; }
  .bz-h3up-card-fill > .bz-h3up-stack { flex:1 1 auto; }
  .bz-h3up-tile-card { margin-top:10px; }
  .bz-h3up-tile-grid { display:grid; grid-template-columns:minmax(0,1.08fr) minmax(0,.92fr); gap:14px; align-items:start; }
  .bz-h3up-tile-pane { display:flex; flex-direction:column; gap:6px; min-width:0; }
  .bz-h3up-tile-pane + .bz-h3up-tile-pane { border-left:1px solid var(--u-line); padding-left:14px; }
  .bz-h3up-ui.is-narrow .bz-h3up-tile-grid { grid-template-columns:minmax(0,1fr); gap:9px; }
  .bz-h3up-ui.is-narrow .bz-h3up-tile-pane + .bz-h3up-tile-pane { border-left:0; padding-left:0;
    border-top:1px solid var(--u-line); padding-top:9px; }
  .bz-h3up-card-h { display:flex; align-items:center; justify-content:space-between; gap:6px; margin-bottom:8px; }
  .bz-h3up-card-t { font-size:12px; font-weight:700; color:var(--u-ink); }
  .bz-h3up-card-sub { font-size:10.5px; color:var(--u-ink3); white-space:nowrap; }
  .bz-h3up-card-sub.ok { color:var(--u-ok); font-weight:600; }

  .bz-h3up-stack { display:flex; flex-direction:column; gap:7px; min-width:0; }
  .bz-h3up-grid2 { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:7px; }
  .bz-h3up-grid-seed { display:grid; grid-template-columns:minmax(0,1.25fr) minmax(0,.75fr); gap:7px; }
  .bz-h3up-grid3 { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:6px; }

  .bz-h3up-fld { display:flex; flex-direction:column; gap:3px; min-width:0; }
  .bz-h3up-fld-h { display:flex; align-items:center; justify-content:space-between; gap:4px;
    font-size:10.5px; color:var(--u-ink3); }
  .bz-h3up-fld-h b { color:var(--u-accent); font-weight:600; font-size:10px; }
  .bz-h3up-fld select, .bz-h3up-fld input {
    width:100%; min-width:0; height:29px; padding:4px 8px; font:inherit; font-size:12px;
    font-variant-numeric:tabular-nums; background:var(--u-deep); color:var(--u-ink);
    border:1px solid var(--u-line2); border-radius:8px; text-overflow:ellipsis; }
  .bz-h3up-fld select:hover, .bz-h3up-fld input:hover { border-color:var(--u-accent-line); }
  .bz-h3up-fld input[type="number"] { text-align:center; -moz-appearance:textfield; appearance:textfield; }
  .bz-h3up-fld input[type="number"]::-webkit-outer-spin-button,
  .bz-h3up-fld input[type="number"]::-webkit-inner-spin-button { -webkit-appearance:none; margin:0; }
  .bz-h3up-fld input.hi { border-color:var(--u-accent-line); background:var(--u-accent-soft);
    color:var(--u-accent); font-weight:700; }
  .bz-h3up-fld input:disabled, .bz-h3up-fld select:disabled { opacity:.5; cursor:not-allowed; }
  .bz-h3up-num { display:flex; align-items:stretch; width:100%; min-width:0; height:29px;
    background:var(--u-deep); border:1px solid var(--u-line2); border-radius:8px; overflow:hidden;
    transition:border-color .15s; }
  .bz-h3up-num:hover, .bz-h3up-num:focus-within { border-color:var(--u-accent-line); }
  .bz-h3up-num.hi { border-color:var(--u-accent-line); background:var(--u-accent-soft); }
  .bz-h3up-num input[type="number"] { flex:1 1 0; width:100%; min-width:0; height:100%;
    padding:0 2px 0 6px; border:0; border-radius:0; background:transparent; text-align:center;
    outline:none; box-shadow:none; }
  .bz-h3up-num.hi input[type="number"] { color:var(--u-accent); font-weight:700; background:transparent; }
  .bz-h3up-spin { display:flex; flex-direction:column; flex:0 0 18px; border-left:1px solid var(--u-line); }
  .bz-h3up-spin-btn { flex:1 1 0; display:flex; align-items:center; justify-content:center;
    padding:0; margin:0; border:0; background:transparent; color:var(--u-ink3); cursor:pointer;
    transition:background .12s, color .12s; }
  .bz-h3up-spin-btn + .bz-h3up-spin-btn { border-top:1px solid var(--u-line); }
  .bz-h3up-spin-btn:hover { background:var(--u-accent-soft); color:var(--u-accent); }
  .bz-h3up-spin-btn:active { background:var(--u-accent); color:#fff; }
  .bz-h3up-spin-btn svg { width:8px; height:5px; display:block; fill:currentColor; pointer-events:none; }

  .bz-h3up-file { display:grid; grid-template-columns:minmax(0,1fr) auto; align-items:center; gap:6px;
    width:100%; min-width:0; min-height:31px; padding:5px 9px; text-align:left; color:var(--u-ink);
    background:var(--u-deep); border:1px solid var(--u-line2); border-radius:8px; font:inherit; cursor:pointer; }
  .bz-h3up-file:hover { border-color:var(--u-accent-line); }
  .bz-h3up-file.primary { border-color:var(--u-accent-line); font-weight:600; }
  .bz-h3up-file-nm { min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
  .bz-h3up-file-arrow { color:var(--u-ink3); font-size:10px; }

  .bz-h3up-sw-row { display:flex; align-items:center; justify-content:space-between; gap:8px; margin-bottom:0; }
  .bz-h3up-sw-lbl { font-size:11.5px; font-weight:650; color:var(--u-ink); }
  .bz-h3up-switch { appearance:none; -webkit-appearance:none; width:31px; height:17px; border-radius:999px;
    background:var(--u-line2); position:relative; cursor:pointer; margin:0; transition:background .15s; flex-shrink:0; }
  .bz-h3up-switch::after { content:""; position:absolute; top:2px; left:2px; width:13px; height:13px;
    border-radius:50%; background:#ffffff; box-shadow:0 1px 2px rgba(0,0,0,.22); transition:transform .15s; }
  .bz-h3up-switch:checked { background:var(--u-accent); }
  .bz-h3up-switch:checked::after { transform:translateX(14px); }

  .bz-h3up-vram { display:grid; grid-template-columns:repeat(6,minmax(0,1fr)); gap:4px; }
  .bz-h3up-vram button { height:29px; padding:0 2px; border-radius:8px; background:var(--u-deep);
    border:1px solid var(--u-line2); color:var(--u-ink2); font:inherit; font-size:10.5px; font-weight:650;
    cursor:pointer; font-variant-numeric:tabular-nums; }
  .bz-h3up-vram button:hover:not(:disabled) { border-color:var(--u-accent-line); color:var(--u-ink); }
  .bz-h3up-vram button[aria-pressed="true"] { background:var(--u-accent); border-color:var(--u-accent);
    color:#ffffff; box-shadow:0 2px 7px rgba(91,107,255,.28); }
  .bz-h3up-vram.off { opacity:.42; pointer-events:none; }
  .bz-h3up-dim { opacity:.42; pointer-events:none; }

  .bz-h3up-segsw { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:3px; padding:3px;
    border-radius:9px; background:var(--u-deep); border:1px solid var(--u-line); }
  .bz-h3up-segsw button { height:25px; border:0; border-radius:7px; background:transparent;
    color:var(--u-ink2); font:inherit; font-size:11.5px; font-weight:650; cursor:pointer; }
  .bz-h3up-segsw button[aria-pressed="true"] { background:var(--u-dark); color:var(--u-dark-ink); }

  .bz-h3up-chart { flex:1 1 auto; display:flex; flex-direction:column; background:var(--u-deep);
    border:1px solid var(--u-line); border-radius:9px; padding:6px 8px 4px; }
  .bz-h3up-chart-h { display:flex; align-items:center; justify-content:space-between; gap:6px;
    font-size:10.5px; color:var(--u-ink3); margin-bottom:3px; font-variant-numeric:tabular-nums; }
  .bz-h3up-chart-h b { color:var(--u-accent); font-weight:650; }
  .bz-h3up-chart-h[data-err="true"] b { color:var(--u-err); }
  .bz-h3up-svg { display:block; width:100%; flex:1 1 auto; min-height:84px; height:100%; overflow:visible; user-select:none; touch-action:none; }
  .bz-h3up-ui.is-narrow .bz-h3up-svg { flex:0 0 auto; height:86px; }
  .bz-h3up-pt { cursor:ns-resize; }
  .bz-h3up-presets { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:4px; }
  .bz-h3up-presets button { padding:3px 2px; border-radius:999px; font:inherit; font-size:10.5px; font-weight:600;
    background:var(--u-deep); border:1px solid var(--u-line2); color:var(--u-ink2); cursor:pointer;
    white-space:nowrap; overflow:hidden; text-overflow:ellipsis; text-align:center; }
  .bz-h3up-presets button:hover { border-color:var(--u-accent-line); color:var(--u-ink); }
  .bz-h3up-presets button.on { background:var(--u-accent-soft); border-color:var(--u-accent-line); color:var(--u-accent); }

  .bz-h3up-seed { display:grid; grid-template-columns:minmax(0,1fr) auto; gap:5px; align-items:center; }
  .bz-h3up-seed input { text-align:left !important; }
  .bz-h3up-seed-btn { min-width:29px; height:29px; padding:0 7px; border:1px solid var(--u-line2);
    border-radius:8px; background:var(--u-deep); color:var(--u-ink2); font:inherit; cursor:pointer; }
  .bz-h3up-seed-btn:hover { border-color:var(--u-accent-line); color:var(--u-accent); }

  .bz-h3up-run { margin-top:10px; background:var(--u-card); border:1px solid var(--u-line);
    border-radius:12px; padding:9px 11px; box-shadow:var(--u-shadow); }
  .bz-h3up-run-top { display:flex; align-items:center; justify-content:space-between; gap:8px; flex-wrap:wrap; }
  .bz-h3up-run-l { display:flex; align-items:center; gap:7px; }
  .bz-h3up-run-prompt { display:inline-flex; align-items:center; gap:5px; font-size:12px; font-weight:700; color:var(--u-ink); }
  .bz-h3up-run-prompt code { font-family:ui-monospace,SFMono-Regular,Consolas,monospace; font-size:11.5px; color:var(--u-accent); }
  .bz-h3up-run-badge { padding:1px 8px; border-radius:999px; font-size:10.5px; font-weight:650;
    background:var(--u-deep); color:var(--u-ink2); border:1px solid var(--u-line2); }
  .bz-h3up-run[data-state="running"] .bz-h3up-run-badge { background:var(--u-lime); border-color:transparent; color:var(--u-lime-ink); }
  .bz-h3up-run[data-state="success"] .bz-h3up-run-badge { background:rgba(22,163,74,.14); border-color:rgba(22,163,74,.35); color:var(--u-ok); }
  .bz-h3up-run[data-state="error"] .bz-h3up-run-badge { background:rgba(220,38,38,.14); border-color:rgba(220,38,38,.35); color:var(--u-err); }
  .bz-h3up-run-r { font-size:11px; color:var(--u-ink3); font-variant-numeric:tabular-nums; }
  .bz-h3up-run-r strong { color:var(--u-ink); font-weight:650; }
  .bz-h3up-segbar { display:grid; grid-template-columns:repeat(20,minmax(0,1fr)); gap:3px; margin:8px 0 5px; }
  .bz-h3up-seg { height:7px; border-radius:2.5px; background:var(--u-seg-off); transition:background .2s; }
  .bz-h3up-seg.lit-g { background:#22c55e; }
  .bz-h3up-seg.lit-b { background:#5b6bff; }
  .bz-h3up-seg.lit-c { background:#38bdf8; }
  .bz-h3up-seg.lit-o { background:#f59e0b; }
  .bz-h3up-seg.lit-err { background:#ef4444; }
  .bz-h3up-log { font-size:11px; color:var(--u-ink3); white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  `;
  document.head.append(style);
}

function segColorClass(i, state) {
  if (state === "error") return "lit-err";
  if (i < 5) return "lit-g";
  if (i < 11) return "lit-b";
  if (i < 16) return "lit-c";
  return "lit-o";
}

function createFilePicker(widget, onPick, { label, folder, primary = false }) {
  const btn = el("button", primary ? "bz-h3up-file primary" : "bz-h3up-file");
  btn.type = "button";
  const nm = el("span", "bz-h3up-file-nm");
  const arr = el("span", "bz-h3up-file-arrow", "▾");
  btn.append(nm, arr);
  let close = () => {};
  btn.onclick = event => {
    const values = widget.options?.values || [];
    close = openTreePopup(btn, values, widget.value, val => {
      onPick(val);
      paint();
      btn.focus();
    }, event, {
      placeholder: `搜索${label}名称或目录`,
      emptyMessage: `未找到${label}，请检查 models/${folder} 目录。`,
      wrapFileNames: true,
    });
  };
  function paint() {
    const raw = String(widget.value || "");
    const base = raw ? raw.split(/[\\/]/).at(-1).replace(/\.safetensors$/i, "") : `选择${label}`;
    nm.textContent = base;
    btn.title = raw || `选择${label}`;
  }
  return { btn, paint, close: () => close() };
}

function buildInteractiveChart(onDragChange) {
  const wrap = el("div", "bz-h3up-chart");
  const head = el("div", "bz-h3up-chart-h");
  const title = el("span", "", "衰减曲线预览");
  const badge = el("b", "", "");
  head.append(title, badge);
  const VB_H = 92;
  const svg = svgEl("svg", { class: "bz-h3up-svg", viewBox: `0 0 220 ${VB_H}`, preserveAspectRatio: "none" });
  wrap.append(head, svg);

  const padL = 22, padR = 8, padT = 10, padB = 10;
  const W = 220 - padL - padR;
  const H = VB_H - padT - padB;
  let activeDrag = null;
  let lastVals = [];
  let isCustomMode = true;

  function onPointerMove(e) {
    if (!activeDrag) return;
    const rect = svg.getBoundingClientRect();
    const yRatio = Math.max(0, Math.min(1, (e.clientY - rect.top) / Math.max(1, rect.height)));
    const svgY = yRatio * VB_H;
    const v = Math.max(0.01, Math.min(1.0, 1 - (svgY - padT) / H));
    const idx = activeDrag.index;
    const next = lastVals.slice();
    const upper = idx === 0 ? 1.0 : Math.max(0.02, next[idx - 1] - 0.01);
    const lower = idx === next.length - 1 ? 0.0 : Math.min(0.99, next[idx + 1] + 0.01);
    next[idx] = Number(Math.max(lower, Math.min(upper, v)).toFixed(3));
    onDragChange(next.map(x => x.toFixed(3)).join(", "));
  }
  function onPointerUp() {
    if (!activeDrag) return;
    activeDrag = null;
    window.removeEventListener("pointermove", onPointerMove);
    window.removeEventListener("pointerup", onPointerUp);
  }

  function paint({ mode, customText, steps, denoise }) {
    isCustomMode = mode === "自定义序列";
    svg.replaceChildren();
    for (const frac of [0, 0.5, 1]) {
      const y = padT + H * frac;
      svg.append(svgEl("line", {
        x1: padL, y1: y, x2: padL + W, y2: y,
        stroke: "currentColor", "stroke-opacity": frac === 0.5 ? "0.14" : "0.10",
        "stroke-dasharray": frac === 0.5 ? "3 3" : "",
      }));
      const lbl = svgEl("text", {
        x: padL - 4, y: y + 3, "text-anchor": "end",
        fill: "currentColor", "fill-opacity": "0.45", "font-size": "8",
      });
      lbl.textContent = (1 - frac).toFixed(1);
      svg.append(lbl);
    }

    let vals = [];
    if (mode === "自定义序列") {
      const parsed = parseSigmas(customText);
      title.textContent = "衰减曲线（可上下拖点）";
      if (!parsed.valid) {
        head.dataset.err = "true";
        badge.textContent = parsed.err;
        return;
      }
      head.dataset.err = "false";
      if (parsed.skip) {
        badge.textContent = "0 步 · 仅放大不重绘";
        return;
      }
      vals = parsed.values;
      badge.textContent = `${vals.length - 1} 步 · 起始 ${vals[0].toFixed(3)}`;
    } else {
      title.textContent = "自动调度曲线预览";
      head.dataset.err = "false";
      vals = previewAutoSigmas(steps, denoise);
      if (vals.length <= 1) {
        badge.textContent = "去噪 0 · 仅放大";
        return;
      }
      badge.textContent = `${vals.length - 1} 步 · 去噪 ${Number(denoise).toFixed(2)}`;
    }

    lastVals = vals;
    const stepCount = Math.max(1, vals.length - 1);
    const pts = vals.map((v, i) => [
      padL + (i / stepCount) * W,
      padT + (1 - Math.max(0, Math.min(1, v))) * H,
    ]);

    const gradId = `bz-u-g-${Math.random().toString(36).slice(2, 8)}`;
    const defs = svgEl("defs");
    const lg = svgEl("linearGradient", { id: gradId, x1: "0", y1: "0", x2: "0", y2: "1" });
    lg.append(svgEl("stop", { offset: "0%", "stop-color": "var(--u-accent)", "stop-opacity": "0.28" }));
    lg.append(svgEl("stop", { offset: "100%", "stop-color": "var(--u-accent)", "stop-opacity": "0.02" }));
    defs.append(lg);
    svg.append(defs);

    const areaD = `M ${pts[0][0]},${padT + H} `
      + pts.map(([x, y]) => `L ${x.toFixed(1)},${y.toFixed(1)}`).join(" ")
      + ` L ${pts.at(-1)[0].toFixed(1)},${padT + H} Z`;
    svg.append(svgEl("path", { d: areaD, fill: `url(#${gradId})` }));

    const lineD = pts.map(([x, y], i) => `${i ? "L" : "M"} ${x.toFixed(1)},${y.toFixed(1)}`).join(" ");
    svg.append(svgEl("path", {
      d: lineD, fill: "none", stroke: "var(--u-accent)",
      "stroke-width": "2.1", "stroke-linecap": "round", "stroke-linejoin": "round",
    }));

    if (pts.length <= 12) {
      pts.forEach(([x, y], idx) => {
        const draggable = isCustomMode && idx < pts.length - 1;
        const c = svgEl("circle", {
          cx: x.toFixed(1), cy: y.toFixed(1), r: draggable ? "3.4" : "2.6",
          fill: "var(--u-card)", stroke: "var(--u-accent)", "stroke-width": "1.8",
          class: draggable ? "bz-h3up-pt" : "",
        });
        if (draggable) {
          c.addEventListener("pointerdown", e => {
            e.stopPropagation();
            e.preventDefault();
            activeDrag = { index: idx };
            window.addEventListener("pointermove", onPointerMove);
            window.addEventListener("pointerup", onPointerUp);
          });
        }
        svg.append(c);
      });
    }
  }

  return {
    view: wrap,
    paint,
    dispose() { onPointerUp(); },
  };
}

function attachProPanel(node) {
  if (node._bzH3UpProPanel || typeof node.addDOMWidget !== "function") return;
  installStyle();

  const knownNames = new Set([
    "放大模型", "放大倍数",
    "Sigma模式", "自定义Sigmas", "采样器", "调度器", "步数", "去噪强度",
    "随机种子", "control_after_generate",
    "空间分块", "显存预设", "时间分块", "每块帧数", "重叠帧数",
    "音频重绘强度", "潜空间锐化",
  ]);
  const widgets = new Map();
  for (const w of (node.widgets || [])) {
    if (knownNames.has(w.name)) widgets.set(w.name, w);
  }
  if (!widgets.has("放大模型") || !widgets.has("采样器")) return;

  const defaults = Object.fromEntries([...widgets].map(([k, w]) => [k, w.value]));
  for (const w of widgets.values()) {
    w.hidden = true;
    w.computeSize = () => [0, -4];
    w.draw = () => {};
    w.mouse = () => {};
  }

  const wrap = el("div", "bz-h3up-ui");
  for (const ev of ["pointerdown", "mousedown", "keydown"]) {
    wrap.addEventListener(ev, e => e.stopPropagation());
  }

  // 顶栏
  const head = el("div", "bz-h3up-head");
  const headL = el("div", "bz-h3up-head-l");
  const headR = el("div", "bz-h3up-head-r");
  headL.append(el("span", "bz-h3up-badge pro", "PRO 三合一"));
  const readyBadge = el("span", "bz-h3up-badge lime", "三合一就绪");
  const themeBtn = el("button", "bz-h3up-theme");
  themeBtn.type = "button";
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
  headR.append(readyBadge, themeBtn);
  head.append(headL, headR);

  // 主体双栏
  const cols = el("div", "bz-h3up-cols");
  const colL = el("div", "bz-h3up-col");
  const colR = el("div", "bz-h3up-col");
  cols.append(colL, colR);

  // ── 左栏卡 1：放大与画质增强 ──
  const upCard = el("section", "bz-h3up-card");
  const upHead = el("div", "bz-h3up-card-h");
  upHead.append(el("span", "bz-h3up-card-t", "放大与画质增强"), el("span", "bz-h3up-card-sub", "等比潜空间 3D/2D"));
  const upStack = el("div", "bz-h3up-stack");

  const upModelPicker = createFilePicker(widgets.get("放大模型"), v => write("放大模型", v), {
    label: "放大模型", folder: "latent_upscale_models", primary: true,
  });
  const upModelFld = el("div", "bz-h3up-fld");
  upModelFld.append(el("div", "bz-h3up-fld-h", "放大模型"), upModelPicker.btn);

  function makeNumField(key, label, { step = "0.05", min, max, hi = false, int = false, snapFn = null } = {}) {
    const w = widgets.get(key);
    const fld = el("div", "bz-h3up-fld");
    const h = el("div", "bz-h3up-fld-h");
    const lbl = el("span", "", label);
    const hint = el("b", "", "");
    h.append(lbl, hint);
    const stepStr = String(step);
    const numStep = Math.max(1e-6, Number(stepStr) || (int ? 1 : 0.05));
    const decimals = int ? 0 : (stepStr.includes(".") ? stepStr.split(".")[1].length : 0);

    const box = el("div", hi ? "bz-h3up-num hi" : "bz-h3up-num");
    const inp = el("input");
    inp.type = "number";
    inp.step = stepStr;
    if (min !== undefined) inp.min = String(min);
    if (max !== undefined) inp.max = String(max);

    const clamp = v => {
      let out = v;
      if (min !== undefined) out = Math.max(min, out);
      if (max !== undefined) out = Math.min(max, out);
      return int ? Math.round(out) : Number(out.toFixed(decimals));
    };
    const bump = dir => {
      const base = Number.isFinite(inp.valueAsNumber) ? inp.valueAsNumber : Number(w?.value ?? 0);
      let next = base + dir * numStep;
      if (snapFn) next = snapFn(next);
      write(key, clamp(next));
    };

    inp.onchange = () => {
      const val = inp.valueAsNumber;
      if (Number.isFinite(val)) write(key, clamp(val));
      else refresh();
    };
    inp.onkeydown = e => { if (e.key === "Enter") { e.preventDefault(); inp.onchange(); inp.blur(); } };

    const spin = el("div", "bz-h3up-spin");
    const mkArrow = (dir, title, pathD) => {
      const b = el("button", "bz-h3up-spin-btn");
      b.type = "button";
      b.title = title;
      b.setAttribute("aria-label", `${label}${title}`);
      const s = svgEl("svg", { viewBox: "0 0 8 5", "aria-hidden": "true" });
      s.append(svgEl("path", { d: pathD }));
      b.append(s);
      b.onpointerdown = e => e.stopPropagation();
      b.onclick = e => { e.stopPropagation(); bump(dir); };
      return b;
    };
    spin.append(
      mkArrow(1, `增加 ${stepStr}`, "M4 0.5L7.5 4.5H0.5Z"),
      mkArrow(-1, `减少 ${stepStr}`, "M0.5 0.5H7.5L4 4.5Z"),
    );
    box.append(inp, spin);
    fld.append(h, box);
    return { fld, inp, hint, w };
  }

  function makeSelectField(key, label) {
    const w = widgets.get(key);
    const fld = el("label", "bz-h3up-fld");
    fld.append(el("div", "bz-h3up-fld-h", label));
    const sel = el("select");
    for (const v of (w?.options?.values || [])) {
      const opt = el("option", "", String(v));
      opt.value = String(v);
      sel.append(opt);
    }
    sel.onchange = () => write(key, sel.value);
    fld.append(sel);
    return { fld, sel };
  }

  const fScale = makeNumField("放大倍数", "放大倍数", { step: "0.05", min: 1.0, max: 4.0, hi: true });
  const fSharp = makeNumField("潜空间锐化", "潜空间锐化", { step: "0.02", min: 0.0, max: 0.5 });
  const fAudio = makeNumField("音频重绘强度", "音频重绘", { step: "0.05", min: 0.0, max: 1.0 });
  const triGrid = el("div", "bz-h3up-grid3");
  triGrid.append(fScale.fld, fSharp.fld, fAudio.fld);

  upStack.append(upModelFld, triGrid);
  upCard.append(upHead, upStack);

  // ── 中通栏卡：时空分块与显存（左右对称双列） ──
  const tileCard = el("section", "bz-h3up-card bz-h3up-tile-card");
  const tileHead = el("div", "bz-h3up-card-h");
  tileHead.append(el("span", "bz-h3up-card-t", "时空分块与显存"), el("span", "bz-h3up-card-sub", "独立开关 · 自动兜底"));

  const tileGrid = el("div", "bz-h3up-tile-grid");
  const spPane = el("div", "bz-h3up-tile-pane");
  const spRow = el("div", "bz-h3up-sw-row");
  const spSwitch = el("input", "bz-h3up-switch");
  spSwitch.type = "checkbox";
  spSwitch.onchange = () => write("空间分块", spSwitch.checked);
  spRow.append(el("span", "bz-h3up-sw-lbl", "空间分块（长边单轴）"), spSwitch);

  const vramFld = el("div", "bz-h3up-fld");
  vramFld.append(el("div", "bz-h3up-fld-h", "显存预设"));
  const vramWrap = el("div", "bz-h3up-vram");
  const vramValues = widgets.get("显存预设")?.options?.values || ["4 GB", "6 GB", "8 GB", "12 GB", "16 GB", "24 GB"];
  const vramBtns = vramValues.map(val => {
    const b = el("button", "", String(val).replace(/\s*GB/i, "G"));
    b.type = "button";
    b.title = `显存预设 ${val}`;
    b.onclick = () => write("显存预设", val);
    vramWrap.append(b);
    return [val, b];
  });
  vramFld.append(vramWrap);
  spPane.append(spRow, vramFld);

  const tmPane = el("div", "bz-h3up-tile-pane");
  const tmRow = el("div", "bz-h3up-sw-row");
  const tmSwitch = el("input", "bz-h3up-switch");
  tmSwitch.type = "checkbox";
  tmSwitch.onchange = () => write("时间分块", tmSwitch.checked);
  tmRow.append(el("span", "bz-h3up-sw-lbl", "时间分块（长片分段）"), tmSwitch);

  const fChunk = makeNumField("每块帧数", "每块帧数", { int: true, step: "17", min: 5, max: 2000, snapFn: snapH3Frames });
  const fOverlap = makeNumField("重叠帧数", "重叠帧数", { int: true, step: "17", min: 5, max: 1000, snapFn: snapH3Frames });
  const tmGrid = el("div", "bz-h3up-grid2");
  tmGrid.append(fChunk.fld, fOverlap.fld);
  tmPane.append(tmRow, tmGrid);

  tileGrid.append(spPane, tmPane);
  tileCard.append(tileHead, tileGrid);

  // ── 右栏卡：Sigma 调度曲线（独占右栏，与左栏等高齐平） ──
  const sigCard = el("section", "bz-h3up-card bz-h3up-card-fill");
  const sigHead = el("div", "bz-h3up-card-h");
  const sigSub = el("span", "bz-h3up-card-sub", "已替代外部 Sigmas 节点");
  sigHead.append(el("span", "bz-h3up-card-t", "Sigma 调度曲线"), sigSub);
  const sigStack = el("div", "bz-h3up-stack");

  const modeSeg = el("div", "bz-h3up-segsw");
  const modeBtns = ["自定义序列", "自动调度"].map(m => {
    const b = el("button", "", m);
    b.type = "button";
    b.onclick = () => write("Sigma模式", m);
    modeSeg.append(b);
    return [m, b];
  });

  const chart = buildInteractiveChart(nextStr => write("自定义Sigmas", nextStr));

  const customBox = el("div", "bz-h3up-stack");
  const sigFld = el("label", "bz-h3up-fld");
  sigFld.append(el("div", "bz-h3up-fld-h", "Sigma 数值序列"));
  const sigInput = el("input");
  sigInput.type = "text";
  sigInput.placeholder = "如 0.636, 0.318, 0.000";
  sigInput.onchange = () => write("自定义Sigmas", sigInput.value);
  sigInput.onkeydown = e => { if (e.key === "Enter") { e.preventDefault(); sigInput.onchange(); sigInput.blur(); } };
  sigFld.append(sigInput);

  const presetWrap = el("div", "bz-h3up-presets");
  const presetBtns = SIGMA_PRESETS.map(([lbl, seq]) => {
    const b = el("button", "", lbl);
    b.type = "button";
    b.title = seq;
    b.onclick = () => {
      write("Sigma模式", "自定义序列");
      write("自定义Sigmas", seq);
    };
    presetWrap.append(b);
    return [seq, b];
  });
  customBox.append(sigFld, presetWrap);

  const autoBox = el("div", "bz-h3up-grid3");
  const fSched = makeSelectField("调度器", "调度器");
  const fSteps = makeNumField("步数", "步数", { int: true, step: "1", min: 1, max: 10000 });
  const fDenoise = makeNumField("去噪强度", "去噪强度", { step: "0.01", min: 0.0, max: 1.0 });
  autoBox.append(fSched.fld, fSteps.fld, fDenoise.fld);

  sigStack.append(modeSeg, chart.view, customBox, autoBox);
  sigCard.append(sigHead, sigStack);

  // ── 左栏卡 2：采样核心 ──
  const smpCard = el("section", "bz-h3up-card");
  const smpHead = el("div", "bz-h3up-card-h");
  const syncBadge = el("span", "bz-h3up-card-sub ok", "逐步同步分块 ✓");
  smpHead.append(el("span", "bz-h3up-card-t", "采样核心"), syncBadge);
  const smpStack = el("div", "bz-h3up-stack");

  const fSampler = makeSelectField("采样器", "采样器");
  const seedCtrlRow = el("div", "bz-h3up-grid-seed");

  const seedFld = el("label", "bz-h3up-fld");
  seedFld.append(el("div", "bz-h3up-fld-h", "随机种子"));
  const seedWrap = el("div", "bz-h3up-seed");
  const seedInp = el("input");
  seedInp.type = "number";
  seedInp.step = "1";
  seedInp.min = "0";
  seedInp.onchange = () => {
    const v = seedInp.valueAsNumber;
    if (Number.isFinite(v)) write("随机种子", Math.max(0, Math.round(v)));
    else refresh();
  };
  seedInp.onkeydown = e => { if (e.key === "Enter") { e.preventDefault(); seedInp.onchange(); seedInp.blur(); } };
  const randBtn = el("button", "bz-h3up-seed-btn", "🎲");
  randBtn.type = "button";
  randBtn.title = "随机生成新种子";
  randBtn.onclick = () => write("随机种子", Math.floor(Math.random() * 0x7fffffff));
  seedWrap.append(seedInp, randBtn);
  seedFld.append(seedWrap);

  const fCtrlGen = widgets.has("control_after_generate")
    ? makeSelectField("control_after_generate", "生成后控制")
    : null;
  seedCtrlRow.append(seedFld);
  if (fCtrlGen) seedCtrlRow.append(fCtrlGen.fld);

  smpStack.append(fSampler.fld, seedCtrlRow);
  smpCard.append(smpHead, smpStack);
  colL.append(upCard, smpCard);
  colR.append(sigCard);

  // ── 底部通栏：执行管线监控 ──
  const runCard = el("section", "bz-h3up-run");
  runCard.dataset.state = "idle";
  const runTop = el("div", "bz-h3up-run-top");
  const runL = el("div", "bz-h3up-run-l");
  const runPrompt = el("span", "bz-h3up-run-prompt");
  runPrompt.append(el("code", "", ">_"), el("span", "", "执行管线"));
  const runBadge = el("span", "bz-h3up-run-badge", "待命");
  runL.append(runPrompt, runBadge);
  const runR = el("div", "bz-h3up-run-r");
  const vramVal = el("strong", "", "—");
  const timeVal = el("strong", "", "—");
  runR.append("显存 ", vramVal, " · 耗时 ", timeVal);
  runTop.append(runL, runR);

  const segBar = el("div", "bz-h3up-segbar");
  const segs = Array.from({ length: PROG_SEGMENTS }, () => {
    const s = el("i", "bz-h3up-seg");
    segBar.append(s);
    return s;
  });
  const logLine = el("div", "bz-h3up-log");
  runCard.append(runTop, segBar, logLine);

  wrap.append(head, cols, tileCard, runCard);

  let runState = null;

  function paintRun() {
    const st = runState?.state || "idle";
    runCard.dataset.state = st;
    runBadge.textContent = ({
      idle: "待命",
      running: "执行中",
      success: "已完成",
      error: "运行失败",
    })[st] || st;
    vramVal.textContent = Number.isFinite(runState?.vram_gb) ? `${runState.vram_gb.toFixed(2)} GB` : "—";
    timeVal.textContent = formatTime(runState?.elapsed);

    const ratio = st === "success" ? 1
      : st === "running" ? Math.max(0.1, Math.min(1, Number(runState?.progress) || 0.2))
      : st === "error" ? 0.25 : 0;
    const lit = ratio > 0 ? Math.max(1, Math.round(ratio * PROG_SEGMENTS)) : 0;
    segs.forEach((s, i) => {
      s.className = "bz-h3up-seg" + (i < lit ? ` ${segColorClass(i, st)}` : "");
    });

    if (runState?.message) {
      logLine.textContent = runState.message;
    } else {
      const scale = Number(widgets.get("放大倍数").value || 1).toFixed(2);
      const mode = widgets.get("Sigma模式").value;
      const sigDesc = mode === "自定义序列"
        ? (() => {
            const p = parseSigmas(widgets.get("自定义Sigmas").value);
            return p.valid ? (p.skip ? "仅放大" : `${p.values.length - 1}步自定义Sigma`) : "Sigma待修正";
          })()
        : `${widgets.get("步数").value}步自动(${widgets.get("调度器").value})`;
      const spOn = widgets.get("空间分块").value === true;
      const tmOn = widgets.get("时间分块").value === true;
      const tileDesc = [
        spOn ? `空间 ${widgets.get("显存预设").value}` : "空间自动",
        tmOn ? `时间 ${snapH3Frames(widgets.get("每块帧数").value)}/${snapH3Frames(widgets.get("重叠帧数").value)}` : "整条时间",
      ].join(" + ");
      logLine.textContent = `${scale}× 放大 · ${sigDesc} · ${tileDesc}`;
    }
    logLine.title = logLine.textContent;
  }

  function refresh() {
    upModelPicker.paint();

    fScale.inp.value = String(widgets.get("放大倍数").value ?? 1.2);
    fSharp.inp.value = String(widgets.get("潜空间锐化").value ?? 0.1);
    fAudio.inp.value = String(widgets.get("音频重绘强度").value ?? 0);

    const spOn = widgets.get("空间分块").value === true;
    spSwitch.checked = spOn;
    vramWrap.classList.toggle("off", !spOn);
    const curVram = String(widgets.get("显存预设").value ?? "12 GB");
    for (const [val, btn] of vramBtns) {
      btn.setAttribute("aria-pressed", String(val === curVram));
    }

    const tmOn = widgets.get("时间分块").value === true;
    tmSwitch.checked = tmOn;
    tmGrid.classList.toggle("bz-h3up-dim", !tmOn);
    const cf = Number(widgets.get("每块帧数").value ?? 124);
    const of = Number(widgets.get("重叠帧数").value ?? 22);
    fChunk.inp.value = String(cf);
    fOverlap.inp.value = String(of);
    const snapCf = snapH3Frames(cf);
    const snapOf = snapH3Frames(of);
    fChunk.hint.textContent = snapCf === cf ? "5+17n ✓" : `→ ${snapCf}`;
    fOverlap.hint.textContent = snapOf === of && snapOf < snapCf ? "合法 ✓" : `→ ${Math.min(snapOf, Math.max(5, snapCf - 17))}`;

    const mode = String(widgets.get("Sigma模式").value ?? "自定义序列");
    sigSub.textContent = "已替代外部 Sigmas 节点";
    for (const [m, b] of modeBtns) {
      b.setAttribute("aria-pressed", String(m === mode));
    }
    customBox.hidden = mode !== "自定义序列";
    autoBox.hidden = mode !== "自动调度";

    const curSig = String(widgets.get("自定义Sigmas").value ?? "");
    sigInput.value = curSig;
    const norm = s => s.split(/[\s,，]+/).filter(Boolean).map(Number).join(",");
    for (const [seq, b] of presetBtns) {
      b.classList.toggle("on", Boolean(curSig) && norm(curSig) === norm(seq));
    }
    fSched.sel.value = String(widgets.get("调度器").value ?? "beta");
    fSteps.inp.value = String(widgets.get("步数").value ?? 2);
    fDenoise.inp.value = String(widgets.get("去噪强度").value ?? 0.5);

    chart.paint({
      mode,
      customText: curSig,
      steps: widgets.get("步数").value,
      denoise: widgets.get("去噪强度").value,
    });

    const smp = String(widgets.get("采样器").value ?? "dmad_renoise");
    fSampler.sel.value = smp;
    const isSync = SYNC_SAMPLERS.has(smp);
    syncBadge.textContent = isSync ? "逐步同步分块 ✓" : "逐块融合模式";
    syncBadge.classList.toggle("ok", isSync);
    seedInp.value = String(widgets.get("随机种子").value ?? 0);
    if (fCtrlGen) fCtrlGen.sel.value = String(widgets.get("control_after_generate").value ?? "fixed");

    const hasModel = String(widgets.get("放大模型").value || "").trim() && !String(widgets.get("放大模型").value).startsWith("(");
    readyBadge.textContent = hasModel ? "三合一就绪" : "请选择放大模型";
    readyBadge.classList.toggle("lime", Boolean(hasModel));

    paintRun();
  }

  function write(key, value) {
    const w = widgets.get(key);
    if (!w) return;
    if (w.value === value) {
      refresh();
      return;
    }
    node.graph?.beforeChange();
    w.value = value;
    node.properties[STATE_KEY] = Object.fromEntries([...widgets].map(([k, item]) => [k, item.value]));
    w.callback?.(value, app.canvas, node);
    node.graph?.afterChange();
    node.setDirtyCanvas?.(true, true);
    refresh();
  }

  function onStatus({ detail }) {
    if (String(detail?.node) === String(node.id) && node.graph === app.graph) {
      runState = detail;
      paintRun();
    }
  }
  api.addEventListener(STATUS_EVENT, onStatus);

  // 严格遵守 AGENTS.md 节点开发铁律：双通道高度推导 + onResize 唯一宽度写入口
  let height = 320;
  const dom = node.addDOMWidget("h3up_pro_panel", "h3up_pro_panel", wrap, {
    serialize: false,
    getMinHeight: () => height,
    getMaxHeight: () => height,
  });
  dom.computeSize = () => [node.size[0], height];
  dom.computeLayoutSize = () => ({ minHeight: height, maxHeight: height, minWidth: MIN_W });
  node._bzH3UpProPanel = dom;

  const wantWidth = () => {
    const saved = Number(node.properties[W_KEY]);
    if (Number.isFinite(saved) && saved >= MIN_W) return saved;
    return Math.max(node.size[0] || 0, DEFAULT_W);
  };

  function syncNarrow(w) {
    const narrow = w < NARROW_BP;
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

  const resizeObs = new ResizeObserver(() => {
    if (!Number.isFinite(Number(node.properties[W_KEY]))) {
      node.properties[W_KEY] = Math.max(DEFAULT_W, Math.round(node.size[0] || 0));
    }
    syncNarrow(wrap.clientWidth || node.size[0] || DEFAULT_W);
    const measured = Math.ceil(wrap.scrollHeight);
    if (measured > 0 && height !== measured) {
      height = measured;
      if (app.canvas?.resizing_node === node) node.setDirtyCanvas?.(true, true);
      else applySize();
    }
  });
  resizeObs.observe(wrap);

  const prevResize = node.onResize;
  node.onResize = function (size) {
    prevResize?.call(this, size);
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

  const prevConfigure = node.onConfigure;
  node.onConfigure = function (info) {
    prevConfigure?.call(this, info);
    const saved = this.properties[STATE_KEY];
    if (saved && typeof saved === "object") {
      for (const [k, w] of widgets) {
        if (Object.prototype.hasOwnProperty.call(saved, k)) {
          const cand = saved[k];
          const vals = w.options?.values;
          const ok = Array.isArray(vals) ? vals.includes(cand)
            : typeof defaults[k] === "number" ? Number.isFinite(cand)
            : typeof cand === typeof defaults[k];
          if (ok) w.value = cand;
        }
      }
    }
    applyTheme(this.properties[THEME_KEY] === "dark" ? "dark" : "light");
    refresh();
    const savedW = Number(this.properties[W_KEY]);
    if (Number.isFinite(savedW) && savedW >= MIN_W && Math.abs(this.size[0] - savedW) > 1) {
      syncNarrow(savedW);
      this.setSize([savedW, this.computeSize()[1]]);
    } else {
      syncNarrow(this.size[0] || DEFAULT_W);
    }
  };

  const prevRemoved = node.onRemoved;
  node.onRemoved = function (...args) {
    resizeObs.disconnect();
    api.removeEventListener(STATUS_EVENT, onStatus);
    chart.dispose();
    upModelPicker.close();
    prevRemoved?.apply(this, args);
  };

  syncNarrow(wantWidth());
  refresh();
  if (!Number.isFinite(Number(node.properties[W_KEY])) && (node.size[0] || 0) < DEFAULT_W) {
    node.properties[W_KEY] = DEFAULT_W;
    applySize();
  }
}

app.registerExtension({
  name: "banzhang.h3UpscaleProPanel",
  nodeCreated(node) {
    if (node.comfyClass === TYPE) attachProPanel(node);
  },
});
