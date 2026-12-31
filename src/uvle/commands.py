"""Handlers for the V0.2 workspace commands (wired up in cli.py)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import cache as cache_mod
from .ai.pilot import OUTPUT_SCHEMA, build_package, require_supervision, run_task, validate_output
from .ai.runner import AIPolicyError, BudgetExceeded, ClaudeCodeRunner
from .config import LoadedConfig
from .orchestration.pipeline import Pipeline, episode_status, tools_from
from .sources.manager import SourceManager
from .transcript.subtitles import format_ts
from .util.hashing import fingerprint
from .util.resources import ResourceError
from .visual.reinspect import Reinspector, RequestError
from .workspace import Workspace, WorkspaceError, workspaces_root


def _out(data: Any, as_json: bool, text: str | None = None) -> None:
    if as_json or text is None:
        print(json.dumps(data, indent=2, ensure_ascii=False, default=str))
    else:
        print(text)


def _open(args: argparse.Namespace, config: LoadedConfig, root: Path, *, view: bool = False) -> Workspace:
    """``view=True`` for status and inspection commands: logically read-only (ADR-025)."""
    return Workspace.open(args.workspace, config, root, view=view)


def _episode(ws: Workspace, value: str | None) -> str:
    rows = ws.store.query("SELECT id, episode_number FROM episodes ORDER BY queue_position")
    if value is None:
        if len(rows) == 1:
            return rows[0]["id"]
        raise WorkspaceError("several episodes in workspace; pass --episode <SRC-id or episode number>")
    for r in rows:
        if value == r["id"] or (value.isdigit() and r["episode_number"] == int(value)):
            return r["id"]
    raise WorkspaceError(f"no episode {value!r} in workspace")


# -- workspace / import / episodes ------------------------------------------------------
def cmd_workspace(args, config, root) -> int:
    if args.workspace_command == "create":
        ws = Workspace.create(args.name, config, root)
        print(f"created workspace {ws.name} at {ws.root}")
        ws.close()
        return 0
    if args.workspace_command in ("promote", "technical-transfer", "promotion-recover"):
        from .commands_v04 import cmd_promote, cmd_promotion_recover
        return (cmd_promotion_recover if args.workspace_command == "promotion-recover" else cmd_promote)(args, config, root)
    if args.workspace_command == "clone":
        from .learning.experiment import clone_workspace
        ws = clone_workspace(args.source, args.name, config, root)
        if args.provisional:
            from .learning.provisional import mark_workspace
            mark_workspace(ws)
            print("marked as a provisional workspace (permanent): results are never authoritative, compile no Skill and "
                  "are never promoted. Model calls still need an approved session")
        print(f"created isolated copy {ws.name} of {args.source} at {ws.root}")
        ws.close()
        return 0
    base = workspaces_root(config, root)
    names = sorted(p.name for p in base.iterdir() if (p / "workspace.json").is_file()) if base.is_dir() else []
    _out(names, args.json, "\n".join(names) or "(no workspaces)")
    return 0


def cmd_import(args, config, root) -> int:
    ws = _open(args, config, root)
    try:
        report = SourceManager(ws, tools_from(ws)).import_paths([Path(p) for p in args.paths], args.recursive)
    finally:
        ws.close()
    data = {"counts": report.counts(), "outcomes": [o.__dict__ for o in report.outcomes],
            "orphan_subtitles": report.orphan_subtitles, "not_found": report.skipped}
    lines = [f"{o.status:9} {o.episode_id or '-':17} {Path(o.path).name}  subtitles={len(o.subtitles)}"
             + (f"  ({o.message})" if o.message else "") for o in report.outcomes]
    lines += [f"orphan subtitle (no matching video): {Path(s).name}" for s in report.orphan_subtitles]
    lines += [f"not found: {s}" for s in report.skipped]
    lines.append(json.dumps(report.counts()))
    _out(data, args.json, "\n".join(lines))
    failed = report.counts().get("failed", 0) + len(report.skipped)
    return 1 if failed else 0


def cmd_episodes(args, config, root) -> int:
    ws = _open(args, config, root, view=True)
    try:
        rows = episode_status(ws)
    finally:
        ws.close()
    text = "\n".join(f"{r['id']}  ep={r['episode_number'] or '-':>4}  {r['duration_seconds'] or 0:7.1f}s  "
                     f"stages {r['stages_complete']}/{r['stages_total']}  frames={r['frames']:4}  cues={r['cues']:4}  "
                     f"{r['display_name']}" for r in rows) or "(no episodes)"
    _out(rows, args.json, text)
    return 0


# -- preprocessing ---------------------------------------------------------------------------
def _run_pipeline(ws: Workspace, episodes: list[str] | None, command: str, max_episodes: int | None,
                  quiet: bool) -> int:
    pipeline = Pipeline(ws, log=(lambda m: None) if quiet else (lambda m: print(m, flush=True)))
    try:
        results = pipeline.run(episodes, command=command, max_episodes=max_episodes)
    except KeyboardInterrupt:
        print("interrupted; completed work is checkpointed - run `uvle resume` to continue", file=sys.stderr)
        return 130
    worst = 0
    for r in results:
        stages = " ".join(f"{k}={v}" for k, v in r.stages.items())
        print(f"{r.episode_id}: {r.status}  {stages}" + (f"  error: {r.error}" if r.error else ""))
        if r.status == "paused":
            worst = max(worst, 3)
        elif r.status != "complete":
            worst = max(worst, 1)
    return worst


def cmd_preprocess(args, config, root) -> int:
    ws = _open(args, config, root)
    try:
        if args.batch:
            episodes = None if not args.episode else [_episode(ws, e) for e in args.episode]
        else:
            episodes = [_episode(ws, args.episode[0] if args.episode else None)]
        return _run_pipeline(ws, episodes, "preprocess --batch" if args.batch else "preprocess", args.max_episodes,
                             args.quiet)
    finally:
        ws.close()


def cmd_resume(args, config, root) -> int:
    ws = _open(args, config, root)
    try:
        pending = [r["id"] for r in episode_status(ws) if r["stages_complete"] < r["stages_total"]]
        if not pending:
            print("nothing to resume: all episodes complete (stage fingerprints are re-checked by `preprocess`)")
            return 0
        print(f"resuming {len(pending)} episode(s)")
        return _run_pipeline(ws, pending, "resume", args.max_episodes, args.quiet)
    finally:
        ws.close()


def cmd_status(args, config, root) -> int:
    ws = _open(args, config, root, view=True)
    try:
        episodes = episode_status(ws)
        runs = [dict(r) for r in ws.store.query("SELECT id, command, status, started_at, finished_at FROM runs "
                                                "ORDER BY id DESC LIMIT 5")]
        issues = [dict(r) for r in ws.store.query("SELECT severity, code, episode_id, stage, message FROM issues "
                                                  "ORDER BY id DESC LIMIT 10")]
        ai = {r["outcome"]: r["n"] for r in ws.store.query("SELECT outcome, COUNT(*) AS n FROM ai_calls GROUP BY outcome")}
        tasks = [dict(r) for r in ws.store.query("SELECT id, status, attempts FROM ai_tasks ORDER BY created_at")]
    finally:
        ws.close()
    data = {"workspace": args.workspace, "episodes": episodes, "recent_runs": runs, "recent_issues": issues,
            "ai_calls_by_outcome": ai, "ai_calls_total": sum(ai.values()), "ai_tasks": tasks}
    lines = [f"workspace {args.workspace}: {len(episodes)} episode(s)"]
    for e in episodes:
        lines.append(f"  {e['id']} ep={e['episode_number']}  " + " ".join(f"{s}:{v}" for s, v in e["stage_status"].items()))
    lines.append(f"AI calls: {sum(ai.values())} {json.dumps(ai)}")
    for i in issues[:5]:
        lines.append(f"  [{i['severity']}] {i['code']} {i['episode_id'] or ''} {i['stage'] or ''}: {i['message'][:120]}")
    _out(data, args.json, "\n".join(lines))
    return 0


# -- reinspection / evidence --------------------------------------------------------------------
def _request_from_args(args) -> dict | list:
    if args.request_file:
        return json.loads(Path(args.request_file).read_text(encoding="utf-8"))
    if args.at is not None and not (args.roi or args.context):
        return {"kind": "frame", "at": args.at}
    if args.range:
        req: dict = {"kind": "range", "start": args.range[0], "end": args.range[1]}
        if args.fps:
            req["fps"] = args.fps
        return req
    if args.original:
        return {"kind": "original", "frame_id": args.original}
    if args.roi:
        req = {"kind": "roi", "box": args.roi}
        req.update({"frame_id": args.frame} if args.frame else {"at": args.at})
        if args.upscale:
            req["upscale"] = args.upscale
        return req
    if args.before_after:
        req = {"kind": "before_after", "frame_id": args.before_after}
        if args.span:
            req["span"] = args.span
        if args.count:
            req["count"] = args.count
        return req
    if args.context:
        req = {"kind": "context"}
        req.update({"frame_id": args.frame} if args.frame else {"at": args.at})
        if args.cues is not None:
            req["cues"] = args.cues
        return req
    raise RequestError("specify one of --at, --range, --original, --roi, --before-after, --context, --request-file")


def cmd_inspect(args, config, root) -> int:
    ws = _open(args, config, root)
    try:
        episode = _episode(ws, args.episode)
        request = _request_from_args(args)
        inspector = Reinspector(ws, episode, "cli")
        results = inspector.execute_batch(request if isinstance(request, list) else [request])
        Pipeline(ws).process_episode(episode)        # refresh manifest/timeline with new evidence (others reused)
    except RequestError as exc:
        print(f"invalid request: {exc}", file=sys.stderr)
        return 2
    finally:
        ws.close()
    _out(results, True)
    return 0 if all(r["status"] == "complete" for r in results) else 2


def cmd_evidence(args, config, root) -> int:
    ws = _open(args, config, root)
    try:
        episode = _episode(ws, args.episode)
        if args.evidence_command == "extract":
            task_id, task_dir, package, _prompt = build_package(ws, episode, args.segment, max_frames=args.max_frames)
            data = {"package_dir": str(task_dir), "task_id": task_id, "frames": len(package["frames"]),
                    "cues": len(package["cues"]), "frames_not_attached": len(package["frames_not_attached"])}
            _out(data, args.json, f"evidence package written to {task_dir}\n{json.dumps(data)}")
            return 0
        if args.evidence_command == "coverage":
            return _coverage(ws, episode, args)
        manifest = json.loads((ws.episode_dir(episode) / "manifest.json").read_text(encoding="utf-8"))
    finally:
        ws.close()
    kind = args.kind
    if kind == "frames":
        rows = manifest["frames"]
        text = "\n".join(f"{f['id']}  {format_ts(f['ms'])}  {'+'.join(f['reasons']):40}  cues={','.join(c[-4:] for c in f['cues_during'])}  {f['path']}" for f in rows)
    elif kind == "cues":
        rows = manifest["cues"]
        text = "\n".join(f"{c['id']}  {format_ts(c['start_ms'])}-{format_ts(c['end_ms'])}  {c['text']}" for c in rows)
    elif kind == "segments":
        rows = manifest["segments"]
        text = "\n".join(f"{s['id']}  {format_ts(s['start_ms'])}-{format_ts(s['end_ms'])}  frames={len(s['frame_ids'])}  cues={len(s['cue_ids'])}" for s in rows)
    elif kind == "changes":
        rows = manifest["visual_changes"]
        text = "\n".join(f"{format_ts(c['start_ms'])} -> {format_ts(c['settled_ms'])}  cells={c['changed_cells']:3}  max={c['max_cell']:.3f}  colour_only={c['colour_only']}  transient={c['transient']}  bbox={c['bbox']}" for c in rows)
    else:
        rows = manifest["scene_boundaries"]
        text = "\n".join(f"{s['id']}  {format_ts(s['ms'])}  score={s['score']}" for s in rows) or "(no scene boundaries)"
    _out(rows, args.json, text)
    return 0


def _coverage(ws: Workspace, episode: str, args) -> int:
    from .evaluation.coverage import compare
    pipeline = Pipeline(ws)
    grid = pipeline.load_grid(episode)
    duration = float(ws.store.one("SELECT duration_seconds FROM episodes WHERE id=?", (episode,))[0])
    rows = ws.store.query("SELECT timestamp_ms, origin FROM frames WHERE episode_id=? ORDER BY timestamp_ms", (episode,))
    adaptive = [r["timestamp_ms"] for r in rows if r["origin"] == "selection"]
    every = lambda step: [round(k * step * 1000) for k in range(int(duration / step) + 1) if k * step < duration]
    strategies = {"fixed_3s": every(3.0), "fixed_1s": every(1.0),
                  f"fixed_equal_budget_{duration / max(1, len(adaptive)):.2f}s": every(duration / max(1, len(adaptive))),
                  "adaptive": adaptive, "adaptive_plus_reinspection": [r["timestamp_ms"] for r in rows]}
    threshold = args.threshold if args.threshold is not None else ws.config.get("visual", "cell_change_threshold")
    report = compare(grid, strategies, threshold, args.min_interval)
    report["episode"] = episode
    if args.json:
        _out(report, True)
        return 0
    lines = [f"reference: {report['reference_frames']} analysis frames @ {report['analysis_fps']} fps, grid "
             f"{report['grid']}, threshold {threshold}"]
    for name, r in report["strategies"].items():
        lines.append(f"{name:34} frames={r['frames']:4}  represented={r['represented_ratio']:.1%}  "
                     f"unrepresented={r['unrepresented_seconds']:6.2f}s  held-but-unrepresented={r['unrepresented_held_seconds']:5.2f}s"
                     f" in {len(r['unrepresented_held_intervals'])} interval(s)")
    _out(report, False, "\n".join(lines))
    return 0


def cmd_cache(args, config, root) -> int:
    ws = _open(args, config, root)
    try:
        if args.cache_command == "inspect":
            report = cache_mod.inspect(ws)
            lines = [f"{report['workspace']}  total {report['total_bytes'] / 1024**2:.1f} MB  "
                     f"(db {report['database_bytes'] / 1024**2:.1f} MB, ai {report['ai_tasks_bytes'] / 1024**2:.1f} MB)"]
            for ep, parts in report["episodes"].items():
                lines.append(f"  {ep}: " + "  ".join(f"{k}={v / 1024**2:.1f}MB" for k, v in parts.items()))
            _out(report, args.json, "\n".join(lines))
            return 0
        episodes = [_episode(ws, e) for e in args.episode] if args.episode else None
        result = cache_mod.clean(ws, args.what, episodes, apply=args.yes)
    finally:
        ws.close()
    verb = "removed" if result["applied"] else "would remove (dry run; pass --yes to delete)"
    _out(result, args.json, f"{verb} {result['bytes'] / 1024**2:.1f} MB: " + ", ".join(result["paths"]) if result["paths"]
         else "nothing to remove")
    return 0


# -- AI pilot ----------------------------------------------------------------------------------
def _runner(ws: Workspace, max_calls: int, *, in_session: bool = False) -> ClaudeCodeRunner:
    c = ws.config
    from .learning.provisional import PathwayError, require_active
    try:
        require_active(ws.store, c, in_session=in_session)
    except PathwayError as exc:
        raise AIPolicyError(str(exc)) from exc
    budget = min(max_calls, c.get("ai", "max_calls_per_run"))
    return ClaudeCodeRunner(ws.store, c.get("ai", "claude_executable"), c.get("ai", "call_timeout_seconds"),
                            c.get("ai", "model"), budget)


def cmd_pilot(args, config, root) -> int:
    ws = _open(args, config, root)
    try:
        episode = _episode(ws, args.episode)
        require_supervision(args.yes, sys.stdin.isatty(), 1, ws.config.get("ai", "unattended_batch"))
        runner = _runner(ws, args.max_calls)
        auth = runner.preflight()
        manifest = json.loads((ws.episode_dir(episode) / "manifest.json").read_text(encoding="utf-8"))
        segments = args.segment or [s["seq"] for s in manifest["segments"]]
        run_id = ws.store.start_run("pilot", fingerprint(ws.config.values), __import__("uvle").__version__)
        print(f"supervised pilot: {episode}, segments {segments}, budget {runner.max_calls} call(s), auth "
              f"{auth['authMethod']}/{auth['subscriptionType']}", flush=True)
        summary, status = [], "complete"
        try:
            for seq in segments:
                task_id, task_dir, package, prompt = build_package(ws, episode, seq, max_frames=args.max_frames)
                outcome = run_task(ws, runner, run_id, episode, task_id, task_dir, package, prompt, "pilot_segment")
                summary.append(_task_line(outcome))
                print(json.dumps(summary[-1], ensure_ascii=False), flush=True)
                if outcome.status == "paused":
                    status = "paused"
                    print("usage limit reached: task paused; rerun the same command later to resume", file=sys.stderr)
                    break
                if args.followup and outcome.status == "complete":
                    status = _followup(ws, runner, run_id, episode, seq, task_dir, summary) or status
        except BudgetExceeded as exc:
            status = "budget_exhausted"
            print(f"stopped: {exc}", file=sys.stderr)
        finally:
            ws.store.finish_run(run_id, status, {"tasks": summary, "calls": runner.calls_in_run(run_id)})
        print(f"pilot {status}: {runner.calls_in_run(run_id)} Claude call(s) used in this run")
        return 0 if status == "complete" else 3
    except AIPolicyError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 4
    finally:
        ws.close()


def _task_line(outcome) -> dict:
    v = outcome.validation or {}
    return {"task": outcome.task_id, "status": outcome.status, "reused": outcome.reused,
            "outcome": outcome.call.outcome if outcome.call else "reused", "accepted": v.get("counts_accepted"),
            "rejected": v.get("items_rejected"), "warnings": len(v.get("warnings", [])),
            "embedded_instructions": len(v.get("embedded_instructions", []))}


def _followup(ws, runner, run_id, episode, seq, task_dir, summary) -> str | None:
    result = json.loads((task_dir / "result.json").read_text(encoding="utf-8"))
    requests = [{k: v for k, v in r.items() if k != "reason"} for r in result.get("reinspection_requests", [])]
    if not requests:
        return None
    inspector = Reinspector(ws, episode, f"ai:{task_dir.name}")
    executed = inspector.execute_batch(requests)
    frames, regions = [], []
    for item in executed:
        res = item.get("result") or {}
        frames += res.get("frames", [])
        regions += res.get("regions", [])
    Pipeline(ws).process_episode(episode)                    # promote new evidence into manifest/timeline
    manifest = json.loads((ws.episode_dir(episode) / "manifest.json").read_text(encoding="utf-8"))
    by_id = {f["id"]: f for f in manifest["frames"]}
    extra = [by_id[f["id"]] for f in frames if f["id"] in by_id]
    followup = {"requests": result.get("reinspection_requests", []),
                "executed": [{"status": e["status"], "error": e.get("error")} for e in executed]}
    if not extra and not regions:
        summary.append({"followup": "no new evidence", "executed": followup["executed"]})
        return None
    task_id, fdir, package, prompt = build_package(ws, episode, seq, extra_frames=extra, regions=regions,
                                                   followup_of=followup)
    outcome = run_task(ws, runner, run_id, episode, task_id, fdir, package, prompt, "pilot_followup")
    summary.append(_task_line(outcome))
    print(json.dumps(summary[-1], ensure_ascii=False), flush=True)
    return "paused" if outcome.status == "paused" else None


def cmd_selftest(args, config, root) -> int:
    from .ai.security_test import run_ai4
    from .learning.selftest import run_learning_injection
    try:
        ws = _open(args, config, root)
    except WorkspaceError:
        ws = Workspace.create(args.workspace, config, root)
    try:
        require_supervision(args.yes, sys.stdin.isatty(), 1, False)
        if args.selftest_command == "learn":
            report = run_learning_injection(ws, _runner(ws, 2))
        else:
            report = run_ai4(ws, _runner(ws, 1))
    except AIPolicyError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 4
    finally:
        ws.close()
    _out(report, True)
    return 0 if report["passed"] else 1


__all__ = ["cmd_workspace", "cmd_import", "cmd_episodes", "cmd_preprocess", "cmd_resume", "cmd_status", "cmd_inspect",
           "cmd_evidence", "cmd_cache", "cmd_pilot", "cmd_selftest", "OUTPUT_SCHEMA", "validate_output",
           "ResourceError"]
