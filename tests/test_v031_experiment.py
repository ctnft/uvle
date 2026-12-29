"""V0.3.1 packaging experiments: isolated copy, one attempt, learned state never changes."""
from __future__ import annotations

import json
import os
from unittest import mock

from tests.support import needs_ffmpeg
from tests.test_cli_v02 import run
from tests.test_learning import FakeLearner, _LessonCase
from tests.test_v03_acceptance_fixes import snapshot, snapshot_file
from uvle.learning import experiment, metrics
from uvle.learning.engine import LearningBlocked, LearningEngine
from uvle.workspace import Workspace

LEARNED = ("learning_stages", "visual_groups", "learning_plans", "knowledge_records", "knowledge_evidence",
           "knowledge_status_history", "evidence_coverage", "coverage_resolutions", "comprehension_results",
           "human_adjudications", "frames", "episodes")
CALL_LEDGER = {"ai_tasks", "ai_calls", "runs"}


class _Invalid(FakeLearner):
    def visual(self, pkg, cwd):
        from tests.test_learning import stream
        return stream({"group_id": pkg["group_id"]}, [cwd / f["file"] for f in pkg["frames"]])


@needs_ffmpeg
class ExperimentTests(_LessonCase):
    def setUp(self):
        super().setUp()
        self.verify()
        summary = LearningEngine(self.ws, self.episode, domain="test-domain").run(self.runner(FakeLearner()),
                                                                                 self.run_id)
        self.assertEqual(summary["status"], "complete", summary)
        self.ws.path("reports").mkdir(exist_ok=True)
        (self.ws.path("reports") / "private.md").write_text("synthetic private report\n", encoding="utf-8")

    def clone(self):
        self.ws.close()
        self.source_before = snapshot_file(self.root / "workspaces" / "test-ws" / "project.sqlite3")
        copy = experiment.clone_workspace("test-ws", "test-ws-exp", self.cfg, self.root)
        self._open.append(copy)
        return copy

    def key(self, ws):
        return next(s.key for s in LearningEngine(ws, self.episode).visual_stages() if s.status == "complete")

    def test_clone_is_marked_isolated_and_leaves_the_source_untouched(self):
        copy = self.clone()
        self.assertEqual(experiment.isolated_copy_of(copy), "test-ws")
        self.assertEqual(copy.store.workspace_name(), "test-ws-exp")
        self.assertFalse((copy.root / "reports" / "private.md").exists())          # private reports stay behind
        self.assertFalse((copy.root / "backups").exists())
        self.assertTrue(LearningEngine(copy, self.episode).status()["learning_complete"])
        self.assertEqual(snapshot_file(self.root / "workspaces" / "test-ws" / "project.sqlite3"),
                         self.source_before)

    def test_experiments_are_refused_outside_an_isolated_copy(self):
        fake = FakeLearner()
        eng = LearningEngine(self.ws, self.episode)
        with self.assertRaises(LearningBlocked):
            experiment.run_experiment(eng, self.runner(fake, max_calls=1), self.run_id, self.key(self.ws),
                                      "grouped-reads")
        self.assertEqual(fake.calls, [])

    def test_one_call_with_the_variant_prompt_and_learned_state_unchanged(self):
        copy = self.clone()
        key = self.key(copy)
        before = snapshot(copy.store.conn)
        fake = FakeLearner()
        run_id = copy.store.start_run("learn experiment", "fp", "0")
        r = self.runner(fake, max_calls=1)
        r.store = copy.store
        summary = experiment.run_experiment(LearningEngine(copy, self.episode), r, run_id, key, "grouped-reads")
        self.assertEqual(summary["status"], "complete", summary)
        self.assertEqual(len(fake.calls), 1)
        self.assertIn(experiment.GROUPED_READS_RULE, fake.calls[0]["prompt"])
        self.assertTrue(str(fake.calls[0]["cwd"]).replace("\\", "/").count("/ai/experiments/"))
        after = snapshot(copy.store.conn)
        for table in LEARNED:
            self.assertEqual(after.get(table), before.get(table), table)
        changed = {t for t in after if after[t] != before.get(t)}
        self.assertLessEqual(changed, CALL_LEDGER)
        task = copy.store.one("SELECT * FROM ai_tasks WHERE kind='experiment_visual'")
        self.assertEqual((task["status"], task["attempts"]), ("complete", 1))
        self.assertTrue(task["prompt_version"].endswith("+grouped-reads-x1"))
        d = copy.resolve(task["package_path"])
        config = json.loads((d / "experiment.json").read_text(encoding="utf-8"))
        self.assertEqual((config["attempts_allowed"], config["isolated_copy_of"]), (1, "test-ws"))
        self.assertIsNotNone(config["baseline"]["call_id"])
        self.assertTrue(json.loads((d / "validation.json").read_text(encoding="utf-8"))["accepted"])
        scopes = metrics.report(copy, self.episode, run_id=run_id)["scopes"]
        self.assertEqual([(s["kind"], s["calls"]) for s in scopes if "kind" in s], [("experiment_visual", 1)])
        self.assertTrue(LearningEngine(copy, self.episode).status()["learning_complete"])

    def test_invalid_output_and_usage_limit_are_not_retried(self):
        copy = self.clone()
        key = self.key(copy)
        for fake, status in ((_Invalid(), "rejected"), (FakeLearner(usage_limit_on=1), "paused")):
            run_id = copy.store.start_run("learn experiment", "fp", "0")
            r = self.runner(fake, max_calls=1)
            r.store = copy.store
            summary = experiment.run_experiment(LearningEngine(copy, self.episode), r, run_id, key, "current")
            self.assertEqual(summary["status"], status)
            self.assertEqual(len(fake.calls), 1)
            self.assertEqual(copy.store.one("SELECT COUNT(*) FROM ai_calls WHERE run_id=?", (run_id,))[0], 1)

    def test_cli_needs_yes_and_an_isolated_copy(self):
        self.ws.close()
        with mock.patch("sys.stdin.isatty", return_value=False):
            code, _, err = run("--project-root", str(self.root), "learn", "experiment", "-w", "test-ws", "-e",
                               self.episode, "--stage", "visual:g01", "--variant", "current", "--yes")
        self.assertEqual(code, 2)
        self.assertIn("isolated workspace copy", err)
        code, out, err = run("--project-root", str(self.root), "workspace", "clone", "test-ws", "test-ws-exp")
        self.assertEqual(code, 0, err)
        # The CLI loads the default configuration, unlike the lesson (5 frames per group): its grouping proposes
        # another plan, whose groups have no recorded baseline. Refused before supervision or preflight.
        with mock.patch("sys.stdin.isatty", return_value=False):
            code, _, err = run("--project-root", str(self.root), "learn", "experiment", "-w", "test-ws-exp", "-e",
                               self.episode, "--stage", "visual:g01", "--variant", "current", "--yes")
        self.assertEqual(code, 2, err)
        self.assertIn("would propose a new learning plan", err)
        ws = Workspace.open("test-ws-exp", self.cfg, self.root, view=True)
        try:                                                                    # nothing was recorded
            self.assertEqual(ws.store.one("SELECT COUNT(*) FROM learning_plans")[0], 1)
        finally:
            ws.close()
        toml = self.root / "uvle.toml"
        toml.write_text("[learning]\nvisual_group_max_frames = 5\nmax_followup_calls = 2\n", encoding="utf-8")
        with mock.patch("sys.stdin.isatty", return_value=False):
            code, _, err = run("--project-root", str(self.root), "learn", "experiment", "-w", "test-ws-exp", "-e",
                               self.episode, "--stage", "visual:g01", "--variant", "current")
        self.assertEqual(code, 4, err)
        self.assertIn("--yes", err)
        # Windows reports a stdin redirected from NUL as a terminal: a terminal alone never replaces --yes.
        with mock.patch("sys.stdin.isatty", return_value=True):
            code, _, err = run("--project-root", str(self.root), "learn", "experiment", "-w", "test-ws-exp", "-e",
                               self.episode, "--stage", "visual:g01", "--variant", "current")
        self.assertEqual(code, 4, err)
        self.assertIn("a terminal alone is not a confirmation", err)
        ws = Workspace.open("test-ws-exp", self.cfg, self.root, view=True)
        try:
            self.assertEqual(ws.store.one("SELECT COUNT(*) FROM ai_tasks WHERE kind='experiment_visual'")[0], 0)
        finally:
            ws.close()


class _Tamper(FakeLearner):
    """Simulates another writer changing a packaged frame in place while the task runs."""

    def visual(self, pkg, cwd):
        with open(cwd / pkg["frames"][0]["file"], "r+b") as handle:
            handle.write(b"\x00")
        return super().visual(pkg, cwd)


@needs_ffmpeg
class CombinedGroupExperimentTests(_LessonCase):
    """Adaptive-packing experiments: adjacent defined groups in one ephemeral task; membership never changes."""

    def setUp(self):
        super().setUp()
        self.cfg.values["learning"]["visual_group_max_frames"] = 2     # several small base groups
        self.assertIs(self.ws.config, self.cfg)
        self.verify()
        summary = LearningEngine(self.ws, self.episode, domain="test-domain").run(self.runner(FakeLearner()),
                                                                                 self.run_id)
        self.assertEqual(summary["status"], "complete", summary)
        self.ws.close()
        self.copy = experiment.clone_workspace("test-ws", "test-ws-exp", self.cfg, self.root)
        self._open.append(self.copy)
        self.base = [r for r in LearningEngine(self.copy, self.episode).group_rows() if r["kind"] == "base"]
        self.assertGreaterEqual(len(self.base), 3, "the synthetic lesson needs three base groups")

    def runner_for(self, fake):
        r = self.runner(fake, max_calls=1)
        r.store = self.copy.store
        return r, self.copy.store.start_run("learn experiment", "fp", "0")

    def test_two_adjacent_groups_become_one_call_and_nothing_learned_changes(self):
        keys = [self.base[0]["stage_key"], self.base[1]["stage_key"]]
        union = json.loads(self.base[0]["frame_ids_json"]) + json.loads(self.base[1]["frame_ids_json"])
        before = snapshot(self.copy.store.conn)
        fake = FakeLearner()
        r, run_id = self.runner_for(fake)
        summary = experiment.run_experiment(LearningEngine(self.copy, self.episode), r, run_id, keys, "current")
        self.assertEqual(summary["status"], "complete", summary)
        self.assertEqual((len(fake.calls), summary["frames"], summary["accepted"]), (1, len(union), len(union)))
        self.assertEqual(summary["combined_from"], keys)
        self.assertEqual(summary["integrity_changes"], [])
        after = snapshot(self.copy.store.conn)
        for table in LEARNED:
            self.assertEqual(after.get(table), before.get(table), table)        # membership, plan, knowledge
        task = self.copy.store.one("SELECT * FROM ai_tasks WHERE kind='experiment_visual'")
        d = self.copy.resolve(task["package_path"])
        cfg = json.loads((d / "experiment.json").read_text(encoding="utf-8"))
        self.assertEqual((cfg["combined_from"], cfg["frame_ids"]), (keys, union))
        self.assertEqual([b["stage_key"] for b in cfg["baselines"]], keys)
        self.assertTrue(all(b["call_id"] for b in cfg["baselines"]))
        self.assertIsNone(cfg["baseline"])
        package = json.loads((d / "package.json").read_text(encoding="utf-8"))
        self.assertEqual([f["id"] for f in package["frames"]], union)
        self.assertEqual(package["group_id"], "+".join(keys))
        self.assertTrue(LearningEngine(self.copy, self.episode).status()["learning_complete"])

    def test_non_adjacent_followup_unknown_and_repeated_groups_are_refused_before_any_call(self):
        eng = LearningEngine(self.copy, self.episode)
        follow = [r["stage_key"] for r in eng.group_rows() if r["kind"] != "base"]
        cases = [[self.base[0]["stage_key"], self.base[2]["stage_key"]],
                 [self.base[0]["stage_key"], self.base[0]["stage_key"]],
                 [self.base[0]["stage_key"], "visual:g99"]]
        if follow:
            cases.append([self.base[-1]["stage_key"], follow[0]])
        fake = FakeLearner()
        for keys in cases:
            r, run_id = self.runner_for(fake)
            with self.assertRaises(LearningBlocked, msg=keys):
                experiment.run_experiment(eng, r, run_id, keys, "current")
        self.assertEqual(fake.calls, [])
        self.assertEqual(self.copy.store.one("SELECT COUNT(*) FROM ai_tasks WHERE kind='experiment_visual'")[0], 0)

    def test_the_schema_limit_is_enforced(self):
        keys = [r["stage_key"] for r in self.base]
        with mock.patch.object(experiment, "MAX_COMBINED_FRAMES", 3), self.assertRaises(LearningBlocked):
            experiment.prepare(LearningEngine(self.copy, self.episode), keys, "current")

    def test_a_frame_changed_during_the_call_fails_the_experiment(self):
        r, run_id = self.runner_for(_Tamper())
        summary = experiment.run_experiment(LearningEngine(self.copy, self.episode), r, run_id,
                                            [self.base[0]["stage_key"]], "current")
        self.assertEqual(summary["status"], "failed")
        self.assertTrue(summary["integrity_changes"])
        self.assertIn("evidence integrity failure", summary["message"])

    def test_the_clone_does_not_share_evidence_files_with_its_source(self):
        src = self.root / "workspaces" / "test-ws"
        for path in (self.copy.root / "episodes").rglob("*"):
            if path.is_file():
                twin = src / path.relative_to(self.copy.root)
                self.assertFalse(twin.exists() and os.path.samefile(path, twin), path)
