"""SRT and WebVTT parsing with full accounting.

Guarantees:
* The original file is only read. Raw block text is preserved on every cue.
* Every block becomes either a cue or an issue carrying its raw text, so nothing is silently discarded.
* Timestamps normalise to integer milliseconds. WebVTT ``MM:SS.mmm``, SRT ``HH:MM:SS,mmm``,
  1-2 digit hours, '.' or ',' separators and 1-3 fractional digits are all accepted.
* Overlaps, empty text, zero/negative durations and out-of-order cues are flagged, not dropped.
"""

from __future__ import annotations

import codecs
import re
from dataclasses import dataclass, field
from pathlib import Path

from ..util.text import sanitize_text

_TS = r"(?:(\d{1,3}):)?([0-5]?\d):([0-5]\d)(?:[.,](\d{1,3}))?"
_TIMING = re.compile(rf"^\s*{_TS}\s*-->\s*{_TS}(?P<settings>.*)$")
_LOOSE_TIMING = re.compile(r"-->")
_TAG = re.compile(r"</?(?:[a-zA-Z][^<>]*|\d{1,3}:\d{2}[^<>]*)>")
_INDEX = re.compile(r"^\s*\d+\s*$")


@dataclass
class Cue:
    seq: int                      # order in file, 1-based (stable for a given file)
    start_ms: int
    end_ms: int
    text: str                     # sanitised, tags removed (for analysis)
    raw_text: str                 # exact block text lines (sanitised of control chars only)
    line_number: int
    original_index: str | None = None
    settings: str = ""
    flags: list[str] = field(default_factory=list)


@dataclass
class Issue:
    line_number: int
    severity: str                 # info | warning | error
    code: str
    message: str
    raw: str


@dataclass
class ParseResult:
    format: str                   # srt | vtt
    encoding: str
    cues: list[Cue]
    issues: list[Issue]
    blocks_seen: int

    @property
    def accounted(self) -> bool:
        """Every timed block produced a cue or an error issue."""
        errors = sum(1 for i in self.issues if i.code in ("MALFORMED_TIMING", "UNTIMED_BLOCK"))
        return len(self.cues) + errors == self.blocks_seen


def decode(data: bytes) -> tuple[str, str, list[Issue]]:
    issues: list[Issue] = []
    if data.startswith(codecs.BOM_UTF8):
        return data[3:].decode("utf-8", errors="replace"), "utf-8-sig", issues
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16", errors="replace"), "utf-16", issues
    try:
        return data.decode("utf-8"), "utf-8", issues
    except UnicodeDecodeError as exc:
        issues.append(Issue(0, "warning", "ENCODING_FALLBACK",
                            f"not valid UTF-8 (byte {exc.start}); decoded as cp1252 - verify text", ""))
        return data.decode("cp1252", errors="replace"), "cp1252", issues


def _ms(h: str | None, m: str, s: str, frac: str | None) -> int:
    millis = int((frac or "0").ljust(3, "0")[:3])
    return ((int(h or 0) * 60 + int(m)) * 60 + int(s)) * 1000 + millis


def parse_timing(line: str) -> tuple[int, int, str] | None:
    match = _TIMING.match(line)
    if not match:
        return None
    g = match.groups()
    return _ms(g[0], g[1], g[2], g[3]), _ms(g[4], g[5], g[6], g[7]), match.group("settings").strip()


def clean_text(raw: str) -> str:
    text = _TAG.sub("", raw)
    text = text.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">").replace("&nbsp;", " ")
    return " ".join(" ".join(line.split()) for line in text.split("\n") if line.strip()).strip()


def parse_text(text: str, fmt: str | None = None, encoding: str = "utf-8") -> ParseResult:
    text = sanitize_text(text)
    lines = text.split("\n")
    issues: list[Issue] = []
    if fmt is None:
        fmt = "vtt" if lines and lines[0].lstrip("﻿").startswith("WEBVTT") else "srt"
    blocks: list[tuple[int, list[str]]] = []
    current: list[str] = []
    start_line = 1
    for number, line in enumerate(lines, 1):
        if line.strip() == "":
            if current:
                blocks.append((start_line, current))
                current = []
            continue
        if not current:
            start_line = number
        current.append(line)
    if current:
        blocks.append((start_line, current))

    cues: list[Cue] = []
    timed_blocks = 0
    for index, (line_no, block) in enumerate(blocks):
        head = block[0].lstrip("﻿")
        if fmt == "vtt":
            if index == 0 and head.startswith("WEBVTT"):
                continue
            if head.startswith(("NOTE", "STYLE", "REGION")) and not any("-->" in b for b in block):
                issues.append(Issue(line_no, "info", "VTT_METADATA_BLOCK", f"{head.split()[0]} block skipped",
                                    "\n".join(block)))
                continue
        timing_pos = next((i for i, b in enumerate(block) if "-->" in b), None)
        if timing_pos is None:
            timed_blocks += 1
            issues.append(Issue(line_no, "error", "UNTIMED_BLOCK", "block has no timing line; text preserved here",
                                "\n".join(block)))
            continue
        timed_blocks += 1
        identifier = " ".join(block[:timing_pos]).strip() or None
        if fmt == "srt" and identifier and not _INDEX.match(identifier):
            issues.append(Issue(line_no, "warning", "NON_NUMERIC_INDEX", f"unexpected SRT index {identifier!r}",
                                identifier))
        parsed = parse_timing(block[timing_pos])
        raw_lines = block[timing_pos + 1:]
        raw_text = "\n".join(raw_lines)
        if parsed is None:
            issues.append(Issue(line_no + timing_pos, "error", "MALFORMED_TIMING",
                                f"unparseable timing line {block[timing_pos]!r}; text preserved here",
                                "\n".join(block)))
            continue
        start, end, settings = parsed
        cue = Cue(len(cues) + 1, start, end, clean_text(raw_text), raw_text, line_no, identifier, settings)
        if not cue.text:
            cue.flags.append("empty_text")
        if end < start:
            cue.flags.append("negative_duration")
            issues.append(Issue(line_no, "warning", "NEGATIVE_DURATION", f"end before start in cue {cue.seq}; "
                                "end clamped to start", block[timing_pos]))
            cue.end_ms = start
        elif end == start:
            cue.flags.append("zero_duration")
        cues.append(cue)

    previous_end = -1
    previous_start = -1
    for cue in cues:
        if cue.start_ms < previous_start:
            cue.flags.append("out_of_order")
        if cue.start_ms < previous_end:
            cue.flags.append("overlaps_previous")
        previous_end = max(previous_end, cue.end_ms)
        previous_start = cue.start_ms
    overlaps = sum("overlaps_previous" in c.flags for c in cues)
    if overlaps:
        issues.append(Issue(0, "info", "OVERLAPPING_CUES", f"{overlaps} cue(s) overlap the previous cue; kept", ""))
    return ParseResult(fmt, encoding, cues, issues, timed_blocks)


def parse_file(path: Path) -> ParseResult:
    data = path.read_bytes()
    text, encoding, issues = decode(data)
    fmt = "vtt" if path.suffix.lower() == ".vtt" else ("srt" if path.suffix.lower() == ".srt" else None)
    result = parse_text(text, fmt, encoding)
    if "�" in text:
        issues.append(Issue(0, "warning", "REPLACEMENT_CHARACTERS", "undecodable bytes replaced with U+FFFD", ""))
    result.issues[:0] = issues
    return result


def coverage_ratio(cues: list[Cue], duration_seconds: float) -> float:
    if duration_seconds <= 0 or not cues:
        return 0.0
    intervals = sorted((c.start_ms, c.end_ms) for c in cues if c.end_ms > c.start_ms)
    covered, cursor = 0, -1
    for start, end in intervals:
        start = max(start, cursor)
        if end > start:
            covered += end - start
            cursor = end
    return min(1.0, covered / (duration_seconds * 1000))


def format_ts(ms: int) -> str:
    h, rem = divmod(int(ms), 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, millis = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}.{millis:03d}"
