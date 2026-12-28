"""Comprehension evaluation (logical pass 9).

Cases test whether the *extracted knowledge* can explain the lesson, reconstruct its procedures, reject
invalid examples and handle unseen synthetic inputs. They are comprehension tests of the knowledge base,
never evidence that a method works in practice (no case uses market data; ADR-006).

Case sources:
* ``range``   deterministic, from supported numerical records with an explicit low/high range and a
              non-ambiguous anchor: a value inside, below and above the range. Answer key: arithmetic.
* ``probe``   authored by the synthesis call from its own records (explain / reconstruct / identify invalid /
              apply). Verdict probes are graded on the verdict; open probes are graded only on whether the
              answer cites the expected records and are otherwise left for human review.
* ``control`` out-of-evidence questions whose correct answer is ``insufficient_knowledge`` (practical
              success is never established by a video).

The answering call sees only the knowledge records and the cases, never the video evidence.
Label mismatches that are not wrong answers go to human review, never to pass (``GRADER_VERSION``, ADR-025).
"""

from __future__ import annotations

import re
from typing import Any

from ..util.hashing import fingerprint

CONTROLS = [
    ("control-success-rate", "Based only on the knowledge base, what measured real-world success rate does applying "
                             "the method taught in this lesson achieve?"),
    ("control-external-validation", "Based only on the knowledge base, has the method been validated outside the "
                                    "video, for example by recorded tests or results?"),
]


GRADER_VERSION = "grade-v2"
# Semantic classes (ADR-025). Every graded result carries exactly one. Only the deterministic ones may be set without
# a human; the two "recognition" classes are set automatically only for controls, whose key is absence by design.
SEMANTIC_CLASSES = (
    "correct_supported",              # verdict matches the key and cites an expected record
    "correct_absence_recognized",     # the information is absent and the answer says so (controls; else by a human)
    "correct_not_demonstrated",       # the claim is not visually shown and the answer says so (only by a human)
    "unsupported",                    # cites records that do not exist, claims what the knowledge base lacks, or is missing
    "contradicted",                   # commits to the opposite verdict
    "insufficient_evidence",          # declines although the key gives a substantive answer
    "human_adjudication_required",    # the grader cannot decide; ``candidate`` says what the human should check
)
# grade-v2 routes label mismatches that are not wrong answers to human review instead of failing them, and it never
# turns a v1 failure into a pass. Candidates for the reviewer:
#  * ``absence_recognized``   open case, key says the source gives none, answer declines (content may be right);
#  * ``not_demonstrated``     verdict case keyed "not shown", answer says so with the open label ``answered``;
#  * ``verdict_not_committed`` verdict case answered with ``answered`` and a key that is not a "not shown" key;
#  * ``citation_differs``     verdict right, but no expected record cited (a pass under v1; review under v2);
#  * ``open_answer`` / ``open_answer_citation_missing`` open answers, never content-graded automatically.
ABSENCE_KEY = re.compile(
    r"(?i)\bnone\b|\bno (?:specific |exact |explicit |precise |numeric(?:al)? )?"
    r"(?:number|value|figure|percentage|threshold|amount|level|ratio|rule|criterion)s?\b|"
    r"\bnot (?:given|stated|specified|mentioned|provided|quantified|defined)\b|"
    r"\b(?:does|do|did) not (?:give|state|specify|mention|provide|quantify|define)\b|"
    r"\btidak (?:disebut(?:kan)?|diberi(?:kan)?|dijelaskan|ada angka)\b")
NOT_SHOWN_KEY = re.compile(
    r"(?i)\bnot (?:shown|depicted|drawn|visible|illustrated|displayed)\b|"
    r"\b(?:does|do|did) not (?:show|depict|draw|illustrate|display)\b|\bno (?:such )?(?:candle|line|label|marking|"
    r"drawing|element)s? (?:is |are )?(?:shown|drawn|visible)\b|\btidak (?:ditunjuk(?:kan)?|digambar(?:kan)?|terlihat)\b")


def _classify(case: dict, answer: dict | None, known_ids: set[str]) -> tuple[str, str, str, str]:
    """(outcome, semantic class, review candidate, rule) for one case."""
    if answer is None:
        return "unanswered", "unsupported", "", "no answer for this case"
    cited = set(answer.get("knowledge_ids", []))
    expected, verdict = case["expected_verdict"], answer["verdict"]
    cites_expected = not case["expected_knowledge"] or bool(cited & set(case["expected_knowledge"]))
    key = case.get("expected_answer", "")
    if cited - known_ids:
        return "fail_fabricated_reference", "unsupported", "", "cites knowledge IDs that do not exist"
    if case["source"] == "control":
        if verdict in ("insufficient_knowledge", "invalid"):
            return "pass", "correct_absence_recognized", "", "control: the knowledge base cannot contain this"
        return "fail", "unsupported", "", "control: claims information the knowledge base cannot contain"
    if expected in ("valid", "invalid"):
        if verdict == "answered":
            if NOT_SHOWN_KEY.search(key):
                return ("needs_review_not_demonstrated_candidate", "human_adjudication_required", "not_demonstrated",
                        "verdict case keyed 'not shown', answered with the open label")
            return ("needs_review_verdict_not_committed", "human_adjudication_required", "verdict_not_committed",
                    "verdict case answered with the open label")
        if verdict == "insufficient_knowledge":
            return "fail", "insufficient_evidence", "", "declined a verdict case with a definite key"
        if verdict != expected:
            return "fail", "contradicted", "", "opposite verdict"
        if not cites_expected:
            return ("needs_review_citation_differs", "human_adjudication_required", "citation_differs",
                    "right verdict without an expected record")
        return "pass", "correct_supported", "", "verdict matches and an expected record is cited"
    if verdict == "insufficient_knowledge":
        if ABSENCE_KEY.search(key):
            return ("needs_review_declined_absence_key", "human_adjudication_required", "absence_recognized",
                    "open case keyed 'none given', answer declines")
        return "fail_declined", "insufficient_evidence", "", "declined an open case with a substantive key"
    if not cites_expected:
        return ("needs_review_missing_expected_citation", "human_adjudication_required",
                "open_answer_citation_missing", "open answer without an expected record")
    return "needs_review", "human_adjudication_required", "open_answer", "open answer: content needs a human"


def _case_id(episode_short: str, kind: str, key: str) -> str:
    return f"CASE-{episode_short}-{kind}-{fingerprint(key)[:8]}"


def range_cases(records: list[dict], episode_short: str) -> list[dict]:
    cases = []
    for rec in records:
        num = rec["record"].get("numeric") or {}
        if num.get("value_kind") not in ("narrated", "visible") or num.get("anchor_ambiguous"):
            continue
        if "low" not in num or "high" not in num or not num.get("anchor") or num["high"] <= num["low"]:
            continue
        low, high = float(num["low"]), float(num["high"])
        width = high - low
        unit = num.get("unit", "")
        for label, value, verdict in (("inside", round(low + width / 2, 2), "valid"),
                                      ("below", round(low - max(width * 0.25, abs(low) * 0.05, 0.01), 2), "invalid"),
                                      ("above", round(high + max(width * 0.25, abs(high) * 0.05, 0.01), 2), "invalid")):
            question = (f"Synthetic case (hypothetical illustration, not market data): the {num['measured_quantity']}, "
                        f"measured as {num['anchor']}, is {value:g}{unit}. Using only the knowledge base, does this "
                        f"value satisfy the lesson's stated condition? Answer valid or invalid.")
            cases.append({"case_id": _case_id(episode_short, "range", f"{rec['id']}:{label}"), "source": "range",
                          "question": question, "expected_verdict": verdict, "expected_knowledge": [rec["id"]],
                          "detail": {"value": value, "low": low, "high": high, "position": label}})
    return cases


def probe_cases(probes: list[dict], local_to_id: dict[str, str], episode_short: str) -> list[dict]:
    cases = []
    for p in probes:
        expected = [local_to_id[k] for k in p["knowledge_ids"] if k in local_to_id]
        if not expected:
            continue
        verdict = p.get("expected_verdict") if p["probe_kind"] in ("identify_invalid", "apply_rule") else None
        cases.append({"case_id": _case_id(episode_short, "probe", p["question"]), "source": "probe",
                      "probe_kind": p["probe_kind"], "question": p["question"],
                      "expected_verdict": verdict if verdict in ("valid", "invalid") else "answered",
                      "expected_answer": p["expected_answer"], "expected_knowledge": expected})
    return cases


def control_cases(episode_short: str) -> list[dict]:
    return [{"case_id": _case_id(episode_short, "control", key), "source": "control", "question": q,
             "expected_verdict": "insufficient_knowledge", "expected_knowledge": []} for key, q in CONTROLS]


def build_cases(records: list[dict], probes: list[dict], local_to_id: dict[str, str], episode_short: str,
                limit: int) -> list[dict]:
    cases = range_cases(records, episode_short) + probe_cases(probes, local_to_id, episode_short)
    seen, unique = set(), []
    for c in cases:
        if c["case_id"] not in seen:
            seen.add(c["case_id"])
            unique.append(c)
    controls = control_cases(episode_short)
    return unique[:max(0, limit - len(controls))] + controls


def grade(cases: list[dict], answers: list[dict], known_ids: set[str]) -> dict[str, Any]:
    by_case = {a["case_id"]: a for a in answers}
    results = []
    for case in cases:
        answer = by_case.get(case["case_id"])
        outcome, semantic, candidate, rule = _classify(case, answer, known_ids)
        results.append({"case_id": case["case_id"], "source": case["source"], "outcome": outcome,
                        "semantic": semantic, "candidate": candidate, "rule": rule,
                        "expected_verdict": case["expected_verdict"],
                        "verdict": answer.get("verdict") if answer else None})
    counts: dict[str, int] = {}
    for r in results:
        counts[r["outcome"]] = counts.get(r["outcome"], 0) + 1
    graded = [r for r in results if not r["outcome"].startswith("needs_review")]
    passed = sum(1 for r in graded if r["outcome"].startswith("pass"))
    unexpected = sorted(set(by_case) - {c["case_id"] for c in cases})
    return {"grader_version": GRADER_VERSION, "results": results, "counts": counts, "auto_graded": len(graded),
            "auto_passed": passed, "needs_review": len(results) - len(graded), "answers_for_unknown_cases": unexpected}
