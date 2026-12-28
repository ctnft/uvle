"""Visual reinspection: validated, data-only requests for more evidence.

A request is a JSON object - never a command line, never a path. Each kind has a strict key
whitelist and numeric bounds; frame references must be existing evidence IDs of the episode.
Outputs are written under ``episodes/<id>/reinspect`` or ``roi`` with generated names; original
evidence frames are never modified. Every request (accepted or rejected) is logged.

Kinds:
  frame         {"kind":"frame","at":<seconds>}
  range         {"kind":"range","start":<s>,"end":<s>,"fps":<f>}           dense sampling, capped
  original      {"kind":"original","frame_id":"FRM-..."}                  original-resolution path
  roi           {"kind":"roi","frame_id":"FRM-..."|"at":<s>,"box":[x0,y0,x1,y1],"upscale":<n>}
  before_after  {"kind":"before_after","frame_id":"FRM-...","span":<s>,"count":<n>}
  context       {"kind":"context","frame_id":"FRM-..."|"at":<s>,"cues":<n>}
  legibility    {"kind":"legibility","frame_id":"FRM-..."|"at":<s>}        frames at t, t+0.5 s, t+1 s (text
                                                                           that is still fading in; V0.3)
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from typing import Any

from ..orchestration.store import now
from ..preprocess.media import extract_frame, image_size
from ..sources.manager import active_video_path
from ..util.hashing import sha256_file, sha256_bytes
from ..workspace import Workspace

_FRAME_ID = re.compile(r"^FRM-[0-9a-f]{12}-t\d{8}$")
ALLOWED = {
    "frame": ({"kind", "at"}, {"kind", "at"}),
    "range": ({"kind", "start", "end", "fps"}, {"kind", "start", "end"}),
    "original": ({"kind", "frame_id"}, {"kind", "frame_id"}),
    "roi": ({"kind", "frame_id", "at", "box", "upscale"}, {"kind", "box"}),
    "before_after": ({"kind", "frame_id", "span", "count"}, {"kind", "frame_id"}),
    "context": ({"kind", "frame_id", "at", "cues"}, {"kind"}),
    "legibility": ({"kind", "frame_id", "at"}, {"kind"}),
}
LEGIBILITY_OFFSETS = (0.0, 0.5, 1.0)
MAX_REQUESTS_PER_BATCH = 10


class RequestError(ValueError):
    pass


@dataclass
class Reinspector:
    ws: Workspace
    episode_id: str
    requested_by: str = "cli"

    def __post_init__(self) -> None:
        row = self.ws.store.one("SELECT * FROM episodes WHERE id=?", (self.episode_id,))
        if row is None:
            raise RequestError(f"unknown episode {self.episode_id}")
        self.episode = row
        self.short = self.episode_id[4:]
        from ..orchestration.pipeline import tools_from
        self.tools = tools_from(self.ws)
        self.max_frames = self.ws.config.get("visual", "max_reinspection_frames")
        self.max_upscale = self.ws.config.get("visual", "max_roi_upscale")

    # -- validation ------------------------------------------------------------
    def validate(self, request: Any) -> dict:
        if not isinstance(request, dict):
            raise RequestError("request must be a JSON object")
        kind = request.get("kind")
        if kind not in ALLOWED:
            raise RequestError(f"unknown request kind {kind!r}; allowed: {', '.join(sorted(ALLOWED))}")
        allowed, required = ALLOWED[kind]
        extra = set(request) - allowed
        if extra:
            raise RequestError(f"unexpected keys for {kind}: {', '.join(sorted(extra))}")
        missing = required - set(request)
        if missing:
            raise RequestError(f"missing keys for {kind}: {', '.join(sorted(missing))}")
        if kind in ("roi", "context", "legibility") and ("frame_id" in request) == ("at" in request):
            raise RequestError(f"{kind} needs exactly one of frame_id or at")
        clean = {"kind": kind}
        duration = float(self.episode["duration_seconds"])
        for key in ("at", "start", "end"):
            if key in request:
                clean[key] = self._number(request[key], key, 0, duration - 0.001)
        if "fps" in request:
            clean["fps"] = self._number(request["fps"], "fps", 0.1, 30)
        if "span" in request:
            clean["span"] = self._number(request["span"], "span", 0.1, 30)
        if "count" in request:
            clean["count"] = int(self._number(request["count"], "count", 1, 10, integer=True))
        if "cues" in request:
            clean["cues"] = int(self._number(request["cues"], "cues", 0, 20, integer=True))
        if "upscale" in request:
            clean["upscale"] = int(self._number(request["upscale"], "upscale", 1, self.max_upscale, integer=True))
        if "frame_id" in request:
            fid = request["frame_id"]
            if not isinstance(fid, str) or not _FRAME_ID.fullmatch(fid) or not fid.startswith(f"FRM-{self.short}-"):
                raise RequestError("frame_id must be an evidence frame ID of this episode")
            if self.ws.store.one("SELECT 1 FROM frames WHERE id=?", (fid,)) is None:
                raise RequestError(f"unknown frame {fid}")
            clean["frame_id"] = fid
        if "box" in request:
            box = request["box"]
            if not isinstance(box, list) or len(box) != 4:
                raise RequestError("box must be [x0, y0, x1, y1] normalised to 0..1")
            x0, y0, x1, y1 = (self._number(v, "box", 0, 1) for v in box)
            if x1 - x0 < 0.02 or y1 - y0 < 0.01:
                raise RequestError("box is too small or inverted")
            clean["box"] = [x0, y0, x1, y1]
        if kind == "range":
            if clean["end"] <= clean["start"]:
                raise RequestError("range end must be after start")
            count = math.ceil((clean["end"] - clean["start"]) * clean.get("fps", 2.0))
            if count > self.max_frames:
                raise RequestError(f"range would produce {count} frames (> {self.max_frames}); narrow it")
        return clean

    @staticmethod
    def _number(value: Any, name: str, low: float, high: float, integer: bool = False) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise RequestError(f"{name} must be a number")
        if integer and int(value) != value:
            raise RequestError(f"{name} must be an integer")
        if not low <= value <= high:
            raise RequestError(f"{name} must be within [{low:g}, {high:g}]")
        return float(value)

    # -- execution ----------------------------------------------------------------
    def execute(self, request: Any) -> dict:
        try:
            clean = self.validate(request)
        except RequestError as exc:
            self._log(request, "rejected", {"error": str(exc)})
            raise
        handler = getattr(self, f"_do_{clean['kind']}")
        result = handler(clean)
        self._log(clean, "complete", result)
        return result

    def execute_batch(self, requests: list[Any]) -> list[dict]:
        if not isinstance(requests, list):
            raise RequestError("requests must be a list")
        if len(requests) > MAX_REQUESTS_PER_BATCH:
            raise RequestError(f"at most {MAX_REQUESTS_PER_BATCH} requests per batch")
        results = []
        for request in requests:
            try:
                results.append({"request": request, "status": "complete", "result": self.execute(request)})
            except RequestError as exc:
                results.append({"request": request, "status": "rejected", "error": str(exc)})
        return results

    def _log(self, request: Any, status: str, result: dict) -> None:
        with self.ws.store.transaction():
            self.ws.store.conn.execute(
                "INSERT INTO reinspection_requests(episode_id, requested_by, request_json, status, result_json, created_at)"
                " VALUES (?,?,?,?,?,?)", (self.episode_id, self.requested_by,
                                         json.dumps(request, default=str)[:4000], status,
                                         json.dumps(result, default=str)[:20000], now()))

    def _frame_at(self, seconds: float) -> dict:
        ms = round(seconds * 1000)
        fid = f"FRM-{self.short}-t{ms:08d}"
        row = self.ws.store.one("SELECT * FROM frames WHERE id=?", (fid,))
        if row and self.ws.resolve(row["path"]).is_file():
            return self._frame_record(row)
        fmt = self.ws.config.get("visual", "evidence_format")
        target = self.ws.episode_dir(self.episode_id, "reinspect") / f"{fid}.{fmt}"
        preview = self.ws.episode_dir(self.episode_id, "reinspect") / f"{fid}.preview.jpg"
        extract_frame(self.tools, active_video_path(self.ws, self.episode_id), seconds, target, preview,
                      self.ws.config.get("visual", "preview_max_dimension"))
        width, height = image_size(target)
        with self.ws.store.transaction():
            self.ws.store.conn.execute(
                "INSERT OR REPLACE INTO frames(id, episode_id, timestamp_ms, path, sha256, width, height, preview_path, "
                "preview_sha256, reasons_json, change_json, origin) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (fid, self.episode_id, ms, self.ws.relative(target), sha256_file(target), width, height,
                 self.ws.relative(preview), sha256_file(preview), json.dumps(["reinspection"]), "{}", "reinspection"))
        # New evidence must reach the manifest/timeline: force the align stage to rerun next time.
        self.ws.store.invalidate_stages(self.episode_id, ["align"])
        return self._frame_record(self.ws.store.one("SELECT * FROM frames WHERE id=?", (fid,)))

    @staticmethod
    def _frame_record(row) -> dict:
        return {"id": row["id"], "ms": row["timestamp_ms"], "path": row["path"], "sha256": row["sha256"],
                "width": row["width"], "height": row["height"], "preview_path": row["preview_path"],
                "origin": row["origin"]}

    def _do_frame(self, req: dict) -> dict:
        return {"frames": [self._frame_at(req["at"])]}

    def _do_range(self, req: dict) -> dict:
        fps = req.get("fps", 2.0)
        count = math.ceil((req["end"] - req["start"]) * fps)
        return {"frames": [self._frame_at(req["start"] + i / fps) for i in range(count)]}

    def _do_legibility(self, req: dict) -> dict:
        if "frame_id" in req:
            start = self.ws.store.one("SELECT timestamp_ms FROM frames WHERE id=?", (req["frame_id"],))[0] / 1000
        else:
            start = req["at"]
        end = float(self.episode["duration_seconds"]) - 0.001
        times = sorted({min(start + offset, end) for offset in LEGIBILITY_OFFSETS})
        return {"frames": [self._frame_at(t) for t in times]}

    def _do_original(self, req: dict) -> dict:
        row = self.ws.store.one("SELECT * FROM frames WHERE id=?", (req["frame_id"],))
        return {"frames": [self._frame_record(row)]}

    def _do_before_after(self, req: dict) -> dict:
        row = self.ws.store.one("SELECT * FROM frames WHERE id=?", (req["frame_id"],))
        t = row["timestamp_ms"] / 1000
        span, count = req.get("span", 1.0), req.get("count", 2)
        step = span / count
        duration = float(self.episode["duration_seconds"])
        times = sorted({round(t + k * step, 3) for k in range(-count, count + 1) if 0 <= t + k * step < duration})
        return {"frames": [self._frame_at(x) for x in times], "anchor": req["frame_id"]}

    def _do_roi(self, req: dict) -> dict:
        if "frame_id" in req:
            row = self.ws.store.one("SELECT * FROM frames WHERE id=?", (req["frame_id"],))
            seconds, frame_ref = row["timestamp_ms"] / 1000, req["frame_id"]
        else:
            seconds, frame_ref = req["at"], None
        width, height = int(self.episode["width"]), int(self.episode["height"])
        x0, y0, x1, y1 = req["box"]
        px, py = int(x0 * width) // 2 * 2, int(y0 * height) // 2 * 2
        pw = max(16, int((x1 - x0) * width) // 2 * 2)
        ph = max(16, int((y1 - y0) * height) // 2 * 2)
        pw, ph = min(pw, width - px), min(ph, height - py)
        upscale = req.get("upscale", 2)
        ms = round(seconds * 1000)
        box_key = sha256_bytes(json.dumps([px, py, pw, ph, upscale]).encode())[:6]
        rid = f"ROI-{self.short}-t{ms:08d}-{box_key}"
        target = self.ws.episode_dir(self.episode_id, "roi") / f"{rid}.png"
        if not target.is_file():
            extract_frame(self.tools, active_video_path(self.ws, self.episode_id), seconds, target, None, 0,
                          crop=(px, py, pw, ph), upscale=upscale)
        w, h = image_size(target)
        with self.ws.store.transaction():
            self.ws.store.conn.execute(
                "INSERT OR REPLACE INTO regions(id, episode_id, frame_id, timestamp_ms, box_json, upscale, path, sha256, "
                "width, height, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (rid, self.episode_id, frame_ref, ms, json.dumps(req["box"]), upscale, self.ws.relative(target),
                 sha256_file(target), w, h, now()))
        return {"regions": [{"id": rid, "ms": ms, "frame_id": frame_ref, "box": req["box"],
                             "pixels": [px, py, pw, ph], "upscale": upscale, "path": self.ws.relative(target),
                             "width": w, "height": h}]}

    def _do_context(self, req: dict) -> dict:
        if "frame_id" in req:
            ms = self.ws.store.one("SELECT timestamp_ms FROM frames WHERE id=?", (req["frame_id"],))[0]
        else:
            ms = round(req["at"] * 1000)
        n = req.get("cues", 3)
        rows = self.ws.store.query("SELECT id, start_ms, end_ms, text FROM subtitle_segments WHERE episode_id=? "
                                   "ORDER BY start_ms", (self.episode_id,))
        during = [r for r in rows if r["start_ms"] <= ms < max(r["end_ms"], r["start_ms"] + 1)]
        before = [r for r in rows if r["end_ms"] <= ms and r not in during][-n:] if n else []
        after = [r for r in rows if r["start_ms"] > ms][:n] if n else []
        pick = lambda rs: [{"id": r["id"], "start_ms": r["start_ms"], "end_ms": r["end_ms"], "text": r["text"]}
                           for r in rs]
        return {"at_ms": ms, "before": pick(before), "during": pick(during), "after": pick(after)}
