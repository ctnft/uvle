"""Assisted transcript review (ADR-037): deterministic findings, the user's cue decisions, revision binding,
the bulk-verification manifest and the static review sheets. No model call; synthetic media and subtitles only."""
from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

from tests.support import TempProject, needs_ffmpeg, write_srt
from tests.test_v04_library import srt, video
from uvle.collection import manifest as cm
from uvle.config.loader import LoadedConfig, merge
from uvle.library import importer, scan as sc, transcript_review as tr
from uvle.sources.manager import SourceManager
from uvle.orchestration.pipeline import tools_from
from uvle.transcript import assess as ta, revisions as rv

RULES = {"min_cue_ms": 300, "max_cue_ms": 10000, "max_chars_per_second": 25.0, "max_gap_seconds": 8.0,
         "max_leading_seconds": 15.0, "end_tolerance_seconds": 10.0, "repeat_ngram_words": 3,
         "glossary": ["Fibonacci", "retracement"]}


def cue(seq, a, b, text):
    return {"seq": seq, "start_ms": a, "end_ms": b, "text": text}


def codes(findings):
    return {(f["code"], f.get("seq")) for f in findings}


class RuleTests(unittest.TestCase):
    def test_structural_and_heuristic_findings(self):
        cues = [cue(1, 20000, 22000, "Selamat datang di kelas"),
                cue(2, 21500, 23000, "overlap here"),
                cue(3, 22800, 22900, "x"),                                 # very short (and overlap)
                cue(4, 40000, 41000, ""),                                   # empty, after a long gap
                cue(5, 39000, 39500, "out of order"),
                cue(6, 50000, 51000, "Ini teks yang sangat sangat panjang sekali untuk satu detik saja"),
                cue(7, 52000, 53000, "Ini teks yang sangat sangat panjang sekali untuk satu detik saja"),
                cue(8, 54000, 66000, "level 38 ,2 persen dan 1.234,5 lalu [inaudible]"),
                cue(9, 67000, 69000, "the trend line the trend line again"),
                cue(10, 70000, 72000, "Fibonaci retracment Retracement and Retracment"),
                cue(11, 73000, 75000, "Wolfee here")]
        f = ta.assess_cues(cues, 120.0, RULES)
        got = codes(f)
        for want in [("overlap", 2), ("very_short_cue", 3), ("empty_cue", 4), ("long_gap", 4), ("out_of_order", 5),
                     ("fast_reading_speed", 6), ("repeated_cue", 7), ("very_long_cue", 8), ("numeric_content", 8),
                     ("split_number", 8), ("ambiguous_number_separators", 8), ("uncertainty_marker", 8),
                     ("repeated_phrase", 9), ("possible_term_variant", 10), ("late_first_cue", 1),
                     ("transcript_ends_early", 11)]:
            self.assertIn(want, got)
        cats = {x["code"]: x["category"] for x in f}
        self.assertEqual(cats["empty_cue"], "structural")
        self.assertEqual(cats["fast_reading_speed"], "heuristic")
        self.assertTrue(any(x["code"] == "inconsistent_spelling" for x in f))
        self.assertEqual(f, ta.assess_cues(cues, 120.0, RULES))                # deterministic

    def test_clean_transcript_has_no_concerns_and_no_cues_is_an_error(self):
        clean = [cue(1, 500, 2500, "Halo semua."), cue(2, 3000, 5000, "Kita mulai.")]
        self.assertEqual([x for x in ta.assess_cues(clean, 6.0, RULES) if x["severity"] != "info"], [])
        self.assertEqual([x["code"] for x in ta.assess_cues([], 6.0, RULES)], ["no_timed_cues"])
        self.assertIn(("transcript_beyond_video", 2), codes(ta.assess_cues(clean, 1.0, RULES | {
            "end_tolerance_seconds": 0})))

    def test_rules_come_from_config_and_change_the_cache_key(self):
        cfg = LoadedConfig(merge({}), None)
        r = ta.rules(cfg)
        self.assertEqual(r["max_chars_per_second"], 25.0)
        self.assertNotEqual(ta.rules_sha(r), ta.rules_sha(r | {"glossary": ["Fibonacci"]}))

    def test_cue_specs(self):
        self.assertEqual(ta.parse_cue_spec("3, 5-7,5", 9), [3, 5, 6, 7])
        for bad in ("0", "4-2", "10", "a", "1-"):
            with self.assertRaises(ta.AssessmentError):
                ta.parse_cue_spec(bad, 9)


@needs_ffmpeg
class ReviewWorkflowTests(TempProject):
    def setUp(self):
        super().setUp()
        self.ws = self.workspace()
        self.lib = self.root / "Kursus Ünicode"
        self.subs = []
        for n in (1, 2, 3):
            video(self.lib / f"EP.{n:02d} - Pelajaran.mp4", n)
            cues = [(0.5, 2.0, "Satu."), (2.5, 4.0, "Level 38,2 persen."), (4.5, 6.0, "Tiga.")]
            if n == 2:
                cues[0] = (0.5, 2.0, "1 < 2 & 3 > 2 \"quoted\"")
            self.subs.append(srt(self.lib / f"EP.{n:02d} - Pelajaran.srt", cues))
        importer.import_scan(self.ws, sc.save(self.ws, sc.build(self.ws, self.lib))["scan_id"], collection="course",
                             confirmed=True)
        self.col = cm.get(self.ws.store, "course")
        self.eps = [e["episode_id"] for e in cm.entries(self.ws.store, self.col["id"])]

    def rev(self, i=0):
        return rv.current_revision(self.ws.store, self.eps[i])

    def states(self):
        return [self.rev(i).review_state for i in range(3)]

    def test_assessment_and_summary_change_no_state(self):
        a = ta.assess(self.ws.store, self.rev(), self.ws.config)
        self.assertEqual(a["summary"]["cues"], 3)
        self.assertEqual([f["seq"] for f in a["findings"] if f["code"] == "numeric_content"], [2])
        self.assertEqual(self.ws.store.one("SELECT COUNT(*) FROM transcript_assessments")[0], 1)
        rep = tr.collection_review(self.ws, "course")
        t = rep["totals"]
        self.assertEqual((t["episodes"], t["raw"], t["human_verified"], t["cues"]), (3, 3, 0, 9))
        self.assertEqual(len(rep["review_queue"]), 3)
        self.assertIn("not evidence of accuracy", rep["note"])
        self.assertEqual(self.states(), ["RAW"] * 3)
        self.assertEqual(self.ws.store.one("SELECT COUNT(*) FROM ai_calls")[0], 0)

    def test_cue_decisions_are_yours_and_never_verify(self):
        st = self.ws.store
        with self.assertRaises(ta.AssessmentError):
            ta.record_cue_review(st, self.eps[0], None, "2", "checked_ok", note="", confirmed=False)
        with self.assertRaises(ta.AssessmentError):
            ta.record_cue_review(st, self.eps[0], None, "2", "needs_correction", note="", confirmed=True)
        ta.record_cue_review(st, self.eps[0], None, "2", "needs_correction", note="audio says 38,6",
                             evidence="audio", confirmed=True, config=self.ws.config)
        a = ta.assess(st, self.rev(), self.ws.config)
        self.assertEqual(a["cue_review"]["status"], "correction_needed")
        self.assertTrue(any(f["category"] == "confirmed" for f in a["findings"]))
        with self.assertRaises(rv.RevisionError):                          # an open correction blocks verification
            rv.set_state(st, self.eps[0], 1, "HUMAN_VERIFIED", confirmed=True, note="x")
        ta.record_cue_review(st, self.eps[0], None, "1-3", "checked_ok", note="", confirmed=True)
        a = ta.assess(st, self.rev(), self.ws.config)
        self.assertEqual(a["cue_review"]["status"], "all_cues_reviewed_not_verified")
        self.assertEqual(self.rev().review_state, "RAW")                    # never automatic
        rv.set_state(st, self.eps[0], 1, "HUMAN_VERIFIED", confirmed=True, note="checked")
        self.assertEqual(self.rev().review_state, "HUMAN_VERIFIED")
        self.assertEqual(self.ws.store.one("SELECT COUNT(*) FROM transcript_cue_reviews WHERE actor<>'user'")[0], 0)

    def test_an_edited_transcript_starts_without_decisions(self):
        st = self.ws.store
        ta.record_cue_review(st, self.eps[0], None, "1-3", "checked_ok", note="", confirmed=True)
        write_srt(self.subs[0], [(0.5, 2.0, "Satu."), (2.5, 4.0, "Level 38,6 persen."), (4.5, 6.0, "Tiga.")])
        SourceManager(self.ws, tools_from(self.ws)).refresh_subtitles(self.eps[0])
        new = self.rev()
        self.assertEqual(new.revision, 2)
        a = ta.assess(st, new, self.ws.config)
        self.assertEqual((a["cue_review"]["reviewed"], a["cue_review"]["status"]), (0, "not_reviewed"))
        self.assertEqual(ta.earlier_reviews_not_carried(st, self.eps[0], new), 3)
        with self.assertRaises(ta.AssessmentError):                        # the old revision is closed for review
            ta.record_cue_review(st, self.eps[0], 1, "1", "checked_ok", note="", confirmed=True)

    def test_bulk_manifest_verifies_only_what_you_keep(self):
        out = tr.verify_manifest(self.ws, "course")
        self.assertEqual(out["revisions"], 3)
        self.assertEqual(self.states(), ["RAW"] * 3)                        # writing it verifies nothing
        path = out["manifest"]
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        self.assertIn("personally reviewed by you", data["scope"])
        data["revisions"] = [r for r in data["revisions"] if r["position"] != 2]   # you reviewed 1 and 3 only
        kept = self.root / "kept.json"
        kept.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaises(tr.ReviewError):
            tr.verify_from_manifest(self.ws, kept, confirmed=False, note="x")
        with self.assertRaises(tr.ReviewError):
            tr.verify_from_manifest(self.ws, kept, confirmed=True, note=" ")
        bad = json.loads(json.dumps(data))
        bad["revisions"][0]["sha256"] = "0" * 64
        (self.root / "bad.json").write_text(json.dumps(bad), encoding="utf-8")
        with self.assertRaises(tr.ReviewError):
            tr.verify_from_manifest(self.ws, self.root / "bad.json", confirmed=True, note="x")
        other = json.loads(json.dumps(data)) | {"workspace": "another-ws"}
        (self.root / "other.json").write_text(json.dumps(other), encoding="utf-8")
        with self.assertRaises(tr.ReviewError):
            tr.verify_from_manifest(self.ws, self.root / "other.json", confirmed=True, note="x")
        res = tr.verify_from_manifest(self.ws, kept, confirmed=True, note="checked against the videos")
        self.assertEqual(len(res["results"]), 2)
        self.assertEqual(self.states(), ["HUMAN_VERIFIED", "RAW", "HUMAN_VERIFIED"])
        note = self.ws.store.one("SELECT note FROM transcript_review_events WHERE to_state='HUMAN_VERIFIED' "
                                 "ORDER BY id DESC LIMIT 1")["note"]
        self.assertIn("manifest kept.json", note)

    def test_stale_manifest_entry_is_refused(self):
        path = tr.verify_manifest(self.ws, "course", entries=["1"])["manifest"]
        write_srt(self.subs[0], [(0.5, 2.0, "Satu!"), (2.5, 4.0, "Dua."), (4.5, 6.0, "Tiga.")])
        SourceManager(self.ws, tools_from(self.ws)).refresh_subtitles(self.eps[0])
        res = tr.verify_from_manifest(self.ws, path, confirmed=True, note="x")
        self.assertIn("refused", res["results"][0])                         # revision 1 was replaced
        self.assertEqual(self.rev().review_state, "RAW")

    def test_review_sheets_are_local_static_and_escaped(self):
        out = tr.write_sheets(self.ws, "course")
        self.assertEqual(out["sheets"], 3)
        folder = self.ws.path("reports", "transcript-review")
        pages = sorted(folder.glob("*.html"))
        self.assertEqual(len(pages), 4)
        for p in pages:
            text = p.read_text(encoding="utf-8")
            self.assertIn("Content-Security-Policy", text)
            self.assertIsNone(re.search(r"(?:src|href)=\"(?:https?:)?//", text))      # nothing remote
        ep2 = next(p for p in pages if self.eps[1] in p.name).read_text(encoding="utf-8")
        self.assertIn("1 &lt; 2 &amp; 3 &gt; 2 &quot;quoted&quot;", ep2)
        self.assertIn('src="file:///', ep2)
        self.assertIn("--yes", ep2)
        self.assertEqual(self.states(), ["RAW"] * 3)


if __name__ == "__main__":
    unittest.main()
