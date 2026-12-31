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
from typing import Any

from ..ai.runner import AIPolicyError
from ..core.provenance import channels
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
def classify_support(record: dict, cues: dict[str, dict], *, status: str) -> dict[str, Any]:
    """What stands behind a record, by source channel. ``cues``: {cue id: {caption_match, audio_match, open}}."""
    ids = record.get("evidence_ids", [])
    cited = [cues[i] for i in ids if i in cues]
    has_cue = any(i.startswith("CUE-") for i in ids)
    visual = any(i.startswith(("FRM-", "ROI-")) for i in ids)
    caption = bool(cited) and all(c["caption_match"] for c in cited)
    audio = bool(cited) and all(c["audio_match"] for c in cited)
    open_ = [o for c in cited for o in c["open"] if o["category"] in CONFLICT]
    kinds = (["whisper_generated_srt"] if has_cue else []) + (["local_asr_output"] if audio else []) + \
        (["local_ocr_output"] if caption else []) + (["retained_frame"] if visual else [])
    seen = channels(kinds)
    labels = (["machine_supported"] if status == "supported" else []) + (["caption_supported"] if caption else []) + \
        (["audio_supported"] if audio else []) + (["visual_supported"] if visual else []) + \
        (["unresolved_conflict"] if open_ else (["cross_modal_agreement"] if len(seen) >= 2 else [])) + \
        (["excluded"] if status == "rejected" else [])
    return {"labels": labels, "channels": sorted(seen), "open_conflicts": open_,
            "note": "agreement between channels is not verification and says nothing about practical correctness"}


def package_support_cues(index_cues: dict[str, dict]) -> dict[str, dict]:
    """The support view of the cues in a provisional package."""
    from ..transcript.textnorm import tokenize
    norm = lambda t: [x.norm for x in tokenize(t or "")]             # noqa: E731
    out = {}
    for cid, c in index_cues.items():
        want, open_ = norm(c["text"]), c.get("open_differences", [])
        held = lambda other: bool(want) and f" {' '.join(want)} " in f" {' '.join(norm(other))} "   # noqa: E731
        out[cid] = {"caption_match": not open_ and held(c.get("caption_text")), "audio_match": held(c.get("audio_text")),
                    "open": open_}
    return out


def annotate(output: dict, validation: dict, index: dict) -> dict:
    """Provisional rules on top of the unchanged validator. They only ever lower a status."""
    cues = package_support_cues(index["cues"])
    for rec, v in zip(output.get("records", []), validation["records"]):
        support = classify_support(rec, cues, status=v["status"])
        if v["status"] == "supported" and support["open_conflicts"]:
            o = support["open_conflicts"][0]
            v["status"] = "flagged"
            v["reasons"] = v["reasons"] + [f"rests on an undecided {o['category'].replace('_', ' ')}: "
                                           f"'{o['transcript'][:60]}' / '{o['other'][:60]}'"]
        narrated = (rec.get("numeric") or {}).get("value_kind") == "narrated"
        if v["status"] == "supported" and narrated and not {"caption_supported"} & set(support["labels"]):
            v["status"] = "flagged"
            v["reasons"] = v["reasons"] + ["a narrated number that no caption confirms"]
        v["support"] = classify_support(rec, cues, status=v["status"])
    counts: dict[str, int] = {}
    for v in validation["records"]:
        counts[v["status"]] = counts.get(v["status"], 0) + 1
    validation["counts"], validation["pathway"] = counts, PROVISIONAL
    return validation


def is_provisional_record(record_json: str | dict) -> bool:
    rec = json.loads(record_json) if isinstance(record_json, str) else record_json
    return rec.get("pathway") == PROVISIONAL


__all__ = ["STRICT", "PROVISIONAL", "PROVISIONAL_PROMPT_VERSION", "NOT_ACTIVE", "SYNTHESIS", "PathwayError", "pathway",
           "activated", "require_active", "mark_workspace", "ready", "cue_view", "classify_support",
           "package_support_cues", "annotate", "is_provisional_record", "PACKAGE_CUE_KEYS"]
