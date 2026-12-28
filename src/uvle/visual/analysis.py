"""Adaptive frame selection over a region-grid analysis stream (pure functions).

Input: per analysis frame, an RGB grid (columns x rows cells, each the area-mean colour of
its region) at ``fps``. Output: retained candidate timestamps with reasons, suppressed
candidates with the reason they were suppressed, scene boundaries, visual-change events,
and the list of distinct visual *states* used for coverage comparison.

Design points (V0.2 requirement D, ADR-012):
* Change is measured **per cell and per RGB channel** against both the previous frame and the
  last retained state (anchor). A small label or number change moves its own cell strongly
  even when the whole-frame difference is negligible.
* Colour-only changes (RGB moves, luminance barely moves - e.g. a candle turning red/green)
  are detected and labelled.
* A change is captured when its region has settled; short-lived changes (highlights,
  blinking annotations) are captured at their peak; ongoing activity is sampled densely.
* Two frames are duplicates only if **every** cell is within ``dedup_cell_threshold``; global
  similarity alone never suppresses a frame. Duplicates are checked only against the last
  retained frame, so a state that returns later in time is kept.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

REASON_PRIORITY = ("initial", "scene_cut", "pre_scene_cut", "visual_change", "colour_change", "transient_peak",
                   "brief_hold", "reinspection", "transcript_cue", "activity_sequence", "baseline", "final")


@dataclass
class Grid:
    fps: float
    columns: int
    rows: int
    frames: list[bytes]

    @property
    def cells(self) -> int:
        return self.columns * self.rows

    def index_at(self, seconds: float) -> int:
        return min(len(self.frames) - 1, max(0, round(seconds * self.fps)))


@dataclass
class Params:
    duration: float
    baseline_interval: float = 3.0
    important_interval: float = 1.0
    cell_threshold: float = 0.035
    scene_threshold: float = 0.25
    settle_seconds: float = 0.5
    dedup_threshold: float = 0.012
    merge_tolerance: float = 0.25
    max_frames: int = 600
    transcript_guided: bool = True
    cue_terms: tuple[str, ...] = ()


@dataclass
class Candidate:
    ms: int
    reasons: list[str]
    change: dict = field(default_factory=dict)
    cue_ids: list[str] = field(default_factory=list)

    def priority(self) -> int:
        return min(REASON_PRIORITY.index(r) for r in self.reasons)


@dataclass
class Change:
    start_ms: int
    settled_ms: int
    max_cell: float
    changed_cells: int
    colour_only: bool
    bbox: list[float]
    transient: bool = False


@dataclass
class State:
    start_ms: int
    end_ms: int
    kind: str          # initial | change | transient | scene
    bbox: list[float] | None = None


@dataclass
class Selection:
    retained: list[Candidate]
    suppressed: list[tuple[Candidate, str, int | None]]
    scenes: list[tuple[int, float]]
    changes: list[Change]
    states: list[State]
    baseline_ms: list[int]


def cell_diffs(a: bytes, b: bytes) -> tuple[list[float], list[float]]:
    """Per cell: mean |dRGB| / 255 and |dLuma| / 255."""
    rgb, luma = [], []
    for k in range(0, len(a), 3):
        dr, dg, db = a[k] - b[k], a[k + 1] - b[k + 1], a[k + 2] - b[k + 2]
        rgb.append((abs(dr) + abs(dg) + abs(db)) / 765.0)
        luma.append(abs(0.299 * dr + 0.587 * dg + 0.114 * db) / 255.0)
    return rgb, luma


def _describe(grid: Grid, a: bytes, b: bytes, threshold: float) -> dict:
    rgb, luma = cell_diffs(a, b)
    changed = [i for i, d in enumerate(rgb) if d >= threshold]
    if not changed:
        return {"max_cell": max(rgb) if rgb else 0.0, "changed_cells": 0, "colour_only": False, "bbox": [],
                "global": sum(rgb) / len(rgb) if rgb else 0.0}
    colour_cells = sum(1 for i in changed if luma[i] < 0.35 * rgb[i])
    cols = [i % grid.columns for i in changed]
    rows = [i // grid.columns for i in changed]
    bbox = [round(min(cols) / grid.columns, 4), round(min(rows) / grid.rows, 4),
            round((max(cols) + 1) / grid.columns, 4), round((max(rows) + 1) / grid.rows, 4)]
    return {"max_cell": round(max(rgb), 4), "changed_cells": len(changed),
            "colour_only": colour_cells * 2 >= len(changed), "bbox": bbox,
            "global": round(sum(rgb) / len(rgb), 4)}


def _ms(index: int, fps: float) -> int:
    return round(index * 1000 / fps)


def detect(grid: Grid, p: Params) -> tuple[list[Candidate], list[tuple[int, float]], list[Change], list[State]]:
    frames, fps = grid.frames, grid.fps
    candidates = [Candidate(0, ["initial"])]
    scenes: list[tuple[int, float]] = []
    changes: list[Change] = []
    states: list[State] = [State(0, 0, "initial")]
    if len(frames) < 2:
        return candidates, scenes, changes, states
    settle_n = max(1, math.ceil(p.settle_seconds * fps))
    anchor = 0
    in_change = False
    change_start = stable = peak_i = 0
    peak_value = 0.0
    last_dense_ms = -10**9

    for i in range(1, len(frames)):
        rgb_prev, _ = cell_diffs(frames[i], frames[i - 1])
        global_prev = sum(rgb_prev) / len(rgb_prev)
        max_prev = max(rgb_prev)
        if global_prev >= p.scene_threshold:
            scenes.append((_ms(i, fps), round(global_prev, 4)))
            candidates.append(Candidate(_ms(i - 1, fps), ["pre_scene_cut"]))
            candidates.append(Candidate(_ms(i, fps), ["scene_cut"], {"global": round(global_prev, 4)}))
            states.append(State(_ms(i, fps), _ms(i, fps), "scene"))
            anchor, in_change = i, False
            continue
        rgb_anchor, _ = cell_diffs(frames[i], frames[anchor])
        max_anchor = max(rgb_anchor)
        if not in_change:
            if max_anchor >= p.cell_threshold:
                in_change, change_start, stable = True, i, 0
                peak_i, peak_value = i, max_anchor
                last_dense_ms = _ms(i, fps)
            continue
        if max_anchor > peak_value:
            peak_i, peak_value = i, max_anchor
        was_stable = stable
        stable = stable + 1 if max_prev < p.cell_threshold * 0.5 else 0
        now_ms = _ms(i, fps)
        if was_stable and stable == 0:
            # Motion paused (shorter than settle_seconds) and resumed: the paused frame may be a complete
            # intermediate state, e.g. a checklist item shown for 0.4 s before a cross-fade.
            hold = _describe(grid, frames[i - 1], frames[anchor], p.cell_threshold)
            if hold["changed_cells"]:
                candidates.append(Candidate(_ms(i - 1, fps), ["brief_hold"], hold))
        if stable == 0 and now_ms - last_dense_ms >= p.important_interval * 1000:
            candidates.append(Candidate(now_ms, ["activity_sequence"]))
            last_dense_ms = now_ms
        if stable >= settle_n or i == len(frames) - 1:
            info = _describe(grid, frames[i], frames[anchor], p.cell_threshold)
            if info["changed_cells"]:
                reasons = ["visual_change"] + (["colour_change"] if info["colour_only"] else [])
                candidates.append(Candidate(now_ms, reasons, info))
                changes.append(Change(_ms(change_start, fps), now_ms, info["max_cell"], info["changed_cells"],
                                      info["colour_only"], info["bbox"]))
                states.append(State(now_ms, now_ms, "change", info["bbox"]))
                anchor = i
            else:
                peak = _describe(grid, frames[peak_i], frames[anchor], p.cell_threshold)
                if peak["changed_cells"]:
                    peak_ms = _ms(peak_i, fps)
                    reasons = ["transient_peak"] + (["colour_change"] if peak["colour_only"] else [])
                    candidates.append(Candidate(peak_ms, reasons, peak))
                    changes.append(Change(_ms(change_start, fps), peak_ms, peak["max_cell"], peak["changed_cells"],
                                          peak["colour_only"], peak["bbox"], transient=True))
                    states.append(State(_ms(change_start, fps), now_ms, "transient", peak["bbox"]))
            in_change = False
    end_ms = _ms(len(frames) - 1, fps)
    for state in states:
        if state.kind != "transient" and state.end_ms <= state.start_ms:
            state.end_ms = end_ms
    # Close each non-transient state at the start of the next non-transient state.
    persistent = [s for s in states if s.kind != "transient"]
    for current, following in zip(persistent, persistent[1:]):
        current.end_ms = following.start_ms
    if persistent:
        persistent[-1].end_ms = max(persistent[-1].end_ms, round(p.duration * 1000))
    return candidates, scenes, changes, states


_DIGIT = re.compile(r"\d")


def transcript_candidates(cues: list[dict], p: Params) -> list[Candidate]:
    """Cues mentioning numbers or configured terms get frames at their midpoint and end."""
    if not p.transcript_guided:
        return []
    terms = [t for t in p.cue_terms if t]
    patterns = [re.compile(rf"(?<!\w){re.escape(t)}(?!\w)") for t in terms]
    result = []
    for cue in cues:
        text = cue["text"].casefold()
        if not (_DIGIT.search(text) or "%" in text or any(rx.search(text) for rx in patterns)):
            continue
        start, end = cue["start_ms"], max(cue["end_ms"], cue["start_ms"])
        for ms in sorted({(start + end) // 2, max(start, end - 100)}):
            result.append(Candidate(ms, ["transcript_cue"], cue_ids=[cue["id"]]))
    return result


def transcript_guidance(cues: list[dict], p: Params) -> list[list[int]]:
    """The only transcript information frame selection uses: the time spans of cues that trigger frames.

    Selection fingerprints this signature instead of the subtitle hash, so correcting cue text without
    changing which cues trigger frames (or their timing) keeps all visual evidence (ADR-016)."""
    spans = sorted({(c["start_ms"], c["end_ms"]) for cand in transcript_candidates(cues, p) for c in cues
                    if c["id"] in cand.cue_ids})
    return [list(s) for s in spans]


def baseline_candidates(p: Params) -> list[int]:
    count = max(1, math.ceil(p.duration / p.baseline_interval))
    return [round(k * p.baseline_interval * 1000) for k in range(count)
            if k * p.baseline_interval < p.duration]


def select(grid: Grid, p: Params, cues: list[dict]) -> Selection:
    detected, scenes, changes, states = detect(grid, p)
    baseline = baseline_candidates(p)
    pool = detected + [Candidate(ms, ["baseline"]) for ms in baseline] + transcript_candidates(cues, p)
    limit_ms = max(0, round(p.duration * 1000) - 1)
    for cand in pool:
        cand.ms = min(max(0, cand.ms), limit_ms)
    pool.sort(key=lambda c: (c.ms, c.priority()))

    merged: list[Candidate] = []
    tolerance = round(p.merge_tolerance * 1000)
    for cand in pool:
        if merged and cand.ms - merged[-1].ms <= tolerance:
            target = merged[-1]
            if cand.priority() < target.priority():        # keep the visually motivated timestamp
                target.ms, target.change = cand.ms, cand.change or target.change
            target.reasons = sorted(set(target.reasons) | set(cand.reasons), key=REASON_PRIORITY.index)
            target.cue_ids = sorted(set(target.cue_ids) | set(cand.cue_ids))
            continue
        merged.append(Candidate(cand.ms, list(cand.reasons), dict(cand.change), list(cand.cue_ids)))

    retained: list[Candidate] = []
    suppressed: list[tuple[Candidate, str, int | None]] = []
    keep_always = {"initial", "scene_cut", "pre_scene_cut"}
    for cand in merged:
        if retained and not keep_always & set(cand.reasons):
            prev = retained[-1]
            rgb, _ = cell_diffs(grid.frames[grid.index_at(cand.ms / 1000)], grid.frames[grid.index_at(prev.ms / 1000)])
            if max(rgb) <= p.dedup_threshold:
                # The kept frame already shows this state: inherit the reasons so provenance is not lost.
                prev.cue_ids = sorted(set(prev.cue_ids) | set(cand.cue_ids))
                prev.reasons = sorted(set(prev.reasons) | set(cand.reasons), key=REASON_PRIORITY.index)
                if cand.change and not prev.change:
                    prev.change = dict(cand.change)
                suppressed.append((cand, "duplicate", prev.ms))
                continue
        retained.append(cand)

    if len(retained) > p.max_frames:
        ranked = sorted(retained, key=lambda c: (c.priority(), c.ms))
        keep = {id(c) for c in ranked[:p.max_frames]}
        for cand in retained:
            if id(cand) not in keep:
                suppressed.append((cand, "frame_cap", None))
        retained = [c for c in retained if id(c) in keep]
    return Selection(retained, suppressed, scenes, changes, states, baseline)


def coverage(states: list[State], timestamps: list[int]) -> dict:
    """Which distinct visual states does a set of frame timestamps capture?"""
    ordered = sorted(timestamps)
    captured, missed = [], []
    for state in states:
        end = state.end_ms if state.end_ms > state.start_ms else state.start_ms + 1
        hit = any(state.start_ms <= t < end for t in ordered)
        (captured if hit else missed).append(state)
    return {"states": len(states), "captured": len(captured), "missed": missed}
