"""H3 智能自动的资源核算。单位为 MiB，仅读取宿主状态，不修改其他模型的预算。"""
import ctypes
import sys
import weakref
from typing import NamedTuple

MIB = 1024 ** 2


class GpuProbe:
    """每次采样独立校验物理空闲。权重水位与可立即分配的工作区分开核算，单位字节。"""

    def __init__(self, cuda, device):
        self.nv = self.handle = None
        self.device = device
        self.peaks = weakref.WeakKeyDictionary()
        if getattr(device, "type", None) != "cuda":
            return
        try:
            import pynvml as nv
        except (ImportError, OSError):
            return
        try:
            # 不按序号猜卡。多卡重排、旧版 PyTorch 或不支持的分区设备均可退回 CUDA。
            uid = str(cuda.get_device_properties(device).uuid).removeprefix("GPU-")
            nv.nvmlInit()
            self.nv = nv
            self.handle = nv.nvmlDeviceGetHandleByUUID(("GPU-" + uid).encode("ascii"))
        except (nv.NVMLError, AttributeError, OSError, ValueError, TypeError):
            self.close()

    def close(self):
        if self.nv is not None:
            nv, self.nv = self.nv, None
            try:
                nv.nvmlShutdown()
            except (nv.NVMLError, OSError):
                pass

    def physical(self, total):
        if self.nv is None:
            return None
        nv = self.nv
        try:
            info = nv.nvmlDeviceGetMemoryInfo(self.handle)
            if abs(info.total - total) <= 64 * MIB and 0 <= info.free <= info.total:
                return info.free
        except (nv.NVMLError, OSError, AttributeError, TypeError):
            self.close()
        return None

    def available(self, cuda_free, total):
        physical = self.physical(total)
        return cuda_free if physical is None else min(cuda_free, physical)

    def observe(self, mm, arenas=()):
        # 只读宿主标记为空闲的同卡动态区与本模型，不保活模型，不主动卸载。
        if self.nv is None or sys.platform != "win32":
            return 0
        try:
            regions = set(arenas)
            for other in getattr(mm, "models_for_pin_eviction", lambda active: ())(active=False):
                if other.load_device == self.device:
                    area = other.model.dynamic_vbars.get(self.device)
                    if area is not None:
                        regions.add(area)
            returned = 0
            for area in regions:
                loaded = area.loaded_size()
                self.peaks[area] = max(loaded, self.peaks.get(area, 0))
                returned += self.peaks[area] - loaded
            return returned
        except (AttributeError, KeyError, TypeError, OSError):
            return 0

    def residency(self, cuda_free, total, returned):
        physical = self.physical(total)
        if physical is None:
            return cuda_free
        # WDDM 下释放动态页后 CUDA 读数可能滞后。只放宽宿主可按需填充的水位，
        # 取实际已归还页和驱动额外余量的交集，另留 512 MiB，不逐步累加。
        extra = min(returned, max(0, physical - cuda_free - 512 * MIB))
        return min(physical, cuda_free + extra)


class _MemoryStatus(ctypes.Structure):
    # Windows MEMORYSTATUSEX 的两个 DWORD 及七个 DWORD64。
    _fields_ = [("length", ctypes.c_uint32), ("load", ctypes.c_uint32),
                ("physical", ctypes.c_uint64), ("free", ctypes.c_uint64),
                ("commit", ctypes.c_uint64), ("remaining", ctypes.c_uint64),
                ("rest", ctypes.c_uint64 * 3)]


class Memory(NamedTuple):
    total: int
    available: int
    floor: int
    commit_available: int = 0

    @property
    def spare(self):
        return max(0, self.available - self.floor)

    @property
    def commit_spare(self):
        # 匿名 CPU 分配同时受物理可用与 Windows 提交额度约束；未提供 commit 时退回物理余量。
        eff = self.commit_available if self.commit_available > 0 else self.available
        return max(0, min(self.available, eff) - min(self.floor, 2048))


def system_memory():
    """优先取宿主的容器限额。Windows 将物理可用与剩余提交额度分账核算，避免页面文件偏小误杀权重预取。"""
    try:
        from comfy import memory_management, system_memory as host
        total = host.virtual_memory_total() // MIB
        available = host.virtual_memory_available() // MIB
        commit_available = available
        if sys.platform == "win32":
            status = _MemoryStatus()
            status.length = ctypes.sizeof(status)
            if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return Memory(0, 0, 0, 0)
            commit_available = min(available, status.remaining // MIB)
        floor = max(2048, min(6144, total // 12),
                    getattr(memory_management, "RAM_CACHE_HEADROOM", 0) // (2 * MIB))
        return Memory(total, available, floor, commit_available)
    except (ImportError, AttributeError, OSError, RuntimeError, TypeError, ValueError):
        return Memory(0, 0, 0, 0)


class Decision(NamedTuple):
    chunks: int
    groups: int
    reserve: int
    limit: int
    transfer: int
    tight: bool


def decide(rows, width, itemsize, heads, head_dim, ff_width, total, free, loaded,
           weights, block, streams, ram, host_reserve, penalty=0, page=32,
           prefer_vram=False, no_nvml_pad=0, slack=0, peak_work=0):
    """按当前模型实际所需页数和可回收页核算。weights 为 0 表示无可管理的动态页。"""
    pool = min(total, max(0, free) + max(0, loaded))
    # 显存优先模式与缺失 NVML 驱动校验时加厚安全垫，防止 WDDM 后台占用或突发峰值击穿。
    extra_pad = (min(1024, max(256, total // 16)) if prefer_vram else 0) + max(0, no_nvml_pad)
    base_floor = max(host_reserve, 512)
    safety = max(host_reserve, min(1536, max(512, total // 16))) + penalty + extra_pad
    # 保留整层投影回退余量。已打包的输入 h 在测 free 时已经占用显存。
    def size(columns):
        return (rows * itemsize * columns + MIB - 1) // MIB

    work_full = size(max(5 * width, 2 * width + 3 * heads * head_dim))
    transfer = 0
    if weights and block and streams > 0 and ram.spare >= max(512, 2 * block):
        if pool >= safety + work_full + block * streams + page:
            transfer = block * streams
    # 就算关闭预取，仍需容纳一次搬运；静态模型的权重已由宿主管理。
    margin = max(min(1536, max(512, total // 8)) + extra_pad, safety + (transfer or block))
    # 只要能放下完整模型和工作区就不限制宿主。装不下时按本次可用空间分片。
    room = pool - margin - weights
    ff = size(ff_width + ff_width // 2)
    base = size(2 * width)
    target = max(work_full, room)
    chunks = 1
    while chunks < 32 and base + (ff + chunks - 1) // chunks > target:
        chunks *= 2
    streaming = weights > 0 and room < work_full
    pressure = work_full / max(1, pool - margin)
    if pressure > 0.8:
        groups = 16
    elif pressure > 0.45:
        groups = 8
    elif pressure > 0.25:
        groups = 4
    elif pressure > 0.12 or (streaming and not transfer):
        groups = 2
    else:
        groups = 1
    if total < 7168 and streaming:
        # 保留 6G 极限卡的分组投影保护，权重页仍按实测余量伸缩。
        groups = max(groups, 8)
    elif prefer_vram and (streaming or pressure > 0.25):
        # 显存优先在需要流式或存在激活压力时保持稳健切分，但宽裕大卡不强行锁死。
        groups = max(groups, 4)
        chunks = max(chunks, 4)
    elif not streaming and room >= work_full * 2 and not prefer_vram:
        groups = 1
    chunks = min(max(chunks, groups), max(1, rows // 512))
    groups = min(groups, heads, chunks)
    # 算账与执行同源：头分组生效时按实际单组激活核算，不再按未分块完整 QKV 双重虚扣。
    if groups > 1:
        attn_work = size(max(3 * width, 2 * width + (3 * heads * head_dim + groups - 1) // groups))
    else:
        attn_work = work_full
    real_work = max(attn_work, base + (ff + chunks - 1) // chunks)
    # 实测宽裕（slack > 0）时允许回收理论激活估算的冗余：
    # 已有实测层内峰值（peak_work > 0）时直接按 1.15 倍实测峰值 + 64 MiB 建底线，不再拍脑袋猜比例；
    # 若真遇到激活峰值压低余量，下步低水位检测会立刻清零 slack 并加罚弹回。
    if peak_work > 0:
        work_floor = min(real_work, max(256, int(peak_work * 1.15) + 64))
    else:
        work_floor = min(real_work, max(256, real_work // 3))
    hard_reserve = base_floor + extra_pad + (transfer or block) + work_floor
    reserve = max(hard_reserve, margin + real_work - max(0, int(slack)))
    tight = pool < reserve + page
    limit = max(page, pool - reserve) if weights and pool < weights + reserve else 0
    return Decision(chunks, groups, reserve, limit, 0 if tight else transfer, tight)
