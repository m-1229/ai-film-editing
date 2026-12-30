"""Transparent editorial heuristics, calibrated against the current source."""
import math
import numpy as np


def pace(detail, target, fps, style, rhythm='适中'):
    """Find a beat-aligned duration curve with room to establish and resolve."""
    end = round(target*fps)
    grid = {round(d["t"]*fps): d for d in detail if 0 < d["t"] < target}
    grid[0] = detail[0] if detail else {}
    grid[end] = {}
    frames = sorted(grid)
    best = {0: (0, None)}
    for j, right in enumerate(frames[1:], 1):
        for i in range(j-1, -1, -1):
            left = frames[i]
            length = (right-left)/fps
            if length > 5 and i < j-1:
                break
            if left not in best:
                continue
            beat = grid[left]
            middle = (left+right)/(2*end)
            desired = {"运动": 2.05, "剧情": 2.65, "旅行": 3.1}.get(style, 2.35)
            desired *= {'舒展':1.20, '紧凑':.85}.get(rhythm, 1)
            desired *= 1.2 - .4*beat.get("drive", .5)
            if right == end:
                desired = max(2.65, desired)
            elif left == 0:
                desired = max(2.1, desired)
            elif .6 <= middle <= .83:
                desired *= .72
            cost = ((length-desired)/desired)**2 + .12
            cost += 3*max(0, (1.85 if right == end else 1.2)-length)**2
            cost -= .07*(beat.get("level") == 2) + .04*bool(beat.get("bar"))
            cost += best[left][0]
            if right not in best or cost < best[right][0]:
                best[right] = (cost, left)
    slots = []
    right = end
    while right:
        left = best[right][1]
        d = grid[left]
        slots.append(dict(at=left/fps, len=(right-left)/fps, level=d.get("level", 1),
                          bar=bool(d.get("bar")), energy=round(2*d.get("drive", .5)),
                          beats=sum(left <= f < right for f in frames)))
        right = left
    return slots[::-1]


def prepare(pool):
    sharp = max(1, float(np.percentile([c.get("sharp", 0) for c in pool], 80)))
    for c in pool:
        clarity = min(1, math.sqrt(c.get("sharp", 0)/sharp))
        exposure = min(1, max(0, min(c["bright"], 255-c["bright"])/55))
        subject = 1 if c.get("face") else .8 if c.get("concept") not in (None, "过场", "片头") else .25
        c["merit"] = round(.45*clarity + .25*exposure + .3*subject, 3)


def roles(slots):
    total = sum(s["len"] for s in slots)
    for s in slots:
        s["role"] = "展开"
    if len(slots) >= 3:
        def impact(s):
            mid = (s["at"]+.5*s["len"])/total
            return .3*s.get("drive", .5)+.08*s["level"]-abs(mid-.73)
        max(slots[1:-1], key=impact)["role"] = "高潮"
    slots[0]["role"] = "开头"
    if len(slots) > 1:
        slots[-1]["role"] = "收尾"


def value(c, slot, history):
    quality = c.get("merit", c["score"])
    t = c["start"]
    end = t+slot["len"]
    motion = [v for at, v in c.get("track", []) if t <= at < end]
    peak = max(motion, default=0)
    role = slot.get("role")
    score = quality
    if history and c.get("composition") is not None:
        if history[-1].get("composition") == c["composition"]:
            score -= .65
        if len(history) >= 2 and all(p["shot"] == c["shot"] for p in history[-2:]):
            score -= .45
    if role == "开头":
        score += quality + .45*bool(c.get("face")) + .55*max(motion[:3], default=0)
        if c.get("concept") in ("片头", "过场"):
            score -= 1
    elif role == "高潮":
        baseline = sum(motion)/max(1, len(motion))
        score += peak + .7*(peak-baseline) + .45*(c.get("concept") in ("对峙", "反应", "动作"))
    elif role == "收尾":
        tail = sum(motion[-2:])/max(1, len(motion[-2:]))
        score += .65*(peak-tail) + .35*(1-tail)
        score += .5*(c.get("size") == "wide" or c.get("concept") in ("反应", "环境", "倒地"))
        score -= .6*any(a < end < b for a, _, b, _ in c.get("events", []))
    return score


def assess(timing, activity, contrast, flag):
    """Use decoded visual changes away from cuts to check the intended arc."""
    means = [float(np.mean(v)) if v else 0 for v in activity]
    normal = max(1, float(np.median(means)))
    result = {}
    for i, t in enumerate(timing):
        role = t.get("role")
        if role not in ("开头", "高潮", "收尾") or not activity[i]:
            continue
        values = activity[i]
        third = max(1, len(values)//3)
        result[role] = dict(at=round(t["at"], 3), motion=round(means[i]/normal, 2),
                            contrast=round(float(np.mean(contrast[i])), 1))
        if role == "开头" and (np.mean(contrast[i]) < 14 or
                (np.mean(values[:third]) < normal*.3 and not t.get("face"))):
            flag(i, "开头对比度低或主体动势弱", 2)
        if role == "高潮" and np.percentile(values, 85) < normal*.8 and t.get("concept") not in ("反应", "对峙"):
            flag(i, "高潮缺少动作对比", 2)
        if role == "收尾" and np.mean(values[-third:]) > max(normal*1.5, np.mean(values[:third])*1.3):
            flag(i, "结尾运动仍在增强", 1)
    return result
