from ..core.h3_multi_swap import backend, session, preview, assets, pose_roi
from ..core.h3_multi_swap.shot_overlap import ShotOverlap


RUN_STAGE = "执行替换"


class BanZhangH3MultiCharacterSwap:
    """H3 单人/多角色通用替换工作台（零 BFSNodes 运行时依赖）。"""
    CATEGORY = "👨‍🏫班长/MiniMax H3"
    DESCRIPTION = "支持单人直出（v1.1）与多角色法线/骨骼精准替换，内置原生 SAM3 分割追踪与 H3 对齐引导。"
    FUNCTION = "run"
    OUTPUT_NODE = True
    RETURN_TYPES = ("CONDITIONING", "LATENT", "IMAGE", "MASK", "STRING", "IMAGE", "AUDIO", "FLOAT", "STRING")
    RETURN_NAMES = ("正面条件", "初始潜空间", "引导视频", "人物遮罩", "最终提示词", "对齐原帧", "原始音频", "帧率", "追踪报告")

    @classmethod
    def IS_CHANGED(cls, **kwargs):
        return "shot-overlap-face-reentry-v3-native-audio-guide"

    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {
            "source_frames": ("IMAGE", {"tooltip": "已裁剪、24 FPS、32倍数画布、17n+5帧；与法线/骨骼源帧一致。"}),
            "stage": (["识别人物", "预览引导", "构建替换条件", RUN_STAGE], {"default": "识别人物"}),
            "guide_mode": (["单人直出", "法线引导", "骨骼引导"], {"default": "法线引导"}),
            "fps": ("FLOAT", {"default": 24.0, "min": 1, "max": 120, "step": 0.01}),
            "threshold": ("FLOAT", {"default": 0.4, "min": 0.05, "max": 0.95, "step": 0.05}),
            "strip_frames": ("INT", {"default": 16, "min": 2, "max": 32}),
            "normal_convention": (["normal_directx", "normal_opengl", "自动"], {"default": "自动"}),
            "selection": ("STRING", {"default": "{}", "multiline": True}),
        }, "optional": {
            "sam3_model": ("MODEL", {"lazy": True, "tooltip": "多人模式必填：SAM3.1 Checkpoint 的 MODEL（单人直出模式无需连接）。"}),
            "sam3_clip": ("CLIP", {"lazy": True, "tooltip": "多人模式必填：SAM3.1 Checkpoint 的 CLIP（单人直出模式无需连接）。"}),
            "h3_clip": ("CLIP", {"lazy": True}),
            "video_vae": ("VAE", {"lazy": True}),
            "audio_vae": ("VAE", {"lazy": True, "tooltip": "开启「音频驱动」对口型时必填：接 minimax_h3_audio_vae_fp32。"}),
            "picture_1": ("IMAGE", {"lazy": True, "tooltip": "参考图 1（仅在绑定了红色 1 或单人直出时才运行上游）。"}),
            "picture_2": ("IMAGE", {"lazy": True, "tooltip": "参考图 2（仅在绑定了蓝色 2 时才运行上游，未绑定则跳过）。"}),
            "picture_3": ("IMAGE", {"lazy": True, "tooltip": "参考图 3（仅在绑定了绿色 3 时才运行上游，未绑定则跳过）。"}),
            "normals": ("IMAGE", {"lazy": True}),
            "pose_keypoint": ("POSE_KEYPOINT", {"lazy": True}),
            "source_audio": ("AUDIO",),
            "shot_manifest": ("SHOT_MANIFEST", {"tooltip": "接分镜切片的分镜清单，用同一镜头的重叠原帧接续人物。"}),
            "pose_backend": ([pose_roi.AUTO_POSE, *pose_roi.ROI_MODELS, pose_roi.EXTERNAL_POSE], {
                "default": pose_roi.AUTO_POSE, "tooltip": "自动：接了骨骼关键点就读连线，端口为空则用 DWPose · SAM ROI（CUDA）。"
            }),
            "ref_image_size": (["跟随画面(快)", "高清参考(防串色)"], {
                "default": "跟随画面(快)",
                "tooltip": "参考图编码精度：「跟随画面」最快；长视频或快动作若出现衣服泛红/细节丢失，切「高清参考」强化参考图特征权重。",
            }),
            "ref_encode_mode": (["原VAE(默认)", "TAEH3引导加速", "TAEH3全加速"], {
                "default": "TAEH3引导加速",
                "tooltip": "引导/参考编码加速：「TAEH3引导加速」用 23MB TAEH3 极速编码法线/骨骼引导视频（参考图保留原 VAE 细节）；「TAEH3全加速」引导与参考图均走 TAEH3。需将 taeh3.safetensors 放入 models/vae_approx/，缺失自动回退原 VAE。",
            }),
        }, "hidden": {"unique_id": "UNIQUE_ID", "prompt": "PROMPT"}}

    def check_lazy_status(self, stage, guide_mode, sam3_model=None, sam3_clip=None,
                          h3_clip=None, video_vae=None, audio_vae=None, normals=None, pose_keypoint=None,
                          picture_1=None, picture_2=None, picture_3=None, selection="{}",
                          pose_backend=pose_roi.AUTO_POSE, **kw):
        import json
        need = []
        pic_vals = {1: picture_1, 2: picture_2, 3: picture_3}
        if guide_mode == "单人直出":
            audio_drive = assets.options(selection).get("audio_drive", False)
            if picture_1 is None:
                need.append("picture_1")
            if h3_clip is None:
                need.append("h3_clip")
            if video_vae is None:
                need.append("video_vae")
            if audio_drive and audio_vae is None:
                need.append("audio_vae")
        else:
            if sam3_model is None:
                need.append("sam3_model")
            if sam3_clip is None:
                need.append("sam3_clip")
            if stage != "识别人物":
                raw_sel = {}
                try:
                    raw_sel = json.loads(selection or "{}")
                    active = session.active_slots(raw_sel) if isinstance(raw_sel, dict) else []
                except Exception:
                    active = []
                # 只拉取已绑定角色的参考图，未绑定的参考图上游禁止进入运行
                for slot in active:
                    if slot in pic_vals and pic_vals[slot] is None:
                        need.append(f"picture_{slot}")
                if guide_mode == "法线引导" and normals is None:
                    need.append("normals")
                if guide_mode == "骨骼引导" and pose_keypoint is None:
                    choice = pose_roi.resolve_backend(pose_backend, None, kw.get("prompt"), kw.get("unique_id"))
                    if choice == pose_roi.EXTERNAL_POSE:
                        need.append("pose_keypoint")
                if stage in ("构建替换条件", RUN_STAGE):
                    if h3_clip is None:
                        need.append("h3_clip")
                    if video_vae is None:
                        need.append("video_vae")
                    if isinstance(raw_sel, dict) and raw_sel.get("audio_drive") and audio_vae is None:
                        need.append("audio_vae")
        links = ((kw.get("prompt") or {}).get(str(kw.get("unique_id"))) or {}).get("inputs", {})
        return [name for name in need if isinstance(links.get(name), list)] if kw.get("prompt") else need

    def run(self, source_frames, stage, guide_mode, fps, threshold, strip_frames,
            normal_convention, selection, sam3_model=None, sam3_clip=None,
            h3_clip=None, video_vae=None, audio_vae=None, picture_1=None, picture_2=None,
            picture_3=None, normals=None, pose_keypoint=None, source_audio=None,
            unique_id=None, prompt=None, pose_backend=pose_roi.AUTO_POSE, shot_manifest=None,
            ref_image_size="跟随画面(快)", ref_encode_mode="TAEH3引导加速"):
        from comfy_execution.graph import ExecutionBlocker
        import json
        import torch

        n, h, w = session.validate_video(source_frames, fps)
        source_frames = session.normalize_float_image(source_frames, "原始视频帧")
        direct = stage == RUN_STAGE
        if direct:
            stage = "构建替换条件"
        source_frames = source_frames.detach().cpu()
        if normals is not None:
            normals = normals.detach().cpu()
        raw_sel = assets.options(selection)
        uploads = raw_sel.get("uploads", {})
        if normal_convention == "自动":
            normal_convention = "normal_directx"
            if guide_mode == "法线引导" and isinstance(prompt, dict):
                link = prompt.get(str(unique_id), {}).get("inputs", {}).get("normals")
                if isinstance(link, list) and len(link) == 2:
                    source = prompt.get(link[0], {})
                    if source.get("class_type") in ("MoGeRender", "MoGeNormalsGPU"):
                        output = source.get("inputs", {}).get("output")
                        if output in ("normal_directx", "normal_opengl"):
                            normal_convention = output
        audio_drive = bool(raw_sel.get("audio_drive", False))
        detect_prompt = str(raw_sel.get("detect_prompt", "person") or "person").strip()
        custom_prompt = str(raw_sel.get("custom_prompt", "") or "").strip()
        height_scales = raw_sel.get("height_scales") if isinstance(raw_sel.get("height_scales"), dict) else {}

        driver_audio = None
        if audio_drive and (guide_mode == "单人直出" or stage == "构建替换条件"):
            if source_audio is None:
                raise ValueError("已开启「音频驱动」对口型，请先连接原视频音频到「原始音频」端口。")
            if audio_vae is None:
                raise ValueError("已开启「音频驱动」对口型，请先连接 H3 音频 VAE（minimax_h3_audio_vae_fp32）到「音频 VAE」端口。")
            driver_audio = source_audio
        refs = [picture_1] if guide_mode == "单人直出" else [picture_1, picture_2, picture_3]
        for i in range(len(refs)):
            if refs[i] is None and str(i + 1) in uploads:
                refs[i] = assets.load_reference(uploads[str(i + 1)])
        for i, img in enumerate(refs, 1):
            if img is not None:
                session.image_batch(img, f"参考图{i}", single=True)

        # 原始音频为可选输入：连了就原样透传，不连就不传（None）

        ref_size_arg = "max" if str(ref_image_size) in ("max", "高清参考(防串色)") else "match"

        # ── 单人直出模式：无需 SAM3 / 法线 / 骨骼 / 点选，直接以原视频为 Guide 构建条件 ──
        if guide_mode == "单人直出":
            if refs[0] is None and not custom_prompt:
                raise ValueError("单人直出模式请提供参考图1，或填写「自定义提示词」进行纯提示词替换。")
            if h3_clip is None or video_vae is None:
                raise ValueError("请连接 H3 CLIP 与视频 VAE 后再构建替换条件。")
            prev_tail, prev_seg_idx = ShotOverlap.load_prev_tail_from_manifest(shot_manifest, h, w)
            pos, latent, text = backend.encode(
                h3_clip, video_vae, source_frames, "单人直出", [refs[0]] if refs[0] is not None else [], n, h, w,
                audio_vae=audio_vae if driver_audio is not None else None, driver_audio=driver_audio,
                custom_prompt=custom_prompt,
                ref_image_size=ref_size_arg, ref_encode_mode=ref_encode_mode,
                prev_tail=prev_tail, prev_seg_index=prev_seg_idx,
            )
            empty_mask = torch.zeros((n, h, w), dtype=torch.float32)
            report = {"mode": "单人直出", "engine": "native_h3_guide", "audio_drive": audio_drive, "active_subjects": [1], "cuts": []}
            state = {**raw_sel, "source_key": session.tensor_digest(source_frames)}
            panel = {"indices": [0], "frames": [], "count": n, "timeline": [], "lost": []}
            ui = preview.payload(panel, (empty_mask, source_frames, source_frames, "{}", source_frames),
                                 [refs[0], None, None], state, "构建替换条件", guide_mode, report, text, source_frames=source_frames)
            return {"ui": {"bz_h3_multiswap": [ui]},
                    "result": (pos, latent, source_frames, empty_mask, text, source_frames, source_audio,
                               float(fps), json.dumps(report, ensure_ascii=False))}

        # ── 多人精准替换模式（法线引导 / 骨骼引导）──
        if sam3_model is None or sam3_clip is None:
            raise ValueError("多人模式需要连接 SAM3.1 的 MODEL 与 CLIP（如只需换单人请切换到「单人直出」）。")

        detector = [threshold, detect_prompt, session.graph_branch(prompt, unique_id, "sam3_model"),
                    session.graph_branch(prompt, unique_id, "sam3_clip")]
        source_key = session.digest([session.tensor_digest(source_frames), *detector])
        detect = stage == "识别人物"
        changed = raw_sel.get("source_key") != source_key
        overlap = ShotOverlap(shot_manifest, raw_sel, [guide_mode, detector], unique_id) if direct and shot_manifest else None
        inherited = {}
        expected, reentry_bank = [], {}
        if overlap and changed:
            expected = [str(slot) for slot in session.active_slots({"frames": raw_sel.get("frames") or {}})]
            if guide_mode == "法线引导" and any(f.get("lock", {}).get("selected") for f in (raw_sel.get("frames") or {}).values()):
                expected.append("lock")
            inherited = overlap.load(source_frames, expected)
            if not inherited and expected and "lock" not in expected:
                reentry_bank = overlap.load_bank()
        needs_binding = bool(overlap and changed and not inherited)
        if not detect and changed and not inherited and not reentry_bank:
            detect = True
            stage = "识别人物"
        state = session.parse_selection(selection, source_key, n, reset=detect or bool(inherited or reentry_bank))
        state.update(uploads=uploads, audio_drive=audio_drive,
                     detect_prompt=detect_prompt, custom_prompt=custom_prompt,
                     height_scales=height_scales)
        slots = [int(slot) for slot in expected if slot != "lock"] if inherited or reentry_bank else session.active_slots(state)
        pose_checkpoint = None
        if guide_mode == "骨骼引导" and not detect:
            pose_backend = pose_roi.resolve_backend(pose_backend, pose_keypoint, prompt, unique_id)
        if not detect:
            has_lock = "lock" in inherited or any(f.get("lock", {}).get("selected") for f in state["frames"].values())
            # 仅取已绑定槽位的参考图，忽略未绑定槽位（避免多连参考图触发报错或浪费计算）
            used_refs = [refs[i] if (i + 1) in slots else None for i in range(3)]
            if custom_prompt and all(r is None for r in used_refs):
                # 纯提示词替换模式：不强制要求参考图，只需已绑定连续槽位
                if not slots or slots != list(range(1, len(slots) + 1)):
                    raise ValueError("请从红色 1 开始连续绑定要替换的目标。")
                if guide_mode == "骨骼引导" and has_lock:
                    raise ValueError("当前保护区域仅用于法线引导；请清除保护绑定或改用法线模式。")
            else:
                slots = session.validate_refs(slots, used_refs, guide_mode, has_lock)
            if guide_mode == "法线引导":
                if normals is None:
                    raise ValueError("请连接同一视频帧生成的 MoGe 法线图到 normals。")
                session.image_batch(normals, "法线图")
                if tuple(normals.shape) != tuple(source_frames.shape):
                    raise ValueError("法线图必须与原视频帧具有相同帧数和空间尺寸。")
                prep_key = session.tensor_digest(normals)
            elif pose_backend == pose_roi.EXTERNAL_POSE:
                if pose_keypoint is None:
                    raise ValueError("请连接同一视频帧的 DWPose POSE_KEYPOINT 输出。")
                if not isinstance(pose_keypoint, list) or len(pose_keypoint) != n:
                    raise ValueError("DWPose 关键点数量必须与视频帧数相同。")
                prep_key = session.digest(pose_keypoint)
            else:
                import folder_paths
                pose_checkpoint = pose_roi.model_path(folder_paths.models_dir, pose_backend)
                stat = pose_checkpoint.stat()
                prep_key = ["cuda", str(pose_checkpoint), stat.st_size, stat.st_mtime_ns]
            approval = session.digest(["preprocessor-map-v1", source_key, state["frames"], guide_mode, normal_convention, strip_frames,
                                       height_scales if guide_mode == "骨骼引导" else {},
                                       [session.tensor_digest(x) for x in used_refs], prep_key])
            if stage == "构建替换条件":
                if not direct and state["approval"] != approval:
                    raise ValueError("尚未预览当前引导，或绑定、参考图、预处理输入已变化。请先预览引导。")
                if h3_clip is None or video_vae is None:
                    raise ValueError("请连接 H3 CLIP 与视频 VAE 后再开始替换。")
            state["approval"] = approval
        else:
            state["approval"] = ""

        # 统计预期替换人数（优先取已绑定槽位数，识别阶段从已连接参考图端口/上传图推断）
        node_inputs = ((prompt or {}).get(str(unique_id)) or {}).get("inputs", {}) if isinstance(prompt, dict) else {}
        connected_refs = sum(
            1 for i in range(1, 4)
            if refs[i - 1] is not None or str(i) in uploads or isinstance(node_inputs.get(f"picture_{i}"), list)
        )
        min_expected = max(len(slots), connected_refs, 1)

        result, panel, report = backend.pick(source_frames, sam3_model, sam3_clip, state, guide_mode, detect,
                                             threshold, strip_frames, normals, pose_keypoint, normal_convention, slots, unique_id,
                                             detect_prompt=detect_prompt, pose_checkpoint=pose_checkpoint,
                                             inherited=inherited, overlap=overlap, reentry_bank=reentry_bank,
                                             min_expected=min_expected, pose_height_scales=height_scales)
        recovered = report.get("reentry")
        if recovered == "review":
            detect = True
            stage = "识别人物"
            state["approval"] = ""
        elif recovered:
            needs_binding = False
            state["approval"] = session.digest([state["approval"], "face-reentry-v2", recovered])
        blocked = ExecutionBlocker(None)
        pos = latent = text = blocked
        guide = mask = blocked
        if not detect:
            guide, mask = result[4], result[0]
        if stage == "构建替换条件":
            prev_tail, prev_seg_idx = ShotOverlap.load_prev_tail_from_manifest(shot_manifest, h, w)
            pos, latent, text = backend.encode(
                h3_clip, video_vae, guide, guide_mode, used_refs, n, h, w,
                audio_vae=audio_vae, driver_audio=driver_audio, custom_prompt=custom_prompt,
                ref_image_size=ref_size_arg, ref_encode_mode=ref_encode_mode,
                slot_masks=result[6] if len(result) > 6 else None,
                active_subjects=report.get("active_subjects"),
                prev_tail=prev_tail, prev_seg_index=prev_seg_idx,
            )
            report["audio_drive"] = driver_audio is not None
            report["seamless_tail_frames"] = int(prev_tail.shape[0]) if prev_tail is not None else 0
        ui = preview.payload(panel, result, refs, state, stage, guide_mode, report, text if isinstance(text, str) else "", source_frames=source_frames)
        if overlap:
            ui["shot"] = {"index": overlap.index, "total": len(overlap.segments), "inherited": bool(inherited or isinstance(recovered, dict)),
                          "needs_binding": needs_binding, "reentry": recovered, "slicer_node_id": shot_manifest["slicer_node_id"]}
        return {"ui": {"bz_h3_multiswap": [ui]},
                "result": (pos, latent, guide, mask, text, source_frames, source_audio,
                           float(fps), json.dumps(report, ensure_ascii=False))}


NODE_CLASS_MAPPINGS = {
    "BanZhang_H3MultiCharacterSwap": BanZhangH3MultiCharacterSwap,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "BanZhang_H3MultiCharacterSwap": "🎭 H3 多角色替换",
}
