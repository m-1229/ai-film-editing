"""Offline shot classification and beat-aware editorial direction."""

from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
from backend import continuity

MODEL = Path(__file__).resolve().parents[1] / "models" / "clip"
# The English CLIP encoder scores visual concepts, not character identities.
CONCEPTS = {
    "环境": "a wide establishing shot of a landscape or town",
    "行进": "a person traveling along a road or riding a horse",
    "入场": "a person arriving through a doorway",
    "演奏": "a musician playing an instrument",
    "对话": "people having a conversation indoors",
    "反应": "a close up of a person's facial expression",
    "对峙": "a tense confrontation between two people",
    "动作": "a fast moving action scene, a fight or a chase",
    "枪战": "a person firing a gun in a shootout",
    "细节": "a close up detail of an object or hands",
    "倒地": "a person falling or lying on the ground",
    "人群": "a crowd of people in a room",
    "运动": "athletes competing in a sport",
    "自然": "animals or plants in nature",
    "交通": "a moving car or vehicle",
    "片头": "a title card with a logo or credits",
}
ACTIONS = {"枪战", "动作", "运动", "交通"}
PHASES = ("开场", "铺垫", "推进", "高潮", "收尾")
ROLES = (
    {"环境", "行进", "自然", "入场"},
    {"演奏", "入场", "对话", "人群", "行进"},
    {"对峙", "细节", "对话", "反应"},
    ACTIONS | {"对峙", "演奏"},
    {"反应", "倒地", "细节", "环境"},
)


def _unit(vectors):
    return vectors / np.maximum(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-8)


@lru_cache(maxsize=1)
def _models():
    import onnxruntime as ort
    from tokenizers import Tokenizer

    options = ort.SessionOptions()
    options.intra_op_num_threads = 4

    def load(name):
        return ort.InferenceSession(str(MODEL / name), options, providers=["CPUExecutionProvider"])

    text = load("text.onnx")
    tokenizer = Tokenizer.from_file(str(MODEL / "tokenizer.json"))
    tokenizer.enable_padding(pad_id=49407, pad_token="<|endoftext|>")
    tokens = tokenizer.encode_batch(list(CONCEPTS.values()) + list(continuity.PROMPTS.values()))
    ids = np.asarray([token.ids for token in tokens], dtype=np.int64)
    embeddings = text.run(["text_embeds"], {"input_ids": ids})[0]
    return load("vision.onnx"), _unit(embeddings)


def classify(frames, progress_cb=None, impressions=None):
    """Classify sampled frames in small batches to bound CPU memory."""
    if not frames or not all((MODEL / f).is_file() for f in ("text.onnx", "vision.onnx", "tokenizer.json")):
        return {}
    model, prompts = _models()
    ids = list(frames)
    results = {}
    for offset in range(0, len(ids), 4):
        batch = ids[offset:offset + 4]
        if progress_cb:
            progress_cb(74 + 4 * offset / len(ids), f"识别镜头内容 {offset + len(batch)}/{len(ids)}")
        inputs = []
        for index in batch:
            frame = frames[index]
            h, w = frame.shape[:2]
            side = min(h, w)
            top, left = (h - side) // 2, (w - side) // 2
            crop = frame[top:top + side, left:left + side]
            rgb = cv2.resize(crop, (224, 224), interpolation=cv2.INTER_CUBIC)[:, :, ::-1]
            inputs.append(rgb.transpose(2, 0, 1))
        pixels = np.asarray(inputs, dtype=np.float32) / 255
        pixels -= np.array([0.48145466, 0.4578275, 0.40821073])[:, None, None]
        pixels /= np.array([0.26862954, 0.26130258, 0.27577711])[:, None, None]
        embeddings = model.run(["image_embeds"], {"pixel_values": pixels})[0]
        for index, scores in zip(batch, _unit(embeddings) @ prompts.T):
            if impressions is not None:
                impressions[index] = continuity.describe(dict(zip(continuity.PROMPTS, scores[len(CONCEPTS):])))
            results[index] = {key: round(float(value), 5) for key, value in zip(CONCEPTS, scores)}
    return results


def annotate(candidates, scores):
    """Combine text similarity with motion and framing before naming a shot."""
    for candidate in candidates:
        values = scores.get(candidate.get("sample", candidate["shot"]))
        if not values:
            continue
        label = max(values, key=values.get)
        face = candidate["face"]
        moving = candidate["tag"] == "motion"
        if label in ACTIONS and (not moving or values[label] < 0.24):
            label = "反应" if face else "人物" if values["对峙"] > 0.20 else "过场"
        elif label == "入场" and values[label] < 0.245:
            label = "反应" if face else "过场"
        elif label == "片头" and candidate["start"] > 1:
            label = "细节" if values["细节"] > 0.22 else "过场"
        candidate["concept"] = label
        candidate["similarity"] = values[label] if label in values else 0


def motion_track(frames, boxes=None, evidence=None):
    """Estimate bursts from local motion relative to background camera drift."""
    track = []
    prev = None
    for t, frame in frames:
        gray = cv2.cvtColor(cv2.resize(frame, (128, 72)), cv2.COLOR_BGR2GRAY)
        if prev is not None:
            flow = cv2.calcOpticalFlowFarneback(prev, gray, None, .5, 3, 15, 3, 5, 1.2, 0)
            from backend import narrative
            i = len(track)
            m = narrative.split_flow(flow, boxes[i] if boxes else [], frame.shape, t-last)
            if evidence is not None:
                evidence[i]["motion"] = m
            track.append(((last+t)/2, min(1., m["subject"]+.12*m["camera"])))
        prev, last = gray, t
    events = []
    for i, (t, v) in enumerate(track):
        if v < .18 or (i and track[i-1][1] >= v) or (i+1 < len(track) and track[i+1][1] > v):
            continue
        left = right = i
        while left and v*.4 <= track[left-1][1] <= track[left][1]:
            left -= 1
        while right+1 < len(track) and v*.4 <= track[right+1][1] <= track[right][1]:
            right += 1
        events.append((frames[left][0], t, frames[right+1][0], v))
    return track, events


def strategy(candidates):
    # Each shot has one vote, regardless of sampling density.
    votes = {}
    for c in candidates:
        label = c.get("concept")
        if label in ACTIONS or (label == "行进" and c["tag"] == "motion"):
            kind = "运动"
        elif label in {"环境", "自然", "行进"}:
            kind = "旅行"
        elif label in {"反应", "对话", "对峙", "人物", "入场", "倒地"} or c.get("face"):
            kind = "剧情"
        else:
            kind = "综合"
        votes.setdefault(c["shot"], []).append(kind)
    if not votes:
        return "综合"
    def share(kind):
        return sum(v.count(kind)/len(v) for v in votes.values()) / len(votes)
    best = max(("运动", "剧情", "旅行"), key=share)
    return best if share(best) >= .35 else "综合"


def soundtrack(slots, detail, style):
    for slot in slots:
        at = slot["at"]
        beats = [d for d in detail if at-.025 <= d["t"] < at+slot["len"]-.025 and "drive" in d]
        slot["strategy"] = style
        if not beats:
            continue
        accent = max(beats, key=lambda d: d["drive"] + .25*d["level"])
        drive = sum(d["drive"] for d in beats)/len(beats)
        change = beats[-1]["drive"]-beats[0]["drive"]
        slot.update(drive=drive, accent=max(0, accent["t"]-at),
                    mood="渐强" if change > .25 else "回落" if change < -.25 else
                    "激烈" if drive > .65 else "舒缓" if drive < .35 else "平稳")


def sync_score(c, slot):
    if "drive" not in slot or not c.get("track"):
        return 0
    start, end = c["start"], c["start"]+slot["len"]
    values = [v for t, v in c["track"] if start <= t < end]
    if not values:
        return 0
    target = slot["drive"]
    score = -.65 * abs(sum(values)/len(values)-target)
    if slot["mood"] in ("渐强", "回落"):
        score += .35*(values[-1]-values[0])*(1 if slot["mood"] == "渐强" else -1)
    event = max((e for e in c["events"] if start <= e[1] < end),
                key=lambda e: e[3]/(1+abs(e[1]-start-slot["accent"])), default=None)
    if event:
        a, peak, b, strength = event
        c["event"] = [round(x, 3) for x in (a, peak, b)]
        error = abs(peak-start-slot["accent"])
        score += strength * target * max(0, 1-error/.4)
        if a >= start and b <= end:
            score += .18 * strength
    return score


def direct(candidates, slots, intent, duration):
    """Select a source climax and map the setup, payoff and reaction around it."""
    if not candidates or not all(c.get("concept") for c in candidates):
        return
    text = intent.get("raw", "")
    focus = next((label for word, label in (
        ("枪战", "枪战"), ("打斗", "动作"), ("追逐", "动作"), ("演奏", "演奏"),
        ("风景", "环境"), ("表情", "反应"), ("对话", "对话"), ("骑马", "行进"),
    ) if word in text and not any(prefix + word in text for prefix in ("不要", "别用", "去掉"))), None)
    peaks = [c for c in candidates if c["concept"] in ACTIONS and 0.25 < c["start"] / duration < 0.95]
    if focus:
        peaks = [c for c in candidates if c["concept"] == focus] or peaks
    total = sum(s["len"] for s in slots)
    peak = max(peaks, key=lambda c: c["similarity"] * 8 + c["score"] * 0.3
               - 0.4 * abs(c["start"] / duration - 0.7), default=None)
    climax = 0.86 if "最后" in text and focus else 0.73
    anchor = peak["start"] / duration if peak else climax
    for slot in slots:
        slot.pop("anchor_shot", None)
        t = slot["at"] / total
        phase = sum(t >= boundary for boundary in (0.16, 0.38, climax - 0.09, climax + 0.1))
        slot["phase"] = phase
        slot["focus"] = focus
        slot["position"] = (t * anchor / climax if t <= climax else
                            anchor + (t - climax) * (1 - anchor) / (1 - climax))
    if peak:
        accent = min(slots, key=lambda s: abs(s["at"] / total - climax) - .12*s.get("drive", 0)
                     + (0.025 if s["level"] < 2 else 0))
        accent["anchor_shot"] = peak["shot"]


def preference(candidate, slot, picks, duration):
    label = candidate["concept"]
    if label == "片头":
        return -3.0
    phase = slot["phase"]
    score = 0.25 if label in ROLES[phase] else 0
    if phase == 3 and label in ACTIONS:
        score += 0.28
    if phase == 4 and candidate["face"]:
        score += 0.18
    if label == slot["focus"]:
        score += 0.30
    if slot.get("anchor_shot") == candidate["shot"]:
        score += 1.5
    if picks and picks[-1]["concept"] == label:
        score -= 0.15
    return score - 2.0 * abs(candidate["start"] / duration - slot["position"])


def outline(picks, slots):
    sections = []
    def section(slot):
        if slot.get("role") == "收尾":
            return 4
        if slot.get("role") == "高潮":
            return 3
        return slot.get("phase")

    for phase, name in enumerate(PHASES):
        shots = [p for p, slot in zip(picks, slots) if section(slot) == phase and p.get("concept")]
        if not shots:
            continue
        labels = list(dict.fromkeys(p["concept"] for p in shots if p["concept"] != "过场"))
        if labels:
            sections.append(name + "·" + "、".join(labels[:3]))
    return " → ".join(sections)
