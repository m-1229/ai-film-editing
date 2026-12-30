"""画面动画：让镜头内的画面自己动起来

所有动画都遵循同一条原则——先放大留出余量，再做位移/旋转，画面边缘不会露黑。
输出尺寸与输入一致，后续拼接、转场、画幅、字幕都不受影响。

用法：
    motion.filter_for("zoom_in", strength=0.5, dur=3.0, fps=30, w=1080, h=1920)

strength 统一 0–1，各类型映射到自己的物理量（放大比例 / 位移像素 / 旋转角度）。
"""

from __future__ import annotations

# 类型 → 中文名（前端和对话层共用）
MOTION_LABEL = {
    "zoom_in": "缓慢推近",
    "zoom_out": "缓慢拉远",
    "punch": "缩放冲击",
    "shake": "抖动",
    "swing": "轻微摆动",
    "drift": "缓慢平移",
}

# 各类型 strength=1.0 时的最大物理量
_MAX_ZOOM = 0.22       # 放大 22%，再多会明显变虚
_MAX_SHAKE = 0.028     # 位移 = 短边 × 2.8%
_MAX_SWING = 0.035     # 左右轻摆幅度 = 短边 × 3.5%
_MAX_DRIFT = 0.045     # 平移 = 短边 × 4.5%

# 抖动/平移/摆动需要先放大的余量：最大位移 2.8%、最大旋转 1.6°，
# 留 12% 每边 6% 足够覆盖，永远不会露黑边
_PAD = 1.12


def _clamp(v, lo=0.0, hi=1.0):
    return max(lo, min(hi, float(v)))


def _even(v):
    """yuv420p 要求偶数宽高"""
    n = int(round(v))
    return n - (n % 2)



def normalize(kind, strength):
    """把外部传入的类型/强度收拾干净，认不出来就返回 None"""
    k = str(kind or "").strip().lower()
    if k not in MOTION_LABEL:
        return None
    s = _clamp(strength if strength is not None else 0.5)
    if s <= 0.02:
        return None
    return k, s


def _zoompan(z, w, h, fps, jx=None, jy=None):
    """居中缩放窗口，可再叠一个逐帧偏移

    jx / jy 是像素表达式，可用变量 on（输出帧号）。
    d=1 表示一帧进一帧出，不做补帧；s 锁死输出尺寸，后续 concat 才认。
    """
    cx = "iw/2-(iw/zoom/2)"
    cy = "ih/2-(ih/zoom/2)"
    x = f"{cx}+{jx}" if jx else cx
    y = f"{cy}+{jy}" if jy else cy
    return (f"zoompan=z='{z}':x='{x}':y='{y}'"
            f":d=1:s={w}x{h}:fps={fps:g}")


def filter_for(kind, strength, dur, fps, w, h):
    """生成滤镜串；输出仍是 w×h

    dur 是这一段在成片里的时长（变速后），fps 已统一。
    返回 None 表示这段不加动画。
    """
    got = normalize(kind, strength)
    if not got:
        return None
    kind, s = got

    w, h = _even(w), _even(h)
    fps = max(1.0, float(fps or 25))
    frames = max(1, int(round(float(dur or 0) * fps)))
    short = min(w, h)

    if kind in ("zoom_in", "zoom_out", "punch"):
        amt = round(_MAX_ZOOM * s, 4)
        if kind == "zoom_in":
            z = f"min(1+{amt}*on/{frames},{1 + amt:.4f})"
        elif kind == "zoom_out":
            z = f"max({1 + amt:.4f}-{amt}*on/{frames},1)"
        else:  # punch：头部几帧快速回落，卡点用
            hold = max(2, int(round(frames * 0.14)))
            z = f"if(lte(on,{hold}),{1 + amt:.4f}-{amt}*on/{hold},1)"
        return _zoompan(z, w, h, fps)

    # 下面几种都是「先固定放大，再在原尺寸窗口里挪」——全部用 zoompan 做。
    # 不用 scale+crop：实测这两个滤镜串在 concat 的 filtergraph 里会让整条
    # 拼接被判非法（-22），而 zoompan 稳定。
    z = f"{_PAD:.2f}"

    if kind == "shake":
        # 两个不同频率叠加，避免看起来像规则来回摆
        px = max(1, int(short * _MAX_SHAKE * s))
        jx = f"{px}*sin(on*1.26)"
        jy = f"{max(1, px - 1)}*cos(on*0.99)"
        return _zoompan(z, w, h, fps, jx, jy)

    if kind == "swing":
        # 左右轻摆：一个周期 3 秒，幅度比其他动效大，像镜头被轻轻摇了一下
        amp = max(2, int(short * _MAX_SWING * s))
        jx = f"{amp}*sin(on/({fps:g}*3)*2*PI)"
        return _zoompan(z, w, h, fps, jx, None)

    # drift：整段从一侧缓慢移到另一侧（斜向，比纯横移自然）
    span = max(2, int(short * _MAX_DRIFT * s))
    prog = f"(on/{max(1, frames)}-0.5)*2"
    jx = f"{span}*{prog}"
    jy = f"{span * 0.6:.1f}*{prog}"
    return _zoompan(z, w, h, fps, jx, jy)


def plan_for_segments(motions, segs, seams=None):
    """把「成片时间区间」映射到「片段索引」

    motions: [{"start":10,"end":20,"kind":"zoom_in","strength":0.6}, ...]
             start/end 是成片时间（用户在看预览时数出来的秒数）
    segs:    [{"start","end","speed"}, ...]（renderer 的片段列表）

    规则：一段保留区间与运动区间重叠超过自身一半，就整段套用；
    多个运动都命中时，取重叠最多的那个（不做叠加，叠加容易糊）。

    逐镜转场的尾部余量归入下一镜，避免后面的动画逐渐偏移。
    """
    out = {}
    if not motions:
        return out

    at = 0.0
    for i, seg in enumerate(segs or []):
        span = max(1e-6, float(seg["end"]) - float(seg["start"]))
        out_len = span / max(1e-6, float(seg.get("speed") or 1.0))
        if seams and i < len(seams) and seams[i].get("type")!="hard":
            out_len = max(1e-6, out_len-float(seams[i].get("duration") or 0))
        s0, s1 = at, at + out_len
        at = s1

        best, best_ov = None, 0.0
        for m in motions:
            m0 = float(m.get("start") or 0)
            m1 = float(m.get("end") or 0)
            if m1 <= m0:
                continue
            ov = min(s1, m1) - max(s0, m0)
            if ov <= 0:
                continue
            if ov / out_len >= 0.5 and ov > best_ov:
                best, best_ov = m, ov
        if best:
            out[i] = best
    return out
