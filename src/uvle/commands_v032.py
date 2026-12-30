"""V0.3.2 CLI: collections, budget-bounded sessions, the review queue.

Inspection commands (``collection status|plan|coverage``, ``session status|list``, ``review list|show``,
``session run|resume --dry-run``) open the workspace as a view (ADR-025): nothing they do in the database persists and
no Claude Code process is started. ``collection plan`` writes only its derived cache under ``<ws>/cache/``.
Model calls happen only in ``session run|resume --yes`` of an approved session.
"""
from __future__ import annotations

import dataclasses
import json
import sys

from .commands import _open, _out


def _err(exc: Exception) -> int:
    print(f"refused: {exc}", file=sys.stderr)
    return 4


# -- collection ---------------------------------------------------------------------------------------------
def cmd_collection(args, config, root) -> int:
    from .collection import acceptance, chunks, depth, ledger, manifest as cm, planner, review
    from .collection.acceptance import AcceptanceError
    from .collection.depth import DepthError
    from .collection.manifest import CollectionError
    sub = args.collection_command
    ws = _open(args, config, root, view=sub in ("status", "plan", "coverage", "list"))
    try:
        store = ws.store
        if sub == "list":
            rows = [dict(r) for r in store.query("SELECT id, name, default_depth, created_at FROM collections "
                                                 "ORDER BY created_at")]
            _out(rows, args.json, "\n".join(f"{r['id']}  {r['name']}  depth {r['default_depth']}" for r in rows)
                 or "no collections")
            return 0
        if sub == "create":
            col = cm.create(store, args.name, description=args.description,
                            default_depth=args.depth if args.depth is not None else config.get("collection",
                                                                                               "default_depth"))
            _out(col, args.json, f"created {col['id']} ({col['name']})")
            return 0
        col = cm.get(store, args.collection)
        if sub == "add":
            res = cm.add(store, col["id"], args.episodes, rule=args.order, position=args.position, label=args.label)
            _out([dataclasses.asdict(r) for r in res], args.json,
                 "\n".join(f"added {r.entry_id} at position {r.position}" + (" (possible duplicate content)" if r.possible_duplicate_of else "") for r in res))
            return 0
        if sub == "replace":
            out = cm.replace_source(store, col["id"], args.entry, args.episode, args.reason)
            _out(out, args.json, f"entry {args.entry}: source replaced; previous revision kept as history")
            return 0
        if sub == "remove":
            cm.remove(store, col["id"], args.entry, args.reason)
            print(f"entry {args.entry} removed (history kept; nothing deleted)")
            return 0
        if sub == "status":
            rows = cm.entries(store, col["id"], include_removed=args.all)
            data = {"collection": col, "entries": rows, "events": cm.events(store, col["id"], 20)}
            lines = [f"{col['id']}  {col['name']}  default depth {col['default_depth']}  entries {len(rows)}"]
            lines += [f"  {r['position']:>5}  {r['id']}  {r['episode_id']}  {r['status']}  {r.get('label') or ''}"
                      for r in rows]
            _out(data, args.json, "\n".join(lines))
            return 0
        if sub == "plan":
            p = planner.plan(ws, col["id"], verify=args.verify)
            lines = [f"{p['collection']['name']}: " + "  ".join(f"{k}={v}" for k, v in p["counts"].items()),
                     f"remaining calls (estimate, minimum): {p['remaining']['calls_minimum_estimate']}"
                     f"  not estimable: {p['remaining']['entries_not_estimable']}",
                     f"review queue: {p['review_queue']['open']} open, {p['review_queue']['blocking']} blocking",
                     f"incremental: reused {p['incremental']['summaries_reused']}, recomputed "
                     f"{p['incremental']['summaries_recomputed']}"]
            for e in p["entries"][:200]:
                f = e["flags"]
                state = ("accepted" if f["accepted"] else "learned" if f["technically_learned"] else "blocked"
                         if f["blocked"] else "failed" if f["failed"] else "pending")
                lines.append(f"  {e['position']:>5}  {e['entry_id']}  {e['episode_id']}  {state:8}  depth "
                             f"{e['depth']['achieved']}/{e['depth']['requested']}"
                             f"{' (unavailable)' if e['depth']['unavailable'] else ''}  review "
                             f"{e['open_review_items']}/{e['blocking_review_items']}")
            _out(p, args.json, "\n".join(lines))
            return 0
        if sub == "depth":
            entry_id = cm.entry(store, col["id"], args.entry)["id"] if args.entry else None
            depth.set_level(store, col, args.level, entry_id=entry_id, reason=args.reason)
            info = depth.LEVELS[args.level]
            print(f"depth {args.level} ({info.name}) set for {entry_id or 'the collection default'}"
                  + ("" if info.available else "; this level is NOT AVAILABLE in V0.3.2 and will be reported as "
                                               "unavailable; no AI work runs for it"))
            return 0
        if sub == "refresh":
            entries = cm.entries(store, col["id"])
            counts = {"entries": 0, "raised": 0, "cleared": 0, "superseded": 0, "chunks_added": 0}
            for e in entries:
                s = planner.summarise_episode(ws, e["episode_id"])
                c = review.sync(ws, e["episode_id"], summary=s, collection_id=col["id"], entry_id=e["id"])
                for k in ("raised", "cleared", "superseded"):
                    counts[k] += c[k]
                plan_ = chunks.for_episode(ws, e["episode_id"])
                if plan_:
                    counts["chunks_added"] += chunks.record_plan(store, e["episode_id"], e["source_sha256"], plan_)
                if s["prepared"]:
                    from .learning.engine import LearningBlocked, LearningEngine
                    try:
                        ledger.rebuild(ws, e["episode_id"], chunk_plan=plan_,
                                       report=LearningEngine(ws, e["episode_id"]).coverage_report())
                    except (LearningBlocked, FileNotFoundError):
                        pass
                counts["entries"] += 1
            _out(counts, args.json, "refreshed (no AI): " + "  ".join(f"{k}={v}" for k, v in counts.items()))
            return 0
        if sub == "accept":
            out = acceptance.accept(ws, col["id"], args.entry, confirmed=args.yes, note=args.note)
            _out(out, args.json, f"accepted {out['entry_id']} at depth {out['depth']} (technical acceptance; "
                                 f"practical validation: not_validated)")
            return 0
        if sub == "coverage":
            entries = [cm.entry(store, col["id"], args.entry)] if args.entry else cm.entries(store, col["id"])
            data = []
            for e in entries:
                data.append({"entry_id": e["id"], "episode_id": e["episode_id"],
                             "ledger": ledger.summary(store, e["episode_id"]),
                             "chunks": len(chunks.stored(store, e["episode_id"],
                                                         chunks.plan_fingerprint(
                                                             int(config.get("longvideo", "chunk_seconds") * 1000),
                                                             int(config.get("longvideo", "overlap_seconds") * 1000),
                                                             int(config.get("longvideo",
                                                                            "boundary_search_seconds") * 1000))))})
            lines = []
            for d in data:
                c, t = d["ledger"]["critical"], d["ledger"]["technical_coverage_ms"]
                lines.append(f"  {d['entry_id']}  {d['episode_id']}  chunks {d['chunks']}  analysed "
                             f"{t['analyzed'] / 1000:.0f}s reduced {t['reduced_resolution'] / 1000:.0f}s unanalysed "
                             f"{t['unanalyzed'] / 1000:.0f}s  CRITICAL inspected {c['inspected']} retained "
                             f"{c['retained']} gaps {c['gaps']}")
            lines.append("technical coverage is not semantic understanding; see `uvle collection refresh` to update")
            _out(data, args.json, "\n".join(lines))
            return 0
        return 2
    except (CollectionError, DepthError, AcceptanceError) as exc:
        return _err(exc)
    finally:
        ws.close()


# -- session ------------------------------------------------------------------------------------------------
def _budgets(args) -> dict:
    tokens: dict = {"policy": args.token_policy}
    for item in args.token_limit or []:
        k, _, v = item.partition("=")
        tokens[k] = int(v)
    return {"calls": args.calls, "retries": args.retries, "reinspection_calls": args.reinspection_calls,
            "wall_seconds": args.wall_minutes * 60.0, "disk_bytes": int(args.disk_mb * 1024 * 1024),
            "tokens": tokens}


def _session_text(s: dict, usage: dict, events: list[dict]) -> str:
    m = s["manifest"]
    b, u = m["budgets"], usage
    lines = [f"{s['id']}  {s['state']}" + (f"  ({s['pause_reason']})" if s.get("pause_reason") else ""),
             f"collection {m['collection']['name']}  episodes {len(m['episodes'])}  operations "
             f"{', '.join(m['operations'])}  expires {m['expires_at']}  manifest r{s['manifest_revision']}",
             f"calls: approved {b['calls']}  consumed {u['calls_consumed']}  remaining {u['remaining']['calls']}",
             "invocations: " + "  ".join(f"{k}={v}" for k, v in u["invocations"].items()),
             f"retries {u['retries_consumed']}/{b['retries']}  reinspection {u['reinspection_consumed']}/"
             f"{b['reinspection_calls']}  AI time {u['ai_wall_ms'] / 1000:.0f}/{b['wall_seconds']:.0f}s  "
             f"disk {u['disk_bytes'] / 1e6:.1f}/{b['disk_bytes'] / 1e6:.0f} MB",
             "reported tokens: " + "  ".join(f"{k}={v}" for k, v in u["reported_tokens"].items())
             + f"  (policy {b['tokens'].get('policy')})",
             "remaining subscription quota: not visible to UVLE"]
    lines += [f"  {e['created_at']}  {e['kind']:20} {e['from_state'] or '-'} -> {e['to_state'] or '-'}"
              for e in events[-12:]]
    return "\n".join(lines)


def cmd_session(args, config, root) -> int:
    from .session import budget, model, scheduler
    from .session.model import SessionError
    sub = args.session_command
    dry = getattr(args, "dry_run", False)
    ws = _open(args, config, root, view=sub in ("status", "list") or dry)
    try:
        store = ws.store
        if sub == "list":
            rows = [dict(r) for r in store.query("SELECT id, collection_id, state, expires_at, created_at FROM "
                                                 "learning_sessions ORDER BY created_at")]
            _out(rows, args.json, "\n".join(f"{r['id']}  {r['state']:16} expires {r['expires_at']}" for r in rows)
                 or "no sessions")
            return 0
        if sub == "create":
            m = model.build_manifest(ws, args.collection, entries=args.entries, budgets=_budgets(args),
                                     operations=args.operations, expires_in_hours=args.expires_hours)
            sid = model.create(ws, m)
            dry_report = scheduler.dry_run(ws, sid)
            print(f"created {sid} (PLANNED; not authorised). Review it with `uvle session status {sid}`, then "
                  f"approve with `uvle session approve {sid} --yes`.")
            print(f"estimate (minimum calls, not a prediction): {dry_report['calls_minimum_estimate']}")
            return 0
        if sub == "status":
            s = model.load(store, args.session)
            u = budget.usage(store, s["id"], s["manifest"]["budgets"])
            ev = [dict(r) for r in store.query("SELECT kind, from_state, to_state, actor, created_at FROM "
                                               "session_events WHERE session_id=? ORDER BY id", (s["id"],))]
            inv = [dict(r) for r in store.query("SELECT seq, episode_id, task_id, purpose, state, outcome, resolution "
                                                "FROM session_invocations WHERE session_id=? ORDER BY seq",
                                                (s["id"],))]
            data = {"session": {k: v for k, v in s.items()}, "usage": u, "events": ev, "invocations": inv,
                    "approvals": model.approvals(store, s["id"]), "scope_problems": model.scope_problems(ws, s),
                    "expired": model.is_expired(s), "subscription_quota": "not visible to UVLE"}
            _out(data, args.json, _session_text(s, u, ev))
            return 0
        if sub == "approve":
            s = model.approve(ws, args.session, confirmed=args.yes)
            print(f"{s['id']} APPROVED: up to {s['manifest']['budgets']['calls']} call(s) over "
                  f"{len(s['manifest']['episodes'])} episode(s) until {s['manifest']['expires_at']}. Each run or "
                  f"resume still needs --yes.")
            return 0
        if sub in ("run", "resume"):
            if dry:
                rep = scheduler.dry_run(ws, args.session)
                lines = [f"dry run ({rep['state']}): no Claude Code process started"]
                lines += [f"refused: {r}" for r in rep["refusals"]]
                lines += [f"  {e['entry_id']}  {e['episode_id']}  "
                          + ("learned" if e.get("learning_complete") else f"skip {e['skip']}" if e.get("skip")
                             else f"would run {', '.join(e['operations'])} (min {e['estimate']['calls_minimum']} "
                                  f"calls)") for e in rep["episodes"]]
                lines.append(f"minimum calls (estimate): {rep['calls_minimum_estimate']}")
                _out(rep, args.json, "\n".join(lines))
                return 0
            from .commands import _runner
            if not args.yes:
                raise SessionError("running a session makes model calls: pass --yes to confirm you are supervising it")
            s = model.load(store, args.session)
            runnable = model.RESUMABLE if sub == "resume" else ("APPROVED",)
            if s["state"] not in runnable:
                raise SessionError(f"session is {s['state']}; `session {sub}` needs {' or '.join(runnable)}")
            refusals = scheduler.preflight_checks(ws, s)
            if refusals:                        # refuse before even asking Claude Code for its login status
                raise SessionError("; ".join(refusals))
            probe = _runner(ws, 1)
            auth = probe.preflight()
            resolved = probe.executable

            def make_runner(cap: int):
                r = _runner(ws, max(cap, 0))
                r.executable = resolved
                return r

            print(f"session {args.session}: sequential supervised run, auth {auth['authMethod']}/"
                  f"{auth['subscriptionType']}", flush=True)
            out = scheduler.execute(ws, args.session, confirmed=args.yes, resume=sub == "resume",
                                    make_runner=make_runner, log=lambda msg: print(msg, flush=True))
            print(json.dumps(out, ensure_ascii=False, indent=1, default=str))
            return 0 if out["state"] == "COMPLETED" else 3
        if sub == "cancel":
            model.cancel(ws, args.session, confirmed=args.yes, reason=args.reason)
            print(f"{args.session} CANCELLED")
            return 0
        if sub == "extend":
            add = {"calls": args.add_calls, "retries": args.add_retries, "reinspection_calls": args.add_reinspection,
                   "wall_seconds": args.add_wall_minutes * 60.0, "disk_bytes": int(args.add_disk_mb * 1024 * 1024)}
            s = model.extend(ws, args.session, add=add, extend_hours=args.extend_hours, confirmed=args.yes)
            print(f"{s['id']} extended to manifest r{s['manifest_revision']} ({s['state']}); consumed budgets are "
                  f"unchanged")
            return 0
        if sub == "recover":
            row = scheduler.recover(ws, args.session, args.seq, args.decision, confirmed=args.yes, note=args.note)
            print(f"invocation {row['seq']} ({row['task_id']}): {args.decision} recorded; it stays counted as consumed")
            return 0
        return 2
    except SessionError as exc:
        return _err(exc)
    except Exception as exc:  # AIPolicyError and friends
        from .ai.runner import AIPolicyError
        if isinstance(exc, AIPolicyError):
            return _err(exc)
        raise
    finally:
        ws.close()


# -- review -------------------------------------------------------------------------------------------------
def cmd_review(args, config, root) -> int:
    from .collection import manifest as cm, review
    from .collection.review import ReviewError
    sub = args.review_command
    ws = _open(args, config, root, view=sub in ("list", "show"))
    try:
        store = ws.store
        if sub == "list":
            states = ("open", "decided", "cleared", "superseded") if args.all else ("open",)
            cid = cm.get(store, args.collection)["id"] if args.collection else None
            rows = review.items(store, episode_ids=[args.episode] if args.episode else None, states=states,
                                collection_id=cid)
            _out(rows, args.json, "\n".join(
                f"  {r['id']}  {'BLOCKING' if r['blocking'] else 'info    '}  {r['class']:28} {r['state']:10} "
                f"{r['episode_id'] or '-'}  {r['subject_kind']}:{r['subject_id']}" for r in rows) or "no items")
            return 0
        if sub == "show":
            row = store.one("SELECT * FROM review_items WHERE id=?", (args.item,))
            if row is None:
                raise ReviewError(f"no review item {args.item}")
            d = dict(row)
            policy = review.CLASSES[d["class"]]
            d["detail"] = json.loads(d.pop("detail_json"))
            d["policy"] = {"blocking": policy.blocking, "scope": policy.scope, "decisions": list(policy.decisions),
                           "decision_unblocks": policy.decision_unblocks}
            d["history"] = review.history(store, args.item)
            _out(d, args.json, None)
            return 0
        if sub == "decide":
            out = review.decide(store, args.item, args.decision, note=args.note, confirmed=args.yes)
            print(f"{out['id']}: decision {args.decision} recorded (append-only)")
            return 0
        return 2
    except (ReviewError, cm.CollectionError) as exc:
        return _err(exc)
    finally:
        ws.close()


def add_parsers(commands, ws_parser) -> None:
    co = commands.add_parser("collection", help="Ordered collections of episodes, incremental planning (no AI)")
    csub = co.add_subparsers(dest="collection_command", required=True)

    def w(p):
        p.add_argument("-w", "--workspace", required=True)
        p.add_argument("--json", action="store_true")
        return p

    w(csub.add_parser("list", help="List collections"))
    c = w(csub.add_parser("create", help="Create a collection"))
    c.add_argument("name")
    c.add_argument("--description", default="")
    c.add_argument("--depth", type=int, choices=range(0, 4))
    a = w(csub.add_parser("add", help="Add episodes (others are never touched)"))
    a.add_argument("collection")
    a.add_argument("episodes", nargs="+", help="SRC- episode ids")
    a.add_argument("--order", choices=("given", "episode-number", "import"), default="given",
                   help="ordering rule for the added episodes (never inferred silently from file names)")
    a.add_argument("--position", type=int)
    a.add_argument("--label", default="")
    r = w(csub.add_parser("replace", help="Replace an entry's source (provenance kept)"))
    r.add_argument("collection")
    r.add_argument("entry")
    r.add_argument("episode")
    r.add_argument("--reason", required=True)
    rm = w(csub.add_parser("remove", help="Mark an entry removed (history kept)"))
    rm.add_argument("collection")
    rm.add_argument("entry")
    rm.add_argument("--reason", required=True)
    s = w(csub.add_parser("status", help="Entries and recent events (read-only)"))
    s.add_argument("collection")
    s.add_argument("--all", action="store_true", help="include removed entries")
    p = w(csub.add_parser("plan", help="Progress and remaining work, reusing unchanged summaries (read-only)"))
    p.add_argument("collection")
    p.add_argument("--verify", action="store_true", help="recompute every summary")
    d = w(csub.add_parser("depth", help="Set the requested depth (0-3; 2-3 are unavailable in V0.3.2)"))
    d.add_argument("collection")
    d.add_argument("level", type=int, choices=range(0, 4))
    d.add_argument("--entry")
    d.add_argument("--reason", default="")
    rf = w(csub.add_parser("refresh", help="Sync the review queue, chunk plans and coverage ledger (no AI)"))
    rf.add_argument("collection")
    ac = w(csub.add_parser("accept", help="Record your acceptance of a technically learned episode (needs --yes)"))
    ac.add_argument("collection")
    ac.add_argument("entry")
    ac.add_argument("--note", default="")
    ac.add_argument("--yes", action="store_true")
    cv = w(csub.add_parser("coverage", help="Coverage ledger summary (read-only)"))
    cv.add_argument("collection")
    cv.add_argument("--entry")

    se = commands.add_parser("session", help="Budget-bounded, user-approved learning sessions (ADR-026)")
    ssub = se.add_subparsers(dest="session_command", required=True)
    w(ssub.add_parser("list", help="List sessions (read-only)"))
    sc = w(ssub.add_parser("create", help="Draft a session manifest (PLANNED; authorises nothing)"))
    sc.add_argument("collection")
    sc.add_argument("--entries", nargs="+", help="entry ids, episode ids or positions (default: all active)")
    sc.add_argument("--calls", type=int, required=True)
    sc.add_argument("--retries", type=int, default=0)
    sc.add_argument("--reinspection-calls", type=int, default=0)
    sc.add_argument("--wall-minutes", type=float, default=60.0, help="AI wall-time budget")
    sc.add_argument("--disk-mb", type=float, default=512.0)
    sc.add_argument("--token-policy", choices=("report_only", "estimated_limit"), default="report_only")
    sc.add_argument("--token-limit", nargs="+", metavar="CATEGORY=N",
                    help="estimated limits, e.g. output_tokens=200000")
    sc.add_argument("--operations", nargs="+", default=["visual", "synthesis", "comprehension", "followup"],
                    choices=("visual", "synthesis", "comprehension", "followup"))
    sc.add_argument("--expires-hours", type=float, default=8.0)
    for name, text in (("status", "Manifest, budgets, invocations, events (read-only)"),
                       ("approve", "Authorise the manifest (needs --yes)"),
                       ("run", "Run an approved session (needs --yes; --dry-run starts nothing)"),
                       ("resume", "Resume a paused session (renewed --yes; budgets are never reset)"),
                       ("cancel", "Cancel (needs --yes)"),
                       ("extend", "Add budget or time as a new manifest revision (needs --yes)"),
                       ("recover", "Decide an invocation whose outcome is unknown (needs --yes)")):
        q = w(ssub.add_parser(name, help=text))
        q.add_argument("session")
        if name != "status":
            q.add_argument("--yes", action="store_true")
        if name in ("run", "resume"):
            q.add_argument("--dry-run", action="store_true")
        if name == "cancel":
            q.add_argument("--reason", default="")
        if name == "extend":
            q.add_argument("--add-calls", type=int, default=0)
            q.add_argument("--add-retries", type=int, default=0)
            q.add_argument("--add-reinspection", type=int, default=0)
            q.add_argument("--add-wall-minutes", type=float, default=0.0)
            q.add_argument("--add-disk-mb", type=float, default=0.0)
            q.add_argument("--extend-hours", type=float, default=0.0)
        if name == "recover":
            q.add_argument("seq", type=int)
            q.add_argument("--decision", required=True, choices=("retry_task", "skip_task"))
            q.add_argument("--note", default="")

    rv = commands.add_parser("review", help="Review queue (decisions are yours; append-only)")
    rsub = rv.add_subparsers(dest="review_command", required=True)
    rl = w(rsub.add_parser("list", help="List items (read-only)"))
    rl.add_argument("--collection")
    rl.add_argument("--episode")
    rl.add_argument("--all", action="store_true", help="include decided, cleared and superseded")
    rs = w(rsub.add_parser("show", help="One item with its policy and history (read-only)"))
    rs.add_argument("item")
    rd = w(rsub.add_parser("decide", help="Record your decision on an item (needs --yes)"))
    rd.add_argument("item")
    rd.add_argument("decision")
    rd.add_argument("--note", required=True)
    rd.add_argument("--yes", action="store_true")
