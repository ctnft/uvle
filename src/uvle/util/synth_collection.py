"""Synthetic collections for tests and benchmarks (V0.3.2). Never used on real workspaces.

Running FFmpeg once per episode makes 100-1,000-episode collections impractical in a deterministic suite. Instead a
*template* episode (a synthetic lesson made with :mod:`uvle.util.synth` and preprocessed by the real pipeline) is
cloned at the database and file level:

* new episode identity (``SRC-`` + a derived SHA-256), every evidence id rewritten to the new episode;
* frame and preview files copied with a unique trailer so every clone has distinct bytes (and distinct hashes), unless
  ``distinct=False`` (used to test duplicate-content detection);
* pipeline stage records, the subtitle source and its transcript revision copied, the revision left in the
  template's review state unless the caller explicitly passes ``verified=True`` (test fixture only: a synthetic
  transcript; real transcripts are verified only by the user, ADR-015);
* optionally a longer synthetic manifest (``minutes``) whose densities follow a measured episode, as in
  ``benchmarks/learn_plan_scaling.py``.

The clones contain no private content: only the synthetic template's text and images.
"""
from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

from ..orchestration.store import now
from ..transcript import revisions as rv

FRAMES_PER_MIN, CUES_PER_MIN, SEGMENT_S = 48.2, 17.7, 52.0
REASONS = [["baseline"], ["visual_change"], ["transcript_cue"], ["visual_change", "transcript_cue"], ["baseline"],
           ["activity_sequence"], ["brief_hold"], ["colour_change"]]


def scale_manifest(manifest: dict, minutes: float, short: str) -> dict:
    """A synthetic manifest of ``minutes`` whose frames reuse the template's frame files (round robin)."""
    real = list(manifest["frames"])
    texts = [c["text"] for c in manifest["cues"]] or ["synthetic narration"]
    duration_ms = int(minutes * 60_000)
    n_frames, n_cues = max(1, round(FRAMES_PER_MIN * minutes)), max(1, round(CUES_PER_MIN * minutes))
    n_seg = max(1, round(duration_ms / (SEGMENT_S * 1000)))
    seg_ms = duration_ms / n_seg
    frames, cues, segments = [], [], []
    for i in range(n_frames):
        src = real[i % len(real)]
        ms = int((i + 0.5) * duration_ms / n_frames)
        fid = f"FRM-{short}-t{ms:08d}"
        frames.append({**src, "id": fid, "ms": ms, "reasons": REASONS[i % len(REASONS)], "origin": "selection",
                       "previous_frame": frames[-1]["id"] if frames else None, "next_frame": None,
                       "segment_id": f"SEG-{short}-{min(n_seg, int(ms // seg_ms) + 1):03d}"})
        if len(frames) > 1:
            frames[-2]["next_frame"] = fid
    source = manifest["cues"][0]["source"] if manifest["cues"] else "000000"
    for i in range(n_cues):
        start = int(i * duration_ms / n_cues)
        cues.append({"id": f"CUE-{short}-{source}-{i + 1:04d}", "start_ms": start, "end_ms": start + 2500,
                     "text": texts[i % len(texts)], "raw_text": texts[i % len(texts)], "flags": [], "source": source})
    for s in range(n_seg):
        lo, hi = int(s * seg_ms), int((s + 1) * seg_ms)
        segments.append({"id": f"SEG-{short}-{s + 1:03d}", "seq": s + 1, "start_ms": lo, "end_ms": hi,
                         "cue_ids": [c["id"] for c in cues if lo <= c["start_ms"] < hi],
                         "frame_ids": [f["id"] for f in frames if lo <= f["ms"] < hi], "scene_ids": []})
    episode = dict(manifest["episode"], duration_seconds=duration_ms / 1000)
    return dict(manifest, episode=episode, frames=frames, cues=cues, segments=segments, scene_boundaries=[],
                visual_changes=[], suppressed_candidates=[])


def _copy_rows(store, table: str, old: str, new: str, old_short: str, new_short: str) -> None:
    rows = store.query(f"SELECT * FROM {table} WHERE episode_id=?", (old,))
    for r in rows:
        d = {k: (v.replace(old_short, new_short) if isinstance(v, str) else v) for k, v in dict(r).items()}
        d["episode_id"] = new
        if isinstance(d.get("id"), int):
            d.pop("id")
        cols = ",".join(d)
        store.conn.execute(f"INSERT INTO {table}({cols}) VALUES ({','.join('?' * len(d))})", tuple(d.values()))


def clone_episode(ws, template_id: str, index: int, *, verified: bool = False, minutes: float | None = None,
                  distinct: bool = True, episode_number: int | None = None) -> str:
    store = ws.store
    tpl = dict(store.one("SELECT * FROM episodes WHERE id=?", (template_id,)))
    sha = hashlib.sha256(f"{tpl['sha256']}:{index}:{distinct}".encode()).hexdigest()
    new = f"SRC-{sha[:12]}"
    old_short, new_short = template_id[4:], new[4:]
    src_dir, dst_dir = ws.path("episodes", template_id), ws.path("episodes", new)
    manifest_text = (src_dir / "manifest.json").read_text(encoding="utf-8").replace(old_short, new_short)
    manifest = json.loads(manifest_text)
    if minutes is not None:
        manifest = scale_manifest(manifest, minutes, new_short)
    dst_dir.mkdir(parents=True, exist_ok=False)
    for sub in ("frames", "previews", "analysis"):
        (dst_dir / sub).mkdir()
    hashes: dict[str, str] = {}
    for sub in ("frames", "previews"):
        for f in (src_dir / sub).iterdir():
            target = dst_dir / sub / f.name.replace(old_short, new_short)
            data = f.read_bytes() + (f"\nuvle-synthetic-clone-{index}".encode() if distinct else b"")
            target.write_bytes(data)
            hashes[f"episodes/{new}/{sub}/{target.name}"] = hashlib.sha256(data).hexdigest()
    for f in (src_dir / "analysis").iterdir():
        shutil.copyfile(f, dst_dir / "analysis" / f.name)
    for f in manifest["frames"]:
        f["sha256"] = hashes.get(f["path"], f.get("sha256"))
        if f.get("preview_path"):
            f["preview_sha256"] = hashes.get(f["preview_path"], f.get("preview_sha256"))
    manifest["episode"] = dict(manifest["episode"], id=new, sha256=sha, display_name=f"synthetic {index:04d}",
                               episode_number=episode_number)
    (dst_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    if (src_dir / "timeline.jsonl").is_file():
        (dst_dir / "timeline.jsonl").write_text((src_dir / "timeline.jsonl").read_text(encoding="utf-8")
                                                .replace(old_short, new_short), encoding="utf-8")
    with store.transaction():
        pos = store.one("SELECT COALESCE(MAX(queue_position), 0) + 1 FROM episodes")[0]
        store.conn.execute(
            "INSERT INTO episodes(id, sha256, display_name, episode_number, size_bytes, duration_seconds, width, height, "
            "fps, video_codec, audio_codec, has_audio, embedded_subtitle_streams, probe_json, queue_position, "
            "imported_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (new, sha, f"synthetic {index:04d}", episode_number, tpl["size_bytes"],
             manifest["episode"]["duration_seconds"], tpl["width"], tpl["height"], tpl["fps"], tpl["video_codec"],
             tpl["audio_codec"], tpl["has_audio"], tpl["embedded_subtitle_streams"], tpl["probe_json"], pos, now()))
        sub_map = {}
        for r in store.query("SELECT * FROM source_files WHERE episode_id=? ORDER BY id", (template_id,)):
            d = dict(r)
            old_id = d.pop("id")
            d["episode_id"] = new
            if d["kind"] == "video":
                d["sha256"] = sha
            cur = store.conn.execute(f"INSERT INTO source_files({','.join(d)}) VALUES ({','.join('?' * len(d))})",
                                     tuple(d.values()))
            sub_map[old_id] = cur.lastrowid
        _copy_rows(store, "stages", template_id, new, old_short, new_short)
        for r in store.query("SELECT * FROM frames WHERE episode_id=?", (template_id,)):
            d = {k: (v.replace(old_short, new_short) if isinstance(v, str) else v) for k, v in dict(r).items()}
            d["episode_id"] = new
            d["sha256"] = hashes.get(d.get("path"), d.get("sha256"))
            if d.get("preview_path"):
                d["preview_sha256"] = hashes.get(d["preview_path"], d.get("preview_sha256"))
            store.conn.execute(f"INSERT INTO frames({','.join(d)}) VALUES ({','.join('?' * len(d))})",
                               tuple(d.values()))
        for r in store.query("SELECT * FROM transcript_revisions WHERE episode_id=? ORDER BY revision",
                             (template_id,)):
            d = dict(r)
            old_rev = d.pop("id")
            d.update(episode_id=new, source_file_id=sub_map[d["source_file_id"]], previous_revision_id=None,
                     review_state="RAW" if d["review_state"] == "HUMAN_VERIFIED" else d["review_state"],
                     verified_at=None)
            cur = store.conn.execute(f"INSERT INTO transcript_revisions({','.join(d)}) VALUES "
                                     f"({','.join('?' * len(d))})", tuple(d.values()))
            for c in store.query("SELECT * FROM transcript_revision_cues WHERE revision_id=?", (old_rev,)):
                store.conn.execute("INSERT INTO transcript_revision_cues VALUES (?,?,?,?,?,?,?)",
                                   (cur.lastrowid, c["seq"], c["cue_id"].replace(old_short, new_short), c["start_ms"],
                                    c["end_ms"], c["text"], c["raw_text"]))
    if verified:
        rev = rv.current_revision(store, new)
        rv.set_state(store, new, rev.revision, "HUMAN_VERIFIED", confirmed=True,
                     note="synthetic test fixture (uvle.util.synth_collection)")
    return new


def frame_files(ws, episode_id: str) -> list[Path]:
    return sorted(ws.path("episodes", episode_id, "frames").iterdir())
