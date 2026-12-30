"""Regression coverage for reviewed talking-head plans and their local API."""

import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from backend import director, server, talking_head


PROMPT = "我让它自己在合适的地方加不同的剪辑手法"
SEGMENTS = [
    {"start": 0.5, "end": 3.8, "text": "先说第一部分。"},
    {"start": 5.7, "end": 10.8, "text": "这里接着讲。"},
    {"start": 14.0, "end": 21.0, "text": "接下来聊另一个例子。"},
]


class TestTalkingHeadReview(unittest.TestCase):
    def test_require_evidence_for_cut_and_protect_speech(self):
        intent = director.parse_demand_rules(PROMPT)
        analysis = {
            "duration": 22., "has_audio": True, "silent": [
                {"start": 1., "end": 3.},  # ASR still has recognized speech here.
                {"start": 4., "end": 5.5},  # pause, same shot
                {"start": 11., "end": 13.8},  # pause and a new shot
            ],
            "scenes": [{"start": 12.5}], "redundant": [{"start": 15., "end": 20.}],
            "static": [{"start": 14., "end": 21.}],
        }
        points = talking_head.suggest(analysis, SEGMENTS, intent, "auto")
        self.assertEqual([p["technique"] for p in points], ["hard", "dissolve"])
        self.assertTrue(all(p["start"] >= 4 and p["end"] < 14 for p in points))
        revised, change = talking_head.revision(points, "把第二处改成硬切")
        self.assertEqual(revised[0], points[0])
        self.assertEqual(change["technique"], "hard")
        narrowed, _ = talking_head.revision(revised, "第 2 处多留一点气口")
        self.assertGreater(narrowed[1]["start"], revised[1]["start"])
        self.assertLess(narrowed[1]["end"], revised[1]["end"])
        self.assertEqual(narrowed[0], revised[0])
        restored, _ = talking_head.revision(revised, "第 2 处保留")
        self.assertEqual(len(talking_head.plan_for_points(restored, intent, 22.)["cut_ranges"]), 1)

    def test_wont_overlap_speech_to_add_transition(self):
        intent = director.parse_demand_rules(PROMPT)
        analysis = {
            "duration": 22., "has_audio": True,
            "speech": {"retake": [{"start": 4., "end": 5.5, "reason": "这句重说了"}]},
        }
        points = talking_head.suggest(analysis, SEGMENTS, intent, "auto")
        self.assertEqual(points[0]["type"], "retake")
        with self.assertRaisesRegex(ValueError, "紧邻说话"):
            talking_head.revision(points, "第 1 处改成叠化")

    def test_review_preview_revision_and_confirm_use_same_plan(self):
        class Analyzer:
            def __init__(self, _path):
                self.duration, self.fps, self.has_audio = 22., 25., True
                self.scenes, self.static_segments, self.blank_segments = [{"start": 12.5}], [], []
                self.silent_segments = [{"start": 4., "end": 5.5}, {"start": 11., "end": 13.8}]

            def analyze(self, **_options):
                pass

        def fake_render(_source, output, _ranges, **_options):
            Path(output).write_bytes(b"review test")

        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source.mp4"
            source.touch()
            outputs = Path(tmp) / "output"
            client = server.app.test_client()

            def call(route, **payload):
                response = client.post(route, json=dict(payload, path=str(source)))
                self.assertEqual(response.status_code, 200, response.json)
                job = response.json["job"]
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    state = client.get(f"/api/job/{job}").json["job"]
                    self.assertNotIn("_draft", state)
                    if state["status"] == "done":
                        return state["result"]
                    self.assertEqual(state["status"], "running", state)
                    time.sleep(0.025)
                self.fail("review job timed out")

            with (patch.object(server, "OUTPUT_DIR", outputs),
                  patch.object(director, "llm_ready", return_value=False),
                  patch("backend.ai_analyzer.AIAnalyzer", Analyzer),
                  patch("backend.subtitle.transcribe", return_value=SEGMENTS) as transcribe,
                  patch("utils.ffmpeg_setup.ensure_ffmpeg", return_value="ffmpeg"),
                  patch("backend.renderer.render_cut", side_effect=fake_render) as render):
                draft = call("/api/direct", text=PROMPT, render=True,
                             effects={"transition": {"on": True, "type": "white"}})
                self.assertTrue(draft["no_render"])
                self.assertEqual([p["technique"] for p in draft["points"]], ["hard", "dissolve"])
                render.assert_not_called()
                review_id = draft["review_id"]
                preview = call("/api/direct/review", action="preview", review_id=review_id, point=2)
                self.assertTrue(Path(preview["preview_path"]).exists())
                seam = render.call_args.kwargs["transition"]["seams"][0]
                self.assertEqual(seam, draft["plan"]["transition"]["seams"][1])
                revised = call("/api/direct/review", action="revise", review_id=review_id,
                               text="第 2 处改成硬切")
                self.assertEqual(revised["points"][0], draft["points"][0])
                self.assertEqual(revised["points"][1]["technique"], "hard")
                self.assertFalse(outputs.exists())
                result = call("/api/direct/review", action="render", review_id=revised["review_id"])
                self.assertTrue(Path(result["output"]).exists())
                self.assertEqual(render.call_args.args[2], revised["plan"]["keep_ranges"])
                self.assertEqual(render.call_args.kwargs["transition"], revised["plan"]["transition"])
                transcribe.assert_called_once()
                source.write_bytes(b"changed")
                stale = client.post("/api/direct/review", json={"path": str(source), "action": "render",
                                                               "review_id": review_id})
                self.assertEqual(stale.status_code, 409)


if __name__ == "__main__":
    unittest.main()
