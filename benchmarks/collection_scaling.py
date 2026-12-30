"""Collection and long-video scaling benchmark (V0.3.2). SIMULATED workloads; no AI, no network, no private media.

One synthetic lesson is generated with FFmpeg and preprocessed by the real pipeline; collections are built from
database- and file-level clones of it (``uvle.util.synth_collection``), so every number measures UVLE's deterministic
work (planning, review sync, chunking, checkpoint reload), never model behaviour or real media.

Workloads:
* chunk plans and bounded-memory chunk summaries for 3 min, 30 min, 2 h and 4 h (synthetic analysis grids);
* collection planning for 100, 500 and 1,000 episodes: first plan, cached re-plan, add one episode to 100, reopen;
* a resumed session over completed episodes (fake learner): calls made for already learned episodes.

Usage (from the repository root, FFmpeg on PATH):
    PYTHONPATH=src python benchmarks/collection_scaling.py [--collections 100 500 1000] [--json]
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
import tracemalloc
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from benchmarks.learn_plan_scaling import build_episode  # noqa: E402
from tests.support import config  # noqa: E402
from tests.test_learning import FakeLearner  # noqa: E402
from uvle.ai.runner import ClaudeCodeRunner  # noqa: E402
from uvle.collection import chunks as ch  # noqa: E402
from uvle.collection import manifest as cm  # noqa: E402
from uvle.collection import planner  # noqa: E402
from uvle.session import model, scheduler  # noqa: E402
from uvle.util import synth_collection as sc  # noqa: E402
from uvle.workspace import Workspace  # noqa: E402


def timed(fn):
    t = time.perf_counter()
    out = fn()
    return out, round(time.perf_counter() - t, 3)


def long_video(ws, template) -> list[dict]:
    rows = []
    cols, rws, fps = 16, 9, 2.0
    size = cols * rws * 3
    for n, (label, minutes) in enumerate((("3 min", 3), ("30 min", 30), ("2 h", 120), ("4 h", 240)), 1):
        episode = sc.clone_episode(ws, template, n)          # one source per duration
        analysis = ws.path("episodes", episode, "analysis")
        meta_path = analysis / "analysis.json"
        base = json.loads(meta_path.read_text(encoding="utf-8"))
        frames = int(minutes * 60 * fps)
        meta_path.write_text(json.dumps(base | {"columns": cols, "rows": rws, "fps": fps, "frames": frames}),
                             encoding="utf-8")
        with (analysis / "grid.bin").open("wb") as fh:
            block = bytes(range(256)) * (size // 256 + 1)
            for i in range(frames):
                fh.write(block[i % 7:i % 7 + size])
        cues = [(s * 1000, s * 1000 + 3500) for s in range(0, minutes * 60, 4)]
        chunks, t_plan = timed(lambda: ch.plan(episode, minutes * 60_000, cues, chunk_ms=300_000, overlap_ms=5000,
                                               search_ms=20_000))
        ch.record_plan(ws.store, episode, "bench", chunks)
        tracemalloc.start()
        out, t_sum = timed(lambda: ch.summarise(ws, episode, chunks, max_window=2000))
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        again, t_again = timed(lambda: ch.summarise(ws, episode, chunks, max_window=2000))
        rows.append({"duration": label, "chunks": len(chunks),
                     "boundaries": {r: sum(1 for c in chunks if c.boundary_reason == r)
                                    for r in ("nominal", "cue_gap", "inside_cue", "end_of_source")},
                     "plan_s": t_plan, "summarise_s": t_sum, "peak_python_alloc_kb": round(peak / 1024, 1),
                     "grid_mb": round(frames * size / 1e6, 2), "resume_reused": again["reused"],
                     "resume_s": t_again})
    return rows


def collection(root, cfg, n: int) -> dict:
    ws = Workspace.create(f"bench{n}", cfg, root)
    try:
        tpl = build_episode(root, ws, f"tpl{n}", None)
        (eps, t_clone) = timed(lambda: [sc.clone_episode(ws, tpl, i, verified=True) for i in range(1, n + 1)])
        col = cm.create(ws.store, "course")
        _, t_add = timed(lambda: cm.add(ws.store, col["id"], eps))
        first, t_first = timed(lambda: planner.plan(ws, "course"))
        cached, t_cached = timed(lambda: planner.plan(ws, "course"))
        new = sc.clone_episode(ws, tpl, n + 1, verified=True)
        _, t_add1 = timed(lambda: cm.add(ws.store, col["id"], [new]))
        plus, t_plus = timed(lambda: planner.plan(ws, "course"))
        name = ws.name
    finally:
        ws.close()
    ws, t_open = timed(lambda: Workspace.open(name, cfg, root))
    try:
        reopened, t_reopen = timed(lambda: planner.plan(ws, "course"))
    finally:
        ws.close()
    return {"episodes": n, "clone_s": t_clone, "add_s": t_add,
            "first_plan_s": t_first, "first_recomputed": first["incremental"]["summaries_recomputed"],
            "cached_plan_s": t_cached, "cached_reused": cached["incremental"]["summaries_reused"],
            "add_one_s": t_add1, "plan_after_add_s": t_plus,
            "recomputed_after_add": plus["incremental"]["summaries_recomputed"],
            "reopen_s": t_open, "plan_after_reopen_s": t_reopen,
            "reused_after_reopen": reopened["incremental"]["summaries_reused"]}


def resumed_session(root, cfg, n: int = 5) -> dict:
    ws = Workspace.create("benchsession", cfg, root)
    try:
        tpl = build_episode(root, ws, "tplsession", None)
        eps = [sc.clone_episode(ws, tpl, i, verified=True) for i in range(1, n + 1)]
        col = cm.create(ws.store, "course")
        cm.add(ws.store, col["id"], eps)
        fake = FakeLearner()

        def make_runner(cap):
            r = ClaudeCodeRunner(ws.store, "claude", 60, "", cap, env={"PATH": "x"}, run_fn=fake)
            r.executable = "claude"
            return r

        def run_session():
            sid = model.create(ws, model.build_manifest(ws, "course", entries=None, budgets={"calls": 60},
                                                        operations=list(model.OPERATIONS), expires_in_hours=1))
            model.approve(ws, sid, confirmed=True)
            return scheduler.execute(ws, sid, confirmed=True, resume=False, make_runner=make_runner)

        first, t1 = timed(run_session)
        calls_first = len(fake.calls)
        second, t2 = timed(run_session)
        return {"episodes": n, "first_state": first["state"], "first_calls": calls_first, "first_s": t1,
                "second_state": second["state"], "second_calls": len(fake.calls) - calls_first, "second_s": t2}
    finally:
        ws.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--collections", type=int, nargs="*", default=[100, 500, 1000])
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    cfg = config()
    results: dict = {"simulated": True, "note": "deterministic UVLE work only; no model calls, no real media"}
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        root = Path(tmp)
        ws = Workspace.create("benchlong", cfg, root)
        try:
            ep = build_episode(root, ws, "long", None)
            results["long_video"] = long_video(ws, ep)
        finally:
            ws.close()
        results["collections"] = [collection(root, cfg, n) for n in args.collections]
        results["resumed_session"] = resumed_session(root, cfg)
    if args.json:
        print(json.dumps(results, indent=1))
    else:
        print("SIMULATED (deterministic work only; no model calls, no real media)")
        for r in results["long_video"]:
            print(f"  {r['duration']:>6}: {r['chunks']:3} chunks  plan {r['plan_s']}s  summarise {r['summarise_s']}s "
                  f"(grid {r['grid_mb']} MB, peak alloc {r['peak_python_alloc_kb']} KB)  resume reused "
                  f"{r['resume_reused']} in {r['resume_s']}s")
        for r in results["collections"]:
            print(f"  {r['episodes']:5} episodes: first plan {r['first_plan_s']}s ({r['first_recomputed']} "
                  f"recomputed)  cached {r['cached_plan_s']}s  +1 {r['plan_after_add_s']}s "
                  f"({r['recomputed_after_add']} recomputed)  reopen+plan {r['plan_after_reopen_s']}s")
        s = results["resumed_session"]
        print(f"  session over {s['episodes']} episodes: {s['first_calls']} fake calls; second session over the "
              f"same completed episodes: {s['second_calls']} calls ({s['second_state']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
