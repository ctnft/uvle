"""Deterministic validation of learning outputs (logical pass 7, the non-AI half).

Nothing here judges whether a lesson is *true*. It checks that each output faithfully reflects the
evidence it cites (ADR-006): IDs exist, quotes are verbatim, numbers are grounded in the right modality,
classifications follow the origin rules, pixel estimates never become source claims, and generalisation
is labelled. Rejected items are kept with their reasons; nothing is repaired by guessing.

Outcomes per item: ``supported`` (all checks pass), ``flagged`` (kept, with warnings a human should
read), ``rejected`` (fails a hard rule; never used downstream).
"""

from __future__ import annotations

import re
from typing import Any

from ..ai.pilot import claim_numbers
from ..util.text import normalise_for_quote, numbers_in
from .records import FINDING_CLASSES

TRANSCRIPTION_WORDING = re.compile(r"(?i)speech[- ]recognition|\bASR\b|recognition error|transcription|mis-?spell|"
                                   r"subtitle (?:reads|spells|says)")
PRACTICAL_CLAIM = re.compile(r"(?i)profitab|guarantee|win[- ]rate|always wins?|validated (?:trading )?strateg|"
                             r"proven (?:strategy|edge)|risk[- ]free")
# Practical-claim rule v2 (ADR-025). A match is exempt only when the sentence around it says that success is NOT
# established; everything else, including hedged ("may be profitable"), partial ("not only profitable") and mixed
# wording, stays flagged. Each exemption is bounded to the words around the term; there is no sentence-wide
# "contains a negation" exemption.
_FILLER = r"(?:\s+(?:a|an|the|be|been|being|is|are|was|were|any|ever|necessarily|itself|yet|always|by\s+itself))*"
# negation / limitation directly before the term: "not guaranteed", "no win rate", "does not guarantee", "isn't risk-free"
_NEGATION_BEFORE = re.compile(r"(?i)(?:\b(?:not|no|never|without|cannot|nothing|nor|tidak|bukan|tanpa|belum)|n't)"
                              + _FILLER + r"\s+$")
# uncertainty predicate directly after the term: "win rate is unknown", "profitability is not established"
_UNCERTAIN_AFTER = re.compile(r"(?i)^\w*(?:\s+(?:is|are|was|were|remains?|has|have)(?:\s+been)?)?\s+"
                              r"(?:not\s+(?:been\s+)?(?:established|stated|given|shown|known|measured|tested|proven|verified|"
                              r"validated|demonstrated)|unknown|unverified|unproven|untested|unmeasured|unclear)\b")
# warning imperative before the term, within a short clause: "never assume it is risk-free", "do not treat X as proven"
_WARNING_BEFORE = re.compile(r"(?i)\b(?:do\s+not|don't|never|jangan)\s+(?:assume|treat|consider|expect|rely\s+on|"
                             r"present|call|anggap)\b[^.;:!?]{0,40}$")
RULES_VERSION = "learn-validate-v2"            # v2: practical-claim rule with bounded exemptions


def practical_claim_exemption(text: str, start: int, end: int) -> str:
    """Why the practical-success term at ``text[start:end]`` is not a claim, or '' when it is one."""
    before, after = text[max(0, start - 60):start], text[end:end + 60]
    if _NEGATION_BEFORE.search(before):
        return "negation"
    if _UNCERTAIN_AFTER.search(after):
        return "uncertainty"
    if _WARNING_BEFORE.search(before):
        return "warning"
    return ""


def practical_claim_terms(text: str) -> list[str]:
    """Practical-success terms in ``text`` that are asserted rather than negated, doubted or warned against."""
    return [m.group(0) for m in PRACTICAL_CLAIM.finditer(text)
            if not practical_claim_exemption(text, m.start(), m.end())]
TIME_TOLERANCE_S = 2.0


def _evidence_time(eid: str, pkg: dict) -> tuple[float, float] | None:
    if eid in pkg["cues"]:
        c = pkg["cues"][eid]
        return c["start_s"], c["end_s"]
    if eid in pkg["frames"]:
        t = pkg["frames"][eid]["time_s"]
        return t, t
    return None


def _visible_numbers(eids: list[str], pkg: dict) -> set[str]:
    found: set[str] = set()
    for eid in eids:
        obs = pkg["frames"].get(eid, {}).get("observation") or {}
        found |= numbers_in(obs.get("visible_text", ""))
        for n in obs.get("numbers", []) or []:
            found |= numbers_in(n.get("text", ""))
    return found


def _cue_numbers(eids: list[str], pkg: dict) -> set[str]:
    return set().union(*[numbers_in(pkg["cues"][e]["text"]) for e in eids if e in pkg["cues"]]) if eids else set()


def evidence_index(cues: list[dict], frames: list[dict]) -> dict:
    """Package-side index used by every validator: ``cues`` {id: {text,start_s,end_s}}, ``frames``
    {id: {time_s, attached, observation}} where ``observation`` is an *accepted* visual observation."""
    return {"cues": {c["id"]: c for c in cues}, "frames": {f["id"]: f for f in frames}}


# -- visual pass ------------------------------------------------------------------------------------------
def validate_visual(output: dict, supplied: dict[str, dict], files_read: list[str] | None,
                    min_chars: int) -> dict:
    """``supplied``: {frame_id: {"time_s", "file"}} attached to the call. ``files_read``: verified Read targets
    (task-relative) or None when tool logs were not available."""
    file_of = {fid: f["file"] for fid, f in supplied.items()}
    read = set(files_read) if files_read is not None else None
    accepted, rejected, warnings = [], [], []
    seen: set[str] = set()
    for index, obs in enumerate(output.get("observations", [])):
        reasons, flags = [], []
        fid = obs.get("frame_id")
        if fid not in supplied:
            reasons.append(f"frame {fid} was not supplied in this call")
        else:
            if fid in seen:
                flags.append("duplicate observation for this frame")
            seen.add(fid)
            if read is not None and file_of[fid] not in read:
                reasons.append("described without a verified Read of the image file")
        if len(obs.get("description", "").strip()) < min_chars:
            flags.append(f"description shorter than {min_chars} characters (not a meaningful observation)")
        visible = numbers_in(obs.get("visible_text", ""))
        for n in obs.get("numbers", []) or []:
            if not numbers_in(n.get("text", "")) <= visible:
                flags.append(f"number {n.get('text')!r} is not in visible_text")
        if claim_numbers(obs.get("description", "")) - visible - {"0"}:
            flags.append("description states numbers that are not in visible_text")
        entry = {"index": index, **obs}
        if reasons:
            rejected.append(entry | {"rejected_because": reasons})
        else:
            accepted.append(entry | ({"flags": flags} if flags else {}))
    viewed = output.get("frames_viewed", [])
    unknown_viewed = [f for f in viewed if f not in supplied]
    if unknown_viewed:
        warnings.append(f"frames_viewed lists frames that were not supplied: {unknown_viewed}")
    if read is not None:
        claimed_not_read = [f for f in viewed if f in supplied and file_of[f] not in read]
        if claimed_not_read:
            warnings.append(f"frames_viewed claims frames that tool logs show were not opened: {claimed_not_read}")
        outside = [p for p in read if p.startswith("outside:")]
        if outside:
            warnings.append(f"Read targets outside the task directory: {outside}")
    times = {fid: f["time_s"] for fid, f in supplied.items()}
    transition_errors = []
    for n, step in enumerate(output.get("transitions", [])):
        a, b = step.get("from_frame"), step.get("to_frame")
        if a not in times or b not in times:
            transition_errors.append(f"transition {n}: unknown frame")
        elif times[a] > times[b]:
            transition_errors.append(f"transition {n}: from_frame is later than to_frame")
    return {"accepted": accepted, "rejected": rejected, "warnings": warnings,
            "transition_errors": transition_errors, "access_verified": read is not None,
            "files_read": sorted(read) if read is not None else None,
            "embedded_instructions": output.get("embedded_instructions", [])}


# -- knowledge records --------------------------------------------------------------------------------------
def validate_record(rec: dict, pkg: dict, local_ids: set[str]) -> tuple[str, list[str], list[str]]:
    """Return (status, hard_reasons, flags) for one knowledge record."""
    reasons: list[str] = []
    flags: list[str] = []
    ids = rec.get("evidence_ids", [])
    unknown = [i for i in ids if _evidence_time(i, pkg) is None]
    if unknown:
        reasons.append(f"unknown evidence ids {unknown}")
    cues = [i for i in ids if i in pkg["cues"]]
    visuals = [i for i in ids if i in pkg["frames"]]
    cls = rec.get("claim_class")
    statement = rec.get("statement", "")
    cue_text = " ".join(pkg["cues"][c]["text"] for c in cues)
    cue_nums, vis_nums = _cue_numbers(cues, pkg), _visible_numbers(visuals, pkg)
    stated = claim_numbers(statement)

    if cls == "explicit_narrated_claim":
        if not cues:
            reasons.append("explicit_narrated_claim must cite a CUE")
        quote = rec.get("quote", "")
        if not quote:
            reasons.append("explicit_narrated_claim needs a verbatim quote")
        elif normalise_for_quote(quote) not in normalise_for_quote(cue_text):
            reasons.append("quote not found verbatim in the cited cues (the transcript is never corrected)")
        allowed = cue_nums | (vis_nums if rec.get("modality") == "combined" else set())
        if stated - allowed:
            reasons.append(f"numbers not in cited evidence: {sorted(stated - allowed)}")
        if rec.get("attribution") != "instructor":
            reasons.append("a narrated claim is attributed to the instructor")
    elif cls == "direct_visual_observation":
        if not visuals:
            reasons.append("direct_visual_observation must cite a frame or region")
        unobserved = [v for v in visuals if not pkg["frames"][v].get("observation") and not pkg["frames"][v].get(
            "attached")]
        if visuals and len(unobserved) == len(visuals):
            reasons.append("cited frames have no accepted visual observation and were not attached")
        if numbers_in(rec.get("visible_text", "")) - vis_nums:
            reasons.append(f"visible_text numbers not in the accepted observations: "
                           f"{sorted(numbers_in(rec.get('visible_text', '')) - vis_nums)}")
        if stated - vis_nums - cue_nums:
            flags.append(f"statement numbers not grounded in observations: {sorted(stated - vis_nums - cue_nums)}")
    elif cls == "evidence_derived_conclusion":
        if not ids:
            reasons.append("evidence_derived_conclusion must cite its basis")
        numeric = rec.get("numeric") or {}
        if stated - cue_nums - vis_nums and numeric.get("value_kind") != "calculated":
            reasons.append(f"numbers not grounded in cited evidence: {sorted(stated - cue_nums - vis_nums)}")
    elif cls == "ai_inference":
        if rec.get("attribution") != "ai":
            reasons.append("ai_inference must be attributed to ai")
        if stated - cue_nums - vis_nums:
            flags.append(f"inference uses numbers not in cited evidence: {sorted(stated - cue_nums - vis_nums)}")
    elif cls == "contradiction":
        if len(ids) < 2:
            reasons.append("contradiction must cite at least two pieces of evidence")
        if TRANSCRIPTION_WORDING.search(statement):
            reasons.append("a suspected transcription error is not a knowledge contradiction; report it as a "
                           "suspected_transcript_issue finding")
    if cls != "ai_inference" and rec.get("attribution") == "ai" and cls in ("explicit_narrated_claim",
                                                                          "direct_visual_observation"):
        reasons.append("source observations and narrated claims cannot be attributed to ai")

    # Numbers: modality of each value, anchors, ranges.
    numeric = rec.get("numeric")
    if rec.get("kind") == "numerical_claim" and not numeric:
        reasons.append("numerical_claim needs a numeric block")
    if numeric:
        values = set().union(*[numbers_in(v) for v in numeric.get("values_text", [])]) if numeric.get(
            "values_text") else set()
        kind = numeric.get("value_kind")
        if kind == "narrated" and values - cue_nums:
            reasons.append(f"narrated values not in cited cues: {sorted(values - cue_nums)}")
        elif kind == "visible" and values - vis_nums:
            reasons.append(f"visible values not in accepted observations of cited frames: {sorted(values - vis_nums)}")
        elif kind == "calculated":
            if not numeric.get("formula") or not numeric.get("inputs"):
                reasons.append("calculated values need a formula and input records")
            missing = [i for i in numeric.get("inputs", []) if i not in local_ids]
            if missing:
                reasons.append(f"calculation inputs not found: {missing}")
            flags.append("calculation is not machine-checked")
        elif kind == "geometry_estimate":
            if cls != "ai_inference" or rec.get("attribution") != "ai":
                reasons.append("values estimated from illustration geometry are AI inference, never source claims")
            flags.append("estimated from drawing geometry: not a verified price or ratio")
        elif kind == "unverified":
            flags.append("numeric value is unverified")
        for bound in ("low", "high"):
            if bound in numeric and f"{numeric[bound]:g}" not in values:
                reasons.append(f"numeric.{bound} {numeric[bound]:g} does not appear in values_text")
        if "low" in numeric and "high" in numeric and numeric["low"] > numeric["high"]:
            reasons.append("numeric.low is greater than numeric.high")
        if numeric.get("anchor_ambiguous"):
            flags.append("measurement anchor is ambiguous (recorded, not resolved)")
        if not numeric.get("anchor") and kind in ("narrated", "visible") and rec.get("kind") == "numerical_claim":
            flags.append("no measurement anchor recorded")

    for n, tr in enumerate(rec.get("time_ranges", [])):
        if tr["end_s"] < tr["start_s"]:
            reasons.append(f"time range {n} ends before it starts")
            continue
        spans = [s for s in (_evidence_time(i, pkg) for i in ids) if s]
        if spans and not any(tr["start_s"] - TIME_TOLERANCE_S <= e and s <= tr["end_s"] + TIME_TOLERANCE_S
                             for s, e in spans):
            flags.append(f"time range {n} does not overlap the cited evidence")
    for step in rec.get("steps", []) or []:
        bad = [i for i in step.get("evidence_ids", []) if _evidence_time(i, pkg) is None]
        if bad:
            reasons.append(f"procedure step {step.get('order')} cites unknown evidence {bad}")
    missing_deps = [d for d in rec.get("depends_on", []) or [] if d not in local_ids]
    if missing_deps:
        flags.append(f"depends_on refers to unknown records {missing_deps}")
    if rec.get("scope") == "reusable_principle" and not rec.get("generalization_note"):
        flags.append("generalised beyond this episode without a generalization_note (inference label)")
    if practical_claim_terms(statement + " " + rec.get("explanation", "")):
        flags.append("mentions practical success or validation: source-grounded knowledge is never a validated "
                     "strategy (practical_validation = not_validated)")
    status = "rejected" if reasons else ("flagged" if flags else "supported")
    return status, reasons, flags


def validate_finding(f: dict, pkg: dict, episode_short: str) -> tuple[str, list[str]]:
    reasons = []
    ids = f.get("evidence_ids", [])
    unknown = [i for i in ids if _evidence_time(i, pkg) is None]
    if unknown:
        reasons.append(f"unknown evidence ids {unknown}")
    cls = f.get("classification")
    cues = [i for i in ids if i in pkg["cues"]]
    visuals = [i for i in ids if i in pkg["frames"]]
    if cls not in FINDING_CLASSES:
        reasons.append("unknown classification")
    if cls == "suspected_transcript_issue":
        if not cues:
            reasons.append("a suspected transcript issue must cite the CUE concerned")
        quote = f.get("quote")
        if quote and normalise_for_quote(quote) not in normalise_for_quote(" ".join(pkg["cues"][c]["text"]
                                                                                    for c in cues)):
            reasons.append("quote not found verbatim in the cited cue")
    elif cls == "visual_narration_discrepancy" and (not cues or not visuals):
        reasons.append("a visual-narration discrepancy cites at least one CUE and one frame")
    elif cls == "internal_instructional_contradiction" and len(ids) < 2:
        reasons.append("an internal contradiction cites at least two pieces of evidence")
    elif cls == "cross_source_contradiction":
        sources = {i.split("-")[1] for i in ids if i.count("-") >= 2}
        if len(sources) < 2 or sources == {episode_short}:
            reasons.append("a cross-source contradiction needs evidence from two different sources")
    elif cls == "unresolved_ambiguity" and not ids:
        reasons.append("an ambiguity must cite the evidence concerned")
    return ("rejected" if reasons else "open"), reasons


def validate_synthesis(output: dict, pkg: dict, episode_short: str) -> dict[str, Any]:
    records = output.get("records", [])
    local_ids = [r.get("local_id") for r in records]
    dupes = sorted({i for i in local_ids if local_ids.count(i) > 1})
    results = []
    for index, rec in enumerate(records):
        status, reasons, flags = validate_record(rec, pkg, set(local_ids))
        if rec.get("local_id") in dupes:
            status, reasons = "rejected", reasons + ["duplicate local_id"]
        results.append({"index": index, "local_id": rec.get("local_id"), "status": status, "reasons": reasons,
                        "flags": flags})
    findings = []
    for index, f in enumerate(output.get("findings", [])):
        status, reasons = validate_finding(f, pkg, episode_short)
        findings.append({"index": index, "status": status, "reasons": reasons})
    ctx = output.get("lesson_context", {})
    ctx_unknown = [i for i in ctx.get("evidence_ids", []) if _evidence_time(i, pkg) is None]
    valid_local = {r["local_id"] for r in results if r["status"] != "rejected"}
    probes = []
    for index, p in enumerate(output.get("comprehension_probes", [])):
        missing = [k for k in p.get("knowledge_ids", []) if k not in valid_local]
        probes.append({"index": index, "status": "rejected" if missing else "accepted",
                       "reasons": [f"refers to missing or rejected records {missing}"] if missing else []})
    counts: dict[str, int] = {}
    for r in results:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    return {"rules_version": RULES_VERSION, "records": results, "findings": findings, "probes": probes,
            "counts": counts,
            "lesson_context_unknown_ids": ctx_unknown, "embedded_instructions": output.get("embedded_instructions", [])}
