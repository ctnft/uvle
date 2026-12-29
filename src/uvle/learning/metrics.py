"""Learning workload metrics (V0.3.1, read-only).

Everything here is computed from stored artifacts: ``ai_calls`` (CLI-reported usage, turns and tool use),
``ai_tasks``, and the task directories (prompt, frames, validation). Nothing is written.

Rules:
* Token categories are reported separately and never summed. Their sum is not a measure of subscription use.
* Calls are grouped by a *scope* (run, task kind, prompt version) so incompatible measurements are not mixed.
* Tool requests grouped in one assistant message are reported as such. Concurrent execution is not observable
  from the CLI output and is never inferred, neither from grouping nor from the number of turns.
* Logical bytes (file sizes) and physical bytes (distinct files on disk; hardlinks counted once) are kept apart.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

TOKEN_KEYS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")
METRICS_VERSION = "learn-metrics-v1"


def _tokens(usage: dict) -> dict:
    inner = (usage or {}).get("usage") or {}
    out = {k: int(inner.get(k) or 0) for k in TOKEN_KEYS}
    out["thinking_tokens"] = int(((inner.get("output_tokens_details") or {}).get("thinking_tokens")) or 0)
    return out


def grouping_summary(groups: list[dict] | None) -> dict | None:
    """Summary of tool requests per assistant message; None when the call recorded no grouping."""
    if groups is None:
        return None
    with_tools = [g["tools"] for g in groups if g.get("tools")]
    reads = [sum(1 for t in tools if t == "Read") for tools in with_tools]
    read_msgs = [r for r in reads if r]
    return {"assistant_messages": len(groups), "messages_with_tool_requests": len(with_tools),
            "read_messages": len(read_msgs), "max_reads_per_message": max(read_msgs, default=0),
            "mean_reads_per_read_message": round(sum(read_msgs) / len(read_msgs), 2) if read_msgs else 0.0,
            "messages_with_multiple_reads": sum(1 for r in read_msgs if r >= 2),
            "grouped_read_ratio": round(sum(1 for r in read_msgs if r >= 2) / len(read_msgs), 3) if read_msgs else 0.0,
            "structured_output_requests": sum(t.count("StructuredOutput") for t in with_tools),
            "concurrent_execution": "not observable from CLI output"}


def files_bytes(paths) -> dict:
    """Logical bytes (sum of sizes) and physical bytes (each distinct file once, by device and file id)."""
    logical, physical, seen, count = 0, 0, set(), 0
    for p in paths:
        try:
            st = os.stat(p)
        except OSError:
            continue
        count += 1
        logical += st.st_size
        key = (st.st_dev, st.st_ino) if st.st_ino else ("path", str(p))
        if key not in seen:
            seen.add(key)
            physical += st.st_size
    return {"files": count, "logical_bytes": logical, "physical_bytes": physical}


def _task_payload(task_dir: Path | None) -> dict:
    if task_dir is None or not task_dir.is_dir():
        return {"prompt_bytes": None, "frames": None, "frame_bytes": None}
    prompt = task_dir / "prompt.md"
    frames = sorted((task_dir / "frames").glob("*")) if (task_dir / "frames").is_dir() else []
    return {"prompt_bytes": prompt.stat().st_size if prompt.is_file() else None, "frames": len(frames),
            "frame_bytes": sum(f.stat().st_size for f in frames)}


def _validation(task_dir: Path | None) -> dict | None:
    path = task_dir / "validation.json" if task_dir else None
    if path is None or not path.is_file():
        return None
    v = json.loads(path.read_text(encoding="utf-8"))
    if "accepted" in v:                                   # visual
        accepted = v.get("accepted", [])
        return {"kind": "visual", "accepted": len(accepted), "rejected": len(v.get("rejected", [])),
                "flagged": sum(1 for a in accepted if a.get("flags")),
                "legibility": _count(a.get("legibility") for a in accepted),
                "needs_reinspection": sum(1 for a in accepted if a.get("needs_reinspection")),
                "numbers": sum(len(a.get("numbers") or []) for a in accepted),
                "visible_text_chars": sum(len(a.get("visible_text") or "") for a in accepted),
                "description_chars": sum(len(a.get("description") or "") for a in accepted),
                "warnings": len(v.get("warnings", [])), "access_verified": v.get("access_verified")}
    counts = v.get("counts") or {}
    return {"kind": "synthesis", "counts": counts, "rules_version": v.get("rules_version")}


def _count(values) -> dict[str, int]:
    out: dict[str, int] = {}
    for v in values:
        out[str(v)] = out.get(str(v), 0) + 1
    return out


def call_metrics(ws, episode_id: str, *, run_id: int | None = None) -> list[dict]:
    sql = ("SELECT a.id, a.run_id, a.task_id, a.duration_ms, a.outcome, a.usage_json, t.kind, t.prompt_version, "
           "t.package_path, t.attempts FROM ai_calls a JOIN ai_tasks t ON t.id=a.task_id WHERE t.episode_id=?")
    params: list = [episode_id]
    if run_id is not None:
        sql += " AND a.run_id=?"
        params.append(run_id)
    out = []
    for r in ws.store.query(sql + " ORDER BY a.id", tuple(params)):
        rec = json.loads(r["usage_json"] or "{}")
        usage = rec.get("usage") or {}
        task_dir = ws.resolve(r["package_path"]) if r["package_path"] else None
        tool_uses = rec.get("tool_uses") or {}
        out.append({"call_id": r["id"], "run_id": r["run_id"], "task_id": r["task_id"], "kind": r["kind"],
                    "prompt_version": r["prompt_version"], "outcome": r["outcome"],
                    "followup": "-visual-x" in r["task_id"], "attempts": r["attempts"],
                    "wall_seconds": round((r["duration_ms"] or 0) / 1000, 1),
                    "turns": usage.get("num_turns"), "tokens": _tokens(usage),
                    "tool_uses": tool_uses, "reads": int(tool_uses.get("Read", 0)),
                    "files_read": len(rec.get("files_read") or []),
                    "tool_grouping": grouping_summary(rec.get("tool_groups")),
                    "payload": _task_payload(task_dir), "validation": _validation(task_dir)})
    return out


def aggregate(calls: list[dict], source_minutes: float | None, accepted_records: int | None) -> list[dict]:
    """One row per scope (run, kind, prompt version), with the derived metrics of docs/V0_3_1_PROPOSAL.md §2."""
    scopes: dict[tuple, list[dict]] = {}
    for c in calls:
        scopes.setdefault((c["run_id"], c["kind"], c["prompt_version"]), []).append(c)
    rows = []
    for (run, kind, version), cs in sorted(scopes.items(), key=lambda kv: (kv[0][0], kv[0][1], str(kv[0][2]))):
        tok = {k: sum(c["tokens"][k] for c in cs) for k in (*TOKEN_KEYS, "thinking_tokens")}
        turns = sum(c["turns"] or 0 for c in cs)
        frames = sum((c["payload"]["frames"] or 0) for c in cs)
        wall = round(sum(c["wall_seconds"] for c in cs), 1)
        grouped = [c["tool_grouping"] for c in cs if c["tool_grouping"]]
        row = {"run_id": run, "kind": kind, "prompt_version": version, "calls": len(cs),
               "followup_calls": sum(1 for c in cs if c["followup"]),
               "retry_calls": sum(max(0, (c["attempts"] or 1) - 1) for c in cs),
               "wall_seconds": wall, "turns": turns, "tokens": tok, "supplied_frames": frames,
               "turns_per_call": round(turns / len(cs), 2), "frames_per_call": round(frames / len(cs), 2),
               "turns_per_frame": round(turns / frames, 3) if frames else None,
               "output_tokens_per_frame": round(tok["output_tokens"] / frames, 1) if frames else None,
               "cache_read_per_turn": round(tok["cache_read_input_tokens"] / turns, 1) if turns else None,
               "cache_read_amplification": (round(tok["cache_read_input_tokens"] / tok["cache_creation_input_tokens"], 3)
                                            if tok["cache_creation_input_tokens"] else None),
               "cache_reuse": (round(tok["cache_read_input_tokens"] / (tok["cache_read_input_tokens"]
                               + tok["cache_creation_input_tokens"] + tok["input_tokens"]), 3)
                               if (tok["cache_read_input_tokens"] + tok["cache_creation_input_tokens"]) else None),
               "prompt_bytes": sum(c["payload"]["prompt_bytes"] or 0 for c in cs),
               "grouping_recorded_calls": len(grouped),
               "assistant_messages": sum(g["assistant_messages"] for g in grouped) if grouped else None,
               "max_reads_per_message": max((g["max_reads_per_message"] for g in grouped), default=None),
               "grouped_read_ratio": (round(sum(g["messages_with_multiple_reads"] for g in grouped)
                                            / max(1, sum(g["read_messages"] for g in grouped)), 3) if grouped else None)}
        if source_minutes:
            row["per_source_minute"] = {"calls": round(len(cs) / source_minutes, 2),
                                        "wall_seconds": round(wall / source_minutes, 1),
                                        **{k: round(v / source_minutes) for k, v in tok.items()}}
        rows.append(row)
    if accepted_records:
        total = {k: sum(c["tokens"][k] for c in calls if c["kind"].startswith("learn_")) for k in TOKEN_KEYS}
        rows.append({"scope": "learning calls per accepted record", "accepted_records": accepted_records,
                     **{k: round(v / accepted_records) for k, v in total.items()}})
    return rows


def storage(ws, episode_id: str) -> dict:
    short = episode_id.removeprefix("SRC-")
    ep_files = [p for p in ws.episode_dir(episode_id).rglob("*") if p.is_file()]
    task_root = ws.path("ai", "tasks")
    task_files = [p for d in (task_root.iterdir() if task_root.is_dir() else []) if short in d.name
                  for p in d.rglob("*") if p.is_file()]
    episode = ws.store.one("SELECT size_bytes FROM episodes WHERE id=?", (episode_id,))
    both = files_bytes(ep_files + task_files)
    return {"source_bytes": episode["size_bytes"] if episode else None, "episode_evidence": files_bytes(ep_files),
            "task_directories": files_bytes(task_files), "combined": both,
            "storage_amplification_logical": (round(both["logical_bytes"] / episode["size_bytes"], 2)
                                              if episode and episode["size_bytes"] else None),
            "storage_amplification_physical": (round(both["physical_bytes"] / episode["size_bytes"], 2)
                                               if episode and episode["size_bytes"] else None)}


def report(ws, episode_id: str, *, run_id: int | None = None) -> dict:
    ep = ws.store.one("SELECT duration_seconds FROM episodes WHERE id=?", (episode_id,))
    minutes = (ep["duration_seconds"] / 60) if ep and ep["duration_seconds"] else None
    accepted = ws.store.one("SELECT COUNT(*) FROM knowledge_records WHERE episode_id=? AND validation_status="
                            "'supported'", (episode_id,))[0]
    calls = call_metrics(ws, episode_id, run_id=run_id)
    cov = {f"{r['importance']}:{r['status']}": r["n"] for r in ws.store.query(
        "SELECT importance, status, COUNT(*) AS n FROM evidence_coverage WHERE episode_id=? GROUP BY 1, 2",
        (episode_id,))}
    return {"metrics_version": METRICS_VERSION, "episode": episode_id, "run_id": run_id,
            "source_minutes": round(minutes, 3) if minutes else None, "accepted_records": accepted,
            "scopes": aggregate(calls, minutes, accepted if run_id is None or calls else None),
            "coverage": cov, "storage": storage(ws, episode_id), "calls": calls,
            "notes": ["token categories are separate quantities and are never summed",
                      "turns is the CLI-reported num_turns, not the number of model round trips: V0.3.1 measured "
                      "15 turns for a call whose 13 Reads were all requested in one assistant message; use "
                      "assistant_messages (calls with recorded grouping) for round trips",
                      "compare only rows of the same scope (run, kind, prompt version)",
                      "tool requests grouped in one message are not proof of concurrent execution"]}
