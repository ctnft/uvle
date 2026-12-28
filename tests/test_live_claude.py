"""Live checks against the installed Claude Code CLI. Skipped unless UVLE_LIVE_CLAUDE=1.

Kept separate from the deterministic suite. These checks make NO model calls (``claude auth status`` only), so
they consume no subscription usage. Model calls happen only through the supervised commands
``uvle pilot --yes`` and ``uvle selftest ai4 --yes``.
"""

import os
import tempfile
import unittest
from pathlib import Path

import tests  # noqa: F401
from uvle.ai.runner import ClaudeCodeRunner
from uvle.orchestration.store import ProjectStore

LIVE = os.environ.get("UVLE_LIVE_CLAUDE") == "1"


@unittest.skipUnless(LIVE, "set UVLE_LIVE_CLAUDE=1 to run live Claude Code checks (no model calls)")
class LiveClaudeTests(unittest.TestCase):
    def test_preflight_subscription_login_native_executable(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            store = ProjectStore.create(Path(tmp) / "p.sqlite3", "live", "0")
            try:
                runner = ClaudeCodeRunner(store)
                info = runner.preflight()
                self.assertEqual(info["authMethod"], "claude.ai")
                self.assertTrue(runner.executable.lower().endswith(".exe") or os.name != "nt")
                self.assertEqual(store.one("SELECT COUNT(*) FROM ai_calls")[0], 0)
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
