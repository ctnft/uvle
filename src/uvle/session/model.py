"""Session manifest, authorization binding and state machine (V0.3.2, ADR-026).

A session is **not** unattended execution. It is a user-authorised, bounded, sequential execution scope:

* ``uvle session create`` builds a manifest (no AI) that binds the authorisation to the collection, the listed
  entries and their source SHA-256, transcript revisions, the learning-scope configuration fingerprint and the locked
  fields, the learning and review policy versions, the approved operation types, every budget, the expiry and the
  review policy. The session id is derived from the manifest's SHA-256.
* ``uvle session approve <id> --yes`` is the **authorisation**. Only the user gives it; it is recorded with its
  provenance in ``session_approvals``.
* ``uvle session run|resume <id> --yes`` are **execution confirmations**: they run work inside the approved scope and
  can never widen it. A confirmation does not bypass a missing or expired approval, an exhausted budget, a changed
  scope, a missing transcript verification or a blocking finding.
* ``uvle session extend <id> … --yes`` is a **scope expansion**: a new manifest revision with larger budgets or a
  later expiry, approved explicitly. Adding episodes needs a new session.

Configuration alone never authorises anything: ceilings in ``[session]`` only bound what a manifest may declare.
"""
from __future__ import annotations

import json
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

from ..collection import depth, manifest as cm, review, scopes
from ..config.schema import SPEC
from ..learning import provisional
from ..learning.records import (ANSWERS_PROMPT_VERSION, SYNTHESIS_PROMPT_VERSION, VISUAL_PROMPT_VERSION)
from ..orchestration.store import ProjectStore, now
from ..util.hashing import fingerprint, sha256_bytes

MANIFEST_VERSION = "session-manifest-v1"
SESSION_POLICY_VERSION = "session-policy-v1"
OPERATIONS = ("visual", "synthesis", "comprehension", "followup")

STATES = ("DRAFT", "PLANNED", "APPROVED", "RUNNING", "PAUSED", "REVIEW_REQUIRED", "BUDGET_EXHAUSTED", "USAGE_LIMIT",
          "INTERRUPTED", "COMPLETED", "CANCELLED", "FAILED", "EXPIRED", "VOID")
TERMINAL = ("COMPLETED", "CANCELLED", "EXPIRED", "VOID")
RESUMABLE = ("PAUSED", "REVIEW_REQUIRED", "USAGE_LIMIT", "INTERRUPTED", "FAILED")
_STOP = {"CANCELLED", "EXPIRED", "VOID"}
TRANSITIONS: dict[str, set[str]] = {
    "DRAFT": {"PLANNED"} | _STOP,
    "PLANNED": {"APPROVED"} | _STOP,
    "APPROVED": {"RUNNING"} | _STOP,
    "RUNNING": {"PAUSED", "REVIEW_REQUIRED", "BUDGET_EXHAUSTED", "USAGE_LIMIT", "INTERRUPTED", "COMPLETED",
                "FAILED"} | _STOP,
    "PAUSED": {"RUNNING"} | _STOP,
    "REVIEW_REQUIRED": {"RUNNING"} | _STOP,
    "BUDGET_EXHAUSTED": {"APPROVED"} | _STOP,        # only through an approved extension
    "USAGE_LIMIT": {"RUNNING"} | _STOP,
    "INTERRUPTED": {"RUNNING"} | _STOP,
    "FAILED": {"RUNNING"} | _STOP,
    "COMPLETED": set(), "CANCELLED": set(), "EXPIRED": set(), "VOID": set(),
}


class SessionError(RuntimeError):
    """A session operation was refused; nothing was changed."""


def _utc(text: str) -> datetime:
    return datetime.fromisoformat(text)


def locked_config(cfg) -> dict[str, Any]:
    return {f"{s}.{k}": cfg.get(s, k) for s, fields in SPEC.items() for k, f in fields.items() if f.locked}


def policy_versions() -> dict[str, str]:
    return {"session": SESSION_POLICY_VERSION, "depth": depth.POLICY_VERSION, "review": review.POLICY_VERSION,
            "scopes": scopes.SCOPES_VERSION, "visual_prompt": VISUAL_PROMPT_VERSION,
            "synthesis_prompt": SYNTHESIS_PROMPT_VERSION, "answers_prompt": ANSWERS_PROMPT_VERSION}


def episode_binding(store: ProjectStore, ep: dict) -> dict:
    rev = store.one("SELECT revision, sha256, review_state FROM transcript_revisions WHERE episode_id=? AND "
                    "review_state<>'REVISED' ORDER BY revision DESC LIMIT 1", (ep["episode_id"],))
    plan = store.one("SELECT id FROM learning_plans WHERE episode_id=? AND status='active'", (ep["episode_id"],))
    return {"entry_id": ep["id"], "position": ep["position"], "episode_id": ep["episode_id"],
            "learning_plan_id": plan["id"] if plan else None,       # None: the first run records it (ADR-024)
            "source_sha256": ep["source_sha256"], "source_revision": ep["source_revision"],
            "transcript_revision": rev["revision"] if rev else None,
            "transcript_sha256": rev["sha256"] if rev else None,
            "transcript_state_at_planning": rev["review_state"] if rev else None}


def reconciliations(store: ProjectStore, episode_ids: list[str]) -> dict[str, str | None]:
    """The exact machine-reconciled transcript each provisional episode would be learned from."""
    from ..library.reconcile import current
    from ..transcript.revisions import current_revision
    return {ep: (current(store, current_revision(store, ep)) or {}).get("id") for ep in episode_ids}


def canonical(data: dict) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def build_manifest(ws, collection_ref: str, *, entries: list[str] | None, budgets: dict[str, Any],
                   operations: list[str], expires_in_hours: float, estimate: dict | None = None) -> dict:
    store, cfg = ws.store, ws.config
    way = provisional.pathway(store)
    if way == provisional.PROVISIONAL and not provisional.activated(cfg):
        raise SessionError(provisional.NOT_ACTIVE)
    col = cm.get(store, collection_ref)
    all_entries = cm.entries(store, col["id"])
    if entries:
        chosen = [cm.entry(store, col["id"], ref) for ref in entries]
        if len({e["id"] for e in chosen}) != len(chosen):
            raise SessionError("an entry is listed twice")
        if any(e["status"] != "active" for e in chosen):
            raise SessionError("a listed entry was removed from the collection")
    else:
        chosen = all_entries
    if not chosen:
        raise SessionError("the session would list no episodes")
    for e in chosen:
        level, _ = depth.requested(col, e)
        if not depth.ai_allowed(level):
            raise SessionError(f"entry {e['id']} requests depth {level} ({depth.LEVELS[level].name}): "
                               f"{'no AI work at this level' if level == 0 else 'not available in V0.3.2'}; "
                               f"leave it out of the session or change its depth")
    if way == provisional.PROVISIONAL:
        missing = [ep for ep, rid in reconciliations(store, [e["episode_id"] for e in chosen]).items() if rid is None]
        if missing:
            raise SessionError(f"no current reconciliation for {', '.join(missing)}: run `uvle collection reconcile` "
                               "(no AI) first")
    bad = [o for o in operations if o not in OPERATIONS]
    if bad or not operations:
        raise SessionError(f"operations must be a non-empty subset of {', '.join(OPERATIONS)}")
    ceilings = {k: cfg.get("session", k) for k in SPEC["session"]}
    if len(chosen) > ceilings["max_episodes_ceiling"]:
        raise SessionError(f"{len(chosen)} episodes exceed session.max_episodes_ceiling "
                           f"({ceilings['max_episodes_ceiling']})")
    b = {"calls": int(budgets["calls"]), "retries": int(budgets.get("retries", 0)),
         "reinspection_calls": int(budgets.get("reinspection_calls", 0)),
         "wall_seconds": float(budgets.get("wall_seconds", 3600.0)),
         "disk_bytes": int(budgets.get("disk_bytes", 512 * 1024 * 1024)),
         "tokens": budgets.get("tokens") or {"policy": "report_only"}}
    if b["calls"] < 0 or b["retries"] < 0 or b["reinspection_calls"] < 0:
        raise SessionError("budgets cannot be negative")
    if b["calls"] > ceilings["max_calls_ceiling"]:
        raise SessionError(f"{b['calls']} calls exceed session.max_calls_ceiling ({ceilings['max_calls_ceiling']})")
    if b["retries"] > b["calls"] or b["reinspection_calls"] > b["calls"]:
        raise SessionError("retry and reinspection allowances are part of the call budget and cannot exceed it")
    if b["wall_seconds"] > ceilings["max_duration_hours_ceiling"] * 3600 or expires_in_hours <= 0 \
            or expires_in_hours > ceilings["max_duration_hours_ceiling"]:
        raise SessionError(f"time limits must be within session.max_duration_hours_ceiling "
                           f"({ceilings['max_duration_hours_ceiling']} h)")
    if b["disk_bytes"] > ceilings["max_disk_growth_mb_ceiling"] * 1024 * 1024:
        raise SessionError("disk budget exceeds session.max_disk_growth_mb_ceiling")
    tok = b["tokens"]
    if tok.get("policy") not in ("report_only", "estimated_limit"):
        raise SessionError("token policy is report_only or estimated_limit")
    created = datetime.now(timezone.utc)
    return {
        "manifest_version": MANIFEST_VERSION,
        "workspace": ws.store.workspace_name(),
        "collection": {"id": col["id"], "name": col["name"]},
        "episodes": [episode_binding(store, e) for e in chosen],
        "configuration": {"learning_fingerprint": scopes.learning_fingerprint(cfg),
                          "scopes": {k: v for k, v in scopes.scope_fingerprints(cfg).items()
                                     if k in scopes.LEARNING_SCOPES},
                          "locked": locked_config(cfg)},
        "policies": policy_versions(),
        # Only a provisional session carries the field: strict manifests keep their form, and neither can stand in
        # for the other.
        **({"learning_pathway": way, "provisional_prompt": provisional.PROVISIONAL_PROMPT_VERSION,
            "reconciliations": reconciliations(store, [e["episode_id"] for e in chosen])}
           if way == provisional.PROVISIONAL else {}),
        "operations": sorted(set(operations), key=OPERATIONS.index),
        "budgets": b,
        "review_policy": {"policy_version": review.POLICY_VERSION,
                          "max_open_items_per_episode": ceilings["max_open_review_items_per_episode"],
                          "max_open_items_per_session": ceilings["max_open_review_items_per_session"]},
        "ceilings_at_creation": ceilings,
        "expires_at": (created + timedelta(hours=expires_in_hours)).isoformat(timespec="milliseconds"),
        "estimate": estimate or {},
        "created_at": created.isoformat(timespec="milliseconds"),
        "nonce": secrets.token_hex(8),
    }


def _event(store: ProjectStore, sid: str, kind: str, before: str | None, after: str | None, actor: str,
           detail: dict | None = None) -> None:
    store.conn.execute("INSERT INTO session_events(session_id, kind, from_state, to_state, actor, detail_json, "
                       "created_at) VALUES (?,?,?,?,?,?,?)", (sid, kind, before, after, actor,
                                                              json.dumps(detail or {}, sort_keys=True, default=str),
                                                              now()))


def transition(store: ProjectStore, sid: str, to: str, *, kind: str, actor: str = "system", reason: str | None = None,
               detail: dict | None = None, expect: tuple[str, ...] | None = None) -> str:
    """Atomic state change with its event. Refuses transitions the state machine does not allow."""
    with store.transaction():
        row = store.one("SELECT state FROM learning_sessions WHERE id=?", (sid,))
        if row is None:
            raise SessionError(f"no session {sid}")
        before = row["state"]
        if expect is not None and before not in expect:
            raise SessionError(f"session is {before}; expected one of {', '.join(expect)}")
        if to != before and to not in TRANSITIONS[before]:
            raise SessionError(f"session is {before}; {before} -> {to} is not allowed")
        store.conn.execute("UPDATE learning_sessions SET state=?, pause_reason=?, updated_at=?, "
                           "started_at=COALESCE(started_at, CASE WHEN ?='RUNNING' THEN ? END) WHERE id=?",
                           (to, reason, now(), to, now(), sid))
        _event(store, sid, kind, before, to, actor, (detail or {}) | ({"reason": reason} if reason else {}))
    return before


def create(ws, manifest: dict) -> str:
    store = ws.store
    sha = sha256_bytes(canonical(manifest))
    sid = f"SES-{sha[:16]}"
    stamp = now()
    with store.transaction():
        store.conn.execute("INSERT INTO learning_sessions(id, collection_id, manifest_json, manifest_sha256, state, "
                           "expires_at, created_at, updated_at) VALUES (?,?,?,?,'DRAFT',?,?,?)",
                           (sid, manifest["collection"]["id"], canonical(manifest).decode("utf-8"), sha,
                            manifest["expires_at"], stamp, stamp))
        store.conn.execute("INSERT INTO session_manifests(session_id, revision, manifest_json, manifest_sha256, "
                           "created_at) VALUES (?,?,?,?,?)", (sid, 1, canonical(manifest).decode("utf-8"), sha, stamp))
        _event(store, sid, "drafted", None, "DRAFT", "user", {"manifest_sha256": sha})
        transition(store, sid, "PLANNED", kind="planned", actor="system",
                   detail={"episodes": len(manifest["episodes"]), "budgets": manifest["budgets"]})
    return sid


def load(store: ProjectStore, sid: str) -> dict:
    row = store.one("SELECT * FROM learning_sessions WHERE id=?", (sid,))
    if row is None:
        raise SessionError(f"no session {sid}")
    d = dict(row)
    d["manifest"] = json.loads(d.pop("manifest_json"))
    d["checkpoint"] = json.loads(d.pop("checkpoint_json"))
    return d


def approvals(store: ProjectStore, sid: str) -> list[dict]:
    return [dict(r) for r in store.query("SELECT * FROM session_approvals WHERE session_id=? ORDER BY id", (sid,))]


def record_approval(store: ProjectStore, sess: dict, kind: str, scope: dict | None = None) -> None:
    store.conn.execute("INSERT INTO session_approvals(session_id, kind, manifest_revision, manifest_sha256, scope_json, "
                       "actor, confirmed_by, created_at) VALUES (?,?,?,?,?,?,?,?)",
                       (sess["id"], kind, sess["manifest_revision"], sess["manifest_sha256"],
                        json.dumps(scope or {}, sort_keys=True), "user", "--yes", now()))


def approve(ws, sid: str, *, confirmed: bool) -> dict:
    """The user's authorisation of the manifest as created. Claude Code never approves on the user's behalf."""
    if not confirmed:
        raise SessionError("approving a session authorises AI calls: pass --yes after reviewing its manifest "
                           "(`uvle session status <id>`)")
    store = ws.store
    sess = load(store, sid)
    if sess["state"] != "PLANNED":
        raise SessionError(f"session is {sess['state']}; only a PLANNED session can be approved")
    problems = scope_problems(ws, sess)
    if problems:
        raise SessionError("the manifest no longer matches the workspace: " + "; ".join(problems))
    with store.transaction():
        record_approval(store, sess, "approval", {"episodes": [e["entry_id"] for e in sess["manifest"]["episodes"]],
                                                  "budgets": sess["manifest"]["budgets"],
                                                  "operations": sess["manifest"]["operations"],
                                                  "expires_at": sess["manifest"]["expires_at"]})
        transition(store, sid, "APPROVED", kind="approved", actor="user")
    return load(store, sid)


def is_expired(sess: dict) -> bool:
    return datetime.now(timezone.utc) >= _utc(sess["manifest"]["expires_at"])


def scope_problems(ws, sess: dict) -> list[str]:
    """Differences between the approved manifest and the workspace now that make the authorisation invalid
    (changed scope): source revisions, transcript revisions, learning configuration, locked fields, policies."""
    store, m = ws.store, sess["manifest"]
    out = []
    if m["workspace"] != store.workspace_name():
        out.append("workspace differs")
    way = provisional.pathway(store)
    if m.get("learning_pathway", provisional.STRICT) != way:
        out.append(f"the session was approved for the {m.get('learning_pathway', provisional.STRICT)} pathway, the "
                   f"workspace is {way}")
    elif way == provisional.PROVISIONAL and (not provisional.activated(ws.config) or m.get("provisional_prompt") !=
                                             provisional.PROVISIONAL_PROMPT_VERSION):
        out.append("the provisional pathway is not activated, or its prompt changed")
    elif way == provisional.PROVISIONAL and m.get("reconciliations") != reconciliations(
            store, [b["episode_id"] for b in m["episodes"]]):
        out.append("a machine-reconciled transcript differs from the approved one")
    current = {e["id"]: e for e in cm.entries(store, m["collection"]["id"], include_removed=True)}
    for b in m["episodes"]:
        e = current.get(b["entry_id"])
        if e is None or e["status"] != "active":
            out.append(f"{b['entry_id']}: no longer an active entry")
            continue
        if e["episode_id"] != b["episode_id"] or e["source_sha256"] != b["source_sha256"]:
            out.append(f"{b['entry_id']}: source changed ({b['episode_id']} -> {e['episode_id']})")
            continue
        now_b = episode_binding(store, e)
        if (now_b["transcript_revision"], now_b["transcript_sha256"]) != (b["transcript_revision"],
                                                                          b["transcript_sha256"]):
            out.append(f"{b['entry_id']}: transcript revision changed (r{b['transcript_revision']} -> "
                       f"r{now_b['transcript_revision']})")
        if b.get("learning_plan_id") is not None and now_b["learning_plan_id"] != b["learning_plan_id"]:
            out.append(f"{b['entry_id']}: learning plan changed ({b['learning_plan_id']} -> "
                       f"{now_b['learning_plan_id']})")
    cfg = ws.config
    if scopes.learning_fingerprint(cfg) != m["configuration"]["learning_fingerprint"]:
        changed = scopes.changed_scopes(m["configuration"]["scopes"],
                                        {k: v for k, v in scopes.scope_fingerprints(cfg).items()
                                         if k in scopes.LEARNING_SCOPES})
        out.append(f"learning configuration changed (scopes: {', '.join(changed) or 'versions'})")
    if locked_config(cfg) != m["configuration"]["locked"]:
        out.append("a locked configuration field differs")
    if policy_versions() != m["policies"]:
        out.append("a prompt or policy version differs")
    return out


def cancel(ws, sid: str, *, confirmed: bool, reason: str = "") -> None:
    if not confirmed:
        raise SessionError("cancelling is recorded and cannot be undone: pass --yes")
    store = ws.store
    sess = load(store, sid)
    if sess["state"] in TERMINAL:
        raise SessionError(f"session is already {sess['state']}")
    with store.transaction():
        record_approval(store, sess, "cancellation", {"reason": reason})
        transition(store, sid, "CANCELLED", kind="cancelled", actor="user", reason=reason or "cancelled by the user")


def extend(ws, sid: str, *, add: dict[str, Any], extend_hours: float = 0.0, confirmed: bool) -> dict:
    """Scope expansion: a new manifest revision with larger budgets and/or a later expiry, approved explicitly.
    Consumed budgets are never reset; the extension adds to the approved totals."""
    if not confirmed:
        raise SessionError("an extension authorises additional AI work: pass --yes")
    store, cfg = ws.store, ws.config
    sess = load(store, sid)
    if sess["state"] in TERMINAL:
        raise SessionError(f"session is {sess['state']}: start a new session")
    if sess["state"] == "RUNNING":
        raise SessionError("a running session cannot be extended")
    m = json.loads(json.dumps(sess["manifest"]))
    b = m["budgets"]
    for key in ("calls", "retries", "reinspection_calls"):
        b[key] = int(b[key]) + int(add.get(key, 0))
    b["wall_seconds"] = float(b["wall_seconds"]) + float(add.get("wall_seconds", 0))
    b["disk_bytes"] = int(b["disk_bytes"]) + int(add.get("disk_bytes", 0))
    if any(int(add.get(k, 0)) < 0 for k in ("calls", "retries", "reinspection_calls")):
        raise SessionError("an extension cannot reduce a budget")
    if b["calls"] > cfg.get("session", "max_calls_ceiling"):
        raise SessionError("the extended call budget exceeds session.max_calls_ceiling")
    if extend_hours:
        new_expiry = _utc(m["expires_at"]) + timedelta(hours=extend_hours)
        if new_expiry - _utc(m["created_at"]) > timedelta(hours=cfg.get("session", "max_duration_hours_ceiling")):
            raise SessionError("the extended expiry exceeds session.max_duration_hours_ceiling")
        m["expires_at"] = new_expiry.isoformat(timespec="milliseconds")
    problems = scope_problems(ws, sess)
    if problems:
        raise SessionError("the scope changed; start a new session: " + "; ".join(problems))
    rev = sess["manifest_revision"] + 1
    m["extension_of"] = {"revision": sess["manifest_revision"], "manifest_sha256": sess["manifest_sha256"]}
    text = canonical(m).decode("utf-8")
    sha = sha256_bytes(text.encode("utf-8"))
    with store.transaction():
        store.conn.execute("INSERT INTO session_manifests(session_id, revision, manifest_json, manifest_sha256, "
                           "created_at) VALUES (?,?,?,?,?)", (sid, rev, text, sha, now()))
        store.conn.execute("UPDATE learning_sessions SET manifest_json=?, manifest_sha256=?, manifest_revision=?, "
                           "expires_at=? WHERE id=?", (text, sha, rev, m["expires_at"], sid))
        sess2 = load(store, sid)
        record_approval(store, sess2, "extension", {"added": add, "extend_hours": extend_hours})
        if sess["state"] == "BUDGET_EXHAUSTED":
            transition(store, sid, "APPROVED", kind="extended", actor="user")
        else:
            _event(store, sid, "extended", sess["state"], sess["state"], "user", {"added": add})
    return load(store, sid)


def manifest_fingerprint(m: dict) -> str:
    return fingerprint(m)
