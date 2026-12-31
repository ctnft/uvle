"""Caption-grounded transcript review of episodes and collections (ADR-038).

Per episode: reuse retained frames, read the caption region, compare every cue, extract a few extra caption crops only
where evidence is missing, optionally add local speech recognition, and store the comparison. All of it is cached and
resumable. The outputs are findings and *proposals*. No subtitle file, transcript revision, cue decision or
verification state is changed here, and no model call is made.
"""
from __future__ import annotations

import difflib
import json
import time
from pathlib import Path
from typing import Any

from ..collection import manifest as cm
from ..orchestration.store import now
from ..transcript import asr as asr_mod
from ..transcript import caption_compare as cc
from ..transcript import captions as cap
from ..transcript.revisions import Revision, current_revision, disk_status, revision_cues
from ..transcript.textnorm import NORM_VERSION
from ..util.hashing import fingerprint
from .transcript_review import ReviewError, _entry_label

ASR_MODES = ("off", "auto", "always")
NEEDS_EVIDENCE = ("caption_unavailable", "caption_unreadable", "timing_mismatch")
MATCHES = ("exact_match", "normalized_match")
PROPOSABLE = ("caption_and_audio", "caption_only", "formatting_only")


def engine_for(config) -> cap.OcrEngine:
    return cap.WindowsOcr(config.get("caption_review", "ocr_language"))


def _inputs(ws, rev: Revision, readings: list[dict], asr: dict | None) -> str:
    cfg = ws.config
    return fingerprint({"compare": cc.COMPARE_VERSION, "norm": NORM_VERSION, "captions": cap.CAPTION_VERSION,
                        "revision": rev.sha256, "readings": fingerprint(readings),
                        "asr": fingerprint(asr["segments"]) if asr else None,
                        "glossary": cfg.get("transcript_review", "glossary"),
                        "verbatim": cfg.get("caption_review", "verbatim_share")})


def _compare(ws, rev: Revision, readings: list[dict], asr: dict | None) -> tuple[str, dict]:
    key = _inputs(ws, rev, readings, asr)
    row = ws.store.one("SELECT results_json FROM transcript_comparisons WHERE revision_id=? AND inputs_sha256=?",
                       (rev.id, key))
    if row:
        return key, json.loads(row["results_json"])
    return key, cc.compare(revision_cues(ws.store, rev.id), readings, asr["segments"] if asr else None,
                           glossary=ws.config.get("transcript_review", "glossary"),
                           verbatim_share=ws.config.get("caption_review", "verbatim_share"))


def _extra_times(result: dict, readings: list[dict], limit: int) -> list[int]:
    have = [r["t"] for r in readings]
    out: list[int] = []
    for c in result["cues"]:
        partial = result["caption_style"] == "verbatim" and any(
            d["kind"] in ("unresolved", "caption_unreadable", "numerical_uncertain") for d in c["differences"])
        if c["outcome"] not in NEEDS_EVIDENCE and not partial:
            continue
        for share in (0.2, 0.5, 0.8):                       # start, middle and end: a caption can change inside a cue
            t = int(c["start_ms"] + (c["end_ms"] - c["start_ms"]) * share)
            if all(abs(t - h) > 200 for h in have + out):
                out.append(t)
    return out[:limit]


def review_episode(ws, episode_id: str, *, engine: cap.OcrEngine | None = None, asr: str = "auto",
                   cached_only: bool = False) -> dict[str, Any]:
    """``cached_only`` compares again from stored readings and speech recognition; nothing is extracted or recognised."""
    from ..orchestration.pipeline import tools_from
    from ..sources.manager import active_video_path
    if asr not in ASR_MODES:
        raise ReviewError(f"asr must be one of {ASR_MODES}")
    store = ws.store
    rev = current_revision(store, episode_id)
    if rev is None:
        raise ReviewError(f"{episode_id} has no transcript revision")
    engine = engine or engine_for(ws.config)
    ok, why = engine.available()
    if not ok and not cached_only:
        raise ReviewError(f"no local OCR: {why}")
    tools, ident, t0 = tools_from(ws), engine.identity(), time.monotonic()
    try:
        video: Path | None = active_video_path(ws, episode_id)
    except FileNotFoundError:
        video = None
    stats: dict[str, Any] = {"retained": {"read": 0, "cached_only": True} if cached_only else
                             cap.read_retained(ws, episode_id, engine, tools)}
    readings = cap.readings(ws, episode_id, ident)
    if cached_only and not readings:
        raise ReviewError("no stored caption readings for the current OCR engine and caption region")
    if cached_only:
        video = None                                         # neither targeted frames nor speech recognition
    audio = None if asr == "off" else asr_mod.cached(ws, episode_id)
    key, result = _compare(ws, rev, readings, audio)
    # Times near an existing reading are not asked again, so a repeat run extracts nothing.
    wanted = _extra_times(result, readings, ws.config.get("caption_review", "max_targeted_frames"))
    if wanted and video is not None:
        stats["targeted"] = cap.read_targeted(ws, episode_id, video, wanted, engine, tools)
        readings = cap.readings(ws, episode_id, ident)
        key, result = _compare(ws, rev, readings, audio)
    if audio is None and video is not None and (asr == "always" or asr == "auto" and _needs_audio(result)):
        try:
            audio = asr_mod.transcribe(ws, episode_id, video, tools.ffmpeg)
            stats["asr"] = audio["meta"]
            key, result = _compare(ws, rev, readings, audio)
        except asr_mod.AsrUnavailable as exc:
            stats["asr_unavailable"] = str(exc)
    summary = summarise(result)
    with store.transaction():
        store.conn.execute("INSERT OR IGNORE INTO transcript_comparisons(revision_id, inputs_sha256, engine, summary_json, "
                           "results_json, created_at) VALUES (?,?,?,?,?,?)",
                           (rev.id, key, ident, json.dumps(summary, sort_keys=True),
                            json.dumps(result, ensure_ascii=False, sort_keys=True), now()))
        store.conn.execute("UPDATE transcript_comparisons SET is_current=(inputs_sha256=?) WHERE revision_id=?",
                           (key, rev.id))
    return {"episode_id": episode_id, "revision": rev.revision, "state": rev.review_state,
            "file_on_disk": disk_status(store, rev), "summary": summary, "stats": stats,
            "seconds": round(time.monotonic() - t0, 2)}


def _needs_audio(result: dict) -> bool:
    """Audio is worth its cost where captions leave numbers, meaning or whole cues open."""
    return result["caption_style"] != "verbatim" or any(
        c["outcome"] in cc.MATERIAL + ("caption_unavailable", "caption_unreadable") for c in result["cues"])


def summarise(result: dict) -> dict[str, Any]:
    outcomes = {o: 0 for o in cc.OUTCOMES}
    certainty: dict[str, int] = {}
    issues: dict[str, int] = {}
    evidence = {"cues_with_caption": 0, "cues_with_retained_frame": 0, "cues_with_targeted_frame": 0}
    for c in result["cues"]:
        outcomes[c["outcome"]] += 1
        for d in c["differences"]:
            if d["kind"] in cc.NUMERICAL:
                issues[d["issue"]] = issues.get(d["issue"], 0) + 1
        origins = {e["origin"] for e in c["evidence"]}
        evidence["cues_with_caption"] += bool(c["caption_text"])
        evidence["cues_with_retained_frame"] += "retained" in origins
        evidence["cues_with_targeted_frame"] += "targeted" in origins
        if c.get("proposal"):
            k = c["proposal"]["certainty"]
            certainty[k] = certainty.get(k, 0) + 1
    return {"cues": len(result["cues"]), "caption_style": result["caption_style"],
            "caption_word_share": result["caption_word_share"], "audio_compared": result["audio_compared"],
            "outcomes": outcomes, "proposals": certainty, **evidence, "numerical_issues": issues,
            "cues_with_ambiguous_numbers": sum(1 for c in result["cues"] if c.get("ambiguous_numbers")),
            "to_review": sum(1 for c in result["cues"] if c["outcome"] not in MATCHES)}


def current_comparison(store, rev: Revision) -> dict[str, Any] | None:
    row = store.one("SELECT * FROM transcript_comparisons WHERE revision_id=? AND is_current=1", (rev.id,))
    return None if row is None else {"inputs_sha256": row["inputs_sha256"], "engine": row["engine"],
                                     "created_at": row["created_at"], "summary": json.loads(row["summary_json"]),
                                     **json.loads(row["results_json"])}


# -- collection ---------------------------------------------------------------------------------------------------
def _selected(ws, col: dict, entries: list[str] | None) -> list[dict]:
    wanted = set(entries or [])
    rows = [e for e in cm.entries(ws.store, col["id"]) if not wanted or
            {e["id"], e["episode_id"], str(e["position"]), str(e["episode_number"])} & wanted]
    if not rows:
        raise ReviewError("no entry matches")
    return rows


def review_collection(ws, collection_ref: str, *, entries: list[str] | None = None, asr: str = "auto",
                      engine: cap.OcrEngine | None = None, cached_only: bool = False, log=None) -> dict[str, Any]:
    """Every entry in turn. Each finished episode is committed, so an interrupted run continues where it stopped."""
    col = cm.get(ws.store, collection_ref)
    engine = engine or engine_for(ws.config)
    done, failed = [], []
    for e in _selected(ws, col, entries):
        try:
            r = review_episode(ws, e["episode_id"], engine=engine, asr=asr, cached_only=cached_only)
        except (ReviewError, cap.CaptionError, OSError, RuntimeError) as exc:
            failed.append({"position": e["position"], "episode_id": e["episode_id"], "reason": str(exc)})
            if log:
                log(f"#{e['position']}: {exc}")
            continue
        done.append({"position": e["position"]} | r)
        if log:
            s = r["summary"]
            log(f"#{e['position']}: {s['caption_style']}, {s['to_review']}/{s['cues']} to review, {r['seconds']} s"
                + (f" ({r['stats']['asr_unavailable']})" if "asr_unavailable" in r["stats"] else ""))
    return {"collection": col["id"], "episodes": done, "failed": failed, "report": collection_report(ws, col["id"])}


def collection_report(ws, collection_ref: str) -> dict[str, Any]:
    """Totals and the correction queue from stored comparisons. Read-only."""
    store = ws.store
    col = cm.get(store, collection_ref)
    totals: dict[str, Any] = {"episodes": 0, "assessed": 0, "cues": 0, "cues_with_caption": 0, "to_review": 0,
                              "audio_compared": 0, "styles": {}, "outcomes": {o: 0 for o in cc.OUTCOMES}, "proposals": {}}
    rows, not_assessed = [], []
    for e in cm.entries(store, col["id"]):
        totals["episodes"] += 1
        rev = current_revision(store, e["episode_id"])
        cmp_ = current_comparison(store, rev) if rev else None
        if cmp_ is None:
            not_assessed.append(e["position"])
            continue
        s = cmp_["summary"]
        totals["assessed"] += 1
        for k in ("cues", "cues_with_caption", "to_review"):
            totals[k] += s[k]
        totals["audio_compared"] += bool(s["audio_compared"])
        totals["styles"][s["caption_style"]] = totals["styles"].get(s["caption_style"], 0) + 1
        for o, n in s["outcomes"].items():
            totals["outcomes"][o] += n
        for o, n in s["proposals"].items():
            totals["proposals"][o] = totals["proposals"].get(o, 0) + n
        material = sum(s["outcomes"][o] for o in cc.MATERIAL)
        rows.append({"position": e["position"], "episode_id": e["episode_id"], "label": _entry_label(e, store),
                     "state": rev.review_state, "revision": rev.revision, "style": s["caption_style"], "cues": s["cues"],
                     "to_review": s["to_review"], "material": material, "proposals": s["proposals"],
                     "outcomes": {k: v for k, v in s["outcomes"].items() if v}})
    # Easiest verbatim episodes first: they become usable for learning soonest.
    queue = sorted((r for r in rows if r["state"] != "HUMAN_VERIFIED"),
                   key=lambda r: (r["style"] != "verbatim", r["to_review"] / max(1, r["cues"]), r["position"]))
    return {"collection": {"id": col["id"], "name": col["name"]}, "totals": totals, "not_assessed": not_assessed,
            "queue": queue, "entries": rows,
            "note": "agreement with a caption or with speech recognition is evidence, not verification; every "
                    "verification state is unchanged"}


# -- candidate subtitle -----------------------------------------------------------------------------------------
def _srt_ts(ms: int) -> str:
    h, rem = divmod(ms, 3600000)
    m, rem = divmod(rem, 60000)
    return f"{h:02d}:{m:02d}:{rem // 1000:02d},{rem % 1000:03d}"


def write_candidates(ws, collection_ref: str, *, entries: list[str] | None = None) -> dict[str, Any]:
    """Separate candidate SRT files with the caption-supported proposals, plus a diff, in the private reports folder.
    Your subtitle files are never written. A candidate is unverified until you review it and use it yourself."""
    store = ws.store
    col = cm.get(store, collection_ref)
    out_dir = ws.path("reports", "transcript-review", "candidates")
    out_dir.mkdir(parents=True, exist_ok=True)
    written, skipped = [], []
    for e in _selected(ws, col, entries):
        ep = e["episode_id"]
        rev = current_revision(store, ep)
        cmp_ = current_comparison(store, rev) if rev else None
        if cmp_ is None:
            skipped.append({"position": e["position"], "reason": "not compared yet (`collection caption-review`)"})
            continue
        if rev.review_state == "HUMAN_VERIFIED":
            skipped.append({"position": e["position"], "reason": "already verified by you"})
            continue
        props = {c["seq"]: c["proposal"] for c in cmp_["cues"] if c.get("proposal") and
                 c["proposal"]["certainty"] in PROPOSABLE}
        before, after = [], []
        for c in revision_cues(store, rev.id):
            head = [str(c["seq"]), f"{_srt_ts(c['start_ms'])} --> {_srt_ts(c['end_ms'])}"]
            old = c["raw_text"].splitlines() or [""]
            new = [props[c["seq"]]["suggested_text"]] if c["seq"] in props else old
            before += head + old + [""]
            after += head + new + [""]
        stem = f"{e['position']:04d}-{ep}-r{rev.revision}-{rev.sha256[:12]}"
        srt, diff = out_dir / f"{stem}.candidate.srt", out_dir / f"{stem}.diff"
        srt.write_text("\n".join(after), encoding="utf-8", newline="\n")
        diff.write_text("\n".join(difflib.unified_diff(before, after, f"revision {rev.revision}", "candidate (unverified)",
                                                       lineterm="", n=2)) + "\n", encoding="utf-8", newline="\n")
        open_ = sum(1 for c in cmp_["cues"] if c["outcome"] not in MATCHES and c["seq"] not in props)
        written.append({"position": e["position"], "episode_id": ep, "revision": rev.revision, "candidate": str(srt),
                        "diff": str(diff), "proposals_used": len(props), "cues_still_open": open_})
    return {"directory": str(out_dir), "written": written, "skipped": skipped,
            "note": "candidates are unverified copies built from visible captions; your subtitle files are unchanged. "
                    "Review a candidate against the video, copy what is right into your own file, then use "
                    "`collection changes`, `collection apply-changes --yes` and `transcript verify --yes`"}


__all__ = ["ASR_MODES", "engine_for", "review_episode", "review_collection", "collection_report", "current_comparison",
           "write_candidates", "summarise"]
