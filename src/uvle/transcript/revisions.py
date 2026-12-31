"""Transcript revisions and the human review lifecycle (V0.3).

Policy (CLAUDE.md, ADR-015): semantic transcript correction is a human responsibility. UVLE validates
structure, encoding, timestamps and integrity, and may *report* suspected issues, but it never edits,
rewrites, paraphrases, translates or silently corrects a transcript, and never writes the original file.

States
  RAW             registered; no human verification claimed (the default for every new revision)
  HUMAN_REVIEW    the user has marked the revision as under review
  HUMAN_VERIFIED  the user explicitly confirmed it (``uvle transcript verify --yes``), and the file on
                  disk still had the revision's hash at that moment
  REVISED         replaced by a newer revision of the same subtitle; kept for provenance

Verification is never inferred from a file name, modification time or successful parsing.

A new revision (changed content hash) is registered with its cues snapshotted, so evidence that cites the
older revision's CUE IDs stays resolvable. Registration then invalidates transcript-dependent work only:
subtitle/alignment stages, learning stages that read the transcript (marked ``stale``), knowledge records
from the older revision (``needs_revalidation``) and their findings (``stale``). Visual learning stages,
frames and visual evidence are untouched.
"""

from __future__ import annotations

import difflib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..orchestration.store import ProjectStore, now
from ..util.hashing import sha256_file
from .subtitles import parse_file

STATES = ("RAW", "HUMAN_REVIEW", "HUMAN_VERIFIED", "REVISED")
# (from, to) transitions a user may request. REVISED is set by the system only.
USER_TRANSITIONS = {("RAW", "HUMAN_REVIEW"), ("RAW", "HUMAN_VERIFIED"), ("HUMAN_REVIEW", "HUMAN_VERIFIED"),
                    ("HUMAN_VERIFIED", "HUMAN_REVIEW"), ("HUMAN_REVIEW", "RAW")}


class RevisionError(ValueError):
    pass


def revision_cue_id(episode_id: str, short_id: str, seq: int) -> str:
    return f"CUE-{episode_id[4:]}-{short_id}-{seq:04d}"


@dataclass(frozen=True)
class Revision:
    id: int
    episode_id: str
    revision: int
    sha256: str
    short_id: str
    review_state: str
    cue_count: int
    source_file_id: int
    previous_revision_id: int | None
    file_status: str
    kind: str

    @classmethod
    def from_row(cls, row) -> "Revision":
        return cls(row["id"], row["episode_id"], row["revision"], row["sha256"], row["short_id"], row["review_state"],
                   row["cue_count"], row["source_file_id"], row["previous_revision_id"], row["file_status"],
                   row["kind"])


_SELECT = ("SELECT r.*, f.status AS file_status, f.kind AS kind, f.path AS path FROM transcript_revisions r "
           "JOIN source_files f ON f.id = r.source_file_id ")


def revisions(store: ProjectStore, episode_id: str) -> list[Revision]:
    return [Revision.from_row(r) for r in store.query(_SELECT + "WHERE r.episode_id=? ORDER BY r.revision",
                                                       (episode_id,))]


def get_revision(store: ProjectStore, episode_id: str, number: int) -> Revision:
    row = store.one(_SELECT + "WHERE r.episode_id=? AND r.revision=?", (episode_id, number))
    if row is None:
        raise RevisionError(f"episode {episode_id} has no transcript revision {number}")
    return Revision.from_row(row)


def current_revision(store: ProjectStore, episode_id: str) -> Revision | None:
    """The revision of the primary transcript in use (active sidecar first, then embedded)."""
    rows = store.query(_SELECT + "WHERE r.episode_id=? AND f.status='active' ORDER BY "
                       "CASE f.kind WHEN 'subtitle' THEN 0 ELSE 1 END, r.revision DESC", (episode_id,))
    return Revision.from_row(rows[0]) if rows else None


def revision_cues(store: ProjectStore, revision_id: int) -> list[dict]:
    return [dict(r) for r in store.query("SELECT * FROM transcript_revision_cues WHERE revision_id=? ORDER BY seq",
                                         (revision_id,))]


def find_cue(store: ProjectStore, cue_id: str) -> dict | None:
    """Resolve a CUE ID from any revision (current or historical)."""
    row = store.one("SELECT c.*, r.revision, r.review_state FROM transcript_revision_cues c JOIN transcript_revisions r "
                    "ON r.id = c.revision_id WHERE c.cue_id=?", (cue_id,))
    return dict(row) if row else None


def _event(store: ProjectStore, revision_id: int, from_state: str | None, to_state: str, actor: str,
           note: str) -> None:
    store.conn.execute("INSERT INTO transcript_review_events(revision_id, from_state, to_state, actor, note, created_at) "
                       "VALUES (?,?,?,?,?,?)", (revision_id, from_state, to_state, actor, note[:500], now()))


def register_revision(store: ProjectStore, episode_id: str, source_file_id: int, path: Path) -> int:
    """Create (or return) the revision for a subtitle file record and snapshot its cues. Read-only on ``path``."""
    existing = store.one("SELECT id FROM transcript_revisions WHERE source_file_id=?", (source_file_id,))
    if existing:
        return int(existing["id"])
    row = store.one("SELECT * FROM source_files WHERE id=?", (source_file_id,))
    parsed = parse_file(path)
    with store.transaction():
        number = (store.one("SELECT COALESCE(MAX(revision), 0) AS m FROM transcript_revisions WHERE episode_id=?",
                            (episode_id,))["m"] or 0) + 1
        previous = store.one("SELECT r.id FROM transcript_revisions r JOIN source_files f ON f.id = r.source_file_id "
                             "WHERE r.episode_id=? AND f.kind=? AND f.id<>? ORDER BY r.revision DESC LIMIT 1",
                             (episode_id, row["kind"], source_file_id))
        cur = store.conn.execute(
            "INSERT INTO transcript_revisions(episode_id, source_file_id, revision, sha256, short_id, cue_count, "
            "review_state, previous_revision_id, registered_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (episode_id, source_file_id, number, row["sha256"], row["short_id"], len(parsed.cues), "RAW",
             previous["id"] if previous else None, now()))
        rev_id = int(cur.lastrowid)
        for cue in parsed.cues:
            store.conn.execute("INSERT INTO transcript_revision_cues VALUES (?,?,?,?,?,?,?)",
                               (rev_id, cue.seq, revision_cue_id(episode_id, row["short_id"], cue.seq), cue.start_ms,
                                cue.end_ms, cue.text, cue.raw_text))
        _event(store, rev_id, None, "RAW", "system", f"registered revision {number} ({len(parsed.cues)} cues, "
                                                     f"{len(parsed.issues)} structural issue(s))")
    return rev_id


def apply_supersession(store: ProjectStore, episode_id: str) -> dict[str, int]:
    """After source_files status changes: mark revisions of superseded files REVISED and invalidate dependants.

    Returns counts of what was invalidated. Idempotent."""
    counts = {"revisions_revised": 0, "learning_stages_stale": 0, "knowledge_needs_revalidation": 0,
              "findings_stale": 0}
    current = current_revision(store, episode_id)
    with store.transaction():
        for r in store.query(_SELECT + "WHERE r.episode_id=? AND f.status='superseded' AND r.review_state<>'REVISED'",
                             (episode_id,)):
            store.conn.execute("UPDATE transcript_revisions SET review_state='REVISED' WHERE id=?", (r["id"],))
            _event(store, r["id"], r["review_state"], "REVISED", "system", "a newer revision of this subtitle "
                                                                            "was registered")
            counts["revisions_revised"] += 1
        if current is None:
            return counts
        cur = store.conn.execute(
            "UPDATE learning_stages SET status='stale', updated_at=? WHERE episode_id=? AND depends_on_transcript=1 "
            "AND status<>'stale' AND (transcript_revision_id IS NULL OR transcript_revision_id<>?)",
            (now(), episode_id, current.id))
        counts["learning_stages_stale"] = cur.rowcount
        for k in store.query("SELECT id, validation_status FROM knowledge_records WHERE episode_id=? AND "
                             "validation_status<>'needs_revalidation' AND (transcript_revision_id IS NULL OR "
                             "transcript_revision_id<>?)", (episode_id, current.id)):
            store.conn.execute("UPDATE knowledge_records SET validation_status='needs_revalidation', updated_at=? "
                               "WHERE id=?", (now(), k["id"]))
            store.conn.execute("INSERT INTO knowledge_status_history(knowledge_id, from_status, to_status, reason, "
                               "created_at) VALUES (?,?,?,?,?)",
                               (k["id"], k["validation_status"], "needs_revalidation",
                                f"transcript revision {current.revision} replaced the revision this record used", now()))
            counts["knowledge_needs_revalidation"] += 1
        cur = store.conn.execute("UPDATE findings SET status='stale' WHERE episode_id=? AND status='open' AND "
                                 "transcript_revision_id IS NOT NULL AND transcript_revision_id<>?",
                                 (episode_id, current.id))
        counts["findings_stale"] = cur.rowcount
    return counts


def set_state(store: ProjectStore, episode_id: str, number: int, to_state: str, *, confirmed: bool, note: str = "",
              path_check: bool = True) -> Revision:
    """User-requested review transition. HUMAN_VERIFIED needs ``confirmed`` and an unchanged file on disk."""
    if to_state not in STATES:
        raise RevisionError(f"unknown state {to_state}")
    rev = get_revision(store, episode_id, number)
    if rev.review_state == to_state:
        return rev
    if (rev.review_state, to_state) not in USER_TRANSITIONS:
        raise RevisionError(f"revision {number} is {rev.review_state}; {rev.review_state} -> {to_state} is not allowed"
                            + (" (it was replaced by a newer revision)" if rev.review_state == "REVISED" else ""))
    if to_state == "HUMAN_VERIFIED":
        if not confirmed:
            raise RevisionError("human verification must be confirmed explicitly: pass --yes after reviewing the "
                                "transcript yourself")
        if rev.file_status != "active":
            raise RevisionError(f"revision {number} is not the active subtitle file")
        from .assess import open_corrections
        marked = open_corrections(store, rev)
        if marked:
            raise RevisionError(f"you marked cue(s) {', '.join(map(str, marked[:20]))} of revision {number} as needing "
                                "correction: correct the subtitle file and `uvle transcript refresh`, or record a new "
                                "decision on those cues (`uvle transcript cue-review`)")
        if path_check:
            row = store.one("SELECT path, kind FROM source_files WHERE id=?", (rev.source_file_id,))
            path = Path(row["path"])
            if row["kind"] == "subtitle" and (not path.is_file() or sha256_file(path) != rev.sha256):
                raise RevisionError("the subtitle file on disk no longer matches this revision; run "
                                    "`uvle transcript refresh` first, then verify the new revision")
    with store.transaction():
        store.conn.execute("UPDATE transcript_revisions SET review_state=?, verified_at=? WHERE id=?",
                           (to_state, now() if to_state == "HUMAN_VERIFIED" else None, rev.id))
        _event(store, rev.id, rev.review_state, to_state, "user", note)
    return get_revision(store, episode_id, number)


def history(store: ProjectStore, revision_id: int) -> list[dict]:
    return [dict(r) for r in store.query("SELECT from_state, to_state, actor, note, created_at FROM "
                                         "transcript_review_events WHERE revision_id=? ORDER BY id", (revision_id,))]


def disk_status(store: ProjectStore, rev: Revision) -> str:
    row = store.one("SELECT path, kind, size_bytes, mtime_ns FROM source_files WHERE id=?", (rev.source_file_id,))
    if row["kind"] != "subtitle":
        return "derived"
    path = Path(row["path"])
    if not path.is_file():
        return "missing"
    st = path.stat()
    if st.st_size == row["size_bytes"] and st.st_mtime_ns == row["mtime_ns"]:
        return "unchanged"
    return "unchanged" if sha256_file(path) == rev.sha256 else "changed_on_disk"


# -- comparison ------------------------------------------------------------------------------------------
def _tokens(text: str) -> list[str]:
    return text.split()


def compare(store: ProjectStore, old: Revision, new: Revision) -> dict[str, Any]:
    """Deterministic cue-level comparison of two revisions. Reports differences; judges nothing."""
    a, b = revision_cues(store, old.id), revision_cues(store, new.id)
    changes = []
    timing_changed = text_changed = 0
    for i in range(max(len(a), len(b))):
        ca = a[i] if i < len(a) else None
        cb = b[i] if i < len(b) else None
        if ca and cb and (ca["start_ms"], ca["end_ms"]) == (cb["start_ms"], cb["end_ms"]) and ca["text"] == cb["text"]:
            continue
        entry: dict[str, Any] = {"seq": (ca or cb)["seq"], "old_cue_id": ca and ca["cue_id"],
                                 "new_cue_id": cb and cb["cue_id"], "old_text": ca and ca["text"],
                                 "new_text": cb and cb["text"]}
        if ca and cb:
            entry["timing_changed"] = (ca["start_ms"], ca["end_ms"]) != (cb["start_ms"], cb["end_ms"])
            entry["text_changed"] = ca["text"] != cb["text"]
            timing_changed += entry["timing_changed"]
            text_changed += entry["text_changed"]
            ops = difflib.SequenceMatcher(a=_tokens(ca["text"]), b=_tokens(cb["text"]), autojunk=False).get_opcodes()
            entry["token_edits"] = [{"op": op, "old": " ".join(_tokens(ca["text"])[i1:i2]),
                                     "new": " ".join(_tokens(cb["text"])[j1:j2])}
                                    for op, i1, i2, j1, j2 in ops if op != "equal"]
        else:
            entry["added" if cb else "removed"] = True
        changes.append(entry)
    return {"old_revision": old.revision, "new_revision": new.revision, "old_sha256": old.sha256,
            "new_sha256": new.sha256, "old_cues": len(a), "new_cues": len(b), "cues_changed": len(changes),
            "text_changed": text_changed, "timing_changed": timing_changed, "changes": changes}


__all__ = ["STATES", "Revision", "RevisionError", "revisions", "get_revision", "current_revision", "revision_cues",
           "find_cue", "register_revision", "apply_supersession", "set_state", "history", "disk_status", "compare",
           "revision_cue_id"]
