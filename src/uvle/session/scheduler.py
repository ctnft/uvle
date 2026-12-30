"""Session execution (V0.3.2, ADR-026): run, resume, dry run, recover.

Live AI stays **sequential**: one episode at a time, one invocation at a time, in manifest order. Nothing here starts
a model call unless the session is APPROVED (run) or resumable (resume), the caller passed the user's explicit
confirmation, the manifest still matches the workspace, the session has not expired, no invocation has an unknown
outcome, and the reservation fits the remaining budget. ``--yes`` confirms the person is supervising; it never
substitutes for any of those conditions.

Episode-level continuation policy (documented in review.py): a blocking review item with ``session`` scope stops the
session; an unverified transcript restricts that episode to visual work; any other blocking item skips that episode
and the session continues with the next, independent one. A per-run call cap (``ai.max_calls_per_run``) applies per
episode, exactly as in a supervised ``uvle learn run``.
"""
from __future__ import annotations

import errno
import json
import sqlite3
from typing import Any, Callable

from .. import __version__
from ..ai.runner import ClaudeCodeRunner
from ..collection import ledger, review
from ..learning.engine import LearningBlocked, LearningEngine
from ..orchestration.store import now
from ..util.filelock import FileLock, LockHeld, ai_lock_path, held, session_lock_path
from ..util.hashing import fingerprint
from ..util.redact import redact
from . import budget, model
from .model import SessionError
from .runner import SessionRunner

PHASES = ("visual", "synthesis", "comprehension")


def _checkpoint(store, sid: str, data: dict, *, entry: str | None = None, task: str | None = None) -> None:
    with store.transaction():
        store.conn.execute("UPDATE learning_sessions SET checkpoint_json=?, current_entry=?, current_task=?, "
                           "updated_at=? WHERE id=?",
                           (json.dumps(data, sort_keys=True, default=str), entry, task, now(), sid))


def _episode_ops(store, ep_id: str, approved: list[str]) -> tuple[list[str], str | None, list[dict]]:
    """Operations this episode may run now, a reason when none, and its blocking items."""
    blockers = review.blocking(store, ep_id)
    if any(review.CLASSES[b["class"]].scope == "session" for b in blockers):
        return [], "session_blocked", blockers
    allowed = list(approved)
    hard = []
    for b in blockers:
        if b["class"] == "transcript_not_verified":
            allowed = [o for o in allowed if o in ("visual", "followup")]
        elif b["class"] == "critical_coverage_gap" and "followup" in approved:
            continue            # the approved follow-up work is what resolves it
        else:
            hard.append(b)
    if hard:
        return [], "blocked_by_review", blockers
    if not allowed:
        return [], "no_approved_operation", blockers
    return allowed, None, blockers


def _phases_for(ops: list[str]) -> list[str | None]:
    wanted = [p for p in PHASES if p in ops or (p == "visual" and "followup" in ops)]
    return [None] if wanted == list(PHASES) else wanted


def preflight_checks(ws, sess: dict) -> list[str]:
    """Conditions that refuse execution before anything is changed."""
    out = []
    if model.is_expired(sess):
        out.append("the session expired")
    out += [f"scope: {p}" for p in model.scope_problems(ws, sess)]
    unknown = budget.unresolved_unknown(ws.store, sess["id"])
    if unknown:
        out.append(f"{len(unknown)} invocation(s) have an unknown outcome; resolve them with `uvle session recover` "
                   f"(seq {', '.join(str(u['seq']) for u in unknown)})")
    rem = budget.usage(ws.store, sess["id"], sess["manifest"]["budgets"])["remaining"]
    if rem["calls"] <= 0:
        out.append("the call budget is exhausted; an extension needs explicit approval (`uvle session extend`)")
    return out


def dry_run(ws, sid: str) -> dict[str, Any]:
    """What a run would do now. No runner is constructed and no process is started."""
    store = ws.store
    sess = model.load(store, sid)
    m = sess["manifest"]
    report: dict[str, Any] = {"session": sid, "state": sess["state"], "dry_run": True, "refusals": [],
                              "episodes": [], "budget": budget.usage(store, sid, m["budgets"]),
                              "note": "estimates only; no Claude Code process was started"}
    if sess["state"] not in ("APPROVED",) + model.RESUMABLE:
        report["refusals"].append(f"session is {sess['state']}: not runnable")
    report["refusals"] += preflight_checks(ws, sess)
    for b in m["episodes"]:
        ep = b["episode_id"]
        ops, why, blockers = _episode_ops(store, ep, m["operations"])
        row: dict[str, Any] = {"entry_id": b["entry_id"], "episode_id": ep, "operations": ops, "skip": why,
                               "blocking": [x["class"] for x in blockers]}
        try:
            eng = LearningEngine(ws, ep)
            state = eng.status()
            row["learning_complete"] = state["learning_complete"]
            row["estimate"] = state["estimate"]
        except (LearningBlocked, FileNotFoundError) as exc:
            row["skip"], row["error"] = "not_prepared", str(exc)
        report["episodes"].append(row)
    report["calls_minimum_estimate"] = sum((r.get("estimate") or {}).get("calls_minimum", 0)
                                           for r in report["episodes"] if not r.get("skip")
                                           and not r.get("learning_complete"))
    return report


def execute(ws, sid: str, *, confirmed: bool, resume: bool, make_runner: Callable[[int], ClaudeCodeRunner],
            log: Callable[[str], None] = lambda _m: None) -> dict[str, Any]:
    if not confirmed:
        raise SessionError("running a session makes model calls: pass --yes to confirm you are supervising it "
                           "(the confirmation is recorded; it does not replace the approval)")
    store = ws.store
    lock = FileLock(session_lock_path(store.path, sid))
    try:
        lock.acquire()
    except LockHeld as exc:
        raise SessionError("another process is running this session") from exc
    try:
        # Live AI is sequential per workspace: no other session, `learn run` or other model-call command may run
        # while this one does, so two processes can never run (or interleave) the same learning task.
        try:
            ai_hold = held(ai_lock_path(store.path)).__enter__()
        except LockHeld as exc:
            raise SessionError("another UVLE process is making model calls in this workspace; live AI is "
                               "sequential: wait for it to finish") from exc
        try:
            return _execute(ws, sid, resume=resume, make_runner=make_runner, log=log)
        finally:
            ai_hold.__exit__(None, None, None)
    finally:
        lock.release()


def _execute(ws, sid: str, *, resume: bool, make_runner, log) -> dict[str, Any]:
    store = ws.store
    sess = model.load(store, sid)
    if resume:
        if sess["state"] not in model.RESUMABLE:
            raise SessionError(f"session is {sess['state']}; resumable states: {', '.join(model.RESUMABLE)}"
                               + (" (an exhausted budget needs `uvle session extend --yes`)"
                                  if sess["state"] == "BUDGET_EXHAUSTED" else ""))
    elif sess["state"] != "APPROVED":
        raise SessionError(f"session is {sess['state']}; only an APPROVED session can be run "
                           f"(`uvle session resume` continues a paused one)")
    if model.is_expired(sess):
        model.transition(store, sid, "EXPIRED", kind="expired", reason="expiry passed before execution")
        raise SessionError("the session expired; create and approve a new session")
    problems = model.scope_problems(ws, sess)
    if problems:
        model.transition(store, sid, "VOID", kind="scope_changed", reason="; ".join(problems)[:500],
                         detail={"problems": problems})
        raise SessionError("the authorisation is void because the scope changed: " + "; ".join(problems))
    refusals = [r for r in preflight_checks(ws, sess)]
    if refusals:
        raise SessionError("; ".join(refusals))
    with store.transaction():
        model.record_approval(store, sess, "resume_confirmation" if resume else "execution_confirmation",
                              {"state_before": sess["state"]})
        model.transition(store, sid, "RUNNING", kind="resumed" if resume else "started", actor="user")
    sess = model.load(store, sid)
    m = sess["manifest"]
    margin = ws.config.get("session", "token_estimate_margin")
    caps = m["review_policy"]
    checkpoint = dict(sess["checkpoint"]) | {"episodes": dict(sess["checkpoint"].get("episodes") or {})}
    result: dict[str, Any] = {"session": sid, "episodes": []}
    final, reason = None, None
    current = None
    try:
        for b in m["episodes"]:
            current = b
            ep = b["episode_id"]
            row = _run_episode(ws, sess, b, make_runner=make_runner, margin=margin, log=log)
            result["episodes"].append(row)
            checkpoint["episodes"][b["entry_id"]] = {k: row.get(k) for k in ("status", "learning_complete",
                                                                               "calls", "skip", "at")}
            _checkpoint(store, sid, checkpoint, entry=b["entry_id"])
            if row.get("stop"):
                final, reason = row["stop"]
                break
            open_ep = len(review.items(store, episode_ids=[ep]))
            if open_ep > caps["max_open_items_per_episode"]:
                final, reason = "REVIEW_REQUIRED", f"{ep}: {open_ep} open review items exceed the per-episode cap"
                break
            open_all = len(review.items(store, episode_ids=[e["episode_id"] for e in m["episodes"]]))
            if open_all > caps["max_open_items_per_session"]:
                final, reason = "REVIEW_REQUIRED", f"{open_all} open review items exceed the per-session cap"
                break
        if final is None:
            learned = all(r.get("learning_complete") for r in result["episodes"])
            blocking = any(review.blocking(store, e["episode_id"]) for e in m["episodes"])
            final, reason = ("COMPLETED", None) if learned and not blocking else (
                "REVIEW_REQUIRED", "not every listed episode is learned, or blocking review items remain")
    except KeyboardInterrupt:
        final, reason = "INTERRUPTED", "interrupted by the user (Ctrl+C)"
    except sqlite3.OperationalError as exc:
        final, reason = "INTERRUPTED", f"database error: {redact(str(exc))[:300]}"
    except OSError as exc:
        if exc.errno == errno.ENOSPC:
            final, reason = "PAUSED", "disk full: free space, then resume"
        else:
            final, reason = "FAILED", f"{type(exc).__name__}: {redact(str(exc))[:300]}"
    except Exception as exc:  # noqa: BLE001 - recorded, never swallowed silently
        final, reason = "FAILED", f"{type(exc).__name__}: {redact(str(exc))[:300]}"
    finally:
        # Any reservation the interruption left behind never started: release it. Attempted ones were marked
        # unknown by the runner. Both are visible in `uvle session status`.
        with store.transaction():
            store.conn.execute("UPDATE session_invocations SET state='released', finished_at=? WHERE session_id=? "
                               "AND state='reserved'", (now(), sid))
        if final is None:
            final, reason = "INTERRUPTED", "process ended unexpectedly"
        state_now = store.one("SELECT state FROM learning_sessions WHERE id=?", (sid,))["state"]
        if state_now == "RUNNING":
            model.transition(store, sid, final, kind=final.lower(), reason=reason,
                             detail={"entry": current["entry_id"] if current else None})
        else:
            final = state_now           # cancelled by another command while running
        if current is not None and final != "COMPLETED":
            try:                        # best effort: the queue must show an unknown outcome or a failure
                _sync(ws, sess, current)
            except Exception:  # noqa: BLE001 - the stored state is authoritative; sync runs again on resume
                pass
    result["state"] = final
    result["reason"] = reason
    result["budget"] = budget.usage(store, sid, m["budgets"])
    return result


def _run_episode(ws, sess: dict, b: dict, *, make_runner, margin: float, log) -> dict[str, Any]:
    store, sid, m = ws.store, sess["id"], sess["manifest"]
    ep = b["episode_id"]
    row: dict[str, Any] = {"entry_id": b["entry_id"], "episode_id": ep, "calls": 0, "at": now()}
    try:
        engine = LearningEngine(ws, ep, log=log)
    except LearningBlocked as exc:
        row.update(status="skipped", skip="not_prepared", message=str(exc))
        return row
    skipped = [r for r in store.query("SELECT seq, resolution FROM session_invocations WHERE session_id=? AND "
                                      "episode_id=? AND resolution IS NOT NULL", (sid, ep))
               if json.loads(r["resolution"]).get("decision") == "skip_task"]
    if skipped:
        row.update(status="skipped", skip="skipped_by_user", learning_complete=False,
                   message=f"the user chose skip_task for invocation(s) {', '.join(str(r['seq']) for r in skipped)}")
        return row
    if engine.status()["learning_complete"]:
        row.update(status="complete", learning_complete=True, skip="already_learned")
        _sync(ws, sess, b)
        return row
    _sync(ws, sess, b)                  # decide from the current conditions, not from a stale queue
    ops, why, _ = _episode_ops(store, ep, m["operations"])
    if why == "session_blocked":
        row.update(status="skipped", skip=why, stop=("REVIEW_REQUIRED", f"{ep}: a session-scope blocking review "
                                                                         f"item is open"))
        return row
    if why:
        row.update(status="skipped", skip=why, learning_complete=False)
        return row
    rem = budget.usage(store, sid, m["budgets"])["remaining"]["calls"]
    if rem <= 0:
        row.update(status="not_started", learning_complete=False,
                   stop=("BUDGET_EXHAUSTED", "session call budget exhausted"))
        return row
    cap = min(ws.config.get("ai", "max_calls_per_run"), rem)
    inner = make_runner(cap)
    srunner = SessionRunner(inner, store, sess | {"manifest": m}, ep, margin)
    run_id = store.start_run(f"session {sid} {b['entry_id']}", fingerprint(ws.config.values), __version__)
    summaries = []
    status = "failed"
    try:
        for phase in _phases_for(ops):
            s = engine.run(srunner, run_id, only=phase)
            summaries.append(s)
            status = s["status"]
            if status not in ("complete", "incomplete"):
                break
    finally:
        store.finish_run(run_id, status, {"session": sid, "phases": summaries})
    row["calls"] = srunner.calls_made
    row["status"] = status
    row["messages"] = [msg for s in summaries for msg in s.get("messages", [])][:10]
    state = engine.status()
    row["learning_complete"] = state["learning_complete"]
    _sync(ws, sess, b)
    stop = srunner.stop
    if srunner.security or review.blocking(store, ep) and any(
            review.CLASSES[x["class"]].scope == "session" for x in review.blocking(store, ep)):
        row["stop"] = ("REVIEW_REQUIRED", "security signal or session-scope blocking item: "
                                          + "; ".join(srunner.security)[:300])
    elif srunner.usage_limit or status == "paused":
        row["stop"] = ("USAGE_LIMIT", "the provider reported a usage limit; resume after it resets")
    elif stop is not None:
        mapped = {"calls": "BUDGET_EXHAUSTED", "wall_time": "BUDGET_EXHAUSTED", "disk": "BUDGET_EXHAUSTED",
                  "tokens": "BUDGET_EXHAUSTED", "expired": "EXPIRED", "security": "REVIEW_REQUIRED"}
        if stop.reason in mapped:
            row["stop"] = (mapped[stop.reason], str(stop))
        elif stop.reason in ("retries", "reinspection", "operation", "run_cap"):
            row["skip"] = f"{stop.reason}_limit"      # this episode stops; independent episodes continue
            row["message"] = str(stop)
        elif stop.reason == "state":
            row["stop"] = ("CANCELLED", str(stop))    # changed by another command; final state re-read
    return row


def _sync(ws, sess: dict, b: dict) -> None:
    from ..collection.planner import summarise_episode
    summary = summarise_episode(ws, b["episode_id"])
    review.sync(ws, b["episode_id"], summary=summary, collection_id=sess["manifest"]["collection"]["id"],
                entry_id=b["entry_id"])
    try:
        ledger.rebuild(ws, b["episode_id"], report=LearningEngine(ws, b["episode_id"]).coverage_report())
    except (FileNotFoundError, LearningBlocked):
        pass


def recover(ws, sid: str, seq: int, decision: str, *, confirmed: bool, note: str = "") -> dict:
    """The user's decision on one invocation with an unknown outcome. ``retry_task`` lets the task run again on the
    next resume (consuming another call); ``skip_task`` leaves it for later. Either way the unknown invocation stays
    counted as consumed."""
    if not confirmed:
        raise SessionError("resolving an unknown outcome is the user's decision: pass --yes")
    if decision not in ("retry_task", "skip_task"):
        raise SessionError("decision is retry_task or skip_task")
    store = ws.store
    sess = model.load(store, sid)
    row = store.one("SELECT * FROM session_invocations WHERE session_id=? AND seq=?", (sid, seq))
    if row is None or row["state"] != "unknown":
        raise SessionError(f"invocation {seq} of {sid} has no unknown outcome")
    if row["resolution"]:
        raise SessionError(f"invocation {seq} was already resolved ({row['resolution']})")
    with store.transaction():
        store.conn.execute("UPDATE session_invocations SET resolution=? WHERE id=?",
                           (json.dumps({"decision": decision, "note": note, "at": now()}), row["id"]))
        model.record_approval(store, sess, "recovery_decision", {"seq": seq, "task_id": row["task_id"],
                                                                 "decision": decision, "note": note})
        model._event(store, sid, "recovery_decision", sess["state"], sess["state"], "user",
                     {"seq": seq, "decision": decision})
    from ..collection.planner import summarise_episode
    review.sync(ws, row["episode_id"], summary=summarise_episode(ws, row["episode_id"]),
                collection_id=sess["manifest"]["collection"]["id"],
                entry_id=next((b["entry_id"] for b in sess["manifest"]["episodes"]
                               if b["episode_id"] == row["episode_id"]), None))
    return dict(store.one("SELECT * FROM session_invocations WHERE id=?", (row["id"],)))
