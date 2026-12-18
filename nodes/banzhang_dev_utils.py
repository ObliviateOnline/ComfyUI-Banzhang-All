# -*- coding: utf-8 -*-
"""
👨‍🏫 班长开发工具节点 (Banzhang Dev Utils)
整合自 ComfyUI-Dev-Utils
功能: 执行时间统计
"""

from __future__ import annotations
import os
import time
import logging
import inspect

import torch

# pyright: reportMissingImports=false
import execution
import server

# ==============================================================================
# 日志配置
# ==============================================================================
logger = logging.getLogger("Banzhang-DevUtils")


# ==============================================================================
# 1. 执行时间节点
# ==============================================================================

class ExecutionTime:
    """执行时间统计节点 - 虚拟节点，用于显示各节点执行耗时和显存使用"""

    CATEGORY = "👨‍🏫班长/工具与标注"
    DESCRIPTION = (
        "统计每个节点的执行耗时、累计耗时与显存占用。拖入画布即可，无需连线。"
        "表格可切换到「仅视频合并阶段」，按视频合并节点的自定义名称查看每个阶段耗时。"
    )

    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {}}

    RETURN_TYPES = ()
    RETURN_NAMES = ()
    FUNCTION = "process"

    def process(self):
        return ()


# ==============================================================================
# 执行时间剖析器 (Execution Profiler)
# ==============================================================================

# 是否启用「显存峰值」统计。开启后每个节点开始执行时会调用
# torch.cuda.reset_max_memory_allocated()——这是 CUDA 全局状态，会连带清掉
# ComfyUI 自身及其他插件记录的峰值。关掉则显存列恒为 0。
VRAM_PEAK_ENABLED = True


class ExecutionProfiler:
    """管理执行时间和VRAM统计的单例类

    账本按 prompt_id 隔离：多个标签页/多个客户端交替排队时互不串账。
    """

    MAX_SESSIONS = 8  # 最多保留的会话数，防止长期运行内存持续增长

    def __init__(self, sessions, order):
        self.sessions = sessions
        self._order = order

    def reset(self, prompt_id):
        # 必须先移除同名残留再追加：避免重复 prompt_id 留在队头时在淘汰阶段误删刚建的当前会话。
        self._order[:] = [pid for pid in self._order if pid != prompt_id]
        session = {
            "total_start": time.perf_counter(),
            "carry_offset": 0.0,
            "nodes_start": {},
            "nodes_vram": {},
        }
        self.sessions[prompt_id] = session
        self._order.append(prompt_id)
        while len(self._order) > self.MAX_SESSIONS:
            old = self._order.pop(0)
            if old != prompt_id:
                self.sessions.pop(old, None)
        return session

    def ensure_started(self, prompt_id):
        """幂等建账：同一 prompt_id 已在计时时保留原起点，不重复重置。"""
        session = self.sessions.get(prompt_id)
        if session is not None and session.get("total_start", 0) > 0:
            return session
        return self.reset(prompt_id)

    def _session(self, prompt_id):
        """取会话；不存在时补建一个（兼容未捕获到 execution_start 的情况）"""
        session = self.sessions.get(prompt_id)
        if session is None:
            session = self.reset(prompt_id)
        return session

    def start_node(self, prompt_id, node_id):
        session = self._session(prompt_id)
        session["nodes_start"][node_id] = time.perf_counter()
        if VRAM_PEAK_ENABLED and torch.cuda.is_available():
            try:
                torch.cuda.reset_max_memory_allocated()
                session["nodes_vram"][node_id] = torch.cuda.memory_allocated()
            except Exception:
                pass

    def pop_node_start(self, prompt_id, node_id):
        return self._session(prompt_id)["nodes_start"].pop(node_id, None)

    def get_peak_vram_diff(self, prompt_id, node_id):
        if not VRAM_PEAK_ENABLED or not torch.cuda.is_available():
            return 0
        start_vram = self._session(prompt_id)["nodes_vram"].pop(node_id, None)
        if start_vram is None:
            return 0
        try:
            vram_used = torch.cuda.max_memory_allocated() - start_vram
        except Exception:
            return 0
        return max(0, vram_used)

    def set_carry_offset(self, prompt_id, seconds):
        """为自动推送整片等续接子图叠加前置主渲染耗时（秒），仅首次写入。"""
        try:
            sec = float(seconds)
        except (TypeError, ValueError):
            return
        if not prompt_id or sec <= 0:
            return
        session = self._session(prompt_id)
        if float(session.get("carry_offset") or 0.0) <= 0:
            session["carry_offset"] = sec

    def total_elapsed(self, prompt_id):
        session = self.sessions.get(prompt_id)
        if not session or session["total_start"] <= 0:
            return 0
        return float(session.get("carry_offset") or 0.0) + (time.perf_counter() - session["total_start"])

    def drop(self, prompt_id):
        self.sessions.pop(prompt_id, None)
        self._order[:] = [pid for pid in self._order if pid != prompt_id]

    def format_time(self, seconds):
        """格式化时间：10秒内保留1位小数，超过则取整；超过1分钟显示为分+秒"""
        if seconds < 10:
            return f"{seconds:.1f}秒"
        seconds = int(seconds)
        if seconds < 60:
            return f"{seconds}秒"
        m, s = divmod(seconds, 60)
        if m >= 60:
            h, m = divmod(m, 60)
            return f"{h}小时{m}分{s}秒"
        return f"{m}分{s}秒"


def format_vram(num_bytes):
    """把字节数格式化成人类可读的单位"""
    if not num_bytes or num_bytes <= 0:
        return "0"
    value = float(num_bytes)
    for unit in ("KB", "MB", "GB"):
        value /= 1024.0
        if value < 1024.0:
            return f"{value:.1f}{unit}"
    return f"{value:.1f}TB"


# 热重载会替换本节点模块。已开始的节点可能由旧钩子结算，
# 所以新旧钩子共用 ComfyUI 服务模块里的计时账本，各自使用当前代码。
profiler = ExecutionProfiler(*vars(server).setdefault("_banzhang_execution_timing", ({}, [])))


def video_elapsed_text(prompt_id):
    """只读本次任务的起点，缺少计时记录时不补建零秒记录。"""
    elapsed = profiler.total_elapsed(prompt_id)
    return profiler.format_time(elapsed) if elapsed > 0 else None


def _handle_execute_completion(class_type, prompt_id, server_obj, unique_id):
    """处理节点执行完成后的数据统计与发送"""
    try:
        start_time = profiler.pop_node_start(prompt_id, unique_id)
        if start_time:
            end_time = time.perf_counter()
            execution_time = end_time - start_time
            cumulative_time = profiler.total_elapsed(prompt_id)
            vram_used = profiler.get_peak_vram_diff(prompt_id, unique_id)
            time_str = profiler.format_time(execution_time)
            cumulative_str = profiler.format_time(cumulative_time)

            if server_obj:
                try:
                    client_id = getattr(server_obj, 'client_id', None)
                    if client_id is not None:
                        server_obj.send_sync(
                            "Banzhang-DevUtils.ExecutionTime.executed",
                            {
                                "node": unique_id,
                                "prompt_id": prompt_id,
                                "class_type": class_type,
                                "execution_time": int(execution_time * 1000),
                                "formatted_time": time_str,
                                "cumulative_time": int(cumulative_time * 1000),
                                "formatted_cumulative_time": cumulative_str,
                                "vram_used": vram_used
                            },
                            client_id
                        )
                except Exception as e:
                    logger.warning(f"发送同步数据出错: {e}")

            vram_str = f" - 显存 {format_vram(vram_used)}" if vram_used else ""
            print(f"#{unique_id} [{class_type}]: {time_str} (累计{cumulative_str}){vram_str}")
    except Exception as e:
        logger.error(f"handle_execute_completion 出错: {e}")


# ==============================================================================
# 执行上下文提取 (兼容不同版本ComfyUI)
# ==============================================================================

def _extract_execution_context(args, kwargs):
    """
    智能提取执行上下文，兼容不同版本的ComfyUI execute签名
    返回: server_obj, unique_id, prompt_id, dynprompt
    """
    server_obj = None
    unique_id = None
    prompt_id = kwargs.get('prompt_id', '')
    # 新版 ComfyUI 为位置参数: execute(server, dynprompt, caches, current_item,
    # extra_data, executed, prompt_id, ...)
    if not prompt_id and len(args) > 6 and isinstance(args[6], str):
        prompt_id = args[6]
    dynprompt = None

    # 1. 尝试从 kwargs 获取
    if 'server' in kwargs:
        server_obj = kwargs['server']
    if 'current_item' in kwargs:
        unique_id = kwargs['current_item']
    if 'dynprompt' in kwargs:
        dynprompt = kwargs['dynprompt']

    # 2. 从 args 推断
    if server_obj is None and len(args) > 0:
        if hasattr(args[0], 'client_id') and hasattr(args[0], 'send_sync'):
            server_obj = args[0]

    if unique_id is None and len(args) > 3:
        potential_id = args[3]
        if isinstance(potential_id, (str, int)):
            unique_id = potential_id

    if dynprompt is None and len(args) > 1:
        if hasattr(args[1], 'get_node'):
            dynprompt = args[1]

    return server_obj, unique_id, prompt_id, dynprompt


# ==============================================================================
# 装饰 execute 函数 (添加执行时间统计)
# ==============================================================================

def _unwrap_hook(fn, wrapper_name):
    """剥掉之前热重载残留的同名钩子层，返回最内层原始函数（防反复套娃刷屏）。"""
    seen = set()
    cur = fn
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        orig = getattr(cur, "_bz_dev_utils_orig", None)
        if orig is not None:
            cur = orig
            continue
        if getattr(cur, "__name__", "") == wrapper_name and getattr(cur, "__closure__", None):
            next_fn = None
            for cell in cur.__closure__:
                try:
                    val = cell.cell_contents
                except ValueError:
                    continue
                if callable(val) and val is not cur and (
                    getattr(val, "__name__", "") in (wrapper_name, "execute", "send_sync")
                    or hasattr(val, "_bz_dev_utils_orig")
                ):
                    next_fn = val
                    break
            if next_fn is not None:
                cur = next_fn
                continue
        break
    return cur


# 跨热重载共享的钩子派发槽位：避免外层被其他插件（如 csglide_autocollect）包装后
# 热重载剥不掉旧层，导致同一事件被新旧多层钩子反复触发。
_HOOK_SLOTS = vars(server).setdefault("_banzhang_dev_utils_hook_slots", {})


def _patch_execution_execute():
    """包装 execution.execute 以添加时间统计（热重载只更新派发槽，始终只有一层代理）。"""
    try:
        async def _execute_impl(origin_execute, *args, **kwargs):
            server_obj, unique_id, prompt_id, dynprompt = _extract_execution_context(args, kwargs)
            class_type = None

            if prompt_id:
                extra_data = kwargs.get('extra_data')
                if extra_data is None and len(args) > 4 and isinstance(args[4], dict):
                    extra_data = args[4]
                if isinstance(extra_data, dict):
                    ep = extra_data.get('extra_pnginfo')
                    wf = ep.get('workflow') if isinstance(ep, dict) else None
                    ex = wf.get('extra') if isinstance(wf, dict) else None
                    carry_ms = ex.get('bz_carry_elapsed_ms') if isinstance(ex, dict) else None
                    if carry_ms:
                        try:
                            profiler.set_carry_offset(prompt_id, float(carry_ms) / 1000.0)
                        except (TypeError, ValueError):
                            pass

            if unique_id:
                try:
                    if dynprompt:
                        node_info = dynprompt.get_node(unique_id)
                        if node_info:
                            class_type = node_info.get('class_type')
                except Exception:
                    pass

            if inspect.iscoroutinefunction(origin_execute):
                result = await origin_execute(*args, **kwargs)
            else:
                result = origin_execute(*args, **kwargs)

            if unique_id and class_type and server_obj:
                _handle_execute_completion(class_type, prompt_id, server_obj, unique_id)

            return result

        _HOOK_SLOTS["execute_impl"] = _execute_impl
        if not _HOOK_SLOTS.get("execute_installed"):
            origin_execute = _unwrap_hook(execution.execute, "_banzhang_dev_utils_execute_wrapper")
            _HOOK_SLOTS["execute_orig"] = origin_execute

            async def _banzhang_dev_utils_execute_wrapper(*args, **kwargs):
                return await _HOOK_SLOTS["execute_impl"](_HOOK_SLOTS["execute_orig"], *args, **kwargs)

            _banzhang_dev_utils_execute_wrapper._bz_dev_utils_orig = origin_execute
            execution.execute = _banzhang_dev_utils_execute_wrapper
            _HOOK_SLOTS["execute_installed"] = True
        logger.info("[班长开发工具] 已成功挂载 execution.execute 计时钩子")
    except Exception as e:
        logger.error(f"[班长开发工具] 挂载 execution.execute 失败: {e}")


# ==============================================================================
# 装饰 send_sync 方法 (捕获开始时间和节点事件)
# ==============================================================================

def _patch_send_sync():
    """包装 server.PromptServer.send_sync 以捕获执行事件（热重载只更新派发槽，绝不叠层）。"""
    try:
        def _send_sync_impl(origin_send_sync, self, event, data, sid=None):
            try:
                if event == "execution_start":
                    prompt_id = data.get("prompt_id", "") if isinstance(data, dict) else ""
                    profiler.ensure_started(prompt_id)
                    logger.debug("执行开始，剖析器已就绪")

                elif event == "executing" and data:
                    node_id = None
                    prompt_id = ""
                    if isinstance(data, dict):
                        node_id = data.get("node")
                        prompt_id = data.get("prompt_id", "")
                    elif isinstance(data, (str, int)):
                        node_id = data

                    if node_id is None:
                        # 整个 workflow 执行结束
                        if sid is not None:
                            total_time = profiler.total_elapsed(prompt_id)
                            if total_time > 0:
                                new_data = {}
                                if isinstance(data, dict):
                                    new_data = data.copy()
                                new_data['execution_time'] = int(total_time * 1000)
                                new_data['formatted_time'] = profiler.format_time(total_time)

                                try:
                                    origin_send_sync(
                                        self,
                                        "Banzhang-DevUtils.ExecutionTime.execution_end",
                                        new_data,
                                        sid
                                    )
                                    logger.debug(f"发送执行结束事件: {total_time:.2f}s")
                                except Exception as e:
                                    logger.warning(f"发送执行结束事件出错: {e}")
                        # 无论是否有 sid，整轮结束都必须释放会话，防止队列泄漏
                        profiler.drop(prompt_id)
                    else:
                        # 单个节点开始执行
                        profiler.start_node(prompt_id, node_id)
                        logger.debug(f"开始剖析节点: {node_id}")

                elif event in ("execution_interrupted", "execution_error"):
                    prompt_id = data.get("prompt_id", "") if isinstance(data, dict) else ""
                    profiler.drop(prompt_id)
            except Exception as e:
                logger.warning(f"send_sync 钩子出错: {e}")

            return origin_send_sync(self, event=event, data=data, sid=sid)

        _HOOK_SLOTS["send_sync_impl"] = _send_sync_impl
        if not _HOOK_SLOTS.get("send_sync_installed"):
            origin_send_sync = _unwrap_hook(server.PromptServer.send_sync, "_banzhang_dev_utils_send_sync_wrapper")
            _HOOK_SLOTS["send_sync_orig"] = origin_send_sync

            def _banzhang_dev_utils_send_sync_wrapper(self, event, data, sid=None):
                return _HOOK_SLOTS["send_sync_impl"](_HOOK_SLOTS["send_sync_orig"], self, event, data, sid)

            _banzhang_dev_utils_send_sync_wrapper._bz_dev_utils_orig = origin_send_sync
            server.PromptServer.send_sync = _banzhang_dev_utils_send_sync_wrapper
            _HOOK_SLOTS["send_sync_installed"] = True
        logger.info("[班长开发工具] 已成功挂载 send_sync 事件钩子")
    except Exception as e:
        logger.error(f"[班长开发工具] 挂载 send_sync 失败: {e}")


# ==============================================================================
# 执行钩子挂载
# ==============================================================================

# 全局标志，确保只挂载一次
_EXECUTION_HOOKS_INSTALLED = False


def _patch_unicast_timing():
    """统一在 PromptExecutor.add_message 捕获任务起点，兼容无客户端与外层钩子拦截场景。"""
    executor = getattr(execution, "PromptExecutor", None)
    original = getattr(executor, "add_message", None)
    if not original or "run" not in inspect.signature(original).parameters:
        return

    def _add_message_impl(orig_fn, self, run, event, data, broadcast):
        try:
            if event == "execution_start":
                profiler.ensure_started(run.prompt_id)
            elif run.client_id is None and not broadcast and event in (
                "execution_success", "execution_error", "execution_interrupted"
            ):
                profiler.drop(run.prompt_id)
        except Exception as e:
            logger.warning(f"add_message 计时钩子出错: {e}")
        return orig_fn(self, run, event, data, broadcast)

    _HOOK_SLOTS["add_message_impl"] = _add_message_impl
    if not _HOOK_SLOTS.get("add_message_installed"):
        orig_fn = _unwrap_hook(original, "_bz_history_message")
        _HOOK_SLOTS["add_message_orig"] = orig_fn

        def _bz_history_message(self, run, event, data, broadcast):
            return _HOOK_SLOTS["add_message_impl"](_HOOK_SLOTS["add_message_orig"], self, run, event, data, broadcast)

        _bz_history_message._bz_dev_utils_orig = orig_fn
        executor.add_message = _bz_history_message
        _HOOK_SLOTS["add_message_installed"] = True


def _install_all_hooks():
    """安装所有执行钩子 (只执行一次)"""
    global _EXECUTION_HOOKS_INSTALLED
    if _EXECUTION_HOOKS_INSTALLED:
        return
    _EXECUTION_HOOKS_INSTALLED = True

    try:
        _patch_execution_execute()
        _patch_send_sync()
        _patch_unicast_timing()
        logger.info("[班长开发工具] 所有钩子已安装完成")
    except Exception as e:
        logger.error(f"[班长开发工具] 安装钩子时出错: {e}")


# ==============================================================================
# 节点映射
# ==============================================================================

NODE_CLASS_MAPPINGS = {
    "BZ_ExecutionTime": ExecutionTime,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "BZ_ExecutionTime": "⏱️ 执行时间统计",
}

# 模块导入时自动安装钩子
_install_all_hooks()

__all__ = ["NODE_CLASS_MAPPINGS", "NODE_DISPLAY_NAME_MAPPINGS"]
