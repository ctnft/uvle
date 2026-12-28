"""Evidence importance and coverage enforcement (V0.3).

Importance is deterministic, from how a frame was selected plus the region grid:

* CRITICAL    a frame captured because the picture changed or settled (initial, scene_cut, pre_scene_cut,
              visual_change, colour_change, transient_peak, brief_hold)
* SUPPORTING  captured for the narration or motion (transcript_cue, activity_sequence) or on request
              (reinspection)
* CONTEXTUAL  periodic baseline / final frames
* REDUNDANT   a non-critical frame whose every grid cell is within ``visual.dedup_cell_threshold`` of the
              previous non-redundant frame (nothing new to see)

Coverage per frame records where it was supplied, where the model *verifiably* opened it (tool logs),
where it was meaningfully described (an accepted observation), which knowledge records cite it, and
whether reinspection is pending. An episode's learning is complete only when every CRITICAL frame is
inspected: opened (verified when logs exist) and described. Opening a file is not comprehension, so a
description is always required.
"""

from __future__ import annotations

import json
from typing import Any

from ..orchestration.store import now
from ..visual.analysis import Grid, cell_diffs

CRITICAL_REASONS = {"initial", "scene_cut", "pre_scene_cut", "visual_change", "colour_change", "transient_peak",
                    "brief_hold"}
SUPPORTING_REASONS = {"transcript_cue", "activity_sequence", "reinspection"}
INSPECTED = "inspected"
UNRESOLVED = ("not_supplied", "supplied_not_opened", "opened_not_described", "needs_reinspection")


def classify(frames: list[dict], grid: Grid | None, dedup_threshold: float) -> dict[str, tuple[str, str]]:
    """{frame_id: (importance, reason)} for manifest frames in chronological order."""
    result: dict[str, tuple[str, str]] = {}
    last_kept: bytes | None = None
    for f in sorted(frames, key=lambda x: x["ms"]):
        reasons = set(f.get("reasons", []))
        sample = None
        if grid is not None and grid.frames:
            sample = grid.frames[min(len(grid.frames) - 1, grid.index_at(f["ms"] / 1000))]
        critical = sorted(reasons & CRITICAL_REASONS)
        if critical:
            importance, why = "CRITICAL", "+".join(critical)
        elif reasons & SUPPORTING_REASONS:
            importance, why = "SUPPORTING", "+".join(sorted(reasons & SUPPORTING_REASONS))
        else:
            importance, why = "CONTEXTUAL", "+".join(sorted(reasons)) or "unlabelled"
        if importance != "CRITICAL" and sample is not None and last_kept is not None:
            rgb, _ = cell_diffs(sample, last_kept)
            if max(rgb, default=0.0) <= dedup_threshold:
                importance, why = "REDUNDANT", f"{why}; grid within {dedup_threshold} of previous frame"
        result[f["id"]] = (importance, why)
        if importance != "REDUNDANT" and sample is not None:
            last_kept = sample
    return result


def frame_status(entry: dict, access_verifiable: bool) -> str:
    if entry["importance"] == "REDUNDANT" and not entry["supplied_in"]:
        return "redundant_skipped"
    if not entry["supplied_in"]:
        return "not_supplied"
    if entry["pending_reinspection"]:
        return "needs_reinspection"
    opened = entry["accessed_in"] if access_verifiable else entry["accessed_in"] or entry["self_reported_in"]
    if not opened:
        return "supplied_not_opened"
    if not entry["described_in"]:
        return "opened_not_described"
    return INSPECTED


RESOLUTION_RULE = "reinspection-link-v1"


def compute(classified: dict[str, tuple[str, str]], visual_stages: list[dict], knowledge: list[dict],
            min_chars: int, *, reinspections: list[dict] | None = None, frame_ms: dict[str, int] | None = None,
            resolution_ms: float = 0.0) -> dict[str, Any]:
    """``visual_stages``: [{stage_key, supplied: {fid: file}, files_read: list|None, frames_viewed: [...],
    accepted: [observations]}]; ``knowledge``: [{id, evidence_ids, status}].

    ``reinspections``: executed requests [{request_id, stage_key, start_ms, end_ms, frames: [fid], reason}], where
    ``stage_key`` is the visual stage that issued the request. A frame whose observation asked for a closer look
    (``needs_reinspection`` or illegible) is resolved only through such a request (ADR-025, rule
    ``reinspection-link-v1``): the request was issued by a stage in which the frame was flagged, its window covers the
    frame (within ``resolution_ms``), at least one of its result frames has a meaningful clear observation, and none
    of its result frames is itself still unclear. Being close in time is not enough. The resolution and its evidence
    are reported in ``reinspection_resolution``."""
    entries: dict[str, dict] = {fid: {"evidence_id": fid, "importance": imp, "importance_reason": why,
                                      "supplied_in": [], "accessed_in": [], "self_reported_in": [],
                                      "described_in": [], "cited_by": [], "pending_reinspection": False}
                                for fid, (imp, why) in classified.items()}
    verifiable = bool(visual_stages) and all(s.get("files_read") is not None for s in visual_stages)
    for stage in visual_stages:
        key = stage["stage_key"]
        read = set(stage.get("files_read") or [])
        for fid, file in stage["supplied"].items():
            if fid not in entries:
                continue
            e = entries[fid]
            e["supplied_in"].append(key)
            if stage.get("files_read") is not None and file in read:
                e["accessed_in"].append(key)
            if fid in stage.get("frames_viewed", []):
                e["self_reported_in"].append(key)
        for obs in stage.get("accepted", []):
            e = entries.get(obs["frame_id"])
            if e is None:
                continue
            meaningful = len(obs.get("description", "").strip()) >= min_chars
            unclear = bool(obs.get("needs_reinspection")) or obs.get("legibility") == "illegible"
            if meaningful and obs.get("legibility") != "illegible":
                e["described_in"].append(key)
            e.setdefault("_clear", False)
            e["_clear"] |= meaningful and not unclear
            e.setdefault("_unclear", False)
            e["_unclear"] |= unclear
            if unclear:
                e.setdefault("_unclear_in", []).append(key)
    clear = {fid for fid, e in entries.items() if e.get("_clear")}
    still_unclear = {fid for fid, e in entries.items() if e.get("_unclear") and not e.get("_clear")}
    for fid, e in entries.items():
        flagged_in = e.pop("_unclear_in", [])
        # Pending until some observation of the frame is meaningful and needs no further look ...
        e["pending_reinspection"] = e.pop("_unclear", False) and not e.pop("_clear", False)
        e.pop("_clear", None)
        e["reinspection_resolution"] = None
        if not e["pending_reinspection"] or not reinspections or frame_ms is None or fid not in frame_ms:
            continue
        # ... or until the closer look that a flagging stage asked for has been taken and understood.
        at = frame_ms[fid]
        for req in reinspections:
            if req["stage_key"] not in flagged_in:
                continue
            if not req["start_ms"] - resolution_ms <= at <= req["end_ms"] + resolution_ms:
                continue
            results = [r for r in req["frames"] if r in entries and r != fid]
            resolved_by = sorted(r for r in results if r in clear)
            if resolved_by and not any(r in still_unclear for r in results):
                e["pending_reinspection"] = False
                e["reinspection_resolution"] = {"rule": RESOLUTION_RULE, "flagged_in": req["stage_key"],
                                                "request_id": req["request_id"], "reason": req.get("reason", ""),
                                                "resolved_by": [{"evidence_id": r, "described_in":
                                                                 entries[r]["described_in"]} for r in resolved_by]}
                break
    for k in knowledge:
        if k["status"] in ("rejected", "superseded"):
            continue
        for eid in k["evidence_ids"]:
            if eid in entries:
                entries[eid]["cited_by"].append(k["id"])
    totals: dict[str, dict[str, int]] = {}
    for e in entries.values():
        e["status"] = frame_status(e, verifiable)
        bucket = totals.setdefault(e["importance"], {})
        bucket[e["status"]] = bucket.get(e["status"], 0) + 1
    critical_gaps = sorted(fid for fid, e in entries.items() if e["importance"] == "CRITICAL"
                           and e["status"] != INSPECTED)
    return {"entries": entries, "totals": totals, "critical_total": sum(totals.get("CRITICAL", {}).values()),
            "critical_gaps": critical_gaps, "access_verified": verifiable,
            "frames_supporting_knowledge": sum(1 for e in entries.values() if e["cited_by"]),
            "complete": not critical_gaps}


def persist(store, episode_id: str, report: dict) -> None:
    stamp = now()
    with store.transaction():
        stored = {r[0] for r in store.conn.execute("SELECT evidence_id FROM evidence_coverage WHERE episode_id=?",
                                                   (episode_id,))}
        for gone in sorted(stored - set(report["entries"])):
            store.conn.execute("DELETE FROM evidence_coverage WHERE episode_id=? AND evidence_id=?", (episode_id, gone))
        for e in report["entries"].values():
            # An unchanged row keeps its updated_at: only real changes are written (ADR-025).
            store.conn.execute(
                "INSERT INTO evidence_coverage(episode_id, evidence_id, importance, importance_reason, supplied_in, "
                "accessed_in, described_in, cited_by, status, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(episode_id, evidence_id) DO UPDATE SET importance=excluded.importance, "
                "importance_reason=excluded.importance_reason, supplied_in=excluded.supplied_in, "
                "accessed_in=excluded.accessed_in, described_in=excluded.described_in, cited_by=excluded.cited_by, "
                "status=excluded.status, updated_at=excluded.updated_at WHERE "
                "(importance, importance_reason, supplied_in, accessed_in, described_in, cited_by, status) IS NOT "
                "(excluded.importance, excluded.importance_reason, excluded.supplied_in, excluded.accessed_in, "
                "excluded.described_in, excluded.cited_by, excluded.status)",
                (episode_id, e["evidence_id"], e["importance"], e["importance_reason"], json.dumps(e["supplied_in"]),
                 json.dumps({"verified": e["accessed_in"], "self_reported": e["self_reported_in"]}),
                 json.dumps(e["described_in"]), json.dumps(e["cited_by"]), e["status"], stamp))
            res = e.get("reinspection_resolution")
            if res:                                   # resolution history is append-only, never deleted
                store.conn.execute(
                    "INSERT OR IGNORE INTO coverage_resolutions(episode_id, evidence_id, flagged_in, request_id, "
                    "resolved_by_json, rule_version, detail_json, created_at) VALUES (?,?,?,?,?,?,?,?)",
                    (episode_id, e["evidence_id"], res["flagged_in"], res["request_id"], json.dumps(res["resolved_by"]),
                     res["rule"], json.dumps({"reason": res["reason"], "importance": e["importance"]},
                                             ensure_ascii=False), stamp))
