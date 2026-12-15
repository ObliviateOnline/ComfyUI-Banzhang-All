# -*- coding: utf-8 -*-
"""H3 注意力加速本机分桶性能档案。

按「显卡型号 + 精度 + 8K 序列分桶 + 动态/静态 + 上游注意力后端」持久化记录
本机实测的完整 / SLA / Spark 层耗时与局部误差，避免每次换提示词、微调帧数或
重启 ComfyUI 都重复做在线试算。损坏或不可写时静默降级为进程内缓存。
"""

import json
import logging
import math
import os
import tempfile
import threading
import time
from collections import OrderedDict

LOG = logging.getLogger("BanzhangSLA")

PROBES = (8, 25, 41)
DENSE = (None, None, None)

# 校准后的分层性价比门槛：
# · 前段（构图/骨架层）：严格局部相对范数差 <= 10%
# · 中后段（纹理细化层）：普通提速（>= 12%）误差 <= 10%；大幅提速（>= 35%）误差放宽至 <= 12.5%
# · 单层及三层合计预计注意力节时 >= 12%（避免收益过小或反慢）
MAX_ERR = 0.10
MAX_ERR_FAST_TAIL = 0.125
FAST_COST_RATIO = 0.65
MAX_COST_RATIO = 0.88
FEEDBACK_RATIO = 0.90

BUCKET_STEP = 8192
MIN_BUCKET = 12288
MAX_ENTRIES = 64
MAX_USES = 24
SCHEMA_VERSION = 2

_LOCK = threading.Lock()
_CACHE = None
_CACHE_PATH = None


def _default_path():
    try:
        import folder_paths
        user_dir = folder_paths.get_user_directory()
        if user_dir and os.path.isdir(user_dir):
            return os.path.join(user_dir, "banzhang_h3_accel_profile.json")
    except Exception:
        pass
    return os.path.join(tempfile.gettempdir(), "banzhang_h3_accel_profile.json")


def rows_bucket(rows):
    """按 8K token 向上/向下归入稳定分桶，避免提示词字数波动导致缓存失效。"""
    n = int(rows)
    if n < MIN_BUCKET:
        return 0
    if n < 16384:
        return MIN_BUCKET
    return (n // BUCKET_STEP) * BUCKET_STEP


def bucket_key(gpu_name, dtype, rows, dynamic, backend="native"):
    gpu = " ".join(str(gpu_name or "unknown").split())
    dt = str(dtype).replace("torch.", "")
    bkt = rows_bucket(rows)
    dyn = "dyn" if dynamic else "sta"
    bk = str(backend or "native")
    return f"{gpu}|{dt}|b{bkt}|{dyn}|{bk}"


def _err_limit(probe_idx, ms, full):
    # 前段（第 8 层）严格保构图；中后段若提速 >= 35% 允许误差平滑放宽至 12.5%。
    if probe_idx != PROBES[0] and ms <= full * FAST_COST_RATIO:
        return MAX_ERR_FAST_TAIL
    return MAX_ERR


def choose(samples):
    """根据三处抽测层（前/中/后）的耗时与局部误差选出最优注意力路由。

    前段（构图/骨架层）在达标候选中优先选误差更低的方案（如 Spark 保构图）；
    中后段（纹理细化层）在达标候选中优先选更快的方案（如 SLA 冲速度）。
    """
    if set(samples) != set(PROBES):
        return DENSE
    result, baseline, cost = [], 0.0, 0.0
    for i in PROBES:
        full, candidates = samples[i]
        if not math.isfinite(full) or full <= 0:
            return DENSE
        valid = [
            (ms, err, kind)
            for kind, (ms, err) in candidates.items()
            if math.isfinite(ms) and math.isfinite(err)
            and 0 < ms <= full * MAX_COST_RATIO
            and 0 <= err <= _err_limit(i, ms, full)
        ]
        if valid:
            # 前段优先保真（误差最小优先），中后段优先提速（耗时最短优先）。
            pick_key = (lambda item: (item[1], item[0])) if i == PROBES[0] else (lambda item: (item[0], item[1]))
            ms, _, kind = min(valid, key=pick_key)
        else:
            ms, kind = full, None
        result.append(kind)
        baseline += full
        cost += ms
    return tuple(result) if cost <= baseline * MAX_COST_RATIO else DENSE


def fastest_sparse(samples):
    """给「速度优先」用：若本机档案有有效实测，优先挑最快的稀疏方案，否则回退 SLA。"""
    if set(samples) != set(PROBES):
        return ("sla",) * 3
    picked = []
    for i in PROBES:
        full, candidates = samples[i]
        valid = [
            (ms, kind)
            for kind, (ms, err) in candidates.items()
            if math.isfinite(ms) and ms > 0 and math.isfinite(err) and err <= 0.25
        ]
        if valid:
            picked.append(min(valid)[1])
        else:
            picked.append("sla")
    return tuple(picked)


def _encode_samples(samples):
    out = {}
    for idx, (full, cands) in samples.items():
        out[str(int(idx))] = [
            round(float(full), 3),
            {str(k): [round(float(v[0]), 3), round(float(v[1]), 5)] for k, v in cands.items()},
        ]
    return out


def _decode_samples(raw):
    if not isinstance(raw, dict):
        return {}
    out = {}
    for k, val in raw.items():
        try:
            idx = int(k)
            full = float(val[0])
            cands = {}
            for name, pair in (val[1] or {}).items():
                cands[str(name)] = (float(pair[0]), float(pair[1]))
            out[idx] = (full, cands)
        except (ValueError, TypeError, IndexError):
            return {}
    return out


def _load(path=None):
    global _CACHE, _CACHE_PATH
    target = path or _default_path()
    if _CACHE is not None and _CACHE_PATH == target:
        return _CACHE
    entries = OrderedDict()
    if os.path.isfile(target):
        try:
            with open(target, "r", encoding="utf-8") as fh:
                doc = json.load(fh)
            if isinstance(doc, dict) and doc.get("version") == SCHEMA_VERSION:
                raw_entries = doc.get("entries") or {}
                if isinstance(raw_entries, dict):
                    for key, item in raw_entries.items():
                        if not isinstance(item, dict):
                            continue
                        samples = _decode_samples(item.get("samples"))
                        if set(samples) == set(PROBES):
                            entries[str(key)] = {
                                "samples": samples,
                                "uses": int(item.get("uses", 0)),
                                "updated": float(item.get("updated", 0.0)),
                            }
        except Exception as exc:
            LOG.warning("[H3 智能自动] 性能档案读取失败，已降级为空档案：%s", exc)
    while len(entries) > MAX_ENTRIES:
        entries.popitem(last=False)
    _CACHE = entries
    _CACHE_PATH = target
    return _CACHE


def _save(entries, path=None):
    target = path or _default_path()
    payload = {
        "version": SCHEMA_VERSION,
        "entries": {
            key: {
                "samples": _encode_samples(item["samples"]),
                "route": list(choose(item["samples"])),
                "uses": int(item.get("uses", 0)),
                "updated": round(float(item.get("updated", 0.0)), 1),
            }
            for key, item in entries.items()
        },
    }
    try:
        parent = os.path.dirname(target)
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp = target + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, target)
    except Exception as exc:
        LOG.warning("[H3 智能自动] 性能档案保存失败（不影响本次出图）：%s", exc)


def lookup(key, path=None):
    """查询有效分桶记录；超过 MAX_USES 次后自动过期重测。返回 (samples_copy, uses)。"""
    with _LOCK:
        entries = _load(path)
        item = entries.get(key)
        if not item:
            return {}, 0
        uses = int(item.get("uses", 0))
        if uses >= MAX_USES:
            return {}, 0
        entries.move_to_end(key)
        return {k: (v[0], dict(v[1])) for k, v in item["samples"].items()}, uses


def record_result(key, samples, observed, uses, path=None):
    """采样正常完成后写入档案；若某分段连续两次实测无优势则自动撤回加速。"""
    if set(samples) != set(PROBES):
        return DENSE
    updated = {k: (v[0], dict(v[1])) for k, v in samples.items()}
    for index, times in (observed or {}).items():
        if index not in updated:
            continue
        full, candidates = updated[index]
        if len(times) >= 2 and min(times[-2:]) > full * FEEDBACK_RATIO:
            updated[index] = (full, {})
    route = choose(updated)
    with _LOCK:
        entries = _load(path)
        entries[key] = {
            "samples": updated,
            "uses": int(uses) + 1,
            "updated": time.time(),
        }
        entries.move_to_end(key)
        while len(entries) > MAX_ENTRIES:
            entries.popitem(last=False)
        _save(entries, path)
    names = {None: "完整计算", "spark": "Spark", "sla": "SLA"}
    LOG.info("[H3 智能自动] 分桶 %s（第 %d 次复用），前中后段：%s",
             key, int(uses) + 1, " / ".join(names[k] for k in route))
    return route


def reset_cache():
    """供测试清理进程内缓存。"""
    global _CACHE, _CACHE_PATH
    with _LOCK:
        _CACHE = None
        _CACHE_PATH = None
