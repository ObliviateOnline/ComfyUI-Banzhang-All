import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";
import { isVideoRestoreWindow } from "./bz_rack.js";
import {
    BZ_TUNE_SPEC,
    BZ_TUNE_FLAT,
    BZ_TUNE_LEGACY,
    BZ_PRESETS,
    bzTuneDefaults,
    isTuneActive,
    formatTuneVal,
    parseCubeLut,
    BzWebGLGrader,
} from "./bz_video_grader.js";

// 跨节点共享的 LUT 文件缓存与调色参数剪贴板
const _bzLutDataCache = new Map();
let _bzLutListCache = null;
let _bzTuneClipboard = null;

async function bzFetchLutList(force = false) {
    if (!force && Array.isArray(_bzLutListCache)) return _bzLutListCache;
    try {
        const resp = await api.fetchApi("/banzhang_api/grade_luts");
        if (resp.ok) {
            const j = await resp.json();
            if (Array.isArray(j.luts)) {
                _bzLutListCache = j.luts;
                return _bzLutListCache;
            }
        }
    } catch (_) {}
    return _bzLutListCache || [];
}

async function bzLoadLutMeta(name) {
    if (!name) return null;
    if (_bzLutDataCache.has(name)) return _bzLutDataCache.get(name);
    try {
        const resp = await api.fetchApi(`/banzhang_api/grade_lut_file?name=${encodeURIComponent(name)}`);
        if (!resp.ok) return null;
        const text = await resp.text();
        const meta = parseCubeLut(text);
        if (meta) _bzLutDataCache.set(name, meta);
        return meta;
    } catch (_) {
        return null;
    }
}

// 判断节点当前是否在画布可视区内（同步只覆盖视口内的节点，视口外不解码）。
// 换算必须用官方 DragAndScale 的口径 convertOffsetToCanvas：
// screen = (graph + offset) * scale —— 少乘一次 scale 就会把节点算到屏幕外，
// 画布一缩放同步就等于全空。
function isNodeVisible(node) {
    const canvas = app.canvas;
    if (!canvas?.ds) return true;
    const { scale, offset } = canvas.ds;
    const x = (node.pos[0] + offset[0]) * scale;
    const y = (node.pos[1] + offset[1]) * scale;
    const w = node.size[0] * scale;
    const h = node.size[1] * scale;
    const cw = canvas.canvas?.clientWidth || window.innerWidth;
    const ch = canvas.canvas?.clientHeight || window.innerHeight;
    return x + w > 0 && y + h > 0 && x < cw && y < ch;
}

// ═══════════════════════════════════════════════════════════
// 视频同步控制器
// 只管当前画布视口内的「视频合并」节点预览：视口外一律不参与、不解码。
//   · 帧号是唯一真相：拖动 / 逐帧把帧号换算成时间 seek，精确到帧
//   · 播放交给 video 原生连续解码，起播前统一对齐一次，帧号轴按片段帧率换算
//   · 统一控制条（帧滑块 / 播放暂停 / 逐帧 ±1 / 退出）
//   · 帧号上限取各片段最短者，更长的停在它自己的末帧
//   · 持久开关（菜单项勾选状态持续生效）
//
// 刻意不做「播放时钟追赶」：解码器时钟在浏览器内部，从外面只能求它快一点，
// 残差消不掉，改 rate 还会触发解码速率切换。同步靠对齐 + 寻址，不靠追赶。
// ═══════════════════════════════════════════════════════════
// ═══════════════════════════════════════════════════════════
// 解码缓冲空闲释放（内存）—— 模块顶层：同步控制器与节点预览都要用
// video 一旦播放过就会把整片留在内存里：实测 3 个合并节点共约 1GB+，
// 删掉节点内存立刻回落（用户已实测验证）。策略：
//   显首帧 → 截成 <img> 海报 → 丢掉 video 解码缓冲；
//   空闲 20 秒再丢一次（播放中/刚操作过不丢）；
//   点播放时原样装回（src 与 currentTime 都还原，海报顶着不黑屏）。
// preload="metadata" 挡不住「播放过」的 buffer，只有 removeAttribute+load
// 才能真正把它交还浏览器。
// ═══════════════════════════════════════════════════════════
const BZ_IDLE_RELEASE_MS = 20000;
function bzSetVideoSrc(v, src) {
    // 统一入口：任何直接赋 src 的地方都必须走这里，否则会把已释放状态
    // 的旧 src 留在 _bzReleased 里，点播放时盖回旧片
    v._bzResetSeek?.();
    v._bzReleased = null;
    v._bzRestoring = false;
    v._bzRestoreCbs = null;
    clearTimeout(v._bzIdleTimer);
    v._bzIdleTimer = null;
    v.src = src;
}
function bzReleaseVideoBuffer(v) {
    if (!v || v._bzScrubbing || v._bzRestoring || !v.getAttribute("src")) return;
    // 执行时再判一次：定时器是在「非同步」时刻排下的，到点时可能已经进了同步。
    // 只在排程处判会被跨过，症状是「开着同步，20 秒后画面突然冻住不动」。
    if (window.VideoSyncController?.enabled) return;
    // 尚未解码出真实画面（readyState < 2）绝不释放：否则截出黑图并销毁 <video>
    if (v.readyState < 2) return;
    // 没有海报顶着就不许释放：释放会把 video 藏起来，没海报就是纯黑屏。
    // 同步退出后会走到这里（此前 video 是显示态），必须留这道门。
    const img = v.parentElement?.querySelector("img.bz-still");
    if (!img) return;
    if (!bzCaptureCurrentFrame(v, img)) return;
    v._bzReleased = { src: v.getAttribute("src"), t: v.currentTime || 0 };
    clearTimeout(v._bzIdleTimer);
    v._bzIdleTimer = null;
    v.pause();                      // onpause 里看到 _bzReleased 已置位，不会重启定时器
    bzShowFrame(v, false);          // 当前帧顶上来，画面不黑也不跳首帧
    v.removeAttribute("src");
    v.load();                       // 真正把已缓冲的媒体数据交还浏览器
}
function bzScheduleRelease(v) {
    if (!v || v._bzReleased) return;
    // 同步预览期间必须保住解码缓冲：控制器全靠 video 的 src 做帧号寻址，
    // 一旦释放 readyState 归 0，seek / play / 帧数轴三处全部静默失效
    // —— 上一版就是被这条空闲释放打死的。退出同步后会重新排程。
    // 用 window 上的引用而不是直接读常量：本函数定义在控制器之前，读到 TDZ 会抛。
    if (window.VideoSyncController?.enabled) return;
    clearTimeout(v._bzIdleTimer);
    v._bzIdleTimer = setTimeout(() => bzReleaseVideoBuffer(v), BZ_IDLE_RELEASE_MS);
}
function bzCancelRelease(v) {
    if (!v) return;
    clearTimeout(v._bzIdleTimer);
    v._bzIdleTimer = null;
}
// 有人要播放：必要时先把缓冲装回（加防竞态锁，避免大文件重载期间连点播放导致 seek/play 打架卡死）
function bzEnsureVideoSrc(v, onReady, restorePosition = true) {
    if (!v) return;
    if (v._bzRestoring) {
        if (onReady) (v._bzRestoreCbs = v._bzRestoreCbs || []).push(onReady);
        return;
    }
    const r = v._bzReleased;
    if (!r) { onReady?.(); return; }
    v._bzReleased = null;
    clearTimeout(v._bzIdleTimer);   // 上一轮排的释放到点会把刚装回的又抽走
    v._bzIdleTimer = null;
    v.src = r.src;
    if (!restorePosition) return;
    v._bzRestoring = true;
    v._bzRestoreCbs = onReady ? [onReady] : [];
    const flush = (ok) => {
        if (!v._bzRestoring) return;
        v._bzRestoring = false;
        const cbs = v._bzRestoreCbs || [];
        v._bzRestoreCbs = null;
        if (ok) {
            try {
                if (r.t > 0.01 && Math.abs((v.currentTime || 0) - r.t) > 0.04) v.currentTime = r.t;
            } catch (_) {}
            bzShowFrame(v, true);
            for (const cb of cbs) { try { cb(); } catch (_) {} }
        }
    };
    const onReadyEvt = () => flush(true);
    const onErrEvt = () => flush(false);
    // preload="metadata" + HTTP Range 206 下浏览器停在 loadedmetadata，必须在此恢复位置并交由 play() 拉流
    if (v.readyState >= 1) {
        flush(true);
    } else {
        v.addEventListener("loadedmetadata", onReadyEvt, { once: true });
        v.addEventListener("error", onErrEvt, { once: true });
    }
}
// 画面只有两个来源：播放中的原片、停下来的那一帧。暂停瞬间直接从原片截，
// 独立预览从原片截图，同步预览或原片解码失败时才交给后端取帧。
function bzCaptureCurrentFrame(v, img) {
    if (!img || img._bzIsStillMode || !v || v.readyState < 2 || !v.videoWidth || !v.videoHeight) return false;
    try {
        // 海报仅用于预览占位：按最大边 960px 等比缩放，避免 2.8K/5K 全尺寸同步截图卡死主线程
        const maxSide = 960;
        const scale = Math.min(1, maxSide / Math.max(v.videoWidth, v.videoHeight));
        const c = document.createElement("canvas");
        c.width = Math.max(2, Math.round(v.videoWidth * scale));
        c.height = Math.max(2, Math.round(v.videoHeight * scale));
        c.getContext("2d").drawImage(v, 0, 0, c.width, c.height);
        if (img._bzObjURL) { URL.revokeObjectURL(img._bzObjURL); img._bzObjURL = null; }
        img.src = c.toDataURL("image/jpeg", 0.90);
        return true;
    } catch (_) { return false; }
}

// 同步预览和不能原生解码的片源可用后端取帧。
function bzFrameInfo(node) {
    const d = node?.properties?.["painter_output_cache"];
    return d?.src_path ? { path: d.src_path, frames: Number(d.frame_count) || 0,
                          fps: Number(d.fps) || 24 } : null;
}
async function bzFetchFrame(node, v, frame, mode, isCurrent) {
    const info = bzFrameInfo(node);
    if (!info) return;
    const img = v.parentElement?.querySelector("img.bz-still");
    if (!img || img._bzIsStillMode) return;
    const url = "/banzhang/video_frame?path=" + encodeURIComponent(info.path)
        + "&frame=" + Math.max(0, Math.round(frame)) + "&mode=" + mode;
    try {
        const response = await fetch(url);
        if (!response.ok) return;
        const blob = await response.blob();
        if (!isCurrent()) return;
        if (img._bzObjURL) URL.revokeObjectURL(img._bzObjURL);
        img._bzObjURL = URL.createObjectURL(blob);
        img.src = img._bzObjURL;
        bzShowFrame(v, false);
    } catch (_) { /* 片源不可用时保留当前画面 */ }
}

// video / 静态帧二选一显示。图片模式的图就是正式内容，不参与切换。
function bzShowFrame(v, showVideo) {
    const box = v.parentElement;
    if (!box) return;
    const img = box.querySelector("img.bz-still");
    if (img && img._bzIsStillMode) return;
    v.style.display = showVideo ? "block" : "none";
    if (img) img.style.display = showVideo ? "none" : "block";
    // 播放按钮图标是「当前是否在播」的投影，必须跟着画面切换一起刷新。
    // 只靠 onplay/onpause 补不齐：预览恢复时是「截首帧→释放缓冲→pause()」，
    // 从未播放过就不会触发 pause 事件，图标会一直撒谎显示 ⏸️。
    const btn = v._bzPlayBtn;
    if (btn) btn.textContent = (showVideo && !v.paused) ? "⏸" : "▶";
    v._bzGrader?.onMediaUpdate?.();
}

function bzInstallPreviewSeek(node, video, seek, timeText) {
    let target = null;
    let raf = null;
    let fetching = false;
    let playAfterSeek = false;
    let duration = 0;

    const fps = () => node._painter_fps || bzFrameInfo(node)?.fps || 24;
    const mediaDuration = () => {
        if (Number.isFinite(video.duration) && video.duration > 0) duration = video.duration;
        return duration || (node._painter_frames || bzFrameInfo(node)?.frames || 0) / fps();
    };
    const fmt = (t) => {
        const s = Math.max(0, Math.floor(Number.isFinite(t) ? t : 0));
        return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
    };
    function paint(percent, time) {
        const p = Math.max(0, Math.min(100, Number.isFinite(percent) ? percent : 0));
        const len = mediaDuration();
        timeText.textContent = len > 0 ? `${fmt(time)} / ${fmt(len)}` : fmt(time);
        seek.style.setProperty("--prog", `${p.toFixed(2)}%`);
    }
    video._bzStepFrame = (delta) => {
        const len = mediaDuration();
        if (!(len > 0)) return;
        const stepSec = 1 / fps();
        const cur = video._bzReleased ? video._bzReleased.t : (video.currentTime || 0);
        const nextT = Math.max(0, Math.min(Math.max(0, len - 0.5 / fps()), cur + delta * stepSec));
        const pct = (nextT / len) * 100;
        seek.value = String(pct);
        const sync = !!window.VideoSyncController?.enabled;
        target = { percent: pct, sync, final: true };
        video._bzScrubbing = true;
        paint(pct, nextT);
        if (sync) {
            if (video._bzReleased) video._bzReleased.t = nextT;
        } else {
            bzCancelRelease(video);
            if (!video.paused) video.pause();
            if (video._bzReleased) bzEnsureVideoSrc(video, null, false);
        }
        schedule();
    };
    function finish(native) {
        target = null;
        video._bzScrubbing = false;
        if (playAfterSeek) {
            playAfterSeek = false;
            bzEnsureVideoSrc(video, () => video.play().catch(() => {}));
        } else if (native) {
            bzReleaseVideoBuffer(video);
        }
    }
    function schedule() {
        if (!target || raf !== null) return;
        raf = requestAnimationFrame(() => { raf = null; applyTarget(); });
    }
    function applyTarget() {
        const next = target;
        if (!next) return;
        const length = mediaDuration();
        const time = Math.min(next.percent * length / 100, Math.max(0, length - 0.5 / fps()));
        if (next.sync || video.error) {
            if (fetching || next.requested) return;
            next.requested = true;
            fetching = true;
            const frames = node._painter_frames || bzFrameInfo(node)?.frames || Math.ceil(length * fps());
            const frame = Math.min(Math.max(0, frames - 1), Math.round(time * fps()));
            bzFetchFrame(node, video, frame, next.final ? "full" : "fast", () => target === next).finally(() => {
                fetching = false;
                if (target === next && next.final) finish(false);
                else if (target !== next) schedule();
            });
            return;
        }
        // 原生解码一次只等一个 seek，期间只记住最新鼠标位置。
        if (video.readyState < 1 || video.seeking) return;
        if (Math.abs(video.currentTime - time) > 0.001) {
            video.currentTime = time;
            if (video.seeking) return;
        }
        if (video.readyState >= 2) {
            bzShowFrame(video, true);
            if (next.final) finish(true);
        }
    }
    function move(event, final) {
        event.stopPropagation();
        const percent = Number(seek.value);
        const sync = !!window.VideoSyncController?.enabled;
        target = { percent, sync, final };
        video._bzScrubbing = true;
        const time = percent * mediaDuration() / 100;
        paint(percent, time);
        if (sync) {
            if (video._bzReleased) video._bzReleased.t = time;
        } else {
            bzCancelRelease(video);
            if (!video.paused) video.pause();
            if (video._bzReleased) bzEnsureVideoSrc(video, null, false);
        }
        schedule();
    }

    video._bzResetSeek = () => {
        target = null;
        playAfterSeek = false;
        duration = 0;
        video._bzScrubbing = false;
        if (raf !== null) cancelAnimationFrame(raf);
        raf = null;
    };
    video._bzFinishSeekThenPlay = () => {
        if (!target || target.sync) return false;
        playAfterSeek = true;
        target.final = true;
        schedule();
        return true;
    };
    video.ontimeupdate = () => {
        if (target || !Number.isFinite(video.duration) || !video.duration) return;
        const percent = video.currentTime / mediaDuration() * 100;
        seek.value = percent;
        paint(percent, video.currentTime);
    };
    video.addEventListener("loadedmetadata", () => {
        mediaDuration();
        if (!target) paint(0, video.currentTime || 0);
        schedule();
    });
    for (const event of ["loadeddata", "seeked", "error"]) {
        video.addEventListener(event, schedule);
    }
    seek.oninput = (event) => move(event, false);
    seek.onchange = (event) => move(event, true);
    seek.addEventListener("keydown", (event) => {
        // 画布也监听方向键，滑块有焦点时保留浏览器的原生定位。
        if (["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End", "PageUp", "PageDown"].includes(event.key)) {
            event.stopPropagation();
        }
    });
    seek.addEventListener("pointerup", (event) => { if (target && !target.final) move(event, true); });
    seek.addEventListener("pointercancel", (event) => { if (target) move(event, true); });
}

const VideoSyncController = {
    enabled: false,
    videos: [],      // 当前视口内、参与同步的片段
    frame: 0,        // 当前帧号：唯一的真相
    playing: false,  // 播放走 video 原生解码，seek 只发生在起播/暂停/逐帧/拖动
    _pendingPlay: false, // 点了播放但缓冲在装回中：元数据齐了自动续播
    timer: null,     // 常驻低频监视（视口进出、播放末尾、控制条）
    bar: null,

    // 遍历画布上所有「视频合并」节点的预览视频（含视口外的）
    eachVideo(fn) {
        app.graph._nodes.forEach(n => {
            if (n.type !== "banzhangVideoCombine") return;
            const video = n.widgets?.find(w => w.name === "painter_preview")?.element?.querySelector("video");
            if (video) fn(video, n);
        });
    },

    // 只采集当前视口内的片段：视口外不参与、不解码，滚动进出由 watch() 实时调整
    scan() {
        const list = [];
        this.eachVideo((video, n) => {
            if (!isNodeVisible(n)) return;
            // 图片模式的节点没有片源，拉进来只会让 maxFrame 被 0 拖死；
            // 释放态虽也没有 src，但 _bzReleased 记着原片地址，属于正常参与方
            if (!video.getAttribute("src") && !video._bzReleased) return;
            const fps = n._painter_fps || 24;
            // 后端没给帧数（旧工作流 / 编码失败残留）时用时长反推，至少有得对齐
            const frames = n._painter_frames || (video.duration ? Math.round(video.duration * fps) : 0);
            list.push({ node: n, video, fps, frames });
        });
        this.videos = list;
        return list;
    },

    // 帧号轴基准：同一条工作流产出的片段帧率一致，取第一个即可。
    // 万一混了不同帧率，各片段仍按自身 fps 换算时间，只是播放速率被拉平到这条轴上。
    get fps() {
        return this.videos[0]?.fps || 24;
    },

    // 可同步的帧号上限：各片段长度不同，取最短的那个，长的就停在它自己的末帧
    get maxFrame() {
        const ns = this.videos.map(v => v.frames).filter(n => n > 0);
        return ns.length ? Math.max(0, Math.min(...ns) - 1) : 0;
    },

    // 定位 = 帧号广播：按各自 fps 换算成时间 seek。逐帧 / 拖动靠它，精确到帧。
    setFrame(k, force) {
        const max = this.maxFrame;
        this.frame = Math.max(0, Math.min(Math.round(k), max));
        this.videos.forEach(v => this._seek(v, force));
        this.updateBar();
    },

    // 视频缓冲可能已被空闲释放（不开同步时的常态）：装回片源再操作。
    // 返回 false = 本轮还用不了（元数据未到），调用方跳过，绝不许当成功。
    //
    // 「还不能用」有两种成因，过去当成一种处理，就是这次栈溢出的根：
    //   _bzReleased 有值 —— 缓冲被空闲释放过，src 已从元素上摘掉，必须走
    //     bzEnsureVideoSrc 装回（装回后才有元数据）；
    //   _bzReleased 为空 —— src 一直挂在元素上，只是元数据还没到（换上新片、
    //     刚写 src 的第一拍）。这时**绝不能**调 bzEnsureVideoSrc：它在没有释放
    //     记录时是立即同步回调的（bzEnsureVideoSrc:87 `if (!r) { onReady(); }`），
    //     回调里那句 this._seek(v, true) 又回到 _seek → _ensure → 同一轮同步回调，
    //     而 readyState 一直是 0 —— 实测 RangeError: Maximum call stack size exceeded，
    //     栈形如 _seek → _ensure → bzEnsureVideoSrc → onReady → _seek。
    //     时间轴收到新片（src 换、readyState 0、没释放记录）正好撞上，表现为
    //     画面停在旧帧不动、「时间轴没收最新视频」。
    _ensure(v) {
        const el = v.video;
        if (el.readyState >= 1) { this.refreshFrames(v); return true; }
        // 3 秒内不重复发同一个请求（文件被删 / 路径失效时不至于每帧重试）
        if (el._bzEnsuring && Date.now() - el._bzEnsuring < 3000) return false;
        el._bzEnsuring = Date.now();
        if (el._bzReleased) bzEnsureVideoSrc(el, () => this._ready(v));
        else this._waitMetadata(el, () => this._ready(v));   // 只等，不碰 src
        return false;
    },

    // 元数据到手后的统一收尾：两条成因共用这一个出口，别再各自写一份。
    // 走到这里 readyState 必然 >= 1，所以 _seek 里的 _ensure 会直接返回 true，
    // 不会再绕回本轮 —— 递归在这里断掉。
    _ready(v) {
        const el = v.video;
        el._bzEnsuring = 0;
        if (!this.enabled) return;              // 等元数据期间已退出同步
        bzShowFrame(el, true);                  // 此前顶的是海报，切回 video
        this.refreshFrames(v);
        this._seek(v, true);                    // 补到当前同步帧，别停在释放时的位置
        if (this._pendingPlay && this.videos.length
            && this.videos.every(x => x.video.readyState >= 1)) {
            this._pendingPlay = false;
            this.play();                        // 齐了，续上用户点的那次播放
        }
    },

    // 只等元数据，不改 src。loadedmetadata 与 error 各挂一次：_bzWaitMd 挡住
    // 重复挂载，error 分支必须清标志，否则文件读不出时这条 v 永久不再重试。
    _waitMetadata(el, done) {
        if (el._bzWaitMd) return;
        el._bzWaitMd = true;
        el.addEventListener("loadedmetadata", () => {
            el._bzWaitMd = false; done();
        }, { once: true });
        el.addEventListener("error", () => { el._bzWaitMd = false; }, { once: true });
    },

    // 帧数回填：scan 时缓冲若已被释放，duration 是 NaN → frames 算成 0 →
    // maxFrame 锁在 0，滑块和逐帧全部无效。元数据到手后补一次，并写回节点复用。
    refreshFrames(v) {
        if (v.frames > 0) return;
        const n = v.node._painter_frames
            || (v.video.duration ? Math.round(v.video.duration * v.fps) : 0);
        if (n > 0) { v.frames = n; v.node._painter_frames = n; this.updateBar(); }
    },

    _seek(v, force) {
        if (!this._ensure(v)) return;
        const t = this.frame / v.fps;
        if (force || Math.abs(v.video.currentTime - t) > 0.5 / v.fps) v.video.currentTime = t;
    },

    enable() {
        // 同步是个开关不是一次性动作：集合允许为空（比如全在视口外），
        // 滚进来后 watch 会自动补上 —— 不该在这里静默失败，点了菜单没反应最坑
        this.enabled = true;
        this.playing = false;
        this._pendingPlay = false;
        this.scan();
        // 同步态 = 缓冲驻留态：节点出片后会立刻把 src 抽掉只留海报，
        // 不先装回，下面所有 seek / play 都落在 readyState 0 上（整条链静默失效）。
        this.videos.forEach(v => this._ensure(v));
        // 同步期间所有片段（含视口外）都停下自播：视口外的连解码都不该有
        this.eachVideo(v => { v.pause(); v.playbackRate = v._bzRate || 1; });
        this.showBar();
        this.timer = setInterval(() => this.watch(), 200);
    },

    disable() {
        this.enabled = false;       // 先落标志：下面的排程释放要靠它放行
        this.playing = false;
        this._pendingPlay = false;
        if (this.timer) { clearInterval(this.timer); this.timer = null; }
        // 退出同步**不恢复自播**：各片段停在当前帧，要再看由用户点画面/播放钮
        // （bzEnsureVideoSrc 会原样装回）。旧实现在这里 play() 所有视频（含视口外），
        // muted 视频被浏览器直接放行自动播放 → 3 个节点 = 3 路 loop 无限解码，
        // 实测空闲 CPU 148%、风扇狂转。根因就这一行，不是补丁。
        this.eachVideo(v => {
            v.pause();
            v.playbackRate = v._bzRate || 1;
            // 画面切回海报，并按常规空闲策略排程释放：同步期间没交还的缓冲在这里还
            if (v.getAttribute("src")) {
                if (v.parentElement?.querySelector("img.bz-still")) bzShowFrame(v, false);
                bzScheduleRelease(v);
            }
        });
        this.videos = [];
        this.hideBar();
    },

    // 播放交给 video 原生连续解码 —— 「一卡一卡」的根因就是逐帧 seek：
    // seek 到非关键帧必须回退到前一个 IDR 重新解码，多路同时做必然跟不上帧率。
    // 帧号轴统一按片段帧率，其余片段用固定 playbackRate 换算；rate 只在起播时
    // 设一次、中途不动，所以不会触发解码速率切换。
    async play() {
        if (this.playing || !this.videos.length) return;
        // 释放态（readyState 0）下 targets 会是空数组 → 点了完全没反应。
        // 先统一装回，元数据齐了由 _ensure 回调续上这次播放意图。
        if (this.videos.some(v => v.video.readyState < 1)) {
            this._pendingPlay = true;
            this.videos.forEach(v => this._ensure(v));
            return;
        }
        this.playing = true;
        const targets = this.videos.filter(v => v.video.readyState >= 1);
        if (!targets.length) { this.playing = false; return; }
        // 停在末帧时按播放，从 0 重来：否则一起来就被末尾判定拉回，闪一下
        if (this.frame >= this.maxFrame) this.setFrame(0, false);
        const frame = this.frame;
        await Promise.all(targets.map(v => this._seekAndWait(v, frame)));
        if (!this.playing) return;        // 等待期间被暂停或关闭
        targets.forEach(v => {
            // 缓冲可能已被空闲释放：装回再起播（未释放时这是同步直达）
            bzEnsureVideoSrc(v.video, () => {
                v.video.playbackRate = this._rate(v);
                v.video.play().catch(() => {});
            });
        });
        this.updateBar();
    },

    // 各片段相对帧号轴的播放速率：轴 24fps 配 30fps 片段即 0.8，再乘用户倍速。
    // 用户倍速必须在这里并入：本控制器持续改写 playbackRate，单独在外面设会被冲掉。
    _rate(v) {
        return (this.fps / (v.fps || 24)) * (v.video._bzRate || 1);
    },

    // 用户改倍速后重算所有片段的速率（只在被调时写，watch 里不碰）
    refreshRate() {
        this.videos.forEach(v => { v.video.playbackRate = this._rate(v); });
    },

    // 等 seek 落地再起播，起播参差就只剩毫秒级；超时兜底避免个别片段拖住整体
    _seekAndWait(v, frame) {
        const t = frame / v.fps;
        if (Math.abs(v.video.currentTime - t) <= 0.5 / v.fps) return Promise.resolve();
        return new Promise(resolve => {
            let done = false;
            const finish = () => {
                if (done) return;
                done = true;
                v.video.removeEventListener("seeked", finish);
                resolve();
            };
            v.video.addEventListener("seeked", finish);
            setTimeout(finish, 400);
            v.video.currentTime = t;
        });
    },

    // 停下原生播放但不回拉位置：拖动 / 逐帧要立刻定位，回拉等于白跑一次 seek
    _stopPlayback() {
        if (!this.playing) return;
        this.playing = false;
        this.videos.forEach(v => { v.video.pause(); v.video.playbackRate = v.video._bzRate || 1; });
    },

    // 暂停 = 停下播放并把公共进度拉回帧号，让所有人重新严格对齐。
    // playbackRate 已按帧率换算，各片段的 currentTime 就是公共进度，任取一个即可。
    pause() {
        if (!this.playing) return;
        this._stopPlayback();
        const v = this.videos[0];
        if (v) this.setFrame(Math.round(v.video.currentTime * this.fps), true);
    },

    togglePlay() {
        if (this.playing) this.pause();
        else this.play();
    },

    // 逐帧：暂停后单步，天然精确到帧
    step(delta) {
        this._stopPlayback();
        this.setFrame(this.frame + delta, true);
    },

    // 拖动帧滑块：直接落到目标帧
    seekFrame(k) {
        this._stopPlayback();
        this.setFrame(k, true);
    },

    // 常驻低频监视（200ms）：视口进出、播放末尾回绕、控制条刷新。
    // 播放期间这里一个字都不往 currentTime / playbackRate 上写，不干扰解码。
    watch() {
        if (!this.enabled) return;
        const prev = this.videos;
        this.scan();
        const nowNodes = new Set(this.videos.map(v => v.node));

        // 滚出视口的：立刻停解码，不再参与同步
        prev.forEach(v => { if (!nowNodes.has(v.node)) v.video.pause(); });

        // 释放态的视频捞不起来（_join 要求 readyState >= 2，会一直早退），
        // 所以先补装回；非播放态同样要装，否则拖滑块命中 readyState 0 依然没反应
        this.videos.forEach(v => this._ensure(v));

        // 播放态不变量：视口内每个片段都该在播。刚滚进视口的、元数据迟到还没被
        // 起播的，都由 _join 补上；已就位在播的直接返回。
        if (this.playing) this.videos.forEach(v => this._join(v));

        // 播到最短片段的末尾就整体回绕，否则长的还在走、短的已经自己循环了
        const pacer = this.videos[0];
        if (this.playing && pacer) {
            const end = (this.maxFrame + 1) / this.fps;
            if (pacer.video.currentTime >= end) {
                this._stopPlayback();
                this.videos.forEach(v => v.video.pause());
                this.setFrame(0, true);
                return;
            }
        }
        this.updateBar();
    },

    // 让一个片段归位到当前帧并起播；已就位在播的直接返回。
    // 用元素上的标记防重入：seek 最长等 400ms，而 watch 每 200ms 一轮。
    _join(v) {
        const el = v.video;
        if (el._bz_joining || el.seeking || el.readyState < 2 || !el.paused) return;
            el._bz_joining = true;
            this._seekAndWait(v, this.frame).then(() => {
                el._bz_joining = false;
                if (!this.enabled || !this.playing || !el.paused) return;
                if (!isNodeVisible(v.node)) return;   // 等待期间已滚出视口
                bzEnsureVideoSrc(el, () => {           // 缓冲被释放过就先装回
                    el.playbackRate = this._rate(v);
                    el.play().catch(() => {});
                });
            });
    },

    showBar() {
        if (this.bar) { this.bar.style.display = "flex"; this.updateBar(); return; }

        const bar = document.createElement("div");
        bar.style.cssText = `
            position:fixed; left:50%; top:52px; transform:translateX(-50%);
            z-index:99999; display:flex; align-items:center; gap:8px;
            padding:6px 14px; border-radius:999px;
            background:rgba(20,22,29,0.92); backdrop-filter:blur(14px);
            border:1px solid rgba(255,255,255,0.12);
            box-shadow:0 10px 28px rgba(0,0,0,0.5);
            font-family:-apple-system,'PingFang SC','Microsoft YaHei','Segoe UI',sans-serif;
            font-size:12px; color:#f2f4f8; user-select:none;
        `;
        bar.innerHTML = `
            <style>
                .bz-sb-title { color:#a3e635; font-size:11.5px; font-weight:700; white-space:nowrap; }
                .bz-sb-btn { width:24px; height:24px; display:inline-flex; align-items:center; justify-content:center;
                    background:rgba(255,255,255,0.06); border:1px solid rgba(255,255,255,0.10); border-radius:999px;
                    cursor:pointer; font-size:12px; color:#d4d8e4; padding:0; line-height:1; transition:all .14s; }
                .bz-sb-btn:hover { background:rgba(99,102,241,0.30); border-color:rgba(99,102,241,0.6); color:#fff; }
                .bz-sb-seek { width:180px; height:4px; cursor:pointer; accent-color:#6366f1; margin:0; }
                .bz-sb-time { min-width:82px; text-align:center; color:#a6afbf; font-size:11px;
                    font-family:ui-monospace,Consolas,monospace; font-variant-numeric:tabular-nums; white-space:nowrap; }
            </style>
            <span class="bz-sb-title">🎬 同步</span>
            <button class="bz-sb-btn" data-act="prev" title="上一帧">◀</button>
            <button class="bz-sb-btn" data-act="play" title="播放/暂停">▶️</button>
            <button class="bz-sb-btn" data-act="next" title="下一帧">▶</button>
            <input class="bz-sb-seek" data-act="seek" type="range" min="0" max="0" value="0">
            <span class="bz-sb-time" data-act="time">0 / 0</span>
            <button class="bz-sb-btn" data-act="close" title="退出同步">✕</button>
        `;
        document.body.appendChild(bar);
        this.bar = bar;

        bar.querySelector('[data-act="play"]').addEventListener("click", () => this.togglePlay());
        bar.querySelector('[data-act="prev"]').addEventListener("click", () => this.step(-1));
        bar.querySelector('[data-act="next"]').addEventListener("click", () => this.step(1));
        bar.querySelector('[data-act="close"]').addEventListener("click", () => this.disable());
        bar.querySelector('[data-act="seek"]').addEventListener("input", (e) => this.seekFrame(+e.target.value));
        this.updateBar();
    },

    hideBar() {
        if (this.bar) this.bar.style.display = "none";
    },

    updateBar() {
        if (!this.bar) return;
        const max = this.maxFrame;
        // 播放时进度由解码推进，暂停/逐帧时由 this.frame 决定；
        // playbackRate 已按帧率换算，任取一个片段的 currentTime 就是公共进度
        const pacer = this.videos[0];
        const frame = this.playing && pacer
            ? Math.max(0, Math.min(Math.round(pacer.video.currentTime * this.fps), max))
            : this.frame;
        const titleEl = this.bar.querySelector(".bz-sb-title");
        const playBtn = this.bar.querySelector('[data-act="play"]');
        const seek = this.bar.querySelector('[data-act="seek"]');
        const timeEl = this.bar.querySelector('[data-act="time"]');
        titleEl.textContent = `🎬 同步 · ${this.videos.length}个`;
        playBtn.textContent = this.playing ? "⏸️" : "▶️";
        if (seek.max !== String(max)) seek.max = String(max);
        if (seek.value !== String(frame)) seek.value = String(frame);
        timeEl.textContent = `${frame} / ${max}`;
    },
};

// 暴露到全局，方便控制台手动调进度（如 VideoSyncController.setFrame(120, true)）
window.VideoSyncController = VideoSyncController;

// 版本标记必须打在文件最外层：ComfyUI 批量加载扩展时，只要有别的扩展 404/失败，
// 整批 setup() 都会被跳过，写在 setup 里的日志永远不会出现，等于没有验证手段
console.log("[班长视频合并] 前端 v2.0 已加载（WebGL2 实时电影调色引擎 + .cube 3D LUT + 35mm 胶片质感 + 分屏滑杆对比）");

/** 面板与悬浮影院主样式只注入一次（方案 C：默认星夜暗室 + 一键切柔光白瓷） */
function bzInjectTuneStyle() {
    const old = document.getElementById("bz-tune-style");
    if (old) old.remove();
    const s = document.createElement("style");
    s.id = "bz-tune-style";
    s.textContent = `
/* ── 悬浮影院主容器双模变量 ── */
.bz-video-preview {
  position:relative; display:flex; flex-direction:column; width:100%; overflow:hidden;
  box-sizing:border-box; border-radius:12px; border:1px solid var(--vc-line);
  background:var(--vc-bg); color:var(--vc-ink);
  font:12px/1.4 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  color-scheme:dark;
  --vc-bg:#14161d; --vc-surf:#1c1f29; --vc-surf2:#242836; --vc-deep:#101218;
  --vc-ink:#f2f4f8; --vc-ink2:#a6afbf; --vc-ink3:#7e8799;
  --vc-line:rgba(255,255,255,.09); --vc-line2:rgba(255,255,255,.15);
  --vc-accent:#6366f1; --vc-accent-soft:rgba(99,102,241,.20); --vc-accent-line:rgba(99,102,241,.55);
  --vc-lime:#a3e635; --vc-lime-ink:#142605;
  --vc-play-bg:#f2f4f8; --vc-play-ink:#14161d;
}
.bz-video-preview[data-theme="light"] {
  color-scheme:light;
  --vc-bg:#f2f4f9; --vc-surf:#ffffff; --vc-surf2:#f5f7fc; --vc-deep:#e9edf6;
  --vc-ink:#16181f; --vc-ink2:#4b5565; --vc-ink3:#768094;
  --vc-line:#e2e6f0; --vc-line2:#cfd6e4;
  --vc-accent:#5b6bff; --vc-accent-soft:rgba(91,107,255,.12); --vc-accent-line:rgba(91,107,255,.45);
  --vc-lime:#a3e635; --vc-lime-ink:#1a2e05;
  --vc-play-bg:#16181f; --vc-play-ink:#ffffff;
}
.bz-video-preview * { box-sizing:border-box; }
.bz-video-preview [hidden] { display:none !important; }

/* ── 顶栏（极简单行摘要胶囊 + 状态丸 + 快捷工具） ── */
.bz-cinema-top {
  flex:0 0 38px; height:38px; display:flex; align-items:center; justify-content:space-between;
  gap:6px; padding:0 8px; background:var(--vc-surf); border-bottom:1px solid var(--vc-line);
  user-select:none;
}
.bz-cinema-top-l, .bz-cinema-top-r { display:flex; align-items:center; gap:5px; min-width:0; }
.bz-cinema-top-l { flex:1 1 auto; }
.bz-cinema-top-r { flex:0 0 auto; }
.bz-vc-pill {
  display:inline-flex; align-items:center; gap:5px; max-width:100%; height:24px; padding:0 9px;
  border-radius:999px; border:1px solid var(--vc-line2); background:var(--vc-surf2);
  color:var(--vc-ink2); font:inherit; font-size:11px; cursor:pointer; white-space:nowrap;
  transition:border-color .14s, color .14s, background .14s;
}
.bz-vc-pill:hover { border-color:var(--vc-accent-line); color:var(--vc-ink); }
.bz-vc-pill[aria-expanded="true"] { border-color:var(--vc-accent); color:var(--vc-ink); background:var(--vc-accent-soft); }
.bz-vc-pill-txt { overflow:hidden; text-overflow:ellipsis; white-space:nowrap; min-width:0; }
.bz-vc-status {
  display:inline-flex; align-items:center; gap:5px; height:24px; padding:0 9px;
  border-radius:999px; font-size:11px; font-weight:700; white-space:nowrap;
  background:var(--vc-surf2); border:1px solid var(--vc-line2); color:var(--vc-ink2);
  font-variant-numeric:tabular-nums;
}
.bz-vc-status::before { content:""; width:6px; height:6px; border-radius:50%; background:var(--vc-ink3); }
.bz-vc-status[data-ready="true"] { background:var(--vc-lime); border-color:transparent; color:var(--vc-lime-ink); }
.bz-vc-status[data-ready="true"]::before { background:#15803d; }
.bz-vc-icon-btn {
  display:inline-flex; align-items:center; justify-content:center; gap:3px; height:24px; min-width:24px;
  padding:0 7px; border-radius:999px; border:1px solid var(--vc-line2); background:var(--vc-surf2);
  color:var(--vc-ink2); font:inherit; font-size:11px; cursor:pointer; transition:all .14s;
}
.bz-vc-icon-btn:hover:not(:disabled) { border-color:var(--vc-accent-line); color:var(--vc-ink); }
.bz-vc-icon-btn:disabled { opacity:.38; cursor:default; }

/* ── 顶栏展开的导出设置抽屉 ── */
.bz-cinema-drawer {
  flex:0 0 auto; padding:9px 10px 10px; background:var(--vc-surf); border-bottom:1px solid var(--vc-line);
  display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:7px 9px;
}
.bz-vc-fld { display:flex; flex-direction:column; gap:3px; min-width:0; }
.bz-vc-fld.full { grid-column:1 / -1; }
.bz-vc-fld > span { font-size:10.5px; color:var(--vc-ink3); }
.bz-vc-fld input, .bz-vc-fld select {
  width:100%; min-width:0; height:27px; padding:2px 7px; border-radius:7px;
  border:1px solid var(--vc-line2); background:var(--vc-surf2); color:var(--vc-ink);
  font:inherit; font-size:11.5px; font-variant-numeric:tabular-nums; outline:none;
}
.bz-vc-fld input:focus, .bz-vc-fld select:focus { border-color:var(--vc-accent); }
.bz-vc-toggles { grid-column:1 / -1; display:flex; align-items:center; gap:14px; flex-wrap:wrap; padding-top:2px; }
.bz-vc-toggle { display:inline-flex; align-items:center; gap:6px; font-size:11.5px; color:var(--vc-ink2); cursor:pointer; }
.bz-vc-switch {
  appearance:none; -webkit-appearance:none; width:30px; height:17px; border-radius:999px;
  background:var(--vc-line2); position:relative; cursor:pointer; margin:0; transition:background .15s;
}
.bz-vc-switch::after {
  content:""; position:absolute; top:2px; left:2px; width:13px; height:13px;
  border-radius:50%; background:#fff; box-shadow:0 1px 2px rgba(0,0,0,.25); transition:transform .15s;
}
.bz-vc-switch:checked { background:var(--vc-accent); }
.bz-vc-switch:checked::after { transform:translateX(13px); }

/* ── 核心 16:9 审片视口 ── */
.bz-cinema-stage {
  position:relative; flex:1 1 auto; min-height:0; width:100%; background:#0a0b0f;
  display:flex; align-items:center; justify-content:center; overflow:hidden;
}
.bz-cinema-stage > video,
.bz-cinema-stage > img.bz-still {
  width:100%; height:100%; object-fit:contain; background:#000; display:block; cursor:pointer;
}
.bz-cinema-empty {
  display:flex; flex-direction:column; align-items:center; justify-content:center; gap:6px;
  color:#7e8799; text-align:center; padding:18px; user-select:none; pointer-events:none;
}
.bz-cinema-empty-ico {
  width:38px; height:38px; border-radius:12px; display:flex; align-items:center; justify-content:center;
  background:rgba(99,102,241,.14); border:1px solid rgba(99,102,241,.30); font-size:18px;
}
.bz-cinema-empty b { font-size:12.5px; color:#d2d7e3; font-weight:600; }
.bz-cinema-empty span { font-size:11px; color:#7e8799; }
.bz-fold-btn {
  position:absolute; top:8px; right:8px; z-index:20;
  height:24px; min-width:24px; padding:0 7px; border-radius:999px;
  border:1px solid rgba(255,255,255,.18); background:rgba(16,18,24,.64); backdrop-filter:blur(6px);
  color:#e4e7ef; cursor:pointer; font-size:12px; line-height:1; display:none; align-items:center; justify-content:center;
}
.bz-video-preview.video-only .bz-fold-btn { display:inline-flex; }

/* ── 底部双行悬浮控制岛 ── */
.bz-controls-bar {
  position:relative; flex:0 0 auto; width:100%; background:var(--vc-surf);
  border-top:1px solid var(--vc-line); padding:7px 10px 6px;
  display:flex; flex-direction:column; gap:5px; overflow:visible; user-select:none;
}
.bz-ctrl-main { display:flex; align-items:center; gap:6px; min-height:28px; }
.bz-ctrl-play {
  width:28px; height:28px; border-radius:50%; border:0; background:var(--vc-play-bg);
  color:var(--vc-play-ink); display:inline-flex; align-items:center; justify-content:center;
  cursor:pointer; font-size:12px; flex:0 0 auto; transition:transform .1s, opacity .14s;
}
.bz-ctrl-play:hover { opacity:.9; }
.bz-ctrl-play:active { transform:scale(.94); }
.bz-ctrl-step {
  width:24px; height:24px; border-radius:7px; border:1px solid var(--vc-line2);
  background:var(--vc-surf2); color:var(--vc-ink2); display:inline-flex; align-items:center;
  justify-content:center; cursor:pointer; font-size:10px; padding:0; flex:0 0 auto;
}
.bz-ctrl-step:hover { border-color:var(--vc-accent-line); color:var(--vc-ink); }
.bz-ctrl-seek {
  flex:1 1 auto; min-width:40px; height:6px; margin:0; cursor:pointer; appearance:none;
  -webkit-appearance:none; border-radius:999px; outline:none;
  background:linear-gradient(90deg, var(--vc-accent) 0%, var(--vc-lime) var(--prog, 0%), var(--vc-deep) var(--prog, 0%));
}
.bz-ctrl-seek::-webkit-slider-thumb {
  -webkit-appearance:none; width:12px; height:12px; border-radius:50%;
  background:#fff; border:2px solid var(--vc-accent); box-shadow:0 1px 4px rgba(0,0,0,.4);
}
.bz-ctrl-seek::-moz-range-thumb {
  width:12px; height:12px; border-radius:50%; background:#fff; border:2px solid var(--vc-accent);
}
.bz-ctrl-time {
  font-family:ui-monospace,SFMono-Regular,Consolas,monospace; font-variant-numeric:tabular-nums;
  font-size:11px; color:var(--vc-ink2); min-width:72px; text-align:center; flex:0 0 auto;
}
.bz-ctrl-btn {
  height:24px; min-width:24px; padding:0 6px; border-radius:7px; border:1px solid var(--vc-line);
  background:var(--vc-surf2); color:var(--vc-ink2); display:inline-flex; align-items:center;
  justify-content:center; gap:3px; cursor:pointer; font:inherit; font-size:11px; flex:0 0 auto;
}
.bz-ctrl-btn:hover { border-color:var(--vc-accent-line); color:var(--vc-ink); }
.bz-ctrl-btn.accent { background:var(--vc-accent-soft); border-color:var(--vc-accent-line); color:var(--vc-accent); font-weight:650; }
.bz-ctrl-meta {
  display:flex; align-items:center; justify-content:space-between; gap:8px;
  font-size:10.5px; color:var(--vc-ink3); min-height:16px; font-variant-numeric:tabular-nums;
}
.bz-ctrl-meta-l {
  display:inline-flex; align-items:center; gap:5px; min-width:0; overflow:hidden;
  text-overflow:ellipsis; white-space:nowrap; cursor:pointer;
}
.bz-ctrl-meta-l:hover { color:var(--vc-ink); }
.bz-ctrl-meta-r { white-space:nowrap; overflow:hidden; text-overflow:ellipsis; color:var(--vc-ink3); }

/* ── 调色台浮窗 · 方案 A：分页精控浮窗（同步白瓷 / 暗室主题，1:1 清晰像素） ── */
.bz-tune-panel{
  --tp-bg:#14161D;--tp-card:#1C1F2A;--tp-surf:#222634;--tp-line:#2B3040;--tp-line2:#383F54;
  --tp-ink:#F1F5F9;--tp-ink2:#94A3B8;--tp-ink3:#64748B;
  --tp-accent:#6373FF;--tp-accent-soft:rgba(99,115,255,.16);
  --tp-lime:#A3E635;--tp-lime-ink:#111827;
  --tp-cta:#6373FF;--tp-cta-hover:#5262F5;--tp-cta-ink:#FFFFFF;
  --tp-console:#101218;
  position:fixed;z-index:10000;width:380px;box-sizing:border-box;border-radius:16px;overflow:hidden;
  background:var(--tp-bg);border:1px solid var(--tp-line);
  box-shadow:0 18px 46px rgba(0,0,0,.55),0 2px 8px rgba(0,0,0,.35);
  font-family:-apple-system,'PingFang SC','Microsoft YaHei','Segoe UI',sans-serif;
  color:var(--tp-ink);user-select:none;
}
.bz-tune-panel[data-theme="light"]{
  --tp-bg:#F2F4F9;--tp-card:#FFFFFF;--tp-surf:#EAEFF6;--tp-line:#E2E8F0;--tp-line2:#CBD5E1;
  --tp-ink:#16181F;--tp-ink2:#64748B;--tp-ink3:#94A3B8;
  --tp-accent:#5B6BFF;--tp-accent-soft:rgba(91,107,255,.12);
  --tp-lime:#A3E635;--tp-lime-ink:#1A2E05;
  --tp-cta:#16181F;--tp-cta-hover:#272B38;--tp-cta-ink:#FFFFFF;
  --tp-console:#E8EDF5;
  box-shadow:0 18px 44px rgba(15,23,42,.18),0 2px 8px rgba(15,23,42,.07);
}
.bz-tune-panel *{box-sizing:border-box}
.bz-tune-head{
  display:flex;align-items:center;gap:4px;padding:10px 11px 9px;
  cursor:grab;border-bottom:1px solid var(--tp-line);
}
.bz-tune-head.is-dragging{cursor:grabbing}
.bz-tune-title-wrap{display:flex;align-items:center;gap:5px;flex:1;min-width:0}
.bz-tune-head b{font-size:12.5px;font-weight:700;letter-spacing:.2px;white-space:nowrap}
.bz-tune-live{
  display:inline-flex;align-items:center;gap:3px;padding:2px 6px;border-radius:999px;
  background:var(--tp-lime);color:var(--tp-lime-ink);font-size:9.5px;font-weight:700;white-space:nowrap;flex-shrink:0;
}
.bz-tune-live::before{content:"";width:5px;height:5px;border-radius:50%;background:currentColor}
.bz-tune-mini{
  background:var(--tp-card);border:1px solid var(--tp-line);color:var(--tp-ink2);cursor:pointer;
  font-size:10.5px;font-weight:600;line-height:1;padding:4.5px 6px;border-radius:7px;
  font-family:inherit;white-space:nowrap;flex-shrink:0;transition:all .14s;
}
.bz-tune-mini:hover{border-color:var(--tp-accent);color:var(--tp-ink)}
.bz-tune-mini.active{background:var(--tp-accent);border-color:var(--tp-accent);color:#fff}
.bz-tune-x{
  background:transparent;border:none;color:var(--tp-ink2);cursor:pointer;
  font-size:13px;line-height:1;width:24px;height:24px;border-radius:7px;
  display:inline-flex;align-items:center;justify-content:center;padding:0;
}
.bz-tune-x:hover{background:var(--tp-surf);color:var(--tp-ink)}

/* 电影预设条 */
.bz-preset-bar{
  display:flex;flex-wrap:wrap;gap:4px;padding:8px 12px 7px;
}
.bz-preset-chip{
  padding:3.5px 7.5px;border-radius:999px;font-size:10.5px;font-weight:500;cursor:pointer;
  border:1px solid var(--tp-line);background:var(--tp-card);color:var(--tp-ink2);
  font-family:inherit;white-space:nowrap;transition:all .14s;
}
.bz-preset-chip:hover{border-color:var(--tp-accent);color:var(--tp-ink)}
.bz-preset-chip.active{background:var(--tp-accent);border-color:var(--tp-accent);color:#fff;font-weight:600}

/* 4 分组胶囊 Tab */
.bz-tune-tabs{
  display:grid;grid-template-columns:repeat(4,1fr);gap:3px;
  margin:0 12px 9px;padding:3px;border-radius:10px;
  background:var(--tp-surf);border:1px solid var(--tp-line);
}
.bz-tune-tab{
  position:relative;border:none;background:transparent;color:var(--tp-ink2);
  font-size:11px;font-weight:600;font-family:inherit;padding:5px 2px;border-radius:7px;
  cursor:pointer;display:inline-flex;align-items:center;justify-content:center;gap:4px;
  transition:all .14s;white-space:nowrap;
}
.bz-tune-tab:hover{color:var(--tp-ink)}
.bz-tune-tab.active{
  background:var(--tp-card);color:var(--tp-accent);
  box-shadow:0 1px 4px rgba(0,0,0,.12);
}
.bz-tab-dot{
  width:5px;height:5px;border-radius:50%;background:var(--tp-accent);
  opacity:0;transform:scale(.5);transition:all .15s;
}
.bz-tune-tab.has-mod .bz-tab-dot{opacity:1;transform:scale(1)}

/* 参数主白瓷/暗室卡 */
.bz-tune-body{padding:0 12px 10px}
.bz-tune-pane{
  display:none;background:var(--tp-card);border:1px solid var(--tp-line);
  border-radius:12px;padding:11px 12px 8px;
}
.bz-tune-pane.active{display:block}
.bz-pane-hd{
  display:flex;align-items:center;justify-content:space-between;margin-bottom:9px;
}
.bz-pane-hd span{font-size:11.5px;font-weight:700;color:var(--tp-ink)}
.bz-pane-rst{
  border:none;background:transparent;color:var(--tp-ink3);font-size:10.5px;cursor:pointer;
  padding:2px 6px;border-radius:6px;font-family:inherit;
}
.bz-pane-rst:hover{background:var(--tp-surf);color:var(--tp-accent)}

.bz-tune-grid-optic{display:grid;grid-template-columns:1fr 1fr;gap:4px 12px}
.bz-tune-grid-optic .bz-slider-item.is-wide{grid-column:1 / -1}

.bz-slider-item{margin-bottom:6px}
.bz-row{display:flex;align-items:center;justify-content:space-between;margin:0 0 3px;gap:6px}
.bz-row span{font-size:11px;color:var(--tp-ink2);white-space:nowrap}
.bz-row b{
  font-size:11px;font-weight:650;color:var(--tp-ink);
  font-family:ui-monospace,'Cascadia Code',Consolas,monospace;font-variant-numeric:tabular-nums;
}
.bz-row b.is-mod{color:var(--tp-accent)}

.bz-lut-row{display:flex;gap:6px;align-items:center;margin:2px 0 11px}
.bz-lut-select{
  flex:1;min-width:0;height:28px;padding:0 8px;border-radius:8px;font-size:11.5px;font-family:inherit;
  background:var(--tp-surf);border:1px solid var(--tp-line2);color:var(--tp-ink);outline:none;
}
.bz-lut-select:focus{border-color:var(--tp-accent)}
.bz-lut-select option{background:var(--tp-card);color:var(--tp-ink)}
.bz-lut-tip{font-size:10.5px;color:var(--tp-ink3);line-height:1.45;margin-top:4px}

.bz-tune-range{-webkit-appearance:none;appearance:none;width:100%;height:16px;margin:0;background:transparent;cursor:pointer;display:block}
.bz-tune-range::-webkit-slider-runnable-track{
  height:4px;border-radius:999px;
  background:linear-gradient(to right,var(--tp-accent) 0 var(--p),var(--tp-line2) var(--p) 100%);
}
.bz-tune-range.is-temp::-webkit-slider-runnable-track{
  background:linear-gradient(to right,#60A5FA 0%,#94A3B8 50%,#F59E0B 100%);
}
.bz-tune-range.is-tint::-webkit-slider-runnable-track{
  background:linear-gradient(to right,#22C55E 0%,#94A3B8 50%,#E879F9 100%);
}
.bz-tune-range::-webkit-slider-thumb{
  -webkit-appearance:none;width:13px;height:13px;margin-top:-4.5px;border-radius:50%;
  background:#fff;border:2px solid var(--tp-accent);box-shadow:0 1px 4px rgba(0,0,0,.32);
  transition:transform .1s;
}
.bz-tune-range:hover::-webkit-slider-thumb{transform:scale(1.12)}
.bz-tune-range.is-temp::-webkit-slider-thumb,
.bz-tune-range.is-tint::-webkit-slider-thumb{border-color:var(--tp-ink2)}
.bz-tune-range::-moz-range-track{height:4px;border-radius:999px;background:var(--tp-line2)}
.bz-tune-range::-moz-range-progress{height:4px;border-radius:999px;background:var(--tp-accent)}
.bz-tune-range::-moz-range-thumb{width:11px;height:11px;border-radius:50%;background:#fff;border:2px solid var(--tp-accent)}

/* 底部操作与控制台 */
.bz-tune-foot{display:flex;gap:8px;padding:0 12px 9px}
.bz-btn{
  flex:.72;height:32px;border-radius:9px;font-size:11.5px;font-weight:600;cursor:pointer;
  border:1px solid var(--tp-line2);background:var(--tp-card);color:var(--tp-ink);
  font-family:inherit;transition:all .14s;
}
.bz-btn:hover{border-color:var(--tp-accent);color:var(--tp-accent)}
.bz-btn.main{
  flex:1.65;background:var(--tp-cta);border-color:var(--tp-cta);color:var(--tp-cta-ink);font-weight:700;
}
.bz-btn.main:hover:not(:disabled){background:var(--tp-cta-hover);border-color:var(--tp-cta-hover)}
.bz-btn.main:disabled{opacity:.65;cursor:wait}
.bz-tune-console{
  display:flex;align-items:center;gap:6px;padding:7px 12px;
  background:var(--tp-console);border-top:1px solid var(--tp-line);
  font-family:ui-monospace,'Cascadia Code',Consolas,monospace;font-size:10.5px;color:var(--tp-ink2);
}
.bz-tune-console-tag{color:var(--tp-accent);font-weight:700;flex-shrink:0}
.bz-tune-msg{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0;flex:1}
.bz-split-handle{position:absolute;top:0;bottom:0;width:22px;margin-left:-11px;z-index:11;cursor:ew-resize;
display:none;align-items:center;justify-content:center;touch-action:none;}
.bz-split-handle::before{content:"◀▶";font-size:9px;letter-spacing:-1px;padding:3px 4px;border-radius:999px;
background:rgba(20,22,30,.85);color:#fff;border:1px solid rgba(255,255,255,.55);box-shadow:0 2px 8px rgba(0,0,0,.45);}

/* ── 全屏观看态 ── */
.bz-video-preview:fullscreen{background:#000 !important;border:0 !important;border-radius:0 !important}
.bz-video-preview:fullscreen > .bz-cinema-top,
.bz-video-preview:fullscreen > .bz-cinema-drawer,
.bz-video-preview:fullscreen > .painter-info-panel,
.bz-video-preview:fullscreen .bz-fold-btn,
.bz-video-preview:fullscreen .bz-tune-btn,
.bz-video-preview:fullscreen .bz-ctrl-meta{display:none !important}
`;
    document.head.appendChild(s);
}

/**
 * 构建/更新「泛光 → 暖晕 → 柔雾」SVG 滤镜（每节点复用同一个 <filter id="bz-bloom-<id>">）
 * CSS filter 做不出「只让亮部发光」（blur 会糊整张图），必须走 SVG：
 *   亮度矩阵取亮度 → 阈值截断 → 抠出原色高光 → 高斯模糊 →（暖晕分支另走一条阈值再染红橙）
 *   → 分别叠加 → 柔焦混底 + 降对比抬黑位
 * 与后端 _apply_tuning 的泛光/暖晕/柔雾分支同构，同样只用单次高斯。
 * t: 调色参数对象（含 width）
 */
function bzBuildBloomFilter(nodeId, t) {
    let defs = document.getElementById("bz-bloom-defs");
    if (!defs) {
        defs = document.createElementNS("http://www.w3.org/2000/svg", "svg");
        defs.id = "bz-bloom-defs";
        defs.setAttribute("width", "0");
        defs.setAttribute("height", "0");
        defs.style.cssText = "position:absolute;width:0;height:0;overflow:hidden;pointer-events:none";
        document.body.appendChild(defs);
    }
    const id = "bz-bloom-" + nodeId;
    let f = defs.querySelector('filter[id="' + id + '"]');
    if (!f) {
        f = document.createElementNS("http://www.w3.org/2000/svg", "filter");
        f.setAttribute("id", id);
        defs.appendChild(f);
    }

    const bloom = +t.bloom || 0;
    const warm = +t.warm || 0;
    const soft = +t.soft || 0;
    const W = t.width || 400;
    // 阈值线性截断：out = slope*in + intercept（低于起点的被压成 0）
    const cut = (thr) => {
        const span = Math.max(0.05, 1 - thr);
        return [(1 / span).toFixed(4), (-thr / span).toFixed(4)];
    };
    const [bs, bi] = cut(t.bloomThr == null ? 0.75 : +t.bloomThr);
    const [ws, wi] = cut(t.warmThr == null ? 0.70 : +t.warmThr);
    // stdDeviation 按预览宽度换算，保证与后端「相对画面比例」一致
    const sdB = ((+t.bloomRad || 4) * 0.005 * W).toFixed(2);
    const sdW = ((+t.warmRad || 5) * 0.005 * W).toFixed(2);
    // 柔焦与后端同一套系数：混入比例 / 半径（按宽度取比例）/ 灰雾降对比抬黑位
    const mix = soft * 0.5;
    const sdS = ((+t.softRad || 4) * 0.0022 * W).toFixed(2);
    const haze = +t.haze || 0;
    const cSlope = (1 - haze * 0.18).toFixed(4);
    const cIntercept = (haze * 0.055 - (1 - haze * 0.18) * 0.5 + 0.5).toFixed(4);

    const parts = [];
    parts.push(`<feColorMatrix in="SourceGraphic" type="matrix" result="lum" values="0.299 0.587 0.114 0 0  0.299 0.587 0.114 0 0  0.299 0.587 0.114 0 0  0 0 0 1 0"/>`);
    // ── 泛光分支 ──
    parts.push(`<feComponentTransfer in="lum" result="maskB">
        <feFuncR type="linear" slope="${bs}" intercept="${bi}"/>
        <feFuncG type="linear" slope="${bs}" intercept="${bi}"/>
        <feFuncB type="linear" slope="${bs}" intercept="${bi}"/>
    </feComponentTransfer>`);
    parts.push(`<feComposite in="SourceGraphic" in2="maskB" operator="arithmetic" k1="1" k2="0" k3="0" k4="0" result="brightB"/>`);
    parts.push(`<feGaussianBlur in="brightB" stdDeviation="${sdB}" result="glowB"/>`);
    parts.push(`<feComposite in="SourceGraphic" in2="glowB" operator="arithmetic" k1="0" k2="1" k3="${bloom}" k4="0" result="mB"/>`);
    // ── 暖晕分支：独立阈值与半径，只把溢出光染成红橙（红几乎全留、蓝衰减最狠）──
    parts.push(`<feComponentTransfer in="lum" result="maskW">
        <feFuncR type="linear" slope="${ws}" intercept="${wi}"/>
        <feFuncG type="linear" slope="${ws}" intercept="${wi}"/>
        <feFuncB type="linear" slope="${ws}" intercept="${wi}"/>
    </feComponentTransfer>`);
    parts.push(`<feComposite in="SourceGraphic" in2="maskW" operator="arithmetic" k1="1" k2="0" k3="0" k4="0" result="brightW"/>`);
    parts.push(`<feGaussianBlur in="brightW" stdDeviation="${sdW}" result="glowW0"/>`);
    parts.push(`<feColorMatrix in="glowW0" type="matrix" result="glowW" values="1.35 0 0 0 0  0 0.60 0 0 0  0 0 0.28 0 0  0 0 0 1 0"/>`);
    parts.push(`<feComposite in="mB" in2="glowW" operator="arithmetic" k1="0" k2="1" k3="${warm}" k4="0" result="mW"/>`);
    // ── 柔雾：混底柔焦 + 降对比抬黑位（放最后，连光晕一起柔化才像镜头整体柔光）──
    // 灰雾单独改动（柔雾强度增量为 0）也要走这段对比度调整，否则灰雾滑条「没反应」
    if (soft > 0.005 || haze > 0.005) {
        parts.push(`<feGaussianBlur in="mW" stdDeviation="${sdS}" result="softBlur"/>`);
        parts.push(`<feComposite in="mW" in2="softBlur" operator="arithmetic" k1="0" k2="${(1 - mix).toFixed(4)}" k3="${mix.toFixed(4)}" k4="0" result="softMix"/>`);
        parts.push(`<feComponentTransfer in="softMix">
            <feFuncR type="linear" slope="${cSlope}" intercept="${cIntercept}"/>
            <feFuncG type="linear" slope="${cSlope}" intercept="${cIntercept}"/>
            <feFuncB type="linear" slope="${cSlope}" intercept="${cIntercept}"/>
        </feComponentTransfer>`);
    }

    f.setAttribute("x", "-15%");
    f.setAttribute("y", "-15%");
    f.setAttribute("width", "130%");
    f.setAttribute("height", "130%");
    f.setAttribute("color-interpolation-filters", "sRGB");
    f.innerHTML = parts.join("\n");
}

/** 按当前参数拼出 CSS filter 串（饱和度用 CSS，泛光/暖晕/柔雾走 SVG 滤镜）
 *  注意：传入的应是「改动量」（相对基线的增量），见 refreshFilter 的基线增量模型 */
function bzFilterCss(nodeId, t) {
    // 不能写 (+t.sat || 1)：sat=0 会被 || 短路成 1，饱和度拉到 0 就「没反应」
    const s = +t.sat;
    let f = (Number.isFinite(s) && Math.abs(s - 1) >= 0.005) ? `saturate(${s})` : "";
    if ((+t.bloom || 0) > 0.005 || (+t.warm || 0) > 0.005 || (+t.soft || 0) > 0.005 || (+t.haze || 0) > 0.005) {
        bzBuildBloomFilter(nodeId, t);
        f = (f + ` url(#bz-bloom-${nodeId})`).trim();
    }
    return f;
}

/**
 * 👨‍🏫班长: 视频合并前端增强插件 (V5.0 结构化信息面板)
 * 
 * 信息面板结构:
 * ┌─ 标题栏（折叠按钮 | 📋 视频详情 | 复制全部 ─┐
 * ├─ 结构化字段行（文件/尺寸/帧数/时长/帧率/体积/编码）─┤
 * └─ 底部文件路径行（📁路径 | 📂打开目录 ─┘
 */

// 当前正在进行的那一次「应用并导出」。后端按批广播进度，按钮每 200ms 读一次
// 这里显示百分比；导出结束（成功或失败）立刻置空，避免下一段视频读到旧进度。
// 用 src 匹配：画布上可以有多个视频合并节点同时存在，广播是全局的。
let _bakeWatch = null;

app.registerExtension({
    name: "banzhang.VideoCombine",
    async setup() {
        // 调色导出进度：后端每批广播一次已处理帧数，这里只更新缓存值，
        // 显示由「应用并导出」按钮的定时器统一读，避免事件回调直接改 DOM
        api.addEventListener("banzhang.bake.progress", ({ detail }) => {
            if (!_bakeWatch || !detail || detail.src !== _bakeWatch.src) return;
            _bakeWatch.done = detail.done;
            _bakeWatch.total = detail.total;
        });
    },
    async beforeRegisterNodeDef(nodeType, nodeData) {
        if (nodeData.name !== "banzhangVideoCombine") return;

        const TOP_BAR_H = 38;
        const CONTROLS_HEIGHT = 64;
        const CONTROLS_IMAGE_H = 28;
        const DEFAULT_NODE_W = 520;
        const THEME_PROP = "bz_cinema_theme";
        // 固定画幅（方案 C）：画面高度恒等于「可用宽度 ÷ 画幅比」，与素材真实比例解耦。
        // 素材比例要等 metadata / 图片解码才拿得到，在那之前只能先用占位高度；而节点
        // 宽度恰恰也在这段时间里变（刷新恢复、拖拽），占位高度跟最终宽度对不上就是
        // 黑边的来源。画幅固定后高度只跟宽度走，任何时候算都是对的。
        const FRAME_AR = 16 / 9;
        const MAX_PREVIEW_H = 480;      // 画面高度上限：超宽节点不至于把节点撑到近千像素
        const DOM_W_INSET = 30;         // 节点宽 → 容器宽的官方内缩（实测 270→240 / 668→638，恒差 30）
        // 官方给 DOM 控件的实际高度 = computeSize()[1] + 4（widget 之间的固定间距 ——
        // 与「隐藏 widget 返回 [0,-4] 把自己抵消成 0」用的是同一个 4，实测返回值 330 →
        // computedHeight 334）。不减掉它，多出的 4px 会被画面的 flex 吃掉 → 画面比画幅
        // 高 4px → 上下各 2px 黑边。
        const WIDGET_GAP = 4;
        // 正在从工作流恢复（onConfigure）：此间一切自动重排都不许动节点尺寸
        let _bzConfiguring = false;
        const INFO_HEADER_H = 30;
        const INFO_ROW_H = 22;
        const INFO_PATH_ROW_H = 30;
        const INFO_PADDING = 16;   // 上下 padding 合计

        // 面板高度按字段数静态推算。
        // 不能用 scrollHeight 实测：computeSize 会在 onConfigure / 刷新等
        // DOM 尚未挂载的时机被调用，此时 scrollHeight 恒为 0，面板会被压成 0 高而消失。
        function calcInfoHeight(fieldCount, hasPath, collapsed) {
            if (collapsed) return INFO_HEADER_H;
            return INFO_HEADER_H + fieldCount * INFO_ROW_H + (hasPath ? INFO_PATH_ROW_H : 0) + INFO_PADDING;
        }

        const getExtraMenuOptions = nodeType.prototype.getExtraMenuOptions;
        nodeType.prototype.getExtraMenuOptions = function (_, options) {
            getExtraMenuOptions?.apply(this, arguments);
            options.push({
                content: "🔄 同步预览所有视频",
                checked: VideoSyncController.enabled,
                callback: () => {
                    VideoSyncController.enabled ? VideoSyncController.disable() : VideoSyncController.enable();
                }
            });
        };

        // ────────────────────────────────────────────
        // 尺寸模型（v1.18：照 VHS「视频合成」重写，见 VHS.core.js:434/2493）
        //   画面高度 = 预览宽度 ÷ 画面宽高比 —— **推导值，不是存储值**
        //   预览区高度 = 画面 + 控制条 + 详情 + DOM 边距，报给 widget.computeSize（定高）
        //   节点高度 = 官方 LGraphNode.computeSize()，由 fitHeight 对齐（只在内容变化时）
        //
        // 方向为什么反过来了：旧版是「面板贴合节点」——弹性分支 + 拖拽中每帧钳
        //   node.size。但 VueNodes 有一条 layout → liteNode 的**单向覆盖**（GraphView
        //   的 useLayoutSync，不是取大），拖拽中钳的值下一帧就被覆盖，于是
        //   「拉长 → 画面不跟随 → 松手回弹」，补丁越加越多（节流/指针监听/宽度外推）。
        //   VHS 反过来：**节点去追面板**，且只在内容变化时对齐一次 → 冲突源不存在。
        //
        // 为什么不能再存像素高度（v1.16 及更早）：
        //   画面用 object-fit:contain 等比居中，高度一旦不等于"宽度÷比例"就是黑边——
        //   存下来的时候看着正好，换个节点宽度、换个比例的视频、换个 DPR 就全歪了。
        // ────────────────────────────────────────────

        // DOM 层实际给预览区的高度 ≠ computedHeight。
        // 官方 GraphView 里是这样摆 DOM 控件的（GraphView-*.js）：
        //     r.size[1] = (widget.computedHeight ?? 50) - margin * 2
        // 即官方在 DOM 控件四周各留一个 widget.margin（实测 = 10）的边距。
        // 漏算这 20px，容器里的画面 flex 区就比目标矮 20px，
        // object-fit:contain 立刻在**左右**补出黑边（实测 770×402，AR 1.915 vs 片源 1.8）。
        // 这里读 widget.margin 现算而不是写死 10：以后官方改默认值也不会歪。
        // DOM 层在 DOM 控件四周各让开一个 widget.margin（官方 GraphView：
        //     r.size[1] = (widget.computedHeight ?? 50) - margin * 2
        // 所以 computeSize 报的高度必须**先加回**这 2×margin，DOM 元素才会正好是
        // 「画面 + 控制条 + 详情」的高度；漏掉它 object-fit:contain 立刻补出黑边。
        // 读 widget.margin 现算而不写死 10：以后官方改默认值也不会歪。
        function domChrome(widget) {
            const m = Number(widget?.margin ?? 10) * 2;
            const el = widget?.element;
            if (!el) return m;
            // 容器自带 1px 边框且 box-sizing:border-box → 内容区比元素矮 2px，
            // 不补回来画面就差这 2px，contain 立刻补出黑边。边框只跟样式有关，
            // 量到一次就缓存；DOM 还没挂载时 offsetHeight 是 0，测出来 0 就不缓存。
            if (el._bzChrome == null && el.offsetHeight > 0 && document.fullscreenElement !== el) {
                el._bzChrome = Math.max(0, el.offsetHeight - el.clientHeight);
            }
            return m + (el._bzChrome || 0);
        }

        // 控制条实际占多高：它不在 widgets 数组里（是预览容器的 DOM 子元素），
        // 高度只能自己问「这一行现在渲染了吗」，不能像 _painter_info_h 那样由面板维护。
        // 写死 CONTROLS_HEIGHT 会让图片模式（控制条 display:none）的节点凭空高出 44px：
        // 画面 flex 吃掉这段多余高度 → object-fit:contain 补成上下黑边 →
        // 表现为「画面不贴节点下边框」。与「仅画面模式折叠后底部留空白」同一类根因：
        // 模型假设某行一定存在，而不是先看它到底渲染没有。
        function topBarH(node) {
            return node._bz_video_only ? 0 : TOP_BAR_H;
        }

        function drawerH(node, widget) {
            if (node._bz_video_only || !node._bz_drawer_open) return 0;
            const d = widget?.element?.querySelector(".bz-cinema-drawer");
            return d ? (Math.ceil(d.scrollHeight) || 168) : 168;
        }

        function controlsH(widget) {
            const bar = widget?.element?.querySelector(".bz-controls-bar");
            if (!bar) return CONTROLS_HEIGHT;
            if (bar.style.display === "none") return 0;
            const main = bar.querySelector(".bz-ctrl-main");
            if (main && main.style.display === "none") return CONTROLS_IMAGE_H;
            return CONTROLS_HEIGHT;
        }

        // 预览区总高 = 顶栏 + 参数抽屉 + 16:9 画面 + 双行控制岛 + 详情面板 + DOM 层边距。
        function previewWantH(node, widget) {
            return Math.min(frameH(node, widget), MAX_PREVIEW_H)
                + topBarH(node) + drawerH(node, widget) + controlsH(widget)
                + (node._painter_info_h || 0) + domChrome(widget) - WIDGET_GAP;
        }

        // 画面可用宽度**必须实测**，不能像 VHS 那样写死 `node.size[0] - 20`：
        // VHS 的容器是它自己造的，我们的是官方 .dom-widget，左右另有一层读不到常量的
        // 内缩（实测节点 270 → 容器 240、668 → 638，恒差 30，远超 2×margin）。
        // 宽度估大 → 画面高跟着估大 → 节点比面板高一截（底部空白）+ 图片左右黑边。
        //
        // 绝不缓存「宽度绝对值」：DOM 宽度是官方在节点宽度变化后的**下一帧**才写进去的，
        // 那一帧读到的仍是旧宽度，缓存下来就被永久锁死（画面高度从此算错）。
        // 只缓存「节点宽 − 容器宽」这个差值 —— 它只跟官方布局有关、与当前宽度无关，
        // 用于 DOM 还没挂载（onConfigure / 移出视口）时兜底。
        function previewContentW(node, widget) {
            const el = widget?.element;
            // 全屏宽度属于播放器，不能写进画布节点的尺寸缓存。
            const live = document.fullscreenElement === el ? 0 : el?.clientWidth || 0;
            const nodeW = Math.round(node.size?.[0] || 0);
            if (live > 0) {
                if (nodeW > 0) node._bz_winset = nodeW - live;   // 只记差值，不记绝对值
                return live;   // clientWidth 已排掉 1px 边框，就是真正能画画的宽度
            }
            const inset = Number.isFinite(node?._bz_winset) ? node._bz_winset : DOM_W_INSET;
            return Math.max(0, nodeW - inset);
        }

        // 画面高度 = 可用宽度 ÷ 固定画幅比（方案 C）。
        // 不再读素材的真实宽高比：那玩意要等视频 metadata / 图片解码才有，在那之前
        // 只能占位，而节点宽度恰恰也在这段时间里变（刷新恢复、拖拽），占位高度与
        // 最终宽度对不上 → 黑边。画幅固定后高度只跟宽度走，任何时候算都是对的；
        // 非 16:9 素材由 object-fit:contain 居中留边，位置稳定、不随加载时机跳动。
        function frameH(node, widget) {
            const w = previewContentW(node, widget);
            if (w <= 0) return 0;
            return Math.round(w / FRAME_AR);
        }

        function attachPreviewLayout(node, widget) {
            // 定高分支（VHS「视频合成」同款，见 VHS.core.js:2493）。
            // 官方结算 widget 高度的地方是 `if (widget.computeSize) → 用 computeSize()[1]`，
            // 有它就走固定高度：面板高度恒等于这个值，不再随节点的富余高度浮动。
            // 高度里含 DOM 层 2×margin（domChrome），所以 DOM 元素正好是
            // 「画面 + 控制条 + 详情」，画面比例分毫不差。
            // 不再挂 computeLayoutSize：弹性分支正是「黑边」与「底部空白」的来源。
            widget.computeSize = function (width) {
                return [width, previewWantH(node, this)];
            };
            widget.computeLayoutSize = void 0;
            observeWidth(node, widget);
        }

        // 宽度是画面高度的唯一输入：容器宽度一变就必须重排，否则画面高度停在旧值。
        // 盯**元素本身**而不是「节点宽度变了才重测」—— 后者必然踩中「官方还没把新宽度
        // 写进 DOM」的那一帧（此时读到的还是旧宽度），那正是黑边的根。
        // 只认宽度变化：高度变化多半是我们自己 setSize 引起的，跟着重排会自激循环。
        function observeWidth(node, widget) {
            const el = widget?.element;
            if (!el || el._bzRO) return;
            el._bzRO = new ResizeObserver(() => {
                if (!node.graph) { el._bzRO?.disconnect(); el._bzRO = null; return; }
                if (document.fullscreenElement === el) return;
                const w = el.clientWidth;
                if (w > 0 && w === el._bzROLastW) return;
                el._bzROLastW = w;
                fitHeight(node);
            });
            el._bzRO.observe(el);
        }

        // 节点高度对齐内容（VHS.core.js:434 的 fitHeight，整条思路照搬）：
        // 节点高度只有一个权威 —— 官方 LGraphNode.computeSize()，它内部汇总所有
        // widget 的 computeSize 再加上标题栏等，自己按公式复算必然差几个 padding，
        // 那正是旧版「越改越歪」的来源。
        //
        // 只在**内容变化时**调用：详情面板变高、折叠切换、模式切换，以及容器宽度变化
        // （observeWidth 的 ResizeObserver）。
        // 拖拽中绝不调用 —— VueNodes 有一条 layout → liteNode 的**单向覆盖**
        // （GraphView 的 useLayoutSync，不是取大），拖的过程中抢高度必被覆盖回去，
        // 表现就是「拉长 → 画面不跟随 → 松手回弹」。VHS 从不干预拖拽，这里也一样。
        function fitHeight(node) {
            if (_bzConfiguring || !node.graph || node.flags?.collapsed) return;
            // 我们报的是**推导高度**（依赖当前容器宽度），而官方缓存的 computedHeight
            // 是它上一次布局时算的 —— 那一次往往落在「新宽度还没写进 DOM」的过渡帧上
            // （实测恒定偏宽 6px → 画面恒高 4px）。node.computeSize 不会去刷新它，
            // 所以这里必须自己先按当前真实宽度刷一遍，否则永远差那几个像素。
            const pw = node.widgets?.find(w => w.name === "painter_preview");
            if (pw?.computeSize) pw.computedHeight = pw.computeSize(node.size[0])[1];
            const h = node.computeSize?.([node.size[0], node.size[1]])?.[1];
            if (!(h > 0)) return;
            if (Math.abs(node.size[1] - h) > 1) node.setSize([node.size[0], h]);
            node.setDirtyCanvas(true, true);
        }

        // ────────────────────────────────────────────
        // 隐藏 widget 的高度归零
        // 官方 #arrangeWidgets（index-D1rfh02W.js:126195）遍历 this.widgets 时
        // 完全没有 w.hidden 判断：隐藏控件照样按 NODE_WIDGET_HEIGHT + 4
        // 计入 fixedWidgetHeight，末尾 if (y2 > bodyHeight) setSize(...) 再把节点撑回去。
        // 于是「仅画面模式」折叠后底部仍留一大片空白，且 fitHeight 收缩无效（下一帧又被撑回）。
        // 根治：让隐藏 widget 走官方「弹性分支」并被分配 0 高度。
        // 不动 widgets 数组结构 —— 避免打乱 widgets_values 的下标恢复。
        // ────────────────────────────────────────────
        function applyWidgetHiddenLayout(w, hidden) {
            if (hidden) {
                if (w._bz_size_saved) return;
                w._bz_size_saved = { cs: w.computeSize, cls: w.computeLayoutSize };
                // 定高分支：官方结算高度是 `if (w.computeSize)` 优先，所以隐藏必须落
                // 在 computeSize 上（返回 [0,-4] = 不占高度）。弹性分支那套在改用
                // VHS 机制后已不再走，但仍一并归零，免得哪条路径绕回弹性分支。
                w.computeSize = () => [0, -4];
                w.computeLayoutSize = () => ({ minHeight: 0, maxHeight: 0, minWidth: 0, maxWidth: 0 });
            } else if (w._bz_size_saved) {
                w.computeSize = w._bz_size_saved.cs;   // 原值可能就是 undefined，照原样还原
                if (w._bz_size_saved.cls) w.computeLayoutSize = w._bz_size_saved.cls;
                else delete w.computeLayoutSize;
                delete w._bz_size_saved;
            }
        }

        function hideNativeParamWidgets(node) {
            node.widgets?.forEach(w => {
                if (w.name === "painter_preview" || w.type === "hidden") return;
                w.hidden = true;
                applyWidgetHiddenLayout(w, true);
            });
        }

        // ────────────────────────────────────────────
        // 仅画面模式：隐藏顶栏、抽屉与详情面板，只保留纯净画面与播控
        // 状态持久化到 properties["bz_video_only"]，刷新后保持
        // ────────────────────────────────────────────
        function applyVideoOnlyMode(node, collapsed, refitSize = true) {
            node._bz_video_only = collapsed;
            if (node.properties) node.properties["bz_video_only"] = collapsed;
            hideNativeParamWidgets(node);

            const container = node.widgets?.find(w => w.name === "painter_preview")?.element;
            if (container) {
                container.classList.toggle("video-only", collapsed);
                const top = container.querySelector(".bz-cinema-top");
                const drawer = container.querySelector(".bz-cinema-drawer");
                const panel = container.querySelector(".painter-info-panel");
                if (top) top.hidden = collapsed;
                if (drawer) drawer.hidden = collapsed || !node._bz_drawer_open;
                if (panel) panel.style.display = collapsed ? "none" : "";
                applyPanelHeight(node, panel);
                const btn = container.querySelector(".bz-fold-btn");
                if (btn) {
                    btn.textContent = collapsed ? "⌄" : "⌃";
                    btn.title = collapsed ? "退出仅画面模式" : "仅显示画面";
                }
            }
            if (refitSize) fitHeight(node);
        }

        // 拖拽期间**完全不干预**（VHS 同款）：高度只在内容变化时由 fitHeight 对齐一次。
        // 抢高度这条路走不通 —— VueNodes 会拿 layout.size 单向覆盖 liteNode.size
        // （不是取大），拖的过程中改的值下一帧就被覆盖，只会把「一次对齐」抖成
        // 「每帧打架」，表现为拉长 → 画面不跟随 → 松手回弹。

        // ────────────────────────────────────────────
        // 累计耗时按视频文件精确落盘到 localStorage（上限 200 条）
        // 避免未手动 Ctrl+S 就刷新网页时，工作流从旧快照恢复导致累计耗时丢失；
        // 同时不调 graph.change()，防止触发自动排队或污染撤销栈。
        // ────────────────────────────────────────────
        const ELAPSED_STORE_KEY = "bz_video_elapsed_v1";
        const ELAPSED_STORE_LIMIT = 200;

        function elapsedCacheKeys(media) {
            if (!media || typeof media !== "object") return [];
            const keys = [];
            const pathKey = media.src_path || media.abs_path;
            if (typeof pathKey === "string" && pathKey.trim()) keys.push(`p:${pathKey.trim()}`);
            if (typeof media.filename === "string" && media.filename.trim()) {
                keys.push(`f:${media.type || "output"}|${media.subfolder || ""}|${media.filename.trim()}`);
            }
            return keys;
        }

        function readElapsedStore() {
            try {
                const raw = globalThis.localStorage?.getItem(ELAPSED_STORE_KEY);
                const parsed = raw ? JSON.parse(raw) : null;
                return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : {};
            } catch (_) {
                return {};
            }
        }

        function saveVideoElapsed(media, elapsed) {
            if (!elapsed || elapsed === "未记录") return;
            const keys = elapsedCacheKeys(media);
            if (!keys.length) return;
            try {
                const store = readElapsedStore();
                for (const k of keys) {
                    delete store[k];
                    store[k] = elapsed;
                }
                const allKeys = Object.keys(store);
                while (allKeys.length > ELAPSED_STORE_LIMIT) {
                    delete store[allKeys.shift()];
                }
                globalThis.localStorage?.setItem(ELAPSED_STORE_KEY, JSON.stringify(store));
            } catch (_) {}
        }

        function loadVideoElapsed(media) {
            const keys = elapsedCacheKeys(media);
            if (!keys.length) return "";
            const store = readElapsedStore();
            for (const k of keys) {
                if (typeof store[k] === "string" && store[k] && store[k] !== "未记录") {
                    return store[k];
                }
            }
            return "";
        }

        nodeType.prototype.onExecuted = function (message) {
            const data = message?.painter_output?.[0];
            if (data?.filename) {
                const cachedData = { ...data };
                if (cachedData.bz_et_cumulative_time && cachedData.bz_et_cumulative_time !== "未记录") {
                    saveVideoElapsed(cachedData, cachedData.bz_et_cumulative_time);
                } else {
                    const restored = loadVideoElapsed(cachedData);
                    if (restored) cachedData.bz_et_cumulative_time = restored;
                }
                this.properties.painter_output_cache = cachedData;
                // 旧工作流单独保存耗时。新片缺少计时时也不能沿用上一条记录。
                delete this.properties.bz_et_cumulative_time;
                updateVideoPreview(this, cachedData);
                if (message?.detail_info?.[0]) {
                    this.properties["detail_info_cache"] = message.detail_info[0];
                    updateInfoPanel(this, message.detail_info[0]);
                }
            }
            this.setDirtyCanvas(true, true);
        };

        // onConfigure 的实现体：恢复工作流时节点尺寸以存档为准，期间禁止一切自动重排
        // （下方 updateInfoPanel 内部会调 fitHeight，靠这个开关挡掉）
        function configureNode(node) {
            // 提示音兜底：老工作流按位置回填 widgets_values 时，错位进来的非法值
            // （数字/乱码/别的控件的值）不能让节点在校验阶段报 "Value not in list"。
            // 归一到静音而不是 notify.mp3 —— 静音是默认值，老工作流不该突然发声。
            const sndFile = node.widgets?.find(w => w.name === "🔔 提示音文件");
            if (sndFile) {
                const opts = sndFile.options?.values || [];
                if (!opts.includes(sndFile.value)) {
                    sndFile.value = "🔇 不播放提示音";
                }
            }
            // 「🧹 出片后自动净化」是布尔控件，但删过两个参数后老工作流按位置回填，
            // 会把别的控件的值（如提示音文件名）错位到这里；字符串一律判真，
            // 表现是净化关不掉。非布尔值一律归一为「开」。
            const purgeW = node.widgets?.find(w => w.name === "🧹 出片后自动净化");
            if (purgeW && typeof purgeW.value !== "boolean") {
                purgeW.value = true;
            }
            // 帧账（帧率/帧数）先恢复：updateVideoPreview 会拿本次 data 再覆盖一次，
            // 但读档时 data 可能缺这两个字段，此时 properties 是唯一来源 ——
            // 同步预览的帧号轴没有它就是死的
            const pf = Number(node.properties?.["bz_painter_fps"]);
            const pn = Number(node.properties?.["bz_painter_frames"]);
            if (pf > 0) node._painter_fps = pf;
            if (pn > 0) node._painter_frames = pn;
            // 确保悬浮影院壳体已挂载并同步参数摘要与主题
            ensureCinemaPreview(node);
            node._bzSyncCinemaParams?.();
            node._bzApplyCinemaTheme?.(node.properties?.[THEME_PROP] === "light" ? "light" : "dark");
            if (node.properties?.["painter_output_cache"]) {
                // 拖入视频还原场景直出预览（跳过 3s 空闲等待与 350ms 错峰排队）；
                // 普通启动读档仍走错峰队列，不在启动早期抢连接。
                const immediate = isVideoRestoreWindow();
                updateVideoPreview(node, node.properties["painter_output_cache"], !immediate);
            }
            if (node.properties?.["detail_info_cache"]) {
                updateInfoPanel(node, node.properties["detail_info_cache"]);
            }
            // 恢复仅画面模式（隐藏顶栏与详情面板，保留工作流里存的节点尺寸）
            if (node.properties?.["bz_video_only"]) {
                applyVideoOnlyMode(node, true, false);
            }
        }

        // ────────────────────────────────────────────
        // 节点宽度的唯一真值 + 守卫
        //   日志实测：Alt 复制后 Vue 在拖拽结束时把副本宽度覆盖成默认 270，
        //   而高度公式以宽度为输入 → 高度 493 被重算成 275（正好一半）。
        //   VHS 节点没有这段代码，不是因为它的做法更好，而是它的高度纯由
        //   node.size[0] 推导、也没人拉宽它 —— 同样会被覆盖，只是不显眼。
        //
        //   高度是推导值，不记忆；宽度是唯一真值：非用户拖拽造成的宽度变化一律拉回。
        //   判据必须精确到「这次交互的目标是不是我」（canvas.resizing_node === node），
        //   不能用「是否在交互中」这种粗粒度状态 —— 否则用户亲手拖的边角也被推翻。
        // ────────────────────────────────────────────
        const 宽度属性名 = "bz_node_w";

        const 记宽度 = (node, w) => {
            if (!(w > 0)) return;
            node._bz_trueW = w;
            if (node.properties && node.properties[宽度属性名] !== w) {
                node.properties[宽度属性名] = w;
            }
        };

        nodeType.prototype.onResize = function (size) {
            const w = Math.round(Number(size?.[0]) || 0);
            if (w <= 0) return;
            // 用户亲手拖边角：唯一有权改宽度的入口（litegraph 在 pointer.onDragStart 里设它）
            if (app.canvas?.resizing_node === this) {
                记宽度(this, w);
                return;
            }
            // 其余来源（Vue 布局覆盖 / configure 恢复 / 折叠）一律回到真值
            const 真值 = Math.round(Number(this._bz_trueW || this.properties?.[宽度属性名] || 0));
            if (真值 > 0 && Math.abs(w - 真值) > 1 && !this._bz_fixingW) {
                this._bz_fixingW = true;
                try {
                    console.log("[BZ诊断] 宽度被覆盖", w, "→ 拉回", 真值);
                    this.setSize([真值, this.size[1]]);
                } finally {
                    this._bz_fixingW = false;
                }
            }
        };

        // Alt 复制：实例状态不随 serialize 走（_painter_field_count 等），
        // 缺一个高度就少一截，直接抄源节点。
        const _clone = nodeType.prototype.clone;
        if (typeof _clone === "function") {
            nodeType.prototype.clone = function () {
                const n = _clone.apply(this, arguments);
                if (!n) return n;
                n._painter_field_count = this._painter_field_count;
                n._painter_has_path = this._painter_has_path;
                n._painter_info_collapsed = this._painter_info_collapsed;
                n._painter_info_h = this._painter_info_h;
                n._bz_winset = this._bz_winset;
                n._bz_drawer_open = false;
                记宽度(n, Math.round(Number(this.size?.[0]) || 0));
                return n;
            };
        }

        const _onNodeCreated = nodeType.prototype.onNodeCreated;
        nodeType.prototype.onNodeCreated = function () {
            _onNodeCreated?.apply(this, arguments);
            ensureCinemaPreview(this);
            const curW = Math.round(Number(this.size?.[0]) || 0);
            if (!Number(this.properties?.[宽度属性名]) && curW < DEFAULT_NODE_W) {
                记宽度(this, DEFAULT_NODE_W);
                this.setSize([DEFAULT_NODE_W, this.size[1] || 380]);
            }
            fitHeight(this);
        };

        nodeType.prototype.onConfigure = function (info) {
            // 恢复期间一律不许自动重排改尺寸：工作流里存了多大就是多大
            _bzConfiguring = true;
            try {
                configureNode(this);
            } finally {
                _bzConfiguring = false;
            }
            // 宽度真值：properties 优先（复制与读档都带得过来），其次 info.size
            const 存档宽 = Math.round(Number(this.properties?.[宽度属性名])
                || (Array.isArray(info?.size) ? Number(info.size[0]) : 0) || 0);
            if (存档宽 > 0) {
                this._bz_trueW = 存档宽;
                if (Math.abs(this.size[0] - 存档宽) > 1) this.setSize([存档宽, this.size[1]]);
            }
            fitHeight(this);
        };

        // 节点销毁：清空 video.src / img.src，释放浏览器解码缓冲与 GPU 纹理
        // （3 路视频节点同时存活时这是内存大头；删节点不释放会一直挂着）
        nodeType.prototype.onRemoved = function () {
            try {
                const w = this.widgets?.find(x => x.name === "painter_preview");
                // 宽度观察者先断：节点已从图里摘掉，再回调 fitHeight 会去碰没有 graph 的节点
                if (w?.element?._bzRO) { w.element._bzRO.disconnect(); w.element._bzRO = null; }
                const v = w?.element?.querySelector("video");
                if (v) {
                    v._bzGrader?.destroy?.();
                    v._bzTuneCleanup?.();
                    v._bzResetSeek?.();
                    v.pause();
                    v.removeAttribute("src");
                    v.load();
                }
                const im = w?.element?.querySelector("img.bz-still");
                if (im) im.removeAttribute("src");
            } catch (_) {}
        };

        // ────────────────────────────────────────────
        // 解析详情文本 → 结构化字段
        // 后端格式: "📂 文件名称 : value" → 在第一个冒号处切分
        // ────────────────────────────────────────────
        function parseDetailText(text) {
            const fields = [];
            const lines = text.split('\n');
            for (const line of lines) {
                const trimmed = line.trim();
                // 跳过分隔线和空行
                if (/^[━─]+$/.test(trimmed) || !trimmed) continue;

                // 在第一个冒号处切分为 label 和 value
                const colonIdx = trimmed.search(/[:：]/);
                if (colonIdx > 0) {
                    const label = trimmed.substring(0, colonIdx).trim();
                    const value = trimmed.substring(colonIdx + 1).trim();
                    fields.push({ label, value });
                } else {
                    // 没有冒号的行作为纯文本
                    fields.push({ label: "", value: trimmed });
                }
            }
            return fields;
        }

        // ────────────────────────────────────────────
        // 构建信息面板 HTML
        // ────────────────────────────────────────────
        function buildInfoPanelHTML(fields) {
            const mainFields = [];
            let pathValue = "";
            const warnings = [];

            for (const f of fields) {
                if (f.label.includes("输出路径")) {
                    pathValue = f.value;
                } else if (f.label.includes("⚠") || f.label.includes("警告")) {
                    warnings.push(f.value || f.label);
                } else {
                    mainFields.push(f);
                }
            }

            let html = "";

            // --- 字段行 ---
            for (const f of mainFields) {
                html += `<div class="pi-row"><span class="pi-label">${f.label}</span><span class="pi-value">${f.value}</span></div>`;
            }

            // --- 路径行 ---
            if (pathValue) {
                html += `<div class="pi-path-row">`;
                html += `<span class="pi-path-icon" title="${pathValue}">📁</span>`;
                html += `<span class="pi-path-text">${pathValue}</span>`;
                html += `<span class="pi-path-actions">`;
                html += `<button class="pi-btn" data-action="open-folder" data-path="${pathValue}" title="打开视频所在文件夹">📂 打开目录</button>`;
                html += `</span></div>`;
            }

            // --- 警告行 ---
            for (const w of warnings) {
                html += `<div class="pi-warning">${w}</div>`;
            }

            return { html, pathValue, fieldCount: mainFields.length + (pathValue ? 1 : 0) + warnings.length };
        }

        // ────────────────────────────────────────────
        // 更新信息面板
        // ────────────────────────────────────────────
        function updateInfoPanel(node, infoText) {
            let widget = node.widgets?.find(w => w.name === "painter_preview");
            if (!widget) return;

            const container = widget.element;
            let panel = container.querySelector(".painter-info-panel");

            const fields = parseDetailText(infoText);

            // 通用计时事件可能晚到，面板与复制内容只读取当前预览绑定的值；
            // 若预览缓存因未保存刷新/拖入旧视频缺少耗时，再按同一视频文件精确查本地兜底表。
            const media = node.properties.painter_output_cache;
            const elapsed = media?.bz_et_cumulative_time
                || loadVideoElapsed(media)
                || node.properties.bz_et_cumulative_time
                || "未记录";
            if (media && !media.bz_et_cumulative_time && elapsed !== "未记录") {
                media.bz_et_cumulative_time = elapsed;
            }
            fields.unshift({ label: "⏱️ 累计耗时", value: elapsed });

            const { html, pathValue, fieldCount } = buildInfoPanelHTML(fields);
            // 面板高度的推算依据：DOM 未挂载时也能算，折叠/展开复用。
            // 空详情不清零：复制/恢复时可能先来一次空文本（deferred 还原队列、
            // 执行前状态），若照它把字段数写成 0，面板高度会从约 230px 塌到 46px ——
            // 表现就是「Alt 复制出来的节点矮一半」。只在真有字段、或此前从未
            // 记录过字段数时才覆盖。
            if (fieldCount > 0 || node._painter_field_count == null) {
                node._painter_field_count = fieldCount;
                node._painter_has_path = !!pathValue;
                // 双写进 properties：实例属性不随 clone 走，properties 会。
                // 复制出来的节点靠它立刻知道该多高，不必等详情文本重新解析。
                if (node.properties && node.properties["bz_info_fields"] !== node._painter_field_count) {
                    node.properties["bz_info_fields"] = node._painter_field_count;
                    node.properties["bz_info_has_path"] = node._painter_has_path;
                }
            }

            if (!panel) {
                panel = document.createElement("div");
                panel.className = "painter-info-panel";
                panel.style.cssText = `
                    width:100%; background:var(--vc-surf); border-top:1px solid var(--vc-line);
                    box-sizing:border-box; overflow:hidden; flex:0 0 auto;
                    font-family:inherit; font-size:11px; line-height:1.4; color:var(--vc-ink2);
                    user-select:text;
                `;
                container.appendChild(panel);
            }

            // 方案 C 默认折叠完整详情（保持大画幅占比），点击底行元信息或详情栏即可展开
            if (node._painter_info_collapsed == null) node._painter_info_collapsed = true;
            const collapsed = node._painter_info_collapsed;
            const bodyDisplay = collapsed ? "none" : "block";
            const foldIcon = collapsed ? "▸" : "▾";

            // 同步刷新顶栏状态丸、打开文件夹按钮与底行精简元信息
            const statusPill = container.querySelector(".bz-vc-status");
            if (statusPill) {
                statusPill.dataset.ready = "true";
                statusPill.textContent = elapsed && elapsed !== "未记录" ? `已出片 · ${elapsed}` : "已出片";
            }
            const openBtn = container.querySelector(".bz-vc-open-folder");
            if (openBtn) {
                openBtn.disabled = !pathValue;
                openBtn.dataset.path = pathValue || "";
                openBtn.title = pathValue ? `打开文件夹：${pathValue}` : "暂无已保存文件";
            }
            const metaLeft = container.querySelector(".bz-ctrl-meta-l");
            if (metaLeft) {
                const findVal = (kw) => fields.find(f => f.label.includes(kw))?.value || "";
                const res = findVal("分辨率");
                const fps = findVal("帧率") || (node._painter_fps ? `${node._painter_fps}fps` : "");
                const frames = findVal("帧数") || (node._painter_frames ? `${node._painter_frames}帧` : "");
                const size = findVal("大小");
                const brief = [res, frames, fps, size].filter(Boolean).join(" · ") || "点击查看视频详情";
                metaLeft.textContent = brief;
                metaLeft.title = "点击展开 / 收起完整视频详情与路径";
            }

            panel.innerHTML = `
                <style>
                    .pi-header {
                        height:${INFO_HEADER_H}px; display:flex; align-items:center;
                        padding:0 10px; background:var(--vc-surf2); gap:7px;
                        cursor:pointer; user-select:none;
                        border-bottom:1px solid var(--vc-line);
                    }
                    .pi-header:hover { background:var(--vc-accent-soft); }
                    .pi-fold-icon { font-size:10px; color:var(--vc-ink3); width:14px; text-align:center; }
                    .pi-title { flex:1; font-size:11.5px; color:var(--vc-ink2); font-weight:600; }
                    .pi-copy-all {
                        background:none; border:none; cursor:pointer; color:var(--vc-ink3);
                        font-size:13px; padding:0 3px; opacity:0.7; transition:opacity 0.15s;
                    }
                    .pi-copy-all:hover { opacity:1; color:var(--vc-ink); }
                    .pi-body { padding:8px 11px; display:${bodyDisplay}; }
                    .pi-row { display:flex; align-items:baseline; padding:2.5px 0; gap:8px; }
                    .pi-label { color:var(--vc-ink3); white-space:nowrap; flex-shrink:0; }
                    .pi-value { color:var(--vc-ink); font-weight:500; word-break:break-all; }
                    .pi-path-row {
                        display:flex; align-items:center; gap:6px; padding:5px 0 2px;
                        margin-top:4px; border-top:1px solid var(--vc-line);
                        font-size:10.5px; color:var(--vc-ink3);
                    }
                    .pi-path-icon { flex-shrink:0; }
                    .pi-path-text { flex:1; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
                    .pi-path-actions { display:flex; gap:4px; flex-shrink:0; }
                    .pi-btn {
                        background:var(--vc-surf2); border:1px solid var(--vc-line2); border-radius:6px;
                        color:var(--vc-ink2); cursor:pointer; font-size:11px; padding:3px 7px; line-height:1;
                    }
                    .pi-btn:hover { border-color:var(--vc-accent-line); color:var(--vc-ink); }
                    .pi-warning { color:#f59e0b; padding:3px 0; font-size:10.5px; }
                    .pi-toast {
                        position:absolute; bottom:44px; left:50%; transform:translateX(-50%);
                        background:rgba(20,22,29,0.92); color:#a3e635; padding:4px 12px;
                        border-radius:999px; font-size:11px; pointer-events:none;
                        opacity:0; transition:opacity 0.2s; z-index:30;
                    }
                    .pi-toast.show { opacity:1; }
                </style>
                <div class="pi-header" data-action="toggle-fold">
                    <span class="pi-fold-icon">${foldIcon}</span>
                    <span class="pi-title">📋 视频详情</span>
                    <button class="pi-copy-all" data-action="copy-all" title="复制全部">📋</button>
                </div>
                <div class="pi-body">${html}</div>
                <div class="pi-toast">✅ 已复制</div>
            `;

            // --- 事件绑定 ---
            bindPanelEvents(panel, node, infoText, pathValue, elapsed);

            // 唯一画面模式下隐藏整个面板（面板可能因新事件重建，需重新应用）
            panel.style.display = node._bz_video_only ? "none" : "";
            applyPanelHeight(node, panel);

            // 详情面板高度变了 → 预览区 minHeight 随之变 → 重排让官方重新分配高度
            fitHeight(node);
        }

        // 面板高度：由 calcInfoHeight 静态推算后写回 style.height。
        // DOM 与节点布局共用同一个值，既不会留空白，也不会因实测为 0 而消失。
        function applyPanelHeight(node, panel) {
            if (!panel || panel.style.display === "none" || node._bz_video_only) {
                node._painter_info_h = 0;   // 面板不参与布局：高度不计入节点
                return;
            }
            const h = calcInfoHeight(
                // 实例属性优先，其次读 properties（复制/恢复后实例属性可能还没填）
                node._painter_field_count ?? node.properties?.["bz_info_fields"] ?? 0,
                node._painter_has_path ?? node.properties?.["bz_info_has_path"] ?? false,
                node._painter_info_collapsed
            );
            node._painter_info_h = h;
            panel.style.height = `${h}px`;
        }

        // ────────────────────────────────────────────
        // 面板交互事件
        // ────────────────────────────────────────────
        function bindPanelEvents(panel, node, infoText, pathValue, elapsed = "未记录") {
            // 折叠/展开
            const header = panel.querySelector(".pi-header");
            header.addEventListener("click", (e) => {
                if (e.target.closest("[data-action='copy-all']")) return;
                node._painter_info_collapsed = !node._painter_info_collapsed;
                // 重新渲染（简单切换 body 的 display）
                const body = panel.querySelector(".pi-body");
                const foldIcon = panel.querySelector(".pi-fold-icon");
                if (node._painter_info_collapsed) {
                    body.style.display = "none";
                    foldIcon.textContent = "▸";
                } else {
                    body.style.display = "block";
                    foldIcon.textContent = "▾";
                }
                // body 显示状态已改 → 面板高度随之变化 → 重排
                applyPanelHeight(node, panel);
                fitHeight(node);
            });

            // 复制全部
            const copyAllBtn = panel.querySelector("[data-action='copy-all']");
            copyAllBtn.addEventListener("click", (e) => {
                e.stopPropagation();
                const copyText = `⏱️ 累计耗时 : ${elapsed}\n` + infoText;
                navigator.clipboard.writeText(copyText).then(() => showToast(panel));
            });

            // 打开视频所在文件夹（调用后端在系统文件管理器中打开）
            panel.querySelectorAll("[data-action='open-folder']").forEach(btn => {
                btn.addEventListener("click", async (e) => {
                    e.stopPropagation();
                    const p = btn.dataset.path;
                    try {
                        const resp = await api.fetchApi(`/banzhang_api/open_folder`, {
                            method: "POST",
                            headers: { "Content-Type": "application/json" },
                            body: JSON.stringify({ path: p }),
                        });
                        const data = await resp.json();
                        if (!data?.success) showToast(panel, "❌ 打开失败");
                    } catch (err) {
                        showToast(panel, "❌ 打开失败");
                    }
                });
            });
        }

        function showToast(panel, msg = "✅ 已复制") {
            const toast = panel.querySelector(".pi-toast");
            if (!toast) return;
            toast.textContent = msg;
            toast.classList.add("show");
            clearTimeout(toast._timer);
            toast._timer = setTimeout(() => toast.classList.remove("show"), 1500);
        }

        // ────────────────────────────────────────────
        // 视频预览组件
        // ────────────────────────────────────────────
        // 恢复预览（onConfigure）的加载队列：页面刷新/读档时，工作流里的多个视频
        // 合并节点（本工作流 4 个）会同时恢复预览，各占 1 个同域连接；装了大量
        // 扩展的环境下，启动早期连接池本就被扩展 JS 下载占满，4 个视频同时加载会
        // 把连接耗尽，连带 hydrate 的 project 请求超时、段素材恢复不出来。
        // 恢复一律排队：等页面空闲后串行、错峰加载，把连接让给更关键的 hydrate；
        // 渲染完成（onExecuted）不排队，立即播放。
        const _restoreQueue = [];
        let _restoreScheduled = false;
        function queueRestore(fn) {
            _restoreQueue.push(fn);
            if (_restoreScheduled) return;
            _restoreScheduled = true;
            const pump = () => {
                const next = _restoreQueue.shift();
                if (next) {
                    try { next(); } catch (_) {}
                    setTimeout(pump, 350);   // 每段错峰，给其它请求留连接
                } else {
                    _restoreScheduled = false;
                }
            };
            const start = () => setTimeout(pump, 200);
            if (window.requestIdleCallback) window.requestIdleCallback(start, { timeout: 3000 });
            else setTimeout(start, 1500);
        }

        function ensureCinemaPreview(node) {
            let widget = node.widgets?.find(w => w.name === "painter_preview");
            if (widget) return widget;

            bzInjectTuneStyle();
            hideNativeParamWidgets(node);

            const container = document.createElement("div");
            container.className = "bz-video-preview";
            container.dataset.theme = node.properties?.[THEME_PROP] === "light" ? "light" : "dark";
            for (const ev of ["pointerdown", "mousedown", "keydown"]) {
                container.addEventListener(ev, e => e.stopPropagation());
            }

            // ── 1. 极简单行顶栏：导出参数摘要胶囊 + 状态丸 + 打开文件夹 + 主题切换 + 仅画面 ──
            const topBar = document.createElement("div");
            topBar.className = "bz-cinema-top";
            const topL = document.createElement("div");
            topL.className = "bz-cinema-top-l";
            const topR = document.createElement("div");
            topR.className = "bz-cinema-top-r";

            const paramPill = document.createElement("button");
            paramPill.type = "button";
            paramPill.className = "bz-vc-pill";
            paramPill.setAttribute("aria-expanded", "false");
            paramPill.title = "点击展开 / 收起导出设置（帧率、格式、前缀、提示音、自动净化）";
            const paramTxt = document.createElement("span");
            paramTxt.className = "bz-vc-pill-txt";
            const paramCaret = document.createElement("span");
            paramCaret.textContent = "▾";
            paramPill.append(document.createTextNode("⚙ "), paramTxt, paramCaret);
            topL.append(paramPill);

            const statusPill = document.createElement("span");
            statusPill.className = "bz-vc-status";
            statusPill.dataset.ready = "false";
            statusPill.textContent = "等待出片";

            const openFolderBtn = document.createElement("button");
            openFolderBtn.type = "button";
            openFolderBtn.className = "bz-vc-icon-btn bz-vc-open-folder";
            openFolderBtn.textContent = "📂";
            openFolderBtn.disabled = true;
            openFolderBtn.title = "暂无已保存文件";
            openFolderBtn.onclick = async (e) => {
                e.stopPropagation();
                const p = openFolderBtn.dataset.path;
                if (!p) return;
                try {
                    await api.fetchApi("/banzhang_api/open_folder", {
                        method: "POST",
                        headers: { "Content-Type": "application/json" },
                        body: JSON.stringify({ path: p }),
                    });
                } catch (_) {}
            };

            const themeBtn = document.createElement("button");
            themeBtn.type = "button";
            themeBtn.className = "bz-vc-icon-btn";
            themeBtn.title = "切换星夜暗室 / 柔光白瓷外观";

            const topFoldBtn = document.createElement("button");
            topFoldBtn.type = "button";
            topFoldBtn.className = "bz-vc-icon-btn";
            topFoldBtn.textContent = "⌃";
            topFoldBtn.title = "仅显示画面（折叠顶栏与详情）";
            topFoldBtn.onclick = (e) => {
                e.stopPropagation();
                applyVideoOnlyMode(node, !node._bz_video_only);
            };

            topR.append(statusPill, openFolderBtn, themeBtn, topFoldBtn);
            topBar.append(topL, topR);

            // ── 2. 导出设置折叠抽屉（双向同步原生 widgets，不改序列化契约） ──
            const drawer = document.createElement("div");
            drawer.className = "bz-cinema-drawer";
            drawer.hidden = true;

            const findW = (name) => node.widgets?.find(w => w.name === name);
            const setWidgetVal = (w, val) => {
                if (!w || w.value === val) return;
                node.graph?.beforeChange?.();
                w.value = val;
                w.callback?.(val, app.canvas, node);
                node.graph?.afterChange?.();
                node.setDirtyCanvas?.(true, true);
                syncCinemaParams();
            };

            const drawerSyncs = [];
            function addDrawerField(wName, labelText, { full = false, isBool = false } = {}) {
                const w = findW(wName);
                if (!w) return;
                if (isBool) {
                    const lb = document.createElement("label");
                    lb.className = "bz-vc-toggle";
                    const cb = document.createElement("input");
                    cb.type = "checkbox";
                    cb.className = "bz-vc-switch";
                    cb.onchange = () => setWidgetVal(w, cb.checked);
                    lb.append(cb, document.createTextNode(labelText));
                    drawerSyncs.push(() => { cb.checked = Boolean(w.value); });
                    return lb;
                }
                const box = document.createElement("label");
                box.className = "bz-vc-fld" + (full ? " full" : "");
                const sp = document.createElement("span");
                sp.textContent = labelText;
                let ctrl;
                if (Array.isArray(w.options?.values)) {
                    ctrl = document.createElement("select");
                    for (const v of w.options.values) {
                        const opt = document.createElement("option");
                        opt.value = String(v);
                        opt.textContent = String(v);
                        ctrl.append(opt);
                    }
                    ctrl.onchange = () => setWidgetVal(w, ctrl.value);
                } else {
                    ctrl = document.createElement("input");
                    const isNum = typeof w.value === "number" || wName.includes("帧率");
                    ctrl.type = isNum ? "number" : "text";
                    if (isNum) {
                        ctrl.min = String(w.options?.min ?? 1);
                        ctrl.max = String(w.options?.max ?? 240);
                        ctrl.step = String(w.options?.step ?? 0.01);
                    } else if (wName.includes("路径")) {
                        ctrl.placeholder = "留空则保存到默认 output 目录";
                    }
                    ctrl.onchange = () => {
                        if (isNum) {
                            const n = ctrl.valueAsNumber;
                            if (Number.isFinite(n)) setWidgetVal(w, n);
                            else syncCinemaParams();
                        } else {
                            setWidgetVal(w, ctrl.value);
                        }
                    };
                    ctrl.onkeydown = (e) => { if (e.key === "Enter") { ctrl.onchange(); ctrl.blur(); } };
                }
                drawerSyncs.push(() => { ctrl.value = String(w.value ?? ""); });
                box.append(sp, ctrl);
                drawer.append(box);
                return box;
            }

            addDrawerField("📼 视频格式", "视频格式");
            addDrawerField("⏱️ 帧率", "帧率 (FPS)");
            addDrawerField("🏷️ 文件前缀", "文件前缀");
            addDrawerField("🔔 提示音文件", "出片提示音");
            addDrawerField("📂 自定义保存路径", "自定义保存路径（可选）", { full: true });
            const toggleRow = document.createElement("div");
            toggleRow.className = "bz-vc-toggles";
            const tMeta = addDrawerField("💾 保存元数据", "保存工作流元数据", { isBool: true });
            const tPurge = addDrawerField("🧹 出片后自动净化", "出片后自动净化显存", { isBool: true });
            if (tMeta) toggleRow.append(tMeta);
            if (tPurge) toggleRow.append(tPurge);
            if (toggleRow.childElementCount) drawer.append(toggleRow);

            function syncCinemaParams() {
                drawerSyncs.forEach(fn => fn());
                const fmtRaw = String(findW("📼 视频格式")?.value || "MP4");
                const fmtShort = fmtRaw.replace(/\s*\(([^/)]+).*?\)/, " $1").trim();
                const fpsVal = findW("⏱️ 帧率")?.value ?? 24;
                const purgeOn = findW("🧹 出片后自动净化")?.value !== false;
                paramTxt.textContent = `${fmtShort} · ${fpsVal}fps${purgeOn ? " · 自动净化" : ""}`;
            }
            node._bzSyncCinemaParams = syncCinemaParams;
            syncCinemaParams();

            paramPill.onclick = (e) => {
                e.stopPropagation();
                node._bz_drawer_open = !node._bz_drawer_open;
                drawer.hidden = !node._bz_drawer_open;
                paramPill.setAttribute("aria-expanded", String(node._bz_drawer_open));
                paramCaret.textContent = node._bz_drawer_open ? "▴" : "▾";
                if (node._bz_drawer_open) syncCinemaParams();
                fitHeight(node);
            };

            // ── 3. 核心 16:9 纯黑审片视口（视频 + 海报 + 空态） ──
            const stage = document.createElement("div");
            stage.className = "bz-cinema-stage";

            const emptyBox = document.createElement("div");
            emptyBox.className = "bz-cinema-empty";
            emptyBox.innerHTML = `<div class="bz-cinema-empty-ico">🎬</div><b>等待出片预览</b><span>连接图像或视频运行后，可实时播放、逐帧微调与无损调色</span>`;

            const video = document.createElement("video");
            video.style.display = "none";
            video.loop = true;
            video.muted = true;
            video.preload = "metadata";

            const 画面点击 = (e) => {
                e.preventDefault(); e.stopPropagation();
                if (video._bzFinishSeekThenPlay?.()) return;
                if (!video.getAttribute("src") || video._bzRestoring) {
                    bzEnsureVideoSrc(video, () => video.play().catch(() => {}));
                    return;
                }
                if (video.paused) video.play().catch(() => {});
                else video.pause();
            };
            video.onclick = 画面点击;
            video._bzToggle = 画面点击;

            // ── 4. 底部双行悬浮控制岛 ──
            const bar = document.createElement("div");
            bar.className = "bz-controls-bar";
            const ctrlMain = document.createElement("div");
            ctrlMain.className = "bz-ctrl-main";
            const ctrlMeta = document.createElement("div");
            ctrlMeta.className = "bz-ctrl-meta";
            const metaLeft = document.createElement("span");
            metaLeft.className = "bz-ctrl-meta-l";
            metaLeft.textContent = "等待视频元数据…";
            metaLeft.onclick = (e) => {
                e.stopPropagation();
                const hdr = container.querySelector('.painter-info-panel [data-action="toggle-fold"]');
                hdr?.click();
            };
            const metaRight = document.createElement("span");
            metaRight.className = "bz-ctrl-meta-r";
            metaRight.textContent = "原色无滤镜";
            ctrlMeta.append(metaLeft, metaRight);

            const playBtn = document.createElement("button");
            playBtn.type = "button";
            playBtn.className = "bz-ctrl-play";
            playBtn.textContent = "▶";
            playBtn.title = "播放 / 暂停";
            video._bzPlayBtn = playBtn;

            const prevBtn = document.createElement("button");
            prevBtn.type = "button";
            prevBtn.className = "bz-ctrl-step";
            prevBtn.textContent = "◀";
            prevBtn.title = "上一帧";
            prevBtn.onclick = (e) => { e.stopPropagation(); video._bzStepFrame?.(-1); };

            const nextBtn = document.createElement("button");
            nextBtn.type = "button";
            nextBtn.className = "bz-ctrl-step";
            nextBtn.textContent = "▶";
            nextBtn.title = "下一帧";
            nextBtn.onclick = (e) => { e.stopPropagation(); video._bzStepFrame?.(1); };

            const seek = document.createElement("input");
            seek.type = "range"; seek.min = 0; seek.max = 100; seek.step = "any"; seek.value = 0;
            seek.className = "bz-ctrl-seek";
            seek.setAttribute("aria-label", "视频播放位置");

            const timeText = document.createElement("span");
            timeText.className = "bz-ctrl-time";
            timeText.textContent = "0:00 / 0:00";

            const muteBtn = document.createElement("button");
            muteBtn.type = "button";
            muteBtn.className = "bz-ctrl-btn";
            muteBtn.textContent = "🔇";
            muteBtn.title = "静音 / 开启声音";

            video.onplay = () => {
                video._bzResetSeek?.();
                bzCancelRelease(video);
                bzShowFrame(video, true);
                playBtn.textContent = "⏸";
            };
            video.onpause = () => {
                playBtn.textContent = "▶";
                if (video._bzReleased || video._bzScrubbing || video._bzRestoring || window.VideoSyncController?.enabled) return;
                // 暂停后仅排 20 秒空闲释放，不再立刻拔掉 src 销毁解码器（避免 2.8K/5K 反复冷启卡死）
                bzScheduleRelease(video);
            };

            playBtn.onclick = (e) => {
                e.stopPropagation();
                if (video._bzFinishSeekThenPlay?.()) return;
                if (!video.getAttribute("src") || video._bzRestoring) {
                    bzEnsureVideoSrc(video, () => video.play().catch(() => {}));
                    return;
                }
                video.paused ? video.play().catch(() => {}) : video.pause();
            };

            bzInstallPreviewSeek(node, video, seek, timeText);

            muteBtn.onclick = (e) => {
                e.stopPropagation();
                video.muted = !video.muted;
                muteBtn.textContent = video.muted ? "🔇" : "🔊";
                if (!video.muted && video.volume === 0) video.volume = 1.0;
            };

            // WebGL2 实时电影调色渲染器（按需懒初始化，零调色时零 GPU 占用）
            const grader = new BzWebGLGrader(stage, video);
            video._bzGrader = grader;

            // 分屏滑杆拖拽手柄（左原片 / 右调色）
            const splitHandle = document.createElement("div");
            splitHandle.className = "bz-split-handle";
            splitHandle.title = "左右拖动对比原片与调色效果";
            let _splitRatio = -1; // -1 表示关闭分屏，0..1 表示分割线位置
            function updateSplitHandlePos() {
                if (_splitRatio < 0 || !grader.canvas || grader.canvas.style.display === "none") {
                    splitHandle.style.display = "none";
                    return;
                }
                const cw = parseFloat(grader.canvas.style.width) || 0;
                const cl = parseFloat(grader.canvas.style.left) || 0;
                if (cw <= 2) { splitHandle.style.display = "none"; return; }
                splitHandle.style.display = "flex";
                splitHandle.style.left = Math.round(cl + cw * _splitRatio) + "px";
                splitHandle.style.top = grader.canvas.style.top || "0px";
                splitHandle.style.height = grader.canvas.style.height || "100%";
            }
            splitHandle.addEventListener("pointerdown", (e) => {
                e.preventDefault(); e.stopPropagation();
                try { splitHandle.setPointerCapture(e.pointerId); } catch (_) {}
                const onMove = (ev) => {
                    if (!grader.canvas) return;
                    const rect = grader.canvas.getBoundingClientRect();
                    if (rect.width <= 2) return;
                    _splitRatio = Math.max(0.02, Math.min(0.98, (ev.clientX - rect.left) / rect.width));
                    grader.setSplit(_splitRatio);
                    updateSplitHandlePos();
                };
                const onUp = () => {
                    splitHandle.removeEventListener("pointermove", onMove);
                    splitHandle.removeEventListener("pointerup", onUp);
                    splitHandle.removeEventListener("pointercancel", onUp);
                };
                splitHandle.addEventListener("pointermove", onMove);
                splitHandle.addEventListener("pointerup", onUp);
                splitHandle.addEventListener("pointercancel", onUp);
            });

            const tuneBtn = document.createElement("button");
            tuneBtn.type = "button";
            tuneBtn.className = "bz-ctrl-btn accent bz-tune-btn";
            tuneBtn.textContent = "🎨 调色";
            tuneBtn.title = "电影级实时调色台：一级校色 / .cube 3D LUT / 35mm 胶片质感 / 光学氛围（WebGL2 实时预览，直接烘焙本地成片）";

            video._bz = bzTuneDefaults();
            if (node.properties?.bz_preview_tune) {
                BZ_TUNE_FLAT.forEach(r => {
                    if (node.properties.bz_preview_tune[r.k] != null) {
                        video._bz[r.k] = node.properties.bz_preview_tune[r.k];
                    }
                });
            }
            Object.entries(BZ_TUNE_LEGACY).forEach(([oldKey, k]) => {
                const v = node.properties?.[oldKey];
                if (v != null) video._bz[k] = v;
            });
            video._bzBase = { ...video._bz };
            video._bzViewingBaked = false;

            function persistTune() {
                if (!node.properties) node.properties = {};
                node.properties.bz_preview_tune = { ...video._bz };
            }

            // 烘焙完成后若用户继续调参或对比，自动无缝切回原始母版并保留当前播放进度，
            // 彻底消除「调低参数预览不回退」与「对比原片漂移」问题。
            function ensureMasterForLivePreview() {
                if (!video._bzViewingBaked || !video._bzMaster) return;
                const keepTime = video.currentTime || 0;
                const wasPlaying = !video.paused && !video.ended;
                video._bzViewingBaked = false;
                video._bzBase = bzTuneDefaults();
                const masterUrl = api.apiURL(`/banzhang_api/video_file?path=${encodeURIComponent(video._bzMaster)}&t=${Date.now()}`);
                bzSetVideoSrc(video, masterUrl);
                const restoreTime = () => {
                    try { video.currentTime = Math.min(keepTime, Math.max(0, (video.duration || keepTime) - 0.04)); } catch (_) {}
                    bzShowFrame(video, true);
                    refreshFilter();
                    if (wasPlaying) video.play().catch(() => {});
                };
                if (video.readyState >= 1) restoreTime();
                else video.addEventListener("loadedmetadata", restoreTime, { once: true });
            }

            const TAB_SHORT_NAMES = {
                primary: "曝光与色彩",
                lut: "3D LUT",
                film: "电影质感",
                optic: "光学氛围",
            };
            const tunePop = document.createElement("div");
            tunePop.className = "bz-tune-panel";
            tunePop.dataset.theme = container.dataset.theme;
            tunePop.style.display = "none";
            tunePop.innerHTML = `
                <div class="bz-tune-head" title="拖动顶栏可自由摆放；双击贴回节点旁">
                    <div class="bz-tune-title-wrap">
                        <span style="font-size:14px;line-height:1">🎬</span>
                        <b>电影调色台</b>
                        <span class="bz-tune-live">LIVE</span>
                    </div>
                    <button class="bz-tune-mini" data-role="bypass" title="按住瞬间查看原片，松手恢复调色">👁 原片</button>
                    <button class="bz-tune-mini" data-role="split" title="开关分屏对比滑杆（左原片 / 右调色）">◧ 分屏</button>
                    <button class="bz-tune-mini" data-role="copy" title="复制当前调色参数">复制</button>
                    <button class="bz-tune-mini" data-role="paste" title="粘贴调色参数到本节点">粘贴</button>
                    <button class="bz-tune-x" data-role="close" title="关闭">✕</button>
                </div>
                <div class="bz-preset-bar" data-role="presets">
                    ${BZ_PRESETS.map(p => `<button class="bz-preset-chip" data-preset="${p.id}" title="${p.desc}">${p.name}</button>`).join("")}
                </div>
                <div class="bz-tune-tabs" data-role="tabs">
                    ${BZ_TUNE_SPEC.map((g, i) => `
                        <button class="bz-tune-tab${i === 0 ? " active" : ""}" data-tab="${g.id}">
                            <span>${TAB_SHORT_NAMES[g.id] || g.g}</span>
                            <i class="bz-tab-dot"></i>
                        </button>
                    `).join("")}
                </div>
                <div class="bz-tune-body">
                    ${BZ_TUNE_SPEC.map((g, i) => `
                    <div class="bz-tune-pane${i === 0 ? " active" : ""}" data-pane="${g.id}">
                        <div class="bz-pane-hd">
                            <span>${g.g}</span>
                            <button class="bz-pane-rst" data-rst-grp="${g.id}" title="仅归零本组参数">本组归零</button>
                        </div>
                        <div class="${g.id === "optic" ? "bz-tune-grid-optic" : ""}">
                        ${g.rows.map(r => r.type === "lut" ? `
                            <div class="bz-row"><span>${r.label}</span><b data-role="v-${r.k}">关闭</b></div>
                            <div class="bz-lut-row">
                                <select class="bz-lut-select" data-role="r-${r.k}"><option value="">关闭 (无 LUT)</option></select>
                                <button class="bz-tune-mini" data-role="lut-refresh" title="重新扫描 luts/ 目录">↻ 刷新</button>
                            </div>
                        ` : `
                            <div class="bz-slider-item${r.k === "haze" ? " is-wide" : ""}">
                                <div class="bz-row"><span>${r.label}</span><b data-role="v-${r.k}"></b></div>
                                <input class="bz-tune-range${r.k === "temp" ? " is-temp" : (r.k === "tint" ? " is-tint" : "")}" data-role="r-${r.k}" type="range" title="双击滑条可单项归零"
                                       min="${r.min}" max="${r.max}" step="${r.step || 1}">
                            </div>
                        `).join("")}
                        </div>
                        ${g.id === "lut" ? `<div class="bz-lut-tip">将标准 .cube 电影 LUT 放入插件目录 luts/ 后点刷新即可实时 3D 渲染与 1:1 烘焙导出。</div>` : ""}
                    </div>`).join("")}
                </div>
                <div class="bz-tune-foot">
                    <button class="bz-btn" data-role="reset" title="恢复全部出厂默认">重置</button>
                    <button class="bz-btn main" data-role="apply" title="把当前调色直接写进本地视频，不经过 ComfyUI 运行队列">✦ 应用并烘焙导出</button>
                </div>
                <div class="bz-tune-console">
                    <span class="bz-tune-console-tag">&gt;_</span>
                    <span class="bz-tune-msg" data-role="msg"></span>
                </div>
            `;
            document.body.appendChild(tunePop);

            // 拦截浮窗内滚轮，防止滚动调色盘时误缩放 ComfyUI 画布
            tunePop.addEventListener("wheel", (e) => { e.stopPropagation(); }, { passive: true });

            // 4 分组 Tab 切换
            tunePop.querySelectorAll("[data-tab]").forEach(tabBtn => {
                tabBtn.addEventListener("click", (e) => {
                    e.stopPropagation();
                    const id = tabBtn.dataset.tab;
                    tunePop.querySelectorAll("[data-tab]").forEach(b => b.classList.toggle("active", b.dataset.tab === id));
                    tunePop.querySelectorAll("[data-pane]").forEach(p => p.classList.toggle("active", p.dataset.pane === id));
                });
            });

            // 单组归零
            tunePop.querySelectorAll("[data-rst-grp]").forEach(rstBtn => {
                rstBtn.addEventListener("click", (e) => {
                    e.stopPropagation();
                    const gid = rstBtn.dataset.rstGrp;
                    const grp = BZ_TUNE_SPEC.find(x => x.id === gid);
                    if (!grp) return;
                    ensureMasterForLivePreview();
                    const defs = bzTuneDefaults();
                    grp.rows.forEach(r => {
                        video._bz[r.k] = defs[r.k];
                        syncRow(r.k);
                    });
                    flushPersistTune();
                    clearPresetActive();
                    if (gid === "lut") grader.setLut("", null);
                    refreshFilter(false);
                    syncTabDots();
                    markUnsaved(isTuneActive(video._bz));
                });
            });

            function applyCinemaTheme(mode) {
                const isLight = mode === "light";
                const val = isLight ? "light" : "dark";
                container.dataset.theme = val;
                tunePop.dataset.theme = val;
                themeBtn.textContent = isLight ? "☾ 暗室" : "☀ 白瓷";
            }
            node._bzApplyCinemaTheme = applyCinemaTheme;
            applyCinemaTheme(container.dataset.theme);
            themeBtn.onclick = (e) => {
                e.stopPropagation();
                const next = container.dataset.theme === "light" ? "dark" : "light";
                if (node.properties) node.properties[THEME_PROP] = next;
                applyCinemaTheme(next);
                node.setDirtyCanvas?.(true, true);
            };

            const tuneUI = {};
            BZ_TUNE_FLAT.forEach(r => {
                tuneUI[r.k] = {
                    spec: r,
                    valEl: tunePop.querySelector(`[data-role="v-${r.k}"]`),
                    rangeEl: tunePop.querySelector(`[data-role="r-${r.k}"]`),
                };
            });

            async function populateLutSelect(force = false) {
                const sel = tuneUI.lut?.rangeEl;
                if (!sel) return;
                const list = await bzFetchLutList(force);
                const cur = video._bz.lut || "";
                sel.innerHTML = `<option value="">关闭 (无 LUT)</option>`
                    + list.map(f => `<option value="${f.replace(/"/g, "&quot;")}">${f}</option>`).join("");
                if (cur && !list.includes(cur)) {
                    const opt = document.createElement("option");
                    opt.value = cur;
                    opt.textContent = cur + " (未找到)";
                    sel.appendChild(opt);
                }
                sel.value = cur;
            }

            async function ensureActiveLutLoaded() {
                const name = video._bz?.lut || "";
                if (!name) {
                    grader.setLut("", null);
                    return;
                }
                const meta = await bzLoadLutMeta(name);
                if (video._bz?.lut === name) {
                    grader.setLut(name, meta);
                    if (!meta) showMsg(`⚠️ LUT 文件解析失败或不存在：${name}`, "#f0a0a0");
                }
            }

            function showMsg(text, color) {
                const m = tunePop.querySelector('[data-role="msg"]');
                m.textContent = text;
                m.style.color = color;
            }

            function syncTuneSummary() {
                const t = video._bz || bzTuneDefaults();
                if (!isTuneActive(t)) {
                    metaRight.textContent = "原色无滤镜";
                    return;
                }
                const tags = [];
                if (Math.abs(+t.exp || 0) > 1e-4) tags.push(`曝光 ${(+t.exp > 0 ? "+" : "") + (+t.exp).toFixed(1)}`);
                if (Math.abs(+t.temp || 0) > 1e-4) tags.push(`色温 ${Math.round(t.temp * 100)}%`);
                if (t.lut && (+t.lutStr || 0) > 1e-4) tags.push(`LUT`);
                if ((+t.grain || 0) > 1e-4) tags.push(`颗粒 ${Math.round(t.grain * 100)}%`);
                if ((+t.vig || 0) > 1e-4) tags.push(`暗角 ${Math.round(t.vig * 100)}%`);
                if ((+t.bloom || 0) > 1e-4) tags.push(`泛光 ${Math.round(t.bloom * 100)}%`);
                if ((+t.warm || 0) > 1e-4) tags.push(`暖晕 ${Math.round(t.warm * 100)}%`);
                if ((+t.soft || 0) > 1e-4 || (+t.haze || 0) > 1e-4) tags.push(`柔雾`);
                if (!tags.length) tags.push("已调色");
                metaRight.textContent = tags.slice(0, 4).join(" · ");
            }

            function syncTuneMsg() {
                const active = isTuneActive(video._bz);
                showMsg(active
                    ? "WebGL2 实时预览中 · 双击滑条单项归零 · 点「应用并导出」写入成片"
                    : "原色无滤镜 · 可选上方电影预设或拖动滑条实时调色", "#8b93a6");
                syncTuneSummary();
            }

            let _dirty = false;
            function markUnsaved(on = true) {
                _dirty = on;
                if (on) {
                    showMsg("● WebGL2 实时预览（与导出公式 1:1 对齐）· 点「应用并导出」烘焙成片", "#8ad4a8");
                    syncTuneSummary();
                } else {
                    syncTuneMsg();
                }
            }

            function refreshFilter(coalesce = false) {
                const cur = video._bz || bzTuneDefaults();
                // 正在查看已烘焙成片且未有新改动：隐藏 WebGL2 覆层，直接看成片像素
                if (video._bzViewingBaked && !_dirty && _splitRatio < 0) {
                    grader.hide();
                    video.style.filter = "";
                    const still = stage.querySelector("img.bz-still");
                    if (still) still.style.filter = "";
                    video._bzFilterOn = false;
                    updateSplitHandlePos();
                    return;
                }
                const usedGL = grader.setParams(cur, coalesce);
                if (usedGL) {
                    video.style.filter = "";
                    const still = stage.querySelector("img.bz-still");
                    if (still) still.style.filter = "";
                    video._bzFilterOn = grader.active;
                    updateSplitHandlePos();
                    return;
                }
                // 无 WebGL2 的极端兼容回退
                const f = bzFilterCss(node.id, {
                    ...cur,
                    width: video.clientWidth || video.videoWidth || 400,
                });
                video.style.filter = f;
                video._bzFilterOn = !!f;
                const still = stage.querySelector("img.bz-still");
                if (still) still.style.filter = f;
            }

            function clearFilter() {
                grader.hide();
                video.style.filter = "";
                video._bzFilterOn = false;
                const still = stage.querySelector("img.bz-still");
                if (still) still.style.filter = "";
                updateSplitHandlePos();
            }
            video._bzClearFilter = clearFilter;
            video._bzRefreshFilter = refreshFilter;

            let _persistTimer = 0;
            function schedulePersistTune() {
                if (_persistTimer) clearTimeout(_persistTimer);
                _persistTimer = setTimeout(() => {
                    _persistTimer = 0;
                    persistTune();
                }, 250);
            }
            function flushPersistTune() {
                if (_persistTimer) {
                    clearTimeout(_persistTimer);
                    _persistTimer = 0;
                }
                persistTune();
            }

            const _defVals = bzTuneDefaults();
            function syncTabDots() {
                const t = video._bz || _defVals;
                BZ_TUNE_SPEC.forEach(g => {
                    const mod = g.rows.some(r => {
                        if (r.type === "lut") return Boolean(t[r.k]);
                        return Math.abs((+t[r.k] || 0) - (+_defVals[r.k] || 0)) > 1e-4;
                    });
                    const tabBtn = tunePop.querySelector(`[data-tab="${g.id}"]`);
                    if (tabBtn) tabBtn.classList.toggle("has-mod", mod);
                });
            }

            function syncRow(k) {
                const { spec, valEl, rangeEl } = tuneUI[k];
                const v = video._bz[k];
                valEl.textContent = formatTuneVal(spec, v);
                const isMod = spec.type === "lut"
                    ? Boolean(v)
                    : Math.abs((+v || 0) - (+_defVals[k] || 0)) > 1e-4;
                valEl.classList.toggle("is-mod", isMod);
                if (spec.type === "lut") {
                    rangeEl.value = v || "";
                } else {
                    rangeEl.value = String(v * spec.scale);
                    const pct = ((v * spec.scale - spec.min) / (spec.max - spec.min)) * 100;
                    rangeEl.style.setProperty("--p", Math.max(0, Math.min(100, pct)).toFixed(1) + "%");
                }
            }

            function clearPresetActive() {
                tunePop.querySelectorAll(".bz-preset-chip.active").forEach(el => el.classList.remove("active"));
            }

            function setTune(k, v, fromDrag = false) {
                ensureMasterForLivePreview();
                video._bz[k] = v;
                if (fromDrag) schedulePersistTune();
                else flushPersistTune();
                clearPresetActive();
                syncRow(k);
                syncTabDots();
                if (k === "lut") ensureActiveLutLoaded();
                refreshFilter(fromDrag);
                markUnsaved(isTuneActive(video._bz));
            }

            BZ_TUNE_FLAT.forEach(r => {
                const el = tuneUI[r.k].rangeEl;
                if (r.type === "lut") {
                    el.addEventListener("change", (e) => {
                        e.stopPropagation();
                        setTune(r.k, e.target.value || "", false);
                    });
                } else {
                    el.addEventListener("input", (e) => {
                        e.stopPropagation();
                        setTune(r.k, parseFloat(e.target.value) / r.scale, true);
                    });
                    el.addEventListener("change", (e) => {
                        e.stopPropagation();
                        flushPersistTune();
                    });
                    el.addEventListener("dblclick", (e) => {
                        e.stopPropagation();
                        setTune(r.k, r.def / r.scale, false);
                    });
                }
            });

            // 预设一键切换
            tunePop.querySelectorAll("[data-preset]").forEach(btn => {
                btn.addEventListener("click", (e) => {
                    e.stopPropagation();
                    const p = BZ_PRESETS.find(x => x.id === btn.dataset.preset);
                    if (!p) return;
                    ensureMasterForLivePreview();
                    video._bz = { ...bzTuneDefaults(), ...p.values };
                    flushPersistTune();
                    BZ_TUNE_FLAT.forEach(r => syncRow(r.k));
                    syncTabDots();
                    clearPresetActive();
                    btn.classList.add("active");
                    ensureActiveLutLoaded();
                    refreshFilter(false);
                    markUnsaved(isTuneActive(video._bz));
                });
            });

            // LUT 目录刷新
            tunePop.querySelector('[data-role="lut-refresh"]')?.addEventListener("click", (e) => {
                e.stopPropagation();
                populateLutSelect(true).then(() => showMsg("已刷新 luts/ 目录", "#8ad4a8"));
            });

            // 按住看原片（Bypass 实时对比，统一收口在调色台顶栏）
            const bypassBtn = tunePop.querySelector('[data-role="bypass"]');
            if (bypassBtn) {
                let _bypassOn = false;
                const setBypassState = (on) => {
                    if (_bypassOn === on) return;
                    _bypassOn = on;
                    bypassBtn.classList.toggle("active", on);
                    if (grader.active) {
                        grader.setBypass(on);
                    } else {
                        if (on) clearFilter();
                        else refreshFilter();
                    }
                    if (on) {
                        showMsg("👁 正在对比原片（松手恢复调色预览）", "#f0c674");
                    } else {
                        if (_dirty) markUnsaved(true); else syncTuneMsg();
                    }
                };
                const startBypass = (e) => {
                    e.stopPropagation();
                    e.preventDefault();
                    try { bypassBtn.setPointerCapture(e.pointerId); } catch (_) {}
                    ensureMasterForLivePreview();
                    setBypassState(true);
                };
                const endBypass = (e) => {
                    if (e) e.stopPropagation();
                    setBypassState(false);
                };
                bypassBtn.addEventListener("pointerdown", startBypass);
                bypassBtn.addEventListener("pointerup", endBypass);
                bypassBtn.addEventListener("pointercancel", () => setBypassState(false));
                bypassBtn.addEventListener("lostpointercapture", () => setBypassState(false));
            }

            // 分屏滑杆对比切换
            const splitBtn = tunePop.querySelector('[data-role="split"]');
            splitBtn?.addEventListener("click", (e) => {
                e.stopPropagation();
                if (_splitRatio < 0) {
                    ensureMasterForLivePreview();
                    _splitRatio = 0.5;
                    splitBtn.classList.add("active");
                    grader.setSplit(_splitRatio);
                    refreshFilter(false);
                } else {
                    _splitRatio = -1;
                    splitBtn.classList.remove("active");
                    grader.setSplit(-1);
                    updateSplitHandlePos();
                    refreshFilter(false);
                }
            });

            // 复制 / 粘贴调色参数（跨节点统一色调）
            tunePop.querySelector('[data-role="copy"]')?.addEventListener("click", (e) => {
                e.stopPropagation();
                _bzTuneClipboard = { ...video._bz };
                showMsg("✅ 已复制当前调色参数，可到其他视频合并节点点「粘贴」", "#8ad4a8");
            });
            tunePop.querySelector('[data-role="paste"]')?.addEventListener("click", (e) => {
                e.stopPropagation();
                if (!_bzTuneClipboard) {
                    showMsg("⚠️ 尚未复制过调色参数", "#f0c674");
                    return;
                }
                ensureMasterForLivePreview();
                video._bz = { ...bzTuneDefaults(), ..._bzTuneClipboard };
                flushPersistTune();
                BZ_TUNE_FLAT.forEach(r => syncRow(r.k));
                syncTabDots();
                clearPresetActive();
                ensureActiveLutLoaded();
                refreshFilter(false);
                markUnsaved(isTuneActive(video._bz));
                showMsg("✅ 已粘贴调色参数", "#8ad4a8");
            });

            // 媒体播放/跳转/尺寸变动时实时同步 WebGL2 画布
            ["play", "pause", "seeked", "loadeddata"].forEach(ev => {
                video.addEventListener(ev, () => {
                    grader.onMediaUpdate();
                    updateSplitHandlePos();
                });
            });
            const stageRO = new ResizeObserver(() => {
                if (grader.active) {
                    grader.renderOnce();
                    updateSplitHandlePos();
                }
            });
            stageRO.observe(stage);

            widget = node.addDOMWidget("painter_preview", "preview", container, { hideOnZoom: false });
            attachPreviewLayout(node, widget);

                // ── 固定 1:1 清晰像素贴靠节点旁 + 支持拖动顶栏自由停靠 + 脏值比对零空转重排 ──
                let followRaf = 0;
                let _userDragged = false;
                let _lastTrackKey = "";
                function clampPopToViewport(x, y) {
                    const pw = tunePop.offsetWidth || 380;
                    const ph = tunePop.offsetHeight || 440;
                    const cx = Math.min(Math.max(8, x), Math.max(8, window.innerWidth - pw - 8));
                    const cy = Math.min(Math.max(8, y), Math.max(8, window.innerHeight - ph - 8));
                    tunePop.style.left = Math.round(cx) + "px";
                    tunePop.style.top = Math.round(cy) + "px";
                }
                function placeTunePop() {
                    const el = widget.element;
                    if (!el || !el.isConnected) return;
                    const nr = el.getBoundingClientRect();
                    const pw = tunePop.offsetWidth || 380;
                    const gap = 12;
                    let x = nr.right + gap;
                    if (x + pw > window.innerWidth - 8) x = nr.left - pw - gap;
                    clampPopToViewport(x, nr.top);
                }
                function stopFollow() {
                    if (followRaf) {
                        cancelAnimationFrame(followRaf);
                        followRaf = 0;
                    }
                }
                function startFollow() {
                    if (followRaf) return;
                    const tick = () => {
                        if (!app.graph.getNodeById(node.id)) {
                            followRaf = 0;
                            tunePop._bzCleanup?.();
                            return;
                        }
                        if (tunePop.style.display === "none") {
                            followRaf = 0;
                            return;
                        }
                        if (!_userDragged) {
                            const ds = app.canvas?.ds;
                            const key = `${ds?.scale?.toFixed(3) || 1}|${Math.round(ds?.offset?.[0] || 0)}|${Math.round(ds?.offset?.[1] || 0)}|${Math.round(node.pos?.[0] || 0)}|${Math.round(node.pos?.[1] || 0)}|${Math.round(node.size?.[0] || 0)}`;
                            if (key !== _lastTrackKey) {
                                _lastTrackKey = key;
                                placeTunePop();
                            }
                        }
                        followRaf = requestAnimationFrame(tick);
                    };
                    followRaf = requestAnimationFrame(tick);
                }

                // 拖动顶栏自由停靠；双击顶栏恢复自动贴靠节点旁
                const tuneHead = tunePop.querySelector(".bz-tune-head");
                let _dragState = null;
                const onDragMove = (e) => {
                    if (!_dragState) return;
                    _userDragged = true;
                    clampPopToViewport(_dragState.ox + (e.clientX - _dragState.sx), _dragState.oy + (e.clientY - _dragState.sy));
                };
                const onDragEnd = () => {
                    if (!_dragState) return;
                    _dragState = null;
                    tuneHead?.classList.remove("is-dragging");
                    window.removeEventListener("pointermove", onDragMove);
                    window.removeEventListener("pointerup", onDragEnd);
                };
                tuneHead?.addEventListener("pointerdown", (e) => {
                    if (e.target.closest("button")) return;
                    e.stopPropagation();
                    const r = tunePop.getBoundingClientRect();
                    _dragState = { sx: e.clientX, sy: e.clientY, ox: r.left, oy: r.top };
                    tuneHead.classList.add("is-dragging");
                    window.addEventListener("pointermove", onDragMove);
                    window.addEventListener("pointerup", onDragEnd);
                });
                tuneHead?.addEventListener("dblclick", (e) => {
                    if (e.target.closest("button")) return;
                    e.stopPropagation();
                    _userDragged = false;
                    _lastTrackKey = "";
                    placeTunePop();
                });

                const onDocDown = (e) => {
                    if (tunePop.style.display !== "block") return;
                    // 点本节点播放器（播放/暂停/拖进度条/分屏滑杆）不关调色盘，支持边播边调
                    if (tunePop.contains(e.target) || tuneBtn.contains(e.target) || splitHandle.contains(e.target) || container.contains(e.target)) return;
                    tunePop.style.display = "none";
                    stopFollow();
                };
                document.addEventListener("mousedown", onDocDown, true);
                tunePop._bzCleanup = () => {
                    stopFollow();
                    onDragEnd();
                    if (_persistTimer) { clearTimeout(_persistTimer); _persistTimer = 0; }
                    document.removeEventListener("mousedown", onDocDown, true);
                    stageRO.disconnect();
                    tunePop.remove();
                };
                video._bzTuneCleanup = tunePop._bzCleanup;

                tuneBtn.onclick = (e) => {
                    e.stopPropagation();
                    if (tunePop.style.display === "block") {
                        tunePop.style.display = "none";
                        stopFollow();
                        return;
                    }
                    populateLutSelect(false);
                    syncTabDots();
                    if (_dirty) markUnsaved(true); else syncTuneMsg();
                    tunePop.style.display = "block";
                    if (!_userDragged) {
                        _lastTrackKey = "";
                        placeTunePop();
                    }
                    startFollow();
                };
                tunePop.querySelector('[data-role="close"]').onclick = (e) => {
                    e.stopPropagation();
                    tunePop.style.display = "none";
                    stopFollow();
                };

                tunePop.querySelector('[data-role="reset"]').addEventListener("click", (e) => {
                    e.stopPropagation();
                    ensureMasterForLivePreview();
                    video._bz = bzTuneDefaults();
                    flushPersistTune();
                    clearPresetActive();
                    BZ_TUNE_FLAT.forEach(r => syncRow(r.k));
                    syncTabDots();
                    grader.setLut("", null);
                    refreshFilter(false);
                    markUnsaved(false);
                    showMsg("已恢复出厂默认", "#8a8a92");
                });

                // 「应用并导出」：把当前调色直接烘进本地源视频。
                // 全程不进 ComfyUI 执行队列——不重跑上游节点、不写入任何节点控件，
                // 因此反复调色导出既快，也不会把参数焊死在节点上。
                tunePop.querySelector('[data-role="apply"]').addEventListener("click", async (e) => {
                    e.stopPropagation();
                    const btn = tunePop.querySelector('[data-role="apply"]');
                    if (btn.disabled) return;

                    const master = video._bzMaster || (() => {
                        const m = (video.src || "").match(/[?&]path=([^&]+)/);
                        return m ? decodeURIComponent(m[1]) : "";
                    })();
                    if (!master) {
                        showMsg("⚠️ 找不到源视频文件：请先运行一次工作流生成成片，再回来调色", "#f0a0a0");
                        return;
                    }

                    const tune = {};
                    BZ_TUNE_FLAT.forEach(r => { tune[r.w] = video._bz[r.k]; });

                    const 原按钮文字 = btn.textContent;
                    btn.disabled = true;
                    btn.textContent = "导出中…";
                    showMsg("正在把电影调色写入视频，请稍候…", "#f0c674");

                    _bakeWatch = { src: master, done: 0, total: 0 };
                    const 进度计时器 = setInterval(() => {
                        if (!_bakeWatch) return;
                        const { done, total } = _bakeWatch;
                        const pct = total > 0 ? Math.min(99, Math.round(done / total * 100)) : 0;
                        btn.textContent = pct > 0 ? `导出中 ${pct}%` : "导出中…";
                    }, 200);
                    try {
                        const resp = await api.fetchApi("/banzhang_api/bake_video", {
                            method: "POST",
                            headers: { "Content-Type": "application/json" },
                            body: JSON.stringify({ src: master, tune: tune }),
                        });
                        const text = await resp.text();
                        let r;
                        try {
                            r = JSON.parse(text);
                        } catch (e) {
                            showMsg(`❌ 接口未就绪（HTTP ${resp.status}）。请完全退出 ComfyUI 再重启，新接口才生效`, "#f0a0a0");
                            return;
                        }
                        if (!r.success) {
                            showMsg("❌ " + (r.msg || "导出失败"), "#f0a0a0");
                            return;
                        }
                        // 新成片已把调色烧进像素：标记当前预览为烘焙片，关闭分屏与覆层，避免双重叠加
                        video._bzBase = { ...video._bz };
                        video._bzViewingBaked = true;
                        _dirty = false;
                        if (_splitRatio >= 0) {
                            _splitRatio = -1;
                            splitBtn?.classList.remove("active");
                            grader.setSplit(-1);
                        }
                        clearFilter();
                        if (r.fps) node._painter_fps = r.fps;
                        if (r.frame_count) node._painter_frames = r.frame_count;
                        bzSetVideoSrc(video, api.apiURL(`/banzhang_api/video_file?path=${encodeURIComponent(r.path)}&t=${Date.now()}`));
                        bzShowFrame(video, true);
                        video.play().catch(() => {});
                        showMsg("✅ 已导出到源文件旁：" + r.filename, "#8ad4a8");
                        node.setDirtyCanvas(true, true);
                    } catch (err) {
                        showMsg("❌ 导出请求失败：" + err, "#f0a0a0");
                    } finally {
                        clearInterval(进度计时器);
                        _bakeWatch = null;
                        btn.disabled = false;
                        btn.textContent = 原按钮文字;
                    }
                });

                // 恢复上次调过的值（节点属性随工作流保存）
                BZ_TUNE_FLAT.forEach(r => syncRow(r.k));
                if (video._bz.lut) ensureActiveLutLoaded();
                refreshFilter();

                video.onloadedmetadata = () => {
                    if (video._bzFilterOn || grader.active) {
                        refreshFilter();
                        grader.onMediaUpdate();
                    }
                };

            // 仅画面模式下悬浮在视口右上角的恢复按钮
            const foldBtn = document.createElement("button");
            foldBtn.type = "button";
            foldBtn.className = "bz-fold-btn";
            foldBtn.textContent = node._bz_video_only ? "⌄" : "⌃";
            foldBtn.title = node._bz_video_only ? "退出仅画面模式" : "仅显示画面";
            foldBtn.onclick = (e) => {
                e.stopPropagation();
                applyVideoOnlyMode(node, !node._bz_video_only);
            };

            const fullscreenBtn = document.createElement("button");
            fullscreenBtn.type = "button";
            fullscreenBtn.className = "bz-ctrl-btn bz-preview-fullscreen";
            fullscreenBtn.hidden = !document.fullscreenEnabled;
            const syncFullscreenButton = () => {
                const fullscreen = document.fullscreenElement === container;
                const label = fullscreen ? "退出全屏" : "全屏观看";
                fullscreenBtn.textContent = fullscreen ? "×" : "⛶";
                fullscreenBtn.title = label;
                fullscreenBtn.setAttribute("aria-label", label);
            };
            syncFullscreenButton();
            container.addEventListener("fullscreenchange", syncFullscreenButton);
            fullscreenBtn.onclick = async (e) => {
                e.stopPropagation();
                try {
                    if (document.fullscreenElement === container) await document.exitFullscreen();
                    else await container.requestFullscreen();
                } catch {
                    app.extensionManager?.toast?.add?.({
                        severity: "warn", summary: "全屏切换失败",
                        detail: "浏览器未能切换预览窗口的全屏状态。", life: 4000,
                    });
                }
            };

            ctrlMain.append(playBtn, prevBtn, nextBtn, seek, timeText, muteBtn, tuneBtn, fullscreenBtn);
            bar.append(ctrlMain, ctrlMeta);
            stage.append(emptyBox, video, splitHandle, foldBtn);
            container.append(topBar, drawer, stage, bar);
            syncTuneSummary();
            fitHeight(node);
            return widget;
        }

        function updateVideoPreview(node, data, deferred = false) {
            if (!data?.filename) return;  // 无有效视频数据不更新预览
            const widget = ensureCinemaPreview(node);

            const stage = widget.element.querySelector(".bz-cinema-stage");
            const emptyBox = stage?.querySelector(".bz-cinema-empty");
            const v = widget.element.querySelector("video");
            const bar = widget.element.querySelector(".bz-controls-bar");
            const ctrlMain = bar?.querySelector(".bz-ctrl-main");
            if (emptyBox) emptyBox.hidden = true;
            const statusPill = widget.element.querySelector(".bz-vc-status");
            if (statusPill && statusPill.dataset.ready !== "true") {
                statusPill.dataset.ready = "true";
                statusPill.textContent = "已出片";
            }

            // 帧率与帧数取后端真值，同步预览按帧号寻址全靠它。
            if (data.fps) {
                node._painter_fps = data.fps;
                if (node.properties) node.properties["bz_painter_fps"] = data.fps;
            }
            if (data.frame_count) {
                node._painter_frames = data.frame_count;
                if (node.properties) node.properties["bz_painter_frames"] = data.frame_count;
            }
            const src = data.abs_path
                ? api.apiURL(`/banzhang_api/video_file?path=${encodeURIComponent(data.abs_path)}&t=${Date.now()}`)
                : api.apiURL(`/view?filename=${data.filename}&subfolder=${data.subfolder}&type=${data.type}&t=${Date.now()}`);

            const isImage = /\.(png|jpe?g|webp)$/i.test(data.filename || "");
            let img = stage?.querySelector("img.bz-still");
            {
                if (v) {
                    v._bzBase = bzTuneDefaults();
                    v._bzViewingBaked = false;
                }
                if (v && data.src_path) v._bzMaster = data.src_path;
            }
            if (isImage) {
                v?._bzResetSeek?.();
                if (!img) {
                    img = document.createElement("img");
                    img.className = "bz-still";
                    img.addEventListener("load", () => { if (v?._bzGrader?.active) v._bzGrader.onMediaUpdate(); });
                    stage.insertBefore(img, stage.firstChild);
                }
                img.style.display = "block";
                img._bzIsStillMode = true;
                const loadStill = () => { img.src = src; };
                if (deferred) queueRestore(loadStill); else loadStill();
                img.style.filter = "";
                if (v) v._bzFilterOn = false;
                if (v) v.style.display = "none";
                if (ctrlMain) ctrlMain.style.display = "none";
                if (bar) bar.style.display = "flex";
            } else {
                if (img) img.style.display = "none";
                if (v) v.style.display = "block";
                if (ctrlMain) ctrlMain.style.display = "flex";
                if (bar) bar.style.display = "flex";
                if (typeof v._bzClearFilter === "function") v._bzClearFilter();
                else { v.style.filter = ""; v._bzFilterOn = false; }
                const loadVideo = () => {
                    bzSetVideoSrc(v, src);
                    const 截首帧并释放 = () => {
                        let img = stage?.querySelector("img.bz-still");
                        if (img && img._bzIsStillMode) return;
                        if (!img) {
                            img = document.createElement("img");
                            img.className = "bz-still";
                            img.onclick = v._bzToggle || null;
                            img.addEventListener("load", () => { if (v?._bzGrader?.active) v._bzGrader.onMediaUpdate(); });
                            stage.insertBefore(img, stage.firstChild);
                        }
                        bzReleaseVideoBuffer(v);
                    };
                    const 待解码后截首帧 = () => {
                        if (v.readyState >= 2) 截首帧并释放();
                        else v.addEventListener("loadeddata", 截首帧并释放, { once: true });
                    };
                    const 显首帧 = () => {
                        try {
                            v.pause();
                            // preload="metadata" + HTTP Range 206 下必须微移 currentTime 才会触发浏览器下载并解码第 0 帧
                            if (v.currentTime === 0) v.currentTime = 0.001;
                        } catch (_) {}
                        if (v.seeking) v.addEventListener("seeked", 待解码后截首帧, { once: true });
                        else 待解码后截首帧();
                    };
                    if (v.readyState >= 1) 显首帧();
                    else v.addEventListener("loadedmetadata", 显首帧, { once: true });
                };
                if (deferred) queueRestore(loadVideo); else loadVideo();
            }

            node.setDirtyCanvas(true, true);
        }
    }
});
