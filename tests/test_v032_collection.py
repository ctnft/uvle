"""V0.3.2 collections, dependency scopes and incremental planning (synthetic clones; FakeLearner only)."""
from __future__ import annotations

import time
import unittest

from tests.support import config, needs_ffmpeg
from tests.test_learning import FakeLearner, _LessonCase
from uvle.ai.runner import ClaudeCodeRunner
from uvle.collection import manifest as cm
from uvle.collection import planner, review, scopes
from uvle.collection.manifest import CollectionError
from uvle.config.schema import SPEC
from uvle.session import model, scheduler
from uvle.util import synth_collection as sc


class ScopeClassificationTests(unittest.TestCase):
    def test_every_config_field_is_classified(self):
        every = {(s, k) for s, fields in SPEC.items() for k in fields}
        self.assertEqual(every - scopes.classified_fields(), set(), "unclassified configuration fields")
        self.assertEqual(scopes.classified_fields() - every, set(), "classification names unknown fields")

    def test_operational_change_keeps_learning_fingerprint(self):
        a = config()
        b = config(ai__call_timeout_seconds=1234, ai__max_calls_per_run=3, security__redact_pii_in_outputs=False)
        self.assertEqual(scopes.learning_fingerprint(a), scopes.learning_fingerprint(b))
        self.assertEqual(scopes.changed_scopes(scopes.scope_fingerprints(a), scopes.scope_fingerprints(b)),
                         ["reports"])

    def test_learning_change_names_its_scope(self):
        a, b = config(), config(learning__visual_group_max_frames=7)
        self.assertNotEqual(scopes.learning_fingerprint(a), scopes.learning_fingerprint(b))
        self.assertEqual(scopes.changed_scopes(scopes.scope_fingerprints(a), scopes.scope_fingerprints(b)),
                         ["visual"])


class _Collection(_LessonCase):
    def setUp(self):
        super().setUp()
        self.verify()
        self.col = cm.create(self.ws.store, "course")
        self.summaries = []

    def clones(self, n, start=1, **kw):
        return [sc.clone_episode(self.ws, self.episode, i, verified=True, **kw) for i in range(start, start + n)]

    def counting(self, ws, ep):
        self.summaries.append(ep)
        return planner.summarise_episode(ws, ep)

    def plan(self, **kw):
        return planner.plan(self.ws, "course", summarise=self.counting, **kw)


@needs_ffmpeg
class IncrementalPlanningTests(_Collection):
    def test_adding_episode_101_recomputes_only_it(self):
        eps = self.clones(100)
        cm.add(self.ws.store, self.col["id"], eps)
        t = time.perf_counter()
        first = self.plan()
        self.assertEqual(first["incremental"]["summaries_recomputed"], 100)
        self.summaries.clear()
        again = self.plan()
        self.assertEqual(self.summaries, [])
        self.assertEqual(again["incremental"]["summaries_reused"], 100)
        new = self.clones(1, start=101)
        cm.add(self.ws.store, self.col["id"], new)
        third = self.plan()
        self.assertEqual(self.summaries, new)
        self.assertEqual(third["counts"]["registered"], 101)
        self.assertLess(time.perf_counter() - t, 120)

    def test_reopen_reuses_and_verify_recomputes(self):
        eps = self.clones(3)
        cm.add(self.ws.store, self.col["id"], eps)
        self.plan()
        self.ws = self.reopen(self.ws)
        self.summaries.clear()
        self.assertEqual(self.plan()["incremental"]["summaries_reused"], 3)
        self.assertEqual(self.summaries, [])
        self.assertEqual(self.plan(verify=True)["incremental"]["summaries_recomputed"], 3)

    def test_state_change_of_one_episode_recomputes_only_it(self):
        eps = self.clones(3)
        cm.add(self.ws.store, self.col["id"], eps)
        self.plan()
        self.summaries.clear()
        from uvle.transcript import revisions as rv
        rev = rv.current_revision(self.ws.store, eps[1])
        rv.set_state(self.ws.store, eps[1], rev.revision, "HUMAN_REVIEW", confirmed=True)
        self.plan()
        self.assertEqual(self.summaries, [eps[1]])

    def test_unrelated_config_change_reuses_learning_change_recomputes(self):
        eps = self.clones(2)
        cm.add(self.ws.store, self.col["id"], eps)
        self.plan()
        self.summaries.clear()
        self.ws.config = config(learning__visual_group_max_frames=5, learning__max_followup_calls=2,
                                ai__call_timeout_seconds=999)
        self.plan()
        self.assertEqual(self.summaries, [])
        self.ws.config = config(learning__visual_group_max_frames=4, learning__max_followup_calls=2)
        self.plan()
        self.assertEqual(sorted(self.summaries), sorted(eps))

    def test_new_episode_causes_ai_calls_only_for_itself(self):
        eps = self.clones(3)
        cm.add(self.ws.store, self.col["id"], eps)
        fake = FakeLearner()

        def make_runner(cap):
            r = ClaudeCodeRunner(self.ws.store, "claude", 60, "", cap, env={"PATH": "x"}, run_fn=fake)
            r.executable = "claude"
            return r

        def session():
            sid = model.create(self.ws, model.build_manifest(self.ws, "course", entries=None, budgets={"calls": 40},
                                                             operations=list(model.OPERATIONS), expires_in_hours=1))
            model.approve(self.ws, sid, confirmed=True)
            return scheduler.execute(self.ws, sid, confirmed=True, resume=False, make_runner=make_runner)

        self.assertEqual(session()["state"], "COMPLETED")
        done = len(fake.calls)
        new = self.clones(1, start=4)
        cm.add(self.ws.store, self.col["id"], new)
        items_before = {r["id"]: r["state"] for r in review.items(self.ws.store, states=("open", "decided"))}
        out = session()
        self.assertEqual(out["state"], "COMPLETED", out)
        later = fake.calls[done:]
        self.assertTrue(later)
        short = new[0][4:]
        self.assertTrue(all(f"learn-{short}-" in str(c["cwd"]) for c in later), "calls for other episodes")
        self.assertEqual([r["skip"] for r in out["episodes"][:3]], ["already_learned"] * 3)
        items_after = {r["id"]: r["state"] for r in review.items(self.ws.store, states=("open", "decided"))}
        for iid, state in items_before.items():
            self.assertEqual(items_after.get(iid), state)


@needs_ffmpeg
class CollectionManifestTests(_Collection):
    def test_duplicate_source_refused_and_duplicate_content_flagged(self):
        a = self.clones(1)
        cm.add(self.ws.store, self.col["id"], a)
        with self.assertRaises(CollectionError):
            cm.add(self.ws.store, self.col["id"], a)
        same = sc.clone_episode(self.ws, a[0], 50, verified=True, distinct=False)
        res = cm.add(self.ws.store, self.col["id"], [same])
        self.assertTrue(res[0].possible_duplicate_of)
        review.sync(self.ws, same, summary=planner.summarise_episode(self.ws, same))
        items = review.items(self.ws.store, episode_ids=[same])
        dup = [i for i in items if i["class"] == "possible_duplicate_content"]
        self.assertEqual(len(dup), 1)
        self.assertFalse(dup[0]["blocking"])

    def test_explicit_order_not_from_filenames(self):
        eps = self.clones(3)
        cm.add(self.ws.store, self.col["id"], list(reversed(eps)))
        self.assertEqual([e["episode_id"] for e in cm.entries(self.ws.store, self.col["id"])], list(reversed(eps)))
        cm.add(self.ws.store, self.col["id"], self.clones(1, start=9), position=100)
        self.assertEqual(cm.entries(self.ws.store, self.col["id"])[-1]["position"], 100)

    def test_replace_keeps_provenance_and_others(self):
        eps = self.clones(3)
        cm.add(self.ws.store, self.col["id"], eps)
        before = {e["id"]: e for e in cm.entries(self.ws.store, self.col["id"])}
        new = self.clones(1, start=7)[0]
        target = cm.entries(self.ws.store, self.col["id"])[1]
        with self.assertRaises(CollectionError):
            cm.replace_source(self.ws.store, self.col["id"], target["id"], new, " ")
        cm.replace_source(self.ws.store, self.col["id"], target["id"], new, "re-encoded upload")
        hist = cm.source_history(self.ws.store, target["id"])
        self.assertEqual([h["status"] for h in hist], ["superseded", "current"])
        after = {e["id"]: e for e in cm.entries(self.ws.store, self.col["id"])}
        for eid in before:
            if eid != target["id"]:
                self.assertEqual(after[eid], before[eid])
        self.assertEqual(after[target["id"]]["episode_id"], new)
        self.assertIsNotNone(self.ws.store.one("SELECT 1 FROM episodes WHERE id=?", (eps[1],)))   # kept

    def test_remove_keeps_history(self):
        eps = self.clones(2)
        cm.add(self.ws.store, self.col["id"], eps)
        e = cm.entries(self.ws.store, self.col["id"])[0]
        cm.remove(self.ws.store, self.col["id"], e["id"], "not part of the course")
        self.assertEqual(len(cm.entries(self.ws.store, self.col["id"])), 1)
        self.assertEqual(len(cm.entries(self.ws.store, self.col["id"], include_removed=True)), 2)
        self.assertIn("entry_removed", [x["kind"] for x in cm.events(self.ws.store, self.col["id"])])


if __name__ == "__main__":
    unittest.main()
