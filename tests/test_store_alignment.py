import sqlite3
import tempfile
import unittest
from pathlib import Path

import tests  # noqa: F401
from uvle.alignment.timeline import align, build_segments, timeline
from uvle.core.models import ID_PATTERN
from uvle.orchestration.pipeline import cue_id, frame_id
from uvle.orchestration.store import SCHEMA_VERSION, ProjectStore, StoreError, _split_sql


class StoreTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.path = Path(self._tmp.name) / "project.sqlite3"
        self.store = ProjectStore.create(self.path, "t", "0.0")

    def tearDown(self):
        self.store.close()
        self._tmp.cleanup()

    def _episode(self, eid="SRC-aaaaaaaaaaaa"):
        cols = [r["name"] for r in self.store.query("PRAGMA table_info(episodes)") if r["notnull"] and r["dflt_value"]
                is None and r["pk"] == 0]
        values = {c: 0 for c in cols}
        values.update({k: v for k, v in {"display_name": "x", "sha256": "0" * 64, "status": "registered",
                                         "created_at": "now", "updated_at": "now"}.items() if k in cols})
        names = ["id", *values]
        with self.store.transaction():
            self.store.conn.execute(f"INSERT INTO episodes({','.join(names)}) VALUES ({','.join('?' * len(names))})",
                                    (eid, *values.values()))
        return eid

    def test_schema_is_versioned_and_reopen_is_idempotent(self):
        self.assertEqual(self.store.schema_version(), SCHEMA_VERSION)
        self.store.close()
        self.store = ProjectStore.open(self.path)
        self.assertEqual(self.store.schema_version(), SCHEMA_VERSION)
        with self.assertRaises(StoreError):
            ProjectStore.create(self.path, "t", "0.0")

    def test_newer_schema_is_refused(self):
        with self.store.transaction():
            self.store.conn.execute("UPDATE meta SET value='999' WHERE key='schema_version'")
        self.store.close()
        with self.assertRaises(StoreError):
            ProjectStore.open(self.path)
        self.store = ProjectStore(self.path)          # for tearDown

    def test_transaction_rolls_back_on_error_including_nested(self):
        eid = self._episode()
        with self.assertRaises(RuntimeError):
            with self.store.transaction():
                self.store.set_stage(eid, "probe", "complete", fingerprint="f1")
                with self.store.transaction():
                    self.store.issue("warning", "X", "inner")
                raise RuntimeError("boom")
        self.assertIsNone(self.store.stage(eid, "probe"))
        self.assertEqual(self.store.one("SELECT COUNT(*) FROM issues")[0], 0)

    def test_recover_interrupted_marks_running_work(self):
        eid = self._episode()
        self.store.set_stage(eid, "analysis", "running")
        run_id = self.store.start_run("preprocess", "fp", "0.0")
        self.store.close()                                  # simulated crash: nothing finished
        self.store = ProjectStore.open(self.path)
        self.assertEqual(self.store.stage(eid, "analysis")["status"], "interrupted")
        self.assertEqual(self.store.one("SELECT status FROM runs WHERE id=?", (run_id,))[0], "interrupted")

    def test_invalid_stage_status_rejected_and_invalidate(self):
        eid = self._episode()
        with self.assertRaises(StoreError):
            self.store.set_stage(eid, "probe", "bogus")
        self.store.set_stage(eid, "probe", "complete", fingerprint="abc")
        self.store.invalidate_stages(eid, ["probe"])
        row = self.store.stage(eid, "probe")
        self.assertEqual((row["status"], row["fingerprint"]), ("pending", None))

    def test_issue_messages_are_redacted(self):
        self.store.issue("error", "X", "failed with ANTHROPIC_API_KEY=sk-ant-api03-zzzzzzzzzzzz")
        self.assertNotIn("sk-ant", self.store.one("SELECT message FROM issues")[0])

    def test_foreign_keys_enforced(self):
        with self.assertRaises(sqlite3.IntegrityError):
            with self.store.transaction():
                self.store.conn.execute("INSERT INTO stages(episode_id, stage, status) VALUES ('SRC-nope', 'x', 'pending')")

    def test_split_sql_ignores_semicolons_in_comments(self):
        self.assertEqual(_split_sql("CREATE TABLE a(x); -- note; here\nCREATE TABLE b(y);"),
                         ["CREATE TABLE a(x)", "CREATE TABLE b(y)"])


class IdTests(unittest.TestCase):
    def test_ids_are_stable_and_valid(self):
        self.assertEqual(frame_id("d5c1f641a29e", 137500), "FRM-d5c1f641a29e-t00137500")
        self.assertEqual(cue_id("d5c1f641a29e", "a1b2c3", 7), "CUE-d5c1f641a29e-a1b2c3-0007")
        for value in (frame_id("d5c1f641a29e", 0), cue_id("d5c1f641a29e", "a1b2c3", 46),
                      "SEG-d5c1f641a29e-003", "ROI-d5c1f641a29e-t00145000-c7798e", "SCN-d5c1f641a29e-t00010000"):
            self.assertTrue(ID_PATTERN.fullmatch(value), value)
        for bad in ("FRM-", "FRM-../x", "FRM-a/b", "XYZ-abc", "FRM-abc-"):
            self.assertFalse(ID_PATTERN.fullmatch(bad), bad)


def cues(n, length=10_000):
    return [{"id": f"CUE-s-c-{i:04d}", "start_ms": i * length, "end_ms": (i + 1) * length - 500, "text": f"t{i}"}
            for i in range(n)]


class AlignmentTests(unittest.TestCase):
    def test_segments_respect_bounds_and_prefer_scene_cuts(self):
        segs = build_segments("s", 300_000, cues(30), [118_000], 60_000, 120_000)
        self.assertEqual(segs[0].start_ms, 0)
        self.assertEqual(segs[-1].end_ms, 300_000)
        for a, b in zip(segs, segs[1:]):
            self.assertEqual(a.end_ms, b.start_ms)
        for s in segs:
            self.assertLessEqual(s.end_ms - s.start_ms, 120_000)
        self.assertIn(118_000, [s.end_ms for s in segs])            # scene cut near the 2nd target
        self.assertEqual([s.id for s in segs][:2], ["SEG-s-001", "SEG-s-002"])

    def test_short_video_is_one_segment(self):
        self.assertEqual(len(build_segments("s", 40_000, cues(4), [], 60_000, 120_000)), 1)

    def test_frame_alignment_previous_current_next(self):
        cs = cues(3)
        segs = build_segments("s", 30_000, cs, [], 60_000, 120_000)
        frames = [{"id": "FRM-s-t00005000", "ms": 5_000}, {"id": "FRM-s-t00009700", "ms": 9_700},
                  {"id": "FRM-s-t00025000", "ms": 25_000}]
        result = {fa.frame_id: fa for fa in align(frames, cs, segs, 1)}
        first, gap, last = (result[f["id"]] for f in frames)
        self.assertEqual(first.during, ["CUE-s-c-0000"])
        self.assertIsNone(first.previous_frame)
        self.assertEqual(first.next_frame, "FRM-s-t00009700")
        self.assertEqual(gap.during, [])                              # 9.5-10 s is a gap between cues
        self.assertEqual((gap.previous_cue, gap.next_cue), ("CUE-s-c-0000", "CUE-s-c-0001"))
        self.assertEqual(last.context_before, ["CUE-s-c-0001"])
        self.assertEqual(last.segment_id, "SEG-s-001")

    def test_timeline_is_chronological(self):
        cs = cues(2)
        segs = build_segments("s", 20_000, cs, [], 60_000, 120_000)
        frames = [{"id": "FRM-s-t00000000", "ms": 0, "reasons": ["initial"]},
                  {"id": "FRM-s-t00012000", "ms": 12_000, "reasons": ["baseline"]}]
        align(frames, cs, segs, 1)
        events = timeline(cs, frames, [], [], segs)
        self.assertEqual([e["ms"] for e in events], sorted(e["ms"] for e in events))
        self.assertEqual(events[0]["type"], "segment_start")


if __name__ == "__main__":
    unittest.main()
