import tempfile
import unittest
from pathlib import Path

import tests  # noqa: F401
from uvle.transcript.subtitles import coverage_ratio, decode, format_ts, parse_file, parse_text, parse_timing

SRT = ("1\n00:00:01,000 --> 00:00:03,500\nHarga naik ke <b>titik A</b>.\n\n"
       "2\n00:00:03,000 --> 00:00:05,000\nOverlapping cue 12,5%\n\n"
       "3\n00:00:06,000 --> 00:00:07,000\n第三 — ٣ — третий 🦈\n")


class TimingTests(unittest.TestCase):
    def test_timestamps_with_and_without_hours_and_separators(self):
        self.assertEqual(parse_timing("00:00:01,000 --> 00:00:02.500")[:2], (1000, 2500))
        self.assertEqual(parse_timing("01:02.250 --> 01:03.000 align:start")[:2], (62250, 63000))
        self.assertEqual(parse_timing("1:00:00.5 --> 1:00:01.25")[:2], (3600500, 3601250))
        self.assertIsNone(parse_timing("00:00:01 -> 00:00:02"))

    def test_format_ts(self):
        self.assertEqual(format_ts(3723004), "01:02:03.004")


class ParseTests(unittest.TestCase):
    def test_srt_basic_tags_overlap_and_multilingual(self):
        result = parse_text(SRT, "srt")
        self.assertEqual(len(result.cues), 3)
        self.assertEqual(result.cues[0].text, "Harga naik ke titik A.")
        self.assertIn("<b>", result.cues[0].raw_text)                 # original preserved
        self.assertIn("overlaps_previous", result.cues[1].flags)
        self.assertIn("🦈", result.cues[2].text)
        self.assertTrue(result.accounted)

    def test_crlf_and_bom_are_tolerated(self):
        data = b"\xef\xbb\xbf" + SRT.replace("\n", "\r\n").encode("utf-8")
        text, encoding, issues = decode(data)
        self.assertEqual(encoding, "utf-8-sig")
        result = parse_text(text, "srt", encoding)
        self.assertEqual([c.start_ms for c in result.cues], [1000, 3000, 6000])
        self.assertFalse(any("\r" in c.text for c in result.cues))

    def test_utf16_and_cp1252_fallback(self):
        self.assertEqual(decode("halo".encode("utf-16"))[0], "halo")
        text, encoding, issues = decode("caf\xe9 –".encode("cp1252"))
        self.assertEqual(text, "café –")
        self.assertTrue(any(i.severity == "warning" for i in issues))

    def test_webvtt_without_hours_with_header_notes_and_settings(self):
        vtt = ("WEBVTT - lesson\n\nNOTE this is a comment\n\nSTYLE\n::cue { color: red }\n\n"
               "intro\n00:01.000 --> 00:02.500 position:10%\n<v Narrator>Lihat ini</v>\n\n"
               "00:03.000 --> 00:04.000\nKedua\n")
        result = parse_text(vtt, "vtt")
        self.assertEqual([(c.start_ms, c.end_ms) for c in result.cues], [(1000, 2500), (3000, 4000)])
        self.assertEqual(result.cues[0].text, "Lihat ini")
        self.assertIn("position", result.cues[0].settings)
        self.assertTrue(result.accounted)

    def test_malformed_blocks_are_reported_never_silently_dropped(self):
        bad = ("1\n00:00:01,000 --> 00:00:02,000\nok\n\n"
               "2\n00:00:0X,000 --> 00:00:03,000\nbroken timing\n\n"
               "x\n00:00:04,000 --> 00:00:05,000\nnon numeric index\n\n"
               "just text without timing\n\n"
               "5\n00:00:09,000 --> 00:00:08,000\nnegative\n\n"
               "6\n00:00:10,000 --> 00:00:10,000\n\n")
        result = parse_text(bad, "srt")
        codes = {i.code for i in result.issues}
        self.assertTrue({"MALFORMED_TIMING", "NON_NUMERIC_INDEX", "UNTIMED_BLOCK", "NEGATIVE_DURATION"} <= codes)
        malformed = next(i for i in result.issues if i.code == "MALFORMED_TIMING")
        self.assertIn("broken timing", malformed.raw)                 # raw text kept with the issue
        negative = next(c for c in result.cues if c.text == "negative")
        self.assertGreaterEqual(negative.end_ms, negative.start_ms)
        self.assertTrue(result.accounted)

    def test_out_of_order_cues_flagged(self):
        result = parse_text("1\n00:00:05,000 --> 00:00:06,000\nB\n\n2\n00:00:01,000 --> 00:00:02,000\nA\n", "srt")
        self.assertIn("out_of_order", result.cues[1].flags)

    def test_parse_file_does_not_modify_original(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "Ep [91] 🦈 sample.srt"
            data = b"\xef\xbb\xbf" + SRT.replace("\n", "\r\n").encode("utf-8")
            path.write_bytes(data)
            result = parse_file(path)
            self.assertEqual(len(result.cues), 3)
            self.assertEqual(path.read_bytes(), data)

    def test_coverage_ratio(self):
        result = parse_text(SRT, "srt")
        self.assertAlmostEqual(coverage_ratio(result.cues, 10.0), 0.5, places=3)   # overlap 1-5 s counted once


if __name__ == "__main__":
    unittest.main()
