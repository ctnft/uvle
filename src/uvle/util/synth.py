"""Synthetic test media generated with FFmpeg ``lavfi`` (never private videos).

Used by the test suite and by ``uvle selftest ai4``. Text is passed through ``textfile`` (relative to the output
directory, which is the FFmpeg working directory) so no user text is ever parsed as filter syntax.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .proc import run

FONT_CANDIDATES = ("C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/segoeui.ttf",
                   "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/System/Library/Fonts/Supplemental/Arial.ttf")


@dataclass(frozen=True)
class Box:
    x: int
    y: int
    w: int
    h: int
    color: str                 # FFmpeg colour, e.g. "0xC83C3C"
    start: float = 0.0
    end: float = 1e9


@dataclass(frozen=True)
class Text:
    text: str
    x: int
    y: int
    size: int = 24
    color: str = "white"
    start: float = 0.0
    end: float = 1e9


@dataclass
class VideoSpec:
    duration: float
    width: int = 320
    height: int = 240
    fps: int = 10
    background: str = "0x101010"
    boxes: list[Box] = field(default_factory=list)
    texts: list[Text] = field(default_factory=list)
    audio: bool = False


def font_path() -> str | None:
    return next((f for f in FONT_CANDIDATES if Path(f).is_file()), None)


def _escape_path(path: str) -> str:
    return path.replace("\\", "/").replace(":", "\\:")


def make_video(ffmpeg: str, out: Path, spec: VideoSpec, timeout: float = 180) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    chain = [f"color=c={spec.background}:s={spec.width}x{spec.height}:r={spec.fps}:d={spec.duration}"]
    for b in spec.boxes:
        chain.append(f"drawbox=x={b.x}:y={b.y}:w={b.w}:h={b.h}:color={b.color}:t=fill"
                     f":enable='between(t,{b.start},{b.end})'")
    if spec.texts:
        font = font_path()
        if font is None:
            raise RuntimeError("no TrueType font found for drawtext")
        for n, t in enumerate(spec.texts):
            name = f"{out.stem[:40].strip() or 'v'}.text{n}.txt".replace(" ", "_")
            (out.parent / name).write_text(t.text, encoding="utf-8")
            chain.append(f"drawtext=fontfile='{_escape_path(font)}':textfile='{name}':x={t.x}:y={t.y}"
                         f":fontsize={t.size}:fontcolor={t.color}:enable='between(t,{t.start},{t.end})'")
    args = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", ",".join(chain)]
    if spec.audio:
        args += ["-f", "lavfi", "-i", f"anullsrc=r=44100:cl=mono", "-t", str(spec.duration), "-c:a", "aac",
                 "-shortest"]
    args += ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "12", "-pix_fmt", "yuv420p", "-g", str(spec.fps),
             "-t", str(spec.duration), out.name]
    result = run(args, timeout=timeout, cwd=str(out.parent))
    if result.returncode != 0 or not out.is_file():
        raise RuntimeError(f"ffmpeg failed: {result.stderr[-500:]}")
    return out


def srt_time(seconds: float) -> str:
    ms = round(seconds * 1000)
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def write_srt(path: Path, cues: list[tuple[float, float, str]], *, bom: bool = False, crlf: bool = False) -> Path:
    nl = "\r\n" if crlf else "\n"
    body = nl.join(f"{i}{nl}{srt_time(a)} --> {srt_time(b)}{nl}{text}{nl}" for i, (a, b, text) in
                   enumerate(cues, 1))
    path.write_bytes((b"\xef\xbb\xbf" if bom else b"") + body.encode("utf-8"))
    return path
