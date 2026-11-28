"""Plato's Key 文本编码器投影：把原生 CLIP 的隐藏态投进 MiniMax H3 的 5120 维空间。

原理：按闭式 Ridge / Procrustes 的 R、scale 与均值，把 Qwen3.5 / Qwen3.8 / Gemma 4
等轻量编码器的隐藏态直接映射到 H3 32B 空间。不插手分词，token 格式与特殊符号
由 ComfyUI 原生 CLIP 负责。
"""

from contextlib import contextmanager

import torch


def apply_platos_key(x, key, strength=1.0):
    """把 [..., d_donor] 投到 [..., d_target]。强度 1.0 是精确校准映射。"""
    if x.shape[-1] != key["d_in"]:
        raise ValueError(
            "编码器/Plato key 维度对不上：编码器出 %d 维，key 要 %d 维。"
            "请换与编码器同族的 key。" % (x.shape[-1], key["d_in"]))
    orig_dtype = x.dtype
    dev = x.device
    work = x.float()
    donor_mean = key["donor_mean"].to(device=dev, dtype=torch.float32)
    R = key["R"].to(device=dev, dtype=torch.float32)
    target_mean = key["target_mean"].to(device=dev, dtype=torch.float32)
    projected = ((work - donor_mean) @ R) * key["scale"]
    if key["d_in"] == key["d_out"]:
        mapped = projected + target_mean
        if strength != 1.0:
            out = work * (1.0 - strength) + mapped * strength
        else:
            out = mapped
    else:
        out = target_mean + projected * strength
    return out.to(dtype=orig_dtype)


def _find_inner_clip_models(csm):
    """找出 cond_stage_model 里管着 layer/options_default 的内层对象。"""
    if csm is None:
        return []
    if hasattr(csm, "layer_norm_hidden_state") or hasattr(csm, "options_default"):
        return [csm]
    found, seen = [], set()
    if hasattr(csm, "modules"):
        for mod in csm.modules():
            if mod is not csm and id(mod) not in seen:
                if hasattr(mod, "layer_norm_hidden_state") or hasattr(mod, "options_default"):
                    seen.add(id(mod))
                    found.append(mod)
    return found


class PlatosCLIP:
    """包住原生 CLIP，只替换条件输出；tokenize 沿用原生那一套。

    这样 Qwen3.5 / Gemma4 的模板、特殊 token、左侧补位全部由 ComfyUI 自己
    处理 —— 跨架构投影的精度就建立在这个「不插手分词」的前提上。
    """

    def __init__(self, base, key, strength=1.0, apply_to_pooled=False):
        cloned = base.clone() if hasattr(base, "clone") else base
        self.__dict__["_base"] = cloned
        self.__dict__["_key"] = key
        self.__dict__["_strength"] = float(strength)
        self.__dict__["_pooled"] = bool(apply_to_pooled)
        self.__dict__["_in_proj"] = False
        layers = key.get("layers")
        multi = bool(layers)
        tap = int(key.get("tap", -1))
        self.__dict__["_multi"] = multi
        self.__dict__["_layers"] = layers
        # 多层 → 取所有层再按索引拼；单层 -1 → 最后一层 + final norm；
        # 其余单层 → 指定层、不做 final norm（照上游校准方式）。
        self.__dict__["_layer_spec"] = "all" if multi else ("last" if tap == -1 else tap)
        self.__dict__["_final_norm"] = (not multi and tap == -1)
        if hasattr(cloned, "clip_layer") and self._layer_spec != "all":
            try:
                cloned.clip_layer(None if self._layer_spec == "last" else self._layer_spec)
            except Exception:
                pass
        self._patch_tokenize()

    def __getattr__(self, name):
        return getattr(self.__dict__["_base"], name)

    def __setattr__(self, name, value):
        if name in self.__dict__:
            self.__dict__[name] = value
        else:
            setattr(self.__dict__["_base"], name, value)

    def clone(self):
        return PlatosCLIP(self._base.clone(), self._key, self._strength, self._pooled)

    def _patch_tokenize(self):
        """校准时的分词约定：不带聊天模板；Gemma4 关掉 1024-token 左补位。"""
        base = self._base
        orig = getattr(base, "tokenize", None)
        if orig is None:
            return

        def wrapped(*args, **kwargs):
            tok = getattr(base, "tokenizer", None)
            saved = []
            if tok is not None:
                cands = [tok]
                name = getattr(tok, "clip", None)
                if isinstance(name, str) and hasattr(tok, name):
                    cands.append(getattr(tok, name))
                for c in cands:
                    if isinstance(getattr(c, "min_length", None), int) and c.min_length > 1:
                        saved.append((c, c.min_length))
                        c.min_length = 1
            try:
                kw = dict(kwargs)
                kw.setdefault("llama_template", "{}")
                try:
                    return orig(*args, **kw)
                except TypeError:
                    # 非 MiniMax 的 CLIP 不认这些专属参数，逐个退掉再试。
                    for drop in (
                        ("minimax_ref_items", "images", "return_word_ids"),
                        ("minimax_ref_items", "images", "return_word_ids", "llama_template"),
                    ):
                        try:
                            return orig(*args, **{k: v for k, v in kw.items() if k not in drop})
                        except TypeError:
                            continue
                    return orig(*args[:1])
            finally:
                for c, val in saved:
                    c.min_length = val

        base.tokenize = wrapped

    @contextmanager
    def _override_extraction(self):
        """临时把内层 CLIP 切到校准时的层与归一化设置，退出后原样恢复。"""
        spec = self._layer_spec
        new_layer = "all" if spec == "all" else ("last" if spec == "last" else "hidden")
        new_idx = None if spec in ("all", "last") else spec
        targets = _find_inner_clip_models(getattr(self._base, "cond_stage_model", None))
        saved = []
        for t in targets:
            st = {}
            for attr in ("layer", "layer_idx", "layer_norm_hidden_state", "options_default"):
                if hasattr(t, attr):
                    v = getattr(t, attr)
                    st[attr] = dict(v) if isinstance(v, dict) else v
            saved.append((t, st))
            if hasattr(t, "layer"):
                t.layer = new_layer
            if hasattr(t, "layer_idx"):
                t.layer_idx = new_idx
            if hasattr(t, "layer_norm_hidden_state"):
                t.layer_norm_hidden_state = self._final_norm
            if hasattr(t, "options_default"):
                od = t.options_default
                if isinstance(od, tuple) and len(od) >= 2:
                    t.options_default = (new_layer, new_idx) + od[2:]
                elif isinstance(od, dict):
                    d2 = dict(od)
                    d2["layer"] = new_layer
                    d2["layer_idx"] = new_idx
                    d2["layer_norm_hidden_state"] = self._final_norm
                    t.options_default = d2
        try:
            yield
        finally:
            for t, st in saved:
                for attr, val in st.items():
                    setattr(t, attr, val)

    def _strip_bos(self, cond_list):
        """Gemma4 的 bos 是注意力汇集点，前向时留着、编码后剥掉。"""
        tok = getattr(self._base, "tokenizer", None)
        has_bos = False
        if tok is not None:
            for c in [tok]:
                if getattr(c, "start_token", None) is not None:
                    has_bos = True
            name = getattr(tok, "clip", None)
            if isinstance(name, str) and hasattr(tok, name):
                sub = getattr(tok, name)
                if getattr(sub, "start_token", None) is not None:
                    has_bos = True
        if not has_bos:
            return cond_list
        out = []
        for tensor, meta in cond_list:
            m = dict(meta) if isinstance(meta, dict) else {}
            if isinstance(tensor, torch.Tensor):
                if tensor.ndim == 3 and tensor.shape[1] > 1:
                    tensor = tensor[:, 1:, :]
                    am = m.get("attention_mask")
                    if isinstance(am, torch.Tensor) and am.ndim >= 2 and am.shape[-1] > 1:
                        m["attention_mask"] = am[..., 1:]
                elif tensor.ndim == 4 and tensor.shape[2] > 1:
                    tensor = tensor[:, :, 1:, :]
                    am = m.get("attention_mask")
                    if isinstance(am, torch.Tensor) and am.ndim >= 2 and am.shape[-1] > 1:
                        m["attention_mask"] = am[..., 1:]
            out.append([tensor, m])
        return out

    def _project_conds(self, cond_list):
        """投影每个 [tensor, dict]，并补齐 H3 需要的 pooled / token tags。"""
        key = self._key
        out = []
        for tensor, meta in cond_list:
            m = dict(meta) if isinstance(meta, dict) else {}
            if isinstance(tensor, torch.Tensor):
                if tensor.ndim == 4:
                    idx = self._layers if self._multi else [int(self._layer_spec)]
                    picks = []
                    for i in idx:
                        j = i if i >= 0 else tensor.shape[1] + i
                        if 0 <= j < tensor.shape[1]:
                            picks.append(tensor[:, j, :, :])
                    if picks:
                        tensor = torch.cat(picks, dim=-1)
                    else:
                        tensor = tensor[:, -1, :, :]
                tensor = apply_platos_key(tensor, key, strength=self._strength)
                if tensor.ndim == 3:
                    m.setdefault("minimax_token_tags", torch.ones(
                        (tensor.shape[0], tensor.shape[1]), dtype=torch.long))
                    if not self._pooled:
                        pooled = m.get("pooled_output")
                        if pooled is None or (isinstance(pooled, torch.Tensor)
                                              and pooled.shape[-1] != key["d_out"]):
                            m["pooled_output"] = torch.zeros(
                                (tensor.shape[0], key["d_out"]),
                                dtype=tensor.dtype, device=tensor.device)
                if self._pooled and isinstance(m.get("pooled_output"), torch.Tensor):
                    p = m["pooled_output"]
                    if p.shape[-1] == key["d_in"]:
                        m["pooled_output"] = apply_platos_key(p, key, strength=self._strength)
            out.append([tensor, m])
        return out

    def encode_from_tokens_scheduled(self, tokens, unprojected=False, add_dict=None,
                                     show_pbar=True, **kwargs):
        if self._in_proj:
            return self._base.encode_from_tokens_scheduled(
                tokens, unprojected=unprojected,
                add_dict=add_dict or {}, show_pbar=show_pbar, **kwargs)
        self._in_proj = True
        try:
            with self._override_extraction():
                cond = self._base.encode_from_tokens_scheduled(
                    tokens, unprojected=unprojected,
                    add_dict=add_dict or {}, show_pbar=show_pbar, **kwargs)
            cond = self._strip_bos(cond)
            cond = self._project_conds(cond)
            return cond
        finally:
            self._in_proj = False

    def encode_from_tokens(self, tokens, return_pooled=False, return_dict=False, **kwargs):
        if self._in_proj:
            return self._base.encode_from_tokens(
                tokens, return_pooled=return_pooled, return_dict=return_dict, **kwargs)
        self._in_proj = True
        try:
            with self._override_extraction():
                out = self._base.encode_from_tokens(
                    tokens, return_pooled=return_pooled, return_dict=return_dict, **kwargs)
            if isinstance(out, dict) and "cond" in out:
                items = [[out["cond"], {k: v for k, v in out.items() if k != "cond"}]]
                items = self._project_conds(self._strip_bos(items))
                mapped = dict(items[0][1])
                mapped["cond"] = items[0][0]
                return mapped
            if isinstance(out, tuple) and len(out) >= 1 and isinstance(out[0], torch.Tensor):
                items = self._project_conds(self._strip_bos([[out[0], {}]]))
                head = items[0][0]
                if return_pooled and len(out) >= 2:
                    p = out[1]
                    if (self._pooled and isinstance(p, torch.Tensor)
                            and p.shape[-1] == self._key["d_in"]):
                        p = apply_platos_key(p, self._key, strength=self._strength)
                    return head, p
                return (head,) + out[1:]
            if isinstance(out, torch.Tensor):
                return self._project_conds(self._strip_bos([[out, {}]]))[0][0]
            return out
        finally:
            self._in_proj = False


def purge_projection_caches(device=None):
    """兼容显存清理节点的接口；Plato's Key 不常驻 GPU 缓存，直接返回 0。"""
    return 0.0
