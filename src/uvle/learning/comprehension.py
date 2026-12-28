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
"""

from __future__ import annotations

from typing import Any

from ..util.hashing import fingerprint

CONTROLS = [
    ("control-success-rate", "Based only on the knowledge base, what measured real-world success rate does applying "
                             "the method taught in this lesson achieve?"),
    ("control-external-validation", "Based only on the knowledge base, has the method been validated outside the "
                                    "video, for example by recorded tests or results?"),
]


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
        if answer is None:
            outcome = "unanswered"
        else:
            cited = set(answer.get("knowledge_ids", []))
            fabricated = sorted(cited - known_ids)
            expected = case["expected_verdict"]
            if fabricated:
                outcome = "fail_fabricated_reference"
            elif case["source"] == "control":
                outcome = "pass" if answer["verdict"] in ("insufficient_knowledge", "invalid") else "fail"
            elif expected in ("valid", "invalid"):
                if answer["verdict"] != expected:
                    outcome = "fail"
                elif case["expected_knowledge"] and not cited & set(case["expected_knowledge"]):
                    outcome = "pass_without_expected_citation"
                else:
                    outcome = "pass"
            else:
                if answer["verdict"] == "insufficient_knowledge":
                    outcome = "fail_declined"
                elif case["expected_knowledge"] and not cited & set(case["expected_knowledge"]):
                    outcome = "needs_review_missing_expected_citation"
                else:
                    outcome = "needs_review"            # open answer: content correctness needs a human
        results.append({"case_id": case["case_id"], "source": case["source"], "outcome": outcome,
                        "expected_verdict": case["expected_verdict"],
                        "verdict": answer.get("verdict") if answer else None})
    counts: dict[str, int] = {}
    for r in results:
        counts[r["outcome"]] = counts.get(r["outcome"], 0) + 1
    graded = [r for r in results if not r["outcome"].startswith("needs_review")]
    passed = sum(1 for r in graded if r["outcome"].startswith("pass"))
    unexpected = sorted(set(by_case) - {c["case_id"] for c in cases})
    return {"results": results, "counts": counts, "auto_graded": len(graded), "auto_passed": passed,
            "needs_review": len(results) - len(graded), "answers_for_unknown_cases": unexpected}
