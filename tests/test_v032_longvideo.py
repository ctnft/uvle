"""V0.3.2 long-video chunks, coverage ledger and depth (deterministic; synthetic data)."""
from __future__ import annotations

import json
import tracemalloc
import unittest

from tests.support import needs_ffmpeg
from tests.test_learning import FakeLearner, _LessonCase
from uvle.collection import chunks as ch
from uvle.collection import depth, ledger
from uvle.learning.engine import LearningEngine

EP = "SRC-0123456789ab"


def plan(duration_s, cues=(), chunk_s=300, overlap_s=5, search_s=20):
    return ch.plan(EP, int(duration_s * 1000), cues, chunk_ms=chunk_s * 1000, overlap_ms=overlap_s * 1000,
                   search_ms=search_s * 1000)


class ChunkPlanTests(unittest.TestCase):
    def test_tiles_without_gaps_and_every_ms_owned_once(self):
        chunks = plan(4 * 3600 + 17)
        self.assertEqual(chunks[0].start_ms, 0)
        self.assertEqual(chunks[-1].end_ms, (4 * 3600 + 17) * 1000)
        for a, b in zip(chunks, chunks[1:]):
            self.assertEqual(a.end_ms, b.start_ms)
        for ms in range(0, (4 * 3600 + 17) * 1000 + 1, 7919):
            owners = [c for i, c in enumerate(chunks) if c.owns(ms, last=i == len(chunks) - 1)]
            self.assertEqual(len(owners), 1, ms)
        self.assertEqual(len(chunks), 48)

    def test_identity_is_stable_and_parameter_bound(self):
        a, b = plan(1800), plan(1800)
        self.assertEqual([c.id for c in a], [c.id for c in b])
        other = plan(1800, overlap_s=6)
        self.assertTrue(set(c.id for c in a).isdisjoint(c.id for c in other))   # overlap is part of identity
        self.assertTrue(all(c.id.startswith(f"CHK-{EP[4:]}-") for c in a))

    def test_local_and_absolute_timestamps(self):
        chunks = plan(1800)
        c = chunks[2]
        self.assertEqual(c.absolute(c.local(c.start_ms + 1234)), c.start_ms + 1234)
        self.assertEqual(c.local(c.start_ms), 0)

    def test_overlap_is_bounded(self):
        for c in plan(3 * 3600):
            self.assertLessEqual(c.start_ms - c.context_start_ms, 5000)
            self.assertLessEqual(c.context_end_ms - c.end_ms, 5000)

    def test_boundary_inside_a_cue_without_gap_records_crossing(self):
        chunks = plan(900, [(280_000, 330_000)])                 # no gap within 20 s of the nominal 300 s
        self.assertEqual(chunks[0].boundary_reason, "inside_cue")
        self.assertEqual(chunks[0].end_ms, 300_000)
        out = ch.assign(chunks, [{"id": "CUE-1", "start_ms": 280_000, "end_ms": 330_000}], key="start_ms")
        self.assertEqual(out[chunks[0].id]["owned"], ["CUE-1"])  # owned once, where it starts
        self.assertIn("CUE-1", out[chunks[0].id]["crossing"])
        self.assertIn("CUE-1", out[chunks[1].id]["context"])
        self.assertNotIn("CUE-1", out[chunks[1].id]["owned"])

    def test_boundary_outside_cues_stays_nominal(self):
        chunks = plan(900, [(100_000, 200_000), (310_000, 320_000)])
        self.assertEqual(chunks[0].boundary_reason, "nominal")
        self.assertEqual(chunks[0].end_ms, 300_000)

    def test_cue_gap_is_chosen_when_in_reach(self):
        cues = [(290_000, 301_000), (304_000, 320_000)]           # nominal 300 s is inside the first cue
        chunks = plan(900, cues)
        self.assertEqual(chunks[0].boundary_reason, "cue_gap")
        self.assertTrue(301_000 <= chunks[0].end_ms <= 304_000)

    def test_overlap_evidence_counted_once(self):
        chunks = plan(900)
        b = chunks[0].end_ms
        item = {"id": "FRM-x-t1", "ms": b + 1000}                  # owned by chunk 2, in chunk 1's context
        kept, dups = ch.dedupe_overlap({chunks[0].id: [item], chunks[1].id: [item]}, chunks)
        self.assertEqual([k["id"] for k in kept], ["FRM-x-t1"])
        self.assertEqual(kept[0]["chunk_id"], chunks[1].id)
        self.assertEqual([d["disposition"] for d in dups], ["overlap_duplicate"])

    def test_short_video_is_one_chunk(self):
        chunks = plan(180)
        self.assertEqual(len(chunks), 1)
        self.assertEqual(chunks[0].boundary_reason, "end_of_source")


@needs_ffmpeg
class LongVideoWorkspaceTests(_LessonCase):
    def fake_grid(self, frames, cols=16, rows=9, fps=2.0):
        analysis = self.ws.path("episodes", self.episode, "analysis")
        meta = json.loads((analysis / "analysis.json").read_text(encoding="utf-8"))
        meta.update({"columns": cols, "rows": rows, "fps": fps, "frames": frames})
        (analysis / "analysis.json").write_text(json.dumps(meta), encoding="utf-8")
        size = cols * rows * 3
        with (analysis / "grid.bin").open("wb") as fh:
            block = bytes(range(256)) * (size // 256 + 1)
            for i in range(frames):
                fh.write(block[i % 7:i % 7 + size])
        with self.ws.store.transaction():
            self.ws.store.conn.execute("UPDATE episodes SET duration_seconds=? WHERE id=?",
                                       (frames / fps, self.episode))

    def peak(self, frames):
        self.fake_grid(frames)
        chunks = ch.plan(self.episode, int(frames / 2.0 * 1000), [], chunk_ms=300_000, overlap_ms=5000, search_ms=0)
        ch.record_plan(self.ws.store, self.episode, "sha", chunks)
        tracemalloc.start()
        out = ch.summarise(self.ws, self.episode, chunks, max_window=200)
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        self.assertEqual(out["summarised"], len(chunks))
        self.assertLessEqual(out["peak_window_frames"], 200)
        return peak

    def test_summary_memory_does_not_grow_with_length(self):
        short = self.peak(2 * 3600 // 4)            # 30 min at 2 fps
        long = self.peak(2 * 3600 * 4)              # 4 h at 2 fps
        self.assertLess(long, short * 3 + 256 * 1024, (short, long))

    def test_interrupted_summary_resumes_at_first_incomplete_chunk(self):
        self.fake_grid(2 * 1800)
        chunks = ch.plan(self.episode, 1_800_000, [], chunk_ms=300_000, overlap_ms=5000, search_ms=0)
        ch.record_plan(self.ws.store, self.episode, "sha", chunks)
        seen = []

        def boom(chunk, _summary):
            seen.append(chunk.id)
            if len(seen) == 2:
                raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            ch.summarise(self.ws, self.episode, chunks, max_window=100, on_chunk=boom)
        out = ch.summarise(self.ws, self.episode, chunks, max_window=100)
        self.assertEqual(out["reused"], 2)
        self.assertEqual(out["summarised"], len(chunks) - 2)

    def test_record_plan_is_idempotent_and_keeps_old_plans(self):
        a = ch.for_episode(self.ws, self.episode, record=True)
        self.assertTrue(a)
        self.assertEqual(ch.record_plan(self.ws.store, self.episode, "sha", a), 0)
        b = ch.plan(self.episode, a[-1].end_ms, [], chunk_ms=5000, overlap_ms=1000, search_ms=0)
        ch.record_plan(self.ws.store, self.episode, "sha", b)
        self.assertEqual(len(ch.stored(self.ws.store, self.episode, a[0].plan_fp)), len(a))
        self.assertEqual(len(ch.stored(self.ws.store, self.episode, b[0].plan_fp)), len(b))


@needs_ffmpeg
class LedgerTests(_LessonCase):
    def test_ledger_is_append_only_and_targeted(self):
        self.verify()
        eng = LearningEngine(self.ws, self.episode, domain="test-domain")
        eng.run(self.runner(FakeLearner()), self.run_id)
        first = ledger.rebuild(self.ws, self.episode, report=eng.coverage_report())
        self.assertGreater(first["appended"], 0)
        again = ledger.rebuild(self.ws, self.episode, report=eng.coverage_report())
        self.assertEqual(again["appended"], 0)
        s = ledger.summary(self.ws.store, self.episode)
        self.assertEqual(s["critical"]["gaps"], 0)
        self.assertEqual(len(s["statements"]), 3)
        rows_before = self.ws.store.one("SELECT COUNT(*) FROM coverage_ledger")[0]
        report = eng.coverage_report()
        fid = sorted(report["entries"])[0]
        report["entries"][fid] = dict(report["entries"][fid]) | {"status": "not_inspected",
                                                                  "importance": "CRITICAL"}
        out = ledger.rebuild(self.ws, self.episode, report=report)
        self.assertEqual(out["appended"], 1)                     # only the touched subject
        self.assertEqual(self.ws.store.one("SELECT COUNT(*) FROM coverage_ledger")[0], rows_before + 1)
        self.assertEqual(ledger.summary(self.ws.store, self.episode)["critical"]["gaps"], 1)

    def test_critical_near_boundary_is_a_boundary_gap(self):
        manifest = json.loads(self.ws.path("episodes", self.episode, "manifest.json").read_text(encoding="utf-8"))
        frame = manifest["frames"][len(manifest["frames"]) // 2]
        duration = manifest["frames"][-1]["ms"] + 2000
        chunks = ch.plan(self.episode, duration, [], chunk_ms=max(1000, frame["ms"] - 200) or 1000,
                         overlap_ms=1000, search_ms=0)
        self.assertGreater(len(chunks), 1)
        report = {"entries": {frame["id"]: {"importance": "CRITICAL", "status": "not_inspected"}}}
        ledger.rebuild(self.ws, self.episode, report=report, chunk_plan=chunks)
        row = self.ws.store.one("SELECT disposition FROM coverage_ledger WHERE subject_id=? AND disposition IN "
                                "('boundary_gap', 'unresolved_gap')", (frame["id"],))
        self.assertEqual(row[0], "boundary_gap")

    def test_missing_ranges_are_unanalyzed_intervals(self):
        analysis = self.ws.path("episodes", self.episode, "analysis", "analysis.json")
        meta = json.loads(analysis.read_text(encoding="utf-8"))
        meta["frames"] = max(1, meta["frames"] // 2)
        analysis.write_text(json.dumps(meta), encoding="utf-8")
        ledger.rebuild(self.ws, self.episode)
        s = ledger.summary(self.ws.store, self.episode)
        self.assertGreater(s["technical_coverage_ms"]["unanalyzed"], 0)


class DepthTests(unittest.TestCase):
    def test_levels(self):
        self.assertTrue(depth.LEVELS[1].available)
        self.assertFalse(depth.LEVELS[2].available)
        self.assertFalse(depth.LEVELS[3].available)
        self.assertFalse(depth.ai_allowed(0))
        self.assertTrue(depth.ai_allowed(1))
        self.assertFalse(depth.ai_allowed(3))
        col = {"default_depth": 3}
        a = depth.assess(col, {"depth_override": None}, {"learning_complete": True, "prepared": True})
        self.assertTrue(a["unavailable"])
        self.assertEqual(a["achieved"], 1)
        self.assertEqual(a["practical_validation"], "not_validated")


if __name__ == "__main__":
    unittest.main()
