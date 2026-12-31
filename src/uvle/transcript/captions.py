"""Visible-caption evidence: read the burned-in captions of retained frames with a local OCR engine (ADR-038).

* Existing retained frames are used first; their files, ids and hashes are untouched. Extra caption crops are
  extracted only at requested timestamps, and stored under ``episodes/<id>/captions/``.
* Only a configured region of the frame is read, so chart labels, prices and headers outside it are never taken for
  captions. Lines smaller than most of the caption text are dropped (labels that reach into the region).
* Every reading keeps its frame or timestamp, crop, scale, engine and text. Readings are cached by source content,
  crop, scale and engine identity. Text read from a frame is untrusted data.
* No network and no model download. If no OCR engine is available the evidence is simply missing.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from ..orchestration.store import now
from ..preprocess.media import MediaError, Tools, extract_frame
from ..util.hashing import fingerprint, sha256_file
from ..util.proc import ProcessError, run
from ..util.redact import redact

CAPTION_VERSION = "caption-evidence-v1"
SCALES = (1.0, 1.5)          # native size reads best; the second size is an independent reading
_SCRIPT = Path(__file__).with_name("ocr_windows.ps1")


class CaptionError(RuntimeError):
    pass


class OcrEngine(Protocol):
    name: str

    def identity(self) -> str: ...
    def available(self) -> tuple[bool, str]: ...
    def read(self, images: list[Path], work: Path) -> list[list[dict]]: ...


class WindowsOcr:
    """The OCR engine that ships with Windows, called through Windows PowerShell 5.1 (argv list, timeout)."""
    name = "windows-media-ocr"

    def __init__(self, language: str, timeout: float = 900):
        if not re.fullmatch(r"[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*", language):
            raise CaptionError(f"bad OCR language tag {language!r}")
        self.language, self.timeout = language, timeout
        self.exe = shutil.which("powershell.exe") if os.name == "nt" else None

    def identity(self) -> str:
        build = sys.getwindowsversion().build if os.name == "nt" else 0
        return f"{self.name}/{self.language}/build{build}/{sha256_file(_SCRIPT)[:12]}"

    def available(self) -> tuple[bool, str]:
        if not self.exe:
            return False, "Windows OCR needs Windows and powershell.exe"
        return True, self.identity()

    def read(self, images: list[Path], work: Path) -> list[list[dict]]:
        if not images:
            return []
        listing, out = work / "ocr-list.txt", work / "ocr-out.jsonl"
        listing.write_text("\n".join(str(p) for p in images) + "\n", encoding="utf-8")
        res = run([self.exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "RemoteSigned", "-File", str(_SCRIPT),
                   "-ListFile", str(listing), "-OutFile", str(out), "-Lang", self.language], timeout=self.timeout)
        if res.returncode != 0:
            raise CaptionError("Windows OCR failed: " + redact(res.stderr.strip()[-400:]))
        rows = [json.loads(x) for x in out.read_text(encoding="utf-8").splitlines() if x.strip()]
        if len(rows) != len(images):
            raise CaptionError(f"Windows OCR returned {len(rows)} results for {len(images)} images")
        return [r["lines"] or [] for r in rows]


@dataclass(frozen=True)
class Region:
    """Fractions of the frame. The default covers a lower caption band; settings hold the actual values."""
    left: float
    top: float
    width: float
    height: float

    def __post_init__(self):
        if not (0 <= self.left < 1 and 0 <= self.top < 1 and 0 < self.width <= 1 and 0 < self.height <= 1
                and self.left + self.width <= 1.0001 and self.top + self.height <= 1.0001):
            raise CaptionError("caption region must lie inside the frame (fractions 0-1)")

    def pixels(self, width: int, height: int) -> tuple[int, int, int, int]:
        x, y = int(width * self.left), int(height * self.top)
        w, h = min(width - x, round(width * self.width)), min(height - y, round(height * self.height))
        if w < 16 or h < 16:
            raise CaptionError(f"caption region is too small for a {width}x{height} frame")
        return x, y, w, h


def region_from(config) -> Region:
    return Region(*(config.get("caption_review", k) for k in ("region_left", "region_top", "region_width",
                                                             "region_height")))


def _prepare(tools: Tools, images: list[Path], crop: tuple[int, int, int, int] | None, scale: float,
             work: Path) -> list[Path]:
    """Crop, take the red channel (white and red caption text are both bright in it), invert, scale. One FFmpeg run."""
    tag = f"s{int(scale * 100)}"
    listing = work / f"{tag}.txt"
    listing.write_text("".join("file '" + p.resolve().as_posix().replace("'", "'\\''") + "'\n" for p in images),
                       encoding="utf-8")
    chain = ([f"crop={crop[2]}:{crop[3]}:{crop[0]}:{crop[1]}"] if crop else []) + [
        "format=gbrp", "extractplanes=r", "negate"]
    if scale != 1.0:
        chain.append(f"scale=trunc(iw*{scale}):trunc(ih*{scale}):flags=lanczos")
    chain.append("setpts=N/TB")
    res = run([tools.ffmpeg, "-v", "error", "-nostdin", "-y", "-f", "concat", "-safe", "0", "-i", str(listing), "-vf",
               ",".join(chain), "-fps_mode", "passthrough", str(work / f"{tag}-%06d.png")], timeout=min(tools.timeout, 900))
    out = sorted(work.glob(f"{tag}-*.png"))
    if res.returncode != 0 or len(out) != len(images):
        raise CaptionError(f"caption crops failed ({len(out)} of {len(images)}): " + redact(res.stderr.strip()[-300:]))
    return out


def _main_lines(lines: list[dict]) -> list[dict]:
    """Drop lines much smaller than the caption text (labels or footers that reach into the region)."""
    lines = [l for l in lines if l.get("text", "").strip()]
    if not lines:
        return []
    size = max(l["box"][3] for l in lines)
    return [l for l in lines if l["box"][3] >= 0.5 * size]


def _reading_order(lines: list[dict]) -> str:
    """Rows from top to bottom, and left to right inside a row (coloured words are returned as separate lines)."""
    rows: list[list[dict]] = []
    for l in sorted(lines, key=lambda l: l["box"][1] + l["box"][3] / 2):
        middle = l["box"][1] + l["box"][3] / 2
        if rows and abs(middle - (rows[-1][0]["box"][1] + rows[-1][0]["box"][3] / 2)) < 0.6 * max(
                l["box"][3], rows[-1][0]["box"][3]):
            rows[-1].append(l)
        else:
            rows.append([l])
    return " ".join(l["text"].strip() for row in rows for l in sorted(row, key=lambda l: l["box"][0]))


def _store(store, episode_id: str, sha: str, rows: list[tuple]) -> None:
    with store.transaction():
        store.conn.executemany(
            "INSERT OR REPLACE INTO caption_reads(episode_id, source_sha256, timestamp_ms, frame_id, origin, image_path, "
            "crop_json, scale, engine, lines_json, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows)


def read_retained(ws, episode_id: str, engine: OcrEngine, tools: Tools) -> dict[str, int]:
    """OCR the caption region of every retained frame that has no cached reading for this configuration."""
    store = ws.store
    ep = store.one("SELECT sha256 FROM episodes WHERE id=?", (episode_id,))
    region, ident = region_from(ws.config), engine.identity()
    frames = store.query("SELECT id, timestamp_ms, path, width, height FROM frames WHERE episode_id=? ORDER BY "
                         "timestamp_ms, id", (episode_id,))
    done = {(r["frame_id"], r["scale"], r["crop_json"]) for r in store.query(
        "SELECT frame_id, scale, crop_json FROM caption_reads WHERE episode_id=? AND source_sha256=? AND engine=? AND "
        "origin='retained'", (episode_id, ep["sha256"], ident))}
    stats = {"frames": len(frames), "read": 0, "cached": 0, "missing_files": 0}
    groups: dict[tuple, list] = {}
    for f in frames:
        crop = region.pixels(f["width"], f["height"])
        todo = [s for s in SCALES if (f["id"], s, json.dumps(crop)) not in done]
        if not todo:
            stats["cached"] += 1
            continue
        path = ws.resolve(f["path"])
        if not path.is_file():
            stats["missing_files"] += 1
            continue
        groups.setdefault((f["width"], f["height"], crop), []).append((f, path))
    for (_, _, crop), items in groups.items():
        with tempfile.TemporaryDirectory(prefix="uvle-ocr-", ignore_cleanup_errors=True) as tmp:
            work = Path(tmp)
            rows = []
            for scale in SCALES:
                images = _prepare(tools, [p for _, p in items], crop, scale, work)
                for (f, _), lines in zip(items, engine.read(images, work)):
                    rows.append((episode_id, ep["sha256"], f["timestamp_ms"], f["id"], "retained", f["path"],
                                 json.dumps(crop), scale, ident, json.dumps(_main_lines(lines), ensure_ascii=False),
                                 now()))
            _store(store, episode_id, ep["sha256"], rows)
            stats["read"] += len(items)
    return stats


def read_targeted(ws, episode_id: str, video: Path, timestamps_ms: list[int], engine: OcrEngine,
                  tools: Tools) -> dict[str, int]:
    """Extract and read the caption region at extra timestamps (only those not cached). The video is only read."""
    store = ws.store
    ep = store.one("SELECT sha256, width, height FROM episodes WHERE id=?", (episode_id,))
    crop = region_from(ws.config).pixels(ep["width"], ep["height"])
    ident = engine.identity()
    done = {r[0] for r in store.query("SELECT timestamp_ms FROM caption_reads WHERE episode_id=? AND source_sha256=? AND "
                                      "engine=? AND crop_json=? AND origin='targeted'",
                                      (episode_id, ep["sha256"], ident, json.dumps(crop)))}
    todo = [t for t in sorted(set(timestamps_ms)) if t not in done]
    stats = {"requested": len(set(timestamps_ms)), "cached": len(set(timestamps_ms)) - len(todo), "extracted": 0,
             "failed": 0, "bytes": 0}
    folder = ws.episode_dir(episode_id, "captions")
    if todo:
        folder.mkdir(parents=True, exist_ok=True)
    items = []
    key = fingerprint(list(crop))[:8]
    for t in todo:
        target = folder / f"CAP-{episode_id[4:]}-t{t:08d}-{key}.png"
        try:
            if not target.is_file():
                extract_frame(tools, video, t / 1000, target, None, 0, crop=crop)
            items.append((t, target))
            stats["extracted"] += 1
            stats["bytes"] += target.stat().st_size
        except (MediaError, ProcessError, OSError):
            stats["failed"] += 1
    if items:
        with tempfile.TemporaryDirectory(prefix="uvle-ocr-", ignore_cleanup_errors=True) as tmp:
            work, rows = Path(tmp), []
            for scale in SCALES:
                images = _prepare(tools, [p for _, p in items], None, scale, work)
                for (t, p), lines in zip(items, engine.read(images, work)):
                    rows.append((episode_id, ep["sha256"], t, None, "targeted", ws.relative(p), json.dumps(crop), scale,
                                 ident, json.dumps(_main_lines(lines), ensure_ascii=False), now()))
            _store(store, episode_id, ep["sha256"], rows)
    return stats


# -- timeline ---------------------------------------------------------------------------------------------------
def readings(ws, episode_id: str, engine_identity: str) -> list[dict[str, Any]]:
    """One entry per image: its time and the text of each scale (primary first)."""
    store = ws.store
    ep = store.one("SELECT sha256, width, height FROM episodes WHERE id=?", (episode_id,))
    crop = json.dumps(region_from(ws.config).pixels(ep["width"], ep["height"]))
    out: dict[tuple, dict] = {}
    for r in store.query("SELECT * FROM caption_reads WHERE episode_id=? AND source_sha256=? AND engine=? AND crop_json=? "
                         "ORDER BY timestamp_ms, origin, scale", (episode_id, ep["sha256"], engine_identity, crop)):
        item = out.setdefault((r["timestamp_ms"], r["origin"]), {
            "t": r["timestamp_ms"], "frame_id": r["frame_id"], "origin": r["origin"], "image": r["image_path"],
            "crop": json.loads(r["crop_json"]), "texts": []})
        item["texts"].append(_reading_order(json.loads(r["lines_json"])))
    return [out[k] for k in sorted(out)]


__all__ = ["CAPTION_VERSION", "SCALES", "CaptionError", "OcrEngine", "WindowsOcr", "Region", "region_from",
           "read_retained", "read_targeted", "readings"]
