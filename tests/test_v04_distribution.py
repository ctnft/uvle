"""Nothing private in the repository (ADR-041)."""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from uvle.util import distribution as d

ROOT = Path(__file__).resolve().parent.parent
GIT = shutil.which("git")


class RuleTests(unittest.TestCase):
    def test_private_kinds_are_found(self):
        for path in ("uvle.toml", ".env", ".env.local", "keys/server.pem", "credentials.json", "workspaces/a/project.sqlite3",
                     "copy.sqlite3", "video/EP.01.mp4", "docs/frame.PNG", "EP.01.srt", "prompt 1.0", "prompt.md",
                     "models/small.pt", "x/model.safetensors", ".venv/lib/a.py", "CLAUDE_files.zip", "a/b.tar.gz",
                     "vendor/tool/main.py"):
            self.assertTrue(d.check_path(path), path)

    def test_source_files_pass(self):
        for path in ("src/uvle/learning/prompts.py", "src/uvle/config/uvle.example.toml", "docs/QUICKSTART_WINDOWS.md",
                     "vendor/VENDOR_LOCK.json", "vendor/README.md", "schemas/uvle-config.schema.json", "tests/test_models.py"):
            self.assertEqual(d.check_path(path), [], path)

    def test_content(self):
        key, cue = b"x = 'sk-ant-" + b"abcdefgh12345678'", b"1\n00:00:01,000 --> 00:00:02,000\nspoken words\n"
        self.assertEqual(d.check_content("src/a.py", key), ["credential"])
        self.assertEqual(d.check_content("docs/a.md", cue), ["subtitle content"])
        self.assertEqual(d.check_content("tests/a.py", key + cue), [])                  # made-up test material
        self.assertEqual(d.check_content("tests/a.py", b"C:\\Users\\" + b"someone\\x"), ["home directory path"])
        self.assertEqual(d.check_content("src/a.py", b"C:\\Users\\me\\x"), [])
        self.assertEqual(d.check_content("src/a", b"\0\1"), ["binary file"])


@unittest.skipUnless(GIT, "git not on PATH")
class RepositoryTests(unittest.TestCase):
    @unittest.skipUnless((ROOT / ".git").exists(), "not a Git checkout (source export)")
    def test_this_repository(self):
        self.assertEqual(d.check_repository(ROOT), [])

    def test_the_staged_bytes_are_checked(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            root = Path(tmp)
            git = lambda *a: subprocess.run([GIT, "-C", tmp, "-c", "user.name=t", "-c", "user.email=t@example.com", *a],  # noqa: E731
                                            check=True, capture_output=True, timeout=30)
            git("init", "-q")
            (root / "ok.txt").write_text("fine\n", "utf-8")
            git("add", "ok.txt")
            git("commit", "-q", "-m", "x")
            self.assertEqual(d.check_repository(root), [])
            (root / "uvle.toml").write_text("a = 1\n", "utf-8")
            (root / "note.txt").write_text("sk-ant-" + "abcdefgh12345678", "utf-8")
            self.assertEqual(d.check_repository(root), [])                              # untracked: not published
            git("add", "uvle.toml", "note.txt")
            (root / "note.txt").write_text("cleaned only in the working copy", "utf-8")
            want = [("note.txt", "credential"), ("uvle.toml", "local configuration")]
            for staged in (True, False):
                self.assertEqual([(f["path"], f["reason"]) for f in d.check_repository(root, staged_only=staged)], want)
            git("commit", "-q", "-m", "y")
            self.assertEqual(d.check_repository(root, staged_only=True), [])
            self.assertEqual(len(d.check_repository(root)), 2)

    @unittest.skipUnless((ROOT / ".git").exists(), "not a Git checkout (source export)")
    def test_ignore_rules(self):
        names = ["CLAUDE_files.zip", "a/b.7z", "x.tgz", "prompt 1.0", "uvle.toml", "EP.01.srt", "m/small.pt"]
        done = subprocess.run([GIT, "-C", str(ROOT), "check-ignore", "--no-index", *names], capture_output=True, timeout=30)
        self.assertEqual(len(done.stdout.decode().splitlines()), len(names))


if __name__ == "__main__":
    unittest.main()
