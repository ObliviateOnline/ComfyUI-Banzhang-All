/* 拓扑镜像渲染：所有阶段单行排列，分叉/汇合用绕行弧线，画布组 DAG 的 SVG 投影。
   状态持久化在导演台 properties，无组时回退。 */
import { detectStages } from "./bz_group_detect.js";
import { nodeList } from "./bz_group_utils.js";

const NW = 132, NH = 44, GAPX = 48, PADX = 12, TOP = 8;
const LANE_DY = 12, BEND = 10;
const SVG_NS = "http://www.w3.org/2000/svg";
const TYPE_LABELS = { IMAGE: "图像", VIDEO: "视频", AUDIO: "音频", LATENT: "潜空间",
  MODEL: "模型", CLIP: "文本", VAE: "VAE", CONDITIONING: "条件",
  MASK: "遮罩", STRING: "文本", INT: "整数", FLOAT: "数值", BOOLEAN: "开关" };
function typeLabel(type) {
  const parts = String(type || "").split(/\s*\/\s*|,/).filter(Boolean).map((t) => TYPE_LABELS[t.toUpperCase()]
    || (/^[\u3400-\u9fff\s]+$/.test(t) ? t : "数据"));
  if (!parts.length) return "";
  if (parts.length === 1) return parts[0];
  /* 复合连线类型在 48px 间距下压缩显示，完整类型留给 tooltip，避免压框截断 */
  if (parts.includes("潜空间") && parts.includes("音频")) return "潜+音";
  return parts.map((p) => p.slice(0, 2)).join("+");
}

function el(tag, attrs = {}) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  return node;
}
function readState(host) {
  const state = host.properties?.bzStageFlow || { sel: null };
  state.toggles ||= {};
  return state;
}
function migrateState(host, detected) {
  const state = readState(host);
  if (!state.postToggles) return state;
  const posts = new Set((detected.observers || []).map((s) => String(s.id)));
  const stages = new Set(detected.stages.map((s) => String(s.id)));
  // 旧记录冲突时保留当前角色实际使用的值；迁移后角色变化不再改变开关。
  for (const [id, value] of Object.entries(state.postToggles)) {
    if (posts.has(id) || (!stages.has(id) && !(id in state.toggles))) state.toggles[id] = value;
  }
  delete state.postToggles;
  writeState(host, state);
  return state;
}
function writeState(host, state) {
  if (!host.properties) host.properties = {};
  host.properties.bzStageFlow = state;
}
function isEnabled(state, id) { return state.toggles[id] !== false; }

/* B1：管道口自动标记。组模式下口 7–13 的显示 label 加「·自动」，
   提示这些口提交期按拓扑开关自动接线、无需手接；回退模式恢复原名
   （旧图的读档口本就靠手接，不能误标）。只改 .label 显示层，
   .name 与端口序号一律不动，接线与逻辑零影响。 */
const AUTO_PORT_NAMES = ["整片", "本段一采潜空间", "本段二采潜空间", "本段二采视频", "下游潜空间", "下游视频"];
function paintAutoPorts(host, mode) {
  const outs = host.outputs || [];
  AUTO_PORT_NAMES.forEach((base, k) => {
    const o = outs[7 + k];
    /* 20261118 口 7–13 已前端隐藏（csglide_cast.js pinCastPortLabels），
       隐藏的口不再钉「·自动」标签，避免把隐藏口重新显示出来。 */
    if (o && !o.hidden) o.label = mode === "group" ? base + "·自动" : base;
  });
}

/* mute 联动：off = 整组成员静音（ComfyUI 原生 mode=2，画布灰显且不进提交），
   on = 恢复被我们静音前的原 mode。原 mode 双写进 properties.bzMuteOrig，
   刷新后 render 再收敛一遍即状态同步。只动阶段组成员，导演台/组外节点不碰；
   被动重绘时不擅自动用户手动禁用的节点；用户主动点击拓扑开关将某阶段切为开
   （forceEnableId === s.id）时，强制把组内所有手动静音(2)/旁路(4)成员拉回激活态(0)。 */
function syncMute(host, detected, forceEnableId = null) {
  const { graph } = host.bzStageIO;
  const state = readState(host);
  if (!host.properties) host.properties = {};
  const orig = host.properties.bzMuteOrig || (host.properties.bzMuteOrig = {});
  const byId = {};
  nodeList(graph).forEach((n) => { byId[n.id] = n; });
  let changed = false;
  // 改组、拖出组或删除组后，清理本扩展遗留的静音，避免节点永久停在旧状态。
  const controlled = [...detected.stages, ...(detected.observers || []).filter((g) => g.controllable)];
  const muted = new Set(controlled.filter((s) => !isEnabled(state, s.id))
    .flatMap((s) => s.members.map(String)));
  for (const [id, mode] of Object.entries(orig)) {
    if (muted.has(String(id))) continue;
    const n = byId[id];
    if (n?.mode === 2) { n.mode = mode; changed = true; }
    delete orig[id];
  }
  controlled.forEach((s) => {
    const on = isEnabled(state, s.id);
    const members = (s.members || []).map((id) => ({ id, n: byId[id] })).filter((x) => x.n);
    const allMuted = on && members.length > 0 && members.every((x) => x.n.mode === 2);
    const forceRevive = on && (
      forceEnableId === "ALL"
      || (forceEnableId != null && String(s.id) === String(forceEnableId))
      || allMuted
    );
    members.forEach(({ id, n }) => {
      if (!on) {
        if (n.mode !== 2) {
          if (orig[id] == null) orig[id] = n.mode || 0;
          n.mode = 2;
          changed = true;
        }
      } else if (forceRevive) {
        // 用户亲手点开阶段开关 / 切工程还原 / 整组全静音与“开关已开”矛盾时：
        // 统一拉回激活态(0)并清空脏 orig，避免拓扑显示开启但画布整组仍是静音。
        if (n.mode === 2 || n.mode === 4) {
          n.mode = 0;
          changed = true;
        }
        if (orig[id] != null) delete orig[id];
      } else if (orig[id] != null) {
        n.mode = orig[id];
        delete orig[id];
        changed = true;
      }
    });
  });
  if (changed) {
    host.setDirtyCanvas?.(true, true);
    graph.setDirtyCanvas?.(true, true);
    graph.canvas?.setDirtyCanvas?.(true, true);
  }
}

/* 阶段 → 档案档位（泛化支持任意 N 采 s1/s2/s3/s4...）：
   - latent 阶段按自身顺序编号 s1..sK；
   - video 阶段：直接接在 latent 后的并列视频阶段（如三采与超分）共用 s(K+1)（标准三采 s3）；
     串联在另一个 video 阶段后面的视频阶段（如三采 → 四采）自动顺延 s(上游+1)（四采 s4、五采 s5）。 */
export function stageArchiveSlot(stage, stages) {
  const list = Array.isArray(stages) ? stages : [];
  const latents = list.filter((s) => s.kind === "latent");
  if (stage.kind !== "video") {
    const li = latents.findIndex((s) => s.id === stage.id);
    return "s" + Math.max(li + 1, 1);
  }
  const byId = new Map(list.map((s) => [s.id, s]));
  const baseOrd = Math.max(latents.length, 2) + 1; // 标准二采之后为 s3
  const memo = new Map();
  const videoOrd = (s, seen = new Set()) => {
    if (!s || seen.has(s.id)) return baseOrd;
    if (memo.has(s.id)) return memo.get(s.id);
    const nextSeen = new Set(seen);
    nextSeen.add(s.id);
    let ord = baseOrd;
    for (const fid of s.from || []) {
      const up = byId.get(fid);
      if (up && up.kind === "video") {
        ord = Math.max(ord, videoOrd(up, nextSeen) + 1);
      }
    }
    memo.set(s.id, ord);
    return ord;
  };
  return "s" + videoOrd(stage);
}

/* 状态灯只认两个真事实：正在执行的节点落在本组 = 运行中；
   对应档位档案在盘（后端 summary.stage_files，与读档口同口径）= 已缓存。
   不猜 ComfyUI 节点缓存 —— 前端拿不到可靠信号，猜了就是假灯。 */
function stageStatus(stage, stages, host) {
  const runId = host.bzRunningNodeId;
  if (runId != null && stage.members.some((m) => String(m) === String(runId))) return "running";
  const slot = (host.bzStageFiles || {})[stageArchiveSlot(stage, stages)];
  const has = slot && (stage.kind === "video" ? slot.film : slot.latent);
  if (has && stage.kind === "video" && stages.filter((s) => s.kind === "video").length > 1) return "shared";
  return has ? "cached" : "ready";
}
const STATUS_TEXT = { off: "已关闭 · 本次跳过", running: "运行中", cached: "已缓存 · 有档可读", shared: "三采档位共用；优先收取选中的视频阶段，不能从灯判断文件来源", ready: "待运行 · 尚无存档" };

/* 显示名直接用画布组标题，忠实于用户命名且不重名 */
function nameOf(stage) { return stage.title; }
function fromText(stage, stages) {
  if (!stage.from.length) return "流程起点";
  const names = stage.from.map((f) => {
    const up = stages.find((s) => s.id === f);
    return up ? up.title : "";
  }).filter(Boolean);
  return "来自 " + names.join("、");
}

/* 两个列区间是否重叠（共享中间列就不能走同一绕行轨道） */
function conflict(a, b) { return !(a[1] <= b[0] || b[1] <= a[0]); }
function pickLane(lanes, span) {
  for (let i = 0; i < lanes.length; i += 1) {
    if (!lanes[i].some((s) => s.source !== span.source && conflict(s, span))) return i;
  }
  return -1;
}

/* level：from 最长路径，同 level 多节点即并列分叉 */
function stageLevels(stages) {
  const lv = {}, visiting = new Set();
  const byId = new Map(stages.map((s) => [s.id, s]));
  function level(id) {
    if (lv[id] != null) return lv[id];
    if (visiting.has(id)) return 0;
    visiting.add(id);
    const parents = (byId.get(id)?.from || []).filter((f) => byId.has(f));
    lv[id] = parents.length ? Math.max(...parents.map((f) => level(f) + 1)) : 0;
    visiting.delete(id);
    return lv[id];
  }
  stages.forEach((s) => level(s.id));
  return lv;
}

/* 单行布局：同 level 节点紧凑相邻，level 累计 x；跨列边分配上/下绕行轨道，
   同一上游的分叉在出口形成 Y 型，明确并列而非串联 */
function layout(stages) {
  const lv = stageLevels(stages);
  const byLv = {};
  stages.forEach((s) => { (byLv[lv[s.id]] = byLv[lv[s.id]] || []).push(s); });
  const pos = {};
  let cursor = PADX;
  let maxRight = PADX;
  for (const L of Object.keys(byLv).sort((a, b) => a - b)) {
    const arr = byLv[L];
    arr.forEach((g, i) => { pos[g.id] = { x: cursor + i * (NW + GAPX) }; });
    maxRight = cursor + arr.length * NW + (arr.length - 1) * GAPX;
    cursor += arr.length * NW + (arr.length - 1) * GAPX + GAPX;
  }
  const xOrder = stages.slice().sort((a, b) => pos[a.id].x - pos[b.id].x);
  const xIndex = {};
  xOrder.forEach((s, i) => { xIndex[s.id] = i; });

  const lanes = { up: [], down: [] };
  const edges = [];
  stages.forEach((s) => s.from.forEach((f, k) => {
    if (xIndex[f] == null) return;
    const fi = xIndex[f], ti = xIndex[s.id];
    const base = { from: f, to: s.id, type: s.edgeTypes?.[k] || "",
      isVideo: s.kind === "video", inferred: !!s.edgeInferred?.[k] };
    if (ti === fi + 1) { edges.push({ ...base, laneY: null }); return; }
    const span = [Math.min(fi, ti), Math.max(fi, ti)];
    span.source = String(f) + ":" + base.type;
    let dir = "down", laneNo = pickLane(lanes.down, span);
    if (laneNo < 0) { dir = "up"; laneNo = pickLane(lanes.up, span); }
    if (laneNo < 0) {
      dir = lanes.down.length <= lanes.up.length ? "down" : "up";
      laneNo = lanes[dir].length; lanes[dir].push([]);
    }
    lanes[dir][laneNo].push(span);
    edges.push({ ...base, dir, lane: laneNo });
  }));

  /* 绕行轨道必须避开节点卡行：上轨贴卡顶上方、下轨贴卡底下方，
     否则水平段落在卡片矩形里被盖住（卡片后于边绘制） */
  const topPad = TOP + lanes.up.length * LANE_DY;
  const cy = topPad + NH / 2;
  edges.forEach((e) => {
    if (e.laneY === null) { e.laneY = cy; return; }
    e.laneY = e.dir === "up"
      ? topPad - 8 - LANE_DY * e.lane
      : topPad + NH + 8 + LANE_DY * e.lane;
  });
  Object.keys(pos).forEach((id) => { pos[id].y = topPad; });
  const width = maxRight + PADX;
  const height = topPad + NH + 6 + lanes.down.length * LANE_DY;
  return { pos, edges, width, height, cy };
}

function edgeD(e, pos, cy) {
  const a = pos[e.from], b = pos[e.to];
  const x1 = a.x + NW, x2 = b.x;
  /* 两端各伸进卡片 1px：卡片后绘制会盖住伸入段，视觉上线贴着卡边，不留断口 */
  if (e.laneY === null || e.laneY === cy) {
    /* 直线标签放线下方：分叉绕行只往上走，上方会压到上升曲线 */
    return { d: `M${x1 - 1},${e.laneY} L${x2 + 1},${e.laneY}`, labelY: e.laneY + 11 };
  }
  const y = e.laneY;
  return { d: `M${x1 - 1},${cy} C${x1 + BEND},${cy} ${x1 + BEND},${y} ${x1 + 2 * BEND},${y}
    L${x2 - 2 * BEND},${y} C${x2 - BEND},${y} ${x2 - BEND},${cy} ${x2 + 1},${cy}`,
    labelY: y - 5 };
}

function drawEdges(svg, stages, lay) {
  lay.edges.forEach((e) => {
    const info = edgeD(e, lay.pos, lay.cy);
    const cls = `edge ${e.isVideo ? "video" : ""}${e.inferred ? " inferred" : ""}`;
    const path = el("path", { class: cls, d: info.d });
    const tip = el("title");
    tip.textContent = e.inferred
      ? `${String(e.type || "数据")} · 无真实连线，按标题序号推断`
      : String(e.type || "");
    path.appendChild(tip);
    svg.appendChild(path);
    /* 直线边右端补简洁方向箭头，视觉流向更清晰 */
    if (e.laneY === null || e.laneY === lay.cy) {
      const tx = lay.pos[e.to].x - 1;
      const ty = lay.cy;
      svg.appendChild(el("polygon", {
        class: `earrow ${e.isVideo ? "video" : ""}${e.inferred ? " inferred" : ""}`,
        points: `${tx - 5},${ty - 3.2} ${tx},${ty} ${tx - 5},${ty + 3.2}`,
      }));
    }
    const mx = (lay.pos[e.from].x + NW + lay.pos[e.to].x) / 2;
    const t = el("text", { class: `elabel ${e.isVideo ? "video" : ""}${e.inferred ? " inferred" : ""}`, x: mx, y: info.labelY });
    t.textContent = e.inferred ? "推断" : typeLabel(e.type);
    svg.appendChild(t);
    t.setAttribute("x", mx - t.getBBox().width / 2);
  });
}

function drawNodes(svg, stages, pos, state, host, onChange) {
  const byId = {};
  nodeList(host.bzStageIO?.graph).forEach((n) => { byId[n.id] = n; });
  stages.forEach((s) => {
    const post = s.kind === "post";
    const p = pos[s.id], on = isEnabled(state, s.id);
    const manualOff = on
      ? (s.members || []).filter((id) => { const m = byId[id]?.mode; return m === 2 || m === 4; }).length
      : 0;
    const status = !on ? "off" : post ? (s.members.some((m) => String(m) === String(host.bzRunningNodeId)) ? "running" : "ready")
      : stageStatus((host.bzStageDetected?.stages || stages).find((x) => x.id === s.id) || s,
        (host.bzStageDetected?.stages || stages).filter((x) => x.kind !== "post"), host);
    const g = el("g", { class: `tnode${on ? "" : " off"}${state.sel === s.id ? " sel" : ""}` });
    const tip = el("title");
    const manualTip = manualOff > 0 ? `\n⚠ 组内有 ${manualOff} 个手动静音/旁路节点，重开关一次可全部恢复` : "";
    tip.textContent = (post ? `${s.title} · ${on ? "已开启" : STATUS_TEXT.off}\n${fromText(s, stages)}\n关闭时画布组内节点静音灰显，提交按真实接线旁路` : `${s.title} · ${STATUS_TEXT[status]}\n`
      + "点节点＝时间轴切到对应档案；右上开关＝阶段启停（关闭时整组节点在画布静音灰显、本次不跑）") + manualTip;
    g.appendChild(tip);
    g.appendChild(el("rect", { class: `node-rect ${s.kind}`, x: p.x, y: p.y, width: NW, height: NH, rx: 10 }));
    g.appendChild(el("circle", { class: `stat-dot ${status}`, cx: p.x + 12, cy: p.y + 13, r: 4 }));
    const name = el("text", { class: "tname", x: p.x + 22, y: p.y + 17 });
    name.textContent = nameOf(s);
    g.appendChild(name);
    const from = el("text", { class: "tfrom", x: p.x + 12, y: p.y + 33 });
    from.textContent = on ? fromText(s, stages) : STATUS_TEXT.off;
    g.appendChild(from);
    const swGroup = el("g", { class: "sw-hit", "data-sw": s.id, style: "cursor:pointer" });
    swGroup.appendChild(el("rect", {
      x: p.x + NW - 40, y: p.y + 3, width: 36, height: 22, rx: 9, fill: "transparent", "data-sw": s.id,
    }));
    swGroup.appendChild(el("rect", { class: `sw ${on ? "on" : ""}`, "data-sw": s.id,
      x: p.x + NW - 36, y: p.y + 7, width: 28, height: 14, rx: 7 }));
    swGroup.appendChild(el("circle", { class: `sw-knob ${on ? "on" : ""}`, "data-sw": s.id,
      cx: p.x + NW - (on ? 15 : 29), cy: p.y + 14, r: 5 }));
    g.appendChild(swGroup);
    const toggle = (ev) => {
      ev.stopPropagation?.();
      if (host.bzStageBusy?.()) { host.bzOnBlockedToggle?.(s, "busy"); return; }
      if (post) {
        if (!s.controllable) { host.bzOnBlockedToggle?.(s, "group"); return; }
      }
      const nextOn = !on;
      state.toggles[s.id] = nextOn;
      writeState(host, state); host.bzOnGroupToggle?.();
      render(host, onChange, nextOn ? s.id : null);
    };
    // 开关轨道、圆点与透明扩大热区统一收进 swGroup，鼠标微移跨元素也不会误触发卡片选择。
    swGroup.onclick = toggle;
    swGroup.onpointerdown = (ev) => ev.stopPropagation?.();
    g.onclick = (ev) => {
      ev.stopPropagation?.();
      if (ev.target?.closest?.("[data-sw]")) { toggle(ev); return; }
      if (host.bzStageBusy?.()) { host.bzOnBlockedToggle?.(s, "busy"); return; }
      if (post) return;
      const previous = state.sel;
      state.sel = s.id; writeState(host, state);
      host.bzOnSelect?.(s, previous);
      render(host, onChange);
    };
    svg.appendChild(g);
  });
}

function render(host, onChange, forceEnableId = null) {
  const { container, graph } = host.bzStageIO;
  const svgBox = container.querySelector(".topo");
  if (svgBox) svgBox.innerHTML = "";
  const detected = detectStages(graph);
  host.bzPostGroups = detected.observers || [];
  paintAutoPorts(host, detected.mode);
  if (detected.mode === "fallback" && !detected.mirror?.length) {
    container.dataset.mode = "fallback";
    host.bzStageDetected = null;
    if (onChange) onChange(null);
    return false;
  }
  container.dataset.mode = "group";
  const state = migrateState(host, detected);
  const visual = detected.mirror || detected.stages;
  host.bzStageDetected = detected.mode === "group" ? detected : null;
  const lay = layout(visual);
  let svg = svgBox;
  if (!svg) {
    svg = el("svg", { class: "topo" });
    container.querySelector(".topo-wrap").appendChild(svg);
  }
  svg.setAttribute("viewBox", `0 0 ${lay.width} ${lay.height}`);
  svg.setAttribute("width", lay.width);
  svg.setAttribute("height", lay.height);
  drawEdges(svg, visual, lay);
  // 先执行 syncMute 再画节点，确保悬浮提示里的手动禁用计数与最新画布状态一致
  syncMute(host, detected, forceEnableId);
  drawNodes(svg, visual, lay.pos, state, host, onChange);
  host.bzStageDetected = detected.mode === "group" ? detected : null;
  if (onChange) onChange(host.bzStageDetected);
  return true;
}

export function installStageFlow({ graph, container, node, onChange, onSelect, onBlockedToggle }) {
  node.bzStageIO = { graph, container };
  node.bzOnSelect = onSelect;
  node.bzOnBlockedToggle = onBlockedToggle;
  const ok = render(node, onChange);
  return { ok, repaint: (forceEnableId = null) => render(node, onChange, forceEnableId) };
}

export function enabledStages(node) {
  const detected = node.bzStageDetected;
  if (!detected) return [];
  const state = readState(node);
  return detected.stages.filter((s) => isEnabled(state, s.id));
}

export function disabledPostGroups(node) {
  if (!node) return [];
  const state = readState(node);
  return (node.bzPostGroups || []).filter((g) => !isEnabled(state, g.id));
}
