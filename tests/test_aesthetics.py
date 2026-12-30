import unittest

from backend import aesthetics, montage


class AestheticsTests(unittest.TestCase):
    def test_grid(self):
        for bpm in (55, 96, 125, 180):
            beats = [dict(t=i*60/bpm, level=2, drive=.95) for i in range(120)]
            for style in ("运动", "旅行", "剧情"):
                slots = aesthetics.pace(beats, 23, 30, style)
                self.assertAlmostEqual(sum(s["len"] for s in slots), 23)
                self.assertGreaterEqual(slots[-1]["len"], 1.85)
                self.assertGreater(min(s["len"] for s in slots), 1)
                self.assertTrue(all(min(abs(s["at"]-d["t"]) for d in beats) <= .017 for s in slots))
                aesthetics.roles(slots)
                self.assertEqual([s["role"] for s in slots].count("高潮"), 1)

    def test_value(self):
        c = dict(score=.5, start=0, bright=120, sharp=80, face=True)
        dim = dict(c, bright=8, sharp=2, face=False)
        aesthetics.prepare([c, dim])
        slot = dict(role="开头", len=2)
        self.assertGreater(aesthetics.value(c, slot, []), aesthetics.value(dim, slot, []))
        rise = dict(c, track=[(.1, .1), (.8, .5), (1.5, .9)])
        settle = dict(c, track=[(.1, .9), (.8, .5), (1.5, .1)])
        slot["role"] = "收尾"
        self.assertGreater(aesthetics.value(settle, slot, []), aesthetics.value(rise, slot, []))

    def test_motivated_transition(self):
        a = dict(start=0, len=2, shot=1, tag="motion")
        b = dict(a, start=4, shot=2)
        self.assertEqual(montage.transition(a, b, {}, [])[0], "hblur")
        self.assertEqual(montage.transition(a, b, {"dy": 80}, [])[0], "fade")
        self.assertEqual(montage.transition(a, b, {}, ["fade"])[0], "hard")
        self.assertEqual(montage.transition(a, dict(b, role="高潮"), {}, [])[0], "hard")

    def test_arc(self):
        issues = []
        timing = [dict(role=r, at=i) for i, r in enumerate(["开头", "展开", "高潮", "收尾"])]
        aesthetics.assess(timing, [[0]*6, [8]*6, [1]*6, [4, 4, 6, 6, 20, 20]],
                          [[30]]*4, lambda i, reason, cost: issues.append(i))
        self.assertEqual(issues, [0, 2, 3])
