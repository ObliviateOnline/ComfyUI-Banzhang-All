"""H3 原生预取的采样范围管理、驻留和性能测量。"""

from contextlib import contextmanager
from contextvars import ContextVar
import json
import logging
import os
from pathlib import Path
import sys
import tempfile
import threading
import time

import psutil
import torch

import comfy.model_management as mm
from comfy.cli_args import args
from comfy.patcher_extension import WrappersMP

LOG = logging.getLogger("班长 H3 预取")
NATIVE = "原生自动"
MINIMUM = "小显存保底（单块）"
RESIDENT = "保留热块＋原生预取"
DISK = "低内存磁盘预读"
BUDGET = "预算驻留（流式）"
MODES = (NATIVE, MINIMUM, RESIDENT, DISK, BUDGET)
MIB = 1024 ** 2
PAGE = 32 * MIB  # AIMDO VBAR 页大小，和已安装的 Python 绑定一致。
KEY = "banzhang_h3_prefetch_policy"
_measure_lock = threading.RLock()


def _ranges(events, matches):
    spans = [(item["ts"], item["ts"] + item["dur"]) for item in events
             if item.get("ph") == "X" and item.get("dur", 0) > 0 and matches(item)]
    merged = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def trace_times(events):
    """CUDA 时间轴的并集，避免把并行 kernel 或并行拷贝重复计时。"""
    kernels = _ranges(events, lambda item: item.get("cat") == "kernel")
    uploads = _ranges(events, lambda item: item.get("cat") == "gpu_memcpy"
                      and "htod" in item.get("name", "").replace(" ", "").lower())
    if not kernels:
        return None
    # 保留首个 kernel 前的冷启动上传，排除最后一个 kernel 后的传输。
    end = kernels[-1][1]
    uploads = [(a, min(b, end)) for a, b in uploads if a < end]
    overlap = i = j = 0
    while i < len(kernels) and j < len(uploads):
        a, b = kernels[i]
        c, d = uploads[j]
        overlap += max(0, min(b, d) - max(a, c))
        if b <= d:
            i += 1
        else:
            j += 1
    kernel_total = sum(b - a for a, b in kernels)
    copy_total = sum(b - a for a, b in uploads)
    return kernel_total / 1000, copy_total / 1000, (copy_total - overlap) / 1000


def _read_bytes():
    # Windows 的计数包含进程读请求，命中文件页缓存也可能计入。
    try:
        return psutil.Process().io_counters().read_bytes
    except (OSError, psutil.Error, AttributeError):
        return None


def _profile_once(executor, args, kwargs):
    try:
        prof = torch.profiler.profile(
            activities=[torch.profiler.ProfilerActivity.CPU, torch.profiler.ProfilerActivity.CUDA])
        prof.__enter__()
    except (RuntimeError, AttributeError) as exc:
        LOG.warning("CUDA 时间轴不可用，继续生成：%s", exc)
        return executor(*args, **kwargs)
    try:
        return executor(*args, **kwargs)
    finally:
        error = sys.exc_info()
        try:
            prof.__exit__(*error)
            if error[0] is None:
                with tempfile.TemporaryDirectory(prefix="h3-prefetch-") as directory:
                    path = Path(directory) / "trace.json"
                    prof.export_chrome_trace(str(path))
                    times = trace_times(json.loads(path.read_text(encoding="utf-8"))["traceEvents"])
                if times is None:
                    LOG.warning("CUDA 时间轴未捕获到 H3 kernel，本次没有传输分解数据。")
                else:
                    LOG.info("首轮前向分解：kernel %.1f ms，H2D %.1f ms，其中 %.1f ms 未与 kernel 重叠",
                             *times)
        except (OSError, RuntimeError, TypeError, ValueError, KeyError) as exc:
            LOG.warning("读取 CUDA 时间轴失败：%s", exc)


@contextmanager
def _measure_streams(device, phase):
    """只在当前前向观察原生传输与流等待，随后还原入口。"""
    owner = threading.get_ident()
    waits, copies, submit_ms = [], [], []
    with _measure_lock:
        sync = mm.sync_stream
        transfer = mm.cast_to_gathered
        main = torch.cuda.current_stream(device)

        def timed(call, stream, events):
            if threading.get_ident() != owner or stream is None or torch.cuda.is_current_stream_capturing():
                return call()
            start = torch.cuda.Event(enable_timing=True)
            end = torch.cuda.Event(enable_timing=True)
            start.record(stream)
            result = call()
            end.record(stream)
            events.append((start, end))
            return result

        def observed_sync(target, stream):
            if target != device or stream is None or stream == main:
                return sync(target, stream)
            return timed(lambda: sync(target, stream), main, waits)

        def observed_transfer(tensors, r, non_blocking=False, stream=None, r2=None):
            if threading.get_ident() != owner:
                return transfer(tensors, r, non_blocking, stream, r2)
            started = time.perf_counter()
            try:
                return timed(lambda: transfer(tensors, r, non_blocking, stream, r2), stream, copies)
            finally:
                submit_ms.append((time.perf_counter() - started) * 1000)

        start = torch.cuda.Event(enable_timing=True)
        end = torch.cuda.Event(enable_timing=True)
        start.record(main)
        mm.sync_stream = observed_sync
        mm.cast_to_gathered = observed_transfer
        try:
            yield
        finally:
            if mm.sync_stream is observed_sync:
                mm.sync_stream = sync
            if mm.cast_to_gathered is observed_transfer:
                mm.cast_to_gathered = transfer
            if sys.exc_info()[0] is None:
                end.record(main)
                end.synchronize()
                LOG.info("%s CUDA 前向 %.1f ms｜权重路径拷贝流累计 %.1f ms / %d 次"
                         "｜计算流等拷贝 %.1f ms / %d 次｜主机提交传输累计 %.1f ms。",
                         phase, start.elapsed_time(end),
                         sum(a.elapsed_time(b) for a, b in copies if b.query()), len(copies),
                         sum(a.elapsed_time(b) for a, b in waits), len(waits), sum(submit_ms))


def _mapped_weight(model):
    for block in model.blocks:
        for weight in block.parameters():
            weight = getattr(weight, "_qdata", weight)
            source = getattr(weight.untyped_storage(), "_comfy_tensor_file_slice", None)
            if source is not None and source.file_ref is not None:
                return True
    return False


@contextmanager
def _disk_policy(patcher, model, enabled):
    if not enabled:
        yield
        return
    states = getattr(patcher.model, "dynamic_pins", {})
    pin_state = states.get(patcher.load_device)
    if pin_state is None or not _mapped_weight(model):
        LOG.warning("低内存磁盘预读需要动态模型和带文件映射的权重，本次由原生策略处理。")
        yield
        return
    if getattr(args, "high_ram", False):
        LOG.warning("启动参数 --high-ram 会允许原生路径额外锁页，本次磁盘模式不生效。")
        yield
        return
    previous = pin_state["fast_disk"]
    pin_state["fast_disk"] = True
    try:
        LOG.info("本次 H3 采样%s AIMDO 磁盘读取与原生锁页暂存。",
                 "沿用" if previous else "启用")
        yield
    finally:
        pin_state["fast_disk"] = previous


class _Lease:
    def __init__(self, device, limit, headroom):
        self.device = device
        self.limit = limit * MIB
        self.headroom = headroom * MIB
        self.pins = []
        self.tried = False

    def retain(self, model):
        """仅锁住原生前向已经放入显存的 VBAR 页。"""
        self.tried = True
        free, _ = torch.cuda.mem_get_info(self.device)
        budget = min(self.limit, max(0, free - self.headroom))
        if budget < PAGE:
            LOG.info("可用显存 %.0f MiB，预留 %.0f MiB，跳过跨步权重驻留。", free / MIB, self.headroom / MIB)
            return
        residency, covered = {}, set()
        # H3 当前按算子分配 VBAR。锁页不改原生签名，融合线性层仍由 ComfyUI 校验全部成员。
        for block in reversed(model.blocks):
            if budget < PAGE:
                break
            for module in block.modules():
                if budget < PAGE:
                    break
                region = getattr(module, "_v", None)
                if region is None or getattr(module, "_v_signature", None) is None:
                    continue
                arena, address, length = region
                if arena not in residency:
                    residency[arena] = arena.get_residency()
                offset = address - arena.base_addr
                statuses = residency[arena]
                for page in range(offset // PAGE, (offset + length + PAGE - 1) // PAGE):
                    if budget < PAGE:
                        break
                    key = (arena, page)
                    if key in covered or page >= len(statuses) or not statuses[page] & 1:
                        continue
                    # 传入权重与该页相交的位置，AIMDO 会锁住所在页。
                    start = max(address, arena.base_addr + page * PAGE)
                    if arena.fault(start, 1) is not None:
                        self.pins.append((arena, start, 1))
                        budget -= PAGE
                        covered.add(key)
        LOG.info("本次 H3 跨步驻留 %.0f MiB，共 %d 个显存页。",
                 len(covered) * PAGE / MIB, len(self.pins))

    def release(self):
        if not self.pins:
            return
        # 采样结束后才同步一次，避免回收仍在读的页。
        try:
            torch.cuda.current_stream(self.device).synchronize()
        except RuntimeError as exc:
            LOG.warning("结束采样时未能等待 CUDA 流：%s", exc)
        finally:
            while self.pins:
                arena, address, length = self.pins.pop()
                try:
                    arena.unpin(address, length)
                except RuntimeError as exc:
                    LOG.warning("释放 H3 驻留区失败：%s", exc)


class _Budget:
    """权重驻留预算：压低 AIMDO 水位限制常驻页，超预算的块走原生主机流式搬运。

    C 侧语义：watermark 是驻留页的前缀边界，降它立即回收其上未钉住的页；
    watermark_limit 是回收下界，守住水位不被自动换页抬回。fault 只在水位内成功，
    超预算块 fault 返回 OOM 后由 ComfyUI 原生 cast 路径每次前向从主机搬运。
    加载后设置一次；恢复只抬回本模型各 arena 的水位与下界，不做全局重置。
    """

    def __init__(self, device, limit, headroom):
        self.device = device
        self.limit = limit * MIB
        self.headroom = headroom * MIB
        self.shares = {}
        self.probe = None
        self.returned = 0

    def apply(self, model, *, adaptive=False, elastic=False):
        arenas = {}
        for block in model.blocks:
            for module in block.modules():
                region = getattr(module, "_v", None)
                if region is not None:
                    arenas[region[0]] = None
        if not arenas:
            if adaptive:
                LOG.warning("当前模型没有可管理的动态权重页，保留原生权重管理。")
            return
        free, total = torch.cuda.mem_get_info(self.device)
        if elastic and self.probe:
            free = self.probe.residency(free, total, self.returned)
        loaded = sum(a.loaded_size() for a in arenas)
        # 上游模型刚卸载时 PyTorch 缓存池常攥着数 GB 空闲块，mem_get_info 看不到它们；
        # 智能档上限按总容量推导，桌面占用通常使其无法达到。只有缓存池值得回收才同步。
        if free + loaded - self.headroom < self.limit and (
                not elastic or torch.cuda.memory_reserved(self.device)
                - torch.cuda.memory_allocated(self.device) >= 8 * PAGE):
            mm.soft_empty_cache()
            free, total = torch.cuda.mem_get_info(self.device)
            if elastic and self.probe:
                free = self.probe.residency(free, total, self.returned)
        # 预算与整卡峰值分开：权重最多占「可用＋已驻留－激活/工作区/搬运余量」
        budget = min(self.limit, max(0, free + loaded - self.headroom))
        if adaptive and budget < PAGE * len(arenas):
            LOG.warning("预计计算空间不足，权重降至每区一页，仍可能需要缩短视频或降低分辨率。")
            budget = PAGE * len(arenas)
        if budget < PAGE:
            LOG.info("可用显存 %.0f MiB，预留 %.0f MiB 后不足一页，跳过权重驻留预算。",
                     free / MIB, self.headroom / MIB)
            return
        first = not self.shares
        if elastic:
            # 每区保底一页，剩余按已分配页数分摊。不能按放大过的虚拟地址容量分。
            pages = {a: max(1, ((getattr(a, "offset", 0) or a.max_size) + PAGE - 1) // PAGE)
                     for a in arenas}
            remaining = max(0, budget // PAGE - len(arenas))
            extra = sum(n - 1 for n in pages.values())
        else:
            total_max = sum(a.max_size for a in arenas) or 1
        changed = False
        for a in arenas:
            if elastic:
                count = pages[a] - 1
                take = min(count, remaining * count // max(1, extra))
                share = (1 + take) * PAGE
                remaining -= take
                extra -= count
            else:
                share = max(PAGE, int(budget * a.max_size / total_max) // PAGE * PAGE)
            previous = self.shares.get(a)
            # 重新加载会 prioritize 抬回水位；只在水位越界时才降（降水位会同步 CUDA）
            current = a.get_watermark() * PAGE
            # 弹性模式下消除 1 页（32 MiB）以内的微小抖动自砍，避免每轮因十几 MB 波动同步降水位。
            if (elastic and previous is not None and 0 < current - share <= PAGE
                    and free + PAGE >= self.headroom):
                share = current
            self.shares[a] = share
            a.set_watermark_limit(share)
            if current > share:
                before = a.loaded_size()
                a.set_watermark(share)
                LOG.info("权重驻留预算：常驻 %.0f -> %.0f MiB（预算 %.0f MiB，余量 %.0f MiB）。",
                         before / MIB, a.loaded_size() / MIB, share / MIB, self.headroom / MIB)
                changed = True
            elif elastic and previous is not None and share > previous and current < share:
                # 只放宽本次采样自己压低的水位。由宿主按需填页，不主动复制模型。
                a.set_watermark(share)
                LOG.info("权重驻留预算回升：%.0f → %.0f MiB。", current / MIB, share / MIB)
                changed = True
        if first and not changed:
            LOG.info("权重驻留预算 %.0f MiB 不低于当前常驻 %.0f MiB，本次无需回收。",
                     budget / MIB, loaded / MIB)

    def restore(self):
        for a in self.shares:
            try:
                # 创建时下界为 0 且 ComfyUI 核心不改它；抬回水位不回收任何页
                a.set_watermark_limit(0)
                a.set_watermark(a.max_size)
            except RuntimeError as exc:
                LOG.warning("恢复 H3 权重驻留预算失败：%s", exc)
        self.shares = {}


def attach(patcher, mode, detailed, limit, headroom, budget_limit=8192):
    """通过现有 MODEL 包装接口限制策略的生命周期。"""
    model = patcher.get_model_object("diffusion_model")
    if not getattr(model, "blocks", None):
        return False
    patcher.remove_wrappers_with_key(WrappersMP.OUTER_SAMPLE, KEY)
    patcher.remove_wrappers_with_key(WrappersMP.APPLY_MODEL, KEY)
    patcher.remove_wrappers_with_key(WrappersMP.DIFFUSION_MODEL, KEY)
    if not detailed and mode == NATIVE:
        return False
    task = ContextVar(KEY, default=None)

    def outer(executor, *a, **kw):
        current = executor.class_obj.model_patcher
        device = current.load_device
        if not mm.is_device_cuda(device):
            return executor(*a, **kw)
        dynamic = current.is_dynamic()
        if not dynamic and mode != NATIVE:
            LOG.warning("当前 H3 使用静态模型补丁器，预取策略由原生流程处理。")
        if dynamic and mode == MINIMUM:
            LOG.info("本次 H3 保留动态卸载，仅关闭当前模型的块预取。")
        state = {"remaining_traces": 2 if detailed else 0,
                 "device": device,
                 "lease": _Lease(device, limit, headroom) if dynamic and mode == RESIDENT else None,
                 "budget": _Budget(device, budget_limit, headroom) if dynamic and mode == BUDGET else None,
                 "minimum": dynamic and mode == MINIMUM}
        token = task.set(state)
        try:
            if detailed:
                torch.cuda.reset_peak_memory_stats(device)
            with _disk_policy(current, model, dynamic and mode == DISK):
                return executor(*a, **kw)
        finally:
            try:
                if detailed:
                    LOG.info("本次采样 PyTorch 分配峰值 %.1f MiB。", torch.cuda.max_memory_allocated(device) / MIB)
                if state["lease"] is not None:
                    state["lease"].release()
                if state["budget"] is not None:
                    if state["budget"].shares:
                        LOG.info("采样结束权重常驻 %.0f MiB，解除驻留预算。",
                                 sum(a.loaded_size() for a in state["budget"].shares) / MIB)
                    state["budget"].restore()
            finally:
                task.reset(token)

    def apply_model(executor, *a, **kw):
        state = task.get()
        if state is None:
            return executor(*a, **kw)
        budget = state["budget"]
        if budget is not None:
            try:
                budget.apply(model)
            except (OSError, RuntimeError, AttributeError) as exc:
                LOG.warning("本次无法应用 H3 权重驻留预算，继续原生驻留：%s", exc)
                budget.restore()
                state["budget"] = None
        lease = state["lease"]
        if lease is not None and lease.pins and torch.cuda.mem_get_info(lease.device)[0] < lease.headroom:
            LOG.info("显存余量降到设置值以下，本次剩余采样归还驻留页。")
            lease.release()
        if state["remaining_traces"]:
            phase = "首轮" if state["remaining_traces"] == 2 else "次轮"
            state["remaining_traces"] -= 1
            before = _read_bytes()
            with _measure_streams(state["device"], phase):
                # 当前 Windows PyTorch 构建可能只能输出 CPU 事件，CUDA 流计时仍可用。
                if os.name != "nt" and state["remaining_traces"] == 1:
                    out = _profile_once(executor, a, kw)
                else:
                    out = executor(*a, **kw)
            after = _read_bytes()
            if before is not None and after is not None:
                LOG.info("%s前向进程读取 %.1f MiB，锁页内存全局计数 %.1f MiB。",
                         phase, max(0, after - before) / MIB, getattr(mm, "TOTAL_PINNED_MEMORY", 0) / MIB)
        else:
            out = executor(*a, **kw)
        if lease is not None and not lease.tried:
            try:
                lease.retain(model)
            except (OSError, RuntimeError, AttributeError) as exc:
                LOG.warning("本次无法建立 H3 权重驻留，继续原生预取：%s", exc)
                lease.release()
        return out

    def forward(executor, *a, **kw):
        state = task.get()
        if state is not None and state["minimum"]:
            # BaseModel 注入预取选项之后，只改变本次 H3 前向的副本。
            if "transformer_options" in kw:
                kw["transformer_options"] = dict(kw["transformer_options"], prefetch_dynamic_vbars=False)
            elif len(a) > 3:
                a = (*a[:3], dict(a[3], prefetch_dynamic_vbars=False), *a[4:])
        return executor(*a, **kw)

    patcher.add_wrapper_with_key(WrappersMP.OUTER_SAMPLE, KEY, outer)
    if detailed or mode in (RESIDENT, BUDGET):
        patcher.add_wrapper_with_key(WrappersMP.APPLY_MODEL, KEY, apply_model)
    if mode == MINIMUM:
        patcher.add_wrapper_with_key(WrappersMP.DIFFUSION_MODEL, KEY, forward)
    return True
