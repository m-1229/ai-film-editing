"""Offline regression checks. No model, external files or video renders required."""
import unittest
from unittest.mock import Mock, patch

import numpy as np

from backend import director, motion, recut, sequence_evidence as seq, vision_director as vd


def plan(starts, lengths):
    return dict(after=sum(lengths),keep_ranges=[[s,s+n] for s,n in zip(starts,lengths)],
                beat=dict(timing=[dict(at=sum(lengths[:i])) for i in range(len(starts))]),
                seams=[dict(type="hard") for _ in starts[1:]])


class SequenceTests(unittest.TestCase):
    def test_fast_event_between_samples(self):
        cap = Mock()
        cap.get.return_value = 24
        cap.read.side_effect = [(True,np.full((32,48,3),x,np.uint8)) for x in [0]*7+[30,80,30]+[0]*14]
        samples,_,trace = seq.scan(cap,0,1,4,32)
        self.assertEqual(cap.set.call_count,1)
        self.assertEqual(len(trace),23)
        self.assertTrue(all(not f.any() for _,f in samples))
        c = dict(trace=trace,start=0,shot_end=1,shot=0)
        self.assertGreater(seq.phases(c,1)["body"],0)
        cells = {}
        rows = vd.action_rows([c],cells)
        self.assertTrue(rows)
        for k,t in rows:
            self.assertAlmostEqual(cells[k],t[2],places=3)
            self.assertTrue(0<=min(t)<=max(t)<1)

    def test_direction_and_gaze(self):
        a = dict(shot=0,context=dict(gaze=(1,-1),out_dir=1))
        b = dict(shot=1,context=dict(gaze=(2,1),in_dir=1))
        self.assertEqual(seq.technique(b,[a]),["顺切","视线匹配","动作匹配"])
        b["context"].update(in_dir=-1,gaze=(1,1))
        self.assertEqual(seq.technique(b,[a]),["顺切"])

    def test_visual_dependency_needs_order_and_shared_subject(self):
        slots = [dict(at=i*2,len=2) for i in range(2)]
        context = dict(vision=dict(concept="开门",arc="进屋"),board=None,boards=[None],cells={"A1":1,"A2":4})
        data = dict(S1=dict(cell="A1",technique="顺切",cause="无",basis="无"),
                    S2=dict(cell="A2",technique="反应切",cause="S1",basis="听到敲门后转身"))
        with patch.object(vd.vision,"ask",return_value=data):
            vd.allocate(slots,6,context)
        history = [dict(start=0,len=2,people=[1])]
        for at,ids,supported in [(3,[1],True),(3,[2],False),(0,[1],False),(5,[1],False)]:
            c = dict(start=at,people=ids)
            seq.score(c,slots[1],history)
            self.assertEqual(c["dependency"]["supported"],supported)

    def test_motion_routed_and_manual_override(self):
        p = plan([0,3,6],[1,1,1])
        p["beat"]["director"] = dict(shots=[dict(at=i,motion=m) for i,m in enumerate(["none","none","zoom_in"])])
        director._apply_effects(p,{},10)
        m = motion.plan_for_segments(p["motion"],[dict(start=i,end=i+1.3) for i in (0,3,6)],
                                     [dict(type="fade",duration=.3)]*2)
        self.assertEqual(list(m),[2])
        director._apply_effects(p,dict(motion=[dict(kind="drift",start=0,end=1)]),10)
        self.assertEqual([x["kind"] for x in p["motion"]],["drift"])

    @patch.object(vd,"frames",return_value=None)
    def test_change_seam_without_replacing_picks(self,_):
        first = [dict(start=3*i,len=2) for i in range(3)]
        slots = [dict(at=i*2,len=2) for i in range(3)]
        issues = [dict(index=1,reason="改衔接：过渡生硬",action="改衔接",visual=True)]
        picks = recut.search([],slots,first,10,issues)
        self.assertEqual(picks,first)
        seams = [dict(type="hard",duration=0) for _ in range(2)]
        context = dict(vision=dict(concept="游园"),issues=issues,auto_motion=True,
                       first_shots=[dict(source=p["start"],applied="hard",motion="none") for p in first])
        data = {f"S{i+1}":dict(cut=k,move="none",why="衔接") for i,k in enumerate(["hard","fade","hard"])}
        with patch.object(vd.vision,"ask",return_value=data) as model:
            vd.direct("x",picks,slots,context,seams,True)
            schema = model.call_args.args[2]["properties"]
            self.assertNotIn("hard",schema["S2"]["properties"]["cut"]["enum"])
        self.assertEqual([s["type"] for s in seams],["fade","hard"])

    def test_replace_one_preserves_others(self):
        pool = [dict(shot=i,start=i*3,shot_end=i*3+3,len=2,score=.5,scale=.5,
                     bright=120,warm=0,tag="mid",group=i) for i in range(5)]
        slots = [dict(at=i*2,len=2,level=1,bar=False) for i in range(3)]
        picks = recut.search(pool,slots,[pool[i] for i in (0,1,4)],15,
                             [dict(index=1,reason="换镜",action="换镜",visual=True)])
        self.assertEqual([picks[0]["start"],picks[-1]["start"]],[0,12])
        self.assertNotEqual(picks[1]["start"],3)

    def test_no_op_and_wrong_direction(self):
        issue = dict(index=0,reason="延长：动作未完成",visual=True,action="延长")
        slots = [dict(at=i*2,len=2) for i in range(2)]
        result = recut.retime(slots,[dict(t=1.5)],24,[issue],[dict(start=i*3) for i in range(2)])
        self.assertEqual(result[0]["len"],2)
        for alt in [plan([0,4],[2,2]),plan([0,4],[1,3]),plan([7,4],[3,1])]:
            self.assertFalse(recut.changes(plan([0,4],[2,2]),alt,[issue])[0]["changed"])

    def test_transition_ranges_and_unresolved_visual(self):
        before,after = plan([0,4],[2,2]),plan([0,7],[2,2])
        after["keep_ranges"] = [dict(start=a,end=b,speed=1) for a,b in after["keep_ranges"]]
        issues = [dict(index=1,reason="原片时间倒跳"),dict(index=1,reason="换镜：表情突变",visual=True)]
        checks = recut.changes(before,after,issues)
        checks[1]["status"] = "不确定"
        self.assertFalse(recut.check_repairs(checks,dict(issues=[])))
        self.assertEqual(checks[0]["status"],"已解决")

    @patch.object(vd,"frames",return_value=None)
    def test_no_false_acceptance(self,_):
        issue = dict(index=1,reason="换镜：反应突兀",action="换镜",visual=True)
        p,q = plan([0,4],[2,2]),plan([0,7],[2,2])
        for status,expected in [("不确定",False),("仍存在",False),("已解决",True)]:
            fixes = recut.changes(p,q,[issue])
            with patch.object(vd.vision,"ask",return_value=dict(status=status,note="观察结果")):
                vd.verify("mock",q,fixes)
            self.assertEqual(recut.check_repairs(fixes,dict(issues=[])),expected)
            self.assertFalse(recut.check_repairs(fixes,dict(issues=[issue])))


if __name__=="__main__":
    unittest.main()
