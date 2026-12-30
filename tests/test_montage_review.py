import unittest
from backend import montage_review as review, director, montage


class MontageReviewTests(unittest.TestCase):
    def setUp(self):
        analysis = dict(duration=30, fps=24, scenes=[dict(start=i) for i in range(3,30,3)])
        pool = montage.shot_pool(None, analysis, 30)
        slots = [dict(at=i*2, len=2, role="展开", level=1, bar=False) for i in range(4)]
        picks = [dict(c, len=2) for c in pool if c["start"] in (0,6,12,18)]
        seams = [dict(type="fade",duration=.25) for _ in range(3)]
        arranged = montage.finalize(picks, slots, pool, 30, 24, "free", 120, 8, "综合", 4, seams)
        intent = director.parse_demand_rules("卡点混剪，8秒")
        plan = director._beat_plan_arranged(analysis,intent,None,30,dict(ok=True,bpm=120),arranged)
        plan["style"] = "beat"
        director._attach_montage_seams(plan)
        self.draft = dict(plan=plan,locks=set(),analysis=analysis,intent=intent,path=None,
                          pool=pool,picks=picks,slots=slots)

    def test_replace(self):
        result,_ = review.revise(self.draft, "锁定第1个镜头，只改第三处")
        original, revised = self.draft["plan"],result["plan"]
        self.assertEqual([i for i,(a,b) in enumerate(zip(original["keep_ranges"],revised["keep_ranges"]))
                          if a != b], [2])
        self.assertEqual(original["seams"],revised["seams"])
        self.assertEqual(revised["after"],8)
        self.assertFalse(self.draft["locks"])
        with self.assertRaises(ValueError):
            review.revise(result,"换掉1")
        unlocked,_ = review.revise(result,"第1处解锁")
        self.assertFalse(unlocked["locks"])

    def test_preview(self):
        ranges, transition = review.preview(self.draft["plan"],2)
        self.assertEqual(len(ranges),3)
        self.assertEqual(len(transition["seams"]),2)
        self.assertEqual(transition["audio_offset"],2)

    def test_reject_invalid(self):
        for text in ["换掉0","换掉99","换掉第三处，别乱动","删除全部"]:
            with self.assertRaises(ValueError):
                review.revise(self.draft,text)
        with self.assertRaises(ValueError):
            review.revise(dict(self.draft,pool=[]),"换掉3")
