import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";
import { openTreePopup } from "./banzhang_lora_loader.js";

const TYPE = "BanZhang_H3TelaEngine";
const KEY = "bzTelaSettings";
const STAGES = ["一采", "二采", "三采"];
const RUN_EVENT = "banzhang.tela.run";
const RUNTIME_API = "/banzhang/tela_runtime";
const RECOMMENDED_RUNTIME = "v0.5.18";
const ACTIVE = new Set(["preparing", "running"]);
const TERMINAL = new Set(["success", "error", "cancelled"]);
const MAX_LORAS = 10;
const fields = {
  sampler: "采样器", scheduler: "调度器",
  steps: "采样步数", noise_seed_value: "随机种子",
  vram_budget: "显存预算",
  spark_topk: "稀疏保留比例", spark_warmup: "稀疏热身比例",
  custom_sigmas: "自定义 Sigma",
  scale_2: "倍率", denoise_2: "重绘强度", steps_2: "步数",
  scale_3: "倍率", denoise_3: "重绘强度", steps_3: "步数",
};
const ADV_FIELDS = {
  upscaler: "内置超分（终采 2×）",
  quant_dit: "DiT 量化精度",
  window_frames: "长视频窗口帧数",
  window_overlap: "窗口重叠帧",
  window_blend: "窗口接缝融合",
  ref_tokens: "参考编码压缩",
  ref_cache: "参考特征缓存",
};
const SIGMA_PRESETS = [
  ["", "自定义 / 留空自动"],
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
  if (text) el.textContent = text;
  return el;
}

function installStyle() {
  if (document.getElementById("bz-tela-style")) return;
  const style = element("style");
  style.id = "bz-tela-style";
  style.textContent = `
  .bz-tela-ui.bz-tela-ui { box-sizing:border-box; width:100%; height:auto; padding:9px 10px 10px; color:#f2f3f5;
    font:13px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif;
    color-scheme:dark; --bz-bg:#1c1d21; --bz-deep:#141518; --bz-surf:#26272c; --bz-surf2:#2c2e34;
    --bz-ink2:#a7abb4; --bz-ink3:#8b9099; --bz-line:#ffffff17; --bz-line2:#ffffff24;
    --bz-cu:#e8863a; --bz-cu-soft:#e8863a29; --bz-cu-line:#e8863a8c; --bz-ok:#5fc98e;
    --bz-err:#f07167; --bz-run:#e8a13a; }
  .bz-tela-ui * { box-sizing:border-box; }
  .bz-tela-ui-head { display:flex; align-items:center; justify-content:space-between; gap:8px; padding:1px 0 9px; }
  .bz-tela-ui-chip { display:inline-flex; align-items:center; gap:6px; min-height:26px; padding:4px 9px;
    border:1px solid var(--bz-line2); border-radius:14px; background:var(--bz-surf); color:var(--bz-ink2);
    font:inherit; font-size:11.5px; cursor:pointer; }
  .bz-tela-ui-chip:hover { border-color:var(--bz-cu-line); }
  .bz-tela-ui-chip b { color:#f2f3f5; font-weight:600; }
  .bz-tela-ui-chip-hex { color:var(--bz-cu); font-size:12px; }
  .bz-tela-ui-chip-caret { color:var(--bz-ink3); }
  .bz-tela-ui-state { color:var(--bz-ink2); font-size:11.5px; white-space:nowrap; }
  .bz-tela-ui-state[data-ready="true"] { color:var(--bz-ok); }
  .bz-tela-ui-label { color:var(--bz-ink2); white-space:nowrap; }
  .bz-tela-ui-line { display:flex; align-items:center; justify-content:space-between; gap:8px; min-height:26px; }
  .bz-tela-ui-mgr { border:1px solid var(--bz-line); border-radius:8px; background:var(--bz-deep);
    padding:8px 9px; margin-bottom:9px; }
  .bz-tela-ui-track-wrap { padding:1px 0 2px; }
  .bz-tela-ui-track-cap { display:flex; align-items:baseline; justify-content:space-between; gap:8px; padding:0 1px 7px; }
  .bz-tela-ui-track-cap .bz-tela-ui-label { font-size:11.5px; color:var(--bz-ink3); }
  .bz-tela-ui-track-hint { font-size:11px; color:var(--bz-ink3); }
  .bz-tela-ui-track { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); }
  .bz-tela-ui-cell { position:relative; min-width:0; padding:8px 9px 9px; text-align:left; cursor:pointer;
    background:var(--bz-surf); border:1px solid var(--bz-line); color:inherit; font:inherit; }
  .bz-tela-ui-cell:first-child { border-radius:8px 0 0 8px; }
  .bz-tela-ui-cell:last-child { border-radius:0 8px 8px 0; }
  .bz-tela-ui-cell + .bz-tela-ui-cell { border-left:0; }
  .bz-tela-ui-cell-nm { display:block; font-size:13.5px; font-weight:650; color:var(--bz-ink2); margin-bottom:4px; }
  .bz-tela-ui-cell-meta { display:block; font-size:11px; color:var(--bz-ink3); white-space:nowrap; overflow:hidden;
    text-overflow:ellipsis; font-variant-numeric:tabular-nums; }
  .bz-tela-ui-cell-meta b { color:var(--bz-ink2); font-weight:600; }
  .bz-tela-ui-cell.on { background:linear-gradient(180deg,var(--bz-cu-soft),#e8863a0d); border-color:var(--bz-cu-line); }
  .bz-tela-ui-cell.on .bz-tela-ui-cell-nm { color:#f2f3f5; }
  .bz-tela-ui-cell.on .bz-tela-ui-cell-meta b { color:#f0c79a; }
  .bz-tela-ui-cell.on + .bz-tela-ui-cell.on { border-left:1px solid var(--bz-cu-line); }
  .bz-tela-ui-cell.off { opacity:.45; }
  .bz-tela-ui-cell.cut::after { content:""; position:absolute; right:-1px; top:6px; bottom:6px; width:2px;
    background:var(--bz-cu); border-radius:2px; }
  .bz-tela-ui-cell:disabled { cursor:default; }
  .bz-tela-ui-cell-prog { position:absolute; left:0; bottom:0; height:2px; width:0; background:var(--bz-run); }
  .bz-tela-ui-cell-tag { position:absolute; top:8px; right:9px; font-size:9.5px; color:var(--bz-run); }
  .bz-tela-ui-stage-params { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:8px; padding:9px 0 2px; }
  .bz-tela-ui-sp { min-width:0; background:var(--bz-deep); border:1px solid var(--bz-line); border-radius:6px; padding:7px 8px 8px; }
  .bz-tela-ui-sp-h { display:flex; align-items:baseline; justify-content:space-between; gap:6px;
    font-size:11px; font-weight:600; color:var(--bz-cu); padding-bottom:2px; }
  .bz-tela-ui-sp-mult { color:var(--bz-ink3); font-weight:400; font-variant-numeric:tabular-nums; }
  .bz-tela-ui-row { display:grid; grid-template-columns:minmax(0,1fr) auto; align-items:center; gap:6px; min-height:28px; }
  .bz-tela-ui-row > span { font-size:11.5px; color:var(--bz-ink2); }
  .bz-tela-ui-row input { width:64px; text-align:right; font-variant-numeric:tabular-nums; }
  .bz-tela-ui-sec { padding:11px 0 2px; }
  .bz-tela-ui-sec-h { display:flex; align-items:center; justify-content:space-between; gap:8px; padding:0 1px 7px; }
  .bz-tela-ui-sec-t { font-size:11.5px; color:var(--bz-ink3); }
  .bz-tela-ui-model { display:block; padding:0; }
  .bz-tela-ui-file-button { display:grid; grid-template-columns:minmax(0,1fr) auto; align-items:center; gap:6px;
    width:100%; min-width:0; min-height:32px; padding:7px 10px; text-align:left; color:inherit;
    background:var(--bz-surf2); border:1px solid var(--bz-line2); border-radius:6px; font:inherit; cursor:pointer; }
  .bz-tela-ui-file-button:hover { border-color:var(--bz-cu-line); }
  .bz-tela-ui-file-button.primary { border-color:var(--bz-cu-line);
    background:linear-gradient(180deg,var(--bz-cu-soft),transparent); }
  .bz-tela-ui-file-name { min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
  .bz-tela-ui-disclose { display:flex; align-items:center; justify-content:space-between; gap:8px; width:100%;
    padding:6px 1px; background:none; border:0; color:var(--bz-ink3); font:inherit; font-size:11.5px; cursor:pointer; }
  .bz-tela-ui-disclose:hover { color:var(--bz-cu); }
  .bz-tela-ui-assets-body { display:grid; gap:7px; padding:2px 0 4px; }
  .bz-tela-ui-assets-body .bz-tela-ui-model { display:grid; gap:4px; }
  .bz-tela-ui-list { padding:2px 0 0; }
  .bz-tela-ui-lora { display:grid; grid-template-columns:auto minmax(0,1fr) 52px 24px; align-items:center;
    gap:6px; margin:7px 0; }
  .bz-tela-ui-lora input[type="checkbox"] { accent-color:var(--bz-cu); margin:0; width:15px; height:15px; }
  .bz-tela-ui-lora .bz-tela-ui-file-button { min-height:28px; padding:5px 8px; font-size:12px; }
  .bz-tela-ui-lora input[type="number"] { width:52px; text-align:right; font-variant-numeric:tabular-nums; }
  .bz-tela-ui-lora-del { width:24px; height:24px; padding:0; border:0; border-radius:5px; background:none;
    color:var(--bz-ink3); font-size:15px; line-height:1; cursor:pointer; }
  .bz-tela-ui-lora-del:hover { color:var(--bz-err); background:#f071671f; }
  .bz-tela-ui-grid { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:8px 10px; }
  .bz-tela-ui-fld { display:flex; flex-direction:column; gap:4px; min-width:0; }
  .bz-tela-ui-fld > span { font-size:11px; color:var(--bz-ink3); }
  .bz-tela-ui-full { grid-column:1 / -1; }
  .bz-tela-ui-row select,.bz-tela-ui-row input,.bz-tela-ui-fld select,.bz-tela-ui-fld input,
  .bz-tela-ui-lora input[type="number"] { min-width:0; text-overflow:ellipsis; background:var(--bz-surf2);
    color:inherit; border:1px solid var(--bz-line2); border-radius:5px; padding:5px 7px; font:inherit; }
  .bz-tela-ui-fld select,.bz-tela-ui-fld input { width:100%; font-variant-numeric:tabular-nums; }
  .bz-tela-ui-segment { display:flex; gap:2px; padding:2px; background:var(--bz-deep); border-radius:6px; }
  .bz-tela-ui-segment button { flex:1; min-height:24px; padding:4px 6px; border:0; border-radius:4px;
    background:transparent; color:var(--bz-ink2); font:inherit; font-size:12px; cursor:pointer; white-space:nowrap; }
  .bz-tela-ui-segment button[aria-pressed="true"] { color:#1a1206; background:var(--bz-cu); font-weight:600; }
  .bz-tela-ui-action { min-height:24px; padding:3px 8px; border:1px solid var(--bz-line2); border-radius:5px;
    color:inherit; background:var(--bz-surf2); font:inherit; font-size:12px; cursor:pointer; }
  .bz-tela-ui-action:hover:not(:disabled) { border-color:var(--bz-cu-line); }
  .bz-tela-ui-action:disabled { opacity:.45; cursor:default; }
  .bz-tela-ui-add { width:100%; margin-top:8px; padding:5px 10px; border:1px dashed var(--bz-cu-line);
    border-radius:5px; background:none; color:var(--bz-cu); font:inherit; font-size:11.5px; cursor:pointer; }
  .bz-tela-ui-add:disabled { opacity:.45; cursor:default; }
  .bz-tela-ui-run { margin:11px 0 0; border:1px solid var(--bz-line); border-radius:6px;
    padding:9px 10px; background:var(--bz-deep); }
  .bz-tela-ui-run-status { font-size:12.5px; font-weight:650; min-width:0; overflow:hidden; text-overflow:ellipsis; }
  .bz-tela-ui-run[data-state="running"] .bz-tela-ui-run-status,
  .bz-tela-ui-run[data-state="preparing"] .bz-tela-ui-run-status { color:var(--bz-run); }
  .bz-tela-ui-run[data-state="success"] .bz-tela-ui-run-status { color:var(--bz-ok); }
  .bz-tela-ui-run[data-state="error"] .bz-tela-ui-run-status { color:var(--bz-err); }
  .bz-tela-ui-times { display:flex; gap:12px; justify-content:flex-end; }
  .bz-tela-ui-metric { display:flex; align-items:baseline; gap:4px; color:var(--bz-ink3); font-size:11px; }
  .bz-tela-ui-metric strong { color:#f2f3f5; font-size:13px; font-variant-numeric:tabular-nums; font-weight:600; }
  .bz-tela-ui-bar { height:5px; border-radius:3px; background:#ffffff1a; overflow:hidden; margin:7px 0 5px; }
  .bz-tela-ui-bar i { display:block; height:100%; width:0; background:linear-gradient(90deg,var(--bz-cu),var(--bz-run));
    transition:width .3s linear; }
  .bz-tela-ui-eta { color:var(--bz-ink3); font-size:11px; }
  .bz-tela-ui-log { color:var(--bz-ink2); white-space:nowrap; overflow:hidden; text-overflow:ellipsis;
    font-size:11px; min-height:16px; margin-top:5px; }
  .bz-tela-ui-runtime-tools { display:flex; flex-wrap:wrap; gap:5px; align-items:center; margin:4px 0; }
  .bz-tela-ui-runtime-path { display:grid; gap:5px; margin:5px 0; }
  .bz-tela-ui-runtime-path input,.bz-tela-ui-runtime-path select { width:100%; min-width:0; color:inherit;
    background:var(--bz-surf2); border:1px solid var(--bz-line2); border-radius:5px; padding:4px 6px; font:inherit; }
  .bz-tela-ui-runtime-info { color:var(--bz-ink2); font-size:11px; overflow-wrap:anywhere; }
  .bz-tela-ui-runtime-info[data-error="true"] { color:var(--bz-err); }
  .bz-tela-ui-runtime-progress { width:100%; height:7px; accent-color:var(--bz-cu); }
  .bz-tela-ui-manual { margin:6px 0 2px; padding:4px 8px 7px; background:var(--bz-deep);
    border:1px solid var(--bz-line); border-radius:6px; }
  .bz-tela-ui-manual-body { display:grid; gap:6px; padding-top:2px; }
  .bz-tela-ui-manual-url { color:var(--bz-cu); font-size:11px; overflow-wrap:anywhere; text-decoration:none; }
  .bz-tela-ui-manual-url:hover { text-decoration:underline; }
  .bz-tela-ui-manual-tools { display:flex; flex-wrap:wrap; gap:5px; }
  .bz-tela-ui-manual-steps { margin:0; padding-left:17px; display:grid; gap:3px;
    color:var(--bz-ink2); font-size:11.5px; }
  .bz-tela-ui :focus-visible { outline:2px solid var(--bz-cu); outline-offset:1px; }
  .bz-tela-ui [hidden] { display:none !important; }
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
    input.placeholder = "留空自动，如 1, 0.8, 0.4, 0";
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
    input.placeholder = "0=跟随";
    input.title = "0 表示跟随一采步数与 Sigma 曲线；填正整数则本采按该步数独立运行。";
  } else if (name === "window_frames") {
    input.placeholder = "0=自动";
    input.title = "0 表示由引擎自动决定；长视频可填窗口帧数（如 124）以平稳显存生成。";
  }
  return input;
}

function filePicker(widget, readValue, onPick, { label, emptyValue, folder, accessibleName, hideExtension, emptyLabel }) {
  const button = element("button", "bz-tela-ui-file-button");
  button.type = "button";
  button.setAttribute("aria-label", accessibleName || `选择${label}`);
  const name = element("span", "bz-tela-ui-file-name");
  const arrow = element("span", "", "▾");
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

function loraPanel(widgets, write) {
  const view = element("section", "bz-tela-ui-list");
  view.setAttribute("aria-label", "LoRA 列表");
  const header = element("div", "bz-tela-ui-sec-h");
  header.append(element("span", "bz-tela-ui-sec-t", "LoRA"));
  const list = element("div");
  const add = element("button", "bz-tela-ui-add", "＋ 添加 LoRA");
  add.type = "button";
  view.append(header, list, add);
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
    add.disabled = rows.length >= MAX_LORAS;
    rows.forEach((row, index) => {
      const item = element("div", "bz-tela-ui-lora");
      const on = element("input");
      on.type = "checkbox";
      on.checked = row.on;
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
      const remove = element("button", "bz-tela-ui-lora-del", "×");
      remove.type = "button";
      remove.setAttribute("aria-label", `删除第 ${index + 1} 条 LoRA`);
      remove.onclick = () => { rows.splice(index, 1); save(true); };
      item.append(on, file.button, strength, remove);
      list.append(item);
    });
  }
  return { view, paint, close };
}

function modelPicker(widget, onPick, { label = "底模", emptyValue = "关闭", folder = "diffusion_models",
  emptyLabel, primary = false, hideLabel = false } = {}) {
  const view = element("section", "bz-tela-ui-model");
  const picker = filePicker(widget, () => widget.value, onPick, {
    label, emptyValue, folder, hideExtension: true, emptyLabel,
  });
  if (primary) picker.button.classList.add("primary");
  if (!hideLabel) view.append(element("span", "bz-tela-ui-label", label));
  view.append(picker.button);
  return { view, paint: picker.paint, close: picker.close };
}

function shortTime(value) {
  if (!Number.isFinite(value)) return "—";
  const seconds = Math.max(0, Math.floor(value));
  return Math.floor(seconds / 60) + ":" + String(seconds % 60).padStart(2, "0");
}

function engineManager() {
  const chip = element("button", "bz-tela-ui-chip");
  chip.type = "button";
  chip.setAttribute("aria-expanded", "false");
  chip.setAttribute("aria-label", "Tela 引擎版本与管理");
  const versionTag = element("b", "", "");
  const versionState = element("span", "", "正在读取");
  chip.append(element("span", "bz-tela-ui-chip-hex", "⬡"), versionTag, versionState,
    element("span", "bz-tela-ui-chip-caret", "▾"));
  const view = element("section", "bz-tela-ui-mgr");
  view.hidden = true;
  const tools = element("div", "bz-tela-ui-runtime-tools");
  const install = element("button", "bz-tela-ui-action", "安装 Tela");
  const check = element("button", "bz-tela-ui-action", "检查更新");
  const rollback = element("button", "bz-tela-ui-action", "切回上一版");
  const switchVersion = element("button", "bz-tela-ui-action", "切换");
  const custom = element("button", "bz-tela-ui-action", "使用已有引擎");
  const versions = element("select", "bz-tela-ui-action");
  versions.setAttribute("aria-label", "选择已安装的 Tela 版本");
  for (const button of [install, check, rollback, switchVersion, custom]) button.type = "button";
  tools.append(install, check, versions, switchVersion, rollback, custom);
  const paths = element("div", "bz-tela-ui-runtime-path");
  const folder = element("input");
  folder.type = "text";
  folder.placeholder = "粘贴 Tela 文件夹的完整路径";
  folder.setAttribute("aria-label", "Tela 文件夹路径");
  const scan = element("button", "bz-tela-ui-action", "扫描文件夹");
  scan.type = "button";
  const found = element("select");
  found.setAttribute("aria-label", "找到的 Tela 引擎");
  const use = element("button", "bz-tela-ui-action", "检查并启用");
  use.type = "button";
  paths.append(folder, scan, found, use);
  const manual = element("section", "bz-tela-ui-manual");
  const manualToggle = element("button", "bz-tela-ui-disclose");
  manualToggle.type = "button";
  const manualCaret = element("span", "", "▾");
  manualToggle.append(element("span", "", "手动下载（网络慢时更稳）"), manualCaret);
  const manualBody = element("div", "bz-tela-ui-manual-body");
  const manualLink = element("a", "bz-tela-ui-manual-url");
  manualLink.target = "_blank";
  manualLink.rel = "noreferrer";
  const manualMeta = element("div", "bz-tela-ui-runtime-info");
  const manualTools = element("div", "bz-tela-ui-manual-tools");
  const copy = element("button", "bz-tela-ui-action", "复制地址");
  const goScan = element("button", "bz-tela-ui-action", "去「使用已有引擎」");
  copy.type = goScan.type = "button";
  manualTools.append(copy, goScan);
  const steps = element("ol", "bz-tela-ui-manual-steps");
  for (const text of [
    "用浏览器或下载工具取这个官方安装包，下载工具能断点续传，比节点内下载更抗断网。",
    "把 zip 解压到任意文件夹，得到含 bin/tela.exe 的目录。",
    "点「使用已有引擎」，粘贴该文件夹路径 → 扫描文件夹 → 检查并启用。",
  ]) steps.append(element("li", "", text));
  manualBody.append(manualLink, manualMeta, manualTools, steps);
  manual.append(manualToggle, manualBody);
  manual.hidden = manualBody.hidden = true;
  const status = element("div", "bz-tela-ui-runtime-info");
  status.setAttribute("role", "status");
  const installDir = element("div", "bz-tela-ui-runtime-info");
  installDir.setAttribute("aria-label", "引擎安装位置");
  const progress = element("progress", "bz-tela-ui-runtime-progress");
  progress.setAttribute("aria-label", "Tela 安装进度");
  view.append(installDir, tools, manual, paths, progress, status);
  let data, busy = false, disposed = false, timer, error = "", note = "";
  let showPaths = false, scanResult, expanded = false, lastAlarm = false;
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
  goScan.onclick = () => {
    showPaths = true;
    note = "";
    paint();
    folder.focus();
  };

  function paint() {
    const active = data?.active;
    const job = data?.job;
    const running = job?.status === "running";
    const installed = data?.installed || [];
    const target = active ? data?.release?.tag :
      installed.length ? null : RECOMMENDED_RUNTIME;
    const available = target && !installed.includes(target);
    const tag = data?.local?.[active]?.label || active || "";
    versionTag.textContent = tag;
    versionTag.hidden = !tag;
    versionTag.title = data?.local?.[active]?.path || "";
    versionState.textContent = !data ? (error ? "读取失败" : "正在读取")
      : active ? (running ? "安装中" : "就绪") : "未安装";
    const alarm = running || Boolean(error) || job?.status === "error";
    if (alarm && !lastAlarm) setExpanded(true);
    lastAlarm = alarm;
    const dir = data?.install_dir || "";
    installDir.textContent = dir ? `安装位置：${dir}` : "";
    installDir.title = dir ? "新安装的版本会放在此目录下的「版本号」文件夹里" : "";
    installDir.hidden = !dir;
    install.hidden = !data || !available;
    install.disabled = busy || running;
    install.textContent = active ? `下载 ${target}` : `安装 Tela ${target || ""}`;
    check.disabled = busy || running;
    const alternatives = installed.filter(tag => tag !== active);
    const previousChoice = versions.value;
    versions.replaceChildren(...alternatives.map(tag => {
      const entry = data?.local?.[tag];
      const file = entry?.path?.split(/[\\/]/);
      const parent = file?.at(-2) === "bin" ? file.at(-3) : file?.at(-2);
      const option = element("option", "", entry ? [entry.label, parent].filter(Boolean).join(" · ") : tag);
      option.value = tag;
      option.title = entry?.path || "";
      return option;
    }));
    if (alternatives.includes(previousChoice)) versions.value = previousChoice;
    versions.hidden = switchVersion.hidden = !alternatives.length;
    rollback.hidden = !data?.previous;
    switchVersion.disabled = rollback.disabled = busy || running;
    custom.disabled = busy || running;
    custom.setAttribute("aria-expanded", String(showPaths));
    paths.hidden = !showPaths;
    const matches = scanResult?.results || [];
    scan.disabled = busy || running || !folder.value.trim();
    folder.disabled = busy || running;
    const oldCandidate = found.value;
    found.replaceChildren(...matches.map(path => {
      const option = element("option", "", path);
      option.value = path;
      return option;
    }));
    if (matches.includes(oldCandidate)) found.value = oldCandidate;
    found.hidden = use.hidden = !matches.length;
    use.disabled = busy || running;
    const download = running && job.total > 0 && job.received < job.total;
    progress.hidden = !download;
    if (download) {
      progress.max = job.total;
      progress.value = job.received;
    }
    const size = bytes => (bytes / 1024 ** 2).toFixed(0);
    const transfer = download ? ` · ${size(job.received)} / ${size(job.total)} MB` : "";
    const releaseNote = target ? available ? `可安装 ${target}` : `已安装官方版本 ${target}` : "";
    status.textContent = error || note || (running || job?.status === "error" || job?.status === "done"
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
    if (mutate) note = "";
    paint();
    try {
      const response = await api.fetchApi(RUNTIME_API + (mutate ? "/manage" : "/status"), mutate ? {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action, ...payload }),
      } : undefined);
      if (response.status === 404) throw new Error("请重启 ComfyUI 载入 Tela 引擎管理。");
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || "引擎管理请求失败");
      if (action === "scan") {
        scanResult = result;
        note = result.results.length ? `找到 ${result.results.length} 个引擎，请选中后启用。` : "该文件夹下未找到 tela.exe。";
      } else {
        data = result;
        if (action === "use_custom") {
          showPaths = false;
          note = result.note || "已启用已有的 Tela 引擎。";
        }
      }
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
  switchVersion.onclick = () => request("activate", { version: versions.value });
  rollback.onclick = () => request("activate", { version: data?.previous });
  custom.onclick = () => {
    showPaths = !showPaths;
    note = "";
    paint();
    if (showPaths) folder.focus();
  };
  folder.oninput = () => {
    scanResult = undefined;
    note = "";
    error = "";
    paint();
  };
  scan.onclick = () => {
    scanResult = undefined;
    request("scan", { folder: folder.value });
  };
  use.onclick = () => {
    if (scanResult && found.value) request("use_custom", { folder: scanResult.folder, relative: found.value });
  };
  folder.onkeydown = event => { if (event.key === "Enter" && !scan.disabled) scan.click(); };
  request();
  return { view, chip, dispose() { disposed = true; clearTimeout(timer); clearTimeout(copyTimer); } };
}

function runtimePanel(node, isEnabled, onState) {
  const view = element("section", "bz-tela-ui-run");
  const line = element("div", "bz-tela-ui-line");
  const title = element("span", "bz-tela-ui-run-status", "等待运行");
  title.setAttribute("role", "status");
  const times = element("div", "bz-tela-ui-times");
  const timeFields = ["本采", "总耗时"].map(label => {
    const box = element("div", "bz-tela-ui-metric", label);
    const counter = element("strong", "", "—");
    box.append(counter);
    times.append(box);
    return counter;
  });
  line.append(title, times);
  const bar = element("div", "bz-tela-ui-bar");
  const fill = element("i");
  bar.append(fill);
  const etaLine = element("div", "bz-tela-ui-eta");
  const log = element("div", "bz-tela-ui-log");
  view.append(line, bar, etaLine, log);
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
    title.textContent = ({
      idle: "等待运行", queued: "队列等待中", preparing: "准备素材与模型",
      running: STAGES[(data?.stage || 1) - 1] + "运行中",
      success: "已出片", cancelled: "已停止", error: "运行失败",
    })[state];
    const since = active ? (performance.now() - receivedAt) / 1000 : 0;
    timeFields[0].textContent = data?.stage > 0
      ? shortTime(data.stage_elapsed + (data.durations?.[data.stage - 1] == null ? since : 0)) : "—";
    timeFields[1].textContent = data?.elapsed == null ? "—" : shortTime(data.elapsed + since);
    const running = state === "running" || state === "preparing" || state === "queued";
    const progress = data?.progress == null ? NaN : Number(data.progress);
    const eta = data?.eta == null ? NaN : Number(data.eta);
    bar.style.display = running || state === "success" ? "" : "none";
    fill.style.width = state === "success" ? "100%"
      : Number.isFinite(progress) ? `${Math.min(progress, 1) * 100}%`
      : `${data?.stage > 0 ? ((data.stage - 1) / (data.total_stages || 1)) * 100 : 0}%`;
    etaLine.style.display = running || state === "success" ? "" : "none";
    etaLine.textContent = state === "success" ? "已完成 · 本规格耗时已记入估算库"
      : Number.isFinite(eta) ? `预计剩余 ${shortTime(eta)}（按历史耗时估算）`
      : "剩余时间未知：该规格首次运行，完成后即可估算";
    log.textContent = data?.message || "提交入口：导演台 · 运行当前段 / 全部渲染";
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
    wake({ ...current, state: type === "execution_error" ? "error" : "cancelled",
      message: detail.exception_message || "任务已停止" });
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
        wake({ state: "queued", prompt_id: match[1],
          total_stages: match[2][node.id].inputs.stage_count || 3 });
      }
    } catch (_) {
      // 队列状态由 ComfyUI 管理。读取不可用时仍可接收实际执行事件。
    } finally { readingQueue = false; }
  }

  const subscriptions = [[RUN_EVENT, onRun], ["promptQueued", onQueue],
    ["execution_error", onEnd], ["execution_interrupted", onEnd]];
  for (const [event, listener] of subscriptions) api.addEventListener(event, listener);
  return {
    view, paint,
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
  const optionalNames = new Set(["steps_2", "steps_3", "plato_key", ...Object.keys(ADV_FIELDS)]);
  const names = new Set([...coreNames, ...optionalNames]);
  const widgets = new Map(node.widgets.filter(w => names.has(w.name))
    .map(w => [w.name, w]));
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
  const header = element("div", "bz-tela-ui-head");
  const status = element("span", "bz-tela-ui-state");
  status.setAttribute("role", "status");
  header.append(manager.chip, status);

  // 三采管线即「出片到」控制器：点哪一格就出片到哪一采，终点格右侧铜橙切线。
  const targetLine = element("div", "bz-tela-ui-track-wrap");
  const trackCap = element("div", "bz-tela-ui-track-cap");
  trackCap.append(element("span", "bz-tela-ui-label", "出片到"),
    element("span", "bz-tela-ui-track-hint", "点击阶段设定终点"));
  const track = element("div", "bz-tela-ui-track");
  track.setAttribute("aria-label", "出片到");
  const cellReadout = [];
  const limitButtons = STAGES.map((label, i) => {
    const button = element("button", "bz-tela-ui-cell");
    button.type = "button";
    button.onclick = () => write("stage_count", i + 1);
    const meta = element("span", "bz-tela-ui-cell-meta");
    if (i === 0) {
      meta.textContent = "画面＋音频";
    } else {
      const scale = element("b");
      const denoise = element("b");
      meta.append(scale, " · ", denoise);
      cellReadout[i + 1] = { meta, scale, denoise };
    }
    const tag = element("span", "bz-tela-ui-cell-tag", "运行中");
    tag.hidden = true;
    button.append(element("span", "bz-tela-ui-cell-nm", label), meta, tag,
      element("i", "bz-tela-ui-cell-prog"));
    track.append(button);
    return button;
  });
  const stageParams = element("div", "bz-tela-ui-stage-params");
  const stageMults = {};
  const groups = Object.fromEntries([2, 3].map(stage => {
    const box = element("div", "bz-tela-ui-sp");
    const head = element("div", "bz-tela-ui-sp-h");
    stageMults[stage] = element("span", "bz-tela-ui-sp-mult", "");
    head.append(element("span", "", STAGES[stage - 1] + "参数"), stageMults[stage]);
    box.append(head);
    stageParams.append(box);
    return [stage, box];
  }));
  targetLine.append(trackCap, track, stageParams);

  function paintTrack(data) {
    const running = data?.state === "running";
    const stage = data?.stage || 0;
    const progress = Number(data?.progress);
    limitButtons.forEach((cell, i) => {
      const active = running && stage === i + 1;
      cell.querySelector(".bz-tela-ui-cell-tag").hidden = !active;
      cell.querySelector(".bz-tela-ui-cell-prog").style.width = active
        ? `${Math.min(Number.isFinite(progress) ? progress : 0, 1) * 100}%` : "0";
    });
  }
  const monitor = runtimePanel(node, enabled, paintTrack);

  const weights = element("div", "bz-tela-ui-sec");
  const modelHead = element("div", "bz-tela-ui-sec-h");
  modelHead.append(element("span", "bz-tela-ui-sec-t", "底模"));
  const model = modelPicker(widgets.get("model"), value => write("model", value),
    { primary: true, hideLabel: true });
  const loras = loraPanel(widgets, write);
  const assets = ASSETS.map(([key, label, folder]) => modelPicker(widgets.get(key), value => write(key, value), {
    label, folder, emptyValue: "自动", emptyLabel: "自动（引擎默认）",
  }));
  const assetsToggle = element("button", "bz-tela-ui-disclose");
  assetsToggle.type = "button";
  assetsToggle.setAttribute("aria-expanded", "false");
  const assetsLabel = element("span", "", "编码器 / VAE · 自动");
  const assetsCaret = element("span", "", "展开 ▾");
  assetsToggle.append(assetsLabel, assetsCaret);
  const assetsBody = element("div", "bz-tela-ui-assets-body");
  assetsBody.hidden = true;
  assetsBody.append(...assets.map(asset => asset.view));
  assetsToggle.onclick = () => {
    assetsBody.hidden = !assetsBody.hidden;
    assetsToggle.setAttribute("aria-expanded", String(!assetsBody.hidden));
    assetsCaret.textContent = assetsBody.hidden ? "展开 ▾" : "收起 ▴";
  };
  weights.append(modelHead, model.view, loras.view, assetsToggle, assetsBody);

  const common = element("div", "bz-tela-ui-sec");
  const commonHead = element("div", "bz-tela-ui-sec-h");
  commonHead.append(element("span", "bz-tela-ui-sec-t", "采样"));
  const grid = element("div", "bz-tela-ui-grid");
  common.append(commonHead, grid);

  const advToggle = element("button", "bz-tela-ui-disclose");
  advToggle.type = "button";
  advToggle.setAttribute("aria-expanded", "false");
  const advLabel = element("span", "", "高级引擎选项 · 自动");
  const advCaret = element("span", "", "展开 ▾");
  advToggle.append(advLabel, advCaret);
  const advBody = element("div", "bz-tela-ui-assets-body");
  advBody.hidden = true;
  const advGrid = element("div", "bz-tela-ui-grid");
  const platoPicker = widgets.has("plato_key")
    ? modelPicker(widgets.get("plato_key"), value => write("plato_key", value), {
      label: "Plato Key（轻量编码投影）", folder: "plato_keys",
      emptyValue: "无", emptyLabel: "无（使用默认编码器）",
    }) : null;
  if (platoPicker) advBody.append(platoPicker.view);
  advBody.append(advGrid);
  advToggle.onclick = () => {
    advBody.hidden = !advBody.hidden;
    advToggle.setAttribute("aria-expanded", String(!advBody.hidden));
    advCaret.textContent = advBody.hidden ? "展开 ▾" : "收起 ▴";
  };
  const hasAdv = Boolean(platoPicker) || Object.keys(ADV_FIELDS).some(k => widgets.has(k));
  if (hasAdv) common.append(advToggle, advBody);

  wrap.append(header, manager.view, targetLine, monitor.view, weights, common);
  const controls = new Map();

  const connected = () => (node.outputs?.[0]?.links?.length || 0) > 0;
  function refresh() {
    const selected = enabled();
    const ready = selected && connected() && widgets.get("model").value !== "关闭";
    status.dataset.ready = String(ready);
    status.textContent = !connected() ? "未接导演台" : !selected ? "已接导演台" : ready ? "Tela 已启用" : "请选择低模";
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
    targetLine.hidden = !selected;
    stageParams.hidden = !selected || cut < 2;
    weights.hidden = common.hidden = !selected;
    groups[2].hidden = !selected || cut < 2;
    groups[3].hidden = !selected || cut < 3;
    assetsLabel.textContent = ASSETS.some(([key]) => widgets.get(key).value !== "自动")
      ? "编码器 / VAE · 已自定义" : "编码器 / VAE · 自动";
    const advCustom = (widgets.has("plato_key") && widgets.get("plato_key").value !== "无")
      || (widgets.has("upscaler") && widgets.get("upscaler").value !== "关闭")
      || (widgets.has("quant_dit") && widgets.get("quant_dit").value !== "自动")
      || (widgets.has("window_frames") && Number(widgets.get("window_frames").value) > 0)
      || (widgets.has("ref_tokens") && widgets.get("ref_tokens").value !== "full")
      || (widgets.has("ref_cache") && widgets.get("ref_cache").value !== "auto");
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
    const steps = controls.get("steps");
    steps.disabled = Boolean(custom);
    if (custom) {
      const values = custom.split(/[\s,，]+/).map(Number);
      const valid = values.length >= 2 && values.length <= 81 && values.at(-1) === 0 &&
        values.every((v, i) => Number.isFinite(v) && v >= 0 && v <= 1 && (!i || v < values[i - 1]));
      steps.value = valid ? String(values.length - 1) : "";
      steps.title = valid ? "步数由自定义 Sigma 曲线决定" : "请检查自定义 Sigma";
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

  const attentionRow = element("div", "bz-tela-ui-fld");
  const attention = element("div", "bz-tela-ui-segment");
  attention.setAttribute("aria-label", "注意力");
  const attentionButtons = [[false, "密集"], [true, "稀疏 Spark"]].map(([value, label]) => {
    const button = element("button", "", label);
    button.type = "button";
    button.onclick = () => write("spark", value);
    attention.append(button);
    return button;
  });
  attentionRow.append(element("span", "", "注意力"), attention);
  const presetRow = element("label", "bz-tela-ui-fld bz-tela-ui-full");
  const presetSelect = element("select");
  for (const [val, label] of SIGMA_PRESETS) {
    const opt = element("option", "", label);
    opt.value = val;
    presetSelect.append(opt);
  }
  presetSelect.onchange = () => write("custom_sigmas", presetSelect.value);
  presetRow.append(element("span", "", "Sigma 预设"), presetSelect);

  const fieldRows = new Map();
  function addField(key, label, targetGroup, rowClass) {
    if (!widgets.has(key)) return;
    const row = element("label", rowClass);
    if (key === "custom_sigmas") row.classList.add("bz-tela-ui-full");
    const widget = widgets.get(key);
    const control = fieldControl(key, widget);
    controls.set(key, control);
    control.onchange = () => {
      if (control.tagName === "SELECT" || control.type === "text") return write(key, control.value);
      const value = control.valueAsNumber;
      if (Number.isFinite(value) && control.checkValidity()) write(key, value);
      else refresh();
    };
    if (control.tagName === "INPUT") {
      control.onkeydown = e => {
        if (e.key === "Enter") {
          e.preventDefault();
          control.onchange();
          control.blur();
        }
      };
    }
    row.append(element("span", "", label), control);
    if (key === "spark_topk") targetGroup.append(attentionRow);
    if (key === "custom_sigmas") targetGroup.append(presetRow);
    fieldRows.set(key, row);
    targetGroup.append(row);
  }
  for (const [key, label] of Object.entries(fields)) {
    const stage = key.match(/_([23])$/)?.[1];
    addField(key, label, groups[stage] || grid, stage ? "bz-tela-ui-row" : "bz-tela-ui-fld");
  }
  for (const [key, label] of Object.entries(ADV_FIELDS)) {
    addField(key, label, advGrid, "bz-tela-ui-fld");
  }

  const W_KEY = "bzTelaWidth";
  let height = 180;
  const dom = node.addDOMWidget("tela_panel", "tela_panel", wrap, {
    serialize: false, getMinHeight: () => height, getMaxHeight: () => height,
  });
  dom.computeSize = () => [node.size[0], height];
  dom.computeLayoutSize = () => ({ minHeight: height, maxHeight: height, minWidth: 270 });
  node._bzTelaPanel = dom;
  const wantWidth = () => Math.max(Number(node.properties[W_KEY]) || node.size[0], 270);
  function applySize() {
    if (node._bz_fixingW) return;
    node._bz_fixingW = true;
    node.setSize([wantWidth(), node.computeSize()[1]]);
    node._bz_fixingW = false;
    node.setDirtyCanvas?.(true, true);
  }
  const resize = new ResizeObserver(() => {
    // 首次实测布局时落宽度真值，此后 Alt 复制 / Vue 覆盖都有据可回。
    if (!Number.isFinite(Number(node.properties[W_KEY]))) {
      node.properties[W_KEY] = Math.max(270, Math.round(node.size[0]));
    }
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
    if (app.canvas?.resizing_node === this) {
      this.properties[W_KEY] = Math.round(size[0]);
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
    if (this.outputs?.[0]) this.outputs[0].label = "引擎配置";
    refresh();
    // 存档里的宽度可能是被 Vue 覆盖后的值，宽度真值以 properties 为准。
    const savedW = Number(this.properties[W_KEY]);
    if (Number.isFinite(savedW) && savedW >= 270 && Math.abs(this.size[0] - savedW) > 1) {
      this.setSize([savedW, this.computeSize()[1]]);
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
  refresh();
}

app.registerExtension({
  name: "banzhang.telaPanel",
  nodeCreated(node) {
    if (node.comfyClass === TYPE) attachPanel(node);
  },
});
