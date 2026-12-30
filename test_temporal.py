import unittest

import numpy as np

from backend import beat, montage, semantic


class TemporalTests(unittest.TestCase):
    def test_burst(self):
        patch = np.random.default_rng(1).integers(0, 255, (42, 50, 3), dtype=np.uint8)
        frames = []
        for i, x in enumerate([4, 4, 5, 9, 17, 21, 22, 22]):
            frame = np.zeros((72, 128, 3), np.uint8)
            frame[15:57, x:x+50] = patch
            frames.append((i/5, frame))
        track, events = semantic.motion_track(frames)
        a, peak, b, strength = max(events, key=lambda e: e[3])
        self.assertAlmostEqual(peak, .7)
        self.assertTrue(a < peak < b)
        candidate = dict(track=track, events=events, start=0)
        slot = dict(drive=.9, mood="激烈", len=1.4)
        self.assertGreater(semantic.sync_score(candidate, dict(slot, accent=.7)),
                           semantic.sync_score(candidate, dict(slot, accent=0)))

    def test_dynamics(self):
        detail = [dict(t=i, energy=1, level=1) for i in range(4)]
        wave = np.tile([.1, -.1], 50)
        beat._dynamics(np.concatenate([wave*v for v in [.1, 1, 1, .1]]), 100, detail)
        slots = [dict(at=i, len=2) for i in (0, 2)]
        semantic.soundtrack(slots, detail, "综合")
        self.assertEqual([s["mood"] for s in slots], ["渐强", "回落"])

    def test_strategies(self):
        detail = [dict(t=i/2, level=1, drive=.8) for i in range(25)]
        for label, style in [("运动", "运动"), ("对话", "剧情"), ("环境", "旅行")]:
            self.assertEqual(semantic.strategy([dict(shot=1, concept=label)]), style)
            explicit = montage.make_slots(detail, 120, 12, 3, style=style)
            self.assertEqual(len(explicit), 8)
        self.assertGreater(len(montage.make_slots(detail, 120, 12, None, style="运动")),
                           len(montage.make_slots(detail, 120, 12, None, style="旅行")))


if __name__ == "__main__":
    unittest.main()
