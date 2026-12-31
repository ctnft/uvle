"""Shared helpers for the deterministic test suite (no network, no Claude calls, synthetic media only)."""

from __future__ import annotations

import copy
import shutil
import tempfile
import unittest
from pathlib import Path

import tests  # noqa: F401  (adds src/ to sys.path)
from uvle.config import load
from uvle.config.loader import LoadedConfig
from uvle.util.synth import Box, Text, VideoSpec, font_path, make_video, write_srt
from uvle.workspace import Workspace

FFMPEG = shutil.which("ffmpeg")
HAVE_FFMPEG = bool(FFMPEG and shutil.which("ffprobe"))
needs_ffmpeg = unittest.skipUnless(HAVE_FFMPEG, "ffmpeg/ffprobe not on PATH")
needs_font = unittest.skipUnless(font_path(), "no TrueType font for drawtext")

RED = "0xC83C3C"      # (200, 60, 60)  luma ~101.8
GREEN = "0x288C28"    # (40, 140, 40)  luma ~98.8  -> isoluminant with RED


def config(**overrides) -> LoadedConfig:
    """Defaults with ``section__key=value`` overrides (validated defaults; overrides are trusted test input)."""
    values = copy.deepcopy(load(None, Path(tempfile.gettempdir()) / "uvle-no-config-here").values)
    for name, value in overrides.items():
        section, key = name.split("__", 1)
        values[section][key] = value
    return LoadedConfig(values, None)


class TempProject(unittest.TestCase):
    """A temporary project root with ``workspaces/`` and helpers to make workspaces and media."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self._tmp.name).resolve()
        self.media = self.root / "media"
        self.media.mkdir()
        self._open: list[Workspace] = []

    def tearDown(self) -> None:
        for ws in self._open:
            try:
                ws.close()
            except Exception:  # noqa: BLE001
                pass
        self._tmp.cleanup()

    def workspace(self, name: str = "test-ws", cfg: LoadedConfig | None = None) -> Workspace:
        ws = Workspace.create(name, cfg or config(), self.root)
        self._open.append(ws)
        return ws

    def reopen(self, ws: Workspace, cfg: LoadedConfig | None = None) -> Workspace:
        ws.close()
        new = Workspace.open(ws.name, cfg or ws.config, self.root)
        self._open.append(new)
        return new


def lesson_spec(duration: float = 14.0) -> VideoSpec:
    """Synthetic lesson: layout appears, a tiny annotation, an isoluminant colour flip, then a scene cut."""
    return VideoSpec(duration, width=320, height=240, fps=10, boxes=[
        Box(20, 20, 140, 100, "0xE0E0E0", 2.0, 9.95),     # layout block (large change at 2 s)
        Box(240, 160, 8, 6, "0xFFFFFF", 4.0, 9.95),       # tiny annotation inside one 20x20 cell (4 s)
        Box(80, 120, 60, 60, RED, 0.0, 5.95),             # candle red ...
        Box(80, 120, 60, 60, GREEN, 6.0, 9.95),           # ... turns green, same luminance (6 s)
        Box(0, 0, 320, 240, "0x909090", 10.0, 99),        # scene cut (10 s)
    ])


def lesson_cues() -> list[tuple[float, float, str]]:
    return [(0.5, 2.5, "Ini grafik awal."), (3.0, 5.0, "Lihat label kecil di titik P, 42%."),
            (5.5, 8.0, "Candle berubah jadi hijau."), (8.5, 11.5, "Bagian baru dimulai.")]


def make_lesson(directory: Path, name: str = "lesson.mp4", *, srt: bool = True, **srt_options) -> Path:
    video = make_video(FFMPEG, directory / name, lesson_spec())
    if srt:
        write_srt(video.with_suffix(".srt"), lesson_cues(), **srt_options)
    return video


__all__ = ["Box", "Text", "VideoSpec", "make_video", "write_srt", "TempProject", "config", "needs_ffmpeg",
           "needs_font", "make_lesson", "lesson_cues", "lesson_spec", "RED", "GREEN", "FFMPEG", "HAVE_FFMPEG"]


V7_TABLES = ("collections", "collection_entries", "collection_entry_sources", "collection_events",
             "episode_acceptances", "learning_sessions", "session_manifests", "session_events", "session_approvals",
             "session_invocations", "review_items", "review_events", "media_chunks", "coverage_ledger", "depth_events")


V8_TABLES = ("library_scans", "library_roots", "library_hash_cache", "knowledge_terms", "knowledge_concept_links",
             "knowledge_concepts", "knowledge_relation_events", "knowledge_relations", "knowledge_index_events",
             "global_knowledge", "skill_modules", "skill_status_events", "skill_builds")


V9_TABLES = ("transcript_cue_reviews", "transcript_assessments")


V10_TABLES = ("transcript_comparisons", "asr_runs", "caption_reads")


V11_TABLES = ("claim_reviews", "transcript_reconciliations", "transcript_origins")


def strip_schema10(conn) -> None:
    """Remove what migrations 10 and 11 added (sqlite3 connection)."""
    for table in V11_TABLES:
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    for table in V10_TABLES:
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.commit()


def strip_schema9(conn) -> None:
    """Remove what migrations 9 and 10 added (sqlite3 connection)."""
    strip_schema10(conn)
    for table in V9_TABLES:
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.commit()


def strip_schema8(conn) -> None:
    """Remove what migrations 8 and 9 added (sqlite3 connection)."""
    strip_schema9(conn)
    for table in V8_TABLES:
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.execute("DROP TABLE IF EXISTS knowledge_fts")
    conn.commit()


def strip_schema7(conn) -> None:
    """Remove what migrations 7 and 8 added, so a test can rebuild a genuine schema 6 (sqlite3 connection)."""
    strip_schema8(conn)
    for table in V7_TABLES:
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    conn.execute("ALTER TABLE ai_calls DROP COLUMN learning_session_id")
    conn.execute("ALTER TABLE ai_calls DROP COLUMN session_invocation_id")
    conn.commit()


def same_rows(after: list, before: list) -> bool:
    """Rows equal, allowing columns appended by a later migration (compared on the original columns)."""
    width = len(before[0]) if before else 0
    return len(after) == len(before) and all(a[:width] == b for a, b in zip(after, before))
