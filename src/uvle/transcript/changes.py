"""Subtitle changes on disk: detection (read-only) and explicit application are separate operations (ADR-038).

``detect`` compares the registered subtitle files of an episode with the files on disk and describes the revision
that *would* be created. It writes nothing: no revision, no state, no file. ``apply`` registers exactly the content
named by a token ``SRC-id@new:<sha256 prefix>``; if the file changed again since it was listed, it is refused.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from ..util.hashing import sha256_file
from .revisions import RevisionError, current_revision, revision_cues
from .subtitles import parse_file

_TOKEN = re.compile(r"^(SRC-[0-9a-f]{12})@new:([0-9a-f]{12,64})$")


def detect(store, episode_id: str) -> list[dict[str, Any]]:
    out = []
    current = current_revision(store, episode_id)
    for row in store.query("SELECT id, path, sha256, size_bytes, mtime_ns FROM source_files WHERE episode_id=? AND "
                           "kind='subtitle' AND status='active' ORDER BY id", (episode_id,)):
        path = Path(row["path"])
        if not path.is_file():
            out.append({"episode_id": episode_id, "file": path.name, "change": "missing"})
            continue
        st = path.stat()
        if (st.st_size, st.st_mtime_ns) == (row["size_bytes"], row["mtime_ns"]):
            continue
        digest = sha256_file(path)
        if digest == row["sha256"]:
            continue
        known = store.one("SELECT r.revision FROM transcript_revisions r JOIN source_files f ON f.id=r.source_file_id "
                          "WHERE r.episode_id=? AND f.sha256=?", (episode_id, digest))
        item: dict[str, Any] = {"episode_id": episode_id, "file": path.name, "change": "content_changed",
                                "registered_sha256": row["sha256"], "disk_sha256": digest,
                                "returns_to_revision": known["revision"] if known else None,
                                "current_revision": current.revision if current else None,
                                "current_state": current.review_state if current else None,
                                "apply_token": f"{episode_id}@new:{digest[:12]}"}
        try:
            new = parse_file(path)
        except (OSError, ValueError) as exc:
            item["unreadable"] = str(exc)
        else:
            old = revision_cues(store, current.id) if current else []
            edits = []
            for i in range(max(len(old), len(new.cues))):
                a = old[i] if i < len(old) else None
                b = new.cues[i] if i < len(new.cues) else None
                if a and b and (a["text"], a["start_ms"], a["end_ms"]) == (b.text, b.start_ms, b.end_ms):
                    continue
                edits.append({"seq": i + 1, "old_text": a["text"] if a else None, "new_text": b.text if b else None,
                              "timing_changed": bool(a and b and (a["start_ms"], a["end_ms"]) !=
                                                     (b.start_ms, b.end_ms))})
            item |= {"cues_before": len(old), "cues_after": len(new.cues), "cues_changed": len(edits), "edits": edits}
        item["effect"] = ("applying registers this content as a new RAW revision; the current one stays stored as "
                          "REVISED, and transcript-dependent work of this episode is marked stale")
        out.append(item)
    return out


def apply(ws, tokens: list[str], *, confirmed: bool) -> dict[str, Any]:
    """Register exactly the listed contents. Every token is checked before anything is registered."""
    from ..orchestration.pipeline import tools_from
    from ..sources.manager import SourceManager
    if not confirmed:
        raise RevisionError("applying transcript changes registers new revisions: review `uvle collection changes` "
                            "and pass --yes")
    wanted: dict[str, str] = {}
    for tok in tokens:
        m = _TOKEN.fullmatch(tok.strip())
        if not m:
            raise RevisionError(f"bad token {tok!r}: expected SRC-<12 hex>@new:<sha256 prefix> from `collection changes`")
        wanted[m.group(1)] = m.group(2)
    for ep, sha in wanted.items():
        found = [c for c in detect(ws.store, ep) if c["change"] == "content_changed"]
        if not any(c["disk_sha256"].startswith(sha) for c in found):
            raise RevisionError(f"{ep}: the subtitle on disk is no longer the listed content; run `uvle collection "
                                "changes` again. Nothing was registered")
    manager = SourceManager(ws, tools_from(ws))
    done = []
    for ep in wanted:
        res = manager.refresh_subtitles(ep)
        cur = current_revision(ws.store, ep)
        done.append({"episode_id": ep, "new_revisions": res["new_revisions"], "revision": cur.revision,
                     "state": cur.review_state})
    return {"applied": done, "note": "new content is RAW: verify it yourself. Run `uvle collection prepare` to "
                                     "rebuild the transcript alignment (visual evidence is reused)."}


__all__ = ["detect", "apply"]
