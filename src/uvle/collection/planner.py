"""Incremental collection planning (V0.3.2). No AI; read-only for learning state.

Planning a collection must not cost "plan every episode again". Each episode gets a cheap **state token** built from
a constant number of aggregate queries over the whole workspace (not one query set per episode) plus two file
signatures (manifest, analysis metadata) and the *learning* dependency scopes of the configuration
(:mod:`uvle.collection.scopes`). An episode whose token is unchanged reuses its cached summary; only changed or new
episodes are summarised with the learning engine. Adding episode 101 to 100 summarised episodes therefore summarises
one episode, and a change to a field outside the learning scopes (a report option, a session ceiling) summarises
none.

The cache (``<workspace>/cache/collection-plan-<collection>.json``) is a derived artifact, never learning state: it is
written atomically, trusted only when the token matches, and can be deleted at any time. ``verify=True`` ignores it
and re-summarises every episode (re-hashing stored outputs), for an independent check.

Limitations (reported): the token trusts the database and the manifest/analysis file signatures. A stored output
changed on disk without any database write is detected by the engine's own checks when the episode is next
summarised or executed (a session always re-plans the episode it runs), and by ``verify=True``.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Callable

from ..ai import provenance
from ..learning.engine import LearningBlocked, LearningEngine, _file_signature
from ..util.hashing import fingerprint
from . import depth, manifest, review, scopes

PLANNER_VERSION = "collection-plan-v2"
PIPELINE_STAGES = ("probe", "subtitles", "analysis", "selection", "extract", "align")


def _aggregate(store, sql: str) -> dict[str, tuple]:
    return {r[0]: tuple(r[1:]) for r in store.query(sql)}


def state_tokens(ws, episode_ids: list[str]) -> dict[str, str]:
    """Cheap per-episode tokens: a fixed number of GROUP BY queries, whatever the collection size."""
    store = ws.store
    q = {
        "episode": _aggregate(store, "SELECT id, sha256 FROM episodes"),
        "transcript": _aggregate(store, "SELECT episode_id, MAX(id), GROUP_CONCAT(review_state), MAX(revision) "
                                        "FROM transcript_revisions GROUP BY episode_id"),
        "pipeline": _aggregate(store, "SELECT episode_id, COUNT(*), SUM(status='complete'), MAX(finished_at), "
                                      "GROUP_CONCAT(fingerprint) FROM stages GROUP BY episode_id"),
        "stages": _aggregate(store, "SELECT episode_id, COUNT(*), MAX(updated_at), GROUP_CONCAT(status) FROM "
                                    "learning_stages GROUP BY episode_id"),
        "groups": _aggregate(store, "SELECT episode_id, COUNT(*), MAX(completed_at), MAX(created_at), "
                                    "SUM(status='complete') FROM visual_groups GROUP BY episode_id"),
        "plans": _aggregate(store, "SELECT episode_id, MAX(id), COUNT(*) FROM learning_plans WHERE status='active' "
                                   "GROUP BY episode_id"),
        "knowledge": _aggregate(store, "SELECT episode_id, COUNT(*), MAX(updated_at) FROM knowledge_records GROUP BY "
                                       "episode_id"),
        "reinspection": _aggregate(store, "SELECT episode_id, COUNT(*), MAX(id) FROM reinspection_requests GROUP BY "
                                          "episode_id"),
        "adjudication": _aggregate(store, "SELECT episode_id, COUNT(*), MAX(id) FROM human_adjudications GROUP BY "
                                          "episode_id"),
        "findings": _aggregate(store, "SELECT episode_id, COUNT(*), MAX(created_at) FROM findings GROUP BY episode_id"),
        "domain": _aggregate(store, "SELECT episode_id, domain FROM episode_learning_settings"),
        "coverage": _aggregate(store, "SELECT episode_id, COUNT(*), MAX(updated_at) FROM evidence_coverage GROUP BY "
                                      "episode_id"),
    }
    cfg = scopes.scope_fingerprints(ws.config)
    learning = {k: cfg[k] for k in scopes.LEARNING_SCOPES}
    out = {}
    for ep in episode_ids:
        base = ws.path("episodes", ep)
        files = [_file_signature(base / "manifest.json"), _file_signature(base / "analysis" / "analysis.json")]
        out[ep] = fingerprint({"v": PLANNER_VERSION, "db": {k: v.get(ep) for k, v in q.items()}, "files": files,
                               "scopes": learning, "domain_cfg": ws.config.get("domain", "active")})
    return out


def summarise_episode(ws, episode_id: str) -> dict[str, Any]:
    """One episode's learning summary through the learning engine (read-only view; ADR-025)."""
    store = ws.store
    pipeline = {r["stage"]: r["status"] for r in store.query("SELECT stage, status FROM stages WHERE episode_id=?",
                                                             (episode_id,))}
    prepared = all(pipeline.get(s) == "complete" for s in PIPELINE_STAGES)
    rev = store.one("SELECT revision, review_state FROM transcript_revisions WHERE episode_id=? AND "
                    "review_state<>'REVISED' ORDER BY revision DESC LIMIT 1", (episode_id,))
    summary: dict[str, Any] = {"episode_id": episode_id, "prepared": prepared, "pipeline": pipeline,
                               "transcript_revision": rev["revision"] if rev else None,
                               "transcript_state": rev["review_state"] if rev else None,
                               "transcript_verified": bool(rev and rev["review_state"] == "HUMAN_VERIFIED"),
                               "learning_complete": False, "stages": {}, "pending": [], "failed": [],
                               "blocked": [], "visual_complete": False, "critical_gaps": 0, "supporting_gaps": 0,
                               "calls_minimum": None, "knowledge": {}, "plan_id": None, "learning_fingerprint": None}
    if not ws.path("episodes", episode_id, "manifest.json").is_file():
        summary["note"] = "not prepared: no evidence manifest"
        return summary
    try:
        eng = LearningEngine(ws, episode_id)
    except LearningBlocked as exc:
        summary["note"] = str(exc)
        return summary
    with eng._view():
        state = eng._status()
        report = eng._coverage()
    counts: dict[str, int] = {}
    for st in state["stages"]:
        counts[st["status"]] = counts.get(st["status"], 0) + 1
        if st["status"] != "complete":
            summary["pending"].append(st["key"])
        if st["status"] in ("failed", "rejected", "interrupted"):
            summary["failed"].append(st["key"])
        if st["status"] == "blocked":
            summary["blocked"].append(st["key"])
    visual = [s for s in state["stages"] if s["kind"] == "visual"]
    supporting = sum(1 for e in report["entries"].values()
                     if e.get("importance") == "SUPPORTING" and e.get("status") != "inspected")
    complete_fps = sorted((s["key"], s["status"]) for s in state["stages"])
    summary.update({
        "learning_complete": state["learning_complete"], "stages": counts,
        "visual_complete": bool(visual) and all(s["status"] == "complete" for s in visual),
        "critical_gaps": state["coverage"]["critical_gaps"], "supporting_gaps": supporting,
        "calls_minimum": state["estimate"]["calls_minimum"], "knowledge": state["knowledge"],
        "plan_id": state["plan"]["id"], "plan_recorded": state["plan"]["recorded"],
        "domain": state["domain"], "incomplete_because": state["incomplete_because"][:20],
        # informational, deliberately outside the learning fingerprint (ADR-030 amendment)
        "models": provenance.for_episode(store, episode_id),
        "learning_fingerprint": fingerprint({"stages": complete_fps, "plan": state["plan"]["id"],
                                             "transcript": state["transcript"], "knowledge": state["knowledge"],
                                             "scopes": scopes.learning_fingerprint(ws.config)}),
    })
    return summary


def _cache_path(ws, collection_id: str) -> Path:
    return ws.path("cache", f"collection-plan-{collection_id}.json")


def _load_cache(ws, collection_id: str) -> dict:
    path = _cache_path(ws, collection_id)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data.get("entries", {}) if data.get("version") == PLANNER_VERSION else {}


def _save_cache(ws, collection_id: str, entries: dict) -> None:
    path = _cache_path(ws, collection_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    tmp.write_text(json.dumps({"version": PLANNER_VERSION, "entries": entries}, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def plan(ws, collection_ref: str, *, verify: bool = False, use_cache: bool = True,
         summarise: Callable[[Any, str], dict] | None = None) -> dict[str, Any]:
    """Collection progress and remaining work, reusing unchanged episode summaries."""
    store = ws.store
    col = manifest.get(store, collection_ref)
    rows = manifest.entries(store, col["id"])
    episode_ids = [r["episode_id"] for r in rows]
    tokens = state_tokens(ws, episode_ids)
    cache = {} if (verify or not use_cache) else _load_cache(ws, col["id"])
    fn = summarise or summarise_episode
    summaries, reused, recomputed = {}, 0, []
    for ep in episode_ids:
        hit = cache.get(ep)
        if hit and hit.get("token") == tokens[ep]:
            summaries[ep] = hit["summary"]
            reused += 1
        else:
            summaries[ep] = fn(ws, ep)
            recomputed.append(ep)
    if use_cache and recomputed:
        _save_cache(ws, col["id"], {ep: {"token": tokens[ep], "summary": summaries[ep]} for ep in episode_ids})
    open_items = review.items(store, episode_ids=episode_ids, states=("open",))
    by_ep: dict[str, list[dict]] = {}
    for it in open_items:
        by_ep.setdefault(it["episode_id"], []).append(it)
    accepted = {r["entry_id"]: dict(r) for r in store.query(
        "SELECT a.* FROM episode_acceptances a JOIN (SELECT entry_id, MAX(id) AS id FROM episode_acceptances GROUP BY "
        "entry_id) m ON m.id = a.id")}
    out_entries = []
    counts = {k: 0 for k in ("registered", "prepared", "transcript_verified", "technically_learned",
                             "awaiting_review", "accepted", "blocked", "failed", "pending")}
    remaining_calls, unknown_calls = 0, 0
    for r in rows:
        ep = r["episode_id"]
        s = summaries[ep]
        items = by_ep.get(ep, [])
        blockers = [i for i in items if i["blocking"]]
        acc = accepted.get(r["id"])
        is_accepted = bool(acc and acc["episode_id"] == ep and s["learning_complete"]
                           and acc["learning_fingerprint"] == s.get("learning_fingerprint"))
        flags = {
            "registered": True, "prepared": s["prepared"], "transcript_verified": s["transcript_verified"],
            "technically_learned": s["learning_complete"], "awaiting_review": bool(items),
            "accepted": is_accepted, "blocked": bool(blockers or s["blocked"]), "failed": bool(s["failed"]),
        }
        flags["pending"] = (not s["learning_complete"] and not flags["blocked"] and not flags["failed"])
        for k, v in flags.items():
            counts[k] += int(bool(v))
        if not s["learning_complete"]:
            if s.get("calls_minimum") is None:
                unknown_calls += 1
            else:
                remaining_calls += s["calls_minimum"]
        out_entries.append({"entry_id": r["id"], "position": r["position"], "label": r["label"], "episode_id": ep,
                            "source_revision": r["source_revision"], "flags": flags,
                            "depth": depth.assess(col, r, s), "open_review_items": len(items),
                            "blocking_review_items": len(blockers), "summary": s,
                            "accepted_at": acc["created_at"] if is_accepted else None})
    model_sets = sorted({k for e in out_entries for k in ((e["summary"].get("models") or {})
                                                          .get("reported_model_sets") or {})})
    return {"collection": {"id": col["id"], "name": col["name"], "default_depth": col["default_depth"]},
            "models": {"reported_model_sets": model_sets, "mixed": len(model_sets) > 1,
                       "note": "outputs from different models are not treated as equivalent; a model change does "
                               "not invalidate accepted episodes by itself (ADR-030)"},
            "planner_version": PLANNER_VERSION, "entries": out_entries, "counts": counts,
            "remaining": {"calls_minimum_estimate": remaining_calls, "entries_not_estimable": unknown_calls,
                          "note": "estimate from the per-episode plans; follow-ups and retries can add calls"},
            "review_queue": {"open": len(open_items), "blocking": sum(1 for i in open_items if i["blocking"])},
            "incremental": {"summaries_reused": reused, "summaries_recomputed": len(recomputed),
                            "recomputed": recomputed, "verify": verify}}
