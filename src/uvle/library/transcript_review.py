"""Collection-level transcript review: summary, priority queue, review sheets and the bulk-verification manifest
(ADR-037). Nothing here changes a verification state, except ``verify_from_manifest`` with your ``--yes``, which
verifies exactly the revisions listed, one by one, after checking each against its content fingerprint."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from ..collection import manifest as cm
from ..orchestration.store import now
from ..transcript import assess as ta
from ..transcript.revisions import current_revision
from ..util.hashing import sha256_bytes, sha256_file


class ReviewError(ValueError):
    pass


def _entry_label(e: dict, store) -> str:
    name = store.one("SELECT display_name FROM episodes WHERE id=?", (e["episode_id"],))
    num = e["episode_number"]
    return (f"Episode {num}: " if num is not None else "") + (name["display_name"] if name else e["episode_id"])


def collection_review(ws, collection_ref: str, *, order: str = "priority") -> dict[str, Any]:
    from ..collection import planner
    from ..sources.manager import active_video_path
    store = ws.store
    col = cm.get(store, collection_ref)
    plan = {e["episode_id"]: e for e in planner.plan(ws, col["id"])["entries"]}
    rows, totals = [], {"episodes": 0, "with_transcript": 0, "transcript_span_hours": 0.0, "speech_hours": 0.0,
                        "cues": 0, "structurally_valid": 0, "with_concerns": 0, "raw": 0, "partially_reviewed": 0,
                        "human_verified": 0, "correction_needed": 0, "unavailable_video": 0, "learned": 0,
                        "eligible_for_learning": 0, "blocked_or_waiting": 0}
    for e in cm.entries(store, col["id"]):
        totals["episodes"] += 1
        ep = e["episode_id"]
        flags = (plan.get(ep) or {}).get("flags", {})
        try:
            active_video_path(ws, ep)
            reachable = True
        except FileNotFoundError:
            reachable = False
            totals["unavailable_video"] += 1
        rev = current_revision(store, ep)
        row: dict[str, Any] = {"entry_id": e["id"], "position": e["position"], "episode_number": e["episode_number"],
                               "episode_id": ep, "label": _entry_label(e, store), "video_reachable": reachable}
        if flags.get("technically_learned"):
            learning = "learned"
            totals["learned"] += 1
        elif flags.get("transcript_verified") and flags.get("prepared") and not flags.get("blocked"):
            learning = "eligible"
            totals["eligible_for_learning"] += 1
        else:
            learning = "waiting for your transcript verification" if not flags.get("transcript_verified") else \
                "blocked (see `uvle review list`)"
            totals["blocked_or_waiting"] += 1
        row["learning"] = learning
        if rev is None:
            row |= {"state": None, "review_status": "no transcript", "cues": 0, "structural": 0, "heuristic": 0,
                    "points": 0, "reasons": ["no transcript: visual-only learning"], "filter": "unavailable"}
            rows.append(row)
            continue
        totals["with_transcript"] += 1
        a = ta.assess(store, rev, ws.config)
        s, cr = a["summary"], a["cue_review"]
        counts = s["counts"]
        structural = counts.get("structural_error", 0) + counts.get("structural_warning", 0)
        concerns = counts.get("heuristic_warning", 0)
        totals["cues"] += s["cues"]
        totals["transcript_span_hours"] += s["span_seconds"] / 3600
        totals["speech_hours"] += s["speech_seconds"] / 3600
        totals["structurally_valid"] += bool(s["structurally_valid"])
        totals["with_concerns"] += bool(concerns or structural)
        totals["raw"] += rev.review_state == "RAW"
        totals["human_verified"] += rev.review_state == "HUMAN_VERIFIED"
        totals["partially_reviewed"] += cr["status"] in ("partially_reviewed", "all_cues_reviewed_not_verified")
        totals["correction_needed"] += cr["status"] == "correction_needed"
        reasons = [f"{n} {code.replace('_', ' ')}" for code, n in sorted(s["codes"].items(), key=lambda x: -x[1])]
        filt = [rev.review_state] + (["flagged"] if structural or concerns or cr["needs_correction"] else []) + \
            ([] if reachable else ["unavailable"])
        row |= {"state": rev.review_state, "revision": rev.revision, "sha256": rev.sha256[:12],
                "verify_token": f"{ep}@{rev.revision}:{rev.sha256[:12]}", "review_status": cr["status"],
                "cues": s["cues"], "structural": structural, "heuristic": concerns,
                "numeric_cues": s["codes"].get("numeric_content", 0), "points": a["review_priority_points"],
                "cue_review": cr, "reasons": reasons[:6], "filter": " ".join(filt)}
        rows.append(row)
    for k in ("transcript_span_hours", "speech_hours"):
        totals[k] = round(totals[k], 2)
    pending = [r for r in rows if r["state"] not in ("HUMAN_VERIFIED", None)]
    if order == "priority":
        pending.sort(key=lambda r: (-r["structural"], -r["points"], r["position"]))
    else:
        pending.sort(key=lambda r: r["position"])
    return {"collection": {"id": col["id"], "name": col["name"]}, "totals": totals, "entries": rows,
            "review_queue": [{"position": r["position"], "label": r["label"], "points": r["points"],
                              "reasons": r["reasons"], "verify_token": r.get("verify_token")} for r in pending],
            "priority_rule": "structural problems first, then priority points (weights: structural error 10, "
                             "structural warning 4, concern 2, numeric cue 1, cue you marked wrong 10), then "
                             "collection order",
            "rules_version": ta.RULES_VERSION,
            "note": "a low score is not evidence of accuracy; only your verification makes a transcript usable for "
                    "transcript-dependent learning"}


def write_sheets(ws, collection_ref: str, *, entries: list[str] | None = None) -> dict[str, Any]:
    from ..sources.manager import active_video_path
    from ..transcript.caption_compare import MATERIAL
    from ..transcript.review_sheet import episode_sheet, index_page
    from .caption_review import current_comparison
    store = ws.store
    rep = collection_review(ws, collection_ref)
    out_dir = ws.path("reports", "transcript-review")
    out_dir.mkdir(parents=True, exist_ok=True)
    wanted = set(entries or [])
    written = []
    for r in rep["entries"]:
        if wanted and not ({r["entry_id"], r["episode_id"], str(r["position"]), str(r["episode_number"])} & wanted):
            continue
        try:
            video = active_video_path(ws, r["episode_id"])
        except FileNotFoundError:
            video = None
        rev = current_revision(store, r["episode_id"])
        comparison = current_comparison(store, rev) if rev else None
        if comparison:
            s = comparison["summary"]
            r |= {"caption_style": s["caption_style"], "caption_open": s["to_review"],
                  "caption_material": sum(s["outcomes"][o] for o in MATERIAL)}
        page, _ = episode_sheet(ws, r["episode_id"], label=r["label"], video_path=video, comparison=comparison)
        name = f"{r['position']:04d}-{r['episode_id']}.html"
        (out_dir / name).write_text(page, encoding="utf-8")
        r["sheet"] = name
        written.append(name)
    (out_dir / "index.html").write_text(index_page(ws, rep["collection"], rep["entries"], rep["totals"]),
                                        encoding="utf-8")
    return {"directory": str(out_dir), "index": str(out_dir / "index.html"), "sheets": len(written),
            "note": "open index.html in your browser; the pages read local files only and record nothing"}


# -- bulk verification manifest --------------------------------------------------------------------------------
MANIFEST_FORMAT = "uvle.transcript-verify-manifest/1"
_TOKEN = re.compile(r"(SRC-[0-9a-f]{12})@(\d+):([0-9a-f]{8,64})")


def verify_manifest(ws, collection_ref: str, *, entries: list[str] | None = None) -> dict[str, Any]:
    """A reviewable list of exact revisions for you to verify in one step. Writing it verifies nothing."""
    store = ws.store
    rep = collection_review(ws, collection_ref, order="position")
    wanted = set(entries or [])
    items, skipped = [], []
    for r in rep["entries"]:
        if wanted and not ({r["entry_id"], r["episode_id"], str(r["position"]), str(r["episode_number"])} & wanted):
            continue
        if r["state"] is None:
            skipped.append({"episode_id": r["episode_id"], "reason": "no transcript"})
            continue
        if r["state"] == "HUMAN_VERIFIED":
            skipped.append({"episode_id": r["episode_id"], "reason": "already verified by you"})
            continue
        rev = current_revision(store, r["episode_id"])
        items.append({"position": r["position"], "episode_number": r["episode_number"],
                      "episode_id": r["episode_id"], "label": r["label"], "revision": rev.revision,
                      "sha256": rev.sha256, "token": r["verify_token"], "current_state": rev.review_state,
                      "cues": r["cues"], "cue_review": r["cue_review"]["status"],
                      "open_findings": {"structural": r["structural"], "concerns": r["heuristic"]}})
    body = {"format": MANIFEST_FORMAT, "workspace": ws.name, "collection": rep["collection"],
            "created_at": now(), "rules_version": ta.RULES_VERSION,
            "scope": "Each listed transcript revision, exactly as identified by its sha256, has been personally "
                     "reviewed by you against its video. Delete any entry you have not reviewed before using this "
                     "file. Nothing is verified until you run `collection transcript-verify --manifest FILE --yes`.",
            "revisions": items, "not_listed": skipped}
    raw = json.dumps(body, indent=1, ensure_ascii=False, sort_keys=True) + "\n"
    folder = ws.path("library", "verify-manifests")
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"VMF-{sha256_bytes(raw.encode('utf-8'))[:12]}.json"
    path.write_text(raw, encoding="utf-8")
    return {"manifest": str(path), "revisions": len(items), "not_listed": len(skipped),
            "next": f"edit the file to keep only what you reviewed, then: uvle collection transcript-verify "
                    f"-w {ws.name} --manifest \"{path}\" --note \"...\" --yes"}


def verify_from_manifest(ws, manifest_path: Path, *, confirmed: bool, note: str) -> dict[str, Any]:
    from .importer import transcript_verify
    if not confirmed:
        raise ReviewError("verification is your own decision: pass --yes, and keep only revisions you reviewed")
    if not note.strip():
        raise ReviewError("give a --note describing your review")
    path = Path(manifest_path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ReviewError(f"cannot read manifest: {exc}") from exc
    if not isinstance(data, dict) or data.get("format") != MANIFEST_FORMAT:
        raise ReviewError(f"not a {MANIFEST_FORMAT} file")
    if data.get("workspace") != ws.name:
        raise ReviewError(f"this manifest was written for workspace {data.get('workspace')!r}, not {ws.name!r}")
    revs = data.get("revisions")
    if not isinstance(revs, list) or not revs:
        raise ReviewError("the manifest lists no revisions")
    tokens = []
    for item in revs:
        tok, sha = str(item.get("token", "")), str(item.get("sha256", ""))
        m = _TOKEN.fullmatch(tok)
        if not m or len(sha) != 64 or not sha.startswith(m.group(3)):
            raise ReviewError(f"entry {item.get('episode_id')!r}: token and full sha256 must both be present and "
                              "agree (the manifest was altered)")
        tokens.append(f"{m.group(1)}@{m.group(2)}:{sha}")                   # bind to the full content hash
    out = transcript_verify(ws, tokens, confirmed=confirmed,
                            note=f"{note.strip()} [manifest {path.name} sha256 {sha256_file(path)[:12]}]")
    return out | {"manifest": path.name, "listed": len(tokens)}


__all__ = ["ReviewError", "collection_review", "write_sheets", "verify_manifest", "verify_from_manifest"]
