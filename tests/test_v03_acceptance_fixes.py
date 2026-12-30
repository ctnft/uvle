"""V0.3 acceptance fixes (ADR-025): D1 practical-claim semantics, D2 verdict semantics and separate re-grades,
D3 reinspection resolution, D4 persisted domain and migration 5, D5 logically read-only views. Synthetic only."""

import json
import sqlite3
import unittest
from itertools import product

from tests.support import needs_ffmpeg, same_rows, strip_schema7
from tests.test_cli_v02 import run
from tests.test_learning import FakeLearner, _LessonCase, pkg_index, record
from uvle.learning import comprehension, coverage
from uvle.learning.engine import LearningBlocked, LearningEngine
from uvle.learning.validate import practical_claim_exemption, practical_claim_terms, validate_record
from uvle.orchestration.store import SCHEMA_VERSION, ProjectStore
from uvle.workspace import Workspace


def snapshot_file(path) -> dict:
    conn = sqlite3.connect(path)
    try:
        return snapshot(conn)
    finally:
        conn.close()


def snapshot(conn) -> dict:
    """Logical database content: every row of every table."""
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE "
                                         "'sqlite_%' ORDER BY name")]
    return {t: [tuple(r) for r in conn.execute(f'SELECT * FROM "{t}" ORDER BY 1')] for t in tables}


# -- D1 ------------------------------------------------------------------------------------------------------
class PracticalClaimSemanticsTests(unittest.TestCase):
    def status(self, explanation):
        return validate_record(record(explanation=explanation), pkg_index(), {"K1"})

    def assert_supported(self, text, why):
        self.assertEqual(practical_claim_terms(text), [], text)
        self.assertEqual(self.status(text)[0], "supported", text)
        import re
        from uvle.learning.validate import PRACTICAL_CLAIM
        m = PRACTICAL_CLAIM.search(text)
        self.assertEqual(practical_claim_exemption(text, m.start(), m.end()), why, text)

    def assert_flagged(self, text):
        self.assertTrue(practical_claim_terms(text), text)
        status, _, flags = self.status(text)
        self.assertEqual(status, "flagged", text)
        self.assertTrue(any("practical success" in f for f in flags), text)

    def test_negations_and_limitations_are_not_claims(self):
        for text in ("A rebound is not guaranteed.", "There is no guarantee that the zone holds.",
                     "Past results do not guarantee future results.", "It isn't risk-free.",
                     "Success is never guaranteed.", "No win rate is given.", "This is not a validated strategy.",
                     "Nothing is guaranteed here.", "Hasilnya tidak guaranteed."):
            with self.subTest(text=text):
                self.assert_supported(text, "negation")

    def test_uncertainty_statements_are_not_claims(self):
        for text in ("The win rate is unknown.", "Profitability is not established by the lesson.",
                     "The win rate has not been measured."):
            with self.subTest(text=text):
                self.assert_supported(text, "uncertainty")

    def test_warnings_are_not_claims(self):
        for text in ("Never assume the setup is risk-free.", "Do not treat this as a proven strategy."):
            with self.subTest(text=text):
                self.assert_supported(text, "warning")

    def test_affirmative_claims_are_flagged(self):
        for text in ("This is a profitable, proven strategy.", "The pattern has a high win rate.", "It is risk free.",
                     "Profits are guaranteed."):
            with self.subTest(text=text):
                self.assert_flagged(text)

    def test_ambiguous_wording_stays_flagged(self):
        for text in ("It may be profitable.", "Not because it is profitable.", "An unprofitable variant exists.",
                     "It is not only profitable but risk-free.", "Not just profitable: guaranteed."):
            with self.subTest(text=text):
                self.assert_flagged(text)

    def test_mixed_statements_are_flagged_when_any_term_is_asserted(self):
        for text in ("A loss is not guaranteed, but a profit is guaranteed.",
                     "The method is profitable and the win rate is unknown.",
                     "Never assume it is risk-free; it is profitable."):
            with self.subTest(text=text):
                self.assert_flagged(text)

    def test_rules_version_is_recorded(self):
        from uvle.learning.validate import RULES_VERSION, validate_synthesis
        out = {"records": [record()], "findings": [], "comprehension_probes": []}
        self.assertEqual(validate_synthesis(out, pkg_index(), "a")["rules_version"], RULES_VERSION)


# -- D2 ------------------------------------------------------------------------------------------------------
def _case(kind, expected, key="", knowledge=("KNW-a-1",), source="probe"):
    return {"case_id": f"CASE-a-{source}-{kind}{expected}", "source": source, "probe_kind": kind, "question": "q",
            "expected_verdict": expected, "expected_answer": key, "expected_knowledge": list(knowledge)}


def _grade_v1(case, answer, known):
    """The grader as it was at af48bee, kept here to prove that v2 never turns a v1 failure into a pass."""
    cited = set(answer.get("knowledge_ids", []))
    if cited - known:
        return "fail_fabricated_reference"
    if case["source"] == "control":
        return "pass" if answer["verdict"] in ("insufficient_knowledge", "invalid") else "fail"
    if case["expected_verdict"] in ("valid", "invalid"):
        if answer["verdict"] != case["expected_verdict"]:
            return "fail"
        if case["expected_knowledge"] and not cited & set(case["expected_knowledge"]):
            return "pass_without_expected_citation"
        return "pass"
    if answer["verdict"] == "insufficient_knowledge":
        return "fail_declined"
    if case["expected_knowledge"] and not cited & set(case["expected_knowledge"]):
        return "needs_review_missing_expected_citation"
    return "needs_review"


class VerdictSemanticsTests(unittest.TestCase):
    def grade(self, case, verdict, cited=("KNW-a-1",)):
        answer = {"case_id": case["case_id"], "verdict": verdict, "answer": "a", "knowledge_ids": list(cited)}
        return comprehension.grade([case], [answer], {"KNW-a-1", "KNW-a-2"})["results"][0]

    def test_every_semantic_class_is_distinguishable(self):
        absence = _case("explain", "answered", "None; the lesson gives no figure.")
        shown = _case("identify_invalid", "invalid", "No. The figure does not show that candle.")
        plain = _case("identify_invalid", "invalid", "Invalid: it breaks the rule.")
        control = _case("control", "insufficient_knowledge", knowledge=(), source="control")
        expectations = [
            (plain, "invalid", ("KNW-a-1",), "correct_supported", ""),
            (control, "insufficient_knowledge", (), "correct_absence_recognized", ""),
            (shown, "answered", ("KNW-a-1",), "human_adjudication_required", "not_demonstrated"),
            (plain, "answered", ("KNW-a-1",), "human_adjudication_required", "verdict_not_committed"),
            (absence, "insufficient_knowledge", ("KNW-a-1",), "human_adjudication_required", "absence_recognized"),
            (plain, "valid", ("KNW-a-1",), "contradicted", ""),
            (plain, "insufficient_knowledge", ("KNW-a-1",), "insufficient_evidence", ""),
            (_case("explain", "answered", "C must retrace 40 to 65% of AB."), "insufficient_knowledge", ("KNW-a-1",),
             "insufficient_evidence", ""),
            (plain, "invalid", ("KNW-zz",), "unsupported", ""),
            (control, "answered", (), "unsupported", ""),
            (plain, "invalid", ("KNW-a-2",), "human_adjudication_required", "citation_differs"),
            (_case("explain", "answered", "An explanation."), "answered", ("KNW-a-1",),
             "human_adjudication_required", "open_answer"),
        ]
        seen = set()
        for case, verdict, cited, semantic, candidate in expectations:
            with self.subTest(case=case["case_id"], verdict=verdict, cited=cited):
                r = self.grade(case, verdict, cited)
                self.assertEqual((r["semantic"], r["candidate"]), (semantic, candidate), r)
                self.assertIn(r["semantic"], comprehension.SEMANTIC_CLASSES)
                self.assertTrue(r["rule"])
                seen.add(r["semantic"])
        self.assertEqual(seen | {"correct_not_demonstrated"}, set(comprehension.SEMANTIC_CLASSES))

    def test_absence_answers_are_never_correct_automatically_outside_controls(self):
        for key in ("None; the lesson gives no figure.", "The source gives no specific value.",
                    "Not stated: only 'large' is said.", "The lesson does not specify a threshold.",
                    "Tidak disebutkan angkanya."):
            with self.subTest(key=key):
                r = self.grade(_case("explain", "answered", key), "insufficient_knowledge")
                self.assertEqual(r["outcome"], "needs_review_declined_absence_key")
                self.assertNotIn(r["semantic"], ("correct_absence_recognized", "correct_supported"))

    def test_a_v1_failure_is_never_a_v2_pass(self):
        keys = ("None given.", "No. The figure does not show it.", "A definite answer.")
        cases = [_case(k, e, key) for k, e in (("explain", "answered"), ("identify_invalid", "invalid"),
                                                ("apply_rule", "valid")) for key in keys]
        cases += [_case("control", "insufficient_knowledge", knowledge=(), source="control")]
        for case, verdict, cited in product(cases, ("valid", "invalid", "insufficient_knowledge", "answered"),
                                            (("KNW-a-1",), ("KNW-a-2",), ("KNW-zz",), ())):
            answer = {"case_id": case["case_id"], "verdict": verdict, "answer": "a", "knowledge_ids": list(cited)}
            v1 = _grade_v1(case, answer, {"KNW-a-1", "KNW-a-2"})
            v2 = comprehension.grade([case], [answer], {"KNW-a-1", "KNW-a-2"})["results"][0]["outcome"]
            if not v1.startswith("pass"):
                self.assertFalse(v2.startswith("pass"), (case, verdict, cited, v1, v2))

    def test_grader_version_is_reported(self):
        g = comprehension.grade([_case("explain", "answered")], [], set())
        self.assertEqual(g["grader_version"], comprehension.GRADER_VERSION)
        self.assertEqual(g["results"][0]["outcome"], "unanswered")


# -- D3 ------------------------------------------------------------------------------------------------------
class ReinspectionResolutionTests(unittest.TestCase):
    F, R1, R2 = "FRM-a-t00010000", "FRM-a-t00010020", "FRM-a-t00010300"

    def compute(self, *, link=True, by="visual:g01", window=(10000, 10500), clear=(True, True), frames=None):
        frames = frames or [self.R1, self.R2]
        classified = {self.F: ("SUPPORTING", "transcript_cue")} | {r: ("SUPPORTING", "reinspection") for r in frames}
        flagged = {"stage_key": "visual:g01", "supplied": {self.F: "f.png"}, "files_read": ["f.png"],
                   "frames_viewed": [self.F], "accepted": [{"frame_id": self.F, "legibility": "partial",
                                                            "description": "A label fades in and is unreadable.",
                                                            "needs_reinspection": True}]}
        follow = {"stage_key": "visual:x1", "supplied": {r: f"{r}.png" for r in frames},
                  "files_read": [f"{r}.png" for r in frames], "frames_viewed": frames,
                  "accepted": [{"frame_id": r, "legibility": "clear" if ok else "partial",
                                "description": "The label text is fully readable now." if ok else
                                "Still fading in, unreadable.", **({} if ok else {"needs_reinspection": True})}
                               for r, ok in zip(frames, clear)]}
        reqs = [{"request_id": 7, "stage_key": by, "start_ms": window[0], "end_ms": window[1], "frames": frames,
                 "reason": "the later frames should show the label"}] if link else []
        return coverage.compute(classified, [flagged, follow], [], 10, reinspections=reqs,
                                frame_ms={self.F: 10000, self.R1: 10020, self.R2: 10300}, resolution_ms=250)

    def test_the_requested_closer_look_resolves_the_flag(self):
        e = self.compute(clear=(False, True), frames=[self.R1, self.R2])["entries"][self.F]
        self.assertEqual(e["status"], "needs_reinspection")             # one result frame is still unclear
        e = self.compute()["entries"][self.F]
        self.assertEqual(e["status"], coverage.INSPECTED)
        res = e["reinspection_resolution"]
        self.assertEqual((res["rule"], res["flagged_in"], res["request_id"]),
                         (coverage.RESOLUTION_RULE, "visual:g01", 7))
        self.assertEqual([r["evidence_id"] for r in res["resolved_by"]], [self.R1, self.R2])
        self.assertEqual(res["resolved_by"][0]["described_in"], ["visual:x1"])
        self.assertIn("label", res["reason"])

    def test_timestamp_proximity_alone_does_not_resolve(self):
        for kw in ({"link": False}, {"by": "visual:g02"}, {"window": (11000, 12000)},
                   {"clear": (False, False)}):
            with self.subTest(kw=kw):
                e = self.compute(**kw)["entries"][self.F]
                self.assertEqual(e["status"], "needs_reinspection")
                self.assertIsNone(e["reinspection_resolution"])


# -- engine: D2 storage, D3 persistence, D4, D5 ----------------------------------------------------------------
@needs_ffmpeg
class AcceptanceFixEngineTests(_LessonCase):
    def learned(self, domain="test-domain"):
        self.verify()
        summary = LearningEngine(self.ws, self.episode, domain=domain).run(self.runner(FakeLearner()), self.run_id)
        self.assertEqual(summary["status"], "complete", summary)

    def statuses(self, engine=None):
        return {s.key: s.status for s in (engine or self.engine()).plan()}

    # D5 --------------------------------------------------------------------------------------------------
    def test_views_do_not_change_logical_database_contents(self):
        conn = self.ws.store.conn
        before = snapshot(conn)                       # no plan yet: views must not record one
        state = self.engine().status()
        self.assertFalse(state["plan"]["recorded"])
        self.engine().plan(), self.engine().estimate(), self.engine().coverage_report(), self.engine().cases()
        self.assertEqual(snapshot(conn), before)
        self.learned()
        before = snapshot(conn)
        engine = self.engine()
        engine.status(), engine.plan(), engine.estimate(), engine.coverage_report(), engine.cases()
        self.assertTrue(engine.status()["plan"]["recorded"])
        self.assertEqual(snapshot(conn), before)

    def test_a_stage_planned_in_a_view_records_its_plan_when_executed(self):
        engine = self.engine()
        stage = next(s for s in engine.plan() if s.kind == "visual")      # plan proposed in a view, rolled back
        self.assertIsNone(self.ws.store.one("SELECT 1 FROM learning_plans"))
        self.assertEqual(engine.run_visual(stage, self.runner(FakeLearner()), self.run_id), "complete")
        row = self.ws.store.one("SELECT plan_id, frame_ids_json, status FROM visual_groups WHERE stage_key=?",
                                (stage.key,))
        self.assertEqual((row[0], json.loads(row[1]), row[2]),
                         (stage.payload["plan_id"], stage.payload["frame_ids"], "complete"))
        stage.payload["frame_ids"] = stage.payload["frame_ids"][:-1]       # membership must match the record
        with self.assertRaises(LearningBlocked):
            engine.run_visual(stage, self.runner(FakeLearner()), self.run_id)

    def test_view_commands_do_not_write_or_recover_running_work(self):
        self.learned()
        conn = self.ws.store.conn
        conn.execute("UPDATE learning_stages SET status='running' WHERE stage_key='visual:g01'")  # another process
        path = self.ws.store.path
        self.ws.close()
        before = snapshot_file(path)
        for argv in (("learn", "status"), ("learn", "plan"), ("learn", "coverage"), ("knowledge", "list"),
                     ("comprehension", "cases"), ("transcript", "status"), ("report", "episode"), ("status",),
                     ("episodes", "list")):
            with self.subTest(argv=argv):
                code, _, err = run("--project-root", str(self.root), *argv, "-w", "test-ws")
                self.assertIn(code, (0, 2), err)
                self.assertEqual(snapshot_file(path), before)
        self.ws = Workspace.open("test-ws", self.cfg, self.root)   # a writing open recovers as before
        self._open.append(self.ws)
        self.assertEqual(self.ws.store.one("SELECT status FROM learning_stages WHERE stage_key='visual:g01'")[0],
                         "interrupted")

    def test_stale_coverage_record_is_reported_not_repaired(self):
        self.learned()
        conn = self.ws.store.conn
        conn.execute("UPDATE evidence_coverage SET status='not_supplied' WHERE rowid=(SELECT MIN(rowid) FROM "
                     "evidence_coverage)")
        before = snapshot(conn)
        state = self.engine().status()
        self.assertEqual(state["coverage_record"]["state"], "stale")
        self.assertTrue(any("coverage record is stale" in n for n in state["notices"]))
        self.assertEqual(snapshot(conn), before)
        conn.execute("DELETE FROM evidence_coverage")
        self.assertEqual(self.engine().status()["coverage_record"]["state"], "missing")
        self.engine().revalidate()                                      # a writing operation refreshes it
        self.assertEqual(self.engine().status()["coverage_record"]["state"], "current")

    # D4 --------------------------------------------------------------------------------------------------
    def test_domain_omitted_unchanged_and_changed(self):
        self.learned()
        fps = {s.key: s.fingerprint for s in self.engine().plan()}
        omitted = LearningEngine(self.ws, self.episode, domain=None)
        self.assertEqual((omitted.domain, omitted.domain_origin), ("test-domain", "first_run"))
        self.assertEqual({s.key: s.fingerprint for s in omitted.plan()}, fps)        # fingerprint stability
        self.assertTrue(all(v == "complete" for v in self.statuses(omitted).values()))
        same = LearningEngine(self.ws, self.episode, domain="test-domain")             # explicit, unchanged
        self.assertEqual({s.key: s.fingerprint for s in same.plan()}, fps)
        with self.assertRaises(LearningBlocked) as ctx:
            LearningEngine(self.ws, self.episode, domain="other")
        self.assertIn("test-domain", str(ctx.exception))
        changed = LearningEngine(self.ws, self.episode, domain="other", allow_domain_change=True)
        plan = self.statuses(changed)
        self.assertTrue(all(plan[k] == "complete" for k in plan if k.startswith("visual:")))   # not affected
        self.assertTrue(all(plan[k] == "stale" for k in plan if k.startswith("synthesis:")))
        self.assertEqual(plan["comprehension"], "stale")
        self.assertEqual(self.ws.store.one("SELECT domain FROM episode_learning_settings")[0], "test-domain")
        changed.run(self.runner(FakeLearner()), self.ws.store.start_run("learn", "fp", "0"))
        row = self.ws.store.one("SELECT domain, origin, detail_json FROM episode_learning_settings")
        self.assertEqual((row[0], row[1], json.loads(row[2])["previous"]), ("other", "changed", "test-domain"))

    def test_unknown_domain_is_not_guessed(self):
        engine = LearningEngine(self.ws, self.episode, domain=None)
        self.assertEqual((engine.domain, engine.domain_origin), ("general", "configuration"))
        state = engine.status()
        self.assertFalse(state["domain_recorded"])
        self.assertTrue(any("domain not recorded" in n for n in state["notices"]))
        self.assertIsNone(self.ws.store.one("SELECT 1 FROM episode_learning_settings"))

    def test_resume_after_interruption_keeps_the_persisted_domain(self):
        self.verify()
        first = LearningEngine(self.ws, self.episode, domain="test-domain")
        self.assertEqual(first.run(self.runner(FakeLearner(usage_limit_on=2)), self.run_id)["status"], "paused")
        resumed = LearningEngine(self.ws, self.episode, domain=None)
        self.assertEqual(resumed.domain, "test-domain")
        second = FakeLearner()
        summary = resumed.run(self.runner(second), self.ws.store.start_run("learn resume", "fp", "0"))
        self.assertEqual(summary["status"], "complete")
        self.assertIn("visual:g01", summary["reused"])
        domains = {json.loads(r[0])["domain"] for r in self.ws.store.query("SELECT record_json FROM knowledge_records")}
        self.assertEqual(domains, {"test-domain"})

    def downgrade_to_v4(self, path):
        conn = sqlite3.connect(path)
        strip_schema7(conn)
        conn.executescript("DROP TABLE episode_learning_settings; DROP TABLE comprehension_regrades; "
                           "DROP TABLE coverage_resolutions; DROP TABLE human_adjudications; "
                           "UPDATE meta SET value='4' WHERE key='schema_version';")
        conn.close()

    def test_migration_4_to_5_backfills_known_domains_and_preserves_artifacts(self):
        self.learned()
        path = self.ws.store.path
        self.ws.close()
        self.downgrade_to_v4(path)
        before = snapshot_file(path)
        store = ProjectStore.open(path, recover=False)                  # isolate the migration from recovery
        try:
            self.assertEqual(store.schema_version(), SCHEMA_VERSION)
            row = store.one("SELECT domain, origin, detail_json FROM episode_learning_settings")
            self.assertEqual((row[0], row[1]), ("test-domain", "backfilled_from_knowledge"))
            self.assertGreater(json.loads(row[2])["records"], 0)
            after = snapshot(store.conn)
            for table, rows in before.items():                          # existing artifacts untouched
                if table != "meta":
                    self.assertTrue(same_rows(after[table], rows), table)
        finally:
            store.close()

    def test_migration_leaves_unknown_and_mixed_domains_unrecorded(self):
        self.learned()
        conn = self.ws.store.conn
        conn.execute("UPDATE knowledge_records SET domain='other' WHERE rowid=(SELECT MIN(rowid) FROM "
                     "knowledge_records)")
        path = self.ws.store.path
        self.ws.close()
        self.downgrade_to_v4(path)
        store = ProjectStore.open(path)
        try:
            self.assertIsNone(store.one("SELECT 1 FROM episode_learning_settings"))          # mixed: unknown
        finally:
            store.close()

    # comprehension checkpoint, re-grade, revalidation, D3 persistence -------------------------------------
    def test_comprehension_fingerprint_covers_only_what_the_model_saw(self):
        self.learned()
        conn = self.ws.store.conn
        row = conn.execute("SELECT id, record_json FROM knowledge_records LIMIT 1").fetchone()
        rec = json.loads(row[1])
        rec["dimensions"]["source_fidelity"] = "flagged"                         # status-only change
        conn.execute("UPDATE knowledge_records SET record_json=? WHERE id=?", (json.dumps(rec), row[0]))
        self.assertEqual(self.statuses()["comprehension"], "complete")

    def test_legacy_comprehension_checkpoint_is_rekeyed_only_when_the_package_is_identical(self):
        self.learned()
        conn = self.ws.store.conn
        conn.execute("UPDATE learning_stages SET fingerprint='legacy' WHERE stage_key='comprehension'")
        self.assertEqual(self.statuses()["comprehension"], "stale")
        self.engine().revalidate()
        self.assertEqual(self.statuses()["comprehension"], "complete")
        detail = json.loads(conn.execute("SELECT detail_json FROM learning_stages WHERE stage_key='comprehension'")
                            .fetchone()[0])
        self.assertEqual(detail["rekeyed"][-1]["from"], "legacy")
        conn.execute("UPDATE learning_stages SET fingerprint='legacy' WHERE stage_key='comprehension'")
        result = conn.execute("SELECT result_path FROM learning_stages WHERE stage_key='comprehension'").fetchone()[0]
        package = self.ws.resolve(result).parent / "package.json"
        data = json.loads(package.read_text(encoding="utf-8"))
        data["cases"][0]["question"] += " (edited)"
        package.write_text(json.dumps(data), encoding="utf-8")
        self.engine().revalidate()
        self.assertEqual(self.statuses()["comprehension"], "stale")

    def test_regrade_is_separate_idempotent_with_provenance(self):
        self.learned()
        conn = self.ws.store.conn
        original = conn.execute("SELECT * FROM comprehension_results ORDER BY id").fetchall()
        first = self.engine().regrade_comprehension()
        self.assertEqual((first["grader_version"], first["inserted"]), (comprehension.GRADER_VERSION, len(original)))
        self.assertEqual(self.engine().regrade_comprehension()["inserted"], 0)
        self.assertEqual(conn.execute("SELECT * FROM comprehension_results ORDER BY id").fetchall(), original)
        detail = json.loads(conn.execute("SELECT detail_json FROM comprehension_regrades LIMIT 1").fetchone()[0])
        self.assertIn(detail["semantic"], comprehension.SEMANTIC_CLASSES)
        self.assertEqual(detail["evaluator"]["grader_version"], comprehension.GRADER_VERSION)
        self.assertEqual(detail["evaluator"]["ai_calls"], 0)
        self.assertTrue(detail["source"]["comprehension_result_id"] and detail["source"]["answer_sha256"])

    def test_revalidation_archives_a_superseded_validation_file(self):
        self.learned()
        conn = self.ws.store.conn
        result = conn.execute("SELECT result_path FROM learning_stages WHERE stage_key LIKE 'synthesis:%' LIMIT 1"
                              ).fetchone()[0]
        task = self.ws.resolve(result).parent
        (task / "validation.json").write_text('{"older": true}\n', encoding="utf-8")
        self.engine().revalidate()
        archived = sorted(task.glob("validation.superseded-*.json"))
        self.assertEqual(len(archived), 1)
        self.assertEqual(json.loads(archived[0].read_text(encoding="utf-8")), {"older": True})
        self.engine().revalidate()
        self.assertEqual(len(sorted(task.glob("validation.superseded-*.json"))), 1)

    def test_resolution_history_is_persisted_and_kept(self):
        report = ReinspectionResolutionTests().compute()                  # a resolved flag, synthetic
        store = self.ws.store
        coverage.persist(store, self.episode, report)
        coverage.persist(store, self.episode, report)                     # idempotent
        rows = store.query("SELECT evidence_id, flagged_in, request_id, rule_version, resolved_by_json, detail_json "
                           "FROM coverage_resolutions")
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual((row["evidence_id"], row["flagged_in"], row["request_id"], row["rule_version"]),
                         (ReinspectionResolutionTests.F, "visual:g01", 7, coverage.RESOLUTION_RULE))
        self.assertEqual(len(json.loads(row["resolved_by_json"])), 2)
        self.assertIn("label", json.loads(row["detail_json"])["reason"])
        unresolved = ReinspectionResolutionTests().compute(link=False)
        coverage.persist(store, self.episode, unresolved)                 # coverage rows are replaced ...
        self.assertEqual(store.one("SELECT status FROM evidence_coverage WHERE evidence_id=?",
                                   (ReinspectionResolutionTests.F,))[0], "needs_reinspection")
        self.assertEqual(len(store.query("SELECT * FROM coverage_resolutions")), 1)   # ... history is not

if __name__ == "__main__":
    unittest.main()
