"""Re-check V0.2 pilot ``contradiction`` items against the current transcript revision (deterministic).

The V0.2 schema had one ``contradiction`` category, so speech-recognition differences, wording differences
and real disagreements were mixed. This module reports *signals* only:

* which CUE each item cited, and whether that cue's text changed in the current revision;
* the cue-side wording the item pointed at (its ``quote`` and quoted fragments found in the old cue);
* whether the item is about transcript wording: a cue word that the on-screen text spells differently
  (close match), or the item itself describing a recognition/transcription error;
* whether those differing words are still present in the current revision.

Outcomes: ``resolved_by_human_revision`` | ``partially_resolved`` | ``still_present_in_source`` (transcript
wording) and ``not_transcript_wording`` (needs classification as visual-narration discrepancy, ambiguity or
contradiction by review or by the V0.3 learning run). The historical results are read, never modified.
"""

from __future__ import annotations

import difflib
import json
import re

from ..transcript import revisions as rv
from ..workspace import Workspace

_QUOTED = re.compile(r"'([^']{2,120})'|\"([^\"]{2,120})\"")
_WORD = re.compile(r"[0-9A-Za-zÀ-ɏ]+")
_TRANSCRIPTION = re.compile(r"(?i)speech[- ]recognition|\bASR\b|recognition error|transcri|spell")


def _words(text: str) -> list[str]:
    return [w.casefold() for w in _WORD.findall(text or "")]


def _close(word: str, candidates: set[str]) -> str | None:
    best = max(candidates, key=lambda c: difflib.SequenceMatcher(a=word, b=c).ratio(), default=None)
    if best and difflib.SequenceMatcher(a=word, b=best).ratio() >= 0.6:
        return best
    return None


def assess_item(item: dict, old_cues: dict[str, dict], new_by_seq: dict[int, dict]) -> dict:
    cue_ids = [i for i in item.get("evidence_ids", []) if i.startswith("CUE-")]
    cited = [old_cues[c] for c in cue_ids if c in old_cues]
    old_text = " ".join(c["text"] for c in cited)
    new_text = " ".join(new_by_seq[c["seq"]]["text"] for c in cited if c["seq"] in new_by_seq)
    changed = [c["cue_id"] for c in cited if c["seq"] in new_by_seq and new_by_seq[c["seq"]]["text"] != c["text"]]
    fragments = [item["quote"]] if item.get("quote") else []
    fragments += [a or b for a, b in _QUOTED.findall(item.get("statement", ""))]
    old_words = set(_words(old_text))
    cue_side = [f for f in fragments if _words(f) and set(_words(f)) <= old_words]
    visible = set(_words(item.get("visible_text", "")))
    differing: dict[str, str | None] = {}
    for fragment in cue_side:
        for word in _words(fragment):
            if word not in visible:
                differing[word] = _close(word, visible - old_words) if visible else None
    close_matched = {w: m for w, m in differing.items() if m}
    labelled = bool(_TRANSCRIPTION.search(item.get("statement", "")))
    transcript_wording = bool(cue_side) and (bool(close_matched) or labelled)
    new_words = set(_words(new_text))
    signal_words = sorted(close_matched) if close_matched else sorted(differing)
    if not transcript_wording:
        outcome = "not_transcript_wording"
        remaining: list[str] = []
    else:
        remaining = [w for w in signal_words if w in new_words]
        if not remaining:
            outcome = "resolved_by_human_revision"
        elif changed and len(remaining) < len(signal_words):
            outcome = "partially_resolved"
        else:
            outcome = "still_present_in_source"
    return {"cues": cue_ids, "cue_text_changed": changed, "old_text": old_text, "new_text": new_text,
            "cue_side_fragments": cue_side, "differing_words": {w: m for w, m in differing.items()},
            "model_labelled_transcription": labelled, "transcript_wording": transcript_wording,
            "words_still_present": remaining, "outcome": outcome,
            "signal": (f"{','.join(signal_words)} -> still present: {','.join(remaining) or 'none'}"
                       if transcript_wording else ("cited cue changed" if changed else "cited cue unchanged"))}


def reassess_pilot_findings(ws: Workspace, episode_id: str) -> dict:
    store = ws.store
    current = rv.current_revision(store, episode_id)
    if current is None:
        raise rv.RevisionError("episode has no transcript revision")
    new_by_seq = {c["seq"]: c for c in rv.revision_cues(store, current.id)}
    old_cues: dict[str, dict] = {}
    for rev in rv.revisions(store, episode_id):
        for c in rv.revision_cues(store, rev.id):
            old_cues[c["cue_id"]] = c
    items, n = [], 0
    tasks = store.query("SELECT id, kind, result_path FROM ai_tasks WHERE episode_id=? AND kind LIKE 'pilot_%' AND "
                        "status='complete' ORDER BY CASE kind WHEN 'pilot_segment' THEN 0 ELSE 1 END, id", (episode_id,))
    for task in tasks:
        result = json.loads(ws.resolve(task["result_path"]).read_text(encoding="utf-8"))
        for index, item in enumerate(result.get("items", [])):
            if item.get("category") != "contradiction":
                continue
            n += 1
            entry = {"n": n, "task": task["id"], "item_index": index, "statement": item.get("statement", ""),
                     "evidence_ids": item.get("evidence_ids", [])}
            entry.update(assess_item(item, old_cues, new_by_seq))
            items.append(entry)
    counts: dict[str, int] = {}
    for i in items:
        counts[i["outcome"]] = counts.get(i["outcome"], 0) + 1
    return {"episode": episode_id, "against_revision": current.revision, "against_state": current.review_state,
            "total": len(items), "counts": counts, "items": items,
            "note": "Signals are deterministic and heuristic. Items marked not_transcript_wording still need "
                    "classification (visual-narration discrepancy, ambiguity, contradiction or unsupported); "
                    "nothing here is resolved by outside knowledge."}
