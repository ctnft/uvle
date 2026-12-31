"""Deterministic collection refresh (no AI): review queue, chunk plans and the coverage ledger of every entry.
Shared by ``uvle collection refresh`` and the workflow coordinator."""
from __future__ import annotations

from typing import Any

from . import chunks, ledger, manifest as cm, planner, review


def refresh(ws, collection_id: str) -> dict[str, Any]:
    store = ws.store
    counts = {"entries": 0, "raised": 0, "cleared": 0, "superseded": 0, "chunks_added": 0}
    for e in cm.entries(store, collection_id):
        s = planner.summarise_episode(ws, e["episode_id"])
        c = review.sync(ws, e["episode_id"], summary=s, collection_id=collection_id, entry_id=e["id"])
        for k in ("raised", "cleared", "superseded"):
            counts[k] += c[k]
        plan_ = chunks.for_episode(ws, e["episode_id"])
        if plan_:
            counts["chunks_added"] += chunks.record_plan(store, e["episode_id"], e["source_sha256"], plan_)
        if s["prepared"]:
            from ..learning.engine import LearningBlocked, LearningEngine
            try:
                ledger.rebuild(ws, e["episode_id"], chunk_plan=plan_,
                               report=LearningEngine(ws, e["episode_id"]).coverage_report())
            except (LearningBlocked, FileNotFoundError):
                pass
        counts["entries"] += 1
    return counts
