"""V0.3.2 CLI: collection, session and review commands through ``uvle.cli.main`` (synthetic media, no Claude)."""
from __future__ import annotations

import json

import tests
from tests.support import TempProject, config, make_lesson, needs_ffmpeg
from tests.test_cli_v02 import run
from uvle.util import synth_collection as sc
from uvle.workspace import Workspace


@needs_ffmpeg
class CliV032Tests(TempProject):
    def cli(self, *argv):
        return run("--project-root", str(self.root), *argv)

    def setUp(self):
        super().setUp()
        video = make_lesson(self.media, "EP.01 demo.mp4")
        self.assertEqual(self.cli("workspace", "create", "demo")[0], 0)
        self.assertEqual(self.cli("import", "-w", "demo", str(video))[0], 0)
        self.assertEqual(self.cli("preprocess", "-w", "demo", "-q")[0], 0)
        self.assertEqual(self.cli("transcript", "verify", "-w", "demo", "--yes")[0], 0)   # synthetic fixture
        ws = Workspace.open("demo", config(), self.root)
        try:
            tpl = ws.store.one("SELECT id FROM episodes")[0]
            self.eps = [tpl] + [sc.clone_episode(ws, tpl, i, verified=True) for i in (1, 2)]
        finally:
            ws.close()

    def db_counts(self):
        ws = Workspace.open("demo", config(), self.root, view=True)
        try:
            return {t: ws.store.one(f"SELECT COUNT(*) FROM {t}")[0]
                    for t in ("learning_sessions", "session_events", "review_items", "ai_calls")}
        finally:
            ws.close()

    def test_collection_session_review_flow_without_model_calls(self):
        self.assertEqual(self.cli("collection", "create", "-w", "demo", "course")[0], 0)
        code, out, err = self.cli("collection", "add", "-w", "demo", "course", *self.eps)
        self.assertEqual(code, 0, err)
        self.assertEqual(out.count("added "), 3)
        code, out, _ = self.cli("collection", "add", "-w", "demo", "course", self.eps[0])
        self.assertEqual(code, 4)                                   # duplicate source refused
        code, out, _ = self.cli("collection", "plan", "-w", "demo", "course", "--json")
        self.assertEqual(code, 0)
        plan = json.loads(out)
        self.assertEqual(plan["counts"]["registered"], 3)
        self.assertEqual(plan["counts"]["transcript_verified"], 3)
        self.assertEqual(plan["incremental"]["summaries_recomputed"], 3)
        code, out, _ = self.cli("collection", "plan", "-w", "demo", "course", "--json")
        self.assertEqual(json.loads(out)["incremental"]["summaries_reused"], 3)

        code, out, err = self.cli("session", "create", "-w", "demo", "course", "--calls", "20")
        self.assertEqual(code, 0, err)
        sid = out.split()[1]
        code, _, err = self.cli("session", "run", "-w", "demo", sid, "--yes")
        self.assertEqual(code, 4)                                   # PLANNED: not authorised
        self.assertIn("PLANNED", err)
        self.assertEqual(self.cli("session", "approve", "-w", "demo", sid)[0], 4)      # no --yes
        self.assertEqual(self.cli("session", "approve", "-w", "demo", sid, "--yes")[0], 0)
        before = self.db_counts()
        blocked_before = len(tests.CLAUDE_BLOCKED)          # process-wide list; other tests append to it
        code, out, _ = self.cli("session", "run", "-w", "demo", sid, "--dry-run", "--json")
        self.assertEqual(code, 0)
        rep = json.loads(out)
        self.assertTrue(rep["dry_run"])
        self.assertEqual(len(rep["episodes"]), 3)
        self.assertEqual(self.db_counts(), before)                  # dry run changed nothing
        code, _, err = self.cli("session", "run", "-w", "demo", sid)
        self.assertEqual(code, 4)                                   # no --yes
        self.assertIn("--yes", err)
        code, out, _ = self.cli("session", "status", "-w", "demo", sid)
        self.assertEqual(code, 0)
        self.assertIn("APPROVED", out)
        self.assertIn("not visible to UVLE", out)
        self.assertEqual(self.db_counts(), before)
        self.assertEqual(self.db_counts()["ai_calls"], 0)
        self.assertEqual(len(tests.CLAUDE_BLOCKED), blocked_before)

        code, out, _ = self.cli("collection", "refresh", "-w", "demo", "course")
        self.assertEqual(code, 0)
        code, out, _ = self.cli("review", "list", "-w", "demo", "--json")
        self.assertEqual(code, 0)
        self.assertIsInstance(json.loads(out), list)
        code, out, _ = self.cli("collection", "coverage", "-w", "demo", "course")
        self.assertEqual(code, 0)
        self.assertIn("not semantic understanding", out)
        code, _, err = self.cli("collection", "accept", "-w", "demo", "course", "1", "--yes")
        self.assertEqual(code, 4)                                   # not learned: refused
        self.assertIn("not technically learned", err)
        self.assertEqual(self.cli("session", "cancel", "-w", "demo", sid, "--yes")[0], 0)
        self.assertEqual(self.cli("session", "run", "-w", "demo", sid, "--yes")[0], 4)

    def test_depth_unavailable_levels_are_reported(self):
        self.cli("collection", "create", "-w", "demo", "course")
        self.cli("collection", "add", "-w", "demo", "course", *self.eps)
        code, out, _ = self.cli("collection", "depth", "-w", "demo", "course", "3")
        self.assertEqual(code, 0)
        self.assertIn("NOT AVAILABLE", out)
        code, out, _ = self.cli("collection", "plan", "-w", "demo", "course", "--json")
        self.assertTrue(all(e["depth"]["unavailable"] for e in json.loads(out)["entries"]))
        code, _, err = self.cli("session", "create", "-w", "demo", "course", "--calls", "5")
        self.assertEqual(code, 4)
        self.assertIn("not available", err)
