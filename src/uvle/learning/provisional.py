"""The provisional multimodal learning pathway (ADR-039), activated by the owner on 2026-12-31.

``strict``       the default and the only source of authoritative knowledge: transcript-dependent passes need a HUMAN_VERIFIED revision (ADR-015).
``provisional``  learns from a machine-reconciled transcript with its captions, audio evidence and open differences.
                 It exists only inside an isolated workspace copy that was marked when it was made. The locked field
                 ``learning.provisional_pathway`` is the switch: were it false, no model call would be possible there.
                 Every call still needs its own approved session.

Provisional records are marked for good: they are never authoritative in the global index, a provisional workspace
compiles no Skill and is never promoted into the workspace it was copied from.
"""
from __future__ import annotations

import json
from typing import Any, Collection

from ..ai.runner import AIPolicyError
from ..core.provenance import KINDS
from . import prompts

STRICT, PROVISIONAL = "strict", "provisional"
PROVISIONAL_PROMPT_VERSION = "learn-synthesis-provisional-v1"
NOT_ACTIVE = "the provisional learning pathway is switched off (learning.provisional_pathway, ADR-039)"
CONFLICT = ("numerical_discrepancy", "semantic_discrepancy", "orthographic_correction", "technical_terminology",
            "unresolved_conflict")

_STRICT_CUES = prompts.SYNTHESIS[prompts.SYNTHESIS.index('- "cues": the HUMAN_VERIFIED'):
                                 prompts.SYNTHESIS.index('- "visual_observations"')]
_PROVISIONAL_CUES = """- "cues": a MACHINE-GENERATED transcript of this segment. No person has verified it. "text" is the reading to
  quote (verbatim). "original_text" is the speech recogniser's wording where a correction was applied, "caption_text"
  is what the video shows on screen (it may be condensed), "audio_text" is a second speech recogniser. The two
  recognisers hear the same audio and can share a mistake: together they are one witness. "open_differences" lists
  readings nobody has decided. Do not choose between them, not even when one looks more plausible: describe what is
  uncertain in "uncertainty", or add a finding "suspected_transcript_issue". Never fill in missing speech. Do not
  build a numerical claim, rule or procedure on words that appear in an open difference.
"""
SYNTHESIS = prompts.SYNTHESIS.replace(_STRICT_CUES, _PROVISIONAL_CUES)


class PathwayError(AIPolicyError):
    pass


def pathway(store) -> str:
    row = store.one("SELECT value FROM meta WHERE key='learning_pathway'")
    return PROVISIONAL if row is not None and row["value"] == PROVISIONAL else STRICT


def activated(cfg) -> bool:
    return cfg.get("learning", "provisional_pathway") is True


def require_active(store, cfg, *, in_session: bool) -> None:
    """The last check before any model call in a provisional workspace: switched on, and inside a session."""
    if pathway(store) != PROVISIONAL:
        return
    if not activated(cfg):
        raise PathwayError(NOT_ACTIVE)
    if not in_session:
        raise PathwayError("a provisional workspace makes model calls only inside an approved session "
                           "(`uvle session create`, `approve`, `run`; ADR-039)")


def mark_workspace(ws) -> None:
    """Make a fresh isolated copy a provisional workspace. There is no way back."""
    from .experiment import isolated_copy_of
    if isolated_copy_of(ws) is None:
        raise PathwayError("only an isolated copy can use the provisional pathway (`workspace clone --provisional`)")
    with ws.store.transaction():
        ws.store.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('learning_pathway', ?)", (PROVISIONAL,))
    # The copy inherits open "transcript not verified" items; they block strict work only.
    from ..collection import review
    for row in ws.store.query("SELECT DISTINCT episode_id FROM review_items WHERE class='transcript_not_verified' AND "
                              "state='open'"):
        review.sync(ws, row["episode_id"])


# -- evidence handed to the model ----------------------------------------------------------------------------------
def ready(ws, revision) -> tuple[bool, str]:
    from ..library import reconcile
    if not activated(ws.config):
        return False, NOT_ACTIVE
    if reconcile.current(ws.store, revision) is None:
        return False, "no current reconciliation of this revision: run `uvle collection reconcile` (no AI)"
    return True, ""


def cue_view(ws, revision, cues: list[dict]) -> list[dict]:
    """The manifest's cues with the reconciled text and the evidence around it."""
    from ..library import reconcile
    rec = {c["cue_id"]: c for c in (reconcile.current(ws.store, revision) or {"cues": []})["cues"]}
    out = []
    for c in cues:
        r = rec.get(c["id"])
        if r is None:                                       # no evidence for this cue: say so, never guess
            out.append(c | {"open_differences": [{"category": "unresolved_conflict", "transcript": c["text"],
                                                  "other": "", "reason": "not compared"}]})
            continue
        view = c | {"text": r["text"], "caption_text": r["caption_text"], "audio_text": r["audio_text"],
                    "open_differences": [{"category": i["category"], "transcript": i["from"], "other": i["to"],
                                          "reason": i["reason"]} for i in r["items"]
                                         if i["disposition"] in ("needs_review", "unresolved")]}
        out.append(view | ({"original_text": r["original_text"]} if r["changed"] else {}))
    return out


PACKAGE_CUE_KEYS = ("caption_text", "audio_text", "original_text", "open_differences")


# -- classification ------------------------------------------------------------------------------------------------
SUPPORT_VERSION = "evidence-support-v2"          # v1 labels stay in the records that were stored with them


def classify_support(record: dict, cues: dict[str, dict], *, status: str, frames: Collection[str] = (),
                     human_review: dict | None = None) -> dict[str, Any]:
    """What is known about the evidence of one record, in separate dimensions (ADR-041). They are not steps of one
    confidence scale: none implies another, and nothing here changes a record's status or eligibility.

    ``cues``: {cue id: {"comparisons": [...], "open": [...], "text"}} for the cues that exist; ``frames``: the frame
    and region ids that exist. A comparison is listed only when it was made."""
    ids = list(dict.fromkeys(record.get("evidence_ids", [])))
    known = set(cues) | set(frames)
    cited = {"cues": [i for i in ids if i in cues], "frames": [i for i in ids if i.startswith("FRM-") and i in known],
             "regions": [i for i in ids if i.startswith("ROI-") and i in known]}
    missing = [i for i in ids if i not in known]
    open_ = [o for i in cited["cues"] for o in cues[i]["open"] if o["category"] in CONFLICT]
    made = [c | {"cue_id": i} for i in cited["cues"] for c in cues[i]["comparisons"]]

    def agrees(against: str) -> bool:            # every cited cue was compared with it, and every comparison agrees
        found = {c["cue_id"]: c["agrees"] for c in made if c["against"] == against}
        return bool(cited["cues"]) and all(found.get(i) for i in cited["cues"])

    caption, asr = agrees("caption_text"), agrees("second_asr")
    labels = [f"{k[:-1]}_cited" for k, v in cited.items() if v]
    labels += ["missing_evidence"] if missing or not ids else []
    labels += ["cue_text_matches_caption"] if caption else []
    labels += ["cue_text_matches_second_asr"] if asr else []          # same audio: not a second witness
    labels += ["unresolved_conflict"] if open_ else []
    labels += ["excluded"] if status == "rejected" else []
    agreement = "not_compared" if not made else "agrees" if caption and not open_ else "partial_or_same_channel" if \
        any(c["agrees"] for c in made) else "does_not_agree"
    return {"version": SUPPORT_VERSION, "labels": labels, "open_conflicts": open_, "dimensions": {
        "evidence_availability": {"status": "missing" if missing or not ids else "available", "missing": missing},
        "evidence_citation": cited,
        "machine_agreement": {"status": agreement, "comparisons": made,
                              "scope": "wording of the cited cues only; frames are cited, never compared here"},
        "semantic_support": _semantic_support(record, [cues[i].get("text") or "" for i in cited["cues"]]),
        "human_review": human_review or {"status": "not_reviewed"},
        "external_verification": {"status": "not_verified"},
        "practical_validation": {"status": "not_validated"}},
        "note": "a citation shows where to look, and matching words are not proof of the claim"}


def _semantic_support(record: dict, cited_text: list[str]) -> dict[str, Any]:
    """The proposition a reviewer would judge. No machine step assesses it, so its status is always
    ``not_assessed``; for a number every part is listed separately, with what the record states about it."""
    out: dict[str, Any] = {"status": "not_assessed", "proposition": record.get("statement", "")}
    num = record.get("numeric")
    if num:
        from ..transcript.textnorm import tokenize
        said = {x.norm for t in cited_text for x in tokenize(t)}
        values = num.get("values_text") or []
        parts = {"value": values, "unit": num.get("unit"), "anchor": num.get("anchor"),
                 # the schema has no field for these two: the reviewer reads them from the statement
                 "direction": None, "applicable_exception": None,
                 "condition": num.get("conditions") or record.get("condition")}
        out["numeric"] = {k: {"stated": v or None, "status": "not_assessed" if v else "not_stated_separately"}
                          for k, v in parts.items()}
        out["numeric"]["value"]["literal_in_cited_cues"] = bool(values) and all(
            x.norm in said for v in values for x in tokenize(v))
        if num.get("anchor_ambiguous"):
            out["numeric"]["anchor"]["status"] = "ambiguous"
    return out


def package_support_cues(index_cues: dict[str, dict]) -> dict[str, dict]:
    """The cues of a provisional package with the comparisons that can be made from the package itself."""
    from ..transcript.textnorm import tokenize
    norm = lambda t: [x.norm for x in tokenize(t or "")]             # noqa: E731
    out = {}
    for cid, c in index_cues.items():
        want, open_ = norm(c["text"]), c.get("open_differences", [])
        held = lambda other: bool(want) and f" {' '.join(want)} " in f" {' '.join(norm(other))} "   # noqa: E731
        made = []
        if c.get("caption_text"):
            made.append(comparison("caption_text", not open_ and held(c["caption_text"]), "package cue evidence"))
        if c.get("audio_text"):
            made.append(comparison("second_asr", held(c["audio_text"]), "package cue evidence"))
        out[cid] = {"comparisons": made, "open": open_, "text": c["text"]}
    return out


def comparison(against: str, agrees: bool, source: str) -> dict[str, Any]:
    """One comparison that was made, with where it is recorded. Both sides are machine readings of the video."""
    kind = {"caption_text": "local_ocr_output", "second_asr": "local_asr_output"}[against]
    return {"against": against, "agrees": bool(agrees), "channel": KINDS[kind].channel, "derived": True, "source": source}


def annotate(output: dict, validation: dict, index: dict) -> dict:
    """Provisional rules on top of the unchanged validator. They only ever lower a status."""
    cues, frames = package_support_cues(index["cues"]), index.get("frames", {})
    for rec, v in zip(output.get("records", []), validation["records"]):
        support = classify_support(rec, cues, status=v["status"], frames=frames)
        missing = support["dimensions"]["evidence_availability"]["missing"]
        if missing and v["status"] != "rejected":             # the validator refuses these too; never rely on one check
            v["status"] = "rejected"
            v["reasons"] = v["reasons"] + [f"cites evidence that does not exist: {', '.join(missing[:5])}"]
        if v["status"] == "supported" and support["open_conflicts"]:
            o = support["open_conflicts"][0]
            v["status"] = "flagged"
            v["reasons"] = v["reasons"] + [f"rests on an undecided {o['category'].replace('_', ' ')}: "
                                           f"'{o['transcript'][:60]}' / '{o['other'][:60]}'"]
        narrated = (rec.get("numeric") or {}).get("value_kind") == "narrated"
        if v["status"] == "supported" and narrated and not {"cue_text_matches_caption"} & set(support["labels"]):
            v["status"] = "flagged"
            v["reasons"] = v["reasons"] + ["a narrated number that no caption confirms"]
        v["support"] = classify_support(rec, cues, status=v["status"], frames=frames)
    counts: dict[str, int] = {}
    for v in validation["records"]:
        counts[v["status"]] = counts.get(v["status"], 0) + 1
    validation["counts"], validation["pathway"] = counts, PROVISIONAL
    return validation


def is_provisional_record(record_json: str | dict) -> bool:
    rec = json.loads(record_json) if isinstance(record_json, str) else record_json
    return rec.get("pathway") == PROVISIONAL


__all__ = ["STRICT", "PROVISIONAL", "PROVISIONAL_PROMPT_VERSION", "NOT_ACTIVE", "SYNTHESIS", "PathwayError", "pathway",
           "activated", "require_active", "mark_workspace", "ready", "cue_view", "classify_support", "comparison", "SUPPORT_VERSION",
           "package_support_cues", "annotate", "is_provisional_record", "PACKAGE_CUE_KEYS"]
