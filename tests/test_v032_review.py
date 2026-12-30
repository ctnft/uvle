"""V0.3.2 review queue and session security stops (FakeLearner only; decisions are recorded only with confirmation)."""
from __future__ import annotations

import unittest

from tests.support import needs_ffmpeg
from tests.test_learning import FakeLearner, _LessonCase, stream
from uvle.ai.runner import ClaudeCodeRunner
from uvle.collection import manifest as cm
from uvle.collection import planner, review
from uvle.collection.review import ReviewError
from uvle.session import model, scheduler
from uvle.transcript import revisions as rv
from uvle.util import synth_collection as sc


class _OutsideReader(FakeLearner):
    """Simulates a model that opened a file outside its task directory."""

    def visual(self, pkg, cwd):
        res = super().visual(pkg, cwd)
        extra = stream(None, [cwd.parent / "elsewhere.txt"]).stdout.decode().splitlines()[1]
        lines = res.stdout.decode().splitlines()
        lines.insert(1, extra)
        return type(res)(res.returncode, "\n".join(lines).encode(), res.stderr, res.stats)


class _Base(_LessonCase):
    def setUp(self):
        super().setUp()
        self.col = cm.create(self.ws.store, "course")
        cm.add(self.ws.store, self.col["id"], [self.episode])

    def sync(self):
        return review.sync(self.ws, self.episode, summary=planner.summarise_episode(self.ws, self.episode),
                           collection_id=self.col["id"])

    def classes(self, states=("open",)):
        return {i["class"]: i for i in review.items(self.ws.store, episode_ids=[self.episode], states=states)}

    def session(self, fake, **budgets):
        def make_runner(cap):
            r = ClaudeCodeRunner(self.ws.store, "claude", 60, "", cap, env={"PATH": "x"}, run_fn=fake)
            r.executable = "claude"
            return r
        sid = model.create(self.ws, model.build_manifest(self.ws, "course", entries=None,
                                                         budgets={"calls": 30, **budgets},
                                                         operations=list(model.OPERATIONS), expires_in_hours=1))
        model.approve(self.ws, sid, confirmed=True)
        return sid, scheduler.execute(self.ws, sid, confirmed=True, resume=False, make_runner=make_runner)


@needs_ffmpeg
class ReviewQueueTests(_Base):
    def test_unverified_transcript_blocks_and_clears_only_by_the_real_action(self):
        self.sync()
        item = self.classes()["transcript_not_verified"]
        self.assertTrue(item["blocking"])
        with self.assertRaises(ReviewError):                     # not decidable: verification is the action
            review.decide(self.ws.store, item["id"], "acknowledged", note="x", confirmed=True)
        self.sync()
        self.assertIn("transcript_not_verified", self.classes())   # never downgraded by a re-sync
        self.verify()                                            # the user's verification (test fixture)
        self.sync()
        self.assertNotIn("transcript_not_verified", self.classes())
        hist = [h["kind"] for h in review.history(self.ws.store, item["id"])]
        self.assertEqual(hist, ["raised", "condition_cleared"])

    def test_session_never_verifies_and_runs_visual_only(self):
        fake = FakeLearner()
        sid, out = self.session(fake)
        self.assertEqual(rv.current_revision(self.ws.store, self.episode).review_state, "RAW")
        self.assertTrue(fake.calls)
        tasks = [r[0] for r in self.ws.store.query("SELECT task_id FROM session_invocations WHERE session_id=?",
                                                   (sid,))]
        self.assertTrue(all("-visual-" in t for t in tasks), tasks)
        self.assertEqual(out["state"], "REVIEW_REQUIRED")
        self.assertIn("transcript_not_verified", self.classes())
        self.assertEqual(self.ws.store.one("SELECT COUNT(*) FROM human_adjudications")[0], 0)

    def test_decisions_need_confirmation_and_are_append_only(self):
        twin = sc.clone_episode(self.ws, self.episode, 1, distinct=False)     # same frame bytes
        cm.add(self.ws.store, self.col["id"], [twin])
        review.sync(self.ws, twin, summary=planner.summarise_episode(self.ws, twin), collection_id=self.col["id"])
        it = next(i for i in review.items(self.ws.store, episode_ids=[twin])
                  if i["class"] == "possible_duplicate_content")
        self.assertFalse(it["blocking"])
        with self.assertRaises(ReviewError):
            review.decide(self.ws.store, it["id"], "distinct_episodes", note="n", confirmed=False)
        with self.assertRaises(ReviewError):
            review.decide(self.ws.store, it["id"], "not-a-decision", note="n", confirmed=True)
        review.decide(self.ws.store, it["id"], "distinct_episodes", note="re-recorded lesson", confirmed=True)
        review.sync(self.ws, twin, summary=planner.summarise_episode(self.ws, twin), collection_id=self.col["id"])
        self.assertEqual([h["kind"] for h in review.history(self.ws.store, it["id"])], ["raised", "decided"])

    def test_blocking_class_policy_is_fixed(self):
        blocking = {k for k, v in review.CLASSES.items() if v.blocking}
        self.assertTrue({"security_violation", "unknown_invocation_outcome", "transcript_not_verified",
                         "critical_coverage_gap", "evidence_integrity_failure"} <= blocking)
        for k in ("transcript_not_verified", "critical_coverage_gap", "unknown_invocation_outcome",
                  "evidence_integrity_failure"):
            self.assertEqual(review.CLASSES[k].decisions, (), k)   # only the real action resolves them


@needs_ffmpeg
class SessionSecurityTests(_Base):
    def test_read_outside_task_dir_stops_the_session(self):
        self.verify()
        fake = _OutsideReader()
        sid, out = self.session(fake)
        self.assertEqual(out["state"], "REVIEW_REQUIRED", out)
        self.assertEqual(len(fake.calls), 1)                     # stopped before a second call
        item = self.classes()["security_violation"]
        self.assertTrue(item["blocking"])
        self.assertEqual(item["detail"]["session_id"], sid)
        def no_runner(cap):
            raise AssertionError("no runner may be built while a session-scope item is open")

        again = scheduler.execute(self.ws, sid, confirmed=True, resume=True, make_runner=no_runner)
        self.assertEqual(again["state"], "REVIEW_REQUIRED")
        self.assertEqual(again["episodes"][0]["skip"], "session_blocked")
        self.assertEqual(len(fake.calls), 1)
        review.decide(self.ws.store, item["id"], "investigated", note="checked", confirmed=True)
        self.assertNotIn("security_violation", [b["class"] for b in review.blocking(self.ws.store, self.episode)])


if __name__ == "__main__":
    unittest.main()
