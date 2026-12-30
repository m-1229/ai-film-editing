# -*- coding: utf-8 -*-
"""混剪编排：让卡点混剪真的「混」起来

原来的排镜只是「按素材顺序，每个镜头掐头取同样长」，所以看起来像顺剪而不是混剪；
转场也被 `min(prev,next) < 1.5 → 硬切` 这条闸门挡掉了，12 个接缝 11 个硬切。

这里做四件事：

1) 镜头池打分 —— 每个镜头内部取若干候选窗口，按清晰度 / 运动量 / 明暗 /
   饱和度 / 人脸打分，挑「值得用」的那几秒，而不是无脑取头部
2) 槽位表 —— 按节拍强弱把时间切成 1 / 2 / 4 拍的槽位，形成疏密
3) 约束排镜 —— 相邻不同镜头、同源冷却、动静交替，顺序可以自由打乱
4) 接缝转场 —— 每处按前后画面差异选类型，类型带冷却不重复；
   转场会吃时长，所以每段多切「下一处转场的时长」，叠完总长正好等于槽位之和

全部本地计算，不依赖任何外部 API。
"""

import math
from pathlib import Path
from backend import semantic, aesthetics, continuity, narrative, sequence_evidence

# 每个镜头内部取候选的位置（避开首尾，头部常有淡入/抖动）
RATIOS = (0.0, 0.15, 0.38, 0.60, 0.82)

MIN_SHOT = 0.5          # 短于这个数不算一个镜头
MAX_SHOT_SCAN = 200     # 最多看这么多个镜头，控制特征提取耗时
FEAT_W = 320            # 特征提取前把画面缩到这个宽度

# 转场类型池：够多样，又都是 ffmpeg xfade 原生支持的
TRANS_POOL = (
    "fade", "smoothleft", "wipeleft", "pixelize",
    "radial", "slideleft", "hblur", "circleopen", "dissolve",
)

LIGHT_JUMP = 45.0
SAT_JUMP = 22.0
BIG_DIST = 0.55
SAME_DIST = 0.30

# 景别跨度：0.24 ≈ 换一档（远景→中景），0.40 ≈ 跨一大步（远景→特写）。
# 按 0.15 / 0.50 / 0.82 三档实测，一档差 0.32–0.35，跨档 0.67。
SIZE_STEP = 0.24
SIZE_JUMP = 0.44


# ---------------- 取帧与特征 ----------------

def _cap(path):
    try:
        import cv2

        c = cv2.VideoCapture(str(path))
        return c if c.isOpened() else None
    except Exception:
        return None


def _frame_at(cap, t):
    """按秒取一帧，取不到返回 None"""
    try:
        import cv2

        cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, float(t)) * 1000.0)
        ok, f = cap.read()
        if not ok or f is None:
            return None
        h = int(f.shape[0] * FEAT_W / max(1, f.shape[1]))
        return cv2.resize(f, (FEAT_W, max(2, h)))
    except Exception:
        return None


def _cascade():
    """优先使用随项目分发的 YuNet，兼容缺少 Haar 分类器的 OpenCV。"""
    import cv2

    model = Path(__file__).resolve().parents[1] / "assets" / "yunet.onnx"
    if model.is_file() and hasattr(cv2, "FaceDetectorYN"):
        try:
            # Windows 下部分 OpenCV 版本不能直接打开中文路径。
            return cv2.FaceDetectorYN.create("onnx", model.read_bytes(), b"", (320, 320), 0.75)
        except (cv2.error, OSError, TypeError):
            pass
    try:
        path = cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
        c = cv2.CascadeClassifier(path)
        return None if c.empty() else c
    except Exception:
        return None


def _face_box(cascade, frame):
    """最大的人脸框；没有就返回 None

    人脸的宽窄直接决定景别——这是电影里最硬的一条镜头语言，
    比任何「画面复杂度」估算都靠谱。
    """
    if cascade is None or frame is None:
        return None
    try:
        import cv2

        if hasattr(cascade, "setInputSize"):
            cascade.setInputSize((frame.shape[1], frame.shape[0]))
            _, faces = cascade.detect(frame)
            if faces is None or not len(faces):
                return None
            return max(faces, key=lambda face: face[2] * face[3])[:4]
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        gray = cv2.equalizeHist(gray)
        faces = cascade.detectMultiScale(gray, scaleFactor=1.08, minNeighbors=5,
                                         minSize=(20, 20))
        if len(faces) == 0:
            return None
        return max(faces, key=lambda r: int(r[2]) * int(r[3]))
    except Exception:
        return None


def _has_face(cascade, frame):
    return _face_box(cascade, frame) is not None


def _flow_dir(g1, g2):
    """横向运动方向：-1 向左 / 0 没有明显方向 / 1 向右

    相邻两个镜头一个左移一个右移，观感上就是「画面被甩了一下」，
    这是混剪里最常见的「没逻辑」感来源之一。
    """
    try:
        import cv2
        import numpy as np

        fl = cv2.calcOpticalFlowFarneback(g1, g2, None, 0.5, 2, 12, 2, 5, 1.1, 0)
        dx = float(np.median(fl[..., 0]))
        dy = float(np.median(fl[..., 1]))
    except Exception:
        return 0, 0.0

    mag = max(abs(dx), abs(dy))
    if mag < 1.2:
        return 0, round(mag, 2)
    # 横向占主导才算「有方向」，上下摇镜不参与左右冲突判断
    if abs(dx) < abs(dy) * 0.8:
        return 0, round(mag, 2)
    return (1 if dx > 0 else -1), round(mag, 2)


def _center(g):
    """画面重心（0–1）：边缘能量落在左半边还是右半边

    相邻镜头一个主体靠左一个靠右，中间又没转场，看起来就是「跳」。
    """
    try:
        import cv2
        import numpy as np

        gx = cv2.Sobel(g, cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(g, cv2.CV_32F, 0, 1, ksize=3)
        mag = gx * gx + gy * gy
        h, w = mag.shape
        mag[: int(h * 0.06), :] = 0
        mag[int(h * 0.94):, :] = 0
        mag[:, : int(w * 0.04)] = 0
        mag[:, int(w * 0.96):] = 0
        tot = float(mag.sum())
        if tot <= 1e-6:
            return 0.5, 0.5
        xs = np.arange(w, dtype=np.float32)
        ys = np.arange(h, dtype=np.float32)
        cx = float((mag.sum(axis=0) * xs).sum() / tot) / max(1, w - 1)
        cy = float((mag.sum(axis=1) * ys).sum() / tot) / max(1, h - 1)
        return round(cx, 3), round(cy, 3)
    except Exception:
        return 0.5, 0.5


def _size_of(scale):
    """连续景别 → 三档，只为展示和规则判断用"""
    if scale >= 0.66:
        return "close"
    if scale >= 0.40:
        return "medium"
    return "wide"


# 三档景别的中心值，用于「这一刻想要多大」的匹配计算
SIZE_CENTER = {"wide": 0.20, "medium": 0.52, "close": 0.83}

# 一个候选窗口平均能被用几次（不同入点可以重复，同一入点不行）
REUSE_FACTOR = 1.6


def _assign_sizes(cands, story):
    """先给每格分配景别，再按顺序填镜头

    为什么不直接按曲线逐格贪心：贪心没有库存概念，前 30 秒就把近景用光了，
    到真正该贴脸的高潮段反而只剩远景——这是「前后没逻辑」最隐蔽的一个成因。
    这里按「素材里各景别各有多少」先做一次分配，把稀缺的景别留给最需要它的格子。
    """
    if not story:
        return []

    prefs = [sorted(SIZE_CENTER, key=lambda s: abs(SIZE_CENTER[s] - st["want"]))
             for st in story]

    cap = {}
    for c in cands:
        k = c.get("size") or "medium"
        cap[k] = cap.get(k, 0) + 1
    cap = {k: int(round(v * REUSE_FACTOR)) for k, v in cap.items()}

    picks = [p[0] for p in prefs]
    for _ in range(3):
        changed = False
        for size in SIZE_CENTER:
            idx = [i for i, s in enumerate(picks) if s == size]
            over = len(idx) - cap.get(size, 0)
            if over <= 0:
                continue
            # 谁最不「非这个景别不可」，谁先让位
            idx.sort(key=lambda i: (abs(SIZE_CENTER[prefs[i][1]] - story[i]["want"])
                                    - abs(SIZE_CENTER[size] - story[i]["want"])))
            for i in idx[:over]:
                for alt in prefs[i][1:]:
                    if picks.count(alt) < cap.get(alt, 0):
                        picks[i] = alt
                        changed = True
                        break
        if not changed:
            break
    return picks


def _scene_scale(g):
    """没有人脸时粗估景别（0.12–0.42）

    只用一条稳定线索：**画面细节密度**。空旷的大景（天空、海面、远景街道）
    细节稀，靠得很近的画面（产品、食物、桌面）细节密。
    这远不如人脸可靠——浅景深、虚化背景都会骗人——所以上限只到 0.42，
    并且全片没人脸时曲线权重会自动降到 0.22（见 arrange），
    主要靠「明暗、色调、方向」这些硬指标保证接缝顺。
    """
    try:
        import cv2
        import math

        lap = float(cv2.Laplacian(g, cv2.CV_32F).var())
        d = min(1.0, math.log1p(max(0.0, lap)) / math.log1p(900.0))
        return round(0.12 + 0.30 * d, 3)
    except Exception:
        return 0.15


def _score(f1, f2, face_box=None):
    """一组候选的分数（0–1）与镜头语言标签"""
    import cv2

    g1 = cv2.cvtColor(f1, cv2.COLOR_BGR2GRAY)
    sharp = float(cv2.Laplacian(g1, cv2.CV_64F).var())
    bright = float(g1.mean())
    hsv = cv2.cvtColor(f1, cv2.COLOR_BGR2HSV)
    sat = float(hsv[:, :, 1].mean())
    # 冷暖：R 与 B 的均值差，越大越暖（黄昏、室内暖光）
    warm = float(f1[:, :, 2].mean()) - float(f1[:, :, 0].mean())

    motion = 0.0
    direction, dstr = 0, 0.0
    if f2 is not None:
        g2 = cv2.cvtColor(f2, cv2.COLOR_BGR2GRAY)
        motion = float(cv2.absdiff(g1, g2).mean())
        direction, dstr = _flow_dir(g1, g2)

    cx, cy = _center(g1)

    # 景别：有人脸按脸宽占比折算；空镜按「细节集中在哪」粗估
    if face_box is not None:
        fw = float(face_box[2])
        scale = min(1.0, 0.25 + (fw / max(1.0, float(f1.shape[1]))) * 2.2)
        scale_src = "face"
    else:
        scale = _scene_scale(g1)
        scale_src = "guess"
    scale = max(0.0, min(1.0, scale))

    sharp_n = min(1.0, math.log1p(sharp) / math.log1p(320.0))
    motion_n = min(1.0, motion / 18.0)
    bright_n = max(0.0, 1.0 - abs(bright - 132.0) / 110.0)
    sat_n = min(1.0, sat / 110.0)

    score = (0.34 * sharp_n + 0.30 * motion_n + 0.16 * bright_n
             + 0.08 * sat_n + (0.12 if face_box is not None else 0.0))
    score = max(0.0, min(1.0, score))

    if motion_n >= 0.45:
        tag = "motion"
    elif motion_n <= 0.10:
        tag = "static"
    else:
        tag = "mid"

    return round(score, 4), tag, {
        "sharp": round(sharp, 1),
        "motion": round(motion, 2),
        "bright": round(bright, 1),
        "sat": round(sat, 1),
        "warm": round(warm, 1),
        "scale": round(scale, 3),
        "scale_src": scale_src,
        "size": _size_of(scale),
        "cx": cx,
        "cy": cy,
        "dir": int(direction),
        "dir_str": dstr,
    }


# ---------------- 镜头池 ----------------

def shot_bounds(analysis, duration):
    """场景切点 → [(start, end, index)]"""
    scenes = sorted(
        float(s["start"]) for s in (analysis.get("scenes") or [])
        if 0.0 < float(s.get("start") or 0) < float(duration)
    )
    bounds = [0.0] + scenes + [float(duration)]
    shots = [(a, b, i) for i, (a, b) in enumerate(zip(bounds, bounds[1:]))
             if b - a >= MIN_SHOT]
    return shots[:MAX_SHOT_SCAN]


def _composition(frame, templates):
    """用画面布局识别反复出现的机位，允许小幅曝光变化。"""
    import cv2
    import numpy as np

    small = cv2.resize(frame, (16, 9), interpolation=cv2.INTER_AREA).astype(np.float32)
    centered = small - small.mean()
    for index, reference in enumerate(templates):
        if np.abs(reference - centered).mean() < 13:
            return index
    templates.append(centered)
    return len(templates) - 1


def shot_pool(video_path, analysis, duration, progress_cb=None):
    """候选窗口列表：每个 dict 带 shot / start / shot_end / score / tag"""
    shots = shot_bounds(analysis, duration)
    if not shots:
        return []

    cap = _cap(video_path) if video_path else None
    cascade = _cascade() if cap is not None else None
    out = []
    total = len(shots)
    templates = []
    samples = {}
    tracker = continuity.Tracker() if cap is not None else None
    observations = {}
    lines, dialogue_status = [], "无音轨"
    if cap is not None and analysis.get("has_audio"):
        if progress_cb:
            progress_cb(58, "分析台词和行动线索…")
        lines, dialogue_status = narrative.dialogue(video_path)

    for k, (a, b, idx) in enumerate(shots):
        if progress_cb and (k % 5 == 0 or k == total - 1):
            progress_cb(60.0 + 14.0 * (k + 1) / total, "看镜头选素材…")

        if cap is None:
            # 没有视频（单元测试的假分析）：给中性分，保证流程能走完
            for i, r in enumerate(RATIOS):
                out.append({
                    "shot": idx, "start": round(a + (b - a) * r, 3),
                    "shot_end": round(b, 3), "score": 0.55,
                    "tag": "mid", "face": False,
                    "bright": 128.0, "sat": 60.0, "warm": 0.0,
                    "scale": 0.5, "scale_src": "guess", "size": "medium",
                    "cx": 0.5, "cy": 0.5,
                    "dir": 0, "dir_str": 0.0,
                })
            continue

        count = max(5, min(32, math.ceil((b-a)*5)))
        frames, repeated, trace = sequence_evidence.scan(cap, a, b, count, FEAT_W)
        if not frames:
            continue
        fx = narrative.effects(frames)
        evidence, boxes_by_time, previous = [], [], {}
        risks = continuity.transitions(frames)
        steps = min(len(frames)-1, max(4, math.ceil((b-a)*2)))
        keys = sorted({round(i*(len(frames)-1)/max(1, steps)) for i in range(steps+1)})
        observations[idx] = []
        for i, (t, frame) in enumerate(frames):
            detections = tracker.detect(frame, cascade)
            people = tracker.update(frame, detections, t, idx)
            boxes_by_time.append(detections)
            if repeated[i]:
                fx[i].add("疑似慢放")
            if "疑似擦除转场" in fx[i]:
                risks[i] = max(.8, risks[i])
            evidence.append(dict(at=t, pairs=narrative.relations(tracker.positions, previous),
                                 positions=tracker.positions, motion=None, effects=sorted(fx[i])))
            previous = tracker.positions
            key = min(keys, key=lambda k: abs(k-i))
            evidence[-1]["sample"] = key
            observations[idx].append((t, people, risks[i], (idx, key)))
        track, events = semantic.motion_track(frames, boxes_by_time, evidence)
        boxes, compositions = {}, {}
        for i in keys:
            t, frame = frames[i]
            samples[idx, i] = frame
            boxes[i] = _face_box(cascade, frame)
            compositions[i] = _composition(frame, templates)
        for i, (start, f1) in enumerate(frames):
            if start+.30 > b:
                continue
            key = min(keys, key=lambda k: abs(k-i))
            box, composition = boxes[key], compositions[key]
            f2 = frames[i+1][1] if i+1 < len(frames) else None
            score, tag, feats = _score(f1, f2, box)
            if box is not None:
                feats["cx"] = round(float(box[0] + box[2] / 2) / f1.shape[1], 3)
            out.append({
                "shot": idx, "start": round(start, 3), "shot_end": round(b, 3),
                "score": score, "tag": tag, "face": bool(box is not None),
                "composition": composition, "sample": (idx, key),
                "track": track, "events": events, "evidence": evidence, "trace": trace,
                "lines": lines, "dialogue_status": dialogue_status,
                **feats,
            })

    if cap is not None:
        try:
            cap.release()
        except Exception:
            pass
    if samples:
        try:
            impressions = {}
            scores = semantic.classify(samples, progress_cb, impressions)
        except Exception as exc:
            # ONNX Runtime 的 InvalidProtobuf 等加载错误不继承 RuntimeError。
            import logging
            logging.getLogger(__name__).warning("语义模型不可用，采用画面特征排镜：%s", exc)
        else:
            semantic.annotate(out, scores)
        for idx, track in observations.items():
            for i, (t, people, risk, key) in enumerate(track):
                visual = impressions.get(key, {})
                track[i] = (t, people, max(risk, max(0., visual.get("blend", 0))), visual)
        for c in out:
            c["observations"] = observations[c["shot"]]
            for row, sample in zip(c["evidence"], c["observations"]):
                row["interaction"] = sample[3].get("interaction")
            continuity.window(c, .4)
    return out


# ---------------- 槽位 ----------------

def make_slots(detail, bpm, target, per_beats, fps=25.0, style="综合"):
    """Anchor cuts to absolute beat times, rounding boundaries once to video frames."""
    step = 60 / max(30, float(bpm or 120))
    base = max(1, int(per_beats or 2))
    beats = [float(d.get("t", i * step)) for i, d in enumerate(detail)]
    while not beats or beats[-1] < target:
        beats.append(beats[-1] + step if beats else 0.0)
    last_frame = round(target * fps)
    slots = []
    start = 0
    i = 0
    while start < last_frame:
        d = detail[i] if i < len(detail) else {}
        window = detail[i:i + 4]
        strong = sum(b.get("level") == 2 for b in window)
        weak = sum(b.get("level") == 0 for b in window)
        energy = 2 if strong >= 2 else (0 if weak >= 2 else 1)
        count = base
        if not per_beats:
            if energy == 2 and d.get("level") == 2:
                count = 1
            elif energy == 0 or not slots or start > last_frame * 0.88:
                count = 3
            drive = d.get("drive", .5)
            if style == "运动" and (drive > .6 or energy == 2):
                count = 1
            elif style == "旅行":
                count = 2 if drive > .65 else 4
            elif style == "剧情" and drive < .6:
                count = max(count, 3)
        j = min(len(beats) - 1, i + count)
        end = min(last_frame, round(beats[j] * fps))
        if last_frame - end < 0.38 * fps or end <= start:
            end = last_frame
        slots.append({"len": (end - start) / fps, "level": d.get("level", 1),
                      "bar": bool(d.get("bar")), "beats": j - i, "energy": energy,
                      "at": start / fps})
        start, i = end, j
    return slots


def _overlap(a1, a2, b1, b2):
    return a1 < b2 - 1e-6 and b1 < a2 - 1e-6


# ---------------- 排镜 ----------------

def _available(candidates, used, need, cursor):
    """Slide a sampled window forward within its own shot to avoid used footage."""
    by_shot = {}
    for candidate in candidates:
        if "sample" in candidate:
            by_shot.setdefault(candidate["shot"], []).append(candidate)
    seen = set()
    for candidate in candidates:
        start = max(cursor, candidate["start"])
        for left, right in used.get(candidate["shot"], ()):
            if start + need <= left + 1e-6:
                break
            if start < right:
                start = right
        if start + need <= candidate["shot_end"] + 1e-6:
            if "sample" in candidate:
                key = candidate["shot"], start
                if key in seen:
                    continue
                seen.add(key)
                candidate = min(by_shot[key[0]], key=lambda c: abs(c["start"]-start))
            yield dict(candidate, start=start)


# ---------------- 镜头语言：故事曲线 ----------------

# 景别目标曲线：位置比例 → 该用的景别（0 远景 / 1 特写）
# 开场先给环境、中段一档档推进、高潮贴脸、收尾拉回来。
# 之前每格都独立挑「分数最高的那个」，镜头之间没有任何关系，
# 所以看起来像随机拼贴；有了这条曲线，前后才有「越剪越近」的走向。
STORY_CURVE = (
    (0.00, 0.28),
    (0.12, 0.34),
    (0.55, 0.58),
    (0.82, 0.82),
    (1.00, 0.34),
)

SIZE_CN = {"wide": "远景", "medium": "中景", "close": "近景"}


def _story_target(r):
    """位置比例 0–1 → 这一刻该用的景别"""
    r = max(0.0, min(1.0, float(r)))
    for (r0, v0), (r1, v1) in zip(STORY_CURVE, STORY_CURVE[1:]):
        if r <= r1 + 1e-9:
            t = (r - r0) / max(1e-6, r1 - r0)
            return v0 + (v1 - v0) * max(0.0, min(1.0, t))
    return STORY_CURVE[-1][1]


def plan_story(slots):
    """给每个槽位分配「想要的景别」和「段落能量」

    energy: 0 平静收尾 / 1 展开 / 2 高潮
    """
    n = max(1, len(slots))
    out = []
    for i, s in enumerate(slots):
        r = (i + 0.5) / n
        out.append({
            "want": round(_story_target(r), 3),
            "energy": 2 if 0.55 <= r < 0.86 else (1 if r < 0.55 else 0),
            "level": int(s.get("level", 1)),
        })
    return out


def _seam_cost(prev, cur, slot=None):
    """把 cur 接在 prev 后面要付的代价（0 最顺）

    这一项就是「逻辑」：
    - 景别别跳级（远景直接切特写会晕），强拍上允许跳，当作有意为之
    - 明暗别闪、冷暖别翻、饱和度别过山车
    - 运动方向别打架（一个左摇一个右摇，看着像被甩了一下）
    - 主体别从左半边突然蹦到右半边
    - 别连着用同一个镜头
    """
    if not prev:
        return 0.0

    cost = 0.0
    ps, cs = float(prev.get("scale", 0.5)), float(cur.get("scale", 0.5))

    jump = abs(cs - ps)
    strong = bool(slot and int(slot.get("level", 1)) >= 2)
    if jump > SIZE_JUMP:
        cost += 0.16 if strong else 0.34
    elif jump > SIZE_STEP:
        cost += 0.10

    db = abs(float(cur.get("bright", 128)) - float(prev.get("bright", 128)))
    if db > 42:
        cost += 0.22
    elif db > 26:
        cost += 0.10

    dw = abs(float(cur.get("warm", 0)) - float(prev.get("warm", 0)))
    if dw > 26:
        cost += 0.16
    elif dw > 16:
        cost += 0.07

    ds = abs(float(cur.get("sat", 60)) - float(prev.get("sat", 60)))
    if ds > 34:
        cost += 0.09

    cd, pd = int(cur.get("dir", 0)), int(prev.get("dir", 0))
    if cd and pd and cd == -pd:
        cost += 0.14

    if abs(float(cur.get("cx", 0.5)) - float(prev.get("cx", 0.5))) > 0.34:
        cost += 0.10

    if cur.get("face") and prev.get("face"):
        cost += 0.05

    if cur.get("shot") == prev.get("shot"):
        cost += 0.55

    return round(cost, 4)


def _place_len(p, slot):
    return min(float(slot["len"]), float(p["shot_end"]) - float(p["start"]))


def _list_cost(picks, slots):
    """整条片子的代价：接缝 + 每格贴合槽位的程度"""
    total = 0.0
    for k, p in enumerate(picks):
        gap = float(slots[k]["len"]) - float(p.get("len") or 0)
        if gap > 0.25:
            total += min(0.40, gap * 0.25)
        if k:
            total += _seam_cost(picks[k - 1], p, slots[k])
    return round(total, 4)


def _polish(picks, slots, rounds=6):
    """贪心排完再「换座位」

    相邻两格接得别扭时，把顺序调一下往往就好了——这是纯贪心做不到的，
    因为它每格只看当下最优，不会回头修正上一格造成的坑。
    只交换内容、重算长度，太短或放不下的直接跳过；总代价下降才接受。
    """
    if len(picks) < 2:
        return picks

    cur = [dict(p) for p in picks]
    best_cost = _list_cost(cur, slots)
    n = len(cur)

    for _ in range(rounds):
        improved = False
        for i in range(n - 1):
            for j in range(i + 1, n):
                a, b = cur[i], cur[j]
                nb = dict(b)
                nb["len"] = round(_place_len(b, slots[i]), 3)
                na = dict(a)
                na["len"] = round(_place_len(a, slots[j]), 3)
                if nb["len"] < 0.32 or na["len"] < 0.32:
                    continue
                trial = list(cur)
                trial[i], trial[j] = nb, na
                c = _list_cost(trial, slots)
                if c < best_cost - 1e-6:
                    cur, best_cost = trial, c
                    improved = True
        if not improved:
            break
    return cur


def _continuity(picks, candidate, slot, duration, progress):
    """结合原片先后关系、动作和近期机位，评估一次切换。"""
    position = candidate["start"] / duration
    value = -1.65 * abs(position - progress)
    # 给后续动作和人物反应留出空间，避免提前用掉结尾又折回。
    value -= 4.0 * max(0, position - progress - 0.045)
    if not picks:
        return value
    prev = picks[-1]
    gap = candidate["start"] - (prev["start"] + prev["len"])
    strong = slot["level"] == 2 or slot["bar"]
    value -= min(1.0, abs(gap) / duration * (1.3 if strong else 2.2))
    if gap < -0.05:
        value -= 0.55 if strong else 0.68
    elif gap <= 1.5:
        value += 0.12
        if prev["tag"] == "motion" and candidate["tag"] == "motion":
            value += 0.13
        if prev.get("face") and candidate.get("face"):
            value += 0.10
    key = candidate.get("composition")
    if key is not None:
        for distance, other in enumerate(reversed(picks[-6:]), 1):
            if other.get("composition") == key:
                value -= 0.85 / distance
                break
    return value


def arrange(cands, slots, mode="free", duration=0.0):
    """按槽位挑镜头

    mode="free"      按「分数 + 故事曲线 + 接缝顺不顺」挑，顺序自由打乱（真混剪）
    mode="sequence"  保留素材原顺序，只在原顺序里挑（保守）
    """
    if not cands or not slots:
        return []

    sequential = mode == "sequence"

    story = plan_story(slots)
    assigned = _assign_sizes(cands, story)
    pool = sorted(cands, key=lambda c: (-c["score"], c["start"]))

    # 全片几乎没有人脸（风景、产品、美食）时，「越剪越近」这条曲线不成立，
    # 硬套只会让画面忽远忽近；这时把曲线权重压低，主要靠接缝是否顺
    face_ratio = sum(1 for c in cands if c.get("face")) / max(1, len(cands))
    curve_w = 1.25 if face_ratio >= 0.15 else 0.22

    picks, used, recent = [], {}, []
    cursor = 0.0
    last_tag = None

    timeline = sum(slot["len"] for slot in slots)
    for idx, slot in enumerate(slots):
        need = float(slot["len"])
        want = SIZE_CENTER.get(assigned[idx] if idx < len(assigned) else "medium", 0.52)
        energy = slot.get("energy", story[idx]["energy"])
        best, best_val = None, -math.inf
        for c in _available(pool, used, need, cursor):
            if sequential:
                if best is None or c["start"] < best["start"]:
                    best = c
                continue
            val = float(c["score"]) + semantic.sync_score(c, slot)
            if slot.get("strategy") == "剧情" and picks and c["start"] < picks[-1]["start"]:
                val -= 1.25
            if slot.get("strategy") == "旅行" and c.get("size") == "wide":
                val += .3
            if slot.get("strategy") == "运动" and c["tag"] == "motion":
                val += .25
            if c["shot"] in used:
                val -= 0.35
            if duration:
                progress = slot.get("at", idx * timeline / len(slots)) / timeline
                if "phase" in slot and c.get("concept"):
                    progress = slot["position"]
                    val += semantic.preference(c, slot, picks, duration)
                val += _continuity(picks, c, slot, duration, progress)
            if picks and c["shot"] == picks[-1]["shot"]:
                val -= 0.60
            if c["shot"] in recent[-3:]:
                val -= 0.30
            if last_tag and c["tag"] == last_tag:
                val -= 0.08

            # 故事曲线：这一刻该用多大景别，差得越远越不行
            val -= abs(float(c.get("scale", 0.5)) - want) * curve_w
            # 段落能量：高潮配动感镜头，收尾配定镜
            if energy >= 2 and c["tag"] == "motion":
                val += 0.10
            if energy == 0 and c["tag"] == "static":
                val += 0.06

            # 接在上一镜后面顺不顺
            if picks:
                val -= _seam_cost(picks[-1], c, slot)

            if val > best_val:
                best_val, best = val, c

        if best is None:
            break
        if slot.get("can_split") and duration and not sequential:
            outside_section = abs(best["start"] / duration - slot["at"] / timeline) > 0.16
            skips_action = False
            if picks:
                previous_end = picks[-1]["start"] + picks[-1]["len"]
                gap = best["start"] - previous_end
                if gap > max(3, min(6, duration * 0.10)):
                    skips_action = any(previous_end <= c["start"] < best["start"]
                                       and c["tag"] == "motion" for c in pool)
            if outside_section or skips_action:
                break
        start = best["start"]
        picks.append(dict(best, len=need, level=slot["level"], bar=slot["bar"]))
        intervals = used.setdefault(best["shot"], [])
        intervals.append((start, start + need))
        intervals.sort()
        if sequential:
            cursor = start + need
        recent.append(best["shot"])
        last_tag = best["tag"]

    return picks


# ---------------- 接缝转场 ----------------

def _diff(f1, f2):
    from backend import pacing

    try:
        return {
            "dist": pacing.distance(pacing._hist(f1), pacing._hist(f2)),
            "dy": pacing._luma(f2) - pacing._luma(f1),
            "ds": pacing._sat(f2) - pacing._sat(f1),
        }
    except Exception:
        return None


def _pick_type(info, dur, recent, gap=0.0):
    """按画面差异挑类型，并用最近两个类型做冷却

    语义规则给出「同类候选」，再在候选里避开刚用过的两种，
    否则一段素材色彩差异都很大会被锁死成同一种转场。
    """
    light_alts = ("fadeblack", "fade", "smoothup")
    color_alts = ("circleopen", "radial", "pixelize", "hblur")
    big_alts = ("dissolve", "fade", "smoothleft", "diagtl")
    scale_alts = ("dissolve", "radial", "circleopen")

    def first_free(alts):
        for a in alts:
            if a not in recent[-2:]:
                return a
        return alts[0]

    # 景别跨了一大步：明暗可能没差，但「突然贴脸 / 突然拉远」会晕，
    # 这里要用一个能交代空间关系的过渡，而不是硬切
    if gap > SIZE_JUMP:
        return first_free(scale_alts), "景别跨了一大步"

    if info:
        dist = float(info.get("dist") or 0)
        dy = abs(float(info.get("dy") or 0))
        ds = abs(float(info.get("ds") or 0))
        if dy >= LIGHT_JUMP:
            return first_free(light_alts), f"明暗差 {dy:.0f}"
        if ds >= SAT_JUMP and dist >= 0.45:
            return first_free(color_alts), "颜色换了一整套"
        if dist >= BIG_DIST:
            return first_free(big_alts), "整幅画面换掉了"
        if dist < SAME_DIST and gap < SIZE_STEP:
            return "hard", "前后画面几乎没差"

    return first_free(TRANS_POOL), ""


def transition(a, b, info, recent):
    """Reserve visible transitions for motivated changes of place, scale or motion."""
    gap = b["start"]-a["start"]-a["len"]
    change = a.get("group") != b.get("group") or a["shot"] != b["shot"]
    scale = abs(a.get("scale", .5)-b.get("scale", .5))
    light = abs(info.get("dy", 0))
    dist = info.get("dist", 0)
    moving = a.get("tag") == b.get("tag") == "motion"
    if max(a.get("exit", 0), b.get("entry", 0)) >= .45:
        return "hard", "避开素材已有过渡", 0
    if abs(gap) < .06 or min(a["len"], b["len"]) < .85:
        return "hard", "保留连续动作", 0
    if recent and recent[-1] != "hard":
        return "hard", "避免连续特效", 0
    last = next((x for x in reversed(recent) if x != "hard"), None)
    if light > 42 or (change and dist > .55 and not moving):
        return ("fadeblack" if last == "fade" else "fade"), "缓和空间明暗变化", .38
    if b.get("role") == "收尾" and (change or dist > .18 or scale > .18):
        return ("dissolve" if last == "fade" else "fade"), "放缓节奏进入尾声", .42
    if moving and (change or scale > .25 or dist > .45):
        if b.get("role") == "高潮":
            return "hard", "让动作直接落在重拍", 0
        return ("smoothleft" if last == "hblur" and b.get("dir") == -1 else
                "fade" if last == "hblur" else "hblur"), "借运动衔接机位", .24
    if change and (dist > .25 or scale > .2 or abs(gap) > 1):
        return ("fade" if last == "dissolve" else "dissolve"), "交代时空变化", .32
    return "hard", "延续动作或视线", 0


def plan_seams(video_path, duration, picks):
    """给每处接缝定类型和时长（时长按强弱拍来）"""
    cap = _cap(video_path) if video_path else None
    if cap is None:
        # 没有画面可看就别臆造转场，全硬切，时长也才好算
        return [{"type": "hard", "duration": 0.0, "reason": "没有画面信息"}
                for _ in range(max(0, len(picks) - 1))]

    seams, recent = [], []

    for i in range(len(picks) - 1):
        a, b = picks[i], picks[i + 1]

        f1 = _frame_at(cap, min(duration, a["start"] + a["len"] - .05))
        f2 = _frame_at(cap, b["start"] + .05)
        info = _diff(f1, f2) if f1 is not None and f2 is not None else {}
        kind, why, dur = transition(a, b, info or {}, recent)
        if kind == "hard":
            seams.append(dict(type=kind, duration=0., reason=why))
            recent.append(kind)
            continue

        dur = min(dur, 0.35 * min(a["len"], b["len"]))
        if dur < 0.10:
            seams.append({"type": "hard", "duration": 0.0, "reason": "镜头太短"})
            recent.append("hard")
            continue
        if kind == "fadeblack" and dur < 0.24:
            kind, why = "fade", (why + "，太短改叠化") if why else "太短改叠化"

        seams.append({"type": kind, "duration": round(dur, 3),
                      "reason": why or "按节拍换镜"})
        recent.append(kind)

    if cap is not None:
        try:
            cap.release()
        except Exception:
            pass
    return seams


def _story_text(picks):
    """把实际用到的景别压成一句话：远景开场 → 中景展开 → 近景推高潮 → 远景收尾"""
    n = len(picks)
    if n < 4:
        return ""
    from collections import Counter

    def dom(seg):
        if not seg:
            return "medium"
        return Counter(p.get("size") or "medium" for p in seg).most_common(1)[0][0]

    a = picks[: max(1, int(n * 0.20))]
    b = picks[max(1, int(n * 0.20)): max(2, int(n * 0.55))]
    c = picks[max(2, int(n * 0.55)): max(3, int(n * 0.85))]
    d = picks[max(3, int(n * 0.85)):]
    parts = [f"{SIZE_CN.get(dom(a), '中景')}开场",
             f"{SIZE_CN.get(dom(b), '中景')}展开",
             f"{SIZE_CN.get(dom(c), '中景')}推高潮",
             f"{SIZE_CN.get(dom(d), '中景')}收尾"]

    # 相邻两段景别一样就别重复说了
    out = [parts[0]]
    for p in parts[1:]:
        if p[:2] != out[-1][:2]:
            out.append(p)

    if len(out) <= 1:
        # 全片一个景别：不是排坏了，是素材里确实只有这一种
        only = out[0][:2] if out else "中景"
        return f"{only}为主"
    return " → ".join(out)


# ---------------- 总装 ----------------

def build(analysis, intent, video_path, duration, beats_info=None, mode="free",
          progress_cb=None):
    """排一套混剪方案；排不出来返回 None，调用方走老逻辑兜底

    返回 {keep, seams, slots, meta}
    keep 是 **播放顺序**（不是时间顺序），渲染器按这个顺序切片拼接。
    """
    shots = shot_bounds(analysis, duration)
    if not shots:
        return None

    target = float(intent.get("target") or 0) or min(float(duration), 60.0)
    target = max(1.0, min(target, float(duration)))

    info = beats_info or {}
    bpm = float(info.get("bpm") or 0) or 120.0
    detail = list(info.get("detail") or [])
    if not detail:
        step = 60.0 / bpm
        detail = [{"t": round(i * step, 3), "level": 1, "bar": (i % 8 == 0)}
                  for i in range(int(duration / max(0.1, step)) + 2)]

    fps = float(analysis.get("fps") or 25)
    if abs(fps - round(fps)) < 0.05:
        fps = round(fps)
    from backend import recut
    context = analysis.get("_recut", {})
    cands = context.get("pool") or shot_pool(video_path, analysis, duration, progress_cb=progress_cb)
    context["pool"] = cands
    if not cands:
        return None

    style = semantic.strategy(cands) if mode != "sequence" else "综合"
    auto = video_path and mode != "sequence" and not intent.get("shot_beats")
    from backend import vision_director
    vision = None
    if video_path and mode != "sequence" and not intent.get("speed_zones"):
        if progress_cb:
            progress_cb(78, "查看全片分镜，制定剪辑方向…")
        vision = vision_director.brief(video_path, duration, target, intent, cands, info, context)
        if vision:
            style = vision["genre"]
    slots = (aesthetics.pace(detail, target, fps, style, (vision or {}).get("pace")) if auto else
             make_slots(detail, bpm, target, intent.get("shot_beats"), fps, style))
    aesthetics.prepare(cands)
    groups = recut.group_events(cands)
    continuity.link(cands)
    for slot in slots:
        slot["can_split"] = not auto and not intent.get("shot_beats") and slot["len"] >= 0.75
    if not slots:
        return None

    # If a long slot cannot fit, subdivide it on a beat and retry the remaining plan.
    while True:
        if mode != "sequence":
            semantic.soundtrack(slots, detail, style)
            semantic.direct(cands, slots, intent, duration)
            aesthetics.roles(slots)
        picks = arrange(cands, slots, mode=mode, duration=duration)
        if len(picks) == len(slots):
            break
        index = len(picks)
        slot = slots[index]
        start, end = slot["at"], slot["at"] + slot["len"]
        inside = [b for b in detail if start + 0.30 <= b["t"] <= end - 0.30]
        if not inside:
            if slot.get("can_split"):
                slot["can_split"] = False
                continue
            break
        beat = min(inside, key=lambda b: abs(b["t"] - (start + end) / 2))
        split = round(beat["t"] * fps) / fps
        slots[index:index + 1] = [
            dict(slot, len=split - start, can_split=False),
            dict(slot, at=split, len=end - split, level=beat["level"], bar=beat["bar"], can_split=False),
        ]
    if not picks:
        return None

    if mode != "sequence" and video_path and picks:
        # Retain only the feasible timeline if the source is too short.
        slots = slots[:len(picks)]
        seed = context.get("first", picks)
        issues = context.get("issues", ())
        if vision:
            if progress_cb:
                progress_cb(79, "为每个拍段选择原片画面…")
            vision_director.allocate(slots, duration, context)
        if auto and issues and len(seed) == len(slots) and info.get("detail"):
            revised = recut.retime(slots, detail, fps, issues, seed)
            semantic.soundtrack(revised, detail, style)
            semantic.direct(cands, revised, intent, duration)
            aesthetics.roles(revised)
            trial = recut.search(cands, revised, seed, duration, issues, fallback=[])
            if trial:
                slots, picks = revised, trial
            else:
                picks = recut.search(cands, slots, seed, duration, issues, fallback=picks)
        else:
            picks = recut.search(cands, slots, seed, duration, issues, fallback=picks)
        context.setdefault("first", picks)

    for pick, slot in zip(picks, slots):
        pick["role"] = slot.get("role")
    trans = intent.get("transition")
    if intent.get("speed_zones"):
        trans = {"on": False}
    if trans and (not trans.get("on") or trans.get("type") != "auto"):
        kind = trans.get("type") if trans.get("on") else "hard"
        if kind in (None, "none"):
            kind = "hard"
        seams = [{"type": kind, "duration": trans.get("duration") or 0.5, "reason": "指定转场"}
                 for _ in picks[1:]]
    else:
        seams = plan_seams(video_path, duration, picks)

    context["slots"] = slots
    report = None
    if vision:
        if progress_cb:
            progress_cb(80, "复核入选画面，选择每镜剪法…")
        automatic = not trans or (trans.get("on") and trans.get("type") == "auto")
        context["auto_motion"] = bool(automatic and not intent.get("motion")
            and abs(float(intent.get("speed") or 1)-1)<1e-6)
        report = vision_director.direct(video_path, picks, slots, context, seams,automatic)
    result = finalize(picks, slots, cands, duration, fps, mode, bpm, target, style, groups, seams)
    if result and report:
        context.setdefault("first_shots",report["shots"])
        for i,shot in enumerate(report["shots"]):
            shot["applied"] = seams[i-1]["type"] if i else "hard"
            if shot["cut"] != shot["applied"]:
                shot["constraint"] = seams[i-1]["reason"]
        result["meta"]["director"] = report
    elif result and context.get("vision_error"):
        result["meta"]["director"] = {"error":context["vision_error"]}
    return result


def finalize(picks, slots, cands, duration, fps, mode, bpm, target, style, groups, seams):
    keep = []
    for i, pick in enumerate(picks):
        start = pick["start"]
        end = start + pick["len"]
        if i < len(seams):
            seam = seams[i]
            # Only spend unused tail frames. Never take frames from the next selection.
            limit = min((p["start"] for p in picks if p["start"] >= end - 1e-6),
                        default=duration)
            spare = min(pick["shot_end"], limit) - end
            overlap = min(spare, seam["duration"], 0.4 * min(pick["len"], picks[i+1]["len"]))
            frames = math.floor(overlap * fps + 1e-6)
            if seam["type"] == "hard" or frames < 3:
                if seam["type"] != "hard":
                    seam.update(type="hard", reason="没有足够的过渡余量")
                seam["duration"] = 0.0
            else:
                seam["duration"] = frames / fps
                end += seam["duration"]
        keep.append([round(start, 6), round(end, 6)])

    if not keep:
        return None

    total = round(sum(p["len"] for p in picks), 2)
    kinds = [s["type"] for s in seams if s["type"] != "hard"]
    seams_cost = [_seam_cost(picks[i - 1], picks[i]) for i in range(1, len(picks))]
    meta = {
        "fps": fps,
        "mode": "sequence" if str(mode) == "sequence" else "free",
        "bpm": round(bpm, 1),
        "slots": len(picks),
        "avg_slot": round(sum(p["len"] for p in picks) / max(1, len(picks)), 2),
        "avg_score": round(sum(p["score"] for p in picks) / max(1, len(picks)), 3),
        "motion_shots": sum(1 for p in picks if p.get("tag") == "motion"),
        "transition_kinds": sorted(set(kinds)),
        "transition_count": len(kinds),
        "target": round(target, 1),
        "total": total,
        # 镜头语言：实际景别序列、跳级接缝数、平均接缝代价（越低越顺）
        "sizes": [p.get("size") or "medium" for p in picks],
        "size_jumps": sum(1 for x, y in zip(picks, picks[1:])
                       if abs(float(x.get("scale", 0.5)) - float(y.get("scale", 0.5))) > SIZE_JUMP),
        "avg_seam": round(sum(seams_cost) / max(1, len(seams_cost)), 3),
        "story": _story_text(picks),
        "strategy": style,
        "groups": groups,
        "dialogue": cands[0].get("dialogue_status"),
        "timing": [{"context": p.get("context"), "people": p.get("people", []), "cause": p.get("cause"),
                    "linked": p.get("linked"), "risk": p.get("risk"), "visual": p.get("visual"),
                    "dependency": p.get("dependency"), "phases": p.get("phases"),
                    "role": p.get("role"), "merit": p.get("merit"), "face": p.get("face"),
                    "group": p.get("group"), "at": s["at"], "mood": s.get("mood"), "accent": s.get("accent"),
                    "event": p.get("event"), "concept": p.get("concept")} for p, s in zip(picks, slots)],
        "outline": semantic.outline(picks, slots),
    }
    return {"keep": keep, "seams": seams, "slots": slots, "meta": meta}
