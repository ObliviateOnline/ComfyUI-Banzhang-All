// 🔍 图像对比器面板：A/B 成对换帧、分隔滑杆和视频时间轴。
// 画面高度随宽度推导，DOM 高度同时声明给经典画布和 Vue。
// 宽度真值双写 properties 并在 onResize 纠正（Alt 复制 / Vue 覆盖都从这过）。
const { app } = window.comfyAPI.app;
const { api } = window.comfyAPI.api;

// 新版 Vue 的角柄用 DOM 指针捕获，不写 canvas.resizing_node。
// 只把当前角柄所属节点的尺寸变化当成用户拖动。
let vueResizeHandle = null;
document.addEventListener("gotpointercapture", ({ target }) => {
    if (target.matches?.('[role="button"][data-corner]')) vueResizeHandle = target;
}, true);
document.addEventListener("lostpointercapture", ({ target }) => {
    if (target === vueResizeHandle) vueResizeHandle = null;
}, true);

const STYLE_ID = "bz-image-compare-stylesheet";
function ensureStyles() {
    if (document.getElementById(STYLE_ID)) return;
    const style = document.createElement("style");
    style.id = STYLE_ID;
    style.textContent = `
.bz-cmp-root { width:100%; position:relative; background:#181818;
  display:flex; flex-direction:column; overflow:hidden; user-select:none; box-sizing:border-box; }
.bz-cmp-area { flex:0 0 auto; position:relative; background:#0a0a0a;
  overflow:hidden; cursor:ew-resize; touch-action:none; }
.bz-cmp-img { position:absolute; inset:0; width:100%; height:100%; object-fit:contain;
  display:block; pointer-events:none; }
.bz-cmp-pair { position:absolute; inset:0; pointer-events:none; }
.bz-cmp-media { position:absolute; inset:0; width:1px; height:1px; opacity:0; pointer-events:none; }
.bz-cmp-placeholder { position:absolute; inset:0; display:flex; align-items:center;
  justify-content:center; color:#707070; font:12px sans-serif; pointer-events:none; }
.bz-cmp-divider { position:absolute; top:0; bottom:0; width:2px; margin-left:-1px;
  background:#e67e22; pointer-events:none; z-index:4; }
.bz-cmp-handle { position:absolute; top:50%; left:50%; transform:translate(-50%,-50%);
  width:22px; height:22px; border-radius:50%; background:#e67e22; color:#181818;
  font:11px/22px sans-serif; text-align:center; }
.bz-cmp-tag { position:absolute; top:6px; z-index:3; padding:2px 7px; border-radius:4px;
  background:rgba(0,0,0,0.55); color:#ddd; font:11px sans-serif; pointer-events:none; }
.bz-cmp-tag-a { left:6px; }
.bz-cmp-tag-b { right:6px; }
.bz-cmp-framebar { flex:0 0 auto; display:flex; align-items:center; gap:8px;
  padding:5px 10px; background:#202020; border-top:1px solid #2a2a2a; }
.bz-cmp-framebar input[type=range] { flex:1 1 auto; min-width:0; accent-color:#e67e22; }
.bz-cmp-framebar button { flex:0 0 auto; color:#eee; background:#333; border:1px solid #4a4a4a;
  border-radius:4px; padding:2px 7px; cursor:pointer; font:11px sans-serif; }
.bz-cmp-framebar button:hover { background:#4a3930; border-color:#e67e22; }
.bz-cmp-framelabel { flex:0 0 auto; color:#b0b0b0; font:11px monospace; white-space:nowrap; }
`;
    document.head.appendChild(style);
}

function chainCallback(target, name, fn) {
    const prev = target[name];
    target[name] = function (...args) {
        const r = prev?.apply(this, args);
        fn.apply(this, args);
        return r;
    };
}

function el(tag, className, parent) {
    const e = document.createElement(tag);
    if (className) e.className = className;
    if (parent) parent.appendChild(e);
    return e;
}

const PANEL_MARGIN = 4;
const PANEL_MINW = 330;
const AREA_MIN_H = 140;
const AREA_MAX_H = 700;   // 竖图按宽高比推导会冲上千像素，封顶防「无限长」

function naturalPanelHeight(el) {
    // 临时解除 v2 容器对元素的高度锁定 / flex 拉伸，测内容自然高后还原
    const keys = ["height", "minHeight", "maxHeight", "flex", "alignSelf"];
    const old = keys.map((k) => el.style[k]);
    el.style.height = "auto";
    el.style.minHeight = "0px";
    el.style.maxHeight = "none";
    el.style.flex = "0 0 auto";
    el.style.alignSelf = "flex-start";
    const h = el.offsetHeight | 0;
    keys.forEach((k, i) => { el.style[k] = old[i]; });
    return h;
}

app.registerExtension({
    name: "Banzhang.ImageCompare",
    async beforeRegisterNodeDef(nodeType, nodeData) {
        if (nodeData?.name !== "Banzhang_ImageCompare") return;

        chainCallback(nodeType.prototype, "onNodeCreated", function () {
            ensureStyles();
            const node = this;
            node.properties = node.properties || {};
            function pinLabels() {
                for (const slot of node.inputs || []) {
                    if (slot.name === "video_a") slot.label = "🎬 视频 A";
                    if (slot.name === "video_b") slot.label = "🎬 视频 B";
                }
                for (const slot of node.outputs || []) {
                    if (slot.name === "comparison_video") slot.label = "🎬 对比视频";
                }
            }
            pinLabels();

            const root = el("div", "bz-cmp-root");
            const area = el("div", "bz-cmp-area", root);
            const media = el("video", "bz-cmp-media", area);
            media.muted = true;
            media.playsInline = true;
            media.preload = "auto";
            const surface = el("canvas", "bz-cmp-img", area);
            surface.style.display = "none";
            const painter = surface.getContext("2d", { alpha: false });
            const placeholder = el("div", "bz-cmp-placeholder", area);
            placeholder.textContent = "运行一次后在此对比 A / B";
            const tagA = el("div", "bz-cmp-tag bz-cmp-tag-a", area);
            tagA.textContent = "A";
            const tagB = el("div", "bz-cmp-tag bz-cmp-tag-b", area);
            tagB.textContent = "B";
            const divider = el("div", "bz-cmp-divider", area);
            const handle = el("div", "bz-cmp-handle", divider);
            handle.textContent = "⇔";
            tagA.style.display = tagB.style.display = divider.style.display = "none";

            const frameBar = el("div", "bz-cmp-framebar", root);
            const playButton = el("button", "", frameBar);
            playButton.type = "button";
            playButton.textContent = "播放";
            const frameSlider = el("input", "", frameBar);
            frameSlider.type = "range";
            frameSlider.setAttribute("aria-label", "对比帧");
            frameSlider.min = "0";
            frameSlider.max = "0";
            frameSlider.value = "0";
            const frameLabel = el("span", "bz-cmp-framelabel", frameBar);
            frameLabel.textContent = "帧 1 / 1";
            frameBar.style.display = "none";

            // 面板交互不冒泡到画布（拖滑杆不带动节点 / 画布）
            root.addEventListener("mousedown", (e) => e.stopPropagation());
            root.addEventListener("keydown", (e) => e.stopPropagation());

            let data = null;
            let aspect = 16 / 9;
            let frame = 0;
            let shownFrame = -1;
            let pos = 0.5;
            let pair = null;
            let loading = false;
            let removed = false;
            let resizeRaf = 0;
            let playRaf = 0;
            let videoFrameId = 0;
            let playStarted = 0;
            let playFrom = 0;
            let playing = false;
            let widgetValue = {};
            node._bzCmpH = 300;

            const panelWidget = node.addDOMWidget("bz_compare_panel", "bz_compare", root, {
                serialize: false,
                hideOnZoom: false,
                margin: PANEL_MARGIN,
                getMinHeight: () => node._bzCmpH,
                getMaxHeight: () => node._bzCmpH,
                getHeight: () => node._bzCmpH,
                getValue: () => widgetValue,
                setValue: (value) => { widgetValue = value; },
            });

            const pad = 2 * (panelWidget.margin ?? PANEL_MARGIN) - 4;
            panelWidget.computeSize = () => [node.size[0], node._bzCmpH + pad];
            panelWidget.computeLayoutSize = () => ({
                minHeight: node._bzCmpH + pad,
                maxHeight: node._bzCmpH + pad,
                minWidth: 0,
            });

            function fit() {
                if (removed || node.flags?.collapsed || node._bzCmpFitting) return;
                const w = Math.max(PANEL_MINW, node.size[0]);
                const areaH = Math.max(AREA_MIN_H, Math.min(AREA_MAX_H, Math.round(w / aspect)));
                area.style.height = areaH + "px";
                node._bzCmpH = naturalPanelHeight(root) || areaH;
                setPos(pos);
                const [minW, height] = node.computeSize();
                const needW = Math.max(minW, w);
                if (Math.abs(node.size[1] - height) > 1 || needW > node.size[0]) {
                    node._bzCmpFitting = true;
                    try {
                        node.setSize([needW, height]);
                        node.setDirtyCanvas?.(true, true);
                    } finally {
                        node._bzCmpFitting = false;
                    }
                }
            }
            function scheduleFit() {
                if (resizeRaf || removed) return;
                resizeRaf = requestAnimationFrame(() => {
                    resizeRaf = 0;
                    fit();
                });
            }

            function viewURL(source, name) {
                const q = new URLSearchParams({
                    filename: name, subfolder: source.subfolder, type: source.type,
                });
                return api.apiURL("/view?" + q.toString());
            }

            function imageSpan() {
                const width = area.clientWidth;
                const fraction = width && area.clientHeight ? Math.min(1, area.clientHeight * aspect / width) : 1;
                return [(1 - fraction) / 2, fraction];
            }

            function setPos(p) {
                pos = Math.max(0, Math.min(1, p));
                const [left, width] = imageSpan();
                const pct = (left + pos * width) * 100 + "%";
                if (pair) pair.lastElementChild.style.clipPath = `inset(0 0 0 ${pct})`;
                divider.style.left = pct;
                if (data?.video && shownFrame >= 0) drawVideo();
            }

            function persist() {
                node.properties.bz_cmp_data = data;
                node.properties.bz_cmp_frame = frame;
                node.properties.bz_cmp_pos = pos;
                panelWidget.value = { data, frame, pos };
            }

            function selectFrame(index) {
                frame = Math.max(0, Math.min((data.frames ?? data.a.length) - 1, index));
                frameSlider.value = String(frame);
                if (data.video) {
                    const target = (frame + 0.01) / data.fps;
                    if (media.readyState && Math.abs(media.currentTime - target) > 0.000001) {
                        media.currentTime = target;
                    }
                } else {
                    void loadFrame();
                }
            }

            async function loadFrame() {
                if (loading || removed || !data || data.video || shownFrame === frame) return;
                loading = true;
                const source = data;
                const index = frame;
                const next = el("div", "bz-cmp-pair");
                const a = el("img", "bz-cmp-img", next);
                const b = el("img", "bz-cmp-img", next);
                a.alt = b.alt = "";
                a.src = viewURL(source, source.a[index]);
                b.src = viewURL(source, source.b[Math.min(index, source.b.length - 1)]);
                try {
                    await Promise.all([a.decode(), b.decode()]);
                    if (removed || source !== data || (index !== frame && !playing)) return;
                    aspect = a.naturalWidth / a.naturalHeight;
                    pair?.remove();
                    pair = next;
                    area.prepend(pair);
                    setPos(pos);
                    shownFrame = index;
                    const time = data.fps ? ` · ${(index / data.fps).toFixed(2)} 秒` : "";
                    frameLabel.textContent = `帧 ${index + 1} / ${data.a.length}${time}`;
                    placeholder.style.display = "none";
                    tagA.style.display = tagB.style.display = divider.style.display = "";
                    scheduleFit();
                } catch {
                    if (removed || source !== data || (index !== frame && !playing)) return;
                    stopPlayback();
                    frame = index;
                    frameSlider.value = String(index);
                    pair?.remove();
                    pair = null;
                    shownFrame = -1;
                    tagA.style.display = tagB.style.display = divider.style.display = "none";
                    frameLabel.textContent = `帧 ${index + 1} / ${data.a.length}`;
                    placeholder.textContent = "预览帧读取失败，请重新运行";
                    placeholder.style.display = "";
                } finally {
                    loading = false;
                    if (source !== data || index !== frame) void loadFrame();
                }
            }

            function drawVideo() {
                if (media.readyState < 2) return;
                const w = surface.width, h = surface.height;
                const split = Math.round(w * pos);
                if (split > 0) painter.drawImage(media, 0, 0, split, h, 0, 0, split, h);
                if (split < w) painter.drawImage(media, w + split, 0, w - split, h, split, 0, w - split, h);
            }

            function presentVideo(time) {
                if (removed || !data?.video || media.readyState < 2) return;
                shownFrame = Math.max(0, Math.min(data.frames - 1, Math.floor(time * data.fps + 0.02)));
                frameLabel.textContent = `帧 ${shownFrame + 1} / ${data.frames} · ${(shownFrame / data.fps).toFixed(2)} 秒`;
                if (playing || media.ended) {
                    frame = shownFrame;
                    frameSlider.value = String(frame);
                }
                drawVideo();
                surface.style.display = "";
                placeholder.style.display = "none";
                tagA.style.display = tagB.style.display = divider.style.display = "";
            }

            function watchVideoFrame() {
                if (!playing || !data?.video) return;
                if (media.requestVideoFrameCallback) {
                    videoFrameId = media.requestVideoFrameCallback((_now, metadata) => {
                        presentVideo(metadata.mediaTime);
                        watchVideoFrame();
                    });
                } else {
                    playRaf = requestAnimationFrame(() => {
                        presentVideo(media.currentTime);
                        watchVideoFrame();
                    });
                }
            }

            media.addEventListener("loadeddata", () => {
                if (!data?.video) return;
                if (frame === 0) presentVideo(0);
                else selectFrame(frame);
            });
            media.addEventListener("seeked", () => presentVideo(media.currentTime));
            media.addEventListener("ended", () => {
                presentVideo(media.currentTime);
                stopPlayback();
                persist();
            });
            media.addEventListener("error", () => {
                if (!data?.video) return;
                stopPlayback();
                shownFrame = -1;
                surface.style.display = "none";
                tagA.style.display = tagB.style.display = divider.style.display = "none";
                placeholder.textContent = "预览视频读取失败，请重新运行";
                placeholder.style.display = "";
            });

            function stopPlayback() {
                playing = false;
                cancelAnimationFrame(playRaf);
                playRaf = 0;
                if (videoFrameId) media.cancelVideoFrameCallback(videoFrameId);
                videoFrameId = 0;
                media.pause();
                playButton.textContent = "播放";
            }

            function tick(now) {
                const last = data.a.length - 1;
                selectFrame(Math.min(last, playFrom + Math.floor((now - playStarted) * data.fps / 1000)));
                if (shownFrame === last && frame === last) {
                    stopPlayback();
                    persist();
                } else if (playing) {
                    playRaf = requestAnimationFrame(tick);
                }
            }

            playButton.addEventListener("click", () => {
                if (playing) {
                    stopPlayback();
                    persist();
                    return;
                }
                if (data?.video) {
                    if (data.frames < 2 || media.readyState < 2) return;
                    if (media.ended || frame === data.frames - 1) selectFrame(0);
                    const source = data;
                    playing = true;
                    playButton.textContent = "暂停";
                    media.play().then(() => {
                        if (source === data && playing) watchVideoFrame();
                    }).catch(() => {
                        if (source === data) stopPlayback();
                    });
                    return;
                }
                if (!data?.fps || data.a.length < 2) return;
                playFrom = frame === data.a.length - 1 ? 0 : frame;
                playStarted = performance.now();
                playing = true;
                playButton.textContent = "暂停";
                playRaf = requestAnimationFrame(tick);
            });

            function applyData(d, index = 0) {
                stopPlayback();
                data = d;
                shownFrame = -1;
                pair?.remove();
                pair = null;
                surface.style.display = "none";
                tagA.style.display = tagB.style.display = divider.style.display = "none";
                placeholder.style.display = "";
                placeholder.textContent = d ? "读取对比画面…" : "运行一次后在此对比 A / B";
                aspect = d?.width > 0 && d?.height > 0 ? d.width / d.height : 16 / 9;
                const n = d?.frames ?? d?.a?.length ?? 0;
                playButton.style.display = d?.fps && n > 1 ? "" : "none";
                frameBar.style.display = n > 1 ? "" : "none";
                frameSlider.max = String(Math.max(0, n - 1));
                frameLabel.textContent = "";
                if (d?.video) {
                    frame = Math.max(0, Math.min(n - 1, index));
                    frameSlider.value = String(frame);
                    surface.width = d.preview_width;
                    surface.height = d.preview_height;
                    media.src = viewURL(d, d.video);
                } else {
                    if (media.hasAttribute("src")) {
                        media.removeAttribute("src");
                        media.load();
                    }
                    if (d) selectFrame(index);
                    else frame = 0;
                }
                persist();
                scheduleFit();
            }

            chainCallback(node, "onExecuted", function (output) {
                const value = output?.bz_compare;
                const d = Array.isArray(value) ? value[value.length - 1] : value;
                if (!d?.video && (!d?.a?.length || !d?.b?.length)) return;
                applyData(d);
                node.graph?.change?.();
            });

            // 分隔滑杆：用户直接操作，永远实时
            area.addEventListener("pointerdown", (e) => {
                if (e.button !== 0 || shownFrame < 0) return;
                e.preventDefault();
                e.stopPropagation();
                area.setPointerCapture(e.pointerId);
                const move = (ev) => {
                    const rect = area.getBoundingClientRect();
                    const [left, width] = imageSpan();
                    if (rect.width > 0) setPos(((ev.clientX - rect.left) / rect.width - left) / width);
                };
                move(e);
                const up = () => {
                    area.removeEventListener("pointermove", move);
                    area.removeEventListener("lostpointercapture", up);
                    persist();
                    node.graph?.change?.();
                };
                area.addEventListener("pointermove", move);
                area.addEventListener("lostpointercapture", up);
            });

            frameSlider.addEventListener("input", () => {
                stopPlayback();
                selectFrame(Number(frameSlider.value));
                persist();
            });
            frameSlider.addEventListener("change", () => node.graph?.change?.());

            // 宽度真值双写 + onResize 纠正：onResize 是尺寸唯一写入口，
            // 用户亲手拖边角记真值；Vue 覆盖 / Alt 副本 / configure 一律拉回。
            chainCallback(node, "onResize", function (size) {
                if (node._bzCmpFixingW || node._bzCmpFitting) return;
                const savedW = node.properties.bz_cmp_w;
                const truth = Number.isFinite(savedW) ? Math.max(PANEL_MINW, savedW) : null;
                const vueNode = vueResizeHandle?.closest("[data-node-id]");
                const userResize = app.canvas?.resizing_node === node ||
                    (vueNode && vueNode === root.closest("[data-node-id]"));
                if (userResize) {
                    node.properties.bz_cmp_w = Math.max(PANEL_MINW, size[0]);
                } else if (truth !== null && Math.abs(size[0] - truth) > 1) {
                    node._bzCmpFixingW = true;
                    try {
                        node.setSize([truth, size[1]]);
                    } finally {
                        node._bzCmpFixingW = false;
                    }
                    node.setDirtyCanvas?.(true, true);
                } else if (truth === null) {
                    node.properties.bz_cmp_w = Math.max(PANEL_MINW, size[0]);
                }
                fit();
            });

            const observer = new ResizeObserver(scheduleFit);
            observer.observe(root);
            chainCallback(node, "onRemoved", function () {
                removed = true;
                stopPlayback();
                media.removeAttribute("src");
                media.load();
                observer.disconnect();
                cancelAnimationFrame(resizeRaf);
            });
            scheduleFit();

            chainCallback(node, "onConfigure", function () {
                pinLabels();
                const saved = node.properties.bz_cmp_data ?? panelWidget.value?.data;
                const savedPos = node.properties.bz_cmp_pos ?? panelWidget.value?.pos;
                const savedFrame = node.properties.bz_cmp_frame ?? panelWidget.value?.frame;
                setPos(Number.isFinite(savedPos) ? savedPos : 0.5);
                applyData(saved?.video || (saved?.a?.length && saved?.b?.length) ? saved : null,
                          Number.isInteger(savedFrame) ? savedFrame : 0);
                node.onResize(node.size);
            });
        });
    },
});
