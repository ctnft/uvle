"""Coverage ledger (V0.3.2, SCALABLE_LEARNING_ARCHITECTURE §2.4): append-only, one current disposition per subject.

The ledger separates **technical extraction coverage** (which source time was decoded and analysed, at what frame
rate, which candidates were kept, suppressed or excluded by a cap) from **semantic learning coverage** (which retained
evidence an AI pass actually inspected, what still needs reinspection, which gaps remain). Neither is a claim of
understanding:

* inspecting every registered CRITICAL frame does not mean the video was understood;
* heuristic analysis cannot guarantee that every important visual event was detected; the ledger shows where
  nothing was looked at instead.

:func:`rebuild` derives the current dispositions from stored state and appends a row only for subjects whose
disposition (or reason, importance or stage) changed, so a targeted reinspection adds rows for the frames it touched
and leaves every other subject, and every accepted chunk, as it was. Evidence in a chunk's overlap is attributed to its
owning chunk only.
"""
from __future__ import annotations

import json
from typing import Any

from ..orchestration.store import ProjectStore, now
from . import chunks as chunking

LEDGER_VERSION = "coverage-ledger-v1"
STATEMENTS = (
    "Technical coverage describes extraction only. It is not evidence that the content was understood.",
    "Inspecting every registered CRITICAL item does not establish complete understanding of the video.",
    "Heuristic analysis cannot guarantee that every important visual event was detected.",
)

TECHNICAL = ("analyzed_interval", "unanalyzed_interval", "reduced_resolution_interval", "retained_evidence",
             "suppressed_candidate", "budget_excluded_candidate", "boundary_crossing_cue")
SEMANTIC = ("inspected", "not_inspected", "required_reinspection", "completed_reinspection", "unresolved_gap",
            "boundary_gap")


def _current(store: ProjectStore, episode_id: str) -> dict[tuple[str, str, str], dict]:
    """Latest row per (subject kind, subject id, family): one aggregate query."""
    rows = store.query(
        "SELECT l.* FROM coverage_ledger l JOIN (SELECT MAX(id) AS id FROM coverage_ledger WHERE episode_id=? "
        "GROUP BY subject_kind, subject_id, CASE WHEN disposition IN (%s) THEN 't' ELSE 's' END) m ON m.id = l.id"
        % ",".join("?" * len(TECHNICAL)), (episode_id, *TECHNICAL))
    out = {}
    for r in rows:
        family = "t" if r["disposition"] in TECHNICAL else "s"
        out[(r["subject_kind"], r["subject_id"], family)] = dict(r)
    return out


def _derive(ws, episode_id: str, report: dict | None, chunks: list[chunking.Chunk]) -> list[dict]:
    store = ws.store
    episode = store.one("SELECT duration_seconds FROM episodes WHERE id=?", (episode_id,))
    duration_ms = int(round((episode["duration_seconds"] or 0) * 1000))
    out: list[dict] = []
    home = (lambda ms: (chunking.owner(chunks, ms).id if chunks and chunking.owner(chunks, ms) else None))
    analysis = ws.path("episodes", episode_id, "analysis", "analysis.json")
    requested_fps = ws.config.get("visual", "analysis_fps")
    if analysis.is_file():
        meta = json.loads(analysis.read_text(encoding="utf-8"))
        fps, frames = meta["fps"], meta["frames"]
        analysed_end = min(duration_ms, int(round(frames * 1000 / fps))) if fps else 0
        spans = [(c.id, c.start_ms, c.end_ms) for c in chunks] or [(None, 0, duration_ms)]
        for cid, lo, hi in spans:
            a_hi = min(hi, analysed_end)
            if a_hi > lo:
                disposition = "reduced_resolution_interval" if fps + 1e-9 < requested_fps else "analyzed_interval"
                reason = (f"analysed at {fps:.4f} fps, below the configured {requested_fps} fps "
                          f"(visual.max_analysis_frames cap)" if disposition != "analyzed_interval"
                          else f"analysed at {fps:.4f} fps")
                out.append({"subject_kind": "interval", "subject_id": cid or f"{episode_id}:{lo}-{a_hi}",
                            "chunk_id": cid, "start_ms": lo, "end_ms": a_hi, "disposition": disposition,
                            "reason": reason})
            if hi > max(lo, a_hi) + int(1000 / max(fps, 0.05)):
                out.append({"subject_kind": "interval", "subject_id": f"{cid or episode_id}:unanalyzed",
                            "chunk_id": cid, "start_ms": max(lo, a_hi), "end_ms": hi,
                            "disposition": "unanalyzed_interval", "reason": "beyond the analysed grid"})
    else:
        out.append({"subject_kind": "interval", "subject_id": f"{episode_id}:all", "chunk_id": None, "start_ms": 0,
                    "end_ms": duration_ms, "disposition": "unanalyzed_interval", "reason": "no analysis grid"})
    for r in store.query("SELECT timestamp_ms, suppressed_because, duplicate_of_ms FROM suppressed_candidates WHERE "
                         "episode_id=? ORDER BY timestamp_ms", (episode_id,)):
        cap = r["suppressed_because"] == "frame_cap"
        out.append({"subject_kind": "candidate", "subject_id": f"t{r['timestamp_ms']:08d}",
                    "chunk_id": home(r["timestamp_ms"]), "start_ms": r["timestamp_ms"], "end_ms": r["timestamp_ms"],
                    "disposition": "budget_excluded_candidate" if cap else "suppressed_candidate",
                    "reason": ("excluded only by visual.max_frames_per_video" if cap else r["suppressed_because"])
                    + (f"; nearest retained at {r['duplicate_of_ms']} ms" if r["duplicate_of_ms"] is not None else "")})
    entries = (report or {}).get("entries", {})
    manifest_path = ws.path("episodes", episode_id, "manifest.json")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {"frames": []}
    for f in manifest["frames"]:
        e = entries.get(f["id"], {})
        imp = e.get("importance")
        cid = home(f["ms"])
        out.append({"subject_kind": "frame", "subject_id": f["id"], "chunk_id": cid, "start_ms": f["ms"],
                    "end_ms": f["ms"], "disposition": "retained_evidence", "importance": imp,
                    "reason": ",".join(f.get("reasons", [])) or f.get("origin", "")})
        if not e:
            continue
        status = e.get("status", "")
        if status == "inspected":
            disp, why = "inspected", "accepted observation with verified access"
        elif imp in ("CRITICAL", "SUPPORTING"):
            ch = chunking.owner(chunks, f["ms"]) if chunks else None
            near = ch is not None and len(chunks) > 1 and (f["ms"] - ch.start_ms < (ch.start_ms - ch.context_start_ms)
                                                          or ch.end_ms - f["ms"] <= ch.context_end_ms - ch.end_ms)
            disp, why = ("boundary_gap" if near else "unresolved_gap"), status
        else:
            disp, why = "not_inspected", status
        out.append({"subject_kind": "frame", "subject_id": f["id"], "chunk_id": cid, "start_ms": f["ms"],
                    "end_ms": f["ms"], "disposition": disp, "importance": imp, "reason": why,
                    "stage_key": (e.get("described_in") or [None])[-1] if isinstance(e.get("described_in"), list)
                    else None})
    for r in store.query("SELECT id, status, request_json FROM reinspection_requests WHERE episode_id=? ORDER BY id",
                         (episode_id,)):
        spec = json.loads(r["request_json"] or "{}")
        at = spec.get("at", spec.get("start"))
        ms = int(round(at * 1000)) if isinstance(at, (int, float)) else None
        out.append({"subject_kind": "reinspection", "subject_id": str(r["id"]), "chunk_id": home(ms) if ms is not None
                    else None, "start_ms": ms, "end_ms": ms,
                    "disposition": "completed_reinspection" if r["status"] == "complete" else "required_reinspection",
                    "reason": f"request {r['status']}"})
    if chunks and len(chunks) > 1:
        cues = manifest.get("cues", [])
        spans = chunking.assign(chunks, ({"id": c["id"], "start_ms": c["start_ms"], "end_ms": c["end_ms"]}
                                         for c in cues), key="start_ms")
        for cid, a in spans.items():
            for cue in a["crossing"]:
                out.append({"subject_kind": "cue", "subject_id": cue, "chunk_id": cid, "start_ms": None,
                            "end_ms": None, "disposition": "boundary_crossing_cue",
                            "reason": "narration continues across the chunk boundary; carried as context"})
    return out


def rebuild(ws, episode_id: str, *, report: dict | None = None, chunk_plan: list[chunking.Chunk] | None = None) -> dict:
    """Append the dispositions that changed since the last rebuild. Returns counts."""
    store = ws.store
    derived = _derive(ws, episode_id, report, chunk_plan or [])
    current = _current(store, episode_id)
    appended = 0
    stamp = now()
    with store.transaction():
        for d in derived:
            family = "t" if d["disposition"] in TECHNICAL else "s"
            prev = current.get((d["subject_kind"], d["subject_id"], family))
            same = prev is not None and all(prev.get(k) == d.get(k) for k in ("disposition", "reason", "importance",
                                                                              "stage_key", "chunk_id"))
            if same:
                continue
            store.conn.execute(
                "INSERT INTO coverage_ledger(episode_id, subject_kind, subject_id, chunk_id, start_ms, end_ms, "
                "disposition, importance, reason, rule_version, stage_key, task_id, detail_json, recorded_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (episode_id, d["subject_kind"], d["subject_id"], d.get("chunk_id"), d.get("start_ms"), d.get("end_ms"),
                 d["disposition"], d.get("importance"), d.get("reason", ""), LEDGER_VERSION, d.get("stage_key"),
                 d.get("task_id"), json.dumps({"previous": prev["disposition"] if prev else None}), stamp))
            appended += 1
    return {"derived": len(derived), "appended": appended}


def summary(store: ProjectStore, episode_id: str) -> dict[str, Any]:
    cur = _current(store, episode_id)
    counts: dict[str, int] = {}
    technical_ms = {"analyzed": 0, "reduced_resolution": 0, "unanalyzed": 0}
    critical = {"retained": 0, "inspected": 0, "gaps": 0}
    for (kind, _sid, _fam), row in cur.items():
        counts[row["disposition"]] = counts.get(row["disposition"], 0) + 1
        if kind == "interval" and row["start_ms"] is not None and row["end_ms"] is not None:
            span = row["end_ms"] - row["start_ms"]
            key = {"analyzed_interval": "analyzed", "reduced_resolution_interval": "reduced_resolution",
                   "unanalyzed_interval": "unanalyzed"}.get(row["disposition"])
            if key:
                technical_ms[key] += span
        if kind == "frame" and row["importance"] == "CRITICAL":
            if row["disposition"] == "retained_evidence":
                critical["retained"] += 1
            elif row["disposition"] == "inspected":
                critical["inspected"] += 1
            elif row["disposition"] in ("unresolved_gap", "boundary_gap"):
                critical["gaps"] += 1
    return {"ledger_version": LEDGER_VERSION, "dispositions": dict(sorted(counts.items())),
            "technical_coverage_ms": technical_ms, "critical": critical, "statements": list(STATEMENTS)}
