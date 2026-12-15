"""H3 简版采样遥测。只传本次任务的数值，不保存张量，不改全局显存统计。"""
from contextvars import ContextVar
import logging
import sys
import time

import torch
from comfy.patcher_extension import WrappersMP

KEY = "bz_h3_memory_status"
# 跨热重载共享同一个 ContextVar，避免新旧模块分裂导致加速计数与完整计算原因静默丢失。
ACTIVE = sys.__dict__.setdefault("_bz_h3_memory_status_active", ContextVar(KEY, default=None))
LOG = logging.getLogger("班长 H3 显存状态")
MIB = 1024 ** 2


class _Report:
    def __init__(self, server, current, uid, tier, accel, dense=None):
        self.server = server
        self.sid = server.client_id
        self.device = current.load_device
        self.model = current.get_model_object("diffusion_model")
        self.arenas = None
        self.next_tick = 0
        self.disabled = False
        self.data = dict(node=str(uid), prompt_id=getattr(server, "last_prompt_id", None),
                         tier=tier, accel=accel, phase="running", hit=0, miss=0,
                         spark=0, sla=0, peak=None)
        if dense:
            self.data["dense"] = dense

    def measure(self):
        if self.device.type != "cuda":
            self.data["gpu"] = str(self.device)
            return
        if "gpu" not in self.data:
            self.data["gpu"] = torch.cuda.get_device_name(self.device)
        free, total = torch.cuda.mem_get_info(self.device)
        used = (total - free) // MIB
        self.data.update(total=total // MIB, used=used, peak=max(self.data["peak"] or 0, used))
        if self.arenas is None and self.data.get("started"):
            self.arenas = {m._v[0] for block in getattr(self.model, "blocks", ())
                           for m in block.modules() if getattr(m, "_v", None) is not None}
        if self.arenas and self.data["phase"] == "running":
            self.data["resident"] = sum(a.loaded_size() for a in self.arenas) // MIB

    def emit(self, force=False):
        now = time.monotonic()
        if self.disabled or (not force and now < self.next_tick):
            return
        self.next_tick = now + 0.45
        try:
            self.measure()
            self.server.send_sync(KEY, self.data.copy(), self.sid)
        except Exception as exc:
            # 状态发送失败只停用本次监测，不能打断用户的生成任务。
            self.disabled = True
            LOG.warning("无法更新显存面板，采样继续：%s", exc)


def record(field, value=None):
    report = ACTIVE.get()
    if report is not None:
        data = report.data
        data[field] = data.get(field, 0) + 1 if value is None else value
        report.emit()


def attach(patcher, uid, tier, accel, dense=None):
    if uid is None:
        return patcher

    def outer(executor, *args, **kwargs):
        from server import PromptServer
        server = getattr(PromptServer, "instance", None)
        if not getattr(server, "client_id", None) or not hasattr(server, "send_sync"):
            return executor(*args, **kwargs)
        try:
            report = _Report(server, executor.class_obj.model_patcher, uid, tier, accel, dense=dense)
        except (AttributeError, KeyError, RuntimeError) as exc:
            LOG.warning("无法读取模型状态，继续采样：%s", exc)
            return executor(*args, **kwargs)
        token = ACTIVE.set(report)
        try:
            report.emit(True)
            result = executor(*args, **kwargs)
            report.data["phase"] = "done"
            return result
        except BaseException as exc:
            report.data["phase"] = "error"
            if isinstance(exc, torch.cuda.OutOfMemoryError):
                report.data["phase"] = "oom"
            elif type(exc).__name__ in ("InterruptProcessingException", "InterruptedError", "CancelledError"):
                report.data["phase"] = "stopped"
            raise
        finally:
            ACTIVE.reset(token)
            report.emit(True)

    def forward(executor, *args, **kwargs):
        record("started", True)
        result = executor(*args, **kwargs)
        report = ACTIVE.get()
        if report is not None:
            report.emit(report.arenas is None)
        return result

    for kind, wrapper in ((WrappersMP.OUTER_SAMPLE, outer), (WrappersMP.APPLY_MODEL, forward)):
        patcher.remove_wrappers_with_key(kind, KEY)
        patcher.add_wrapper_with_key(kind, KEY, wrapper)
    return patcher
