"""Persistent collection manifest (V0.3.2).

A collection is an ordered set of *entries*. An entry is the episode's stable identity inside the collection
(``CEP-…``); the episode it currently points to (``SRC-…``, derived from the video's SHA-256) is its current
*source revision*. Replacing a video adds a new source revision and marks the old one ``superseded``: the old episode,
its evidence and its learning history are kept (provenance is never deleted).

Ordering is explicit: entries keep the position the user gave them. A deterministic import rule may be chosen
(``given`` order, ``episode-number``, ``import`` queue order), but the order is never inferred from file names alone.

Duplicate detection distinguishes:

* **duplicate source**: the same video (same SHA-256), refused;
* **duplicate content**: a different file whose retained frames are largely byte-identical to another entry's
  (re-encoded copies share no bytes and are *not* detected; see the limitations in the V0.3.2 report);
* **related episodes**: distinct videos on similar topics, accepted as distinct entries.
"""
from __future__ import annotations

import json
import secrets
from dataclasses import dataclass
from typing import Any

from ..orchestration.store import ProjectStore, now

ORDER_RULES = ("given", "episode-number", "import")
DUPLICATE_CONTENT_SHARE = 0.9       # share of retained frames with identical bytes that marks a likely duplicate


class CollectionError(RuntimeError):
    """A collection operation was refused; nothing was changed."""


@dataclass(frozen=True)
class AddResult:
    entry_id: str
    episode_id: str
    position: int
    possible_duplicate_of: list[dict]


def _event(store: ProjectStore, collection_id: str, kind: str, detail: dict, *, entry_id: str | None = None,
           actor: str = "user") -> None:
    store.conn.execute("INSERT INTO collection_events(collection_id, entry_id, kind, actor, detail_json, created_at) "
                       "VALUES (?,?,?,?,?,?)", (collection_id, entry_id, kind, actor,
                                                json.dumps(detail, sort_keys=True), now()))


def create(store: ProjectStore, name: str, *, description: str = "", default_depth: int = 1) -> dict:
    if not name or len(name) > 80 or any(ch in name for ch in "/\\\0"):
        raise CollectionError("collection names are 1-80 characters without slashes")
    if store.one("SELECT 1 FROM collections WHERE name=?", (name,)):
        raise CollectionError(f"collection {name!r} already exists")
    if default_depth not in (0, 1, 2, 3):
        raise CollectionError("depth levels are 0-3")
    cid = f"COL-{secrets.token_hex(6)}"
    with store.transaction():
        store.conn.execute("INSERT INTO collections(id, name, description, default_depth, created_at) "
                           "VALUES (?,?,?,?,?)", (cid, name, description, default_depth, now()))
        _event(store, cid, "created", {"name": name, "default_depth": default_depth})
    return get(store, cid)


def get(store: ProjectStore, ref: str) -> dict:
    row = store.one("SELECT * FROM collections WHERE id=? OR name=?", (ref, ref))
    if row is None:
        raise CollectionError(f"no collection {ref!r}")
    return dict(row)


def entries(store: ProjectStore, collection_id: str, *, include_removed: bool = False) -> list[dict]:
    """Entries in collection order with their current source revision (one query)."""
    rows = store.query(
        "SELECT e.*, s.episode_id, s.source_sha256, s.revision AS source_revision FROM collection_entries e "
        "JOIN collection_entry_sources s ON s.entry_id = e.id AND s.status='current' WHERE e.collection_id=? "
        + ("" if include_removed else "AND e.status='active' ") + "ORDER BY e.position", (collection_id,))
    return [dict(r) for r in rows]


def entry(store: ProjectStore, collection_id: str, ref: str) -> dict:
    for e in entries(store, collection_id, include_removed=True):
        if ref in (e["id"], e["episode_id"]) or (ref.isdigit() and e["position"] == int(ref)):
            return e
    raise CollectionError(f"no entry {ref!r} in this collection")


def source_history(store: ProjectStore, entry_id: str) -> list[dict]:
    return [dict(r) for r in store.query("SELECT * FROM collection_entry_sources WHERE entry_id=? ORDER BY revision",
                                         (entry_id,))]


def _episode(store: ProjectStore, episode_id: str) -> Any:
    row = store.one("SELECT id, sha256, episode_number, display_name, queue_position FROM episodes WHERE id=?",
                    (episode_id,))
    if row is None:
        raise CollectionError(f"no registered episode {episode_id!r}: run `uvle import` first")
    return row


def _duplicate_source(store: ProjectStore, collection_id: str, sha: str) -> dict | None:
    row = store.one("SELECT e.id, e.position, s.status FROM collection_entry_sources s JOIN collection_entries e "
                    "ON e.id = s.entry_id WHERE e.collection_id=? AND s.source_sha256=?", (collection_id, sha))
    return dict(row) if row else None


def duplicate_content(store: ProjectStore, collection_id: str, episode_id: str) -> list[dict]:
    """Entries whose current episode shares most retained frame bytes with ``episode_id`` (one aggregate query).

    A limited heuristic (ADR-030 amendment): identical SHA-256 of retained frames at or above
    ``DUPLICATE_CONTENT_SHARE`` is a *possible* duplicate-content finding, not proof of semantic duplication. It does
    not detect re-encoded, resized, cropped or watermarked copies (their bytes differ), it is reported as a
    non-blocking review item only, and it never skips or shortens any learning work."""
    total = store.one("SELECT COUNT(DISTINCT sha256) FROM frames WHERE episode_id=? AND origin='selection'",
                      (episode_id,))[0]
    if not total:
        return []
    rows = store.query(
        "SELECT s.entry_id, f.episode_id, COUNT(DISTINCT f.sha256) AS shared FROM frames f "
        "JOIN collection_entry_sources s ON s.episode_id = f.episode_id AND s.status='current' "
        "JOIN collection_entries e ON e.id = s.entry_id AND e.collection_id=? AND e.status='active' "
        "WHERE f.episode_id<>? AND f.sha256 IN (SELECT sha256 FROM frames WHERE episode_id=? AND origin='selection') "
        "GROUP BY s.entry_id, f.episode_id", (collection_id, episode_id, episode_id))
    return [{"entry_id": r["entry_id"], "episode_id": r["episode_id"], "shared_frames": r["shared"],
             "share": round(r["shared"] / total, 3)} for r in rows if r["shared"] / total >= DUPLICATE_CONTENT_SHARE]


def order(store: ProjectStore, episode_ids: list[str], rule: str) -> list[str]:
    """Apply a deterministic import rule. ``episode-number`` needs a distinct number on every episode."""
    if rule not in ORDER_RULES:
        raise CollectionError(f"unknown order rule {rule!r}; known: {', '.join(ORDER_RULES)}")
    if len(set(episode_ids)) != len(episode_ids):
        raise CollectionError("an episode is listed twice")
    rows = {e: _episode(store, e) for e in episode_ids}
    if rule == "given":
        return list(episode_ids)
    if rule == "import":
        return sorted(episode_ids, key=lambda e: (rows[e]["queue_position"], e))
    numbers = [rows[e]["episode_number"] for e in episode_ids]
    if any(n is None for n in numbers) or len(set(numbers)) != len(numbers):
        raise CollectionError("`episode-number` ordering needs a distinct episode number on every episode; give "
                              "the order explicitly instead")
    return sorted(episode_ids, key=lambda e: rows[e]["episode_number"])


def add(store: ProjectStore, collection_id: str, episode_ids: list[str], *, rule: str = "given",
        position: int | None = None, label: str = "") -> list[AddResult]:
    """Append episodes (or insert the first at ``position`` if it is free). Adding never touches other entries, so
    completed unrelated episodes stay valid. A listed duplicate source refuses the whole call."""
    ordered = order(store, episode_ids, rule)
    for ep in ordered:
        dup = _duplicate_source(store, collection_id, _episode(store, ep)["sha256"])
        if dup:
            raise CollectionError(f"{ep} is already in this collection as entry {dup['id']} (position "
                                  f"{dup['position']}, {dup['status']} source): duplicate source")
    results = []
    with store.transaction():
        nxt = store.one("SELECT COALESCE(MAX(position), 0) + 1 FROM collection_entries WHERE collection_id=?",
                        (collection_id,))[0]
        for i, ep in enumerate(ordered):
            row = _episode(store, ep)
            pos = position if (position is not None and i == 0) else nxt
            if store.one("SELECT 1 FROM collection_entries WHERE collection_id=? AND position=?",
                         (collection_id, pos)):
                raise CollectionError(f"position {pos} is taken")
            nxt = max(nxt, pos) + 1
            eid = f"CEP-{secrets.token_hex(6)}"
            stamp = now()
            store.conn.execute("INSERT INTO collection_entries(id, collection_id, position, label, episode_number, "
                               "created_at) VALUES (?,?,?,?,?,?)",
                               (eid, collection_id, pos, label or row["display_name"], row["episode_number"], stamp))
            store.conn.execute("INSERT INTO collection_entry_sources(entry_id, revision, episode_id, source_sha256, "
                               "status, reason, recorded_at) VALUES (?,?,?,?,?,?,?)",
                               (eid, 1, ep, row["sha256"], "current", "added", stamp))
            dups = duplicate_content(store, collection_id, ep)
            _event(store, collection_id, "entry_added", {"episode_id": ep, "position": pos, "rule": rule,
                                                          "possible_duplicate_content": dups}, entry_id=eid)
            results.append(AddResult(eid, ep, pos, dups))
    return results


def replace_source(store: ProjectStore, collection_id: str, entry_ref: str, new_episode_id: str, reason: str) -> dict:
    """A new source revision for an entry (e.g. a corrected re-upload). The previous episode and everything learned
    from it stay in the workspace as history; only the entry's current pointer moves."""
    e = entry(store, collection_id, entry_ref)
    new = _episode(store, new_episode_id)
    if new["id"] == e["episode_id"]:
        raise CollectionError("this is already the entry's current source")
    dup = _duplicate_source(store, collection_id, new["sha256"])
    if dup:
        raise CollectionError(f"{new_episode_id} is already a source of entry {dup['id']}: duplicate source")
    if not reason.strip():
        raise CollectionError("give the reason for the new source revision")
    with store.transaction():
        stamp = now()
        store.conn.execute("UPDATE collection_entry_sources SET status='superseded' WHERE entry_id=? AND "
                           "status='current'", (e["id"],))
        store.conn.execute("INSERT INTO collection_entry_sources(entry_id, revision, episode_id, source_sha256, status, "
                           "reason, recorded_at) VALUES (?,?,?,?,?,?,?)",
                           (e["id"], e["source_revision"] + 1, new["id"], new["sha256"], "current", reason, stamp))
        _event(store, collection_id, "source_replaced", {"from": e["episode_id"], "to": new["id"],
                                                         "revision": e["source_revision"] + 1, "reason": reason},
               entry_id=e["id"])
    return entry(store, collection_id, e["id"])


def remove(store: ProjectStore, collection_id: str, entry_ref: str, reason: str) -> None:
    """Remove an entry from the collection's active set. Nothing is deleted; the entry and its history stay."""
    e = entry(store, collection_id, entry_ref)
    with store.transaction():
        store.conn.execute("UPDATE collection_entries SET status='removed' WHERE id=?", (e["id"],))
        _event(store, collection_id, "entry_removed", {"reason": reason}, entry_id=e["id"])


def events(store: ProjectStore, collection_id: str, limit: int = 50) -> list[dict]:
    return [dict(r) for r in store.query("SELECT * FROM collection_events WHERE collection_id=? ORDER BY id DESC "
                                         "LIMIT ?", (collection_id, limit))]
