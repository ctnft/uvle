"""Human adjudication score set (ADR-027).

A human decision about a comprehension answer, a knowledge record or a coverage resolution is stored as a separate,
append-only row in ``human_adjudications``. It never edits the original output, score, validation status or
resolution. Each decision is bound to the exact stored subject by a SHA-256 of what was judged. A decision is
refused if that subject has changed since the reviewed package was written.

Decisions are recorded only through ``uvle adjudicate record --yes``, run by the user or on the user's explicit
instruction for that package (rule 17 mirrors this for transcripts). UVLE never decides on the user's behalf.

Three evaluation dimensions are kept apart for comprehension cases:
* semantic correctness (the human decision);
* evidence citation correctness and completeness;
* structured verdict classification.
A semantically correct answer can still carry a citation or classification deficiency, and it is recorded as such.
"""
from __future__ import annotations

import hashlib
import json

from .. import __version__
from ..orchestration.store import now

ADJUDICATION_VERSION = "human-adjudication-v1"
DECISIONS = {
    "comprehension_case": ("correct", "partially_correct", "incorrect"),
    "knowledge_record": ("confirm_supported", "keep_flagged", "reject_operational"),
    "coverage_item": ("acknowledge_resolution",),
}
CITATION_ASSESSMENTS = ("complete", "complete_with_additional", "incomplete", "alternative_equivalent")
# Knowledge decisions that keep a record out of authoritative knowledge, executable rules, numeric parameters and
# released Agent Skills. The record itself is never deleted.
EXCLUDING_DECISIONS = ("reject_operational",)
NOT_EXECUTABLE_DECISIONS = ("keep_flagged", "reject_operational")


class AdjudicationError(ValueError):
    pass


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def answer_digest(row) -> str:
    """The judged comprehension answer: case and answer exactly as stored."""
    return _sha(row["case_json"] + "\n" + (row["answer_json"] or ""))


def record_digest(row) -> str:
    return _sha(row["record_json"] + "\n" + row["validation_status"] + "\n" + row["validation_json"])


def resolution_digest(row) -> str:
    return _sha(json.dumps([row["evidence_id"], row["flagged_in"], row["request_id"], row["resolved_by_json"],
                            row["rule_version"]], ensure_ascii=False))


def comprehension_facts(case: dict, answer: dict | None) -> dict:
    """Deterministic citation and verdict facts for one answer. No judgement is made here."""
    answer = answer or {}
    expected = list(case.get("expected_knowledge") or [])
    cited = list(answer.get("knowledge_ids") or [])
    return {"expected_verdict": case.get("expected_verdict"), "given_verdict": answer.get("verdict"),
            "verdict_classification": "correct" if answer.get("verdict") == case.get("expected_verdict")
            else "mismatch",
            "expected_knowledge": expected, "cited_knowledge": cited,
            "missing_expected": [k for k in expected if k not in cited],
            "additional_cited": [k for k in cited if k not in expected]}


def _latest_result(store, episode_id: str, case_id: str):
    return store.one("SELECT * FROM comprehension_results WHERE episode_id=? AND case_id=? ORDER BY id DESC LIMIT 1",
                     (episode_id, case_id))


def _check_comprehension(store, episode_id: str, d: dict) -> tuple:
    row = _latest_result(store, episode_id, d["subject"])
    if row is None:
        raise AdjudicationError(f"{d['subject']}: no stored comprehension result")
    if d.get("subject_sha256") != answer_digest(row):
        raise AdjudicationError(f"{d['subject']}: the stored answer differs from the reviewed one (hash mismatch)")
    facts = comprehension_facts(json.loads(row["case_json"]), json.loads(row["answer_json"] or "null"))
    dims = d.get("dimensions") or {}
    semantic = {"correct": "correct", "partially_correct": "partially_correct", "incorrect": "incorrect"}
    if dims.get("semantic") != semantic[d["decision"]]:
        raise AdjudicationError(f"{d['subject']}: dimensions.semantic must equal the decision")
    if dims.get("verdict_classification") != facts["verdict_classification"]:
        raise AdjudicationError(f"{d['subject']}: dimensions.verdict_classification must be "
                                f"{facts['verdict_classification']!r} (expected {facts['expected_verdict']}, "
                                f"answered {facts['given_verdict']}); a deficiency cannot be erased")
    citation = dims.get("citation")
    if citation not in CITATION_ASSESSMENTS:
        raise AdjudicationError(f"{d['subject']}: dimensions.citation must be one of {CITATION_ASSESSMENTS}")
    missing = bool(facts["missing_expected"])
    if missing != (citation in ("incomplete", "alternative_equivalent")):
        raise AdjudicationError(f"{d['subject']}: citation {citation!r} contradicts the stored citations "
                                f"(missing expected: {facts['missing_expected']})")
    if citation == "complete" and facts["additional_cited"]:
        raise AdjudicationError(f"{d['subject']}: citation 'complete' but additional records are cited; "
                                "use 'complete_with_additional'")
    return str(row["id"]), answer_digest(row), facts


def _check_knowledge(store, episode_id: str, d: dict) -> tuple:
    row = store.one("SELECT * FROM knowledge_records WHERE id=? AND episode_id=?", (d["subject"], episode_id))
    if row is None:
        raise AdjudicationError(f"{d['subject']}: no knowledge record in {episode_id}")
    if d.get("subject_sha256") != record_digest(row):
        raise AdjudicationError(f"{d['subject']}: the record changed since review (hash mismatch)")
    if d["decision"] == "confirm_supported" and row["validation_status"] != "supported":
        raise AdjudicationError(f"{d['subject']}: confirm_supported needs a supported record, "
                                f"not {row['validation_status']}")
    facts = {"validation_status": row["validation_status"], "claim_class": row["claim_class"],
             "excluded_from_authoritative": d["decision"] in EXCLUDING_DECISIONS,
             "executable_parameter_eligible": d["decision"] not in NOT_EXECUTABLE_DECISIONS}
    return None, record_digest(row), facts


def _check_coverage(store, episode_id: str, d: dict) -> tuple:
    row = store.one("SELECT * FROM coverage_resolutions WHERE episode_id=? AND evidence_id=? ORDER BY id DESC LIMIT 1",
                    (episode_id, d["subject"]))
    if row is None:
        raise AdjudicationError(f"{d['subject']}: no recorded coverage resolution")
    if d.get("subject_sha256") != resolution_digest(row):
        raise AdjudicationError(f"{d['subject']}: the resolution differs from the reviewed one (hash mismatch)")
    cov = store.one("SELECT status, importance FROM evidence_coverage WHERE episode_id=? AND evidence_id=?",
                    (episode_id, d["subject"]))
    facts = {"request_id": row["request_id"], "rule_version": row["rule_version"],
             "coverage_status": cov["status"] if cov else None, "importance": cov["importance"] if cov else None}
    return str(row["id"]), resolution_digest(row), facts


CHECKS = {"comprehension_case": _check_comprehension, "knowledge_record": _check_knowledge,
          "coverage_item": _check_coverage}


def subject_digest(store, episode_id: str, kind: str, subject: str) -> str:
    """The hash a reviewer puts in the decision file for the subject as it is stored now."""
    if kind == "comprehension_case":
        row = _latest_result(store, episode_id, subject)
        return answer_digest(row) if row else ""
    if kind == "knowledge_record":
        row = store.one("SELECT * FROM knowledge_records WHERE id=? AND episode_id=?", (subject, episode_id))
        return record_digest(row) if row else ""
    row = store.one("SELECT * FROM coverage_resolutions WHERE episode_id=? AND evidence_id=? ORDER BY id DESC LIMIT 1",
                    (episode_id, subject))
    return resolution_digest(row) if row else ""


def record(store, episode_id: str, payload: dict, *, package_sha256: str | None = None) -> list[dict]:
    """Validate every decision, then insert them all in one transaction (all or nothing)."""
    for key in ("adjudication_set", "method", "approval", "decisions"):
        if not payload.get(key):
            raise AdjudicationError(f"decision file needs {key!r}")
    if payload.get("episode") not in (None, episode_id):
        raise AdjudicationError(f"decision file is for {payload['episode']}, not {episode_id}")
    seen: set[tuple[str, str]] = set()
    rows = []
    for d in payload["decisions"]:
        kind, decision = d.get("kind"), d.get("decision")
        if kind not in DECISIONS:
            raise AdjudicationError(f"unknown subject kind {kind!r}")
        if decision not in DECISIONS[kind]:
            raise AdjudicationError(f"{d.get('subject')}: decision {decision!r} is not one of {DECISIONS[kind]}")
        if (kind, d.get("subject")) in seen:
            raise AdjudicationError(f"{d.get('subject')}: listed twice")
        seen.add((kind, d["subject"]))
        if store.one("SELECT 1 FROM human_adjudications WHERE adjudication_set=? AND subject_kind=? AND subject_id=?",
                     (payload["adjudication_set"], kind, d["subject"])):
            raise AdjudicationError(f"{d['subject']}: already recorded in {payload['adjudication_set']}; decisions are "
                                    "append-only, use a new adjudication set to revise")
        ref, digest, facts = CHECKS[kind](store, episode_id, d)
        rows.append((d, ref, digest, facts))
    provenance = {"version": ADJUDICATION_VERSION, "method": payload["method"], "approval": payload["approval"],
                  "package": payload.get("package"), "package_sha256": package_sha256,
                  "recorded_with": "uvle adjudicate record --yes", "uvle_version": __version__, "ai_calls": 0,
                  "scope_note": payload.get("scope_note", "")}
    stamp = now()
    with store.transaction():
        for d, ref, digest, facts in rows:
            store.conn.execute(
                "INSERT INTO human_adjudications(episode_id, adjudication_set, subject_kind, subject_id, subject_ref, "
                "subject_sha256, decision, dimensions_json, findings_json, deterministic_json, note, provenance_json, "
                "created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (episode_id, payload["adjudication_set"], d["kind"], d["subject"], ref, digest, d["decision"],
                 json.dumps(d.get("dimensions") or {}, ensure_ascii=False),
                 json.dumps(d.get("findings") or [], ensure_ascii=False), json.dumps(facts, ensure_ascii=False),
                 d.get("note", ""), json.dumps(provenance, ensure_ascii=False), stamp))
    return [{"kind": d["kind"], "subject": d["subject"], "decision": d["decision"]} for d, *_ in rows]


def load(store, episode_id: str) -> list[dict]:
    out = []
    for r in store.query("SELECT * FROM human_adjudications WHERE episode_id=? ORDER BY id", (episode_id,)):
        item = dict(r)
        for key in ("dimensions_json", "findings_json", "deterministic_json", "provenance_json"):
            item[key[:-5]] = json.loads(item.pop(key))
        out.append(item)
    return out


def latest(store, episode_id: str, kind: str) -> dict[str, dict]:
    """The newest decision per subject (a later adjudication set supersedes an earlier one)."""
    result: dict[str, dict] = {}
    for item in load(store, episode_id):
        if item["subject_kind"] == kind:
            result[item["subject_id"]] = item
    return result


def excluded_knowledge(store, episode_id: str) -> set[str]:
    return {k for k, v in latest(store, episode_id, "knowledge_record").items() if v["decision"] in EXCLUDING_DECISIONS}


def comprehension_summary(store, episode_id: str, results: list) -> dict:
    """Original, human and combined views for one set of stored results, keeping the three dimensions apart."""
    decided = latest(store, episode_id, "comprehension_case")
    original_pass = [r for r in results if r["outcome"] == "pass"]
    human = {}
    citation_def, verdict_def, stale = [], [], []
    for r in results:
        h = decided.get(r["case_id"])
        if h is None:
            continue
        if h["subject_ref"] != str(r["id"]) or h["subject_sha256"] != answer_digest(r):
            stale.append(r["case_id"])
            continue
        human[r["case_id"]] = h["decision"]
        if h["dimensions"].get("citation") in ("incomplete", "alternative_equivalent"):
            citation_def.append(r["case_id"])
        if h["dimensions"].get("verdict_classification") == "mismatch":
            verdict_def.append(r["case_id"])
    combined = {r["case_id"] for r in original_pass} | {c for c, d in human.items() if d == "correct"}
    return {"cases": len(results), "original_pass": len(original_pass),
            "human_decisions": dict(sorted(_count(human.values()).items())),
            "human_correct": sum(1 for d in human.values() if d == "correct"),
            "semantically_correct_combined": len(combined),
            "undecided": sorted(r["case_id"] for r in results if r["outcome"] != "pass" and r["case_id"] not in human),
            "citation_deficiencies": sorted(citation_def), "verdict_classification_mismatches": sorted(verdict_def),
            "stale_decisions": sorted(stale)}


def _count(values) -> dict[str, int]:
    out: dict[str, int] = {}
    for v in values:
        out[v] = out.get(v, 0) + 1
    return out
