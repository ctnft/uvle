"""Conservative, machine-generated transcript reconciliation (ADR-039).

Input: the stored comparison of one exact revision (ADR-038). Nothing is read, extracted or recognised again. Output:
a separate artifact that keeps the original text of every cue, the reconciled text, and one traceable item per
difference with its evidence and disposition:

* ``applied``       a spelling or technical term that the caption clearly shows, or other words where caption *and*
                    audio agree against the transcript;
* ``not_needed``    formatting only; the original wording is kept;
* ``needs_review``  anything that touches a number, unit, direction, negation or condition, and every replacement of a
                    word that is itself a normal word in this course. Never applied;
* ``unresolved``    condensed captions, missing speech, unreadable or missing evidence. Both readings stay visible.

The artifact is not a transcript revision. It never changes the subtitle file, the active revision, a cue decision or
the verification state, and it is never HUMAN_VERIFIED.
"""
from __future__ import annotations

import difflib
import json
import re
from collections import Counter
from typing import Any

from ..collection import manifest as cm
from ..core.provenance import TRANSCRIPT_ORIGINS
from ..orchestration.store import now
from ..transcript import caption_compare as cc
from ..transcript.assess import cue_decisions
from ..transcript.revisions import Revision, current_revision
from ..transcript.textnorm import NORM_VERSION, critical, joined, tokenize
from ..util.hashing import fingerprint
from .caption_review import _selected, _srt_ts, current_comparison
from .transcript_review import ReviewError

RECONCILE_VERSION = "transcript-reconcile-v3"
DISPOSITIONS = ("applied", "not_needed", "needs_review", "unresolved")
CATEGORIES = ("formatting_normalization", "orthographic_correction", "technical_terminology", "numerical_discrepancy",
              "semantic_discrepancy", "caption_summarization", "missing_speech", "unreadable_evidence",
              "unresolved_conflict")
UNITS = frozenset("rupiah rp dolar dollar usd usdt idr persen percent pip pips lot poin point points tick detik menit "
                  "jam hari minggu bulan tahun kali x r banding ratio rasio ribu juta miliar".split())
# Direction, strength and result, also inside longer words ("melemah", "higher"): never changed without a person.
DIRECTION_STEMS = ("naik", "turun", "lemah", "kuat", "higher", "lower", "beli", "jual", "tembus", "rugi", "untung",
                   "profit", "bullish", "bearish")
MIN_SIMILARITY = 0.65
REAL_WORD_CUES = 2        # a transcript word shown in at least this many captions is a real word, not a misspelling


# -- where the subtitle files come from ----------------------------------------------------------------------------
def declare_origin(ws, collection_ref: str, origin: str, *, note: str, confirmed: bool) -> dict[str, Any]:
    """Record the owner's statement about how the supplied subtitles were made. Append-only; the latest one counts."""
    if origin not in TRANSCRIPT_ORIGINS:
        raise ReviewError(f"origin must be one of {', '.join(TRANSCRIPT_ORIGINS)}")
    if not confirmed or not note.strip():
        raise ReviewError("an origin is your statement about the files: pass --note and --yes")
    col = cm.get(ws.store, collection_ref)
    with ws.store.transaction():
        ws.store.conn.execute("INSERT INTO transcript_origins(collection_id, origin, note, declared_at) VALUES (?,?,?,?)",
                              (col["id"], origin, note.strip(), now()))
    return {"collection": col["id"], "origin": origin}


def transcript_origin(store, episode_id: str) -> str:
    row = store.one("SELECT o.origin FROM transcript_origins o JOIN collection_entries e ON e.collection_id="
                    "o.collection_id JOIN collection_entry_sources s ON s.entry_id=e.id AND s.status='current' "
                    "WHERE s.episode_id=? ORDER BY o.id DESC LIMIT 1", (episode_id,))
    return row["origin"] if row else "supplied_transcript"


# -- rules ---------------------------------------------------------------------------------------------------------
def caption_vocabulary(ws, collection_id: str) -> Counter:
    """How many cues of the collection show each word in their caption."""
    out: Counter = Counter()
    for e in cm.entries(ws.store, collection_id):
        rev = current_revision(ws.store, e["episode_id"])
        cmp_ = current_comparison(ws.store, rev) if rev else None
        for c in cmp_["cues"] if cmp_ else []:
            out.update({t.norm for t in tokenize(c["caption_text"] or "") if t.kind == "word"})
    return out


def classify(diff: dict, style: str, vocab: Counter) -> tuple[str, str, str]:
    """(category, disposition, reason) of one stored difference."""
    kind, x, y = diff["kind"], tokenize(diff["transcript"]), tokenize(diff["caption"])
    if kind == "formatting":
        return "formatting_normalization", "not_needed", "same words, other formatting; the original wording is kept"
    if kind == "caption_unreadable":
        return "unreadable_evidence", "unresolved", diff["reason"]
    if kind in cc.NUMERICAL:
        return "numerical_discrepancy", "needs_review", diff["reason"]
    if kind == "unresolved" and cc._numeric_change(x, y) and x and y:
        return "numerical_discrepancy", "needs_review", "a number differs between the transcript and a condensed caption"
    if kind == "unresolved":
        if style == "summary":
            return "caption_summarization", "unresolved", "the caption is condensed; it does not replace the speech"
        if not x:
            return "missing_speech", "unresolved", "words shown in the caption are not in the transcript"
        return "unresolved_conflict", "unresolved", diff["reason"]
    category = {"possible_typo": "orthographic_correction", "terminology_difference": "technical_terminology"}.get(
        kind, "semantic_discrepancy")
    if not x or not y:
        return category, "needs_review", diff["reason"]
    words = [t.norm for t in x + y]
    if any(re.search(r"\d", w) for w in words) or any(t.numeric for t in x + y) or UNITS & set(words):
        return "numerical_discrepancy", "needs_review", "a number, unit or label with a digit is involved"
    if critical(x) or critical(y) or any(s in w for w in words for s in DIRECTION_STEMS):
        return "semantic_discrepancy", "needs_review", "a direction, negation, condition or trading side is involved"
    known = sorted({t.norm for t in x if t.kind == "word" and vocab[t.norm] >= REAL_WORD_CUES})
    if known:
        return category, "needs_review", f"'{known[0]}' is itself a word in this course, so the meaning may change"
    jx, jy = joined(x), joined(y)
    if diff.get("audio") != "supports_caption":
        if (jx in jy or jy in jx) and abs(len(jx) - len(jy)) >= 2:
            return category, "needs_review", "another form of the word, not only another spelling"
        if cc._ratio(jx, jy) < MIN_SIMILARITY:
            return category, "needs_review", "the words are not close enough to be a plain misspelling"
        if any(t.kind != "word" or vocab[t.norm] < REAL_WORD_CUES for t in y):
            return category, "needs_review", "the caption shows this spelling only once in the course: possibly misread"
    if diff.get("audio") == "supports_transcript":
        return category, "needs_review", "speech recognition heard the transcript's words, the caption shows others"
    if kind == "semantic_conflict" and diff.get("audio") != "supports_caption":
        return category, "needs_review", "other words, and no audio evidence for the caption"
    if kind not in ("possible_typo", "terminology_difference", "semantic_conflict"):
        return category, "needs_review", diff["reason"]
    return category, "applied", ("caption and audio agree against the transcript" if diff.get("audio") ==
                                 "supports_caption" else "the caption clearly shows this spelling")


def _reconcile_cue(c: dict, style: str, vocab: Counter) -> dict[str, Any]:
    items, text = [], c["text"]
    for d in c["differences"]:
        category, disposition, reason = classify(d, style, vocab)
        to = cc._as_read(d["caption"])
        items.append({"category": category, "disposition": disposition, "reason": reason, "span": d.get("span"),
                      "from": d["transcript"], "to": to, "caption_readings": d.get("readings", 0),
                      "audio": d.get("audio")})
    if not c["differences"] and c["outcome"] not in ("exact_match", "normalized_match"):
        items.append({"category": "unreadable_evidence" if c["outcome"].startswith("caption_") else
                      "unresolved_conflict", "disposition": "unresolved", "reason": c["reason"], "span": None,
                      "from": text, "to": "", "caption_readings": 0, "audio": None})
    for i in sorted((i for i in items if i["disposition"] == "applied"), key=lambda i: -i["span"][0]):
        text = text[:i["span"][0]] + i["to"] + text[i["span"][1]:]
    return {"cue_id": c["cue_id"], "seq": c["seq"], "start_ms": c["start_ms"], "end_ms": c["end_ms"],
            "original_text": c["text"], "text": text, "changed": text != c["text"], "outcome": c["outcome"],
            "caption_text": c["caption_text"], "audio_text": c.get("audio_text"), "evidence": c["evidence"],
            "items": items}


# -- artifacts -----------------------------------------------------------------------------------------------------
def current(store, rev: Revision | None) -> dict[str, Any] | None:
    """The reconciliation of this exact revision *and* of its current comparison; anything else is stale."""
    if rev is None:
        return None
    row = store.one("SELECT r.* FROM transcript_reconciliations r JOIN transcript_comparisons c ON c.revision_id="
                    "r.revision_id AND c.inputs_sha256=r.comparison_sha256 AND c.is_current=1 WHERE r.revision_id=? "
                    "AND r.is_current=1", (rev.id,))
    if row is None:
        return None
    data = json.loads(row["result_json"])
    return data if data["reconcile_version"] == RECONCILE_VERSION else None


def reconcile_episode(ws, episode_id: str, vocab: Counter) -> dict[str, Any]:
    store = ws.store
    rev = current_revision(store, episode_id)
    cmp_ = current_comparison(store, rev) if rev else None
    if cmp_ is None:
        raise ReviewError("not compared yet (`collection caption-review`)")
    cues = [_reconcile_cue(c, cmp_["caption_style"], vocab) for c in cmp_["cues"]]
    items = [i for c in cues for i in c["items"]]
    body = {"kind": "machine_reconciled_transcript", "reconcile_version": RECONCILE_VERSION, "norm_version": NORM_VERSION,
            "episode_id": episode_id, "revision": rev.revision, "revision_sha256": rev.sha256,
            "comparison_sha256": cmp_["inputs_sha256"], "ocr_engine": cmp_["engine"],
            "transcript_origin": transcript_origin(store, episode_id), "caption_style": cmp_["caption_style"],
            "human_verified": False, "cues": cues,
            "counts": {"cues": len(cues), "changed_cues": sum(c["changed"] for c in cues),
                       "dispositions": {d: sum(i["disposition"] == d for i in items) for d in DISPOSITIONS},
                       "categories": {k: sum(i["category"] == k for i in items) for k in CATEGORIES},
                       "cues_needing_review": sum(any(i["disposition"] == "needs_review" for i in c["items"])
                                                  for c in cues),
                       "cues_unresolved": sum(any(i["disposition"] == "unresolved" for i in c["items"]) for c in cues)}}
    body["id"] = f"RCN-{episode_id.removeprefix('SRC-')}-r{rev.revision}-{fingerprint(body)[:12]}"
    with store.transaction():
        store.conn.execute("INSERT OR IGNORE INTO transcript_reconciliations(id, revision_id, comparison_sha256, "
                           "result_json, created_at) VALUES (?,?,?,?,?)",
                           (body["id"], rev.id, cmp_["inputs_sha256"], json.dumps(body, ensure_ascii=False,
                                                                                  sort_keys=True), now()))
        store.conn.execute("UPDATE transcript_reconciliations SET is_current=(id=?) WHERE revision_id=?",
                           (body["id"], rev.id))
    return body


def write_files(ws, position: int, body: dict) -> dict[str, str]:
    """SRT, diff and provenance under the private reports folder. The names say what they are."""
    out = ws.path("reports", "transcript-review", "reconciled")
    out.mkdir(parents=True, exist_ok=True)
    before, after = [], []
    for c in body["cues"]:
        head = [str(c["seq"]), f"{_srt_ts(c['start_ms'])} --> {_srt_ts(c['end_ms'])}"]
        before += head + [c["original_text"], ""]
        after += head + [c["text"], ""]
    stem = f"{position:04d}-{body['id']}"
    files = {"srt": out / f"{stem}.machine-reconciled.srt", "diff": out / f"{stem}.diff", "json": out / f"{stem}.json"}
    files["srt"].write_text("\n".join(after), encoding="utf-8", newline="\n")
    files["diff"].write_text("\n".join(difflib.unified_diff(
        before, after, f"revision {body['revision']}", "machine-reconciled (NOT human-verified)", lineterm="", n=2))
        + "\n", encoding="utf-8", newline="\n")
    files["json"].write_text(json.dumps(body, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    return {k: str(p) for k, p in files.items()}


def reconcile_collection(ws, collection_ref: str, *, entries: list[str] | None = None) -> dict[str, Any]:
    col = cm.get(ws.store, collection_ref)
    vocab = caption_vocabulary(ws, col["id"])
    done, skipped = [], []
    totals: dict[str, Any] = {"cues": 0, "changed_cues": 0, "cues_needing_review": 0, "cues_unresolved": 0,
                              "dispositions": Counter(), "categories": Counter()}
    for e in _selected(ws, col, entries):
        try:
            body = reconcile_episode(ws, e["episode_id"], vocab)
        except ReviewError as exc:
            skipped.append({"position": e["position"], "reason": str(exc)})
            continue
        for k, v in body["counts"].items():
            totals[k] += v if isinstance(v, int) else Counter(v)
        done.append({"position": e["position"], "episode_id": e["episode_id"], "id": body["id"],
                     "revision": body["revision"], "counts": body["counts"],
                     "changes": [{"cue_id": c["cue_id"], "seq": c["seq"], "start": _srt_ts(c["start_ms"]),
                                  "original": c["original_text"], "reconciled": c["text"], "caption": c["caption_text"],
                                  "audio": c["audio_text"], "evidence": c["evidence"],
                                  "reasons": [i["reason"] for i in c["items"] if i["disposition"] == "applied"]}
                                 for c in body["cues"] if c["changed"]],
                     "files": write_files(ws, e["position"], body)})
    return {"collection": col["id"], "episodes": done, "skipped": skipped,
            "totals": {k: dict(v) if isinstance(v, Counter) else v for k, v in totals.items()},
            "note": "machine-generated and not human-verified. Your subtitle files, the active revisions and every "
                    "verification state are unchanged"}


# -- two separate dimensions ---------------------------------------------------------------------------------------
def evidence_state(ws, episode_id: str) -> dict[str, Any]:
    """Machine assessment and human verification, side by side. The first never implies the second."""
    store = ws.store
    rev = current_revision(store, episode_id)
    if rev is None:
        return {"episode_id": episode_id, "machine": None, "human": None, "partially_reviewed": False}
    machine = "NOT_ASSESSED"
    if current_comparison(store, rev) is not None:
        machine = "MACHINE_RECONCILED" if current(store, rev) else "MACHINE_ASSESSED"
    return {"episode_id": episode_id, "revision": rev.revision, "origin": transcript_origin(store, episode_id),
            "machine": machine, "human": rev.review_state,
            "partially_reviewed": rev.review_state != "HUMAN_VERIFIED" and bool(cue_decisions(store, rev))}


__all__ = ["RECONCILE_VERSION", "DISPOSITIONS", "CATEGORIES", "declare_origin", "transcript_origin", "classify",
           "caption_vocabulary", "current", "reconcile_episode", "reconcile_collection", "write_files",
           "evidence_state"]
