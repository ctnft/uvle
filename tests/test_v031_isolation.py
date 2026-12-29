"""V0.3.1 final verification: the deterministic suite cannot start the real Claude Code CLI."""
from __future__ import annotations

import os
import unittest
from unittest import mock

import tests
from uvle.ai.runner import ClaudeCodeRunner
from uvle.util.proc import ProcessError, run


class RealCliIsolationTests(unittest.TestCase):
    def test_util_proc_cannot_start_claude(self):
        with mock.patch.dict(os.environ, {"UVLE_LIVE_CLAUDE": ""}):
            for exe in ("claude", "C:/tools/claude.exe", "/usr/local/bin/claude", "claude.cmd"):
                with self.assertRaises(ProcessError) as ctx:
                    run([exe, "--version"], timeout=5)
                self.assertIsInstance(ctx.exception.__cause__, PermissionError)

    def test_a_runner_without_a_fake_is_refused_before_any_process_starts(self):
        before = len(tests.CLAUDE_BLOCKED)
        with mock.patch.dict(os.environ, {"UVLE_LIVE_CLAUDE": ""}):
            r = ClaudeCodeRunner(None, "claude", 5, "", 1, env={"PATH": ""})
            r.executable = "claude"
            with self.assertRaises(Exception):
                r.preflight()
        self.assertEqual(len(tests.CLAUDE_BLOCKED), before + 1)
        self.assertEqual(tests.CLAUDE_BLOCKED[-1][1:3], ["auth", "status"])

    def test_other_tools_still_run(self):
        self.assertFalse(tests._is_claude(["ffmpeg", "-version"]))
        self.assertFalse(tests._is_claude(["python", "claude.py"]))


if __name__ == "__main__":
    unittest.main()
