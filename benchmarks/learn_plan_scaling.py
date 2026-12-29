"""Deterministic planning benchmark (V0.3.1). SIMULATED workloads; no AI, no network, no private media.

A synthetic lesson is generated with FFmpeg and preprocessed by the real pipeline. For the larger workloads its
evidence manifest is then replaced by a synthetic manifest of the requested duration whose densities follow a
measured reference episode (frames, cues and segments per minute). Every synthetic frame points to one of the real
synthetic frame files, so packages can be built. The episode is learned end to end with the deterministic fake
learner of the test suite, then a fresh engine is measured:

* ``plan()``, ``status()`` and ``coverage_report()``: wall time, SHA-256 file hashes, frame-entry builds (fresh, not memoized),
  validation.json loads and SQL statements;
* the collection case runs ``plan()`` over several such episodes in one workspace.

Usage (from the repository root, FFmpeg on PATH):
    PYTHONPATH=src python benchmarks/learn_plan_scaling.py [--minutes 2.6 30 120] [--collection 20] [--json]

The numbers are simulated: they measure UVLE's deterministic work, not model behaviour or real media.
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from tests.support import config, make_lesson, write_srt  # noqa: E402
from tests.test_learning import CUES, FakeLearner  # noqa: E402
from uvle.ai.runner import ClaudeCodeRunner  # noqa: E402
from uvle.learning import engine as engine_mod  # noqa: E402
from uvle.learning import metrics  # noqa: E402
from uvle.learning.engine import LearningEngine  # noqa: E402
from uvle.orchestration.pipeline import Pipeline, tools_from  # noqa: E402
from uvle.sources.manager import SourceManager  # noqa: E402
from uvle.transcript import revisions as rv  # noqa: E402
from uvle.workspace import Workspace  # noqa: E402

# Densities of the measured reference episode (counts only): 125 frames, 46 cues, 3 segments in 155.5 s.
FRAMES_PER_MIN, CUES_PER_MIN, SEGMENT_S = 48.2, 17.7, 52.0
REASONS = [["baseline"], ["visual_change"], ["transcript_cue"], ["visual_change", "transcript_cue"], ["baseline"],
           ["activity_sequence"], ["brief_hold"], ["colour_change"]]


class Counters:
    def __init__(self):
        self.hashes = self.frame_entries = self.loads = self.sql = 0


@contextmanager
def instrument(eng: LearningEngine, c: Counters):
    orig_sha, orig_entry, orig_load = engine_mod.sha256_file, eng._build_frame_entry, eng._load

    def sha(path, *a, **k):
        c.hashes += 1
        return orig_sha(path, *a, **k)

    def entry(fid):
        c.frame_entries += 1
        return orig_entry(fid)

    def load(*a, **k):
        c.loads += 1
        return orig_load(*a, **k)

    def trace(stmt):
        c.sql += 1

    engine_mod.sha256_file, eng._build_frame_entry, eng._load = sha, entry, load
    eng.store.conn.set_trace_callback(trace)
    try:
        yield
    finally:
        engine_mod.sha256_file = orig_sha
        del eng._build_frame_entry, eng._load
        eng.store.conn.set_trace_callback(None)


def synthetic_manifest(manifest: dict, minutes: float) -> dict:
    real = [f for f in manifest["frames"]]
    duration_ms = int(minutes * 60_000)
    n_frames, n_cues = max(1, round(FRAMES_PER_MIN * minutes)), max(1, round(CUES_PER_MIN * minutes))
    n_seg = max(1, round(duration_ms / (SEGMENT_S * 1000)))
    seg_ms = duration_ms / n_seg
    frames, cues, segments = [], [], []
    for i in range(n_frames):
        src = real[i % len(real)]
        ms = int((i + 0.5) * duration_ms / n_frames)
        frames.append({**src, "id": f"FRM-sim-{i:05d}", "ms": ms, "reasons": REASONS[i % len(REASONS)],
                       "origin": "selection", "previous_frame": f"FRM-sim-{i - 1:05d}" if i else None,
                       "next_frame": f"FRM-sim-{i + 1:05d}" if i + 1 < n_frames else None,
                       "segment_id": f"SEG-sim-{min(n_seg - 1, int(ms // seg_ms)):04d}"})
    for i in range(n_cues):
        start = int(i * duration_ms / n_cues)
        text = CUES[i % len(CUES)][2]
        cues.append({"id": f"CUE-sim-{i:05d}", "start_ms": start, "end_ms": start + 2500, "text": text,
                     "raw_text": text, "flags": [], "source": "subtitle"})
    for s in range(n_seg):
        lo, hi = int(s * seg_ms), int((s + 1) * seg_ms)
        segments.append({"id": f"SEG-sim-{s:04d}", "seq": s + 1, "start_ms": lo, "end_ms": hi,
                         "cue_ids": [c["id"] for c in cues if lo <= c["start_ms"] < hi],
                         "frame_ids": [f["id"] for f in frames if lo <= f["ms"] < hi], "scene_ids": []})
    episode = dict(manifest["episode"], duration_seconds=duration_ms / 1000)
    return dict(manifest, episode=episode, frames=frames, cues=cues, segments=segments)


def build_episode(root: Path, ws: Workspace, name: str, minutes: float | None) -> str:
    media = root / "media"
    media.mkdir(exist_ok=True)
    video = make_lesson(media, f"{name}.mp4", srt=False)
    write_srt(video.with_suffix(".srt"), CUES)
    episode = SourceManager(ws, tools_from(ws)).import_paths([video]).outcomes[0].episode_id
    Pipeline(ws).process_episode(episode)
    if minutes is not None:
        path = ws.episode_dir(episode) / "manifest.json"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps(synthetic_manifest(manifest, minutes)), encoding="utf-8")
    rev = rv.current_revision(ws.store, episode)
    rv.set_state(ws.store, episode, rev.revision, "HUMAN_VERIFIED", confirmed=True)   # synthetic test lesson only
    return episode


def learn(ws: Workspace, episode: str) -> dict:
    runner = ClaudeCodeRunner(ws.store, "claude", 60, "", 100_000, env={"PATH": "x"}, run_fn=FakeLearner())
    runner.executable = "claude"
    run_id = ws.store.start_run("learn", "bench", "0")
    t = time.perf_counter()
    summary = LearningEngine(ws, episode, domain="test-domain").run(runner, run_id)
    return {"status": summary["status"], "fake_calls": summary["calls"], "seconds": round(time.perf_counter() - t, 2)}


def measure(ws: Workspace, episode: str) -> dict:
    out = {}
    for name, fn in (("plan", lambda e: e.plan()), ("status", lambda e: e.status()),
                     ("coverage_report", lambda e: e.coverage_report())):
        eng = LearningEngine(ws, episode, domain="test-domain")
        c = Counters()
        with instrument(eng, c):
            t = time.perf_counter()
            fn(eng)
            secs = time.perf_counter() - t
        out[name] = {"seconds": round(secs, 3), "sha256_file": c.hashes, "frame_entries": c.frame_entries,
                     "validation_loads": c.loads, "sql_statements": c.sql}
    eng = LearningEngine(ws, episode, domain="test-domain")
    stages = eng.plan()
    out["shape"] = {"frames": len(eng.frames), "segments": len(eng.manifest["segments"]),
                    "cues": len(eng.manifest["cues"]),
                    "visual_groups": sum(1 for s in stages if s.kind == "visual"),
                    "complete_stages": sum(1 for s in stages if s.status == "complete"), "stages": len(stages)}
    st = metrics.storage(ws, episode)
    out["storage"] = {"task_directories": st["task_directories"], "episode_evidence": st["episode_evidence"]}
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--minutes", type=float, nargs="*", default=[None, 30.0, 120.0],
                    help="Simulated durations; omit a value for the unmodified synthetic lesson")
    ap.add_argument("--collection", type=int, default=0, help="Also plan N short episodes in one workspace")
    ap.add_argument("--task-frames", choices=("copy", "hardlink"), default="copy")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    cfg = config(ai__task_frames=args.task_frames)
    results = {"simulated": True, "densities": {"frames_per_min": FRAMES_PER_MIN, "cues_per_min": CUES_PER_MIN,
                                                "segment_seconds": SEGMENT_S},
               "visual_group_max_frames": cfg.get("learning", "visual_group_max_frames"),
               "task_frames": args.task_frames, "workloads": []}
    for minutes in args.minutes:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            ws = Workspace.create("bench", cfg, root)
            try:
                episode = build_episode(root, ws, "lesson", minutes)
                row = {"label": "synthetic lesson (14 s)" if minutes is None else f"simulated {minutes:g} min",
                       "learn": learn(ws, episode)}
                row.update(measure(ws, episode))
                results["workloads"].append(row)
            finally:
                ws.close()
    if args.collection:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            ws = Workspace.create("bench", cfg, root)
            try:
                episodes = [build_episode(root, ws, f"lesson{i:03d}", None) for i in range(args.collection)]
                for e in episodes:
                    learn(ws, e)
                c, t = Counters(), time.perf_counter()
                for e in episodes:
                    eng = LearningEngine(ws, e, domain="test-domain")
                    with instrument(eng, c):
                        eng.plan()
                results["collection"] = {"episodes": len(episodes), "seconds": round(time.perf_counter() - t, 3),
                                         "sha256_file": c.hashes, "frame_entries": c.frame_entries,
                                         "validation_loads": c.loads, "sql_statements": c.sql}
            finally:
                ws.close()
    if args.json:
        print(json.dumps(results, indent=1))
    else:
        for w in results["workloads"]:
            s = w["shape"]
            print(f"{w['label']}: frames {s['frames']}, segments {s['segments']}, groups {s['visual_groups']}, "
                  f"complete {s['complete_stages']}/{s['stages']}; fake learning {w['learn']}")
            for k in ("plan", "status", "coverage_report", "storage"):
                print(f"   {k:16s} {w[k]}")
        if "collection" in results:
            print(f"collection: {results['collection']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
