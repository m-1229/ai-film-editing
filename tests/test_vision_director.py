import unittest
from unittest.mock import patch
from backend import aesthetics, vision_director as vd, recut


class DirectorTests(unittest.TestCase):
    @patch.object(vd.vision, "ask",return_value={"S1":"B2","S2":"D3"})
    def test_grid_labels_are_source_times(self, _):
        slots = [dict(at=0,len=2),dict(at=2,len=2)]
        context = dict(vision=dict(concept="旅程",arc="旅程"),cells={"B2":4.5,"D3":13.5},board=None)
        vd.allocate(slots,16,context)
        self.assertEqual([s["vision_at"] for s in slots],[4.5,13.5])

    @patch.object(vd, "frames",return_value=None)
    def test_no_change(self, _):
        plan = dict(after=4,beat=dict(director=dict(model="local",concept="旅程"),
                                    timing=[dict(at=0),dict(at=2)]))
        checks = dict(issues=[],cost=0)
        with patch.object(vd.vision, "ask", return_value=dict(shot="S2",action="换镜",note="无需调整")):
            vd.critique("film",plan,checks)
        self.assertFalse(checks["issues"])

    def test_reject_unsupported_cut(self):
        with patch.object(vd.vision, "ask", return_value={"cut":"untrusted"}):
            with self.assertRaises(ValueError):
                vd.query("test", [], vd.fields(cut=vd.choice(vd.EFFECTS)))

    def test_tempo_and_selection(self):
        beats = [dict(t=.5*i, level=1) for i in range(42)]
        fast, slow = [aesthetics.pace(beats,20,24,"综合",r) for r in ("紧凑","舒展")]
        self.assertGreater(len(fast),len(slow))
        for plan in (fast, slow):
            self.assertAlmostEqual(sum(s["len"] for s in plan), 20)
        slot = dict(vision_at=8,len=2)
        self.assertGreater(vd.target_score(dict(start=7),slot,20),vd.target_score(dict(start=2),slot,20))

    @patch.object(vd,"frames",return_value=None)
    def test_local_constraints(self, _):
        context = {"vision":{"concept":"逐渐放慢"}}
        picks = [dict(start=3*i,len=2) for i in range(4)]
        slots = [dict(at=2*i) for i in range(4)]
        seams = [dict(type="hard", duration=0) for _ in range(3)]
        result = {f"S{i+1}":dict(cut=k,why="衔接") for i,k in enumerate(("hard","fade","hblur","fadeblack"))}
        with patch.object(vd.vision, "ask", return_value=result):
            vd.direct("x",picks,slots,context,seams,True)
        self.assertEqual([x["type"] for x in seams],["fade","hard","fadeblack"])

    @patch.object(vd,"frames",return_value=None)
    def test_feedback(self, _):
        plan = dict(after=4,beat=dict(director=dict(model="local",concept="旅程"),
                                    timing=[dict(at=0),dict(at=2)]))
        checks = dict(issues=[],cost=0)
        with patch.object(vd.vision, "ask", return_value=dict(shot="S2",action="延长",note="保留动作")):
            vd.critique("film",plan,checks)
        self.assertEqual(checks["issues"][0]["index"],1)
        revised = recut.retime([dict(at=0,len=2),dict(at=2,len=2)],
                               [dict(t=1.5),dict(t=2),dict(t=2.5)],24,checks["issues"],[dict(start=0),dict(start=3)])
        self.assertGreater(revised[1]["len"],2)
