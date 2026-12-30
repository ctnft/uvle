"""Long-video chunks (V0.3.2): stable identities, deterministic boundaries, bounded-memory processing.

A chunk is a span of source time ``[start_ms, end_ms)`` plus traceable boundary context
``[context_start_ms, context_end_ms)`` (at most ``longvideo.overlap_seconds`` on each side). Chunks tile the source
without gaps; every timestamp is *owned* by exactly one chunk. Evidence that falls in another chunk's context is boundary
context there, never a second copy: overlap evidence is counted once, by its owner.

Boundaries are nominal multiples of ``longvideo.chunk_seconds``. When ``boundary_search_seconds`` is positive, a
boundary moves to the widest transcript gap within that distance so a narrated sentence is not split. A boundary that
must fall inside a cue (no gap in reach) stays nominal and records the crossing cue, which every affected chunk then
carries as boundary context. The adjustment uses only measurable structure (cue timing); no AI.

Identity: ``CHK-<episode short>-<start_ms>-<end_ms>-<plan fingerprint>`` (the fingerprint covers chunk length, overlap,
search distance and CHUNKING_VERSION) together with the source SHA-256. Changing any of them yields new chunks; old ones
are kept with their own identity.

Bounded memory: :func:`summarise` reads the analysis grid of one chunk at a time, in windows of at most
``longvideo.max_window_frames`` frames, carrying only the previous grid frame across a boundary. Each chunk is
checkpointed in ``media_chunks``; an interrupted run resumes at the first chunk that is not complete.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterable, Iterator

from ..orchestration.store import ProjectStore, now
from ..util.hashing import fingerprint

CHUNKING_VERSION = "chunks-v1"
SUMMARY_VERSION = "chunk-summary-v1"


@dataclass(frozen=True)
class Chunk:
    id: str
    seq: int
    start_ms: int
    end_ms: int
    context_start_ms: int
    context_end_ms: int
    boundary_reason: str            # how its end boundary was chosen: end_of_source | nominal | cue_gap | inside_cue
    plan_fp: str = ""               # chunking parameters + version; part of the identity

    def local(self, absolute_ms: int) -> int:
        return absolute_ms - self.start_ms

    def absolute(self, local_ms: int) -> int:
        return local_ms + self.start_ms

    def owns(self, ms: int, last: bool = False) -> bool:
        return self.start_ms <= ms < self.end_ms or (last and ms == self.end_ms)


def plan_fingerprint(chunk_ms: int, overlap_ms: int, search_ms: int) -> str:
    return fingerprint({"version": CHUNKING_VERSION, "chunk_ms": chunk_ms, "overlap_ms": overlap_ms,
                        "search_ms": search_ms})[:8]


def chunk_id(episode_id: str, start_ms: int, end_ms: int, plan_fp: str) -> str:
    return f"CHK-{episode_id[4:]}-{start_ms:09d}-{end_ms:09d}-{plan_fp}"


def _boundary(nominal: int, lo: int, hi: int, cues: list[tuple[int, int]], search: int) -> tuple[int, str]:
    """A nominal boundary outside every cue stays. One inside a cue moves to the widest transcript gap within
    ``search`` ms (ties: the nearest); with no gap in reach it stays and the cue is recorded as crossing."""
    inside = any(a < nominal < b for a, b in cues)
    if not inside:
        return nominal, "nominal"
    if search <= 0:
        return nominal, "inside_cue"
    gaps = []
    for (_, a1), (b0, _) in zip(cues, cues[1:]):
        mid = (a1 + b0) // 2
        if b0 > a1 and lo <= mid < hi and abs(mid - nominal) <= search \
                and not any(a < mid < b for a, b in cues):
            gaps.append((b0 - a1, -abs(mid - nominal), mid))
    if not gaps:
        return nominal, "inside_cue"
    return max(gaps)[2], "cue_gap"


def plan(episode_id: str, duration_ms: int, cues: Iterable[tuple[int, int]], *, chunk_ms: int, overlap_ms: int,
         search_ms: int) -> list[Chunk]:
    """Deterministic chunk plan for one source. ``cues`` are (start_ms, end_ms) of the verified transcript."""
    if duration_ms <= 0:
        return []
    spans = sorted((int(a), int(b)) for a, b in cues if b > a)
    min_len = max(1, chunk_ms // 2)
    bounds, reasons, nominal = [0], [], chunk_ms
    while nominal < duration_ms:
        lo, hi = bounds[-1] + min_len, min(duration_ms - min_len, nominal + search_ms)
        if lo >= duration_ms - min_len + 1:
            break
        b, why = _boundary(nominal, lo, max(lo + 1, hi), spans, search_ms)
        b = min(max(b, lo), duration_ms - 1)
        if b <= bounds[-1] or duration_ms - b < min_len:
            break
        bounds.append(b)
        reasons.append(why)
        nominal = b + chunk_ms
    bounds.append(duration_ms)
    reasons.append("end_of_source")
    pfp = plan_fingerprint(chunk_ms, overlap_ms, search_ms)
    chunks = []
    for i, (s, e) in enumerate(zip(bounds, bounds[1:]), 1):
        chunks.append(Chunk(chunk_id(episode_id, s, e, pfp), i, s, e, max(0, s - overlap_ms),
                            min(duration_ms, e + overlap_ms), reasons[i - 1], pfp))
    return chunks


def owner(chunks: list[Chunk], ms: int) -> Chunk | None:
    for i, ch in enumerate(chunks):
        if ch.owns(ms, last=i == len(chunks) - 1):
            return ch
    return None


def assign(chunks: list[Chunk], items: Iterable[dict], key: str = "ms") -> dict[str, dict[str, list]]:
    """Owned evidence and boundary context per chunk. ``items`` carry an ``id`` and a timestamp (``key``) or a span
    (``start_ms``/``end_ms``). A span crossing a boundary is owned where it starts and is context where it continues."""
    out = {ch.id: {"owned": [], "context": [], "crossing": []} for ch in chunks}
    for item in items:
        start = item[key] if key in item else item["start_ms"]
        end = item.get("end_ms", start)
        home = owner(chunks, start)
        if home is None:
            continue
        out[home.id]["owned"].append(item["id"])
        for ch in chunks:
            if ch is home:
                continue
            if ch.context_start_ms <= start < ch.context_end_ms or (start < ch.start_ms < end):
                out[ch.id]["context"].append(item["id"])
            if start < ch.start_ms < end or start < ch.end_ms < end:
                if item["id"] not in out[home.id]["crossing"] and end > home.end_ms:
                    out[home.id]["crossing"].append(item["id"])
    return out


def dedupe_overlap(per_chunk: dict[str, list[dict]], chunks: list[Chunk]) -> tuple[list[dict], list[dict]]:
    """Merge evidence reported by several chunks: each evidence id is kept once, from its owning chunk; the other
    reports are returned separately as ``overlap_duplicate`` (never counted as independent evidence)."""
    by_id = {ch.id: ch for ch in chunks}
    kept: dict[str, dict] = {}
    duplicates = []
    for cid in sorted(per_chunk, key=lambda c: by_id[c].seq):
        for item in per_chunk[cid]:
            home = owner(chunks, item["ms"])
            if home is not None and home.id == cid and item["id"] not in kept:
                kept[item["id"]] = item | {"chunk_id": cid}
            else:
                duplicates.append(item | {"chunk_id": cid, "owner": home.id if home else None,
                                          "disposition": "overlap_duplicate"})
    return sorted(kept.values(), key=lambda i: (i["ms"], i["id"])), duplicates


# -- persistence and bounded-memory summaries --------------------------------------------------------------------
def record_plan(store: ProjectStore, episode_id: str, source_sha: str, chunks: list[Chunk]) -> int:
    """Store the plan (idempotent: an identical chunk keeps its row and checkpoint)."""
    added = 0
    with store.transaction():
        for ch in chunks:
            if store.one("SELECT 1 FROM media_chunks WHERE id=?", (ch.id,)):
                continue
            store.conn.execute(
                "INSERT INTO media_chunks(id, episode_id, seq, start_ms, end_ms, context_start_ms, context_end_ms, "
                "chunking_version, source_sha256, boundary_reason, status, plan_fingerprint, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (ch.id, episode_id, ch.seq, ch.start_ms, ch.end_ms, ch.context_start_ms, ch.context_end_ms,
                 CHUNKING_VERSION, source_sha, ch.boundary_reason, "pending", ch.plan_fp, now()))
            added += 1
    return added


def stored(store: ProjectStore, episode_id: str, plan_fp: str | None = None) -> list[dict]:
    """Stored chunks of one plan (default: every plan of this chunking version, plan by plan)."""
    sql = "SELECT * FROM media_chunks WHERE episode_id=? AND chunking_version=?"
    params: tuple = (episode_id, CHUNKING_VERSION)
    if plan_fp is not None:
        sql, params = sql + " AND plan_fingerprint=?", params + (plan_fp,)
    return [dict(r) for r in store.query(sql + " ORDER BY plan_fingerprint, seq", params)]


def grid_frames(path: Path, frame_size: int, first: int, count: int) -> Iterator[bytes]:
    """Read ``count`` grid frames starting at ``first`` without loading the file (seek + bounded read)."""
    with path.open("rb") as handle:
        handle.seek(first * frame_size)
        for _ in range(count):
            block = handle.read(frame_size)
            if len(block) < frame_size:
                return
            yield block


def _change(a: bytes, b: bytes) -> float:
    return sum(abs(x - y) for x, y in zip(a, b)) / (255.0 * len(a))


def summarise(ws, episode_id: str, chunks: list[Chunk], *, max_window: int, on_chunk=None) -> dict:
    """Per-chunk analysis summary (frames analysed, analysed span, change statistics) in bounded memory, with a
    checkpoint per chunk. Resumes at the first chunk not yet complete for the current grid."""
    store = ws.store
    analysis = ws.path("episodes", episode_id, "analysis")
    meta = json.loads((analysis / "analysis.json").read_text(encoding="utf-8"))
    grid = analysis / "grid.bin"
    frame_size = meta["columns"] * meta["rows"] * 3
    total = grid.stat().st_size // frame_size
    fps = meta["fps"]
    signature = fingerprint({"size": grid.stat().st_size, "mtime": grid.stat().st_mtime_ns, "meta": meta,
                             "version": SUMMARY_VERSION})
    rows = {r["id"]: r for r in stored(store, episode_id, chunks[0].plan_fp if chunks else None)}
    done = skipped = 0
    peak_window = 0
    previous: bytes | None = None
    for ch in chunks:
        first = int(-(-ch.start_ms * fps // 1000))           # first grid frame owned by this chunk
        last = min(total, int(-(-ch.end_ms * fps // 1000)))
        row = rows.get(ch.id)
        if row and row["status"] == "complete" and json.loads(row["summary_json"]).get("grid") == signature:
            skipped += 1
            previous = None                                   # re-read the boundary frame below if needed
            continue
        if previous is None and first > 0:
            previous = next(grid_frames(grid, frame_size, first - 1, 1), None)
        n = n_changes = 0
        change_sum = 0.0                                      # running statistics: memory independent of length
        peak = 0.0
        index = first
        while index < last:
            count = min(max_window, last - index)
            window = list(grid_frames(grid, frame_size, index, count))
            peak_window = max(peak_window, len(window))
            for block in window:
                if previous is not None:
                    c = _change(previous, block)
                    change_sum += c
                    n_changes += 1
                    peak = max(peak, c)
                previous = block
                n += 1
            index += count
            del window
        covered_end = min(ch.end_ms, int(last * 1000 / fps)) if fps else ch.start_ms
        summary = {"grid": signature, "frames": n, "first_frame": first, "last_frame": last,
                   "analysed_ms": [ch.start_ms, covered_end if n else ch.start_ms],
                   "mean_change": round(change_sum / n_changes, 6) if n_changes else 0.0,
                   "peak_change": round(peak, 6), "fps": fps}
        with store.transaction():
            store.conn.execute("UPDATE media_chunks SET status='complete', summary_json=?, updated_at=? WHERE id=?",
                               (json.dumps(summary), now(), ch.id))
        done += 1
        if on_chunk is not None:
            on_chunk(ch, summary)
    return {"chunks": len(chunks), "summarised": done, "reused": skipped, "grid_frames": total,
            "peak_window_frames": peak_window, "frame_bytes": frame_size}


def as_dicts(chunks: list[Chunk]) -> list[dict]:
    return [asdict(c) for c in chunks]


def for_episode(ws, episode_id: str, *, record: bool = False) -> list[Chunk]:
    """The current chunk plan of one prepared episode from stored data: its duration and the cue timing of the
    transcript revision in use (timing only; text is never read or changed). ``record`` stores it."""
    from ..transcript import revisions as rv
    store, cfg = ws.store, ws.config
    ep = store.one("SELECT sha256, duration_seconds FROM episodes WHERE id=?", (episode_id,))
    if ep is None or not ep["duration_seconds"]:
        return []
    rev = rv.current_revision(store, episode_id)
    cues = [] if rev is None else [(r["start_ms"], r["end_ms"]) for r in store.query(
        "SELECT start_ms, end_ms FROM transcript_revision_cues WHERE revision_id=? ORDER BY seq", (rev.id,))]
    chunks = plan(episode_id, round(ep["duration_seconds"] * 1000), cues,
                  chunk_ms=int(cfg.get("longvideo", "chunk_seconds") * 1000),
                  overlap_ms=int(cfg.get("longvideo", "overlap_seconds") * 1000),
                  search_ms=int(cfg.get("longvideo", "boundary_search_seconds") * 1000))
    if record:
        record_plan(store, episode_id, ep["sha256"], chunks)
    return chunks
