/* ============================================================
 * H3 媒体架 — 面板条（方案 A：双行吸顶工具栏）
 * ------------------------------------------------------------
 * 行 1：品牌标题 + 本段指示胶囊 + 荧光绿引用摘要 + 白瓷/暗室切换 + 两步防误触清空
 * 行 2：纯前端视图筛选（全部/仅看引用/图片/视频/音频，不改编号）+ 提示词排序/全部段 + 帧率/音频胶囊
 * ============================================================ */
import { el, MAX_SLOTS } from "./csglide_rack_core.js";

export function installBar(ui) {
  const st = ui.st;

  /* ---- 品牌标识 ---- */
  const brand = el("div", "gmr-brand");
  brand.append(el("span", "gmr-brand-ico", "🗂"), el("span", null, "H3 媒体架"));

  /* ---- 本段指示胶囊（全片共用 / 第 N 段） ---- */
  const segChip = el("span", "gmr-segchip", "全片共用");
  segChip.title = "素材按分段记忆：切到哪一段，架子上就是哪一段的素材\n"
    + "点一下可切到「全片共用」：全片共用同一副架面，加一张图所有分镜都有";
  let armTimer = 0;
  const disarmSeg = () => {
    segChip.dataset.armed = "";
    segChip.classList.remove("armed");
    clearTimeout(armTimer);
    armTimer = 0;
  };
  segChip.onclick = () => {
    if (ui.st && ui.st.shared) { disarmSeg(); ui.setShared?.(false); return; }
    if (segChip.dataset.armed === "1") { disarmSeg(); ui.setShared?.(true); return; }
    segChip.dataset.armed = "1";
    segChip.classList.add("armed");
    ui.toast?.("再点一次「" + segChip.textContent + "」即切为全片共用：所有分镜的架面将统一为当前这份，各段现有独立副本会被覆盖", false, 6000);
    armTimer = setTimeout(disarmSeg, 6000);
  };

  /* ---- 荧光绿引用摘要胶囊 ---- */
  const refPill = el("span", "gmr-ref-pill is-idle", "待同步引用");
  refPill.title = "实时统计本段文案已引用的图片 / 视频 / 音频槽位数量";
  ui.updateRefSummary = ({ images = 0, videos = 0, audios = 0, known = false } = {}) => {
    if (!known) {
      refPill.textContent = "未连文案台";
      refPill.classList.add("is-idle");
      return;
    }
    const total = images + videos + audios;
    refPill.classList.toggle("is-idle", total === 0);
    refPill.textContent = total > 0
      ? `本段用 ${images} 图 · ${videos} 视 · ${audios} 音`
      : "本段暂无引用";
  };

  /* ---- 白瓷 / 暗室主题切换（持久化至 node.properties.gmr_theme） ---- */
  const bTheme = el("button", "gmr-mini", "☾ 暗室");
  bTheme.title = "在「白瓷工作室」与「暗室审片台」主题间一键切换";
  const applyTheme = (mode) => {
    const isDark = mode === "dark";
    ui.root.classList.toggle("is-dark", isDark);
    bTheme.textContent = isDark ? "☀ 白瓷" : "☾ 暗室";
    if (ui.node && ui.node.properties) ui.node.properties.gmr_theme = isDark ? "dark" : "light";
    /* 切换主题后同步刷新可见波形 Canvas 颜色 */
    ui.redrawWaves?.();
  };
  bTheme.onclick = () => {
    applyTheme(ui.root.classList.contains("is-dark") ? "light" : "dark");
    ui.node?.setDirtyCanvas?.(true, true);
  };
  ui.applyTheme = applyTheme;

  /* ---- 一键清空（两步武装防误触） ---- */
  const bClear = el("button", "gmr-mini gmr-clear-btn", "清空");
  bClear.setAttribute("aria-label", "一键清空所有素材");
  bClear.title = "点击两次清空当前段全部素材（图片、视频、音频），防止误触";
  let clearTimer = 0;
  const disarmClear = () => {
    bClear.dataset.armed = "";
    bClear.classList.remove("armed");
    bClear.textContent = "清空";
    clearTimeout(clearTimer);
    clearTimer = 0;
  };
  bClear.onclick = () => {
    if (bClear.dataset.armed !== "1") {
      bClear.dataset.armed = "1";
      bClear.classList.add("armed");
      bClear.textContent = "确认清空?";
      ui.toast?.("再点一次「确认清空?」将清空当前架面所有图片、视频与音频", true, 4000);
      clearTimer = setTimeout(disarmClear, 4000);
      return;
    }
    disarmClear();
    st.slots.images = [];
    st.slots.videos = [];
    st.slots.audios = [];
    ui.rebuildMedia();
    ui.renderImages();
    ui.commit();
    ui.setConsole?.("已清空当前架面全部素材");
  };

  /* ---- 纯前端视图筛选（只控显示，绝不改变 @图片N 槽号） ---- */
  const tabs = el("div", "gmr-tabs");
  const filterDefs = [
    ["all", "全部"],
    ["ref", "仅看引用"],
    ["images", "图片"],
    ["videos", "视频"],
    ["audios", "音频"],
  ];
  const tabBtns = [];
  const setFilter = (key) => {
    ui.root.dataset.filter = key;
    tabBtns.forEach(([k, btn]) => btn.classList.toggle("on", k === key));
  };
  filterDefs.forEach(([k, label]) => {
    const b = el("button", "gmr-tab" + (k === "all" ? " on" : ""), label);
    b.title = k === "ref"
      ? "仅显示本段文案已引用的槽位（纯视图过滤，编号永不变化）"
      : `切换显示：${label}（纯视图过滤，槽位编号不变）`;
    b.onclick = () => setFilter(k);
    tabBtns.push([k, b]);
    tabs.append(b);
  });
  ui.root.dataset.filter = "all";

  /* ---- 按提示词排序 & 全部段 ---- */
  const bSort = el("button", "gmr-mini primary", "提示词排序");
  bSort.title = "按导演台提示词里写死的编号，重排本架素材\n"
    + "· 认的是提示词里显式写的 @图片N / @视频N / @音频N，以及它左右最近的那个人名/物名\n"
    + "· 命中靠架上现有的别名与文件名，提示词里写了个架上没有的名字 → 不动那一格\n"
    + "· 多个节点（比如分段）同时接本架时按画布顺序取，编号被先写的那个占住";
  bSort.onclick = () => ui.sortByPrompt?.();

  const bSortAll = el("button", "gmr-mini", "全部段");
  ui.sortAllTitle = (n) => "把时间轴上每一段，都按它自己那段的提示词重排素材\n"
    + "· 素材清单是每段一份独立副本，所以每段各排各的，互不影响\n"
    + "· 读的是文案台里对应那段的文本，不用手动切段\n"
    + "适合：" + (n ? `全片 ${n} 段` : "全片各段")
    + "共用同一批素材、但每段提示词里的 @图片N 编号不同";
  bSortAll.title = ui.sortAllTitle(0);
  bSortAll.onclick = () => ui.sortAllSegs?.();

  /* ---- 帧率 / 音频输出编号胶囊 ---- */
  const mkNum = (label, title, onchg) => {
    const chip = el("label", "gmr-chip");
    chip.title = title;
    const inp = el("input", "gmr-num");
    inp.type = "number";
    inp.onchange = onchg;
    chip.append(el("span", "gmr-chiplab", label), inp);
    return { chip, inp };
  };
  const fpsCtl = mkNum("帧率",
    "参考视频自定帧率：留空/0 = 跟随导演台面板的抽帧帧率；填数（如 24）= 该媒体架所有参考视频按此帧率抽帧",
    () => {
      const v = parseFloat(fpsCtl.inp.value);
      st.fps = v > 0 ? v : 0;
      if (!st.fps) fpsCtl.inp.value = "";
      ui.commit();
    });
  fpsCtl.inp.min = "0"; fpsCtl.inp.max = "60"; fpsCtl.inp.step = "0.1";

  const audCtl = mkNum("音频",
    "原始音频输出编号：输出第 N 个视频槽位（@视频N）的原始音轨（按槽位起止修剪），0 = 不输出",
    () => {
      const v = parseInt(audCtl.inp.value, 10);
      st.audio_out = v > 0 ? v : 0;
      if (!st.audio_out) audCtl.inp.value = "";
      setAudioBaseline(st.audio_out > 0 ? st.slots.videos[st.audio_out - 1] : null);
      ui.commit();
    });
  audCtl.inp.min = "0"; audCtl.inp.max = String(MAX_SLOTS); audCtl.inp.step = "1";
  const fpsIn = fpsCtl.inp, audIn = audCtl.inp;

  /* ---- 装配双行顶栏 ---- */
  const row1 = el("div", "gmr-bar-row");
  row1.append(brand, segChip, refPill, el("div", "gmr-spacer"), bTheme, bClear);

  const row2 = el("div", "gmr-bar-row");
  row2.append(tabs, el("div", "gmr-spacer"), bSort, bSortAll, fpsCtl.chip, audCtl.chip);

  const bar = el("div", "gmr-bar");
  bar.append(row1, row2);

  /* ---- 音频输出编号自愈 ---- */
  let lastAudioFile = "";
  function setAudioBaseline(slot) { lastAudioFile = (slot && slot.file) || ""; }
  function fixAudioOut() {
    const slot = st.slots.videos[st.audio_out - 1];
    const file = (slot && slot.file) || "";
    if (file && (!lastAudioFile || file === lastAudioFile)) {
      lastAudioFile = file;
      return;
    }
    if (!st.audio_out) { lastAudioFile = ""; return; }
    if (lastAudioFile) {
      const i = st.slots.videos.findIndex((s) => s && s.file === lastAudioFile);
      if (i >= 0) {
        st.audio_out = i + 1;
        audIn.value = String(st.audio_out);
        ui.toast(`音频输出编号已自动改为 ${st.audio_out}：原槽位已空，素材挪到了新位置`);
        return;
      }
    }
    st.audio_out = 0;
    audIn.value = "";
    lastAudioFile = "";
    ui.toast("音频输出编号指向的视频已不在架上，已自动清零（0 = 不输出）", true);
  }

  ui.bar = bar;
  ui.segChip = segChip;
  ui.bSort = bSort;
  ui.bSortAll = bSortAll;
  ui.fpsIn = fpsIn;
  ui.audIn = audIn;
  ui.fixAudioOut = fixAudioOut;
  ui.setAudioBaseline = setAudioBaseline;
  ui.destroyBar = () => {
    clearTimeout(armTimer); armTimer = 0;
    clearTimeout(clearTimer); clearTimer = 0;
  };
}
