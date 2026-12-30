"""Human adjudication score set (ADR-027) and unchanged-row persistence. Synthetic only, no AI."""

import json
import sqlite3
import time

from tests.support import needs_ffmpeg, same_rows, strip_schema7
from tests.test_cli_v02 import run
from tests.test_learning import FakeLearner, _LessonCase
from tests.test_v03_acceptance_fixes import snapshot, snapshot_file
from uvle.learning import adjudication as adj
from uvle.learning import coverage
from uvle.learning.engine import LearningEngine
from uvle.learning.report import build
from uvle.orchestration.store import SCHEMA_VERSION, ProjectStore


@needs_ffmpeg
class HumanAdjudicationTests(_LessonCase):
    def setUp(self):
        super().setUp()
        self.verify()
        summary = LearningEngine(self.ws, self.episode, domain="test-domain").run(self.runner(FakeLearner()),
                                                                                 self.run_id)
        self.assertEqual(summary["status"], "complete", summary)
        self.store = self.ws.store
        self.ws.path("reports").mkdir(parents=True, exist_ok=True)
        (self.ws.path("reports") / "pkg.md").write_text("synthetic review package\n", encoding="utf-8")

    def result(self):
        return self.store.one("SELECT * FROM comprehension_results ORDER BY id LIMIT 1")

    def case_decision(self, row=None, **over):
        row = row or self.result()
        facts = adj.comprehension_facts(json.loads(row["case_json"]), json.loads(row["answer_json"] or "null"))
        citation = ("incomplete" if facts["missing_expected"] else
                    "complete_with_additional" if facts["additional_cited"] else "complete")
        d = {"kind": "comprehension_case", "subject": row["case_id"], "decision": "correct",
             "subject_sha256": adj.answer_digest(row),
             "dimensions": {"semantic": "correct", "citation": citation,
                            "verdict_classification": facts["verdict_classification"]},
             "findings": ["synthetic finding"]}
        d.update(over)
        return d

    def knowledge(self, status=None):
        sql = "SELECT * FROM knowledge_records" + (" WHERE validation_status=?" if status else "") + " ORDER BY id"
        return self.store.one(sql + " LIMIT 1", (status,) if status else ())

    def payload(self, *decisions, aset="SET-1"):
        return {"adjudication_set": aset, "method": "synthetic review", "approval": "test", "package": "reports/pkg.md",
                "decisions": list(decisions)}

    def test_decisions_are_separate_bound_and_append_only(self):
        before = {t: snapshot(self.store.conn)[t] for t in ("comprehension_results", "comprehension_regrades",
                                                           "knowledge_records", "knowledge_status_history")}
        rec = self.knowledge()
        kd = {"kind": "knowledge_record", "subject": rec["id"], "decision": "reject_operational",
              "subject_sha256": adj.record_digest(rec), "dimensions": {"reason": "synthetic"}}
        adj.record(self.store, self.episode, self.payload(self.case_decision(), kd), package_sha256="abc")
        after = snapshot(self.store.conn)
        for table, rows in before.items():
            self.assertEqual(after[table], rows, table)                 # originals and validation unchanged
        items = adj.load(self.store, self.episode)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["provenance"]["ai_calls"], 0)
        self.assertEqual(items[0]["provenance"]["package_sha256"], "abc")
        self.assertEqual(adj.excluded_knowledge(self.store, self.episode), {rec["id"]})
        with self.assertRaises(adj.AdjudicationError):                  # append-only within a set
            adj.record(self.store, self.episode, self.payload(self.case_decision(decision="incorrect",
                       dimensions=dict(self.case_decision()["dimensions"], semantic="incorrect"))))
        adj.record(self.store, self.episode, self.payload(self.case_decision(decision="incorrect",
                   dimensions=dict(self.case_decision()["dimensions"], semantic="incorrect")), aset="SET-2"))
        self.assertEqual(adj.latest(self.store, self.episode, "comprehension_case")[self.result()["case_id"]]
                         ["decision"], "incorrect")
        self.assertEqual(len(adj.load(self.store, self.episode)), 3)    # the first decision is kept

    def test_a_changed_subject_refuses_the_whole_file(self):
        good, bad = self.case_decision(), self.case_decision(subject_sha256="0" * 64)
        rows = self.store.query("SELECT * FROM comprehension_results ORDER BY id")
        good = self.case_decision(rows[1])
        with self.assertRaises(adj.AdjudicationError) as ctx:
            adj.record(self.store, self.episode, self.payload(good, bad))
        self.assertIn("hash mismatch", str(ctx.exception))
        self.assertEqual(adj.load(self.store, self.episode), [])          # all or nothing

    def test_deficiencies_cannot_be_erased_by_a_correct_decision(self):
        base = self.case_decision()
        flipped = {"correct": "mismatch", "mismatch": "correct"}[base["dimensions"]["verdict_classification"]]
        wrong_citation = "incomplete" if base["dimensions"]["citation"].startswith("complete") else "complete"
        for dims in (dict(base["dimensions"], verdict_classification=flipped),
                     dict(base["dimensions"], citation=wrong_citation),
                     dict(base["dimensions"], semantic="incorrect")):
            with self.subTest(dims=dims), self.assertRaises(adj.AdjudicationError):
                adj.record(self.store, self.episode, self.payload(dict(base, dimensions=dims)))
        self.assertEqual(adj.load(self.store, self.episode), [])

    def test_knowledge_decisions_survive_revalidation(self):
        rec = self.knowledge()
        adj.record(self.store, self.episode, self.payload(
            {"kind": "knowledge_record", "subject": rec["id"], "decision": "keep_flagged",
             "subject_sha256": adj.record_digest(rec), "dimensions": {"anchor": "unknown"}}), package_sha256=None)
        before = snapshot(self.store.conn)["human_adjudications"]
        self.engine().revalidate()
        self.assertEqual(snapshot(self.store.conn)["human_adjudications"], before)
        supported = self.knowledge("supported")
        if supported is not None:
            self.store.conn.execute("UPDATE knowledge_records SET validation_status='flagged' WHERE id=?",
                                    (supported["id"],))
            changed = self.store.one("SELECT * FROM knowledge_records WHERE id=?", (supported["id"],))
            with self.assertRaises(adj.AdjudicationError):              # confirm needs a supported record
                adj.record(self.store, self.episode, self.payload(
                    {"kind": "knowledge_record", "subject": changed["id"], "decision": "confirm_supported",
                     "subject_sha256": adj.record_digest(changed)}, aset="SET-3"))

    def test_coverage_acknowledgement_needs_a_recorded_resolution(self):
        with self.assertRaises(adj.AdjudicationError):
            adj.record(self.store, self.episode, self.payload(
                {"kind": "coverage_item", "subject": "FRM-x-t00000001", "decision": "acknowledge_resolution",
                 "subject_sha256": "x"}))

    def test_summary_keeps_the_three_dimensions_and_report_shows_them(self):
        rows = self.store.query("SELECT * FROM comprehension_results ORDER BY id")
        adj.record(self.store, self.episode, self.payload(self.case_decision(rows[0])), package_sha256=None)
        s = adj.comprehension_summary(self.store, self.episode, rows)
        self.assertEqual(s["human_correct"], 1)
        originally_passed = rows[0]["outcome"] == "pass"
        self.assertEqual(s["semantically_correct_combined"], s["original_pass"] + (0 if originally_passed else 1))
        self.assertEqual(s["stale_decisions"], [])
        text = build(self.engine())
        self.assertIn("Human adjudication (separate score set", text)
        self.assertIn("not of trading competence", text)

    def test_cli_record_needs_yes_and_views_do_not_write(self):
        path = self.store.path
        decision_file = self.root / "decisions.json"
        decision_file.write_text(json.dumps(self.payload(self.case_decision())), encoding="utf-8")
        self.ws.close()
        before = snapshot_file(path)
        code, _, err = run("--project-root", str(self.root), "adjudicate", "record", "-w", "test-ws",
                           "--file", str(decision_file))
        self.assertEqual(code, 2)
        self.assertIn("--yes", err)
        for argv in (("adjudicate", "list"), ("adjudicate", "digest", "--kind", "comprehension_case", "--subject",
                                                 json.loads(decision_file.read_text())["decisions"][0]["subject"])):
            code, out, err = run("--project-root", str(self.root), *argv, "-w", "test-ws")
            self.assertEqual(code, 0, err)
        self.assertEqual(snapshot_file(path), before)
        code, out, err = run("--project-root", str(self.root), "adjudicate", "record", "-w", "test-ws",
                             "--file", str(decision_file), "--yes")
        self.assertEqual(code, 0, err)
        conn = sqlite3.connect(path)
        try:
            row = conn.execute("SELECT provenance_json FROM human_adjudications").fetchone()
        finally:
            conn.close()
        self.assertEqual(len(json.loads(row[0])["package_sha256"]), 64)

    def test_migration_5_to_6_preserves_artifacts(self):
        path = self.store.path
        self.ws.close()
        conn = sqlite3.connect(path)
        strip_schema7(conn)
        conn.executescript("DROP TABLE human_adjudications; UPDATE meta SET value='5' WHERE key='schema_version';")
        conn.close()
        before = snapshot_file(path)
        store = ProjectStore.open(path, recover=False)
        try:
            self.assertEqual(store.schema_version(), SCHEMA_VERSION)
            after = snapshot(store.conn)
            self.assertEqual(after["human_adjudications"], [])
            for table, rows in before.items():
                if table != "meta":
                    self.assertTrue(same_rows(after[table], rows), table)
        finally:
            store.close()


@needs_ffmpeg
class UnchangedRowsTests(_LessonCase):
    def test_revalidation_does_not_rewrite_unchanged_rows(self):
        self.verify()
        LearningEngine(self.ws, self.episode, domain="test-domain").run(self.runner(FakeLearner()), self.run_id)
        self.engine().revalidate()
        conn = self.ws.store.conn
        before = snapshot(conn)
        time.sleep(0.01)                                   # a rewrite would carry a later timestamp
        self.engine().revalidate()
        after = snapshot(conn)
        for table in ("knowledge_records", "evidence_coverage", "knowledge_status_history"):
            self.assertEqual(after[table], before[table], table)

    def test_coverage_persist_writes_only_changed_rows(self):
        self.verify()
        LearningEngine(self.ws, self.episode, domain="test-domain").run(self.runner(FakeLearner()), self.run_id)
        store = self.ws.store
        report = self.engine().coverage_report()
        coverage.persist(store, self.episode, report)
        before = {r[0]: (r[1], r[2]) for r in store.query("SELECT evidence_id, status, updated_at FROM "
                                                         "evidence_coverage")}
        target = sorted(report["entries"])[0]
        report["entries"][target] = dict(report["entries"][target], status="needs_reinspection")
        dropped = sorted(report["entries"])[-1]
        del report["entries"][dropped]
        time.sleep(0.01)
        coverage.persist(store, self.episode, report)
        after = {r[0]: (r[1], r[2]) for r in store.query("SELECT evidence_id, status, updated_at FROM "
                                                        "evidence_coverage")}
        self.assertNotIn(dropped, after)
        self.assertEqual(after[target][0], "needs_reinspection")
        self.assertNotEqual(after[target][1], before[target][1])
        for eid in after:
            if eid != target:
                self.assertEqual(after[eid], before[eid], eid)


if __name__ == "__main__":
    import unittest
    unittest.main()
