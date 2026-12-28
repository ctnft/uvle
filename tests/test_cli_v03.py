"""CLI tests for the V0.3 commands through ``uvle.cli.main`` (synthetic media, no Claude calls)."""

import json
import os
import time
from unittest import mock

from tests.support import TempProject, lesson_cues, make_lesson, needs_ffmpeg, write_srt
from tests.test_cli_v02 import run
from uvle.learning.validate import validate_visual


@needs_ffmpeg
class CliV03Tests(TempProject):
    def cli(self, *argv):
        return run("--project-root", str(self.root), *argv)

    def setUp(self):
        super().setUp()
        self.video = make_lesson(self.media, "EP.09 demo.mp4")
        self.assertEqual(self.cli("workspace", "create", "demo")[0], 0)
        self.assertEqual(self.cli("import", "-w", "demo", str(self.video))[0], 0)
        self.assertEqual(self.cli("preprocess", "-w", "demo", "-q")[0], 0)

    def test_transcript_workflow_commands(self):
        code, out, _ = self.cli("transcript", "status", "-w", "demo")
        self.assertEqual(code, 0)
        self.assertIn("revision 1 (RAW)", out)
        code, _, err = self.cli("transcript", "verify", "-w", "demo")
        self.assertEqual(code, 2)
        self.assertIn("explicit confirmation", err)
        time.sleep(0.01)
        cues = lesson_cues()
        cues[0] = (0.5, 2.5, "Ini grafik awal, diperbaiki.")
        write_srt(self.video.with_suffix(".srt"), cues)
        self.assertIn("changed_on_disk", self.cli("transcript", "status", "-w", "demo")[1])
        self.assertIn("new revisions: 1", self.cli("transcript", "refresh", "-w", "demo")[1])
        code, out, _ = self.cli("transcript", "compare", "-w", "demo", "--json")
        self.assertEqual(json.loads(out)["text_changed"], 1)
        self.assertEqual(self.cli("transcript", "verify", "-w", "demo", "--revision", "1", "--yes")[0], 2)  # REVISED
        code, out, _ = self.cli("transcript", "verify", "-w", "demo", "--yes", "--note", "listened")
        self.assertEqual((code, out.strip()), (0, "revision 2: HUMAN_VERIFIED"))
        code, out, _ = self.cli("transcript", "revisions", "-w", "demo", "--json")
        history = json.loads(out)["revisions"][1]["history"]
        self.assertEqual(history[-1]["actor"], "user")

    def test_learning_commands_without_ai(self):
        code, out, _ = self.cli("learn", "plan", "-w", "demo", "--json")
        self.assertEqual(code, 0)
        plan = json.loads(out)
        self.assertTrue(any(s["status"] == "blocked" for s in plan["stages"]))
        self.assertGreater(plan["estimate"]["calls_minimum"], 0)
        self.assertEqual(self.cli("learn", "coverage", "-w", "demo")[0], 0)
        self.assertIn("no knowledge records", self.cli("knowledge", "list", "-w", "demo")[1])
        self.assertEqual(self.cli("knowledge", "inspect", "-w", "demo", "KNW-nope")[0], 2)
        self.assertIn("no cases", self.cli("comprehension", "cases", "-w", "demo")[1])
        code, out, _ = self.cli("report", "episode", "-w", "demo")
        self.assertEqual(code, 0)
        self.assertTrue((self.root / "workspaces" / "demo" / "reports" / "EPISODE_9_LEARNING_REPORT.md").is_file())
        self.assertFalse((self.root / "docs").exists())                  # private reports never go to docs/

    def test_learn_run_requires_supervision_and_refuses_api_key(self):
        with mock.patch("sys.stdin.isatty", return_value=False):
            code, _, err = self.cli("learn", "run", "-w", "demo")
        self.assertEqual(code, 4)
        self.assertIn("--yes", err)
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-ant-should-not-print"}), \
                mock.patch("shutil.which", return_value="C:/bin/claude.exe"):
            code, out, err = self.cli("learn", "run", "-w", "demo", "--yes")
        self.assertEqual(code, 4)
        self.assertNotIn("sk-ant-should-not-print", out + err)
        self.assertEqual(self.cli("status", "-w", "demo", "--json")[0], 0)


class OutsideReadTests(TempProject):
    def test_reads_outside_the_task_directory_are_reported(self):
        supplied = {"FRM-a-t00001000": {"time_s": 1.0, "file": "frames/FRM-a-t00001000.png"}}
        out = {"frames_viewed": [], "observations": [], "transitions": []}
        v = validate_visual(out, supplied, ["outside:secrets.txt"], 20)
        self.assertTrue(any("outside the task directory" in w for w in v["warnings"]))
