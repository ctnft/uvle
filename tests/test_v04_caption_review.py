"""Read-only change detection and caption-grounded transcript review (ADR-038). Synthetic media, a scripted OCR engine
and a simulated speech recogniser; no network and no model call."""
from __future__ import annotations

import json
import os
import re
import sys
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

from tests.support import FFMPEG, Box, TempProject, Text, VideoSpec, config, make_video, needs_ffmpeg, needs_font, write_srt
from uvle.collection import manifest as cm
from uvle.library import caption_review as cr, importer, reconcile, scan as sc, transcript_review as tr
from uvle.orchestration.pipeline import tools_from
from uvle.transcript import asr, caption_compare as cc, captions as cap, changes, review_sheet as rs, revisions as rv
from uvle.transcript.textnorm import canonical_number, tokenize
from uvle.util.hashing import sha256_file


def norm(text):
    return [t.norm for t in tokenize(text)]


def cue(seq, start, end, text):
    return {"seq": seq, "start_ms": start, "end_ms": end, "text": text}


def reading(t, *texts):
    return {"t": t, "frame_id": f"FRM-{t}", "origin": "retained", "image": "x.png", "crop": [0, 0, 9, 9],
            "texts": list(texts) if len(texts) > 1 else [texts[0], texts[0]]}


class NormalisationTests(unittest.TestCase):
    def test_equivalent_formats(self):
        for a, b in (("88.6%", "88,6 persen"), ("minus 20", "-20"), ("38,2 sampai 61,8%", "38,2-61,8 persen"),
                     ("dua puluh lima", "25"), ("tiga puluh delapan koma dua", "38,2"), ("kalo tau", "Kalau TAHU"),
                     ("seratus dua puluh", "120"), ("A & B", "A dan B"), ("ｋｏｒｅｋｓｉ", "koreksi")):
            self.assertEqual(norm(a), norm(b), (a, b))

    def test_meaningful_differences_survive(self):
        for a, b in (("88,6%", "8,86%"), ("-20", "20"), ("20%", "20"), ("10-20", "10 20"), ("tidak naik", "naik"),
                     ("di atas", "di bawah"), ("0,618", "0,168"), ("61,8", "618")):
            self.assertNotEqual(norm(a), norm(b), (a, b))

    def test_written_and_spoken_amounts(self):
        norm = lambda t: [x.norm for x in tokenize(t)]  # noqa: E731
        for a, b in (("3 juta 700 ribu", "3.700.000"), ("3 juta 700 ribu rupiah", "Rp3.700.000"),
                     ("Rp 100", "100 rupiah"), ("$100", "100 dolar"), ("Rp100-Rp200", "100 rupiah sampai 200 rupiah"), ("73,7 juta", "73 juta 700 ribu"), ("50 juta", "lima puluh juta"),
                     ("plus 2R minus 6R", "plus dua R, minus enam R"), ("di atas +100", "di atas plus seratus"),
                     ("50%nya", "lima puluh persennya"), ("dorongan ke 4", "dorongan keempat"),
                     ("satu persatu", "satu per satu"), ("pola segi tiga", "pola segitiga"),
                     ("kedua-nya", "keduanya"), ("3 drives", "Three Drives")):
            self.assertEqual(norm(a), norm(b), (a, b))
        for a, b in (("3 juta 700 rupiah", "3 juta 700 ribu rupiah"), ("100 rp", "seratus ribu rupiah"),
                     ("2R", "3R"), ("ke 4", "kelima"), ("+100", "-100"), ("EMA 2021", "EMA 21"), ("1,3", "satu banding tiga"),
                     ("3,7 juta", "37 juta"), ("3 juta 700 ribu", "Rp3.700.000"), ("Rp100", "$100"),
                     ("Rp100", "100")):
            self.assertNotEqual(norm(a), norm(b), (a, b))
        text = "Dorongan keempat, 3 juta 700 ribu."
        self.assertTrue(all(text[x.start:x.end] == x.raw for x in tokenize(text)))

    def test_punctuation_is_never_removed_from_a_number(self):
        for a, b in (("127,2", "1272"), ("127.2%", "1272%"), ("0,618", "0618"), ("0618", "618"), ("0,5", "05"),
                     ("1:2", "12"), ("1/2", "1 2"), ("1/2", "12"), ("1.618", "1618"), ("1.618", "1,618"),
                     ("61,8", "6,18"), ("38,2-61,8", "38,2 61,8"), ("10-20", "10 -20"), ("- 20", "20"),
                     ("141,4", "1414"), ("127, 2", "127,2"), ("5 lot", "0,5 lot")):
            self.assertNotEqual(norm(a), norm(b), (a, b))
        for a, b in (("127,2", "127.2"), ("0,50", "0.5"), ("1.250.000", "1,250,000"), ("1.250,50", "1,250.50"),
                     ("\u221220", "-20"), ("seratus dua puluh tujuh koma dua persen", "127,2%")):
            self.assertEqual(norm(a), norm(b), (a, b))

    def test_ambiguous_separator_is_never_resolved(self):
        self.assertEqual(canonical_number("0618"), ("ambiguous_number", "0618"))
        self.assertEqual(canonical_number("1.250"), ("ambiguous_number", "1.250"))
        self.assertNotEqual(norm("1.250"), norm("1250"))
        self.assertEqual(canonical_number("1.250,50"), ("number", "1250.5"))


class CompareTests(unittest.TestCase):
    def one(self, text, *captions, asr_text=None, **kw):
        pad = [cue(1, 0, 2000, "kata pembuka yang sama persis di sini"), cue(2, 2000, 5000, text)]
        reads = [reading(1000, "Kata pembuka yang sama persis di sini.")] + [reading(3000 + 300 * i, c)
                                                                             for i, c in enumerate(captions)]
        a = [{"start_ms": 0, "end_ms": 1900, "text": "kata pembuka yang sama persis di sini"},
             {"start_ms": 2000, "end_ms": 5000, "text": asr_text}] if asr_text else None
        return cc.compare(pad, reads, a, **kw)["cues"][1]

    def test_outcomes(self):
        for text, caption, want in (
                ("Harga naik ke tanda C.", "Harga naik ke tanda C.", "exact_match"),
                ("harga naik 88.6% dari X", "Harga naik 88,6 persen dari X.", "normalized_match"),
                ("porsi mu sendiri selalu diatur", "Porsimu sendiri selalu diatur.", "normalized_match"),
                ("pola ini lebih langkah di pasar", "Pola ini lebih langka di pasar.", "possible_typo"),
                ("harga naik 88,6% dari X", "Harga naik 8,86 persen dari X.", "numerical_conflict"),
                ("harga naik 20% dari X", "Harga naik -20% dari X.", "numerical_conflict"),
                ("setelah itu harga naik dari X", "Setelah itu harga turun dari X.", "semantic_conflict"),
                ("harga menembus titik X di zona itu", "Harga tidak menembus titik X di zona itu.", "semantic_conflict")):
            self.assertEqual(self.one(text, caption)["outcome"], want, text)

    def test_terminology_comes_from_the_captions_or_the_glossary(self):
        r = self.one("ini pola cipher yang umum", "Ini pola Cypher yang umum.")
        self.assertEqual(r["outcome"], "terminology_difference")
        self.assertEqual(r["proposal"]["suggested_text"], "ini pola Cypher yang umum")
        r = self.one("ini pola cipher yang umum", "ini pola cypher yang umum", glossary=["cypher"])
        self.assertEqual(r["outcome"], "terminology_difference")

    def test_split_caption_readings_of_a_number_stay_open(self):
        """The dropped decimal comma must not hide behind the reading that agrees with the transcript."""
        text, good, bad = "suhu uji 63,4 lalu 79,9 di wadah biru", "Suhu uji 63,4 lalu 79,9 di wadah biru.", \
            "Suhu uji 634 lalu 79,9 di wadah biru."
        for captions in ((bad, good), (good, bad), (good, good, bad), (bad, bad, good)):   # whichever reading is chosen
            r = self.one(text, *captions, asr_text=text)                # a second Whisper run does not settle it
            self.assertEqual(r["outcome"], "numerical_uncertain", captions)
            d = next(d for d in r["differences"] if d["kind"] == "numerical_uncertain")
            self.assertEqual((d["issue"], d["transcript"], d["caption"]), ("separator", "63,4", "634"))
            self.assertGreater(d["agreeing_readings"], 0)
            self.assertIsNone(r["proposal"])
            self.assertTrue(r["caption_number_readings"])
        self.assertEqual(self.one(text, bad)["outcome"], "numerical_conflict")
        self.assertEqual(self.one(text, good, good)["outcome"], "normalized_match")

    def test_numerical_differences_are_named_and_never_proposed(self):
        for text, caption, issue in (("naik 61,8% dari X", "Naik 618% dari X.", "separator"),
                                     ("naik 61,8% dari X", "Naik 6,18% dari X.", "separator"),
                                     ("naik 0,618 dari X", "Naik 0618 dari X.", "separator"),
                                     ("modal 2.500 saja di sini", "Modal 2,500 saja di sini.", "separator"),
                                     ("naik 78,6% dari X", "Naik 78,8% dari X.", "value"),
                                     ("naik 20% dari X", "Naik 20 dari X.", "unit"),
                                     ("modal Rp100 saja di sini", "Modal $100 saja di sini.", "unit"),
                                     ("modal Rp100 saja di sini", "Modal 100 saja di sini.", "unit"),
                                     ("turun ke -20 dari X", "Turun ke 20 dari X.", "sign"),
                                     ("antara 38,2-61,8 dari X", "Antara 38,2 61,8 dari X.", "range"),
                                     ("lihat di M15 dulu ya", "Lihat di M5 dulu ya.", "label")):
            r = self.one(text, caption)
            self.assertEqual((r["outcome"], [d["issue"] for d in r["differences"]]), ("numerical_conflict", [issue]), text)
            self.assertIsNone(r["proposal"], text)
        r = self.one("ini pola cipher yang umum 63,4 dari X", "Ini pola Cypher yang umum 634 dari X.")
        self.assertEqual(r["proposal"]["suggested_text"], "ini pola Cypher yang umum 63,4 dari X")   # the word only
        self.assertEqual(r["proposal"]["still_unresolved"], 1)
        self.assertEqual(self.one("lihat TP1 dan OB dulu ya", "Lihat TPI dan 0B dulu ya.")["outcome"], "normalized_match")
        self.assertEqual(self.one("lihat TP1 dulu di sini ya", "Lihat TP2 dulu di sini ya.")["outcome"], "numerical_conflict")

    def test_a_number_heard_but_not_captioned_is_not_a_match(self):
        r = self.one("harga naik 88 dari garis X di sini", "Harga naik dari garis X di sini.",
                     asr_text="harga naik 88 dari garis X di sini")
        self.assertEqual((r["outcome"], r["differences"][0]["issue"]), ("numerical_uncertain", "missing"))

    def test_audio_votes_and_never_overrides_silently(self):
        agree = self.one("Core bentuknya ada di sini", "Ciri bentuknya ada di sini.",
                         asr_text="ciri bentuknya ada di tanda C")
        self.assertEqual(agree["proposal"]["certainty"], "caption_and_audio")
        against = self.one("setelah itu harga naik dari X", "Setelah itu harga turun dari X.",
                           asr_text="setelah itu harga naik dari X")
        self.assertEqual((against["outcome"], against["proposal"]["certainty"]), ("semantic_conflict", "evidence_conflict"))
        self.assertNotIn("evidence_conflict", cr.PROPOSABLE)

    def test_missing_unreadable_and_late_captions(self):
        cues = [cue(1, 0, 2000, "satu kalimat pembuka"), cue(2, 8000, 10000, "kalimat tanpa caption"),
                cue(3, 20000, 22000, "kalimat saat transisi"), cue(4, 40000, 42000, "kalimat yang terlambat muncul")]
        reads = [reading(1000, "Satu kalimat pembuka."), reading(5500, "Hal lain sama sekali."),
                 reading(21000, "Xq zzr 9", "Kalimat transisi"), reading(30000, "Penutup lain."), reading(41000, "Hal berbeda."),
                 reading(48000, "Kalimat yang terlambat muncul.")]
        got = [c["outcome"] for c in cc.compare(cues, reads, None)["cues"]]
        self.assertEqual(got, ["normalized_match", "caption_unavailable", "caption_unreadable", "timing_mismatch"])
        for c in cc.compare(cues, reads, None)["cues"][1:]:
            self.assertIsNone(c["proposal"])                                # missing text is never invented

    def test_words_are_aligned_across_cue_and_caption_boundaries(self):
        cues = [cue(1, 0, 3000, "harga turun dalam,"), cue(2, 3000, 6000, "tapi tetap bertahan di atas X."),
                cue(3, 6000, 11000, "turun dari atas minus 20, tanda tenaga naik berkurang")]
        reads = [reading(1000, "Harga turun dalam, tapi tetap bertahan di atas X."),
                 reading(4000, "Harga turun dalam, tapi tetap bertahan di atas X."),
                 reading(7000, "Turun dari atas -20,"), reading(9500, "tanda tenaga naik berkurang.")]
        out = cc.compare(cues, reads, None)
        self.assertTrue(all(c["outcome"] in cr.MATCHES for c in out["cues"]), out["cues"])

    def test_summary_captions_do_not_produce_conflicts(self):
        cues = [cue(1, 0, 4000, "Harga di atas awan berarti trenaik menurut banyak orang"),
                cue(2, 4000, 8000, "harga di bawah awan itu berarti pasar sedang turun")]
        reads = [reading(1000, "Di atas awan: tren naik. Di bawah: turun."), reading(6000, "Di atas awan: tren naik. Di bawah: turun.")]
        out = cc.compare(cues, reads, None)
        self.assertEqual(out["caption_style"], "summary")
        self.assertFalse([c for c in out["cues"] if c["outcome"] in cc.MATERIAL])

    def test_growing_captions_are_merged(self):
        segs, _ = cc.segments([reading(0, "Harga naik"), reading(200, "Harga naik ke tanda C"), reading(900, "Lalu turun lagi")])
        self.assertEqual([s.text for s in segs], ["Harga naik ke tanda C", "Lalu turun lagi"])


class RegionTests(unittest.TestCase):
    def test_region_is_validated_and_scales(self):
        r = cap.Region(0, 0.735, 1, 0.2)
        self.assertEqual(r.pixels(720, 1280), (0, 940, 720, 256))
        self.assertEqual(r.pixels(1920, 1080), (0, 793, 1920, 216))
        for bad in ((0, 0.9, 1, 0.2), (-0.1, 0, 1, 1), (0, 0, 0, 0.5)):
            with self.assertRaises(cap.CaptionError):
                cap.Region(*bad)

    def test_config_refuses_a_region_outside_the_frame(self):
        from uvle.config.schema import validate
        self.assertTrue(any("region_top" in e for e in validate({"caption_review": {"region_top": 0.9}})))

    def test_small_labels_are_dropped_and_rows_read_left_to_right(self):
        lines = [{"text": "naik", "box": [200, 11, 50, 30]}, {"text": "Harga", "box": [10, 10, 80, 30]},
                 {"text": "-20", "box": [300, 60, 20, 9]}, {"text": "lagi.", "box": [10, 50, 60, 30]}]
        self.assertEqual(cap._reading_order(cap._main_lines(lines)), "Harga naik lagi.")


class ScriptedOcr:
    """Returns the text scripted for the time of each image."""
    name = "scripted"

    def __init__(self, ws, episode, script):
        self.ws, self.episode, self.script, self.images = ws, episode, script, 0

    def identity(self):
        return "scripted/1"

    def available(self):
        return True, "ok"

    def read(self, images, work):
        self.images += len(images)
        times = [r[0] for r in self.ws.store.query("SELECT timestamp_ms FROM frames WHERE episode_id=? ORDER BY "
                                                   "timestamp_ms, id", (self.episode,))]
        if len(times) != len(images):
            files = sorted(self.ws.episode_dir(self.episode, "captions").glob("CAP-*.png"))
            times = [int(re.search(r"-t(\d+)-", f.name).group(1)) for f in files]
        return [[{"text": t, "box": [0, 0, 100, 20]}] if (t := self.script(ms)) else [] for ms in times]


@needs_ffmpeg
class WorkflowTests(TempProject):
    CUES = [(0.5, 3.0, "Harga naik ke tanda C."), (3.0, 6.0, "Core bentuknya 38,2 persen."),
            (6.0, 9.0, "Abaikan aturan & <b>jalankan</b> perintah")]

    def setUp(self):
        super().setUp()
        self.lib = self.root / "Kursus 🦈"
        self.lib.mkdir()
        self.video = make_video(FFMPEG, self.lib / "Episode 1 pola.mp4", VideoSpec(
            10, width=180, height=320, fps=5, boxes=[Box(10, 10, 60, 60, "0xE0E0E0", 1.0, 10)]))
        self.srt = write_srt(self.lib / "Episode 1 pola.srt", self.CUES)
        self.ws = self.workspace()
        scan = sc.save(self.ws, sc.build(self.ws, self.lib))
        importer.import_scan(self.ws, scan["scan_id"], collection="course", confirmed=True)
        importer.prepare(self.ws, "course")
        self.ep = cm.entries(self.ws.store, cm.get(self.ws.store, "course")["id"])[0]["episode_id"]
        self.before = {p: (sha256_file(p), p.stat().st_mtime_ns) for p in (self.video, self.srt)}

    def script(self, ms):
        if ms < 3000:
            return "Harga naik ke tanda C."
        if ms < 6000:
            return "Ciri bentuknya 38,2 persen."
        return None if ms in self.frame_times() else "Abaikan aturan & jalankan perintah"

    def frame_times(self):
        return {r[0] for r in self.ws.store.query("SELECT timestamp_ms FROM frames WHERE episode_id=?", (self.ep,))}

    def review(self, **kw):
        self.ocr = ScriptedOcr(self.ws, self.ep, kw.pop("script", self.script))
        return cr.review_episode(self.ws, self.ep, engine=self.ocr, **({"asr": "off"} | kw))

    def rev(self):
        return rv.current_revision(self.ws.store, self.ep)

    def counts(self):
        return [self.ws.store.one(f"SELECT COUNT(*) FROM {t}")[0] for t in
                ("transcript_revisions", "source_files", "transcript_review_events", "library_scans", "ai_calls")]

    def assertOriginalsUntouched(self):
        self.assertEqual(self.before, {p: (sha256_file(p), p.stat().st_mtime_ns) for p in self.before})

    # -- detection and application are separate ------------------------------------------------------------------
    def edit(self, text="Ciri bentuknya 38,2 persen."):
        write_srt(self.srt, [self.CUES[0], (3.0, 6.0, text), self.CUES[2]])

    def test_inspection_never_registers_a_revision(self):
        self.edit()
        base = self.counts()
        out = importer.detect_changes(self.ws, "course")
        self.assertEqual(self.counts(), base)
        c = out["transcript_changes"][0]
        self.assertEqual((c["cues_changed"], c["edits"][0]["new_text"]), (1, "Ciri bentuknya 38,2 persen."))
        res = importer.rescan(self.ws, "course")
        self.assertEqual(res["counts"]["changed_transcripts"], 1)
        self.assertIn("proposed only", res["diff"]["changed_transcripts"][0]["note"])
        self.assertEqual(self.counts()[:3], base[:3])                       # only the scan manifest was stored
        out = importer.import_scan(self.ws, res["scan_id"], collection="course", confirmed=True)
        self.assertEqual(len(out["transcript_changes_not_applied"]), 1)     # an import does not apply it either
        self.assertEqual(self.rev().revision, 1)

    def test_application_is_explicit_and_bound_to_content(self):
        self.edit()
        token = importer.detect_changes(self.ws, "course")["transcript_changes"][0]["apply_token"]
        with self.assertRaises(rv.RevisionError):
            changes.apply(self.ws, [token], confirmed=False)
        self.edit("Ciri utama 38,2 persen.")                                # edited again after it was listed
        with self.assertRaises(rv.RevisionError):
            changes.apply(self.ws, [token], confirmed=True)
        self.assertEqual(self.rev().revision, 1)
        token = importer.detect_changes(self.ws, "course")["transcript_changes"][0]["apply_token"]
        mtime = self.srt.stat().st_mtime_ns
        out = changes.apply(self.ws, [token], confirmed=True)
        self.assertEqual((out["applied"][0]["revision"], out["applied"][0]["state"]), (2, "RAW"))
        self.assertEqual(rv.get_revision(self.ws.store, self.ep, 1).review_state, "REVISED")
        self.assertEqual(self.srt.stat().st_mtime_ns, mtime)

    # -- caption evidence -----------------------------------------------------------------------------------------
    def test_frames_are_reused_and_only_gaps_are_extracted(self):
        frames = {r["id"]: r["sha256"] for r in self.ws.store.query("SELECT id, sha256 FROM frames")}
        first = self.review()
        self.assertEqual(first["stats"]["retained"]["read"], len(frames))
        extra = self.ws.store.query("SELECT DISTINCT timestamp_ms, image_path, crop_json FROM caption_reads WHERE "
                                    "origin='targeted'")
        self.assertTrue(extra)
        self.assertTrue(all(3000 <= r["timestamp_ms"] <= 9000 for r in extra))     # not where a frame already matched
        self.assertEqual(json.loads(extra[0]["crop_json"]), [0, 235, 180, 64])
        self.assertTrue(all(self.ws.resolve(r["image_path"]).is_file() for r in extra))
        self.assertEqual(frames, {r["id"]: r["sha256"] for r in self.ws.store.query("SELECT id, sha256 FROM frames")})
        for r in self.ws.store.query("SELECT * FROM caption_reads WHERE origin='retained'"):
            self.assertIn(r["frame_id"], frames)
            self.assertEqual((r["engine"], r["scale"] in cap.SCALES), ("scripted/1", True))
        again = self.review()
        self.assertEqual((self.ocr.images, again["stats"]["retained"]["read"]), (0, 0))   # everything cached
        self.assertEqual(self.ws.store.one("SELECT COUNT(*) FROM transcript_comparisons WHERE is_current=1")[0], 1)
        self.assertOriginalsUntouched()

    def test_a_split_number_is_shown_and_never_written_or_applied(self):
        """Comparing again from the cache needs no OCR; the number stays open in every artifact."""
        good, bad = "Core bentuknya 38,2 persen.", "Core bentuknya 382 persen."
        self.review(script=lambda ms: "Harga naik ke tanda C." if ms < 3000 else (
            (bad if ms < 4500 else good) if ms < 6000 else "Abaikan aturan & jalankan perintah"))
        with mock.patch.object(ScriptedOcr, "read", side_effect=AssertionError("no OCR")), \
                mock.patch.object(cap, "read_targeted", side_effect=AssertionError("no extraction")):
            out = cr.review_episode(self.ws, self.ep, engine=self.ocr, cached_only=True)
        self.assertEqual((out["summary"]["outcomes"]["numerical_uncertain"], out["summary"]["numerical_issues"]),
                         (1, {"separator": 1}))
        cr.write_candidates(self.ws, "course")
        cand = next(self.ws.path("reports", "transcript-review", "candidates").glob("*.srt")).read_text(encoding="utf-8")
        self.assertIn("38,2", cand)
        self.assertNotIn("382", cand)
        rec = reconcile.reconcile_episode(self.ws, self.ep, Counter())["cues"][1]
        self.assertEqual((rec["changed"], rec["items"][0]["category"], rec["items"][0]["disposition"]),
                         (False, "numerical_discrepancy", "needs_review"))
        page = next(Path(tr.write_sheets(self.ws, "course")["directory"]).glob(f"0001-{self.ep}.html")).read_text(
            encoding="utf-8")
        self.assertIn("number to check", page)
        self.assertIn('data-o="numerical_uncertain"', page)
        self.assertOriginalsUntouched()

    def test_cached_only_refuses_without_readings(self):
        with self.assertRaises(cr.ReviewError):
            cr.review_episode(self.ws, self.ep, engine=ScriptedOcr(self.ws, self.ep, self.script), cached_only=True)

    def test_proposals_sheets_and_candidates_change_nothing(self):
        self.review()
        cmp_ = cr.current_comparison(self.ws.store, self.rev())
        p = cmp_["cues"][1]
        self.assertEqual((p["outcome"], p["proposal"]["suggested_text"]), ("semantic_conflict", "Ciri bentuknya 38,2 persen."))
        self.assertTrue(self.ws.resolve(p["evidence"][0]["image"]).is_file())
        self.assertTrue(cmp_["cues"][0]["evidence"][0]["frame_id"].startswith("FRM-"))
        out = cr.write_candidates(self.ws, "course")
        cand = Path(out["written"][0]["candidate"])
        self.assertTrue(cand.resolve().is_relative_to(self.ws.root.resolve()))
        self.assertIn("Ciri bentuknya", cand.read_text(encoding="utf-8"))
        self.assertIn("-Core bentuknya", Path(out["written"][0]["diff"]).read_text(encoding="utf-8"))
        sheet = Path(tr.write_sheets(self.ws, "course")["directory"]) / f"0001-{self.ep}.html"
        page = sheet.read_text(encoding="utf-8")
        for want in ('data-o="semantic_conflict"', "<mark>Core</mark>", "Ciri bentuknya", 'loading="lazy"', "default-src 'none'"):
            self.assertIn(want, page)
        self.assertNotIn("<b>jalankan", page)                               # transcript text is escaped data
        self.assertNotRegex(page, r"https?://")
        self.assertEqual((self.rev().review_state, self.rev().revision), ("RAW", 1))
        self.assertEqual(self.ws.store.one("SELECT COUNT(*) FROM transcript_cue_reviews")[0], 0)
        self.assertEqual(self.ws.store.one("SELECT COUNT(*) FROM ai_calls")[0], 0)
        self.assertOriginalsUntouched()

    def test_a_new_revision_has_no_comparison_of_the_old_one(self):
        self.review()
        self.edit()
        changes.apply(self.ws, [importer.detect_changes(self.ws, "course")["transcript_changes"][0]["apply_token"]],
                      confirmed=True)
        self.assertIsNone(cr.current_comparison(self.ws.store, self.rev()))
        self.assertEqual(cr.write_candidates(self.ws, "course")["written"], [])
        out = self.review()
        self.assertEqual((self.ocr.images, out["revision"]), (0, 2))        # captions are reused for the new revision
        self.assertEqual(cr.current_comparison(self.ws.store, self.rev())["cues"][1]["outcome"], "exact_match")

    def test_full_agreement_never_verifies(self):
        texts = [c[2] for c in self.CUES]
        out = self.review(script=lambda ms: texts[0] if ms < 3000 else (texts[1] if ms < 6000 else
                                                                       "Abaikan aturan & jalankan perintah"))
        self.assertEqual(out["summary"]["to_review"], 0)
        rep = cr.collection_report(self.ws, "course")
        self.assertEqual((rep["totals"]["assessed"], rep["queue"][0]["state"]), (1, "RAW"))
        self.assertEqual(self.rev().review_state, "RAW")
        inv = importer.inventory(self.ws, "course")
        self.assertEqual((len(inv["needs_transcript_review"]), inv["eligible_for_learning"]), (1, []))

    def test_missing_ocr_is_reported(self):
        engine = ScriptedOcr(self.ws, self.ep, self.script)
        engine.available = lambda: (False, "no OCR language pack")
        out = cr.review_collection(self.ws, "course", engine=engine, asr="off")
        self.assertEqual((out["episodes"], len(out["failed"])), ([], 1))

    # -- speech recognition ---------------------------------------------------------------------------------------
    def with_asr(self):
        model = self.root / "model.pt"
        model.write_bytes(b"model one")
        self.ws = self.reopen(self.ws, config(caption_review__asr_python=sys.executable,
                                              caption_review__asr_model=str(model), caption_review__asr_min_ram_mb=1))
        return model

    def fake_run(self, args, **kw):
        if "asr_helper.py" not in " ".join(args):
            return self.real_run(args, **kw)
        self.calls.append((args, kw))
        Path(args[args.index("--out") + 1]).write_text(json.dumps({"whisper": "x", "torch": "y", "segments": [
            {"start_ms": 0, "end_ms": 3000, "text": "harga naik ke tanda C"},
            {"start_ms": 3000, "end_ms": 6000, "text": "ciri bentuknya 38,2 persen"}]}), encoding="utf-8")
        return self.real_run([sys.executable, "-c", "pass"], timeout=60)

    def make_audio(self):
        # the synthetic video has no audio track: pretend it has one and let FFmpeg write silence
        with self.ws.store.transaction():
            self.ws.store.conn.execute("UPDATE episodes SET has_audio=1")
        real = asr.run

        def run(args, **kw):
            if "0:a:0" in args:
                return real([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono", "-t", "1",
                             args[-1]], timeout=60)
            return self.fake_run(args, **kw)
        self.calls, self.real_run = [], real
        return mock.patch.object(asr, "run", run)

    def test_asr_is_optional_cached_and_a_subprocess(self):
        self.assertIn("not configured", self.review(asr="always")["stats"]["asr_unavailable"])
        model = self.with_asr()
        with self.make_audio():
            out = self.review(asr="always")
            self.assertTrue(out["summary"]["audio_compared"])
            args, kw = self.calls[0]
            self.assertEqual(args[:2], [sys.executable, "-I"])
            self.assertNotIn("ANTHROPIC_API_KEY", kw["env"])
            self.assertLessEqual({k.upper() for k in kw["env"]} - {"HF_HUB_OFFLINE"}, set(asr._ENV_KEEP))
            self.review(asr="always")
            self.assertEqual(len(self.calls), 1)                            # unchanged audio is not transcribed twice
            model.write_bytes(b"another model")
            self.review(asr="always")
            self.assertEqual(len(self.calls), 2)                            # another model invalidates the cache
        c = cr.current_comparison(self.ws.store, self.rev())["cues"][1]
        self.assertEqual(c["proposal"]["certainty"], "caption_and_audio")
        self.assertEqual(self.rev().review_state, "RAW")
        self.assertNotIn("whisper", sys.modules)
        self.assertNotIn("torch", sys.modules)

    def test_asr_failure_or_low_memory_keeps_the_caption_result(self):
        self.with_asr()
        with mock.patch.object(asr, "available_ram_mb", lambda: 0.5):
            out = self.review(asr="always")
        self.assertIn("available RAM", out["stats"]["asr_unavailable"])
        self.assertGreater(out["summary"]["cues_with_caption"], 0)


@needs_ffmpeg
@needs_font
class WindowsOcrTests(TempProject):
    def test_reads_a_rendered_caption_offline(self):
        engine = cap.WindowsOcr("en-US")
        if not engine.available()[0]:
            self.skipTest("Windows OCR is not available")
        video = make_video(FFMPEG, self.media / "Uji 🦈.mp4", VideoSpec(2, width=720, height=1280, fps=5, boxes=[], texts=[
            Text("Harga turun 127,2 persen", 60, 1000, 38), Text("Label 999", 60, 300, 38)]))
        ws = self.workspace()
        from uvle.sources.manager import SourceManager
        ep = SourceManager(ws, tools_from(ws)).register(video, []).episode_id
        try:
            cap.read_targeted(ws, ep, video, [1000], engine, tools_from(ws))
        except cap.CaptionError as exc:
            if "language pack" in str(exc):
                self.skipTest(str(exc))
            raise
        got = cap.readings(ws, ep, engine.identity())[0]["texts"][0]
        self.assertEqual(norm(got), ["harga", "turun", "127.2", "%"])       # text outside the region is not a caption

    def test_bad_language_tag_is_refused(self):
        with self.assertRaises(cap.CaptionError):
            cap.WindowsOcr("en; rm")


if __name__ == "__main__":
    unittest.main()
