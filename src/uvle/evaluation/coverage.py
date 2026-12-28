"""Visual coverage comparison: adaptive selection versus fixed-interval sampling.

Reference content = every analysis-grid frame (``visual.analysis_fps``; region grid of area-averaged RGB cells).
A reference frame is *represented* by a frame set when at least one frame in the set matches it in every cell
within ``cell_change_threshold``. Unrepresented reference frames are merged into time intervals and reported.

Limitations (reported with the numbers): the measure works on the region grid, so a change much smaller than one
cell is diluted and may count as "represented"; it measures the presence of a visual state, not whether a model
or a person can read it; and it shares its grid with the detector (but not its decision rules).
"""

from __future__ import annotations

from ..visual.analysis import Grid, cell_diffs


def _max_cell(a: bytes, b: bytes) -> float:
    rgb, _ = cell_diffs(a, b)
    return max(rgb)


def represented(grid: Grid, timestamps_ms: list[int], threshold: float) -> list[bool]:
    indices = sorted({grid.index_at(ms / 1000) for ms in timestamps_ms})
    kept = [grid.frames[i] for i in indices]
    result = []
    for i, frame in enumerate(grid.frames):
        if i in indices:
            result.append(True)
            continue
        # Nearby kept frames are the most likely match; check them first, then the rest.
        order = sorted(range(len(kept)), key=lambda k: abs(indices[k] - i))
        result.append(any(_max_cell(frame, kept[k]) <= threshold for k in order))
    return result


def _intervals(flags: list[bool], fps: float) -> list[dict]:
    spans, start = [], None
    for i, ok in enumerate(flags + [True]):
        if not ok and start is None:
            start = i
        elif ok and start is not None:
            spans.append({"start_s": round(start / fps, 2), "end_s": round(i / fps, 2),
                          "duration_s": round((i - start) / fps, 2)})
            start = None
    return spans


def stable_flags(grid: Grid, threshold: float) -> list[bool]:
    """A reference frame is 'held' when it barely differs from both neighbours (not mid-animation/cross-fade)."""
    f = grid.frames
    return [all(_max_cell(f[i], f[j]) < threshold * 0.5 for j in (i - 1, i + 1) if 0 <= j < len(f))
            for i in range(len(f))]


def compare(grid: Grid, strategies: dict[str, list[int]], threshold: float, min_interval_s: float = 0.0) -> dict:
    total = len(grid.frames)
    held = stable_flags(grid, threshold)
    report = {"reference_frames": total, "analysis_fps": grid.fps, "threshold": threshold,
              "grid": f"{grid.columns}x{grid.rows}", "strategies": {}}
    flags_by = {}
    for name, stamps in strategies.items():
        flags = represented(grid, stamps, threshold)
        flags_by[name] = flags
        missing = [s for s in _intervals(flags, grid.fps) if s["duration_s"] >= min_interval_s]
        held_missing = [ok or not h for ok, h in zip(flags, held)]
        report["strategies"][name] = {
            "frames": len(set(stamps)), "represented_ratio": round(sum(flags) / total, 4),
            "unrepresented_seconds": round((total - sum(flags)) / grid.fps, 2),
            "unrepresented_intervals": missing,
            "held_reference_frames": sum(held),
            "unrepresented_held_seconds": round(sum(1 for ok in held_missing if not ok) / grid.fps, 2),
            "unrepresented_held_intervals": _intervals(held_missing, grid.fps)}
    names = list(strategies)
    report["pairwise_only_missed_by"] = {
        a: {b: round(sum(1 for fa, fb in zip(flags_by[a], flags_by[b]) if not fa and fb) / grid.fps, 2)
            for b in names if b != a} for a in names}
    return report
