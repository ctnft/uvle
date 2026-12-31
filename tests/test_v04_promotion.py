"""Promotion integrity, coordination and recovery (ADR-041). Synthetic media and a fake model only."""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

from tests.support import needs_ffmpeg
from tests.test_learning import FakeLearner, _LessonCase
from uvle.ai.runner import ClaudeCodeRunner
from uvle.collection import manifest as cm
from uvle.learning import provisional
from uvle.learning.experiment import clone_workspace, table_fingerprints
from uvle.library import promote as pm
from uvle.session import model, scheduler
from uvle.workspace import Workspace, WorkspaceError

PILOT, TARGET = "test-pilot", "test-ws"
ALL_OPS = ["visual", "synthesis", "comprehension", "followup"]


class _PromotionCase(_LessonCase):
    def setUp(self):
        super().setUp()
        self.verify()
        self.col = cm.create(self.ws.store, "course")
        cm.add(self.ws.store, self.col["id"], [self.episode])
        self.base = self.root / "workspaces"
        self.ws.store.conn.execute("UPDATE runs SET status='complete', finished_at=started_at WHERE status='running'")
        self.target = self.ws.name
        self.ws.close()

    def pilot(self, ops=ALL_OPS, fake=None, calls=30):
        self.fake = fake or FakeLearner()
        p = clone_workspace(self.target, PILOT, self.cfg, self.root)
        self._open.append(p)
        sid = model.create(p, model.build_manifest(p, "course", entries=None, budgets={"calls": calls}, operations=list(ops),
                                                   expires_in_hours=2))
        model.approve(p, sid, confirmed=True)

        def runner(cap):
            r = ClaudeCodeRunner(p.store, "claude", 60, "", cap, env={"PATH": "x"}, run_fn=self.fake)
            r.executable = "claude"
            return r
        out = scheduler.execute(p, sid, confirmed=True, resume=False, make_runner=runner)
        p.close()
        return out

    def check(self, **kw):
        return pm.check(self.cfg, self.root, PILOT, self.target, **kw)

    def promote(self, **kw):
        return pm.promote(self.cfg, self.root, PILOT, self.target, confirmed=True, **kw)

    def recover(self, **kw):
        return pm.recover(self.cfg, self.root, **kw)

    def sql(self, q, a=(), ws=PILOT):
        c = sqlite3.connect(self.base / ws / "project.sqlite3")
        try:
            rows = c.execute(q, a).fetchall()
            c.commit()
            return rows
        finally:
            c.close()

    def names(self):
        return sorted(p.name for p in self.base.iterdir() if p.is_dir() and not p.name.startswith("."))

    def tables(self, name):
        c = sqlite3.connect((self.base / name / "project.sqlite3").as_uri() + "?mode=ro", uri=True)
        try:
            return {k: v for k, v in table_fingerprints(c).items() if k not in ("meta", "workspace")}
        finally:
            c.close()

    def refused(self, text, modes=(pm.LEARNING, pm.TECHNICAL)):
        before = self.names()
        for mode in modes:
            res = self.promote(mode=mode)
            self.assertFalse(res["promoted"], mode)
            self.assertIn(text, " | ".join(res["problems"]), mode)
        self.assertEqual(self.names(), before)


@needs_ffmpeg
class IntegrityTests(_PromotionCase):
    def test_a_learned_episode_is_promoted(self):
        self.assertEqual(self.pilot()["state"], "COMPLETED")
        res = self.check()
        self.assertTrue(res["ok"], res["problems"])
        self.assertEqual(res["incomplete"], [])
        self.assertEqual(list(res["facts"]["episodes"]), [self.episode])
        out = self.promote()
        self.assertTrue(out["promoted"])
        self.assertEqual(self.names(), sorted([self.target, out["archived_previous_as"]]))
        self.assertEqual(json.loads((self.base / self.target / "workspace.json").read_text("utf-8"))["name"], self.target)
        self.assertEqual(self.sql("SELECT name FROM workspace", ws=self.target), [(self.target,)])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM episode_acceptances", ws=self.target), [(0,)])
        self.assertEqual(self.recover(confirmed=True)["state"], "nothing_to_recover")

    def test_only_affected_episodes_must_be_learned(self):
        from uvle.util import synth_collection as sc
        ws = Workspace.open(self.target, self.cfg, self.root)
        other = sc.clone_episode(ws, self.episode, 1)                        # stays unlearned and unverified
        ws.close()
        self.pilot()
        res = self.check()
        self.assertTrue(res["ok"], res["problems"])
        self.assertNotIn(other, res["facts"]["episodes"])

    def test_visual_only_work_needs_the_technical_transfer(self):
        self.pilot(["visual"])
        self.refused("not learned", modes=(pm.LEARNING,))
        res = self.check(mode=pm.TECHNICAL)
        self.assertTrue(res["ok"], res["problems"])
        self.assertTrue(any("synthesis" in line for line in res["incomplete"]), res["incomplete"])
        out = self.promote(mode=pm.TECHNICAL)
        self.assertTrue(out["promoted"])
        ws = Workspace.open(self.target, self.cfg, self.root)
        self._open.append(ws)
        note = json.loads(ws.store.one("SELECT value FROM meta WHERE key='promotion'")[0])
        self.assertEqual((note["mode"], bool(note["incomplete"])), (pm.TECHNICAL, True))
        from uvle.collection.planner import summarise_episode
        from uvle.collection.review import eligibility
        self.assertFalse(summarise_episode(ws, self.episode)["learning_complete"])
        self.assertEqual(eligibility(ws.store, self.episode, False)["eligible"], [])
        for table in ("episode_acceptances", "claim_reviews", "human_adjudications", "knowledge_records"):
            self.assertEqual(ws.store.one(f"SELECT COUNT(*) FROM {table}")[0], 0, table)

    def test_critical_gaps_refuse_learning_promotion(self):
        self.pilot(["visual"], FakeLearner(skip_reads=True))
        self.refused("CRITICAL", modes=(pm.LEARNING,))
        self.assertTrue(any("CRITICAL" in line for line in self.check(mode=pm.TECHNICAL)["incomplete"]))

    def test_unverified_transcript_refuses_learning_promotion(self):
        self.pilot()
        self.sql("UPDATE transcript_revisions SET review_state='RAW'")
        self.refused("HUMAN_VERIFIED", modes=(pm.LEARNING,))

    def test_blocking_review_item_refuses_learning_promotion(self):
        self.pilot()
        with mock.patch.object(pm.review, "blocking", return_value=[{"class": "resource_limited_extraction"}]):
            self.refused("resource_limited_extraction", modes=(pm.LEARNING,))
            self.assertIn("resource_limited_extraction", " ".join(self.check(mode=pm.TECHNICAL)["incomplete"]))
        with mock.patch.object(pm.review, "blocking", return_value=[{"class": "security_violation"}]):
            self.refused("security_violation")

    def test_changed_or_missing_outputs_refuse(self):
        self.pilot()
        for key, rel in self.sql("SELECT stage_key, result_path FROM learning_stages ORDER BY stage_key"):
            path = self.base / PILOT / rel
            keep = path.read_bytes()
            for data in (b"{}", json.dumps(json.loads(keep) | {"x": 1}).encode(), b"not json", None):
                path.unlink() if data is None else path.write_bytes(data)
                with self.subTest(stage=key, data=data):
                    for mode in (pm.LEARNING, pm.TECHNICAL):
                        self.assertFalse(self.check(mode=mode)["ok"], mode)
                path.write_bytes(keep)
        self.assertTrue(self.check()["ok"])

    def test_outputs_without_a_recorded_hash_are_still_compared_with_the_records(self):
        self.pilot()
        self.sql("UPDATE learning_stages SET detail_json=json_remove(detail_json, '$.artifacts')")
        self.assertTrue(self.check()["ok"])
        rel = self.sql("SELECT result_path FROM learning_stages WHERE stage_key LIKE 'synthesis:%'")[0][0]
        path = self.base / PILOT / rel
        out = json.loads(path.read_text("utf-8"))
        out["records"][0]["explanation"] = "changed after validation"
        path.write_text(json.dumps(out), "utf-8")
        self.refused("knowledge")

    def test_edited_knowledge_refuses(self):
        self.pilot()
        for change in ("UPDATE knowledge_records SET statement='edited'",
                       "UPDATE knowledge_records SET validation_status='supported', validation_json='{}'",
                       "DELETE FROM knowledge_evidence",
                       "DELETE FROM knowledge_records WHERE id=(SELECT MIN(id) FROM knowledge_records)"):
            c = sqlite3.connect(self.base / PILOT / "project.sqlite3")
            saved = {t: c.execute(f"SELECT * FROM {t}").fetchall() for t in ("knowledge_records", "knowledge_evidence")}
            c.execute(change)
            c.commit()
            with self.subTest(change=change):
                self.refused("knowledge")
            for t in ("knowledge_evidence", "knowledge_records"):
                c.execute(f"DELETE FROM {t}")
            for t in ("knowledge_records", "knowledge_evidence"):
                c.executemany(f"INSERT INTO {t} VALUES ({','.join('?' * len(saved[t][0]))})", saved[t])
            c.commit()
            c.close()
        self.assertTrue(self.check()["ok"])

    def test_call_provenance_must_be_complete(self):
        self.pilot()
        call = "(SELECT MIN(id) FROM ai_calls)"
        cases = {
            "no ledger": ["UPDATE ai_calls SET session_invocation_id=NULL", "DELETE FROM session_invocations"],
            "no session": [f"UPDATE ai_calls SET learning_session_id=NULL, session_invocation_id=NULL WHERE id={call}"],
            "no approval": ["DELETE FROM session_approvals WHERE kind='approval'"],
            "no confirmation": ["DELETE FROM session_approvals WHERE kind='execution_confirmation'"],
            "wrong outcome": [f"UPDATE session_invocations SET outcome='invalid_output' WHERE ai_call_id={call}"],
            "unknown": [f"UPDATE session_invocations SET state='unknown' WHERE ai_call_id={call}"],
            "attempt without call": ["INSERT INTO session_invocations(session_id, seq, episode_id, task_id, purpose, state, "
                                     "estimate_json, reserved_at) SELECT session_id, 99, episode_id, task_id, purpose, "
                                     "'failed', '{}', reserved_at FROM session_invocations LIMIT 1"],
            "retries": ["UPDATE session_invocations SET purpose='retry'"],
            "before approval": [f"UPDATE ai_calls SET started_at='2020-01-01T00:00:00.000+00:00' WHERE id={call}"],
            "manifest edited": ["UPDATE session_manifests SET manifest_json=replace(manifest_json, '\"calls\":30', "
                                "'\"calls\":99')"],
        }
        db = self.base / PILOT / "project.sqlite3"
        keep = sqlite3.connect(":memory:")
        with sqlite3.connect(db) as c:
            c.backup(keep)
        c.close()
        for name, statements in cases.items():
            c = sqlite3.connect(db)
            for s in statements:
                c.execute(s)
            c.commit()
            with self.subTest(case=name):
                for mode in (pm.LEARNING, pm.TECHNICAL):
                    self.assertFalse(self.check(mode=mode)["ok"], mode)
            keep.backup(c)
            c.close()
        keep.close()
        self.assertTrue(self.check()["ok"])

    def test_budget_and_operations_of_the_approved_manifest_bind(self):
        self.pilot()
        text = self.sql("SELECT manifest_json FROM session_manifests")[0][0]
        for change in ({"budgets": {"calls": 1}}, {"operations": ["visual"]}, {"episodes": []}):
            m = json.loads(text)
            m = {**m, **change, "budgets": m["budgets"] | change.get("budgets", {})}
            new = model.canonical(m).decode()
            sha = pm.sha256_bytes(new.encode())
            for t in ("session_manifests", "learning_sessions"):
                self.sql(f"UPDATE {t} SET manifest_json=?, manifest_sha256=?", (new, sha))
            self.sql("UPDATE session_approvals SET manifest_sha256=?", (sha,))
            with self.subTest(change=change):
                for mode in (pm.LEARNING, pm.TECHNICAL):
                    self.assertFalse(self.check(mode=mode)["ok"], mode)

    def test_other_schema_refuses_before_anything_moves(self):
        self.pilot()
        for version in ("10", "99"):
            self.sql("UPDATE meta SET value=? WHERE key='schema_version'", (version,))
            self.refused("schema")
            self.assertEqual(self.sql("SELECT value FROM meta WHERE key='schema_version'"), [(version,)])   # not migrated

    def test_changed_sources_refuse(self):
        self.pilot()
        for kind in ("subtitle", "video"):
            path = Path(self.sql("SELECT path FROM source_files WHERE kind=?", (kind,))[0][0])
            keep, stat = path.read_bytes(), path.stat()
            path.write_bytes(keep[:-1] + b"\x00")
            os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))          # size and time look unchanged
            with self.subTest(kind=kind):
                self.refused(kind)
            path.unlink()
            self.refused(kind)
            path.write_bytes(keep)
        self.sql("UPDATE episodes SET sha256='0'")
        self.refused("source")

    def test_provisional_work_is_never_moved_into_production(self):
        self.pilot()
        ws = Workspace.open(PILOT, self.cfg, self.root)
        provisional.mark_workspace(ws)
        ws.close()
        self.refused("provisional")
        self.sql("DELETE FROM meta WHERE key='learning_pathway'")             # the records still say so
        self.sql("UPDATE knowledge_records SET record_json=json_set(record_json, '$.pathway', 'provisional')")
        self.refused("provisional")

    def test_check_changes_nothing(self):
        self.pilot()
        before = {n: self.tables(n) for n in (PILOT, self.target)}
        self.check()
        self.check(mode=pm.TECHNICAL)
        self.assertFalse(pm.promote(self.cfg, self.root, PILOT, self.target, confirmed=False)["promoted"])
        self.assertEqual(before, {n: self.tables(n) for n in (PILOT, self.target)})


@needs_ffmpeg
class RecoveryTests(_PromotionCase):
    def setUp(self):
        super().setUp()
        self.pilot()
        self.before = {n: self.tables(n) for n in (PILOT, self.target)}

    def assertUntouched(self):
        self.assertEqual(self.names(), sorted([PILOT, self.target]))
        self.assertEqual({n: self.tables(n) for n in (PILOT, self.target)}, self.before)
        self.assertEqual(self.recover(confirmed=True)["state"], "nothing_to_recover")
        for name in (PILOT, self.target):
            Workspace.open(name, self.cfg, self.root).close()

    def assertPromoted(self):
        archive = next(n for n in self.names() if "superseded" in n)
        self.assertEqual(self.names(), sorted([self.target, archive]))
        self.assertEqual(self.tables(self.target), self.before[PILOT])
        self.assertEqual(self.tables(archive), self.before[self.target])
        self.assertEqual(self.sql("SELECT name FROM workspace", ws=self.target), [(self.target,)])
        self.assertEqual(self.sql("SELECT COUNT(*) FROM meta WHERE key='isolated_copy_of'", ws=self.target), [(0,)])
        self.assertIn("superseded_by_promotion_of", json.loads((self.base / archive / "workspace.json").read_text("utf-8")))
        Workspace.open(self.target, self.cfg, self.root).close()

    def fail_move(self, when, number, exc):
        """Raise ``exc`` before or after directory move ``number``; later moves (the rollback) work."""
        real, count = pm._move, [0]

        def move(src, dst):
            count[0] += 1
            if count[0] == number and when == "before":
                raise exc
            real(src, dst)
            if count[0] == number and when == "after":
                raise exc
        return mock.patch.object(pm, "_move", move)

    def test_interruption_around_each_move_is_rolled_back(self):
        for exc in (KeyboardInterrupt(), OSError(5, "io")):
            for number in (1, 2):
                for when in ("before", "after"):
                    with self.subTest(exc=type(exc).__name__, move=number, when=when):
                        with self.fail_move(when, number, exc), self.assertRaises((KeyboardInterrupt, OSError)):
                            self.promote()
                        self.assertUntouched()
        self.assertTrue(self.promote()["promoted"])
        self.assertPromoted()

    def crash(self, after_moves):
        """A killed process: nothing runs after the given number of moves, not even the rollback."""
        code = ("import sys, os\nfrom pathlib import Path\nsys.path.insert(0, sys.argv[4])\n"
                "from tests.support import config\nfrom uvle.library import promote as pm\n"
                "real, n = pm._move, [0]\n"
                "def move(a, b):\n    real(a, b); n[0] += 1\n    if n[0] == int(sys.argv[3]): os._exit(9)\n"
                "pm._move = move\npm.promote(config(learning__visual_group_max_frames=5, "
                "learning__max_followup_calls=2), Path(sys.argv[1]), 'test-pilot', sys.argv[2], confirmed=True)\n")
        here = Path(__file__).resolve().parent.parent
        done = subprocess.run([sys.executable, "-c", code, str(self.root), self.target, str(after_moves), str(here)],
                              cwd=here, timeout=120, capture_output=True)
        self.assertEqual(done.returncode, 9, done.stderr.decode("utf-8", "replace"))

    def test_killed_after_the_first_move(self):
        self.crash(1)
        self.assertNotIn(self.target, self.names())
        with self.assertRaises(WorkspaceError) as ctx:
            Workspace.open(PILOT, self.cfg, self.root)                        # stays closed until recovered
        self.assertIn("promotion-recover", str(ctx.exception))
        with self.assertRaises((pm.PromotionError, WorkspaceError)):
            self.promote()
        plan = self.recover()
        self.assertEqual((plan["action"], plan["recovered"]), ("restore", False))
        self.assertNotIn(self.target, self.names())                           # a plan moves nothing
        self.assertEqual(self.recover(confirmed=True)["state"], "rolled_back")
        self.assertUntouched()

    def test_killed_after_the_second_move(self):
        self.crash(2)
        self.assertEqual(self.recover()["action"], "finish")
        self.assertEqual(self.recover(confirmed=True)["state"], "completed")
        self.assertPromoted()
        self.assertEqual(self.recover(confirmed=True)["state"], "nothing_to_recover")
        self.assertPromoted()

    def test_metadata_failure_is_finished_by_recovery(self):
        steps = ("_mark_target_file", "_mark_target_database", "_mark_archive_file")
        with mock.patch.object(pm, steps[0], side_effect=OSError(28, "disk full")):
            with self.assertRaises(pm.PromotionError) as ctx:
                self.promote()
        self.assertIn("promotion-recover", str(ctx.exception))
        for step in steps[1:]:                                                # each attempt gets one step further
            with mock.patch.object(pm, step, side_effect=OSError(28, "disk full")):
                with self.assertRaises(pm.PromotionError):
                    self.recover(confirmed=True)
        with mock.patch.object(pm, steps[2], side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.recover(confirmed=True)
        self.assertEqual(self.recover(confirmed=True)["state"], "completed")
        self.assertPromoted()

    def test_journal_write_failures(self):
        real = pm._write_json
        for number in range(1, 6):
            count = [0]

            def write(path, data):
                if path.parent.name == pm.JOURNALS:
                    count[0] += 1
                    if count[0] == number:
                        raise OSError(28, "disk full")
                real(path, data)
            with self.subTest(write=number), mock.patch.object(pm, "_write_json", write):
                try:
                    done = self.promote()["promoted"]
                except (OSError, pm.PromotionError):
                    done = False
            if done or PILOT not in self.names():
                break
            self.recover(confirmed=True)
            self.assertUntouched()
        self.assertIn(self.recover(confirmed=True)["state"], ("completed", "nothing_to_recover"))
        self.assertPromoted()
        self.assertGreater(number, 2)

    def test_an_unclear_state_is_left_to_the_owner(self):
        self.crash(1)
        archive = next(n for n in self.names() if "superseded" in n)
        self.sql("UPDATE collections SET name='changed outside UVLE'", ws=archive)
        names = self.names()
        for _ in range(2):
            res = self.recover(confirmed=True)
            self.assertEqual((res["state"], res["recovered"]), ("owner_decision_required", False))
            self.assertEqual({c["name"] for c in res["copies"] if c["exists"]}, set(names))
            self.assertEqual(self.names(), names)
        with self.assertRaises(pm.PromotionError):
            self.recover(confirmed=True, keep_current=True)                   # a note is needed
        self.assertEqual(self.recover(confirmed=True, keep_current=True, note="I checked both copies")["state"],
                         "resolved_by_owner")
        self.assertEqual(self.names(), names)                                 # directories were not touched

    def test_a_recreated_target_is_never_overwritten(self):
        self.crash(1)
        (self.base / self.target).mkdir()
        res = self.recover(confirmed=True)
        self.assertEqual(res["state"], "owner_decision_required")
        self.assertEqual(len(self.names()), 3)

    def test_change_during_the_replacement_is_detected_and_rolled_back(self):
        real, count = pm._move, [0]

        def move(src, dst):
            real(src, dst)
            count[0] += 1
            if count[0] == 1:                                                 # a program that ignores UVLE's locks
                self.sql("UPDATE collections SET name='late'", ws=dst.name)
        with mock.patch.object(pm, "_move", move):
            res = self.promote()
        self.assertFalse(res["promoted"])
        self.assertIn("changed", " ".join(res["problems"]))
        self.assertEqual(self.names(), sorted([PILOT, self.target]))
        self.assertEqual(self.sql("SELECT name FROM collections", ws=self.target), [("late",)])   # the change is kept

    def test_archive_name_of_a_long_workspace_name(self):
        name = "w" * 64
        self.assertNotEqual(pm._archive_name(name, "20260101t000000"), name)
        self.assertLessEqual(len(pm._archive_name(name, "20260101t000000")), 64)


@needs_ffmpeg
class CoordinationTests(_PromotionCase):
    def setUp(self):
        super().setUp()
        self.pilot()

    def test_an_open_workspace_refuses_promotion(self):
        for name in (PILOT, self.target):
            for view in (False, True):
                ws = Workspace.open(name, self.cfg, self.root, view=view)
                with self.subTest(name=name, view=view), self.assertRaises(pm.PromotionError):
                    self.promote()
                ws.close()
        self.assertEqual(self.names(), sorted([PILOT, self.target]))

    def test_nothing_can_open_either_workspace_during_promotion(self):
        seen = []
        real = pm._move

        def move(src, dst):
            for name in (PILOT, self.target):
                for attempt in (lambda n=name: Workspace.open(n, self.cfg, self.root),
                                lambda n=name: clone_workspace(n, "copy-now", self.cfg, self.root)):
                    try:
                        attempt()
                    except WorkspaceError as exc:
                        seen.append(str(exc))
            real(src, dst)
        with mock.patch.object(pm, "_move", move):
            self.assertTrue(self.promote()["promoted"])
        self.assertEqual(len(seen), 8)
        self.assertTrue(all("promot" in s or "no workspace" in s for s in seen), seen)

    def test_another_process_is_seen(self):
        code = ("import sys\nfrom pathlib import Path\nsys.path.insert(0, sys.argv[3])\nfrom tests.support import config\n"
                "from uvle.workspace import Workspace\nws = Workspace.open(sys.argv[2], config(), Path(sys.argv[1]))\n"
                "print('open', flush=True)\nsys.stdin.readline()\nws.close()\n")
        here = Path(__file__).resolve().parent.parent
        child = subprocess.Popen([sys.executable, "-c", code, str(self.root), self.target, str(here)], cwd=here,
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        killer = threading.Timer(60, child.kill)
        killer.start()
        try:
            self.assertEqual(child.stdout.readline().strip(), b"open")
            with self.assertRaises(pm.PromotionError):
                self.promote()
        finally:
            child.communicate(b"\n", timeout=30)
            killer.cancel()
        self.assertTrue(self.promote()["promoted"])

    def test_workspaces_can_be_open_several_times(self):
        many = [Workspace.open(self.target, self.cfg, self.root, view=True) for _ in range(5)]
        for ws in many:
            ws.close()
        self.assertTrue(self.check()["ok"])

    def test_two_promotions_cannot_run_together(self):
        real = pm._move

        def move(src, dst):
            with self.assertRaises(pm.PromotionError):
                self.promote()
            with self.assertRaises(pm.PromotionError):
                self.recover(confirmed=True)
            real(src, dst)
        with mock.patch.object(pm, "_move", move):
            self.assertTrue(self.promote()["promoted"])

    def test_cli(self):
        from uvle.cli import main
        import contextlib
        import io
        toml = self.root / "uvle.toml"
        toml.write_text("[learning]\nvisual_group_max_frames = 5\nmax_followup_calls = 2\n", "utf-8")

        def run(*args):
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                code = main(["--project-root", str(self.root), *args])
            return code, out.getvalue()
        code, text = run("workspace", "promote", PILOT, "--into", self.target)
        self.assertEqual(code, 0, text)
        self.assertEqual(run("workspace", "promotion-recover")[0], 0)
        self.sql("UPDATE learning_stages SET status='interrupted' WHERE stage_key='comprehension'")
        self.assertEqual(run("workspace", "promote", PILOT, "--into", self.target, "--yes")[0], 4)
        code, text = run("workspace", "technical-transfer", PILOT, "--into", self.target)
        self.assertEqual(code, 0, text)
        self.assertIn("not learned", text)
        self.assertEqual(self.names(), sorted([PILOT, self.target]))


if __name__ == "__main__":
    unittest.main()
