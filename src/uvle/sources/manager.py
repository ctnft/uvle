"""Source registration: local videos and subtitles, read-only.

* Episode ID = ``SRC-`` + first 12 hex of the video's SHA-256: stable across re-imports,
  renames and machines; identical content is detected as a duplicate.
* Subtitles are matched by literal, NFC-normalised, case-insensitive stem comparison in
  the video's own directory: ``<stem>.srt``, ``<stem>.<lang>.vtt``, ... No glob patterns,
  so brackets, emoji and spaces are safe.
* Ownership/licence of user-supplied videos is deliberately not evaluated (private use, ADR-011).
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from ..orchestration.store import now
from ..preprocess.media import MediaError, Tools, probe
from ..transcript.revisions import apply_supersession, register_revision
from ..util.hashing import sha256_file
from ..util.paths import display_name, match_key
from ..workspace import Workspace

_EPISODE_NUMBER = re.compile(r"(?i)(?:^|[^a-z])(?:ep|eps|episode|episod)[\s._#-]*(\d{1,4})(?!\d)")
_LANG_TAG = re.compile(r"^[A-Za-z]{2,3}(?:[-_][A-Za-z0-9]{2,8})?$")


@dataclass
class ImportOutcome:
    path: str
    status: str                    # imported | duplicate | updated | failed
    episode_id: str | None = None
    subtitles: list[str] = field(default_factory=list)
    message: str = ""


@dataclass
class ImportReport:
    outcomes: list[ImportOutcome] = field(default_factory=list)
    orphan_subtitles: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)

    def counts(self) -> dict[str, int]:
        result: dict[str, int] = {}
        for outcome in self.outcomes:
            result[outcome.status] = result.get(outcome.status, 0) + 1
        return result


def episode_number(name: str) -> int | None:
    match = _EPISODE_NUMBER.search(name)
    return int(match.group(1)) if match else None


def subtitle_language(video: Path, subtitle: Path) -> str | None:
    """'name.id.srt' -> 'id'; 'name.srt' -> None."""
    video_key, sub_stem = match_key(video.stem), match_key(subtitle.stem)
    if sub_stem == video_key:
        return None
    suffix = subtitle.stem[len(video.stem) + 1:] if len(subtitle.stem) > len(video.stem) else ""
    return suffix if _LANG_TAG.fullmatch(suffix) else None


def match_subtitles(video: Path, siblings: list[Path], subtitle_exts: set[str]) -> list[Path]:
    key = match_key(video.stem)
    matched = []
    for candidate in siblings:
        if candidate.suffix.lower() not in subtitle_exts or not candidate.is_file():
            continue
        stem = match_key(candidate.stem)
        if stem == key:
            matched.append(candidate)
        elif stem.startswith(key + ".") and _LANG_TAG.fullmatch(stem[len(key) + 1:]):
            matched.append(candidate)
    return sorted(matched, key=lambda p: (len(p.name), p.name))


def discover(paths: list[Path], recursive: bool, video_exts: set[str], subtitle_exts: set[str],
             exclude: list[Path]) -> tuple[list[Path], list[Path], list[Path]]:
    """Return (videos, subtitles, skipped) in deterministic order."""
    videos, subtitles, skipped = [], [], []
    excluded = [e.resolve() for e in exclude]
    for given in paths:
        given = Path(given)
        if given.is_file():
            items = [given]
        elif given.is_dir():
            if recursive:
                items = []
                for dirpath, dirnames, filenames in os.walk(given):
                    current = Path(dirpath).resolve()
                    dirnames[:] = sorted(d for d in dirnames
                                         if not any(_inside(current / d, e) for e in excluded))
                    items.extend(Path(dirpath) / f for f in sorted(filenames))
            else:
                items = sorted(p for p in given.iterdir() if p.is_file())
        else:
            skipped.append(given)
            continue
        for item in items:
            if any(_inside(item.resolve(), e) for e in excluded):
                continue
            suffix = item.suffix.lower()
            if suffix in video_exts:
                videos.append(item)
            elif suffix in subtitle_exts:
                subtitles.append(item)
    return _unique(videos), _unique(subtitles), skipped


def _inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _unique(items: list[Path]) -> list[Path]:
    seen, result = set(), []
    for item in items:
        key = os.path.normcase(str(item.resolve()))
        if key not in seen:
            seen.add(key)
            result.append(item)
    return result


class SourceManager:
    def __init__(self, workspace: Workspace, tools: Tools):
        self.ws = workspace
        self.tools = tools
        self.video_exts = set(workspace.config.get("sources", "video_extensions"))
        self.subtitle_exts = set(workspace.config.get("sources", "subtitle_extensions"))

    def import_paths(self, paths: list[Path], recursive: bool = False) -> ImportReport:
        report = ImportReport()
        videos, subtitles, skipped = discover(paths, recursive, self.video_exts, self.subtitle_exts,
                                              exclude=[self.ws.root])
        report.skipped = [str(p) for p in skipped]
        used_subtitles: set[str] = set()
        explicit_subs = [s for s in subtitles if any(Path(p).is_file() and Path(p).resolve() == s.resolve()
                                                     for p in paths)]
        for video in videos:
            siblings = list(video.parent.iterdir())
            subs = match_subtitles(video, siblings, self.subtitle_exts)
            outcome = self.register(video, subs)
            report.outcomes.append(outcome)
            used_subtitles.update(os.path.normcase(str(s.resolve())) for s in subs)
        for sub in subtitles:
            if os.path.normcase(str(sub.resolve())) not in used_subtitles:
                report.orphan_subtitles.append(str(sub))
        for sub in explicit_subs:
            if os.path.normcase(str(sub.resolve())) not in used_subtitles:
                self.ws.store.issue("warning", "ORPHAN_SUBTITLE", f"no matching video for {sub.name}")
        return report

    def register(self, video: Path, subtitles: list[Path]) -> ImportOutcome:
        video = video.resolve()
        try:
            stat = video.stat()
            digest = sha256_file(video)
        except OSError as exc:
            return ImportOutcome(str(video), "failed", message=f"cannot read: {exc}")
        episode_id = f"SRC-{digest[:12]}"
        store = self.ws.store
        existing = store.one("SELECT id FROM episodes WHERE sha256=?", (digest,))
        if existing is None:
            try:
                info = probe(self.tools, video)
            except MediaError as exc:
                return ImportOutcome(str(video), "failed", message=str(exc))
            position = (store.one("SELECT COALESCE(MAX(queue_position), 0) AS m FROM episodes")["m"] or 0) + 1
            with store.transaction():
                store.conn.execute(
                    "INSERT INTO episodes(id, sha256, display_name, episode_number, size_bytes, duration_seconds, "
                    "width, height, fps, video_codec, audio_codec, has_audio, embedded_subtitle_streams, probe_json, "
                    "queue_position, imported_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (episode_id, digest, display_name(video), episode_number(video.stem), stat.st_size,
                     info.duration_seconds, info.width, info.height, info.fps, info.video_codec, info.audio_codec,
                     int(info.has_audio), len(info.subtitle_streams), json.dumps(info.raw), position, now()))
                self._add_file(episode_id, "video", video, digest, stat)
            status = "imported"
        else:
            with store.transaction():
                known = store.one("SELECT 1 FROM source_files WHERE episode_id=? AND kind='video' AND path=?",
                                  (episode_id, str(video)))
                if known is None and not self._relocate(episode_id, "video", video, digest, stat):
                    self._add_file(episode_id, "video", video, digest, stat)   # same content, new location
            status = "duplicate"
        added = self._register_subtitles(episode_id, video, subtitles)
        if status == "duplicate" and added:
            status = "updated"
        message = "" if status != "duplicate" else f"already imported as {episode_id}"
        return ImportOutcome(str(video), status, episode_id, [s.name for s in subtitles], message)

    def _register_subtitles(self, episode_id: str, video: Path | None, subtitles: list[Path]) -> list[str]:
        """Register subtitle files (new content = new transcript revision). Originals are only read."""
        store = self.ws.store
        added, changed = [], False
        for sub in subtitles:
            sub = sub.resolve()
            sub_digest = sha256_file(sub)
            with store.transaction():
                exists = store.one("SELECT id, status FROM source_files WHERE episode_id=? AND kind='subtitle' AND "
                                   "sha256=?", (episode_id, sub_digest))
                # Same path, other content: the other record no longer describes the file on disk.
                cur = store.conn.execute("UPDATE source_files SET status='superseded' WHERE episode_id=? AND "
                                         "kind='subtitle' AND path=? AND sha256<>? AND status='active'",
                                         (episode_id, str(sub), sub_digest))
                changed |= cur.rowcount > 0
                if exists is None:
                    language = subtitle_language(video, sub) if video else None
                    self._add_file(episode_id, "subtitle", sub, sub_digest, sub.stat(), language=language,
                                   fmt=sub.suffix.lower().lstrip("."))
                    added.append(sub.name)
                    changed = True
                elif exists["status"] != "active":
                    store.conn.execute("UPDATE source_files SET status='active', size_bytes=?, mtime_ns=? WHERE id=?",
                                       (sub.stat().st_size, sub.stat().st_mtime_ns, exists["id"]))
                    changed = True
                else:
                    self._relocate(episode_id, "subtitle", sub, sub_digest, sub.stat())
            row = store.one("SELECT id FROM source_files WHERE episode_id=? AND kind='subtitle' AND sha256=?",
                            (episode_id, sub_digest))
            rev_id = register_revision(store, episode_id, row["id"], sub)
            if exists is not None and exists["status"] != "active":
                # Content returned to an earlier revision: verification must be confirmed again.
                rev = store.one("SELECT review_state FROM transcript_revisions WHERE id=?", (rev_id,))
                with store.transaction():
                    store.conn.execute("UPDATE transcript_revisions SET review_state='RAW', verified_at=NULL "
                                       "WHERE id=?", (rev_id,))
                    store.conn.execute("INSERT INTO transcript_review_events(revision_id, from_state, to_state, actor, "
                                       "note, created_at) VALUES (?,?,?,?,?,?)",
                                       (rev_id, rev["review_state"], "RAW", "system",
                                        "the file content returned to this revision; review again", now()))
                added.append(sub.name)
        if changed:
            store.invalidate_stages(episode_id, ["subtitles", "align"])
            apply_supersession(store, episode_id)
        return added

    def refresh_subtitles(self, episode_id: str) -> dict:
        """Re-hash the registered subtitle files of an episode and register any changed content as a new
        revision. The files are only read; nothing is written to them."""
        paths, missing = [], []
        for row in self.ws.store.query("SELECT DISTINCT path FROM source_files WHERE episode_id=? AND kind='subtitle' "
                                       "AND status='active'", (episode_id,)):
            path = Path(row["path"])
            (paths if path.is_file() else missing).append(path)
        before = self.ws.store.one("SELECT COUNT(*) FROM transcript_revisions WHERE episode_id=?", (episode_id,))[0]
        added = self._register_subtitles(episode_id, None, paths)
        after = [dict(r) for r in self.ws.store.query("SELECT revision, sha256, review_state FROM transcript_revisions "
                                                        "WHERE episode_id=? ORDER BY revision", (episode_id,))]
        return {"checked": [p.name for p in paths], "missing": [p.name for p in missing], "changed": added,
                "new_revisions": len(after) - before, "revisions": after}

    def _relocate(self, episode_id: str, kind: str, path: Path, digest: str, stat: os.stat_result) -> bool:
        """The same content (sha256) found at a new path while every recorded location of it is gone: the file was
        moved. Only the record's location is updated; content identity, revisions and stage results are unchanged.
        Called inside a transaction. Returns True if a record was moved."""
        store = self.ws.store
        rows = store.query("SELECT id, path FROM source_files WHERE episode_id=? AND kind=? AND sha256=?",
                           (episode_id, kind, digest))
        if not rows or any(r["path"] == str(path) or Path(r["path"]).is_file() for r in rows):
            return False
        store.conn.execute("UPDATE source_files SET path=?, size_bytes=?, mtime_ns=? WHERE id=?",
                           (str(path), stat.st_size, stat.st_mtime_ns, rows[0]["id"]))
        return True

    def _add_file(self, episode_id: str, kind: str, path: Path, digest: str, stat: os.stat_result,
                  language: str | None = None, fmt: str | None = None) -> None:
        self.ws.store.conn.execute(
            "INSERT OR IGNORE INTO source_files(episode_id, kind, path, sha256, size_bytes, mtime_ns, language, format, "
            "short_id, registered_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (episode_id, kind, str(path), digest, stat.st_size, stat.st_mtime_ns, language, fmt, digest[:6], now()))

    def verify_unchanged(self, episode_id: str) -> list[str]:
        """Return problems if any registered original changed or vanished (originals are never written)."""
        problems = []
        for row in self.ws.store.query("SELECT kind, path, sha256, size_bytes, mtime_ns FROM source_files "
                                       "WHERE episode_id=? AND kind IN ('video','subtitle') AND status='active'",
                                       (episode_id,)):
            path = Path(row["path"])
            if not path.is_file():
                problems.append(f"{row['kind']} missing: {path.name}")
                continue
            stat = path.stat()
            if stat.st_size != row["size_bytes"] or stat.st_mtime_ns != row["mtime_ns"]:
                if sha256_file(path) != row["sha256"]:
                    problems.append(f"{row['kind']} content changed: {path.name}")
        return problems


def active_video_path(workspace: Workspace, episode_id: str) -> Path:
    """First registered location of the episode's video that still exists with the recorded hash size."""
    for row in workspace.store.query("SELECT path, size_bytes FROM source_files WHERE episode_id=? AND kind='video' "
                                     "ORDER BY id", (episode_id,)):
        path = Path(row["path"])
        if path.is_file() and path.stat().st_size == row["size_bytes"]:
            return path
    raise FileNotFoundError(f"no available source video for {episode_id}")
