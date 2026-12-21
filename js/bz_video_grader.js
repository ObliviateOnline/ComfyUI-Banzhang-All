/**
 * 班长视频合并 · 前端 WebGL2 实时电影调色引擎与预设模块
 *
 * 1. 与后端 core/banzhang_video_grade.py 严格 1:1 对齐数学公式与阶段顺序：
 *    一级校色 → 3D LUT (.cube TEXTURE_3D) → 泛光/暖晕/柔雾/灰雾 → 锐化 → 35mm 胶片颗粒 → 暗角
 * 2. 懒加载 WebGL2 上下文（零调色节点不占 GPU 上下文），节点移除时主动 WEBGL_lose_context。
 * 3. 支持分屏滑杆对比（Split Wipe），无 WebGL2 环境时自动返回 null 由上层回退 CSS 滤镜。
 */

export const BZ_TUNE_SPEC = [
    {
        id: "primary", g: "一级校色 · 曝光与色彩", c: "#6ea8fe", open: true, rows: [
            { k: "exp",  w: "☀️ 曝光",      label: "曝光 (EV)",   min: -200, max: 200, def: 0,   scale: 100, unit: " EV", signed: true, decimals: 2 },
            { k: "con",  w: "🌗 对比度",    label: "对比度",      min: -100, max: 100, def: 0,   scale: 100, unit: "%",   signed: true },
            { k: "hi",   w: "🔆 高光",      label: "高光恢复",    min: -100, max: 100, def: 0,   scale: 100, unit: "%",   signed: true },
            { k: "sh",   w: "🌑 阴影",      label: "阴影提亮",    min: -100, max: 100, def: 0,   scale: 100, unit: "%",   signed: true },
            { k: "temp", w: "🌡️ 色温",     label: "色温 · 冷暖", min: -100, max: 100, def: 0,   scale: 100, unit: "%",   signed: true },
            { k: "tint", w: "🧪 色调",      label: "色调 · 绿品", min: -100, max: 100, def: 0,   scale: 100, unit: "%",   signed: true },
            { k: "vib",  w: "🌈 自然饱和度", label: "自然饱和度",  min: -100, max: 100, def: 0,   scale: 100, unit: "%",   signed: true },
            { k: "sat",  w: "🎨 饱和度",    label: "饱和度",      min: 0,    max: 200, def: 100, scale: 100, unit: "%" },
        ],
    },
    {
        id: "lut", g: "3D LUT · 电影风格", c: "#c084fc", open: false, rows: [
            { k: "lut",    w: "🎞️ LUT文件", label: "LUT 预设 (.cube)", type: "lut", def: "" },
            { k: "lutStr", w: "🎞️ LUT强度", label: "LUT 强度", min: 0, max: 100, def: 100, scale: 100, unit: "%" },
        ],
    },
    {
        id: "film", g: "电影质感 · 去塑料感", c: "#8ad4a8", open: true, rows: [
            { k: "sharp",     w: "🔎 细节锐化", label: "细节锐化",     min: 0,  max: 100, def: 0,  scale: 100, unit: "%" },
            { k: "grain",     w: "🎞️ 胶片颗粒", label: "35mm 胶片颗粒", min: 0,  max: 100, def: 0,  scale: 100, unit: "%" },
            { k: "grainSize", w: "🎞️ 颗粒粗细", label: "颗粒粗细",     min: 10, max: 40,  def: 15, scale: 10,  unit: "x", decimals: 1 },
            { k: "vig",       w: "⭕ 暗角强度", label: "自然暗角",     min: 0,  max: 100, def: 0,  scale: 100, unit: "%" },
        ],
    },
    {
        id: "optic", g: "光学氛围 · 泛光/暖晕/柔雾", c: "#f0c674", open: false, rows: [
            { k: "bloom",    w: "✨ 泛光强度", label: "泛光强度",      min: 0, max: 100, def: 0,  scale: 100, unit: "%" },
            { k: "bloomThr", w: "✨ 泛光起点", label: "泛光起点",      min: 0, max: 95,  def: 75, scale: 100, unit: "%" },
            { k: "bloomRad", w: "✨ 泛光范围", label: "泛光范围",      min: 1, max: 10,  step: 0.5, def: 4, scale: 1, unit: "" },
            { k: "warm",     w: "🔥 暖晕强度", label: "暖晕强度",      min: 0, max: 100, def: 0,  scale: 100, unit: "%" },
            { k: "warmThr",  w: "🔥 暖晕起点", label: "暖晕起点",      min: 0, max: 95,  def: 70, scale: 100, unit: "%" },
            { k: "warmRad",  w: "🔥 暖晕范围", label: "暖晕范围",      min: 1, max: 10,  step: 0.5, def: 5, scale: 1, unit: "" },
            { k: "soft",     w: "🌫️ 柔雾强度", label: "柔焦强度",      min: 0, max: 100, def: 0,  scale: 100, unit: "%" },
            { k: "softRad",  w: "🌫️ 柔焦范围", label: "柔焦范围",      min: 1, max: 10,  step: 0.5, def: 4, scale: 1, unit: "" },
            { k: "haze",     w: "🌫️ 灰雾浓度", label: "灰雾 · 抬黑位", min: 0, max: 100, def: 0,  scale: 100, unit: "%" },
        ],
    },
];

export const BZ_TUNE_FLAT = BZ_TUNE_SPEC.flatMap(g => g.rows.map(r => ({ ...r, color: g.c, groupId: g.id })));

export const BZ_TUNE_LEGACY = {
    bz_preview_sat: "sat",
    bz_preview_bloom: "bloom",
    bz_preview_bloom_thr: "bloomThr",
    bz_preview_bloom_rad: "bloomRad",
    bz_preview_soft: "soft",
    bz_preview_warm: "warm",
};

export const BZ_PRESETS = [
    { id: "reset", name: "原片", desc: "恢复出厂默认", values: {} },
    {
        id: "kodak", name: "柯达胶片", desc: "暖调质感 + 35mm 颗粒 + 轻微暖晕",
        values: { exp: 0.05, con: 0.14, hi: -0.15, sh: 0.12, temp: 0.18, tint: 0.04, vib: 0.12, sat: 0.96, warm: 0.24, warmThr: 0.72, haze: 0.14, sharp: 0.12, grain: 0.28, grainSize: 1.6, vig: 0.22 },
    },
    {
        id: "cinematic", name: "电影青橙", desc: "强层次反差 + 电影暗角 + 细节锐化",
        values: { con: 0.22, hi: -0.20, sh: -0.06, temp: -0.12, tint: -0.05, vib: 0.20, sat: 1.04, bloom: 0.16, bloomThr: 0.78, sharp: 0.22, grain: 0.22, grainSize: 1.4, vig: 0.34 },
    },
    {
        id: "japanese", name: "日系清透", desc: "柔和提亮 + 低反差柔雾 + 清冷空气感",
        values: { exp: 0.16, con: -0.14, hi: -0.12, sh: 0.24, temp: -0.14, tint: -0.04, vib: 0.08, sat: 0.90, soft: 0.22, softRad: 4.5, haze: 0.24, grain: 0.14, grainSize: 1.3 },
    },
    {
        id: "noir", name: "暗调悬疑", desc: "压暗氛围 + 低饱和重暗角 + 粗颗粒",
        values: { exp: -0.18, con: 0.32, hi: -0.24, sh: -0.18, temp: -0.16, sat: 0.72, bloom: 0.18, bloomThr: 0.72, sharp: 0.18, grain: 0.34, grainSize: 2.0, vig: 0.52 },
    },
    {
        id: "bw", name: "高反差黑白", desc: "经典 35mm 黑白胶片",
        values: { con: 0.34, hi: -0.10, sh: -0.08, sat: 0.0, sharp: 0.26, grain: 0.36, grainSize: 1.8, vig: 0.38 },
    },
];

export function bzTuneDefaults() {
    const t = {};
    for (const r of BZ_TUNE_FLAT) {
        t[r.k] = r.type === "lut" ? (r.def || "") : (r.def / r.scale);
    }
    return t;
}

export function isTuneActive(t) {
    if (!t) return false;
    if (Math.abs(+t.exp || 0) > 1e-4) return true;
    if (Math.abs(+t.con || 0) > 1e-4) return true;
    if (Math.abs(+t.hi || 0) > 1e-4 || Math.abs(+t.sh || 0) > 1e-4) return true;
    if (Math.abs(+t.temp || 0) > 1e-4 || Math.abs(+t.tint || 0) > 1e-4) return true;
    if (Math.abs(+t.vib || 0) > 1e-4) return true;
    if (Number.isFinite(+t.sat) && Math.abs((+t.sat) - 1.0) > 1e-4) return true;
    if (t.lut && (+t.lutStr || 0) > 1e-4) return true;
    if ((+t.bloom || 0) > 1e-4 || (+t.warm || 0) > 1e-4) return true;
    if ((+t.soft || 0) > 1e-4 || (+t.haze || 0) > 1e-4) return true;
    if ((+t.sharp || 0) > 1e-4 || (+t.grain || 0) > 1e-4 || (+t.vig || 0) > 1e-4) return true;
    return false;
}

export function formatTuneVal(spec, v) {
    if (spec.type === "lut") return v || "关闭";
    const num = Number(v);
    const safeV = Number.isFinite(num) ? (Math.abs(num) < 1e-9 ? 0 : num) : 0;
    let txt;
    if (spec.decimals != null) {
        const rounded = Number(safeV.toFixed(spec.decimals));
        txt = (Math.abs(rounded) < 1e-9 ? 0 : rounded).toFixed(spec.decimals);
    } else if (spec.scale === 1) {
        txt = String(Math.abs(safeV) < 1e-9 ? 0 : safeV);
    } else {
        const scaled = Math.round(safeV * spec.scale);
        txt = String(scaled === 0 ? 0 : scaled);
    }
    if (spec.signed && Number(txt) > 0) txt = "+" + txt;
    return txt + (spec.unit || "");
}

/**
 * 解析标准 .cube 3D LUT 文本为 WebGL2 TEXTURE_3D 所需的 RGBA8 字节流
 */
export function parseCubeLut(text) {
    if (!text || typeof text !== "string") return null;
    let size = 0;
    let dmin = [0, 0, 0];
    let dmax = [1, 1, 1];
    const floats = [];
    const lines = text.split(/\r?\n/);
    for (let i = 0; i < lines.length; i++) {
        const line = lines[i].trim();
        if (!line || line.startsWith("#")) continue;
        const up = line.toUpperCase();
        if (up.startsWith("TITLE")) continue;
        if (up.startsWith("LUT_3D_SIZE")) {
            const p = line.split(/\s+/);
            if (p.length >= 2) size = parseInt(p[1], 10) || 0;
            continue;
        }
        if (up.startsWith("DOMAIN_MIN")) {
            const p = line.split(/\s+/);
            if (p.length >= 4) dmin = [parseFloat(p[1]), parseFloat(p[2]), parseFloat(p[3])];
            continue;
        }
        if (up.startsWith("DOMAIN_MAX")) {
            const p = line.split(/\s+/);
            if (p.length >= 4) dmax = [parseFloat(p[1]), parseFloat(p[2]), parseFloat(p[3])];
            continue;
        }
        const p = line.split(/\s+/);
        if (p.length >= 3) {
            const r = parseFloat(p[0]);
            const g = parseFloat(p[1]);
            const b = parseFloat(p[2]);
            if (Number.isFinite(r) && Number.isFinite(g) && Number.isFinite(b)) {
                floats.push(r, g, b);
            }
        }
    }
    const expected = size * size * size;
    if (size < 2 || floats.length !== expected * 3) return null;
    const data = new Uint8Array(expected * 4);
    for (let i = 0, j = 0; i < floats.length; i += 3, j += 4) {
        data[j]     = Math.max(0, Math.min(255, Math.round(floats[i] * 255)));
        data[j + 1] = Math.max(0, Math.min(255, Math.round(floats[i + 1] * 255)));
        data[j + 2] = Math.max(0, Math.min(255, Math.round(floats[i + 2] * 255)));
        data[j + 3] = 255;
    }
    return { size, dmin, dmax, data };
}

// ── GLSL 300 es 着色器（与 core/banzhang_video_grade.py 数学公式严格同构） ──

const VS_QUAD = `#version 300 es
precision highp float;
const vec2 POS[4] = vec2[](vec2(-1.0,-1.0), vec2(1.0,-1.0), vec2(-1.0,1.0), vec2(1.0,1.0));
out vec2 vUv;
void main() {
    vec2 p = POS[gl_VertexID];
    vUv = p * 0.5 + 0.5;
    gl_Position = vec4(p, 0.0, 1.0);
}`;

const FS_PRIMARY = `#version 300 es
precision highp float;
precision highp sampler3D;
in vec2 vUv;
out vec4 fragColor;

uniform sampler2D uSrc;
uniform sampler3D uLutTex;
uniform float uFlipY;
uniform float uExpMul;
uniform vec3  uWb;
uniform float uConSlope;
uniform float uHi;
uniform float uSh;
uniform float uVib;
uniform float uSat;
uniform float uHasLut;
uniform float uLutStr;
uniform float uLutSize;
uniform vec3  uLutMin;
uniform vec3  uLutMax;

void main() {
    vec2 uv = vec2(vUv.x, mix(vUv.y, 1.0 - vUv.y, uFlipY));
    vec3 c = texture(uSrc, uv).rgb;

    c = clamp(c * uExpMul, 0.0, 1.0);
    c = clamp(c * uWb, 0.0, 1.0);
    c = clamp((c - 0.5) * uConSlope + 0.5, 0.0, 1.0);

    if (abs(uHi) > 1e-4 || abs(uSh) > 1e-4) {
        float lum = dot(c, vec3(0.299, 0.587, 0.114));
        float delta = 0.0;
        if (abs(uHi) > 1e-4) delta += uHi * 0.35 * smoothstep(0.45, 1.0, lum);
        if (abs(uSh) > 1e-4) delta += uSh * 0.32 * (1.0 - smoothstep(0.0, 0.55, lum)) * (1.0 - lum);
        c = clamp(c + delta, 0.0, 1.0);
    }
    if (abs(uVib) > 1e-4) {
        float g = dot(c, vec3(0.299, 0.587, 0.114));
        float pxSat = max(c.r, max(c.g, c.b)) - min(c.r, min(c.g, c.b));
        float vf = 1.0 + uVib * (1.0 - pxSat) * 0.85;
        c = clamp(mix(vec3(g), c, vf), 0.0, 1.0);
    }
    if (abs(uSat - 1.0) > 1e-4) {
        float g = dot(c, vec3(0.299, 0.587, 0.114));
        c = clamp(mix(vec3(g), c, uSat), 0.0, 1.0);
    }
    if (uHasLut > 0.5 && uLutStr > 1e-4) {
        vec3 span = max(uLutMax - uLutMin, vec3(1e-5));
        vec3 norm = clamp((c - uLutMin) / span, 0.0, 1.0);
        vec3 uvw = (norm * (uLutSize - 1.0) + 0.5) / uLutSize;
        vec3 mapped = texture(uLutTex, uvw).rgb;
        c = clamp(mix(c, mapped, uLutStr), 0.0, 1.0);
    }
    fragColor = vec4(c, 1.0);
}`;

const FS_BRIGHT = `#version 300 es
precision highp float;
in vec2 vUv;
out vec4 fragColor;
uniform sampler2D uTex;
uniform float uThr;
void main() {
    vec3 c = texture(uTex, vUv).rgb;
    float lum = dot(c, vec3(0.299, 0.587, 0.114));
    float m = clamp((lum - uThr) / max(1e-4, 1.0 - uThr), 0.0, 1.0);
    fragColor = vec4(c * m, 1.0);
}`;

const FS_BLUR = `#version 300 es
precision highp float;
in vec2 vUv;
out vec4 fragColor;
uniform sampler2D uTex;
uniform vec2 uDir;
uniform float uSigma;
void main() {
    float s = max(0.5, uSigma);
    vec3 acc = vec3(0.0);
    float wsum = 0.0;
    for (int i = -6; i <= 6; i++) {
        float fi = float(i);
        float stepPx = fi * (s * 0.45);
        float w = exp(-0.5 * (stepPx * stepPx) / (s * s));
        acc += texture(uTex, clamp(vUv + uDir * stepPx, vec2(0.001), vec2(0.999))).rgb * w;
        wsum += w;
    }
    fragColor = vec4(acc / max(1e-5, wsum), 1.0);
}`;

const FS_FINAL = `#version 300 es
precision highp float;
in vec2 vUv;
out vec4 fragColor;

uniform sampler2D uSrcRaw;
uniform sampler2D uBase;
uniform sampler2D uBloom;
uniform sampler2D uWarm;
uniform sampler2D uSoft;

uniform vec2  uRes;
uniform float uBloomI;
uniform float uWarmI;
uniform float uSoftMix;
uniform float uHaze;
uniform float uSharp;
uniform float uGrain;
uniform float uGrainSize;
uniform float uSeed;
uniform float uVig;
uniform float uBypass;
uniform float uSplit;

float hash12(vec2 p) {
    vec3 p3 = fract(vec3(p.xyx) * 0.1031);
    p3 += dot(p3, p3.yzx + 33.33);
    return fract((p3.x + p3.y) * p3.z);
}

float gaussNoise(vec2 p, float seed) {
    float u1 = max(1e-4, hash12(p + vec2(seed * 17.3, seed * 31.7)));
    float u2 = hash12(p + vec2(seed * 53.1 + 11.7, seed * 19.9 + 7.3));
    return sqrt(-2.0 * log(u1)) * cos(6.2831853 * u2);
}

void main() {
    vec2 rawUv = vec2(vUv.x, 1.0 - vUv.y);
    if (uBypass > 0.5 || (uSplit >= 0.0 && vUv.x < uSplit)) {
        vec3 rawC = texture(uSrcRaw, rawUv).rgb;
        if (uSplit >= 0.0 && abs(vUv.x - uSplit) * uRes.x < 1.2) rawC = vec3(1.0);
        fragColor = vec4(rawC, 1.0);
        return;
    }

    vec3 c = texture(uBase, vUv).rgb;

    if (uBloomI > 1e-4) {
        c = clamp(c + texture(uBloom, vUv).rgb * uBloomI, 0.0, 1.0);
    }
    if (uWarmI > 1e-4) {
        vec3 gw = texture(uWarm, vUv).rgb * vec3(1.35, 0.60, 0.28);
        c = clamp(c + gw * uWarmI, 0.0, 1.0);
    }
    if (uSoftMix > 1e-4) {
        c = mix(c, texture(uSoft, vUv).rgb, uSoftMix);
    }
    if (uHaze > 1e-4) {
        float hc = 1.0 - uHaze * 0.18;
        float hl = uHaze * 0.055;
        c = clamp((c - 0.5) * hc + 0.5 + hl, 0.0, 1.0);
    }
    if (uSharp > 1e-4) {
        vec2 px = max(vec2(1.0), uRes * 0.0012) / uRes;
        vec3 bl = (
            texture(uBase, vUv + vec2(-px.x, 0.0)).rgb +
            texture(uBase, vUv + vec2( px.x, 0.0)).rgb +
            texture(uBase, vUv + vec2(0.0, -px.y)).rgb +
            texture(uBase, vUv + vec2(0.0,  px.y)).rgb
        ) * 0.25;
        c = clamp(c + (texture(uBase, vUv).rgb - bl) * (uSharp * 1.15), 0.0, 1.0);
    }
    if (uGrain > 1e-4) {
        vec2 gp = floor((vUv * uRes) / max(1.0, uGrainSize));
        vec2 gpb = floor((vUv * uRes) / max(1.0, uGrainSize * 1.25));
        float nl = gaussNoise(gp, uSeed);
        float nr = gaussNoise(gp + vec2(13.1, 7.7), uSeed + 1.1);
        float ng = gaussNoise(gp + vec2(29.3, 19.1), uSeed + 2.3);
        float nb = gaussNoise(gpb + vec2(43.7, 37.9), uSeed + 3.7);
        vec3 noise = vec3(nl) * 0.72 + vec3(nr, ng, nb) * 0.28;
        float lum = dot(c, vec3(0.299, 0.587, 0.114));
        float lw = clamp(4.0 * lum * (1.0 - lum), 0.12, 1.0);
        c = clamp(c + noise * (uGrain * 0.065 * lw), 0.0, 1.0);
    }
    if (uVig > 1e-4) {
        vec2 p = vUv * 2.0 - 1.0;
        float falloff = smoothstep(0.32, 1.95, dot(p, p));
        c = clamp(c * (1.0 - uVig * 0.65 * falloff), 0.0, 1.0);
    }

    if (uSplit >= 0.0 && abs(vUv.x - uSplit) * uRes.x < 1.2) {
        c = vec3(1.0);
    }
    fragColor = vec4(c, 1.0);
}`;

function compileShader(gl, type, src) {
    const sh = gl.createShader(type);
    gl.shaderSource(sh, src);
    gl.compileShader(sh);
    if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) {
        const err = gl.getShaderInfoLog(sh);
        gl.deleteShader(sh);
        throw new Error("GLSL compile error: " + err);
    }
    return sh;
}

function createProgram(gl, vsSrc, fsSrc) {
    const vs = compileShader(gl, gl.VERTEX_SHADER, vsSrc);
    const fs = compileShader(gl, gl.FRAGMENT_SHADER, fsSrc);
    const prog = gl.createProgram();
    gl.attachShader(prog, vs);
    gl.attachShader(prog, fs);
    gl.linkProgram(prog);
    gl.deleteShader(vs);
    gl.deleteShader(fs);
    if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) {
        const err = gl.getProgramInfoLog(prog);
        gl.deleteProgram(prog);
        throw new Error("GLSL link error: " + err);
    }
    return prog;
}

function createFbo(gl, w, h) {
    const tex = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, tex);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, w, h, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
    const fbo = gl.createFramebuffer();
    gl.bindFramebuffer(gl.FRAMEBUFFER, fbo);
    gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, tex, 0);
    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    return { fbo, tex, w, h };
}

function deleteFbo(gl, obj) {
    if (!obj) return;
    if (obj.fbo) gl.deleteFramebuffer(obj.fbo);
    if (obj.tex) gl.deleteTexture(obj.tex);
}

/**
 * 每节点按需懒创建的 WebGL2 调色渲染器
 */
export class BzWebGLGrader {
    constructor(stage, video) {
        this.stage = stage;
        this.video = video;
        this.canvas = null;
        this.gl = null;
        this.ok = true;
        this.active = false;
        this.bypass = false;
        this.split = -1;
        this.params = bzTuneDefaults();
        this.lutName = "";
        this.lutMeta = null;
        this._lutTex = null;
        this._srcTex = null;
        this._vao = null;
        this._progs = null;
        this._locs = null;
        this._lastGeom = "";
        this._fbos = {};
        this._raf = 0;
        this._pendingRaf = 0;
        this._vfc = 0;
        this._frameTick = 0;
        this._destroyed = false;
    }

    _ensureInit() {
        if (this.gl) return true;
        if (!this.ok || this._destroyed) return false;
        const canvas = document.createElement("canvas");
        canvas.className = "bz-grade-canvas";
        canvas.style.cssText = "position:absolute;pointer-events:none;display:none;z-index:4;";
        const gl = canvas.getContext("webgl2", {
            alpha: false,
            antialias: false,
            depth: false,
            stencil: false,
            preserveDrawingBuffer: true,
            powerPreference: "high-performance",
        });
        if (!gl) {
            this.ok = false;
            return false;
        }
        try {
            this._progs = {
                primary: createProgram(gl, VS_QUAD, FS_PRIMARY),
                bright:  createProgram(gl, VS_QUAD, FS_BRIGHT),
                blur:    createProgram(gl, VS_QUAD, FS_BLUR),
                final:   createProgram(gl, VS_QUAD, FS_FINAL),
            };
            // 着色器编译期一次性缓存全部 uniform location，避免每帧 30+ 次驱动查表
            const mapLocs = (prog, names) => {
                const out = {};
                for (let i = 0; i < names.length; i++) out[names[i]] = gl.getUniformLocation(prog, names[i]);
                return out;
            };
            this._locs = {
                primary: mapLocs(this._progs.primary, [
                    "uSrc", "uLutTex", "uFlipY", "uExpMul", "uWb", "uConSlope",
                    "uHi", "uSh", "uVib", "uSat", "uHasLut", "uLutStr", "uLutSize", "uLutMin", "uLutMax",
                ]),
                bright: mapLocs(this._progs.bright, ["uTex", "uThr"]),
                blur: mapLocs(this._progs.blur, ["uTex", "uDir", "uSigma"]),
                final: mapLocs(this._progs.final, [
                    "uSrcRaw", "uBase", "uBloom", "uWarm", "uSoft", "uRes",
                    "uBloomI", "uWarmI", "uSoftMix", "uHaze", "uSharp",
                    "uGrain", "uGrainSize", "uSeed", "uVig", "uBypass", "uSplit",
                ]),
            };
            this._vao = gl.createVertexArray();
            this._srcTex = gl.createTexture();
            gl.bindTexture(gl.TEXTURE_2D, this._srcTex);
            gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
            gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
            gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
            gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);

            // 占位 2x2x2 恒等 3D LUT，避免未选 LUT 时 sampler3D 未绑定警告
            this._lutTex = gl.createTexture();
            gl.bindTexture(gl.TEXTURE_3D, this._lutTex);
            gl.texParameteri(gl.TEXTURE_3D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
            gl.texParameteri(gl.TEXTURE_3D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
            gl.texParameteri(gl.TEXTURE_3D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
            gl.texParameteri(gl.TEXTURE_3D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
            gl.texParameteri(gl.TEXTURE_3D, gl.TEXTURE_WRAP_R, gl.CLAMP_TO_EDGE);
            const id2 = new Uint8Array([
                0,0,0,255, 255,0,0,255, 0,255,0,255, 255,255,0,255,
                0,0,255,255, 255,0,255,255, 0,255,255,255, 255,255,255,255,
            ]);
            gl.texImage3D(gl.TEXTURE_3D, 0, gl.RGBA8, 2, 2, 2, 0, gl.RGBA, gl.UNSIGNED_BYTE, id2);
        } catch (err) {
            console.warn("[班长调色] WebGL2 初始化失败，回退兼容模式:", err);
            this.ok = false;
            return false;
        }
        this.canvas = canvas;
        this.gl = gl;
        this.stage.appendChild(canvas);
        if (this.lutMeta) this._uploadLut(this.lutMeta);
        return true;
    }

    _uploadLut(meta) {
        if (!this.gl || !this._lutTex || !meta) return;
        const gl = this.gl;
        gl.bindTexture(gl.TEXTURE_3D, this._lutTex);
        gl.pixelStorei(gl.UNPACK_ALIGNMENT, 1);
        gl.texImage3D(
            gl.TEXTURE_3D, 0, gl.RGBA8,
            meta.size, meta.size, meta.size, 0,
            gl.RGBA, gl.UNSIGNED_BYTE, meta.data
        );
    }

    setLut(name, meta) {
        this.lutName = name || "";
        this.lutMeta = meta || null;
        if (this.gl && meta) this._uploadLut(meta);
        if (this.active) this.renderOnce();
    }

    setParams(params, coalesce = false) {
        this.params = { ...params };
        const shouldActive = isTuneActive(this.params) || this.split >= 0;
        if (!shouldActive) {
            this.hide();
            return true;
        }
        if (!this._ensureInit()) return false;
        this.active = true;
        this.canvas.style.display = "block";
        if (coalesce) this.scheduleRender();
        else this.renderOnce();
        this._syncLoop();
        return true;
    }

    scheduleRender() {
        if (!this.active || this._destroyed || this._pendingRaf) return;
        this._pendingRaf = requestAnimationFrame(() => {
            this._pendingRaf = 0;
            if (this.active && !this._destroyed) this.renderOnce();
        });
    }

    setBypass(on) {
        this.bypass = !!on;
        if (this.active) this.renderOnce();
    }

    setSplit(pos) {
        this.split = pos;
        const shouldActive = isTuneActive(this.params) || this.split >= 0;
        if (!shouldActive) {
            this.hide();
            return;
        }
        if (this._ensureInit()) {
            this.active = true;
            this.canvas.style.display = "block";
            this.renderOnce();
            this._syncLoop();
        }
    }

    hide() {
        this.active = false;
        this._stopLoop();
        this._cancelPendingRender();
        if (this.canvas) this.canvas.style.display = "none";
    }

    _getSourceElement() {
        const still = this.stage.querySelector("img.bz-still");
        const videoVisible = this.video && this.video.style.display !== "none" && this.video.readyState >= 2 && this.video.videoWidth > 0;
        if (videoVisible) {
            return { el: this.video, w: this.video.videoWidth, h: this.video.videoHeight, isVideo: true };
        }
        if (still && still.style.display !== "none" && still.complete && still.naturalWidth > 0) {
            return { el: still, w: still.naturalWidth, h: still.naturalHeight, isVideo: false };
        }
        return null;
    }

    _syncGeometry(srcW, srcH) {
        const sw = this.stage.clientWidth || 1;
        const sh = this.stage.clientHeight || 1;
        const scale = Math.min(sw / srcW, sh / srcH);
        const rw = Math.max(2, Math.round(srcW * scale));
        const rh = Math.max(2, Math.round(srcH * scale));
        const left = Math.round((sw - rw) * 0.5);
        const top = Math.round((sh - rh) * 0.5);
        const geomKey = `${left},${top},${rw},${rh}`;
        if (this._lastGeom !== geomKey) {
            this._lastGeom = geomKey;
            this.canvas.style.left = left + "px";
            this.canvas.style.top = top + "px";
            this.canvas.style.width = rw + "px";
            this.canvas.style.height = rh + "px";
        }

        const dpr = Math.min(window.devicePixelRatio || 1, 2);
        const pw = Math.max(2, Math.min(srcW, Math.round(rw * dpr)));
        const ph = Math.max(2, Math.min(srcH, Math.round(rh * dpr)));
        if (this.canvas.width !== pw || this.canvas.height !== ph) {
            this.canvas.width = pw;
            this.canvas.height = ph;
        }
        return { pw, ph };
    }

    _ensureFbo(key, w, h) {
        const cur = this._fbos[key];
        if (cur && cur.w === w && cur.h === h) return cur;
        if (cur) deleteFbo(this.gl, cur);
        this._fbos[key] = createFbo(this.gl, w, h);
        return this._fbos[key];
    }

    _drawBlur(srcTex, dstKey, tmpKey, lw, lh, sigmaPx) {
        const gl = this.gl;
        const pBlur = this._progs.blur;
        const L = this._locs.blur;
        const tmp = this._ensureFbo(tmpKey, lw, lh);
        const dst = this._ensureFbo(dstKey, lw, lh);
        gl.useProgram(pBlur);
        gl.viewport(0, 0, lw, lh);

        gl.bindFramebuffer(gl.FRAMEBUFFER, tmp.fbo);
        gl.activeTexture(gl.TEXTURE0);
        gl.bindTexture(gl.TEXTURE_2D, srcTex);
        gl.uniform1i(L.uTex, 0);
        gl.uniform2f(L.uDir, 1.0 / lw, 0.0);
        gl.uniform1f(L.uSigma, sigmaPx);
        gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);

        gl.bindFramebuffer(gl.FRAMEBUFFER, dst.fbo);
        gl.activeTexture(gl.TEXTURE0);
        gl.bindTexture(gl.TEXTURE_2D, tmp.tex);
        gl.uniform2f(L.uDir, 0.0, 1.0 / lh);
        gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
        return dst.tex;
    }

    renderOnce() {
        if (!this.active || !this.gl || this._destroyed) return;
        const src = this._getSourceElement();
        if (!src) return;

        const gl = this.gl;
        const { pw, ph } = this._syncGeometry(src.w, src.h);
        const t = this.params;

        gl.bindVertexArray(this._vao);
        gl.activeTexture(gl.TEXTURE0);
        gl.bindTexture(gl.TEXTURE_2D, this._srcTex);
        try {
            gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, src.el);
        } catch (_) {
            return;
        }

        const baseFbo = this._ensureFbo("base", pw, ph);
        const pPri = this._progs.primary;
        const Lp = this._locs.primary;
        gl.useProgram(pPri);
        gl.bindFramebuffer(gl.FRAMEBUFFER, baseFbo.fbo);
        gl.viewport(0, 0, pw, ph);
        gl.activeTexture(gl.TEXTURE0);
        gl.bindTexture(gl.TEXTURE_2D, this._srcTex);
        gl.uniform1i(Lp.uSrc, 0);
        gl.activeTexture(gl.TEXTURE1);
        gl.bindTexture(gl.TEXTURE_3D, this._lutTex);
        gl.uniform1i(Lp.uLutTex, 1);

        const exp = +t.exp || 0;
        const temp = +t.temp || 0;
        const tint = +t.tint || 0;
        const con = +t.con || 0;
        gl.uniform1f(Lp.uFlipY, 1.0);
        gl.uniform1f(Lp.uExpMul, Math.pow(2.0, exp));
        gl.uniform3f(Lp.uWb,
            1.0 + temp * 0.18 + tint * 0.07,
            1.0 - tint * 0.14,
            1.0 - temp * 0.18 + tint * 0.07);
        gl.uniform1f(Lp.uConSlope, 1.0 + con * 0.85);
        gl.uniform1f(Lp.uHi, +t.hi || 0);
        gl.uniform1f(Lp.uSh, +t.sh || 0);
        gl.uniform1f(Lp.uVib, +t.vib || 0);
        gl.uniform1f(Lp.uSat, t.sat == null ? 1.0 : +t.sat);
        const hasLut = !!(t.lut && this.lutMeta && this.lutName === t.lut);
        gl.uniform1f(Lp.uHasLut, hasLut ? 1.0 : 0.0);
        gl.uniform1f(Lp.uLutStr, t.lutStr == null ? 1.0 : +t.lutStr);
        gl.uniform1f(Lp.uLutSize, hasLut ? this.lutMeta.size : 2.0);
        const dm = hasLut ? this.lutMeta.dmin : [0, 0, 0];
        const dx = hasLut ? this.lutMeta.dmax : [1, 1, 1];
        gl.uniform3f(Lp.uLutMin, dm[0], dm[1], dm[2]);
        gl.uniform3f(Lp.uLutMax, dx[0], dx[1], dx[2]);
        gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);

        const lw = Math.max(32, Math.round(pw * 0.25));
        const lh = Math.max(32, Math.round(ph * 0.25));
        let bloomTex = baseFbo.tex;
        let warmTex = baseFbo.tex;
        let softTex = baseFbo.tex;

        const bloomI = +t.bloom || 0;
        const warmI = +t.warm || 0;
        const softI = +t.soft || 0;
        const Lb = this._locs.bright;

        if (bloomI > 1e-4) {
            const br = this._ensureFbo("brightB", lw, lh);
            const pBr = this._progs.bright;
            gl.useProgram(pBr);
            gl.bindFramebuffer(gl.FRAMEBUFFER, br.fbo);
            gl.viewport(0, 0, lw, lh);
            gl.activeTexture(gl.TEXTURE0);
            gl.bindTexture(gl.TEXTURE_2D, baseFbo.tex);
            gl.uniform1i(Lb.uTex, 0);
            gl.uniform1f(Lb.uThr, t.bloomThr == null ? 0.75 : +t.bloomThr);
            gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
            const sigma = Math.max(0.8, ((+t.bloomRad || 4) * 0.005 * pw) * 0.25);
            bloomTex = this._drawBlur(br.tex, "bloom", "blurTmp", lw, lh, sigma);
        }

        if (warmI > 1e-4) {
            const br = this._ensureFbo("brightW", lw, lh);
            const pBr = this._progs.bright;
            gl.useProgram(pBr);
            gl.bindFramebuffer(gl.FRAMEBUFFER, br.fbo);
            gl.viewport(0, 0, lw, lh);
            gl.activeTexture(gl.TEXTURE0);
            gl.bindTexture(gl.TEXTURE_2D, baseFbo.tex);
            gl.uniform1i(Lb.uTex, 0);
            gl.uniform1f(Lb.uThr, t.warmThr == null ? 0.70 : +t.warmThr);
            gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
            const sigma = Math.max(0.8, ((+t.warmRad || 5) * 0.005 * pw) * 0.25);
            warmTex = this._drawBlur(br.tex, "warm", "blurTmp", lw, lh, sigma);
        }

        if (softI > 1e-4) {
            const sigma = Math.max(0.6, ((+t.softRad || 4) * 0.0022 * pw) * 0.25);
            softTex = this._drawBlur(baseFbo.tex, "soft", "blurTmp", lw, lh, sigma);
        }

        // Final Pass → 屏幕
        const pFin = this._progs.final;
        const Lf = this._locs.final;
        gl.useProgram(pFin);
        gl.bindFramebuffer(gl.FRAMEBUFFER, null);
        gl.viewport(0, 0, pw, ph);

        gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, this._srcTex);
        gl.uniform1i(Lf.uSrcRaw, 0);
        gl.activeTexture(gl.TEXTURE1); gl.bindTexture(gl.TEXTURE_2D, baseFbo.tex);
        gl.uniform1i(Lf.uBase, 1);
        gl.activeTexture(gl.TEXTURE2); gl.bindTexture(gl.TEXTURE_2D, bloomTex);
        gl.uniform1i(Lf.uBloom, 2);
        gl.activeTexture(gl.TEXTURE3); gl.bindTexture(gl.TEXTURE_2D, warmTex);
        gl.uniform1i(Lf.uWarm, 3);
        gl.activeTexture(gl.TEXTURE4); gl.bindTexture(gl.TEXTURE_2D, softTex);
        gl.uniform1i(Lf.uSoft, 4);

        gl.uniform2f(Lf.uRes, pw, ph);
        gl.uniform1f(Lf.uBloomI, bloomI);
        gl.uniform1f(Lf.uWarmI, warmI);
        gl.uniform1f(Lf.uSoftMix, softI * 0.5);
        gl.uniform1f(Lf.uHaze, +t.haze || 0);
        gl.uniform1f(Lf.uSharp, +t.sharp || 0);
        gl.uniform1f(Lf.uGrain, +t.grain || 0);
        gl.uniform1f(Lf.uGrainSize, +t.grainSize || 1.5);
        const seed = src.isVideo && !this.video.paused
            ? ((this.video.currentTime * 24.0) % 997.0)
            : (this._frameTick % 997.0);
        gl.uniform1f(Lf.uSeed, seed);
        gl.uniform1f(Lf.uVig, +t.vig || 0);
        gl.uniform1f(Lf.uBypass, this.bypass ? 1.0 : 0.0);
        gl.uniform1f(Lf.uSplit, this.split);

        gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
    }

    _syncLoop() {
        if (!this.active || this._destroyed) return;
        const playing = this.video && !this.video.paused && !this.video.ended && this.video.style.display !== "none";
        if (!playing) {
            this._stopLoop();
            return;
        }
        if (this._raf || this._vfc) return;
        const step = () => {
            this._raf = 0;
            this._vfc = 0;
            if (!this.active || this._destroyed || !this.video || this.video.paused || this.video.ended) return;
            this._frameTick += 1;
            this.renderOnce();
            if (typeof this.video.requestVideoFrameCallback === "function") {
                this._vfc = this.video.requestVideoFrameCallback(step);
            } else {
                this._raf = requestAnimationFrame(step);
            }
        };
        if (typeof this.video.requestVideoFrameCallback === "function") {
            this._vfc = this.video.requestVideoFrameCallback(step);
        } else {
            this._raf = requestAnimationFrame(step);
        }
    }

    _cancelPendingRender() {
        if (this._pendingRaf) {
            cancelAnimationFrame(this._pendingRaf);
            this._pendingRaf = 0;
        }
    }

    _stopLoop() {
        // 仅停止播放态连续帧循环，绝不取消单次滑条预约 _pendingRaf（否则暂停态拖滑条会被自己杀掉）
        if (this._raf) {
            cancelAnimationFrame(this._raf);
            this._raf = 0;
        }
        if (this._vfc && this.video && typeof this.video.cancelVideoFrameCallback === "function") {
            try { this.video.cancelVideoFrameCallback(this._vfc); } catch (_) {}
            this._vfc = 0;
        }
    }

    onMediaUpdate() {
        if (!this.active) return;
        this.renderOnce();
        this._syncLoop();
    }

    destroy() {
        this._destroyed = true;
        this._stopLoop();
        this._cancelPendingRender();
        if (this.gl) {
            const gl = this.gl;
            Object.values(this._fbos).forEach(f => deleteFbo(gl, f));
            this._fbos = {};
            if (this._srcTex) gl.deleteTexture(this._srcTex);
            if (this._lutTex) gl.deleteTexture(this._lutTex);
            if (this._vao) gl.deleteVertexArray(this._vao);
            if (this._progs) Object.values(this._progs).forEach(p => gl.deleteProgram(p));
            try { gl.getExtension("WEBGL_lose_context")?.loseContext(); } catch (_) {}
            this.gl = null;
        }
        if (this.canvas) {
            this.canvas.remove();
            this.canvas = null;
        }
    }
}
