/* ============================================================
 * 画布运行对齐（20261017）
 * ------------------------------------------------------------
 * 为什么要有这一层：
 *   画 ▶ / Ctrl+Enter 走的是 ComfyUI 原生提交，交出去的是「画布 widget 此刻
 *   的字面量」。但导演台 / 文案台 / 媒体架的真实状态住在面板闭包与中央库里
 *   ——两者不同步时，后端读到的就是空提示词、空素材、空段落 id；而空 clip
 *   还会被当成「新建一段」，于是你以为在重跑第 2 段，时间轴上却多出一个新段。
 *
 *   20261023 起改用**编译式渲染**（bz_prompt_build）：按段身份把三个
 *   *_data 整块覆写成"这一段自己的数据"，而不是"打补丁修画布字面量"。
 *   「全部渲染」的 queueOnce 走的是同一份编译函数，两条提交路径从此不可能
 *   出现"一个对一个错"。
 *
 * 边界（很重要）：
 *   · 只在提交对象里含导演台时才介入，普通工作流完全不受影响
 *   · 编译失败退回旧的提交对齐；再失败就按原样提交 —— 对齐/编译失败绝不能
 *     把用户手点的运行拦下来
 *   · 不改 ComfyUI 任何文件，只是把 api.queuePrompt 换了个包装
 *
 * 不弹窗（20261026 用户定）：
 *   对齐/编译的结果只写 console，不在屏幕右下角弹 toast。画布运行是最高频的
 *   动作，每次提交弹一条「班长 · 提交对齐」纯属噪音 —— 结果对不对看画面就知道，
 *   真要排障控制台里有 [编译] / [班长] 两行。
 *
 * 补不到的部分（设计如此，不是本文件的缺陷）：
 *   逐段切换、自动续写、批量跑多段仍在「全部渲染」的循环里。这里的对齐只让
 *   单次运行等价于「全部渲染 · 只跑当前这一段」。
 * ============================================================ */
import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";
import { projectStore } from "./bz_project_store.js";
import { promptBuild, lineOf } from "./bz_prompt_build.js";
import { restoreVideoWorkflow } from "./bz_video_snapshot.js";
import { noteCompile } from "./bz_audit.js";
import { verifySingleSource } from "./bz_single_source.js";
import { applyStageScope, DEFAULT_RUN_MODE, DEFAULT_S3_MODE } from "./bz_stage_orchestrator.js";
import { applyGroupScope, applyPostGroupScope, captureExecutionGraph } from "./bz_group_orchestrator.js";
import { enabledStages, disabledPostGroups } from "./bz_stage_flow.js";
import { flushSegWrites } from "./bz_seg.js";

const CAST = "CSGlideCastCS";
const TELA_ENGINE = "BanZhang_H3TelaEngine";
const TELA_RENDER = "BanZhang_H3TelaRender";

function connectedTela(workflow, director) {
  const graph = workflow?.output || {};
  const link = director && graph[String(director.id)]?.inputs?.tela_engine;
  if (!Array.isArray(link) || link[1] !== 0) return null;
  const id = String(link[0]);
  const spec = graph[id];
  return spec?.class_type === TELA_ENGINE && spec.inputs?.enabled === true ? [id, spec] : null;
}

function removeTelaConfig(workflow) {
  const entries = Object.entries(workflow?.output || {});
  if (!entries.some(([, n]) => n?.class_type === TELA_ENGINE || n?.inputs?.tela_engine)) return;
  workflow.output = Object.fromEntries(entries.flatMap(([id, spec]) => {
    if (spec?.class_type === TELA_ENGINE) return [];
    if (spec?.class_type !== CAST || !spec.inputs?.tela_engine) return [[id, spec]];
    const { tela_engine, ...inputs } = spec.inputs;
    return [[id, { ...spec, inputs }]];
  }));
}

function telaSubmission(workflow, id, config) {
  const graph = workflow.output;
  const casts = Object.entries(graph).filter(([, spec]) => spec?.class_type === CAST);
  if (casts.length !== 1) throw new Error("Tela 三采要求当前工作流只有一个导演台");
  const [castId, cast] = casts[0];
  const { h3_data, h3_override, prompt_text, refs, first_frame, last_frame } = cast.inputs || {};
  if (typeof h3_data !== "string") {
    throw new Error("Tela 三采需要导演台的段落数据");
  }
  const wired = Object.fromEntries(Object.entries({ h3_override, prompt_text, refs, first_frame, last_frame })
    .filter(([, value]) => value != null));
  const output = {};
  const visit = (link) => {
    if (!Array.isArray(link) || link.length !== 2 || !graph[String(link[0])]) return;
    const key = String(link[0]);
    if (Object.hasOwn(output, key)) return;
    const source = graph[key];
    output[key] = source;
    Object.values(source.inputs || {}).forEach(visit);
  };
  Object.values(wired).forEach(visit);
  if (Object.hasOwn(output, castId) || Object.hasOwn(output, id)) {
    throw new Error("Tela 的输入不能依赖导演台或 Tela 自身的采样输出");
  }
  // 保留冻结段身份供任务回执读取，唯一执行目标是 Tela 节点。
  output[castId] = { class_type: CAST, inputs: { h3_data } };
  output[id] = { class_type: TELA_RENDER, inputs: {
    ...config.inputs, director: h3_data, ...wired,
  } };
  return { ...workflow, output };
}

const queueAlignKey = Symbol.for("banzhang.queueAlign.installed");

/** 画布上的导演台节点（面板状态挂在 node.h3ui.st 上，与「全部渲染」同一份）。 */
function castNodeOf() {
  const g = (typeof app !== "undefined" && app && app.graph) || null;
  const nodes = (g && (g._nodes || g.nodes)) || [];
  for (const n of nodes) {
    if (n && n.type === CAST) return n;
  }
  return null;
}

/** 这次提交里有没有导演台 —— 没有就当普通工作流，一律不碰。 */
function hasCastIn(prompt) {
  const out = (prompt && prompt.output) || {};
  for (const k of Object.keys(out)) {
    if (out[k] && out[k].class_type === CAST) return true;
  }
  return false;
}

/* 交付提交的载荷级识别（B1，20261123）：放行不能只挂在提交对象身份上 ——
   中间层克隆/重建提交对象时 WeakSet 凭据会丢，整片子图就被当普通分段提交，
   预检会拦下交付补丁（cont.frames=0 / pin=0）、编排会改它的接线。
   两条载荷通道，认出任一条即交付：
   · 提交对象自带的 bz_delivery 标记（整片推送 / 整片潜空间推送各写各的）；
   · 导演台 h3_data 里 push_film_latent=true —— 全仓只有潜空间推送补丁写它
     （csglide_cast_review.js），普通分段提交不会出现。 */
function deliveryKindOf(workflow) {
  const tag = workflow && workflow.bz_delivery;
  if (tag === "whole_film" || tag === "whole_film_latent") return tag;
  const out = (workflow && workflow.output) || {};
  for (const k of Object.keys(out)) {
    const n = out[k];
    if (!n || n.class_type !== CAST) continue;
    const raw = (n.inputs || {}).h3_data;
    if (typeof raw !== "string") continue;
    try { if (JSON.parse(raw).push_film_latent === true) return "whole_film_latent"; }
    catch (_) { /* h3_data 坏了交给预检报错，不在这里当交付放行 */ }
  }
  return "";
}

/* 提交前门禁（20261106 v2 阶段 ③）——与 csglide_preflight.py 同一套规则。
   只把「会静默错段 / 收不上片」的列为错误；媒体架 chain.name 为空是既有设计，
   不检查。普通工作流（无导演台）直接放行。 */

/* 合并节点的「哪一采」由它的画面来自哪一路 VAE 解码决定。
   与后端 banzhang_video_tools._declare_film_identity() 同一口径：只沿画面输入
   （图像/视频/帧流）向上看，绝不沿音频口爬向 VAEDecodeAudio；碰到视频 VAE 解码
   就认下来；碰到另一个视频合并节点必须停。 */
function combineDecodeRoot(out, nid) {
  const seen = new Set();
  const ins = ((out[nid] || {}).inputs) || {};
  const visualKeys = ["🖼️ 图像", "🎬 视频文件", "🎞️ 帧流", "images", "video"];
  let frontier = [];
  for (const k of visualKeys) {
    const v = ins[k];
    if (Array.isArray(v) && v.length === 2) frontier.push(String(v[0]));
  }
  if (!frontier.length) {
    frontier = Object.entries(ins)
      .filter(([k, v]) => k !== "🎵 音频" && k !== "audio" && Array.isArray(v) && v.length === 2)
      .map(([, v]) => String(v[0]));
  }
  for (let hop = 0; hop < 8 && frontier.length; hop++) {
    const nxt = [];
    for (const id of frontier) {
      if (seen.has(id)) continue;
      seen.add(id);
      const spec = out[id] || {};
      const cls = String(spec.class_type || "");
      /* 仅视频 VAE 解码（排除 VAEDecodeAudio）。 */
      if (cls.indexOf("VAEDecode") >= 0 && cls !== "VAEDecodeAudio") return id;
      if (cls === "banzhangVideoCombine") continue;
      const sin = spec.inputs || {};
      if (cls === "BanZhang_FaceFixStudio") {
        const fv = sin.frames;
        if (Array.isArray(fv) && fv.length === 2) nxt.push(String(fv[0]));
        continue;
      }
      if (cls === "BanZhang_RouteSwitch") {
        const sel = parseInt(sin.selected, 10) || 1;
        const sv = sin["input_" + sel];
        if (Array.isArray(sv) && sv.length === 2) nxt.push(String(sv[0]));
        continue;
      }
      for (const v of Object.values(sin)) {
        if (Array.isArray(v) && v.length === 2) nxt.push(String(v[0]));
      }
    }
    frontier = nxt;
  }
  return "";
}

function preflightOf(workflow) {
  const out = (workflow && workflow.output) || {};
  const entries = Object.keys(out).map(k => [k, out[k] || {}]);
  const casts = entries.filter(([, n]) => n.class_type === CAST);
  if (!casts.length) return [];
  const errors = [];
  if (casts.length > 1) errors.push("有 " + casts.length + " 个导演台 —— 只保留一个，段身份才唯一");
  const [castId, cast] = casts[0];
  const ins = cast.inputs || {};
  let h3 = {};
  try { h3 = JSON.parse(ins.h3_data || "{}"); } catch (e) { errors.push("h3_data 不是合法 JSON"); }
  const chain = h3.chain || {};
  const name = String(chain.name || "").trim();
  const clip = String(chain.clip || "").trim();
  if (!name) errors.push("导演台 #" + castId + " 的 chain.name 为空：工程名没登记");
  /* 提交编译会主动清空 clip、后端按 shot 认段（csglide_cast.py:2791-2801），
     所以 clip 空不是错误；两者都空才是真的没身份。 */
  const shot = String(chain.shot || "").trim();
  if (!clip && !shot) errors.push("导演台 #" + castId + " 的 chain.clip 与 chain.shot 都为空：无法认段");
  if (Array.isArray(ins.h3_override)) {
    const src = out[String(ins.h3_override[0])] || {};
    const up = src.inputs || {};
    const literal = ["h3_data", "value", "text", "string"]
      .some(k => typeof up[k] === "string" && up[k].trim());
    if (!literal) errors.push("导演台 #" + castId + " 的 h3_override 上游没有可读字面值，不能用旧 h3_data 顶替");
  }
  for (const [nid, n] of entries) {
    if (n.class_type !== "CSGlideDeskCS") continue;
    let other = "";
    try { other = String((JSON.parse((n.inputs || {}).desk_data || "{}").chain || {}).name || "").trim(); } catch (e) {}
    if (name && other && other !== name) {
      errors.push("文案台 #" + nid + " 的工程名「" + other + "」与导演台「" + name + "」不一致");
    }
  }
  /* 20261111 阶段 1：💾 续拍存档已并入 🎬 H3 VAE 快速解码，画布不再有存档节点。
     一采/二采各挂一个解码是正常拓扑，这里只要求「至少一个」；
     例外：组模式下仅启用纯视频阶段（三采 RelayVSR / 超分 RTX / RIFE）时，一二采
     已被 applyGroupScope 裁掉，合法无 VAE 解码，不得拦截。 */
  const decodes = entries.filter(([, n]) => n.class_type === "BanZhang_H3VAEDecodeFast");
  const hasVideoStage = entries.some(([, n]) =>
    /RelayVSR|RTX_SuperResolution|RIFE_Interpolation/i.test(String(n.class_type || "")))
    || Boolean(h3.stage_flow && Array.isArray(h3.stage_flow.stages)
      && h3.stage_flow.stages.some((g) => g && g.kind === "video" && g.enabled));
  if (!decodes.length && !hasVideoStage) {
    errors.push("画布上没有「🎬 H3 VAE 快速解码」节点 —— 续拍存档、阶段判定和分段片认片现在都由它承担，请至少接一个");
  }
  /* 声明式收片（20261111 起）：_declare_film_identity() 给每个合并节点自报
     bz_role / bz_cid / bz_stage，csglide_chain.py 按
     「segment + 本段 cid + 时间轴当前选中阶段」精确锁定一片。一采/二采/三采各接一个
     合并节点本来就是正常拓扑，bz_cid 相同也不会导致拒收 —— 旧门禁只数「接了
     画面输入的合并节点」就一律判「收片拒收」，是声明式之前只按 cid 筛的
     老假设，会把正常三采提交拦在提交前（20261108 真机）。
     现在只拦真正会冲突的情况：两个合并节点共享同一路 VAE 解码 = 同一采重复出片。
     其余唯一性交给唯一真值源（后端收片）裁决，它会带节点号给出可操作的报错。 */
  const wired = entries.filter(([, n]) => n.class_type === "banzhangVideoCombine"
    && ((n.inputs || {})["🖼️ 图像"] || (n.inputs || {})["🎬 视频文件"] || (n.inputs || {})["🎞️ 帧流"]));
  if (!wired.length) {
    errors.push("没有视频合并节点接画面输入 —— 本轮出不了分段片");
  } else {
    const roots = new Map();
    for (const [nid] of wired) {
      const root = combineDecodeRoot(out, nid);
      /* 认不出解码来源（整片口 / 衍生片）的不在这里判，交给后端声明式收片。 */
      if (!root) continue;
      if (roots.has(root)) {
        errors.push("视频合并节点 #" + roots.get(root) + " 与 #" + nid
          + " 的画面来自同一路 VAE 解码 #" + root
          + " —— 同一采重复出片，收片会拒收，只留一个");
      } else {
        roots.set(root, nid);
      }
    }
  }
  return errors;
}

/* 三份 *_data 快照（提交这一刻的字面值），交给后端 segment_bindings 真值核对。 */
function snapshotsOf(workflow) {
  const out = (workflow && workflow.output) || {};
  const pick = (type, key) => {
    for (const k of Object.keys(out)) {
      if (out[k] && out[k].class_type === type) {
        try { return JSON.parse((out[k].inputs || {})[key] || "{}"); }
        catch (_) { return {}; }
      }
    }
    return {};
  };
  const h3 = pick("CSGlideCastCS", "h3_data");
  return { desk: pick("CSGlideDeskCS", "desk_data"),
    rack: pick("CSGlideH3MediaRackCS", "rack_data"), h3,
    clip: String((h3.chain || {}).clip || "") };
}

async function probeFirstStage(output, snapshot, first, director, graph) {
  const members = new Set(first.members.map(String));
  const sources = new Map();
  const incoming = new Map();
  for (const edge of snapshot.edges) {
    if (!incoming.has(edge.to)) incoming.set(edge.to, []);
    incoming.get(edge.to).push(edge);
    if (members.has(edge.from) && members.has(edge.to) && edge.type === "LATENT"
      && snapshot.nodes[edge.to]?.class_type === "BanZhang_H3VAEDecodeFast" && edge.name === "潜空间") {
      sources.set(edge.from + ":" + edge.slot, [edge.from, edge.slot]);
    }
  }
  if (sources.size !== 1) throw new Error("无法唯一确认一采潜空间的来源");
  const [rawSource] = sources.values();
  const graphNodes = new Map((graph._nodes || graph.nodes || []).map((node) => [String(node.id), node]));
  const restoredModes = director.properties?.bzMuteOrig || {};
  // 按 ComfyUI 原生规则穿透旁路（Bypass, mode === 4）节点，兼容组内原本就旁路或组外旁路以及连续串联。
  function resolveUpstream(fromId, fromSlot) {
    let curId = String(fromId);
    let curSlot = fromSlot;
    const seen = new Set();
    while (curId && !seen.has(curId)) {
      if (output[curId]) return [curId, curSlot];
      const node = graphNodes.get(curId);
      if (!node) return [curId, curSlot];
      const effectiveMode = (members.has(curId) && restoredModes[curId] !== undefined)
        ? restoredModes[curId] : node.mode;
      if (effectiveMode !== 4) return [curId, curSlot];
      seen.add(curId);
      const outType = node.outputs?.[curSlot]?.type
        ?? snapshot.nodes[curId]?.outputs?.[curSlot]?.type ?? "*";
      const inEdges = incoming.get(curId) || [];
      let matched = null;
      if (Array.isArray(node.inputs) && node.inputs.length) {
        const edgeByName = new Map(inEdges.map((e) => [e.name, e]));
        for (const inp of node.inputs) {
          const cand = edgeByName.get(inp.name);
          if (!cand) continue;
          const inType = inp.type ?? cand.type ?? "*";
          if (inType === outType || inType === "*" || outType === "*") {
            matched = cand;
            break;
          }
        }
      }
      if (!matched) {
        matched = inEdges.find((e) => {
          const inType = e.type ?? "*";
          return inType === outType || inType === "*" || outType === "*";
        }) || null;
      }
      if (!matched) return null;
      curId = String(matched.from);
      curSlot = matched.slot;
    }
    return null;
  }
  const source = resolveUpstream(rawSource[0], rawSource[1]);
  if (!source) throw new Error("无法唯一确认一采潜空间的来源");
  const subset = Object.create(null);
  const check = [source[0], String(director.id)];
  while (check.length) {
    const id = check.pop();
    if (subset[id]) continue;
    let spec = output[id];
    if (!spec) {
      const node = graphNodes.get(id);
      // 仅还原用于核验的提交数据，画布的运行模式和节点值始终保持原状。
      if (!members.has(id) || !node || restoredModes[id] !== 0
        || node.isVirtualNode || node.isSubgraphNode?.() || node.getInnerNodes) {
        throw new Error("无法核验关闭或旁路的一采上游节点 #" + id);
      }
      const inputs = {};
      for (const [index, widget] of (node.widgets || []).entries()) {
        if (!widget.name || widget.options?.serialize === false) continue;
        const value = widget.serializeValue ? await widget.serializeValue(node, index) : widget.value;
        inputs[widget.name] = Array.isArray(value) ? { __value__: value } : value;
      }
      for (const edge of incoming.get(id) || []) {
        const resolved = resolveUpstream(edge.from, edge.slot);
        if (resolved) inputs[edge.name] = resolved;
      }
      spec = { class_type: node.comfyClass || node.type, inputs };
    }
    subset[id] = spec;
    for (const value of Object.values(spec.inputs || {})) {
      if (Array.isArray(value) && value.length === 2 && typeof value[0] === "string" && Number.isInteger(value[1])) {
        check.push(value[0]);
      }
    }
  }
  const response = await api.fetchApi("/cglide/chain/first_stage_check", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ output: subset, source }),
  });
  if (response.status === 404 || response.status === 405) {
    throw new Error("后端还未加载一采指纹核验，请重启 ComfyUI");
  }
  const result = await response.json().catch(() => ({}));
  if (!response.ok || result.error || !result.digest) {
    throw new Error(result.error || "一采输入校验未返回有效结果");
  }
  return result;
}

function install() {
  if (!api || typeof api.queuePrompt !== "function") return false;
  // 记在 API 上，模块重载或外层还有其他扩展的包装时也只装一次。
  if (api[queueAlignKey]) return true;
  const send = api.queuePrompt.bind(api);
  const orig = (number, submission, ...rest) => {
    if (submission?.workflow?.nodes && Object.values(submission.output || {}).some(
      n => n?.class_type === "banzhangVideoCombine")) {
      const workflow = JSON.parse(JSON.stringify(submission.workflow));
      restoreVideoWorkflow(workflow, submission.output);
      return send(number, { ...submission, workflow }, ...rest);
    }
    return send(number, submission, ...rest);
  };
  const tracked = async (number, submission, ...rest) => {
    const ui = hasCastIn(submission) && castNodeOf()?.h3ui;
    const name = ui?.castName?.();
    const result = await orig(number, submission, ...rest);
    const id = result?.prompt_id || result?.promptId;
    try {
      if (ui && id) {
        // 批跑由整轮循环维护结果；画布单跑入队成功后，旧批跑错误就不再是当前结果。
        if (!ui.run && !ui._bzRunPreparing && ui.castName?.() === name) ui.clearRunResult?.();
        ui.stageFlowQueued?.(String(id));
      }
    }
    catch (e) { console.warn("[H3 Studio] 任务状态显示更新失败：", e); }
    return result;
  };

  api.queuePrompt = async function (number, workflow, ...rest) {
    if (projectStore.takeDeliveryPrompt?.(workflow) || deliveryKindOf(workflow)) {
      if (projectStore.isGloballyRendering() || castNodeOf()?.h3ui?._bzRunPreparing) {
        throw new Error("全部分段运行中，请结束后再推送整片");
      }
      return orig(number, workflow, ...rest);  // 只跳过这一份整片子图，其他提交仍正常编译。
    }
    if (hasCastIn(workflow) && castNodeOf()?.h3ui?._bzDeliveryPreparing) {
      throw new Error("正在准备整片推送或导出，请稍后再提交当前段");
    }
    const batchPrompt = projectStore.takeBatchPrompt(workflow);
    const filmSecond = batchPrompt ? workflow.bz_film_second : null;
    if (filmSecond) delete workflow.bz_film_second;
    const preparing = hasCastIn(workflow) && !!castNodeOf()?.h3ui?._bzRunPreparing;
    if ((preparing || projectStore.isGloballyRendering()) && !batchPrompt && hasCastIn(workflow)) {
      throw new Error("导演台正在运行全部分段，请等本轮结束后再提交当前段");
    }
    const stageSwitch = hasCastIn(workflow) && castNodeOf()?.h3ui?.stageFlowStagePromise;
    if (stageSwitch && !(await stageSwitch)) throw new Error("阶段切换未完成，请检查后重新运行");
    /* 「🧬 推送整片潜空间」自己把 h3_data 打好补丁（push_film_latent=true）才提交，
       这里再 apply 一次会把整块 h3_data 换成 seg.state（bz_prompt_build.js:899）
       —— 补丁就没了。实测两次后端都报"整片潜空间口：开关关着"都是这一步盖的。
       整片子图的单次放行已在入口按提交对象处理，不再使用全局跳过开关。 */
    // 局部执行保留用户指定的输出目标；在可识别的导演台组中共用媒体改接。
    const explicit = rest[0]
      && (rest[0].partialExecutionTargets || rest[0].queueNodeIds) || null;
    const isExplicit = !!(explicit && (!Array.isArray(explicit) || explicit.length));
    const director = hasCastIn(workflow) && castNodeOf();
    const tela = !isExplicit ? connectedTela(workflow, director) : null;
    if (!tela) removeTelaConfig(workflow);
    if (tela && filmSecond) throw new Error("Tela 暂不支持整片二采或修脸批跑，请关闭 Tela 后再运行");
    const detection = director?.bzStageDetected;
    const planGroup = detection?.mode === "group";
    const planExplicit = planGroup && Array.isArray(explicit) && explicit.length > 0;
    const graphSnapshot = planGroup ? captureExecutionGraph(app.graph, detection) : null;
    if (filmSecond && !planGroup) throw new Error("整片二采需要导演台的二采阶段组");
    const groupEnabled = !planGroup ? [] : filmSecond
      ? (workflow.bz_stage_override || []).map(String) : enabledStages(director).map((stage) => stage.id);
    const groupDisabledPosts = !planGroup ? [] : filmSecond
      ? (detection.observers || []).map((group) => group.id)
      : disabledPostGroups(director).map((group) => group.id);
    if (isExplicit) {
      console.log("[班长·局部执行] 目标=" + (Array.isArray(explicit) ? explicit.join(",") : "?")
        + (planExplicit ? "：保留显式目标，按拓扑改接媒体输入" : "：按画布直接提交"));
    }
    if (!tela && (!isExplicit || planExplicit) && detection?.errors?.length) {
      throw new Error("阶段拓扑有错误：" + detection.errors.join("；"));
    }
    if (!tela && planGroup && !groupEnabled.length) {
      throw new Error("请至少启用一个阶段后再运行");
    }
    if (!tela && planGroup && !isExplicit && workflow?.output) {
      const enabledSet = new Set(groupEnabled.map(String));
      const deadStages = (detection.stages || []).filter((s) =>
        enabledSet.has(String(s.id))
        && Array.isArray(s.members) && s.members.length > 0
        && !s.members.some((id) => workflow.output[String(id)])
      );
      if (deadStages.length) {
        const names = deadStages.map((s) => `「${s.title || s.id}」`).join("、");
        throw new Error(`阶段 ${names} 在拓扑图已开启，但画布上该组节点仍处于静音/禁用状态 —— 请在拓扑图上重开关一次该阶段（或按 Ctrl+M 取消静音）后再运行`);
      }
    }
    try {
      /* 「全部渲染」的循环里已经 flush + applyToPrompt 过了，它提交的每一段
         都会经过这里 —— 再做一遍纯属重复劳动，直接放行。 */
      if (!batchPrompt && hasCastIn(workflow)) {
        const node = castNodeOf();
        const st = node && node.h3ui && node.h3ui.st;
        if (st) {
          const chain = st.chain || {};
          /* clip 只用于前端内部定位段记忆（媒体架 segs / 文案台 segs）。
             它不再写进 h3_data，后端按 chain.shot（分段 uid）认段，
             所以这里不需要、也不该再做「这个 clip 在不在档案里」的校验。 */
          const proj = node && node.properties && node.properties.gcast_project;
          const shots = (proj && Array.isArray(proj.shots)) ? proj.shots : [];
          const curShot = (proj && proj.idx >= 0 && proj.idx < shots.length) ? shots[proj.idx] : null;
          const clip = (curShot && curShot.clip) ? String(curShot.clip) : String(chain.clip || "");
          const projName = String((proj && proj.name) || chain.name || "");
          /* 提交前核对媒体架段身份：同一段临时键升级自动认领，真停在别段则明确告警。 */
          try {
            const rn = projectStore.nodesOf(node).rack;
            const mst = rn && rn.gmr && rn.gmr.st;
            if (mst && !mst.shared && mst.cur && clip && String(mst.cur) !== clip) {
              const sid = curShot && curShot.id ? String(curShot.id) : "";
              if (sid && (String(mst.cur) === sid || String(mst.cur) === "__new__" + sid)) {
                rn.gmr.claimSegRack?.(mst.cur, clip);
              } else {
                console.warn("[联动] 媒体架当前停在别的段 (" + mst.cur + ")，与本次提交段 (" + clip + ") 不一致");
                node.h3ui.lanesFlash?.("媒体架停在别的段（" + mst.cur + "），本次仍按当前段记忆提交；请点一下时间轴当前段同步媒体架");
              }
            }
          } catch (_) {}
          /* 与批跑 queueOnce 同口径：提交前先将导演台当前面板状态收口进段快照。 */
          try { if (typeof node.h3ui.stash === "function") node.h3ui.stash(); } catch (_) {}
          /* 等三节点在途落库，保证提交那一刻前端缓存 = 后端 */
          await projectStore.flushWrites(projName);
          await flushSegWrites(projName, clip);
          /* 窗口 1 修复（20261111）：编译前把驱动音频重切收口。「取消接续」的重切
             是 600ms 防抖、不等它 —— 紧接着点运行会拿旧切片出片（声画错位）。flush
             立即触发待发防抖、等在途完成，循环到空闲；它还会把末段缩短后的真实帧数
             写回面板（syncShrinkFrames），所以必须排在编译**之前**，编译才能读到新
             帧数。flush 永不抛（失败已在内部给过可见提示），不会拦下用户手点的运行。
             「全部渲染」批跑绕过本包装，由 csglide_cast_run.js 在批跑开头收口一次。 */
          try {
            if (typeof node.h3ui.flushDriverReslice === "function") {
              await node.h3ui.flushDriverReslice();
            }
          } catch (e) {
            console.warn("[班长] 渲染前驱动音频收口失败，已按原样提交：", e);
          }
          let msg = "";
          try {
            /* 单段画布运行与批量运行同口径：编译前先 primeDesk 确保文案台落库/兜底就绪，并透传给 apply */
            const primed = (typeof promptBuild.primeDesk === "function")
              ? await promptBuild.primeDesk(node, clip)
              : null;
            /* 编译：三个 *_data 整块换成本段数据（与「全部渲染」同一份函数） */
            const built = promptBuild.apply(workflow, node, clip, primed);
            console.log("[编译] " + lineOf(built.receipt));
            noteCompile(built.receipt, node.h3ui);
            msg = "画布运行已编译到段 " + (clip || "(未登记)")
              + "（" + built.receipt.patched.join("/") + "）";
          } catch (e) {
            /* 多段工程（shots.length > 1）禁止在编译失败时静默降级提交：
               此时媒体架/文案台可能停留在别段，强行放行会把错图/错词送进当前段。
               单段或未建工程的新手裸跑保持原兜底，不拦截出图。 */
            if (shots.length > 1) {
              const reason = (e && e.message) ? String(e.message) : String(e || "段数据未就绪");
              const tip = "多段工程提交前编译失败，已拦截以防串段/串素材：" + reason
                + "。请先在时间轴重新点一下当前段同步媒体架与文案台，再点运行。";
              console.error("[班长] " + tip, e);
              try { node.h3ui.lanesFlash?.(tip); } catch (_) {}
              const blockErr = new Error(tip);
              blockErr._bzCompileBlock = true;
              throw blockErr;
            }
            console.warn("[班长] 单段画布运行编译失败，退回提交对齐：", e);
            const touched = projectStore.applyToPrompt(workflow, node, clip);
            if (touched.length) {
              msg = "画布运行已退回对齐到段 " + (clip || "(未指定)")
                + "（" + touched.join("/") + "）";
            }
          }
          if (msg) console.log("[班长] " + msg);
        }
      }
    } catch (e) {
      if (e && e._bzCompileBlock) throw e;
      console.warn("[班长] 提交前对齐失败，已按原样提交：", e);
    }
    if (tela) {
      const [id, config] = tela;
      if (!config.inputs?.model || config.inputs.model === "关闭") {
        throw new Error("请在 Tela 三采引擎节点选择一采模型");
      }
      const submission = telaSubmission(workflow, id, config);
      rest[0] = { ...(rest[0] || {}), partialExecutionTargets: [id] };
      return tracked(number, submission, ...rest);
    }
    /* 阶段编排（20261117 方案甲 P2c/P3）——
       刻意放在 isGloballyRendering 放行**之前**：单跑与「全部渲染」批跑的每一段
       都经过这里，两条路径同一口径。按运行模式下拉（ui.runMode）+ 时间轴当前阶段
       （ui.stage）+ 三采方式钮（ui.s3Mode）裁出本次要跑的出片口集合，写进
       partialExecutionTargets（原始 api 读的就是这个键，不是上层 app 服务的
       queueNodeIds）；跨采活线在上游出范围时改接导演台读档口（潜空间 9/10、
       视频口超分 11=本段二采视频）。默认「全程」+ 单条三采子图返回 null = 不裁不改，
       与旧行为完全一致。编排失败绝不拦用户手点的运行，退回全程提交。 */
    try {
      if ((!isExplicit || planExplicit) && hasCastIn(workflow)) {
        const cnode = castNodeOf();
        const cui = cnode && cnode.h3ui;
        /* 组模式：导演台已从画布组解析出阶段 DAG，走不依赖类名的新编排 */
        const groupDetected = detection;
        let unifiedPosts = false;
        if (groupDetected && groupDetected.mode === "group") {
          const stageOverride = Array.isArray(workflow.bz_stage_override) && workflow.bz_stage_override.length
            ? workflow.bz_stage_override.map((id) => groupDetected.stages.find((stage) => String(stage.id) === String(id))?.id ?? id)
            : null;
          if (stageOverride) delete workflow.bz_stage_override;
          const enabled = stageOverride || groupEnabled;
          const disabledPosts = groupDisabledPosts;
          /* 低显存分阶子单：同步覆写提交副本中导演台 h3_data.stage_flow，
             让后端 stage_bus 与提交前 preflight 只看到本次子单启用的阶段。 */
          if (stageOverride && workflow.output && workflow.output[String(cnode.id)]) {
            try {
              const de = workflow.output[String(cnode.id)];
              const h3d = JSON.parse((de.inputs && de.inputs.h3_data) || "{}");
              const onSet = new Set(enabled);
              const allSt = groupDetected.stages || [];
              const onVideos = allSt.filter((s) => s.kind === "video" && onSet.has(s.id));
              const selId = cnode.properties?.bzStageFlow?.sel;
              const arc = onVideos.find((s) => s.id === selId) || onVideos[onVideos.length - 1];
              h3d.stage_flow = {
                stages: allSt.map((s) => ({
                  kind: s.kind,
                  enabled: onSet.has(s.id),
                  members: s.members || [],
                  archive: !!arc && s.id === arc.id,
                })),
              };
              de.inputs.h3_data = JSON.stringify(h3d);
            } catch (_) { /* 兜底沿用原 stage_flow */ }
          }
          /* 快照必须在提交这一刻抓：识别之后选路器档位/端口名还可能变。
             画布图不被提交裁剪改动，静音节点仍在画布上，正好是静音前完整接线。 */
          const snapshot = graphSnapshot;
          const first = groupDetected.stages.find((stage) => stage.kind === "latent" && stage.order === 1);
          const second = groupDetected.stages.find((stage) => stage.kind === "latent" && stage.order === 2);
          const requested = planExplicit ? explicit.map(String) : null;
          const firstMembers = new Set((first?.members || []).map(String));
          const secondMembers = new Set((second?.members || []).map(String));
          if (filmSecond && (!first || !second || enabled.length !== 1 || enabled[0] !== second.id)) {
            throw new Error("整片二采的阶段拓扑已变化，请重新开始");
          }
          const reusesFirst = (!batchPrompt || filmSecond) && first && second && enabled.includes(second.id)
            && (!requested || !requested.some((id) => firstMembers.has(id)) && requested.some((id) => secondMembers.has(id)));
          let firstTake = null;
          let reusedFaceMembers = [];
          let reusedFaces = [];
          const faceGroups = [...groupDetected.stages, ...(groupDetected.observers || [])]
            .filter((group) => (enabled.includes(group.id) || !groupDetected.stages.includes(group) && !disabledPosts.includes(group.id))
              && group.members.some((id) => snapshot.nodes[String(id)]?.class_type === "BanZhang_FaceFixStudio"
                && snapshot.edges.some((edge) => edge.from === String(id) && edge.type === "LATENT")));
          const faceGroup = faceGroups.length === 1 ? faceGroups[0] : null;
          const cast = workflow.output[String(cnode.id)];
          const data = JSON.parse(cast.inputs.h3_data || "{}");
          delete data.resume_first_take;
          delete data.resume_face_batch;
          delete data.first_input_digest;
          const faceSpecs = (faceGroup?.members || []).map(String)
            .filter((id) => workflow.output[id]?.class_type === "BanZhang_FaceFixStudio");
          if (faceSpecs.length === 1) {
            const stack = [faceSpecs[0]];
            const settings = new Map();
            while (stack.length) {
              const id = stack.pop();
              const spec = workflow.output[id];
              if (!spec || settings.has(id) || id === String(cnode.id)) continue;
              const inputs = Object.entries(spec.inputs || {})
                .filter(([name]) => id !== faceSpecs[0] || !["frames", "av_latent"].includes(name))
                .sort(([a], [b]) => a.localeCompare(b));
              settings.set(id, [spec.class_type, inputs]);
              for (const [, value] of inputs) {
                if (Array.isArray(value) && value.length === 2 && Number.isInteger(value[1])) stack.push(String(value[0]));
              }
            }
            const encoded = new TextEncoder().encode(JSON.stringify([...settings.entries()].sort(([a], [b]) => a.localeCompare(b))));
            const sha = await crypto.subtle.digest("SHA-256", encoded);
            data.facefix_settings = Array.from(new Uint8Array(sha), (byte) => byte.toString(16).padStart(2, "0")).join("");
          }
          if (reusesFirst || first && enabled.includes(first.id)) {
            const firstEnabled = enabled.includes(first.id);
            let probe;
            try {
              probe = await probeFirstStage(workflow.output, snapshot, first, cnode, app.graph);
              data.first_input_digest = probe.digest;
            } catch (error) {
              if (!firstEnabled && reusesFirst) throw new Error(error.message + "，请启用一采后重新运行");
              console.warn("[班长·一采核验] 未取得可复用凭据，本次执行一采：" + error.message);
            }
            if (reusesFirst && probe?.take) {
              firstTake = probe.take;
              data.resume_first_take = firstTake;
              const faceIds = (faceGroup?.members || []).map(String);
              if (filmSecond) {
                const faceSources = snapshot.edges.filter((edge) => edge.type === "LATENT"
                  && snapshot.nodes[edge.from]?.class_type === "BanZhang_FaceFixStudio");
                reusedFaces = [...new Set(faceSources.map((edge) => edge.from))];
                reusedFaceMembers = reusedFaces;
                if (filmSecond.id) {
                  if (filmSecond.take !== firstTake || !probe.facefix_batches?.[filmSecond.id]) {
                    throw new Error("当前段选中的一采版本与整片修脸批次不一致，或修脸档缺失");
                  }
                  data.resume_face_batch = filmSecond.id;
                }
              } else if (faceIds.length && !requested?.some((id) => faceIds.includes(id))) {
                const batches = Object.entries(probe.facefix_batches || {})
                  .filter(([, record]) => data.facefix_settings && record?.settings === data.facefix_settings);
                const last = batches.sort((a, b) => b[1].at - a[1].at)[0]?.[0];
                if (last && /^[a-f0-9-]{36}$/.test(last)) {
                  data.resume_face_batch = last;
                  reusedFaceMembers = faceIds;
                  reusedFaces = faceIds.filter((id) => snapshot.nodes[id]?.class_type === "BanZhang_FaceFixStudio");
                }
              }
            } else if (reusesFirst && probe) {
              const changed = (probe.changed || []).slice(0, 5).map((id) => "#"
                + id + " " + (snapshot.nodes[id]?.class_type || "已移除节点"));
              const reason = probe.reason + (changed.length ? "（" + changed.join("、") + "）" : "");
              if (!firstEnabled) throw new Error(reason + "，请启用一采后重新运行");
              console.log("[班长·一采核验] " + reason + "，本次执行一采");
            }
          }
          if (workflow.bz_facefix_batch) {
            if (faceSpecs.length !== 1) throw new Error("整片修脸归档需要唯一启用的修脸台");
            data.facefix_batch = workflow.bz_facefix_batch;
            data.facefix_auto_confirm = true;
            delete workflow.bz_facefix_batch;
          } else if (faceSpecs.length === 1 && !reusedFaces.length && !batchPrompt && (firstTake || first && enabled.includes(first.id))) {
            data.facefix_batch = crypto.randomUUID();
          }
          if (Array.isArray(data.stage_flow?.stages)) {
            const reused = new Set([...(firstTake ? firstMembers : []), ...reusedFaceMembers]);
            data.stage_flow.stages = data.stage_flow.stages.map((stage) => {
              const group = graphSnapshot.stages.find((candidate) =>
                stage.members?.some((id) => candidate.members.map(String).includes(String(id))));
              if (!group) return stage;
              const active = enabled.includes(group.id) && !stage.members.every((id) => reused.has(String(id)));
              return { ...stage, enabled: active, archive: active && stage.archive };
            });
          }
          cast.inputs.h3_data = JSON.stringify(data);
          const gscoped = applyGroupScope(workflow.output, groupDetected, enabled, cnode.id,
            { snapshot, disabledPostIds: disabledPosts, targets: requested || undefined, firstTake, reusedFaces, reusedFaceMembers, segmentRoute: true });
          unifiedPosts = true;
          workflow.output = gscoped.output;
          if (gscoped.partialExecutionTargets) {
            rest[0] = { ...(rest[0] || {}),
              partialExecutionTargets: gscoped.partialExecutionTargets };
          }
          console.log("[班长·组编排]" + (stageOverride ? "（低显存分阶子单）" : "") + " 启用=" + enabled.join("/")
            + (disabledPosts.length ? " 关后处理=" + disabledPosts.join("/") : "")
            + (gscoped.partialExecutionTargets
              ? " 出片口=" + gscoped.partialExecutionTargets.join(",") : " (整图)")
            + (gscoped.rewired.length
              ? " 改接线=" + gscoped.rewired.map((r) => r.live
                  ? "#" + r.node + "←#" + r.to[0] + "口" + r.to[1] + "(活源)"
                  : "#" + r.node + "←读档口" + r.port).join(",")
              : ""));
        } else {
        /* 无组旧图走旧阶段编排：范围来自 ui.runMode / ui.stage / ui.s3Mode。
           遥控节点已于 20261118 注销，运行范围统一由导演台拓扑区表达；
           有组时上面组分支已接管，这里只服务没有画布组的旧工作流。 */
        const mode = (cui && cui.runMode) || DEFAULT_RUN_MODE;
        const stage = (cui && cui.stage) || "s1";
        const s3Mode = (cui && cui.s3Mode) || DEFAULT_S3_MODE;
        const scoped = applyStageScope(workflow.output, mode, stage, s3Mode);
        if (scoped.s3Fallback) {
          console.warn("[班长·阶段编排] 三采方式钮选「" + s3Mode
            + "」但画布上没有对应子图 —— 已按画布实际接的那条三采子图跑（不拦运行）。");
        }
        if (scoped.partialExecutionTargets || (scoped.rewired && scoped.rewired.length)) {
          workflow.output = scoped.output;
          if (scoped.partialExecutionTargets) {
            rest[0] = { ...(rest[0] || {}), partialExecutionTargets: scoped.partialExecutionTargets };
          }
          console.log("[班长·阶段编排] 模式=" + mode + " 当前阶段=" + stage
            + " 三采方式=" + scoped.s3Mode
            + " 跑=" + scoped.targets.join("/")
            + " 出片口=" + (scoped.selected.length ? scoped.selected.join(",") : "(整图)")
            + (scoped.rewired.length
              ? " 改接线=" + scoped.rewired.map((r) => "#" + r.node + "←" + (r.port === "live" ? "二采实时口" : "读档口" + r.port)).join(",")
              : ""));
        }
        }
        /* 组模式已把后处理组并进同一份规划（disabledPostIds），不再跑第二遍；
           无组回退仍走旧后处理旁路，旧工作流零破坏。 */
        if (!unifiedPosts) {
          const disabled = disabledPostGroups(cnode);
          if (disabled.length) {
            const scoped = applyPostGroupScope(workflow.output, cnode.bzPostGroups,
              disabled.map((g) => g.id), rest[0]?.partialExecutionTargets || null);
            workflow.output = scoped.output;
            rest[0] = { ...(rest[0] || {}), partialExecutionTargets: scoped.partialExecutionTargets };
          }
        }
      }
    } catch (e) {
      if (castNodeOf()?.bzStageDetected?.mode === "group" || disabledPostGroups(castNodeOf()).length) {
        throw new Error("阶段编排失败，已停止提交：" + (e?.message || e));
      }
      console.warn("[班长] 阶段编排失败，已按全程提交：", e);
    }
    if (batchPrompt) return tracked(number, workflow, ...rest);
    /* 提交前门禁：编译之后再查（此时三个 *_data 已是本段数据）。
       刻意放在对齐 catch 之外 —— 否则会被「对齐失败不拦用户」的兜底吞掉。 */
    const problems = isExplicit ? [] : preflightOf(workflow);
    if (problems.length && !(typeof window !== "undefined" && window.__bzSkipPreflight)) {
      console.error("[班长] 提交前校验未通过：", problems);
      throw new Error("提交前校验未通过：\n· " + problems.join("\n· ")
        + "\n（应急跳过：控制台执行 window.__bzSkipPreflight = true）");
    }
    /* 三节点单一真源守卫（开关 window.__bzSingleSource，默认关）。 */
    const snap = snapshotsOf(workflow);
    const single = isExplicit ? null : await verifySingleSource(
      String((snap.h3.chain || {}).name || ""), snap.clip, snap);
    if (single && single.ok === false && single.errors && single.errors.length) {
      console.error("[班长] 三节点状态漂移：", single.errors);
      throw new Error("三节点状态与 segment_bindings 不一致：\n· "
        + single.errors.join("\n· ")
        + "\n（应急跳过：控制台执行 window.__bzSingleSource = false）");
    }
    /* 提交失败的兜底：浏览器对 fetch 失败只给一句 "TypeError: Failed to fetch"，
       而这几乎总是「后端不可达」（进程崩溃 / OOM 退出 / 正在重启），不是脚本 bug。
       原始错误冒出去时会被算在本文件头上（因为 queuePrompt 是本文件包装的），
       所以这里换成一句能照着查的话再抛。 */
    try {
      return await tracked(number, workflow, ...rest);
    } catch (e) {
      if (e instanceof TypeError && /failed to fetch/i.test(String(e.message || ""))) {
        console.error("[班长] 提交失败：连不上 ComfyUI 后端（进程可能已崩溃/OOM 退出或正在重启）。"
                      + "请查看启动黑窗口的最后几行。");
        throw new Error("连不上 ComfyUI 后端（不是脚本问题）：请检查启动黑窗口是否已退出或报错。");
      }
      throw e;
    }
  };

  api[queueAlignKey] = true;
  console.log("[班长] 画布运行对齐已安装");
  return true;
}

/* api 与本模块的加载顺序不保证：装不上就退避重试，而不是一次失败就永久失效
   （首版就是因为顶层只试一次、又静默跳过，才看着像"补丁没生效"）。
   一直装不上只报错一次，绝不拖慢或阻断任何提交。 */
function ensurePatch(tries) {
  if (install()) return;
  if (tries > 0) { setTimeout(() => ensurePatch(tries - 1), 300); return; }
  console.error("[班长] 画布运行对齐未能安装：api.queuePrompt 一直不可用");
}

ensurePatch(20);
