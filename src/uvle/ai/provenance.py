"""Model provenance (V0.3.2, ADR-030 amendment).

Every invocation records the model *requested* (``ai.model``; empty means the Claude Code CLI default, recorded as
``cli_default``) and the models the CLI *reported* using (the keys of its ``modelUsage`` output). The CLI can report
more than one model for one call (for example a small helper model next to the main one); all of them are kept, and
none is singled out by guessing. Calls recorded before this field existed fall back to their stored ``modelUsage``;
when neither is available the identity is ``unknown``, never inferred from configuration.

Provenance is informational. Changing ``ai.model`` deliberately does not invalidate accepted learning (ADR-030), but
outputs produced by different models are never treated as equivalent: collection planning reports the model sets per
episode and flags a mixed-model collection, so a later, explicit model-based re-evaluation can find them. Such a
re-evaluation adds new results; it never deletes or edits historical ones.
"""
from __future__ import annotations

import json
from typing import Any

UNKNOWN = "unknown"


def from_usage_json(raw: str | None) -> dict[str, Any]:
    """Requested and reported model identity of one ``ai_calls`` row."""
    try:
        meta = json.loads(raw or "{}")
    except ValueError:
        meta = {}
    usage = meta.get("usage") if isinstance(meta.get("usage"), dict) else {}
    reported = meta.get("models_reported")
    if reported is None and isinstance(usage.get("modelUsage"), dict):
        reported = sorted(str(k) for k in usage["modelUsage"])
    requested = meta.get("model_requested", UNKNOWN)
    return {"requested": requested if requested else UNKNOWN,
            "reported": sorted(reported) if reported else UNKNOWN}


def call_fields(requested_model: str, usage: dict[str, Any]) -> dict[str, Any]:
    """Fields the runner stores with each new call."""
    mu = usage.get("modelUsage") if isinstance(usage, dict) else None
    return {"model_requested": requested_model or "cli_default",
            "models_reported": sorted(str(k) for k in mu) if isinstance(mu, dict) and mu else None}


def for_task(store, task_id: str | None) -> dict[str, Any]:
    """Provenance of the latest completed call of a task (the call whose output was accepted), or unknown."""
    if not task_id:
        return {"requested": UNKNOWN, "reported": UNKNOWN, "ai_call_id": None}
    row = store.one("SELECT id, usage_json FROM ai_calls WHERE task_id=? AND outcome='complete' ORDER BY id DESC "
                    "LIMIT 1", (task_id,))
    if row is None:
        return {"requested": UNKNOWN, "reported": UNKNOWN, "ai_call_id": None}
    return from_usage_json(row["usage_json"]) | {"ai_call_id": row["id"]}


def for_episode(store, episode_id: str) -> dict[str, Any]:
    """Distinct model sets behind an episode's accepted (completed) calls."""
    sets: dict[str, int] = {}
    requested: set[str] = set()
    unknown = 0
    for row in store.query("SELECT c.usage_json FROM ai_calls c JOIN ai_tasks t ON t.id=c.task_id WHERE "
                           "t.episode_id=? AND c.outcome='complete'", (episode_id,)):
        p = from_usage_json(row["usage_json"])
        requested.add(p["requested"])
        if p["reported"] == UNKNOWN:
            unknown += 1
        else:
            key = "+".join(p["reported"])
            sets[key] = sets.get(key, 0) + 1
    return {"reported_model_sets": dict(sorted(sets.items())), "requested": sorted(requested),
            "calls_with_unknown_model": unknown}
