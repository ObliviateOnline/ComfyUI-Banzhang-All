"""MiniMax H3 步间残差缓存（CPU 零显存 + 3x3 空间分块防重影保护）。

核心原理：
- 将 H3 的 sigma_shift=12 映射回无偏移流时间 t_base，保护前段构图步与后段细节步；
- 仅在中间安全步比较相邻两步的输入特征变化：同时校验全局相对 L1、逐帧最大 L1
  以及 3x3 空间局部块最大 L1，任一超限立刻回退完整运行，避免快动作/武打拖影；
- 命中缓存时直接复用上次 DiT 残差并跳过全部 50 层前向（残差放 CPU，零额外显存）；
- 旧版 ComfyUI 若缺少 diffusion_model._run_blocks，自动安全降级为直通不报错。
"""

import contextlib
import logging
import types

import torch
import torch.nn.functional as F

log = logging.getLogger(__name__)

CACHE_MODE_OFF = "关闭（默认）"
CACHE_MODE_SAFE = "稳健（防重影）"
CACHE_MODE_BALANCED = "均衡（推荐）"
CACHE_MODE_FAST = "极速"

H3_CACHE_MODES = [
    CACHE_MODE_OFF,
    CACHE_MODE_SAFE,
    CACHE_MODE_BALANCED,
    CACHE_MODE_FAST,
]

_MODE_TO_PRESET = {
    CACHE_MODE_SAFE: "safe",
    CACHE_MODE_BALANCED: "balanced",
    CACHE_MODE_FAST: "fast",
    "safe": "safe",
    "balanced": "balanced",
    "fast": "fast",
}

H3_CACHE_TOOLTIP = (
    "一采步间残差缓存（CPU 零显存）：在安全中间步跳过全部 50 层 DiT，\n"
    "内置 3×3 空间局部块 L1 守卫防止高速动作重影。\n"
    "· 关闭（默认）：不跳步，与旧版逐字一致\n"
    "· 稳健（防重影）：最保守阈值，适合武打/快切\n"
    "· 均衡（推荐）：通常省 20%~25% 一采耗时\n"
    "· 极速：允许连续跳 2 步，速度最快但细节略柔"
)


@contextlib.contextmanager
def _pause_malloc_graph():
    try:
        import comfy.model_prefetch as _mp
        ctx = getattr(_mp, "pause_malloc_graph", None)
    except ImportError:
        ctx = None
    # 不拦截 with 内部的异常，否则内存不足会被二次 yield 的异常覆盖。
    with ctx() if callable(ctx) else contextlib.nullcontext():
        yield


class H3DiffusionCache:
    """MiniMax H3 100%-Skip 步间残差缓存（带逐帧与 3x3 空间分块运动保护）。"""

    PRESETS = {
        "safe": {
            "reuse_threshold": 0.10,
            "composition_cutoff": 0.85,
            "detail_protection": 0.18,
            "max_noise_span": 0.20,
            "max_consecutive": 1,
            "temporal_guard": True,
            "max_patch_l1": 0.18,
        },
        "balanced": {
            "reuse_threshold": 0.15,
            "composition_cutoff": 0.90,
            "detail_protection": 0.14,
            "max_noise_span": 0.24,
            "max_consecutive": 1,
            "temporal_guard": True,
            "max_patch_l1": 0.24,
        },
        "fast": {
            "reuse_threshold": 0.22,
            "composition_cutoff": 0.85,
            "detail_protection": 0.10,
            "max_noise_span": 0.32,
            "max_consecutive": 2,
            "temporal_guard": True,
            "max_patch_l1": 0.28,
        },
    }

    def __init__(self, preset="balanced"):
        cfg = self.PRESETS.get(preset, self.PRESETS["balanced"])
        self.preset = preset if preset in self.PRESETS else "balanced"
        self.reuse_threshold = float(cfg["reuse_threshold"])
        self.composition_cutoff = float(cfg["composition_cutoff"])
        self.detail_protection = float(cfg["detail_protection"])
        self.max_noise_span = float(cfg["max_noise_span"])
        self.max_consecutive = int(cfg["max_consecutive"])
        self.temporal_guard = bool(cfg["temporal_guard"])
        self.max_patch_l1 = float(cfg.get("max_patch_l1", 0.0))
        self.enabled = True
        self.memory_guard = None
        self.reset()

    def reset(self):
        self.windows = {}
        self.run_count = 0
        self.skip_count = 0
        self.pressure_count = 0

    def _admit(self, key, size, *, after=False):
        if self.memory_guard is None:
            return True
        ram = self.memory_guard()
        # 匿名 CPU 缓冲受物理可用与 Windows 提交额度共同约束；单次占用上限放宽至总内存 1/4。
        avail_mib = getattr(ram, "commit_spare", ram.spare)
        cap_bytes = ram.total * 1024**2 // 4
        # 本次输入和残差各一份，另留分片计算临时空间。宿主可能在前向中新增锁页。
        need = size * (1 if after else 2) + 64 * 1024**2
        if need > avail_mib * 1024**2 or 2 * size > cap_bytes:
            self.windows.clear()
            self.pressure_count += 1
            if self.pressure_count == 1:
                log.info("智能显存：系统内存或提交额度余量不足，释放步间缓存，保留完整计算。")
            return False
        if not after:
            # 按实际张量字节限制多窗口总量，优先淘汰最久未访问的窗口。
            remaining = cap_bytes - 2 * size
            for k in reversed(tuple(self.windows)):
                if k == key:
                    continue
                st = self.windows[k]
                cost = sum(x.numel() * x.element_size() for x in (st["prev_in"], st["prev_res"])
                           if x is not None)
                if cost > remaining:
                    del self.windows[k]
                else:
                    remaining -= cost
        return True

    def _optional_cpu(self, fn, *args):
        """预算检查后别的程序仍可能抢占内存。仅在缓存自身的 CPU 分配失败时退让。"""
        try:
            return fn(*args)
        except (MemoryError, RuntimeError) as exc:
            if self.memory_guard is None:
                raise
            msg = str(exc).lower()
            if not isinstance(exc, MemoryError) and not (
                    "defaultcpuallocator" in msg and ("allocat" in msg or "memory" in msg)):
                raise
            self.windows.clear()
            self.pressure_count += 1
            log.warning("智能显存：步间缓存临时内存不足，已放弃本次缓存。")
            return None

    @staticmethod
    def _pack_ranges(h, ranges):
        # 直接拷入最终 CPU 缓冲，避免在 GPU 上再拼出整条音视频序列。
        ranges = ranges or ((0, h.shape[0]),)
        out = torch.empty((sum(e-s for s, e in ranges), *h.shape[1:]), dtype=h.dtype, device="cpu")
        off = 0
        for s, e in ranges:
            out[off:off+e-s].copy_(h[s:e].detach())
            off += e-s
        return out

    @staticmethod
    def _slices(x):
        # 单个 FP32 工作张量约 8 MiB，避免长视频上同时展开多份整段 FP32。
        step = max(1, 8 * 1024**2 // (x.shape[-1] * 4))
        for start in range(0, x.shape[0], step):
            yield slice(start, start + step)

    @classmethod
    def _errors(cls, cur, prev):
        diff = torch.empty(cur.shape[0], dtype=torch.float32, device="cpu")
        ref = torch.empty_like(diff)
        for part in cls._slices(cur):
            prev_f = prev[part].float()
            diff[part] = (cur[part].float() - prev_f).abs_().mean(dim=-1)
            ref[part] = prev_f.abs().mean(dim=-1)
        return diff, ref

    @classmethod
    def _residual(cls, out, ranges, cur_in):
        cur_out = cls._pack_ranges(out, ranges)
        for part in cls._slices(cur_out):
            cur_out[part].copy_(cur_out[part].float() - cur_in[part].float())
        return cur_out

    @staticmethod
    def _video_span(layout):
        off = 0
        for s, e, kind in layout.segments:
            if kind in ("audio", "video"):
                if kind == "video":
                    return off, off + (e - s)
                off += (e - s)
        return None

    def _window_key(self, transformer_options):
        cw = transformer_options.get("context_window")
        if cw is not None and hasattr(cw, "index_list"):
            return tuple(cw.index_list)
        return None

    def _get_state(self, key):
        st = self.windows.pop(key, None)
        if st is None:
            st = {
                "prev_in": None,
                "prev_res": None,
                "cached_sigma": None,
                "accum_l1": 0.0,
                "consec": 0,
                "last_sigma": None,
                "layout_sig": None,
            }
        self.windows[key] = st
        return st

    def run_blocks(self, dm, run_core, h, t_emb, mod_segments, layout, transformer_options):
        target_ranges = tuple((s, e) for s, e, kind in layout.segments if kind in ("audio", "video"))
        if not target_ranges:
            return run_core(dm, h, t_emb, mod_segments, layout, transformer_options)

        ts = transformer_options.get("sigmas")
        sigma = float(ts.flatten()[0].item()) if torch.is_tensor(ts) else (float(ts) if ts is not None else 1.0)
        shift_v = float(transformer_options.get("minimax_h3_sigma_shift_video", getattr(dm, "sigma_shift_video", 12.0)))
        t_base = sigma / max(1e-6, shift_v + sigma * (1.0 - shift_v))
        key = self._window_key(transformer_options)
        size = sum(e - s for s, e in target_ranges) * h.shape[1] * h.element_size()
        if not self._admit(key, size):
            self.run_count += 1
            return run_core(dm, h, t_emb, mod_segments, layout, transformer_options)
        st = self._get_state(key)
        layout_sig = (tuple(h.shape), h.dtype, target_ranges)
        if st["layout_sig"] != layout_sig or (st["last_sigma"] is not None and sigma > st["last_sigma"] + 1e-4):
            st.update(
                prev_in=None,
                prev_res=None,
                cached_sigma=None,
                accum_l1=0.0,
                consec=0,
                last_sigma=None,
                layout_sig=layout_sig,
            )
        st["last_sigma"] = sigma

        with _pause_malloc_graph():
            cur_in = self._optional_cpu(self._pack_ranges, h, target_ranges)
        if cur_in is None:
            st.clear()
            self.run_count += 1
            return run_core(dm, h, t_emb, mod_segments, layout, transformer_options)

        in_phase = self.detail_protection <= t_base <= self.composition_cutoff
        can_skip = False
        if (
            st["prev_in"] is not None
            and st["prev_res"] is not None
            and st["prev_in"].shape == cur_in.shape
            and in_phase
            and st["consec"] < self.max_consecutive
        ):
            noise_delta = abs((st["cached_sigma"] if st["cached_sigma"] is not None else t_base) - t_base)
            errors = self._optional_cpu(self._errors, cur_in, st["prev_in"])
            if errors is None:
                st.clear()
                del cur_in
                self.run_count += 1
                return run_core(dm, h, t_emb, mod_segments, layout, transformer_options)
            diff, ref = errors
            rel_l1 = float(diff.mean().item() / (ref.mean().item() + 1e-6))
            eff_l1 = rel_l1
            patch_rel = 0.0
            if self.temporal_guard:
                vspan = self._video_span(layout)
                sig = getattr(layout, "signature", ())
                latent_t = int(sig[1]) if len(sig) > 1 else 0
                if vspan is not None and latent_t > 1 and (vspan[1] - vspan[0]) % latent_t == 0:
                    rpf = (vspan[1] - vspan[0]) // latent_t
                    cv = diff[vspan[0]:vspan[1]].view(latent_t, rpf)
                    pv = ref[vspan[0]:vspan[1]].view(latent_t, rpf)
                    t_rel = float((cv.mean(1) / pv.mean(1).clamp(min=1e-6)).max().item())
                    eff_l1 = max(eff_l1, t_rel)
                    if self.max_patch_l1 > 0.0 and len(sig) >= 4:
                        hp = (int(sig[2]) + 1) // 2
                        wp = (int(sig[3]) + 1) // 2
                        if hp * wp == rpf and hp >= 3 and wp >= 3:
                            tok_diff = cv.view(latent_t, 1, hp, wp)
                            tok_ref = pv.view(latent_t, 1, hp, wp)
                            p_diff = F.avg_pool2d(tok_diff, kernel_size=3, stride=1)
                            p_ref = F.avg_pool2d(tok_ref, kernel_size=3, stride=1).clamp(min=1e-6)
                            patch_rel = float((p_diff / p_ref).max().item())

            if (
                noise_delta <= self.max_noise_span
                and (st["accum_l1"] + eff_l1) <= self.reuse_threshold
                and (self.max_patch_l1 <= 0.0 or patch_rel <= self.max_patch_l1)
            ):
                can_skip = True
                st["accum_l1"] += eff_l1

        if can_skip:
            self.skip_count += 1
            st["consec"] += 1
            st["prev_in"] = cur_in
            res_dev = st["prev_res"].to(device=h.device, dtype=h.dtype, non_blocking=True)
            out = h.clone()
            off = 0
            for s, e in target_ranges:
                ln = e - s
                out[s:e] = h[s:e] + res_dev[off:off + ln]
                off += ln
            return out

        # 已确定本步不跳，旧残差无需在完整前向期间继续占用内存。
        st["prev_in"] = st["prev_res"] = None
        out = run_core(dm, h, t_emb, mod_segments, layout, transformer_options)
        self.run_count += 1
        if not self._admit(key, size, after=True):
            return out
        with _pause_malloc_graph():
            cur_out = self._optional_cpu(self._residual, out, target_ranges, cur_in)
            if cur_out is None:
                return out
            st["prev_res"] = cur_out
            st["prev_in"] = cur_in
            st["cached_sigma"] = t_base
            st["accum_l1"] = 0.0
            st["consec"] = 0
        return out


def _h3_cached_run_blocks(self, h, t_emb, mod_segments, layout, transformer_options):
    cache_obj = transformer_options.get("patches_replace", {}).get("dit", {}).get(("block_loop", 0))
    orig_fn = getattr(type(self), "_run_blocks", None)
    if cache_obj is not None and getattr(cache_obj, "enabled", False) and callable(orig_fn):
        return cache_obj.run_blocks(self, orig_fn, h, t_emb, mod_segments, layout, transformer_options)
    return orig_fn(self, h, t_emb, mod_segments, layout, transformer_options)


def extract_sampling_steps(args, kwargs):
    """从 ComfyUI OUTER_SAMPLE 参数中提取本次采样的总步数（len(sigmas) - 1）。"""
    sigmas = kwargs.get("sigmas", None)
    if sigmas is None:
        # OUTER_SAMPLE 常见签名：(noise, latent_image, sampler, sigmas, ...)
        for item in args:
            if torch.is_tensor(item) and item.ndim == 1 and item.numel() >= 2:
                sigmas = item
                break
    if torch.is_tensor(sigmas) and sigmas.ndim == 1 and sigmas.numel() >= 2:
        return int(sigmas.numel()) - 1
    return 0


def select_auto_cache_preset(mode=None, small=False, total_steps=0):
    """按显存优化模式与采样总步数自动决定步间缓存档位（None 表示关闭）。

    规则：
    - 少步数任务（<= 6 步，如二/三采 2 步或 4 步蒸馏一采）：自动关闭，保护画质；
    - 画质优先：自动关闭，保持 100% 完整每步计算；
    - 速度优先：fast（仍带 3x3 空间分块防重影保护）；
    - 显存优先 / 小显存：safe（最保守防重影，CPU 零显存）；
    - 智能自动：balanced（均衡防重影 + 约 15%~25% 提速）。
    """
    if int(total_steps or 0) <= 6:
        return None
    m = str(mode or "").strip()
    if m == "画质优先":
        return None
    if m == "速度优先":
        return "fast"
    if m == "显存优先" or bool(small):
        return "safe"
    return "balanced"


def attach_h3_diffusion_cache(model_patcher, mode):
    """按档位为 H3 模型挂载步间残差缓存；关闭或环境不支持时安全直通。"""
    if not mode or mode == CACHE_MODE_OFF:
        return model_patcher, False
    preset = _MODE_TO_PRESET.get(mode)
    if preset is None:
        return model_patcher, False

    dm = getattr(getattr(model_patcher, "model", None), "diffusion_model", None)
    if dm is None or not callable(getattr(type(dm), "_run_blocks", None)):
        log.warning(
            "[H3步间缓存] 当前 ComfyUI 版本或模型缺少 diffusion_model._run_blocks，已自动跳过缓存（原样执行）。"
        )
        return model_patcher, False

    out = model_patcher.clone()
    cache_obj = H3DiffusionCache(preset=preset)
    out.add_object_patch("diffusion_model._run_blocks", types.MethodType(_h3_cached_run_blocks, dm))
    out.set_model_patch_replace(cache_obj, "dit", "block_loop", 0)
    log.info("[H3步间缓存] 已启用 %s（3×3 空间分块保护，CPU 零显存）", mode)
    return out, True
