"""Episode learning report (Markdown, written to the private workspace ``reports/``).

Facts only: transcript revisions, comparison, legacy-finding re-check, learning stages, coverage,
knowledge by status, findings by class, comprehension outcomes and AI usage. It quotes private lesson
content, so it is never written under ``docs/``.
"""

from __future__ import annotations

import json

from ..transcript import revisions as rv
from . import adjudication
from .engine import LearningEngine
from .legacy import reassess_pilot_findings


def _md(text: str, limit: int = 300) -> str:
    text = " ".join(str(text or "").split()).replace("|", "\\|")
    return text if len(text) <= limit else text[:limit - 1] + "…"


def ai_usage(store, episode_id: str) -> dict:
    rows = store.query("SELECT t.kind, c.outcome, c.duration_ms, c.usage_json FROM ai_calls c JOIN ai_tasks t ON "
                       "t.id = c.task_id WHERE t.episode_id=?", (episode_id,))
    by_kind: dict[str, dict] = {}
    for r in rows:
        u = json.loads(r["usage_json"] or "{}")
        usage = (u.get("usage") or {})
        entry = by_kind.setdefault(r["kind"], {"calls": 0, "outcomes": {}, "seconds": 0.0, "cost_usd_equivalent": 0.0,
                                               "output_tokens": 0, "files_read": 0})
        entry["calls"] += 1
        entry["outcomes"][r["outcome"]] = entry["outcomes"].get(r["outcome"], 0) + 1
        entry["seconds"] += (r["duration_ms"] or 0) / 1000
        entry["cost_usd_equivalent"] += float((usage.get("total_cost_usd") if isinstance(usage, dict) else 0) or 0)
        inner = usage.get("usage") if isinstance(usage.get("usage"), dict) else {}
        entry["output_tokens"] += int(inner.get("output_tokens") or 0)
        entry["files_read"] += len(u.get("files_read") or [])
    return by_kind


def build(engine: LearningEngine) -> str:
    store, ep = engine.store, engine.episode_id
    status = engine.status()
    out: list[str] = [f"# Episode learning report — {ep}", "",
                      "Private: quotes lesson content; stored in the gitignored workspace. Source-grounded knowledge is "
                      "not a validated method, and comprehension tests are not evidence of practical success.", ""]
    revs = rv.revisions(store, ep)
    out += ["## 1. Transcript revisions", "", "| Rev | SHA-256 | State | Cues | File |", "|---|---|---|---|---|"]
    out += [f"| {r.revision} | `{r.sha256[:12]}` | {r.review_state} | {r.cue_count} | {r.file_status} |" for r in revs]
    if len(revs) >= 2:
        cmp_ = rv.compare(store, revs[-2], revs[-1])
        out += ["", f"Revision {cmp_['old_revision']} → {cmp_['new_revision']}: {cmp_['cues_changed']} cue(s) differ "
                    f"(text {cmp_['text_changed']}, timing {cmp_['timing_changed']}).", "",
                "| Cue | Previous | Current |", "|---|---|---|"]
        out += [f"| {c['seq']} | {_md(c['old_text'])} | {_md(c['new_text'])} |" for c in cmp_["changes"]]
    try:
        legacy = reassess_pilot_findings(engine.ws, ep)
    except rv.RevisionError:
        legacy = None
    if legacy and legacy["total"]:
        out += ["", "## 2. V0.2 contradiction items re-checked against the current revision", "",
                "Deterministic signals; `not_transcript_wording` items need classification by review or the V0.3 run.",
                "", "| # | Outcome | Cues | Signal | V0.2 statement |", "|---|---|---|---|---|"]
        out += [f"| {i['n']} | {i['outcome']} | {', '.join(c[-4:] for c in i['cues'])} | {_md(i['signal'], 80)} | "
                f"{_md(i['statement'], 160)} |" for i in legacy["items"]]
        out += ["", "Counts: " + ", ".join(f"{k} {v}" for k, v in legacy["counts"].items())]
    out += ["", "## 3. Learning stages", "", "| Stage | Passes | Status | Note |", "|---|---|---|---|"]
    out += [f"| {s['key']} | {s['passes']} | {s['status']} | {_md(s['note'], 160)} |" for s in status["stages"]]
    out += ["", f"Learning complete: **{status['learning_complete']}**."]
    out += ["", "This means the technical pipeline is complete: every stage is valid and CRITICAL evidence is "
                "covered. It is not demonstrated comprehension: open comprehension answers need human review "
                "(section 7)."]
    if status.get("plan"):
        pl = status["plan"]
        out += [f"Learning plan `{pl['id']}` (revision {pl['revision']}, {pl['origin']}); visual group membership "
                "is fixed (ADR-024)."]
    out += [f"- {_md(r, 200)}" for r in status["incomplete_because"]]
    cov = status["coverage"]
    out += ["", "## 4. Evidence coverage", "",
            f"File access verified from tool logs: {cov['access_verified']}. CRITICAL frames: {cov['critical_total']}, "
            f"not inspected: {cov['critical_gaps']}. Frames supporting knowledge: {cov['frames_supporting_knowledge']}.",
            "", "| Importance | Status counts |", "|---|---|"]
    out += [f"| {imp} | {', '.join(f'{k} {v}' for k, v in sorted(t.items()))} |" for imp, t in cov["totals"].items()]
    gaps = store.query("SELECT evidence_id, status, importance_reason FROM evidence_coverage WHERE episode_id=? AND "
                       "importance='CRITICAL' AND status<>'inspected' ORDER BY evidence_id", (ep,))
    if gaps:
        out += ["", "Unresolved CRITICAL coverage gaps:", ""] + [f"- `{g['evidence_id']}` {g['status']} "
                                                                 f"({g['importance_reason']})" for g in gaps]
    rows = store.query("SELECT * FROM knowledge_records WHERE episode_id=? ORDER BY transcript_revision_id, kind, id",
                       (ep,))
    out += ["", "## 5. Knowledge records", ""]
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["validation_status"]] = counts.get(r["validation_status"], 0) + 1
    out.append("By status: " + (", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "none"))
    for label, wanted in (("Supported", "supported"), ("Flagged (kept; read the flags)", "flagged"),
                          ("Rejected by deterministic validation", "rejected"),
                          ("Needing revalidation (older transcript revision)", "needs_revalidation")):
        subset = [r for r in rows if r["validation_status"] == wanted]
        if not subset:
            continue
        out += ["", f"### {label} ({len(subset)})", "", "| ID | Kind | Class | Statement | Evidence | Notes |",
                "|---|---|---|---|---|---|"]
        for r in subset:
            v = json.loads(r["validation_json"] or "{}")
            ev = [e["evidence_id"] for e in store.query("SELECT evidence_id FROM knowledge_evidence WHERE knowledge_id=?",
                                                        (r["id"],))]
            notes = "; ".join(v.get("reasons", []) + v.get("flags", []))
            out.append(f"| `{r['id']}` | {r['kind']} | {r['claim_class']} | {_md(r['statement'], 220)} | "
                       f"{', '.join(e[-9:] for e in ev[:6])}{'…' if len(ev) > 6 else ''} | {_md(notes, 200)} |")
    human_k = adjudication.latest(store, ep, "knowledge_record")
    if human_k:
        out += ["", f"### Human dispositions ({len(human_k)}; separate from validation, ADR-027)", "",
                "| ID | Validation status | Human decision | Authoritative / executable | Recorded dimensions |",
                "|---|---|---|---|---|"]
        for kid, h in sorted(human_k.items()):
            facts = h["deterministic"]
            use = ("excluded" if facts.get("excluded_from_authoritative") else "kept") + " / " + \
                  ("eligible" if facts.get("executable_parameter_eligible") else "not eligible")
            out.append(f"| `{kid}` | {facts.get('validation_status')} | {h['decision']} | {use} | "
                       f"{_md(json.dumps(h['dimensions'], ensure_ascii=False), 260)} |")
    findings = store.query("SELECT * FROM findings WHERE episode_id=? ORDER BY classification, id", (ep,))
    out += ["", "## 6. Findings (not knowledge)", ""]
    if findings:
        out += ["| Class | Status | Statement | Evidence |", "|---|---|---|---|"]
        out += [f"| {f['classification']} | {f['status']} | {_md(f['statement'], 260)} | "
                f"{', '.join(e[-9:] for e in json.loads(f['evidence_json']))} |" for f in findings]
    else:
        out.append("None recorded yet.")
    comp = store.query("SELECT * FROM comprehension_results WHERE episode_id=? AND knowledge_fingerprint=(SELECT "
                       "knowledge_fingerprint FROM comprehension_results WHERE episode_id=? ORDER BY id DESC LIMIT 1)",
                       (ep, ep))
    out += ["", "## 7. Comprehension tests", ""]
    if comp:
        oc: dict[str, int] = {}
        for c in comp:
            oc[c["outcome"]] = oc.get(c["outcome"], 0) + 1
        out += ["Outcomes: " + ", ".join(f"{k} {v}" for k, v in sorted(oc.items())), "",
                "| Case | Source | Outcome | Question | Answer |", "|---|---|---|---|---|"]
        for c in comp:
            case, ans = json.loads(c["case_json"]), json.loads(c["answer_json"] or "null") or {}
            out.append(f"| {c['case_id'][-8:]} | {case['source']} | {c['outcome']} | {_md(case['question'], 200)} | "
                       f"{ans.get('verdict', '-')}: {_md(ans.get('answer', ''), 160)} |")
        regrades = store.query("SELECT grader_version, outcome, COUNT(*) AS n FROM comprehension_regrades WHERE "
                               "episode_id=? AND knowledge_fingerprint=? GROUP BY grader_version, outcome",
                               (ep, comp[0]["knowledge_fingerprint"]))
        by_version: dict[str, dict[str, int]] = {}
        for r in regrades:
            by_version.setdefault(r["grader_version"], {})[r["outcome"]] = r["n"]
        for version, counts in sorted(by_version.items()):
            out += ["", f"Re-grade with `{version}` (deterministic, no AI; the original outcomes above are unchanged): "
                    + ", ".join(f"{k} {v}" for k, v in sorted(counts.items()))]
        hs = adjudication.comprehension_summary(store, ep, comp)
        if hs["human_decisions"] or hs["stale_decisions"]:
            out += ["", "Human adjudication (separate score set, ADR-027; the original and re-grade outcomes are "
                    "unchanged):",
                    f"* Original automatic passes: {hs['original_pass']} of {hs['cases']}.",
                    f"* Human decisions: " + ", ".join(f"{k} {v}" for k, v in hs["human_decisions"].items()) + ".",
                    f"* Semantically correct in the combined review: {hs['semantically_correct_combined']} of "
                    f"{hs['cases']}.",
                    f"* Citation deficiencies kept: {len(hs['citation_deficiencies'])} "
                    f"({', '.join(c[-8:] for c in hs['citation_deficiencies']) or 'none'}).",
                    f"* Verdict-classification mismatches kept: {len(hs['verdict_classification_mismatches'])} "
                    f"({', '.join(c[-8:] for c in hs['verdict_classification_mismatches']) or 'none'}).",
                    f"* Undecided: {len(hs['undecided'])}. Decisions for a changed answer (not counted): "
                    f"{len(hs['stale_decisions'])}.",
                    "* This is evidence of source comprehension only, not of trading competence, profitability or "
                    "external validity."]
    else:
        out.append("Not run yet.")
    out += ["", "## 8. AI usage (this episode, all versions)", "",
            "| Task kind | Calls | Outcomes | Wall s | Output tokens | Files read | Cost (API-equivalent, not billed) |",
            "|---|---|---|---|---|---|---|"]
    for kind, u in sorted(ai_usage(store, ep).items()):
        out.append(f"| {kind} | {u['calls']} | {json.dumps(u['outcomes'])} | {u['seconds']:.0f} | {u['output_tokens']} | "
                   f"{u['files_read']} | {u['cost_usd_equivalent']:.2f} |")
    out += ["", "## 9. Limits", "",
            "- Validation checks faithfulness to cited evidence, not truth. External verification: not_verified. "
            "Practical validation: not_validated.",
            "- On-screen text is read by the model (no OCR); visual numbers are grounded only in model observations.",
            "- Comprehension cases are synthetic and graded deterministically where possible; open answers need review.",
            ""]
    return "\n".join(out)
