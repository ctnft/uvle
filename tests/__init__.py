"""Test package. Run: python -m unittest discover -s tests -t .  (no third-party test runner needed)."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

# Real-CLI isolation (V0.3.1 final verification): the deterministic suite must never start the installed Claude
# Code CLI. Every subprocess goes through subprocess.Popen (util.proc and subprocess.run alike); an executable named
# ``claude`` is refused here unless the live checks were requested explicitly (tests.test_live_claude, no model
# calls). Fake runners never reach this point.
import os as _os
import subprocess as _subprocess

CLAUDE_BLOCKED: list[list[str]] = []


def _is_claude(args) -> bool:
    first = args if isinstance(args, (str, bytes)) else (args[0] if args else "")
    name = Path(_os.fsdecode(first).split()[0] if isinstance(first, (str, bytes)) else str(first)).name.lower()
    return name in {"claude", "claude.exe", "claude.cmd", "claude.bat", "claude.ps1"}


class _GuardedPopen(_subprocess.Popen):
    def __init__(self, args, *a, **k):
        if _is_claude(args) and _os.environ.get("UVLE_LIVE_CLAUDE") != "1":
            CLAUDE_BLOCKED.append([str(x) for x in (args if isinstance(args, (list, tuple)) else [args])])
            raise PermissionError("tests must not start the real Claude Code CLI (set UVLE_LIVE_CLAUDE=1 for "
                                  "tests.test_live_claude only)")
        super().__init__(args, *a, **k)


_subprocess.Popen = _GuardedPopen
