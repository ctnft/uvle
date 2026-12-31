"""V0.4 local library ingestion (ADR-033): discovery, episode numbering, pairing, bulk import, transcript review,
rescan and preparation. Synthetic files and FFmpeg-generated media only; no model call."""
from __future__ import annotations

import os
import unittest
from pathlib import Path

from tests.support import FFMPEG, TempProject, VideoSpec, Box, make_video, needs_ffmpeg, write_srt
from uvle.collection import manifest as cm
from uvle.library import importer, scan as sc
from uvle.transcript import revisions as rv
from uvle.util.hashing import sha256_file

CUES = [(0.5, 2.0, "Satu."), (2.5, 4.0, "Dua."), (4.5, 6.0, "Tiga.")]


def dummy(path: Path, content: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def srt(path: Path, cues=CUES) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    return write_srt(path, cues)


def video(path: Path, seed: int, duration: float = 6.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    spec = VideoSpec(duration, width=160, height=120, fps=5,
                     boxes=[Box(10 + seed * 7 % 100, 10, 30, 30, "0xE0E0E0", 1.0, duration)])
    return make_video(FFMPEG, path, spec)


class NumberingTests(unittest.TestCase):
    def test_common_conventions(self):
        cases = {"Episode 1": 1, "Episode 001": 1, "Ep 01": 1, "EP01": 1, "Eps 91": 91, "Part 01": 1,
                 "01 - Intro": 1, "007_basics": 7, "EP.90 - Harga naik": 90, "[12] Lesson": 12,
                 "step 3 guide": None, "20261010_reel_4004421867435302669_1": None, "Recap": None}
        for name, want in cases.items():
            self.assertEqual(sc.detect_number(name)[0], want, name)

    def test_directory_number_and_conflict(self):
        self.assertEqual(sc.propose_number("Episode 07/video.mp4")["episode_number"], 7)
        self.assertEqual(sc.propose_number("Episode 07/video.mp4")["number_source"], "directory_keyword")
        c = sc.propose_number("Episode 07/Episode 8 video.mp4")
        self.assertEqual((c["episode_number"], c["number_conflict"]), (8, {"filename": 8, "directory": 7}))

    def test_missing_numbers_are_informational(self):
        q = sc.sequence([1, 2, 3, 5, 6, None])
        self.assertEqual(q["gaps"], [4])
        self.assertEqual(q["highest_number"], 6)
        self.assertEqual(q["unnumbered"], 1)
        self.assertEqual(q["available_numbers"], [1, 2, 3, 5, 6])


class DiscoveryTests(TempProject):
    def setUp(self):
        super().setUp()
        self.ws = self.workspace()
        self.lib = self.root / "Learning Videos"

    def manifest(self, **kw):
        return sc.build(self.ws, self.lib, probe_media=False, **kw)

    def by_path(self, m):
        return {v["path"]: v for v in m["videos"]}

    def test_recursive_unicode_and_unrelated_files(self):
        dummy(self.lib / "Seri 1" / "Episode 1 - Pola 🦈 dasar.mp4", b"a")
        srt(self.lib / "Seri 1" / "Episode 1 - Pola 🦈 dasar.srt")
        dummy(self.lib / "Seri 1" / "notes.docx", b"x")
        dummy(self.lib / "deep" / "er" / "Ep 02 ünïcode name.mkv", b"b")
        m = self.manifest()
        paths = self.by_path(m)
        self.assertIn("Seri 1/Episode 1 - Pola 🦈 dasar.mp4", paths)
        self.assertEqual(paths["Seri 1/Episode 1 - Pola 🦈 dasar.mp4"]["pairing"]["status"], "exact_match")
        self.assertEqual(paths["deep/er/Ep 02 ünïcode name.mkv"]["episode_number"], 2)
        self.assertEqual(m["ignored_files"], 1)
        self.assertNotIn("\\", "".join(paths))          # relative POSIX paths, root kept only privately

    def test_workspaces_and_links_are_not_followed(self):
        dummy(self.lib / "Episode 1.mp4", b"a")
        inner = self.lib / "old-ws"
        dummy(inner / "workspace.json", b'{"uvle_workspace": 1}')
        dummy(inner / "Episode 9.mp4", b"z")
        try:
            os.symlink(self.lib, self.lib / "loop", target_is_directory=True)
            linked = True
        except (OSError, NotImplementedError):
            linked = False                                 # creating links needs a privilege on some Windows setups
        m = self.manifest()
        self.assertEqual([v["path"] for v in m["videos"]], ["Episode 1.mp4"])
        reasons = {s["path"]: s["reason"] for s in m["skipped"]}
        self.assertIn("old-ws", reasons)
        if linked:
            self.assertIn("not followed", reasons["loop"])

    def test_unsafe_roots_are_refused(self):
        with self.assertRaises(sc.ScanError):
            sc.check_root(Path("relative/dir"))
        with self.assertRaises(sc.ScanError):
            sc.check_root(Path(self.root.anchor))
        with self.assertRaises(sc.ScanError):
            sc.check_root(self.root / "missing")

    def test_pairing_rules(self):
        dummy(self.lib / "a" / "Lesson.mp4", b"1")
        srt(self.lib / "a" / "Lesson.en.srt")
        srt(self.lib / "a" / "Lesson.id.srt")                                  # two languages: ambiguous
        dummy(self.lib / "b" / "Episode 3 intro.mp4", b"2")
        srt(self.lib / "b" / "ep03 subtitles.srt")                            # matched by episode number
        dummy(self.lib / "b" / "Episode 4 more.mp4", b"3")                     # no transcript
        dummy(self.lib / "c" / "talk.mp4", b"4")
        srt(self.lib / "c" / "captions.srt")                                  # only pair in its directory
        dummy(self.lib / "d" / "untimed.mp4", b"5")
        dummy(self.lib / "d" / "untimed.txt", b"just words, no timing")      # never given timestamps
        dummy(self.lib / "d" / "Notes 7.mp4", b"6")
        dummy(self.lib / "d" / "Notes 7.srt", b"this is not a subtitle file")  # invalid
        srt(self.lib / "e" / "orphan.srt")                                    # video missing
        p = self.by_path(m := self.manifest())
        self.assertEqual(p["a/Lesson.mp4"]["pairing"]["status"], "ambiguous")
        self.assertEqual(len(p["a/Lesson.mp4"]["pairing"]["candidates"]), 2)
        self.assertEqual((p["b/Episode 3 intro.mp4"]["pairing"]["status"],
                          p["b/Episode 3 intro.mp4"]["pairing"]["method"]), ("unique_inferred", "episode_number"))
        self.assertEqual(p["b/Episode 4 more.mp4"]["pairing"]["status"], "transcript_missing")
        self.assertEqual(p["c/talk.mp4"]["pairing"]["method"], "single_pair_in_directory")
        self.assertEqual(p["d/untimed.mp4"]["pairing"]["status"], "transcript_missing")
        self.assertTrue(any("unsupported transcript" in i for i in p["d/untimed.mp4"]["pairing"]["issues"]))
        self.assertEqual(p["d/Notes 7.mp4"]["pairing"]["status"], "invalid_transcript")
        states = {t["path"]: t["state"] for t in m["transcripts"]}
        self.assertEqual(states["e/orphan.srt"], "video_missing")
        self.assertEqual(states["d/untimed.txt"], "unsupported")
        txt = next(t for t in m["transcripts"] if t["path"] == "d/untimed.txt")
        self.assertNotIn("cues", txt)                                          # no fabricated timing

    def test_duplicates_and_shared_numbers(self):
        dummy(self.lib / "Episode 1.mp4", b"same")
        dummy(self.lib / "copy" / "Episode 1 copy.mp4", b"same")
        dummy(self.lib / "Episode 2 a.mp4", b"x")
        dummy(self.lib / "Episode 2 b.mp4", b"y")
        m = self.manifest()
        p = self.by_path(m)
        self.assertEqual(p["copy/Episode 1 copy.mp4"]["pairing"]["status"], "duplicate_candidate")
        self.assertEqual(m["sequence"]["shared_numbers"], {"2": 2})
        plan = importer.plan_import(m)
        registered = [r["path"] for r in plan["register"]]
        self.assertIn("Episode 2 a.mp4", registered)
        self.assertIn("Episode 2 b.mp4", registered)                          # different content: not merged
        self.assertNotIn("copy/Episode 1 copy.mp4", registered)

    def test_overrides_and_manifest_integrity(self):
        dummy(self.lib / "a" / "Lesson.mp4", b"1")
        srt(self.lib / "a" / "Lesson.en.srt")
        srt(self.lib / "a" / "Lesson.id.srt")
        m = self.manifest(overrides={"a/Lesson.mp4": {"transcript": "a/Lesson.id.srt", "episode_number": 4}})
        v = m["videos"][0]
        self.assertEqual((v["pairing"]["status"], v["pairing"]["transcript"], v["episode_number"]),
                         ("explicit", "a/Lesson.id.srt", 4))
        saved = sc.save(self.ws, m)
        self.assertEqual(sc.save(self.ws, m)["scan_id"], saved["scan_id"])     # same content, same id
        path = self.ws.resolve(saved["manifest_path"])
        path.write_text(path.read_text(encoding="utf-8").replace('"explicit"', '"exact_match"'), encoding="utf-8")
        with self.assertRaises(sc.ScanError):
            sc.load(self.ws, saved["scan_id"])

    def test_hashing_is_cached_and_source_untouched(self):
        f = dummy(self.lib / "Episode 1.mp4", b"abc" * 1000)
        before = (sha256_file(f), f.stat().st_mtime_ns)
        self.manifest()
        self.manifest()
        self.assertEqual(self.ws.store.one("SELECT COUNT(*) FROM library_hash_cache")[0], 1)
        self.assertEqual((sha256_file(f), f.stat().st_mtime_ns), before)


@needs_ffmpeg
class ImportTests(TempProject):
    def setUp(self):
        super().setUp()
        self.ws = self.workspace()
        self.lib = self.root / "Course"
        self.v1 = video(self.lib / "Episode 1 open.mp4", 1)
        srt(self.lib / "Episode 1 open.srt")
        self.v2 = video(self.lib / "Episode 2 next.mp4", 2)
        srt(self.lib / "Episode 2 next.srt")
        self.v5 = video(self.lib / "Episode 5 later.mp4", 5)                   # 3 and 4 are missing
        self.src = {p: (sha256_file(p), p.stat().st_mtime_ns) for p in self.lib.rglob("*") if p.is_file()}

    def scan(self):
        return sc.save(self.ws, sc.build(self.ws, self.lib))

    def import_(self, scan_id, yes=True):
        return importer.import_scan(self.ws, scan_id, collection="course", confirmed=yes)

    def test_preview_registers_nothing_then_one_confirmation(self):
        s = self.scan()
        prev = self.import_(s["scan_id"], yes=False)
        self.assertTrue(prev["preview"])
        self.assertEqual(self.ws.store.one("SELECT COUNT(*) FROM episodes")[0], 0)
        self.assertEqual(prev["sequence"]["gaps"], [3, 4])
        out = self.import_(s["scan_id"])
        self.assertEqual(len(out["registered"]), 3)
        col = cm.get(self.ws.store, "course")
        rows = cm.entries(self.ws.store, col["id"])
        self.assertEqual([(r["position"], r["episode_number"]) for r in rows], [(1, 1), (2, 2), (5, 5)])
        for e in rows:                                                     # imports never verify
            rev = rv.current_revision(self.ws.store, e["episode_id"])
            self.assertTrue(rev is None or rev.review_state == "RAW")
        self.assertEqual([], [p for p in self.ws.root.rglob("*") if p.suffix in (".mp4", ".srt")])  # not copied
        self.assertEqual(self.src, {p: (sha256_file(p), p.stat().st_mtime_ns) for p in self.lib.rglob("*")
                                    if p.is_file()})
        again = self.import_(s["scan_id"])                                 # idempotent
        self.assertEqual(len(cm.entries(self.ws.store, col["id"])), 3)
        self.assertTrue(all(r["entry_id"] is None for r in again["registered"]))

    def test_changed_since_scan_is_refused(self):
        s = self.scan()
        with open(self.v2, "ab") as fh:
            fh.write(b"\0")
        out = self.import_(s["scan_id"])
        self.assertEqual([r["path"] for r in out["refused"]], ["Episode 2 next.mp4"])

    def test_a_stalled_probe_refuses_one_file_and_the_import_continues(self):
        from unittest import mock
        from uvle.sources.manager import SourceManager
        from uvle.util.proc import ProcessTimeout
        real = SourceManager.register

        def flaky(manager, video, subs):
            if Path(video).name == "Episode 2 next.mp4":
                raise ProcessTimeout("ffprobe exceeded 120s timeout")
            return real(manager, video, subs)
        s = self.scan()
        with mock.patch.object(SourceManager, "register", flaky):
            out = self.import_(s["scan_id"])
        self.assertEqual([r["path"] for r in out["refused"]], ["Episode 2 next.mp4"])
        self.assertEqual(len(out["registered"]), 2)
        inv = importer.inventory(self.ws, "course")["scan"]["not_registered"]      # still visible afterwards
        self.assertEqual([(r["path"], "ffprobe exceeded" in r["last_import_refusal"]) for r in inv],
                         [("Episode 2 next.mp4", True)])
        self.assertIn("--yes", inv[0]["retry"])
        again = self.import_(s["scan_id"])                                 # rerun registers only the missing one
        self.assertEqual([r["path"] for r in again["registered"] if r["entry_id"]], ["Episode 2 next.mp4"])
        col = cm.get(self.ws.store, "course")
        self.assertEqual([r["position"] for r in cm.entries(self.ws.store, col["id"])], [1, 2, 5])
        self.assertEqual(importer.inventory(self.ws, "course")["scan"]["not_registered"], [])

    def test_moved_collection_is_relocated_without_reprocessing(self):
        self.import_(self.scan()["scan_id"])
        col = cm.get(self.ws.store, "course")
        importer.prepare(self.ws, col["id"])
        ep = next(r["episode_id"] for r in cm.entries(self.ws.store, col["id"]) if r["episode_number"] == 1)
        fps = {r["stage"]: (r["fingerprint"], r["finished_at"]) for r in self.ws.store.query(
            "SELECT stage, fingerprint, finished_at FROM stages WHERE episode_id=?", (ep,))}
        revs = [tuple(r) for r in self.ws.store.query("SELECT revision, sha256, review_state FROM transcript_revisions "
                                                      "WHERE episode_id=?", (ep,))]
        new = self.root / "Moved Course"
        os.replace(self.lib, new)                          # the owner moved the whole folder
        self.lib = new
        self.src = {new / p.relative_to(self.root / "Course"): v for p, v in self.src.items()}
        self.assertEqual(importer.prepare(self.ws, col["id"])["unavailable"][0]["episode_id"][:4], "SRC-")
        out = self.import_(self.scan()["scan_id"])
        self.assertEqual(out["refused"], [])
        self.assertTrue(all(r["entry_id"] is None for r in out["registered"]))      # same episodes, no new entries
        paths = [r["path"] for r in self.ws.store.query("SELECT path FROM source_files WHERE episode_id=? AND "
                                                        "status='active'", (ep,))]
        self.assertTrue(paths and all(str(new) in p for p in paths), paths)
        res = importer.prepare(self.ws, col["id"])
        self.assertEqual(res["unavailable"], [])
        self.assertEqual(fps, {r["stage"]: (r["fingerprint"], r["finished_at"]) for r in self.ws.store.query(
            "SELECT stage, fingerprint, finished_at FROM stages WHERE episode_id=?", (ep,))})  # nothing re-ran
        self.assertEqual(revs, [tuple(r) for r in self.ws.store.query(
            "SELECT revision, sha256, review_state FROM transcript_revisions WHERE episode_id=?", (ep,))])
        self.assertEqual(self.src, {p: (sha256_file(p), p.stat().st_mtime_ns) for p in new.rglob("*")
                                    if p.is_file()})                                 # originals untouched

    def test_transcript_review_and_bulk_verification(self):
        self.import_(self.scan()["scan_id"])
        rep = importer.transcript_report(self.ws, "course")
        tokens = [r["verify_token"] for r in rep["entries"] if r.get("verify_token")]
        self.assertEqual(len(tokens), 2)
        no_tx = [r for r in rep["entries"] if r["transcript"] is None]
        self.assertEqual(len(no_tx), 1)
        with self.assertRaises(importer.ImportError_):
            importer.transcript_verify(self.ws, tokens, confirmed=False, note="reviewed")
        bad = tokens[0].rsplit(":", 1)[0] + ":000000000000"
        with self.assertRaises(importer.ImportError_):
            importer.transcript_verify(self.ws, [bad], confirmed=True, note="reviewed")
        out = importer.transcript_verify(self.ws, tokens[:1], confirmed=True, note="I read every cue")
        self.assertEqual(out["results"][0]["state"], "HUMAN_VERIFIED")
        states = sorted(str(r["state"]) for r in importer.transcript_report(self.ws, "course")["entries"])
        self.assertEqual(states, ["HUMAN_VERIFIED", "None", "RAW"])
        res = importer.rescan(self.ws, "course")                           # unchanged file: verification reused
        self.assertEqual(res["counts"]["changed_transcripts"], 0)
        self.assertIn("HUMAN_VERIFIED", [str(r["state"]) for r in importer.transcript_report(self.ws,
                                                                                            "course")["entries"]])

    def test_rescan_reports_additions_changes_moves_and_missing(self):
        self.import_(self.scan()["scan_id"])
        video(self.lib / "Episode 3 found.mp4", 3)
        write_srt(self.lib / "Episode 1 open.srt", CUES + [(6.5, 7.0, "Empat.")])
        moved = self.lib / "moved" / self.v2.name
        moved.parent.mkdir()
        os.replace(self.v2, moved)
        self.v5.unlink()
        res = importer.rescan(self.ws, "course")
        c = res["counts"]
        self.assertEqual((c["new_videos"], c["changed_transcripts"], c["moved_or_copied"]), (1, 1, 1))
        self.assertEqual(c["missing_sources"], 1)
        self.assertIn("collection import", res["next"])
        out = self.import_(res["scan_id"])
        rows = cm.entries(self.ws.store, cm.get(self.ws.store, "course")["id"])
        self.assertEqual(sorted(r["episode_number"] for r in rows), [1, 2, 3, 5])
        self.assertIn(3, [r["position"] for r in rows])                     # fills its own gap
        self.assertEqual(len(out["registered"]), 3)

    def test_prepare_runs_without_ai_and_pauses_missing_sources(self):
        self.import_(self.scan()["scan_id"])
        self.v5.unlink()
        out = importer.prepare(self.ws, "course")
        self.assertEqual(len(out["prepared"]), 2)
        self.assertTrue(all(p["status"] == "complete" for p in out["prepared"]))
        self.assertEqual(len(out["unavailable"]), 1)
        self.assertEqual(self.ws.store.one("SELECT COUNT(*) FROM ai_calls")[0], 0)
        inv = importer.inventory(self.ws, "course")
        self.assertEqual(inv["registered_sequence"]["gaps"], [3, 4])
        self.assertEqual(len(inv["needs_transcript_review"]), 2)

    def test_duration_mismatch_makes_an_inferred_pair_ambiguous(self):
        d = self.root / "Other"
        video(d / "clip.mp4", 9)
        srt(d / "captions.srt", [(0.5, 2.0, "a"), (100.0, 101.0, "b")])
        m = sc.build(self.ws, d)
        self.assertEqual(m["videos"][0]["pairing"]["status"], "ambiguous")
        self.assertTrue(any("video lasts" in i for i in m["videos"][0]["pairing"]["issues"]))


if __name__ == "__main__":
    unittest.main()
