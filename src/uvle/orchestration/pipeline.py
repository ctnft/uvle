"""Deterministic per-episode preprocessing with fingerprinted, resumable stages.

Stages: probe -> subtitles -> analysis -> selection -> extract -> align.

* A stage is reused only when its stored fingerprint equals the freshly computed one. Fingerprints
  chain upstream fingerprints, so a config change reruns exactly the affected stages and everything
  downstream of them (configuration-aware cache invalidation).
* DB writes per stage are transactional; file outputs are written to a temp name then renamed.
* ``extract`` checkpoints per frame: an interrupted run resumes without re-extracting or duplicating.
* Resource guards run before every stage; insufficient RAM/disk pauses the batch safely.
* One episode at a time; a failed episode is recorded and the batch continues with the next.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .. import __version__
from ..preprocess.media import Tools, analysis_fps, analysis_stream, extract_frame, extract_embedded_subtitle, \
    grid_shape, image_size, probe
from ..sources.manager import SourceManager, active_video_path
from ..transcript.revisions import current_revision, register_revision
from ..transcript.subtitles import coverage_ratio, parse_file
from ..util.hashing import fingerprint, sha256_file
from ..util.proc import ProcStats, self_peak_rss_bytes
from ..util.resources import ResourceError, ResourceGuard
from ..visual.analysis import Grid, Params, select, transcript_guidance
from ..workspace import Workspace
from ..alignment.timeline import align, build_segments, timeline
from .store import now

STAGES = ("probe", "subtitles", "analysis", "selection", "extract", "align")
# V0.3: selection 3 (fingerprint uses the transcript-guidance signature, not the subtitle hash; selection.json
# records cue spans instead of revision-specific cue IDs); subtitles 3 (revision snapshots); align 2 (manifest
# records the transcript revision and review state).
STAGE_VERSIONS = {"probe": 1, "subtitles": 3, "analysis": 1, "selection": 3, "extract": 2, "align": 2}
# Explicit dependency graph: a change reruns a stage and its dependants only. ``selection`` runs after
# ``subtitles`` (it reads the cues) but its fingerprint does not chain the subtitles fingerprint: it uses
# only the transcript-guidance signature (which cues trigger frames, and when). A text-only transcript
# correction therefore keeps the visual evidence (ADR-016).
STAGE_DEPS = {"probe": (), "subtitles": ("probe",), "analysis": ("probe",), "selection": ("analysis",),
              "extract": ("selection",), "align": ("extract", "subtitles")}
MANIFEST_SCHEMA = "uvle.evidence-manifest/1"


class StageFailure(RuntimeError):
    def __init__(self, stage: str, message: str):
        super().__init__(message)
        self.stage = stage


@dataclass
class EpisodeResult:
    episode_id: str
    status: str                          # complete | failed | paused | interrupted
    stages: dict[str, str] = field(default_factory=dict)     # stage -> ran | reused
    error: str | None = None
    stats: dict[str, Any] = field(default_factory=dict)


def frame_id(source_short: str, ms: int) -> str:
    return f"FRM-{source_short}-t{ms:08d}"


def cue_id(source_short: str, sub_short: str, seq: int) -> str:
    return f"CUE-{source_short}-{sub_short}-{seq:04d}"


def tools_from(ws: Workspace) -> Tools:
    c = ws.config
    return Tools(c.get("preprocess", "ffmpeg"), c.get("preprocess", "ffprobe"),
                 c.get("preprocess", "subprocess_timeout_seconds"), c.get("preprocess", "hwaccel"))


def _atomic_write(path: Path, text: str) -> None:
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(temp, path)


class Pipeline:
    def __init__(self, ws: Workspace, *, guard: ResourceGuard | None = None,
                 log: Callable[[str], None] = lambda _m: None,
                 fault: Callable[[str, str], None] | None = None):
        self.ws = ws
        self.store = ws.store
        self.tools = tools_from(ws)
        self.cfg = ws.config
        self.guard = guard or ResourceGuard(self.cfg.get("resources", "min_available_ram_mb"),
                                            self.cfg.get("resources", "min_free_disk_gb"))
        self.log = log
        self.fault = fault          # test hook: fault(stage, point) may raise to simulate a crash
        self.run_id: int | None = None

    # -- batch ---------------------------------------------------------------
    def run(self, episode_ids: list[str] | None, command: str = "preprocess",
            max_episodes: int | None = None) -> list[EpisodeResult]:
        config_fp = fingerprint(self.cfg.values)
        self.store.register_config(config_fp, self.cfg.values)
        self.run_id = self.store.start_run(command, config_fp, __version__)
        rows = self.store.query("SELECT id FROM episodes ORDER BY queue_position")
        queue = [r["id"] for r in rows if episode_ids is None or r["id"] in episode_ids]
        limit = max_episodes or self.cfg.get("batch", "max_videos_per_run")
        results: list[EpisodeResult] = []
        status = "complete"
        try:
            for episode_id in queue:
                if len([r for r in results if any(v == "ran" for v in r.stages.values())]) >= limit:
                    self.log(f"batch limit of {limit} processed episode(s) reached; run `uvle resume` to continue")
                    status = "partial"
                    break
                result = self.process_episode(episode_id)
                results.append(result)
                if result.status == "paused":
                    status = "paused"
                    break
                if result.status == "failed":
                    status = "partial"
        except KeyboardInterrupt:
            status = "interrupted"
            raise
        finally:
            summary = {"episodes": {r.episode_id: r.status for r in results},
                       "python_peak_rss_mb": _mb(self_peak_rss_bytes())}
            self.store.finish_run(self.run_id, status, summary)
        return results

    # -- one episode ------------------------------------------------------------
    def process_episode(self, episode_id: str) -> EpisodeResult:
        result = EpisodeResult(episode_id, "complete")
        fps: dict[str, str] = {}
        for stage in STAGES:
            try:
                fp = self._fingerprint(stage, episode_id, [fps[d] for d in STAGE_DEPS[stage]])
                existing = self.store.stage(episode_id, stage)
                if existing and existing["status"] == "complete" and existing["fingerprint"] == fp \
                        and self._outputs_valid(stage, episode_id):
                    result.stages[stage] = "reused"
                    fps[stage] = fp
                    continue
                self.guard.check(self.ws.root)
                self.store.set_stage(episode_id, stage, "running", run_id=self.run_id)
                started = time.monotonic()
                detail = getattr(self, f"_stage_{stage}")(episode_id) or {}
                detail["wall_seconds"] = round(time.monotonic() - started, 3)
                self.store.set_stage(episode_id, stage, "complete", fingerprint=fp, detail=detail)
                result.stages[stage] = "ran"
                result.stats[stage] = detail
                self.log(f"{episode_id} {stage}: done in {detail['wall_seconds']:.1f}s")
                fps[stage] = fp
            except ResourceError as exc:
                self.store.set_stage(episode_id, stage, "paused", detail={"error": str(exc), "code": exc.code})
                self.store.issue("error", exc.code, str(exc), run_id=self.run_id, episode_id=episode_id, stage=stage)
                result.status, result.error = "paused", str(exc)
                return result
            except KeyboardInterrupt:
                self.store.set_stage(episode_id, stage, "interrupted", detail={"error": "interrupted by user"})
                raise
            except Exception as exc:  # noqa: BLE001 - recorded, batch continues
                self.store.set_stage(episode_id, stage, "failed", detail={"error": str(exc)[:2000]})
                self.store.issue("error", "STAGE_FAILED", f"{stage}: {exc}"[:2000], run_id=self.run_id,
                                 episode_id=episode_id, stage=stage)
                result.status, result.error = "failed", f"{stage}: {exc}"
                return result
        return result

    def _maybe_fault(self, stage: str, point: str) -> None:
        if self.fault:
            self.fault(stage, point)

    # -- fingerprints ---------------------------------------------------------------
    def _fingerprint(self, stage: str, episode_id: str, upstream: list[str]) -> str:
        c = self.cfg
        episode = self.store.one("SELECT sha256 FROM episodes WHERE id=?", (episode_id,))
        if episode is None:
            raise StageFailure(stage, f"unknown episode {episode_id}")
        subs = []
        for r in self.store.query("SELECT sha256, path, size_bytes, mtime_ns FROM source_files WHERE episode_id=? "
                                  "AND kind='subtitle' AND status='active' ORDER BY sha256", (episode_id,)):
            try:                      # an original edited in place (size/mtime differ) must force a re-check
                st = Path(r["path"]).stat()
                same = st.st_size == r["size_bytes"] and st.st_mtime_ns == r["mtime_ns"]
            except OSError:
                same = False
            subs.append(r["sha256"] if same else f"{r['sha256']}:changed-on-disk")
        relevant: dict[str, Any] = {
            "probe": {},
            "subtitles": {"subtitle_files": subs, "order": c.get("transcript", "source_order"),
                          "min_coverage": c.get("transcript", "min_coverage_ratio")},
            "analysis": {k: c.get("visual", k) for k in ("analysis_fps", "max_analysis_frames", "grid_columns")}
                        | {"hwaccel": c.get("preprocess", "hwaccel")},
            "selection": {k: c.get("visual", k) for k in (
                "periodic_interval_seconds", "important_interval_seconds", "cell_change_threshold", "scene_threshold",
                "settle_seconds", "dedup_cell_threshold", "merge_tolerance_seconds", "transcript_guided",
                "transcript_cue_terms", "max_frames_per_video")}
                         | {"guidance": transcript_guidance(self._primary_cues(episode_id), self.params(episode_id))
                            if stage == "selection" else None},
            "extract": {k: c.get("visual", k) for k in ("evidence_format", "preview_max_dimension")},
            "align": {k: c.get("alignment", k) for k in ("segment_target_seconds", "segment_max_seconds",
                                                          "context_cues")},
        }[stage]
        return fingerprint({"stage": stage, "version": STAGE_VERSIONS[stage], "source": episode["sha256"],
                            "upstream": upstream, "config": relevant})

    def _stage_fp(self, episode_id: str, stage: str) -> str | None:
        row = self.store.stage(episode_id, stage)
        return row["fingerprint"] if row else None

    def _outputs_valid(self, stage: str, episode_id: str) -> bool:
        d = self.ws.episode_dir(episode_id)
        if stage == "analysis":
            return (d / "analysis" / "grid.bin").is_file() and (d / "analysis" / "analysis.json").is_file()
        if stage == "selection":
            return (d / "analysis" / "selection.json").is_file()
        if stage == "extract":
            rows = self.store.query("SELECT path, preview_path FROM frames WHERE episode_id=?", (episode_id,))
            return bool(rows) and all(self.ws.resolve(r["path"]).is_file() for r in rows)
        if stage == "align":
            return (d / "manifest.json").is_file() and (d / "timeline.jsonl").is_file()
        return True

    # -- stages -----------------------------------------------------------------------
    def _stage_probe(self, episode_id: str) -> dict:
        problems = SourceManager(self.ws, self.tools).verify_unchanged(episode_id)
        if problems:
            raise StageFailure("probe", "; ".join(problems))
        video = active_video_path(self.ws, episode_id)
        info = probe(self.tools, video)
        with self.store.transaction():
            self.store.conn.execute(
                "UPDATE episodes SET duration_seconds=?, width=?, height=?, fps=?, video_codec=?, audio_codec=?, "
                "has_audio=?, embedded_subtitle_streams=?, probe_json=? WHERE id=?",
                (info.duration_seconds, info.width, info.height, info.fps, info.video_codec, info.audio_codec,
                 int(info.has_audio), len(info.subtitle_streams), json.dumps(info.raw), episode_id))
        return {"duration_seconds": info.duration_seconds, "width": info.width, "height": info.height,
                "fps": info.fps, "embedded_subtitle_streams": len(info.subtitle_streams)}

    def _stage_subtitles(self, episode_id: str) -> dict:
        episode = self.store.one("SELECT * FROM episodes WHERE id=?", (episode_id,))
        short = episode_id[4:]
        # Embedded subtitle streams are extracted into the workspace (derived files, originals untouched).
        info = json.loads(episode["probe_json"] or "{}")
        embedded = [s for s in info.get("streams", []) if s.get("codec_type") == "subtitle"
                    and s.get("codec_name") in ("subrip", "srt", "webvtt", "mov_text", "ass", "ssa", "text")]
        if embedded:
            video = active_video_path(self.ws, episode_id)
            out_dir = self.ws.episode_dir(episode_id, "subtitles")
            for stream_info in embedded:
                target = out_dir / f"embedded-{int(stream_info['index']):02d}.srt"
                extract_embedded_subtitle(self.tools, video, int(stream_info["index"]), target)
                digest = sha256_file(target)
                with self.store.transaction():
                    self.store.conn.execute(
                        "INSERT OR IGNORE INTO source_files(episode_id, kind, path, sha256, size_bytes, mtime_ns, "
                        "language, format, short_id, registered_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (episode_id, "embedded_subtitle", self.ws.relative(target), digest, target.stat().st_size,
                         None, (stream_info.get("tags") or {}).get("language"), "srt", digest[:6], now()))
        files = self.store.query("SELECT * FROM source_files WHERE episode_id=? AND kind IN "
                                 "('subtitle','embedded_subtitle') AND status='active' ORDER BY id", (episode_id,))
        parsed = []
        for row in files:
            path = Path(row["path"]) if row["kind"] == "subtitle" else self.ws.resolve(row["path"])
            if not path.is_file() or sha256_file(path) != row["sha256"]:
                # Cue IDs embed the file hash: never attribute cues to a record that no longer matches the file.
                self.store.issue("warning", "SUBTITLE_CHANGED", f"subtitle {row['short_id']} is missing or changed "
                                 "since import; re-run `uvle import` to register the new version",
                                 run_id=self.run_id, episode_id=episode_id, stage="subtitles")
                continue
            parsed.append((row, parse_file(path)))
            register_revision(self.store, episode_id, row["id"], path)      # idempotent snapshot for provenance
        duration = episode["duration_seconds"] or 0
        min_cov = self.cfg.get("transcript", "min_coverage_ratio")
        order = {"embedded": "embedded_subtitle", "sidecar": "subtitle"}
        primary = None
        summary = []
        for row, res in parsed:
            cov = coverage_ratio(res.cues, duration)
            usable = bool(res.cues) and cov >= min_cov
            summary.append({"short_id": row["short_id"], "kind": row["kind"], "format": res.format,
                            "encoding": res.encoding, "cues": len(res.cues), "coverage": round(cov, 3),
                            "issues": len(res.issues), "usable": usable, "accounted": res.accounted})
        for source in self.cfg.get("transcript", "source_order"):
            kind = order.get(source)
            for (row, res), info_row in zip(parsed, summary):
                if kind and row["kind"] == kind and info_row["usable"] and primary is None:
                    primary = row["short_id"]
        with self.store.transaction():
            self.store.conn.execute("DELETE FROM subtitle_segments WHERE episode_id=?", (episode_id,))
            self.store.conn.execute("DELETE FROM subtitle_issues WHERE source_file_id IN "
                                    "(SELECT id FROM source_files WHERE episode_id=?)", (episode_id,))
            for row, res in parsed:
                for cue in res.cues:
                    self.store.conn.execute(
                        "INSERT INTO subtitle_segments(id, episode_id, source_file_id, seq, original_index, start_ms, "
                        "end_ms, text, raw_text, line_number, flags_json) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (cue_id(short, row["short_id"], cue.seq), episode_id, row["id"], cue.seq, cue.original_index,
                         cue.start_ms, cue.end_ms, cue.text, cue.raw_text, cue.line_number, json.dumps(cue.flags)))
                for issue in res.issues:
                    self.store.conn.execute(
                        "INSERT INTO subtitle_issues(source_file_id, line_number, severity, code, message, raw) "
                        "VALUES (?,?,?,?,?,?)", (row["id"], issue.line_number, issue.severity, issue.code,
                                                 issue.message, issue.raw))
            self._maybe_fault("subtitles", "after_insert")
        asr_required = primary is None
        if asr_required:
            engine = self.cfg.get("transcript", "asr_engine")
            self.store.issue("warning", "ASR_REQUIRED",
                             f"no usable subtitles; local ASR required (asr_engine={engine}, not run in V0.2 "
                             "unless installed and approved)", run_id=self.run_id, episode_id=episode_id,
                             stage="subtitles")
        return {"files": summary, "primary": primary, "asr_required": asr_required,
                "method": None if primary is None else next(s["kind"] for s in summary if s["short_id"] == primary)}

    def _primary_cues(self, episode_id: str) -> list[dict]:
        detail = json.loads(self.store.stage(episode_id, "subtitles")["detail_json"])
        primary = detail.get("primary")
        if not primary:
            return []
        rows = self.store.query(
            "SELECT s.* FROM subtitle_segments s JOIN source_files f ON f.id = s.source_file_id "
            "WHERE s.episode_id=? AND f.short_id=? ORDER BY s.seq", (episode_id, primary))
        return [{"id": r["id"], "start_ms": r["start_ms"], "end_ms": r["end_ms"], "text": r["text"],
                 "raw_text": r["raw_text"], "flags": json.loads(r["flags_json"]), "source": primary} for r in rows]

    def _stage_analysis(self, episode_id: str) -> dict:
        episode = self.store.one("SELECT * FROM episodes WHERE id=?", (episode_id,))
        video = active_video_path(self.ws, episode_id)
        c = self.cfg
        cols, rows = grid_shape(episode["width"], episode["height"], c.get("visual", "grid_columns"))
        fps = analysis_fps(episode["duration_seconds"], c.get("visual", "analysis_fps"),
                           c.get("visual", "max_analysis_frames"))
        out = self.ws.episode_dir(episode_id, "analysis")
        temp = out / "grid.bin.tmp"
        stats: list[ProcStats] = []
        count = 0
        with temp.open("wb") as handle:
            for block in analysis_stream(self.tools, video, fps, cols, rows, on_stats=stats.append):
                handle.write(block)
                count += 1
                if count == 50:
                    self._maybe_fault("analysis", "mid_stream")
        if count == 0:
            raise StageFailure("analysis", "analysis stream produced no frames")
        os.replace(temp, out / "grid.bin")
        meta = {"fps": fps, "columns": cols, "rows": rows, "frames": count,
                "duration_seconds": episode["duration_seconds"]}
        _atomic_write(out / "analysis.json", json.dumps(meta, indent=2))
        st = stats[0] if stats else ProcStats()
        return meta | {"ffmpeg_peak_rss_mb": _mb(st.peak_rss_bytes), "ffmpeg_cpu_seconds": st.cpu_seconds,
                       "grid_bytes": count * cols * rows * 3}

    def load_grid(self, episode_id: str) -> Grid:
        out = self.ws.episode_dir(episode_id, "analysis")
        meta = json.loads((out / "analysis.json").read_text(encoding="utf-8"))
        size = meta["columns"] * meta["rows"] * 3
        data = (out / "grid.bin").read_bytes()
        frames = [data[i:i + size] for i in range(0, len(data) - size + 1, size)]
        return Grid(meta["fps"], meta["columns"], meta["rows"], frames)

    def params(self, episode_id: str) -> Params:
        v = self.cfg.values["visual"]
        duration = self.store.one("SELECT duration_seconds FROM episodes WHERE id=?", (episode_id,))[0]
        return Params(duration=duration, baseline_interval=v["periodic_interval_seconds"],
                      important_interval=v["important_interval_seconds"], cell_threshold=v["cell_change_threshold"],
                      scene_threshold=v["scene_threshold"], settle_seconds=v["settle_seconds"],
                      dedup_threshold=v["dedup_cell_threshold"], merge_tolerance=v["merge_tolerance_seconds"],
                      max_frames=v["max_frames_per_video"], transcript_guided=v["transcript_guided"],
                      cue_terms=tuple(v["transcript_cue_terms"]))

    def _stage_selection(self, episode_id: str) -> dict:
        grid = self.load_grid(episode_id)
        cues = self._primary_cues(episode_id)
        sel = select(grid, self.params(episode_id), cues)
        cue_spans = {c["id"]: (c["start_ms"], c["end_ms"]) for c in cues}
        short = episode_id[4:]
        with self.store.transaction():
            for table in ("scene_boundaries", "visual_changes", "suppressed_candidates"):
                self.store.conn.execute(f"DELETE FROM {table} WHERE episode_id=?", (episode_id,))
            for ms, score in sel.scenes:
                self.store.conn.execute("INSERT OR REPLACE INTO scene_boundaries(id, episode_id, timestamp_ms, score) "
                                        "VALUES (?,?,?,?)", (f"SCN-{short}-t{ms:08d}", episode_id, ms, score))
            for ch in sel.changes:
                self.store.conn.execute(
                    "INSERT INTO visual_changes(episode_id, start_ms, settled_ms, max_cell, changed_cells, colour_only, "
                    "bbox_json) VALUES (?,?,?,?,?,?,?)", (episode_id, ch.start_ms, ch.settled_ms, ch.max_cell,
                                                          ch.changed_cells, int(ch.colour_only), json.dumps(
                                                              {"bbox": ch.bbox, "transient": ch.transient})))
            for cand, why, dup in sel.suppressed:
                self.store.conn.execute(
                    "INSERT OR REPLACE INTO suppressed_candidates(episode_id, timestamp_ms, reasons_json, "
                    "suppressed_because, duplicate_of_ms) VALUES (?,?,?,?,?)",
                    (episode_id, cand.ms, json.dumps(cand.reasons), why, dup))
        payload = {
            "retained": [{"ms": c.ms, "reasons": c.reasons, "change": c.change,
                          "cue_spans": sorted({cue_spans[i] for i in c.cue_ids if i in cue_spans})}
                         for c in sel.retained],
            "baseline_ms": sel.baseline_ms,
            "states": [{"start_ms": s.start_ms, "end_ms": s.end_ms, "kind": s.kind, "bbox": s.bbox}
                       for s in sel.states],
        }
        _atomic_write(self.ws.episode_dir(episode_id, "analysis") / "selection.json", json.dumps(payload, indent=1))
        reasons: dict[str, int] = {}
        for cand in sel.retained:
            for r in cand.reasons:
                reasons[r] = reasons.get(r, 0) + 1
        return {"retained": len(sel.retained), "suppressed": len(sel.suppressed), "scene_boundaries": len(sel.scenes),
                "visual_changes": len(sel.changes), "states": len(sel.states), "baseline_candidates": len(sel.baseline_ms),
                "reasons": reasons}

    def _stage_extract(self, episode_id: str) -> dict:
        short = episode_id[4:]
        selection = json.loads((self.ws.episode_dir(episode_id, "analysis") / "selection.json").read_text("utf-8"))
        video = active_video_path(self.ws, episode_id)
        fmt = self.cfg.get("visual", "evidence_format")
        preview_max = self.cfg.get("visual", "preview_max_dimension")
        frames_dir = self.ws.episode_dir(episode_id, "frames")
        previews_dir = self.ws.episode_dir(episode_id, "previews")
        wanted = {}
        extracted = reused = 0
        peak = 0
        for n, cand in enumerate(selection["retained"]):
            fid = frame_id(short, cand["ms"])
            wanted[fid] = cand
            original = frames_dir / f"{fid}.{fmt}"
            preview = previews_dir / f"{fid}.jpg"
            row = self.store.one("SELECT sha256, preview_sha256, origin, path FROM frames WHERE id=?", (fid,))
            if row and row["origin"] == "reinspection" and self.ws.resolve(row["path"]).is_file():
                # Already captured on demand: never replace reinspection evidence, just add the selection reasons.
                with self.store.transaction():
                    self.store.conn.execute("UPDATE frames SET reasons_json=?, change_json=? WHERE id=?",
                                            (json.dumps(cand["reasons"] + ["reinspection"]),
                                             json.dumps(cand["change"]), fid))
                reused += 1
                continue
            if row and original.is_file() and preview.is_file() and sha256_file(original) == row["sha256"]:
                with self.store.transaction():
                    self.store.conn.execute("UPDATE frames SET reasons_json=?, change_json=? WHERE id=?",
                                            (json.dumps(cand["reasons"]), json.dumps(cand["change"]), fid))
                reused += 1
                continue
            stats = extract_frame(self.tools, video, cand["ms"] / 1000, original, preview, preview_max)
            peak = max(peak, stats.peak_rss_bytes or 0)
            width, height = image_size(original)
            with self.store.transaction():
                self.store.conn.execute(
                    "INSERT OR REPLACE INTO frames(id, episode_id, timestamp_ms, path, sha256, width, height, "
                    "preview_path, preview_sha256, reasons_json, change_json, origin) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (fid, episode_id, cand["ms"], self.ws.relative(original), sha256_file(original), width, height,
                     self.ws.relative(preview), sha256_file(preview), json.dumps(cand["reasons"]),
                     json.dumps(cand["change"]), "selection"))
            extracted += 1
            if n == 2:
                self._maybe_fault("extract", "after_three_frames")
        stale = [r for r in self.store.query("SELECT id, path, preview_path FROM frames WHERE episode_id=? "
                                             "AND origin='selection'", (episode_id,)) if r["id"] not in wanted]
        with self.store.transaction():
            for r in stale:
                self.store.conn.execute("DELETE FROM frames WHERE id=?", (r["id"],))
            for r in self.store.query("SELECT id FROM frames WHERE episode_id=? AND origin='reinspection'",
                                      (episode_id,)):
                if r["id"] not in wanted:
                    self.store.conn.execute("UPDATE frames SET reasons_json=?, change_json='{}' WHERE id=?",
                                            (json.dumps(["reinspection"]), r["id"]))
        for r in stale:
            for rel in (r["path"], r["preview_path"]):
                if rel:
                    self.ws.resolve(rel).unlink(missing_ok=True)
        return {"frames": len(wanted), "extracted": extracted, "reused": reused, "removed_stale": len(stale),
                "ffmpeg_peak_rss_mb": _mb(peak)}

    def _stage_align(self, episode_id: str) -> dict:
        episode = self.store.one("SELECT * FROM episodes WHERE id=?", (episode_id,))
        short = episode_id[4:]
        cues = self._primary_cues(episode_id)
        frames = [{"id": r["id"], "ms": r["timestamp_ms"], "reasons": json.loads(r["reasons_json"]),
                   "row": r} for r in self.store.query("SELECT * FROM frames WHERE episode_id=? ORDER BY timestamp_ms",
                                                         (episode_id,))]
        scenes = [{"id": r["id"], "ms": r["timestamp_ms"], "score": r["score"]} for r in self.store.query(
            "SELECT * FROM scene_boundaries WHERE episode_id=? ORDER BY timestamp_ms", (episode_id,))]
        changes = []
        for r in self.store.query("SELECT * FROM visual_changes WHERE episode_id=? ORDER BY start_ms", (episode_id,)):
            extra = json.loads(r["bbox_json"])
            changes.append({"start_ms": r["start_ms"], "settled_ms": r["settled_ms"], "max_cell": r["max_cell"],
                            "changed_cells": r["changed_cells"], "colour_only": bool(r["colour_only"]),
                            "bbox": extra["bbox"], "transient": extra["transient"]})
        duration_ms = round(episode["duration_seconds"] * 1000)
        a = self.cfg.values["alignment"]
        segments = build_segments(short, duration_ms, cues, [s["ms"] for s in scenes],
                                  round(a["segment_target_seconds"] * 1000), round(a["segment_max_seconds"] * 1000))
        alignments = align(frames, cues, segments, a["context_cues"], scenes)
        by_frame = {fa.frame_id: fa for fa in alignments}
        with self.store.transaction():
            self.store.conn.execute("DELETE FROM segments WHERE episode_id=?", (episode_id,))
            self.store.conn.execute("DELETE FROM alignments WHERE episode_id=?", (episode_id,))
            for seg in segments:
                self.store.conn.execute("INSERT INTO segments(id, episode_id, seq, start_ms, end_ms) VALUES (?,?,?,?,?)",
                                        (seg.id, episode_id, seg.seq, seg.start_ms, seg.end_ms))
            cue_ms = {c["id"]: c for c in cues}
            for fa in alignments:
                for cid in fa.during:
                    self.store.conn.execute("INSERT INTO alignments VALUES (?,?,?,?,?,?)",
                                            (episode_id, fa.frame_id, cid, "during", fa.ms - cue_ms[cid]["start_ms"],
                                             fa.segment_id))
                for cid, rel in ((fa.previous_cue, "previous"), (fa.next_cue, "next")):
                    if cid:
                        ref = cue_ms[cid]["end_ms"] if rel == "previous" else cue_ms[cid]["start_ms"]
                        self.store.conn.execute("INSERT INTO alignments VALUES (?,?,?,?,?,?)",
                                                (episode_id, fa.frame_id, cid, rel, fa.ms - ref, fa.segment_id))
        events = timeline(cues, frames, scenes, changes, segments)
        out = self.ws.episode_dir(episode_id)
        _atomic_write(out / "timeline.jsonl", "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in events))
        manifest = self.build_manifest(episode, cues, frames, by_frame, scenes, changes, segments)
        _atomic_write(out / "manifest.json", json.dumps(manifest, indent=1, ensure_ascii=False))
        aligned = sum(1 for fa in alignments if fa.during)
        return {"segments": len(segments), "frames": len(frames), "frames_with_active_cue": aligned,
                "cues": len(cues), "timeline_events": len(events)}

    def build_manifest(self, episode, cues, frames, by_frame, scenes, changes, segments) -> dict:
        episode_id = episode["id"]
        sub_detail = json.loads(self.store.stage(episode_id, "subtitles")["detail_json"])
        sources = [{"kind": r["kind"], "sha256": r["sha256"], "short_id": r["short_id"], "format": r["format"],
                    "language": r["language"], "status": r["status"],
                    "primary": r["short_id"] == sub_detail.get("primary")
                    if r["kind"] != "video" else None}
                   for r in self.store.query("SELECT * FROM source_files WHERE episode_id=? ORDER BY id", (episode_id,))]
        issues = [{"severity": r["severity"], "code": r["code"], "message": r["message"], "line": r["line_number"]}
                  for r in self.store.query("SELECT i.* FROM subtitle_issues i JOIN source_files f ON f.id=i.source_file_id "
                                            "WHERE f.episode_id=?", (episode_id,))]
        suppressed = {}
        for r in self.store.query("SELECT suppressed_because, COUNT(*) AS n FROM suppressed_candidates "
                                  "WHERE episode_id=? GROUP BY suppressed_because", (episode_id,)):
            suppressed[r["suppressed_because"]] = r["n"]
        frame_records = []
        for f in frames:
            r, fa = f["row"], by_frame[f["id"]]
            frame_records.append({
                "id": f["id"], "ms": f["ms"], "path": r["path"], "sha256": r["sha256"], "width": r["width"],
                "height": r["height"], "preview_path": r["preview_path"], "preview_sha256": r["preview_sha256"],
                "origin": r["origin"], "reasons": f["reasons"], "change": json.loads(r["change_json"]),
                "cues_during": fa.during, "previous_cue": fa.previous_cue, "next_cue": fa.next_cue,
                "context_before": fa.context_before, "context_after": fa.context_after,
                "previous_frame": fa.previous_frame, "next_frame": fa.next_frame, "segment_id": fa.segment_id})
        stage_fps = {s: self._stage_fp(episode_id, s) for s in STAGES}
        analysis_meta = json.loads((self.ws.episode_dir(episode_id, "analysis") / "analysis.json").read_text("utf-8"))
        rev = current_revision(self.store, episode_id)
        if rev is not None and rev.short_id != sub_detail.get("primary"):
            rev = None
        return {
            "schema": MANIFEST_SCHEMA, "uvle_version": __version__, "generated_at": now(),
            "episode": {"id": episode_id, "display_name": episode["display_name"],
                        "episode_number": episode["episode_number"], "sha256": episode["sha256"],
                        "duration_seconds": episode["duration_seconds"], "width": episode["width"],
                        "height": episode["height"], "fps": episode["fps"], "has_audio": bool(episode["has_audio"])},
            "sources": sources,
            "processing": {"config_fingerprint": fingerprint(self.cfg.values), "stage_fingerprints": stage_fps,
                           "analysis": analysis_meta, "selection": {k: self.cfg.get("visual", k) for k in (
                               "periodic_interval_seconds", "important_interval_seconds", "cell_change_threshold",
                               "scene_threshold", "settle_seconds", "dedup_cell_threshold")}},
            "transcript": {"primary_source": sub_detail.get("primary"), "method": sub_detail.get("method"),
                           "revision": rev.revision if rev else None, "review_state": rev.review_state if rev else None,
                           "revision_sha256": rev.sha256 if rev else None,
                           "asr_required": sub_detail.get("asr_required"), "files": sub_detail.get("files"),
                           "issues": issues},
            "cues": cues,
            "frames": frame_records,
            "scene_boundaries": scenes,
            "visual_changes": changes,
            "segments": [{"id": s.id, "seq": s.seq, "start_ms": s.start_ms, "end_ms": s.end_ms, "cue_ids": s.cue_ids,
                          "frame_ids": s.frame_ids, "scene_ids": s.scene_ids} for s in segments],
            "suppressed_candidates": suppressed,
        }


def _mb(value: int | None) -> float | None:
    return None if value is None else round(value / 1024**2, 1)


def episode_status(ws: Workspace) -> list[dict]:
    rows = []
    for ep in ws.store.query("SELECT * FROM episodes ORDER BY queue_position"):
        stages = {r["stage"]: r["status"] for r in ws.store.query("SELECT stage, status FROM stages WHERE episode_id=?",
                                                                   (ep["id"],))}
        done = sum(stages.get(s) == "complete" for s in STAGES)
        frames = ws.store.one("SELECT COUNT(*) FROM frames WHERE episode_id=?", (ep["id"],))[0]
        cues = ws.store.one("SELECT COUNT(*) FROM subtitle_segments WHERE episode_id=?", (ep["id"],))[0]
        rows.append({"id": ep["id"], "episode_number": ep["episode_number"], "display_name": ep["display_name"],
                     "duration_seconds": ep["duration_seconds"], "stages_complete": done, "stages_total": len(STAGES),
                     "stage_status": {s: stages.get(s, "pending") for s in STAGES}, "frames": frames, "cues": cues})
    return rows
