# -*- coding: utf-8 -*-
"""
班长全家桶内置热重载引擎 (Banzhang HotReload)
================================================================================
参考/改编自 GPL-3.0 协议的 ComfyUI-LG_HotReload (基于 ComfyUI-HotReloadHack)，
内置进 ComfyUI-Banzhang-All，使安装了班长全家桶的 ComfyUI 开箱即具备热重载能力。

相比原版的关键改进：
1. 修复同路径多 HTTP Method 路由覆盖 Bug：同步 aiohttp router 时严格比对
   route_obj.method == route.method，彻底杜绝 GET/POST/DELETE 互相通吃。
2. 独立命名空间（/banzhang/hotreload/* 与 banzhang_hotreload_update），严格遵守
   「一路径一 method」，与 ComfyUI-LG_HotReload 共存不冲突；若检测到原版已安装
   或已加载，自动让位后台文件监控，避免双引擎重复重载。
3. 优先使用系统原生 watchdog Observer，失败自动回退 PollingObserver；未安装
   watchdog 时优雅降级；开关关闭时真正停止监听线程，零后台开销。
4. 完整兼容 V1 与 V3 (comfy_entrypoint) 节点，支持编辑器原子保存 (on_moved)，
   防抖 + 排队补刷不丢改动，并防护路径穿越与自重载分裂。
================================================================================
"""

import asyncio
import atexit
import json
import os
import sys
import threading
import time
import traceback
from collections import defaultdict

from aiohttp import web
import folder_paths
import nodes
from comfy_execution import caching
from nodes import load_custom_node
from server import PromptServer

try:
    from watchdog.events import FileSystemEventHandler
    try:
        from watchdog.observers import Observer as _NativeObserver
    except Exception:
        _NativeObserver = None
    from watchdog.observers.polling import PollingObserver as _PollingObserver
    _WATCHDOG_AVAILABLE = True
except Exception:
    FileSystemEventHandler = object
    _NativeObserver = None
    _PollingObserver = None
    _WATCHDOG_AVAILABLE = False

# 包根目录与配置文件路径
_PKG_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SELF_MODULE_NAME = os.path.basename(_PKG_DIR)
CONFIG_PATH = os.path.join(_PKG_DIR, "hotreload_config.json")
CUSTOM_NODE_ROOT = folder_paths.folder_names_and_paths["custom_nodes"][0]

DEFAULT_EXCLUDE_MODULES = [
    "ComfyUI-LG_HotReload",
    "ComfyUI-Manager",
    _SELF_MODULE_NAME,
]

RELOADED_CLASS_TYPES = {}
_CACHE_PATCHED = False
_SERVICE_INSTANCE = None
_SERVICE_LOCK = threading.Lock()
_ROUTES_REGISTERED = False


def _load_config():
    """读取本地热重载配置（enabled + exclude_modules）。"""
    default_cfg = {
        "enabled": True,
        "exclude_modules": list(DEFAULT_EXCLUDE_MODULES),
    }
    if not os.path.isfile(CONFIG_PATH):
        return default_cfg
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        enabled = bool(data.get("enabled", True))
        excludes = data.get("exclude_modules", DEFAULT_EXCLUDE_MODULES)
        if not isinstance(excludes, list):
            excludes = list(DEFAULT_EXCLUDE_MODULES)
        return {
            "enabled": enabled,
            "exclude_modules": [str(x) for x in excludes if x],
        }
    except Exception as e:
        print(f"⚠️ [班长热重载] 读取配置失败，使用默认配置: {e}")
        return default_cfg


def _save_config(enabled, exclude_modules):
    """持久化热重载配置。"""
    payload = {
        "enabled": bool(enabled),
        "exclude_modules": sorted(set(str(x) for x in exclude_modules if x)),
    }
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=4)
    except Exception as e:
        print(f"⚠️ [班长热重载] 保存配置失败: {e}")


_CONFIG = _load_config()
HOTRELOAD_ENABLED = _CONFIG["enabled"]
EXCLUDE_MODULES = set(_CONFIG["exclude_modules"])

# 环境变量覆盖
if os.getenv("BANZHANG_HOTRELOAD_DISABLE", "").strip() in ("1", "true", "TRUE", "yes"):
    HOTRELOAD_ENABLED = False

_env_exclude = os.getenv("HOTRELOAD_EXCLUDE", None)
if _env_exclude is not None:
    EXCLUDE_MODULES.update(x.strip() for x in _env_exclude.split(",") if x.strip())

HOTRELOAD_OBSERVE_ONLY = set(
    x.strip() for x in os.getenv("HOTRELOAD_OBSERVE_ONLY", "").split(",") if x.strip()
)
HOTRELOAD_EXTENSIONS = set(
    x.strip() for x in os.getenv("HOTRELOAD_EXTENSIONS", ".py").split(",") if x.strip()
)
try:
    DEBOUNCE_TIME = float(os.getenv("HOTRELOAD_DEBOUNCE_TIME", "1.0"))
except ValueError:
    DEBOUNCE_TIME = 1.0


def _is_lg_hotreload_active():
    """检测原版 ComfyUI-LG_HotReload 是否已加载或已安装（规避字母序加载竞态）。"""
    for mod_name in list(sys.modules.keys()):
        if "ComfyUI-LG_HotReload" in mod_name:
            return True
    try:
        lg_init = os.path.join(CUSTOM_NODE_ROOT[0], "ComfyUI-LG_HotReload", "__init__.py")
        if os.path.isfile(lg_init):
            return True
    except Exception:
        pass
    return False


def _is_valid_module_name(module_name):
    """严格校验插件目录名，防止路径穿越。"""
    if not module_name or module_name in (".", ".."):
        return False
    if "/" in module_name or "\\" in module_name or os.sep in module_name:
        return False
    if os.altsep and os.altsep in module_name:
        return False
    root_real = os.path.realpath(CUSTOM_NODE_ROOT[0])
    target_real = os.path.realpath(os.path.join(root_real, module_name))
    return _is_path_under(target_real, root_real) and target_real != root_real


def _is_path_under(file_path, dir_path):
    """严格判断 file_path 是否位于 dir_path 目录之下（避免 Foo 与 Foo-Bar 前缀误匹配）。"""
    try:
        norm_file = os.path.normcase(os.path.abspath(file_path))
        norm_dir = os.path.normcase(os.path.abspath(dir_path))
        prefix = norm_dir.rstrip(os.sep) + os.sep
        return norm_file == norm_dir or norm_file.startswith(prefix)
    except Exception:
        return False


def _is_module_match(handler_module, module_name, sys_module_name=None):
    """严格检查 handler.__module__ 是否归属于目标插件目录（绝不误伤核心模块）。"""
    if not handler_module or not isinstance(handler_module, str):
        return False
    if handler_module == module_name or handler_module.startswith(f"{module_name}."):
        return True
    full_name = f"custom_nodes.{module_name}"
    if handler_module == full_name or handler_module.startswith(f"{full_name}."):
        return True
    if sys_module_name:
        if handler_module == sys_module_name or handler_module.startswith(f"{sys_module_name}."):
            return True
    return False


def _is_hidden_file_windows(file_path):
    try:
        import ctypes
        attribute = ctypes.windll.kernel32.GetFileAttributesW(file_path)
        if attribute == -1:
            return False
        return (attribute & 0x2) != 0
    except Exception:
        return False


def _is_hidden_rel_path(root_dir, rel_path):
    """仅检查相对路径内部各层是否为隐藏文件/目录或 __pycache__（不向上爬盘符根）。"""
    parts = [p for p in rel_path.split(os.sep) if p and p != "."]
    if not parts:
        return True
    for part in parts:
        if part.startswith(".") or part == "__pycache__":
            return True
    if sys.platform.startswith("win"):
        cur = root_dir
        for part in parts:
            cur = os.path.join(cur, part)
            if _is_hidden_file_windows(cur):
                return True
    return False


def _dfs_contains(item_list, searches):
    for item in item_list:
        if isinstance(item, (frozenset, tuple)) and _dfs_contains(item, searches):
            return True
        if item in searches:
            return True
    return False


def _collect_registered_nodes(module_name):
    """按 RELATIVE_PYTHON_MODULE 收集某插件已注册的全部节点（同时兼容 V1 与 V3 节点）。"""
    full_module_name = f"custom_nodes.{module_name}"
    matched = set()
    for key, node_cls in list(nodes.NODE_CLASS_MAPPINGS.items()):
        rel_mod = getattr(node_cls, "RELATIVE_PYTHON_MODULE", None)
        if rel_mod == full_module_name:
            matched.add(key)
    return matched


class BanzhangHotReloader(FileSystemEventHandler):
    """带防抖与排队补刷的热重载核心处理器。"""

    def __init__(self, delay=1.0):
        super().__init__()
        self.__delay = delay
        self.__last_modified = defaultdict(float)
        self.__reload_timers = {}
        self.__lock = threading.Lock()
        self.__reloading = set()
        self.__pending = {}

    def reload_module(self, module_name, trigger_file="", action="modified", force=False):
        """执行单个插件模块的完整热重载，并通知前端刷新节点定义。"""
        if not _is_valid_module_name(module_name):
            return {"ok": False, "error": f"非法的模块名: {module_name}"}

        if module_name == _SELF_MODULE_NAME:
            msg = f"不支持整包热重载热重载引擎自身 ({_SELF_MODULE_NAME})，请重启 ComfyUI"
            print(f"ℹ️ [班长热重载] {msg}")
            return {"ok": False, "error": msg}

        with self.__lock:
            if module_name in self.__reloading:
                self.__pending[module_name] = (trigger_file, action)
                return {"ok": False, "skipped": True, "reason": "queued_pending"}
            self.__reloading.add(module_name)

        try:
            return self._do_reload_module(module_name, trigger_file=trigger_file, action=action)
        finally:
            pending_info = None
            with self.__lock:
                self.__reloading.discard(module_name)
                pending_info = self.__pending.pop(module_name, None)
            if pending_info is not None:
                p_file, p_action = pending_info
                self._schedule_reload(module_name, p_file, p_action)

    def _do_reload_module(self, module_name, trigger_file="", action="modified"):
        module_path = os.path.join(CUSTOM_NODE_ROOT[0], module_name)
        if not os.path.exists(module_path):
            return {"ok": False, "error": f"模块路径不存在: {module_name}"}

        print(f"\n🔄 [班长热重载] 开始重载模块: {module_name}")
        sys_module_name = module_path.replace(".", "_x_")
        full_module_name = f"custom_nodes.{module_name}"

        # 记录重载前的节点集合（同时兼容 V1 与 V3 节点）
        old_nodes = _collect_registered_nodes(module_name)
        old_module = sys.modules.get(module_name) or sys.modules.get(full_module_name)
        if old_module and hasattr(old_module, "NODE_CLASS_MAPPINGS") and old_module.NODE_CLASS_MAPPINGS:
            old_nodes.update(old_module.NODE_CLASS_MAPPINGS.keys())

        try:
            # 1. 清理 PromptServer.instance.routes 中该模块的旧路由
            routes_to_keep = []
            removed_count = 0
            for route in PromptServer.instance.routes:
                should_remove = False
                if hasattr(route, "handler") and hasattr(route.handler, "__module__"):
                    if _is_module_match(route.handler.__module__, module_name, sys_module_name):
                        should_remove = True
                        removed_count += 1
                if not should_remove:
                    routes_to_keep.append(route)

            if removed_count > 0:
                try:
                    PromptServer.instance.routes._items.clear()
                    PromptServer.instance.routes._items.extend(routes_to_keep)
                except Exception as e:
                    print(f"⚠️ [班长热重载] 清理旧路由失败: {e}")

            # 2. 卸载 sys.modules 中该插件目录下的所有模块（严格目录边界）
            modules_to_remove = []
            for name, mod in list(sys.modules.items()):
                mod_file = getattr(mod, "__file__", None)
                if mod_file and _is_path_under(mod_file, module_path):
                    modules_to_remove.append(name)
            for name in modules_to_remove:
                sys.modules.pop(name, None)

            # 3. 调用 ComfyUI 原生 load_custom_node 重新加载（兼容 V1 与 V3）
            routes_before = len(PromptServer.instance.routes)
            success = asyncio.run(load_custom_node(module_path))
            routes_after = len(PromptServer.instance.routes)

            if not success:
                print(f"❌ [班长热重载] 加载模块失败: {module_name}")
                return {"ok": False, "error": f"load_custom_node 返回失败: {module_name}"}

            # 4. 同步新路由到 aiohttp router（修复原版 Bug：严格比对 HTTP Method）
            new_routes_count = routes_after - routes_before
            if new_routes_count > 0 and getattr(PromptServer.instance, "app", None):
                new_routes = list(PromptServer.instance.routes)[-new_routes_count:]
                router = PromptServer.instance.app.router
                for route in new_routes:
                    r_method = getattr(route, "method", None)
                    r_path = getattr(route, "path", None)
                    r_handler = getattr(route, "handler", None)
                    if not (r_method and r_path and r_handler):
                        continue
                    r_mod = getattr(r_handler, "__module__", None)
                    if not _is_module_match(r_mod, module_name, sys_module_name):
                        continue
                    r_method_upper = str(r_method).upper()
                    replaced = False

                    for resource in list(router._resources):
                        res_path = getattr(resource, "_path", None) or getattr(resource, "canonical", None)
                        if not res_path:
                            continue
                        if res_path == r_path or res_path == f"/api{r_path}":
                            for route_obj in resource:
                                obj_method = str(getattr(route_obj, "method", "")).upper()
                                if obj_method != r_method_upper:
                                    continue
                                obj_handler = getattr(route_obj, "handler", None)
                                obj_mod = getattr(obj_handler, "__module__", None)
                                if _is_module_match(obj_mod, module_name, sys_module_name):
                                    if hasattr(route_obj, "_handler"):
                                        route_obj._handler = r_handler
                                        replaced = True
                    if not replaced:
                        print(
                            f"ℹ️ [班长热重载] 检测到新增路由 {r_method_upper} {r_path}，"
                            "aiohttp 运行中无法动态挂载新路径，需重启 ComfyUI 生效。"
                        )

            # 5. 收集重载后的全部节点（同时覆盖 V1 与 V3 节点）
            new_nodes = _collect_registered_nodes(module_name)
            loaded_module = sys.modules.get(sys_module_name)
            if loaded_module is not None:
                sys.modules[full_module_name] = loaded_module
                sys.modules[module_name] = loaded_module
                if hasattr(loaded_module, "NODE_CLASS_MAPPINGS") and loaded_module.NODE_CLASS_MAPPINGS:
                    for key, node_cls in loaded_module.NODE_CLASS_MAPPINGS.items():
                        nodes.NODE_CLASS_MAPPINGS[key] = node_cls
                        node_cls.RELATIVE_PYTHON_MODULE = full_module_name
                        new_nodes.add(key)
                if hasattr(loaded_module, "NODE_DISPLAY_NAME_MAPPINGS") and loaded_module.NODE_DISPLAY_NAME_MAPPINGS:
                    nodes.NODE_DISPLAY_NAME_MAPPINGS.update(loaded_module.NODE_DISPLAY_NAME_MAPPINGS)

            for key in new_nodes:
                RELOADED_CLASS_TYPES[key] = 3

            # 移除已删除的旧节点映射
            removed_nodes = old_nodes - new_nodes
            for removed_key in removed_nodes:
                nodes.NODE_CLASS_MAPPINGS.pop(removed_key, None)
                nodes.NODE_DISPLAY_NAME_MAPPINGS.pop(removed_key, None)

            added_nodes = new_nodes - old_nodes
            updated_nodes = new_nodes & old_nodes

            # 6. 通过 WebSocket 通知前端无刷新更新节点定义
            payload = {
                "module": module_name,
                "action": action,
                "file": trigger_file,
                "timestamp": time.time(),
                "changes": {
                    "added": sorted(added_nodes),
                    "removed": sorted(removed_nodes),
                    "updated": sorted(updated_nodes),
                },
            }
            if hasattr(PromptServer.instance, "send_sync"):
                PromptServer.instance.send_sync("banzhang_hotreload_update", payload)

            print(
                f"✅ [班长热重载] 模块重载成功: {module_name} "
                f"(新增 {len(added_nodes)} / 更新 {len(updated_nodes)} / 移除 {len(removed_nodes)})"
            )
            return {"ok": True, "changes": payload["changes"]}
        except Exception as e:
            print(f"❌ [班长热重载] 重载模块 {module_name} 异常: {e}")
            traceback.print_exc()
            return {"ok": False, "error": str(e)}

    def _handle_file_event(self, file_path, action="modified"):
        if not HOTRELOAD_ENABLED:
            return
        # 1. 最廉价的扩展名过滤优先
        if not any(ext == "*" for ext in HOTRELOAD_EXTENSIONS):
            if not any(file_path.endswith(ext) for ext in HOTRELOAD_EXTENSIONS):
                return
        # 2. 提取顶层插件目录名并先做排除/白名单短路
        root = CUSTOM_NODE_ROOT[0]
        try:
            rel_path = os.path.relpath(file_path, root)
        except ValueError:
            return
        if rel_path.startswith(".."):
            return
        root_dir = rel_path.split(os.sep)[0]
        if not root_dir or root_dir.startswith(".") or root_dir == _SELF_MODULE_NAME:
            return
        if HOTRELOAD_OBSERVE_ONLY and root_dir not in HOTRELOAD_OBSERVE_ONLY:
            return
        if root_dir in EXCLUDE_MODULES:
            return
        # 3. 最后才检查相对路径内的隐藏文件/目录
        if _is_hidden_rel_path(root, rel_path):
            return
        self._schedule_reload(root_dir, file_path, action)

    def on_created(self, event):
        if not event.is_directory:
            self._handle_file_event(event.src_path, action="added")

    def on_deleted(self, event):
        if not event.is_directory:
            self._handle_file_event(event.src_path, action="deleted")

    def on_modified(self, event):
        if not event.is_directory:
            self._handle_file_event(event.src_path, action="modified")

    def on_moved(self, event):
        if not event.is_directory and getattr(event, "dest_path", None):
            self._handle_file_event(event.dest_path, action="modified")

    def _schedule_reload(self, module_name, file_path, action):
        now = time.time()
        self.__last_modified[module_name] = now
        with self.__lock:
            old_timer = self.__reload_timers.get(module_name)
            if old_timer:
                old_timer.cancel()
            timer = threading.Timer(
                self.__delay,
                self._check_and_reload,
                args=(module_name, now, file_path, action),
            )
            timer.daemon = True
            self.__reload_timers[module_name] = timer
            timer.start()

    def _check_and_reload(self, module_name, scheduled_time, file_path, action):
        if self.__last_modified.get(module_name) != scheduled_time:
            return
        self.reload_module(module_name, trigger_file=file_path, action=action, force=False)


class BanzhangHotReloadService:
    """文件监听服务封装（优先原生 Observer，失败回退 PollingObserver）。"""

    def __init__(self, delay=1.0):
        self.reloader = BanzhangHotReloader(delay=delay)
        self._observer = None
        self.mode = "stopped"

    def start(self):
        if not _WATCHDOG_AVAILABLE:
            self.mode = "unavailable"
            print("⚠️ [班长热重载] 未安装 watchdog，自动文件监听未启动（仍支持设置面板手动重载）。")
            return False
        if self._observer is not None:
            return True
        observer_cls = _NativeObserver or _PollingObserver
        try:
            obs = observer_cls()
            obs.schedule(self.reloader, CUSTOM_NODE_ROOT[0], recursive=True)
            obs.daemon = True
            obs.start()
            self._observer = obs
            self.mode = "native" if observer_cls is _NativeObserver else "polling"
            return True
        except Exception as e:
            if observer_cls is not _PollingObserver and _PollingObserver is not None:
                try:
                    obs = _PollingObserver()
                    obs.schedule(self.reloader, CUSTOM_NODE_ROOT[0], recursive=True)
                    obs.daemon = True
                    obs.start()
                    self._observer = obs
                    self.mode = "polling"
                    return True
                except Exception as e2:
                    print(f"⚠️ [班长热重载] 启动文件监听失败: {e2}")
            else:
                print(f"⚠️ [班长热重载] 启动文件监听失败: {e}")
            self.mode = "error"
            return False

    def stop(self):
        if self._observer is not None:
            try:
                self._observer.stop()
                self._observer.join(timeout=2.0)
            except Exception:
                pass
            self._observer = None
        self.mode = "stopped"


def _patch_execution_cache():
    """Hook HierarchicalCache.set_prompt，确保已重载节点的执行缓存失效。"""
    global _CACHE_PATCHED
    if _CACHE_PATCHED:
        return
    try:
        original_set_prompt = caching.HierarchicalCache.set_prompt

        def patched_set_prompt(self, dynprompt, node_ids, is_changed_cache):
            if RELOADED_CLASS_TYPES and hasattr(self, "cache_key_set"):
                found_keys = []
                for key, item_list in list(self.cache_key_set.keys.items()):
                    if _dfs_contains(item_list, RELOADED_CLASS_TYPES):
                        found_keys.append(key)
                if found_keys:
                    for cls_key in list(RELOADED_CLASS_TYPES.keys()):
                        RELOADED_CLASS_TYPES[cls_key] -= 1
                        if RELOADED_CLASS_TYPES[cls_key] <= 0:
                            RELOADED_CLASS_TYPES.pop(cls_key, None)
                    for key in found_keys:
                        cache_key = self.cache_key_set.get_data_key(key)
                        if cache_key and cache_key in self.cache:
                            self.cache.pop(cache_key, None)
                            self.cache_key_set.keys.pop(key, None)
                            self.cache_key_set.subcache_keys.pop(key, None)
            return original_set_prompt(self, dynprompt, node_ids, is_changed_cache)

        caching.HierarchicalCache.set_prompt = patched_set_prompt
        _CACHE_PATCHED = True
    except Exception as e:
        print(f"⚠️ [班长热重载] 缓存失效 Hook 注册失败: {e}")


def _register_routes():
    """注册热重载配置与手动重载 API（严格遵守一路径一 method）。"""
    global _ROUTES_REGISTERED
    if _ROUTES_REGISTERED:
        return
    _ROUTES_REGISTERED = True

    routes = PromptServer.instance.routes

    @routes.get("/banzhang/hotreload/config")
    async def bz_hotreload_get_config(request):
        return web.json_response({
            "enabled": HOTRELOAD_ENABLED,
            "exclude_modules": sorted(EXCLUDE_MODULES),
            "watchdog_available": _WATCHDOG_AVAILABLE,
            "lg_hotreload_active": _is_lg_hotreload_active(),
            "observer_mode": _SERVICE_INSTANCE.mode if _SERVICE_INSTANCE else "stopped",
        })

    @routes.post("/banzhang/hotreload/config_set")
    async def bz_hotreload_set_config(request):
        global HOTRELOAD_ENABLED, EXCLUDE_MODULES
        try:
            data = await request.json()
            if "enabled" in data:
                HOTRELOAD_ENABLED = bool(data["enabled"])
                if _SERVICE_INSTANCE is not None:
                    if HOTRELOAD_ENABLED and not _is_lg_hotreload_active():
                        _SERVICE_INSTANCE.start()
                    else:
                        _SERVICE_INSTANCE.stop()
            if "exclude_modules" in data and isinstance(data["exclude_modules"], list):
                EXCLUDE_MODULES = set(str(x).strip() for x in data["exclude_modules"] if str(x).strip())
            _save_config(HOTRELOAD_ENABLED, EXCLUDE_MODULES)
            return web.json_response({
                "status": "success",
                "enabled": HOTRELOAD_ENABLED,
                "exclude_modules": sorted(EXCLUDE_MODULES),
                "observer_mode": _SERVICE_INSTANCE.mode if _SERVICE_INSTANCE else "stopped",
            })
        except Exception as e:
            return web.json_response({"status": "error", "message": str(e)}, status=500)

    @routes.get("/banzhang/hotreload/modules")
    async def bz_hotreload_get_modules(request):
        try:
            mods = []
            root = CUSTOM_NODE_ROOT[0]
            for item in sorted(os.listdir(root)):
                item_path = os.path.join(root, item)
                if os.path.isdir(item_path) and not item.startswith("."):
                    if os.path.exists(os.path.join(item_path, "__init__.py")):
                        mods.append(item)
            return web.json_response({"modules": mods})
        except Exception as e:
            return web.json_response({"status": "error", "message": str(e)}, status=500)

    @routes.post("/banzhang/hotreload/reload_now")
    async def bz_hotreload_reload_now(request):
        try:
            data = await request.json()
            module_name = str(data.get("module", "")).strip()
            if not module_name:
                return web.json_response({"status": "error", "message": "缺少 module 参数"}, status=400)
            if not _is_valid_module_name(module_name):
                return web.json_response({"status": "error", "message": f"非法的模块名: {module_name}"}, status=400)
            if _SERVICE_INSTANCE is None:
                return web.json_response({"status": "error", "message": "热重载服务未初始化"}, status=500)
            result = await asyncio.to_thread(
                _SERVICE_INSTANCE.reloader.reload_module,
                module_name,
                "",
                "manual",
                True,
            )
            return web.json_response({"status": "success" if result.get("ok") else "error", **result})
        except Exception as e:
            return web.json_response({"status": "error", "message": str(e)}, status=500)


def setup():
    """初始化并启动班长内置热重载服务。"""
    global _SERVICE_INSTANCE
    with _SERVICE_LOCK:
        _register_routes()
        _patch_execution_cache()

        if _SERVICE_INSTANCE is None:
            _SERVICE_INSTANCE = BanzhangHotReloadService(delay=DEBOUNCE_TIME)
            atexit.register(_SERVICE_INSTANCE.stop)

        if _is_lg_hotreload_active():
            print("ℹ️ [班长热重载] 检测到已安装 ComfyUI-LG_HotReload，自动监听已让位（仍可在设置中手动重载）。")
            return

        if not HOTRELOAD_ENABLED:
            print("ℹ️ [班长热重载] 内置热重载引擎当前已暂停（未启动后台监听，可在设置中随时开启）。")
            return

        if _SERVICE_INSTANCE.start():
            print(
                f"🔄 [班长热重载] 内置热重载引擎已开启 "
                f"(模式: {_SERVICE_INSTANCE.mode}，排除 {len(EXCLUDE_MODULES)} 个模块)"
            )
