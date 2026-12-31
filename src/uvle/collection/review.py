"""Collection-level review queue (V0.3.2, ADR-026 §3.7, SCALABLE_LEARNING_ARCHITECTURE §3).

Items are derived deterministically from stored state by :func:`sync` and kept in ``review_items`` with an
append-only history in ``review_events``. Whether an item blocks is decided by the fixed class policy below, never by
a session manifest, a count, or time.

* An item is **raised** when its condition is found, and **cleared** (by the system, with the evidence) only when the
  condition no longer holds because the real action happened, e.g. the user verified the transcript, or a
  reinspection inspected the frame. Clearing is not a decision, and a blocking item is never downgraded to keep work
  running.
* An item is **decided** only by the user (``uvle review decide … --yes``), or by an existing human path whose
  record it links to (a human adjudication of that exact subject). Original automated results are never edited.
* An item is **superseded** when its subject no longer exists in the current state (a new transcript revision, a
  re-run). It is kept for history.

Continuation policy: a blocking item with scope ``session`` stops the whole session. Every other scope (``episode``,
``episode_transcript``, ``task``, ``subject``) blocks only that episode's dependent work: unrelated approved episodes
continue, and they never consume the blocked episode's knowledge (cross-episode use does not exist before V0.4; when
it does, eligibility below is the gate).
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..learning import adjudication, provisional
from ..orchestration.store import ProjectStore, now
from ..util.hashing import fingerprint

POLICY_VERSION = "review-policy-v1"


@dataclass(frozen=True)
class ReviewClass:
    blocking: bool
    scope: str                       # session | episode | episode_transcript | task | subject | entry
    priority: int                    # lower first
    decisions: tuple[str, ...]       # allowed user decisions; empty = resolved only by the real action
    decision_unblocks: bool = False  # a recorded decision lets dependent work continue


CLASSES: dict[str, ReviewClass] = {
    # -- blocking ---------------------------------------------------------------------------------------------
    # Derived from the stored record of a session call (a permission denial, a read outside the task directory).
    # The record is history, so the condition never clears by itself: the user records that it was investigated.
    "security_violation": ReviewClass(True, "session", 0, ("investigated",), True),
    "unauthorized_scope_change": ReviewClass(True, "session", 1, ()),
    "unknown_invocation_outcome": ReviewClass(True, "session", 2, ()),          # `uvle session recover`
    "evidence_integrity_failure": ReviewClass(True, "episode", 3, ()),          # `uvle preprocess`
    "transcript_not_verified": ReviewClass(True, "episode_transcript", 4, ()),  # `uvle transcript verify --yes`
    "critical_coverage_gap": ReviewClass(True, "episode", 5, ()),               # reinspection / follow-ups
    "invalid_task_output": ReviewClass(True, "task", 6, ("acknowledge_failure",), True),
    "resource_limited_extraction": ReviewClass(True, "episode", 7,
                                               ("accept_reduced_resolution", "require_reprocessing"), True),
    "stale_adjudication": ReviewClass(True, "subject", 8, ()),                  # `uvle adjudicate record --yes`
    # -- non-blocking -----------------------------------------------------------------------------------------
    "suspected_transcript_issue": ReviewClass(False, "subject", 20, ("acknowledged", "deferred")),
    "flagged_knowledge": ReviewClass(False, "subject", 21, ("acknowledged", "deferred", "cross_episode_clarification")),
    "possible_duplicate_content": ReviewClass(False, "entry", 22, ("distinct_episodes", "duplicate_content")),
    "non_critical_coverage_gap": ReviewClass(False, "episode", 23, ("acknowledged", "deferred")),
}


class ReviewError(RuntimeError):
    pass


def item_id(cls: str, episode_id: str | None, subject_kind: str, subject_id: str) -> str:
    return "RVI-" + fingerprint([cls, episode_id, subject_kind, subject_id])[:16]


def _event(store: ProjectStore, iid: str, kind: str, before: str | None, after: str, actor: str, detail: dict) -> None:
    store.conn.execute("INSERT INTO review_events(item_id, kind, from_state, to_state, actor, detail_json, created_at) "
                       "VALUES (?,?,?,?,?,?,?)", (iid, kind, before, after, actor, json.dumps(detail, sort_keys=True,
                                                                                              default=str), now()))


def _conditions(ws, episode_id: str, summary: dict | None) -> list[dict]:
    """The review conditions present now for one episode (deterministic; no AI)."""
    store = ws.store
    found: list[dict] = []
    rev = store.one("SELECT id, revision, review_state FROM transcript_revisions WHERE episode_id=? AND "
                    "review_state<>'REVISED' ORDER BY revision DESC LIMIT 1", (episode_id,))
    if rev is not None and rev["review_state"] != "HUMAN_VERIFIED" and provisional.pathway(store) == provisional.STRICT:
        found.append({"class": "transcript_not_verified", "subject_kind": "transcript_revision",
                      "subject_id": f"r{rev['revision']}", "detail": {"state": rev["review_state"]}})
    for row in store.query("SELECT stage_key, status, detail_json, fingerprint, task_id, updated_at FROM "
                           "learning_stages WHERE episode_id=? AND status IN ('rejected', 'failed')", (episode_id,)):
        error = json.loads(row["detail_json"] or "{}").get("error", "")
        cls = "evidence_integrity_failure" if "evidence integrity failure" in error else (
            "invalid_task_output" if row["status"] == "rejected" else None)
        if cls:
            # The attempt identity is part of the detail: a decision on one failed attempt never covers a later one.
            found.append({"class": cls, "subject_kind": "stage", "subject_id": row["stage_key"],
                          "detail": {"status": row["status"], "error": error[:300], "task_id": row["task_id"],
                                     "stage_fingerprint": row["fingerprint"], "attempt_at": row["updated_at"]}})
    if summary is not None and summary.get("visual_complete") and summary.get("critical_gaps"):
        found.append({"class": "critical_coverage_gap", "subject_kind": "episode", "subject_id": episode_id,
                      "detail": {"critical_gaps": summary["critical_gaps"]}})
    if summary is not None and summary.get("visual_complete") and summary.get("supporting_gaps"):
        found.append({"class": "non_critical_coverage_gap", "subject_kind": "episode", "subject_id": episode_id,
                      "detail": {"gaps": summary["supporting_gaps"]}})
    analysis = ws.path("episodes", episode_id, "analysis", "analysis.json")
    if analysis.is_file():
        meta = json.loads(analysis.read_text(encoding="utf-8"))
        requested = ws.config.get("visual", "analysis_fps")
        if meta.get("fps") is not None and meta["fps"] + 1e-9 < requested:
            found.append({"class": "resource_limited_extraction", "subject_kind": "analysis", "subject_id": episode_id,
                          "detail": {"requested_fps": requested, "effective_fps": meta["fps"],
                                     "cause": "visual.max_analysis_frames caps the analysis grid for this duration"}})
    from . import manifest as cm                         # local: manifest imports nothing from here
    for row in store.query("SELECT e.id, e.collection_id FROM collection_entries e JOIN collection_entry_sources s "
                           "ON s.entry_id=e.id AND s.status='current' WHERE s.episode_id=? AND e.status='active'",
                           (episode_id,)):
        for dup in cm.duplicate_content(store, row["collection_id"], episode_id):
            found.append({"class": "possible_duplicate_content", "subject_kind": "entry_pair",
                          "subject_id": f"{row['id']}~{dup['entry_id']}",
                          "detail": dup | {"method": "retained-frame byte identity (heuristic; not semantic, "
                                                     "misses re-encoded/resized/cropped/watermarked copies)"}})
    for row in store.query("SELECT session_id, seq, task_id FROM session_invocations WHERE episode_id=? AND "
                           "state='unknown' AND resolution IS NULL", (episode_id,)):
        found.append({"class": "unknown_invocation_outcome", "subject_kind": "session_invocation",
                      "subject_id": f"{row['session_id']}#{row['seq']}",
                      "detail": {"task_id": row["task_id"], "resolve_with": "uvle session recover"}})
    for row in store.query("SELECT c.id, c.task_id, c.learning_session_id, c.usage_json FROM ai_calls c JOIN ai_tasks t "
                           "ON t.id=c.task_id WHERE t.episode_id=? AND c.learning_session_id IS NOT NULL",
                           (episode_id,)):
        meta = json.loads(row["usage_json"] or "{}")
        denials = meta.get("permission_denials") or []
        outside = [p for p in (meta.get("files_read") or []) if str(p).startswith("outside:")]
        if denials or outside:
            found.append({"class": "security_violation", "subject_kind": "ai_call", "subject_id": str(row["id"]),
                          "detail": {"session_id": row["learning_session_id"], "task_id": row["task_id"],
                                     "permission_denials": len(denials), "outside_reads": outside[:20]}})
    for row in store.query("SELECT id FROM findings WHERE episode_id=? AND classification='suspected_transcript_issue' "
                           "AND status='open'", (episode_id,)):
        found.append({"class": "suspected_transcript_issue", "subject_kind": "finding", "subject_id": row["id"],
                      "detail": {}})
    decided = {k: a for k, a in adjudication.latest(store, episode_id, "knowledge_record").items()
               if a["subject_sha256"] == adjudication.subject_digest(store, episode_id, "knowledge_record", k)}
    for row in store.query("SELECT * FROM knowledge_records WHERE episode_id=? AND validation_status='flagged'",
                           (episode_id,)):
        # The record digest binds any decision to the record as it was reviewed: a changed record reopens it.
        found.append({"class": "flagged_knowledge", "subject_kind": "knowledge_record", "subject_id": row["id"],
                      "detail": {"record_sha256": adjudication.record_digest(row)},
                      "adjudication": decided.get(row["id"])})
    for kind in ("comprehension_case", "knowledge_record", "coverage_item"):
        for subject, adj in adjudication.latest(store, episode_id, kind).items():
            if adj["subject_sha256"] != adjudication.subject_digest(store, episode_id, kind, subject):
                found.append({"class": "stale_adjudication", "subject_kind": kind, "subject_id": subject,
                              "detail": {"adjudication_set": adj["adjudication_set"], "decision": adj["decision"]}})
    return found


def sync(ws, episode_id: str, *, summary: dict | None = None, collection_id: str | None = None,
         entry_id: str | None = None, extra: list[dict] | None = None) -> dict[str, int]:
    """Bring the queue in line with the current state of one episode. Returns counts of the changes made."""
    store = ws.store
    present = {item_id(c["class"], episode_id, c["subject_kind"], c["subject_id"]): c
               for c in _conditions(ws, episode_id, summary) + list(extra or [])}
    counts = {"raised": 0, "cleared": 0, "superseded": 0, "reraised": 0, "reopened": 0, "linked_decisions": 0}
    stamp = now()
    with store.transaction():
        existing = {r["id"]: dict(r) for r in store.query("SELECT * FROM review_items WHERE episode_id=?",
                                                         (episode_id,))}
        for iid, c in present.items():
            policy = CLASSES[c["class"]]
            row = existing.get(iid)
            if row is None:
                store.conn.execute(
                    "INSERT INTO review_items(id, collection_id, entry_id, episode_id, class, blocking, scope, "
                    "subject_kind, subject_id, state, priority, policy_version, detail_json, created_at, updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,'open',?,?,?,?,?)",
                    (iid, collection_id, entry_id, episode_id, c["class"], int(policy.blocking), policy.scope,
                     c["subject_kind"], c["subject_id"], policy.priority, POLICY_VERSION,
                     json.dumps(c["detail"], sort_keys=True, default=str), stamp, stamp))
                _event(store, iid, "raised", None, "open", "system", c["detail"])
                counts["raised"] += 1
                row = {"state": "open"}
            elif row["state"] in ("cleared", "superseded"):
                store.conn.execute("UPDATE review_items SET state='open', detail_json=?, updated_at=? WHERE id=?",
                                   (json.dumps(c["detail"], sort_keys=True, default=str), stamp, iid))
                _event(store, iid, "reraised", row["state"], "open", "system", c["detail"])
                counts["reraised"] += 1
                row = {"state": "open"}
            elif fingerprint(json.loads(row["detail_json"] or "{}")) != fingerprint(
                    json.loads(json.dumps(c["detail"], sort_keys=True, default=str))):
                # The subject changed under the same item (a new failed attempt, a different effective analysis
                # rate, a different gap count). A decision recorded for the old subject is never reused for it.
                to = "open"
                store.conn.execute("UPDATE review_items SET state=?, detail_json=?, updated_at=? WHERE id=?",
                                   (to, json.dumps(c["detail"], sort_keys=True, default=str), stamp, iid))
                _event(store, iid, "reopened_subject_changed" if row["state"] == "decided" else "detail_updated",
                       row["state"], to, "system", {"before": json.loads(row["detail_json"] or "{}"),
                                                    "after": c["detail"]})
                counts["reopened"] += row["state"] == "decided"
                row = {"state": to}
            adj = c.get("adjudication")
            if adj and row["state"] == "open" and "acknowledged" in policy.decisions:
                # The user decided this exact subject through `uvle adjudicate record --yes` (ADR-027).
                store.conn.execute("UPDATE review_items SET state='decided', updated_at=? WHERE id=?", (stamp, iid))
                _event(store, iid, "decided_by_adjudication", "open", "decided", "user",
                       {"adjudication_set": adj["adjudication_set"], "decision": adj["decision"]})
                counts["linked_decisions"] += 1
        for iid, row in existing.items():
            if iid in present or row["state"] not in ("open", "decided"):
                continue
            to = "cleared" if CLASSES[row["class"]].blocking or row["class"] == "non_critical_coverage_gap" \
                else "superseded"
            store.conn.execute("UPDATE review_items SET state=?, updated_at=? WHERE id=?", (to, stamp, iid))
            _event(store, iid, "condition_cleared" if to == "cleared" else "subject_superseded", row["state"], to,
                   "system", {"reason": "the condition no longer holds in the stored state"})
            counts[to] += 1
    return counts


def items(store: ProjectStore, *, episode_ids: list[str] | None = None, states: tuple[str, ...] = ("open",),
          collection_id: str | None = None) -> list[dict]:
    sql = "SELECT * FROM review_items WHERE state IN (%s)" % ",".join("?" * len(states))
    params: list[Any] = list(states)
    if collection_id is not None:
        sql += " AND collection_id=?"
        params.append(collection_id)
    rows = [dict(r) for r in store.query(sql + " ORDER BY priority, created_at, id", tuple(params))]
    if episode_ids is not None:
        wanted = set(episode_ids)
        rows = [r for r in rows if r["episode_id"] in wanted]
    for r in rows:
        r["detail"] = json.loads(r.pop("detail_json"))
    return rows


def blocking(store: ProjectStore, episode_id: str) -> list[dict]:
    """Open items that stop this episode's dependent work (decided items stop it unless the class policy says a
    decision lets work continue)."""
    out = []
    for r in items(store, episode_ids=[episode_id], states=("open", "decided")):
        policy = CLASSES[r["class"]]
        if policy.blocking and (r["state"] == "open" or not policy.decision_unblocks):
            out.append(r)
    return out


def history(store: ProjectStore, iid: str) -> list[dict]:
    return [dict(r) for r in store.query("SELECT * FROM review_events WHERE item_id=? ORDER BY id", (iid,))]


def decide(store: ProjectStore, iid: str, decision: str, *, note: str, confirmed: bool) -> dict:
    """Record the user's decision on one item (append-only). Never changes the original result it refers to."""
    if not confirmed:
        raise ReviewError("a review decision is the user's: pass --yes after reviewing the item yourself")
    row = store.one("SELECT * FROM review_items WHERE id=?", (iid,))
    if row is None:
        raise ReviewError(f"no review item {iid}")
    policy = CLASSES[row["class"]]
    if not policy.decisions:
        raise ReviewError(f"{row['class']} is resolved only by the real action, not by a decision (see "
                          f"`uvle review show {iid}`)")
    if decision not in policy.decisions:
        raise ReviewError(f"decision must be one of: {', '.join(policy.decisions)}")
    if row["state"] not in ("open", "decided"):
        raise ReviewError(f"item is {row['state']}; nothing to decide")
    with store.transaction():
        store.conn.execute("UPDATE review_items SET state='decided', updated_at=? WHERE id=?", (now(), iid))
        _event(store, iid, "decided", row["state"], "decided", "user", {"decision": decision, "note": note})
    return dict(store.one("SELECT * FROM review_items WHERE id=?", (iid,)))


def eligibility(store: ProjectStore, episode_id: str, learned: bool) -> dict[str, Any]:
    """Which knowledge of an episode may later be used downstream (V0.4 cross-episode work, V0.4.1 Skills). Nothing
    in V0.3.2 consumes it; the gate exists so that blocked or flagged knowledge can never become eligible by default."""
    blockers = blocking(store, episode_id)
    open_subjects = {r["subject_id"] for r in items(store, episode_ids=[episode_id], states=("open", "decided"))
                     if r["subject_kind"] == "knowledge_record"}
    records = {r["id"]: r["validation_status"] for r in store.query(
        "SELECT id, validation_status FROM knowledge_records WHERE episode_id=?", (episode_id,))}
    eligible = sorted(k for k, status in records.items()
                      if learned and not blockers and status == "supported" and k not in open_subjects)
    return {"episode_learned": learned, "blocking_items": len(blockers), "records": len(records),
            "eligible": eligible, "not_eligible": sorted(set(records) - set(eligible))}


def episode_dir_exists(ws, episode_id: str) -> bool:
    return ws.path("episodes", episode_id).is_dir()
