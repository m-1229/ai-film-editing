from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import cv2
import numpy as np

from backend import recut


def video(path, values):
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 10, (96, 64))
    try:
        for value in values:
            for _ in range(10):
                writer.write(np.full((64, 96, 3), value, dtype=np.uint8))
    finally:
        writer.release()


def plan(starts):
    return dict(beat=dict(strategy="剧情", timing=[dict(at=i, group=i) for i in range(3)]),
                keep_ranges=[[x, x+1] for x in starts], after=3,
                seams=[dict(type="hard"), dict(type="hard")])


class RecutTests(unittest.TestCase):
    def test_groups(self):
        pool = [dict(shot=i, start=i, shot_end=i+1, tag="mid", warm=0,
                     bright=light, concept=label)
                for i, (label, light) in enumerate([("对话", 80), ("反应", 90), ("环境", 190)])]
        self.assertEqual(recut.group_events(pool), 2)
        self.assertEqual([p["group"] for p in pool], [0, 0, 1])

    def test_timeline(self):
        pool = [dict(shot=i, start=i*2, shot_end=i*2+1, score=.5, scale=.5,
                     bright=120, warm=0, tag="mid", group=i) for i in range(4)]
        slots = [dict(at=i, len=1, bar=False, level=1, strategy="剧情") for i in range(3)]
        picks = recut.search(pool, slots, pool[:3], 8)
        self.assertEqual(len(picks), 3)
        self.assertTrue(all(b["start"] >= a["start"]+1 for a,b in zip(picks, picks[1:])))

    def test_accept_and_rollback(self):
        for expected, colors in [(True, [60, 90, 120]), (False, [10, 240, 10])]:
            with TemporaryDirectory() as folder:
                path = Path(folder)/"first.mp4"
                video(path, [60, 90, 120])
                original = path.read_bytes()
                result = recut.review(path, plan([0, 4, 2]), lambda issues: plan([0, 2, 4]),
                                      lambda alt, dest: video(dest, colors), lambda: False)
                report = result["beat"]["review"]
                self.assertEqual(report["accepted"], expected)
                self.assertEqual(report["first"]["frames"], 30)
                self.assertEqual(report["first"]["cost"], 4)
                if not expected:
                    self.assertEqual(path.read_bytes(), original)

    def test_clean_skips_render(self):
        with TemporaryDirectory() as folder:
            path = Path(folder)/"ok.mp4"
            video(path, [60, 90, 120])
            result = recut.review(path, plan([0, 2, 4]), self.fail, self.fail, lambda: False)
            self.assertFalse(result["beat"]["review"]["accepted"])


if __name__ == "__main__":
    unittest.main()
