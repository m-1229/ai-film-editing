"""Evidence for character interaction, action continuity and shot boundaries."""
from collections import Counter
from itertools import combinations
import logging
import re

import cv2
import numpy as np


def phrases(words):
    """Do not treat a whole ASR segment (possibly music) as continuous speech."""
    chunks = []
    for word in words:
        if (not chunks or word.start-chunks[-1][-1].end > .4
                or re.search(r"[。！？.!?]$", chunks[-1][-1].word.strip())):
            chunks.append([])
        chunks[-1].append(word)
    return [(float(g[0].start), float(g[-1].end), "".join(w.word for w in g).strip(),
             [(float(w.start), float(w.end)) for w in g if w.probability >= .6 and w.end-w.start < 1.3])
            for g in chunks if any(w.probability >= .6 for w in g)]


def bisects(line, t):
    spans = line[3] if len(line) > 3 else [line[:2]]
    return any(a+.055 < t < b-.055 for a,b in spans)


def dialogue(path):
    from backend import subtitle
    size = next((s for s in (subtitle.DEFAULT_MODEL, *subtitle.MODEL_SIZES)
                 if subtitle._model_downloaded(s)), None)
    if not size:
        return [], "无本地模型"
    try:
        segments, _ = subtitle.load_model(size).transcribe(
            str(path), language=None, vad_filter=True, beam_size=2,
            condition_on_previous_text=False, word_timestamps=True)
        lines = []
        for s in segments:
            if s.no_speech_prob > .45 or s.avg_logprob < -.8 or s.compression_ratio > 2.3:
                continue
            words = s.words or []
            if words and np.mean([w.probability for w in words]) < .55:
                continue
            lines.extend(phrases(words))
        return lines, "有转写线索，可能含歌声" if lines else "无可靠台词"
    except Exception:
        logging.getLogger(__name__).exception("台词分析不可用")
        return [], "转写失败"


def intent(text):
    for key, pattern in (
        ("求助", r"救命|帮帮我|救我|\bhelp me\b"),
        ("阻止", r"住手|别动|不许|停下|\bstop\b|don't move"),
        ("逃离", r"快跑|快走|逃跑|离开这里|run away|get out of here"),
        ("保护", r"保护|掩护|protect|cover me"),
        ("追赶", r"追上|抓住|追他|catch him|go after"),
        ("质问", r"为什么|凭什么|\bwhy\b"),
        ("解释", r"因为|为了|\bbecause\b"),
    ):
        if re.search(pattern, text, re.I):
            return key
    return None


def split_flow(flow, boxes, shape, dt):
    """Fit background translation/rotation/scale outside detected subjects."""
    h, w = flow.shape[:2]
    y, x = np.mgrid[:h, :w]
    mask = np.zeros((h, w), bool)
    for _, (left, top, bw, bh) in boxes:
        mask |= ((x >= left*w/shape[1]) & (x < (left+bw)*w/shape[1]) &
                 (y >= top*h/shape[0]) & (y < (top+bh)*h/shape[0]))
    bg = ~mask & (x%4 == 0) & (y%4 == 0)
    points = np.stack([x, y], axis=-1).astype(np.float32)
    matrix = None
    if bg.sum() >= 30:
        matrix, inliers = cv2.estimateAffinePartial2D(
            points[bg], points[bg]+flow[bg], ransacReprojThreshold=1.2)
        if inliers is None or inliers.mean() < .45:
            matrix = None
    if matrix is None:
        camera = np.broadcast_to(np.median(flow, axis=(0, 1)), flow.shape)
    else:
        camera = points @ matrix[:, :2].T + matrix[:, 2] - points
    residual = flow-camera
    region = residual[mask] if mask.any() else residual.reshape(-1, 2)
    def strength(v):
        return round(float(1-np.exp(-v/max(.05, dt)/12)), 3)
    return dict(camera=strength(np.median(np.linalg.norm(camera, axis=2))),
                subject=strength(np.percentile(np.linalg.norm(region, axis=1), 75 if mask.any() else 90)),
                dx=round(float(np.median(region[:, 0])), 2), masked=bool(mask.any()),
                reliable=matrix is not None)


def facing(face):
    eye_mid = (float(face[4])+float(face[6]))/2
    bias = (float(face[8])-eye_mid)/max(1., abs(float(face[6])-float(face[4])))
    return 1 if bias > .19 else -1 if bias < -.19 else 0


def relations(positions, previous):
    pairs = []
    for a,b in combinations(sorted(positions, key=lambda k: positions[k][0]), 2):
        x, look = positions[a]
        y, other = positions[b]
        if y-x < .08:
            continue
        label = "同框"
        if look == 1 and other == -1:
            label = "相向注视"
        elif a in previous and b in previous:
            da, db = x-previous[a][0], y-previous[b][0]
            if da-db > .045:
                label = "靠近"
            elif db-da > .045:
                label = "分离"
            elif da*db > .001:
                label = "同向移动"
        pairs.append((a,b,label))
    return pairs


def effects(frames):
    """Find a moving wipe boundary and rows of persistent high-contrast glyphs."""
    gray = [cv2.cvtColor(cv2.resize(f, (256,144)), cv2.COLOR_BGR2GRAY) for _,f in frames]
    result = [set() for _ in frames]
    masks = []
    for i,g in enumerate(gray):
        band = g[96:139]
        edges = cv2.Canny(band, 75, 160)
        contours, _ = cv2.findContours(edges, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        glyphs = [cv2.boundingRect(c) for c in contours]
        letters = [(x,y,w,h) for x,y,w,h in glyphs if 2 <= w <= 18 and 5 <= h <= 19]
        rows = Counter((y+h//2)//5 for x,y,w,h in letters)
        mask = np.zeros_like(edges)
        for x,y,w,h in letters:
            if rows[(y+h//2)//5] >= 5:
                mask[y:y+h,x:x+w] = edges[y:y+h,x:x+w]
        masks.append(mask > 0)
        if i and mask.any():
            shared = (masks[i] & masks[i-1]).sum()
            if shared > .65*max(masks[i].sum(), masks[i-1].sum()):
                result[i-1].add("疑似字幕")
                result[i].add("疑似字幕")
        if 0 < i < len(gray)-1:
            left = cv2.absdiff(gray[i-1], g)
            right = cv2.absdiff(gray[i+1], g)
            for axis in (0,1):
                a, b = left.mean(axis), right.mean(axis)
                if (a.mean() > 7 and b.mean() > 7 and
                        np.minimum(a,b).mean() < .32*min(a.mean(),b.mean())):
                    result[i].add("疑似擦除转场")
    return result


def repeated_frames(cap, fps, remaining):
    if fps < 12 or remaining < 7/fps:
        return False
    diffs = []
    for i in range(7):
        ok, frame = cap.read()
        if not ok:
            return False
        small = cv2.resize(frame, (96,54), interpolation=cv2.INTER_AREA)
        if i:
            diffs.append(float(cv2.absdiff(prev, small).mean()))
        prev = small
    return sum(d < .75 for d in diffs) >= 2 and sum(d > 3 for d in diffs) >= 2


def enrich(c, length):
    start, end = c["start"], c["start"]+length
    rows = [v for v in c.get("evidence", ()) if start-.001 <= v["at"] < end]
    if not rows:
        return
    counts = Counter(pair for v in rows for pair in v["pairs"])
    pairs = [pair for pair,n in counts.most_common(3) if n >= 2 or pair[2] != "同框"]
    turns = [(k, d) for v in rows for k, (_,d) in v["positions"].items() if d]
    gaze = Counter(turns).most_common(1)
    fx = Counter(f for v in rows for f in v["effects"])
    motion = [v["motion"] for v in rows if v["motion"]]
    camera, subject = [round(sum(v[key] for v in motion)/max(1,len(motion)), 3)
                       for key in ("camera", "subject")]
    lines = [line for line in c.get("lines", ()) if line[1] > start and line[0] < end]
    motive = next((m for line in lines if start <= line[0] < end and (m := intent(line[2]))), None)
    source = "台词" if motive else None
    if not motive and pairs:
        labels = {v[2] for v in pairs}
        concept = c.get("concept")
        if "相向注视" in labels and concept in ("对话","对峙"):
            motive = "对峙" if concept == "对峙" else "交流"
        elif "分离" in labels and concept in ("动作","行进") and subject > camera:
            motive = "离开"
        elif "靠近" in labels and concept in ("对峙","入场","行进"):
            motive = "接近"
        if motive:
            source = "画面推测"
    distinct = {v["sample"]: v.get("interaction") for v in rows}
    interactions = Counter(v for v in distinct.values() if v)
    relation = None
    if pairs and interactions:
        label, n = interactions.most_common(1)[0]
        if label != "无互动" and n >= 2 and n > len(distinct)*.5:
            relation = label
            if not motive and label in ("追逃", "协助", "交谈"):
                motive, source = label, "画面推测"
    def direction(samples):
        values = [m["dx"] for m in samples if m.get("reliable") and m["masked"] and m["subject"]>.18]
        if not values or abs(sum(values))<.3*len(values):
            return 0
        return 1 if sum(values)>0 else -1
    c["context"] = dict(pairs=pairs, relation=relation,
                        in_dir=direction(motion[:2]), out_dir=direction(motion[-2:]),
                        gaze=gaze[0][0] if gaze and gaze[0][1] >= 2 else None,
                        camera=camera, subject=subject, masked=any(v["masked"] for v in motion),
                        effects=[f for f,n in fx.items() if n >= 2 or "转场" in f],
                        motive=motive, basis=source, speech=len(lines),
                        clipped=bool(c.get("concept") in ("对话","对峙","反应") and turns and
                                     any(bisects(line, end) or bisects(line, start) for line in lines)))


def score(c, slot, history):
    data = c.get("context")
    if not data:
        return 0.
    effects = data["effects"]
    score = -.65*data["clipped"] - .35*("疑似字幕" in effects) - .7*("疑似擦除转场" in effects)
    if "疑似慢放" in effects and slot.get("mood") == "激烈":
        score -= .4
    if slot.get("role") == "高潮" or slot.get("mood") == "激烈":
        score += data["subject"]-.45*data["camera"]
    if data["motive"]:
        score += .3
    if history:
        prev = history[-1].get("context", {})
        a, b = prev.get("gaze"), data["gaze"]
        if a and b and a[0] != b[0] and c.get("concept") in ("反应","对话","对峙"):
            score += .45 if a[1] != b[1] else -.3
        if data["motive"] == "解释" and prev.get("motive") == "质问":
            score += .65
        if prev.get("motive") in ("求助","阻止","保护","追赶","逃离") and c.get("concept") in ("反应","动作","行进"):
            score += .6 if c["start"] >= history[-1]["start"] else -.6
        known = {k for p in prev.get("pairs", ()) for k in p[:2]}
        if prev.get("relation") in ("冲突", "追逃") and c.get("concept") in ("动作", "反应", "倒地"):
            score += .45 if known.intersection(c.get("people", ())) else .1
        if known.intersection(c.get("people", ())):
            score += .35
    return score
