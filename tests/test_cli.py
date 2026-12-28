import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

import tests  # noqa: F401
from uvle.cli import main


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main(list(argv))
    return code, out.getvalue(), err.getvalue()


class CliTests(unittest.TestCase):
    def test_config_init_validate_show_cycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(run("--project-root", tmp, "config", "init")[0], 0)
            self.assertTrue((root / "uvle.toml").is_file())
            self.assertEqual(run("--project-root", tmp, "config", "init")[0], 2)  # never overwrites
            self.assertEqual(run("--project-root", tmp, "config", "validate")[0], 0)
            code, out, _ = run("--project-root", tmp, "config", "show")
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out)["values"]["ai"]["provider"], "claude_code")

    def test_validate_reports_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.toml"
            path.write_text("[security]\nexecute_extracted_commands = true\n", encoding="utf-8")
            code, _, err = run("config", "validate", str(path))
            self.assertEqual(code, 1)
            self.assertIn("locked safety invariant", err)

    def test_schema_command_emits_json(self):
        code, out, _ = run("config", "schema")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["title"], "UVLE local configuration")


if __name__ == "__main__":
    unittest.main()
