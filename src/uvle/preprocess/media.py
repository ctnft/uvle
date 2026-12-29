"""FFmpeg/FFprobe wrappers. Originals are only ever opened as inputs."""

from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Callable, Iterator

from ..util.proc import ProcessError, ProcStats, run, stream


class MediaError(RuntimeError):
    pass


@dataclass(frozen=True)
class MediaInfo:
    duration_seconds: float
    width: int
    height: int
    fps: float
    video_codec: str
    audio_codec: str | None
    has_audio: bool
    subtitle_streams: list[dict]
    raw: dict


@dataclass
class Tools:
    ffmpeg: str = "ffmpeg"
    ffprobe: str = "ffprobe"
    timeout: float = 3600
    hwaccel: str = "none"

    def _hw(self) -> list[str]:
        return [] if self.hwaccel == "none" else ["-hwaccel", self.hwaccel]


def probe(tools: Tools, path: Path) -> MediaInfo:
    result = run([tools.ffprobe, "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)],
                 timeout=min(tools.timeout, 120))
    if result.returncode != 0:
        raise MediaError(f"ffprobe failed: {result.stderr.strip()[-500:]}")
    data = json.loads(result.stdout.decode("utf-8", errors="replace"))
    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"
                  and not s.get("disposition", {}).get("attached_pic")), None)
    if video is None:
        raise MediaError("no video stream")
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    subs = [{"index": s.get("index"), "codec": s.get("codec_name"),
             "language": (s.get("tags") or {}).get("language")}
            for s in streams if s.get("codec_type") == "subtitle"]
    try:
        duration = float(data.get("format", {}).get("duration") or video.get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0.0
    try:
        fps = float(Fraction(video.get("avg_frame_rate") or video.get("r_frame_rate") or "0/1"))
    except (ValueError, ZeroDivisionError):
        fps = 0.0
    width, height = int(video.get("width") or 0), int(video.get("height") or 0)
    rotation = _rotation(video)
    if rotation in (90, 270):
        width, height = height, width
    if duration <= 0 or width <= 0 or height <= 0:
        raise MediaError("could not determine duration or dimensions")
    return MediaInfo(duration, width, height, fps, str(video.get("codec_name")),
                     None if audio is None else str(audio.get("codec_name")), audio is not None, subs, data)


def _rotation(stream: dict) -> int:
    for side in stream.get("side_data_list", []) or []:
        if "rotation" in side:
            try:
                return abs(int(side["rotation"])) % 360
            except (TypeError, ValueError):
                return 0
    try:
        return abs(int((stream.get("tags") or {}).get("rotate", 0))) % 360
    except (TypeError, ValueError):
        return 0


def extract_embedded_subtitle(tools: Tools, path: Path, stream_index: int, target: Path) -> None:
    result = run([tools.ffmpeg, "-v", "error", "-nostdin", "-y", "-i", str(path), "-map", f"0:{stream_index}",
                  "-f", "srt", str(target)], timeout=min(tools.timeout, 600))
    if result.returncode != 0:
        raise MediaError(f"embedded subtitle extraction failed: {result.stderr.strip()[-500:]}")


def grid_shape(width: int, height: int, columns: int) -> tuple[int, int]:
    rows = max(1, round(columns * height / width))
    return columns, rows


def analysis_fps(duration: float, requested: float, max_frames: int) -> float:
    return min(requested, max(0.05, max_frames / max(duration, 0.1)))


def analysis_stream(tools: Tools, path: Path, fps: float, columns: int, rows: int,
                    on_stats: Callable[[ProcStats], None] | None = None) -> Iterator[bytes]:
    """Stream area-averaged RGB grids (columns x rows x 3 bytes per frame) at ``fps``.

    Area averaging makes each byte triple the mean colour of one region cell, so a small
    local change shifts its own cell instead of being diluted across the frame. Only one
    grid frame is in memory at a time.
    """
    args = [tools.ffmpeg, "-v", "error", "-nostdin", *tools._hw(), "-i", str(path), "-map", "0:v:0", "-an", "-sn",
            "-vf", f"fps={fps:.6f},scale={columns}:{rows}:flags=area,format=rgb24", "-f", "rawvideo", "-"]
    try:
        yield from stream(args, chunk_size=columns * rows * 3, timeout=tools.timeout, on_stats=on_stats)
    except ProcessError as exc:
        raise MediaError(f"analysis stream failed: {exc}") from exc


def extract_frame(tools: Tools, path: Path, seconds: float, original: Path, preview: Path | None,
                  preview_max: int, *, crop: tuple[int, int, int, int] | None = None, upscale: int = 1) -> ProcStats:
    """Write the frame at ``seconds`` at original resolution (or an ROI crop), plus an optional preview.

    Each image is written to a new temporary file in its directory and then moved over the target, so an
    existing evidence file is replaced by a new file, never rewritten in place: a hard link to the previous file
    (a task package, V0.3.1) keeps the bytes it was made from. A failed extraction leaves the targets untouched."""
    tmp_original = _temp_beside(original)
    tmp_preview = _temp_beside(preview) if preview is not None else None
    try:
        stats = _extract(tools, path, seconds, tmp_original, tmp_preview, preview_max, crop=crop, upscale=upscale)
        if tmp_preview is not None:
            os.replace(tmp_preview, preview)
        os.replace(tmp_original, original)
        return stats
    finally:
        for tmp in (tmp_original, tmp_preview):
            if tmp is not None:
                tmp.unlink(missing_ok=True)


def _temp_beside(target: Path) -> Path:
    # Same directory (same volume, so os.replace is atomic) and same suffix (FFmpeg picks the format from it).
    return target.with_name(f".{target.stem}.tmp-{os.getpid()}{target.suffix}")


def _extract(tools: Tools, path: Path, seconds: float, original: Path, preview: Path | None,
             preview_max: int, *, crop: tuple[int, int, int, int] | None = None, upscale: int = 1) -> ProcStats:
    chain = []
    if crop:
        x, y, w, h = crop
        chain.append(f"crop={w}:{h}:{x}:{y}")
        if upscale > 1:
            chain.append(f"scale=iw*{upscale}:ih*{upscale}:flags=lanczos")
    base = ",".join(chain) if chain else "null"
    preview_scale = (f"scale='if(gt(iw,ih),min({preview_max},iw),-2)':'if(gt(iw,ih),-2,min({preview_max},ih))'"
                     ":flags=area")
    args = [tools.ffmpeg, "-v", "error", "-nostdin", "-y", "-ss", f"{seconds:.3f}", "-i", str(path), "-an", "-sn"]
    if preview is not None:
        args += ["-filter_complex", f"[0:v:0]{base},split=2[full][small];[small]{preview_scale}[prev]",
                 "-map", "[full]", "-frames:v", "1", *_image_opts(original), str(original),
                 "-map", "[prev]", "-frames:v", "1", "-q:v", "4", str(preview)]
    else:
        args += ["-map", "0:v:0", "-vf", base, "-frames:v", "1", *_image_opts(original), str(original)]
    result = run(args, timeout=min(tools.timeout, 300))
    if result.returncode != 0 or not original.is_file():
        raise MediaError(f"frame extraction at {seconds:.3f}s failed: {result.stderr.strip()[-300:]}")
    return result.stats


def _image_opts(target: Path) -> list[str]:
    return ["-compression_level", "6"] if target.suffix.lower() == ".png" else ["-q:v", "2"]


def image_size(path: Path) -> tuple[int, int]:
    """Read width/height from PNG or JPEG headers without third-party libraries."""
    data = path.read_bytes()[:65536]
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    if data[:2] == b"\xff\xd8":
        i = 2
        while i < len(data) - 9:
            if data[i] != 0xFF:
                i += 1
                continue
            marker = data[i + 1]
            if marker in (0xC0, 0xC1, 0xC2, 0xC3):
                return int.from_bytes(data[i + 7:i + 9], "big"), int.from_bytes(data[i + 5:i + 7], "big")
            i += 2 + int.from_bytes(data[i + 2:i + 4], "big")
    raise MediaError(f"unsupported image format: {path.name}")


def even_floor(value: float) -> int:
    return max(2, int(math.floor(value / 2) * 2))
