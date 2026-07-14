import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("wig_batch", ROOT / "scripts/wig_batch.py")
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC.loader
SPEC.loader.exec_module(MODULE)


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.config = json.loads((ROOT / "config/project.example.json").read_text("utf-8"))

    def test_mock_plan_is_deterministic_and_vertical(self):
        with tempfile.TemporaryDirectory() as value:
            job = Path(value)
            (job / "manifest.json").write_text((ROOT / "examples/mock_manifest.json").read_text("utf-8"), "utf-8")
            (job / "manual-shots.json").write_text((ROOT / "examples/manual_shots.example.json").read_text("utf-8"), "utf-8")
            (job / "transcript.json").write_text((ROOT / "examples/transcript.example.json").read_text("utf-8"), "utf-8")
            first = MODULE.build_plan(job, self.config, 13771, 1)
            second = MODULE.build_plan(job, self.config, 13771, 1)
            self.assertEqual(first, second)
            self.assertEqual(first["output_profile"]["width"], 1080)
            self.assertEqual(first["output_profile"]["height"], 1920)
            self.assertEqual(first["output_profile"]["fps"], 60)
            self.assertGreaterEqual(len(first["segments"]), 1)
            self.assertLessEqual(first["estimated_duration"], 19.5)
            self.assertTrue(all(s["speed"] <= 1.3 for s in first["segments"]))
            ranges = sorted((s["start"], s["start"] + s["source_duration"]) for s in first["segments"])
            self.assertTrue(all(left[1] <= right[0] for left, right in zip(ranges, ranges[1:])))

    def test_versions_use_distinct_seeds(self):
        seeds = [self.config["seed"] + i * 9973 for i in range(3)]
        self.assertEqual(len(seeds), len(set(seeds)))

    def test_short_source_is_never_extended_to_target(self):
        manifest = {"source": {"duration": 10.0}, "visual_cluster_count": 1}
        target, reason = MODULE.adaptive_target(manifest, self.config, 1)
        self.assertLess(target, 10.0)
        self.assertEqual(reason["rule"], "never extend or repeat footage to reach a duration target")

    def test_low_diversity_source_gets_shorter_target(self):
        manifest = {"source": {"duration": 45.0}, "visual_cluster_count": 3}
        target, _ = MODULE.adaptive_target(manifest, self.config, 1)
        self.assertEqual(target, 6.0)

    def test_tiktok_title_is_used_as_safe_filename(self):
        title = MODULE.tiktok_title_from_script("No plucking or bleaching. Ready in about five minutes.", "Ready in Five Minutes")
        self.assertIn("5 Minutes", title)
        self.assertEqual(MODULE.safe_title_filename(title), title.replace(":", " "))

    def test_title_rules_do_not_collide_on_one_shared_word(self):
        morning = MODULE.tiktok_title_from_script("Enough time to get out the door in the morning.", "A Faster Morning Routine")
        baby_hairs = MODULE.tiktok_title_from_script("Stop recreating baby hairs every morning.", "No More Redoing Baby Hairs")
        self.assertNotEqual(morning, baby_hairs)
        self.assertIn("Baby Hairs", baby_hairs)

    def test_voiceover_srt_uses_applied_script(self):
        with tempfile.TemporaryDirectory() as value:
            job = Path(value)
            MODULE.write_json(job / "transcript.json", {"segments": []})
            plan = {
                "estimated_duration": 6.0,
                "segments": [],
                "subtitles": {"max_chars_per_line": 20},
                "copy": {"voiceover_script_en": "These curls can be refreshed quickly with water and gentle finger styling."},
            }
            output = job / "voiceover.srt"
            MODULE.build_srt(job, plan, output, 6.0)
            text = output.read_text("utf-8")
            self.assertIn("These curls", text)
            self.assertIn("00:00:00,000", text)

    def test_review_gate_blocks_false_fields(self):
        with tempfile.TemporaryDirectory() as value:
            job = Path(value)
            (job / "review.json").write_text((ROOT / "config/review.example.json").read_text("utf-8"), "utf-8")
            ok, missing = MODULE.review_ok(job)
            self.assertFalse(ok)
            self.assertEqual(set(missing), set(MODULE.REVIEW_KEYS))

    @unittest.skipUnless(os.environ.get("WIG_RUN_FFMPEG_SMOKE") == "1", "set WIG_RUN_FFMPEG_SMOKE=1 for render test")
    def test_synthetic_preview_render(self):
        ffmpeg, ffprobe = MODULE.require_media_tools()
        with tempfile.TemporaryDirectory() as value:
            root = Path(value)
            MODULE.init_project(root)
            (root / "outputs/subtitles").mkdir(parents=True, exist_ok=True)
            source_path = root / "synthetic-smoke.mp4"
            subprocess.run([
                ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "testsrc2=size=720x1280:rate=30",
                "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
                "-t", "9", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-shortest", str(source_path),
            ], check=True)
            source = MODULE.probe(source_path, ffprobe)
            source["id"] = "synthetic-smoke"
            job = root / "work/jobs/synthetic-smoke"
            job.mkdir(parents=True)
            MODULE.write_json(job / "manifest.json", {
                "source": source, "scene_changes": [1.8, 3.6, 5.4, 7.2], "silences": [],
                "freezes": [], "black_ranges": [], "contact_sheet": "", "review_required": True,
            })
            MODULE.write_json(job / "manual-shots.json", {
                "reviewed": True,
                "shots": [
                    {"start": 0.0, "end": 1.7, "tags": ["product-closeup"], "quality": 0.8},
                    {"start": 1.8, "end": 3.5, "tags": ["install"], "quality": 0.8},
                    {"start": 3.6, "end": 5.3, "tags": ["process"], "quality": 0.8},
                    {"start": 5.4, "end": 7.1, "tags": ["final-look"], "quality": 0.9},
                    {"start": 7.2, "end": 8.9, "tags": ["dynamic"], "quality": 0.9}
                ],
            })
            MODULE.write_json(job / "transcript.json", {"status": "approved", "language": "en", "segments": []})
            plan = MODULE.build_plan(job, self.config, 13771, 1)
            plan_path = job / "plans/smoke.plan.json"
            MODULE.write_json(plan_path, plan)
            rendered = MODULE.render_plan(job, plan_path, self.config, root, preview=True)
            info = MODULE.probe(rendered, ffprobe)
            self.assertEqual((info["width"], info["height"]), (540, 960))
            self.assertGreaterEqual(info["fps"], 29.5)
            self.assertTrue(info["has_audio"])


if __name__ == "__main__":
    unittest.main()
