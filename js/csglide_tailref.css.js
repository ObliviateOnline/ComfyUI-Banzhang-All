/* ============================================================
 * ⏱ 参照图替换 — 面板样式（方案 A：接缝双联卡 · 白瓷导演监视台）
 * ------------------------------------------------------------
 * Director Studio 白瓷工作台视觉体系（默认白瓷 + 一键切暗室），
 * 与「🎬 Tela 三采引擎」同源：
 *   #F2F4F9 雾白画布 · #FFFFFF 纯白圆角卡片 · #5B6BFF 电光蓝紫
 *   #A3E635 荧光绿就绪胶囊 · #16181F 深墨黑主按钮 · 底部等宽控制台
 * ============================================================ */
export const CSS = `
/* root 铺满 dom-widget 容器、不带外层双框，避免缩放贴边留缝 */
.bzt {
  --bz-canvas: #F2F4F9;
  --bz-card: #FFFFFF;
  --bz-well: #E9EDF5;
  --bz-line: #E2E6F0;
  --bz-line-strong: #CBD3E1;
  --bz-txt: #16181F;
  --bz-dim: #5B6476;
  --bz-label: #7C869B;
  --bz-accent: #5B6BFF;
  --bz-accent-hover: #4B5BF5;
  --bz-accent-soft: rgba(91, 107, 255, 0.12);
  --bz-accent-glow: rgba(91, 107, 255, 0.34);
  --bz-lime: #A3E635;
  --bz-lime-txt: #1A2E05;
  --bz-warn: #F59E0B;
  --bz-warn-soft: rgba(245, 158, 11, 0.16);
  --bz-warn-glow: rgba(245, 158, 11, 0.34);
  --bz-err: #DC2626;
  --bz-err-soft: rgba(220, 38, 38, 0.12);
  --bz-ink: #16181F;
  --bz-ink-txt: #FFFFFF;
  --bz-shadow-card: 0 1px 3px rgba(15, 23, 42, 0.05), 0 1px 2px rgba(15, 23, 42, 0.03);
  --bz-shadow-pop: 0 10px 28px rgba(15, 23, 42, 0.16);
  --bz-console-bg: #E7ECF4;

  font-family: "PingFang SC", "Microsoft YaHei", ui-sans-serif, system-ui, "Segoe UI", sans-serif;
  color: var(--bz-txt);
  font-size: 12px;
  line-height: 1.38;
  pointer-events: auto;
  position: relative;
  width: 100%;
  height: 100%;
  min-width: 0;
  box-sizing: border-box;
  background: var(--bz-canvas);
  border: none;
  padding: 10px 11px 10px;
  display: flex;
  flex-direction: column;
  gap: 8px;
  overflow: hidden;
  user-select: none;
  -webkit-user-select: none;
}

.bzt.is-dark {
  --bz-canvas: #14161D;
  --bz-card: #1C1F2A;
  --bz-well: #111319;
  --bz-line: #2A2F3E;
  --bz-line-strong: #3B4256;
  --bz-txt: #E8ECF4;
  --bz-dim: #9AA3B5;
  --bz-label: #747E93;
  --bz-accent: #6E7EFF;
  --bz-accent-hover: #7E8CFF;
  --bz-accent-soft: rgba(110, 126, 255, 0.18);
  --bz-accent-glow: rgba(110, 126, 255, 0.36);
  --bz-lime: #A3E635;
  --bz-lime-txt: #142204;
  --bz-warn: #F59E0B;
  --bz-warn-soft: rgba(245, 158, 11, 0.22);
  --bz-warn-glow: rgba(245, 158, 11, 0.34);
  --bz-err: #F87171;
  --bz-err-soft: rgba(248, 113, 113, 0.16);
  --bz-ink: #E8ECF4;
  --bz-ink-txt: #14161D;
  --bz-shadow-card: 0 2px 6px rgba(0, 0, 0, 0.26);
  --bz-shadow-pop: 0 12px 30px rgba(0, 0, 0, 0.52);
  --bz-console-bg: #111319;
}

.bzt .mono {
  font-family: ui-monospace, "SF Mono", "Cascadia Mono", Consolas, monospace;
  font-variant-numeric: tabular-nums;
}

/* display:block 会顶掉 [hidden] 的 UA 隐藏，抽帧失败时破损图必须真正消失 */
.bzt img[hidden],
.bzt [hidden] {
  display: none !important;
}

/* ---- 1. 顶栏 ---- */
.bzt .bz-bar {
  display: flex;
  align-items: center;
  gap: 7px;
  min-width: 0;
  flex: none;
}
.bzt .bz-logo {
  flex: none;
  width: 24px;
  height: 24px;
  border-radius: 8px;
  background: var(--bz-accent);
  color: #FFFFFF;
  display: grid;
  place-items: center;
  font-size: 13px;
  box-shadow: 0 2px 8px var(--bz-accent-glow);
}
.bzt .bz-title {
  color: var(--bz-txt);
  font-weight: 700;
  font-size: 13px;
  letter-spacing: -0.01em;
  flex: none;
}
.bzt .bz-meta {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 11px;
  color: var(--bz-dim);
  background: var(--bz-card);
  border: 1px solid var(--bz-line);
  border-radius: 999px;
  padding: 2px 9px;
}
.bzt .bz-meta.has-video {
  color: var(--bz-txt);
}
.bzt .bz-btn {
  all: unset;
  flex: none;
  cursor: pointer;
  padding: 4px 11px;
  border-radius: 999px;
  background: var(--bz-card);
  border: 1px solid var(--bz-line);
  font-size: 11px;
  font-weight: 600;
  color: var(--bz-txt);
  font-family: inherit;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  transition: border-color 0.14s, background 0.14s, color 0.14s, transform 0.12s;
}
.bzt .bz-btn:hover:not(:disabled) {
  border-color: var(--bz-accent);
  color: var(--bz-accent);
}
.bzt .bz-btn:active:not(:disabled) {
  transform: scale(0.97);
}
.bzt .bz-btn:disabled {
  opacity: 0.42;
  cursor: default;
}
.bzt .bz-btn-ink {
  background: var(--bz-ink);
  color: var(--bz-ink-txt);
  border-color: var(--bz-ink);
}
.bzt .bz-btn-ink:hover:not(:disabled) {
  background: var(--bz-accent);
  border-color: var(--bz-accent);
  color: #FFFFFF;
}
.bzt .bz-theme-btn {
  padding: 4px 9px;
  font-weight: 500;
  color: var(--bz-dim);
}

/* ---- 取片浮层列表（滚轮独立滚动，不被画布劫持）---- */
.bzt .bz-pick {
  position: absolute;
  top: 40px;
  left: 11px;
  right: 11px;
  z-index: 30;
  max-height: 210px;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: 5px;
  background: var(--bz-card);
  border: 1px solid var(--bz-line-strong);
  border-radius: 12px;
  box-shadow: var(--bz-shadow-pop);
}
.bzt .bz-pick-row {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 9px;
  border-radius: 8px;
  cursor: pointer;
  font-size: 11.5px;
  color: var(--bz-txt);
  transition: background 0.12s;
}
.bzt .bz-pick-row:hover {
  background: var(--bz-well);
}
.bzt .bz-pick-row.on {
  background: var(--bz-accent-soft);
  color: var(--bz-accent);
  font-weight: 600;
}
.bzt .bz-pick-nm {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}
.bzt .bz-pick-tm {
  flex: none;
  font-size: 10.5px;
  color: var(--bz-label);
}
.bzt .bz-pick-empty {
  padding: 10px;
  font-size: 11px;
  color: var(--bz-label);
  text-align: center;
}
.bzt .bz-pick-local {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 6px 9px;
  margin-bottom: 4px;
  border-radius: 8px;
  cursor: pointer;
  font-size: 11.5px;
  font-weight: 600;
  color: var(--bz-accent);
  background: var(--bz-accent-soft);
  border: 1px dashed var(--bz-accent);
  transition: background 0.12s, color 0.12s;
}
.bzt .bz-pick-local:hover {
  background: var(--bz-accent);
  color: #FFFFFF;
}
.bzt .bz-pick-local span:last-child {
  font-size: 10px;
  opacity: 0.82;
  font-weight: 500;
}

/* ---- 拖入外部视频悬停蒙层 ---- */
.bzt .bz-drop-mask {
  position: absolute;
  inset: 6px;
  z-index: 40;
  border-radius: 13px;
  border: 2px dashed var(--bz-accent);
  background: rgba(242, 244, 249, 0.88);
  backdrop-filter: blur(8px);
  -webkit-backdrop-filter: blur(8px);
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 6px;
  pointer-events: none;
  text-align: center;
  padding: 16px;
}
.bzt.is-dark .bz-drop-mask {
  background: rgba(20, 22, 29, 0.88);
}
.bzt .bz-drop-ico {
  width: 40px;
  height: 40px;
  border-radius: 12px;
  background: var(--bz-accent);
  color: #FFFFFF;
  display: grid;
  place-items: center;
  font-size: 19px;
  box-shadow: 0 4px 16px var(--bz-accent-glow);
}
.bzt .bz-drop-title {
  font-size: 13px;
  font-weight: 700;
  color: var(--bz-txt);
}
.bzt .bz-drop-sub {
  font-size: 11px;
  color: var(--bz-dim);
}

/* ---- 2. 双路分段切换器 ---- */
.bzt .bz-tabs {
  display: flex;
  align-items: center;
  gap: 4px;
  flex: none;
  padding: 3px;
  background: var(--bz-card);
  border: 1px solid var(--bz-line);
  border-radius: 11px;
  box-shadow: var(--bz-shadow-card);
}
.bzt .bz-tab {
  all: unset;
  flex: 1 1 0;
  min-width: 0;
  cursor: pointer;
  padding: 5px 10px;
  border-radius: 8px;
  font-size: 11.5px;
  font-weight: 600;
  color: var(--bz-dim);
  font-family: inherit;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  transition: background 0.14s, color 0.14s;
}
.bzt .bz-tab:hover:not(.on) {
  color: var(--bz-txt);
  background: var(--bz-well);
}
.bzt .bz-tab.on {
  color: #FFFFFF;
  background: var(--bz-accent);
  box-shadow: 0 2px 8px var(--bz-accent-glow);
}
.bzt .bz-tab-dot {
  flex: none;
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--bz-lime);
  box-shadow: 0 0 0 2px rgba(163, 230, 53, 0.28);
  display: none;
}
.bzt .bz-tab.has-rep .bz-tab-dot {
  display: inline-block;
}

/* ---- 3. 核心接缝双联卡：左源帧 / 圆形动作桥 / 右目标帧 ---- */
.bzt .bz-seam {
  display: flex;
  align-items: stretch;
  gap: 8px;
  flex: none;
}
.bzt .bz-card {
  flex: 1 1 0;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 8px;
  background: var(--bz-card);
  border: 1px solid var(--bz-line);
  border-radius: 13px;
  box-shadow: var(--bz-shadow-card);
}
.bzt .bz-card-hd {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  min-width: 0;
}
.bzt .bz-cl {
  font-size: 11px;
  color: var(--bz-dim);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  min-width: 0;
}
.bzt .bz-cl b {
  color: var(--bz-txt);
  font-weight: 700;
}
.bzt .bz-vframe {
  position: relative;
  aspect-ratio: 16 / 9;
  border-radius: 9px;
  overflow: hidden;
  background: #0E1016;
  border: 1px solid var(--bz-line);
}
.bzt .bz-vframe.dash {
  background: var(--bz-well);
  border: 1px dashed var(--bz-line-strong);
}
.bzt .bz-vframe img {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  object-fit: contain;
  display: block;
}
/* 搓帧时直接铺胶片条对应格子，零网络延迟跟手；松手才换高清 preview */
.bzt .bz-stripzoom {
  position: absolute;
  inset: 0;
  z-index: 1;
  background-repeat: no-repeat;
  background-color: #0E1016;
}
.bzt .bz-vcap {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  text-align: center;
  padding: 8px;
  font-size: 11px;
  color: var(--bz-label);
  line-height: 1.45;
}
.bzt .bz-vframe.bz-err .bz-vcap {
  color: var(--bz-err);
}
.bzt .bz-vbadge {
  position: absolute;
  top: 6px;
  right: 6px;
  z-index: 2;
  font-size: 10px;
  font-weight: 700;
  padding: 2px 7px;
  border-radius: 999px;
  color: var(--bz-lime-txt);
  background: var(--bz-lime);
  box-shadow: 0 2px 6px rgba(0, 0, 0, 0.22);
}
.bzt .bz-vbadge.hot {
  color: #2B1600;
  background: var(--bz-warn);
}
.bzt .bz-vm {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  font-size: 10.5px;
  color: var(--bz-dim);
  min-width: 0;
}
.bzt .bz-vm span {
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}

/* 源帧画面上的左右步进悬浮按钮 */
.bzt .bz-nav {
  position: absolute;
  top: 50%;
  transform: translateY(-50%);
  z-index: 3;
  width: 24px;
  height: 24px;
  border-radius: 50%;
  display: grid;
  place-items: center;
  padding: 0;
  font-size: 14px;
  line-height: 1;
  color: #FFFFFF;
  background: rgba(22, 24, 31, 0.62);
  border: 1px solid rgba(255, 255, 255, 0.22);
  backdrop-filter: blur(8px);
  -webkit-backdrop-filter: blur(8px);
  cursor: pointer;
  transition: background 0.14s, border-color 0.14s, transform 0.12s;
}
.bzt .bz-nav-l { left: 6px; }
.bzt .bz-nav-r { right: 6px; }
.bzt .bz-nav:hover:not(:disabled) {
  background: var(--bz-accent);
  border-color: var(--bz-accent);
}
.bzt .bz-nav:disabled {
  opacity: 0.3;
  cursor: default;
}

/* 中间圆形桥接主动作：蓝紫=替换，暖琥珀=已替换（可还原），灰=不可用 */
.bzt .bz-mid {
  flex: none;
  align-self: center;
  width: 38px;
  height: 38px;
  border-radius: 50%;
  padding: 0;
  border: none;
  cursor: pointer;
  display: grid;
  place-items: center;
  font-size: 16px;
  font-weight: 700;
  background: var(--bz-accent);
  color: #FFFFFF;
  box-shadow: 0 4px 14px var(--bz-accent-glow);
  font-family: inherit;
  transition: transform 0.14s, background 0.14s, box-shadow 0.14s;
}
.bzt .bz-mid:hover:not(:disabled) {
  background: var(--bz-accent-hover);
  transform: scale(1.06);
}
.bzt .bz-mid:active:not(:disabled) {
  transform: scale(0.95);
}
.bzt .bz-mid:disabled {
  background: var(--bz-well);
  color: var(--bz-label);
  border: 1px solid var(--bz-line);
  box-shadow: none;
  cursor: default;
}
.bzt .bz-mid.bz-on {
  background: var(--bz-warn);
  color: #2B1600;
  box-shadow: 0 4px 14px var(--bz-warn-glow);
}
.bzt .bz-mid.bz-on:hover:not(:disabled) {
  filter: brightness(1.06);
}

/* 替换成功：目标卡边框亮一下 */
.bzt .bz-vframe.bz-flash {
  animation: bzflash 0.55s ease-out;
}
@keyframes bzflash {
  0%   { box-shadow: 0 0 0 0 rgba(91, 107, 255, 0); border-color: var(--bz-accent); }
  25%  { box-shadow: 0 0 0 3px var(--bz-accent-glow); border-color: var(--bz-accent); }
  100% { box-shadow: 0 0 0 0 rgba(91, 107, 255, 0); }
}

/* ---- 4. 选帧胶片时间轴白瓷卡 ---- */
.bzt .bz-band {
  display: flex;
  flex-direction: column;
  gap: 6px;
  flex: none;
  padding: 8px 9px;
  background: var(--bz-card);
  border: 1px solid var(--bz-line);
  border-radius: 13px;
  box-shadow: var(--bz-shadow-card);
}
/* 胶片条保持细轨固定高：帧宽由 view 高度推算，不可吃弹性高 */
.bzt .bz-view {
  position: relative;
  height: 34px;
  overflow: hidden;
  background: var(--bz-well);
  border: 1px solid var(--bz-line);
  border-radius: 8px;
  box-shadow: inset 0 1px 3px rgba(15, 23, 42, 0.10);
  touch-action: none;
  cursor: crosshair;
  outline: none;
}
.bzt .bz-view:focus-visible {
  border-color: var(--bz-accent);
  box-shadow: 0 0 0 2px var(--bz-accent-soft);
}
.bzt .bz-view img {
  position: absolute;
  top: 0;
  height: 100%;
  display: block;
  pointer-events: none;
  will-change: left, width;
}
.bzt .bz-view .bz-empty {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  color: var(--bz-label);
  font-size: 11px;
}
.bzt .bz-view.bz-pan { cursor: grab; }
.bzt .bz-view.bz-panning { cursor: grabbing; }
.bzt .bz-view.bz-live { cursor: ew-resize; }

/* 播放头：电光蓝紫细竖线 + 顶部三角 */
.bzt .bz-play {
  position: absolute;
  top: 0;
  bottom: 0;
  width: 2px;
  margin-left: -1px;
  background: var(--bz-accent);
  pointer-events: none;
  z-index: 3;
  box-shadow: 0 0 6px var(--bz-accent-glow);
}
.bzt .bz-play::before {
  content: "";
  position: absolute;
  top: 0;
  left: -4px;
  border-left: 4px solid transparent;
  border-right: 4px solid transparent;
  border-top: 6px solid var(--bz-accent);
}
.bzt .bz-bub {
  position: absolute;
  top: 3px;
  transform: translateX(-50%);
  z-index: 4;
  pointer-events: none;
  display: none;
  white-space: nowrap;
  background: rgba(22, 24, 31, 0.90);
  border: 1px solid rgba(255, 255, 255, 0.16);
  border-radius: 6px;
  padding: 1px 7px;
  font-size: 10.5px;
  color: #FFFFFF;
}

/* 胶片条下方工具行：帧号 · 缩放倍数 · 快捷步进 · 跳尾帧 */
.bzt .bz-trackrow {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  font-size: 10.5px;
  color: var(--bz-dim);
}
.bzt .bz-tc {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
  font-size: 10.5px;
  color: var(--bz-dim);
}
.bzt .bz-zoom {
  flex: none;
  min-width: 28px;
  text-align: right;
  font-size: 10.5px;
  color: var(--bz-label);
}
.bzt .bz-steps {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  flex: none;
}
.bzt .bz-mini {
  all: unset;
  flex: none;
  cursor: pointer;
  font-size: 10.5px;
  font-weight: 600;
  padding: 2px 7px;
  border-radius: 6px;
  color: var(--bz-dim);
  border: 1px solid var(--bz-line);
  background: var(--bz-well);
  transition: border-color 0.12s, color 0.12s, background 0.12s;
}
.bzt .bz-mini:hover:not(:disabled) {
  color: var(--bz-accent);
  border-color: var(--bz-accent);
  background: var(--bz-accent-soft);
}
.bzt .bz-mini:disabled {
  opacity: 0.38;
  cursor: default;
}
.bzt .bz-mini.bz-tail-btn {
  color: var(--bz-accent);
  border-color: var(--bz-accent-soft);
  background: var(--bz-accent-soft);
  padding: 2px 9px;
}
.bzt .bz-mini.bz-tail-btn:hover:not(:disabled) {
  background: var(--bz-accent);
  color: #FFFFFF;
}

/* ---- 5. 底部等宽终端状态行 ---- */
.bzt .bz-console {
  display: flex;
  align-items: center;
  gap: 7px;
  min-width: 0;
  margin-top: auto;
  padding: 6px 9px;
  border-radius: 10px;
  background: var(--bz-console-bg);
  border: 1px solid var(--bz-line);
}
.bzt .bz-con-tag {
  flex: none;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 10.5px;
  font-weight: 700;
  color: var(--bz-dim);
}
.bzt .bz-con-tag code {
  font-family: ui-monospace, "SF Mono", Consolas, monospace;
  color: var(--bz-accent);
  font-weight: 700;
}
.bzt .bz-status-pill {
  flex: none;
  font-size: 10px;
  font-weight: 700;
  padding: 1px 7px;
  border-radius: 999px;
  background: var(--bz-lime);
  color: var(--bz-lime-txt);
}
.bzt .bz-status-pill.is-warn {
  background: var(--bz-warn);
  color: #2B1600;
}
.bzt .bz-status-pill.is-err {
  background: var(--bz-err);
  color: #FFFFFF;
}
.bzt .bz-status-pill.is-idle {
  background: var(--bz-well);
  color: var(--bz-label);
  border: 1px solid var(--bz-line-strong);
}
.bzt .bz-msg {
  flex: 1 1 auto;
  min-width: 0;
  font-size: 11px;
  color: var(--bz-dim);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.bzt .bz-msg.ok { color: #3F7D08; font-weight: 600; }
.bzt.is-dark .bz-msg.ok { color: #A3E635; }
.bzt .bz-msg.err { color: var(--bz-err); font-weight: 600; }

/* ---- 窄宽自适应（< 440px 自动折为单栏，保证不挤压）---- */
.bzt.is-narrow .bz-seam {
  flex-direction: column;
}
.bzt.is-narrow .bz-mid {
  width: 100%;
  height: 32px;
  border-radius: 9px;
}
.bzt.is-narrow .bz-steps {
  display: none;
}
.bzt.is-narrow .bz-con-tag {
  display: none;
}
`;
