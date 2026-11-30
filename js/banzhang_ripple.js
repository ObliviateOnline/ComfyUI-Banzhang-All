// H3 涟漪 · 时间轴选段的前端：接管官方预览、画带缩放的时间轴（缩略图 + 波形）、
// 面板参数、裁剪框。规则（帧网格 / 几何 / 取样点位 / 视图）全在
// js/banzhang_ripple_timeline.mjs，与 core/banzhang_ripple_core.py 由自测对撞。
import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";
import {
    FPS, H3_MIN_FRAMES, MAX_TOTAL_FRAMES, SLOT_GUTTER, THUMB, WAVE_BUCKETS,
    clampView, cropForAspect, dragCrop, durationFrames, fitWindow, gridFrames, gridIndexAt, hitTest,
    makeLayout, outputGeometry, parseCrop, resizeWindow, seekTime, thumbCountFor, timecode,
    tickStep, viewForZoom, waveBands, zoomFactor,
} from "./banzhang_ripple_timeline.mjs";

// ── 时间轴纵向布局：一处定坐标，别在 draw 里写魔法数 ──────────────────────
// 2026-11-25 视觉重做（iOS「照片」裁剪条的语言）：黄色裁剪框 + 带 ‹ › 的粗把手、
// 圆角胶片带、白色播放头、胶囊分段按钮、细滚动指示条。纵向只在这里定坐标。
// 时间轴左右内缩：与下方 DOM 参数面板的卡片内容边对齐（截图实测：卡片左缘比旧时间轴再缩 14px，右缘 22px）。
// 面板自己的宽度口径仍是 innerWidth()（PANEL_PAD），两者不是同一个数，别合并。
const MARGIN = 28;
const TRACK_R = 22;
const PANEL_PAD = 14;
const HEAD_TOP = 8;
const HEAD_H = 24;                    // ▶ 播放键 + 选区时码 + 时长胶囊
const TICK_TOP = HEAD_TOP + HEAD_H + 8;
const TICK_H = 12;                    // 刻度标签行
const THUMB_H = 40;                   // 缩略图带
const WAVE_H = 20;                    // 波形带
const BAND_H = THUMB_H + WAVE_H;      // 无音轨时缩略图独占整个 BAND_H
const BAND_TOP = TICK_TOP + TICK_H + 4;
const BAR_H = 6;                      // 视图滚动指示条（缩放后出现；命中区上下各放宽 6px）
const BAR_TOP = BAND_TOP + BAND_H + 8;
const HINT_TOP = BAR_TOP + BAR_H + 8;
const HEIGHT = HINT_TOP + 16;
const HANDLE_W = 10;                  // 裁剪把手宽
const FRAME_R = 6;                    // 胶片带 / 把手圆角
const UI = {
    trim: "#FFD60A", trimInk: "rgba(58, 46, 0, 0.92)", accent: "#0A84FF",
    warn: "#FF9F0A", error: "#FF6961", dim: "rgba(0, 0, 0, 0.56)", playhead: "#FFFFFF",
    wave: "rgba(255, 255, 255, 0.62)", fill: "rgba(255, 255, 255, 0.10)", fillOn: "rgba(255, 255, 255, 0.20)",
};
const FONT_STACK = '-apple-system, BlinkMacSystemFont, "SF Pro Text", "PingFang SC", "Microsoft YaHei UI", sans-serif';
const font = (size, weight = 400) => `${weight} ${size}px ${FONT_STACK}`;
const GRID_STEP = 17;                 // H3 网格一格 = 17 帧（17n+5）

const CROP_LABELS = { Original: "原始比例", "16:9": "16:9", "9:16": "9:16", "1:1": "1:1", Custom: "自定义" };
const SETTINGS = ["duration", "megapixels", "crop", "allow_upscale", "resize_method", "output_width", "output_height"];
const SAVED = ["window_start", ...SETTINGS];
const AUTO_FRAMING = "wn_auto_framing";
const W_KEY = "wn_width";             // 宽度是唯一记忆的真值，高度永远推导
const V_KEY = "wn_view";              // 缩放视图 [start, frames]
const MIN_W = 340;
const DEFAULT_W = 460;

const widgetOf = (node, name) => node.widgets?.find((widget) => widget.name === name);
const clamp = (v, lo, hi) => Math.min(Math.max(v, lo), hi);
const stylesheet = document.createElement("link");
stylesheet.rel = "stylesheet";
stylesheet.href = new URL("./banzhang_ripple.css", import.meta.url).href;
document.head.append(stylesheet);

function hideWidget(widget) {
    if (!widget || widget._wnHidden) return;
    widget._wnHidden = true;
    widget.hidden = true;
    widget.computeSize = () => [0, -4];
    widget.draw = () => {};
    widget.mouse = () => false;
}

function setValue(node, name, value) {
    const widget = widgetOf(node, name);
    if (!widget || widget.value === value) return;
    widget.value = value;
    widget.callback?.(value, app.canvas, node);
}

// 面板状态双写：widget.value（后端参数）+ node.properties（刷新恢复的真值源）。
function remember(node) {
    node.properties ??= {};
    node.properties.wn_ripple = Object.fromEntries(SAVED.map((name) => [name, widgetOf(node, name)?.value]));
}

function restore(node) {
    const saved = node.properties?.wn_ripple;
    if (!saved) return;
    for (const name of SAVED) {
        const widget = widgetOf(node, name);
        if (!widget || saved[name] === undefined) continue;
        widget.value = saved[name];
    }
}

function el(tag, attrs = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs)) {
        if (key === "style") Object.assign(node.style, value);
        else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
        else node.setAttribute(key, value);
    }
    for (const child of children) if (child != null) node.append(child);
    if (tag === "input" && attrs.type === "number" && attrs.onchange) node.addEventListener("keydown", (event) => {
        if (event.key !== "Enter") return;
        event.preventDefault(); event.stopPropagation();
        attrs.onchange({ target: node });
        node.blur();
    });
    return node;
}

function installRipple(node) {
    node.properties ??= {};
    node.properties[AUTO_FRAMING] = true;
    for (const name of ["uint8_stream", "resize_method"]) {
        const widget = widgetOf(node, name);
        if (widget) {
            hideWidget(widget);
            widget.serializeValue = () => node.properties[AUTO_FRAMING] ? undefined : widget.value;
        }
    }
    const state = {
        info: null, video: "", request: 0, player: null, playing: false, pendingSeek: null,
        thumbs: null, thumbsToken: "", thumbRequest: 0, thumbObjectUrl: "",
        wave: null, waveLoading: false, waveError: "", waveRequest: 0, thumbTimer: 0,
        view: { start: 0, frames: 0 }, drag: null, dragPreview: null,
        customMP: false, cropEditing: false, cropRatio: "Original", cropDrag: null,
        panelHeight: 110, renderQueued: false, removed: false,
        // 上一张「已解码好」的缩略图条。换档（拖宽 / 缩放）时新条还在路上，靠它垫着画，
        // 免得整条时间轴在空窗里刷成灰底「生成中」；换素材时必须作废（见 resetSourceVisuals）。
        thumbCarry: null,
        // 失败原因绑在「源片」上，不绑在某一次请求上：节点创建时宽度会被纠正（672→460），
        // 于是连发两次 thumbs 请求，后一次的 slot 一建立就把前一次的 error 冲掉，界面永远
        // 停在「缩略图生成中…」——看着像慢，其实是坏了，用户和 AI 都分不清（2026-11-24）。
        thumbError: "",
        theme: null, themeAt: 0, wheelEl: null, offWheel: null, previewObservers: [], buttons: [],
        // 播放头（网格帧号）：播放时由 rAF 逐帧刷新，拖动时跟着把手/片段走（拖哪里预览就看哪里）。
        playhead: null, playRaf: 0,
    };
    for (const name of SAVED) hideWidget(widgetOf(node, name));

    const settings = () => Object.fromEntries(SETTINGS.map((name) => [name, widgetOf(node, name)?.value]));
    // 镜像层现在与后端同口径：参数非法就抛。面板必须接住并把原因写出来，
    // 而不是自己兜一个「看着对、后端会拒」的尺寸。
    const safeGeometry = (extra) => {
        if (!state.info || state.info.error) return { error: "读不到视频尺寸。" };
        try { return outputGeometry(state.info.width, state.info.height, { ...settings(), ...(extra || {}) }); }
        catch (error) { return { error: String((error && error.message) || error) }; }
    };
    const geometry = () => { const geo = safeGeometry(); return geo.error ? null : geo; };
    const cropValue = () => parseCrop(widgetOf(node, "crop")?.value);
    let cropOverlay = null, cropBox = null, cropObserver = null;

    // ── 选区：intent（用户要的）与 effective（放得下的）分开，别互相污染 ──
    function base() {
        const available = state.info && !state.info.error ? gridFrames(state.info.duration, state.info.first_time) : 0;
        const duration = widgetOf(node, "duration")?.value;
        const whole = duration === 0;
        const links = node.outputs?.[1]?.links || [];
        const slicerOnly = whole && links.length > 0 && !(node.outputs?.[0]?.links?.length)
            && links.every((id) => {
                const link = node.graph?.getLink?.(id) ?? node.graph?.links?.[id];
                return node.graph?.getNodeById?.(link?.target_id)?.comfyClass === "BanZhang_ShotSlicer";
            });
        const end = Math.min(MAX_TOTAL_FRAMES, available);
        const requested = whole
            ? (slicerOnly ? available : Math.max(H3_MIN_FRAMES, H3_MIN_FRAMES + GRID_STEP * Math.floor((end - H3_MIN_FRAMES) / GRID_STEP)))
            : Math.min(MAX_TOTAL_FRAMES, durationFrames(duration));
        const intent = whole ? 0 : Math.max(0, Number(widgetOf(node, "window_start")?.value) || 0);
        const fitted = slicerOnly && available >= H3_MIN_FRAMES
            ? { start: 0, length: available, short: false }
            : available ? fitWindow(available, intent, requested) : { start: intent, length: requested, short: !available };
        const live = state.dragPreview;
        return {
            available, requested, intent, whole,
            start: live ? live.start : fitted.start,
            length: live ? live.length : fitted.length,
            fitted, short: Boolean(fitted.short),
        };
    }

    function viewOf(available) {
        if (!available) return { start: 0, frames: 1 };
        const raw = state.view;
        if (!raw.frames || raw.frames >= available) return { start: 0, frames: available };
        return clampView(available, raw.start, raw.frames);
    }

    function setView(next) {
        const now = base();
        state.view = clampView(now.available, next.start, next.frames);
        node.properties ??= {};
        node.properties[V_KEY] = [state.view.start, state.view.frames];   // 缩放视图跟着工作流存
        queueThumbs();
        requestRender();
    }

    // ── 落值：拖拽过程中只画不写 widget（写了每次 mousemove 都会触发重解码）──
    function commitMove(start) {
        const now = base();
        state.dragPreview = null;
        if (now.whole) { syncPreviewFrame(); requestRender(); return; }
        setValue(node, "window_start", clamp(Math.round(start), 0, Math.max(0, now.available - H3_MIN_FRAMES)));
        remember(node); syncPreviewFrame(); requestRender(); node.setDirtyCanvas?.(true, true);
    }

    function commitResize(start, length) {
        state.dragPreview = null;
        setValue(node, "duration", Math.max(H3_MIN_FRAMES, length) / FPS);
        setValue(node, "window_start", Math.max(0, Math.round(start)));
        remember(node); syncPreviewFrame(); requestRender(); node.setDirtyCanvas?.(true, true);
    }

    // 选区落定后预览停在新首帧：以前挪完片段预览还停在旧画面，「看到的」和「会出片的」对不上。
    function syncPreviewFrame() {
        if (state.playing) return;
        state.playhead = null;
        showFrame(base().start);
    }

    // 拖动时预览实时跟手（iOS 裁剪同款）：拖左把手看首帧、拖右把手看尾帧、拖片段看首帧。
    function scrubTo(frame) {
        state.playhead = Math.max(0, Math.round(frame));
        showFrame(state.playhead);
    }

    function changeSetting(name, value) {
        setValue(node, name, value);
        if (name === "megapixels") { setValue(node, "output_width", 0); setValue(node, "output_height", 0); }
        remember(node); updateCropOverlay(); requestRender(); node.setDirtyCanvas?.(true, true);
    }

    // 面板重建最多每帧一次（拖拽每帧都在动）；后台标签页 rAF 停摆，用定时器兜底。
    function requestRender() {
        if (state.renderQueued || state.removed) return;
        state.renderQueued = true;
        const run = () => { if (!state.renderQueued || state.removed) return; state.renderQueued = false; renderPanel(); };
        requestAnimationFrame(run);
        setTimeout(run, 120);
    }

    function theme() {
        const now = performance.now();
        if (state.theme && now - state.themeAt < 500) return state.theme;
        const styles = getComputedStyle(panel);
        state.theme = {
            text: styles.color || "#dedee3",
            muted: (styles.getPropertyValue("--ripple-muted") || "#a4a4ad").trim(),
            track: (styles.getPropertyValue("--ripple-surface") || "#25262b").trim(),
            line: (styles.getPropertyValue("--ripple-border") || "#45464c").trim(),
            accent: "#82b3ff",
        };
        state.themeAt = now;
        return state.theme;
    }

    // ── 源片素材：缩略图横条 / 波形峰值（只与文件有关，与选区无关）────────
    // 时间轴可用宽的唯一口径：节点宽 - 左右内边距 - 右侧输出口标签栏。
    // 以前 draw 用「widget 传入宽 - MARGIN*2」，而 layout 又减了一遍 MARGIN*2，两套数
    // 谁也说不清；标签栏更没让位，「时长（秒）」直接压在刻度与缩略图上。
    // 注意：让位只针对 canvas 画的时间轴。DOM 参数面板在下方，输出口标签够不着它，
    // 所以面板宽度用 innerWidth()，别跟着缩 76px。
    function innerWidth() { return Math.max(80, (node.size?.[0] || DEFAULT_W) - PANEL_PAD * 2); }
    function trackWidth() { return Math.max(60, (node.size?.[0] || DEFAULT_W) - MARGIN - TRACK_R); }

    // 换素材 / 播放器清空时，把两条「与源片绑定」的数据一起作废：进行中的请求靠
    // 计数丢弃（不丢弃的话旧素材的响应会画到新素材上），blob 地址要及时释放。
    function resetSourceVisuals() {
        if (state.thumbObjectUrl) URL.revokeObjectURL(state.thumbObjectUrl);
        state.thumbObjectUrl = "";
        state.thumbRequest++;
        state.waveRequest++;
        state.thumbs = null;
        state.thumbCarry = null;      // 旧素材的画面一格都不能垫到新素材上
        state.thumbError = "";        // 旧素材的失败原因也不能带到新素材上
        state.wave = null;
        state.waveLoading = false;
        state.waveError = "";
    }

    function loadThumbs() {
        if (state.removed || !state.info || state.info.error || !state.video) return;
        const now = base();
        const view = viewOf(now.available);
        const sourceAspect = (state.info.width / state.info.height) || 16 / 9;
        // 入参必须是「原始量」：thumbCountFor 的签名是 (available, viewStart, viewFrames,
        // trackWidth, tilePx)。以前把 view 整个对象塞进去，Number(对象)=NaN，格数会退回
        // 按全片跨度算，缩放时密度根本不涨 —— 就是这次「缩略图一直是糊的一条」的成因之一。
        const count = thumbCountFor(now.available, view.start, view.frames, trackWidth(), THUMB.TILE_PX);
        const tileW = THUMB.W;
        const tileH = clamp(Math.round(tileW / (sourceAspect || 16 / 9)), 18, 256);
        const query = `/banzhang/ripple/thumbs?video=${encodeURIComponent(state.video)}`
            + `&count=${count}&w=${tileW}&h=${tileH}&v=${encodeURIComponent(state.info.version || "")}`;
        if (state.thumbs && state.thumbs.url === query) return;   // 同一张图不重复取
        const request = ++state.thumbRequest;
        const slot = { url: query, count, tileW, tileH, image: null, ready: false, error: "" };
        state.thumbs = slot;
        // 走 fetch 而不是直接给 Image 赋值 src：Image 的 onerror 不给状态码、也读不到
        // 后端那句中文原因，失败时界面只能永远显示「生成中」（本次误判就是这么来的）。
        api.fetchApi(query)
            .then(async (response) => {
                if (!response.ok) {
                    let reason = "";
                    try { reason = (await response.json()).error || ""; } catch (_) { /* 不是 JSON */ }
                    throw new Error(reason || `后端返回 HTTP ${response.status}`);
                }
                return response.blob();
            })
            .then((blob) => new Promise((resolve, reject) => {
                const objectUrl = URL.createObjectURL(blob);
                const image = new window.Image();
                image.onload = () => resolve({ image, objectUrl });
                image.onerror = () => { URL.revokeObjectURL(objectUrl); reject(new Error("缩略图解码失败。")); };
                image.src = objectUrl;
            }))
            .then(({ image, objectUrl }) => {
                if (request !== state.thumbRequest || state.removed || state.thumbs !== slot) {
                    URL.revokeObjectURL(objectUrl);
                    return;                         // 迟到的响应：素材已换或已删，丢弃
                }
                if (state.thumbObjectUrl) URL.revokeObjectURL(state.thumbObjectUrl);
                state.thumbObjectUrl = objectUrl;
                slot.image = image; slot.ready = true; slot.error = "";
                state.thumbCarry = image;     // 留作下一次换档的垫图
                state.thumbError = "";        // 取成了就把之前的失败一并销掉
                requestRender();
            })
            .catch((error) => {
                if (request !== state.thumbRequest || state.removed) return;
                slot.error = String(error?.message || error).slice(0, 90);
                state.thumbError = slot.error;    // 绑源片：后续换档的新 slot 冲不掉它
                requestRender();
            });
    }

    // 缩放停下 200ms 再按新精度补一次更密的条带：连滚轮时每格都发请求是纯浪费。
    function queueThumbs() {
        clearTimeout(state.thumbTimer);
        state.thumbTimer = setTimeout(loadThumbs, 200);
    }

    function loadWave() {
        if (state.removed || !state.video || state.waveLoading) return;
        const video = state.video, token = state.info?.version || "";
        const request = ++state.waveRequest;
        state.waveLoading = true;
        state.waveError = "";
        api.fetchApi(`/banzhang/ripple/wave?video=${encodeURIComponent(video)}&buckets=${WAVE_BUCKETS}&v=${encodeURIComponent(token)}`)
            .then((response) => response.json().then((data) => ({ ok: response.ok, data })).catch(() => ({ ok: false, data: { error: `后端返回 HTTP ${response.status}，且不是 JSON。` } })))
            .then(({ ok, data }) => {
                state.waveLoading = false;      // 一律先复位：以前这条 return 前不复位，
                if (request !== state.waveRequest || state.removed) return;   // 换过一次素材后波形永不加载
                if (!ok || data?.error) {
                    state.wave = null;
                    state.waveError = String(data?.error || "波形读取失败。").slice(0, 90);
                } else {
                    state.wave = data;
                }
                requestRender();
            })
            .catch((error) => {
                state.waveLoading = false;
                if (request !== state.waveRequest || state.removed) return;
                state.wave = null;
                state.waveError = `连不上 ComfyUI 后端：${error?.message || error}`.slice(0, 90);
                requestRender();
            });
    }

    // ── 预览播放器 ────────────────────────────────────────────────────
    function showFrame(k) {
        const player = state.player;
        if (!player || !state.info || state.info.error) return;
        const time = seekTime(k, state.info);
        if (player.seeking) { state.pendingSeek = time; return; }
        player.currentTime = time;
    }

    // 点击预览或 ▶ 键播放/暂停；声音直接用 <video> 自带音轨，天然音画同步。
    function togglePlay() {
        const player = state.player;
        if (!player || !state.info || state.info.error) return;
        if (!player.paused) { player.pause(); return; }
        const now = base();
        const k = gridIndexAt(player.currentTime, state.info);
        if (player.muted) player.muted = false;
        if (k < now.start || k >= now.start + now.length) player.currentTime = seekTime(now.start, state.info);
        player.play().catch(() => {});
    }

    // 播放头走 rAF 而不是 timeupdate：timeupdate 只有约 4Hz，播放头一跳一跳，
    // 而且到选区尾巴最多要多播 250ms 才回绕 —— 听得见出界的那截声音。
    function tickPlayback() {
        state.playRaf = 0;
        const player = state.player;
        if (!state.playing || state.removed || !player || !state.info || state.info.error) return;
        const now = base();
        const k = gridIndexAt(player.currentTime, state.info);
        if (k >= now.start + now.length || k < now.start) {
            player.currentTime = seekTime(now.start, state.info);      // 选区内循环
            state.playhead = now.start;
        } else state.playhead = k;
        node.setDirtyCanvas?.(true, false);   // 播放头只脏前景，别拖布局重算
        state.playRaf = requestAnimationFrame(tickPlayback);
    }

    function stopPlayback() {
        if (state.player && !state.player.paused) state.player.pause();
    }

    function updateCropOverlay() {
        if (!cropOverlay || !state.player) return;
        const host = cropOverlay.parentElement;
        const aspect = state.info?.width / state.info?.height || state.player.videoWidth / state.player.videoHeight || 16 / 9;
        const width = Math.min(host.clientWidth, host.clientHeight * aspect), height = width / aspect;
        Object.assign(cropOverlay.style, { width: `${width}px`, height: `${height}px`, left: `${(host.clientWidth - width) / 2}px`, top: `${(host.clientHeight - height) / 2}px` });
        cropOverlay.hidden = !state.cropEditing && !widgetOf(node, "crop")?.value;
        cropOverlay.classList.toggle("is-editing", state.cropEditing);
        const [x, y, w, h] = cropValue();
        Object.assign(cropBox.style, { left: `${x * 100}%`, top: `${y * 100}%`, width: `${w * 100}%`, height: `${h * 100}%` });
    }

    function setCrop(crop) {
        setValue(node, "crop", crop ? JSON.stringify(parseCrop(crop).map((v) => Number(v.toFixed(8)))) : "");
        remember(node);
        updateCropOverlay();
        requestRender();
        node.setDirtyCanvas?.(true, true);
    }

    function attachCropOverlay(player) {
        const host = player.parentElement;
        if (!host || host === cropOverlay?.parentElement) { updateCropOverlay(); return; }
        cropObserver?.disconnect();
        cropOverlay?.remove();
        host.classList.add("bz-ripple-video");
        cropBox = el("div", { class: "ripple-crop-box", "aria-label": "裁剪区域" });
        for (const handle of ["nw", "ne", "sw", "se"]) cropBox.append(el("span", { class: `ripple-crop-handle ${handle}`, "data-crop-handle": handle }));
        cropOverlay = el("div", { class: "ripple-crop-overlay" }, cropBox);
        host.append(cropOverlay);
        cropOverlay.addEventListener("pointerdown", (event) => {
            if (!state.cropEditing || event.button !== 0) return;
            event.preventDefault(); event.stopPropagation();
            const bounds = cropOverlay.getBoundingClientRect();
            state.cropDrag = { crop: cropValue(), handle: event.target.dataset.cropHandle || "move", x: event.clientX, y: event.clientY, width: bounds.width, height: bounds.height };
            cropOverlay.setPointerCapture(event.pointerId);
        });
        cropOverlay.addEventListener("pointermove", (event) => {
            if (!state.cropDrag) return;
            event.preventDefault(); event.stopPropagation();
            const drag = state.cropDrag;
            const preset = state.cropRatio === "Original" ? state.info.width / state.info.height : state.cropRatio === "Custom" ? null : state.cropRatio.split(":").map(Number).reduce((a, b) => a / b);
            const ratio = preset ? preset / (state.info.width / state.info.height) : null;
            // 裁剪框跟手即可：crop 只是 widget 值，不触发解码，无需防抖。
            setCrop(dragCrop(drag.crop, drag.handle, (event.clientX - drag.x) / drag.width, (event.clientY - drag.y) / drag.height, ratio));
        });
        const finish = (event) => {
            if (!state.cropDrag) return;
            event.stopPropagation(); state.cropDrag = null;
            if (cropOverlay.hasPointerCapture(event.pointerId)) cropOverlay.releasePointerCapture(event.pointerId);
        };
        cropOverlay.addEventListener("pointerup", finish);
        cropOverlay.addEventListener("pointercancel", finish);
        cropObserver = new ResizeObserver(updateCropOverlay);
        cropObserver.observe(host);
        updateCropOverlay();
    }

    function attachPlayer(player) {
        if (state.player === player) { attachCropOverlay(player); return; }
        state.player = player;
        player.autoplay = false; player.muted = true; player.loop = false; player.controls = false; player.playsInline = true;
        player.pause();
        attachCropOverlay(player);
        player.addEventListener("seeked", () => {
            if (state.pendingSeek != null) { const time = state.pendingSeek; state.pendingSeek = null; player.currentTime = time; }
        });
        player.addEventListener("loadeddata", () => {
            showFrame(base().start);
            updateCropOverlay();
        });
        player.addEventListener("emptied", () => resetSourceVisuals());
        player.style.cursor = "pointer";
        player.title = "点击播放 / 暂停选中片段（带声音）";
        player.addEventListener("click", togglePlay);
        player.addEventListener("play", () => {
            state.playing = true;
            if (!state.playRaf) state.playRaf = requestAnimationFrame(tickPlayback);
            node.setDirtyCanvas?.(true, false);
        });
        player.addEventListener("pause", () => {
            state.playing = false;
            if (state.playRaf) globalThis.cancelAnimationFrame?.(state.playRaf);
            state.playRaf = 0;
            node.setDirtyCanvas?.(true, false);
        });
        // 选区贴着源片末尾时到不了「选区尾」就先 ended：回到选区首帧接着循环，与中段行为一致。
        player.addEventListener("ended", () => {
            if (!state.info || state.info.error) return;
            player.currentTime = seekTime(base().start, state.info);
            player.play().catch(() => {});
        });
        // rAF 在后台标签页停摆；timeupdate 只当兜底边界检查，不负责画播放头。
        player.addEventListener("timeupdate", () => {
            if (!state.playing) return;
            const now = base();
            const k = gridIndexAt(player.currentTime, state.info);
            if (k >= now.start + now.length || k < now.start) player.currentTime = seekTime(now.start, state.info);
        });
    }

    const VIDEO_EXT_RE = /\.(mp4|webm|mkv|mov|avi|m4v|gif)$/i;

    async function uploadDroppedVideo(file, overlay) {
        if (!file) return;
        const isVideo = (file.type && file.type.startsWith("video/")) || VIDEO_EXT_RE.test(file.name || "");
        if (!isVideo) {
            if (overlay) {
                overlay.textContent = "仅支持视频文件（mp4 / mov / webm / mkv / avi / gif）";
                overlay.classList.add("is-show", "is-err");
                setTimeout(() => overlay.classList.remove("is-show", "is-err"), 2200);
            }
            return;
        }
        if (overlay) {
            overlay.textContent = `正在上传 ${file.name}…`;
            overlay.classList.add("is-show");
            overlay.classList.remove("is-err");
        }
        try {
            const body = new FormData();
            body.append("image", file, file.name);
            body.append("type", "input");
            body.append("overwrite", "true");
            const resp = await api.fetchApi("/upload/image", { method: "POST", body });
            if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
            const data = await resp.json();
            const filename = data.subfolder ? `${data.subfolder}/${data.name}` : data.name;
            const combo = node.widgets?.find((w) => isFileCombo(w));
            if (combo) {
                combo.options ??= {};
                combo.options.values ??= [];
                if (!combo.options.values.includes(filename)) combo.options.values.push(filename);
                combo.value = filename;
                combo.callback?.(filename, app.canvas, node);
            } else {
                fetchInfo(filename);
            }
            if (overlay) overlay.classList.remove("is-show", "is-err");
        } catch (err) {
            if (overlay) {
                overlay.textContent = `上传失败：${err?.message || err}`;
                overlay.classList.add("is-show", "is-err");
                setTimeout(() => overlay.classList.remove("is-show", "is-err"), 2600);
            }
        }
    }

    function attachDropZone(host) {
        if (!host || host._wnDropBound) return;
        host._wnDropBound = true;
        host.classList.add("bz-ripple-video");
        const overlay = el("div", { class: "ripple-drop-overlay" }, "松手上传并加载视频");
        host.append(overlay);
        let depth = 0;
        const hasFiles = (e) => Array.from(e.dataTransfer?.types || []).includes("Files");
        host.addEventListener("dragenter", (e) => {
            if (!hasFiles(e)) return;
            e.preventDefault(); e.stopPropagation();
            depth++;
            overlay.textContent = "松手上传并加载视频";
            overlay.classList.remove("is-err");
            host.classList.add("is-dragover");
        });
        host.addEventListener("dragover", (e) => {
            if (!hasFiles(e)) return;
            e.preventDefault(); e.stopPropagation();
            if (e.dataTransfer) e.dataTransfer.dropEffect = "copy";
        });
        host.addEventListener("dragleave", (e) => {
            if (!hasFiles(e)) return;
            e.preventDefault(); e.stopPropagation();
            depth = Math.max(0, depth - 1);
            if (depth === 0) host.classList.remove("is-dragover");
        });
        host.addEventListener("drop", (e) => {
            if (!hasFiles(e)) return;
            e.preventDefault(); e.stopPropagation();
            depth = 0;
            host.classList.remove("is-dragover");
            const file = e.dataTransfer?.files?.[0];
            if (file) uploadDroppedVideo(file, overlay);
        });
    }

    // ── 纵向顺序的唯一所有者 ────────────────────────────────────────────
    // 以前是三处各自做「相对」移位：面板落在当时数组的哪个位置算哪个、时间轴插到「面板
    // 当前下标」前面、预览只在「此刻它排在时间轴后面」才挪一次。结果取决于前端什么时候
    // 把原生 widget 补进数组。实测（2026-11-25 截图）：onNodeCreated 跑完数组里只有面板
    // （下标 0）⇒ 时间轴被插到 0 ⇒ 时间轴钉死在标题正下方；原生行（视频/图像/音频/
    // 时长（秒）/总帧数 五个标签）随后才到，于是标签压在时间轴上、预览掉到时间轴下面。
    // 现在只这一处写顺序，而且是绝对声明，不看「谁此刻在谁前面」：
    //   其余（原生 widget，输出口标签跟着它们）→ 预览 → 时间轴 → 参数面板 → 执行消息
    // 数组没变就早退，绝不无谓 setDirtyCanvas —— 那会引发布局重算风暴。
    // 2026-11-26：视频预览以上不留任何东西——文件下拉（video 组合框）排到预览下面，
    // 「选择文件上传」按钮直接隐藏（改为拖入视频预览窗口直接上传加载）。
    // 预览 = 带 <video> 的 DOM widget；文件下拉 = 名为 video 且没有 element 的原生 widget。
    // 绝对顺序：其余（已隐藏的参数 widget，高度 -4）→ 预览 → 文件下拉 → 时间轴 → 参数面板 → 执行消息
    const isPreview = (w) => Boolean(w && (w.element?.querySelector?.("video") || w.type === "video" || w.name === "videopreview"));
    const isFileCombo = (w) => Boolean(w && w.name === "video" && !w.element && w.type !== "video");
    const isUpload = (w) => Boolean(w && (w.name === "upload" || (w.type === "button" && /upload|上传/i.test(`${w.name} ${w.label || ""}`))));
    function normalizeOrder() {
        const list = node.widgets;
        if (!list?.length) return;
        const wanted = [];
        const take = (widget) => { if (widget && !wanted.includes(widget)) wanted.push(widget); };
        const preview = list.find(isPreview);
        const uploadBtn = list.find((w) => isUpload(w) && w !== preview);
        if (uploadBtn) hideWidget(uploadBtn);
        take(preview);
        take(list.find((w) => isFileCombo(w) && w !== preview));
        for (const name of ["ripple_timeline", "ripple_panel", "ripple_messages"]) take(list.find((w) => w?.name === name));
        if (!wanted.length) return;
        const next = [...list.filter((w) => !wanted.includes(w)), ...wanted];
        for (let i = 0; i < next.length; i++) {
            if (list[i] !== next[i]) {
                list.splice(0, list.length, ...next);
                node.setDirtyCanvas?.(true, true);
                return;
            }
        }
    }
    // 原生 widget 是「节点建好之后」才由前端补进来的（前端没有 afterNodeCreated 钩子，
    // 源码图 0 命中），所以不能靠某个时机去「等它建完」—— 它落地本身就是触发器。
    const prevAddWidget = typeof node.addWidget === "function" ? node.addWidget : null;
    if (prevAddWidget) {
        node.addWidget = function (...args) {
            const added = prevAddWidget.apply(this, args);
            normalizeOrder();
            return added;
        };
    }

    function sizePreview(widget) {
        if (widget._wnRippleSized) return;
        widget._wnRippleSized = true;
        queueMicrotask(() => {
            widget.computeLayoutSize = () => {
                const video = state.player;
                const aspect = video?.videoWidth && video.videoHeight ? video.videoWidth / video.videoHeight : 16 / 9;
                const margin = widget.margin ?? 10;
                const height = Math.max(120, Math.min(260, (node.size[0] - 2 * margin) / aspect)) + 2 * margin;
                return { minHeight: height, maxHeight: height, minWidth: 0 };
            };
            applyHeight();
            node.setDirtyCanvas?.(true, true);
        });
    }

    // The core video_upload combo adds a "video" DOM widget with a <video>; take it over.
    const addDOMWidget = node.addDOMWidget;
    node.addDOMWidget = function (name, type, element) {
        const widget = addDOMWidget.apply(this, arguments);
        if (type === "video") {
            attachDropZone(element);
            const grab = () => {
                const player = element.querySelector?.("video") ?? (element.tagName === "VIDEO" ? element : null);
                if (!player) return;
                attachPlayer(player);
                sizePreview(widget);
            };
            const observer = new MutationObserver(grab);
            observer.observe(element, { childList: true, subtree: true });
            state.previewObservers.push(observer);
            grab();
            normalizeOrder();
        }
        return widget;
    };
    const findExisting = () => {
        for (const widget of node.widgets ?? []) {
            if (widget.element && (widget.type === "video" || widget.element.querySelector?.("video"))) {
                attachDropZone(widget.element);
            }
            const player = widget.element?.querySelector?.("video");
            if (player) { attachPlayer(player); sizePreview(widget); normalizeOrder(); }
        }
    };

    // ── 源片信息：换素材 / 恢复时取，绝不在 draw 里发请求 ─────────────────
    function fetchInfo(video, attempt = 0) {
        if (state.removed) return;
        const request = ++state.request;
        state.video = video;
        state.info = null;
        resetSourceVisuals();
        state.view = { start: 0, frames: 0 };
        requestRender();
        if (!video) return;
        api.fetchApi(`/banzhang/ripple/info?video=${encodeURIComponent(video)}`)
            .then(async (response) => ({ ok: response.ok, data: await response.json().catch(() => ({})) }))
            .catch(() => ({ ok: false, data: { error: "连不上 ComfyUI 后端。" } }))
            .then(({ ok, data }) => {
                if (request !== state.request || state.removed) return;
                if (!ok && attempt < 8) {
                    setTimeout(() => { if (request === state.request) fetchInfo(video, attempt + 1); }, 300 * (attempt + 1));
                    return;
                }
                state.info = ok ? data : { error: data.error || "读不出这个视频。" };
                if (!state.info.error) {
                    restoreView();
                    loadThumbs();
                    if (state.info.audio) loadWave();
                }
                remember(node);
                requestRender();
                findExisting();
                updateCropOverlay();
            });
    }

    function restoreView() {
        const saved = node.properties?.[V_KEY];
        const now = base();
        if (Array.isArray(saved) && saved.length === 2 && now.available) {
            const next = clampView(now.available, saved[0], saved[1]);
            if (next.frames < now.available) state.view = next;
        }
    }

    // ── 面板（DOM）：高度由实测推导，不做「只增不减」的增量补偿 ──────────
    const panel = el("div", { class: "bz-ripple-panel" });
    const content = el("div", { class: "ripple-content" });
    panel.append(content);

    // ── 面板控件（Apple HIG 语言）：分段控件代替下拉、步进器按 H3 网格一格一格走 ──
    // 分段控件：选项 ≤5 个时一眼看全，比下拉少一次点击；用 button + aria-checked，键盘可达。
    function segmented(key, items, selected, onPick, label) {
        return el("div", { class: "ripple-seg", role: "radiogroup", "aria-label": label || key },
            ...items.map(([value, text]) => {
                const on = String(value) === String(selected);
                return el("button", {
                    type: "button", role: "radio", class: on ? "ripple-seg-item is-on" : "ripple-seg-item",
                    "aria-checked": on ? "true" : "false", "data-ripple-focus": `${key}-${value}`,
                    onclick: () => onPick(value),
                }, text);
            }));
    }

    function field(title, ...children) {
        return el("div", { class: "ripple-field" }, el("span", { class: "ripple-label" }, title), ...children);
    }

    function summaryCard(now, canvas, sourceLimited) {
        const chip = (text, extra = "") => el("span", { class: `ripple-chip${extra}` }, text);
        const shortened = now.requested > now.length;
        return el("div", { class: "ripple-summary" },
            el("div", { class: "ripple-summary-time" },
                el("strong", {}, (now.length / FPS).toFixed(2)), el("span", {}, "秒"),
                now.available >= H3_MIN_FRAMES ? el("button", {
                    type: "button", class: "ripple-btn", "data-ripple-focus": "full-range",
                    onclick: () => {
                        state.dragPreview = null;
                        setValue(node, "duration", 0);
                        setValue(node, "window_start", 0);
                        remember(node); syncPreviewFrame(); requestRender(); node.setDirtyCanvas?.(true, true);
                    },
                }, "全片") : null,
                shortened ? chip("已自动缩短", " is-warn") : null),
            el("div", { class: "ripple-chips" },
                chip(`${now.length} 帧`), chip(`${FPS} fps`),
                chip(`${canvas.width} × ${canvas.height}`),
                chip(`${(canvas.width * canvas.height / 1e6).toFixed(2)} MP`),
                sourceLimited ? chip("受源片尺寸限制", " is-muted") : null));
    }

    function sourceInfoCard() {
        const info = state.info;
        if (!info || info.error) return null;
        const fpsVal = Number(info.fps) || 0;
        const fpsText = fpsVal ? `${Number.isInteger(fpsVal) ? fpsVal : fpsVal.toFixed(2)} fps` : "未知";
        const durVal = Number(info.duration) || 0;
        const durText = `${durVal.toFixed(2)} 秒`;
        const rawFrames = fpsVal && durVal ? Math.round(durVal * fpsVal) : (Number(info.grid_frames) || 0);
        const gridN = Number(info.grid_frames) || 0;
        const framesText = (gridN && Math.abs(rawFrames - gridN) > 1)
            ? `${rawFrames} 帧 (24p: ${gridN})`
            : `${rawFrames} 帧`;
        const item = (k, v) => el("div", { class: "ripple-info-item" },
            el("span", { class: "ripple-info-k" }, k),
            el("span", { class: "ripple-info-v" }, v));
        return el("div", { class: "ripple-source-info" },
            el("div", { class: "ripple-source-head" },
                el("span", { class: "ripple-label" }, "源视频参数"),
                el("span", { class: "ripple-chip" }, info.audio ? "有音轨" : "无音轨")),
            el("div", { class: "ripple-info-grid" },
                item("尺寸", `${info.width} × ${info.height}`),
                item("帧率", fpsText),
                item("总时长", durText),
                item("总帧数", framesText)));
    }

    function callout(text) {
        return el("div", { class: "ripple-callout", role: "status" }, el("span", { class: "ripple-callout-icon" }, "!"), el("span", {}, text));
    }

    function sizingControls(now, canvas) {
        const value = Number(widgetOf(node, "megapixels")?.value) || 0.25;
        const outputWidth = Number(widgetOf(node, "output_width")?.value) || 0;
        const outputHeight = Number(widgetOf(node, "output_height")?.value) || 0;
        const srcRect = canvas?.source_rect;
        const srcW = srcRect ? srcRect[2] : (state.info?.width || 0);
        const srcH = srcRect ? srcRect[3] : (state.info?.height || 0);
        const sourceMP = srcW && srcH ? Math.max(0.01, Number(((srcW * srcH) / 1_000_000).toFixed(4))) : 0;
        const isSource = Boolean(sourceMP && Math.abs(value - sourceMP) < 0.002 && ![0.25, 0.5, 1].includes(value));
        const preset = outputWidth && outputHeight ? "custom"
            : [0.25, 0.5, 1].includes(value) ? String(value) : (isSource ? "source" : "custom");
        const size = field("输出分辨率", segmented("size",
            [["0.25", "0.25 MP"], ["0.5", "0.5 MP"], ["1", "1 MP"], ["source", "原始尺寸"], ["custom", "自定义"]],
            state.customMP ? "custom" : preset, (picked) => {
                if (picked === "custom") { state.customMP = true; requestRender(); }
                else if (picked === "source") {
                    state.customMP = false;
                    if (sourceMP > 0) changeSetting("megapixels", sourceMP);
                } else { state.customMP = false; changeSetting("megapixels", Number(picked)); }
            }, "输出分辨率"));
        if (state.customMP || preset === "custom") {
            const customSize = el("input", {
                type: "text", value: outputWidth && outputHeight ? `${outputWidth}×${outputHeight}` : `${value} MP`,
                "aria-label": "自定义输出尺寸", "data-ripple-focus": "custom-size",
                placeholder: "0.65 MP 或 640×960",
                onchange: (event) => {
                    const raw = event.target.value.trim();
                    const bounds = /^(\d+)\s*[x×*]\s*(\d+)$/i.exec(raw);
                    const area = /^((?:\d+(?:\.\d+)?|\.\d+))\s*(?:mp)?$/i.exec(raw);
                    if (bounds && bounds.slice(1).every((part) => Number(part) > 0 && Number(part) <= 16384)) {
                        setValue(node, "output_width", Number(bounds[1]));
                        changeSetting("output_height", Number(bounds[2]));
                    } else if (area && Number(area[1]) >= 0.001 && Number(area[1]) <= 268.435456) {
                        changeSetting("megapixels", Number(area[1]));
                    } else {
                        event.target.setCustomValidity("填写 0.65 MP 或 640×960 这样的尺寸。");
                        event.target.reportValidity();
                    }
                },
                oninput: (event) => event.target.setCustomValidity(""),
            });
            customSize.addEventListener("keydown", (event) => {
                event.stopPropagation();
                if (event.key === "Enter") customSize.blur();
            });
            size.append(el("div", { class: "ripple-number" }, customSize));
        }
        const cropped = Boolean(widgetOf(node, "crop")?.value);
        const framing = field("原片裁剪", segmented("framing", [["original", "原始画面"], ["crop", "手动裁剪"]],
            cropped ? "crop" : "original", (picked) => {
                if ((picked === "crop") === cropped) return;
                state.cropEditing = picked === "crop";
                setCrop(state.cropEditing ? cropValue() : null);
            }, "原片裁剪"));
        if (cropped) {
            const controls = el("div", { class: "ripple-actions" }, el("button", {
                type: "button", class: state.cropEditing ? "ripple-btn is-primary" : "ripple-btn",
                "data-ripple-focus": "crop-edit",
                onclick: () => { state.cropEditing = !state.cropEditing; updateCropOverlay(); requestRender(); },
            }, state.cropEditing ? "完成" : "在预览上调整裁剪框"));
            if (state.cropEditing) controls.append(segmented("crop-aspect",
                ["Original", "16:9", "9:16", "1:1", "Custom"].map((item) => [item, CROP_LABELS[item]]),
                state.cropRatio, (picked) => {
                    state.cropRatio = picked;
                    if (picked !== "Custom") {
                        const source = state.info.width / state.info.height;
                        const ratio = picked === "Original" ? source : picked.split(":").map(Number).reduce((a, b) => a / b);
                        setCrop(cropForAspect(source, ratio));
                    } else requestRender();
                }, "裁剪宽高比"));
            framing.append(controls);
        }
        const config = settings();
        const uncapped = safeGeometry({ allow_upscale: true });
        const sourceLimited = !config.allow_upscale && !uncapped.error
            && (uncapped.width > canvas.width || uncapped.height > canvas.height);
        const group = el("div", { class: "ripple-sizing" }, summaryCard(now, canvas, sourceLimited), sourceInfoCard());
        if (now.requested > now.length) group.append(callout(
            `此处只放得下 ${now.length} 帧（你要 ${(now.requested / FPS).toFixed(2)} 秒）；源片剩 ${((now.available - now.intent) / FPS).toFixed(2)} 秒，往左挪可以保住长度。`));
        if (now.short) group.append(callout("源片按 24fps 不足 5 帧，H3 至少需要 5 帧，换一段更长的素材。"));
        group.append(el("div", { class: "ripple-settings" }, size, framing));
        return group;
    }

    function renderPanel() {
        const now = base();
        const focusKey = panel.contains(document.activeElement) ? document.activeElement?.dataset.rippleFocus : null;
        content.replaceChildren();
        if (!state.info || state.info.error) {
            content.append(el("div", { class: "ripple-empty" },
                el("strong", {}, state.info?.error ? "视频不可用" : "先准备一段短视频"),
                el("span", {}, state.info?.error ?? "在上方上传视频，拖时间轴选好片段。")));
            applyHeight();
            return;
        }
        const canvas = geometry();
        if (!canvas) {
            content.append(el("div", { class: "ripple-empty" },
                el("strong", {}, "输出尺寸参数有误"),
                el("span", { class: "ripple-meta is-warn" }, "⚠ " + safeGeometry().error)));
            applyHeight();
            return;
        }
        content.append(sizingControls(now, canvas));
        updateCropOverlay();
        applyHeight();
        if (focusKey) panel.querySelector(`[data-ripple-focus="${focusKey}"]`)?.focus({ preventScroll: true });
    }

    const panelWidget = node.addDOMWidget?.("ripple_panel", "div", panel, { serialize: false, hideOnZoom: false });
    if (panelWidget) {
        // 双通道：旧 litegraph 走 computeSize，v2 VueNodes 走 getMinHeight/getMaxHeight。
        panelWidget.options = Object.assign({}, panelWidget.options, {
            getMinHeight: () => state.panelHeight, getMaxHeight: () => state.panelHeight,
        });
    }

    // 高度是纯推导值：面板实测高 + 其余 widget → node.computeSize()，可增可减。
    // 这里删掉两笔「固定像素补偿」：
    // ① node.size[1] + (新高 - 旧高) 的增量补偿（上一轮删的）；
    // ② state.userPad —— 把用户拖边角多拉的高度记下来再加回去。它跟 ① 是同一个错误：
    //    拽过一次就把那截空白永久钉住，面板背景（#18181b）铺满富余 → 画面下面一大片黑
    //    （2026-11-24 截图实测约 250px：按常量反推节点声明高 889，内容推导只有 528）。
    //    宽度是唯一记忆的真值，高度一律跟随内容。
    function applyHeight() {
        const measured = content.offsetHeight;
        if (measured) state.panelHeight = measured + 16;
        if (panelWidget) panelWidget.computeSize = (width) => [width ?? innerWidth(), state.panelHeight];
        const size = node.computeSize?.();
        if (!size || !node.size) return;
        if (Math.abs(size[1] - node.size[1]) > 1) node.setSize?.([node.size[0], size[1]]);
        node.setDirtyCanvas?.(true, true);
    }

    // 宽度是唯一记忆的真值（460 起步：时间轴要放得下缩略图条）。
    const wantWidth = () => clamp(Number(node.properties?.[W_KEY]) || DEFAULT_W, MIN_W, 4096);
    const panelObserver = new ResizeObserver(() => requestAnimationFrame(applyHeight));
    panelObserver.observe(content);

    // ── 时间轴（canvas）：缩略图 + 波形 + 可缩放视图 ────────────────────
    const widget = {
        name: "ripple_timeline", type: "bz_ripple_timeline", value: "", serialize: false, options: { serialize: false },
        computeSize: (width) => [width ?? innerWidth(), HEIGHT],   // 框占满，绘制只画到 trackWidth()
        draw(ctx, _node, width, y) {
            if (!state.player) findExisting();
            this._y = y;
            const now = base();
            const view = viewOf(now.available);
            const layout = makeLayout(MARGIN, trackWidth(), view);
            this._layout = layout; this._view = view; this._handles = null; this._bar = null;
            const right = layout.left + layout.width;
            const t = theme();
            const ready = Boolean(state.info && !state.info.error);
            ctx.save();
            // litegraph 调 draw 时不替 widget 平移坐标系：下面所有 *_TOP 都是「相对本 widget 顶」的，
            // 必须平移到 y。以前这里漏了，时间轴只有排在第 0 行才碰巧画对 —— 一旦排到预览之下，
            // 就仍画在标题正下方（盖在预览上方），原位置留一片空白（2026-11-26 截图实测）。
            ctx.translate(0, y);
            ctx.textBaseline = "middle";
            state.buttons = [];

            // ── 第一行：▶ 播放键 · 选区时码 · 时长胶囊 ──
            const headMid = HEAD_TOP + HEAD_H / 2;
            let textX = MARGIN;
            if (ready && state.player) { drawPlayButton(ctx, MARGIN, HEAD_TOP, HEAD_H, t); textX += HEAD_H + 8; }
            const range = ready && now.length
                ? `${timecode(now.start / FPS)} – ${timecode((now.start + now.length) / FPS)}` : "选取片段";
            ctx.font = font(13, 600); ctx.fillStyle = t.text; ctx.textAlign = "left";
            const rangeW = ctx.measureText(range).width;
            ctx.fillText(range, textX, headMid);
            if (ready && now.length) {
                const shortened = now.requested > now.length;
                const pill = `${(now.length / FPS).toFixed(2)} 秒 · ${now.length} 帧${shortened ? " · 已缩短" : ""}`;
                ctx.font = font(11, 500);
                const pillW = ctx.measureText(pill).width + 16, pillH = HEAD_H - 6;
                if (textX + rangeW + 10 + pillW <= right) {     // 窄了就不画，绝不压住时码
                    ctx.fillStyle = shortened ? "rgba(255, 159, 10, 0.18)" : UI.fill;
                    roundRect(ctx, right - pillW, HEAD_TOP + 3, pillW, pillH, pillH / 2); ctx.fill();
                    ctx.fillStyle = shortened ? UI.warn : t.muted; ctx.textAlign = "center";
                    ctx.fillText(pill, right - pillW / 2, headMid + 0.5);
                }
            }

            if (!ready) {
                // 空态 / 读取中 / 出错：画一条占位胶片带，把状态写在带里（不要只剩一行小字）。
                ctx.fillStyle = t.track;
                roundRect(ctx, layout.left, BAND_TOP, layout.width, BAND_H, FRAME_R); ctx.fill();
                ctx.textAlign = "center"; ctx.font = font(12, 500);
                const text = state.info?.error ? `⚠ ${state.info.error}`
                    : state.video ? "正在读取视频…" : "选择或上传一段视频，时间轴会出现在这里";
                ctx.fillStyle = state.info?.error ? UI.error : t.muted;
                ctx.fillText(text, layout.left + layout.width / 2, BAND_TOP + BAND_H / 2, layout.width - 24);
                ctx.restore();
                return;
            }

            // 缩放只走 Ctrl/⌘+滚轮、+/- 键和下方滚动条（工具行已按用户要求去掉）。
            const zoomed = view.frames < now.available - 0.5;

            const waveOn = Boolean(state.wave?.audio && state.wave.peaks?.length);
            const thumbBand = waveOn ? THUMB_H : BAND_H;

            // ── 刻度 ──
            const step = tickStep(view.frames / FPS, layout.width);
            ctx.fillStyle = t.muted; ctx.textAlign = "center"; ctx.font = font(10, 500);
            const first = Math.ceil(view.start / FPS / step) * step;
            for (let s = first; s <= (view.start + view.frames) / FPS + 1e-6; s += step) {
                const x = Math.round(layout.x(s * FPS)) + 0.5;
                if (x < layout.left - 1 || x > right + 1) continue;
                ctx.fillRect(Math.min(x, right - 1), BAND_TOP - 4, 1, 3);
                ctx.fillText(timecode(s).replace(/\.00$/, ""), clamp(x, layout.left + 16, right - 16), TICK_TOP + TICK_H / 2);
            }

            // ── 胶片带（圆角裁切）：缩略图 + 波形 + 选区外压暗 ──
            const sx = layout.x(now.start), ex = layout.x(now.start + now.length);
            ctx.save();
            roundRect(ctx, layout.left, BAND_TOP, layout.width, BAND_H, FRAME_R); ctx.clip();
            ctx.fillStyle = t.track;
            ctx.fillRect(layout.left, BAND_TOP, layout.width, BAND_H);
            ctx.save();
            ctx.beginPath(); ctx.rect(layout.left, BAND_TOP, layout.width, thumbBand); ctx.clip();
            drawThumbs(ctx, layout, view, now, thumbBand, t);
            ctx.restore();
            if (waveOn) {
                ctx.fillStyle = "rgba(0, 0, 0, 0.28)";
                ctx.fillRect(layout.left, BAND_TOP + thumbBand, layout.width, WAVE_H);
                drawWave(ctx, layout, view, WAVE_H, t);
            }
            const dimL = clamp(sx, layout.left, right), dimR = clamp(ex, layout.left, right);
            ctx.fillStyle = UI.dim;
            if (dimL > layout.left) ctx.fillRect(layout.left, BAND_TOP, dimL - layout.left, BAND_H);
            if (dimR < right) ctx.fillRect(dimR, BAND_TOP, right - dimR, BAND_H);
            ctx.restore();

            // ── 黄色裁剪框 + ‹ › 把手 ──
            this._handles = drawTrimFrame(ctx, layout, sx, ex, Boolean(state.drag && state.drag.kind !== "bar"));

            // ── 播放头：播放中 / 拖动预览时出现 ──
            if (state.playhead != null && (state.playing || (state.drag && state.drag.kind !== "bar"))) {
                const px = clamp(Math.round(layout.x(state.playhead + 0.5)), layout.left + 1, right - 1);
                if (state.playhead >= view.start && state.playhead <= view.start + view.frames) {
                    ctx.fillStyle = "rgba(0, 0, 0, 0.35)";
                    ctx.fillRect(px - 2, BAND_TOP - 1, 4, BAND_H + 2);
                    ctx.fillStyle = UI.playhead;
                    ctx.fillRect(px - 1, BAND_TOP - 1, 2, BAND_H + 2);
                }
            }

            // ── 滚动指示条（只在放大后出现）──
            if (zoomed) {
                ctx.fillStyle = UI.fill;
                roundRect(ctx, layout.left, BAR_TOP, layout.width, BAR_H, BAR_H / 2); ctx.fill();
                const ratio = view.frames / Math.max(1, now.available);
                const barW = Math.max(28, layout.width * ratio);
                const barX = layout.left + (layout.width - barW) * (view.start / Math.max(1, now.available - view.frames));
                ctx.fillStyle = state.drag?.kind === "bar" ? "rgba(255, 255, 255, 0.62)" : "rgba(255, 255, 255, 0.36)";
                roundRect(ctx, barX, BAR_TOP, barW, BAR_H, BAR_H / 2); ctx.fill();
                this._bar = { x: barX, w: barW };
            }

            // ── 提示行兼状态行：info / 波形失败把原因顶上来（缩略图失败另有带内红字）──
            ctx.textAlign = "left"; ctx.font = font(11, 400);
            const problem = state.info?.error || state.waveError;
            ctx.fillStyle = problem ? UI.error : t.muted;
            ctx.fillText(problem ? `⚠ ${String(problem).slice(0, 90)}`
                : "拖黄色把手改时长 · 拖中间挪位置 · Ctrl/⌘+滚轮缩放（双击滚动条还原）· ▶ 试听",
                MARGIN, HINT_TOP + 7, layout.width);
            ctx.restore();
        },
        mouse(event, pos) {
            const layout = this._layout, view = this._view;
            if (!layout || !view) return false;
            const localY = pos[1] - (this._y ?? 0);
            const type = event.type;
            const isDown = type === "pointerdown" || type === "mousedown";
            if (isDown) {
                const hit = state.buttons.find((b) => pos[0] >= b.x && pos[0] <= b.x + b.w
                    && localY >= b.y - 3 && localY <= b.y + b.h + 3);
                if (hit) { hit.run(); node.setDirtyCanvas?.(true, false); return true; }
            }
            if (!state.info || state.info.error) return false;
            const now = base();
            const right = layout.left + layout.width;
            const dbl = isDown && inBarHit(localY) && performance.now() - (state.barDownAt || 0) < 350;
            const inBand = localY >= BAND_TOP - 6 && localY <= BAND_TOP + BAND_H + 6;
            const inBar = this._bar && localY >= BAR_TOP - 6 && localY <= BAR_TOP + BAR_H + 6;

            if (isDown) {
                if (inBar) {
                    if (dbl) { state.barDownAt = 0; setView({ start: 0, frames: now.available }); return true; }
                    state.barDownAt = performance.now();
                    // 记下「按下点距游标左缘」，后续平移才不会一按就跳。
                    state.drag = { kind: "bar", grab: clamp(pos[0] - this._bar.x, 0, this._bar.w) };
                    node.setDirtyCanvas?.(true, false);
                    return true;
                }
                if (!inBand) return false;
                stopPlayback();                       // 动手改选区时停掉试听，免得声音和画面打架
                const edge = pickEdge(this._handles, pos[0]);
                if (edge) {
                    state.drag = { kind: "resize", edge, before: { start: now.start, length: now.length } };
                    scrubTo(edge === "left" ? now.start : now.start + now.length - 1);
                } else if (hitTest(pos[0], layout, now.start, now.length) === "window") {
                    state.drag = { kind: "window", grab: layout.frame(pos[0]) - now.start };
                    scrubTo(now.start);
                } else {
                    // 点空白处：片段以落点为中心跳过去 —— 只画预览，松手才写 widget（同拖拽口径）。
                    const half = Math.floor(now.length / 2);
                    const start = clamp(Math.round(layout.frame(pos[0])) - half, 0, Math.max(0, now.available - now.length));
                    state.dragPreview = { start, length: now.length };
                    state.drag = { kind: "window", grab: half };
                    scrubTo(start);
                }
                node.setDirtyCanvas?.(true, false);
                return true;
            }
            if (type === "pointermove" || type === "mousemove") {
                if (!state.drag) return false;
                if (state.drag.kind === "bar") {
                    const span = Math.max(1, now.available - view.frames);
                    const ratio = clamp((pos[0] - layout.left - state.drag.grab) / Math.max(1, layout.width - this._bar.w), 0, 1);
                    setView({ start: ratio * span, frames: view.frames });
                    return true;
                }
                // 放大后拖到带子两端：视图自动跟着平移，不用松手去拖滚动条。
                if (view.frames < now.available - 0.5) {
                    const edgeZone = 14;
                    const push = pos[0] < layout.left + edgeZone ? -1 : pos[0] > right - edgeZone ? 1 : 0;
                    if (push) setView({ start: view.start + push * Math.max(1, view.frames * 0.025), frames: view.frames });
                }
                const frame = layout.frame(clamp(pos[0], layout.left, right));
                // 拖拽只更新本地预览：写 widget 会让 autoqueue 每挪一像素重解码整窗。
                if (state.drag.kind === "resize") {
                    const before = state.drag.before;
                    state.dragPreview = resizeWindow(now.available, before.start, before.length, state.drag.edge, Math.round(frame));
                    scrubTo(state.drag.edge === "left" ? state.dragPreview.start
                        : state.dragPreview.start + state.dragPreview.length - 1);
                } else if (state.drag.kind === "window") {
                    const next = clamp(Math.round(frame - state.drag.grab), 0, Math.max(0, now.available - now.length));
                    state.dragPreview = { start: next, length: now.length };
                    scrubTo(next);
                }
                node.setDirtyCanvas?.(true, false);
                return true;
            }
            if (type === "pointerup" || type === "mouseup") {
                const drag = state.drag;
                state.drag = null;
                if (!drag) return false;
                const preview = state.dragPreview;
                state.dragPreview = null;
                if (drag.kind === "resize" && preview) commitResize(preview.start, preview.length);
                else if (drag.kind === "window" && preview) commitMove(preview.start);
                else { syncPreviewFrame(); requestRender(); }
                node.setDirtyCanvas?.(true, false);
                return true;
            }
            return false;
        },
    };

    const inBarHit = (localY) => localY >= BAR_TOP - 6 && localY <= BAR_TOP + BAR_H + 6;

    function focusView(now) {
        const pad = Math.max(H3_MIN_FRAMES, Math.round(now.length * 0.35));
        return { start: now.start - pad, frames: now.length + pad * 2 };
    }

    // 工具行 − / + ：以播放头（播放中）或选区中心为锚点缩放，选区不会被甩出视野。
    function zoomBy(scale) {
        const now = base();
        if (!now.available) return;
        const view = viewOf(now.available);
        const anchor = state.playing && state.playhead != null ? state.playhead : now.start + now.length / 2;
        setView(viewForZoom(now.available, view, anchor, view.frames * scale));
    }

    // 把手命中：把手本体 ±4px；两只把手挤在一起时取离指针更近的那只。
    function pickEdge(handles, x) {
        if (!handles) return null;
        const pad = 4;
        const near = (hx) => x >= hx - pad && x <= hx + HANDLE_W + pad;
        const L = handles.leftVis && near(handles.lx), R = handles.rightVis && near(handles.rx);
        if (L && R) return Math.abs(x - (handles.lx + HANDLE_W / 2)) <= Math.abs(x - (handles.rx + HANDLE_W / 2)) ? "left" : "right";
        return L ? "left" : R ? "right" : null;
    }

    // iOS「照片」裁剪框：上下 2px 黄边 + 两侧 10px 黄把手（外侧圆角、内刻 ‹ ›）。
    // 选区够宽时把手画在选区里面；太窄（全片视图看长片里的一小段）就翻到外面，
    // 保证再窄也有两只抓得住的把手。所有坐标夹在绘图区内，绝不伸进右侧输出口标签栏。
    function drawTrimFrame(ctx, layout, sx, ex, active) {
        const left = layout.left, right = left + layout.width;
        const leftVis = sx >= left - 0.5 && sx <= right + 0.5;
        const rightVis = ex >= left - 0.5 && ex <= right + 0.5;
        const narrow = ex - sx < HANDLE_W * 2 + 6;
        const lx = clamp(narrow ? sx - HANDLE_W : sx, left, right - HANDLE_W);
        const rx = clamp(narrow ? ex : ex - HANDLE_W, left, right - HANDLE_W);
        const x0 = clamp(leftVis ? lx : sx, left, right), x1 = clamp(rightVis ? rx + HANDLE_W : ex, left, right);
        ctx.fillStyle = active ? "#FFE34D" : UI.trim;
        if (x1 > x0) {
            ctx.fillRect(x0, BAND_TOP, x1 - x0, 2);
            ctx.fillRect(x0, BAND_TOP + BAND_H - 2, x1 - x0, 2);
        }
        const mid = BAND_TOP + BAND_H / 2;
        const chevron = (cx, dir) => {
            ctx.beginPath();
            ctx.moveTo(cx + 2 * dir, mid - 5); ctx.lineTo(cx - 2 * dir, mid); ctx.lineTo(cx + 2 * dir, mid + 5);
            ctx.stroke();
        };
        ctx.strokeStyle = UI.trimInk; ctx.lineWidth = 2; ctx.lineCap = "round"; ctx.lineJoin = "round";
        if (leftVis) {
            ctx.fillStyle = active ? "#FFE34D" : UI.trim;
            sideRoundRect(ctx, lx, BAND_TOP, HANDLE_W, BAND_H, FRAME_R, "left"); ctx.fill();
            chevron(lx + HANDLE_W / 2, 1);
        }
        if (rightVis) {
            ctx.fillStyle = active ? "#FFE34D" : UI.trim;
            sideRoundRect(ctx, rx, BAND_TOP, HANDLE_W, BAND_H, FRAME_R, "right"); ctx.fill();
            chevron(rx + HANDLE_W / 2, -1);
        }
        return { lx, rx, leftVis, rightVis };
    }

    function drawPlayButton(ctx, x, y, size, t) {
        ctx.fillStyle = state.playing ? UI.fillOn : UI.fill;
        roundRect(ctx, x, y, size, size, size / 2); ctx.fill();
        ctx.fillStyle = t.text;
        const cx = x + size / 2, cy = y + size / 2;
        if (state.playing) {
            ctx.fillRect(cx - 4, cy - 5, 3, 10);
            ctx.fillRect(cx + 1, cy - 5, 3, 10);
        } else {
            ctx.beginPath();
            ctx.moveTo(cx - 3, cy - 6); ctx.lineTo(cx + 6, cy); ctx.lineTo(cx - 3, cy + 6);
            ctx.closePath(); ctx.fill();
        }
        state.buttons.push({ x, y, w: size, h: size, run: togglePlay });
    }

    // 胶囊分段控件（canvas 版）：选中段是浮起的浅色胶囊。返回总宽度。
    function drawSegmented(ctx, x, y, h, items, t) {
        const segW = 44, w = segW * items.length;
        ctx.fillStyle = UI.fill;
        roundRect(ctx, x, y, w, h, h / 2); ctx.fill();
        items.forEach(([label, run, on], i) => {
            const sx = x + i * segW;
            if (on) { ctx.fillStyle = UI.fillOn; roundRect(ctx, sx + 2, y + 2, segW - 4, h - 4, (h - 4) / 2); ctx.fill(); }
            ctx.fillStyle = on ? t.text : t.muted; ctx.textAlign = "center"; ctx.font = font(11, on ? 600 : 500);
            ctx.fillText(label, sx + segW / 2, y + h / 2 + 0.5);
            state.buttons.push({ x: sx, y, w: segW, h, run });
        });
        ctx.textAlign = "left";
        return w;
    }

    function drawRoundButton(ctx, x, y, size, text, t, run) {
        ctx.fillStyle = UI.fill;
        roundRect(ctx, x, y, size, size, size / 2); ctx.fill();
        ctx.fillStyle = t.text; ctx.textAlign = "center"; ctx.font = font(13, 500);
        ctx.fillText(text, x + size / 2, y + size / 2 + 0.5);
        ctx.textAlign = "left";
        state.buttons.push({ x, y, w: size, h: size, run });
    }

    function roundRect(ctx, x, y, w, h, r) {
        const rr = Math.max(0, Math.min(r, h / 2, w / 2));
        ctx.beginPath();
        ctx.moveTo(x + rr, y);
        ctx.arcTo(x + w, y, x + w, y + h, rr);
        ctx.arcTo(x + w, y + h, x, y + h, rr);
        ctx.arcTo(x, y + h, x, y, rr);
        ctx.arcTo(x, y, x + w, y, rr);
        ctx.closePath();
    }

    // 只在一侧带圆角的矩形（把手外侧圆、内侧直，贴着上下黄边）。
    function sideRoundRect(ctx, x, y, w, h, r, side) {
        const rr = Math.max(0, Math.min(r, h / 2, w));
        ctx.beginPath();
        if (side === "left") {
            ctx.moveTo(x + w, y);
            ctx.lineTo(x + w, y + h);
            ctx.lineTo(x + rr, y + h);
            ctx.arcTo(x, y + h, x, y, rr);
            ctx.arcTo(x, y, x + w, y, rr);
        } else {
            ctx.moveTo(x, y);
            ctx.lineTo(x + w - rr, y);
            ctx.arcTo(x + w, y, x + w, y + h, rr);
            ctx.arcTo(x + w, y + h, x, y + h, rr);
            ctx.lineTo(x, y + h);
        }
        ctx.closePath();
    }

    // 等比覆盖绘制：缩放后格数不够细时会糊，但绝不把画面压扁（雪碧图是按源片
    // 宽高比出的，压扁了时间轴就对不上预览画面）。
    function drawThumbs(ctx, layout, view, now, band, t) {
        const slot = state.thumbs;
        const errText = slot?.error || state.thumbError;
        // 换档空窗（拖宽 / 缩放后新条还在路上）：拿上一张真画面垫着，别把整条抹成灰底。
        // 出错时不垫 —— 垫图会把「失败」盖住，⚠ 原因必须看得见。
        const carry = (!slot?.ready && !errText && state.thumbCarry?.naturalWidth) ? state.thumbCarry : null;
        const image = (slot?.ready && slot.image?.naturalWidth) ? slot.image : carry;
        if (!image) {
            ctx.fillStyle = t.track;
            ctx.fillRect(layout.left, BAND_TOP, layout.width, band);
            ctx.fillStyle = errText ? UI.error : t.muted;
            ctx.font = font(11, 500); ctx.textAlign = "left";
            // 出错必须写在地上：只有一句「生成中」的话，用户和 AI 都分不清是慢还是坏了。
            ctx.fillText(errText ? `⚠ ${errText}` : "缩略图生成中…",
                layout.left + 18, BAND_TOP + band / 2, layout.width - 36);
            return;
        }
        const iw = image.naturalWidth, ih = image.naturalHeight;
        const sx = (view.start / Math.max(1, now.available)) * iw;
        const sw = Math.max(1, (view.frames / Math.max(1, now.available)) * iw);
        const dx = layout.left, dy = BAND_TOP, dw = layout.width, dh = band;
        let csx = sx, csw = sw, csy = 0, csh = ih;
        const want = dw / dh, have = csw / csh;
        if (have > want) { csw = csh * want; csx = sx + (sw - csw) / 2; }
        else { csh = csw / want; csy = (ih - csh) / 2; }
        try {
            ctx.drawImage(image, csx, csy, csw, csh, dx, dy, dw, dh);
        } catch (error) {
            // 以前这里 catch 完什么都不做，界面上就只剩一片底色，看不出是图坏了还是画坏了。
            if (slot) { slot.ready = false; slot.error = `缩略图画进画布失败：${error?.name || error}`.slice(0, 90); }
            state.thumbError = `缩略图画进画布失败：${error?.name || error}`.slice(0, 90);   // 绑源片，别被下一次换档冲掉
            state.thumbCarry = null;         // 这张图画不出来，不能再当垫图
            return;
        }
    }

    // 波形换算（像素 → 峰值桶）全部在 waveBands 里，与 Python 侧 wave_bands 逐值对撞。
    // draw 里不许再自己写一遍数学：上一版这里引用了只在刻度块里定义的 step，
    // 结果「波形一到手，整条时间轴就画不出来」（ReferenceError 吞在 litegraph 里，
    // 表现为面板空白，不报错）。颜色统一画白，选区外由压暗层自然变灰（iOS 同款）。
    function drawWave(ctx, layout, view, band, t) {
        const wave = state.wave;
        const peaks = wave?.peaks || [];
        if (!peaks.length) return;
        const now = base();
        const top = BAND_TOP + (wave.audio ? THUMB_H : 0);
        const mid = top + band / 2;
        const bands = waveBands(now.available, view, layout.width, state.info, wave);
        ctx.fillStyle = UI.wave;
        for (let px = 0; px < layout.width; px++) {
            const i0 = bands[px * 2] ?? 0;
            const i1 = bands[px * 2 + 1] ?? (i0 + 1);
            let peak = 0;
            for (let i = i0; i < i1; i++) if ((peaks[i] || 0) > peak) peak = peaks[i];
            const h = Math.max(1, peak * (band - 4));
            ctx.fillRect(layout.left + px, mid - h / 2, 1, h);
        }
    }

    node.addCustomWidget ? node.addCustomWidget(widget) : node.widgets?.push(widget);
    normalizeOrder();          // 顺序只由 normalizeOrder 决定，不在这里做相对插移

    // ── 滚轮缩放：挂在画布元素上（canvas widget 收不到 wheel）──────────
    function bindWheel() {
        const canvasEl = app.canvas?.canvas;
        if (!canvasEl) { if (!state.removed) setTimeout(bindWheel, 250); return; }
        if (state.wheelEl === canvasEl) return;
        const onWheel = (event) => {
            if (state.removed || !(event.ctrlKey || event.metaKey) || !state.info || state.info.error) return;
            const rect = canvasEl.getBoundingClientRect();
            const ds = app.canvas.ds;
            if (!ds) return;
            const localX = (event.clientX - rect.left - ds.offset[0]) / ds.scale - node.pos[0];
            const localY = (event.clientY - rect.top - ds.offset[1]) / ds.scale - node.pos[1] - (widget._y ?? 0);
            if (localY < BAND_TOP - 6 || localY > BAND_TOP + BAND_H + 6) return;
            const now = base();
            const view = viewOf(now.available);
            if (!now.available) return;
            const anchor = view.start + clamp((localX - MARGIN) / Math.max(1, trackWidth()), 0, 1) * view.frames;
            const factor = event.deltaY < 0 ? 0.8 : 1.25;
            event.preventDefault(); event.stopPropagation();
            setView(viewForZoom(now.available, view, anchor, view.frames * factor));
        };
        canvasEl.addEventListener("wheel", onWheel, { capture: true, passive: false });
        state.wheelEl = canvasEl;
        state.offWheel = () => canvasEl.removeEventListener("wheel", onWheel, { capture: true });
    }
    bindWheel();

    // Shift+方向键挪窗口；缩放后一步 = 一帧，按住 Alt 一步 = 一秒。
    const onKey = (event) => {
        const selected = app.canvas?.selected_nodes;
        if (!selected || !selected[node.id] || Object.keys(selected).length !== 1) return;
        const tag = document.activeElement?.tagName;
        if (panel.contains(document.activeElement) || ["INPUT", "TEXTAREA", "SELECT", "BUTTON", "A"].includes(tag) || document.activeElement?.isContentEditable) return;
        const now = base();
        if (!now.available) return;
        const view = viewOf(now.available);
        const keys = ["ArrowLeft", "ArrowRight", "Home", "End", "+", "-", "=", "0"];
        if (!keys.includes(event.key)) return;
        if (event.key === "+" || event.key === "=" || event.key === "-") {
            const anchor = view.start + view.frames / 2;
            setView(viewForZoom(now.available, view, anchor, view.frames * (event.key === "-" ? 1.4 : 0.7)));
        } else if (event.key === "0") {
            setView({ start: 0, frames: now.available });
        } else if (event.key === "Home") {
            commitMove(0);
            setView({ start: 0, frames: view.frames });
        } else if (event.key === "End") {
            commitMove(Math.max(0, now.available - now.length));
            setView({ start: now.available - view.frames, frames: view.frames });
        } else {
            if (!event.shiftKey) return;      // 不加 Shift 让开给画布本身
            const step = (event.altKey ? FPS : 1) * (event.key === "ArrowLeft" ? -1 : 1);
            const center = (now.start + now.length / 2) + step;
            commitMove(Math.round(center - now.length / 2));
            if (center < view.start || center > view.start + view.frames) setView({ start: center - view.frames / 2, frames: view.frames });
        }
        event.preventDefault();
        event.stopPropagation();
    };
    window.addEventListener("keydown", onKey, true);

    const onRemoved = node.onRemoved;
    node.onRemoved = function () {
        state.removed = true;
        resetSourceVisuals();          // 释放 blob 地址，别让删掉的节点漏一张图在内存里
        window.removeEventListener("keydown", onKey, true);
        state.offWheel?.();
        clearTimeout(state.thumbTimer);
        state.player?.pause();
        panelObserver.disconnect();
        for (const observer of state.previewObservers) observer.disconnect();
        cropObserver?.disconnect();
        cropOverlay?.remove();
        return onRemoved?.apply(this, arguments);
    };

    // 宽度真值 + 尺寸唯一写入口（铁律 2026-10-26）：任何「事后纠正」都可能早于
    // Vue 那次默认布局覆盖而被吃掉，只有 onResize 拦得住。
    const prevResize = node.onResize;
    node.onResize = function (size) {
        const result = prevResize?.apply(this, arguments);
        if (state.removed || !size) return result;
        normalizeOrder();      // 布局被前端动过（Vue 覆盖 / 折叠 / Alt 复制）就顺手归位
        if (app.canvas && app.canvas.resizing_node === node) {
            // 用户亲手拖边角：宽度记真值；高度不记（记了就变永久富余的空白），
            // 立刻按内容重算拉回推导值 —— 拖的是横向就只改横向。
            const w = Math.round(size[0]);
            const wider = w !== Math.round(Number(node.properties[W_KEY]) || DEFAULT_W);
            node.properties[W_KEY] = w;
            applyHeight();
            // 绘图宽随节点宽变，缩略图档位必须跟着重算；以前这里只重绘，
            // 拖宽后条子还停在旧档，看起来像被拉稀。loadThumbs 里按同一 URL 去重，不刷屏。
            if (wider) queueThumbs();
            requestRender();
            return result;
        }
        const wantW = wantWidth();
        if (Math.abs(size[0] - wantW) > 1 && !node._bz_fixingW) {
            node._bz_fixingW = true;          // setSize 会再触发 onResize，一层递归即收敛
            node.setSize([wantW, size[1]]);
            applyHeight();                    // 高度按推导值重算，不跟 Vue 的覆盖走
            node._bz_fixingW = false;
            queueThumbs();
            requestRender();
        }
        return result;
    };

    for (const name of SETTINGS) {
        const target = widgetOf(node, name);
        const callback = target?.callback;
        if (target) target.callback = function () {
            const result = callback?.apply(this, arguments);
            remember(node);
            updateCropOverlay();
            requestRender();
            return result;
        };
    }
    // 换素材走 widget 回调，不再在 draw 里发请求（每帧副作用会把面板打进死循环）。
    const videoWidget = widgetOf(node, "video");
    const videoCallback = videoWidget?.callback;
    if (videoWidget) videoWidget.callback = function () {
        const result = videoCallback?.apply(this, arguments);
        fetchInfo(this.value);
        return result;
    };

    return {
        refresh: requestRender,
        applyHeight,
        normalizeOrder,        // 闸门直查顺序用；产品里由 addWidget / configure / onResize 触发
        configure: () => {
            state.cropRatio = widgetOf(node, "crop")?.value ? "Custom" : "Original";
            normalizeOrder();   // 重载工作流后数组是前端恢复的原样，必须重新归位
            bindWheel();
            const wantW = wantWidth();
            if (node.size && Math.abs(node.size[0] - wantW) > 1) node.setSize([wantW, node.size[1]]);
            const video = widgetOf(node, "video")?.value;
            if (video && video !== state.video) fetchInfo(video);
            else if (state.info) { restoreView(); loadThumbs(); if (state.info.audio && !state.wave) loadWave(); }
            requestRender();
        },
    };
}

// 节点执行消息（选区被自动缩短、内存提醒等）显示在节点上。
function installMessages(node) {
    const state = { lines: [] };
    const widget = {
        name: "ripple_messages", type: "bz_ripple_messages", value: "", serialize: false, options: { serialize: false },
        computeSize: (width) => [width ?? 300, wrap(state.lines, width ?? 300).length * 15 + 8],
        draw(ctx, _node, width, y) {
            ctx.save();
            ctx.font = "11px sans-serif";
            ctx.textBaseline = "top";
            let line = 0;
            for (const item of state.lines) {
                const warn = item.startsWith("⚠") || item.startsWith("此处") || item.startsWith("源片");
                ctx.fillStyle = warn ? "#e0a050" : "#cfcfcf";
                for (const row of wrap([item], width)) { ctx.fillText(row, 14, y + 4 + 15 * line++); }
            }
            ctx.restore();
        },
        mouse: () => false,
    };
    // 中文没有空格，只按空格断行会画出一条超长横线出框 → 按字符实测断行。
    function wrap(lines, width) {
        const probe = widgetCtx();
        const rows = [];
        for (const text of lines) {
            let row = "";
            for (const char of String(text)) {
                const next = row + char;
                if (row && probe && probe.measureText(next).width > width - 28) { rows.push(row); row = char; }
                else row = next;
            }
            if (row) rows.push(row);
        }
        return rows;
    }
    let ctxCache = null;
    function widgetCtx() {
        if (ctxCache) return ctxCache;
        const canvas = document.createElement("canvas");
        ctxCache = canvas.getContext("2d");
        ctxCache.font = "11px sans-serif";
        return ctxCache;
    }
    node.addCustomWidget ? node.addCustomWidget(widget) : node.widgets?.push(widget);
    const onExecuted = node.onExecuted;
    node.onExecuted = function (message) {
        state.lines = Array.isArray(message?.text) ? message.text.map(String) : [];
        node.setSize?.([node.size[0], node.computeSize()[1]]);
        node.wnRipple?.applyHeight?.();
        node.setDirtyCanvas?.(true, true);
        return onExecuted?.apply(this, arguments);
    };
}

app.registerExtension({
    name: "班长.H3涟漪",
    beforeRegisterNodeDef(nodeType, nodeData) {
        if (nodeData.name === "BZ_RippleClip") {
            const onNodeCreated = nodeType.prototype.onNodeCreated;
            nodeType.prototype.onNodeCreated = function () {
                const result = onNodeCreated?.apply(this, arguments);
                installMessages(this);
                this.wnRipple = installRipple(this);
                return result;
            };
            const onConfigure = nodeType.prototype.onConfigure;
            nodeType.prototype.onConfigure = function (info) {
                const result = onConfigure?.apply(this, arguments);
                this.properties ??= {};
                this.properties[AUTO_FRAMING] = info?.properties?.[AUTO_FRAMING] === true;
                restore(this);
                // 宽度纠正只在 configure() 里走一次 setSize，由 onResize 兜住后续任何
                // 覆盖（Vue 默认布局 / 折叠 / Alt 复制）—— 不再加 rAF / 超时兜底，
                // 那些时机都可能早于那次覆盖而被吃掉。
                setTimeout(() => { restore(this); this.wnRipple?.configure(); this.setDirtyCanvas?.(true, true); }, 0);
                return result;
            };
        } else if (["BZ_RippleApply", "BanZhang_ShotSlicer", "BanZhang_ShotMerger"].includes(nodeData.name)) {
            const onNodeCreated = nodeType.prototype.onNodeCreated;
            nodeType.prototype.onNodeCreated = function () {
                const result = onNodeCreated?.apply(this, arguments);
                if (nodeData.name === "BanZhang_ShotSlicer") {
                    const mode = widgetOf(this, "✂️ 拆分模式");
                    const duration = widgetOf(this, "⏱️ 单段上限(秒)");
                    if (duration) duration.label = "单段时长上限（秒，0 自动）";
                    if (mode) {
                        const stored = ["按镜头自动拆分(推荐)", "仅按固定时长拆分"];
                        const display = ["自动识别镜头", "一镜到底"];
                        const normalize = () => {
                            const index = stored.indexOf(mode.value);
                            if (index >= 0) mode.value = display[index];
                        };
                        mode.label = "视频类型";
                        mode.options.values = display;
                        mode.serializeValue = () => stored[display.indexOf(mode.value)] ?? mode.value;
                        const configure = this.onConfigure;
                        this.onConfigure = function () {
                            const out = configure?.apply(this, arguments);
                            normalize();
                            return out;
                        };
                        normalize();
                    }
                    for (const w of this.widgets || []) if (w !== mode && w !== duration) hideWidget(w);
                } else if (nodeData.name === "BanZhang_ShotMerger") {
                    for (const w of this.widgets || []) hideWidget(w);
                }
                installMessages(this);
                return result;
            };
            if (nodeData.name === "BanZhang_ShotSlicer") {
                const extraMenu = nodeType.prototype.getExtraMenuOptions;
                nodeType.prototype.getExtraMenuOptions = function (_, items) {
                    const result = extraMenu?.apply(this, arguments);
                    const index = widgetOf(this, "🎯 当前段落");
                    if (index) items.push({ content: "指定段落", callback: () => {
                        const value = Number(window.prompt("输入从 1 开始的段号", index.value));
                        if (Number.isInteger(value) && value >= 1 && value <= 999) {
                            setValue(this, index.name, value);
                            this.setDirtyCanvas?.(true, true);
                        }
                    } });
                    if (index && widgetOf(this, "🏷️ 任务批次名")) items.push({ content: "从第 1 段开启新任务", callback: () => {
                        setValue(this, index.name, 1);
                        setValue(this, "🏷️ 任务批次名", crypto.randomUUID());
                        this.setDirtyCanvas?.(true, true);
                    } });
                    return result;
                };
            }
        }
    },
});
