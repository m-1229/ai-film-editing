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


def _has_face(cascade, frame):
    if cascade is None or frame is None:
        return False
    try:
        import cv2

        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        faces = cascade.detectMultiScale(gray, scaleFactor=1.15, minNeighbors=4,
                                         minSize=(24, 24))
        return len(faces) > 0
    except Exception:
        return False


def _score(f1, f2, face):
    """一组候选的分数（0–1）与标签"""
    import cv2
    import numpy as np

    g1 = cv2.cvtColor(f1, cv2.COLOR_BGR2GRAY)
    sharp = float(cv2.Laplacian(g1, cv2.CV_64F).var())
    bright = float(g1.mean())
    sat = float(cv2.cvtColor(f1, cv2.COLOR_BGR2HSV)[:, :, 1].mean())

    motion = 0.0
    if f2 is not None:
        g2 = cv2.cvtColor(f2, cv2.COLOR_BGR2GRAY)
        motion = float(cv2.absdiff(g1, g2).mean())

    sharp_n = min(1.0, math.log1p(sharp) / math.log1p(320.0))
    motion_n = min(1.0, motion / 18.0)
    bright_n = max(0.0, 1.0 - abs(bright - 132.0) / 110.0)
    sat_n = min(1.0, sat / 110.0)

    score = (0.34 * sharp_n + 0.30 * motion_n + 0.16 * bright_n
             + 0.08 * sat_n + (0.12 if face else 0.0))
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
                })
            continue

        face = False
        f0 = _frame_at(cap, a + (b - a) * 0.3)
        if f0 is not None:
            face = _has_face(cascade, f0)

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
            score, tag, feats = _score(f1, f2, face)
            out.append({
                "shot": idx, "start": round(start, 3), "shot_end": round(b, 3),
                "score": score, "tag": tag, "face": bool(face),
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


def arrange(cands, slots, mode="free", duration=0.0):
    """按槽位挑镜头

    mode="free"      按分数优先，顺序完全打乱（真混剪）
    mode="sequence"  保留素材原顺序，只在原顺序里挑（保守）
    """
    if not cands or not slots:
        return []

    if str(mode) == "sequence":
        return _arrange_sequential(cands, slots)

    pool = sorted(cands, key=lambda c: (-c["score"], c["start"]))

    picks, used, recent = [], [], []
    last_tag = None

    for slot in slots:
        need = float(slot["len"])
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
            if slot["level"] >= 2 and c["tag"] == "motion":
                val += 0.10
            if slot["level"] == 0 and c["tag"] != "motion":
                val += 0.06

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
        picks.append({
            "shot": best["shot"],
            "start": round(best["start"], 3),
            "shot_end": round(best["shot_end"], 3),
            "len": round(span, 3),
            "level": int(slot["level"]),
            "bar": bool(slot["bar"]),
            "score": best["score"],
            "tag": best["tag"],
        })
        used.append((best["start"], best["start"] + span))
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


def _pick_type(info, dur, recent):
    """按画面差异挑类型，并用最近两个类型做冷却

    语义规则给出「同类候选」，再在候选里避开刚用过的两种，
    否则一段素材色彩差异都很大会被锁死成同一种转场。
    """
    light_alts = ("fadeblack", "fade", "smoothup")
    color_alts = ("circleopen", "radial", "pixelize", "hblur")
    big_alts = ("dissolve", "fade", "smoothleft", "diagtl")

    def first_free(alts):
        for a in alts:
            if a not in recent[-2:]:
                return a
        return alts[0]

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
        if dist < SAME_DIST:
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

        kind, why = _pick_type(info, dur, recent)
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
    }
    return {"keep": keep, "seams": seams, "slots": slots, "meta": meta}
