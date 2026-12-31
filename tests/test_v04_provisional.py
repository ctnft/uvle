"""Provenance, reconciliation, claim review and the provisional pathway (ADR-039). FakeLearner only."""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from unittest import mock

from tests.support import needs_ffmpeg
from tests.test_learning import CUES, FakeLearner, _LessonCase
from tests.test_v04_caption_review import ScriptedOcr

from uvle.ai.runner import AIPolicyError, ClaudeCodeRunner
from uvle.collection import manifest as cm, review
from uvle.commands import _runner
from uvle.core import provenance as pv
from uvle.kb import index as kb
from uvle.learning import prompts, provisional as pr
from uvle.learning.engine import LearningEngine
from uvle.learning.experiment import clone_workspace
from uvle.library import caption_review as cr, claims, promote, reconcile as rc
from uvle.library.transcript_review import ReviewError
from uvle.session import model, scheduler
from uvle.skills import compiler
from uvle.transcript import revisions as rv
from uvle.transcript.textnorm import tokenize
from uvle.util.hashing import sha256_file
import unittest


def diff(kind, x, y, **kw):
    return {"kind": kind, "transcript": x, "caption": y, "readings": 4, "reason": "r", "span": [0, len(x)]} | kw


class ProvenanceTests(unittest.TestCase):
    def test_source_and_derived_are_distinct(self):
        for name in ("original_video", "original_audio", "embedded_caption"):
            self.assertEqual(pv.KINDS[name].tier, pv.ORIGINAL)
        for name in ("whisper_generated_srt", "local_ocr_output", "local_asr_output", "machine_reconciled_transcript"):
            self.assertTrue(pv.is_derived(name))
        self.assertTrue(all(d in pv.KINDS for k in pv.KINDS.values() for d in k.derived_from))

    def test_two_recognisers_are_one_witness(self):
        self.assertEqual(pv.channels(["whisper_generated_srt", "local_asr_output"]), {"audio"})
        self.assertEqual(pv.channels(["whisper_generated_srt", "local_ocr_output"]), {"audio", "caption"})


class ReconcileRuleTests(unittest.TestCase):
    def rule(self, *a, style="verbatim", vocab=(), **kw):
        shown = [t.norm for t in tokenize(a[2])] if kw.pop("caption_known", True) else []
        return rc.classify(diff(*a, **kw), style, Counter({w: 5 for w in [*vocab, *shown]}))[:2]

    def test_safe_changes(self):
        self.assertEqual(self.rule("formatting", "disini", "di sini"), ("formatting_normalization", "not_needed"))
        self.assertEqual(self.rule("possible_typo", "gelombng", "gelombang"), ("orthographic_correction", "applied"))
        self.assertEqual(self.rule("terminology_difference", "cipher", "Cypher"), ("technical_terminology", "applied"))
        self.assertEqual(self.rule("semantic_conflict", "Core", "Ciri", audio="supports_caption")[1], "applied")

    def test_material_changes_are_never_applied(self):
        for a in (("numerical_conflict", "2021", "21"), ("possible_typo", "bayar", "buyer"),
                  ("possible_typo", "naek", "naik"), ("possible_typo", "tidk", "tidak"), ("possible_typo", "kalou", "kalau"),
                  ("possible_typo", "rupia", "rupiah"), ("possible_typo", "emlima", "m5"), ("possible_typo", "hire", "higher"),
                  ("possible_typo", "melema", "melemah")):
            for audio in (None, "supports_caption"):              # not even when a second recogniser agrees
                self.assertEqual(self.rule(*a, audio=audio)[1], "needs_review", a)
        self.assertEqual(self.rule("semantic_conflict", "Core", "Ciri")[1], "needs_review")      # caption alone
        self.assertEqual(self.rule("possible_typo", "barang", "bareng", vocab=["barang"])[1], "needs_review")
        self.assertEqual(self.rule("possible_typo", "gelombng", "gelombang", audio="supports_transcript")[1],
                         "needs_review")

    def test_doubtful_spellings_need_a_person(self):
        self.assertEqual(self.rule("possible_typo", "mengevaluasinya", "evaluasinya")[1], "needs_review")  # other form
        self.assertEqual(self.rule("possible_typo", "selain", "lion")[1], "needs_review")                  # not close
        self.assertEqual(self.rule("possible_typo", "garfik", "grafik", caption_known=False)[1], "needs_review")

    def test_condensed_missing_and_unreadable_stay_unresolved(self):
        self.assertEqual(self.rule("unresolved", "banyak kata", "", style="summary"),
                         ("caption_summarization", "unresolved"))
        self.assertEqual(self.rule("unresolved", "", "kata lain"), ("missing_speech", "unresolved"))
        self.assertEqual(self.rule("caption_unreadable", "a", "b"), ("unreadable_evidence", "unresolved"))


@needs_ffmpeg
class PathwayTests(_LessonCase):
    CAPTIONS = {0: "Ini garfik awal.", 1: CUES[1][2], 2: "Kalau nilai turun di atas batas, contoh dibatalkan."}

    def setUp(self):
        super().setUp()
        self.col = cm.create(self.ws.store, "course")
        cm.add(self.ws.store, self.col["id"], [self.episode])
        self.compare(self.ws)

    def caption(self, ms):
        for i, (a, b, text) in enumerate(CUES):
            if a * 1000 - 250 <= ms <= b * 1000 + 250:
                return self.CAPTIONS.get(i, text)
        return None

    def compare(self, ws):
        cr.review_episode(ws, self.episode, engine=ScriptedOcr(ws, self.episode, self.caption), asr="off")

    def rev(self, ws=None):
        return rv.current_revision((ws or self.ws).store, self.episode)

    def provisional(self, *, active=True):
        rc.reconcile_collection(self.ws, "course")
        copy = clone_workspace(self.ws.name, "lesson-prov", self.cfg, self.root)
        self._open.append(copy)
        pr.mark_workspace(copy)
        self.fake = FakeLearner()
        if not active:                                           # the switch still stops everything
            p = mock.patch.object(pr, "activated", return_value=False)
            p.start()
            self.addCleanup(p.stop)
        return copy

    def learn(self, ws):
        sid = model.create(ws, model.build_manifest(ws, "course", entries=None, budgets={"calls": 20}, operations=list(
            model.OPERATIONS), expires_in_hours=1))
        with self.assertRaises(model.SessionError):                          # planned is not approved
            scheduler.execute(ws, sid, confirmed=True, resume=False, make_runner=self.make(ws))
        self.assertEqual(self.fake.calls, [])
        model.approve(ws, sid, confirmed=True)
        return scheduler.execute(ws, sid, confirmed=True, resume=False, make_runner=self.make(ws))

    def make(self, ws):
        def runner(cap):
            r = ClaudeCodeRunner(ws.store, "claude", 60, "", cap, env={"PATH": "x"}, run_fn=self.fake)
            r.executable = "claude"
            return r
        return runner

    def run_directly(self, ws):
        return LearningEngine(ws, self.episode).run(self.make(ws)(25), ws.store.start_run("learn", "fp", "0"))

    # -- reconciliation artifacts ------------------------------------------------------------------------------
    def test_the_artifact_is_separate_traceable_and_reused(self):
        before = sha256_file(self.srt), self.rev()
        p = mock.patch.object(rc, "REAL_WORD_CUES", 1)                       # one short lesson shows each word once
        p.start()
        self.addCleanup(p.stop)
        out = rc.reconcile_collection(self.ws, "course")
        body = rc.current(self.ws.store, self.rev())
        self.assertEqual((body["kind"], body["human_verified"], body["revision_sha256"]),
                         ("machine_reconciled_transcript", False, before[1].sha256))
        cue = body["cues"][2]
        self.assertEqual((cue["text"], cue["items"][0]["disposition"]), (CUES[2][2], "needs_review"))   # bawah / atas
        self.assertEqual((body["cues"][0]["original_text"], body["cues"][0]["changed"]), (CUES[0][2], True))
        self.assertTrue(all(i["reason"] for c in body["cues"] for i in c["items"]))
        self.assertTrue(all(c["evidence"] for c in body["cues"] if c["changed"]))
        files = out["episodes"][0]["files"]
        self.assertIn(".machine-reconciled.srt", files["srt"])
        self.assertIn("NOT human-verified", Path(files["diff"]).read_text(encoding="utf-8"))
        self.assertTrue(Path(files["srt"]).resolve().is_relative_to(self.ws.root.resolve()))
        self.assertEqual((sha256_file(self.srt), self.rev()), before)
        again = rc.reconcile_collection(self.ws, "course")
        self.assertEqual(again["episodes"][0]["id"], out["episodes"][0]["id"])
        self.assertEqual(self.ws.store.one("SELECT COUNT(*) FROM transcript_reconciliations")[0], 1)

    def test_machine_state_and_human_state_are_separate(self):
        state = lambda: {k: rc.evidence_state(self.ws, self.episode)[k] for k in ("machine", "human")}   # noqa: E731
        self.assertEqual(state(), {"machine": "MACHINE_ASSESSED", "human": "RAW"})
        rc.reconcile_collection(self.ws, "course")
        self.assertEqual(state(), {"machine": "MACHINE_RECONCILED", "human": "RAW"})
        self.verify()
        self.assertEqual(state()["human"], "HUMAN_VERIFIED")

    def test_a_changed_comparison_or_revision_makes_it_stale(self):
        rc.reconcile_collection(self.ws, "course")
        self.ws.store.conn.execute("UPDATE transcript_comparisons SET is_current=0")
        self.assertIsNone(rc.current(self.ws.store, self.rev()))

    def test_origin_is_declared_by_the_owner_only(self):
        self.assertEqual(rc.transcript_origin(self.ws.store, self.episode), "supplied_transcript")
        with self.assertRaises(ReviewError):
            rc.declare_origin(self.ws, "course", "whisper_generated_srt", note="x", confirmed=False)
        rc.declare_origin(self.ws, "course", "whisper_generated_srt", note="said the owner", confirmed=True)
        self.assertEqual(rc.transcript_origin(self.ws.store, self.episode), "whisper_generated_srt")
        self.assertEqual(self.rev().review_state, "RAW")

    # -- the switch and the isolation ---------------------------------------------------------------------------------
    def test_no_model_call_is_possible_without_activation(self):
        ws = self.provisional(active=False)
        for attempt in (lambda: self.run_directly(ws), lambda: _runner(ws, 5), lambda: _runner(ws, 5, in_session=True)):
            with self.assertRaises(AIPolicyError):
                attempt()
        with self.assertRaises(model.SessionError):
            model.build_manifest(ws, "course", entries=None, budgets={"calls": 5}, operations=["visual"],
                                 expires_in_hours=1)
        self.assertEqual((self.fake.calls, ws.store.one("SELECT COUNT(*) FROM ai_calls")[0]), ([], 0))

    def test_activation_is_a_locked_field(self):
        from uvle.config.schema import SPEC, validate
        self.assertTrue(SPEC["learning"]["provisional_pathway"].locked)
        self.assertTrue(validate({"learning": {"provisional_pathway": False}}))
        self.assertTrue(pr.activated(self.cfg))                             # approved by the owner 2026-12-31
        self.assertTrue(self.cfg.get("learning", "require_human_verified_transcript"))

    def test_only_an_isolated_copy_can_be_marked(self):
        with self.assertRaises(pr.PathwayError):
            pr.mark_workspace(self.ws)

    def test_the_strict_pathway_ignores_machine_reconciliation(self):
        rc.reconcile_collection(self.ws, "course")
        ready, why = self.engine().transcript_ready()                        # activation never relaxes strict work
        self.assertFalse(ready)
        self.assertIn("HUMAN_VERIFIED", why)

    # -- the active pathway ---------------------------------------------------------------------
    def test_provisional_learning_is_marked_and_never_authoritative(self):
        ws = self.provisional()
        out = self.learn(ws)
        self.assertEqual(out["state"], "COMPLETED", out)
        call = next(c for c in self.fake.calls if "open_differences" in c["prompt"] and "synthesis" in Path(c["cwd"]).name)
        self.assertIn("MACHINE-GENERATED transcript", call["prompt"])
        self.assertNotIn("HUMAN_VERIFIED", call["prompt"])
        pkg = json.loads((Path(call["cwd"]) / "package.json").read_text(encoding="utf-8"))
        self.assertIn("NOT human-verified", pkg["transcript"]["note"])
        recs = [json.loads(r[0]) for r in ws.store.query("SELECT record_json FROM knowledge_records")]
        self.assertTrue(recs and all(r["pathway"] == "provisional" and r["support"]["labels"] for r in recs))
        self.assertTrue(all(r["version"]["prompt"] == pr.PROVISIONAL_PROMPT_VERSION for r in recs))
        self.assertEqual(self.rev(ws).review_state, "RAW")
        # even if the same revision is verified later, what was learned provisionally stays provisional
        rv.set_state(ws.store, self.episode, 1, "HUMAN_VERIFIED", confirmed=True)
        roles = {r for r, _ in kb.roles_for_episode(ws, self.episode, True).values()}
        self.assertNotIn("authoritative", roles)
        with mock.patch.object(kb, "is_provisional_record", return_value=False):      # the marker is what stops them
            self.assertIn("authoritative", {r for r, _ in kb.roles_for_episode(ws, self.episode, True).values()})
        with self.assertRaises(compiler.SkillError):
            compiler.build_skill(ws, "course", {"name": "x"}, spec_sha="0")
        res = promote.check(self.cfg, self.root, ws.name, self.ws.name)
        self.assertTrue(any("provisional learning pathway" in p for p in res["problems"]))
        self.assertEqual(self.ws.store.one("SELECT COUNT(*) FROM knowledge_records")[0], 0)   # the source is untouched

    def test_visual_results_made_before_the_copy_are_not_paid_again(self):
        """Visual passes see no transcript, so a RAW episode can finish them once in the strict workspace."""
        self.fake = FakeLearner()
        self.run_directly(self.ws)                                           # RAW: only the visual passes may run
        visual = [Path(c["cwd"]).name for c in self.fake.calls]
        self.assertTrue(visual and all("visual" in n for n in visual), visual)
        done = {r[0]: r[1] for r in self.ws.store.query("SELECT stage_key, fingerprint FROM learning_stages WHERE "
                                                        "status='complete'")}
        ws = self.provisional()                                              # starts a new call list
        self.assertEqual(self.learn(ws)["state"], "COMPLETED")
        names = [Path(c["cwd"]).name for c in self.fake.calls]
        self.assertTrue(names and not any("visual" in n for n in names), names)
        again = {r[0]: r[1] for r in ws.store.query("SELECT stage_key, fingerprint FROM learning_stages")}
        self.assertTrue(all(again[k] == v for k, v in done.items()))

    def test_reconciliation_is_required_and_sessions_are_not_interchangeable(self):
        strict = model.build_manifest(self.ws, "course", entries=None, budgets={"calls": 5}, operations=["visual"],
                                      expires_in_hours=1)
        self.assertNotIn("learning_pathway", strict)
        ws = self.provisional()
        m = model.build_manifest(ws, "course", entries=None, budgets={"calls": 5}, operations=["visual"],
                                 expires_in_hours=1)
        self.assertEqual(m["learning_pathway"], "provisional")
        sess = lambda man: {"manifest": man | {"workspace": ws.name}}        # noqa: E731
        self.assertEqual(model.scope_problems(ws, sess(m)), [])
        self.assertTrue(any("strict pathway" in p for p in model.scope_problems(ws, sess(strict))))
        changed = m | {"reconciliations": {self.episode: "RCN-other"}}
        self.assertTrue(any("machine-reconciled" in p for p in model.scope_problems(ws, sess(changed))))
        ws.store.conn.execute("UPDATE transcript_reconciliations SET is_current=0")
        with self.assertRaises(model.SessionError):
            model.build_manifest(ws, "course", entries=None, budgets={"calls": 5}, operations=["visual"],
                                 expires_in_hours=1)
        ready, why = LearningEngine(ws, self.episode).transcript_ready()
        self.assertEqual((ready, "reconcile" in why), (False, True))

    def test_a_provisional_session_needs_approval_and_runs_to_the_end(self):
        review.sync(self.ws, self.episode)                      # the copy inherits the open "not verified" item
        self.assertEqual([b["class"] for b in review.blocking(self.ws.store, self.episode)], ["transcript_not_verified"])
        ws = self.provisional()
        self.assertEqual(review.blocking(ws.store, self.episode), [])
        for attempt in (lambda: self.run_directly(ws), lambda: _runner(ws, 5)):      # `learn run`, `pilot`, self-tests
            with self.assertRaises(AIPolicyError):
                attempt()
        self.assertEqual(self.fake.calls, [])
        self.assertIsNotNone(_runner(ws, 5, in_session=True))
        out = self.learn(ws)
        self.assertEqual(out["state"], "COMPLETED", out)
        self.assertTrue(ws.store.one("SELECT COUNT(*) FROM knowledge_records")[0])
        self.assertEqual(self.rev(ws).review_state, "RAW")
        self.assertEqual([b["class"] for b in review.blocking(self.ws.store, self.episode)], ["transcript_not_verified"])

    def test_records_on_open_conflicts_are_flagged(self):
        cue = {"text": "harga di bawah 40", "caption_text": "harga di atas 40", "audio_text": None, "open_differences": [
            {"category": "semantic_discrepancy", "transcript": "bawah", "other": "atas", "reason": "r"}]}
        clean = {"text": "nilai 40", "caption_text": "Nilai 40.", "audio_text": "nilai 40", "open_differences": []}
        bare = {"text": "nilai 41", "caption_text": None, "audio_text": "nilai 41", "open_differences": []}
        rec = lambda c: {"evidence_ids": [c], "numeric": {"value_kind": "narrated"}}      # noqa: E731
        val = {"records": [{"status": "supported", "reasons": []} for _ in range(3)] +
               [{"status": "rejected", "reasons": ["x"]}], "counts": {}}
        out = pr.annotate({"records": [rec("CUE-a"), rec("CUE-b"), rec("CUE-c"), rec("CUE-b")]}, val,
                          {"cues": {"CUE-a": cue, "CUE-b": clean, "CUE-c": bare}, "frames": {}})
        self.assertEqual([r["status"] for r in out["records"]], ["flagged", "supported", "flagged", "rejected"])
        self.assertIn("unresolved_conflict", out["records"][0]["support"]["labels"])
        self.assertIn("cue_text_matches_caption", out["records"][1]["support"]["labels"])
        two_recognisers = out["records"][2]["support"]                        # one witness: they hear the same audio
        self.assertNotIn("cue_text_matches_caption", two_recognisers["labels"])
        self.assertEqual(two_recognisers["dimensions"]["machine_agreement"]["status"], "partial_or_same_channel")
        self.assertEqual(out["counts"], {"flagged": 2, "supported": 1, "rejected": 1})

    def test_the_strict_prompt_is_unchanged(self):
        self.assertIn("HUMAN_VERIFIED", prompts.SYNTHESIS)
        self.assertNotIn("HUMAN_VERIFIED", pr.SYNTHESIS)
        self.assertIn("EVIDENCE YOU RECEIVE", pr.SYNTHESIS)

    # -- claim review ----------------------------------------------------------------------------------------------
    def test_claims_show_evidence_and_decisions_do_not_verify(self):
        self.verify()
        self.engine().run(self.runner(FakeLearner()), self.run_id)
        rc.reconcile_collection(self.ws, "course")
        items = claims.claims(self.ws, self.episode)
        num = next(c for c in items if c["kind"] == "numerical_claim")
        self.assertEqual((num["cues"][0]["caption_match"], num["pathway"]), (True, "strict"))
        self.assertTrue(num["times_ms"] and num["interpretation"]["numeric"] and num["limitations"])
        kid, state = num["knowledge_id"], self.rev().review_state
        rows = [tuple(r) for r in self.ws.store.query("SELECT * FROM knowledge_records ORDER BY id")]
        events = self.ws.store.one("SELECT COUNT(*) FROM transcript_review_events")[0]
        with self.assertRaises(ReviewError):
            claims.decide(self.ws, kid, "claim_confirmed", note="ok", confirmed=False)
        claims.decide(self.ws, kid, "claim_confirmed", note="checked", confirmed=True)
        dec = next(c for c in claims.claims(self.ws, self.episode) if c["knowledge_id"] == kid)["decision"]
        self.assertEqual((dec["decision"], dec["stale"]), ("claim_confirmed", False))
        self.assertEqual(rows, [tuple(r) for r in self.ws.store.query("SELECT * FROM knowledge_records ORDER BY id")])
        self.assertEqual((self.rev().review_state, self.ws.store.one("SELECT COUNT(*) FROM transcript_review_events")[0]),
                         (state, events))
        self.ws.store.conn.execute("UPDATE knowledge_records SET validation_json='{}' WHERE id=?", (kid,))
        dec = next(c for c in claims.claims(self.ws, self.episode) if c["knowledge_id"] == kid)["decision"]
        self.assertTrue(dec["stale"])
        old = {"labels": ["machine_supported", "cross_modal_agreement"], "channels": ["audio", "visual"]}      # v1 record
        self.ws.store.conn.execute("UPDATE knowledge_records SET record_json=json_set(record_json, '$.support', json(?)) "
                                   "WHERE id=?", (json.dumps(old), kid))
        stored = self.ws.store.one("SELECT record_json FROM knowledge_records WHERE id=?", (kid,))[0]
        shown = next(c for c in claims.claims(self.ws, self.episode) if c["knowledge_id"] == kid)
        self.assertEqual(shown["stored_support_labels"], old["labels"])                 # history stays readable ...
        self.assertNotIn("cross_modal_agreement", shown["support"]["labels"])           # ... and is not repeated
        self.assertIn("transcript comparison", shown["support"]["dimensions"]["machine_agreement"]["comparisons"][0]["source"])
        self.assertEqual(shown["support"]["dimensions"]["human_review"]["status"], "stale")
        self.assertEqual(self.ws.store.one("SELECT record_json FROM knowledge_records WHERE id=?", (kid,))[0], stored)
        page = Path(claims.write_sheet(self.ws, "course")["page"]).read_text(encoding="utf-8")
        self.assertIn(kid, page)
        self.assertNotRegex(page, r"https?://")


if __name__ == "__main__":
    unittest.main()
