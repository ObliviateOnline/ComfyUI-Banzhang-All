"""Plato's Key 投影矩阵目录注册与加载。"""

import json
import os

from safetensors import safe_open as _safe_open
from safetensors.torch import load_file as _load_safetensors

import folder_paths

FOLDER = "clip_projections"
PLACEHOLDER = "（还没放矩阵文件，请放到 models/clip_projections/）"

_PLATOS_CACHE = {}


def register_folder():
    """把 clip_projections 注册成 ComfyUI 的模型目录。"""
    path = os.path.join(folder_paths.models_dir, FOLDER)
    try:
        os.makedirs(path, exist_ok=True)
    except OSError:
        pass
    existing = folder_paths.folder_names_and_paths.get(FOLDER)
    if existing is None:
        folder_paths.folder_names_and_paths[FOLDER] = ([path], {".safetensors"})
    elif path not in existing[0]:
        existing[0].append(path)


def list_projections():
    """返回磁盘上存在的 Plato's Key 文件（.safetensors）；为空时给出提示。"""
    try:
        found = list(folder_paths.get_filename_list(FOLDER))
    except Exception:
        found = []
    found = [f for f in found if f.lower().endswith(".safetensors")]
    return found or [PLACEHOLDER]


def load_platos_key(name):
    """读 Plato's Key: R / scale / donor_mean / target_mean + metadata。

    复数层 key 的 donor_layers 是 JSON 字符串（如 '[-2, -10, -18, -26]'）。
    d_donor 此时是拼接后的宽度（如 4×2560=10240），据此挑层。
    """
    if name == PLACEHOLDER:
        raise FileNotFoundError(
            "还没有 Plato's Key 矩阵文件。请把 .safetensors 放进 "
            "ComfyUI/models/clip_projections/ 后刷新。")

    path = folder_paths.get_full_path(FOLDER, name)
    if path is None or not os.path.isfile(path):
        raise FileNotFoundError("找不到 Plato key 文件：%s" % name)

    key = (path, os.path.getmtime(path))
    hit = _PLATOS_CACHE.get(key)
    if hit is not None:
        return hit

    data = _load_safetensors(path)
    with _safe_open(path, framework="pt") as f:
        meta = dict(f.metadata() or {})

    required = ("R", "scale", "donor_mean", "target_mean")
    missing = [k for k in required if k not in data]
    if missing:
        raise KeyError("这个文件不是 Plato's Key 格式，缺张量：%s" % ", ".join(missing))

    d_donor = int(meta.get("d_donor", data["R"].shape[0]))
    layers = meta.get("donor_layers")
    if layers:
        try:
            layers = json.loads(layers)
        except (TypeError, ValueError):
            layers = None

    out = {
        "R": data["R"].float(),
        "scale": data["scale"].float().reshape(1)[0].item(),
        "donor_mean": data["donor_mean"].float(),
        "target_mean": data["target_mean"].float(),
        "d_in": d_donor,
        "d_out": int(meta.get("d_target", data["R"].shape[1])),
        "tap": int(meta.get("donor_layer") or meta.get("tap_layer") or -1),
        "layers": layers,
        "metadata": meta,
    }
    _PLATOS_CACHE.clear()
    _PLATOS_CACHE[key] = out
    return out
