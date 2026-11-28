# -*- coding: utf-8 -*-
"""
🔀 互斥分路器 (BanZhang_RouteSplit)
================================================================================
互斥选路器的反向节点：1 路通用输入（类型 *，可接任意类型），按选中编号
仅从对应的 1 个输出端口直通输出，其余未选中输出返回 ExecutionBlocker(None)，
使未选中的下游分支自动跳过执行。
前端面板与互斥选路器同款：路数 stepper + 数字圆钮选路，双击输出端口标签可改名。
路数 2–8，输出端口按 count 动态增减。
"""


def _upstream_of(prompt, unique_id, key):
    """从 prompt 里读出输入端接的上游节点，供报错点名用"""
    if not isinstance(prompt, dict) or unique_id is None:
        return ""
    me = prompt.get(str(unique_id))
    if not isinstance(me, dict):
        return ""
    link = (me.get("inputs") or {}).get(key)
    if not (isinstance(link, (list, tuple)) and len(link) == 2):
        return ""
    src_id = str(link[0])
    src = prompt.get(src_id) or {}
    return f"上游是「{src.get('class_type') or '未知节点'}」#{src_id}"


class BanZhang_RouteSplit:
    """1 分 N 互斥分路开关：1 路任意类型输入，仅从选中那一路输出，其余路阻断跳过"""

    MAX_ROUTES = 8

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "count": ("INT", {"default": 3, "min": 2, "max": 8}),
                "selected": ("INT", {"default": 1, "min": 1, "max": 8}),
            },
            "optional": {
                "input": ("*",),
            },
            # 只用于报错时点名「输入端上游是谁」，不参与运算
            "hidden": {"prompt": "PROMPT", "unique_id": "UNIQUE_ID"},
        }

    FUNCTION = "route"
    CATEGORY = "👨‍🏫班长/工具与标注"

    # "*" = 通用类型，可接 IMAGE / MODEL / CONDITIONING / LATENT / INT / STRING…
    RETURN_TYPES = ("*",) * MAX_ROUTES
    RETURN_NAMES = tuple(f"输出{i}" for i in range(1, MAX_ROUTES + 1))

    def route(self, count=3, selected=1, prompt=None, unique_id=None, **wired):
        # 用「键存在」判断有没有连线，区分「没连线」与「上游产出为 None」
        if "input" not in wired:
            raise ValueError(
                "🔀 互斥分路器：输入端没有连线。请先接上上游输出。"
            )
        val = wired["input"]
        if val is None:
            src = _upstream_of(prompt, unique_id, "input")
            extra = f"{src}，" if src else "上游"
            raise ValueError(
                f"🔀 互斥分路器：输入端已连线，但{extra}这次没有产出。"
                f"检查它是否被静音 / 旁路，或本身执行失败。"
            )

        # 钳制索引：selected 从 1 开始；count 上限；共 MAX_ROUTES 路
        raw = selected - 1
        idx = max(0, min(raw, count - 1, self.MAX_ROUTES - 1))

        from comfy_execution.graph import ExecutionBlocker

        # 选中路直通输入，其余未选中路返回 ExecutionBlocker(None) 静默跳过下游分支
        outputs = [
            val if i == idx else ExecutionBlocker(None)
            for i in range(self.MAX_ROUTES)
        ]
        return tuple(outputs)


# ============================================================
# 节点注册
# ============================================================
NODE_CLASS_MAPPINGS = {
    "BanZhang_RouteSplit": BanZhang_RouteSplit,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "BanZhang_RouteSplit": "🔀 互斥分路器",
}
