// ═══════════════════════════════════════════════
// 🔀 互斥分路器 (BanZhang_RouteSplit) 前端
// 互斥选路器的反向节点：左侧 1 个输入，右侧动态输出 2..8 路
// 面板 = 路数 stepper + 数字圆钮行（点哪颗选哪路输出，其余路跳过执行）
// 双击右侧输出端口 label 可自定义名称
// ═══════════════════════════════════════════════

const { app } = window.comfyAPI.app;

const MAX_ROUTES = 8;
const MIN_ROUTES = 2;
const DEFAULT_WIDTH = 220;
const DEFAULT_LABELS = ["输出1", "输出2", "输出3", "输出4", "输出5", "输出6", "输出7", "输出8"];

// ── 样式注入 ──────────────────────────────────
(function injectCss() {
    const ID = "banzhang-route-split-css";
    if (document.getElementById(ID)) return;
    const s = document.createElement("style");
    s.id = ID;
    s.textContent = `
.bzrsp-wrap{width:100%;padding:6px 6px 4px;box-sizing:border-box;
  font-family:'Segoe UI','PingFang SC','Microsoft YaHei',sans-serif}
.bzrsp-stepper{display:flex;align-items:center;justify-content:space-between;
  padding:2px 4px;font-size:11px;color:#8a8f99}
.bzrsp-stepper .bzrsp-num{color:#e8e8e8;font-weight:600;font-size:13px;min-width:18px;text-align:center}
.bzrsp-stepper button{width:18px;height:18px;border-radius:4px;border:1px solid #3a3d45;
  background:transparent;color:#8a8f99;font-size:13px;line-height:1;cursor:pointer;padding:0}
.bzrsp-stepper button:hover{border-color:#0A84FF;color:#0A84FF}
.bzrsp-stepper button:disabled{opacity:.35;cursor:not-allowed}
.bzrsp-dots{display:flex;gap:6px;padding:8px 4px 2px;flex-wrap:wrap}
.bzrsp-dot{width:24px;height:24px;border-radius:50%;border:1px solid #3a3d45;background:transparent;
  color:#8a8f99;font-size:11px;line-height:1;cursor:pointer;padding:0;
  transition:background .12s,border-color .12s,color .12s}
.bzrsp-dot:hover{border-color:#0A84FF;color:#0A84FF}
.bzrsp-dot.active{background:#0A84FF;border-color:#0A84FF;color:#fff}
.bzrsp-rename{position:fixed;font-size:12px;background:#22242a;color:#e8e8e8;
  border:1px solid #0A84FF;border-radius:3px;padding:1px 5px;outline:none;
  text-align:right;font-family:inherit;z-index:10000}
`;
    document.head.appendChild(s);
})();

function getW(node, name) {
    return node.widgets?.find((w) => w.name === name);
}

// ── 状态持久化（properties 优先）─────────────────
function getLabels(node) {
    let labels = null;
    if (node.properties && Array.isArray(node.properties.bzrsp_labels)) {
        labels = node.properties.bzrsp_labels.slice(0, MAX_ROUTES);
    }
    if (!labels || labels.length < MIN_ROUTES) labels = DEFAULT_LABELS.slice();
    while (labels.length < MAX_ROUTES) {
        labels.push(DEFAULT_LABELS[labels.length] || `输出${labels.length + 1}`);
    }
    return labels;
}

function saveLabels(node) {
    if (!node.properties) node.properties = {};
    node.properties.bzrsp_labels = node._bzrspLabels.slice(0, MAX_ROUTES);
}

function saveState(node) {
    if (!node.properties) node.properties = {};
    const cw = getW(node, "count");
    const sw = getW(node, "selected");
    if (cw) node.properties.bzrsp_count = cw.value;
    if (sw) node.properties.bzrsp_selected = sw.value;
}

function restoreState(node) {
    const cw = getW(node, "count");
    const sw = getW(node, "selected");
    if (node.properties) {
        if (typeof node.properties.bzrsp_count === "number" && cw) {
            cw.value = Math.max(MIN_ROUTES, Math.min(MAX_ROUTES, Math.round(node.properties.bzrsp_count)));
        }
        if (typeof node.properties.bzrsp_selected === "number" && sw) {
            const c = cw?.value ?? 3;
            sw.value = Math.max(1, Math.min(c, Math.round(node.properties.bzrsp_selected)));
        }
    }
}

// ── 面板高度推导（单行 72px，圆钮换行时 102px）────
function calcPanelHeight(node) {
    const count = Math.max(MIN_ROUTES, Math.min(MAX_ROUTES, getW(node, "count")?.value ?? 3));
    const w = Math.max(DEFAULT_WIDTH, node.size?.[0] || DEFAULT_WIDTH);
    // 可用宽度 = 节点宽 - DOM 边距(20) - wrap 左右 padding(12) - dots 左右 padding(8)
    const innerW = Math.max(80, w - 40);
    const perRow = Math.max(1, Math.floor((innerW + 6) / 30));
    const rows = Math.ceil(count / perRow);
    return rows > 1 ? 72 + (rows - 1) * 30 : 72;
}

// ── 端口 label 钉名 ────────────────────────────
function syncSlotLabels(node) {
    if (node.inputs) {
        node.inputs.forEach((slot) => {
            if (slot.name === "input") {
                slot.label = "输入";
            }
        });
    }
    if (node.outputs) {
        node.outputs.forEach((slot, idx) => {
            if (idx >= 0 && node._bzrspLabels[idx]) {
                slot.label = node._bzrspLabels[idx];
            }
        });
    }
    // 圆钮的 hover 提示跟着输出端口名走，改名后一致
    syncDots(node);
}

// ── 取每个输出端口行的真实 y（节点本地坐标）────
function getOutputSlotY(node, i) {
    if (typeof node.getConnectionPos === "function") {
        const pos = node.getConnectionPos(false, i);
        if (Array.isArray(pos) && Number.isFinite(pos[1])) {
            return pos[1] - node.pos[1];
        }
    }
    const slot = node.outputs?.[i];
    if (slot && Array.isArray(slot.pos) && slot.pos[1] > 0) return slot.pos[1];
    // fallback：标题高 + 行高推算
    const th = LiteGraph.NODE_TITLE_HEIGHT || 30;
    const sh = LiteGraph.NODE_SLOT_HEIGHT || 20;
    return th + i * sh + sh / 2;
}

// ── 动态输出端口增减 ───────────────────────────
function syncOutputs(node) {
    const count = Math.max(MIN_ROUTES, Math.min(MAX_ROUTES, getW(node, "count")?.value ?? 3));
    if (!node.outputs) node.outputs = [];
    const cur = node.outputs.length;
    if (count === cur) {
        syncSlotLabels(node);
        return;
    }

    if (count < cur) {
        for (let i = cur - 1; i >= count; i--) {
            node.removeOutput(i);
        }
    } else {
        for (let i = cur; i < count; i++) {
            const label = node._bzrspLabels?.[i] || `输出${i + 1}`;
            node.addOutput(label, "*");
        }
    }
    syncSlotLabels(node);
}

// ── 选中：唯一入口，同时对齐圆钮与 selected ────
function selectRoute(node, idx) {
    const count = getW(node, "count")?.value ?? 3;
    const i = Math.max(0, Math.min(idx, count - 1));
    const sel = getW(node, "selected");
    if (sel) sel.value = i + 1;
    saveState(node);
    syncDots(node);
    node.setDirtyCanvas(true, true);
}

// 路数文本与 +/− 禁用态由 count 单向推导
function syncStepper(node) {
    const count = getW(node, "count")?.value ?? 3;
    const numEl = node._bzrspStepper?.querySelector(".bzrsp-num");
    if (numEl) numEl.textContent = count;
    const btns = node._bzrspStepper?.querySelectorAll(".bzrsp-stepper button");
    if (btns && btns.length >= 2) {
        btns[0].disabled = count <= MIN_ROUTES;
        btns[1].disabled = count >= MAX_ROUTES;
    }
}

// 按路数显隐圆钮、点亮选中那颗；title 用改名后的标签
function syncDots(node) {
    const count = getW(node, "count")?.value ?? 3;
    const raw = (getW(node, "selected")?.value ?? 1) - 1;
    const sel = Math.max(0, Math.min(raw, count - 1));
    (node._bzrspDots || []).forEach((b, i) => {
        b.style.display = i < count ? "" : "none";
        b.classList.toggle("active", i === sel);
        b.title = (node._bzrspLabels || [])[i] || `输出${i + 1}`;
    });
}

// ── 路数 stepper + 圆钮行 DOM 面板 ─────────────
function buildStepperPanel(node) {
    const wrap = document.createElement("div");
    wrap.className = "bzrsp-wrap";
    wrap.addEventListener("mousedown", (e) => e.stopPropagation());
    wrap.addEventListener("keydown", (e) => e.stopPropagation());

    const st = document.createElement("div");
    st.className = "bzrsp-stepper";
    const count = getW(node, "count")?.value ?? 3;

    const minus = document.createElement("button");
    minus.textContent = "−";
    minus.disabled = count <= MIN_ROUTES;
    const num = document.createElement("span");
    num.className = "bzrsp-num";
    num.textContent = count;
    const plus = document.createElement("button");
    plus.textContent = "+";
    plus.disabled = count >= MAX_ROUTES;

    minus.onclick = () => changeCount(node, -1);
    plus.onclick = () => changeCount(node, +1);

    const lbl = document.createElement("span");
    lbl.textContent = "路数";
    const ctrl = document.createElement("span");
    ctrl.style.cssText = "display:flex;gap:8px;align-items:center";
    ctrl.append(minus, num, plus);
    st.append(lbl, ctrl);
    wrap.appendChild(st);

    // 圆钮行：数字 = 输出端口序号，点哪颗选哪路输出
    const row = document.createElement("div");
    row.className = "bzrsp-dots";
    node._bzrspDots = [];
    for (let i = 0; i < MAX_ROUTES; i++) {
        const b = document.createElement("button");
        b.className = "bzrsp-dot";
        b.textContent = String(i + 1);
        b.onclick = () => selectRoute(node, i);
        row.appendChild(b);
        node._bzrspDots.push(b);
    }
    wrap.appendChild(row);

    node._bzrspStepper = wrap;
    return wrap;
}

function fitHeight(node) {
    const w = Math.max(DEFAULT_WIDTH, node.properties?.bzrsp_w || node.size?.[0] || DEFAULT_WIDTH);
    node.setSize([w, node.computeSize()[1]]);
    node.setDirtyCanvas(true, true);
}

function changeCount(node, delta) {
    const cw = getW(node, "count");
    if (!cw) return;
    cw.value = Math.max(MIN_ROUTES, Math.min(MAX_ROUTES, (cw.value ?? 3) + delta));
    const sw = getW(node, "selected");
    if (sw) sw.value = Math.max(1, Math.min(cw.value, sw.value ?? 1));
    saveState(node);
    syncOutputs(node);
    syncStepper(node);
    syncDots(node);
    fitHeight(node);
}

// ── 隐藏原生 widget（不改 widget.type）──────────
function hideWidgets(node) {
    ["count", "selected"].forEach((name) => {
        const w = getW(node, name);
        if (w) {
            w.hidden = true;
            w.computeSize = () => [0, -4];
            w.draw = () => {};
            w.mouse = () => {};
        }
    });
}

// ── 双击改名：在输出端口 label 位置弹 DOM input ──
function startRename(node, idx) {
    const canvas = app.canvas;
    const y = getOutputSlotY(node, idx);
    const scale = canvas.ds.scale;
    const rect = canvas.canvas.getBoundingClientRect();
    const boxW = Math.max(84, Math.min(140, node.size[0] * 0.6) * scale);
    const rightX = rect.left + (node.pos[0] + node.size[0] - 16 + canvas.ds.offset[0]) * scale;
    const sy = rect.top + (node.pos[1] + y + canvas.ds.offset[1]) * scale;

    const input = document.createElement("input");
    input.className = "bzrsp-rename";
    input.value = node._bzrspLabels[idx] || "";
    input.maxLength = 16;
    input.style.left = (rightX - boxW) + "px";
    input.style.top = (sy - 10) + "px";
    input.style.width = boxW + "px";
    document.body.appendChild(input);
    input.focus();
    input.select();

    let done = false;
    const commit = () => {
        if (done) return;
        done = true;
        const v = input.value.trim();
        if (v) {
            node._bzrspLabels[idx] = v;
            saveLabels(node);
            syncSlotLabels(node);
        }
        input.remove();
        node.setDirtyCanvas(true, true);
    };
    input.addEventListener("blur", commit);
    input.addEventListener("keydown", (e) => {
        e.stopPropagation();
        if (e.key === "Enter") input.blur();
        if (e.key === "Escape") {
            input.value = node._bzrspLabels[idx] || "";
            input.blur();
        }
    });
}

// ── 初始化 ────────────────────────────────────
function setupNode(node) {
    hideWidgets(node);
    node._bzrspLabels = getLabels(node);
    syncOutputs(node);

    // 路数 stepper + 圆钮行（双通道尺寸声明：旧 litegraph computeSize + v2 VueNodes getMinHeight）
    const panel = buildStepperPanel(node);
    node._bzrspDomW = node.addDOMWidget("路数控件", "route_split_count", panel, {
        serialize: false,
        getMinHeight: () => calcPanelHeight(node),
        getMaxHeight: () => calcPanelHeight(node),
    });
    node._bzrspDomW.computeSize = () => [Math.max(DEFAULT_WIDTH, node.size?.[0] || DEFAULT_WIDTH) - 20, calcPanelHeight(node)];
    syncStepper(node);
    syncDots(node);

    // 仅用于双击改名时反查节点
    node._bzrspRouteSplitNode = true;

    const initW = Math.max(node.properties?.bzrsp_w || 0, node.size?.[0] || 0, DEFAULT_WIDTH);
    if (!node.properties) node.properties = {};
    node.properties.bzrsp_w = initW;
    node.size[0] = initW;
    node.setSize([initW, node.computeSize()[1]]);
}

app.registerExtension({
    name: "banzhang.route.split",
    async beforeRegisterNodeDef(nodeType, nodeData) {
        if (nodeData.name !== "BanZhang_RouteSplit") return;

        const onCreated = nodeType.prototype.onNodeCreated;
        nodeType.prototype.onNodeCreated = function () {
            const r = onCreated ? onCreated.apply(this, arguments) : undefined;
            setupNode(this);
            return r;
        };

        const onConfigure = nodeType.prototype.configure;
        nodeType.prototype.configure = function (info) {
            const r = onConfigure ? onConfigure.apply(this, arguments) : undefined;
            hideWidgets(this);
            restoreState(this);
            this._bzrspLabels = getLabels(this);
            syncOutputs(this);
            syncStepper(this);
            syncDots(this);
            // 存档里的路数与端口数可能和新建时不同，高度必须按读到的值重算
            fitHeight(this);
            return r;
        };

        // 尺寸唯一写入口：用户亲手拖边角才记宽度真值，其余（Alt 复制 / Vue 覆盖）拉回真值
        const onResize = nodeType.prototype.onResize;
        nodeType.prototype.onResize = function (size) {
            const r = onResize ? onResize.apply(this, arguments) : undefined;
            if (!size) return r;
            const userResizing = app.canvas && app.canvas.resizing_node === this;
            if (userResizing) {
                const w = Math.max(DEFAULT_WIDTH, size[0]);
                if (!this.properties) this.properties = {};
                this.properties.bzrsp_w = w;
            } else if (!this._bzrspFixingW && this.properties && this.properties.bzrsp_w) {
                const targetW = Math.max(DEFAULT_WIDTH, this.properties.bzrsp_w);
                if (Math.abs(size[0] - targetW) > 1) {
                    this._bzrspFixingW = true;
                    try {
                        this.setSize([targetW, this.computeSize()[1]]);
                    } finally {
                        this._bzrspFixingW = false;
                    }
                }
            }
            return r;
        };
    },
});

// ═══════════════════════════════════════════════
// 全局事件：v2 前端不调节点 onDblClick，
// 改用 document 捕获 + 画布坐标反查节点
// ═══════════════════════════════════════════════

function toGraphPos(e) {
    const canvas = app.canvas;
    if (typeof canvas.convertEventToCanvasOffset === "function") {
        const p = canvas.convertEventToCanvasOffset({ clientX: e.clientX, clientY: e.clientY });
        if (p) return [p[0], p[1]];
    }
    const rect = canvas.canvas.getBoundingClientRect();
    return [
        (e.clientX - rect.left) / canvas.ds.scale - canvas.ds.offset[0],
        (e.clientY - rect.top) / canvas.ds.scale - canvas.ds.offset[1],
    ];
}

function pickSplitNode(e) {
    const [gx, gy] = toGraphPos(e);
    const nodes = (app.graph && (app.graph._nodes || app.graph.nodes)) || [];
    for (const node of nodes) {
        if (!node || !node._bzrspRouteSplitNode) continue;
        if (gx >= node.pos[0] && gx <= node.pos[0] + node.size[0] &&
            gy >= node.pos[1] && gy <= node.pos[1] + node.size[1]) {
            return { node, local: [gx - node.pos[0], gy - node.pos[1]] };
        }
    }
    return null;
}

function pickOutputSlotIndex(node, localX, localY) {
    // 只响应节点右半区域，避免双击左侧「输入」端口误触发改名
    if (localX < node.size[0] * 0.35) return -1;
    const n = node.outputs?.length || 0;
    const sh = LiteGraph.NODE_SLOT_HEIGHT || 20;
    for (let i = 0; i < n; i++) {
        if (Math.abs(localY - getOutputSlotY(node, i)) < sh / 2) return i;
    }
    return -1;
}

document.addEventListener("dblclick", (e) => {
    if (e.target.closest?.(".bzrsp-rename")) return;
    const hit = pickSplitNode(e);
    if (!hit) return;
    const idx = pickOutputSlotIndex(hit.node, hit.local[0], hit.local[1]);
    if (idx >= 0) {
        e.stopPropagation();
        startRename(hit.node, idx);
    }
}, true);
