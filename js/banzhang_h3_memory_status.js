// 简版只保存展开偏好与宽度；运行读数不进工作流，复制节点时不复制旧结果。
import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";

const TYPE = "BanZhang_H3MemoryOptimizerSimple";
const EVENT = "bz_h3_memory_status";
const labels = { running: "采样中", done: "采样完成", error: "采样失败", oom: "显存不足", stopped: "已中断" };
const gb = mib => Number.isFinite(mib) ? (mib / 1024).toFixed(2) : "—";
const panels = new Map();
const modeRefreshers = new Map();
let idleRequest;

function idleDevice() {
    if (!idleRequest) {
        idleRequest = api.fetchApi("/system_stats").then(r => r.json()).then(s => {
            const d = s.devices?.find(x => x.type === "cuda") ?? s.devices?.[0];
            if (!d) return {};
            return { gpu: d.name.replace(/^cuda:\d+\s*/i,"").split(" : ")[0],
                total: d.vram_total / 1048576, used: (d.vram_total - d.vram_free) / 1048576 };
        }).catch(() => ({})).finally(() => { idleRequest = null; });
    }
    return idleRequest;
}

function dispatch({ detail }) {
    if (!detail?.node || !labels[detail.phase]) return;
    for (const [node, render] of panels) {
        if (!node.graph) continue;
        const root = node.graph.rootGraph ?? node.graph;
        if (detail.workflow_id && root.id && root.id !== detail.workflow_id) continue;
        if (String(node.id) === String(detail.node)) render(detail);
    }
}

function acceleration(s) {
    if (s.spark && s.sla) return "混合 · Spark " + s.spark + " 次 / SLA " + s.sla + " 次";
    if (s.spark) return "Spark 已生效 · " + s.spark + " 次";
    if (s.sla) return "SLA 已生效 · " + s.sla + " 次";
    if (!s.phase) return "等待采样";
    if (s.accel === "沿用上游") return s.accel;
    if (!s.accel || s.accel.includes("关闭")) return "未启用";
    if (s.dense) return s.dense.startsWith("沿用") ? s.dense : "完整计算 · " + s.dense;
    return s.phase === "running" ? "尚未检测到" : "未检测到加速调用";
}

// 旧图保留两个原生参数及连线。新图仅收起第二项，不改变参数顺序及类型。
function installModes(node, layout) {
    const tier = node.widgets.find(w => w.name === "显存档位");
    const accel = node.widgets.find(w => w.name === "SLA加速档位");
    const raw = tier?.options?.values;
    if (!accel || !Array.isArray(raw) || !raw.includes("显存优先")) return null;
    let all = [...raw];
    const modes = ["智能自动", "显存优先", "画质优先", "速度优先"];
    const saved = Object.fromEntries(["hidden","computeSize","computeLayoutSize","draw","mouse"]
        .map(k => [k,accel[k]]));
    function refresh(fromComboRefresh = false) {
        if (fromComboRefresh && Array.isArray(tier.options?.values) && tier.options.values.length > modes.length && tier.options.values.includes("显存优先")) {
            all = [...tier.options.values];
        }
        const simple = modes.includes(tier.value);
        tier.label = simple ? "优化模式" : "显存档位";
        tier.options.values = simple ? modes : all;
        if (simple) {
            Object.assign(accel, {hidden:true, computeSize:()=>[0,-4],
                computeLayoutSize:()=>({minHeight:0,maxHeight:0}), draw:()=>{}, mouse:()=>false});
        } else {
            Object.assign(accel, saved);
        }
        layout();
    }
    const callback = tier.callback;
    tier.callback = function () {
        const result = callback?.apply(this,arguments);
        refresh();
        return result;
    };
    const configure = node.configure;
    node.configure = function () {
        tier.options.values = all;
        const result = configure.apply(this,arguments);
        refresh();
        return result;
    };
    refresh();
    return () => refresh(true);
}

function mount(node) {
    const wrap = document.createElement("div");
    wrap.className = "bz-h3-vram";
    wrap.innerHTML = `<style>
    .bz-h3-vram { width:100%; box-sizing:border-box; color:var(--input-text,#ddd); font:12px/1.5 "Microsoft YaHei UI",sans-serif; font-variant-numeric:tabular-nums; }
    .bz-h3-vram .bz-body { padding:8px 10px 4px; background:var(--comfy-input-bg,#242424); border-radius:6px; container-type:inline-size; }
    .bz-h3-vram .bz-row {display:flex;justify-content:space-between;align-items:baseline;gap:8px;}
    .bz-h3-vram .bz-device {font-weight:600; min-width:0; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;}
    .bz-h3-vram .bz-state {flex:none;opacity:.84}
    .bz-h3-vram [data-phase="running"] .bz-state {color:var(--bz-active)}
    .bz-h3-vram .bz-body {--bz-active:light-dark(#006e64,#6ed3c1);color-scheme:dark;}
    .bz-h3-vram .bz-body:is([data-phase="oom"],[data-phase="error"]) {--bz-active:light-dark(#a92520,#ff968e);}
    .bz-h3-vram :is([data-phase="oom"],[data-phase="error"]) .bz-state {color:var(--bz-active);opacity:1;}
    .comfy-theme-light .bz-h3-vram .bz-body, body.light-theme .bz-h3-vram .bz-body {color-scheme:light;}
    .bz-h3-vram .bz-track {height:5px;margin:7px 0 5px;background:color-mix(in srgb,currentColor 13%,transparent);border-radius:3px;overflow:hidden;}
    .bz-h3-vram .bz-track div {height:100%;background:var(--bz-active);}
    .bz-h3-vram .bz-muted {opacity:.78}
    .bz-h3-vram .bz-numbers {flex-wrap:wrap;row-gap:1px;}
    .bz-h3-vram .bz-numbers span {white-space:nowrap;}
    @container (max-width:260px) {
        .bz-h3-vram .bz-numbers {display:grid;grid-template-columns:1fr max-content;}
        .bz-h3-vram .bz-numbers span {display:flex;flex-direction:column;}
        .bz-h3-vram .bz-numbers span::before {content:attr(data-name);opacity:.78;}
        .bz-h3-vram .bz-numbers span:last-child {text-align:right;opacity:1;}
        .bz-h3-vram .bz-numbers .bz-label {display:none;}
    }
    .bz-h3-vram .bz-hint {padding:5px 0;overflow-wrap:anywhere;text-wrap:pretty;}
    .bz-h3-vram button {display:flex;width:100%;align-items:center;justify-content:space-between;cursor:pointer;color:inherit;border:none;background:transparent;font:inherit;padding:5px 0;opacity:.82;}
    .bz-h3-vram button:hover,.bz-h3-vram button:focus-visible {opacity:1;text-decoration:underline;}
    .bz-h3-vram button svg {width:14px;height:14px;}
    .bz-h3-vram button[aria-expanded=true] svg {transform:rotate(180deg);}
    .bz-h3-vram .bz-lines {border-top:1px solid color-mix(in srgb,currentColor 14%,transparent);padding:5px 0;}
    .bz-h3-vram .bz-lines .bz-row {padding:2px 0;}
    .bz-h3-vram .bz-lines span:first-child {opacity:.78;flex:none}
    .bz-h3-vram .bz-lines span:last-child {overflow-wrap:anywhere;text-align:right}
    </style><div class="bz-body">
    <div class="bz-row"><span class="bz-device"></span><span class="bz-state" role="status"></span></div>
    <div class="bz-track"><div></div></div>
    <div class="bz-row bz-numbers"><span class="bz-use"><b class="bz-label" style="font-weight:inherit"></b><output></output></span><span class="bz-peak bz-muted" data-name="观测峰值" title="整卡显存的观测最高值，可能遗漏瞬时峰值"><b class="bz-label" style="font-weight:inherit">观测峰值 </b><output></output></span></div>
    <div class="bz-hint" hidden></div>
    <button type="button" aria-expanded="false">优化详情<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5"><path d="m3 6 5 5 5-5"/></svg></button>
    <div class="bz-lines" hidden></div></div>`;
    const find = selector => wrap.querySelector(selector);
    const body = find(".bz-body"), button = find("button"), lines = find(".bz-lines");
    const fields = ["运行模式", "模型常驻权重", "前馈分块", "注意力分组", "分组投影", "注意力加速"].map(name => {
        const row = document.createElement("div");
        row.className = "bz-row";
        row.append(document.createElement("span"), document.createElement("span"));
        row.firstChild.textContent = name;
        lines.append(row);
        return row.lastChild;
    });
    let received = false;
    function render(s) {
        if (s.phase) received = true;
        body.dataset.phase = s.phase || "idle";
        const device = find(".bz-device");
        device.title = s.gpu || "等待设备信息";
        device.textContent = device.title.replace(/^NVIDIA (GeForce )?/, "");
        find(".bz-state").textContent = labels[s.phase] || "等待采样";
        find(".bz-track div").style.width = (s.total ? Math.min(100, s.used / s.total * 100) : 0) + "%";
        const prefix = !s.phase ? "载入时" : s.phase === "running" ? "整卡" : "结束时";
        find(".bz-use").dataset.name = prefix;
        find(".bz-use b").textContent = prefix + " ";
        find(".bz-use output").textContent = s.total ? gb(s.used) + " / " + gb(s.total) + " GiB" : "暂无显存数据";
        find(".bz-peak output").textContent = gb(s.peak) + (s.peak != null ? " GiB" : "");
        const hint = find(".bz-hint");
        hint.textContent = ({oom:s.tier?.startsWith("6G") || s.tier === "显存优先" ? "请缩短视频或降低分辨率后重试。" : "请尝试显存优先或缩短视频。",error:"请查看采样节点的报错信息。",stopped:"采样已中断，显示中断前记录。"})[s.phase] || "";
        hint.hidden = !hint.textContent;
        const projection = s.hit || s.miss ? ((s.hit || 0) + " 次生效" + (s.miss ? " · " + s.miss + " 次回退" : "")) : "未调用";
        const values = [s.tier, s.resident == null ? null : gb(s.resident) + " GiB",
            s.chunks ? s.chunks + " 块" : "沿用原生", s.groups ? s.groups + " 组" : "未分组",
            projection + (s.reason ? "（" + s.reason + "）" : ""), acceleration(s)];
        fields.forEach((field,i) => { field.textContent = s.phase ? values[i] || "—" : "—"; });
    }
    render({});
    idleDevice().then(s => { if (!received) render(s); });
    installLayout(node, wrap, body, button, lines, render);
}

function installLayout(node, wrap, body, button, lines, render) {
    let height = 0, fixing = false;
    const width = () => Math.max(288, Number(node.properties.bzMemWidth) || node.size[0]);
    const widget = node.addDOMWidget("bz_memory_view", "bz_memory_view", wrap, {
        serialize:false, getHeight:()=>height, getMinHeight:()=>height, getMaxHeight:()=>height,
    });
    widget.computeSize = () => [node.size[0], height];
    widget.computeLayoutSize = () => ({ minHeight:height, maxHeight:height, minWidth:288 });
    function layout() {
        if (fixing || !body.offsetHeight || app.canvas?.resizing_node === node) return;
        height = body.offsetHeight;
        fixing = true;
        try { node.setSize([width(),node.computeSize()[1]]); }
        finally { fixing = false; }
        node.setDirtyCanvas?.(true,true);
    }
    function toggle(open) {
        node.properties.bzMemOpen = open;
        widget.value = open;
        button.setAttribute("aria-expanded", String(open));
        lines.hidden = !open;
        layout();
    }
    button.addEventListener("click", () => toggle(lines.hidden));
    const observer = new ResizeObserver(() => {
        if (body.offsetHeight !== height) layout();
    });
    const resize = node.onResize;
    node.onResize = function (size) {
        resize?.apply(this,arguments);
        if (fixing) return;
        if (app.canvas?.resizing_node === this) {
            this.properties.bzMemWidth = Math.max(288,Math.round(size[0]));
            size[0] = this.properties.bzMemWidth;
            if (body.offsetHeight) {
                height = body.offsetHeight;
                size[1] = this.computeSize()[1];
            }
            return;
        }
        if (Math.abs(size[0]-width()) > 1) layout();
        if (height) size[1] = this.computeSize()[1];
    };
    const configure = node.onConfigure;
    const serialize = node.onSerialize;
    node.onSerialize = function (info) {
        serialize?.apply(this,arguments);
        // 部分 LiteGraph 版本会为非序列化 DOM 控件追加空值，保证原有参数数组不变。
        if (this.widgets.at(-1) === widget && info.widgets_values?.length === this.widgets.length) {
            info.widgets_values.pop();
        }
        if (info.widgets_values_named) delete info.widgets_values_named.bz_memory_view;
    };
    node.onConfigure = function () {
        configure?.apply(this,arguments);
        this.properties.bzMemWidth ??= Math.max(288,this.size[0]);
        toggle(this.properties.bzMemOpen ?? false);
    };
    let syncModes = null;
    function connect() {
        if (!panels.size) api.addEventListener(EVENT, dispatch);
        panels.set(node,render);
        if (syncModes) modeRefreshers.set(node, syncModes);
        observer.observe(body);
    }
    const added = node.onAdded, removed = node.onRemoved;
    node.onAdded = function () { const result = added?.apply(this,arguments); connect(); return result; };
    node.onRemoved = function () {
        panels.delete(this);
        modeRefreshers.delete(this);
        if (!panels.size) api.removeEventListener(EVENT,dispatch);
        observer.disconnect();
        return removed?.apply(this,arguments);
    };
    node.properties.bzMemWidth ??= Math.max(320,node.size[0]);
    syncModes = installModes(node, layout);
    toggle(node.properties.bzMemOpen ?? false);
    if (node.graph) connect();
}

app.registerExtension({
    name:"Banzhang.H3MemoryStatus",
    beforeRegisterNodeDef(type, data) {
        if (data.name !== TYPE) return;
        const created = type.prototype.onNodeCreated;
        type.prototype.onNodeCreated = function () {
            const result = created?.apply(this,arguments);
            mount(this);
            return result;
        };
    },
    refreshComboInNodes() {
        for (const [node, sync] of modeRefreshers) {
            if (node.graph) sync();
        }
    },
});
