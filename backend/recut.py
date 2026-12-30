"""Event continuity, bounded whole-timeline search and decoded-frame review."""
import heapq
import math
from pathlib import Path
from tempfile import TemporaryDirectory

import cv2
import numpy as np

from backend import semantic, aesthetics, continuity, narrative, vision_director, sequence_evidence


def action(issue):
    if issue.get("action"):
        return issue["action"]
    if issue.get("visual"):
        return issue["reason"].split("：")[0]
    if issue["reason"] in ("动作峰值后立即切走","原片台词画面被截断","结尾运动仍在增强","高潮缺少动作对比"):
        return "延长"
    return "换镜"


def group_events(candidates):
    """Link adjacent samples with compatible subjects, color and motion."""
    previous = None
    index = 0
    for c in sorted(candidates, key=lambda x: x["start"]):
        label = c.get("concept")
        family = next((i for i, labels in enumerate((
            semantic.ACTIONS | {"行进", "倒地"},
            {"人物", "对话", "对峙", "反应", "人群"},
            {"自然", "环境"},
        )) if label in labels), label)
        if previous:
            p, old = previous
            different = c["shot"] != p["shot"]
            color = abs(c["warm"]-p["warm"]) + abs(c["bright"]-p["bright"])
            shared = family is not None and old == family
            continuing = (p["tag"] == c["tag"] == "motion" and
                          p.get("dir") == c.get("dir") and color < 30)
            if (c["start"] - p["shot_end"] > .5 or color > 65 or
                    (different and not (shared or continuing)) or
                    (not shared and color > 32 and c.get("sample") != p.get("sample"))):
                index += 1
        c["group"] = index
        previous = c, family
    return index + 1 if candidates else 0


def retime(slots, detail, fps, issues, seed):
    """Move a boundary to a nearby beat, sharing time between adjacent shots."""
    revised = [dict(s) for s in slots]
    changed = set()
    for issue in sorted(issues, key=lambda x: (not x.get("visual"),-x.get("cost", 1))):
        i = issue["index"]
        if i in changed or i >= len(seed):
            continue
        op = action(issue)
        if op not in ("延长","缩短"):
            continue
        extend = op=="延长"
        options = []
        for j in (i, i+1):
            if j <= 0 or j >= len(revised) or changed.intersection((j-1,j)):
                continue
            left, right = revised[j-1:j+1]
            for beat in detail:
                at = round(beat["t"]*fps)/fps
                delta = at-right["at"]
                if abs(delta) < .05 or abs(delta) > 1.15:
                    continue
                new_a, new_b = at-left["at"], right["len"]-delta
                if min(new_a, new_b) < 1.05 or max(new_a,new_b) > 4.8:
                    continue
                if j == len(revised)-1 and new_b < 1.8:
                    continue
                gain = delta if j == i+1 else -delta
                if (gain>0)!=extend:
                    continue
                value = .2*beat.get("level", 1) - .35*abs(delta)
                value += .9 if (gain > 0) == extend else -.4
                if j == i+1 and extend:
                    value += .3
                end = seed[j-1]["start"]+new_a
                if any(narrative.bisects(line, end) for line in seed[j-1].get("lines", ())):
                    value -= 1.4
                if any(a < end < b for a,_,b,_ in seed[j-1].get("events", ())):
                    value -= .4
                options.append((value, j, beat, at, new_a, new_b))
        if options:
            _,j,beat,at,a,b = max(options, key=lambda item: item[0])
            revised[j-1]["len"] = a
            revised[j].update(at=at, len=b, level=beat.get("level",1), bar=bool(beat.get("bar")))
            changed.update((j-1,j))
        elif extend:
            # Borrow one beat from a more distant shot without creating a flash cut.
            grid = sorted((round(d["t"]*fps), k) for k,d in enumerate(detail))
            for direction in (1, -1):
                j = i+1 if direction == 1 else i
                moves = {}
                while 0 < j < len(slots) and abs(j-i) <= 4:
                    if changed.intersection((j-1,j)):
                        break
                    old = round(revised[j]["at"]*fps)
                    choices = [(abs(f-old), f,k) for f,k in grid if 0 < (f-old)*direction <= fps*1.15]
                    if not choices:
                        break
                    _, f,k = min(choices)
                    moves[j] = (f/fps, detail[k])
                    bounds = [moves.get(q,(s["at"],))[0] for q,s in enumerate(revised)]
                    bounds.append(revised[-1]["at"]+revised[-1]["len"])
                    lengths = [b-a for a,b in zip(bounds,bounds[1:])]
                    affected = range(min(moves)-1,max(moves)+1)
                    if all((1.8 if q == len(slots)-1 else 1.05) <= lengths[q] <= 4.8
                           for q in affected):
                        for q in affected:
                            revised[q].update(at=bounds[q], len=lengths[q])
                            if q in moves:
                                beat = moves[q][1]
                                revised[q].update(level=beat.get("level",1),bar=bool(beat.get("bar")))
                        changed.update(affected)
                        break
                    j += direction
                if i in changed:
                    break
    for slot in revised:
        slot["beats"] = sum(slot["at"]-.5/fps <= d["t"] < slot["at"]+slot["len"]-.5/fps
                            for d in detail)
    return revised


def search(pool, slots, seed, duration, issues=(), fallback=None):
    """Keep several complete prefixes alive, including a feasible baseline."""
    from backend import montage
    if not seed or len(seed) != len(slots):
        return fallback if fallback is not None else seed
    flagged = {f["index"] for f in issues if action(f)=="换镜"}
    for issue in issues:
        if "前因" in issue["reason"] and issue["index"]:
            i = issue["index"]
            flagged.add(slots[i].get("precursor",i-1))
    if issues and not flagged and all(abs(s["len"]-p["len"])<.001 for s,p in zip(slots,seed)):
        return [dict(p) for p in seed]
    beam = [(0., [], {})]
    total = sum(s["len"] for s in slots)
    for i, slot in enumerate(slots):
        length = slot["len"]
        pos = slot.get("position", slot["at"]/total)
        drama = slot.get("strategy") == "剧情"
        options = []
        for score, history, used in beam:
            prev = history[-1] if history else None
            candidates = montage._available(pool, used, length, 0)
            if issues and i not in flagged:
                # Preserve the shot and source point unless a longer window needs headroom.
                old = seed[i]
                start = min(old["start"],old["shot_end"]-length)
                if start < old["start"]-.001:
                    candidates = (x for x in candidates if x["shot"]==old["shot"]
                                  and x["start"]<=old["start"] and x["start"]+length>=old["start"]+old["len"]-.001)
                elif any(montage._overlap(start,start+length,a,b) for a,b in used.get(old["shot"],())):
                    continue
                else:
                    candidates = [dict(old)]
            for c in candidates:
                if issues and i in flagged and any(
                        j not in flagged and p["shot"]==c["shot"] and
                        montage._overlap(c["start"],c["start"]+length,p["start"],p["start"]+slots[j]["len"])
                        for j,p in enumerate(seed[i+1:],i+1)):
                    continue
                c.pop("event",None)
                c.pop("dependency",None)
                gap = c["start"]-prev["start"]-prev["len"] if prev else 0
                val = c["score"] + semantic.sync_score(c, slot)
                continuity.window(c, length)
                val += continuity.preference(c, slot, history)
                val += sequence_evidence.score(c, slot, history)
                val += aesthetics.value(c, slot, history)
                if i not in flagged or not (seed[i]["start"]<=slot.get("vision_at",-1)<seed[i]["start"]+length):
                    val += vision_director.target_score(c, slot, duration)
                if "phase" in slot and c.get("concept"):
                    val += semantic.preference(c, slot, history, duration)
                val += montage._continuity(history, c, slot, duration, pos)
                val -= montage._seam_cost(prev, c, slot)
                val -= abs(c["scale"]-montage._story_target(slot["at"]/total))*.35
                if prev:
                    if gap < -.05:
                        val -= (3 if drama else .8) + abs(gap)/duration
                    if c["group"] == prev["group"]:
                        val += .25 if gap >= -.01 else -.4
                    elif any(p["group"] == c["group"] for p in history[:-1]):
                        val -= 1.2 if drama else .55
                    if abs(gap) < .045:
                        val -= .6
                    if c["shot"] == prev["shot"] and gap > .05:
                        val -= .25
                if i in flagged or i+1 in flagged:
                    if abs(c["start"]-seed[i]["start"]) < length*.4:
                        val -= 6 if i in flagged else .45
                    if gap < -.05:
                        val -= 3
                    val -= montage._seam_cost(prev, c, slot)
                elif issues and abs(c["start"]-seed[i]["start"]) < .04:
                    val += .75
                if slot.get("strategy") == "运动" and c["tag"] == "motion":
                    val += .25
                if slot.get("strategy") == "旅行" and c.get("size") == "wide":
                    val += .3
                c.update(len=length, level=slot["level"], bar=slot["bar"])
                options.append((score+val, history, used, c))
        if not options:
            return fallback if fallback is not None else seed
        beam = []
        counts = {}
        for score, history, used, c in heapq.nlargest(80, options, key=lambda x: x[0]):
            key = (c["shot"], round(c["start"] / max(.3, length)))
            if counts.get(key, 0) >= 3:
                continue
            counts[key] = counts.get(key, 0)+1
            next_used = used.copy()
            interval = (c["start"], c["start"]+length)
            next_used[c["shot"]] = sorted(used.get(c["shot"], [])+[interval])
            beam.append((score, history+[c], next_used))
            if len(beam) >= 12:
                break
    return beam[0][1]


def source_range(item):
    if isinstance(item,dict):
        return item["start"],item["end"]
    return item[0],item[1]


def inspect(path, plan, cancelled=lambda: False):
    """Measure actual rendered boundaries, including transition handles."""
    cap = cv2.VideoCapture(str(path))
    fps = cap.get(cv2.CAP_PROP_FPS)
    timings = plan["beat"]["timing"]
    ranges = [source_range(r) for r in plan["keep_ranges"]]
    issues = []
    def flag(i, reason, cost):
        issues.append(dict(index=i, at=round(timings[i]["at"], 3), reason=reason, cost=cost))
    try:
        if not fps:
            raise ValueError("无法读取成片")
        boundaries = {round(t["at"]*fps): i for i, t in enumerate(timings) if i}
        prev = None
        frames = 0
        activity = [[] for _ in timings]
        contrast = [[] for _ in timings]
        samples = {}
        centers = {round((t["at"] + (timings[i+1]["at"] if i+1 < len(timings) else plan["after"]))*fps/2): i
                   for i,t in enumerate(timings) if t.get("visual")}
        section = 0
        while cap.grab():
            if frames % 30 == 0 and cancelled():
                raise InterruptedError()
            ok, frame = cap.retrieve()
            if not ok:
                raise ValueError("成片解码失败")
            if frames in centers:
                samples[centers[frames]] = cv2.resize(frame, (320, max(2, round(320*frame.shape[0]/frame.shape[1]))))
            small = cv2.resize(frame, (64, 36), interpolation=cv2.INTER_AREA)
            if frames in boundaries and prev is not None:
                i = boundaries[frames]
                section = i
                seam = plan["seams"][i-1]
                gap = ranges[i][0]-ranges[i-1][1]
                diff = float(cv2.absdiff(small, prev).mean())
                if gap < -.05:
                    flag(i, "原片时间倒跳", 4 if plan["beat"]["strategy"] == "剧情" else 2)
                if seam["type"] == "hard":
                    if abs(gap) < 1/fps or diff < 3:
                        flag(i, "切点画面几乎未变", 1)
                    elif abs(float(small.mean()-prev.mean())) > 65:
                        flag(i, "亮度突变", 2)
                if i+1 < len(timings):
                    a, b, c = [x["group"] for x in timings[i-1:i+2]]
                    if a == c != b and timings[i+1]["at"]-timings[i]["at"] < 1.5:
                        flag(i, "短暂插入其他事件", 2)
            elif prev is not None:
                activity[section].append(float(cv2.absdiff(prev, small).mean()))
            contrast[section].append(float(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).std()))
            prev = small
            frames += 1
        if abs(frames-plan["after"]*fps) > 1.5:
            raise ValueError("成片实际时长与方案不符")
        means = [float(np.mean(v)) if v else 0. for v in activity]
        arc = aesthetics.assess(timings, activity, contrast, flag)
        impressions = {}
        if samples:
            semantic.classify(samples, impressions=impressions)
        typical = float(np.median(means))
        for i, t in enumerate(timings):
            context = t.get("context") or {}
            if context.get("clipped"):
                flag(i, "原片台词画面被截断", 1)
            if "疑似擦除转场" in context.get("effects", ()):
                flag(i, "原片转场可能被截断", 1)
            if (t.get("role") == "高潮" and context.get("masked")
                    and context["camera"] > context["subject"]+.35):
                flag(i, "高潮主要来自相机运动", 1)
            if t.get("linked") is False:
                flag(i, "可能跳过动作或反应的前因", 2)
            elif (t.get("dependency") or {}).get("supported") is False:
                flag(i, "前因镜头与实际选段不符", 2)
            visual = impressions.get(i, {})
            if visual:
                role = t.get("role")
                if role in arc:
                    arc[role]["visual"] = visual
                if visual["blend"] > .55 and (t.get("risk") or 0) > .25:
                    flag(i, "原素材可能有重影", 2)
                if visual["beauty"] < -.45 or visual.get(role, 0) < -.55:
                    flag(i, "构图或段落表现偏弱", 1)
            if t.get("mood") == "激烈" and means[i] < typical*.35:
                flag(i, "强节奏段画面运动偏弱", 1)
            event = t.get("event")
            if event and i+1 < len(timings):
                end = ranges[i][0]+timings[i+1]["at"]-t["at"]
                if (event[1] <= end < event[2]-.1 and end-event[1] < .15
                        and abs(ranges[i+1][0]-end) > .1):
                    flag(i, "动作峰值后立即切走", 1)
    finally:
        cap.release()
    quality = [v["beauty"] + v.get(timings[i].get("role"), 0) - max(0, v["blend"])
               for i, v in impressions.items()]
    return dict(frames=frames, arc=arc, issues=issues, cost=sum(f["cost"] for f in issues),
                visual_score=round(sum(quality)/len(quality), 3) if quality else None)


def changes(first, trial, issues):
    def interval(plan,i):
        rows = plan["beat"]["timing"]
        length = (rows[i+1]["at"] if i+1<len(rows) else plan["after"])-rows[i]["at"]
        start = source_range(plan["keep_ranges"][i])[0]
        return start,start+length,length
    def seam(plan,i):
        item = plan["seams"][i-1]
        return item["type"],round(item.get("duration",0),3)
    results = []
    for issue in issues:
        i,op = issue["index"],action(issue)
        a,b,x = interval(first,i)
        c,d,y = interval(trial,i)
        shared = max(0,min(b,d)-max(a,c))
        if op=="改衔接":
            changed = i>0 and seam(first,i)!=seam(trial,i)
        elif op in ("延长","缩短"):
            changed = (y>x+.001 if op=="延长" else y<x-.001) and shared>=min(x,y)-.001
        else:
            changed = shared<.6*min(x,y)
            if i and not issue.get("visual"):
                changed |= abs(interval(first,i-1)[0]-interval(trial,i-1)[0])>.001
        results.append(dict(index=i,reason=issue["reason"],action=op,visual=bool(issue.get("visual")),
                            changed=changed,status="待复核" if changed else "未执行",
                            before=[round(a,3),round(x,3)],after=[round(c,3),round(y,3)]))
    return results


def check_repairs(repairs, second):
    for repair in repairs:
        if not repair["changed"]:
            continue
        repeated = any(x["index"]==repair["index"] and
                       (x["reason"]==repair["reason"] or
                        (repair["visual"] and x.get("visual") and action(x)==repair["action"]))
                       for x in second["issues"])
        if repeated:
            repair["status"] = "仍存在"
        elif not repair["visual"]:
            repair["status"] = "已解决"
    visual = [r for r in repairs if r["visual"]]
    return any(r["status"]=="已解决" for r in (visual or repairs))


def review(path, plan, rebuild, render, cancelled):
    first = inspect(path, plan, cancelled)
    vision_director.critique(path, plan, first)
    report = {"first": first, "accepted": False}
    if first["issues"] and not cancelled():
        alt = rebuild(first["issues"])
        if (len(alt.get("beat", {}).get("timing",[]))==len(plan["beat"]["timing"])
                and alt["after"]==plan["after"]):
            repairs = changes(plan,alt,first["issues"])
            report["repairs"] = repairs
            if not any(r["changed"] for r in repairs) or cancelled():
                plan["beat"]["review"] = report
                return plan
            with TemporaryDirectory(dir=Path(path).parent) as folder:
                trial = Path(folder)/"recut.mp4"
                render(alt, trial)
                second = inspect(trial, alt, cancelled)
                vision_director.critique(trial, alt, second)
                if not cancelled():
                    vision_director.verify(trial, alt, repairs)
                resolved = check_repairs(repairs,second)
                report["second"] = second
                report["first_plan"] = plan["beat"].get("director")
                report["trial_plan"] = alt["beat"].get("director")
                verdict = vision_director.compare(path, trial, plan) if not cancelled() else None
                report["verdict"] = verdict
                report["cut_changes"] = [
                    [round(x["at"], 3), round(y["at"], 3)]
                    for x,y in zip(plan["beat"]["timing"], alt["beat"]["timing"])
                    if abs(x["at"]-y["at"]) > .001]
                comparable = first["visual_score"] is not None and second["visual_score"] is not None
                delta = second["visual_score"]-first["visual_score"] if comparable else 0
                better = ((second["cost"] < first["cost"] and delta >= -.15)
                          or (second["cost"] == first["cost"] and delta > .12
                              and len(second["issues"]) <= len(first["issues"])))
                if verdict:
                    if verdict["prefer"] == "A":
                        better = False
                    elif verdict["prefer"] == "B":
                        better = second["cost"] <= first["cost"] and delta >= -.15
                if (better and resolved and not cancelled()
                        and second["frames"] == first["frames"]):
                    trial.replace(path)
                    plan = alt
                    report["accepted"] = True
    plan["beat"]["review"] = report
    return plan
