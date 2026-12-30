"""Persistent session budgets (V0.3.2). Every number is recomputed from ``session_invocations``: nothing lives only in
process memory, a restart never resets consumption, and a resume never replenishes it.

Each invocation is **reserved** atomically (``BEGIN IMMEDIATE``) before the Claude CLI starts, then **attempted**,
then **completed** or **failed**. A reservation that never started is **released** (it consumed nothing). An attempted
invocation whose outcome was not recorded (crash, kill, Ctrl+C during the call) is **unknown**: it counts as consumed
and is never repeated automatically.

Enforceable before a call (hard limits): calls, retries, reinspection calls, cancellation, expiry. Checked before a
call but known only afterwards (estimated limits): AI wall time (one call can overrun by up to
``ai.call_timeout_seconds``), disk growth (measured per task package after the call) and, under the
``estimated_limit`` token policy, per-category tokens (a conservative estimate is compared before the call; the
provider reports the real figure after it). UVLE cannot see the subscription's remaining quota and never claims to.
"""
from __future__ import annotations

import json
from typing import Any

from ..ai.runner import BudgetExceeded
from ..orchestration.store import ProjectStore, now

TOKEN_CATEGORIES = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")
DEFAULT_ESTIMATE = {"input_tokens": 50, "cache_creation_input_tokens": 60_000, "cache_read_input_tokens": 150_000,
                    "output_tokens": 20_000}
CONSUMED = ("reserved", "attempted", "completed", "failed", "unknown")


class SessionStop(BudgetExceeded):
    """Raised before an invocation would start. ``reason`` says which limit or condition stopped it."""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


def usage(store: ProjectStore, sid: str, budgets: dict | None = None) -> dict[str, Any]:
    rows = store.query("SELECT purpose, state, usage_json, wall_ms, disk_bytes FROM session_invocations WHERE "
                       "session_id=?", (sid,))
    by_state = {s: 0 for s in ("reserved", "attempted", "completed", "failed", "unknown", "released")}
    tokens = {k: 0 for k in TOKEN_CATEGORIES}
    retries = reinspection = wall = disk = 0
    for r in rows:
        by_state[r["state"]] += 1
        if r["state"] == "released":
            continue
        retries += r["purpose"] == "retry"
        reinspection += r["purpose"] == "reinspection"
        wall += r["wall_ms"] or 0
        disk += r["disk_bytes"] or 0
        u = json.loads(r["usage_json"] or "{}")
        for k in TOKEN_CATEGORIES:
            tokens[k] += int(u.get(k) or 0)
    consumed = sum(by_state[s] for s in CONSUMED)
    out = {"invocations": by_state, "calls_consumed": consumed, "retries_consumed": retries,
           "reinspection_consumed": reinspection, "ai_wall_ms": wall, "disk_bytes": disk,
           "reported_tokens": tokens}
    if budgets:
        out["remaining"] = {"calls": budgets["calls"] - consumed, "retries": budgets["retries"] - retries,
                            "reinspection_calls": budgets["reinspection_calls"] - reinspection,
                            "wall_seconds": round(budgets["wall_seconds"] - wall / 1000, 1),
                            "disk_bytes": budgets["disk_bytes"] - disk}
    return out


def estimate(store: ProjectStore, kind_hint: str, margin: float) -> dict[str, int]:
    """Conservative per-call estimate: the largest figure this workspace has recorded for calls of the same kind
    (or a fixed default), times the configured margin. An estimate, never a prediction of provider usage."""
    pattern = {"visual": "%-visual-%", "synthesis": "%-synthesis-%", "comprehension": "%-comprehension-%"}.get(
        kind_hint, "%")
    best = dict(DEFAULT_ESTIMATE)
    seen = False
    for r in store.query("SELECT usage_json FROM ai_calls WHERE task_id LIKE ? AND outcome='complete' "
                         "ORDER BY id DESC LIMIT 50", (pattern,)):
        u = (json.loads(r["usage_json"] or "{}").get("usage") or {}).get("usage") or {}
        if u:
            if not seen:
                best, seen = {k: 0 for k in TOKEN_CATEGORIES}, True
            for k in TOKEN_CATEGORIES:
                best[k] = max(best[k], int(u.get(k) or 0))
    return {k: int(v * margin) for k, v in best.items()} | {"_basis": "history" if seen else "default"}


def reserve(store: ProjectStore, sid: str, budgets: dict, *, episode_id: str, task_id: str, purpose: str,
            estimate_: dict) -> int:
    """Reserve one invocation, atomically, or raise :class:`SessionStop`."""
    with store.transaction():
        u = usage(store, sid, budgets)
        rem = u["remaining"]
        if rem["calls"] <= 0:
            raise SessionStop("calls", f"session call budget exhausted ({u['calls_consumed']}/{budgets['calls']})")
        if purpose == "retry" and rem["retries"] <= 0:
            raise SessionStop("retries", f"session retry budget exhausted ({budgets['retries']})")
        if purpose == "reinspection" and rem["reinspection_calls"] <= 0:
            raise SessionStop("reinspection", f"session reinspection budget exhausted "
                                              f"({budgets['reinspection_calls']})")
        if rem["wall_seconds"] <= 0:
            raise SessionStop("wall_time", "session AI time budget exhausted")
        if rem["disk_bytes"] <= 0:
            raise SessionStop("disk", "session disk budget exhausted")
        tok = budgets.get("tokens") or {}
        if tok.get("policy") == "estimated_limit":
            for k in TOKEN_CATEGORIES:
                limit = tok.get(k)
                if limit is not None and u["reported_tokens"][k] + estimate_.get(k, 0) > int(limit):
                    raise SessionStop("tokens", f"estimated {k} would exceed the session's estimated limit "
                                                f"({u['reported_tokens'][k]} reported + {estimate_.get(k, 0)} "
                                                f"estimated > {limit})")
        seq = store.one("SELECT COALESCE(MAX(seq), 0) + 1 FROM session_invocations WHERE session_id=?", (sid,))[0]
        cur = store.conn.execute(
            "INSERT INTO session_invocations(session_id, seq, episode_id, task_id, purpose, state, estimate_json, "
            "reserved_at) VALUES (?,?,?,?,?,'reserved',?,?)",
            (sid, seq, episode_id, task_id, purpose, json.dumps(estimate_), now()))
        return int(cur.lastrowid)


def mark(store: ProjectStore, inv: int, state: str, **fields: Any) -> None:
    sets, vals = ["state=?"], [state]
    if state == "attempted":
        sets.append("attempted_at=?")
        vals.append(now())
    if state in ("completed", "failed", "unknown", "released"):
        sets.append("finished_at=?")
        vals.append(now())
    for k, v in fields.items():
        sets.append(f"{k}=?")
        vals.append(json.dumps(v) if k in ("usage_json",) else v)
    with store.transaction():
        store.conn.execute(f"UPDATE session_invocations SET {', '.join(sets)} WHERE id=?", (*vals, inv))


def unresolved_unknown(store: ProjectStore, sid: str) -> list[dict]:
    return [dict(r) for r in store.query("SELECT * FROM session_invocations WHERE session_id=? AND state='unknown' "
                                         "AND resolution IS NULL ORDER BY seq", (sid,))]
