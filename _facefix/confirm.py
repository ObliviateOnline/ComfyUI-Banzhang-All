# -*- coding: utf-8 -*-
"""🪞 人脸修复台 · 检测后暂停选脸门控。

在 SAM3 检测完成并推送各人脸预览后，若用户开启了「选脸确认」，
后端在此暂停等待用户在面板上勾选/跳过人脸，点击「继续采样」后
通过 POST /banzhang/facefix/confirm 唤醒并传入最终 disabled_faces。

等待期间每 0.25s 轮询 ComfyUI 的中断标志（processing_interrupted），
用户点击取消队列时立刻退出，绝不卡死线程。
"""

import threading

_LOCK = threading.Lock()
_PENDING = {}
_ROUTE_REGISTERED = False


def ensure_route():
    """注册 POST /banzhang/facefix/confirm（单路径单 method，符合路由闸规矩）。"""
    global _ROUTE_REGISTERED
    if _ROUTE_REGISTERED:
        return
    try:
        from aiohttp import web
        from server import PromptServer
        srv = PromptServer.instance
        if srv is None:
            return

        @srv.routes.post("/banzhang/facefix/confirm")
        async def _facefix_confirm(request):
            try:
                data = await request.json()
            except Exception:
                return web.json_response({"ok": False, "error": "invalid json"}, status=400)
            node_id = str(data.get("node_id") or "")
            disabled = data.get("disabled_faces")
            if not isinstance(disabled, list):
                disabled = []
            disabled_clean = [int(x) for x in disabled if isinstance(x, (int, float))]
            with _LOCK:
                entry = _PENDING.get(node_id)
                if entry is not None:
                    entry["disabled_faces"] = disabled_clean
                    entry["event"].set()
                    return web.json_response({"ok": True, "woken": True})
            return web.json_response({"ok": True, "woken": False})

        _ROUTE_REGISTERED = True
    except Exception:
        pass


def wait_for_confirm(node_id, initial_disabled=None):
    """阻塞等待用户在前端点击「继续采样」，返回最新的 disabled_faces 列表。"""
    if not node_id:
        return list(initial_disabled or [])
    ensure_route()
    key = str(node_id)
    ev = threading.Event()
    entry = {
        "event": ev,
        "disabled_faces": list(initial_disabled or []),
    }
    with _LOCK:
        old = _PENDING.get(key)
        if old is not None:
            old["event"].set()
        _PENDING[key] = entry

    try:
        import comfy.model_management as mg
        while not ev.wait(0.25):
            if mg.processing_interrupted():
                mg.throw_exception_if_processing_interrupted()
        return list(entry["disabled_faces"])
    finally:
        with _LOCK:
            if _PENDING.get(key) is entry:
                _PENDING.pop(key, None)
