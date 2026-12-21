/* ============================================================
 * H3 媒体架 — 样式（方案 A：白瓷分区资产工作台 + 暗室双模）
 * ------------------------------------------------------------
 * 延续 Director Studio 视觉体系：默认白瓷（#F2F4F9 画布 / #FFFFFF 卡片 /
 * #5B6BFF 电光靛蓝 / #A3E635 荧光绿引用标 / #16181F 深炭黑主钮），
 * 支持一键切换 .is-dark 暗室审片模式。
 * 保留内容虚拟化（content-visibility:auto）与导航期降载（html.bz-nav）。
 * ============================================================ */
import { CSS as CAST_CSS } from "./csglide_cast.css.js";
import { CUR_SEG, CUR_SEG_DIM } from "./csglide_film.js";

export const RACK_CSS = `
/* ── 主题 Token（白瓷默认 / .is-dark 暗室） ─────────────────── */
.gmr {
  --gmr-bg: #F2F4F9;
  --gmr-card: #FFFFFF;
  --gmr-sub: #F6F8FC;
  --gmr-well: #ECEFF6;
  --gmr-border: #E2E7F2;
  --gmr-border-strong: #CBD3E6;
  --gmr-txt: #16181F;
  --gmr-dim: #647087;
  --gmr-accent: #5B6BFF;
  --gmr-accent-soft: rgba(91,107,255,.11);
  --gmr-lime: #A3E635;
  --gmr-lime-txt: #1A2E05;
  --gmr-dark-btn: #16181F;
  --gmr-dark-btn-txt: #FFFFFF;
  --gmr-shadow: 0 2px 10px rgba(22,24,31,.045);
  --gmr-bar-bg: rgba(255,255,255,.94);
  --gmr-console-bg: #EBEEF5;
  --gmr-console-txt: #47546B;
  --gmr-danger: #E5484D;
  --gmr-danger-bg: rgba(229,72,77,.10);
  --h3-bg: var(--gmr-bg);
  --h3-card: var(--gmr-card);
  --h3-line: var(--gmr-border);
  --h3-txt: var(--gmr-txt);
  --h3-dim: var(--gmr-dim);
  --h3-accent: var(--gmr-accent);
  position: relative;
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 0 !important;
  background: var(--gmr-bg) !important;
  color: var(--gmr-txt) !important;
  border-radius: 12px;
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
  box-sizing: border-box;
  overflow: auto;
}
.gmr.is-dark {
  --gmr-bg: #13161E;
  --gmr-card: #1B1F2B;
  --gmr-sub: #161A24;
  --gmr-well: #10131A;
  --gmr-border: #2A3042;
  --gmr-border-strong: #3A435C;
  --gmr-txt: #F1F5F9;
  --gmr-dim: #94A3B8;
  --gmr-accent: #6D7CFF;
  --gmr-accent-soft: rgba(109,124,255,.18);
  --gmr-lime: #A3E635;
  --gmr-lime-txt: #142205;
  --gmr-dark-btn: #5B6BFF;
  --gmr-dark-btn-txt: #FFFFFF;
  --gmr-shadow: 0 4px 16px rgba(0,0,0,.32);
  --gmr-bar-bg: rgba(22,26,36,.95);
  --gmr-console-bg: #0E1016;
  --gmr-console-txt: #94A3B8;
  --gmr-danger: #FF6B6B;
  --gmr-danger-bg: rgba(255,107,107,.14);
}
.gmr.drop-active { outline: 2px dashed var(--gmr-accent); outline-offset: -3px; }

/* ── 吸顶双行操控顶栏（窄宽自动换行，绝不横向裁切） ──────────── */
.gmr-bar {
  position: sticky; top: 0; z-index: 8;
  display: flex; flex-direction: column; gap: 7px;
  flex: none;
  padding: 10px 12px 9px 12px;
  background: var(--gmr-bar-bg);
  border-bottom: 1px solid var(--gmr-border);
  backdrop-filter: blur(10px);
  -webkit-backdrop-filter: blur(10px);
}
.gmr-bar-row {
  display: flex; align-items: center; flex-wrap: wrap; gap: 6px;
  min-width: 0;
}
.gmr-brand {
  display: inline-flex; align-items: center; gap: 6px;
  font-size: 13px; font-weight: 700; color: var(--gmr-txt);
  letter-spacing: -.01em; white-space: nowrap; flex: none;
}
.gmr-brand-ico {
  width: 22px; height: 22px; border-radius: 7px;
  display: inline-flex; align-items: center; justify-content: center;
  background: var(--gmr-accent); color: #fff; font-size: 12px;
  box-shadow: 0 2px 6px rgba(91,107,255,.32);
}
.gmr-spacer { flex: 1 1 auto; min-width: 4px; }

/* 分段胶囊（全片共用 / 第 N 段） */
.gmr-segchip {
  display: inline-flex; align-items: center; gap: 5px;
  padding: 3px 9px; border-radius: 999px;
  font-size: 11px; font-weight: 600; white-space: nowrap; flex: none;
  color: var(--gmr-dim);
  background: var(--gmr-sub);
  border: 1px dashed var(--gmr-border-strong);
  cursor: pointer; user-select: none;
  transition: border-color .15s, color .15s, background .15s;
}
.gmr-segchip::before {
  content: ""; width: 6px; height: 6px; border-radius: 50%;
  background: currentColor; opacity: .7;
}
.gmr-segchip.on {
  color: ${CUR_SEG}; border-style: solid;
  border-color: ${CUR_SEG_DIM}; background: ${CUR_SEG_DIM};
}
.gmr.is-dark .gmr-segchip.on {
  color: #C4B5FD;
}
.gmr-segchip.on.locked {
  box-shadow: 0 0 0 2px ${CUR_SEG_DIM};
}
.gmr-segchip:hover { border-color: var(--gmr-accent); color: var(--gmr-accent); }
.gmr-segchip.armed {
  border-style: solid; border-color: var(--gmr-accent);
  color: var(--gmr-accent); background: var(--gmr-accent-soft);
}

/* 荧光绿引用摘要胶囊 */
.gmr-ref-pill {
  display: inline-flex; align-items: center;
  padding: 3px 9px; border-radius: 999px;
  font-size: 11px; font-weight: 600; white-space: nowrap; flex: none;
  background: var(--gmr-lime); color: var(--gmr-lime-txt);
}
.gmr-ref-pill.is-idle {
  background: var(--gmr-sub); color: var(--gmr-dim);
  border: 1px solid var(--gmr-border);
}

/* 顶栏按钮族 */
.gmr-mini {
  all: unset; pointer-events: auto; cursor: pointer;
  display: inline-flex; align-items: center; justify-content: center; gap: 4px;
  height: 24px; padding: 0 9px; border-radius: 999px;
  font-size: 11px; font-weight: 600; white-space: nowrap; flex: none;
  color: var(--gmr-txt); background: var(--gmr-card);
  border: 1px solid var(--gmr-border);
  transition: background .14s, border-color .14s, color .14s;
}
.gmr-mini:hover { border-color: var(--gmr-accent); color: var(--gmr-accent); }
.gmr-mini.primary {
  background: var(--gmr-dark-btn); color: var(--gmr-dark-btn-txt);
  border-color: transparent;
}
.gmr-mini.primary:hover { filter: brightness(1.12); color: var(--gmr-dark-btn-txt); }
.gmr-clear-btn { color: var(--gmr-dim); }
.gmr-clear-btn:hover {
  color: var(--gmr-danger); border-color: var(--gmr-danger); background: var(--gmr-danger-bg);
}
.gmr-clear-btn.armed {
  color: #fff; background: var(--gmr-danger); border-color: var(--gmr-danger);
}

/* 视图筛选分段胶囊 */
.gmr-tabs {
  display: inline-flex; align-items: center; gap: 2px;
  padding: 2px; border-radius: 999px;
  background: var(--gmr-well); border: 1px solid var(--gmr-border);
  flex: none;
}
.gmr-tab {
  all: unset; pointer-events: auto; cursor: pointer;
  height: 20px; padding: 0 8px; border-radius: 999px;
  font-size: 11px; font-weight: 600; color: var(--gmr-dim);
  display: inline-flex; align-items: center; white-space: nowrap;
  transition: background .14s, color .14s;
}
.gmr-tab:hover { color: var(--gmr-txt); }
.gmr-tab.on { background: var(--gmr-accent); color: #fff; }

/* 内嵌数值胶囊（帧率 / 音频号 / 截取时长） */
.gmr-chip {
  display: inline-flex; align-items: center; gap: 4px;
  height: 24px; padding: 0 8px; border-radius: 999px;
  border: 1px solid var(--gmr-border); background: var(--gmr-card);
  transition: border-color .15s, background .15s;
}
.gmr-chip:focus-within { border-color: var(--gmr-accent); background: var(--gmr-card); }
.gmr-chiplab { font-size: 10.5px; font-weight: 500; color: var(--gmr-dim); user-select: none; cursor: default; }
.gmr .gmr-chip .gmr-num {
  all: unset; pointer-events: auto; display: inline; width: 28px; box-sizing: border-box;
  height: auto; padding: 0; border: 0; border-radius: 0; background: transparent;
  color: var(--gmr-txt); font-family: inherit; font-size: 11px; font-weight: 600; text-align: center;
  -moz-appearance: textfield; appearance: textfield;
}
.gmr .gmr-chip .gmr-num::-webkit-outer-spin-button,
.gmr .gmr-chip .gmr-num::-webkit-inner-spin-button { -webkit-appearance: none; margin: 0; }
.gmr .gmr-chip .gmr-num:focus-visible { outline: none; border: 0; }

/* ── 主体三区白瓷卡片容器 ────────────────────────────────────── */
.gmr-body {
  display: flex; flex-direction: column; gap: 10px;
  padding: 0 12px 2px 12px;
  flex: 1 1 auto;
}
.gmr .gmr-sec {
  background: var(--gmr-card) !important;
  border: 1px solid var(--gmr-border) !important;
  border-radius: 12px !important;
  padding: 10px 11px !important;
  box-shadow: var(--gmr-shadow);
  display: flex; flex-direction: column; gap: 8px;
}
.gmr .gcast-label {
  font-size: 12px !important; font-weight: 700 !important;
  color: var(--gmr-txt) !important;
  letter-spacing: 0 !important;
  margin: 0 !important;
  display: flex; align-items: center; gap: 6px;
}

/* 纯前端视图筛选（绝不改槽位编号与数组顺序） */
.gmr[data-filter="images"] .gmr-sec[data-sec="videos"],
.gmr[data-filter="images"] .gmr-sec[data-sec="audios"],
.gmr[data-filter="videos"] .gmr-sec[data-sec="images"],
.gmr[data-filter="videos"] .gmr-sec[data-sec="audios"],
.gmr[data-filter="audios"] .gmr-sec[data-sec="images"],
.gmr[data-filter="audios"] .gmr-sec[data-sec="videos"] { display: none !important; }
.gmr[data-filter="ref"] .gcast-unref { display: none !important; }

/* ── 参考图片网格与卡片 ──────────────────────────────────────── */
.gmr .gcast-grid.img {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(96px, 1fr));
  gap: 8px;
}
.gmr .gcast-grid.img .gcast-slot {
  content-visibility: auto;
  contain-intrinsic-size: auto 100px 108px;
  background: var(--gmr-sub) !important;
  border: 1.5px solid var(--gmr-border) !important;
  border-radius: 10px !important;
  padding: 4px !important;
  transition: border-color .15s, box-shadow .15s, opacity .15s;
}
.gmr .gcast-grid.img .gcast-slot.filled:not(.gcast-unref) {
  border-color: var(--gmr-accent) !important;
  background: var(--gmr-card) !important;
  box-shadow: 0 2px 8px rgba(91,107,255,.12);
}
.gmr .gcast-grid.img .gcast-slot.gcast-unref {
  opacity: .62;
  filter: saturate(.45);
}
.gmr .gcast-grid.img .gcast-slot.gcast-unref:hover {
  opacity: .92;
  filter: saturate(.9);
}
.gmr .gcast-grid.img .gcast-thumb {
  height: 72px; border-radius: 7px !important;
  background: var(--gmr-well) !important;
  overflow: hidden;
}
/* 编号角标：被引用高亮荧光绿，未引用冷灰 */
.gmr .gcast-grid.img .gcast-num {
  width: auto; height: 18px; min-height: 0; min-width: 22px;
  padding: 0 6px; border-radius: 6px;
  display: inline-flex; align-items: center; justify-content: center;
  font-size: 11px; font-weight: 700; line-height: 1; letter-spacing: .02em;
  color: var(--gmr-lime-txt); background: var(--gmr-lime);
  box-shadow: 0 1px 4px rgba(0,0,0,.22);
  text-shadow: none;
  clip-path: none;
  left: 5px; top: 5px;
}
.gmr .gcast-grid.img .gcast-unref .gcast-num {
  background: rgba(100,112,135,.86); color: #fff;
}

/* ── 参考视频 / 参考音频卡片区 ────────────────────────────────── */
.gmr .gcast-grid.med {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
  gap: 8px;
}
.gmr .med > .gcast-media {
  background: var(--gmr-sub) !important;
  border: 1.5px solid var(--gmr-border) !important;
  border-radius: 10px !important;
  padding: 8px !important;
  color: var(--gmr-txt) !important;
}
.gmr .med > .gcast-media.filled:not(.drop,.gcast-reorder-drop,.gcast-dragging) {
  border-color: var(--gmr-border-strong) !important;
  background: var(--gmr-card) !important;
}
.gmr .med > .gcast-media.gmr-referenced:not(.drop,.gcast-reorder-drop,.gcast-dragging) {
  border-color: var(--gmr-accent) !important;
  box-shadow: 0 2px 10px rgba(91,107,255,.14);
}
.gmr .med > .gcast-media .gcast-cap { color: var(--gmr-txt); font-weight: 600; }
.gmr .med > .gcast-media .gcast-cap > span { white-space: nowrap; }
.gmr .med > .gcast-media.gmr-referenced .gcast-cap { color: var(--gmr-accent); }
.gmr .med > .gcast-media.gmr-referenced .gcast-cap .n { opacity: 1; }
.gmr .med > .gcast-media.gcast-unref:not(.drop,.gcast-reorder-drop,.gcast-dragging) {
  border-color: var(--gmr-border) !important;
  filter: grayscale(.85) opacity(.72);
}
.gmr .med > .gcast-media.gcast-unref:is(:hover,:focus-within) {
  filter: grayscale(.2) opacity(.96);
}
.gmr .med > .gcast-media.gcast-unref :is(.gcast-thumb,.gcast-cap) { opacity: 1; }

/* 修剪条与波形在白瓷/暗室双模下的清晰对比 */
.gmr .gcast-track {
  background: var(--gmr-well) !important;
  border: 1px solid var(--gmr-border) !important;
  border-radius: 7px !important;
}
.gmr .gcast-span {
  background: rgba(91,107,255,.18) !important;
  border-top: 1.5px solid var(--gmr-accent) !important;
  border-bottom: 1.5px solid var(--gmr-accent) !important;
}
.gmr .gcast-h {
  background: var(--gmr-accent) !important;
  border-radius: 4px !important;
}
.gmr .gcast-times { color: var(--gmr-dim) !important; }
.gmr .gcast-play {
  background: var(--gmr-card) !important;
  color: var(--gmr-accent) !important;
  border: 1px solid var(--gmr-border) !important;
  border-radius: 999px !important;
}
.gmr .gcast-quick button {
  background: var(--gmr-sub) !important;
  color: var(--gmr-dim) !important;
  border: 1px solid var(--gmr-border) !important;
  border-radius: 6px !important;
}
.gmr .gcast-quick button:hover {
  color: var(--gmr-accent) !important;
  border-color: var(--gmr-accent) !important;
}
.gmr .gcast-wavlabel { color: var(--gmr-txt) !important; opacity: .75; }

/* 添加槽位虚线卡片 */
.gmr .gcast-addtile {
  background: var(--gmr-sub) !important;
  border: 1.5px dashed var(--gmr-border-strong) !important;
  border-radius: 10px !important;
  color: var(--gmr-dim) !important;
  font-weight: 600;
  transition: border-color .15s, color .15s, background .15s;
}
.gmr .gcast-addtile:hover {
  border-color: var(--gmr-accent) !important;
  color: var(--gmr-accent) !important;
  background: var(--gmr-accent-soft) !important;
}

/* 别名输入框 */
.gmr-alias {
  flex: 1 1 auto; min-width: 0; width: 100%; box-sizing: border-box;
  background: transparent; border: 1px solid transparent; border-radius: 5px;
  color: var(--gmr-txt); font-family: inherit; font-size: 10.5px; font-weight: 500;
  padding: 1px 4px; text-overflow: ellipsis;
}
.gmr-alias:hover { border-color: var(--gmr-border-strong); }
.gmr-alias:focus { outline: none; border-color: var(--gmr-accent); background: var(--gmr-card); }
.gmr-alias.bad { border-color: #f59e0b; color: #d97706; }
.gmr-alias.bad:focus { border-color: #f59e0b; }
.gmr-alias::placeholder { color: var(--gmr-dim); opacity: .7; }

/* 导航期降载与延迟挂载占位 */
html.bz-nav .gmr .gcast-thumb img,
html.bz-nav .gmr .gcast-thumb video,
html.bz-nav .gmr .gcast-wave { visibility: hidden; }
.gcast-heavy.hv { min-height: 200px; }
.gcast-heavy.ha { min-height: 88px; }
.gcast-heavy.mounted { min-height: 0; }

/* ── 底部极简控制台条（>_，吸底常驻可见） ──────────────────── */
.gmr-console {
  position: sticky; bottom: 0; z-index: 7;
  flex: none;
  margin-top: auto;
  padding: 6px 12px;
  background: var(--gmr-console-bg);
  border-top: 1px solid var(--gmr-border);
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 10.5px; line-height: 1.4;
  color: var(--gmr-console-txt);
  display: flex; align-items: center; gap: 6px;
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}
.gmr-console .gmr-c-pfx { color: var(--gmr-accent); font-weight: 700; flex: none; }
.gmr-console .gmr-c-msg { overflow: hidden; text-overflow: ellipsis; }
.gmr-console.is-bad { color: var(--gmr-danger); }

/* 瞬态提示条（重要长提示保留浮层，白瓷/暗室自适应） */
.gmr-toast {
  position: sticky; bottom: 34px; align-self: center;
  max-width: calc(100% - 32px); box-sizing: border-box; z-index: 9;
  padding: 6px 12px; border-radius: 9px; text-align: center;
  font-size: 11px; line-height: 1.45;
  background: rgba(22,24,31,.94); color: #F8FAFC;
  border: 1px solid rgba(255,255,255,.16);
  box-shadow: 0 6px 18px rgba(0,0,0,.28);
  opacity: 0; pointer-events: none; height: 0; margin: 0; padding-top: 0; padding-bottom: 0; overflow: hidden;
  transition: opacity .18s ease;
}
.gmr-toast.on {
  opacity: 1; height: auto; padding: 6px 12px; margin: 0 0 6px 0;
}
.gmr-toast.bad {
  background: rgba(153,27,27,.96); color: #FEE2E2;
  border-color: rgba(248,113,113,.65);
}
`;

let cssInjected = false;
export function injectRackCSS() {
  if (cssInjected) return;
  const s = document.createElement("style");
  s.id = "gmr-css";
  if (!document.getElementById("gcast-css")) {
    const base = document.createElement("style");
    base.id = "gcast-css";
    base.textContent = CAST_CSS;
    document.head.append(base);
  }
  s.textContent = RACK_CSS;
  document.head.append(s);
  cssInjected = true;
}
