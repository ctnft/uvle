"""SQLite project database (authoritative state, ADR-005).

* One database per workspace: ``<workspace>/project.sqlite3`` (WAL, foreign keys on).
* Schema versioned through ``meta.schema_version`` with ordered migrations.
* All multi-row writes go through :meth:`ProjectStore.transaction` (BEGIN IMMEDIATE),
  so an interrupted stage leaves no partial rows.
* On open, stages left ``running`` by a crash become ``interrupted`` and are rerun.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from ..util.redact import redact

SCHEMA_VERSION = 2
STAGE_STATES = ("pending", "running", "complete", "failed", "interrupted", "paused", "skipped")

MIGRATIONS: dict[int, str] = {
    1: """
    CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE TABLE workspace (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        name TEXT NOT NULL,
        created_at TEXT NOT NULL,
        uvle_version TEXT NOT NULL
    );
    CREATE TABLE episodes (
        id TEXT PRIMARY KEY,                       -- SRC-<sha256[:12]>
        sha256 TEXT NOT NULL UNIQUE,
        display_name TEXT NOT NULL,
        episode_number INTEGER,
        size_bytes INTEGER NOT NULL,
        duration_seconds REAL,
        width INTEGER, height INTEGER, fps REAL,
        video_codec TEXT, audio_codec TEXT, has_audio INTEGER,
        embedded_subtitle_streams INTEGER NOT NULL DEFAULT 0,
        probe_json TEXT,
        queue_position INTEGER NOT NULL,
        imported_at TEXT NOT NULL
    );
    CREATE TABLE source_files (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        episode_id TEXT NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
        kind TEXT NOT NULL CHECK (kind IN ('video', 'subtitle', 'embedded_subtitle')),
        path TEXT NOT NULL,                        -- absolute local path; never exported
        sha256 TEXT NOT NULL,
        size_bytes INTEGER NOT NULL,
        mtime_ns INTEGER,
        language TEXT,
        format TEXT,
        short_id TEXT NOT NULL,                    -- sha256[:6], used in cue IDs
        registered_at TEXT NOT NULL,
        UNIQUE (episode_id, kind, sha256)
    );
    CREATE TABLE runs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        command TEXT NOT NULL,
        started_at TEXT NOT NULL,
        finished_at TEXT,
        status TEXT NOT NULL,
        config_fingerprint TEXT NOT NULL,
        uvle_version TEXT NOT NULL,
        summary_json TEXT NOT NULL DEFAULT '{}'
    );
    CREATE TABLE config_fingerprints (
        fingerprint TEXT PRIMARY KEY,
        config_json TEXT NOT NULL,
        first_seen TEXT NOT NULL
    );
    CREATE TABLE stages (
        episode_id TEXT NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
        stage TEXT NOT NULL,
        status TEXT NOT NULL,
        fingerprint TEXT,
        attempts INTEGER NOT NULL DEFAULT 0,
        run_id INTEGER REFERENCES runs(id),
        started_at TEXT, finished_at TEXT,
        detail_json TEXT NOT NULL DEFAULT '{}',
        PRIMARY KEY (episode_id, stage)
    );
    CREATE TABLE subtitle_segments (
        id TEXT PRIMARY KEY,                       -- CUE-<src12>-<sub6>-<seq>
        episode_id TEXT NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
        source_file_id INTEGER NOT NULL REFERENCES source_files(id) ON DELETE CASCADE,
        seq INTEGER NOT NULL,
        original_index TEXT,
        start_ms INTEGER NOT NULL, end_ms INTEGER NOT NULL,
        text TEXT NOT NULL,
        raw_text TEXT NOT NULL,
        line_number INTEGER NOT NULL,
        flags_json TEXT NOT NULL DEFAULT '[]'
    );
    CREATE INDEX idx_cues_time ON subtitle_segments(episode_id, start_ms);
    CREATE TABLE subtitle_issues (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        source_file_id INTEGER NOT NULL REFERENCES source_files(id) ON DELETE CASCADE,
        line_number INTEGER NOT NULL,
        severity TEXT NOT NULL CHECK (severity IN ('info', 'warning', 'error')),
        code TEXT NOT NULL,
        message TEXT NOT NULL,
        raw TEXT NOT NULL
    );
    CREATE TABLE frames (
        id TEXT PRIMARY KEY,                       -- FRM-<src12>-t<ms>
        episode_id TEXT NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
        timestamp_ms INTEGER NOT NULL,
        path TEXT NOT NULL,                        -- workspace-relative
        sha256 TEXT NOT NULL,
        width INTEGER NOT NULL, height INTEGER NOT NULL,
        preview_path TEXT, preview_sha256 TEXT,
        reasons_json TEXT NOT NULL,
        change_json TEXT NOT NULL DEFAULT '{}',
        origin TEXT NOT NULL DEFAULT 'selection' CHECK (origin IN ('selection', 'reinspection')),
        UNIQUE (episode_id, timestamp_ms)
    );
    CREATE TABLE suppressed_candidates (
        episode_id TEXT NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
        timestamp_ms INTEGER NOT NULL,
        reasons_json TEXT NOT NULL,
        suppressed_because TEXT NOT NULL,
        duplicate_of_ms INTEGER,
        PRIMARY KEY (episode_id, timestamp_ms)
    );
    CREATE TABLE scene_boundaries (
        id TEXT PRIMARY KEY,                       -- SCN-<src12>-t<ms>
        episode_id TEXT NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
        timestamp_ms INTEGER NOT NULL,
        score REAL NOT NULL
    );
    CREATE TABLE visual_changes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        episode_id TEXT NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
        start_ms INTEGER NOT NULL, settled_ms INTEGER NOT NULL,
        max_cell REAL NOT NULL, changed_cells INTEGER NOT NULL,
        colour_only INTEGER NOT NULL,
        bbox_json TEXT NOT NULL                    -- normalised [x0, y0, x1, y1]
    );
    CREATE TABLE segments (
        id TEXT PRIMARY KEY,                       -- SEG-<src12>-<n>
        episode_id TEXT NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
        seq INTEGER NOT NULL,
        start_ms INTEGER NOT NULL, end_ms INTEGER NOT NULL
    );
    CREATE TABLE alignments (
        episode_id TEXT NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
        frame_id TEXT NOT NULL,
        cue_id TEXT,
        relation TEXT NOT NULL CHECK (relation IN ('during', 'previous', 'next')),
        offset_ms INTEGER NOT NULL,
        segment_id TEXT
    );
    CREATE INDEX idx_align_frame ON alignments(frame_id);
    CREATE TABLE regions (
        id TEXT PRIMARY KEY,                       -- ROI-<src12>-t<ms>-<box6>
        episode_id TEXT NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
        frame_id TEXT,
        timestamp_ms INTEGER NOT NULL,
        box_json TEXT NOT NULL,                    -- normalised [x0, y0, x1, y1]
        upscale INTEGER NOT NULL,
        path TEXT NOT NULL, sha256 TEXT NOT NULL,
        width INTEGER NOT NULL, height INTEGER NOT NULL,
        created_at TEXT NOT NULL
    );
    CREATE TABLE reinspection_requests (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        episode_id TEXT NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
        requested_by TEXT NOT NULL,
        request_json TEXT NOT NULL,
        status TEXT NOT NULL,
        result_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL
    );
    CREATE TABLE ai_tasks (
        id TEXT PRIMARY KEY,
        episode_id TEXT REFERENCES episodes(id) ON DELETE CASCADE,
        kind TEXT NOT NULL,
        status TEXT NOT NULL,
        prompt_version TEXT NOT NULL,
        schema_version TEXT NOT NULL,
        input_fingerprint TEXT NOT NULL,
        package_path TEXT NOT NULL,
        attempts INTEGER NOT NULL DEFAULT 0,
        result_path TEXT,
        validation_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL
    );
    CREATE TABLE ai_calls (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        task_id TEXT NOT NULL REFERENCES ai_tasks(id) ON DELETE CASCADE,
        run_id INTEGER REFERENCES runs(id),
        started_at TEXT NOT NULL, finished_at TEXT,
        duration_ms INTEGER,
        exit_code INTEGER,
        is_error INTEGER,
        outcome TEXT NOT NULL,
        session_id TEXT,
        usage_json TEXT NOT NULL DEFAULT '{}'
    );
    CREATE TABLE issues (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        run_id INTEGER REFERENCES runs(id),
        episode_id TEXT,
        stage TEXT,
        severity TEXT NOT NULL CHECK (severity IN ('info', 'warning', 'error')),
        code TEXT NOT NULL,
        message TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    """,
    # v2: a subtitle edited in place gets a new row; the old row is kept for provenance but marked superseded.
    2: """
    ALTER TABLE source_files ADD COLUMN status TEXT NOT NULL DEFAULT 'active';
    CREATE INDEX source_files_path ON source_files(episode_id, kind, path);
    """,
}


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class StoreError(RuntimeError):
    pass


class ProjectStore:
    def __init__(self, path: Path):
        self.path = path
        self.conn = sqlite3.connect(str(path), isolation_level=None, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self._depth = 0

    # -- lifecycle -------------------------------------------------------
    @classmethod
    def create(cls, path: Path, name: str, uvle_version: str) -> "ProjectStore":
        if path.exists():
            raise StoreError(f"database already exists: {path}")
        store = cls(path)
        store.migrate()
        with store.transaction():
            store.conn.execute("INSERT INTO workspace(id, name, created_at, uvle_version) VALUES (1, ?, ?, ?)",
                               (name, now(), uvle_version))
        return store

    @classmethod
    def open(cls, path: Path) -> "ProjectStore":
        if not path.is_file():
            raise StoreError(f"no project database at {path}")
        store = cls(path)
        store.migrate()
        store.recover_interrupted()
        return store

    def close(self) -> None:
        self.conn.close()

    def schema_version(self) -> int:
        exists = self.conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='meta'").fetchone()
        if not exists:
            return 0
        row = self.conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        return int(row["value"]) if row else 0

    def migrate(self) -> None:
        current = self.schema_version()
        if current > SCHEMA_VERSION:
            raise StoreError(f"database schema {current} is newer than this UVLE ({SCHEMA_VERSION})")
        for version in range(current + 1, SCHEMA_VERSION + 1):
            with self.transaction():
                for statement in _split_sql(MIGRATIONS[version]):
                    self.conn.execute(statement)
                self.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', ?)",
                                  (str(version),))

    def recover_interrupted(self) -> int:
        with self.transaction():
            cursor = self.conn.execute(
                "UPDATE stages SET status='interrupted', finished_at=? WHERE status='running'", (now(),))
            self.conn.execute("UPDATE runs SET status='interrupted', finished_at=? WHERE status='running'", (now(),))
            self.conn.execute("UPDATE ai_tasks SET status='interrupted', updated_at=? WHERE status='running'", (now(),))
        return cursor.rowcount

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Re-entrant transaction: the outermost level commits or rolls back."""
        if self._depth == 0:
            self.conn.execute("BEGIN IMMEDIATE")
        self._depth += 1
        try:
            yield self.conn
        except BaseException:
            self._depth -= 1
            if self._depth == 0:
                self.conn.execute("ROLLBACK")
            raise
        else:
            self._depth -= 1
            if self._depth == 0:
                self.conn.execute("COMMIT")

    # -- helpers -----------------------------------------------------------
    def query(self, sql: str, params: tuple | dict = ()) -> list[sqlite3.Row]:
        return self.conn.execute(sql, params).fetchall()

    def one(self, sql: str, params: tuple | dict = ()) -> sqlite3.Row | None:
        return self.conn.execute(sql, params).fetchone()

    def workspace_name(self) -> str:
        row = self.one("SELECT name FROM workspace WHERE id=1")
        return row["name"] if row else "?"

    def register_config(self, fingerprint: str, config: dict) -> None:
        with self.transaction():
            self.conn.execute("INSERT OR IGNORE INTO config_fingerprints(fingerprint, config_json, first_seen) "
                              "VALUES (?, ?, ?)", (fingerprint, json.dumps(config, sort_keys=True), now()))

    def start_run(self, command: str, config_fingerprint: str, uvle_version: str) -> int:
        with self.transaction():
            cur = self.conn.execute("INSERT INTO runs(command, started_at, status, config_fingerprint, uvle_version) "
                                    "VALUES (?, ?, 'running', ?, ?)", (command, now(), config_fingerprint, uvle_version))
        return int(cur.lastrowid)

    def finish_run(self, run_id: int, status: str, summary: dict[str, Any]) -> None:
        with self.transaction():
            self.conn.execute("UPDATE runs SET status=?, finished_at=?, summary_json=? WHERE id=?",
                              (status, now(), json.dumps(summary, sort_keys=True, default=str), run_id))

    def issue(self, severity: str, code: str, message: str, *, run_id: int | None = None,
              episode_id: str | None = None, stage: str | None = None) -> None:
        with self.transaction():
            self.conn.execute("INSERT INTO issues(run_id, episode_id, stage, severity, code, message, created_at) "
                              "VALUES (?, ?, ?, ?, ?, ?, ?)", (run_id, episode_id, stage, severity, code, redact(message), now()))

    # -- stages ------------------------------------------------------------
    def stage(self, episode_id: str, stage: str) -> sqlite3.Row | None:
        return self.one("SELECT * FROM stages WHERE episode_id=? AND stage=?", (episode_id, stage))

    def set_stage(self, episode_id: str, stage: str, status: str, *, fingerprint: str | None = None,
                  run_id: int | None = None, detail: dict | None = None) -> None:
        if status not in STAGE_STATES:
            raise StoreError(f"invalid stage status {status}")
        stamp = now()
        with self.transaction():
            existing = self.stage(episode_id, stage)
            if existing is None:
                self.conn.execute(
                    "INSERT INTO stages(episode_id, stage, status, fingerprint, attempts, run_id, started_at, "
                    "finished_at, detail_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (episode_id, stage, status, fingerprint, 1 if status == "running" else 0, run_id,
                     stamp if status == "running" else None, None if status == "running" else stamp,
                     json.dumps(detail or {}, sort_keys=True, default=str)))
            else:
                attempts = existing["attempts"] + (1 if status == "running" else 0)
                self.conn.execute(
                    "UPDATE stages SET status=?, fingerprint=COALESCE(?, fingerprint), attempts=?, run_id=COALESCE(?, run_id), "
                    "started_at=CASE WHEN ?='running' THEN ? ELSE started_at END, "
                    "finished_at=CASE WHEN ?='running' THEN NULL ELSE ? END, "
                    "detail_json=CASE WHEN ? IS NULL THEN detail_json ELSE ? END "
                    "WHERE episode_id=? AND stage=?",
                    (status, fingerprint, attempts, run_id, status, stamp, status, stamp,
                     None if detail is None else 1, json.dumps(detail or {}, sort_keys=True, default=str),
                     episode_id, stage))

    def invalidate_stages(self, episode_id: str, stages: list[str]) -> None:
        with self.transaction():
            for stage in stages:
                self.conn.execute("UPDATE stages SET status='pending', fingerprint=NULL WHERE episode_id=? AND stage=?",
                                  (episode_id, stage))


def _split_sql(script: str) -> list[str]:
    # Migration SQL contains no string literals with '--' or ';', so comments can be stripped per line.
    lines = [line.split("--", 1)[0] for line in script.splitlines()]
    return [part.strip() for part in "\n".join(lines).split(";") if part.strip()]
