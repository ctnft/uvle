"""Claim-level review (ADR-039): one knowledge record with everything needed to judge it.

A claim decision is about one record as it was shown (bound to its digest). It never verifies a transcript, a cue or
another record, and today it does not change a record's role in the global index: whether it ever may is a separate
decision in ADR-039.
"""
from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any

from ..collection import manifest as cm
from ..learning import adjudication, provisional
from ..orchestration.store import now
from ..transcript.review_sheet import CSP, STYLE
from ..transcript.revisions import get_revision
from . import reconcile
from .caption_review import MATCHES, _selected, current_comparison
from .transcript_review import ReviewError

DECISIONS = ("claim_confirmed", "claim_rejected", "needs_correction", "uncertain")
NOT_VERIFICATION = "a claim decision covers this record only; it does not verify the transcript"


def _cue_evidence(store, revision_id: int) -> dict[str, dict]:
    row = store.one("SELECT episode_id, revision FROM transcript_revisions WHERE id=?", (revision_id,))
    rev = get_revision(store, row["episode_id"], row["revision"])
    cmp_, rec = current_comparison(store, rev), reconcile.current(store, rev)
    items = {c["cue_id"]: c["items"] for c in rec["cues"]} if rec else {}
    out = {r["cue_id"]: {"cue_id": r["cue_id"], "start_ms": r["start_ms"], "end_ms": r["end_ms"],
                         "transcript": r["text"], "caption": None, "audio": None, "caption_match": False,
                         "audio_match": False, "open": [], "compared": False, "comparisons": [], "text": r["text"]}
           for r in store.query("SELECT * FROM transcript_revision_cues WHERE revision_id=?", (revision_id,))}
    for c in cmp_["cues"] if cmp_ else []:
        open_ = [{"category": i["category"], "transcript": i["from"], "other": i["to"], "reason": i["reason"]}
                 for i in items.get(c["cue_id"], []) if i["disposition"] in ("needs_review", "unresolved")]
        if c["cue_id"] not in items and c["outcome"] not in MATCHES:
            open_ = [{"category": "unresolved_conflict", "transcript": c["text"], "other": c["caption_text"] or "",
                      "reason": c["reason"]}]
        source = f"transcript comparison {cmp_['inputs_sha256'][:12]}"
        made = [provisional.comparison("caption_text", c["outcome"] in MATCHES, source)] if c["caption_text"] else []
        if c.get("audio_text"):
            made.append(provisional.comparison("second_asr", bool(c.get("audio_agrees_with_transcript")), source))
        out[c["cue_id"]] |= {"comparisons": made, "caption": c["caption_text"], "audio": c.get("audio_text"), "compared": True, "open": open_,
                             "caption_match": c["outcome"] in MATCHES,
                             "audio_match": bool(c.get("audio_agrees_with_transcript"))}
    return out


def latest_decisions(store, episode_id: str) -> dict[str, dict]:
    """The last decision per record, kept only while the record is unchanged."""
    out = {}
    for r in store.query("SELECT * FROM claim_reviews WHERE episode_id=? ORDER BY id", (episode_id,)):
        out[r["knowledge_id"]] = dict(r)
    return out


def claims(ws, episode_id: str) -> list[dict[str, Any]]:
    """Read-only. The claims most worth a look come first: open conflicts, then numbers and rules."""
    store = ws.store
    decided = latest_decisions(store, episode_id)
    roles = {r["knowledge_id"]: r for r in store.query("SELECT knowledge_id, role, role_reason FROM global_knowledge "
                                                       "WHERE episode_id=?", (episode_id,))}
    evidence: dict[int, dict] = {}
    out = []
    for row in store.query("SELECT * FROM knowledge_records WHERE episode_id=? AND validation_status IN ('supported', "
                           "'flagged') ORDER BY id", (episode_id,)):
        rec, digest = json.loads(row["record_json"]), adjudication.record_digest(row)
        rid = row["transcript_revision_id"]
        if rid not in evidence:
            evidence[rid] = _cue_evidence(store, rid)
        cues = evidence[rid]
        cited = [cues[i] for i in rec["evidence_ids"] if i in cues]
        frames = [dict(f) for i in rec["evidence_ids"] if i.startswith("FRM-") for f in store.query(
            "SELECT id, timestamp_ms, path FROM frames WHERE id=?", (i,))]
        regions = [i for i in rec["evidence_ids"] if i.startswith("ROI-") and store.one("SELECT 1 FROM regions WHERE id=?",
                                                                                       (i,))]
        dec = decided.get(row["id"])
        reviewed = None if dec is None else {"status": "stale" if dec["record_sha256"] != digest else dec["decision"],
                                             "scope": NOT_VERIFICATION}
        limits = [rec["uncertainty"]] if rec.get("uncertainty") else []
        if any(not c["compared"] for c in cited):
            limits.append("a cited cue was never compared with the captions")
        if cited and not any(c["audio"] for c in cited):
            limits.append("no second speech recognition was run for the cited cues")
        role = roles.get(row["id"])
        out.append({
            "knowledge_id": row["id"], "episode_id": episode_id, "kind": row["kind"], "statement": row["statement"],
            "interpretation": {k: rec[k] for k in ("explanation", "condition", "consequence", "steps", "numeric", "term")
                               if rec.get(k)},
            "claim_class": row["claim_class"], "validation_status": row["validation_status"],
            "pathway": rec.get("pathway", provisional.STRICT),
            "times_ms": sorted({c["start_ms"] for c in cited} | {f["timestamp_ms"] for f in frames}),
            "cues": [{k: v for k, v in c.items() if k not in ("comparisons", "text")} for c in cited], "frames": frames, "support": provisional.classify_support(
                rec, cues, status=row["validation_status"], frames=[f["id"] for f in frames] + regions,
                human_review=reviewed),
            "stored_support_labels": (rec.get("support") or {}).get("labels"),       # as recorded, never rewritten
            "limitations": limits, "record_sha256": digest,
            "eligibility": {"role": role["role"], "reason": role["role_reason"]} if role else
            {"role": "not_indexed", "reason": "run `uvle knowledge build`"},
            "decision": None if dec is None else {"decision": dec["decision"], "note": dec["note"],
                                                  "stale": dec["record_sha256"] != digest}})
    weight = {"numerical_claim": 1, "conditional_rule": 1, "procedure": 1, "formula": 1, "decision_criterion": 1,
              "confirmation_condition": 1, "invalidation_condition": 1, "exception": 1, "precondition": 1}
    return sorted(out, key=lambda c: (bool(c["decision"]) and not c["decision"]["stale"],
                                      not c["support"]["open_conflicts"], c["validation_status"] != "flagged",
                                      -weight.get(c["kind"], 0), c["times_ms"][:1], c["knowledge_id"]))


def decide(ws, knowledge_id: str, decision: str, *, note: str, confirmed: bool) -> dict[str, Any]:
    if decision not in DECISIONS:
        raise ReviewError(f"decision must be one of {', '.join(DECISIONS)}")
    if not confirmed or not note.strip():
        raise ReviewError("a claim decision is yours: pass --note and --yes after checking the video")
    store = ws.store
    row = store.one("SELECT * FROM knowledge_records WHERE id=?", (knowledge_id,))
    if row is None or row["validation_status"] not in ("supported", "flagged"):
        raise ReviewError(f"no reviewable knowledge record {knowledge_id}")
    with store.transaction():
        store.conn.execute("INSERT INTO claim_reviews(knowledge_id, episode_id, record_sha256, decision, note, "
                           "created_at) VALUES (?,?,?,?,?,?)", (knowledge_id, row["episode_id"],
                                                                adjudication.record_digest(row), decision, note.strip(),
                                                                now()))
    return {"knowledge_id": knowledge_id, "decision": decision, "note": NOT_VERIFICATION}


def write_sheet(ws, collection_ref: str, *, entries: list[str] | None = None) -> dict[str, Any]:
    """One static local page. It records nothing; all text is escaped data."""
    esc = lambda v: html.escape(str(v if v is not None else ""))     # noqa: E731
    col = cm.get(ws.store, collection_ref)
    rows, count = [], 0
    for e in _selected(ws, col, entries):
        for c in claims(ws, e["episode_id"]):
            count += 1
            cues = "".join(f"<div class=ev>{c2['start_ms'] / 1000:.1f} s: {esc(c2['transcript'])}<br>caption: "
                           f"{esc(c2['caption'] or 'none')}<br>audio: {esc(c2['audio'] or 'not run')}</div>"
                           for c2 in c["cues"])
            pics = "".join(f'<img loading="lazy" width="180" alt="{esc(f["id"])}" '
                           f'src="{esc(ws.resolve(f["path"]).as_uri())}">' for f in c["frames"][:2])
            conflicts = "".join(f"<div class='ev warn'>{esc(o['category'])}: <mark>{esc(o['transcript'])}</mark> / "
                                f"<mark>{esc(o['other'])}</mark></div>" for o in c["support"]["open_conflicts"])
            dec = c["decision"]
            rows.append(f"<tr><td>#{e['position']}<br>{esc(c['kind'])}<br><span class=muted>{esc(c['knowledge_id'])}"
                        f"</span></td><td><b>{esc(c['statement'])}</b><div class=ev>"
                        f"{esc(json.dumps(c['interpretation'], ensure_ascii=False))}</div>{conflicts}<div class='ev "
                        f"muted'>limits: {esc('; '.join(c['limitations']) or 'none recorded')}</div></td><td>{cues}{pics}"
                        f"</td><td>{esc(', '.join(c['support']['labels']))}<br>meaning of the claim: "
                        f"{esc(c['support']['dimensions']['semantic_support']['status'].replace('_', ' '))}<br>{esc(c['eligibility']['role'])}<br>"
                        f"{esc(dec['decision'] + (' (stale)' if dec['stale'] else '') if dec else 'not reviewed')}"
                        f"</td></tr>")
    out = ws.path("reports", "claim-review")
    out.mkdir(parents=True, exist_ok=True)
    page = Path(out) / "index.html"
    page.write_text(f"<!doctype html><html lang=en><meta charset=utf-8><meta http-equiv=Content-Security-Policy "
                    f"content=\"{CSP}\"><title>Claim review</title><style>{STYLE}</style><header><h1>Claim review: "
                    f"{esc(col['name'])}</h1><div class=muted>{count} claim(s). {esc(NOT_VERIFICATION)}. Decide with "
                    f"<code>uvle knowledge claim-decide -w {esc(ws.name)} KNW-... claim_confirmed --note ... --yes</code>"
                    f"</div></header><div class=panel><table><tr><th>Claim<th>Statement<th>Evidence<th>Support and "
                    f"eligibility</tr>{''.join(rows)}</table></div></html>", encoding="utf-8", newline="\n")
    return {"page": str(page), "claims": count}


__all__ = ["DECISIONS", "claims", "decide", "latest_decisions", "write_sheet"]
