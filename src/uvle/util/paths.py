"""Workspace path isolation and Windows-safe naming.

Every derived file UVLE writes goes through :func:`safe_join`, which refuses
anything that would land outside the workspace root (``..``, absolute parts,
drive letters, UNC prefixes, alternate data streams, reserved device names,
or links/junctions that resolve elsewhere). Derived file names are built from
evidence IDs (ASCII), never from source titles, so Unicode, emoji, and
brackets in source names cannot reach a derived path.
"""

from __future__ import annotations

import os
import re
import unicodedata
from pathlib import Path, PureWindowsPath

_WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
                     *(f"LPT{i}" for i in range(1, 10))}
_SAFE_COMPONENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,120}$")


class PathIsolationError(ValueError):
    """A path would escape, or is unsafe inside, the workspace."""


def check_component(part: str) -> str:
    """Validate one path component for a UVLE-generated file name."""
    if not isinstance(part, str) or not _SAFE_COMPONENT.fullmatch(part):
        raise PathIsolationError(f"unsafe path component: {part!r}")
    if part in (".", "..") or part.endswith(".") or ".." in part:
        raise PathIsolationError(f"unsafe path component: {part!r}")
    if part.split(".")[0].upper() in _WINDOWS_RESERVED:
        raise PathIsolationError(f"reserved Windows device name: {part!r}")
    return part


def is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


def safe_join(root: Path, *parts: str) -> Path:
    """Join validated components under ``root`` and verify the result stays inside it."""
    for part in parts:
        check_component(part)
    candidate = root.joinpath(*parts)
    if not is_within(candidate, root):
        raise PathIsolationError(f"path escapes workspace: {candidate}")
    return candidate


def safe_relative(root: Path, relative: str) -> Path:
    """Resolve a workspace-relative path string (e.g. from a manifest) safely."""
    if not isinstance(relative, str) or not relative or "\x00" in relative or ":" in relative:
        raise PathIsolationError(f"unsafe relative path: {relative!r}")
    win = PureWindowsPath(relative)
    if win.is_absolute() or win.drive or win.root or relative.startswith(("\\\\", "//")):
        raise PathIsolationError(f"absolute path not allowed: {relative!r}")
    parts = [p for p in re.split(r"[\\/]+", relative) if p]
    return safe_join(root, *parts)


def nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def match_key(name: str) -> str:
    """Normalisation used for literal (never glob) video/subtitle stem matching."""
    return nfc(name).casefold().strip()


def display_name(path: Path) -> str:
    """Human-readable name: NFC, control and bidi characters removed. Never used as a path."""
    from .text import sanitize_text
    return sanitize_text(nfc(path.stem)).replace("\n", " ").strip() or "untitled"


def long_path(path: Path) -> str:
    """Return a string usable by Windows APIs for paths beyond MAX_PATH."""
    text = str(path.resolve())
    if os.name == "nt" and len(text) >= 240 and not text.startswith("\\\\?\\"):
        return "\\\\?\\" + text
    return text
