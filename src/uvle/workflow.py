"""Video-to-Skill workflow coordinator (ADR-036). It sequences existing components and never duplicates them:

scan -> import -> prepare -> transcript review -> bounded learning session -> knowledge index -> Skill compile ->
review -> export.

``status`` is read-only and names the next step with its exact command. ``advance`` runs every deterministic step
that is due (prepare, review refresh, knowledge index, Skill compile). It never makes a model call, never creates,
approves, runs or resumes a session, never verifies a transcript and never reviews or releases a Skill: those
steps are printed for you to run.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any


def status(ws, collection_ref: str) -> dict[str, Any]:
    from .collection import manifest as cm
    from .library import importer
    store = ws.store
    col = cm.get(store, collection_ref)
    inv = importer.inventory(ws, col["id"])
    w = ws.name
    skills = [dict(r) for r in store.query("SELECT skill_name, version, status FROM skill_builds WHERE "
                                           "collection_id=? ORDER BY skill_name, version", (col["id"],))]
    indexed = store.one("SELECT COUNT(*) FROM global_knowledge WHERE episode_id IN (SELECT s.episode_id FROM "
                        "collection_entry_sources s JOIN collection_entries e ON e.id = s.entry_id WHERE "
                        "e.collection_id=? AND s.status='current')", (col["id"],))[0]
    steps = []

    def step(name, state, detail, command=None, yours=False):
        steps.append({"step": name, "state": state, "detail": detail, "command": command, "your_decision": yours})

    step("scan and import", "done" if inv["registered_entries"] else "todo",
         f"{inv['registered_entries']} registered entries", None if inv["registered_entries"] else
         f'uvle collection scan -w {w} --path "<your collection folder>"')
    scan = inv.get("scan") or {}
    if scan.get("ambiguous") or scan.get("invalid_transcript"):
        step("resolve ambiguous pairs", "needs_you",
             f"{len(scan.get('ambiguous', []))} ambiguous, {len(scan.get('invalid_transcript', []))} invalid "
             "transcript(s)", f"uvle collection scan -w {w} --path ... --overrides <file.json>", True)
    np = len(inv["not_prepared"])
    step("prepare evidence (no AI)", "todo" if np else "done", f"{np} entries not prepared",
         f"uvle workflow advance -w {w} {col['name']}" if np else None)
    nr = len(inv["needs_transcript_review"])
    step("transcript review", "needs_you" if nr else "done", f"{nr} entries wait for your transcript verification "
         "(verify progressively; learning can start with the ones you verified)",
         (f"uvle collection transcript-review -w {w} {col['name']}  then  uvle collection review-sheets -w {w} "
          f"{col['name']}") if nr else None, bool(nr))
    el = inv["eligible_for_learning"]
    calls = sum(e.get("calls_minimum") or 0 for e in el)
    positions = " ".join(str(e["position"]) for e in el[:50])
    state = "needs_you" if el else ("waiting" if nr else ("done" if inv["learned"] else "waiting"))
    step("bounded learning session", state,
         f"{len(el)} verified entries ready to learn (estimate at least {calls} calls); {len(inv['learned'])} "
         f"learned; {nr} waiting for verification (skipped, queue kept)",
         (f"uvle collection plan -w {w} {col['name']}  then  uvle session create -w {w} {col['name']} --entries "
          f"{positions} --calls <N> --retries 0  then  `session status`, `session approve <id> --yes`, "
          "`session run <id> --dry-run`, `session run <id> --yes`") if el else None, bool(el))
    step("knowledge index (no AI)", "done" if indexed else ("todo" if inv["learned"] else "waiting"),
         f"{indexed} records indexed", f"uvle knowledge build -w {w} --collection {col['name']}")
    latest = {}
    for s in skills:
        latest[s["skill_name"]] = s
    step("compile Skills (no AI)", "done" if latest else ("todo" if inv["learned"] else "waiting"),
         ", ".join(f"{k} v{v['version']} {v['status']}" for k, v in latest.items()) or "none compiled",
         f"uvle skill compile -w {w} {col['name']}")
    drafts = [k for k, v in latest.items() if v["status"] == "source_grounded_draft"]
    if drafts:
        step("review and release", "needs_you", f"{len(drafts)} draft(s) await your review: {', '.join(drafts)}",
             f"uvle skill inspect -w {w} {drafts[0]}  then  uvle skill review -w {w} {drafts[0]} --version "
             f"{latest[drafts[0]]['version']} --note ... --yes", True)
    nxt = next((s for s in steps if s["state"] in ("todo", "needs_you")), None)
    return {"collection": {"id": col["id"], "name": col["name"]}, "steps": steps, "next": nxt,
            "inventory": {k: inv[k] for k in ("registered_entries", "registered_sequence", "counts", "remaining")}}


def advance(ws, collection_ref: str, *, spec: Path | None = None, log=None) -> dict[str, Any]:
    from .collection import manifest as cm, sync
    from .kb import index as kb
    from .library import importer
    from .skills import compiler
    col = cm.get(ws.store, collection_ref)
    out: dict[str, Any] = {"collection": col["id"]}
    out["prepare"] = importer.prepare(ws, col["id"], log=log)
    out["refresh"] = sync.refresh(ws, col["id"])
    out["knowledge"] = kb.build(ws, col["id"])
    learned = ws.store.one("SELECT COUNT(*) FROM global_knowledge g WHERE g.role='authoritative' AND g.episode_id IN "
                           "(SELECT s.episode_id FROM collection_entry_sources s JOIN collection_entries e ON "
                           "e.id = s.entry_id WHERE e.collection_id=? AND s.status='current')", (col["id"],))[0]
    if learned:
        out["skills"] = [{k: b.get(k) for k in ("id", "status", "unchanged", "modules_changed", "validation")}
                         for b in compiler.compile_collection(ws, col["id"], spec)]
    else:
        out["skills"] = []
        out["skills_note"] = "no authoritative knowledge yet: nothing to compile"
    out["status"] = status(ws, col["id"])
    return out
