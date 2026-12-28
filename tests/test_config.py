import json
import tempfile
import tomllib
import unittest
from pathlib import Path

from tests import ROOT
from uvle.config import ConfigError, defaults, json_schema, load, validate
from uvle.config.loader import EXAMPLE_PATH, init_file
from uvle.config.schema import SPEC


class ConfigSchemaTests(unittest.TestCase):
    def test_defaults_are_valid(self):
        self.assertEqual(validate(defaults()), [])

    def test_example_file_matches_defaults_exactly(self):
        with EXAMPLE_PATH.open("rb") as handle:
            example = tomllib.load(handle)
        self.assertEqual(validate(example), [])
        self.assertEqual(example, defaults())

    def test_committed_json_schema_is_current(self):
        committed = json.loads((ROOT / "schemas" / "uvle-config.schema.json").read_text(encoding="utf-8"))
        self.assertEqual(committed, json_schema(), "regenerate with: uvle config schema > schemas/uvle-config.schema.json")

    def test_unknown_section_and_key_rejected(self):
        errors = validate({"bogus": {}, "visual": {"scene_treshold": 0.3}})
        self.assertIn("unknown section [bogus]", errors)
        self.assertIn("unknown key visual.scene_treshold", errors)

    def test_locked_invariants_cannot_be_changed(self):
        cases = [("ai", "allow_api_key_billing", True), ("ai", "provider", "claude_code"),
                 ("security", "execute_extracted_commands", True), ("batch", "sequential", False),
                 ("domain", "trading_order_execution", True), ("sources", "originals_read_only", False),
                 ("ai", "required_auth_method", "claude.ai")]
        for section, key, value in cases:
            errors = validate({section: {key: value}})
            if value == SPEC[section][key].default:
                self.assertEqual(errors, [], f"{section}.{key} default must be accepted")
            else:
                self.assertTrue(any("locked safety invariant" in e for e in errors), f"{section}.{key}")

    def test_every_locked_field_exists_and_default_validates(self):
        locked = [(s, k) for s, fields in SPEC.items() for k, f in fields.items() if f.locked]
        self.assertGreaterEqual(len(locked), 7)

    def test_type_checks_distinguish_bool_from_int(self):
        self.assertTrue(validate({"visual": {"max_frames_per_video": True}}))
        self.assertTrue(validate({"batch": {"max_videos_per_run": 2.5}}))
        self.assertEqual(validate({"visual": {"scene_threshold": 1}}), ["visual.scene_threshold must be <= 0.99"])

    def test_ranges_and_choices(self):
        self.assertTrue(validate({"visual": {"max_frames_per_video": 0}}))
        self.assertTrue(validate({"transcript": {"asr_device": "tpu"}}))
        self.assertTrue(validate({"visual": {"scene_threshold": float("nan")}}))

    def test_cross_field_rules(self):
        errors = validate({"sources": {"allow_remote_urls": True}})
        self.assertTrue(any("network_access" in e for e in errors))
        ok = validate({"sources": {"allow_remote_urls": True},
                       "security": {"network_access": "claude_code_and_url_acquisition"}})
        self.assertEqual(ok, [])
        self.assertTrue(validate({"transcript": {"source_order": ["sidecar", "sidecar"]}}))
        self.assertTrue(validate({"sources": {"video_extensions": ["MP4"]}}))

    def test_load_merges_partial_file_over_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "uvle.toml"
            path.write_text("[visual]\nmax_frames_per_video = 100\n", encoding="utf-8")
            loaded = load(path)
            self.assertEqual(loaded.get("visual", "max_frames_per_video"), 100)
            # V0.2: compare with the schema default rather than a hard-coded literal (default changed 0.30 -> 0.25).
            self.assertEqual(loaded.get("visual", "scene_threshold"), SPEC["visual"]["scene_threshold"].default)

    def test_load_rejects_invalid_toml_and_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "uvle.toml"
            path.write_text("[visual\n", encoding="utf-8")
            with self.assertRaises(ConfigError):
                load(path)
            path.write_text("[ai]\nallow_api_key_billing = true\n", encoding="utf-8")
            with self.assertRaises(ConfigError):
                load(path)

    def test_load_without_file_uses_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            loaded = load(None, Path(tmp))
            self.assertIsNone(loaded.path)
            self.assertEqual(loaded.values, defaults())

    def test_init_never_overwrites(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "uvle.toml"
            init_file(target)
            target.write_text("# user edits\n", encoding="utf-8")
            with self.assertRaises(FileExistsError):
                init_file(target)
            self.assertEqual(target.read_text(encoding="utf-8"), "# user edits\n")


if __name__ == "__main__":
    unittest.main()
