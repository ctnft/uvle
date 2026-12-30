"""Per-episode acceptance (V0.3.2): the user's own record that a technically learned episode is accepted at the
depth it achieved. Append-only; bound to the episode's learning fingerprint, so any later change to its learning
state makes the acceptance stale (the planner then no longer counts it). Acceptance is not validation: practical
validation stays ``not_validated`` and external verification ``not_verified`` (ADR-006, ADR-017).
"""
from __future__ import annotations

from ..orchestration.store import now
from . import depth, manifest, review
from .planner import summarise_episode


class AcceptanceError(RuntimeError):
    pass


def accept(ws, collection_ref: str, entry_ref: str, *, confirmed: bool, note: str = "") -> dict:
    if not confirmed:
        raise AcceptanceError("accepting an episode is the user's decision: pass --yes after reviewing it")
    store = ws.store
    col = manifest.get(store, collection_ref)
    entry = manifest.entry(store, col["id"], entry_ref)
    if entry["status"] != "active":
        raise AcceptanceError(f"entry {entry['id']} is {entry['status']}")
    summary = summarise_episode(ws, entry["episode_id"])
    if not summary["learning_complete"]:
        raise AcceptanceError("the episode is not technically learned: "
                              + "; ".join(summary.get("incomplete_because") or [summary.get("note", "incomplete")]))
    blockers = review.blocking(store, entry["episode_id"])
    if blockers:
        raise AcceptanceError(f"{len(blockers)} blocking review item(s) are open: "
                              + ", ".join(sorted({b['class'] for b in blockers})))
    level = depth.achieved(summary)
    with store.transaction():
        store.conn.execute("INSERT INTO episode_acceptances(entry_id, episode_id, learning_fingerprint, depth, note, "
                           "actor, created_at) VALUES (?,?,?,?,?,?,?)",
                           (entry["id"], entry["episode_id"], summary["learning_fingerprint"], level, note, "user",
                            now()))
        manifest._event(store, col["id"], "accepted", {"episode_id": entry["episode_id"], "depth": level},
                        entry_id=entry["id"])
    return {"entry_id": entry["id"], "episode_id": entry["episode_id"], "depth": level,
            "learning_fingerprint": summary["learning_fingerprint"], "practical_validation": "not_validated",
            "external_verification": "not_verified"}
