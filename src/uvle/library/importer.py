"""Register a reviewed scan as a collection, prepare it without AI, report what needs the owner (ADR-033).

* ``import_scan`` registers the importable videos of one scan manifest in one confirmed operation (``--yes``). It
  refuses files that changed since the scan. Ambiguous pairs, duplicates, excluded files and files with invalid
  transcripts are not guessed: they are listed and need an explicit override (a new scan with ``--overrides``).
* Videos are referenced in place (never copied). A video already registered keeps its episode id and artifacts; a
  new location of the same content is recorded as an additional path.
* Entry positions follow the confirmed episode numbers where free, so a missing number leaves room for that
  episode if it appears later; unnumbered videos follow in path order.
* Transcript verification is never inferred from a file, a scan, a name, a parse result or an import. Bulk
  verification (``transcript_verify``) needs an exact ``SRC-id@revision:sha`` token per revision the owner
  personally reviewed, plus ``--yes``.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from ..collection import manifest as cm
from ..orchestration.store import now
from ..util.paths import long_path
from . import scan as sc

IMPORTABLE = ("exact_match", "unique_inferred", "explicit", "transcript_missing")
_VERIFY_TOKEN = re.compile(r"^(SRC-[0-9a-f]{12})@(\d+):([0-9a-f]{6,64})$")


class ImportError_(ValueError):
    pass


def slug(name: str) -> str:
    out = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return (out or "collection")[:60]


def plan_import(manifest: dict[str, Any]) -> dict[str, Any]:
    """What a confirmed import would register and why each other video is held back."""
    register, held = [], []
    for v in manifest["videos"]:
        p = v["pairing"]
        if v.get("excluded"):
            held.append({"path": v["path"], "reason": "excluded by override"})
        elif v.get("duplicate_of"):
            held.append({"path": v["path"], "reason": f"duplicate content of {v['duplicate_of']}"})
        elif p["status"] in IMPORTABLE:
            register.append({"path": v["path"], "episode_id": v["episode_id"], "episode_number": v.get("episode_number"),
                             "number_source": v.get("number_source"), "transcript": p["transcript"],
                             "pairing": p["status"], "method": p["method"],
                             "already_registered": bool(v.get("registered"))})
        else:
            held.append({"path": v["path"], "reason": f"{p['status']}: " + "; ".join(p["issues"] or
                                                                                     ["needs an explicit choice"]),
                         "candidates": p["candidates"]})
    numbers = [r["episode_number"] for r in register]
    shared = {n for n in numbers if n is not None and numbers.count(n) > 1}
    for r in register:
        if r["episode_number"] in shared:
            r["note"] = (f"episode number {r['episode_number']} is shared with another video; both are kept as "
                         "separate episodes and ordered by path")
    order = sorted(register, key=lambda r: (r["episode_number"] is None, r["episode_number"] or 0, r["path"]))
    return {"register": order, "held_back": held, "sequence": sc.sequence(numbers)}


def _unchanged(root: Path, item: dict, store) -> Path:
    path = root / item["path"]
    io = Path(long_path(path))
    if not io.is_file():
        raise ImportError_(f"{item['path']} is no longer at the scanned location")
    digest, _, _ = sc.file_digest(store, path)
    if digest != item["sha256"]:
        raise ImportError_(f"{item['path']} changed since the scan; scan again")
    return path


def import_scan(ws, scan_id: str, *, collection: str | None, confirmed: bool) -> dict[str, Any]:
    from ..orchestration.pipeline import tools_from
    from ..sources.manager import SourceManager
    from ..util.proc import ProcessError
    from ..util.redact import redact
    manifest = sc.load(ws, scan_id)
    plan = plan_import(manifest)
    root = Path(manifest["root"])
    name = collection or slug(root.name)
    if not confirmed:
        return {"preview": True, "scan_id": scan_id, "collection": name, **plan,
                "message": "nothing registered: review this list, then repeat with --yes to register it"}
    store = ws.store
    try:
        col = cm.get(store, name)
    except cm.CollectionError:
        col = cm.create(store, name, description=f"Local collection imported from scan {scan_id}",
                        default_depth=ws.config.get("collection", "default_depth"))
    by_path = {v["path"]: v for v in manifest["videos"]}
    t_by_path = {t["path"]: t for t in manifest["transcripts"]}
    manager = SourceManager(ws, tools_from(ws))
    results, refused, not_applied = [], [], []
    in_collection = {r["episode_id"] for r in cm.entries(store, col["id"])}
    for item in plan["register"]:
        v = by_path[item["path"]]
        try:
            video = _unchanged(root, v, store)
            subs = []
            if item["transcript"]:
                t_path = root / item["transcript"]
                if sc.sha256_file(Path(long_path(t_path))) != t_by_path[item["transcript"]]["sha256"]:
                    raise ImportError_(f"{item['transcript']} changed since the scan; scan again")
                subs = [t_path]
                prior = store.one("SELECT 1 FROM source_files WHERE episode_id=? AND kind='subtitle' AND "
                                  "status='active'", (v["episode_id"],))
                same = store.one("SELECT 1 FROM source_files WHERE episode_id=? AND kind='subtitle' AND sha256=? AND "
                                 "status='active'", (v["episode_id"], t_by_path[item["transcript"]]["sha256"]))
                if prior and not same:                  # an import never replaces a registered transcript as a side effect
                    subs = []
                    not_applied.append({"path": item["transcript"], "episode_id": v["episode_id"],
                                        "next": f"uvle collection changes -w {ws.name} {name}"})
        except (ImportError_, OSError) as exc:
            refused.append({"path": item["path"], "reason": str(exc)})
            continue
        try:
            outcome = manager.register(video, subs)
        except (ProcessError, OSError) as exc:     # one unreadable or stalled file never aborts the import
            refused.append({"path": item["path"], "reason": redact(f"{type(exc).__name__}: {exc}"),
                            "retry": "run the same import again; registered files are skipped"})
            continue
        if outcome.status == "failed":
            refused.append({"path": item["path"], "reason": outcome.message})
            continue
        ep = outcome.episode_id
        num = item["episode_number"]
        with store.transaction():
            store.conn.execute("UPDATE episodes SET episode_number=? WHERE id=? AND episode_number IS NULL", (num, ep))
        entry = None
        if ep not in in_collection:
            pos = num if (num is not None and num > 0 and not store.one(
                "SELECT 1 FROM collection_entries WHERE collection_id=? AND position=?", (col["id"], num))) else None
            if pos is None:
                top = store.one("SELECT COALESCE(MAX(position), 0) FROM collection_entries WHERE collection_id=?",
                                (col["id"],))[0]
                highest = manifest["sequence"]["highest_number"] or 0
                pos = max(top, highest) + 1
            added = cm.add(store, col["id"], [ep], position=pos, label=f"Episode {num}" if num is not None else "")
            entry = added[0].entry_id
            with store.transaction():
                store.conn.execute("UPDATE collection_entries SET episode_number=? WHERE id=?", (num, entry))
            in_collection.add(ep)
        results.append({"path": item["path"], "episode_id": ep, "status": outcome.status, "entry_id": entry,
                        "episode_number": num, "transcript": item["transcript"]})
    stamp = now()
    with store.transaction():
        store.conn.execute("INSERT OR REPLACE INTO library_roots(collection_id, root_path, last_scan_id, updated_at) "
                           "VALUES (?,?,?,?)", (col["id"], str(root), scan_id, stamp))
        cm._event(store, col["id"], "library_import", {"scan_id": scan_id, "registered": len(results),
                                                       "held_back": len(plan["held_back"]),
                                                       "refused": len(refused),
                                                       "refused_files": refused[:500],
                                                       "sequence_gaps": plan["sequence"]["gaps"]}, actor="user")
    return {"preview": False, "scan_id": scan_id, "collection": col, "registered": results, "refused": refused,
            "transcript_changes_not_applied": not_applied, "held_back": plan["held_back"], "sequence": plan["sequence"]}


# -- preparation ------------------------------------------------------------------------------------------------
def prepare(ws, collection_ref: str, *, max_episodes: int | None = None, log=None) -> dict[str, Any]:
    """Deterministic preprocessing (probe, subtitles, analysis, selection, extraction, alignment) of the active
    entries that still need it. No model call. A missing or changed source pauses only that episode."""
    from ..orchestration.pipeline import Pipeline
    from ..sources.manager import SourceManager, active_video_path
    from ..orchestration.pipeline import tools_from
    store = ws.store
    col = cm.get(store, collection_ref)
    entries = cm.entries(store, col["id"])
    manager = SourceManager(ws, tools_from(ws))
    ready, unavailable = [], []
    for e in entries:
        ep = e["episode_id"]
        try:
            active_video_path(ws, ep)
        except FileNotFoundError:
            unavailable.append({"episode_id": ep, "reason": "source video not reachable (disk disconnected or file "
                                                            "moved); learned knowledge is kept"})
            continue
        problems = manager.verify_unchanged(ep)
        if any("video" in p for p in problems):
            unavailable.append({"episode_id": ep, "reason": "; ".join(problems)})
            continue
        ready.append(ep)
    results = Pipeline(ws, log=log or (lambda m: None)).run(ready, command="collection prepare",
                                                             max_episodes=max_episodes or max(len(ready), 1))
    return {"collection": col["id"], "prepared": [
        {"episode_id": r.episode_id, "status": r.status, "stages": r.stages, "error": r.error} for r in results],
        "unavailable": unavailable}


# -- transcripts ------------------------------------------------------------------------------------------------
def transcript_report(ws, collection_ref: str) -> dict[str, Any]:
    """Per entry: transcript file, revision, encoding, timing, duration alignment, issues, verification state and
    the action needed. Read-only."""
    from ..transcript.revisions import current_revision, disk_status
    store = ws.store
    col = cm.get(store, collection_ref)
    root_row = store.one("SELECT root_path FROM library_roots WHERE collection_id=?", (col["id"],))
    root = Path(root_row["root_path"]) if root_row else None
    rows = []
    for e in cm.entries(store, col["id"]):
        ep = e["episode_id"]
        epi = store.one("SELECT duration_seconds FROM episodes WHERE id=?", (ep,))
        video = store.one("SELECT path FROM source_files WHERE episode_id=? AND kind='video' ORDER BY id DESC LIMIT 1",
                          (ep,))
        rev = current_revision(store, ep)
        row: dict[str, Any] = {"entry_id": e["id"], "position": e["position"], "episode_number": e["episode_number"],
                               "episode_id": ep, "video": _display(video["path"] if video else None, root)}
        if rev is None:
            row.update(transcript=None, state=None, action="no transcript registered: add a .srt/.vtt next to the "
                                                           "video and rescan; visual learning can still be prepared")
            rows.append(row)
            continue
        sub = store.one("SELECT path, format, kind FROM source_files WHERE id=?", (rev.source_file_id,))
        info = {}
        if sub["kind"] == "subtitle":
            try:
                info = sc.inspect_transcript(Path(sub["path"]))
            except OSError:
                info = {"unreadable": True}
        else:
            info = {"embedded": True, "cues": rev.cue_count}
        last = info.get("last_ms")
        dur = epi["duration_seconds"] if epi else None
        issues = store.query("SELECT severity, code FROM subtitle_issues WHERE source_file_id=?", (rev.source_file_id,))
        token = f"{ep}@{rev.revision}:{rev.sha256[:12]}"
        row.update(transcript=_display(sub["path"], root), revision=rev.revision, sha256=rev.sha256[:12],
                   state=rev.review_state, file_on_disk=disk_status(store, rev), encoding=info.get("encoding"),
                   cues=info.get("cues"), untimed_blocks=info.get("untimed_blocks"),
                   timing="timed" if info.get("cues") else "no timed cues",
                   duration_alignment=(None if not (dur and last) else
                                       {"video_s": round(dur, 1), "last_cue_s": round(last / 1000, 1),
                                        "covered_share": round(min(last / 1000 / dur, 9.99), 3)}),
                   structural_issues={"errors": sum(1 for i in issues if i["severity"] == "error"),
                                      "warnings": sum(1 for i in issues if i["severity"] == "warning"),
                                      "codes": sorted({i["code"] for i in issues})},
                   verify_token=token)
        if rev.review_state == "HUMAN_VERIFIED":
            row["action"] = "none: verified by you"
        else:
            row["action"] = ("review the subtitle yourself; if it is correct, include this token in "
                             f"`uvle collection transcript-verify`: {token}")
        rows.append(row)
    states: dict[str, int] = {}
    for r in rows:
        states[str(r.get("state"))] = states.get(str(r.get("state")), 0) + 1
    return {"collection": col["id"], "entries": rows, "states": states,
            "note": "verification is recorded only by you (`transcript-verify --yes` with exact tokens); a scan, a "
                    "file name, a successful parse or an import never verifies a transcript"}


def _display(path: str | None, root: Path | None) -> str | None:
    if path is None:
        return None
    if root is not None:
        try:
            return Path(path).relative_to(root).as_posix()
        except ValueError:
            pass
    return Path(path).name


def transcript_verify(ws, tokens: list[str], *, confirmed: bool, note: str) -> dict[str, Any]:
    """Mark exactly the listed revisions HUMAN_VERIFIED. Each token binds the decision to one revision's content."""
    from ..transcript.revisions import RevisionError, get_revision, set_state
    if not confirmed:
        raise ImportError_("transcript verification is your own decision: pass --yes, and list only revisions you "
                           "have personally reviewed")
    if not note.strip():
        raise ImportError_("give a --note describing your review")
    parsed = []
    for tok in tokens:
        m = _VERIFY_TOKEN.fullmatch(tok.strip())
        if not m:
            raise ImportError_(f"bad token {tok!r}: expected SRC-<12 hex>@<revision>:<sha256 prefix>")
        parsed.append((m.group(1), int(m.group(2)), m.group(3)))
    for ep, number, sha in parsed:                                      # validate all before changing any
        rev = get_revision(ws.store, ep, number)
        if not rev.sha256.startswith(sha):
            raise ImportError_(f"{ep} revision {number} has content {rev.sha256[:12]}, not {sha}: review it again")
    done = []
    for ep, number, _ in parsed:
        try:
            rev = set_state(ws.store, ep, number, "HUMAN_VERIFIED", confirmed=True, note=note)
        except RevisionError as exc:
            done.append({"episode_id": ep, "revision": number, "refused": str(exc)})
            continue
        done.append({"episode_id": ep, "revision": number, "state": rev.review_state})
    return {"results": done}


# -- refresh ----------------------------------------------------------------------------------------------------
def rescan(ws, collection_ref: str, *, probe_media: bool = True) -> dict[str, Any]:
    """Scan the collection's registered root again and compare with what is registered. Registers nothing: new
    files go through ``collection import`` of the new scan, and changed transcripts are only *proposed*
    (``collection apply-changes`` registers the ones you choose). The only thing written is the scan manifest."""
    from ..transcript import changes
    store = ws.store
    col = cm.get(store, collection_ref)
    row = store.one("SELECT root_path, last_scan_id FROM library_roots WHERE collection_id=?", (col["id"],))
    if row is None:
        raise ImportError_("this collection was not imported from a directory; use `collection scan` first")
    root = Path(row["root_path"])
    if not root.is_dir():
        return {"collection": col["id"], "root_available": False,
                "message": "the collection directory is not reachable (removable disk?); nothing changed, nothing "
                           "learned is removed"}
    manifest = sc.save(ws, sc.build(ws, root, probe_media=probe_media))
    entries = cm.entries(store, col["id"])
    in_col = {e["episode_id"] for e in entries}
    seen_eps = set()
    diff: dict[str, list] = {k: [] for k in ("new_videos", "new_transcripts", "changed_transcripts",
                                             "changed_or_replaced_videos", "moved_or_copied", "missing_sources",
                                             "duplicate_content", "unchanged")}
    registered_paths = {os.path.normcase(r["path"]): r["episode_id"] for r in store.query(
        "SELECT episode_id, path FROM source_files WHERE kind='video'")}
    for v in manifest["videos"]:
        if v.get("duplicate_of"):
            diff["duplicate_content"].append({"path": v["path"], "duplicate_of": v["duplicate_of"]})
            continue
        abs_key = os.path.normcase(str(root / v["path"]))
        reg = v.get("registered")
        if reg:
            seen_eps.add(reg["episode_id"])
            (diff["moved_or_copied"] if reg["new_location"] else diff["unchanged"]).append(
                {"path": v["path"], "episode_id": reg["episode_id"]})
        elif abs_key in registered_paths:
            diff["changed_or_replaced_videos"].append({"path": v["path"], "previous_episode": registered_paths[abs_key],
                                                       "new_episode_id": v["episode_id"],
                                                       "note": "new content is a new episode; the previous episode "
                                                               "and its knowledge are kept"})
        else:
            diff["new_videos"].append({"path": v["path"], "episode_number": v.get("episode_number"),
                                       "pairing": v["pairing"]["status"]})
    for ep in sorted(in_col):
        for c in changes.detect(store, ep):
            if c["change"] == "missing":
                diff["missing_sources"].append({"episode_id": ep, "transcripts_missing": [c["file"]]})
            else:
                diff["changed_transcripts"].append({k: c.get(k) for k in ("episode_id", "file", "cues_changed",
                                                                         "current_revision", "apply_token")} |
                                                   {"note": "proposed only: nothing was registered"})
    for ep in sorted(in_col - seen_eps):
        diff["missing_sources"].append({"episode_id": ep, "video": "not found under the collection directory",
                                        "note": "kept; learned knowledge is not removed"})
    known_subs = {os.path.normcase(r["path"]) for r in store.query("SELECT path FROM source_files WHERE "
                                                                   "kind='subtitle'")}
    for t in manifest["transcripts"]:
        if os.path.normcase(str(root / t["path"])) not in known_subs and t["state"] in ("paired", "video_missing"):
            diff["new_transcripts"].append({"path": t["path"], "state": t["state"]})
    with store.transaction():
        store.conn.execute("UPDATE library_roots SET last_scan_id=?, updated_at=? WHERE collection_id=?",
                           (manifest["scan_id"], now(), col["id"]))
    return {"collection": col["id"], "root_available": True, "scan_id": manifest["scan_id"],
            "diff": diff, "counts": {k: len(v) for k, v in diff.items()},
            "next": (f"`uvle collection import -w {ws.name} --scan {manifest['scan_id']} --collection {col['name']}` "
                     "registers the new videos (preview first, then --yes)") if diff["new_videos"] else None}


def detect_changes(ws, collection_ref: str) -> dict[str, Any]:
    """Subtitle and video changes of the registered entries. Strictly read-only: not even a scan is stored."""
    from ..sources.manager import active_video_path
    from ..transcript import changes
    store = ws.store
    col = cm.get(store, collection_ref)
    transcripts, missing = [], []
    entries = cm.entries(store, col["id"])
    for e in entries:
        ep = e["episode_id"]
        try:
            active_video_path(ws, ep)
        except FileNotFoundError:
            missing.append({"position": e["position"], "episode_id": ep, "file": "video"})
        for c in changes.detect(store, ep):
            (missing if c["change"] == "missing" else transcripts).append({"position": e["position"]} | c)
    return {"collection": col["id"], "checked": len(entries), "transcript_changes": transcripts,
            "missing": missing, "registered": 0,
            "note": "read-only: nothing was registered or stored. Apply chosen changes with `uvle collection "
                    f"apply-changes -w {ws.name} TOKEN ... --yes`, or one episode with `uvle transcript refresh`."}


# -- inventory --------------------------------------------------------------------------------------------------
def inventory(ws, collection_ref: str) -> dict[str, Any]:
    """The collection as it stands: discovery facts of the last scan plus registration and learning state."""
    from ..collection import planner, review
    store = ws.store
    col = cm.get(store, collection_ref)
    row = store.one("SELECT root_path, last_scan_id FROM library_roots WHERE collection_id=?", (col["id"],))
    scan_facts = None
    if row and row["last_scan_id"]:
        try:
            m = sc.load(ws, row["last_scan_id"])
            unmatched = [t["path"] for t in m["transcripts"] if t["state"] in ("video_missing", "unsupported")]
            scan_facts = {"scan_id": row["last_scan_id"], "totals": m["totals"], "sequence": m["sequence"],
                          "ambiguous": [v["path"] for v in m["videos"] if v["pairing"]["status"] == "ambiguous"],
                          "transcript_missing": [v["path"] for v in m["videos"]
                                                 if v["pairing"]["status"] == "transcript_missing"],
                          "invalid_transcript": [v["path"] for v in m["videos"]
                                                 if v["pairing"]["status"] == "invalid_transcript"],
                          "duplicates": [v["path"] for v in m["videos"] if v.get("duplicate_of")],
                          "unmatched_transcripts": unmatched, "skipped": m["skipped"]}
            known = {r[0] for r in store.query("SELECT sha256 FROM episodes")}
            last_refusals = {}
            ev = store.one("SELECT detail_json FROM collection_events WHERE collection_id=? AND kind='library_import' "
                           "ORDER BY id DESC LIMIT 1", (col["id"],))
            if ev:
                last_refusals = {r["path"]: r["reason"] for r in json.loads(ev["detail_json"]).get("refused_files", [])}
            importable = {p["path"] for p in plan_import(m)["register"]}
            scan_facts["not_registered"] = [
                {"path": v["path"], "last_import_refusal": last_refusals.get(v["path"]),
                 "retry": f"uvle collection import -w {ws.name} --scan {row['last_scan_id']} --collection "
                          f"{col['name']} --yes"}
                for v in m["videos"] if v["path"] in importable and v.get("sha256") not in known]
        except sc.ScanError as exc:
            scan_facts = {"error": str(exc)}
    plan = planner.plan(ws, col["id"])
    learned, needs_review, eligible_for_learning, not_prepared = [], [], [], []
    for e in plan["entries"]:
        s, f = e["summary"], e["flags"]
        label = {"entry_id": e["entry_id"], "position": e["position"], "episode_id": e["episode_id"]}
        if f["technically_learned"]:
            learned.append(label)
        elif not f["prepared"]:
            not_prepared.append(label)
        elif not f["transcript_verified"]:
            needs_review.append(label)
        elif not f["blocked"] and not f["failed"]:
            eligible_for_learning.append(label | {"calls_minimum": s.get("calls_minimum")})
    numbers = [r["episode_number"] for r in cm.entries(store, col["id"])]
    elig = sum(len(review.eligibility(store, e["episode_id"], e["flags"]["technically_learned"]
                                      and e["flags"]["transcript_verified"])["eligible"]) for e in plan["entries"])
    return {"collection": {"id": col["id"], "name": col["name"]}, "root": row["root_path"] if row else None,
            "scan": scan_facts, "registered_entries": len(plan["entries"]),
            "registered_sequence": sc.sequence(numbers), "learned": learned,
            "needs_transcript_review": needs_review, "eligible_for_learning": eligible_for_learning,
            "not_prepared": not_prepared, "eligible_knowledge_records": elig, "counts": plan["counts"],
            "remaining": plan["remaining"]}


def load_overrides(path: Path | None) -> dict[str, dict]:
    if path is None:
        return {}
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ImportError_("overrides file: expected an object keyed by video path relative to the directory")
    allowed = {"transcript", "episode_number", "exclude"}
    for key, value in data.items():
        if not isinstance(value, dict) or set(value) - allowed:
            raise ImportError_(f"overrides for {key!r}: allowed keys are {sorted(allowed)}")
        if "episode_number" in value and value["episode_number"] is not None and not (
                isinstance(value["episode_number"], int) and value["episode_number"] >= 0):
            raise ImportError_(f"overrides for {key!r}: episode_number must be a non-negative integer or null")
    return data
