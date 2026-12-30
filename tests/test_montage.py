# -*- coding: utf-8 -*-
"""混剪排镜的镜头语言测试（纯逻辑，不碰视频）

核心要证明的一件事：排出来的镜头前后**有关系**，不是按分数随机拼。
用同一批候选分别喂给「老逻辑（纯分数贪心）」和「新逻辑（景别曲线 + 接缝代价）」，
比景别跳级数、平均接缝代价、同源相邻数。
"""

import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend import montage  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, detail=""):
    if cond:
        PASS.append(name)
        print(f"  [OK]   {name}")
    else:
        FAIL.append(f"{name} :: {detail}")
        print(f"  [FAIL] {name}  {detail}")


# ---------------- 造候选 ----------------

# 三档景别的典型特征：远景偏暗偏冷、特写偏亮偏暖，而且摇镜方向相反
PROFILES = {
    "wide": {"scale": 0.15, "bright": 86.0, "warm": -9.0, "sat": 42.0,
             "cx": 0.36, "dir": 1, "size": "wide"},
    "medium": {"scale": 0.50, "bright": 128.0, "warm": 1.0, "sat": 58.0,
               "cx": 0.50, "dir": 0, "size": "medium"},
    "close": {"scale": 0.82, "bright": 176.0, "warm": 15.0, "sat": 74.0,
              "cx": 0.63, "dir": -1, "size": "close"},
}


def make_cands(shots=12, seed=7):
    """每个镜头给三档景别各一个候选，分数随机排高低

    真实素材也是这样：同一个镜头里「最好看的那一秒」落在哪个景别是随机的。
    老逻辑只认分数，于是被这份随机牵着走，前后景别就乱了。
    """
    import random

    rnd = random.Random(seed)
    out = []
    for s in range(shots):
        base = s * 4.0
        order = ["wide", "medium", "close"]
        rnd.shuffle(order)
        tops = {"wide": 0.90, "medium": 0.86, "close": 0.82}
        for k, name in enumerate(order):
            prof = PROFILES[name]
            score = [tops[order[0]], 0.70, 0.64][min(k, 2)]
            out.append({
                "shot": s,
                "start": round(base + 0.4 + k * 1.0, 3),
                "shot_end": round(base + 4.0, 3),
                "score": round(score, 3),
                "tag": "mid" if name != "close" else "motion",
                "face": name == "close",
                **prof,
            })
    return out


def make_slots(n=60, length=0.5):
    return [{"len": length, "level": (2 if i % 4 == 0 else 1),
             "bar": (i % 16 == 0), "beats": 1} for i in range(n)]


# ---------------- 老逻辑（照抄改造前的 arrange，用来对照） ----------------

def legacy_arrange(cands, slots):
    pool = sorted(cands, key=lambda c: (-c["score"], c["start"]))
    picks, used, recent = [], [], []
    last_tag = None
    for slot in slots:
        need = float(slot["len"])
        best, bv = None, -1e9
        for c in pool:
            span = min(need, c["shot_end"] - c["start"])
            if span <= 0.30:
                continue
            conflict = any(montage._overlap(c["start"], c["start"] + span, s, e)
                           for s, e in used)
            reused = any(abs(c["start"] - s) < 0.05 for s, _ in used)
            val = float(c["score"])
            if reused:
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
                val -= 0.28
            if val > bv:
                bv, best = val, c
        if best is None:
            continue
        span = min(need, best["shot_end"] - best["start"])
        p = dict(best)
        p.update({"len": round(span, 3), "level": slot["level"],
                  "bar": slot["bar"]})
        picks.append(p)
        used.append((best["start"], best["start"] + span))
        recent.append(best["shot"])
        last_tag = best["tag"]
    return picks


# ---------------- 指标 ----------------

def jumps(picks):
    """跨一大步（远景直接切特写）的接缝数"""
    return sum(1 for a, b in zip(picks, picks[1:])
               if abs(float(a["scale"]) - float(b["scale"])) > montage.SIZE_JUMP)


def avg_seam(picks):
    v = [montage._seam_cost(a, b) for a, b in zip(picks, picks[1:])]
    return round(sum(v) / max(1, len(v)), 3)


def same_shot_adjacent(picks):
    return sum(1 for a, b in zip(picks, picks[1:]) if a["shot"] == b["shot"])


def mean_scale(picks):
    return sum(float(p["scale"]) for p in picks) / max(1, len(picks))


# ---------------- 用例 ----------------

def main():
    import numpy as np
    from backend import semantic

    candidates = [
        dict(shot=0, start=2, score=0.7, tag="motion", face=False),
        dict(shot=1, start=12, score=0.7, tag="static", face=True),
        dict(shot=2, start=16, score=0.8, tag="motion", face=False),
    ]
    semantic.annotate(candidates, {
        0: {"演奏": 0.28}, 1: {"枪战": 0.27, "对峙": 0.21}, 2: {"枪战": 0.28},
    })
    check("静态人物画面不误当作枪战高潮", candidates[1]["concept"] == "反应")
    slots = [dict(at=i, len=1, level=2) for i in range(20)]
    semantic.direct(candidates, slots, {}, 20)
    check("动作镜头对齐高潮强拍", slots[15].get("anchor_shot") == 2)
    semantic.direct(candidates, slots, {"raw": "最后突出演奏"}, 20)
    check("指定演奏结尾后重排高潮", slots[17].get("anchor_shot") == 0
          and sum("anchor_shot" in s for s in slots) == 1)

    templates = []
    detector = montage._cascade()
    check("本地人脸检测器可加载", detector is not None)
    image = np.zeros((90, 160, 3), np.uint8)
    image[:, :80] = 120
    original = montage._composition(image, templates)
    check("小幅曝光变化仍认作同一构图", montage._composition(image + 15, templates) == original)
    check("左右主体反转区分机位", montage._composition(image[:, ::-1], templates) != original)
    prev = dict(start=10, len=1, tag="motion", composition=1)
    following = dict(start=11, tag="motion", composition=2)
    slot = {"level": 1, "bar": False}
    score = montage._continuity([prev], following, slot, 50, 0.22)
    check("动作延续优于倒放顺序", score > montage._continuity(
        [prev], dict(following, start=9), slot, 50, 0.22))
    check("短时间内减少重复构图", score > montage._continuity(
        [prev], dict(following, composition=1), slot, 50, 0.22))
    # 长镜头只能落在动作之后，拆为两个节拍才能留下中间的动作。
    shots = [dict(shot=i, start=start, shot_end=end, score=0.8, tag=tag)
             for i, (start, end, tag) in enumerate([
                 (0, 1, "mid"), (4, 4.6, "motion"), (8, 9, "mid")])]
    flexible = [dict(at=i, len=1, level=1, bar=False, can_split=True) for i in range(2)]
    check("跨过短动作时请求拆拍", len(montage.arrange(shots, flexible, duration=16)) == 1)
    flexible[1]["can_split"] = False
    check("保留用户指定的拍数", len(montage.arrange(shots, flexible, duration=16)) == 2)
    beats = [{"t": 0.348 + i * 0.418, "bar": i % 4 == 0, "level": i % 3}
             for i in range(100)]
    fixture = {"fps": 23.976, "scenes": [{"start": k * 2.5} for k in range(1, 20)]}
    for mode in ("sequence", "free"):
        result = montage.build(fixture, {"target": 20, "transition": {"on": True, "type": "fade"}},
                               None, 50, {"bpm": 143.6, "detail": beats}, mode)
        windows = result["keep"]
        ordered = sorted(windows)
        check(mode + " 转场余量也不能重复取帧",
              all(a[1] <= b[0] + 1e-6 for a, b in zip(ordered, ordered[1:])))
        if mode == "sequence":
            check("顺剪不回头", ordered == windows)
        cursor = 0
        errors = []
        for (start, end), seam in zip(windows, result["seams"]):
            cursor += end - start - seam["duration"]
            errors.append(min(abs(cursor - beat["t"]) for beat in beats))
        cursor += windows[-1][1] - windows[-1][0]
        check(mode + " 成片达到20秒", abs(cursor - 20) < 0.001, cursor)
        check(mode + " 每个接缝都在拍点半帧内", max(errors) < 0.021, max(errors))
    cands = make_cands()
    slots = make_slots()

    print("== 1. 故事曲线 ==")
    story = montage.plan_story(slots)
    wants = [s["want"] for s in story]
    check("开场景别最小", wants[0] == min(wants), wants[:3])
    peak = wants.index(max(wants)) / len(wants)
    check("高潮落在 55%–86% 之间", 0.55 <= peak <= 0.86,
          f"max={max(wants):.2f} at {peak:.0%}")
    check("收尾拉回来", wants[-1] < wants[-3], (wants[-3], wants[-1]))
    check("能量分段正确",
          story[0]["energy"] == 1 and story[36]["energy"] == 2
          and story[-1]["energy"] == 0,
          f"{story[0]['energy']}/{story[36]['energy']}/{story[-1]['energy']}")

    print("\n== 2. 新排法 vs 老排法 ==")
    new = montage.arrange(cands, slots, mode="free")
    old = legacy_arrange(cands, slots)

    check("两套都排满了", len(new) == len(slots) and len(old) == len(slots),
          (len(new), len(old)))

    jn, jo = jumps(new), jumps(old)
    check("景别跳级明显减少", jn <= max(2, jo // 2), f"新 {jn} / 老 {jo}")
    check("老逻辑确实会乱跳（对照有效）", jo >= 6, jo)

    sn, so = avg_seam(new), avg_seam(old)
    check("平均接缝代价更低", sn < so * 0.65, f"新 {sn} / 老 {so}")

    check("同一个镜头不连着出现", same_shot_adjacent(new) == 0,
          same_shot_adjacent(new))

    print("\n== 3. 排出来的走向 ==")
    head = mean_scale(new[:6])
    mid = mean_scale(new[30:48])
    tail = mean_scale(new[-4:])
    check("中后段比开场更近", mid > head + 0.08, f"开场 {head:.2f} / 高潮 {mid:.2f}")
    check("收尾比高潮松回来", tail < mid - 0.05, f"高潮 {mid:.2f} / 收尾 {tail:.2f}")

    seq = [p["size"] for p in new]
    check("远景主要出现在开头", seq[0] in ("wide", "medium"), seq[:4])
    check("高潮段以近景为主", seq[34:44].count("close") >= 5, seq[34:44])

    print("\n== 4. 接缝代价的细节 ==")
    w = {"shot": 0, "scale": 0.15, "bright": 86, "warm": -9, "sat": 42,
         "cx": 0.36, "dir": 1, "face": False}
    c = {"shot": 1, "scale": 0.82, "bright": 176, "warm": 15, "sat": 74,
         "cx": 0.63, "dir": -1, "face": True}
    m = {"shot": 2, "scale": 0.50, "bright": 128, "warm": 1, "sat": 58,
         "cx": 0.50, "dir": 0, "face": False}

    check("远景直接切特写代价高", montage._seam_cost(w, c) > 0.6,
          montage._seam_cost(w, c))
    check("走中景过渡代价低", montage._seam_cost(w, m) <= 0.22,
          montage._seam_cost(w, m))
    check("过渡比直切便宜一半以上",
          montage._seam_cost(w, m) < montage._seam_cost(w, c) * 0.5,
          (montage._seam_cost(w, m), montage._seam_cost(w, c)))
    check("强拍上跳级罚得轻", montage._seam_cost(w, c, {"level": 2})
          < montage._seam_cost(w, c, {"level": 1}),
          (montage._seam_cost(w, c, {"level": 2}),
           montage._seam_cost(w, c, {"level": 1})))
    check("同一个镜头相接代价高",
          montage._seam_cost(w, dict(w)) >= 0.55, montage._seam_cost(w, dict(w)))
    same = dict(m)
    same.update({"shot": 5, "bright": 128.0, "warm": 1.0, "sat": 58.0,
                 "scale": 0.52, "cx": 0.49, "dir": 0, "face": False})
    check("相近镜头代价接近 0", montage._seam_cost(m, same) < 0.02,
          montage._seam_cost(m, same))

    print("\n== 5. 换座位（_polish）真的会改 ==")
    shuffled = list(new)
    cost_before = montage._list_cost(shuffled, slots)
    polished = montage._polish(shuffled, slots)
    cost_after = montage._list_cost(polished, slots)
    check("优化后代价不上升", cost_after <= cost_before + 1e-6,
          f"{cost_before} → {cost_after}")
    check("换完还是那么多格", len(polished) == len(new), len(polished))

    print("\n== 6. 一句话说清走向 ==")
    fake = ([{"size": "wide"}] * 4 + [{"size": "medium"}] * 8
            + [{"size": "close"}] * 6 + [{"size": "wide"}] * 3)
    txt = montage._story_text(fake)
    check("能说出四段走向", "→" in txt and txt.count("→") >= 2, txt)
    check("不重复相邻同景别", "中景展开 → 中景" not in txt, txt)
    check("太短就不硬说", montage._story_text([{"size": "wide"}] * 3) == "", "")

    print(f"\n通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    for f in FAIL:
        print("  ✗ " + f)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        sys.exit(2)
