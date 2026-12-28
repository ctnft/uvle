"""Integration tests on synthetic FFmpeg media: import, preprocessing, resume, invalidation, reinspection, cache."""

import json
import re
import shutil
import unittest

from tests.support import (FFMPEG, TempProject, config, lesson_cues, lesson_spec, make_lesson, make_video,
                           needs_ffmpeg, write_srt)
from uvle import cache
from uvle.core.models import ID_PATTERN
from uvle.orchestration.pipeline import STAGES, Pipeline, tools_from
from uvle.sources.manager import SourceManager, episode_number
from uvle.util.hashing import sha256_file
from uvle.util.resources import ResourceGuard
from uvle.visual.reinspect import RequestError, Reinspector


def stat_sig(path):
    st = path.stat()
    return sha256_file(path), st.st_size, st.st_mtime_ns


class EpisodeNumberTests(unittest.TestCase):
    def test_episode_number_forms(self):
        for name, expected in (("EP.91 - Harga", 91), ("ep 7 intro", 7), ("Episode_012 x", 12), ("eps#3", 3),
                               ("STEP 5", None), ("no number", None), ("deep92", None)):
            self.assertEqual(episode_number(name), expected, name)


@needs_ffmpeg
class ImportTests(TempProject):
    def test_unicode_brackets_emoji_spaces_and_subtitle_matching(self):
        folder = self.media / "Kursus [2024] 🦈 Lion"
        folder.mkdir()
        video = make_lesson(folder, "EP.91 - Harga [B] 🦈 (final).mp4")
        write_srt(folder / "ep.91 - harga [b] 🦈 (FINAL).id.srt", lesson_cues())     # case + language suffix
        write_srt(folder / "EP.92 other.srt", lesson_cues())                          # orphan, must be reported
        before = stat_sig(video)
        ws = self.workspace()
        report = SourceManager(ws, tools_from(ws)).import_paths([self.media], recursive=True)
        self.assertEqual(report.counts(), {"imported": 1})
        outcome = report.outcomes[0]
        self.assertEqual(len(outcome.subtitles), 2)
        self.assertEqual(len(report.orphan_subtitles), 1)
        row = ws.store.one("SELECT * FROM episodes")
        self.assertEqual(row["episode_number"], 91)
        self.assertTrue(row["id"].startswith("SRC-") and ID_PATTERN.fullmatch(row["id"]))
        self.assertEqual(stat_sig(video), before)                                     # original untouched

    def test_duplicates_by_content_and_new_subtitle_updates(self):
        video = make_lesson(self.media, "a.mp4", srt=False)
        copy = self.media / "copy of a.mp4"
        shutil.copyfile(video, copy)
        ws = self.workspace()
        manager = SourceManager(ws, tools_from(ws))
        self.assertEqual(manager.import_paths([video]).counts(), {"imported": 1})
        self.assertEqual(manager.import_paths([copy, video]).counts(), {"duplicate": 2})
        self.assertEqual(ws.store.one("SELECT COUNT(*) FROM episodes")[0], 1)
        write_srt(self.media / "a.srt", lesson_cues())
        self.assertEqual(manager.import_paths([video]).counts(), {"updated": 1})

    def test_missing_path_and_files_inside_workspace_are_not_imported(self):
        ws = self.workspace()
        inside = ws.root / "episodes" / "planted.mp4"
        make_lesson(inside.parent, inside.name, srt=False)
        report = SourceManager(ws, tools_from(ws)).import_paths([self.root / "nope.mp4", ws.root], recursive=True)
        self.assertEqual(report.outcomes, [])
        self.assertEqual(len(report.skipped), 1)


@needs_ffmpeg
class PipelineTests(TempProject):
    def setUp(self):
        super().setUp()
        self.video = make_lesson(self.media, "EP.05 lesson [demo] 🦈.mp4", bom=True, crlf=True)
        self.ws = self.workspace()
        SourceManager(self.ws, tools_from(self.ws)).import_paths([self.video])
        self.episode = self.ws.store.one("SELECT id FROM episodes")[0]

    def manifest(self):
        return json.loads((self.ws.episode_dir(self.episode) / "manifest.json").read_text(encoding="utf-8"))

    def test_end_to_end_evidence_and_reuse(self):
        before = stat_sig(self.video)
        result = Pipeline(self.ws).process_episode(self.episode)
        self.assertEqual(result.status, "complete", result.error)
        m = self.manifest()
        frames = m["frames"]
        by_reason = lambda r: [f["ms"] for f in frames if r in f["reasons"]]
        self.assertTrue(any(1900 <= ms <= 2900 for ms in by_reason("visual_change")), by_reason("visual_change"))
        self.assertTrue(any(3900 <= ms <= 4900 for f in frames for ms in [f["ms"]]
                            if "visual_change" in f["reasons"] and f["change"].get("changed_cells", 0) <= 2))
        self.assertTrue(any(5900 <= ms <= 6900 for ms in by_reason("colour_change")), by_reason("colour_change"))
        self.assertTrue(any(9900 <= ms <= 10100 for ms in by_reason("scene_cut")), by_reason("scene_cut"))
        self.assertEqual(len(m["cues"]), 4)
        self.assertEqual({(f["width"], f["height"]) for f in frames}, {(320, 240)})   # original resolution
        for f in frames:
            self.assertTrue(ID_PATTERN.fullmatch(f["id"]))
            self.assertTrue(self.ws.resolve(f["path"]).is_file())
            self.assertTrue(self.ws.resolve(f["preview_path"]).is_file())
            self.assertEqual(sha256_file(self.ws.resolve(f["path"])), f["sha256"])
        text = json.dumps(m, ensure_ascii=False)
        self.assertNotIn(str(self.root), text)
        self.assertIsNone(re.search(r'"[A-Za-z]:[\\/]', text))                      # no absolute paths
        self.assertEqual(stat_sig(self.video), before)
        again = Pipeline(self.ws).process_episode(self.episode)
        self.assertEqual(set(again.stages.values()), {"reused"})

    def test_config_change_invalidates_only_dependent_stages(self):
        Pipeline(self.ws).process_episode(self.episode)
        ws = self.reopen(self.ws, config(alignment__segment_target_seconds=30.0))
        result = Pipeline(ws).process_episode(self.episode)
        self.assertEqual({s for s, v in result.stages.items() if v == "ran"}, {"align"})
        ws = self.reopen(ws, config(alignment__segment_target_seconds=30.0, visual__cell_change_threshold=0.05))
        result = Pipeline(ws).process_episode(self.episode)
        self.assertEqual({s for s, v in result.stages.items() if v == "ran"}, {"selection", "extract", "align"})

    def test_changed_subtitle_reruns_subtitle_dependants_not_analysis(self):
        Pipeline(self.ws).process_episode(self.episode)
        old_ids = {c["id"] for c in self.manifest()["cues"]}
        srt = self.video.with_suffix(".srt")
        write_srt(srt, lesson_cues()[:3])                       # edited in place: same path, new content
        # Before re-import the stale record must not be used to label the new content.
        result = Pipeline(self.ws).process_episode(self.episode)
        self.assertEqual(self.ws.store.one("SELECT code FROM issues WHERE code='SUBTITLE_CHANGED'")[0],
                         "SUBTITLE_CHANGED")
        self.assertEqual(self.manifest()["cues"], [])
        self.assertEqual(SourceManager(self.ws, tools_from(self.ws)).import_paths([self.video]).counts(),
                         {"updated": 1})
        result = Pipeline(self.ws).process_episode(self.episode)
        self.assertEqual(result.stages["analysis"], "reused")
        self.assertEqual(result.stages["subtitles"], "ran")
        cues = self.manifest()["cues"]
        self.assertEqual(len(cues), 3)
        self.assertFalse(old_ids & {c["id"] for c in cues})    # new content, new cue IDs
        statuses = sorted(s["status"] for s in self.manifest()["sources"] if s["kind"] == "subtitle")
        self.assertEqual(statuses, ["active", "superseded"])

    def test_failure_mid_extract_is_recorded_and_resume_completes(self):
        def fault(stage, point):
            if (stage, point) == ("extract", "after_three_frames"):
                raise RuntimeError("simulated crash")
        result = Pipeline(self.ws, fault=fault).process_episode(self.episode)
        self.assertEqual(result.status, "failed")
        self.assertEqual(self.ws.store.stage(self.episode, "extract")["status"], "failed")
        self.assertTrue(self.ws.store.one("SELECT COUNT(*) FROM issues WHERE code='STAGE_FAILED'")[0])
        result = Pipeline(self.ws).process_episode(self.episode)
        self.assertEqual(result.status, "complete")
        self.assertEqual(result.stages["analysis"], "reused")
        self.assertGreaterEqual(json.loads(self.ws.store.stage(self.episode, "extract")["detail_json"])["reused"], 3)

    def test_interrupt_mid_analysis_then_reopen_and_resume(self):
        def fault(stage, point):
            if (stage, point) == ("analysis", "mid_stream"):
                raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            Pipeline(self.ws, fault=fault).run([self.episode])
        self.assertEqual(self.ws.store.stage(self.episode, "analysis")["status"], "interrupted")
        self.assertFalse((self.ws.episode_dir(self.episode, "analysis") / "grid.bin").exists())   # no partial file
        ws = self.reopen(self.ws)
        self.assertEqual(ws.store.one("SELECT status FROM runs ORDER BY id DESC")[0], "interrupted")
        results = Pipeline(ws).run(None, command="resume")
        self.assertEqual(results[0].status, "complete")

    def test_low_resources_pause_safely(self):
        low = ResourceGuard(512, 5.0, ram_probe=lambda: 100.0, disk_probe=lambda _p: 100.0)
        result = Pipeline(self.ws, guard=low).process_episode(self.episode)
        self.assertEqual(result.status, "paused")
        self.assertEqual(self.ws.store.one("SELECT code FROM issues ORDER BY id DESC")[0], "RESOURCE_RAM")
        no_disk = ResourceGuard(512, 5.0, ram_probe=lambda: None, disk_probe=lambda _p: 1.0)
        self.assertEqual(Pipeline(self.ws, guard=no_disk).process_episode(self.episode).status, "paused")
        self.assertEqual(Pipeline(self.ws).process_episode(self.episode).status, "complete")

    def test_reinspection_requests_are_validated_and_promoted(self):
        Pipeline(self.ws).process_episode(self.episode)
        r = Reinspector(self.ws, self.episode, "test")
        frame = r.execute({"kind": "frame", "at": 4.3})["frames"][0]
        self.assertEqual(frame["origin"], "reinspection")
        self.assertEqual((frame["width"], frame["height"]), (320, 240))
        roi = r.execute({"kind": "roi", "at": 4.5, "box": [0.7, 0.6, 0.8, 0.75], "upscale": 4})["regions"][0]
        self.assertTrue(roi["id"].startswith("ROI-"))
        self.assertEqual((roi["width"], roi["height"]), (roi["pixels"][2] * 4, roi["pixels"][3] * 4))
        ctx = r.execute({"kind": "context", "at": 4.0, "cues": 1})
        self.assertEqual(len(ctx["during"]), 1)
        bad = [{"kind": "frame", "at": 999}, {"kind": "frame", "at": 1, "path": "../../x"},
               {"kind": "original", "frame_id": "FRM-../../etc"}, {"kind": "range", "start": 0, "end": 13, "fps": 30},
               {"kind": "roi", "at": 1, "box": [0.5, 0.5, 0.4, 0.9]}, {"kind": "shell", "cmd": "whoami"},
               {"kind": "original", "frame_id": "FRM-000000000000-t00000000"}, "not an object"]
        for req in bad:
            with self.subTest(req=req), self.assertRaises(RequestError):
                r.execute(req)
        with self.assertRaises(RequestError):
            r.execute_batch([{"kind": "frame", "at": 1}] * 11)
        logged = self.ws.store.one("SELECT COUNT(*) FROM reinspection_requests WHERE status='rejected'")[0]
        self.assertEqual(logged, len(bad))
        self.assertEqual(self.ws.store.stage(self.episode, "align")["status"], "pending")   # new evidence
        Pipeline(self.ws).process_episode(self.episode)
        self.assertIn(frame["id"], [f["id"] for f in self.manifest()["frames"]])
        # A later selection that lands on the same timestamp must not replace the reinspection evidence.
        Pipeline(self.ws).process_episode(self.episode)
        self.assertEqual(self.ws.store.one("SELECT origin FROM frames WHERE id=?", (frame["id"],))[0], "reinspection")

    def test_cache_clean_is_dry_run_by_default_and_invalidates(self):
        Pipeline(self.ws).process_episode(self.episode)
        previews = self.ws.episode_dir(self.episode, "previews")
        count = len(list(previews.iterdir()))
        dry = cache.clean(self.ws, "previews", None, apply=False)
        self.assertFalse(dry["applied"])
        self.assertEqual(len(list(previews.iterdir())), count)
        done = cache.clean(self.ws, "previews", None, apply=True)
        self.assertTrue(done["applied"] and done["bytes"] > 0)
        self.assertEqual(stat_sig(self.video)[0], sha256_file(self.video))
        result = Pipeline(self.ws).process_episode(self.episode)
        self.assertEqual(result.stages["extract"], "ran")
        self.assertEqual(len(list(previews.iterdir())), count)
        with self.assertRaises(ValueError):
            cache.clean(self.ws, "previews", ["SRC-unknown"], apply=True)


@needs_ffmpeg
class BatchTests(TempProject):
    def test_batch_limit_failure_isolation_and_resume(self):
        for n in (1, 2, 3):
            spec = lesson_spec()
            spec.background = f"0x{n * 40:02x}1010"                     # distinct content (identical files are duplicates)
            make_video(FFMPEG, self.media / f"EP.{n:02d} part.mp4", spec)
            write_srt(self.media / f"EP.{n:02d} part.srt", lesson_cues())
        ws = self.workspace(cfg=config(batch__max_videos_per_run=2))
        SourceManager(ws, tools_from(ws)).import_paths([self.media])
        ids = [r["id"] for r in ws.store.query("SELECT id FROM episodes ORDER BY queue_position")]
        self.assertEqual(len(ids), 3)
        failing = {"first": True}

        def fault(stage, point):
            if stage == "extract" and failing["first"]:
                failing["first"] = False
                raise RuntimeError("episode 1 breaks once")
        results = Pipeline(ws, fault=fault).run(None, command="preprocess --batch")
        self.assertEqual([r.status for r in results], ["failed", "complete"])          # limit 2, failure isolated
        self.assertEqual(ws.store.one("SELECT status FROM runs ORDER BY id DESC")[0], "partial")
        results = Pipeline(ws).run(None, command="resume")
        statuses = {r.episode_id: r.status for r in results}
        self.assertEqual(set(statuses.values()), {"complete"})
        done = Pipeline(ws).run(None)
        for r in done:
            self.assertEqual(set(r.stages.values()), {"reused"}, r.episode_id)
        self.assertEqual(len(done), 3)


if __name__ == "__main__":
    unittest.main()
