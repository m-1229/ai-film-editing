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

# 每个镜头内部取候选的位置（避开首尾，头部常有淡入/抖动）
RATIOS = (0.15, 0.38, 0.60, 0.82)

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
    """人脸分类器；OpenCV 里带的那份，取不到就算了"""
    try:
        import cv2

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

        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        faces = cascade.detectMultiScale(gray, scaleFactor=1.15, minNeighbors=4,
                                         minSize=(24, 24))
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


def shot_pool(video_path, analysis, duration, progress_cb=None):
    """候选窗口列表：每个 dict 带 shot / start / shot_end / score / tag"""
    shots = shot_bounds(analysis, duration)
    if not shots:
        return []

    cap = _cap(video_path) if video_path else None
    cascade = _cascade() if cap is not None else None
    out = []
    total = len(shots)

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

        box = _face_box(cascade, _frame_at(cap, a + (b - a) * 0.3))

        frames = []
        for r in RATIOS:
            start = a + (b - a) * r
            if start + 0.30 > b:
                frames.append((start, None))
                continue
            frames.append((start, _frame_at(cap, start)))

        for i, (start, f1) in enumerate(frames):
            if f1 is None:
                continue
            # 用相邻候选帧估运动量：省一半取帧
            nxt = frames[i + 1][1] if i + 1 < len(frames) else None
            prv = frames[i - 1][1] if i > 0 else None
            f2 = nxt if nxt is not None else prv
            score, tag, feats = _score(f1, f2, box)
            out.append({
                "shot": idx, "start": round(start, 3), "shot_end": round(b, 3),
                "score": score, "tag": tag, "face": bool(box is not None),
                **feats,
            })

    if cap is not None:
        try:
            cap.release()
        except Exception:
            pass
    return out


# ---------------- 槽位 ----------------

def make_slots(detail, bpm, target, per_beats):
    """把节拍拆成槽位：小节首拍 2×、强拍 1×、弱拍 0.5×，形成疏密"""
    step = 60.0 / max(30.0, float(bpm or 120.0))
    base = max(1, int(per_beats or 2))

    slots, total, i = [], 0.0, 0
    while total < target - 1e-6 and len(slots) < 2000:
        d = detail[i] if i < len(detail) else {"level": 1, "bar": False}
        level = int(d.get("level", 1))
        bar = bool(d.get("bar"))

        if bar and i > 0:
            beats = min(8, base * 2)
        elif level >= 2:
            beats = base
        elif level == 0:
            beats = max(1, base // 2)
        else:
            beats = base

        length = max(0.4, min(8.0, beats * step))
        if total + length > target:
            length = max(0.4, target - total)
        slots.append({"len": round(length, 3), "level": level,
                      "bar": bar, "beats": beats})
        total += length
        i += 1

    return slots


def _overlap(a1, a2, b1, b2):
    return a1 < b2 - 1e-6 and b1 < a2 - 1e-6


# ---------------- 排镜 ----------------

def _arrange_sequential(cands, slots):
    """保持素材原顺序：从头往后挑，不回头

    素材用尽（走到末尾）才允许回头复用，避免成片短一截。
    """
    pool = sorted(cands, key=lambda c: (c["start"], c["shot"]))
    picks, used = [], []
    cursor = 0

    for slot in slots:
        need = float(slot["len"])
        chosen = None

        for relax in (0, 1):
            i = 0 if relax else cursor
            while i < len(pool):
                c = pool[i]
                span = min(need, c["shot_end"] - c["start"])
                if span <= 0.30:
                    i += 1
                    continue
                if relax == 0 and any(
                        _overlap(c["start"], c["start"] + span, s, e) for s, e in used):
                    i += 1
                    continue
                chosen = (i, c, span)
                break
            if chosen:
                break

        if not chosen:
            break

        i, c, span = chosen
        cursor = max(cursor, i + 1)
        picks.append({
            "shot": c["shot"],
            "start": round(c["start"], 3),
            "shot_end": round(c["shot_end"], 3),
            "len": round(span, 3),
            "level": int(slot["level"]),
            "bar": bool(slot["bar"]),
            "score": c["score"],
            "tag": c["tag"],
        })
        used.append((c["start"], c["start"] + span))

    return picks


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


def arrange(cands, slots, mode="free", duration=0.0):
    """按槽位挑镜头

    mode="free"      按「分数 + 故事曲线 + 接缝顺不顺」挑，顺序自由打乱（真混剪）
    mode="sequence"  保留素材原顺序，只在原顺序里挑（保守）
    """
    if not cands or not slots:
        return []

    if str(mode) == "sequence":
        return _arrange_sequential(cands, slots)

    story = plan_story(slots)
    assigned = _assign_sizes(cands, story)
    pool = sorted(cands, key=lambda c: (-c["score"], c["start"]))

    # 全片几乎没有人脸（风景、产品、美食）时，「越剪越近」这条曲线不成立，
    # 硬套只会让画面忽远忽近；这时把曲线权重压低，主要靠接缝是否顺
    face_ratio = sum(1 for c in cands if c.get("face")) / max(1, len(cands))
    curve_w = 0.55 if face_ratio >= 0.15 else 0.22

    picks, used, recent = [], [], []
    last_tag = None

    for idx, slot in enumerate(slots):
        need = float(slot["len"])
        want = SIZE_CENTER.get(assigned[idx] if idx < len(assigned) else "medium", 0.52)
        energy = story[idx]["energy"]
        best, best_val = None, -1e9

        for c in pool:
            span = min(need, c["shot_end"] - c["start"])
            if span <= 0.30:
                continue

            conflict = any(_overlap(c["start"], c["start"] + span, s, e)
                           for s, e in used)
            reused = any(abs(c["start"] - s) < 0.05 for s, _ in used)

            val = float(c["score"])
            if reused:
                # 同一个入点反复出现，观感上就是「这段刚才看过」
                val -= 0.70
            if picks and c["shot"] == picks[-1]["shot"]:
                val -= 0.60
            if c["shot"] in recent[-3:]:
                val -= 0.30
            if conflict:
                val -= 0.45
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

            if span < need * 0.75:
                # 镜头尾部放不下整格，会把成片越排越短，优先挑放得下的
                val -= 0.28

            if val > best_val:
                best_val, best = val, c

        if best is None:
            continue

        span = min(need, best["shot_end"] - best["start"])
        if span <= 0.30:
            continue
        p = dict(best)
        p.update({"start": round(best["start"], 3),
                  "shot_end": round(best["shot_end"], 3),
                  "len": round(span, 3),
                  "level": int(slot["level"]),
                  "bar": bool(slot["bar"]),
                  "score": best["score"]})
        picks.append(p)
        used.append((best["start"], best["start"] + span))
        recent.append(best["shot"])
        last_tag = best["tag"]

    return _polish(picks, slots)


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

        if a["shot"] == b["shot"]:
            seams.append({"type": "hard", "duration": 0.0, "reason": "同一镜头内复用"})
            recent.append("hard")
            continue

        info = None
        if cap is not None:
            f1 = _frame_at(cap, min(duration, a["start"] + a["len"] - 0.05))
            f2 = _frame_at(cap, b["start"] + 0.05)
            if f1 is not None and f2 is not None:
                info = _diff(f1, f2)

        level = int(b.get("level", 1))
        dur = 0.12 if level >= 2 else (0.18 if level == 0 else 0.16)
        if b.get("bar"):
            dur = 0.24

        gap = abs(float(b.get("scale", 0.5)) - float(a.get("scale", 0.5)))
        kind, why = _pick_type(info, dur, recent, gap=gap)
        if kind == "hard":
            seams.append({"type": "hard", "duration": 0.0, "reason": why or "硬切"})
            recent.append("hard")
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
        return f"{only}为主（素材里没有别的景别可推）"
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
    per = int(intent.get("shot_beats") or 2)

    info = beats_info or {}
    bpm = float(info.get("bpm") or 0) or 120.0
    detail = list(info.get("detail") or [])
    if not detail:
        step = 60.0 / bpm
        detail = [{"t": round(i * step, 3), "level": 1, "bar": (i % 8 == 0)}
                  for i in range(int(duration / max(0.1, step)) + 2)]

    slots = make_slots(detail, bpm, target, per)
    if not slots:
        return None

    cands = shot_pool(video_path, analysis, duration, progress_cb=progress_cb)
    if not cands:
        return None

    picks = arrange(cands, slots, mode=mode, duration=duration)
    if not picks:
        return None

    seams = plan_seams(video_path, duration, picks)

    # 每段多切「下一处转场的时长」：xfade 叠完，总长正好等于槽位之和
    keep = []
    for i, p in enumerate(picks):
        extra = float(seams[i]["duration"]) if i < len(seams) else 0.0
        end = min(p["start"] + p["len"] + extra, p["shot_end"], float(duration))
        if end - p["start"] < 0.30:
            continue
        keep.append([round(p["start"], 3), round(end, 3)])

    if not keep:
        return None

    total = round(sum(p["len"] for p in picks), 2)
    kinds = [s["type"] for s in seams if s["type"] != "hard"]
    seams_cost = [_seam_cost(picks[i - 1], picks[i]) for i in range(1, len(picks))]
    meta = {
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
    }
    return {"keep": keep, "seams": seams, "slots": slots, "meta": meta}
