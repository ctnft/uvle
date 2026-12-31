"""What must not leave this computer through the source repository (ADR-041). Deterministic and read-only.

``python -m uvle.util.distribution``            every file in the Git index (what a commit or ``git archive`` can publish)
``python -m uvle.util.distribution --staged``   only files whose staged version differs from the last commit

The *staged* bytes are read, not the working copy. It finds known kinds of private files, credential patterns, home
directory paths and subtitle-like text. It cannot recognise every private sentence: reading what is published
stays necessary. Nothing is removed or rewritten, and matched text is never printed.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path, PurePosixPath
from typing import Iterable

from .proc import run

RULES: tuple[tuple[str, re.Pattern], ...] = tuple((name, re.compile(p, re.I)) for name, p in (
    ("local configuration", r"(^|/)uvle\.toml$|(^|/)\.env(\..+)?$|(^|/)\.claude/settings\.local\.json$"),
    ("credentials", r"\.(key|pem|pfx|p12|kdbx)$|(^|/)(\.?credentials|secrets?)(\.\w+)?$|(^|/)id_(rsa|ed25519|ecdsa)$|"
                    r"(^|/)\.(netrc|npmrc|pypirc)$"),
    ("workspace or database", r"^workspaces/|\.(sqlite3?|db)(-(wal|shm|journal))?$"),
    ("media", r"\.(mp4|mkv|mov|webm|avi|m4v|wav|mp3|m4a|flac|ogg|jpe?g|png|webp|bmp|gif|rgb)$"),
    ("transcript", r"\.(srt|vtt|ass|ssa|sbv)$"),
    ("private prompt", r"^prompts?( .*|[-_].*)?(\.(txt|md))?$"),
    ("model file", r"^models/|\.(pt|pth|onnx|gguf|ggml|safetensors|ckpt|tflite)$"),
    ("virtual environment", r"(^|/)(\.?venv|site-packages|node_modules|__pycache__)/"),
    ("archive", r"\.(zip|7z|rar|tar|tgz|gz|bz2|xz)$"),
    ("vendored source", r"^vendor/(?!VENDOR_LOCK\.json$|README\.md$)"),
))
CONTENT: tuple[tuple[str, re.Pattern], ...] = (
    ("credential", re.compile(r"sk-ant-[A-Za-z0-9_-]{8,}|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_\w{30,}|"
                              r"AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("home directory path", re.compile(r"(?i)[A-Z]:[\\/]{1,2}Users[\\/]{1,2}(?!me\b|you\b|name\b|public\b|<)[\w.-]+|"
                                       r"/(?:home|Users)/(?!me\b|you\b|name\b|<)[a-z][\w.-]+/")),
    ("subtitle content", re.compile(r"(?m)^\d{1,2}:\d\d:\d\d[,.]\d{3} --> \d{1,2}:\d\d:\d\d[,.]\d{3}[ \t]*\r?\n(?!\s*$).+")),
)
# Legitimate synthetic material. A private-looking *file* must be named here exactly; tests are generated (media with
# FFmpeg, subtitles in temporary folders), so there is none. Test code may hold made-up credentials and cue text.
SYNTHETIC_FILES: frozenset[str] = frozenset()
SYNTHETIC_CONTENT = {"credential": ("tests/",), "subtitle content": ("tests/",)}


def check_path(path: str) -> list[str]:
    if path in SYNTHETIC_FILES:
        return []
    return [name for name, rule in RULES if rule.search(PurePosixPath(path).as_posix())]


def check_content(path: str, data: bytes) -> list[str]:
    text = data.decode("utf-8", errors="replace")
    found = [name for name, rule in CONTENT
             if not path.startswith(SYNTHETIC_CONTENT.get(name, ("\0",))) and rule.search(text)]
    return found + (["binary file"] if b"\0" in data[:8192] else [])


def _git(root: Path, *args: str, input_bytes: bytes | None = None) -> bytes:
    done = run(["git", "-C", str(root), *args], timeout=60, input_bytes=input_bytes)
    if done.returncode != 0:
        raise RuntimeError(f"git {args[0]} failed")
    return done.stdout


def _index(root: Path, staged_only: bool) -> Iterable[tuple[str, bytes]]:
    """(path, staged bytes) from the index."""
    wanted = None
    if staged_only:
        wanted = {p for p in _git(root, "diff", "--cached", "--name-only", "--diff-filter=d", "-z").split(b"\0") if p}
    entries = []
    for line in _git(root, "ls-files", "--stage", "-z").split(b"\0"):
        if line:
            info, path = line.split(b"\t", 1)
            if wanted is None or path in wanted:
                entries.append((path.decode("utf-8", "replace"), info.split()[1]))
    raw = _git(root, "cat-file", "--batch", input_bytes=b"".join(o + b"\n" for _, o in entries)) if entries else b""
    pos = 0
    for path, _ in entries:
        end = raw.index(b"\n", pos)
        header = raw[pos:end].split()
        size = int(header[2]) if len(header) == 3 else 0
        yield path, raw[end + 1:end + 1 + size]
        pos = end + 1 + size + (1 if len(header) == 3 else 0)


def check_repository(root: Path, *, staged_only: bool = False) -> list[dict[str, str]]:
    return [{"path": path, "reason": reason} for path, data in _index(root, staged_only)
            for reason in check_path(path) + check_content(path, data)]


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if [a for a in args if a != "--staged"]:
        print("usage: python -m uvle.util.distribution [--staged]", file=sys.stderr)
        return 2
    try:
        root = Path(_git(Path.cwd(), "rev-parse", "--show-toplevel").decode("utf-8").strip())
        found = check_repository(root, staged_only="--staged" in args)
    except Exception as exc:  # noqa: BLE001 - not being able to check is not a pass
        print(f"error: the repository cannot be checked: {exc}", file=sys.stderr)
        return 2
    for f in found:
        print(f"{f['path']}: {f['reason']}")
    print(f"{len(found)} private or unexpected item(s)" if found else
          "no known private kinds found; still read what you publish")
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())
