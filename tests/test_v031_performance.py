"""V0.3.1 deterministic optimizations: snapshot-scoped memoization must never change a result."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.support import config, needs_ffmpeg
from tests.test_learning import FakeLearner, _LessonCase
from uvle.learning import engine as engine_mod
from uvle.learning import metrics
from uvle.learning.engine import LearningBlocked, LearningEngine, place_frame
from uvle.orchestration.pipeline import tools_from
from uvle.orchestration.store import ProjectStore
from uvle.preprocess.media import extract_frame
from uvle.transcript import revisions as rv
from uvle.util.hashing import sha256_file


class SnapshotTokenTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.store = ProjectStore.create(Path(self._tmp.name) / "p.sqlite3", "t", "0")
        self.store.conn.execute("CREATE TABLE IF NOT EXISTS t(x)")

    def tearDown(self):
        self.store.close()
        self._tmp.cleanup()

    def test_writes_commits_and_rollbacks_all_change_the_token(self):
        t0 = self.store.snapshot_token()
        self.assertEqual(self.store.snapshot_token(), t0)                  # reading changes nothing
        with self.store.transaction():
            self.store.conn.execute("INSERT INTO t VALUES (1)")
        t1 = self.store.snapshot_token()
        self.assertNotEqual(t1, t0)
        with self.store.view():
            self.store.conn.execute("INSERT INTO t VALUES (2)")
        t2 = self.store.snapshot_token()                                   # total_changes alone would not tell
        self.assertNotEqual(t2, t1)
        with self.store.view():
            pass
        self.assertNotEqual(self.store.snapshot_token(), t2)               # any view end starts a new snapshot
        with self.assertRaises(RuntimeError), self.store.transaction():
            self.store.conn.execute("INSERT INTO t VALUES (3)")
            raise RuntimeError
        self.assertEqual(self.store.one("SELECT COUNT(*) FROM t")[0], 1)


@needs_ffmpeg
class MemoizedPlanningTests(_LessonCase):
    def setUp(self):
        super().setUp()
        self.verify()
        summary = LearningEngine(self.ws, self.episode, domain="test-domain").run(self.runner(FakeLearner()),
                                                                                 self.run_id)
        self.assertEqual(summary["status"], "complete", summary)

    def counting(self):
        calls = []
        orig = engine_mod.sha256_file

        def sha(path, *a, **k):
            calls.append(str(path))
            return orig(path, *a, **k)
        engine_mod.sha256_file = sha
        self.addCleanup(setattr, engine_mod, "sha256_file", orig)
        return calls

    def test_plan_hashes_each_stored_output_once(self):
        eng = LearningEngine(self.ws, self.episode, domain="test-domain")
        groups = [s for s in eng.plan() if s.kind == "visual" and s.status == "complete"]
        self.assertTrue(groups)
        calls = self.counting()
        eng = LearningEngine(self.ws, self.episode, domain="test-domain")
        stages = eng.plan()
        self.assertEqual(sorted(calls), sorted(set(calls)))                 # no output hashed twice
        self.assertEqual(len(calls), len(groups))
        self.assertTrue(all(s.status == "complete" for s in stages))

    def test_memoized_results_equal_fresh_results(self):
        def shape(stages):
            return [(s.key, s.kind, s.status, s.note, s.fingerprint, json.dumps(s.payload, sort_keys=True))
                    for s in stages]
        eng = LearningEngine(self.ws, self.episode, domain="test-domain")
        memoized = shape(eng.plan())
        eng._memo = lambda name, compute: compute()                         # memoization disabled
        self.assertEqual(shape(eng.plan()), memoized)
        self.assertEqual(eng.status()["stages"], LearningEngine(self.ws, self.episode,
                                                                domain="test-domain").status()["stages"])

    def test_a_write_or_a_tampered_output_is_seen_by_the_next_view_of_the_same_engine(self):
        eng = LearningEngine(self.ws, self.episode, domain="test-domain")
        self.assertTrue(eng.status()["learning_complete"])
        key = next(s.key for s in eng.plan() if s.kind == "visual")
        row = self.ws.store.one("SELECT result_path FROM learning_stages WHERE episode_id=? AND stage_key=?",
                                (self.episode, key))
        result = self.ws.resolve(row["result_path"])
        original = result.read_bytes()
        result.write_bytes(original + b" ")                                 # no database write at all
        state = {s["key"]: s for s in eng.status()["stages"]}
        self.assertEqual(state[key]["status"], "stale")
        self.assertIn("stored output changed", state[key]["note"])
        result.write_bytes(original)
        self.assertEqual({s["key"]: s["status"] for s in eng.status()["stages"]}[key], "complete")
        with self.ws.store.transaction():                                   # a write within the same engine
            self.ws.store.conn.execute("UPDATE learning_stages SET status='failed', detail_json='{}' WHERE "
                                       "episode_id=? AND stage_key=?", (self.episode, key))
        self.assertEqual(next(s for s in eng.visual_stages() if s.key == key).status, "failed")

    def test_returned_stages_are_copies(self):
        eng = LearningEngine(self.ws, self.episode, domain="test-domain")
        first = eng.visual_stages()
        first[0].status = "mutated-by-caller"
        first.append("junk")
        again = eng.visual_stages()
        self.assertNotEqual(again[0].status, "mutated-by-caller")
        self.assertNotIn("junk", again)
        entry = eng._frame_entry(again[0].payload["frame_ids"][0])
        entry["importance"] = "MUTATED"
        self.assertNotEqual(eng._frame_entry(again[0].payload["frame_ids"][0])["importance"], "MUTATED")


@needs_ffmpeg
class MultiSegmentPlanningTests(_LessonCase):
    """Several segments: the per-segment synthesis fingerprints share one visual derivation."""

    def setUp(self):
        super().setUp()
        self.verify()

    def test_hashes_do_not_grow_with_segments(self):
        LearningEngine(self.ws, self.episode, domain="test-domain").run(self.runner(FakeLearner()), self.run_id)
        eng = LearningEngine(self.ws, self.episode, domain="test-domain")
        n_groups = sum(1 for s in eng.plan() if s.kind == "visual" and s.status == "complete")
        segments = len(eng.manifest["segments"])
        calls = []
        orig = engine_mod.sha256_file
        engine_mod.sha256_file = lambda p, *a, **k: calls.append(p) or orig(p, *a, **k)
        try:
            LearningEngine(self.ws, self.episode, domain="test-domain").plan()
        finally:
            engine_mod.sha256_file = orig
        self.assertEqual(len(calls), n_groups, (segments, n_groups))


class PlaceFrameTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.dir = Path(self._tmp.name)
        self.src = self.dir / "evidence.png"
        self.src.write_bytes(b"synthetic evidence bytes")
        self.sha = sha256_file(self.src)
        (self.dir / "task").mkdir()
        self.target = self.dir / "task" / "f.png"

    def tearDown(self):
        self._tmp.cleanup()

    def test_copy_mode_makes_an_independent_file(self):
        self.assertEqual(place_frame(self.src, self.target, self.sha, "copy"), "copied")
        self.assertNotEqual(os.stat(self.src).st_ino, os.stat(self.target).st_ino)
        self.assertEqual(place_frame(self.src, self.target, self.sha, "copy"), "kept")

    def test_hardlink_mode_shares_the_file_and_counts_it_once(self):
        how = place_frame(self.src, self.target, self.sha, "hardlink")
        if how == "copied":
            self.skipTest("hard links unsupported on this filesystem (fallback used)")
        self.assertEqual(how, "linked")
        self.assertTrue(os.path.samefile(self.src, self.target))
        b = metrics.files_bytes([self.src, self.target])
        self.assertEqual((b["logical_bytes"], b["physical_bytes"]), (2 * self.src.stat().st_size,
                                                                     self.src.stat().st_size))
        self.assertEqual([p.name for p in self.target.parent.iterdir()], ["f.png"])     # no temp left behind

    def test_link_failure_falls_back_to_a_verified_copy(self):
        with mock.patch.object(engine_mod.os, "link", side_effect=OSError(18, "cross-device link")):
            self.assertEqual(place_frame(self.src, self.target, self.sha, "hardlink"), "copied")
        self.assertEqual(sha256_file(self.target), self.sha)

    def test_changed_evidence_is_refused_and_a_wrong_target_is_replaced(self):
        with self.assertRaises(LearningBlocked):
            place_frame(self.src, self.target, "0" * 64, "hardlink")
        self.assertFalse(self.target.exists())
        self.target.write_bytes(b"stale bytes from elsewhere")
        self.assertIn(place_frame(self.src, self.target, self.sha, "hardlink"), ("linked", "copied"))
        self.assertEqual(sha256_file(self.target), self.sha)

    def test_unsupported_filesystems_and_permission_errors_fall_back(self):
        for exc in (NotImplementedError("no links"), PermissionError(1, "denied"), OSError(1, "unsupported")):
            self.target.unlink(missing_ok=True)
            with mock.patch.object(engine_mod.os, "link", side_effect=exc):
                self.assertEqual(place_frame(self.src, self.target, self.sha, "hardlink"), "copied")
            self.assertFalse(os.path.samefile(self.src, self.target))

    def test_an_interrupted_placement_leaves_no_partial_target(self):
        stale = self.target.with_name(f".{self.target.name}.tmp-{os.getpid()}")
        stale.write_bytes(b"partial bytes of an interrupted placement")    # recovery: the temp is rebuilt
        self.assertIn(place_frame(self.src, self.target, self.sha, "hardlink"), ("linked", "copied"))
        self.assertEqual(sha256_file(self.target), self.sha)
        self.assertFalse(stale.exists())
        self.target.unlink()
        with mock.patch.object(engine_mod.shutil, "copyfile", side_effect=OSError(28, "no space left")), \
                mock.patch.object(engine_mod.os, "link", side_effect=OSError(18, "cross-device")):
            with self.assertRaises(OSError):
                place_frame(self.src, self.target, self.sha, "hardlink")
        self.assertEqual([p.name for p in self.target.parent.iterdir()], [])   # no temp, no partial target
        self.assertEqual(sha256_file(self.src), self.sha)                      # evidence untouched

    def test_post_execution_check_detects_but_does_not_prevent(self):
        place_frame(self.src, self.target, self.sha, "hardlink")
        self.assertEqual(engine_mod.package_changes([(self.src, self.target, self.sha)]), [])
        with open(self.target, "r+b") as handle:                               # an in-place writer
            handle.write(b"X")
        changed = engine_mod.package_changes([(self.src, self.target, self.sha)])
        self.assertIn("package file f.png changed", changed)
        if os.path.samefile(self.src, self.target):
            self.assertIn("evidence file evidence.png changed", changed)       # shared bytes: evidence changed too


class _InPlaceWriter(FakeLearner):
    def visual(self, pkg, cwd):
        with open(cwd / pkg["frames"][0]["file"], "r+b") as handle:
            handle.write(b"\x00")
        return super().visual(pkg, cwd)


@needs_ffmpeg
class PostExecutionIntegrityTests(_LessonCase):
    def setUp(self):
        super().setUp()
        self.verify()

    def run_with(self, mode):
        self.ws.config.values["ai"]["task_frames"] = mode
        eng = LearningEngine(self.ws, self.episode, domain="test-domain")
        summary = eng.run(self.runner(_InPlaceWriter()), self.run_id, only="visual")
        return eng, summary

    def test_copy_mode_keeps_the_evidence_and_fails_the_task(self):
        eng, summary = self.run_with("copy")
        self.assertNotEqual(summary["status"], "complete")
        rows = self.ws.store.query("SELECT status, detail_json FROM learning_stages WHERE stage_key LIKE 'visual:%'")
        self.assertTrue(rows and all(r["status"] == "failed" for r in rows))
        self.assertIn("evidence integrity failure", json.loads(rows[0]["detail_json"])["error"])
        for fid, f in eng.frames.items():                                    # authoritative evidence intact
            self.assertEqual(sha256_file(self.ws.resolve(f["path"])), f["sha256"], fid)

    def test_hardlink_mode_detects_the_shared_change_and_refuses_the_next_package(self):
        eng, summary = self.run_with("hardlink")
        if not eng.placements["linked"]:
            self.skipTest("hard links unsupported here")
        self.assertNotEqual(summary["status"], "complete")
        task = next(p for p in self.ws.path("ai", "tasks").iterdir() if "visual" in p.name)
        integrity = json.loads((task / "integrity.json").read_text(encoding="utf-8"))
        self.assertTrue(any(c.startswith("evidence file") for c in integrity["changed"]))
        fake = FakeLearner()
        again = LearningEngine(self.ws, self.episode, domain="test-domain")
        try:                                                                 # changed evidence is never packaged
            result = again.run(self.runner(fake), self.ws.store.start_run("learn", "fp", "0"), only="visual")
        except LearningBlocked as exc:
            result = {"status": "blocked", "messages": [str(exc)]}
        self.assertNotEqual(result["status"], "complete")
        self.assertIn("no longer matches its recorded SHA-256", json.dumps(result))
        self.assertEqual(fake.calls, [])


@needs_ffmpeg
class HardlinkedPackageTests(_LessonCase):
    def setUp(self):
        super().setUp()
        self.verify()

    def test_hardlinked_run_matches_a_copied_run_and_reextraction_never_reaches_the_package(self):
        self.ws.config.values["ai"]["task_frames"] = "hardlink"
        eng = LearningEngine(self.ws, self.episode, domain="test-domain")
        summary = eng.run(self.runner(FakeLearner()), self.run_id)
        self.assertEqual(summary["status"], "complete", summary)
        if not eng.placements["linked"]:
            self.skipTest("hard links unsupported here")
        self.assertEqual(eng.placements["copied"], 0)
        store = metrics.storage(self.ws, self.episode)
        self.assertLess(store["combined"]["physical_bytes"], store["combined"]["logical_bytes"])
        task = next(p for p in self.ws.path("ai", "tasks").iterdir() if "visual" in p.name)
        packaged = sorted((task / "frames").iterdir())[0]
        fid = packaged.stem
        frame = eng.frames[fid]
        evidence = self.ws.resolve(frame["path"])
        self.assertTrue(os.path.samefile(evidence, packaged))
        before = packaged.read_bytes()
        # Re-extracting writes a new file over the evidence path: the package keeps the bytes it was made from.
        extract_frame(tools_from(self.ws), self.video, frame["ms"] / 1000 + 3.0, evidence,
                      self.ws.resolve(frame["preview_path"]), 160)
        self.assertEqual(packaged.read_bytes(), before)
        self.assertFalse(os.path.samefile(evidence, packaged))
        self.assertFalse([p for p in evidence.parent.iterdir() if ".tmp-" in p.name])

    def test_default_configuration_copies(self):
        self.assertEqual(config().get("ai", "task_frames"), "copy")


def _shape(eng):
    return [(s.key, s.kind, s.status, s.note, s.fingerprint, json.dumps(s.payload, sort_keys=True))
            for s in eng.plan()]


@needs_ffmpeg
class CacheInvalidationTests(_LessonCase):
    """One long-lived engine must always agree with a freshly built one (V0.3.1 final verification)."""

    def setUp(self):
        super().setUp()
        self.verify()
        summary = LearningEngine(self.ws, self.episode, domain="test-domain").run(self.runner(FakeLearner()),
                                                                                 self.run_id)
        self.assertEqual(summary["status"], "complete", summary)
        self.eng = LearningEngine(self.ws, self.episode, domain="test-domain")
        self.assertEqual(_shape(self.eng), _shape(self.fresh()))

    def fresh(self):
        return LearningEngine(self.ws, self.episode, domain="test-domain")

    def agree(self):
        self.assertEqual(_shape(self.eng), _shape(self.fresh()))
        self.assertEqual(self.eng.accepted_observations(), self.fresh().accepted_observations())

    def visual_result(self):
        key = next(s.key for s in self.eng.visual_stages())
        row = self.ws.store.one("SELECT result_path FROM learning_stages WHERE episode_id=? AND stage_key=?",
                                (self.episode, key))
        return key, self.ws.resolve(row["result_path"])

    def test_database_write(self):
        key, _ = self.visual_result()
        with self.ws.store.transaction():
            self.ws.store.conn.execute("UPDATE learning_stages SET status='failed', detail_json='{}' WHERE "
                                       "episode_id=? AND stage_key=?", (self.episode, key))
        self.agree()

    def test_external_artifacts_outside_a_read_only_scope(self):
        key, result = self.visual_result()
        self.assertEqual({s.key: s.status for s in self.eng.visual_stages()}[key], "complete")   # memoized
        token = self.eng._token()
        original = result.read_bytes()
        result.write_bytes(original + b" ")                                  # no database write
        self.assertEqual(self.eng._token(), token)                           # the database cannot tell
        self.assertEqual({s.key: s.status for s in self.eng.visual_stages()}[key], "stale")
        self.agree()
        result.write_bytes(original)
        self.assertEqual({s.key: s.status for s in self.eng.visual_stages()}[key], "complete")
        validation = result.parent / "validation.json"
        observed = self.eng.accepted_observations()
        self.assertTrue(observed)
        data = json.loads(validation.read_text(encoding="utf-8"))
        data["accepted"] = []
        validation.write_text(json.dumps(data) + "\n", encoding="utf-8")
        self.assertNotEqual(self.eng.accepted_observations(), observed)
        self.agree()

    def test_configuration_change(self):
        self.ws.config.values["learning"]["min_observation_chars"] += 7       # changes every visual fingerprint
        self.agree()
        self.assertTrue(all(s.status == "stale" for s in self.eng.plan() if s.kind == "visual"))
        self.ws.config.values["learning"]["min_observation_chars"] -= 7
        self.agree()
        self.assertTrue(all(s.status == "complete" for s in self.eng.plan()))

    def test_transcript_revision_change(self):
        rev = rv.current_revision(self.ws.store, self.episode)
        with self.ws.store.transaction():                                    # a revision is no longer verified
            self.ws.store.conn.execute("UPDATE transcript_revisions SET review_state='HUMAN_REVIEW' WHERE id=?", (rev.id,))
        self.eng.reload()
        self.agree()
        self.assertTrue(all(s.status == "blocked" for s in self.eng.plan() if s.kind == "synthesis"))

    def test_evidence_manifest_change(self):
        path = self.ws.episode_dir(self.episode) / "manifest.json"
        token = self.eng._token()
        manifest = json.loads(path.read_text(encoding="utf-8"))
        key = next(s for s in self.eng.visual_stages())
        dropped = key.payload["frame_ids"][0]
        manifest["frames"] = [f for f in manifest["frames"] if f["id"] != dropped]
        for seg in manifest["segments"]:
            seg["frame_ids"] = [f for f in seg["frame_ids"] if f != dropped]
        path.write_text(json.dumps(manifest), encoding="utf-8")
        self.assertNotEqual(self.eng._token(), token)                        # memoized values are dropped
        self.eng.reload()
        self.agree()
        self.assertEqual({s.key: s.status for s in self.eng.plan()}[key.key], "stale")

    def test_plan_revision_change(self):
        before = [s.key for s in self.eng.visual_stages()]
        self.ws.config.values["learning"]["visual_group_max_frames"] = 2
        with self.ws.store.transaction():
            plan = self.eng.active_plan()                                    # records plan revision 2
        self.assertEqual(plan["revision"], 2)
        after = [s.key for s in self.eng.visual_stages()]
        self.assertNotEqual(after, before)
        self.assertTrue(all(k.startswith("visual:r2g") for k in after if "x" not in k.split(":")[1][:1]))
        self.agree()

    def test_workspace_reopening(self):
        expected = _shape(self.eng)
        self.ws = self.reopen(self.ws, self.cfg)
        self.assertEqual(_shape(LearningEngine(self.ws, self.episode, domain="test-domain")), expected)

    def test_interrupted_execution(self):
        rv.set_state(self.ws.store, self.episode, rv.current_revision(self.ws.store, self.episode).revision,
                     "HUMAN_VERIFIED", confirmed=True)
        self.ws.config.values["learning"]["min_observation_chars"] += 1      # everything visual reruns

        class Interrupt(FakeLearner):
            def __call__(self, args, **kw):
                if args[1:3] != ["auth", "status"]:           # the first model call is cut off
                    raise KeyboardInterrupt
                return super().__call__(args, **kw)
        with self.assertRaises(KeyboardInterrupt):
            self.eng.run(self.runner(Interrupt()), self.ws.store.start_run("learn", "fp", "0"))
        self.agree()
        self.assertNotIn("complete", {s.status for s in self.eng.plan() if s.kind == "visual"})

    def test_a_failed_computation_is_not_memoized(self):
        calls = []

        def boom():
            calls.append(1)
            with self.ws.store.transaction():
                self.ws.store.conn.execute("UPDATE runs SET status=status")
                raise RuntimeError("interrupted")
        for _ in range(2):
            with self.assertRaises(RuntimeError):
                self.eng._memo("probe", boom)
        self.assertEqual(len(calls), 2)
        self.assertNotIn("probe", self.eng._memo_values)


if __name__ == "__main__":
    unittest.main()
