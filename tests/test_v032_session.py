"""V0.3.2 budget-bounded sessions (ADR-026): authorisation, state machine, budgets, recovery. FakeLearner only."""
from __future__ import annotations

import json
import unittest

from tests.support import needs_ffmpeg
from tests.test_learning import FakeLearner, _LessonCase

from uvle.ai.runner import ClaudeCodeRunner
from uvle.collection import manifest as cm
from uvle.collection import review
from uvle.session import budget, model, scheduler
from uvle.session.model import SessionError
from uvle.util import synth_collection as sc
from uvle.util.filelock import FileLock, is_held, session_lock_path


class _SessionCase(_LessonCase):
    EPISODES = 2

    def setUp(self):
        super().setUp()
        self.verify()
        self.eps = [sc.clone_episode(self.ws, self.episode, i + 1, verified=True) for i in range(self.EPISODES)]
        self.col = cm.create(self.ws.store, "course")
        cm.add(self.ws.store, self.col["id"], self.eps)
        self.fake = FakeLearner()

    def make_runner(self, cap):
        r = ClaudeCodeRunner(self.ws.store, "claude", 60, "", cap, env={"PATH": "x"}, run_fn=self.fake)
        r.executable = "claude"
        return r

    def session(self, calls=30, ops=("visual", "synthesis", "comprehension", "followup"), hours=2.0, **budgets):
        m = model.build_manifest(self.ws, "course", entries=None, budgets={"calls": calls, **budgets},
                                 operations=list(ops), expires_in_hours=hours)
        return model.create(self.ws, m)

    def approved(self, **kw):
        sid = self.session(**kw)
        model.approve(self.ws, sid, confirmed=True)
        return sid

    def run_(self, sid, resume=False):
        return scheduler.execute(self.ws, sid, confirmed=True, resume=resume, make_runner=self.make_runner)


@needs_ffmpeg
class AuthorisationTests(_SessionCase):
    def test_plan_is_not_authorisation(self):
        sid = self.session()
        self.assertEqual(model.load(self.ws.store, sid)["state"], "PLANNED")
        with self.assertRaises(SessionError):
            self.run_(sid)
        self.assertEqual(self.fake.calls, [])

    def test_approve_requires_yes_and_run_requires_yes(self):
        sid = self.session()
        with self.assertRaises(SessionError):
            model.approve(self.ws, sid, confirmed=False)
        model.approve(self.ws, sid, confirmed=True)
        with self.assertRaises(SessionError):
            scheduler.execute(self.ws, sid, confirmed=False, resume=False, make_runner=self.make_runner)
        self.assertEqual(self.fake.calls, [])
        kinds = [a["kind"] for a in model.approvals(self.ws.store, sid)]
        self.assertEqual(kinds, ["approval"])

    def test_runs_and_records_provenance(self):
        sid = self.approved()
        out = self.run_(sid)
        self.assertEqual(out["state"], "COMPLETED", out)
        self.assertTrue(all(r["learning_complete"] for r in out["episodes"]))
        u = budget.usage(self.ws.store, sid)
        self.assertEqual(u["invocations"]["completed"], len(self.fake.calls))
        self.assertEqual(u["calls_consumed"], len(self.fake.calls))
        linked = self.ws.store.one("SELECT COUNT(*) FROM ai_calls WHERE learning_session_id=?", (sid,))[0]
        self.assertEqual(linked, len(self.fake.calls))
        self.assertEqual([a["kind"] for a in model.approvals(self.ws.store, sid)],
                         ["approval", "execution_confirmation"])
        with self.assertRaises(SessionError):          # completed: terminal
            self.run_(sid, resume=True)

    def test_expired_session_refuses(self):
        sid = self.approved()
        with self.ws.store.transaction():
            m = model.load(self.ws.store, sid)["manifest"]
            m["expires_at"] = "2000-01-01T00:00:00.000+00:00"
            self.ws.store.conn.execute("UPDATE learning_sessions SET manifest_json=? WHERE id=?",
                                       (json.dumps(m), sid))
        with self.assertRaises(SessionError):
            self.run_(sid)
        self.assertEqual(model.load(self.ws.store, sid)["state"], "EXPIRED")
        self.assertEqual(self.fake.calls, [])

    def test_changed_transcript_voids_authorisation(self):
        sid = self.approved()
        from uvle.transcript import revisions as rv
        ep = self.eps[0]
        rev = rv.current_revision(self.ws.store, ep)
        with self.ws.store.transaction():   # simulate a new revision having been created by the user
            self.ws.store.conn.execute("UPDATE transcript_revisions SET sha256='0'||sha256 WHERE episode_id=? AND "
                                       "revision=?", (ep, rev.revision))
        with self.assertRaises(SessionError):
            self.run_(sid)
        self.assertEqual(model.load(self.ws.store, sid)["state"], "VOID")
        self.assertEqual(self.fake.calls, [])

    def test_changed_learning_config_voids(self):
        sid = self.approved()
        from tests.support import config
        self.ws.config = config(learning__visual_group_max_frames=4, learning__max_followup_calls=2)
        with self.assertRaises(SessionError):
            self.run_(sid)
        self.assertEqual(model.load(self.ws.store, sid)["state"], "VOID")

    def test_ceilings_and_depth(self):
        with self.assertRaises(SessionError):
            self.session(calls=10_000)
        with self.assertRaises(SessionError):
            self.session(hours=1000)
        from uvle.collection import depth
        depth.set_level(self.ws.store, self.col, 2, reason="test")
        with self.assertRaises(SessionError):
            self.session()


@needs_ffmpeg
class BudgetTests(_SessionCase):
    def test_call_budget_stops_and_never_resets(self):
        sid = self.approved(calls=2)
        out = self.run_(sid)
        self.assertEqual(out["state"], "BUDGET_EXHAUSTED", out)
        self.assertEqual(len(self.fake.calls), 2)
        with self.assertRaises(SessionError):
            self.run_(sid, resume=True)
        ws = self.reopen(self.ws)
        self.ws = ws
        self.assertEqual(budget.usage(ws.store, sid)["calls_consumed"], 2)
        model.extend(ws, sid, add={"calls": 40}, confirmed=True)
        self.assertEqual(model.load(ws.store, sid)["state"], "APPROVED")
        out = self.run_(sid)
        self.assertEqual(out["state"], "COMPLETED", out)
        self.assertEqual(budget.usage(ws.store, sid)["calls_consumed"], len(self.fake.calls))
        revs = ws.store.query("SELECT revision FROM session_manifests WHERE session_id=?", (sid,))
        self.assertEqual([r[0] for r in revs], [1, 2])

    def test_estimated_token_limit_refuses_before_call(self):
        sid = self.approved(tokens={"policy": "estimated_limit", "output_tokens": 10})
        out = self.run_(sid)
        self.assertEqual(out["state"], "BUDGET_EXHAUSTED")
        self.assertEqual(self.fake.calls, [])

    def test_operations_filter(self):
        sid = self.approved(ops=("visual",))
        out = self.run_(sid)
        tasks = [r["task_id"] for r in self.ws.store.query("SELECT task_id FROM session_invocations WHERE "
                                                             "session_id=?", (sid,))]
        self.assertTrue(tasks)
        self.assertTrue(all("-visual-" in t for t in tasks))
        self.assertEqual(out["state"], "REVIEW_REQUIRED")


@needs_ffmpeg
class RecoveryTests(_SessionCase):
    EPISODES = 1

    def test_ctrl_c_during_call_leaves_unknown_and_blocks(self):
        sid = self.approved(retries=1)              # re-running an unknown-outcome task is a retry
        real = self.fake

        def interrupting(args, **kw):
            if args[1:3] == ["auth", "status"]:
                return real(args, **kw)
            raise KeyboardInterrupt

        self.fake = interrupting
        out = self.run_(sid)
        self.assertEqual(out["state"], "INTERRUPTED")
        u = budget.usage(self.ws.store, sid)
        self.assertEqual(u["invocations"]["unknown"], 1)
        self.assertEqual(u["calls_consumed"], 1)                # counted, never refunded
        items = review.items(self.ws.store, episode_ids=[self.eps[0]])
        self.assertIn("unknown_invocation_outcome", {i["class"] for i in items})
        self.fake = real
        with self.assertRaises(SessionError):                  # no automatic duplicate
            self.run_(sid, resume=True)
        self.assertEqual(real.calls, [])
        with self.assertRaises(SessionError):
            scheduler.recover(self.ws, sid, 1, "retry_task", confirmed=False)
        scheduler.recover(self.ws, sid, 1, "retry_task", confirmed=True)
        out = self.run_(sid, resume=True)
        self.assertEqual(out["state"], "COMPLETED", out)
        u = budget.usage(self.ws.store, sid)
        self.assertEqual(u["calls_consumed"], len(real.calls) + 1)
        self.assertEqual(u["retries_consumed"], 1)
        self.assertNotIn("unknown_invocation_outcome",
                         {i["class"] for i in review.items(self.ws.store, episode_ids=[self.eps[0]])})
        kinds = [a["kind"] for a in model.approvals(self.ws.store, sid)]
        self.assertEqual(kinds, ["approval", "execution_confirmation", "recovery_decision", "resume_confirmation"])

    def test_killed_process_recovered_on_reopen(self):
        sid = self.approved()
        with self.ws.store.transaction():
            self.ws.store.conn.execute("UPDATE learning_sessions SET state='RUNNING' WHERE id=?", (sid,))
        inv_r = budget.reserve(self.ws.store, sid, model.load(self.ws.store, sid)["manifest"]["budgets"],
                               episode_id=self.eps[0], task_id="t1", purpose="task", estimate_={})
        inv_a = budget.reserve(self.ws.store, sid, model.load(self.ws.store, sid)["manifest"]["budgets"],
                               episode_id=self.eps[0], task_id="t2", purpose="task", estimate_={})
        budget.mark(self.ws.store, inv_a, "attempted")
        self.ws = self.reopen(self.ws)
        s = model.load(self.ws.store, sid)
        self.assertEqual(s["state"], "INTERRUPTED")
        states = dict(self.ws.store.query("SELECT id, state FROM session_invocations WHERE session_id=?", (sid,)))
        self.assertEqual(states[inv_r], "released")
        self.assertEqual(states[inv_a], "unknown")

    def test_live_lock_prevents_recovery(self):
        sid = self.approved()
        with self.ws.store.transaction():
            self.ws.store.conn.execute("UPDATE learning_sessions SET state='RUNNING' WHERE id=?", (sid,))
        lock = FileLock(session_lock_path(self.ws.store.path, sid)).acquire()
        try:
            self.assertTrue(is_held(lock.path))
            self.ws = self.reopen(self.ws)
            self.assertEqual(model.load(self.ws.store, sid)["state"], "RUNNING")
        finally:
            lock.release()

    def test_usage_limit_pauses(self):
        self.fake = FakeLearner(usage_limit_on=1)
        sid = self.approved()
        out = self.run_(sid)
        self.assertEqual(out["state"], "USAGE_LIMIT")
        self.assertEqual(len(self.fake.calls), 1)

    def test_cancel_is_terminal(self):
        sid = self.approved()
        model.cancel(self.ws, sid, confirmed=True, reason="test")
        with self.assertRaises(SessionError):
            self.run_(sid)
        self.assertEqual(self.fake.calls, [])

    def test_dry_run_starts_nothing(self):
        sid = self.approved()
        rep = scheduler.dry_run(self.ws, sid)
        self.assertTrue(rep["dry_run"])
        self.assertEqual(self.fake.calls, [])
        self.assertGreater(rep["calls_minimum_estimate"], 0)
        self.assertEqual(model.load(self.ws.store, sid)["state"], "APPROVED")


if __name__ == "__main__":
    unittest.main()
