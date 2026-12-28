"""Handlers for the V0.3 commands: transcript lifecycle, learning, knowledge, comprehension, reports."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from .commands import _episode, _open, _out, _runner
from .orchestration.pipeline import tools_from
from .sources.manager import SourceManager
from .transcript import revisions as rv


# -- transcript ------------------------------------------------------------------------------------------
def cmd_transcript(args, config, root) -> int:
    ws = _open(args, config, root)
    try:
        episode = _episode(ws, args.episode)
        store = ws.store
        sub = args.transcript_command
        if sub in ("status", "revisions"):
            revs = rv.revisions(store, episode)
            current = rv.current_revision(store, episode)
            rows = []
            for r in revs:
                entry = {"revision": r.revision, "sha256": r.sha256, "short_id": r.short_id, "kind": r.kind,
                         "review_state": r.review_state, "cues": r.cue_count, "file_status": r.file_status,
                         "current": current is not None and r.id == current.id,
                         "on_disk": rv.disk_status(store, r) if r.file_status == "active" else "-"}
                if sub == "revisions" or args.history:
                    entry["history"] = rv.history(store, r.id)
                rows.append(entry)
            stale = store.one("SELECT COUNT(*) FROM learning_stages WHERE episode_id=? AND status='stale'",
                              (episode,))[0]
            needs = store.one("SELECT COUNT(*) FROM knowledge_records WHERE episode_id=? AND "
                              "validation_status='needs_revalidation'", (episode,))[0]
            data = {"episode": episode, "current_revision": current.revision if current else None,
                    "current_state": current.review_state if current else None, "revisions": rows,
                    "stale_learning_stages": stale, "knowledge_needing_revalidation": needs}
            lines = [f"{episode}: current transcript revision {data['current_revision']} "
                     f"({data['current_state']})"]
            for e in rows:
                lines.append(f"  rev {e['revision']:>2}  {e['review_state']:15} {e['short_id']}  cues={e['cues']:4}  "
                             f"{e['kind']:17} file={e['file_status']:10} disk={e['on_disk']}"
                             + ("  <- current" if e["current"] else ""))
                for h in e.get("history", []):
                    lines.append(f"           {h['created_at']}  {h['from_state'] or '-'} -> {h['to_state']}  "
                                 f"[{h['actor']}] {h['note']}")
            if any(e["on_disk"] == "changed_on_disk" for e in rows):
                lines.append("the subtitle file changed on disk: run `uvle transcript refresh` to register a new revision")
            if current and current.review_state != "HUMAN_VERIFIED":
                lines.append("not human-verified: review the subtitle yourself, then run "
                             f"`uvle transcript verify -w {args.workspace} -e {episode} --revision {current.revision} --yes`")
            lines.append(f"stale learning stages: {stale}   knowledge records needing revalidation: {needs}")
            _out(data, args.json, "\n".join(lines))
            return 0
        if sub == "refresh":
            result = SourceManager(ws, tools_from(ws)).refresh_subtitles(episode)
            text = (f"checked {len(result['checked'])} subtitle file(s); new revisions: {result['new_revisions']}"
                    + (f"; missing: {', '.join(result['missing'])}" if result["missing"] else ""))
            _out(result, args.json, text + "\nrun `uvle preprocess` to rebuild transcript alignment "
                 "(visual evidence is reused when still valid)" if result["new_revisions"] else text)
            return 0
        if sub in ("verify", "review", "unverify"):
            target = {"verify": "HUMAN_VERIFIED", "review": "HUMAN_REVIEW", "unverify": "HUMAN_REVIEW"}[sub]
            if sub == "verify" and not args.yes:
                print("refused: human verification needs your explicit confirmation. Review the transcript against "
                      "the video yourself, then pass --yes.", file=sys.stderr)
                return 2
            number = args.revision or (rv.current_revision(store, episode).revision
                                       if rv.current_revision(store, episode) else None)
            if number is None:
                print("error: episode has no transcript revision", file=sys.stderr)
                return 2
            rev = rv.set_state(store, episode, number, target, confirmed=bool(getattr(args, "yes", False)),
                               note=args.note or "")
            _out({"revision": rev.revision, "review_state": rev.review_state}, args.json,
                 f"revision {rev.revision}: {rev.review_state}")
            return 0
        if sub == "compare":
            revs = rv.revisions(store, episode)
            if len(revs) < 2 and not (args.old and args.new):
                print("error: only one revision exists", file=sys.stderr)
                return 2
            old = rv.get_revision(store, episode, args.old) if args.old else revs[-2]
            new = rv.get_revision(store, episode, args.new) if args.new else revs[-1]
            report = rv.compare(store, old, new)
            lines = [f"revision {report['old_revision']} ({report['old_sha256'][:6]}) -> {report['new_revision']} "
                     f"({report['new_sha256'][:6]}): {report['cues_changed']} cue(s) differ "
                     f"(text {report['text_changed']}, timing {report['timing_changed']})"]
            for c in report["changes"]:
                lines.append(f"  #{c['seq']:>3}  - {c['old_text']}\n        + {c['new_text']}")
            _out(report, args.json, "\n".join(lines))
            return 0
        if sub == "findings":
            from .learning.legacy import reassess_pilot_findings
            report = reassess_pilot_findings(ws, episode)
            _out(report, args.json, _legacy_text(report))
            return 0
    except rv.RevisionError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    finally:
        ws.close()
    return 2


def _legacy_text(report: dict) -> str:
    lines = [f"V0.2 contradiction items re-checked against revision {report['against_revision']} "
             f"({report['against_state']}): {report['total']}"]
    for k, v in report["counts"].items():
        lines.append(f"  {k}: {v}")
    for item in report["items"]:
        lines.append(f"  [{item['n']:>2}] {item['outcome']:28} {item['task']}  cues={','.join(c[-4:] for c in item['cues'])}"
                     f"  {item['signal']}")
    lines.append(report["note"])
    return "\n".join(lines)


# -- learning -------------------------------------------------------------------------------------------
def _engine(ws, args):
    from .learning.engine import LearningEngine
    return LearningEngine(ws, _episode(ws, args.episode), domain=getattr(args, "domain", None),
                          log=(lambda m: print(m, flush=True)))


def _stage_lines(state: dict) -> list[str]:
    t = state["transcript"]
    lines = [f"{state['episode']}  domain={state['domain']}  transcript rev {t['revision']} ({t['review_state']})"]
    if state.get("plan"):
        pl = state["plan"]
        lines.append(f"  learning plan {pl['id']} (revision {pl['revision']}, {pl['origin']}, {pl['created_at']}); "
                     f"visual group membership is fixed")
    for s in state["stages"]:
        lines.append(f"  {s['key']:18} passes {s['passes']:12} {s['status']:9}"
                     + (f"  {s['note'][:110]}" if s["note"] else ""))
    c = state["coverage"]
    lines.append(f"coverage: CRITICAL {c['critical_total']} (not inspected {c['critical_gaps']}), access verified "
                 f"{c['access_verified']}, frames cited by knowledge {c['frames_supporting_knowledge']}")
    lines.append("knowledge: " + (json.dumps(state["knowledge"]) if state["knowledge"] else "none"))
    e = state["estimate"]
    lines.append(f"calls still needed: {e['calls_minimum']} (with follow-ups up to {e['calls_with_followups']}; "
                 f"worst case with retries {e['calls_worst_case']}; cap per run {e['cap_per_run']})")
    lines.append(f"learning complete: {state['learning_complete']}")
    lines += [f"  - {r}" for r in state["incomplete_because"][:12]]
    return lines


def cmd_learn(args, config, root) -> int:
    from .ai.pilot import require_supervision
    from .ai.runner import AIPolicyError
    from .learning.engine import LearningBlocked
    from .util.hashing import fingerprint
    from . import __version__
    ws = _open(args, config, root)
    try:
        engine = _engine(ws, args)
        sub = args.learn_command
        if sub in ("status", "plan"):
            state = engine.status()
            _out(state, args.json, "\n".join(_stage_lines(state)))
            return 0
        if sub == "coverage":
            report = engine.coverage_report()
            rows = [{k: v for k, v in e.items()} for e in report["entries"].values()]
            data = {k: v for k, v in report.items() if k != "entries"} | {"frames": rows if args.all else
                                                                          [r for r in rows if r["status"] != "inspected"]}
            lines = [f"CRITICAL {report['critical_total']}  gaps {len(report['critical_gaps'])}  access verified "
                     f"{report['access_verified']}  complete {report['complete']}"]
            for imp, t in report["totals"].items():
                lines.append(f"  {imp:11} " + "  ".join(f"{k}={v}" for k, v in sorted(t.items())))
            for r in data["frames"][:60]:
                lines.append(f"  {r['evidence_id']}  {r['importance']:10} {r['status']:22} {r['importance_reason'][:50]}")
            _out(data, args.json, "\n".join(lines))
            return 0
        # run / resume: supervised model calls
        require_supervision(args.yes, sys.stdin.isatty(), 1, ws.config.get("ai", "unattended_batch"))
        runner = _runner(ws, args.max_calls)
        auth = runner.preflight()
        run_id = ws.store.start_run(f"learn {sub}", fingerprint(ws.config.values), __version__)
        print(f"supervised learning run: {engine.episode_id}, budget {runner.max_calls} call(s), auth "
              f"{auth['authMethod']}/{auth['subscriptionType']}", flush=True)
        summary = {"status": "failed"}
        try:
            summary = engine.run(runner, run_id, only=args.only)
        finally:
            ws.store.finish_run(run_id, summary.get("status", "failed"), summary)
        print(json.dumps({k: v for k, v in summary.items()}, ensure_ascii=False, indent=1, default=str))
        return 0 if summary["status"] in ("complete",) else 3
    except AIPolicyError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 4
    except LearningBlocked as exc:
        print(f"blocked: {exc}", file=sys.stderr)
        return 2
    finally:
        ws.close()


def cmd_knowledge(args, config, root) -> int:
    ws = _open(args, config, root)
    try:
        store = ws.store
        if args.knowledge_command == "inspect":
            row = store.one("SELECT * FROM knowledge_records WHERE id=?", (args.id,))
            if row is None:
                print(f"error: no knowledge record {args.id}", file=sys.stderr)
                return 2
            record = json.loads(row["record_json"])
            data = {"id": row["id"], "validation_status": row["validation_status"],
                    "validation": json.loads(row["validation_json"]), "record": record,
                    "evidence": [e["evidence_id"] for e in store.query(
                        "SELECT evidence_id FROM knowledge_evidence WHERE knowledge_id=?", (row["id"],))],
                    "history": [dict(h) for h in store.query("SELECT from_status, to_status, reason, created_at FROM "
                                                             "knowledge_status_history WHERE knowledge_id=? ORDER BY id",
                                                             (row["id"],))]}
            _out(data, True)
            return 0
        engine = _engine(ws, args)
        if args.knowledge_command == "validate":
            counts = engine.revalidate()
            _out(counts, args.json, "revalidated (deterministic, no AI): " + (json.dumps(counts) or "nothing"))
            return 0
        sql = "SELECT * FROM knowledge_records WHERE episode_id=?"
        params: list = [engine.episode_id]
        if args.kind:
            sql += " AND kind=?"
            params.append(args.kind)
        if args.status:
            sql += " AND validation_status=?"
            params.append(args.status)
        rows = store.query(sql + " ORDER BY kind, id", tuple(params))
        data = [{"id": r["id"], "kind": r["kind"], "claim_class": r["claim_class"], "status": r["validation_status"],
                 "statement": r["statement"], "stage": r["stage_key"]} for r in rows]
        _out(data, args.json, "\n".join(f"{d['id']}  {d['status']:18} {d['kind']:22} {d['claim_class']:28} "
                                       f"{d['statement'][:90]}" for d in data) or "(no knowledge records)")
        return 0
    finally:
        ws.close()


def cmd_comprehension(args, config, root) -> int:
    ws = _open(args, config, root)
    try:
        engine = _engine(ws, args)
        if args.comprehension_command == "cases":
            cases = engine.cases()
            _out(cases, args.json, "\n".join(f"{c['case_id']}  {c['source']:8} expect={c['expected_verdict']:22} "
                                            f"{c['question'][:100]}" for c in cases) or "(no cases: no supported "
                                                                                       "knowledge yet)")
            return 0
        args.only, args.learn_command = "comprehension", "run"
    finally:
        ws.close()
    return cmd_learn(args, config, root)


def cmd_report(args, config, root) -> int:
    from .learning.report import build
    ws = _open(args, config, root)
    try:
        engine = _engine(ws, args)
        text = build(engine)
        number = engine.episode["episode_number"]
        name = f"EPISODE_{number if number is not None else engine.short}_LEARNING_REPORT.md"
        target = ws.path("reports", name)
        target.write_text(text, encoding="utf-8")
        print(f"wrote {target}")
        return 0
    finally:
        ws.close()


__all__ = ["cmd_transcript", "cmd_learn", "cmd_knowledge", "cmd_comprehension", "cmd_report"]
