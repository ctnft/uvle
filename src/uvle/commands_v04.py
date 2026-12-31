"""V0.4 / V0.4.1 CLI: local library ingestion, the global knowledge index, Skills, the workflow coordinator and
pilot promotion. None of these commands makes a model call. Decisions that are yours (transcript verification,
relationship decisions, Skill review and release, import and promotion) need ``--yes``.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from .commands import _open, _out


def _err(exc: Exception) -> int:
    print(f"refused: {exc}", file=sys.stderr)
    return 4


def _w(p, json_flag=True):
    p.add_argument("-w", "--workspace", required=True, help="Workspace name")
    if json_flag:
        p.add_argument("--json", action="store_true", help="Machine-readable output")
    return p


# -- parsers ----------------------------------------------------------------------------------------------------
def add_collection(csub) -> None:
    s = _w(csub.add_parser("scan", help="Discover videos and transcripts in one folder; writes a reviewable "
                                        "manifest and registers nothing (originals are only read)"))
    s.add_argument("--path", required=True, type=Path, help="The collection folder (absolute path)")
    s.add_argument("--overrides", type=Path, help="JSON: {video path: {transcript, episode_number, exclude}}")
    s.add_argument("--no-probe", action="store_true", help="Skip reading video durations")
    i = _w(csub.add_parser("import", help="Register a scan as a collection in one confirmed step (preview without "
                                          "--yes)"))
    i.add_argument("--scan", required=True, help="SCN-... id from `collection scan`")
    i.add_argument("--collection", help="Collection name (default: from the folder name)")
    i.add_argument("--yes", action="store_true", help="Confirm the reviewed list")
    pr = _w(csub.add_parser("prepare", help="Deterministic preprocessing of every entry that needs it (no AI)"))
    pr.add_argument("collection")
    pr.add_argument("--max-episodes", type=int)
    pr.add_argument("-q", "--quiet", action="store_true")
    iv = _w(csub.add_parser("inventory", help="Files, numbering gaps, pairing, learning state (read-only)"))
    iv.add_argument("collection")
    tr = _w(csub.add_parser("transcripts", help="Transcript preparation report with the action each needs "
                                                "(read-only)"))
    tr.add_argument("collection")
    tv = _w(csub.add_parser("transcript-verify", help="Mark transcript revisions YOU reviewed as HUMAN_VERIFIED "
                                                      "(exact tokens; needs --yes)"))
    tv.add_argument("tokens", nargs="*", help="SRC-<id>@<revision>:<sha256 prefix> from `collection transcripts`")
    tv.add_argument("--manifest", type=Path, help="a file from `collection verify-manifest`, keeping only revisions "
                                                  "you reviewed")
    tv.add_argument("--note", required=True)
    tv.add_argument("--yes", action="store_true", help="Confirm you personally reviewed every listed revision")
    trv = _w(csub.add_parser("transcript-review", help="Collection-wide transcript statistics, findings and a "
                                                       "review priority queue (no AI; verifies nothing)"))
    trv.add_argument("collection")
    trv.add_argument("--order", choices=("priority", "position"), default="priority")
    trv.add_argument("--limit", type=int, default=20, help="queue entries to print")
    sh = _w(csub.add_parser("review-sheets", help="Write local HTML review sheets (video, cues, findings) under "
                                                  "<workspace>/reports/transcript-review"))
    sh.add_argument("collection")
    sh.add_argument("--entries", nargs="+", help="positions, episode numbers or ids (default: all)")
    vm = _w(csub.add_parser("verify-manifest", help="Write a reviewable list of exact revisions for bulk "
                                                    "verification (verifies nothing)"))
    vm.add_argument("collection")
    vm.add_argument("--entries", nargs="+", help="positions, episode numbers or ids (default: all unverified)")
    rs = _w(csub.add_parser("rescan", help="Scan the collection folder again and report what changed (stores "
                                           "the scan manifest; registers no video and no transcript revision)"))
    rs.add_argument("collection")
    rs.add_argument("--no-probe", action="store_true")
    cr = _w(csub.add_parser("caption-review", help="Compare transcripts with the visible captions of retained frames "
                                                   "and, if configured, local speech recognition (no AI call; changes "
                                                   "no transcript and no verification state)"))
    cr.add_argument("collection")
    cr.add_argument("--entries", nargs="+", help="positions, episode numbers or ids (default: all)")
    cr.add_argument("--cached-only", action="store_true", help="compare again from stored readings only: no new "
                    "frames, OCR or speech recognition")
    cr.add_argument("--asr", choices=("off", "auto", "always"), default="auto",
                    help="auto: only episodes whose captions leave numbers, meaning or cues open")
    cr.add_argument("-q", "--quiet", action="store_true")
    cp = _w(csub.add_parser("caption-report", help="Comparison totals and the review queue (read-only)"))
    cp.add_argument("collection")
    cc = _w(csub.add_parser("caption-candidates", help="Write separate, unverified candidate SRT files and diffs into "
                                                       "the private reports folder (your files are never written)"))
    cc.add_argument("collection")
    cc.add_argument("--entries", nargs="+", help="positions, episode numbers or ids (default: all)")
    do = _w(csub.add_parser("declare-origin", help="Record how the supplied subtitle files were made (your statement; "
                                                   "needs --yes)"))
    do.add_argument("collection")
    do.add_argument("origin", choices=("whisper_generated_srt", "supplied_transcript"))
    do.add_argument("--note", required=True)
    do.add_argument("--yes", action="store_true")
    rc = _w(csub.add_parser("reconcile", help="Build separate machine-reconciled transcripts from the stored "
                                              "comparisons (no AI; your files, revisions and states never change)"))
    rc.add_argument("collection")
    rc.add_argument("--entries", nargs="+", help="positions, episode numbers or ids (default: all)")
    es = _w(csub.add_parser("evidence-status", help="Machine assessment and human verification per episode, as two "
                                                    "separate dimensions (read-only)"))
    es.add_argument("collection")
    ch = _w(csub.add_parser("changes", help="Subtitles that changed on disk and the revision each would become "
                                            "(strictly read-only)"))
    ch.add_argument("collection")
    ac = _w(csub.add_parser("apply-changes", help="Register exactly the listed subtitle contents as new RAW revisions "
                                                  "(needs --yes)"))
    ac.add_argument("tokens", nargs="+", help="SRC-...@new:<sha> tokens from `collection changes`")
    ac.add_argument("--yes", action="store_true")


def add_knowledge(knsub) -> None:
    b = _w(knsub.add_parser("build", help="Build or update the global cross-episode index (incremental; no AI)"))
    b.add_argument("--collection")
    q = _w(knsub.add_parser("search", help="Lexical search over indexed knowledge (read-only)"))
    q.add_argument("query")
    q.add_argument("--limit", type=int, default=20)
    q.add_argument("--authoritative-only", action="store_true")
    r = _w(knsub.add_parser("relations", help="Relationship candidates and decisions (read-only)"))
    r.add_argument("--status", choices=("candidate", "source_stated", "confirmed", "rejected", "stale"))
    r.add_argument("--relation")
    r.add_argument("--limit", type=int, default=100)
    d = _w(knsub.add_parser("relation-decide", help="Confirm or reject a relationship (your decision; needs --yes)"))
    d.add_argument("relation")
    d.add_argument("decision", choices=("confirm", "reject"))
    d.add_argument("--note", required=True)
    d.add_argument("--yes", action="store_true")
    a = _w(knsub.add_parser("relate", help="State a relationship between two records yourself (needs --yes)"))
    a.add_argument("from_id")
    a.add_argument("relation")
    a.add_argument("to_id")
    a.add_argument("--note", required=True)
    a.add_argument("--yes", action="store_true")
    cl = _w(knsub.add_parser("claims", help="Knowledge records with their evidence, for claim-level review; also writes "
                                            "a local page (no AI)"))
    cl.add_argument("collection")
    cl.add_argument("--entries", nargs="+", help="positions, episode numbers or ids (default: all)")
    cd = _w(knsub.add_parser("claim-decide", help="Record your decision about one record; it never verifies a "
                                                  "transcript (needs --yes)"))
    cd.add_argument("knowledge_id")
    cd.add_argument("decision", choices=("claim_confirmed", "claim_rejected", "needs_correction", "uncertain"))
    cd.add_argument("--note", required=True)
    cd.add_argument("--yes", action="store_true")
    _w(knsub.add_parser("index-status", help="Global index summary (read-only)"))


def add_parsers(commands) -> None:
    sk = commands.add_parser("skill", help="Compile, inspect, review and export Agent Skills (no AI)")
    ssub = sk.add_subparsers(dest="skill_command", required=True)
    c = _w(ssub.add_parser("compile", help="Compile the collection's Skills from authoritative knowledge"))
    c.add_argument("collection")
    c.add_argument("--spec", type=Path, help="Skill organisation spec (JSON); default: one collection Skill")
    _w(ssub.add_parser("list", help="All builds and their status (read-only)"))
    for name, text in (("inspect", "Manifest, coverage, gates and history of a build (read-only)"),
                       ("validate", "Re-run the structural gates and the staleness check (read-only)")):
        p = _w(ssub.add_parser(name, help=text))
        p.add_argument("name")
        p.add_argument("--version", type=int)
    for name, text in (("review", "Record that YOU reviewed a source-grounded draft (needs --yes)"),
                       ("release", "Release a reviewed build (needs --yes)"),
                       ("withdraw", "Withdraw a build (needs --yes; nothing is deleted)")):
        p = _w(ssub.add_parser(name, help=text))
        p.add_argument("name")
        p.add_argument("--version", type=int, required=True)
        p.add_argument("--note", required=True)
        p.add_argument("--yes", action="store_true")
    e = _w(ssub.add_parser("export", help="Copy a build to a local folder or ZIP (never installs or uploads)"))
    e.add_argument("name")
    e.add_argument("--version", type=int, help="default: the latest released build")
    e.add_argument("--to", type=Path, help="destination folder (default: <workspace>/exports)")
    e.add_argument("--zip", action="store_true")
    e.add_argument("--allow-draft", action="store_true", help="also export an unreviewed source-grounded draft")

    wf = commands.add_parser("workflow", help="Video-to-Skill coordinator: next step, and the deterministic steps")
    wsub = wf.add_subparsers(dest="workflow_command", required=True)
    st = _w(wsub.add_parser("status", help="Where the collection stands and the exact next command (read-only)"))
    st.add_argument("collection")
    ad = _w(wsub.add_parser("advance", help="Run every due deterministic step: prepare, review refresh, knowledge "
                                            "index, Skill compile (no AI; never starts a session)"))
    ad.add_argument("collection")
    ad.add_argument("--spec", type=Path)
    ad.add_argument("-q", "--quiet", action="store_true")


def add_workspace(wsub) -> None:
    for name, text in (("promote", "Make a pilot copy the workspace it was copied from, when every episode it affected is "
                                   "learned (the previous one is archived, never deleted; needs --yes)"),
                       ("technical-transfer", "Like promote, but keeps unfinished learning checkpoints, which stay "
                                              "listed as unfinished. Nothing becomes learned, reviewed or eligible")):
        p = wsub.add_parser(name, help=text)
        p.add_argument("pilot")
        p.add_argument("--into", required=True, help="the workspace the pilot was copied from")
        p.add_argument("--yes", action="store_true")
        p.add_argument("--json", action="store_true")
    r = wsub.add_parser("promotion-recover", help="Show, and with --yes carry out, the safe way out of an interrupted "
                                                  "promotion. Deletes nothing; an unclear state is left to you")
    r.add_argument("transaction", nargs="?")
    r.add_argument("--yes", action="store_true")
    r.add_argument("--keep-current", action="store_true", help="your decision for an unclear state: leave every directory "
                                                               "where it is and reopen the names (needs --note)")
    r.add_argument("--note", default="")
    r.add_argument("--json", action="store_true")


# -- handlers ---------------------------------------------------------------------------------------------------
V04_COLLECTION = ("scan", "import", "prepare", "inventory", "transcripts", "transcript-verify", "rescan",
                  "transcript-review", "review-sheets", "verify-manifest", "changes", "apply-changes", "caption-review",
                  "caption-report", "caption-candidates", "declare-origin", "reconcile", "evidence-status")
V04_TRANSCRIPT = ("assess", "cue-review")


def cmd_transcript_review(args, config, root) -> int:
    from .commands import _episode
    from .transcript import assess as ta
    from .transcript.revisions import RevisionError, current_revision, get_revision
    ws = _open(args, config, root)
    try:
        episode = _episode(ws, args.episode)
        if args.transcript_command == "assess":
            rev = get_revision(ws.store, episode, args.revision) if args.revision else current_revision(ws.store,
                                                                                                         episode)
            if rev is None:
                raise ta.AssessmentError(f"{episode} has no transcript revision")
            out = ta.assess(ws.store, rev, ws.config)
            s, cr = out["summary"], out["cue_review"]
            lines = [f"{episode} revision {rev.revision} ({rev.sha256[:12]}) {rev.review_state}; {s['cues']} cues, "
                     f"speech {s['speech_seconds']} s; structurally valid: {s['structurally_valid']}",
                     f"cue review: {cr['reviewed']}/{cr['cues']} decided, status {cr['status']}; "
                     f"priority points {out['review_priority_points']}"]
            for f in out["findings"]:
                where = f"cue {f['seq']:>3} " if "seq" in f else "         "
                lines.append(f"  {where}[{f['category']}/{f['severity']}] {f['code']}: {f['detail']}")
            lines.append(out["note"])
            _out(out, args.json, "\n".join(lines))
            return 0
        out = ta.record_cue_review(ws.store, episode, args.revision, args.cues, args.decision, note=args.note,
                                   evidence=args.evidence, confirmed=args.yes, config=ws.config)
        _out(out, args.json, f"{out['batch_id']}: {out['decision']} for cue(s) {out['cues']} of revision "
                             f"{out['revision']}\n{out['note']}")
        return 0
    except (ta.AssessmentError, RevisionError) as exc:
        return _err(exc)
    finally:
        ws.close()
V04_KNOWLEDGE = ("build", "search", "relations", "relation-decide", "relate", "index-status", "claims",
                 "claim-decide")


def _caption_text(rep: dict, *, limit: int) -> str:
    t = rep["totals"]
    lines = [f"compared {t['assessed']} of {t['episodes']} episodes, {t['cues']} cues ({t['cues_with_caption']} with a "
             f"visible caption); caption styles {t['styles']}; audio compared in {t['audio_compared']}",
             "outcomes: " + "  ".join(f"{k}={v}" for k, v in t["outcomes"].items() if v),
             "proposals: " + ("  ".join(f"{k}={v}" for k, v in sorted(t["proposals"].items())) or "none"),
             f"cues to review: {t['to_review']}"]
    for q in rep["queue"][:limit]:
        lines.append(f"  #{q['position']} [{q['style']}] {q['to_review']}/{q['cues']} to review, {q['material']} material")
    return "\n".join(lines + [rep["note"]])


def cmd_collection(args, config, root) -> int:
    from .collection import manifest as cm
    from .library import caption_review as cr, importer, reconcile, scan as sc, transcript_review as tr
    from .transcript import changes
    from .transcript.revisions import RevisionError
    sub = args.collection_command
    ws = _open(args, config, root, view=sub in ("inventory", "transcripts", "changes", "caption-report",
                                                "evidence-status"))
    try:
        if sub == "scan":
            overrides = importer.load_overrides(args.overrides)
            m = sc.save(ws, sc.build(ws, args.path, overrides=overrides, probe_media=not args.no_probe))
            t, q = m["totals"], m["sequence"]
            text = [f"scan {m['scan_id']}  ({m['manifest_path']})",
                    f"videos {t['videos']} (distinct {t['distinct_videos']}), transcripts {t['transcripts']} "
                    f"(supported {t['supported_transcripts']}), ignored files {m['ignored_files']}, skipped "
                    f"{len(m['skipped'])}",
                    "pairing: " + ", ".join(f"{k} {v}" for k, v in t["pairing"].items()),
                    f"episode numbers: {len(q['available_numbers'])} found, highest {q['highest_number']}, "
                    f"{len(q['gaps'])} missing (informational), {q['unnumbered']} unnumbered",
                    f"duration {t['duration_seconds'] / 3600:.2f} h, size {t['size_bytes'] / 1e9:.2f} GB, "
                    f"already registered {t['already_registered']}, new {t['new']}",
                    f"next: uvle collection import -w {ws.name} --scan {m['scan_id']}   (preview; add --yes to "
                    "register)"]
            _out({k: m[k] for k in ("scan_id", "manifest_path", "totals", "sequence", "skipped")} |
                 {"videos": [{k: v.get(k) for k in ("path", "episode_number", "number_source", "pairing",
                                                     "duplicate_of", "registered", "duration_seconds")}
                             for v in m["videos"]]}, args.json, "\n".join(text))
            return 0
        if sub == "import":
            out = importer.import_scan(ws, args.scan, collection=args.collection, confirmed=args.yes)
            if out["preview"]:
                lines = [f"preview of {args.scan} -> collection {out['collection']} (nothing registered)"]
                lines += [f"  register  {r['path']}  number={r['episode_number']} ({r['number_source']})  "
                          f"transcript={r['transcript'] or '-'}  [{r['pairing']}]"
                          + ("  already registered" if r["already_registered"] else "") for r in out["register"]]
                lines += [f"  hold      {h['path']}: {h['reason']}" for h in out["held_back"]]
                lines.append(f"gaps (informational): {out['sequence']['gaps'] or 'none'}")
                lines.append("repeat with --yes to register the list above")
                _out(out, args.json, "\n".join(lines))
                return 0
            _out(out, args.json, f"collection {out['collection']['name']} ({out['collection']['id']}): registered "
                                 f"{len(out['registered'])}, held back {len(out['held_back'])}, refused "
                                 f"{len(out['refused'])}; next: uvle collection prepare -w {ws.name} "
                                 f"{out['collection']['name']}")
            return 0
        if sub == "prepare":
            log = (lambda m: None) if args.quiet else (lambda m: print(m, flush=True))
            out = importer.prepare(ws, args.collection, max_episodes=args.max_episodes, log=log)
            _out(out, args.json, "\n".join([f"{p['episode_id']}: {p['status']}" + (f"  {p['error']}" if p['error']
                                                                                    else "") for p in out["prepared"]]
                                           + [f"{u['episode_id']}: paused - {u['reason']}" for u in out["unavailable"]])
                 or "nothing to prepare")
            return 0 if not out["unavailable"] else 3
        if sub == "inventory":
            out = importer.inventory(ws, args.collection)
            q = out["registered_sequence"]
            text = [f"collection {out['collection']['name']}: {out['registered_entries']} registered entries",
                    f"numbers: {len(q['available_numbers'])} present, highest {q['highest_number']}, missing "
                    f"{q['gaps'] or 'none'} (informational)",
                    f"learned {len(out['learned'])}, waiting for transcript review {len(out['needs_transcript_review'])}"
                    f", ready to learn {len(out['eligible_for_learning'])}, not prepared {len(out['not_prepared'])}",
                    f"eligible knowledge records {out['eligible_knowledge_records']}"]
            if out.get("scan") and "totals" in out["scan"]:
                s = out["scan"]
                text.append(f"last scan {s['scan_id']}: ambiguous {len(s['ambiguous'])}, transcript missing "
                            f"{len(s['transcript_missing'])}, invalid {len(s['invalid_transcript'])}, duplicates "
                            f"{len(s['duplicates'])}, unmatched transcripts {len(s['unmatched_transcripts'])}")
            _out(out, args.json, "\n".join(text))
            return 0
        if sub == "transcripts":
            out = importer.transcript_report(ws, args.collection)
            _out(out, args.json, "\n".join(
                f"{r['position']:>4}  {r['episode_id']}  {r.get('state') or '-':15} {r.get('transcript') or '-'}"
                f"\n      {r['action']}" for r in out["entries"]) + "\n" + out["note"])
            return 0
        if sub == "transcript-review":
            out = tr.collection_review(ws, args.collection, order=args.order)
            t = out["totals"]
            text = ["  ".join(f"{k}={v}" for k, v in t.items()), f"priority: {out['priority_rule']}",
                    "review queue:"]
            text += [f"  {q['position']:>4}  {q['points']:>4} pts  {q['label'][:70]}\n        "
                     f"{'; '.join(q['reasons']) or 'no findings (not evidence of accuracy)'}"
                     for q in out["review_queue"][:args.limit]]
            text.append(out["note"])
            _out(out, args.json, "\n".join(text))
            return 0
        if sub == "review-sheets":
            out = tr.write_sheets(ws, args.collection, entries=args.entries)
            _out(out, args.json, f"{out['sheets']} sheet(s) in {out['directory']}\nopen: {out['index']}\n{out['note']}")
            return 0
        if sub == "verify-manifest":
            out = tr.verify_manifest(ws, args.collection, entries=args.entries)
            _out(out, args.json, f"{out['revisions']} revision(s) listed in {out['manifest']} (nothing verified)\n"
                                 f"next: {out['next']}")
            return 0
        if sub == "transcript-verify" and args.manifest:
            if args.tokens:
                raise importer.ImportError_("give either tokens or --manifest, not both")
            out = tr.verify_from_manifest(ws, args.manifest, confirmed=args.yes, note=args.note)
            _out(out, args.json, "\n".join(f"{r['episode_id']} r{r['revision']}: {r.get('state') or r['refused']}"
                                           for r in out["results"]))
            return 0 if all("state" in r for r in out["results"]) else 4
        if sub == "transcript-verify":
            if not args.tokens:
                raise importer.ImportError_("list the exact tokens you reviewed, or give --manifest")
            out = importer.transcript_verify(ws, args.tokens, confirmed=args.yes, note=args.note)
            _out(out, args.json, "\n".join(f"{r['episode_id']} r{r['revision']}: {r.get('state') or r['refused']}"
                                           for r in out["results"]))
            return 0 if all("state" in r for r in out["results"]) else 4
        if sub == "caption-review":
            log = None if args.quiet or args.json else (lambda m: print(m, flush=True))
            out = cr.review_collection(ws, args.collection, entries=args.entries, asr=args.asr,
                                       cached_only=args.cached_only, log=log)
            _out(out, args.json, _caption_text(out["report"], limit=0) +
                 "".join(f"\nnot compared #{f['position']}: {f['reason']}" for f in out["failed"]))
            return 0 if not out["failed"] else 4
        if sub == "caption-report":
            out = cr.collection_report(ws, args.collection)
            _out(out, args.json, _caption_text(out, limit=20))
            return 0
        if sub == "caption-candidates":
            out = cr.write_candidates(ws, args.collection, entries=args.entries)
            _out(out, args.json, "\n".join([f"#{w['position']}: {w['proposals_used']} proposal(s) used, "
                                            f"{w['cues_still_open']} cue(s) still open" for w in out["written"]] +
                                           [f"#{s['position']}: skipped, {s['reason']}" for s in out["skipped"]] +
                                           [f"folder: {out['directory']}", out["note"]]))
            return 0
        if sub == "declare-origin":
            out = reconcile.declare_origin(ws, args.collection, args.origin, note=args.note, confirmed=args.yes)
            _out(out, args.json, f"{out['collection']}: subtitles are recorded as {out['origin']}")
            return 0
        if sub == "reconcile":
            out = reconcile.reconcile_collection(ws, args.collection, entries=args.entries)
            t, few = out["totals"], len(out["episodes"]) <= 3
            lines = [f"reconciled {len(out['episodes'])} episode(s), {t['cues']} cues: {t['changed_cues']} changed, "
                     f"{t['cues_needing_review']} need your review, {t['cues_unresolved']} unresolved",
                     "differences: " + "  ".join(f"{k}={v}" for k, v in t["dispositions"].items()),
                     "categories: " + "  ".join(f"{k}={v}" for k, v in t["categories"].items())]
            for e in out["episodes"] if few else []:
                lines.append(f"#{e['position']} {e['id']} (revision {e['revision']})")
                for c in e["changes"]:
                    lines += [f"  cue {c['seq']} at {c['start']}", f"    original:   {c['original']}",
                              f"    reconciled: {c['reconciled']}", f"    caption:    {c['caption']}",
                              f"    audio:      {c['audio'] or 'not run'}", f"    why:        {'; '.join(c['reasons'])}"]
                lines.append(f"  files: {e['files']['srt']}")
            lines += [f"#{s['position']}: skipped, {s['reason']}" for s in out["skipped"]]
            _out(out, args.json, "\n".join(lines + [out["note"]]))
            return 0
        if sub == "evidence-status":
            col = cm.get(ws.store, args.collection)
            rows = [{"position": e["position"]} | reconcile.evidence_state(ws, e["episode_id"])
                    for e in cm.entries(ws.store, col["id"])]
            _out(rows, args.json, "\n".join(f"#{r['position']} r{r.get('revision')}  machine={r['machine']}  "
                                            f"human={r['human']}{' (partially reviewed)' if r['partially_reviewed'] else ''}"
                                            f"  origin={r.get('origin')}" for r in rows))
            return 0
        if sub == "changes":
            out = importer.detect_changes(ws, args.collection)
            lines = [f"checked {out['checked']} entries: {len(out['transcript_changes'])} changed subtitle(s), "
                     f"{len(out['missing'])} missing file(s)"]
            for c in out["transcript_changes"]:
                lines.append(f"  #{c['position']} {c['file']}: {c.get('cues_changed', '?')} cue(s) differ from revision "
                             f"{c['current_revision']} ({c['current_state']})\n      {c['apply_token']}")
            lines += [f"  #{m['position']} missing: {m['file']}" for m in out["missing"]]
            _out(out, args.json, "\n".join(lines + [out["note"]]))
            return 0
        if sub == "apply-changes":
            out = changes.apply(ws, args.tokens, confirmed=args.yes)
            _out(out, args.json, "\n".join(f"{r['episode_id']}: revision {r['revision']} {r['state']}"
                                           for r in out["applied"]) + "\n" + out["note"])
            return 0
        if sub == "rescan":
            out = importer.rescan(ws, args.collection, probe_media=not args.no_probe)
            _out(out, args.json, out.get("message") or ("  ".join(f"{k}={v}" for k, v in out["counts"].items())
                                                        + (f"\nnext: {out['next']}" if out["next"] else "")))
            return 0
    except (importer.ImportError_, sc.ScanError, tr.ReviewError, RevisionError) as exc:
        return _err(exc)
    finally:
        ws.close()
    return 2


def cmd_knowledge(args, config, root) -> int:
    from .kb import index as kb
    from .library import claims
    from .library.transcript_review import ReviewError
    sub = args.knowledge_command
    ws = _open(args, config, root, view=sub in ("search", "relations", "index-status"))
    try:
        store = ws.store
        if sub == "build":
            out = kb.build(ws, args.collection)
            _out(out, args.json, "indexed (no AI): " + "  ".join(f"{k}={v}" for k, v in out.items()
                                                                 if not isinstance(v, dict)) +
                 f"\nroles: {out['totals']}\nrelations: {out['relations']}")
            return 0
        if sub == "search":
            roles = ("authoritative",) if args.authoritative_only else ("authoritative", "clarification_only")
            hits = kb.search(store, args.query, roles=roles, limit=args.limit)
            _out(hits, args.json, "\n".join(f"{h['knowledge_id']}  [{h['role']}, {h['kind']}]  {h['statement'][:140]}"
                                            for h in hits) or "no match")
            return 0
        if sub == "relations":
            sql, params = "SELECT * FROM knowledge_relations WHERE 1=1", []
            if args.status:
                sql += " AND status=?"
                params.append(args.status)
            if args.relation:
                sql += " AND relation=?"
                params.append(args.relation)
            rows = [dict(r) for r in store.query(sql + " ORDER BY id LIMIT ?", (*params, args.limit))]
            _out(rows, args.json, "\n".join(f"{r['id']}  {r['from_id']} -{r['relation']}-> {r['to_id']}  "
                                            f"[{r['status']}, {r['method']}"
                                            + (f", {r['score']}" if r["score"] is not None else "") + "]"
                                            for r in rows) or "no relations")
            return 0
        if sub == "relation-decide":
            out = kb.decide_relation(store, args.relation, args.decision, note=args.note, confirmed=args.yes)
            _out(out, args.json, f"{out['id']}: {out['status']}")
            return 0
        if sub == "relate":
            out = kb.assert_relation(store, args.from_id, args.relation, args.to_id, note=args.note,
                                     confirmed=args.yes)
            _out(out, args.json, f"{out['id']}: {out['relation']} {out['status']}")
            return 0
        if sub == "claims":
            out = claims.write_sheet(ws, args.collection, entries=args.entries)
            _out(out, args.json, f"{out['claims']} claim(s)\nopen: {out['page']}")
            return 0
        if sub == "claim-decide":
            out = claims.decide(ws, args.knowledge_id, args.decision, note=args.note, confirmed=args.yes)
            _out(out, args.json, f"{out['knowledge_id']}: {out['decision']}; {out['note']}")
            return 0
        if sub == "index-status":
            out = kb.status(store)
            _out(out, args.json, json.dumps(out, indent=1))
            return 0
    except (kb.IndexError_, ReviewError) as exc:
        return _err(exc)
    finally:
        ws.close()
    return 2


def cmd_skill(args, config, root) -> int:
    from .skills import compiler, gates
    sub = args.skill_command
    ws = _open(args, config, root, view=sub in ("list", "inspect", "validate"))
    try:
        store = ws.store
        if sub == "compile":
            builds = compiler.compile_collection(ws, args.collection, args.spec)
            lines = []
            for b in builds:
                if b["unchanged"]:
                    lines.append(f"{b['skill_name']}: unchanged (v{b['version']}, {b['status']}); no new version")
                else:
                    v = b["validation"]
                    lines.append(f"{b['skill_name']} v{b['version']}: {b['status']}  ({ws.root / b['package_path']})"
                                 f"\n  modules changed: {', '.join(b['modules_changed']) or 'none'}"
                                 + "".join(f"\n  gate error: {e}" for e in v["errors"])
                                 + "".join(f"\n  warning: {w}" for w in v["warnings"]))
            _out([{k: v for k, v in b.items() if k != "manifest_json"} for b in builds], args.json, "\n".join(lines))
            return 0
        if sub == "list":
            rows = [dict(r) for r in store.query("SELECT id, skill_name, version, status, created_at FROM skill_builds "
                                                 "ORDER BY skill_name, version")]
            _out(rows, args.json, "\n".join(f"{r['id']}  {r['status']}  {r['created_at']}" for r in rows)
                 or "no Skill builds")
            return 0
        build = compiler.get_build(store, args.name, getattr(args, "version", None))
        if sub in ("inspect", "validate"):
            report = gates.validate(ws, ws.resolve(build["package_path"]), build_fp=build["dependency_fingerprint"],
                                    current_fp=compiler.current_fingerprint(ws, build),
                                    package_sha=build["package_sha256"])
            manifest = json.loads((ws.resolve(build["package_path"]) / "manifest.json").read_text(encoding="utf-8"))
            history = [dict(r) for r in store.query("SELECT from_status, to_status, actor, note, created_at FROM "
                                                    "skill_status_events WHERE build_id=? ORDER BY id", (build["id"],))]
            out = {"build": {k: v for k, v in build.items() if k != "manifest_json"}, "gates": report,
                   "coverage": manifest.get("coverage"), "files": manifest.get("files"), "history": history}
            cov = manifest.get("coverage") or {}
            text = [f"{build['id']}  {build['status']}  ({ws.root / build['package_path']})",
                    f"gates: {'passed' if report['passed'] else 'FAILED'}; stale: {report['stale']}",
                    *[f"  error: {e}" for e in report["errors"]], *[f"  warning: {w}" for w in report["warnings"]],
                    f"episodes used {len(cov.get('episodes_used', []))}, not yet learned "
                    f"{len(cov.get('episodes_not_yet_learned', []))}, gaps {len(cov.get('sequence_gaps', []))}",
                    f"records: {cov.get('records')}", f"files: {', '.join(manifest.get('files', []))}"]
            _out(out, args.json, "\n".join(text))
            return 0 if report["passed"] else 1
        if sub in ("review", "release", "withdraw"):
            to = {"review": "reviewed", "release": "released", "withdraw": "withdrawn"}[sub]
            out = compiler.set_status(ws, args.name, args.version, to, note=args.note, confirmed=args.yes)
            _out({k: v for k, v in out.items() if k != "manifest_json"}, args.json, f"{out['id']}: {out['status']}")
            return 0
        if sub == "export":
            if args.version is None:
                row = store.one("SELECT version FROM skill_builds WHERE skill_name=? AND status='released' ORDER BY "
                                "version DESC LIMIT 1", (args.name,))
                if row is None and not args.allow_draft:
                    raise gates.GateError(f"{args.name} has no released build; give --version (and --allow-draft for "
                                          "an unreviewed draft)")
                build = compiler.get_build(store, args.name, row["version"] if row else None)
            out = gates.export(ws, build, to=args.to, as_zip=args.zip, allow_draft=args.allow_draft)
            _out(out, args.json, f"exported {out['build']} ({out['status']}) to {out['exported_to']}\n{out['note']}")
            return 0
    except (compiler.SkillError, gates.GateError) as exc:
        return _err(exc)
    finally:
        ws.close()
    return 2


def cmd_workflow(args, config, root) -> int:
    from . import workflow
    ws = _open(args, config, root, view=args.workflow_command == "status")
    try:
        if args.workflow_command == "status":
            out = workflow.status(ws, args.collection)
        else:
            log = (lambda m: None) if args.quiet else (lambda m: print(m, flush=True))
            out = workflow.advance(ws, args.collection, spec=args.spec, log=log)
            out = out["status"] | {"advanced": {k: out[k] for k in ("refresh", "knowledge") if k in out},
                                   "skills": out["skills"]}
        lines = [f"{s['state']:10} {s['step']}: {s['detail']}" + (f"\n           -> {s['command']}" if s["command"]
                                                                   else "") for s in out["steps"]]
        if out.get("skills"):
            lines += [f"skill {s['id']}: {s['status']}" + (" (unchanged)" if s.get("unchanged") else "")
                      for s in out["skills"]]
        _out(out, args.json, "\n".join(lines))
        return 0
    finally:
        ws.close()


def cmd_promote(args, config, root) -> int:
    from .library import promote
    mode = promote.TECHNICAL if args.workspace_command == "technical-transfer" else promote.LEARNING
    try:
        out = promote.promote(config, root, args.pilot, args.into, confirmed=args.yes, mode=mode)
    except promote.PromotionError as exc:
        return _err(exc)
    if out["promoted"]:
        text = (f"{'transferred' if mode == promote.TECHNICAL else 'promoted'} {args.pilot} -> {args.into}; previous "
                f"{args.into} kept as {out['archived_previous_as']}")
    elif out["ok"]:
        text = "all checks pass; repeat with --yes\n" + json.dumps(out["facts"], indent=1)
    else:
        text = ("not transferable:\n" if mode == promote.TECHNICAL else "not promotable:\n") + \
            "\n".join(f"  - {p}" for p in out["problems"])
    if mode == promote.TECHNICAL and out["incomplete"]:
        text += "\nstill unfinished (stays so):\n" + "\n".join(f"  - {i}" for i in out["incomplete"])
    _out(out, args.json, text)
    return 0 if out["ok"] else 4


def cmd_promotion_recover(args, config, root) -> int:
    from .library import promote
    try:
        out = promote.recover(config, root, confirmed=args.yes, transaction=args.transaction,
                              keep_current=args.keep_current, note=args.note)
    except (promote.PromotionError, OSError) as exc:
        return _err(exc)
    lines = [f"{out['state'].replace('_', ' ')}" + (f": {out['transaction']}" if out.get("transaction") else "")]
    lines += [f"  {c['name']}: " + ("missing" if not c["exists"] else {
        "pilot": "holds the pilot, unchanged", "target": "holds the previous target, unchanged"}.get(
            c["content"], f"{c['content']}")) for c in out.get("copies", [])]
    if out["state"] == "planned":
        lines.append({"close": "nothing was moved; --yes reopens both names",
                      "restore": "--yes gives the target its name back; the pilot stays as it is",
                      "finish": "--yes completes the names and markers of the finished replacement"}[out["action"]])
    elif out["state"] == "owner_decision_required":
        lines.append("the copies are not the recorded ones, so nothing is moved. Check them; to reopen the names with every "
                     "directory where it is now: --keep-current --note \"...\" --yes")
    _out(out, args.json, "\n".join(lines))
    return 0 if out["recovered"] or out["state"] in ("nothing_to_recover", "planned") else 4
