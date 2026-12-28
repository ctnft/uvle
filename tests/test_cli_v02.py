"""CLI tests for the V0.2 commands, end to end through ``uvle.cli.main`` on synthetic media."""

import contextlib
import io
import json
import os
from unittest import mock

from tests.support import TempProject, make_lesson, needs_ffmpeg
from uvle.cli import main


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(list(argv))
    return code, out.getvalue(), err.getvalue()


@needs_ffmpeg
class CliV02Tests(TempProject):
    def cli(self, *argv):
        return run("--project-root", str(self.root), *argv)

    def test_full_command_flow(self):
        video = make_lesson(self.media, "EP.07 Pola [demo] 🦈.mp4")
        self.assertEqual(self.cli("workspace", "create", "demo")[0], 0)
        self.assertEqual(self.cli("workspace", "create", "demo")[0], 2)                  # exists
        self.assertEqual(self.cli("workspace", "create", "Bad_Name")[0], 2)
        self.assertIn("demo", self.cli("workspace", "list")[1])
        code, out, _ = self.cli("import", "-w", "demo", str(self.media), "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["counts"], {"imported": 1})
        self.assertIn("🦈", self.cli("episodes", "list", "-w", "demo")[1])
        code, out, _ = self.cli("preprocess", "-w", "demo", "-e", "7", "-q")
        self.assertEqual(code, 0, out)
        self.assertIn("complete", out)
        code, out, _ = self.cli("preprocess", "-w", "demo", "--batch", "-q")
        self.assertIn("align=reused", out)
        self.assertEqual(self.cli("resume", "-w", "demo")[0], 0)
        status = json.loads(self.cli("status", "-w", "demo", "--json")[1])
        self.assertEqual(status["ai_calls_total"], 0)
        frames = json.loads(self.cli("evidence", "list", "-w", "demo", "--json")[1])
        self.assertTrue(frames)
        for kind in ("cues", "segments", "changes", "scenes"):
            self.assertEqual(self.cli("evidence", "list", "-w", "demo", "--kind", kind)[0], 0)
        coverage = json.loads(self.cli("evidence", "coverage", "-w", "demo", "--json")[1])
        self.assertIn("adaptive", coverage["strategies"])
        code, out, _ = self.cli("evidence", "extract", "-w", "demo", "--segment", "1", "--json")
        self.assertEqual(code, 0)
        self.assertGreater(json.loads(out)["frames"], 0)
        code, out, _ = self.cli("inspect", "-w", "demo", "--roi", "0.7", "0.6", "0.8", "0.75", "--at", "4.5")
        self.assertEqual(code, 0, out)
        code, out, _ = self.cli("inspect", "-w", "demo", "--original", "FRM-../../etc")
        self.assertEqual(code, 2)
        self.assertIn("rejected", out)
        self.assertEqual(self.cli("cache", "inspect", "-w", "demo")[0], 0)
        code, out, _ = self.cli("cache", "clean", "-w", "demo", "previews")
        self.assertIn("dry run", out)
        self.assertTrue(video.is_file())

    def test_errors_are_reported_not_raised(self):
        self.assertEqual(self.cli("status", "-w", "missing")[0], 2)
        self.assertEqual(self.cli("status", "-w", "../escape")[0], 2)
        self.cli("workspace", "create", "demo")
        self.assertEqual(self.cli("preprocess", "-w", "demo", "-e", "99")[0], 2)

    def test_pilot_requires_supervision_and_refuses_api_key(self):
        make_lesson(self.media, "lesson.mp4")
        self.cli("workspace", "create", "demo")
        self.cli("import", "-w", "demo", str(self.media))
        self.cli("preprocess", "-w", "demo", "-q")
        with mock.patch("sys.stdin.isatty", return_value=False):
            code, _, err = self.cli("pilot", "-w", "demo")
        self.assertEqual(code, 4)
        self.assertIn("--yes", err)
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-ant-test-not-real"}):
            code, _, err = self.cli("pilot", "-w", "demo", "--yes")
        self.assertEqual(code, 4)
        self.assertIn("ANTHROPIC_API_KEY", err)
        self.assertNotIn("sk-ant-test-not-real", err)
        status = json.loads(self.cli("status", "-w", "demo", "--json")[1])
        self.assertEqual(status["ai_calls_total"], 0)                  # nothing was sent


if __name__ == "__main__":
    import unittest
    unittest.main()
