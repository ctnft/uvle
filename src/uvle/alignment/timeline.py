"""Temporal alignment: frames <-> subtitle cues <-> scenes <-> visual changes.

Produces, for one episode:
* segments (``SEG-<src>-<n>``), cut at cue ends, preferring scene boundaries, near a target length;
* per-frame alignment: cues active at the frame, the nearest previous/next cue, the previous/next
  retained frame (visual state before/after), and the segment;
* a single chronological timeline of all events.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class FrameAlignment:
    frame_id: str
    ms: int
    during: list[str] = field(default_factory=list)
    previous_cue: str | None = None
    next_cue: str | None = None
    context_before: list[str] = field(default_factory=list)
    context_after: list[str] = field(default_factory=list)
    previous_frame: str | None = None
    next_frame: str | None = None
    segment_id: str | None = None


@dataclass
class Segment:
    id: str
    seq: int
    start_ms: int
    end_ms: int
    cue_ids: list[str] = field(default_factory=list)
    frame_ids: list[str] = field(default_factory=list)
    scene_ids: list[str] = field(default_factory=list)


def build_segments(source_short: str, duration_ms: int, cues: list[dict], scene_ms: list[int],
                   target_ms: int, max_ms: int) -> list[Segment]:
    cue_ends = sorted({c["end_ms"] for c in cues if 0 < c["end_ms"] < duration_ms})
    scenes = sorted(s for s in scene_ms if 0 < s < duration_ms)
    segments: list[Segment] = []
    start = 0
    while duration_ms - start > max_ms or (duration_ms - start > target_ms * 1.5 and (cue_ends or scenes)):
        low, ideal, high = start + target_ms // 2, start + target_ms, min(start + max_ms, duration_ms)
        window = [s for s in scenes if low <= s <= high]
        nearby_scene = [s for s in window if abs(s - ideal) <= target_ms * 0.25]
        options = nearby_scene or [e for e in cue_ends if low <= e <= high] or window
        cut = min(options, key=lambda v: abs(v - ideal)) if options else high
        if cut <= start or cut >= duration_ms:
            break
        segments.append(Segment("", 0, start, cut))
        start = cut
    segments.append(Segment("", 0, start, duration_ms))
    for n, seg in enumerate(segments, 1):
        seg.seq, seg.id = n, f"SEG-{source_short}-{n:03d}"
    return segments


def _segment_for(segments: list[Segment], ms: int) -> Segment:
    for seg in segments:
        if seg.start_ms <= ms < seg.end_ms:
            return seg
    return segments[-1]


def align(frames: list[dict], cues: list[dict], segments: list[Segment], context: int,
          scenes: list[dict] | None = None) -> list[FrameAlignment]:
    ordered_cues = sorted(cues, key=lambda c: (c["start_ms"], c["end_ms"], c["id"]))
    ordered_frames = sorted(frames, key=lambda f: f["ms"])
    for cue in ordered_cues:
        seg = _segment_for(segments, cue["start_ms"])
        seg.cue_ids.append(cue["id"])
    for scene in scenes or []:
        _segment_for(segments, scene["ms"]).scene_ids.append(scene["id"])
    result = []
    for index, frame in enumerate(ordered_frames):
        ms = frame["ms"]
        fa = FrameAlignment(frame["id"], ms)
        fa.during = [c["id"] for c in ordered_cues if c["start_ms"] <= ms < max(c["end_ms"], c["start_ms"] + 1)]
        before = [c for c in ordered_cues if c["end_ms"] <= ms and c["id"] not in fa.during]
        after = [c for c in ordered_cues if c["start_ms"] > ms]
        fa.previous_cue = before[-1]["id"] if before else None
        fa.next_cue = after[0]["id"] if after else None
        fa.context_before = [c["id"] for c in before[-context:]] if context else []
        fa.context_after = [c["id"] for c in after[:context]] if context else []
        fa.previous_frame = ordered_frames[index - 1]["id"] if index else None
        fa.next_frame = ordered_frames[index + 1]["id"] if index + 1 < len(ordered_frames) else None
        seg = _segment_for(segments, ms)
        fa.segment_id = seg.id
        seg.frame_ids.append(frame["id"])
        result.append(fa)
    return result


def timeline(cues: list[dict], frames: list[dict], scenes: list[dict], changes: list[dict],
             segments: list[Segment]) -> list[dict]:
    events: list[dict] = []
    for seg in segments:
        events.append({"ms": seg.start_ms, "type": "segment_start", "id": seg.id})
    for cue in cues:
        events.append({"ms": cue["start_ms"], "type": "cue", "id": cue["id"], "end_ms": cue["end_ms"],
                       "text": cue["text"]})
    for scene in scenes:
        events.append({"ms": scene["ms"], "type": "scene_boundary", "id": scene["id"], "score": scene["score"]})
    for change in changes:
        events.append({"ms": change["start_ms"], "type": "visual_change", "settled_ms": change["settled_ms"],
                       "transient": change["transient"], "colour_only": change["colour_only"],
                       "bbox": change["bbox"]})
    for frame in frames:
        events.append({"ms": frame["ms"], "type": "frame", "id": frame["id"], "reasons": frame["reasons"]})
    order = {"segment_start": 0, "scene_boundary": 1, "visual_change": 2, "cue": 3, "frame": 4}
    return sorted(events, key=lambda e: (e["ms"], order[e["type"]], e.get("id", "")))
