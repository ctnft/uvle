"""V0.3 transcript lifecycle: revisions, human verification, selective invalidation, visual evidence reuse."""

import json
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from tests.support import TempProject, lesson_cues, make_lesson, needs_ffmpeg, write_srt
from uvle.learning.legacy import assess_item
from uvle.orchestration.pipeline import Pipeline, tools_from
from uvle.orchestration.store import MIGRATIONS, SCHEMA_VERSION, ProjectStore, _split_sql
from uvle.sources.manager import SourceManager
from uvle.transcript import revisions as rv
from uvle.util.hashing import sha256_file


def edited_cues():
    cues = lesson_cues()
    cues[2] = (cues[2][0], cues[2][1], "Candle berubah jadi hijau sekali.")    # text-only fix; same timing
    return cues


@needs_ffmpeg
class RevisionLifecycleTests(TempProject):
    def setUp(self):
        super().setUp()
        self.ws = self.workspace()
        self.video = make_lesson(self.media, "EP.03 HUMAN_VERIFIED final.mp4")
        self.srt = self.video.with_suffix(".srt")
        self.sm = SourceManager(self.ws, tools_from(self.ws))
        self.episode = self.sm.import_paths([self.video]).outcomes[0].episode_id

    def edit(self, cues):
        time.sleep(0.01)
        write_srt(self.srt, cues)
        return sha256_file(self.srt)

    def manifest(self):
        return json.loads((self.ws.episode_dir(self.episode) / "manifest.json").read_text(encoding="utf-8"))

    def test_import_registers_raw_revision_with_snapshot_and_never_infers_verification(self):
        # The file name says HUMAN_VERIFIED and parsing succeeds: the state is still RAW.
        revs = rv.revisions(self.ws.store, self.episode)
        self.assertEqual([(r.revision, r.review_state, r.cue_count) for r in revs], [(1, "RAW", 4)])
        cues = rv.revision_cues(self.ws.store, revs[0].id)
        self.assertEqual(cues[0]["cue_id"], f"CUE-{self.episode[4:]}-{revs[0].short_id}-0001")
        Pipeline(self.ws).process_episode(self.episode)
        self.assertEqual({c["id"] for c in self.manifest()["cues"]}, {c["cue_id"] for c in cues})
        self.assertEqual(self.manifest()["transcript"]["review_state"], "RAW")

    def test_text_only_correction_new_revision_keeps_visual_evidence(self):
        Pipeline(self.ws).process_episode(self.episode)
        frames_before = {r["id"]: r["sha256"] for r in self.ws.store.query("SELECT id, sha256 FROM frames")}
        old_ids = [c["id"] for c in self.manifest()["cues"]]
        new_hash = self.edit(edited_cues())
        result = self.sm.refresh_subtitles(self.episode)
        self.assertEqual(result["new_revisions"], 1)
        revs = rv.revisions(self.ws.store, self.episode)
        self.assertEqual([r.review_state for r in revs], ["REVISED", "RAW"])
        res = Pipeline(self.ws).process_episode(self.episode)
        self.assertEqual(res.stages["analysis"], "reused")
        self.assertEqual(res.stages["selection"], "reused")          # guidance signature unchanged
        self.assertEqual(res.stages["extract"], "reused")
        self.assertEqual(res.stages["align"], "ran")
        frames_after = {r["id"]: r["sha256"] for r in self.ws.store.query("SELECT id, sha256 FROM frames")}
        self.assertEqual(frames_before, frames_after)
        m = self.manifest()
        self.assertEqual((m["transcript"]["revision"], m["transcript"]["revision_sha256"]), (2, new_hash))
        self.assertIn("sekali", m["cues"][2]["text"])
        for cid in old_ids:                                          # old provenance still resolvable
            found = rv.find_cue(self.ws.store, cid)
            self.assertEqual((found["revision"], found["review_state"]), (1, "REVISED"))
        self.assertEqual(sha256_file(self.srt), new_hash)            # UVLE never wrote the subtitle
        report = rv.compare(self.ws.store, revs[0], revs[1])
        self.assertEqual((report["text_changed"], report["timing_changed"]), (1, 0))
        self.assertTrue(any("sekali" in e["new"] for e in report["changes"][0]["token_edits"]))

    def test_guidance_change_reruns_selection_but_reuses_frames(self):
        Pipeline(self.ws).process_episode(self.episode)
        before = self.ws.store.one("SELECT COUNT(*) FROM frames")[0]
        cues = lesson_cues()
        cues[3] = (cues[3][0], cues[3][1], "Bagian baru dimulai di 2 tempat.")    # a digit now triggers frames
        self.edit(cues)
        self.sm.refresh_subtitles(self.episode)
        res = Pipeline(self.ws).process_episode(self.episode)
        self.assertEqual(res.stages["analysis"], "reused")
        self.assertEqual(res.stages["selection"], "ran")
        self.assertEqual(res.stats["extract"]["extracted"] + res.stats["extract"]["reused"],
                         res.stats["extract"]["frames"])
        self.assertGreater(res.stats["extract"]["reused"], 0)
        self.assertGreaterEqual(self.ws.store.one("SELECT COUNT(*) FROM frames")[0], before - 2)

    def test_verification_needs_explicit_confirmation_and_matching_file(self):
        store = self.ws.store
        with self.assertRaises(rv.RevisionError):
            rv.set_state(store, self.episode, 1, "HUMAN_VERIFIED", confirmed=False)
        rv.set_state(store, self.episode, 1, "HUMAN_REVIEW", confirmed=False, note="listening")
        self.edit(edited_cues())                                     # changed on disk but not yet refreshed
        with self.assertRaises(rv.RevisionError) as ctx:
            rv.set_state(store, self.episode, 1, "HUMAN_VERIFIED", confirmed=True)
        self.assertIn("refresh", str(ctx.exception))
        self.sm.refresh_subtitles(self.episode)
        with self.assertRaises(rv.RevisionError):                    # a replaced revision cannot be verified
            rv.set_state(store, self.episode, 1, "HUMAN_VERIFIED", confirmed=True)
        rev = rv.set_state(store, self.episode, 2, "HUMAN_VERIFIED", confirmed=True, note="checked against video")
        self.assertEqual(rev.review_state, "HUMAN_VERIFIED")
        events = rv.history(store, rev.id)
        self.assertEqual([(e["to_state"], e["actor"]) for e in events], [("RAW", "system"), ("HUMAN_VERIFIED", "user")])
        rv.set_state(store, self.episode, 2, "HUMAN_REVIEW", confirmed=False)       # withdraw
        self.assertEqual(rv.current_revision(store, self.episode).review_state, "HUMAN_REVIEW")

    def test_returning_to_old_content_reactivates_that_revision_unverified(self):
        original = self.srt.read_bytes()
        self.edit(edited_cues())
        self.sm.refresh_subtitles(self.episode)
        rv.set_state(self.ws.store, self.episode, 2, "HUMAN_VERIFIED", confirmed=True)
        time.sleep(0.01)
        self.srt.write_bytes(original)
        self.sm.refresh_subtitles(self.episode)
        current = rv.current_revision(self.ws.store, self.episode)
        self.assertEqual((current.revision, current.review_state), (1, "RAW"))
        self.assertEqual(rv.get_revision(self.ws.store, self.episode, 2).review_state, "REVISED")
        active = self.ws.store.query("SELECT COUNT(*) FROM source_files WHERE episode_id=? AND kind='subtitle' AND "
                                     "status='active'", (self.episode,))[0][0]
        self.assertEqual(active, 1)

    def test_new_revision_marks_only_transcript_dependent_work_stale(self):
        store = self.ws.store
        rev1 = rv.current_revision(store, self.episode)
        with store.transaction():
            for key, dep in (("visual:g01", 0), ("synthesis:s01", 1), ("comprehension", 1)):
                store.conn.execute("INSERT INTO learning_stages(episode_id, stage_key, pass_names, status, fingerprint, "
                                   "transcript_revision_id, depends_on_transcript, updated_at) VALUES (?,?,?,?,?,?,?,?)",
                                   (self.episode, key, "x", "complete", "fp", rev1.id if dep else None, dep, "t"))
            store.conn.execute("INSERT INTO knowledge_records(id, episode_id, kind, domain, claim_class, statement, "
                               "source_video_sha256, transcript_revision_id, stage_key, record_json, validation_status, "
                               "created_at, updated_at) VALUES ('KNW-a-1',?,'concept','general','explicit_narrated_claim',"
                               "'s','sha',?,'synthesis:s01','{}','supported','t','t')", (self.episode, rev1.id))
            store.conn.execute("INSERT INTO findings(id, episode_id, classification, statement, evidence_json, origin, "
                               "transcript_revision_id, created_at) VALUES ('FND-a-1',?,'unresolved_ambiguity','s','[]',"
                               "'ai:synthesis:s01',?,'t')", (self.episode, rev1.id))
        self.edit(edited_cues())
        self.sm.refresh_subtitles(self.episode)
        states = {r["stage_key"]: r["status"] for r in store.query("SELECT stage_key, status FROM learning_stages")}
        self.assertEqual(states, {"visual:g01": "complete", "synthesis:s01": "stale", "comprehension": "stale"})
        self.assertEqual(store.one("SELECT validation_status FROM knowledge_records")[0], "needs_revalidation")
        self.assertEqual(store.one("SELECT to_status FROM knowledge_status_history")[0], "needs_revalidation")
        self.assertEqual(store.one("SELECT status FROM findings")[0], "stale")


class MigrationTests(unittest.TestCase):
    def test_v2_database_gains_revisions_without_inferred_verification(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            path = Path(tmp) / "p.sqlite3"
            conn = sqlite3.connect(path)
            for v in (1, 2):
                for statement in _split_sql(MIGRATIONS[v]):
                    conn.execute(statement)
            conn.execute("INSERT INTO meta VALUES ('schema_version', '2')")
            conn.execute("INSERT INTO workspace VALUES (1, 'w', 't', '0')")
            conn.execute("INSERT INTO episodes(id, sha256, display_name, size_bytes, queue_position, imported_at) "
                         "VALUES ('SRC-aaaaaaaaaaaa', 'aa', 'x', 1, 1, 't')")
            for i, (sha, status) in enumerate((("111111", "superseded"), ("222222", "active")), 1):
                conn.execute("INSERT INTO source_files(id, episode_id, kind, path, sha256, size_bytes, short_id, "
                             "registered_at, status) VALUES (?, 'SRC-aaaaaaaaaaaa', 'subtitle', 'x.srt', ?, 1, ?, 't', ?)",
                             (i, sha, sha[:6], status))
            conn.execute("INSERT INTO subtitle_segments VALUES ('CUE-aaaaaaaaaaaa-222222-0001', 'SRC-aaaaaaaaaaaa', 2, 1,"
                         " '1', 0, 1000, 'halo', 'halo', 1, '[]')")
            conn.commit()
            conn.close()
            store = ProjectStore.open(path)
            try:
                self.assertEqual(store.schema_version(), SCHEMA_VERSION)   # v3 backfill, then later migrations
                revs = rv.revisions(store, "SRC-aaaaaaaaaaaa")
                self.assertEqual([(r.revision, r.review_state) for r in revs], [(1, "REVISED"), (2, "RAW")])
                self.assertEqual(rv.revision_cues(store, revs[1].id)[0]["text"], "halo")
            finally:
                store.close()


class LegacyFindingTests(unittest.TestCase):
    OLD = {"CUE-x-a-0002": {"cue_id": "CUE-x-a-0002", "seq": 2, "text": "Banyak pembaca mengira itu hanya kesalahn,"},
           "CUE-x-a-0010": {"cue_id": "CUE-x-a-0010", "seq": 10, "text": "Kita bahas versi lamma dulu."},
           "CUE-x-a-0042": {"cue_id": "CUE-x-a-0042", "seq": 42, "text": "Lalu tulis catatan nyasendri."},
           "CUE-x-a-0044": {"cue_id": "CUE-x-a-0044", "seq": 44, "text": "Sampai jumpa di bab 7."}}
    NEW = {2: {"seq": 2, "text": "Banyak pembaca mengira itu hanya kesalahan,"}, 10: {"seq": 10, "text": "Kita bahas versi lamma dulu."},
           42: {"seq": 42, "text": "Lalu tulis catatan nya sendiri."}, 44: {"seq": 44, "text": "Sampai jumpa di bab 7."}}

    def item(self, cue, statement, visible, quote=None):
        d = {"category": "contradiction", "statement": statement, "evidence_ids": [cue, "FRM-x-t00000001"],
             "visible_text": visible}
        if quote:
            d["quote"] = quote
        return assess_item(d, self.OLD, self.NEW)

    def test_outcomes(self):
        self.assertEqual(self.item("CUE-x-a-0002", "The subtitle reads 'kesalahn', caption 'kesalahan'.",
                                   "hanya kesalahan, padahal")["outcome"], "resolved_by_human_revision")
        self.assertEqual(self.item("CUE-x-a-0010", "The subtitle reads 'lamma'.", "Kita bahas versi lama dulu.")
                         ["outcome"], "still_present_in_source")
        self.assertEqual(self.item("CUE-x-a-0042", "speech-recognition errors", "selalu tulis catatannya sendiri.",
                                   quote="Lalu tulis catatan nyasendri.")["outcome"], "partially_resolved")
        self.assertEqual(self.item("CUE-x-a-0044", "The card shows BAB 6 while the narration says 7.",
                                   "BAB BERIKUTNYA | TOPIK A | BAB 6", quote="Sampai jumpa di bab 7.")
                         ["outcome"], "not_transcript_wording")


if __name__ == "__main__":
    unittest.main()
