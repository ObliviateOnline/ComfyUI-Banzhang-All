# -*- coding: utf-8 -*-
"""人脸检测：SAM3.1 记忆追踪（SAM3_VideoTrack），一次会话拿到逐帧逐身份掩码。

**obj_id 是「一段追踪」，不是「一个人」**：遮挡／快转／一帧运动模糊都会让同一个人
另起 id（实测 3 个人出 8 段）。所以本文件在追踪之后还有一层 `*_tracks` 归并，
对外输出的 `faces` 恒为「按人」：一个 entry = 一个人 = 一个修复目标 = 一路预览小视频。

为什么不用 SAM3_Detect：那个是**逐帧独立检测**，帧与帧之间没有身份关联，
只能靠 IoU 猜"这帧的 0 号框是不是上帧的 0 号框"，快速换位／擦身／短暂遮挡
就会串脸。SAM3_VideoTrack 走 memory tracker，obj_id 全程稳定，还直接给像素级
掩码 —— 我们最终要的正是掩码，不必先退化成矩形框再画回来。

SAM3.1 不是独立检测器：它需要「SAM3 模型」+ 文本提示。模型由端口传入，提示词
用同一份权重自带的文本编码器在节点内编码（等价于外接一个 CLIPTextEncode，
接线少一个节点）。没有 YOLO 或任何其它降级路径：缺模型/缺编码器时直接给中文说明。
"""

import numpy as np
import torch

SAM3_THRESHOLD = 0.5
# 一段镜头里同时追踪的身份上限（初始掩码也计入）；0 会用内部上限 64，太危险
MAX_OBJECTS = 8
# [重检间隔] 每几帧允许 SAM3 重新检测一次、往记忆里新增 obj_id。
# 原来传 1（逐帧重检，comfy/ldm/sam3/tracker.py:1692 `frame_idx % detect_interval`），
# 后果实测很硬：362 帧逐帧重检 → 同一个人侧脸/正脸/一帧糊脸各算一个新 obj_id，
# 3 个人出 8 段；而 tracker.py:1693-1694 一旦 valid_entries 顶到 max_objects 就
# **整段不再检测**，后来入画的人直接检不到。6 帧 = 0.25 秒才允许新增一次身份，
# 逐帧掩码照常由记忆传播给出（框序列不稀疏），真人入画最多晚 0.25 秒。
DETECT_INTERVAL = 6
# [身份归并] obj_id 是「一段追踪」，不是「一个人」：遮挡、快转、镜头糊一下都会
# 让 tracker 另起 id。判成同一个人的两条路：同帧两个框高度重叠（重复检出），
# 或者一段刚结束下一段就开始且位置尺度接得上（接力）。数值按 2026-11-21 那次
# 真实数据定的：老人三段（侧面 2 段 + 正面 1 段）之间接力位移约 30~90 像素、
# 脸宽约 200 像素，取 0.6×脸宽 = 120 像素上限足够宽松又能挡住跨镜别。
MERGE_DUP_IOU = 0.5          # 同帧重叠到这个程度 = 同一张脸被检了两遍
MERGE_GAP_FRAMES = 24        # 允许约一秒的遮挡；位置须与轨迹外推一致
MERGE_MOVE_FRAC = 0.6        # 接力时中心位移 ÷ 脸宽 的上限
MERGE_SCALE_MIN = 0.6        # 接力前后脸宽比的下限
MERGE_SCALE_MAX = 1.7        # 上限
# 掩码折算成框时，低于这个像素面积视为伪检测
MIN_FACE_SIDE = 8.0
# 默认提示词：SAM3.1 是开放词汇检测；裸 face 会收进牌匾/羽毛纹这类「像脸的纹理」，
# human face 更收紧语义，误检明显少（2026-11-21 用户侧成片实测误检 4/5 为纹理）
DEFAULT_PROMPT = "human face"


def encode_prompt(clip, text):
    """用 SAM3.1 自带的文本编码器编码提示词（等价于外接 CLIPTextEncode）。

    节点内集成这一步，前端只留一个可编辑的文本框，接线少一个节点。
    返回 (conditioning, note)；失败时 conditioning 为 None。
    """
    if clip is None:
        return None, "未接「SAM3.1文本编码」：把 CheckpointLoaderSimple 的 CLIP 口接过来"
    t = str(text or "").strip() or DEFAULT_PROMPT
    try:
        return clip.encode_from_tokens_scheduled(clip.tokenize(t)), ""
    except Exception as e:
        return None, "提示词「%s」编码失败（%s）" % (t, str(e).splitlines()[0][:80])


def _video_track_class():
    """取官方 SAM3 视频追踪节点类。"""
    from comfy_extras.nodes_sam3 import SAM3_VideoTrack
    return SAM3_VideoTrack


def _unpack(packed):
    """bit-packed [N,K,H,W//8] uint8 → bool [N,K,H,W*8]。"""
    from comfy.ldm.sam3.tracker import unpack_masks
    return unpack_masks(packed)


def _bbox_of(mask, frame_h=None, frame_w=None, scale=(1.0, 1.0)):
    """bool 2D 掩码（可低分辨率）→ 画面坐标 [x1,y1,x2,y2] 或 None。

    [低分算框] 以前把掩码双线性放大到整幅画面再算框：39 帧×2 人 float32
    576×1216 就要 218MB，8 人 875MB，而结果只是个矩形。现在直接在掩码自身
    分辨率上取行列包围盒，再乘 scale 换回画面坐标 —— 零插值、零放大。

    除最小边外还做几何过滤：SAM3 是开放词汇检测，会把牌匾、招牌、窗框这类
    "像脸"的方框一起收进来。人脸近似方形且面积占比有界，用这两条压误检，
    这样才敢把阈值往低调去提召回（漏检角色）。
    """
    rows = torch.any(mask, dim=1).nonzero()
    cols = torch.any(mask, dim=0).nonzero()
    if rows.numel() == 0 or cols.numel() == 0:
        return None
    sx, sy = float(scale[0]), float(scale[1])
    y1, y2 = int(rows[0]), int(rows[-1])
    x1, x2 = int(cols[0]), int(cols[-1])
    bw, bh = (x2 - x1 + 1) * sx, (y2 - y1 + 1) * sy
    if bw < MIN_FACE_SIDE or bh < MIN_FACE_SIDE:
        return None
    aspect = bw / max(1e-6, bh)
    if aspect < 0.5 or aspect > 1.8:
        return None
    if frame_h and frame_w:
        frac = (bw * bh) / float(frame_h * frame_w)
        # 小脸按实际像素边长判断，不随成片分辨率提高而被面积占比误删。
        if frac > 0.45:
            return None
    return [x1 * sx, y1 * sy, (x2 + 1) * sx, (y2 + 1) * sy]


def _sam3_track(sam3_model, frames, sam3_cond, threshold=SAM3_THRESHOLD):
    """一次会话跑完整段追踪。

    返回 (masks_low [N,K,Hm,Wm] bool, per_obj [N][K] bbox, W, H)。
    仅保留通过人脸几何过滤的对象遮罩，不把分割结果退化为矩形。
    """
    height, width = int(frames.shape[1]), int(frames.shape[2])
    cls = _video_track_class()
    out = cls.execute(
        images=frames, model=sam3_model, conditioning=sam3_cond,
        detection_threshold=float(threshold), max_objects=MAX_OBJECTS,
        detect_interval=DETECT_INTERVAL)
    res = out.result if getattr(out, "result", None) is not None else out.args
    td = res[0]

    packed = td.get("packed_masks")
    if packed is None:
        return None, [], width, height

    masks = _unpack(packed)                       # [N,K,Hm,Wm] bool
    n, k = int(masks.shape[0]), int(masks.shape[1])
    if n == 0 or k == 0:
        return None, [], width, height

    # [低分算框] 掩码保持自身分辨率，只算行列包围盒再乘比例换回画面坐标。
    # 以前先双线性放大到 576×1216 再算 → 218MB（2 人）/ 875MB（8 人）纯浪费。
    hm, wm = int(masks.shape[-2]), int(masks.shape[-1])
    scale = (width / float(max(1, wm)), height / float(max(1, hm)))
    per_obj = []
    masks_cpu = masks.detach().cpu().bool()
    for i in range(n):
        bboxes = []
        for j in range(k):
            box = _bbox_of(masks_cpu[i, j], height, width, scale)
            bboxes.append(box)
            if box is None:
                masks_cpu[i, j].zero_()
        per_obj.append(bboxes)
    return masks_cpu, per_obj, width, height


def _sam3_small_face_recall(sam3_model, sam3_clip, detect_frames, sam3_cond, threshold):
    """小脸两阶段召回：当全图直接搜人脸无果时，先搜 person 粗定位人物，
    把人物上半身裁剪并放大到至少 512px 后二次跑 SAM3 精检人脸，再映射回原片坐标。
    """
    if sam3_clip is None:
        return None, [], 0, 0
    person_cond, _ = encode_prompt(sam3_clip, "person")
    if person_cond is None:
        return None, [], 0, 0
    n, height, width = int(detect_frames.shape[0]), int(detect_frames.shape[1]), int(detect_frames.shape[2])
    coarse_thresh = max(0.25, float(threshold) - 0.15)
    cls = _video_track_class()
    out = cls.execute(
        images=detect_frames, model=sam3_model, conditioning=person_cond,
        detection_threshold=coarse_thresh, max_objects=4,
        detect_interval=DETECT_INTERVAL)
    res = out.result if getattr(out, "result", None) is not None else out.args
    packed = res[0].get("packed_masks")
    if packed is None:
        return None, [], width, height
    pmasks = _unpack(packed).detach().cpu().bool()   # [N,K,Hm,Wm]
    if pmasks.ndim != 4 or pmasks.shape[1] == 0:
        return None, [], width, height

    # 取所有人物的全局并集包围盒（优先保上半身，左右适度留白）
    any_p = pmasks.any(dim=(0, 1))
    rows = torch.any(any_p, dim=1).nonzero()
    cols = torch.any(any_p, dim=0).nonzero()
    if rows.numel() == 0 or cols.numel() == 0:
        return None, [], width, height
    hm, wm = int(pmasks.shape[-2]), int(pmasks.shape[-1])
    sx, sy = width / float(max(1, wm)), height / float(max(1, hm))
    px1 = int(rows[0]) * 0 + int(cols[0]) * sx
    px2 = (int(cols[-1]) + 1) * sx
    py1 = int(rows[0]) * sy
    py2 = (int(rows[-1]) + 1) * sy
    pw, ph = px2 - px1, py2 - py1
    if pw < 8 or ph < 8:
        return None, [], width, height

    # 人物区域已占画面大半时放大无意义，直接跳过
    if (pw * ph) / float(max(1, width * height)) > 0.65:
        return None, [], width, height

    pad_x = max(16.0, pw * 0.2)
    pad_y = max(16.0, ph * 0.2)
    cx1 = max(0, int(round(px1 - pad_x)))
    cy1 = max(0, int(round(py1 - pad_y)))
    cx2 = min(width, int(round(px2 + pad_x)))
    cy2 = min(height, int(round(py2 + pad_y)))
    cw, ch = cx2 - cx1, cy2 - cy1
    if cw < 16 or ch < 16:
        return None, [], width, height

    # 放大到短边至少 512px（上限 1024px）再精检人脸
    scale_up = max(1.0, min(4.0, 512.0 / float(min(cw, ch))))
    tw = max(32, min(1024, int(round(cw * scale_up))))
    th = max(32, min(1024, int(round(ch * scale_up))))
    sub_frames = torch.nn.functional.interpolate(
        detect_frames[:, cy1:cy2, cx1:cx2, :3].permute(0, 3, 1, 2),
        size=(th, tw), mode="bicubic", align_corners=False
    ).permute(0, 2, 3, 1).clamp(0.0, 1.0)

    sub_masks, sub_per_obj, _, _ = _sam3_track(
        sam3_model, sub_frames, sam3_cond, threshold=max(0.25, float(threshold) - 0.1))
    if sub_masks is None or not sub_per_obj or not sub_per_obj[0]:
        return None, [], width, height

    # 将局部坐标和低分掩码映射回原片坐标系
    k = len(sub_per_obj[0])
    rx = cw / float(tw)
    ry = ch / float(th)
    mapped_obj = []
    for i in range(n):
        row = []
        for j in range(k):
            b = sub_per_obj[i][j]
            if b is None:
                row.append(None)
            else:
                row.append([cx1 + b[0] * rx, cy1 + b[1] * ry,
                            cx1 + b[2] * rx, cy1 + b[3] * ry])
        mapped_obj.append(row)

    # 掩码映射到原片低分网格（与 hm×wm 对齐，省内存）
    full_masks = torch.zeros((n, k, hm, wm), dtype=torch.bool)
    mx1 = max(0, min(wm - 1, int(round(cx1 / sx))))
    my1 = max(0, min(hm - 1, int(round(cy1 / sy))))
    mx2 = max(mx1 + 1, min(wm, int(round(cx2 / sx))))
    my2 = max(my1 + 1, min(hm, int(round(cy2 / sy))))
    resized_sub = torch.nn.functional.interpolate(
        sub_masks.float(), size=(my2 - my1, mx2 - mx1), mode="nearest-exact"
    ) > 0.5
    full_masks[:, :, my1:my2, mx1:mx2] = resized_sub
    return full_masks, mapped_obj, width, height


def _iou(a, b):
    ix, iy = max(a[0], b[0]), max(a[1], b[1])
    jx, jy = min(a[2], b[2]), min(a[3], b[3])
    iw, ih = max(0.0, jx - ix), max(0.0, jy - iy)
    inter = iw * ih
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def _area(b):
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


def _centre(b):
    return ((b[0] + b[2]) * 0.5, (b[1] + b[3]) * 0.5)


def _is_duplicate(per_obj, a, b):
    """持续重合才归并；同帧分处两地的证据优先，避免擦身时串人。"""
    overlap = []
    for i in range(len(per_obj)):
        ba, bb = per_obj[i][a], per_obj[i][b]
        if ba and bb:
            overlap.append(_iou(ba, bb))
    return bool(overlap) and min(overlap) > 0 and np.mean(
        np.asarray(overlap) >= MERGE_DUP_IOU) >= 0.8


def _is_handoff(per_obj, spans, a, b):
    """一段刚结束下一段就开始、位置尺度接得上 = 同一个人被拆成两段。

    只判「A 末帧 → B 首帧」与反向两种接力；两段长时间并存交给 IoU 判。
    """
    for first, last in ((a, b), (b, a)):
        fa, fb = spans[first], spans[last]
        gap = fb[0] - fa[1]
        if not 1 <= gap <= MERGE_GAP_FRAMES:
            continue
        ba, bb = per_obj[fa[1]][first], per_obj[fb[0]][last]
        if not ba or not bb:
            continue
        wa = max(1e-6, ba[2] - ba[0])
        wb = max(1e-6, bb[2] - bb[0])
        if not MERGE_SCALE_MIN <= wb / wa <= MERGE_SCALE_MAX:
            continue
        ca, cb = _centre(ba), _centre(bb)
        # 用末尾有效观测估计速度；短空档仍用原有位置判据。
        if gap > DETECT_INTERVAL:
            history = [t for t in range(max(fa[0], fa[1] - 6), fa[1])
                       if per_obj[t][first]]
            if len(history) < 2:
                continue
            velocities = [(np.asarray(ca) - _centre(per_obj[t][first])) / (fa[1] - t)
                          for t in history]
            velocity = np.median(velocities, axis=0)
            ca = np.asarray(ca) + velocity * gap
        if ((ca[0] - cb[0]) ** 2 + (ca[1] - cb[1]) ** 2) ** 0.5 \
                <= MERGE_MOVE_FRAC * max(wa, wb):
            return True
    return False


def _group_tracks(per_obj):
    """obj_id → 按人的分组（并查集）。返回 [[obj_id, …], …]，组内与组间都按身份号排序。"""
    if not per_obj or not per_obj[0]:
        return []
    k = len(per_obj[0])
    spans = []
    for j in range(k):
        valid = [i for i in range(len(per_obj)) if per_obj[i][j]]
        spans.append((valid[0], valid[-1]) if valid else None)
    parent = list(range(k))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a in range(k):
        if not spans[a]:
            continue
        for b in range(a + 1, k):
            if not spans[b]:
                continue
            if _is_duplicate(per_obj, a, b) or _is_handoff(per_obj, spans, a, b):
                ra, rb = find(a), find(b)
                if ra != rb:
                    left = [j for j in range(k) if find(j) == ra]
                    right = [j for j in range(k) if find(j) == rb]
                    # 并查集的传递合并也必须服从同帧排他约束。
                    conflict = any(
                        per_obj[t][u] and per_obj[t][v]
                        and _iou(per_obj[t][u], per_obj[t][v]) == 0
                        for u in left for v in right for t in range(len(per_obj)))
                    if not conflict:
                        parent[max(ra, rb)] = min(ra, rb)
    groups = {}
    for j in range(k):
        if not spans[j]:
            continue
        groups.setdefault(find(j), []).append(j)
    return [groups[r] for r in sorted(groups)]


def _complete_face_mask(face_mask_low):
    """对单张人脸的逐帧掩码 [N,Hm,Wm] bool 做「二维凸包补全 + 自适应微外扩」。

    解决 SAM3 使用 human face 提示词时，因张嘴、胡须、深色嘴唇或阴影把嘴巴/下巴
    抠空或截断的问题：
      1) 逐帧求所有前景点的二维凸包并实心填充，100% 补齐口腔内洞与边缘缺口；
      2) 按当前帧脸部尺寸自适应微外扩（左右与上方约 6%、下方嘴/下巴方向约 12%），
         把嘴角和下颌线完整包进重绘与贴回区，同时不拉进大面积头发。
    """
    arr = face_mask_low.detach().cpu().numpy().astype(np.uint8)
    n, hm, wm = arr.shape
    out = np.zeros_like(arr)
    try:
        import cv2
        for i in range(n):
            ys, xs = np.nonzero(arr[i])
            if xs.size < 3:
                out[i] = arr[i]
                continue
            pts = np.stack([xs, ys], axis=1).astype(np.int32)
            hull = cv2.convexHull(pts)
            canvas = np.zeros((hm, wm), dtype=np.uint8)
            cv2.fillConvexPoly(canvas, hull, 1)

            bw = int(xs.max() - xs.min() + 1)
            bh = int(ys.max() - ys.min() + 1)
            pad_x = max(1, int(round(min(bw, bh) * 0.06)))
            pad_top = pad_x
            pad_bot = max(1, int(round(bh * 0.12)))

            # 构造略微向下偏置的椭圆膨胀核：上下总高 = pad_top + pad_bot + 1，
            # 锚点设在 (pad_x, pad_top)，实现上扩 pad_top、下扩 pad_bot、左右各扩 pad_x。
            kw = pad_x * 2 + 1
            kh = pad_top + pad_bot + 1
            kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (kw, kh))
            out[i] = cv2.dilate(canvas, kernel, anchor=(pad_x, pad_top))
    except Exception:
        from scipy import ndimage
        for i in range(n):
            if not arr[i].any():
                continue
            filled = ndimage.binary_fill_holes(arr[i] > 0)
            out[i] = ndimage.binary_dilation(filled, iterations=2).astype(np.uint8)
    return torch.from_numpy(out > 0)


def _merged_boxes(per_obj, members):
    """一组 obj_id → 一条逐帧框序列（同一帧多个成员时取面积最大的那个框）。"""
    out = []
    for i in range(len(per_obj)):
        best = None
        for j in members:
            b = per_obj[i][j]
            if b and (best is None or _area(b) > _area(best)):
                best = b
        out.append(best)
    return out


def detect_scene_cuts(images):
    """单帧级精准切镜检测：优先 PySceneDetect ContentDetector，无库时自动走内置同款 HSV 兜底。

    返回精确覆盖 [0, T) 的单镜头区间列表 [(start, end), ...]，供检测与渲染共用。
    """
    T = int(images.shape[0])
    if T <= 5:
        return [(0, T)]
    small = torch.nn.functional.interpolate(
        images[..., :3].detach().cpu().float().permute(0, 3, 1, 2),
        size=(90, 160), mode="area"
    ).permute(0, 2, 3, 1).clamp(0.0, 1.0).mul_(255.0).to(torch.uint8).numpy()

    cuts = []
    used_scenedetect = False
    try:
        from scenedetect.detectors import ContentDetector
        det = ContentDetector(threshold=27.0, min_scene_len=5)
        for i in range(T):
            bgr = small[i][:, :, ::-1]
            res = det.process_frame(i, bgr)
            if res:
                cuts.extend(int(c) for c in res)
        used_scenedetect = True
    except Exception:
        used_scenedetect = False

    if not used_scenedetect:
        try:
            import cv2
            hsvs = [cv2.cvtColor(small[i], cv2.COLOR_RGB2HSV).astype(np.float32) for i in range(T)]
            last_cut = 0
            for i in range(1, T):
                dh = np.abs(hsvs[i][..., 0] - hsvs[i - 1][..., 0])
                dh = np.minimum(dh, 180.0 - dh) * (255.0 / 90.0)
                ds = np.abs(hsvs[i][..., 1] - hsvs[i - 1][..., 1])
                dv = np.abs(hsvs[i][..., 2] - hsvs[i - 1][..., 2])
                score = float((dh.mean() + ds.mean() + dv.mean()) / 3.0)
                if score >= 27.0 and (i - last_cut) >= 5:
                    cuts.append(i)
                    last_cut = i
        except Exception:
            diffs = np.abs(small[1:].astype(np.float32) - small[:-1].astype(np.float32)).mean(axis=(1, 2, 3))
            last_cut = 0
            for i, d in enumerate(diffs, start=1):
                if float(d) >= 18.0 and (i - last_cut) >= 5:
                    cuts.append(i)
                    last_cut = i

    bounds = [0] + sorted(set(c for c in cuts if 1 <= c < T)) + [T]
    return [(bounds[i], bounds[i + 1]) for i in range(len(bounds) - 1) if bounds[i + 1] > bounds[i]]


def detect_faces(detect_frames=None, h3_latent=None, vae=None,
                 sam3_model=None, sam3_cond=None, sam3_threshold=SAM3_THRESHOLD,
                 max_frames=None, sam3_clip=None):
    """主入口。返回 {"faces","frame_masks","shots","backend","frame_size","note"}。

    先按 PySceneDetect 切出单镜头，再逐镜头独立跑 SAM3 追踪：
      1) 每个新镜头的第一帧都是 frame_idx=0（0 % DETECT_INTERVAL == 0），100% 强制检测不漏帧；
      2) 每个镜头记忆池完全隔离，绝不跨镜串脸，且各自独享 MAX_OBJECTS 配额。
    """
    if sam3_model is None:
        return {
            "faces": [], "frame_masks": None, "shots": [], "backend": "none", "frame_size": [],
            "note": "未接「SAM3.1模型」：CheckpointLoaderSimple 的 MODEL 口接过来"
                    "（没有降级检测器）",
        }
    if sam3_cond is None:
        return {
            "faces": [], "frame_masks": None, "shots": [], "backend": "none", "frame_size": [],
            "note": "提示词没编成条件，本次不检测（没有降级检测器）",
        }

    if detect_frames is None:
        from . import frames
        detect_frames = frames.decode_keyframes(
            vae, h3_latent, max_frames=max_frames or frames.MAX_DETECT_FRAMES)
        source = "VAE 内部解码关键帧"
        if detect_frames is None:
            return {
                "faces": [], "frame_masks": None, "shots": [], "backend": "none", "frame_size": [],
                "note": "未接检测帧且未接解码VAE：接「检测帧」或「解码VAE」即可自动检测",
            }
    else:
        source = "外部检测帧"

    total_n = int(detect_frames.shape[0])
    height, width = int(detect_frames.shape[1]), int(detect_frames.shape[2])
    shots = detect_scene_cuts(detect_frames)

    from . import frames as frames_mod
    faces = []
    used_recall = False
    hit_cap = False
    total_tracks = 0
    union_low = None
    low_shape = None

    try:
        for shot_idx, (s, e) in enumerate(shots):
            sub_frames = detect_frames[s:e]
            masks_low, per_obj, _, _ = _sam3_track(
                sam3_model, sub_frames, sam3_cond, threshold=sam3_threshold)
            if (masks_low is None or not per_obj or not per_obj[0]) and sam3_clip is not None:
                masks_low, per_obj, _, _ = _sam3_small_face_recall(
                    sam3_model, sam3_clip, sub_frames, sam3_cond, sam3_threshold)
                if masks_low is not None and per_obj and per_obj[0]:
                    used_recall = True
            if masks_low is None or not per_obj or not per_obj[0]:
                continue

            hm, wm = int(masks_low.shape[2]), int(masks_low.shape[3])
            if union_low is None:
                low_shape = (hm, wm)
                union_low = torch.zeros((total_n, hm, wm), dtype=torch.bool)
            elif (hm, wm) != low_shape:
                masks_low = torch.nn.functional.interpolate(
                    masks_low.float(), size=low_shape, mode="nearest-exact"
                ) > 0.5

            n_obj = len(per_obj[0])
            total_tracks += n_obj
            if n_obj >= MAX_OBJECTS:
                hit_cap = True
            groups = _group_tracks(per_obj)
            for members in groups:
                sub_boxes = _merged_boxes(per_obj, members)
                valid = [(i, b) for i, b in enumerate(sub_boxes) if b is not None]
                if not valid:
                    continue
                sub_mask_low = _complete_face_mask(masks_low[:, members].any(dim=1))
                full_mask_low = torch.zeros((total_n, low_shape[0], low_shape[1]), dtype=torch.bool)
                full_mask_low[s:e] = sub_mask_low
                union_low |= full_mask_low

                full_boxes = [None] * total_n
                for i, b in enumerate(sub_boxes):
                    full_boxes[s + i] = b
                best_local, best_box = max(valid, key=lambda ib: _area(ib[1]))
                best_global = s + best_local
                rgb = np.clip(detect_frames[best_global].detach().cpu().float().numpy() * 255.0,
                              0, 255).astype(np.uint8)
                pos = len(faces)
                faces.append({
                    "index": pos,
                    "boxes": full_boxes,
                    "mask_low": full_mask_low,
                    "shot_index": shot_idx,
                    "status": "tracked",
                    "thumb": frames_mod.make_thumb(rgb, best_box),
                    "ratio": best_global / max(1, total_n - 1),
                    "box": best_box,
                    "tracks": ["S%d#%d" % (shot_idx + 1, m) for m in members],
                    "frames_valid": len(valid),
                })
    except ImportError:
        return {
            "faces": [], "frame_masks": None, "shots": shots, "backend": "sam3.1", "frame_size": [],
            "note": "当前 ComfyUI 没有 SAM3 追踪节点（comfy_extras/nodes_sam3.py）",
        }
    except Exception as e:
        return {
            "faces": [], "frame_masks": None, "shots": shots, "backend": "sam3.1", "frame_size": [],
            "note": "SAM3.1 追踪失败：%s" % str(e).splitlines()[0][:120],
        }

    if not faces or union_low is None:
        return {
            "faces": [], "frame_masks": None, "shots": shots, "backend": "sam3.1",
            "frame_size": [width, height],
            "note": "SAM3.1 在 %s 上没追踪到人脸（可调低阈值或改提示词为 face / 人脸）" % source,
        }

    frame_masks = torch.nn.functional.interpolate(
        union_low.float()[:, None], size=(height, width), mode="nearest-exact")[:, 0]

    note = "已用 SAM3.1 分镜追踪 %s（%d 镜），共 %d 个人" % (source, len(shots), len(faces))
    if used_recall:
        note += "（人物放大二阶段召回）"
    if len(faces) != total_tracks:
        note += "（%d 段追踪已合并）" % total_tracks
    if hit_cap:
        note += "（单镜追踪段数已达 %d 上限）" % MAX_OBJECTS
    return {
        "faces": faces,
        "frame_masks": frame_masks,
        "shots": shots,
        "backend": "sam3.1",
        "frame_size": [width, height],
        "note": note,
    }
