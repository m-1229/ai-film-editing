"""Reviewable talking-head edits based on voice timing and scene changes."""

import re

from backend import autocut, director, pacing

TECHNIQUES = {"hard": "硬切", "fade": "短叠化", "dissolve": "溶解", "black": "过黑"}
_TRANSITION_LENGTHS = {"fade": 0.14, "dissolve": 0.18, "black": 0.18}
_TYPES = {"silence": "压停顿", "filler": "剪语气词", "retake": "剪重说", "manual": "剪指定区间"}
_POINT = re.compile(r"第\s*([0-9一二三四五六七八九十两]+)\s*(?:个\s*)?(?:处|剪点|段)")


def delegated(text):
    return (any(word in text for word in ("合适", "不同", "自己决定", "自己选", "逐段", "自行"))
            and any(word in text for word in ("剪辑手法", "剪辑技巧", "剪法", "转场")))


def speech_kinds(intent):
    speech = intent.get("speech")
    if speech is not None:
        return tuple(speech.get("kinds") or ()) if speech.get("on") else ()
    return () if intent.get("type_touched") else ("filler", "retake")


def _in_pause(silences, start, end):
    return any(s["start"] <= start + 1e-6 and s["end"] >= end - 1e-6 for s in silences)


def _clip_context(segments, time, before):
    if before:
        text = next((s["text"] for s in reversed(segments) if s["start"] < time), "")
        return text.strip()[-48:]
    text = next((s["text"] for s in segments if s["end"] > time), "")
    return text.strip()[:48]


def suggest(analysis, segments, intent, transition_mode):
    """Create stable review points. Only audio evidence triggers automatic deletion."""
    duration = round(float(analysis["duration"]), 2)
    speech = analysis.get("speech") or {}
    silences = analysis.get("silent") or []
    strength = intent.get("strength") or "standard"
    params = dict(autocut.STRENGTHS[strength], join_gap=0.0)
    filtered = {
        "duration": duration,
        "has_audio": analysis.get("has_audio", True),
        "silent": silences if "silence" in intent["allow"] else [],
        "speech": speech,
    }
    automatic = autocut.decide(filtered, strength, params=params)["decisions"]
    # Silence and visual guesses must never remove an ASR word. If word timing
    # is missing, protect the whole recognized sentence instead.
    spoken = autocut._merge([
        (w["start"] - autocut.WORD_GUARD, w["end"] + autocut.WORD_GUARD)
        for w in (speech.get("words") or segments)
    ])
    automatic = [
        cut for cut in automatic
        if cut["type"] != "silence" or not any(
            cut["start"] < end - 1e-6 and cut["end"] > start + 1e-6
            for start, end in spoken
        )
    ]
    cuts, decisions = director._apply_manual(duration, {"decisions": automatic}, intent)
    points = []
    last_transition = -float("inf")
    for index, (start, end) in enumerate(autocut._merge(cuts), 1):
        matches = [d for d in decisions if d["start"] < end and d["end"] > start]
        cut = max(matches, key=lambda d: (d["type"] == "manual", d["saved"]))
        head_or_tail = start <= 0.01 or end >= duration - 0.01
        visual_change = any(start - 0.12 <= float(scene["start"]) <= end + 0.12
                            for scene in analysis.get("scenes") or [])
        before = _clip_context(segments, start, True)
        after = _clip_context(segments, end, False)
        quiet = max((
            length for length in _TRANSITION_LENGTHS.values()
            if _in_pause(silences, start - length - 0.01, end + length + 0.01)
            and not any((a < start and b > start - length) or (a < end + length and b > end)
                        for a, b in spoken)
        ), default=0)
        kind, reason = "hard", "直接接回下一句，保留口播节奏"
        if head_or_tail:
            reason = "裁掉首尾空档"
        elif transition_mode in _TRANSITION_LENGTHS and quiet >= _TRANSITION_LENGTHS[transition_mode]:
            kind, reason = transition_mode, "按你指定的转场衔接，前后都留有静音"
        elif (transition_mode == "auto" and visual_change and start - last_transition >= 6
              and quiet >= _TRANSITION_LENGTHS["fade"]):
            kind = "dissolve" if end - start >= 1.2 and quiet >= _TRANSITION_LENGTHS["dissolve"] else "fade"
            reason = "停顿里的镜头变化，用短过渡衔接，前后都留有静音"
        elif transition_mode != "hard" and cut["type"] == "retake":
            reason = "接回重说的后一遍，避免两句声音重叠"
        if kind != "hard":
            last_transition = end
        points.append({
            "id": index, "start": start, "end": end, "enabled": True,
            "type": cut["type"], "label": _TYPES[cut["type"]],
            "reason": cut["reason"].replace("句中卡壳留", "保留"),
            "technique": kind, "technique_reason": reason,
            "before": before, "after": after,
            "quiet": quiet, "edge": head_or_tail,
        })
    return points


def key_points(points, limit=4):
    """Select different decisions first, then fill with the clearest examples."""
    candidates = sorted(points, key=lambda p: (p["edge"], -(p["end"] - p["start"])))
    distinct = {}
    for point in candidates:
        distinct.setdefault((point["technique"], point["type"]), point)
    picked = list(distinct.values())[:limit]
    picked += [point for point in candidates if point not in picked][:limit - len(picked)]
    return sorted(picked, key=lambda p: p["id"])


def plan_for_points(points, intent, duration):
    active = [p for p in points if p["enabled"]]
    cuts = [(p["start"], p["end"]) for p in active]
    keep = autocut.build_keep_ranges(duration, cuts, min_keep=0.0)
    plan = {
        "style": "talking_head", "style_label": "口播粗剪", "audio_mode": "clip",
        "before": duration, "keep_ranges": keep, "cut_ranges": cuts,
        "decisions": [{k: p[k] for k in ("start", "end", "type", "reason")}
                      | {"saved": round(p["end"] - p["start"], 2)} for p in active],
        "saved": round(sum(e - s for s, e in cuts), 2),
    }
    plan["after"] = round(duration - plan["saved"], 2)
    fades = intent.get("fades") or {}
    director._apply_effects(plan, dict(intent, transition=None, fades=None), duration)
    base_speed = plan.get("speed", 1.0)
    segs = [r if isinstance(r, dict) else {"start": r[0], "end": r[1], "speed": base_speed}
            for r in plan["keep_ranges"]]
    lengths = [(s["end"] - s["start"]) / s["speed"] for s in segs]
    by_gap = {(p["start"], p["end"]): p for p in active}
    seams = []
    for left, right in zip(segs, segs[1:]):
        point = by_gap.get((left["end"], right["start"]))
        kind = point["technique"] if point else "hard"
        length = _TRANSITION_LENGTHS.get(kind, 0.0)
        if point and length:
            # The overlap must also stay inside source silence after a speed change.
            length = min(length, point["quiet"] / max(left["speed"], right["speed"]))
        seams.append({"type": kind, "duration": length,
                      "reason": point["technique_reason"] if point else ""})
    overlaps = pacing.overlaps_of(len(segs), seams, lengths)
    plan["keep_ranges"] = segs
    plan["transition"] = {"type": "auto", "on": True, "seams": seams,
                          "fade_in": fades.get("fade_in", 0), "fade_out": fades.get("fade_out", 0)}
    plan["after"] = round(sum(lengths) - sum(overlaps), 2)
    if intent.get("target") and plan["after"] > intent["target"] + 0.6:
        plan["target_note"] = "已剪掉有依据的空档和口误，想再缩短需要指定可以删的内容。"
    return plan


def revision(points, text):
    """Resolve one numbered edit without reinterpreting the rest of the draft."""
    ids = _POINT.findall(text)
    if len(ids) != 1:
        raise ValueError("请指明一个剪点，例如「第 2 处改成硬切」。想另排一版，请用「重新剪，」开头。")
    number = director._cn2num(ids[0])
    current = next((p for p in points if p["id"] == number), None)
    if current is None:
        raise ValueError("这个剪点编号不在当前方案里。")
    command = _POINT.sub("", text, count=1).strip(" ，。！!？?")
    action = re.fullmatch(
        r"(?:把|请)?\s*(?:(?:改成|换成|用|改为)\s*)?"
        r"(保留(?:原片)?|留着|不剪|别剪|不要剪|还原|放回(?:来)?|恢复剪掉|重新剪掉|剪掉|"
        r"少剪一点|别剪这么狠|(?:多)?留一点(?:气口|停顿)|"
        r"硬切|直接切|别加转场|不要转场|不加转场|短叠化|叠化|溶解|过黑)",
        command.removeprefix("把").strip(),
    )
    if action is None:
        raise ValueError("可以保留原片、少剪一点，或指定硬切、短叠化、溶解、过黑。")
    choice = action[1]
    change = dict(current)
    if choice in ("保留", "保留原片", "留着", "不剪", "别剪", "不要剪", "还原", "放回", "放回来"):
        change.update(enabled=False)
    elif choice in ("恢复剪掉", "重新剪掉", "剪掉"):
        change.update(enabled=True)
    elif choice in ("少剪一点", "别剪这么狠", "留一点气口", "多留一点气口",
                    "留一点停顿", "多留一点停顿"):
        if change["type"] != "silence" or change["edge"] or not change["enabled"]:
            raise ValueError("这处没有可调的中间停顿。可以说「第几处保留」。")
        pad = min(0.15, (change["end"] - change["start"]) / 4)
        change.update(start=round(change["start"] + pad, 2), end=round(change["end"] - pad, 2),
                      technique="hard", quiet=0, technique_reason="按你的要求保留更多气口",
                      reason="缩短要剪掉的静音区间")
    else:
        kind = {"叠化": "fade", "短叠化": "fade", "溶解": "dissolve", "过黑": "black"}.get(choice, "hard")
        if current["edge"] and kind != "hard":
            raise ValueError("这是首尾裁切，没有两个相邻镜头可以做接缝转场。")
        if _TRANSITION_LENGTHS.get(kind, 0) > current["quiet"]:
            raise ValueError("这里紧邻说话，叠化会叠到人声。可以改用硬切，或保留原片。")
        change.update(enabled=True, technique=kind, technique_reason="按你的要求调整")
    return [change if p["id"] == number else p for p in points], change


def preview(point, plan, seconds=2.0):
    """Use the exact approved seam, trimming the surrounding context for playback."""
    start, end = point["start"], point["end"]
    segs = plan["keep_ranges"]
    duration = plan["before"]
    if not point["enabled"]:
        return [{"start": max(0, start - seconds), "end": min(duration, end + seconds, start + 6),
                 "speed": 1.0}], None
    for index, (left, right) in enumerate(zip(segs, segs[1:])):
        if left["end"] != start or right["start"] != end:
            continue
        seam = plan["transition"]["seams"][index]
        return [
            dict(left, start=max(left["start"], left["end"] - seconds * left["speed"])),
            dict(right, end=min(right["end"], right["start"] + seconds * right["speed"])),
        ], {"type": "auto", "seams": [seam], "fade_in": 0, "fade_out": 0}
    if not point["edge"]:
        raise ValueError("这处与变速分段重叠，无法单独预览。")
    edge = segs[0] if start <= 0.01 else segs[-1]
    if start <= 0.01:
        return [dict(edge, end=min(edge["end"], edge["start"] + 2 * seconds * edge["speed"]))], None
    return [dict(edge, start=max(edge["start"], edge["end"] - 2 * seconds * edge["speed"]))], None
