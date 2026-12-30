"""Learning-depth policy (V0.3.2), as defined in docs/SCALABLE_LEARNING_ARCHITECTURE.md §1.

Levels are scheduling policies; they never allow evidence to be dropped, and every level keeps the universal
requirements (a HUMAN_VERIFIED transcript for transcript-dependent work, CRITICAL coverage before "learned", grounding,
no invented evidence).

| Level | Name | V0.3.2 |
|---|---|---|
| 0 | Deterministic processing | available: preprocessing, indexing, chunks, ledger; no AI |
| 1 | Standard learning | available: the V0.3 visual, synthesis and comprehension passes (with their follow-ups) |
| 2 | Deep learning | **not implemented**: requested level 2 is reported as unavailable, never as achieved |
| 3 | Targeted reinspection (generalised) | **not implemented** as a level: the V0.3 reinspection follow-ups remain part of level 1 |

Independent practical validation is **not a depth level**: it is a separate dimension that stays ``not_validated``
until V0.5 provides real evidence (ADR-006, ADR-017).

The *achieved* depth is the highest level whose requirements are met by stored artifacts. A requested level above it is
reported as a shortfall; a requested level that is not implemented is reported as unavailable. A downgrade records an
event and keeps every artifact produced at the higher level.
"""
from __future__ import annotations

from dataclasses import dataclass

from ..orchestration.store import ProjectStore, now

POLICY_VERSION = "depth-policy-v1"


@dataclass(frozen=True)
class Level:
    number: int
    name: str
    available: bool
    uses_ai: bool
    note: str


LEVELS = {
    0: Level(0, "deterministic", True, False, "preprocessing, evidence manifest, chunks and coverage ledger"),
    1: Level(1, "standard", True, True, "V0.3 visual, synthesis and comprehension passes, with follow-ups"),
    2: Level(2, "deep", False, True, "not implemented in V0.3.2"),
    3: Level(3, "targeted_reinspection", False, True, "not implemented as a level in V0.3.2; V0.3 follow-ups "
                                                      "belong to level 1"),
}
PRACTICAL_VALIDATION = "not_validated"


class DepthError(RuntimeError):
    pass


def requested(collection: dict, entry: dict) -> tuple[int, str]:
    if entry.get("depth_override") is not None:
        return int(entry["depth_override"]), "episode_override"
    return int(collection["default_depth"]), "collection_default"


def achieved(summary: dict) -> int:
    """Highest level whose requirements are met: 0 when the episode is prepared, 1 when it is technically learned
    (every stage complete and no CRITICAL gap). Levels 2-3 cannot be achieved in V0.3.2."""
    if summary.get("learning_complete"):
        return 1
    if summary.get("prepared"):
        return 0
    return -1


def assess(collection: dict, entry: dict, summary: dict) -> dict:
    level, origin = requested(collection, entry)
    got = achieved(summary)
    info = LEVELS[level]
    return {"requested": level, "requested_from": origin, "requested_name": info.name,
            "requested_available": info.available, "achieved": got,
            "achieved_name": LEVELS[got].name if got >= 0 else "none",
            "shortfall": got < min(level, 1) if info.available else True,
            "unavailable": not info.available, "practical_validation": PRACTICAL_VALIDATION,
            "policy_version": POLICY_VERSION}


def ai_allowed(level: int) -> bool:
    """Whether a session may spend AI calls on an entry at this requested level."""
    return LEVELS[level].available and LEVELS[level].uses_ai


def set_level(store: ProjectStore, collection: dict, level: int, *, entry_id: str | None = None,
              reason: str = "") -> None:
    """Set the collection default or one entry's override. Unavailable levels may be requested (they are then
    reported as unavailable); nothing is deleted on a downgrade."""
    if level not in LEVELS:
        raise DepthError("depth levels are 0-3")
    with store.transaction():
        if entry_id is None:
            before = collection["default_depth"]
            store.conn.execute("UPDATE collections SET default_depth=? WHERE id=?", (level, collection["id"]))
        else:
            row = store.one("SELECT depth_override FROM collection_entries WHERE id=? AND collection_id=?",
                            (entry_id, collection["id"]))
            if row is None:
                raise DepthError(f"no entry {entry_id}")
            before = row["depth_override"]
            store.conn.execute("UPDATE collection_entries SET depth_override=? WHERE id=?", (level, entry_id))
        store.conn.execute("INSERT INTO depth_events(collection_id, entry_id, from_level, to_level, reason, actor, "
                           "created_at) VALUES (?,?,?,?,?,?,?)", (collection["id"], entry_id, before, level,
                                                                  reason, "user", now()))
