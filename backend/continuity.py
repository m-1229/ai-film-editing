"""Local, anonymous track association and evidence for editorial decisions."""
from functools import lru_cache
from pathlib import Path

from backend import narrative
import cv2
import numpy as np

PROMPTS = {
    "清楚": "a clear single cinematic image with a distinct subject",
    "重影": "two overlapping translucent images during a cross dissolve double exposure",
    "构图": "an evocative cinematic still with expressive composition and beautiful lighting",
    "杂乱": "a dull confusing poorly composed blurry video frame",
    "悬念": "a striking opening shot that creates suspense and curiosity",
    "张力": "a dramatic turning point, intense action or a powerful emotional reaction",
    "余韵": "a quiet reflective final scene after the action, a sense of closure",
    "平淡": "an ordinary uneventful intermediate video frame",
    "协助": "one person helping or protecting another person in danger",
    "冲突": "two opponents fighting or threatening each other",
    "交谈": "two people calmly speaking and listening to each other",
    "追逃": "one person running away while another person chases them",
    "无互动": "a scene without any interaction between people",
}


def describe(scores):
    if not scores:
        return {}
    def margin(a, b):
        return round(float(np.tanh(30*(scores[a]-scores[b]))), 3)
    ranked = sorted(("协助","冲突","交谈","追逃","无互动"), key=scores.get, reverse=True)
    interaction = ranked[0] if scores[ranked[0]]-scores[ranked[1]] > .009 else None
    return dict(interaction=interaction, blend=margin("重影", "清楚"), beauty=margin("构图", "杂乱"),
                开头=margin("悬念", "平淡"), 高潮=margin("张力", "平淡"),
                收尾=margin("余韵", "平淡"))


def transitions(frames):
    """A dissolve is close to a convex mixture of earlier and later frames."""
    images = [cv2.resize(f, (40, 24), interpolation=cv2.INTER_AREA).astype(np.float32)
              for _, f in frames]
    risks = [0.] * len(images)
    for i in range(1, len(images)-1):
        for r in (1, 2, 3):
            if i < r or i+r >= len(images):
                continue
            a, x, b = images[i-r], images[i], images[i+r]
            d = b-a
            power = float(np.mean(d*d))
            if abs(float(x.mean()-a.mean())) > 60 and np.mean(abs(b-a)) < 12:
                risks[i] = 1.
            if power < 144 or d.std() < 8:
                continue
            alpha = float(np.mean((x-a)*d))/power
            if .15 < alpha < .85:
                error = float(np.mean((x-a-alpha*d)**2))/power
                risks[i] = max(risks[i], max(0., 1-4*error))
    return risks


@lru_cache(maxsize=1)
def person_model():
    path = Path(__file__).resolve().parents[1]/"models"/"person_yolox.onnx"
    if not path.is_file():
        return None
    import onnxruntime as ort
    options = ort.SessionOptions()
    options.intra_op_num_threads = 3
    session = ort.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])
    grid = []
    for stride in (8, 16, 32):
        size = 640//stride
        grid.extend((x,y,stride) for y in range(size) for x in range(size))
    return session, np.array(grid, dtype=np.float32)


def bodies(frame):
    model = person_model()
    if model is None:
        return []
    session, grid = model
    h,w = frame.shape[:2]
    scale = 640/max(h,w)
    canvas = np.full((640,640,3), 114, np.float32)
    width, height = round(w*scale), round(h*scale)
    canvas[:height,:width] = cv2.resize(frame, (width,height))
    raw = session.run(None, {session.get_inputs()[0].name: canvas.transpose(2,0,1)[None]})[0][0]
    scores = raw[:,4]*raw[:,5]
    ids = np.flatnonzero(scores > .38)
    if not len(ids):
        return []
    stride = grid[ids,2:3]/scale
    centers = (raw[ids,:2]+grid[ids,:2])*stride
    sizes = np.exp(raw[ids,2:4])*stride
    lo = np.maximum(0, centers-sizes/2)
    hi = np.minimum([w,h], centers+sizes/2)
    boxes = np.column_stack((lo, hi-lo)).astype(int).tolist()
    keep = cv2.dnn.NMSBoxes(boxes, scores[ids].tolist(), .38, .45)
    return [boxes[int(i)] for i in np.asarray(keep).flatten()]


class Tracker:
    """One-to-one matching with short occlusion memory and stricter shot changes."""
    def __init__(self):
        self.tracks = {}
        self.serial = 0

    def detect(self, frame, detector):
        h, w = frame.shape[:2]
        self.heads = []
        boxes = [("body", b) for b in bodies(frame)]
        if hasattr(detector, "setInputSize"):
            detector.setInputSize((w, h))
            _, faces = detector.detect(frame)
            if faces is not None:
                for face in faces:
                    fx, fy, fw, fh = face[:4]
                    self.heads.append((float(fx+fw/2), float(fy+fh/2), narrative.facing(face)))
                    if not any(x <= fx+fw/2 <= x+bw and y <= fy+fh/2 <= y+bh
                               for _, (x,y,bw,bh) in boxes):
                        boxes.append(("face", face[:4]))
        return boxes

    def update(self, frame, boxes, t, shot):
        h, w = frame.shape[:2]
        observations, matches = [], []
        self.positions = {}
        looks = []
        self.tracks = {k:v for k,v in self.tracks.items() if t-v[0] < 5}
        for kind, box in boxes:
            x, y, bw, bh = map(int, box)
            roi = frame[max(0,y):y+bh, max(0,x):x+bw]
            if roi.size == 0:
                continue
            small = cv2.resize(roi, (12, 16)).astype(np.float32)
            center = np.array([(x+bw/2)/w, (y+bh/2)/h])
            size = max(.01, bw/w)
            for key, (last, scene, category, ref, pos, scale, velocity, hits) in self.tracks.items():
                if kind != category:
                    continue
                dt = t-last
                appearance = float(np.mean(abs(ref-small)))/255
                distance = np.linalg.norm(pos+velocity*min(.5, dt)-center)
                stripes = np.mean(abs(ref.reshape(4,-1,3).mean(1)-small.reshape(4,-1,3).mean(1)))/255
                cost = .75*appearance + .5*stripes + .28*distance + .04*abs(np.log(size/scale))
                if scene != shot or dt > 1:
                    if hits < 2 or appearance > .085:
                        continue
                    cost = appearance + .08*distance
                if cost < .21:
                    matches.append((cost, key, len(observations)))
            heads = [(abs(cx-x-bw/2), look) for cx,cy,look in getattr(self, "heads", ())
                     if x <= cx <= x+bw and y <= cy <= y+bh]
            looks.append(min(heads)[1] if heads else 0)
            observations.append((kind, small, center, size))
        assigned, taken = {}, set()
        # Prefer unique matches before resolving ambiguous crossings.
        options = {i: sum(1 for _,_,j in matches if j == i) for i in range(len(observations))}
        for _, key, i in sorted(matches, key=lambda m: (options[m[2]], m[0])):
            if i not in assigned and key not in taken:
                assigned[i] = key
                taken.add(key)
        visible = []
        for i, (kind, small, center, size) in enumerate(observations):
            key = assigned.get(i)
            if key is None:
                self.serial += 1
                key, hits, velocity = self.serial, 1, np.zeros(2)
            else:
                last, scene, _, ref, pos, _, velocity, hits = self.tracks[key]
                velocity = .5*velocity+.5*(center-pos)/max(.05, t-last) if scene == shot else np.zeros(2)
                hits += 1
                small = .7*small+.3*ref
            self.tracks[key] = t, shot, kind, small, center, size, velocity, hits
            if hits >= 2:
                self.positions[key] = (float(center[0]), looks[i])
                visible.append(key)
        return visible


def link(pool):
    """Locate likely precursors. No causal assertion without ordered evidence."""
    for i, c in enumerate(pool):
        label = c.get("concept")
        if label in ("反应", "倒地"):
            expected = {"动作", "枪战", "对峙", "对话", "运动"}
        elif label in semantic_actions:
            expected = {"入场", "对峙", "行进", "对话"}
        elif label in ("对话", "对峙"):
            expected = {"入场", "行进", "环境"}
        else:
            continue
        for j in range(i-1, -1, -1):
            prev = pool[j]
            gap = c["start"]-prev["start"]
            if gap > 6:
                break
            if prev.get("concept") not in expected or gap < .25:
                continue
            shared = set(c.get("people", ())).intersection(prev.get("people", ()))
            if shared or prev["group"] == c["group"] or gap <= 2:
                c["cause"] = (prev["start"], prev["concept"])
                break


semantic_actions = {"枪战", "动作", "运动"}


def window(c, length):
    narrative.enrich(c, length)
    start = c["start"]
    samples = [v for v in c.get("observations", ()) if start <= v[0]+.001 < start+length]
    if not samples:
        if "observations" in c:
            c.update(people=[], entry=0., exit=0., risk=0., visual={})
        return
    c["people"] = sorted({key for _, ids, _, _ in samples for key in ids})
    c["entry"], c["exit"] = round(samples[0][2], 3), round(samples[-1][2], 3)
    c["risk"] = round(sum(v[2] for v in samples)/len(samples), 3)
    c["visual"] = {k: sum(v[3].get(k, 0) for v in samples)/len(samples)
                   for k in ("beauty", "开头", "高潮", "收尾")}


def preference(c, slot, history):
    visual = c.get("visual", {})
    role = slot.get("role")
    score = narrative.score(c, slot, history)
    score += .65*visual.get("beauty", 0) + .85*visual.get(role, 0)
    score -= 1.4*c.get("risk", 0) + .8*(c.get("entry", 0)+c.get("exit", 0))
    if history:
        prev = history[-1]
        shared = set(prev.get("people", ())).intersection(c.get("people", ()))
        if shared:
            score += .45 if c["start"] > prev["start"] else 0
        elif c.get("people") and prev.get("people") and c.get("concept") not in ("反应", "对话", "对峙"):
            score -= .3
    if c.get("cause"):
        at, _ = c["cause"]
        linked = any(p["start"]-.05 <= at < p["start"]+p["len"] for p in history[-3:])
        if at >= c["start"]:
            linked = True
        c["linked"] = linked
        score += .55 if linked else -.65
    return score
