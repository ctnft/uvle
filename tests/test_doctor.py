import json
import tempfile
import unittest
from pathlib import Path

import tests  # noqa: F401
from uvle.diagnostics.doctor import FAIL, OK, WARN, Probe, render_json, render_text, run_doctor

SECRET = "sk-ant-THIS-MUST-NEVER-BE-PRINTED"
EMAIL = "person@example.com"


class FakeProbe(Probe):
    def __init__(self, *, tools=None, env=None, auth=None, git_head="abc", free_gb=500.0):
        super().__init__(
            which=lambda name: (tools or {}).get(name),
            env=env or {},
            disk_free_gb=lambda path: free_gb,
            has_module=lambda name: False,
        )
        self.auth = auth if auth is not None else {"loggedIn": True, "authMethod": "claude.ai",
                                                   "subscriptionType": "pro", "email": EMAIL}
        self.git_head = git_head
        self.calls = []

    def run(self, args, timeout=30):
        self.calls.append(args)
        joined = " ".join(args)
        if "-hwaccels" in args:
            return 0, "Hardware acceleration methods:\ncuda\n", ""
        if args[-1] == "-version":
            return 0, f"{Path(args[0]).stem} version 9.1\n", ""
        if args[-1] == "--version" and "claude" in args[0]:
            return 0, "2.1.400 (Claude Code)\n", ""
        if args[-1] == "--version":
            return 0, "git version 2.56\n", ""
        if "auth" in args and "status" in args:
            return 0, json.dumps(self.auth), ""
        if "nvidia-smi" in args[0]:
            return 0, "NVIDIA GeForce RTX 4050 Laptop GPU, 6141, 617.71\n", ""
        if "rev-parse" in joined:
            return 0, self.git_head + "\n", ""
        if "status" in args and "--porcelain" in args:
            return 0, "", ""
        return 1, "", "unexpected"


ALL_TOOLS = {"ffmpeg": "C:/bin/ffmpeg.exe", "ffprobe": "C:/bin/ffprobe.exe", "git": "C:/bin/git.exe",
             "nvidia-smi": "C:/bin/nvidia-smi.exe", "claude": "C:/bin/claude.exe"}


def by_name(checks, name):
    return [c for c in checks if c.name == name]


class DoctorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_healthy_environment_has_no_failures(self):
        checks = run_doctor(self.root, probe=FakeProbe(tools=ALL_TOOLS))
        self.assertFalse([c for c in checks if c.status == FAIL], render_text(checks))
        self.assertEqual(by_name(checks, "claude-auth")[0].status, OK)

    def test_api_key_in_environment_fails_without_leaking_value(self):
        checks = run_doctor(self.root, probe=FakeProbe(tools=ALL_TOOLS, env={"ANTHROPIC_API_KEY": SECRET}))
        guard = by_name(checks, "billing-guard")
        self.assertEqual(guard[0].status, FAIL)
        self.assertNotIn(SECRET, render_text(checks))
        self.assertNotIn(SECRET, render_json(checks))

    def test_alternate_provider_routing_fails(self):
        checks = run_doctor(self.root, probe=FakeProbe(tools=ALL_TOOLS, env={"CLAUDE_CODE_USE_BEDROCK": "1"}))
        self.assertEqual(by_name(checks, "billing-guard")[0].status, FAIL)

    def test_api_key_auth_method_fails(self):
        probe = FakeProbe(tools=ALL_TOOLS, auth={"loggedIn": True, "authMethod": "api_key"})
        self.assertEqual(by_name(run_doctor(self.root, probe=probe), "claude-auth")[0].status, FAIL)

    def test_logged_out_fails(self):
        probe = FakeProbe(tools=ALL_TOOLS, auth={"loggedIn": False})
        self.assertEqual(by_name(run_doctor(self.root, probe=probe), "claude-auth")[0].status, FAIL)

    def test_identity_fields_from_auth_status_are_not_printed(self):
        checks = run_doctor(self.root, probe=FakeProbe(tools=ALL_TOOLS))
        self.assertNotIn(EMAIL, render_text(checks))
        self.assertNotIn(EMAIL, render_json(checks))

    def test_missing_ffmpeg_fails_and_missing_claude_warns(self):
        tools = {k: v for k, v in ALL_TOOLS.items() if k not in ("ffmpeg", "claude")}
        checks = run_doctor(self.root, probe=FakeProbe(tools=tools))
        self.assertEqual(by_name(checks, "ffmpeg")[0].status, FAIL)
        self.assertEqual(by_name(checks, "claude-cli")[0].status, WARN)

    def test_invalid_config_fails_but_diagnosis_continues(self):
        (self.root / "uvle.toml").write_text("[ai]\nallow_api_key_billing = true\n", encoding="utf-8")
        checks = run_doctor(self.root, probe=FakeProbe(tools=ALL_TOOLS))
        self.assertEqual(by_name(checks, "config")[0].status, FAIL)
        self.assertTrue(by_name(checks, "ffmpeg"))

    def test_vendor_pin_mismatch_warns(self):
        vendor = self.root / "vendor" / "repo"
        vendor.mkdir(parents=True)
        (self.root / "vendor" / "VENDOR_LOCK.json").write_text(json.dumps(
            {"repositories": [{"name": "repo", "path": "vendor/repo", "commit": "abc"}]}), encoding="utf-8")
        self.assertEqual(by_name(run_doctor(self.root, probe=FakeProbe(tools=ALL_TOOLS, git_head="abc")),
                                 "vendor-repo")[0].status, OK)
        self.assertEqual(by_name(run_doctor(self.root, probe=FakeProbe(tools=ALL_TOOLS, git_head="def")),
                                 "vendor-repo")[0].status, WARN)

    def test_low_disk_warns(self):
        checks = run_doctor(self.root, probe=FakeProbe(tools=ALL_TOOLS, free_gb=3.0))
        self.assertEqual(by_name(checks, "disk-workspace")[0].status, WARN)

    def test_subprocesses_use_argument_lists(self):
        probe = FakeProbe(tools=ALL_TOOLS)
        run_doctor(self.root, probe=probe)
        self.assertTrue(probe.calls)
        self.assertTrue(all(isinstance(call, list) for call in probe.calls))

    def test_json_output_is_parseable(self):
        data = json.loads(render_json(run_doctor(self.root, probe=FakeProbe(tools=ALL_TOOLS))))
        self.assertIn("summary", data)


if __name__ == "__main__":
    unittest.main()
