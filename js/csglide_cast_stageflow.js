/* 阶段拓扑分区：拓扑镜像挂进导演台面板，提交时把阶段状态写进 h3_data。
   结构对齐原型：topo-head（标题+状态 pill）+ 提示行 + topo-wrap（SVG 滚动盒）
   + 主运行按钮（文案随开关动态变化，关闭阶段直接旁路提交，无弹窗——
   2026-11-18 用户拍板删除跳过确认）。
   graph 钩子全模块只链一套，实例注册/注销 —— 节点删除不再留死钩子。 */
import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";
import { el } from "./csglide_ui_kit.js";
import { installStageFlow, enabledStages, stageArchiveSlot } from "./bz_stage_flow.js";

const instances = new Set();
const latestPushVideo = new WeakMap();
let graphHooked = false;
function hookGraph() {
  if (graphHooked) return;
  graphHooked = true;
  const graph = app.graph;
  const chain = (name) => {
    const old = graph[name];
    graph[name] = (...args) => {
      if (typeof old === "function") old.apply(graph, args);
      instances.forEach((inst) => inst.schedule());
    };
  };
  chain("onNodeAdded");
  chain("onNodeRemoved");
  chain("onConnectionChange");
}

export function installStageFlowUI(ui) {
  const wrap = el("div", "bzf-stage-wrap");
  ui.stageFlowWrap = wrap;

  const head = el("div", "topo-head");
  const title = el("span", "", "阶段拓扑 · 画布组连接状态实时镜像");
  const pill = el("span", "pill");
  head.append(title, pill);
  const note = el("div", "topo-note");
  note.style.display = "none";
  const topoWrap = el("div", "topo-wrap");
  /* B1：管道口灰字说明，仅组模式显示（回退模式读档口靠手接，不显示） */
  const autoNote = el("div", "topo-auto-note",
    "阶段自动接线；多个视频阶段共用三采档，优先收取选中阶段，否则收取最后启用的阶段。");

  /* 主运行按钮：范围完全由拓扑开关表达，替代已注销的遥控节点。
     方案 A 融合布局：topoWrap 与 actions 同处 .bzf-stage-body，宽屏同排靠右、窄屏自动折行。 */
  const stageBody = el("div", "bzf-stage-body");
  const actions = el("div", "bzf-actions");
  const btnRun = el("button", "bzf-run", "▶ 全程运行");
  btnRun.type = "button";
  actions.append(btnRun);
  stageBody.append(topoWrap, actions);
  wrap.append(head, note, stageBody, autoNote);

  let running = false, submitting = false, switching = false, pollTimer = 0, destroyed = false, currentPromptId = "";
  const prompts = new Set();
  const finished = new Set();
  const pushPreviews = new Map();
  let polling = false;
  ui.node.bzStageBusy = () => submitting || switching || prompts.size > 0 || !!ui.run || !!ui._bzRunPreparing || !!ui._bzDeliveryPreparing;
  // 已入队的单次任务不占用提交按钮；阶段切换与批跑仍用完整 busy 保护。
  const submissionBusy = () => submitting || switching || !!ui.run || !!ui._bzRunPreparing || !!ui._bzDeliveryPreparing;
  function paintPill(detected) {
    if (!detected) {
      pill.className = "pill fb";
      pill.textContent = "拓扑回退识别中";
      pill.title = "未检测到阶段组，按旧拓扑推断运行";
      note.style.display = "none";
      return;
    }
    const problems = [...(detected.errors || []), ...(detected.warnings || [])];
    pill.className = "pill" + (problems.length ? " warn" : "");
    pill.textContent = "已识别 " + detected.stages.length + " 个阶段"
      + (problems.length ? " · " + problems.length + " 条提示" : "");
    pill.title = problems.join("\n");
    wrap.title = pill.textContent + (problems.length ? "\n" + problems.join("\n") : "");
    note.style.display = problems.length ? "" : "none";
    note.textContent = problems[0] || "";
    note.title = problems.join("\n");
  }

  function paintRunBtn() {
    const detected = ui.node.bzStageDetected;
    if (!detected || detected.mode !== "group") { actions.style.display = "none"; return; }
    actions.style.display = "";
    btnRun.disabled = submissionBusy() || !!detected.errors?.length;
    if (switching) { btnRun.textContent = "⏳ 切换阶段…"; return; }
    if (submitting) { btnRun.textContent = "⏳ 正在提交…"; return; }
    if (ui.run || ui._bzRunPreparing) { btnRun.textContent = "⏳ 正在运行全部分段"; return; }
    const on = enabledStages(ui.node);
    if (!on.length) { btnRun.disabled = true; btnRun.textContent = "请先启用阶段"; return; }
    const first = on[0].title, last = on[on.length - 1].title;
    const action = prompts.size ? "继续排队" : "运行当前段";
    if (on.length === detected.stages.length) {
      btnRun.textContent = "▶ " + action + "（全部阶段）";
      btnRun.title = "全部阶段启用：按画布组拓扑整图运行";
    } else if (on.length === 1) {
      btnRun.textContent = "▶ " + action + "（" + first + "）";
      btnRun.title = "其余阶段旁路，上游改读导演台总线口存档";
    } else {
      btnRun.textContent = "▶ " + action + "（" + on.map((s) => s.title).join("、") + "）";
      btnRun.title = "关闭的阶段旁路，上游改读导演台总线口存档";
    }
    if (prompts.size) btnRun.title = `已有 ${prompts.size} 项任务未结束；按当前提示词和素材再加入一项。` + btnRun.title;
  }

  const flow = installStageFlow({
    graph: app.graph, container: wrap, node: ui.node,
    onChange: (detected) => { paintPill(detected); paintRunBtn(); },
    onSelect: (stage, previous) => {
      /* 选中＝时间轴切档：走 monitor 的 setStage 唯一写入口，
         后端 chain.stage 与拓扑从此同一份真值，不再双轨 */
      const stages = (ui.node.bzStageDetected && ui.node.bzStageDetected.stages) || [];
      if (typeof ui.setStage !== "function") return;
      switching = true;
      const pending = Promise.resolve(ui.setStage(stageArchiveSlot(stage, stages)))
        .then((ok) => {
          if (!ok && ui.node.properties?.bzStageFlow?.sel === stage.id) {
            ui.node.properties.bzStageFlow.sel = previous;
            flow.repaint();
          }
          return !!ok;
        }).catch(() => false).finally(() => {
          switching = false;
          if (ui.stageFlowStagePromise === pending) ui.stageFlowStagePromise = null;
          if (!destroyed) repaintControls();
        });
      ui.stageFlowStagePromise = pending;
      repaintControls();
    },
    onBlockedToggle: (stage, reason) => {
      ui.lanesFlash?.(reason === "busy" ? "运行或切换阶段中，请稍候"
        : reason === "group" ? "此组包含导演台、组内无节点或与其他媒体组重叠，请检查组框范围"
        : "至少保留一个启用的阶段");
    },
  });
  ui.node.bzOnGroupToggle = () => { ui.commit(); ui.node.setDirtyCanvas?.(true, true); };
  paintPill(flow.ok ? ui.node.bzStageDetected : null);
  paintRunBtn();
  ui.stageFlowRepaint = flow.repaint;

  /* 状态灯数据：summary.stage_files 与后端读档口同口径。
     拉取时机＝安装/载入/运行结束/切工程，不做轮询。
     syncSelection=true 时（切历史工程），同时把拓扑选中态对齐到目标工程的 stage。 */
  async function refreshFiles(opts) {
    const p = ui.proj ? ui.proj() : null;
    const name = (p && p.name) || (ui.st && ui.st.chain && ui.st.chain.name) || "";
    if (!name) { ui.node.bzStageFiles = {}; flow.repaint(); return; }
    try {
      const res = await api.fetchApi("/cglide/chain/summary?name=" + encodeURIComponent(name));
      const d = await res.json().catch(() => ({}));
      ui.node.bzStageFiles = (res.ok && !d.error && d.stage_files) || {};
      if (opts && opts.syncSelection && res.ok && !d.error && d.stage) {
        const projStage = String(d.stage);
        try { ui.paintStage?.(projStage); } catch (_) {}
        const detected = ui.node.bzStageDetected;
        if (detected && detected.mode === "group" && Array.isArray(detected.stages)) {
          const st = (ui.node.properties ||= {}).bzStageFlow ||= { sel: null, toggles: {} };
          const onIds = new Set(enabledStages(ui.node).map((s) => s.id));
          const cands = detected.stages.filter((s) => stageArchiveSlot(s, detected.stages) === projStage);
          const pick = cands.find((s) => onIds.has(s.id)) || cands[0];
          if (pick) st.sel = pick.id;
        }
      }
    } catch (e) { ui.node.bzStageFiles = {}; }
    flow.repaint();
    paintRunBtn();
  }
  ui.stageFlowRefresh = refreshFiles;

  /* 切历史工程还原拓扑状态：按目标工程存档的 stage_flow 还原各阶段启停开关，
     并拉取目标工程的 summary 同步状态灯与选中阶段（s1/s2/s3）。 */
  function stageFlowRestore(savedStageFlow) {
    try {
      const detected = ui.node.bzStageDetected;
      if (detected && detected.mode === "group" && Array.isArray(detected.stages)
          && savedStageFlow && Array.isArray(savedStageFlow.stages) && savedStageFlow.stages.length) {
        const st = (ui.node.properties ||= {}).bzStageFlow ||= { sel: null, toggles: {} };
        st.toggles ||= {};
        const byKind = { latent: [], video: [] };
        for (const s of savedStageFlow.stages) {
          if (s && (s.kind === "latent" || s.kind === "video")) byKind[s.kind].push(s);
        }
        const idx = { latent: 0, video: 0 };
        const nextToggles = {};
        let anyOn = false;
        for (const s of detected.stages) {
          const list = byKind[s.kind] || [];
          const rec = list[idx[s.kind]++];
          if (rec && typeof rec.enabled === "boolean") {
            nextToggles[s.id] = rec.enabled;
            if (rec.enabled) anyOn = true;
          }
        }
        if (anyOn && Object.keys(nextToggles).length) {
          Object.assign(st.toggles, nextToggles);
        }
      }
    } catch (_) { /* 拓扑还原失败不阻断切工程 */ }
    flow.repaint("ALL");
    paintRunBtn();
    void refreshFiles({ syncSelection: true });
  }
  ui.stageFlowRestore = stageFlowRestore;

  function collectStageFlow() {
    const result = ui.node.bzStageDetected;
    if (!result) return null;
    const enabled = enabledStages(ui.node);
    const onIds = new Set(enabled.map((s) => s.id));
    const videos = enabled.filter((s) => s.kind === "video");
    const selected = ui.node.properties?.bzStageFlow?.sel;
    const archive = videos.find((s) => s.id === selected) || videos[videos.length - 1];
    return { stages: result.stages.map((s) => ({
      id: s.id, kind: s.kind, enabled: onIds.has(s.id),
      slot: stageArchiveSlot(s, result.stages),
      from: s.from || [],
      members: s.members || [], archive: !!archive && s.id === archive.id,
    })) };
  }
  ui.collectStageFlow = collectStageFlow;
  ui.stageFlowSignature = () => {
    const result = ui.node.bzStageDetected;
    if (!result) return JSON.stringify({ mode: "fallback", postGroups: ui.node.bzPostGroups || [],
      toggles: ui.node.properties?.bzStageFlow?.toggles || {} });
    return JSON.stringify({
      stages: result.stages.map((s) => {
        const members = s.members.slice().sort((a, b) => String(a).localeCompare(String(b)));
        const inEdges = (s.inEdges || []).slice().sort((a, b) => JSON.stringify(a).localeCompare(JSON.stringify(b)));
        return { id: s.id, kind: s.kind, from: s.from.slice().sort(), members, inEdges,
          modes: members.map((id) => app.graph.getNodeById?.(id)?.mode ?? 0) };
      }),
      enabled: enabledStages(ui.node).map((s) => s.id),
      postGroups: (ui.node.bzPostGroups || []).map((g) => ({ id: g.id, members: g.members,
        edges: g.edges, outEdges: g.outEdges, enabled: ui.node.properties?.bzStageFlow?.toggles?.[g.id] !== false })),
      selected: ui.node.properties?.bzStageFlow?.sel ?? null,
    });
  };

  const prevCommit = ui.commit;
  ui.commit = () => {
    ui.st.stage_flow = collectStageFlow();
    prevCommit();
  };

  btnRun.onclick = async (e) => {
    e.stopPropagation();
    if (submissionBusy() || !ui.node.bzStageDetected || ui.node.bzStageDetected.errors?.length) return;
    if (app.processingQueue) { ui.lanesFlash?.("画布正在准备上一项提交，请稍后再运行"); return; }
    submitting = true;
    try {
      paintRunBtn(); ui.paintRenderRow?.();
      await app.queuePrompt(0);
    } catch (err) {
      ui.lanesFlash?.("提交失败：" + (err && err.message ? err.message : err));
    } finally { submitting = false; paintRunBtn(); ui.paintRenderRow?.(); }
  };

  function repaintControls() { paintRunBtn(); ui.paintRenderRow?.(); }
  ui.stageFlowUpdateControls = repaintControls;
  function refreshPushPreviews(id, entry) {
    const pending = pushPreviews.get(id);
    if (!pending) return;
    pushPreviews.delete(id);
    const { graph, name, targets } = pending;
    if (app.graph !== graph || ui.castName() !== name
      || graph.getNodeById(ui.node.id) !== ui.node) return;
    for (const [outputId, output] of Object.entries(entry.outputs || {})) {
      const nodeId = String(entry.meta?.[outputId]?.display_node || outputId);
      const node = targets.get(nodeId);
      const media = output?.painter_output?.[0];
      if (!node || !media?.filename || (media.bz_name && media.bz_name !== name)
        || graph.getNodeById(nodeId) !== node || latestPushVideo.get(node) !== pending.token) continue;
      const cached = node.properties?.painter_output_cache;
      if (cached && ["filename", "subfolder", "type", "abs_path", "src_path"]
        .every((key) => cached[key] === media[key])) continue;
      try {
        node.onExecuted?.(output);
      } catch (err) {
        console.warn("[导演台] 整片视频预览回填失败：", nodeId, err);
      }
    }
  }
  function pollPrompts() {
    if (destroyed || (!prompts.size && !pushPreviews.size) || pollTimer || polling) return;
    pollTimer = setTimeout(async () => {
      pollTimer = 0;
      polling = true;
      let completed = false;
      const noHistory = new Set();
      for (const id of new Set([...prompts, ...pushPreviews.keys()])) {
        try {
          const res = await api.fetchApi("/history/" + encodeURIComponent(id));
          const history = res.ok ? await res.json() : null;
          if (destroyed) return;
          if (history?.[id]) {
            if (prompts.delete(id)) completed = true;
            refreshPushPreviews(id, history[id]);
          } else if (history) noHistory.add(id);
        } catch (_) { /* 网络暂不可用，下一次继续 */ }
      }
      if (prompts.size || pushPreviews.size) {
        try {
          const res = await api.fetchApi("/queue");
          const queue = res.ok ? await res.json() : null;
          if (destroyed) return;
          if (Array.isArray(queue?.queue_running) && Array.isArray(queue?.queue_pending)) {
            const present = new Set([...queue.queue_running, ...queue.queue_pending]
              .filter(Array.isArray).map((item) => String(item[1])));
            for (const id of [...prompts]) {
              if (!present.has(id)) { prompts.delete(id); completed = true; }
            }
            // 完工通知可能先到，历史和队列容许短暂同时找不到同一个任务。
            for (const [id, pending] of pushPreviews) {
              if (present.has(id)) pending.missing = 0;
              else if (noHistory.has(id) && ++pending.missing >= 3) pushPreviews.delete(id);
            }
          }
        } catch (_) { /* 队列不可用时不猜任务状态 */ }
      }
      polling = false;
      running = prompts.has(currentPromptId);
      if (completed) { ui.node.bzRunningNodeId = null; void refreshFiles(); }
      repaintControls();
      pollPrompts();
    }, 2000);
  }
  ui.stageFlowQueued = (id, preview) => {
    id = String(id);
    if (preview?.targets.size) {
      const pending = { ...preview, missing: 0, token: Symbol() };
      pushPreviews.set(id, pending);
      for (const node of pending.targets.values()) latestPushVideo.set(node, pending.token);
    }
    if (finished.delete(id)) void refreshFiles();
    else prompts.add(id);
    running = prompts.has(currentPromptId);
    pollPrompts(); repaintControls();
  };
  ui.stageFlowForget = (id) => {
    prompts.delete(String(id));
    pushPreviews.delete(String(id));
    running = prompts.has(currentPromptId);
    if (!running) ui.node.bzRunningNodeId = null;
    repaintControls();
  };

  /* 运行事件：executing 给正在跑的节点号（状态灯），结束事件拉一次档案状态 */
  let timer = 0;
  const schedule = () => {
    clearTimeout(timer);
    timer = setTimeout(() => {
      try { flow.repaint(); } catch (e) { console.warn(e); }
    }, 0);
  };
  const onExecuting = ({ detail }) => {
    const id = !running || detail == null ? null : String(detail);
    if (id === ui.node.bzRunningNodeId) return;
    ui.node.bzRunningNodeId = id;
    schedule();
  };
  const onRunStart = ({ detail }) => {
    currentPromptId = String(detail?.prompt_id || "");
    running = prompts.has(currentPromptId); repaintControls();
  };
  const onRunEnd = ({ detail }) => {
    const id = String(detail?.prompt_id || "");
    if (currentPromptId === id) currentPromptId = "";
    if (!prompts.has(id)) {
      if (id) { finished.add(id); if (finished.size > 100) finished.delete(finished.values().next().value); }
      running = prompts.has(currentPromptId);
      if (!running && !ui.run && !pushPreviews.has(id)) { try { ui.clearLive?.(); } catch (_) {} }
      repaintControls(); return;
    }
    prompts.delete(id);
    running = prompts.has(currentPromptId);
    ui.node.bzRunningNodeId = null;
    if (!running) { try { ui.clearLive?.(); } catch (_) {} }
    repaintControls();
    void refreshFiles();
  };
  const onChainEvent = ({ detail }) => {
    const d = detail || {};
    const curName = ui.castName ? ui.castName() : "";
    if (!d.name || (curName && String(d.name) !== String(curName))) return;
    if (d.type === "collect_error" && d.error) {
      try {
        if (typeof ui.lanesFlash === "function") {
          ui.lanesFlash("⚠ 自动收片失败（" + (d.cid || "") + "）：" + String(d.error));
        }
      } catch (_) {}
      return;
    }
    /* 自动收片在后台线程完成（晚于 execution_success），收到落盘事件后再刷新
       阶段状态灯，消除状态灯停在「待运行」的竞态。
       逐阶实时收片（live: true）发生在一采/二采/三采刚写盘时：立即撤掉采样遮罩并
       同步拓扑选中态，让监视器与时间轴第一时间展示刚出片的阶段成片。 */
    if (d.type === "film" && d.live) {
      try { ui.clearLive?.(); } catch (_) {}
      void refreshFiles({ syncSelection: true });
      return;
    }
    if (d.type === "run_collected" || d.type === "film" || d.type === "stage" || d.type === "clip_updated") {
      void refreshFiles();
    }
    if (d.type === "run_collected") requestAutoPush(d);
  };
  api.addEventListener("executing", onExecuting);
  api.addEventListener("execution_start", onRunStart);
  api.addEventListener("execution_success", onRunEnd);
  api.addEventListener("execution_error", onRunEnd);
  api.addEventListener("execution_interrupted", onRunEnd);
  api.addEventListener("Banzhang-DevUtils.ExecutionTime.execution_end", onExecutionEnd);
  api.addEventListener("bz.chain.event", onChainEvent);

  /* ---- 连线即开关：运行后自动推送整片（20261212 用户拍板）----
     「整片」口手接了下游 → 分段收片落盘（run_collected，晚于 execution_success，
     此时新段已进档案）后自动复用「推送整片」子图，合并节点收到含最新段的整片；
     没接线只认手动按钮，面板不加新开关。批跑等全部段收完再推一次；下游静音 /
     还接着渲染链时由 pushFilm 的 auto 模式安静跳过，不弹提示条。 */
  let autoPushTimer = 0;
  let autoPushCarryMs = 0;
  let pendingCarryPid = "";
  const recentElapsedMs = new Map();
  const countedCarryPids = new Set();
  let lastRenderElapsed = { pid: "", ms: 0, at: 0 };

  function onExecutionEnd({ detail }) {
    const pid = String(detail?.prompt_id || "");
    const ms = Number(detail?.execution_time || 0);
    if (!pid || !(ms > 0) || pushPreviews.has(pid)) return;
    recentElapsedMs.set(pid, ms);
    if (recentElapsedMs.size > 24) recentElapsedMs.delete(recentElapsedMs.keys().next().value);
    lastRenderElapsed = { pid, ms, at: Date.now() };
    if (pendingCarryPid && pendingCarryPid === pid && !countedCarryPids.has(pid)) {
      countedCarryPids.add(pid);
      autoPushCarryMs += ms;
      pendingCarryPid = "";
    }
  }
  function absorbCarryElapsed(detail) {
    const pid = String(detail?.prompt_id || lastRenderElapsed.pid || "");
    if (!pid || countedCarryPids.has(pid)) return;
    let ms = recentElapsedMs.get(pid) || 0;
    if (!(ms > 0) && lastRenderElapsed.pid === pid && (Date.now() - lastRenderElapsed.at) < 30000) {
      ms = lastRenderElapsed.ms;
    }
    if (ms > 0) {
      countedCarryPids.add(pid);
      autoPushCarryMs += ms;
      if (pendingCarryPid === pid) pendingCarryPid = "";
    } else if (detail?.prompt_id) {
      pendingCarryPid = pid;
    }
  }
  function wholePortWired() {
    const slot = (ui.node.outputs || []).find((o) => {
      const nm = (o.name || "").toLowerCase().replace(/[\s_]+/g, "");
      return nm === "整片" || nm === "wholefilm";
    });
    return !!(slot && slot.links && slot.links.length);
  }
  function tryAutoPush() {
    autoPushTimer = 0;
    if (destroyed || !wholePortWired()) return;
    if (ui.run || ui._bzRunPreparing || ui._bzDeliveryPreparing
        || submitting || switching || prompts.size) {
      autoPushTimer = setTimeout(tryAutoPush, 2000);   // 批跑未结束：等最后一段收完
      return;
    }
    const carryMs = autoPushCarryMs;
    autoPushCarryMs = 0;
    pendingCarryPid = "";
    countedCarryPids.clear();
    void ui.pushFilm?.(null, { auto: true, carryMs });
  }
  function requestAutoPush(detail) {
    if (!wholePortWired()) return;
    absorbCarryElapsed(detail);
    clearTimeout(autoPushTimer);
    autoPushTimer = setTimeout(tryAutoPush, 1200);
  }

  const inst = { schedule };
  instances.add(inst);
  hookGraph();
  /* 组的创建、改名、移动与缩放不一定触发节点/连线回调。只在几何或标题变化时重绘。
     性能优化（2026-12-21）：页面后台/节点折叠/画布拖拽缩放期跳过，并用零临时数组签名
     替代每秒全图 Array.from + JSON.stringify，大幅降低空闲 GC 抖动。 */
  const groupSnapshot = () => {
    const gs = app.graph?._groups || app.graph?.groups || [];
    const ns = app.graph?._nodes || app.graph?.nodes || [];
    let s = "G" + gs.length + ":";
    for (let i = 0; i < gs.length; i++) {
      const g = gs[i];
      if (!g) continue;
      const b = g._bounding || g.bounding;
      const p = g.pos, sz = g.size;
      s += (g.id ?? i) + "|" + (g.title || g._title || "") + "|"
        + (b ? (b[0] | 0) + "," + (b[1] | 0) + "," + (b[2] | 0) + "," + (b[3] | 0) : "")
        + "|" + (p ? (p[0] | 0) + "," + (p[1] | 0) : "")
        + "|" + (sz ? (sz[0] | 0) + "," + (sz[1] | 0) : "") + ";";
    }
    s += "N" + ns.length + ":";
    for (let i = 0; i < ns.length; i++) {
      const n = ns[i];
      if (!n) continue;
      const p = n.pos, sz = n.size;
      s += (n.id ?? i) + "|" + (p ? (p[0] | 0) + "," + (p[1] | 0) : "")
        + "|" + (sz ? (sz[0] | 0) + "," + (sz[1] | 0) : "") + ";";
    }
    return s;
  };
  let lastGroups = groupSnapshot();
  const groupTimer = setInterval(() => {
    if (destroyed || document.hidden || ui.node.flags?.collapsed
        || document.documentElement.classList.contains("bz-nav")) return;
    const now = groupSnapshot();
    if (now !== lastGroups) { lastGroups = now; schedule(); }
  }, 1000);

  const oldConfigure = ui.node.onConfigure;
  ui.node.onConfigure = function (...args) {
    if (typeof oldConfigure === "function") oldConfigure.apply(this, args);
    schedule();
    void refreshFiles();
  };

  ui.stageFlowDestroy = () => {
    destroyed = true;
    clearTimeout(pollTimer);
    pushPreviews.clear();
    clearInterval(groupTimer);
    delete ui.node.bzStageBusy;
    delete ui.node.bzOnGroupToggle;
    instances.delete(inst);
    clearTimeout(timer);
    clearTimeout(autoPushTimer);
    api.removeEventListener("executing", onExecuting);
    api.removeEventListener("execution_start", onRunStart);
    api.removeEventListener("execution_success", onRunEnd);
    api.removeEventListener("execution_error", onRunEnd);
    api.removeEventListener("execution_interrupted", onRunEnd);
    api.removeEventListener("Banzhang-DevUtils.ExecutionTime.execution_end", onExecutionEnd);
    api.removeEventListener("bz.chain.event", onChainEvent);
  };

  void refreshFiles();
}
