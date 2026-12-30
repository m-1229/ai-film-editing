import unittest
import numpy as np
from backend import narrative as n, recut


class NarrativeTests(unittest.TestCase):
    def test_pan_with_independent_subject(self):
        flow = np.full((72,128,2), (4,0), np.float32)
        boxes = [("body", (40,15,40,40))]
        pan = n.split_flow(flow, boxes, flow.shape, .2)
        flow[15:55,40:80,0] -= 6
        action = n.split_flow(flow, boxes, flow.shape, .2)
        self.assertLess(pan["subject"], .02)
        self.assertGreater(action["subject"], .8)
        self.assertAlmostEqual(pan["camera"], action["camera"], places=2)
        self.assertLess(action["dx"], 0)

    def test_gaze_and_distance(self):
        prev = {5:(.1,0), 9:(.9,0)}
        self.assertEqual(n.relations({5:(.2,1), 9:(.8,-1)},prev)[0][2], "相向注视")
        self.assertEqual(n.relations({5:(.2,0), 9:(.8,0)},prev)[0][2], "靠近")
        self.assertFalse(n.relations({5:(.2,1)}, prev))

    def test_evidence(self):
        rows = [dict(at=i, pairs=[(1,2,"同框")], positions={}, effects=[], motion=None,
                     interaction="协助", sample=i) for i in range(2)]
        c = dict(start=0, evidence=rows)
        n.enrich(c,2)
        self.assertEqual(c["context"]["basis"], "画面推测")
        c["lines"] = [(0,1,"Help me!")]
        n.enrich(c,2)
        self.assertEqual(c["context"]["motive"], "求助")
        self.assertEqual(c["context"]["basis"], "台词")
        c["lines"] = []
        rows[1]["sample"] = 0
        n.enrich(c,2)
        self.assertIsNone(c["context"]["relation"])

    def test_retime(self):
        slots = [dict(at=i*2, len=2) for i in range(4)]
        beats = [dict(t=i*.5,level=1) for i in range(16)]
        seed = [dict(start=i*3) for i in range(4)]
        revised = recut.retime(slots, beats, 30, [dict(index=1,reason="动作峰值后立即切走")],seed)
        self.assertGreater(revised[1]["len"],2)
        self.assertEqual(sum(s["len"] for s in revised),8)
        self.assertEqual(slots[1]["len"],2)
        for a,b in zip(revised,revised[1:]):
            self.assertAlmostEqual(a["at"]+a["len"],b["at"])
            self.assertIn(b["at"],[d["t"] for d in beats])

    def test_effects(self):
        a = np.zeros((144,256,3),np.uint8)
        b = a.copy()
        b[:,:128] = 255
        c = np.full_like(a,255)
        self.assertIn("疑似擦除转场", n.effects(list(enumerate([a,b,c])))[1])
        for x in range(45,150,12):
            a[110:120,x:x+6] = 255
        self.assertIn("疑似字幕",n.effects([(0,a),(1,a)])[0])
        self.assertNotIn("疑似字幕",n.effects([(0,a),(1,np.roll(a,5,axis=1))])[0])

    def test_borrow_across_short_shots(self):
        slots = [dict(at=1.5*i, len=1.5 if i<3 else 3) for i in range(4)]
        beats = [dict(t=i*.75,level=1) for i in range(10)]
        seed = [dict(start=i*3) for i in range(4)]
        trial = recut.retime(slots,beats,24,[dict(index=1,reason="高潮缺少动作对比")],seed)
        self.assertEqual([s["len"] for s in trial], [1.5,2.25,1.5,2.25])

    def test_pause(self):
        from types import SimpleNamespace
        words = [SimpleNamespace(start=t, end=t+.3, word=" hello", probability=.9)
                 for t in [0,.4,2]]
        chunks = n.phrases(words)
        self.assertEqual(len(chunks), 2)
        self.assertFalse(n.bisects(chunks[0],.35))
        self.assertTrue(n.bisects(chunks[0],.55))
