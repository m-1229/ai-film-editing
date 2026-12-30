import unittest
import numpy as np
from backend import continuity as cc


class ContinuityTests(unittest.TestCase):
    def test_cross_and_return(self):
        tracker = cc.Tracker()
        def step(t, red, blue, scene=0):
            frame = np.zeros((80, 160, 3), np.uint8)
            boxes = []
            for x, color in [(red, (0,0,220)), (blue, (220,0,0))]:
                if x is not None:
                    frame[10:40, x:x+20] = color
                    boxes.append(("body", (x, 10, 20, 30)))
            return tracker.update(frame, boxes, t, scene)
        step(0, 10, 120)
        self.assertEqual(step(.2, 35, 95), [1, 2])
        self.assertEqual(step(.4, None, 75), [2])
        self.assertEqual(step(.6, 90, 45), [1, 2])
        self.assertEqual(step(.8, 100, 20, 1), [1, 2])
        self.assertEqual(step(7, 100, 20, 2), [])

    def test_dissolve_and_cut(self):
        rng = np.random.default_rng(57)
        a,b = rng.integers(0, 255, (2, 24, 40, 3), dtype=np.uint8)
        mix = (a*.5+b*.5).astype(np.uint8)
        self.assertGreater(cc.transitions(list(enumerate([a,mix,b])))[1], .9)
        self.assertEqual(cc.transitions(list(enumerate([a,a,b])))[1], 0)
        self.assertEqual(cc.transitions(list(enumerate([a, np.full_like(a,255),a])))[1], 1)

    def test_context(self):
        a = dict(start=1, concept="对峙", group=1, people=[1], len=1)
        b = dict(start=4, concept="反应", group=2, people=[1])
        cc.link([a,b])
        self.assertGreater(cc.preference(b, {}, [a]), cc.preference(b, {}, []))
        unrelated = dict(start=5, concept="倒地", group=3, people=[2])
        cc.link([a,unrelated])
        self.assertNotIn("cause", unrelated)

    def test_role_specific(self):
        quiet = dict(visual={"收尾": .8, "高潮": -.5})
        strong = dict(visual={"收尾": -.4, "高潮": .8})
        for role, best, other in [("高潮", strong, quiet), ("收尾", quiet, strong)]:
            self.assertGreater(cc.preference(best, dict(role=role), []),
                               cc.preference(other, dict(role=role), []))

    def test_window_recomputed(self):
        c = dict(start=0, observations=[(0, [1], 1., {}), (1, [2], 0., {})])
        cc.window(c, 1)
        self.assertEqual(c["risk"], 1)
        c["start"] = 1
        cc.window(c, 1)
        self.assertEqual(c["people"], [2])
        self.assertEqual(c["risk"], 0)
