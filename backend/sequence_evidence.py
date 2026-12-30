"""Frame-to-frame activity, shot boundaries and evidence for editorial choices."""
from bisect import bisect_left
import math

import cv2
import numpy as np


def scan(cap, start, end, count, width):
    """Decode once in order. Keep small samples and a scalar trace, never a full clip."""
    fps = cap.get(cv2.CAP_PROP_FPS) or 25.
    first = math.ceil(start*fps-1e-6)
    cap.set(cv2.CAP_PROP_POS_FRAMES, first)
    samples, trace, indices = [], [], []
    prev = None
    for n in range(first, math.ceil(end*fps-1e-6)):
        ok, f = cap.read()
        if not ok:
            break
        t = n/fps
        small = cv2.resize(f, (96,54), interpolation=cv2.INTER_AREA)
        if prev is not None:
            trace.append(((n-.5)/fps, float(cv2.absdiff(prev, small).mean())))
        prev = small
        if t >= start+(end-start)*len(samples)/count and len(samples)<count:
            h = max(2, round(width*f.shape[0]/f.shape[1]))
            samples.append((t, cv2.resize(f, (width,h))))
            indices.append(len(trace))
    repeated = []
    for i in indices:
        diffs = [v for _,v in trace[i:i+6]]
        repeated.append(fps >= 12 and len(diffs)==6 and sum(d<.75 for d in diffs)>=2
                        and sum(d>3 for d in diffs)>=2)
    return samples, repeated, trace


def phases(c, length):
    """Relative activity in the lead, body and release, including sub-sample bursts."""
    trace = c.get("trace")
    if not trace:
        return None
    start = c["start"]
    lo, hi = [bisect_left(trace,(t,)) for t in (start,start+length)]
    if hi-lo < 6:
        return None
    k = max(2,(hi-lo)//4)
    def energy(a,b):
        return round(sum(min(v,50.) for _,v in trace[a:b])/(b-a),2)
    peak = max(range(lo,hi), key=lambda j:trace[j][1])
    return dict(lead=energy(lo,lo+k), body=energy(lo+k,hi-k), tail=energy(hi-k,hi),
                peak=round(trace[peak][0],3))


def technique(c, history):
    """Only offer match cuts when measured movement or gaze supports them."""
    options = ["顺切"]
    if history:
        prev = history[-1]
        a,b = (p.get("context") or {} for p in (prev,c))
        x,y = a.get("gaze"),b.get("gaze")
        if x and y and x[0]!=y[0] and x[1]*y[1]<0:
            options.append("视线匹配")
        if (a.get("out_dir") and a["out_dir"]==b.get("in_dir")
                and prev.get("shot")!=c.get("shot")):
            options.append("动作匹配")
        if c.get("concept")=="反应" and c.get("linked"):
            options.append("反应切")
    p = c.get("phases")
    if p and p["tail"]<max(2.,p["body"]*.6):
        options.append("留白")
    return options


def score(c, slot, history):
    c["phases"] = phases(c,slot["len"])
    choices = technique(c,history)
    desired = slot.get("technique","顺切")
    c["technique"] = desired if desired in choices else "顺切"
    value = (1.3 if desired in choices else -.6) if desired!="顺切" else 0.
    p = c["phases"]
    if p:
        if slot.get("role")=="收尾":
            value += max(-1.,min(1.,(p["body"]-p["tail"])/10))
        if p["tail"]>max(6,p["body"]*1.5) and desired!="动作匹配":
            value -= .65
    ref = slot.get("precursor")
    if ref is not None and 0<=ref<len(history):
        before = history[ref]
        ordered = before["start"]+before["len"]<=c["start"]+.001
        shared = set(before.get("people",())).intersection(c.get("people",()))
        related = shared or (before.get("group") is not None and before["group"]==c.get("group"))
        evidence = before["start"] <= slot["cause_at"] < before["start"]+before["len"]
        actual = c["start"] <= slot["vision_at"] < c["start"]+slot["len"]
        c["dependency"] = dict(shot=ref+1, basis=slot["basis"],
                               supported=bool(ordered and actual and evidence and related))
        if c["dependency"]["supported"]:
            value += 1.6
        elif not ordered:
            value -= 4
        else:
            value -= .8
    return value
