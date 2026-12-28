import os
import tempfile
import unittest
from pathlib import Path

import tests  # noqa: F401
from uvle.util.paths import PathIsolationError, check_component, is_within, match_key, safe_join, safe_relative
from uvle.util.redact import redact
from uvle.util.text import numbers_in, sanitize_text


class PathIsolationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()

    def tearDown(self):
        self._tmp.cleanup()

    def test_rejects_traversal_and_separators(self):
        for bad in ("..", ".", "../x", "a/b", "a\\b", "", "C:", "x:y", "a\x00b", " lead", ".hidden"):
            with self.subTest(bad=bad), self.assertRaises(PathIsolationError):
                check_component(bad)

    def test_rejects_windows_reserved_names(self):
        for bad in ("CON", "con", "NUL.txt", "com1", "LPT9.log", "aux"):
            with self.subTest(bad=bad), self.assertRaises(PathIsolationError):
                check_component(bad)

    def test_safe_join_stays_inside(self):
        self.assertTrue(is_within(safe_join(self.root, "episodes", "SRC-abc"), self.root))
        with self.assertRaises(PathIsolationError):
            safe_join(self.root, "..", "escape")

    def test_safe_relative_rejects_absolute_drive_unc_and_traversal(self):
        for bad in ("/etc/passwd", "C:/Windows/win.ini", "C:\\Windows", "\\\\server\\share\\x", "../outside",
                    "episodes/../../outside", "a:b", "x\x00y", ""):
            with self.subTest(bad=bad), self.assertRaises(PathIsolationError):
                safe_relative(self.root, bad)
        self.assertEqual(safe_relative(self.root, "episodes/SRC-1/frames/a.png"),
                         (self.root / "episodes" / "SRC-1" / "frames" / "a.png").resolve())

    def test_match_key_is_unicode_normalised_and_case_insensitive(self):
        decomposed = "Cafe\u0301 [EP.91] 🦈"
        composed = "CAFÉ [ep.91] 🦈"
        self.assertEqual(match_key(decomposed), match_key(composed))


class TextTests(unittest.TestCase):
    def test_sanitize_removes_bidi_and_control_characters(self):
        self.assertEqual(sanitize_text("a\u202eb\x07c\u200f"), "abc")

    def test_numbers_normalise_decimal_comma(self):
        self.assertEqual(numbers_in("88,6 – 113% dari XA, lalu 161.8"), {"88.6", "113", "161.8"})


class RedactionTests(unittest.TestCase):
    def test_redacts_keys_tokens_emails_and_ids(self):
        text = ("ANTHROPIC_API_KEY=sk-ant-api03-abcdefghijklmnop token: abcd1234efgh "
                "Authorization: Bearer abcdefghijklmnopqrstu contact me@example.com "
                'orgId: "1234abcd-12ab-34cd-56ef-1234567890ab" eyJhbGciOiJIUzI1.eyJzdWIiOiIxMjM0.SflKxwRJSMeKKF2QT4')
        out = redact(text)
        for secret in ("sk-ant-api03", "abcd1234efgh", "abcdefghijklmnopqrstu", "me@example.com",
                       "1234abcd-12ab", "eyJhbGciOiJIUzI1"):
            self.assertNotIn(secret, out)

    def test_redacts_home_directory(self):
        home = os.environ.get("USERPROFILE") or os.environ.get("HOME")
        if not home or len(home) <= 3:
            self.skipTest("no home directory variable")
        self.assertNotIn(home, redact(f"failed to open {home}{os.sep}secret.txt"))

    def test_leaves_ordinary_text(self):
        self.assertEqual(redact("Harga naik ke titik A di 1.2345"), "Harga naik ke titik A di 1.2345")


if __name__ == "__main__":
    unittest.main()
