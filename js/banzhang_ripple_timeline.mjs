// Ripple timeline rules: frame grid, geometry, zoom view, sample points.
// 与 core/banzhang_ripple_core.py 同规则，两份实现由
// tests/py/_selftest_ripple.py 用 node 拉起本文件真函数对撞；漂了就 FAIL。

export const FPS = 24;
// Native MiniMax H3 accepts at most 3600 frames; 3592 is the last complete 17k+5 choice.
export const MAX_TOTAL_FRAMES = 3592;
export const MAX_DURATION_SECONDS = MAX_TOTAL_FRAMES / FPS;
export const DURATION_PRESETS = [1, 2, 3, 5, 8, 10, 15, 20, 30, 45, 60, 90];

// Mirror of the backend guardrails (only used to warn in the panel; the hard
// refusal happens in Python before decoding).
export const THUMB = { W: 128, H: 72, MIN: 6, MAX: 64, DEFAULT: 24, TILE_PX: 56, LADDER: [6, 8, 12, 16, 24, 32, 48, 64] };
// 右侧「输出口标签栏」宽度：本节点把 视频 / 图像 / 音频 / 时长（秒）/ 总帧数 钉在最上面
// 几行（原生 widget 已隐藏到 -4，标签跟着上移），而时间轴是 canvas 横跨节点全宽画的，
// 两边不互相让位就会叠在一起（2026-11-24 截图实测：标签压在刻度与缩略图条上）。
// 画布的可用宽 = 节点宽 - 左右内边距 - 这条栏，所以栏宽必须在规则层定义，
// 让「绘制、缩略图档位、波形桶数、命中判定」用的是同一个数，不能再各算各的。
// 76 = 最长的「时长（秒）」四字 11px ≈ 48 + 端口圆点与间距余量。
export const SLOT_GUTTER = 76;
export const WAVE_BUCKETS = 2000;
export const MIN_VIEW_FRAMES = 12;
export const H3_MIN_FRAMES = 5;

export function durationFrames(seconds) {
    const value = Number(seconds);
    return Number.isFinite(value) ? Math.max(H3_MIN_FRAMES, 5 + 17 * Math.round((value * FPS - 5) / 17)) : 107;
}

export function framesToSeconds(frames) {
    return Number(frames) / FPS;
}

// Resize a window around its opposite edge.
export function resizeWindow(available, start, length, side, frame) {
    const end = start + length;
    const limit = side === "left" ? end : available - start;
    const wanted = side === "left" ? end - frame : frame - start;
    const count = Math.min(MAX_TOTAL_FRAMES, Math.max(H3_MIN_FRAMES, durationFrames(wanted / FPS)),
        Math.max(H3_MIN_FRAMES, 5 + 17 * Math.floor((limit - 5) / 17)));
    return { start: side === "left" ? end - count : start, length: count };
}

export function parseCrop(value) {
    let crop = value;
    try { if (typeof crop === "string") crop = crop ? JSON.parse(crop) : [0, 0, 1, 1]; } catch (_) { crop = null; }
    if (!Array.isArray(crop) || crop.length !== 4 || crop.some((n) => !Number.isFinite(Number(n)))) return [0, 0, 1, 1];
    const x = Math.min(1, Math.max(0, Number(crop[0]))), y = Math.min(1, Math.max(0, Number(crop[1])));
    const width = Math.min(1 - x, Number(crop[2])), height = Math.min(1 - y, Number(crop[3]));
    if (width <= 0 || height <= 0) return [0, 0, 1, 1];
    return [x, y, width, height].map((v) => Number(v.toFixed(8)));
}

export function cropForAspect(sourceAspect, targetAspect) {
    const ratio = targetAspect / sourceAspect;
    const width = Math.min(1, ratio), height = Math.min(1, 1 / ratio);
    return [(1 - width) / 2, (1 - height) / 2, width, height];
}

export function dragCrop(crop, handle, dx, dy, ratio = null) {
    const [x, y, width, height] = parseCrop(crop);
    if (handle === "move") return [Math.min(1 - width, Math.max(0, x + dx)), Math.min(1 - height, Math.max(0, y + dy)), width, height];
    const left = handle.includes("w"), top = handle.includes("n");
    let w = Math.min(left ? x + width : 1 - x, Math.max(0.02, width + (left ? -dx : dx)));
    let h = Math.min(top ? y + height : 1 - y, Math.max(0.02, height + (top ? -dy : dy)));
    if (ratio) {
        if (Math.abs(dx) >= Math.abs(dy * ratio)) h = w / ratio;
        else w = h * ratio;
        const scale = Math.min(1, (left ? x + width : 1 - x) / w, (top ? y + height : 1 - y) / h);
        w *= scale; h *= scale;
    }
    return [left ? x + width - w : x, top ? y + height - h : y, w, h];
}

// Same sizing as ripple_core: crop once, fit to a pixel budget, pad only for inference.
// 非法输入必须和后端 rc.geometry 一样「抛」，不能自己兜一个值 —— 否则面板显示的尺寸
// 后端会直接报错，用户看到的就是「数字对不上 / 改了没生效」。这条是双端对撞闸抓出来的。
export function outputGeometry(width, height, settings = {}) {
    if (!(width > 0 && height > 0)) throw new Error("视频尺寸必须为正数。");
    const ow = Number(settings.output_width) || 0, oh = Number(settings.output_height) || 0;
    const mp = Number(settings.megapixels ?? 0.25);
    if (!(mp > 0) || ow < 0 || oh < 0) throw new Error("百万像素必须为正；适配宽高必须同时为 0 或同时为正。");
    if (Boolean(ow) !== Boolean(oh)) throw new Error("适配宽与适配高必须同时填写，或同时留 0。");
    const [x, y, w, h] = parseCrop(settings.crop);
    const x0 = Math.min(width - 1, Math.round(x * width)), y0 = Math.min(height - 1, Math.round(y * height));
    const cropWidth = Math.max(1, Math.min(width, Math.round((x + w) * width)) - x0);
    const cropHeight = Math.max(1, Math.min(height, Math.round((y + h) * height)) - y0);
    let scale = ow > 0 && oh > 0 ? Math.min(ow / cropWidth, oh / cropHeight)
        : Math.sqrt(mp * 1e6 / (cropWidth * cropHeight));
    if (!settings.allow_upscale) scale = Math.min(1, scale);
    const resultWidth = Math.max(2, 2 * Math.floor(cropWidth * scale / 2)), resultHeight = Math.max(2, 2 * Math.floor(cropHeight * scale / 2));
    return { width: resultWidth, height: resultHeight,
        canvasWidth: Math.ceil(resultWidth / 32) * 32, canvasHeight: Math.ceil(resultHeight / 32) * 32,
        crop: [x0, y0, cropWidth, cropHeight] };
}

export function gridFrames(duration, firstTime = 0) {
    return Math.max(0, Math.floor(Math.max(0, duration - firstTime) * FPS + 0.5));
}

// Clamp a window into the source; never pads. `short: true` mirrors the backend
// refusal (a source under 5 grid frames cannot feed H3 at all).
export function fitWindow(available, start, length) {
    available = Math.max(0, Math.round(Number(available) || 0));
    if (available < H3_MIN_FRAMES) return { start: 0, length: 0, short: true };
    if (length > available) length = 17 * Math.floor((available - 5) / 17) + 5;
    const maxStart = Math.max(0, available - length);
    start = Math.min(Math.max(0, Math.round(start)), maxStart);
    return { start, length };
}

// ---- zoomable view -------------------------------------------------------
// The track shows [view.start, view.start + view.frames) of the 24fps grid.
// Fitting the whole source is the default; zooming in is the only way a 10-minute
// source can be scrubbed at frame accuracy.

export function clampView(available, start, frames) {
    available = Math.max(1, Math.round(Number(available) || 1));
    const minSpan = Math.min(MIN_VIEW_FRAMES, available);
    let span = Math.min(Math.max(Number(frames) || available, minSpan), available);
    let from = Math.min(Math.max(Number(start) || 0, 0), available - span);
    return { start: Math.round(from * 1e6) / 1e6, frames: Math.round(span * 1e6) / 1e6 };
}

// Anchor stays at the same relative position in the view, so repeated wheel
// ticks zoom into what the cursor is on instead of jumping away.
// 先把视图夹紧再算 —— 与后端 view_for_zoom 同序，脏输入也得两边同结果。
export function viewForZoom(available, view, anchorFrame, newFrames) {
    const base = clampView(available, view?.start, view?.frames);
    const span = Math.max(1, base.frames);
    const anchor = Math.min(Math.max(Number(anchorFrame) || 0, base.start), base.start + span);
    const ratio = (anchor - base.start) / span;
    return clampView(available, anchor - ratio * Math.max(1, Number(newFrames) || span), newFrames);
}

export function zoomFactor(available, view) {
    return (Number(available) || 1) / Math.max(1, view.frames);
}

// Linear frame <-> pixel mapping for the visible range.
export function makeLayout(left, width, view) {
    const span = Math.max(1, Number(view?.frames) || 1);
    const start = Number(view?.start) || 0;
    const w = Math.max(1, Number(width) || 1);
    return {
        left, width: w, start, span,
        x: (frame) => left + ((frame - start) / span) * w,
        frame: (x) => start + ((x - left) / w) * span,
    };
}

export function tickStep(visibleSeconds, width) {
    const steps = [0.1, 0.25, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600];
    const wanted = (visibleSeconds / Math.max(1, width)) * 60;
    return steps.find((step) => step >= wanted) ?? 1200;
}

// ---- sample points -------------------------------------------------------
// Tile i of the filmstrip covers grid frame floor(i * available / count).
// Backend thumb_frames() is the same formula; the selftest pins it.

export function thumbFrames(available, count = THUMB.DEFAULT) {
    available = Math.max(1, Math.round(Number(available) || 1));
    count = Math.max(THUMB.MIN, Math.min(Math.round(Number(count) || THUMB.DEFAULT), THUMB.MAX, available));
    if (available <= count) return Array.from({ length: available }, (_, i) => i);
    return Array.from({ length: count }, (_, i) => Math.floor((i * available) / count));
}

// How many tiles are worth asking for: about one tile per TILE_PX of track,
// denser when zoomed in, then quantised onto THUMB.LADDER.
// Signature is primitives on purpose — it must be byte-for-byte mirrorable by
// core/banzhang_ripple_core.thumb_count_for(), and the selftest pins both.
export function thumbCountFor(available, viewStart, viewFrames, trackWidth, tilePx = THUMB.TILE_PX) {
    const av = Math.max(1, Math.round(Number(available) || 1));
    const view = clampView(av, viewStart, viewFrames);
    // floor(x + 0.5)，不用 Math.round：与 Python 的 round()（银行家舍入）在 .5 上
    // 会差 1 格，差 1 格就等于换一张雪碧图、整条重新解码。
    const onScreen = Math.max(2, Math.floor(Math.max(1, Number(trackWidth) || 1)
        / Math.max(8, Number(tilePx) || 56) + 0.5));
    const need = Math.ceil(onScreen * av / Math.max(1, view.frames));
    const count = Math.max(THUMB.MIN, Math.min(need, THUMB.MAX, av));
    for (const step of THUMB.LADDER) if (step >= count) return Math.min(step, av);
    return Math.min(THUMB.LADDER[THUMB.LADDER.length - 1], av);
}

// Which peak buckets each track pixel must show. Peaks are bucketed by audio
// seconds, the track is mapped by 24fps grid frames — the conversion happens
// here once, so draw() never invents its own math (the previous version reached
// for a `step` that only existed in the tick block: ReferenceError the moment a
// waveform arrived, and the whole timeline stopped painting).
export function waveBands(available, view, width, info, wave) {
    const av = Math.max(1, Math.round(Number(available) || 1));
    const clamped = clampView(av, view?.start, view?.frames);
    const total = Math.max(1, Number(wave?.duration) || 0.001);
    const n = Math.max(1, Math.round(Number(wave?.peaks?.length) || Number(wave?.buckets) || 1));
    const firstTime = Number(info?.first_time) || 0;
    // 音频相对视频的起点差：decode_audio 早就在补这个量，画波形不补就会整体错位。
    const lead = (Number(wave?.audio_start) || 0) - (Number(info?.video_start) || 0);
    const pxW = Math.max(1, Number(width) || 1);
    const span = Math.max(1, clamped.frames);
    const bands = [];
    for (let px = 0; px < Math.ceil(pxW); px++) {
        const f0 = clamped.start + (px / pxW) * span;
        const f1 = clamped.start + ((px + 1) / pxW) * span;
        let t0 = lead + firstTime + f0 / FPS;
        let t1 = lead + firstTime + f1 / FPS;
        if (t1 <= t0) t1 = t0 + 1 / FPS;
        const i0 = Math.min(Math.max(0, Math.floor((t0 / total) * n)), n - 1);
        const i1 = Math.min(Math.max(i0 + 1, Math.ceil((t1 / total) * n)), n);
        bands.push(i0, i1);
    }
    return bands;
}

// Source time (seconds on the media timeline) at which the browser shows grid frame k. FFmpeg's
// fps=24 (round=near) filter keeps, for grid frame k, the last source frame that starts before the
// half-grid point (k + 0.5) / 24; a browser seeking just before that point shows the same frame.
export function seekTime(k, info) {
    const t = (info?.first_time ?? 0) + (k + 0.5) / FPS - 1e-4;
    const end = Math.max(0, (info?.duration ?? t) - 0.001);
    return Math.min(t, end);
}

// Grid frame shown at a media time (inverse of seekTime, for the playback playhead).
export function gridIndexAt(time, info) {
    return Math.max(0, Math.floor((time - (info?.first_time ?? 0)) * FPS + 1e-6));
}

export function timecode(seconds) {
    const s = Math.max(0, Number(seconds) || 0);
    const minutes = Math.floor(s / 60);
    const rest = s - minutes * 60;
    return `${String(minutes).padStart(2, "0")}:${rest.toFixed(2).padStart(5, "0")}`;
}

// What a press at timeline x hits: the window body, or empty track.
export function hitTest(x, layout, start, length) {
    if (x >= layout.x(start) && x <= layout.x(start + length)) return "window";
    return "track";
}
