"""Versioned local edits on a fixed montage grid."""
import base64
import re
import cv2

from backend import montage, semantic, continuity, director


def cards(draft):
    plan = draft["plan"]
    points = []
    cap = montage._cap(draft["path"])
    try:
        for i, (slot, segment) in enumerate(zip(draft["slots"], plan["keep_ranges"])):
            start = slot["at"]
            point = dict(id=i+1, start=start, end=start+slot["len"],
                         locked=i in draft["locks"], source=segment[0],
                         label=slot.get("role") or "展开", concept=draft["picks"][i].get("concept"))
            if cap is not None and len(points) < 60:
                frame = montage._frame_at(cap, segment[0]+slot["len"]/2)
                if frame is not None:
                    ok, jpg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 68])
                    if ok:
                        point["image"] = base64.b64encode(jpg).decode("ascii")
            points.append(point)
    finally:
        if cap is not None:
            cap.release()
    return points


def parse(text):
    commands = []
    for clause in re.split(r"[,，、；;。]", text.strip()):
        if not clause:
            continue
        hit = re.fullmatch(r"\s*(只改|换掉|替换|锁定|锁住|保留|解锁)?\s*第?\s*(\d+|[一二三四五六七八九十])"
                           r"\s*(?:个镜头|个|镜头|处|段)?\s*(换一个|换掉|重选|换|锁定|保留|解锁)?\s*", clause)
        if not hit or bool(hit[1]) == bool(hit[3]):
            raise ValueError("请说「锁定第1个镜头，只改第三处」或「第2处解锁」。")
        number = int(hit[2]) if hit[2].isdigit() else "一二三四五六七八九十".index(hit[2])+1
        commands.append((number-1, hit[1] or hit[3]))
    if not commands:
        raise ValueError("请指定镜头编号。")
    return commands


def revise(old, text):
    draft = dict(old, locks=set(old["locks"]), picks=list(old["picks"]))
    plan = old["plan"]
    messages = []
    for i, action in parse(text):
        if not 0 <= i < len(draft["picks"]):
            raise ValueError("镜头编号超出范围。")
        if action in ("锁定", "锁住", "保留", "解锁"):
            if action == "解锁":
                draft["locks"].discard(i)
            else:
                draft["locks"].add(i)
            messages.append(f"第{i+1}处已" + ("解锁" if action == "解锁" else "锁定"))
            continue
        if i in draft["locks"]:
            raise ValueError(f"第{i+1}处已锁定，请先解锁。")
        picks = draft["picks"]
        slot = draft["slots"][i]
        length = slot["len"]
        handle = plan["seams"][i]["duration"] if i < len(plan["seams"]) else 0
        ranges = plan["keep_ranges"]
        candidates = []
        for item in draft["pool"]:
            a = item["start"]
            b = a+length+handle
            if b > item["shot_end"]+1e-6 or any(montage._overlap(a,b,x,y) for x,y in ranges):
                continue
            c = dict(item, len=length, role=slot.get("role"), level=slot["level"], bar=slot["bar"])
            continuity.window(c, length)
            score = c["score"]+semantic.sync_score(c, slot)+continuity.preference(c, slot, picks[:i])
            score -= abs(a-ranges[i][0])/draft["analysis"]["duration"]*3
            if i:
                score -= montage._seam_cost(picks[i-1], c, slot) + (a < ranges[i-1][0])
            if i+1 < len(picks):
                score -= montage._seam_cost(c, picks[i+1]) + (a > ranges[i+1][0])
            candidates.append((score,c))
        if not candidates:
            raise ValueError("没有足够长且未使用的替代片段，原方案已保留。")
        picks[i] = max(candidates, key=lambda p:p[0])[1]
        plan = montage.finalize(picks, draft["slots"], draft["pool"], draft["analysis"]["duration"],
                                plan["beat"]["fps"], "free", plan["beat"]["bpm"], plan["after"],
                                plan["beat"]["strategy"], plan["beat"]["groups"],
                                [dict(s) for s in plan["seams"]])
        template = old["plan"]
        updated = director._beat_plan_arranged(draft["analysis"], draft["intent"], draft["path"],
                                              draft["analysis"]["duration"], template["beat"], plan)
        plan = dict(template, **{k:updated[k] for k in ("beat","seams","keep_ranges","cut_ranges","decisions")})
        if old["plan"]["beat"].get("director"):
            from copy import deepcopy
            report = deepcopy(old["plan"]["beat"]["director"])
            for pick, shot in zip(picks, report.get("shots", [])):
                if pick["start"] != shot["source"]:
                    shot.update(source=pick["start"], why="按用户要求局部替换，保留原拍点")
            plan["beat"]["director"] = report
        director._attach_montage_seams(plan)
        messages.append(f"已替换第{i+1}处，其他镜头和拍点不变")
    draft["plan"] = plan
    draft["focus"] = i+1
    return draft, "。".join(messages)+"。"


def preview(plan, index):
    lo = max(0, index-1)
    hi = min(len(plan["keep_ranges"]), index+2)
    transition = dict(plan["transition"], seams=plan["seams"][lo:hi-1], fade_in=0, fade_out=0,
                      audio_offset=plan["beat"]["timing"][lo]["at"])
    return plan["keep_ranges"][lo:hi], transition
