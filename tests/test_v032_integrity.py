"""V0.3.2 final integrity verification: regression tests for the defects found in the concurrency and review audit,
plus the ADR-030 amendments (model provenance, duplicate heuristic, acceptance staleness) and ADR-032 eligibility.
FakeLearner only; no real Claude Code process can start (tests/__init__.py)."""
from __future__ import annotations

import json
import unittest
from pathlib import Path

from tests.support import needs_ffmpeg
from tests.test_learning import FakeLearner, stream
from tests.test_v032_session import _SessionCase
from uvle.ai import provenance
from uvle.ai.runner import AIBusy, ClaudeCodeRunner
from uvle.collection import acceptance, planner, review
from uvle.learning import adjudication
from uvle.session import budget, model, scheduler
from uvle.session.model import SessionError
from uvle.util.filelock import FileLock, LockHeld, ai_lock_path, held, session_lock_path


class _OtherProcess:
    """Holds a lock through its own OS handle, as another process would (msvcrt and flock both refuse a second
    handle), without going through this process's re-entrant registry."""

    def __init__(self, path: Path):
        self.lock = FileLock(path)

    def __enter__(self):
        self.lock.acquire()
        return self

    def __exit__(self, *exc):
        self.lock.release()


class ReentrantLockTests(unittest.TestCase):
    def test_reentrant_in_process_and_exclusive_across_handles(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "locks" / "ai-invocation.lock"
            with held(path):
                with held(path):                   # nested hold in the same process (session -> runner)
                    with self.assertRaises(LockHeld):
                        FileLock(path).acquire()   # any other handle is refused
                with self.assertRaises(LockHeld):
                    FileLock(path).acquire()       # still held by the outer hold
            FileLock(path).acquire().release()     # released after the outer hold ends
            with _OtherProcess(path), self.assertRaises(LockHeld):
                with held(path):
                    pass


@needs_ffmpeg
class ConcurrencyTests(_SessionCase):
    EPISODES = 1

    def test_call_refused_while_another_process_makes_calls(self):
        runner = self.make_runner(5)
        run_id = self.ws.store.start_run("t", "fp", "v")
        before = self.ws.store.one("SELECT COUNT(*) FROM ai_calls")[0]
        with _OtherProcess(ai_lock_path(self.ws.store.path)), self.assertRaises(AIBusy):
            runner.call(task_id="learn-x-visual-g01-00000000", run_id=run_id, prompt="p",
                        schema={"type": "object", "properties": {}, "required": [], "additionalProperties": False},
                        cwd=self.ws.root)
        self.assertEqual(self.ws.store.one("SELECT COUNT(*) FROM ai_calls")[0], before)   # nothing recorded
        self.assertEqual(self.fake.calls, [])                                               # nothing started

    def test_session_refused_while_another_process_makes_calls(self):
        sid = self.approved()
        with _OtherProcess(ai_lock_path(self.ws.store.path)), self.assertRaises(SessionError) as ctx:
            self.run_(sid)
        self.assertIn("sequential", str(ctx.exception))
        self.assertEqual(model.load(self.ws.store, sid)["state"], "APPROVED")   # unchanged, no confirmation used
        self.assertEqual(budget.usage(self.ws.store, sid)["calls_consumed"], 0)
        self.assertEqual(self.fake.calls, [])

    def test_two_sessions_never_duplicate_a_completed_task(self):
        a, b = self.approved(), self.approved()
        self.assertEqual(self.run_(a)["state"], "COMPLETED")
        n = len(self.fake.calls)
        out = self.run_(b)
        self.assertEqual(len(self.fake.calls), n)                  # nothing re-run
        self.assertEqual(out["episodes"][0]["skip"], "already_learned")
        self.assertEqual(budget.usage(self.ws.store, b)["calls_consumed"], 0)

    def test_session_releases_the_ai_lock(self):
        self.run_(self.approved())
        FileLock(ai_lock_path(self.ws.store.path)).acquire().release()

    def test_stale_lock_file_does_not_block_recovery(self):
        sid = self.approved()
        path = session_lock_path(self.ws.store.path, sid)
        FileLock(path).acquire().release()                  # a lock file left behind by an ended process
        self.assertTrue(path.is_file())
        with self.ws.store.transaction():
            self.ws.store.conn.execute("UPDATE learning_sessions SET state='RUNNING' WHERE id=?", (sid,))
        self.ws = self.reopen(self.ws)
        self.assertEqual(model.load(self.ws.store, sid)["state"], "INTERRUPTED")

    def test_reserved_and_attempted_are_distinguished_and_unknown_stays_charged(self):
        sid = self.approved(retries=1)
        b = model.load(self.ws.store, sid)["manifest"]["budgets"]
        with self.ws.store.transaction():
            self.ws.store.conn.execute("UPDATE learning_sessions SET state='RUNNING' WHERE id=?", (sid,))
        never_started = budget.reserve(self.ws.store, sid, b, episode_id=self.eps[0], task_id="t-a", purpose="task",
                                       estimate_={})
        launched = budget.reserve(self.ws.store, sid, b, episode_id=self.eps[0], task_id="t-b", purpose="task",
                                  estimate_={})
        budget.mark(self.ws.store, launched, "attempted")
        self.ws = self.reopen(self.ws)
        states = dict(self.ws.store.query("SELECT id, state FROM session_invocations WHERE session_id=?", (sid,)))
        self.assertEqual((states[never_started], states[launched]), ("released", "unknown"))
        self.assertEqual(budget.usage(self.ws.store, sid)["calls_consumed"], 1)
        scheduler.recover(self.ws, sid, 2, "skip_task", confirmed=True)
        self.assertEqual(budget.usage(self.ws.store, sid)["calls_consumed"], 1)      # still charged after resolution

    def test_usage_limit_never_loops(self):
        self.fake = FakeLearner(usage_limit_on=1)
        sid = self.approved()
        self.assertEqual(self.run_(sid)["state"], "USAGE_LIMIT")
        self.assertEqual(len(self.fake.calls), 1)
        with self.assertRaises(SessionError):          # resuming needs a new explicit confirmation
            scheduler.execute(self.ws, sid, confirmed=False, resume=True, make_runner=self.make_runner)
        self.assertEqual(len(self.fake.calls), 1)


@needs_ffmpeg
class StaleDecisionTests(_SessionCase):
    EPISODES = 1

    def _reject_stage(self, at: str):
        ep = self.eps[0]
        key = self.ws.store.one("SELECT stage_key FROM learning_stages WHERE episode_id=? ORDER BY stage_key LIMIT 1",
                                (ep,))["stage_key"]
        with self.ws.store.transaction():
            self.ws.store.conn.execute("UPDATE learning_stages SET status='rejected', updated_at=?, detail_json=? "
                                       "WHERE episode_id=? AND stage_key=?",
                                       (at, json.dumps({"error": "schema validation failed"}), ep, key))
        review.sync(self.ws, ep, summary=planner.summarise_episode(self.ws, ep))
        return review.item_id("invalid_task_output", ep, "stage", key)

    def test_decision_on_one_failed_attempt_never_covers_a_later_one(self):
        self.run_(self.approved())
        ep = self.eps[0]
        iid = self._reject_stage("2026-01-01T00:00:00.000+00:00")
        review.decide(self.ws.store, iid, "acknowledge_failure", note="seen", confirmed=True)
        self.assertNotIn(iid, {b["id"] for b in review.blocking(self.ws.store, ep)})
        self._reject_stage("2026-01-02T00:00:00.000+00:00")          # a new failed attempt of the same stage
        self.assertIn(iid, {b["id"] for b in review.blocking(self.ws.store, ep)})
        kinds = [e["kind"] for e in review.history(self.ws.store, iid)]
        self.assertEqual(kinds[-1], "reopened_subject_changed")
        self.assertIn("decided", kinds)                               # the old decision stays in history

    def test_stale_adjudication_is_not_linked_and_changed_record_reopens(self):
        self.run_(self.approved())
        ep = self.eps[0]
        store = self.ws.store
        rec = store.one("SELECT * FROM knowledge_records WHERE episode_id=? ORDER BY id LIMIT 1", (ep,))
        with store.transaction():
            store.conn.execute("UPDATE knowledge_records SET validation_status='flagged' WHERE id=?", (rec["id"],))
        rec = store.one("SELECT * FROM knowledge_records WHERE id=?", (rec["id"],))
        self.ws.path("reports").mkdir(parents=True, exist_ok=True)
        adjudication.record(store, ep, {"adjudication_set": "SET-1", "method": "synthetic", "approval": "test",
                                        "decisions": [{"kind": "knowledge_record", "subject": rec["id"],
                                                       "decision": "keep_flagged",
                                                       "subject_sha256": adjudication.record_digest(rec)}]})
        review.sync(self.ws, ep, summary=planner.summarise_episode(self.ws, ep))
        iid = review.item_id("flagged_knowledge", ep, "knowledge_record", rec["id"])
        self.assertEqual(store.one("SELECT state FROM review_items WHERE id=?", (iid,))["state"], "decided")
        with store.transaction():                                     # the record changes after the decision
            store.conn.execute("UPDATE knowledge_records SET record_json=? WHERE id=?",
                               (json.dumps(json.loads(rec["record_json"]) | {"note": "changed"}), rec["id"]))
        review.sync(self.ws, ep, summary=planner.summarise_episode(self.ws, ep))
        self.assertEqual(store.one("SELECT state FROM review_items WHERE id=?", (iid,))["state"], "open")
        open_classes = {i["class"] for i in review.items(store, episode_ids=[ep])}
        self.assertIn("stale_adjudication", open_classes)
        self.assertNotIn(rec["id"], review.eligibility(store, ep, True)["eligible"])


@needs_ffmpeg
class EligibilityAndAcceptanceTests(_SessionCase):
    EPISODES = 1

    def test_flagged_or_rejected_knowledge_never_eligible_even_when_accepted(self):
        self.run_(self.approved())
        ep, store = self.eps[0], self.ws.store
        entry = store.one("SELECT entry_id FROM collection_entry_sources WHERE episode_id=?", (ep,))["entry_id"]
        acceptance.accept(self.ws, "course", entry, confirmed=True)
        ids = [r["id"] for r in store.query("SELECT id FROM knowledge_records WHERE episode_id=? ORDER BY id", (ep,))]
        self.assertGreaterEqual(len(ids), 2)
        with store.transaction():
            store.conn.execute("UPDATE knowledge_records SET validation_status='flagged' WHERE id=?", (ids[0],))
            store.conn.execute("UPDATE knowledge_records SET validation_status='rejected' WHERE id=?", (ids[1],))
        elig = review.eligibility(store, ep, True)
        self.assertNotIn(ids[0], elig["eligible"])
        self.assertNotIn(ids[1], elig["eligible"])

    def test_acceptance_stale_when_a_learning_dependency_changes(self):
        self.run_(self.approved())
        ep, store = self.eps[0], self.ws.store
        entry = store.one("SELECT entry_id FROM collection_entry_sources WHERE episode_id=?", (ep,))["entry_id"]
        acceptance.accept(self.ws, "course", entry, confirmed=True)
        self.assertEqual(planner.plan(self.ws, "course")["counts"]["accepted"], 1)
        with store.transaction():               # a knowledge record changes status without touching updated_at
            store.conn.execute("UPDATE knowledge_records SET validation_status='flagged' WHERE id=(SELECT id FROM "
                               "knowledge_records WHERE episode_id=? AND validation_status='supported' LIMIT 1)",
                               (ep,))
        # The cheap token trusts updated_at (documented); the independent check catches the change.
        self.assertEqual(planner.plan(self.ws, "course", verify=True)["counts"]["accepted"], 0)
        with store.transaction():               # as revalidation writes it: updated_at advances
            store.conn.execute("UPDATE knowledge_records SET updated_at='2099-01-01T00:00:00.000+00:00' WHERE "
                               "episode_id=? AND validation_status='flagged'", (ep,))
        self.assertEqual(planner.plan(self.ws, "course")["counts"]["accepted"], 0)

    def test_acceptance_stale_after_stage_becomes_stale(self):
        self.run_(self.approved())
        ep, store = self.eps[0], self.ws.store
        entry = store.one("SELECT entry_id FROM collection_entry_sources WHERE episode_id=?", (ep,))["entry_id"]
        acceptance.accept(self.ws, "course", entry, confirmed=True)
        with store.transaction():               # e.g. a prompt-version bump marks a stored stage stale
            store.conn.execute("UPDATE learning_stages SET status='stale' WHERE episode_id=? AND stage_key=(SELECT "
                               "MIN(stage_key) FROM learning_stages WHERE episode_id=?)", (ep, ep))
        plan = planner.plan(self.ws, "course")
        self.assertEqual(plan["counts"]["accepted"], 0)


@needs_ffmpeg
class DuplicateHeuristicTests(_SessionCase):
    EPISODES = 2

    def test_possible_duplicate_never_skips_learning(self):
        from uvle.util import synth_collection as sc
        from uvle.collection import manifest as cm
        dup = sc.clone_episode(self.ws, self.episode, 99, verified=True, distinct=False)
        twin = sc.clone_episode(self.ws, self.episode, 98, verified=True, distinct=False)
        cm.add(self.ws.store, self.col["id"], [dup, twin])
        sid = self.approved(calls=60)
        out = self.run_(sid)
        rows = {r["episode_id"]: r for r in out["episodes"]}
        self.assertTrue(rows[dup]["calls"] > 0 and rows[twin]["calls"] > 0)    # both learned in full
        items = [i for i in review.items(self.ws.store, episode_ids=[dup]) if i["class"] ==
                 "possible_duplicate_content"]
        self.assertTrue(items)
        self.assertFalse(any(i["blocking"] for i in items))
        self.assertIn("heuristic", items[0]["detail"]["method"])


@needs_ffmpeg
class ModelProvenanceTests(_SessionCase):
    EPISODES = 1

    def test_requested_and_reported_models_are_recorded(self):
        real = self.fake

        def with_models(args, **kw):
            res = real(args, **kw)
            if args[1:3] == ["auth", "status"]:
                return res
            lines = res.stdout.decode().splitlines()
            final = json.loads(lines[-1])
            final["modelUsage"] = {"model-b": {"outputTokens": 3}, "model-a": {"outputTokens": 9}}
            lines[-1] = json.dumps(final)
            return type(res)(res.returncode, "\n".join(lines).encode(), res.stderr, res.stats)

        self.fake = with_models
        self.run_(self.approved())
        row = self.ws.store.one("SELECT task_id, usage_json FROM ai_calls WHERE outcome='complete' LIMIT 1")
        p = provenance.from_usage_json(row["usage_json"])
        self.assertEqual(p, {"requested": "cli_default", "reported": ["model-a", "model-b"]})
        ep = planner.summarise_episode(self.ws, self.eps[0])["models"]
        self.assertEqual(list(ep["reported_model_sets"]), ["model-a+model-b"])
        self.assertEqual(provenance.for_task(self.ws.store, row["task_id"])["reported"], ["model-a", "model-b"])

    def test_missing_identity_is_unknown_and_legacy_rows_fall_back(self):
        self.assertEqual(provenance.from_usage_json(json.dumps({"usage": {"usage": {}}})),
                         {"requested": "unknown", "reported": "unknown"})
        legacy = json.dumps({"usage": {"modelUsage": {"m1": {}}}})
        self.assertEqual(provenance.from_usage_json(legacy), {"requested": "unknown", "reported": ["m1"]})
        self.run_(self.approved())                   # FakeLearner reports no modelUsage
        ep = planner.summarise_episode(self.ws, self.eps[0])["models"]
        self.assertEqual(ep["reported_model_sets"], {})
        self.assertGreater(ep["calls_with_unknown_model"], 0)

    def test_model_change_does_not_invalidate_learning(self):
        self.run_(self.approved())
        before = planner.summarise_episode(self.ws, self.eps[0])["learning_fingerprint"]
        with self.ws.store.transaction():
            for r in self.ws.store.query("SELECT id, usage_json FROM ai_calls"):
                meta = json.loads(r["usage_json"] or "{}") | {"models_reported": ["other-model"]}
                self.ws.store.conn.execute("UPDATE ai_calls SET usage_json=? WHERE id=?", (json.dumps(meta), r["id"]))
        self.assertEqual(planner.summarise_episode(self.ws, self.eps[0])["learning_fingerprint"], before)


if __name__ == "__main__":
    unittest.main()
