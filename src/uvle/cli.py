"""UVLE command-line interface: diagnostics, configuration, workspaces, preprocessing, evidence, AI pilot."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .config import CONFIG_FILENAME, ConfigError, json_schema, load
from .config.loader import init_file, parse_file
from .config.schema import validate
from .diagnostics.doctor import FAIL, render_json, render_text, run_doctor


def find_project_root(start: Path) -> Path:
    """Nearest ancestor containing pyproject.toml declaring the uvle project; else ``start``."""
    for candidate in (start, *start.parents):
        marker = candidate / "pyproject.toml"
        if marker.is_file() and 'name = "uvle"' in marker.read_text(encoding="utf-8", errors="replace"):
            return candidate
    return start


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="uvle", description="Universal Video Learning Engine")
    parser.add_argument("--version", action="version", version=f"uvle {__version__}")
    parser.add_argument("--project-root", type=Path, help="Project root (default: auto-detected)")
    commands = parser.add_subparsers(dest="command", required=True)

    doctor = commands.add_parser("doctor", help="Read-only environment and compatibility diagnostics")
    doctor.add_argument("--json", action="store_true", help="Machine-readable output")
    doctor.add_argument("--config", type=Path, help=f"Config file (default: <root>/{CONFIG_FILENAME})")

    config = commands.add_parser("config", help="Configuration utilities")
    sub = config.add_subparsers(dest="config_command", required=True)
    sub.add_parser("init", help=f"Create <root>/{CONFIG_FILENAME} from the example (never overwrites)")
    validate_cmd = sub.add_parser("validate", help="Validate a configuration file")
    validate_cmd.add_argument("path", type=Path, nargs="?")
    show = sub.add_parser("show", help="Print the effective configuration as JSON")
    show.add_argument("path", type=Path, nargs="?")
    sub.add_parser("schema", help="Print the generated JSON Schema")
    _add_v02_commands(commands)
    _add_v03_commands(commands)
    from .commands_v032 import add_parsers
    add_parsers(commands, _ws_parser)
    from .commands_v04 import add_parsers as add_v04
    add_v04(commands)
    return parser


def _ws_parser(commands, name: str, help_text: str) -> argparse.ArgumentParser:
    p = commands.add_parser(name, help=help_text)
    p.add_argument("-w", "--workspace", required=True, help="Workspace name")
    p.add_argument("--json", action="store_true", help="Machine-readable output")
    return p


def _add_v02_commands(commands) -> None:
    ws = commands.add_parser("workspace", help="Create or list workspaces")
    wsub = ws.add_subparsers(dest="workspace_command", required=True)
    create = wsub.add_parser("create", help="Create a workspace under paths.workspaces_dir")
    create.add_argument("name", help="lowercase letters, digits and hyphens (3-64 chars)")
    clone = wsub.add_parser("clone", help="Isolated copy of a workspace for experiments (evidence, task packages, "
                                          "database snapshot; not reports or backups)")
    clone.add_argument("source")
    clone.add_argument("name", help="Name of the copy")
    clone.add_argument("--provisional", action="store_true", help="Mark the copy for the provisional pathway (ADR-039): "
                                                                  "its results are never authoritative and never promoted")
    lst = wsub.add_parser("list", help="List workspaces")
    lst.add_argument("--json", action="store_true")
    from .commands_v04 import add_workspace
    add_workspace(wsub)

    imp = _ws_parser(commands, "import", "Register videos (+ matching subtitles); originals are never modified")
    imp.add_argument("paths", nargs="+", help="Video files and/or directories")
    imp.add_argument("-r", "--recursive", action="store_true", help="Recurse into directories")

    eps = commands.add_parser("episodes", help="Episode commands")
    esub = eps.add_subparsers(dest="episodes_command", required=True)
    el = esub.add_parser("list", help="List registered episodes and stage progress")
    el.add_argument("-w", "--workspace", required=True)
    el.add_argument("--json", action="store_true")

    pre = _ws_parser(commands, "preprocess", "Run the deterministic pipeline (no AI)")
    pre.add_argument("-e", "--episode", action="append", help="SRC id or episode number (repeatable with --batch)")
    pre.add_argument("--batch", action="store_true", help="Process all (or the given) episodes sequentially")
    pre.add_argument("--max-episodes", type=int, help="Stop after N processed episodes (default batch.max_videos_per_run)")
    pre.add_argument("-q", "--quiet", action="store_true")

    res = _ws_parser(commands, "resume", "Continue unfinished/failed/paused episodes from their checkpoints")
    res.add_argument("--max-episodes", type=int)
    res.add_argument("-q", "--quiet", action="store_true")

    _ws_parser(commands, "status", "Workspace progress, recent runs, issues and AI call ledger")

    ins = _ws_parser(commands, "inspect", "On-demand reinspection (frames, ranges, ROI crops, context)")
    ins.add_argument("-e", "--episode")
    ins.add_argument("--at", type=float, help="Timestamp in seconds")
    ins.add_argument("--range", type=float, nargs=2, metavar=("START", "END"), help="Dense frames in [START, END)")
    ins.add_argument("--fps", type=float, help="Frames per second for --range (default 2)")
    ins.add_argument("--original", metavar="FRAME_ID", help="Original-resolution path of a frame")
    ins.add_argument("--roi", type=float, nargs=4, metavar=("X0", "Y0", "X1", "Y1"),
                     help="Normalised crop box (0..1) at --at or --frame")
    ins.add_argument("--frame", metavar="FRAME_ID")
    ins.add_argument("--upscale", type=int)
    ins.add_argument("--before-after", metavar="FRAME_ID", help="Frames around a frame")
    ins.add_argument("--span", type=float)
    ins.add_argument("--count", type=int)
    ins.add_argument("--context", action="store_true", help="Transcript cues around --at or --frame")
    ins.add_argument("--cues", type=int)
    ins.add_argument("--request-file", help="JSON request object or list (max 10)")

    ev = commands.add_parser("evidence", help="Evidence listing and package export")
    evsub = ev.add_subparsers(dest="evidence_command", required=True)
    evl = evsub.add_parser("list", help="List evidence from the episode manifest")
    evl.add_argument("-w", "--workspace", required=True)
    evl.add_argument("-e", "--episode")
    evl.add_argument("--kind", choices=("frames", "cues", "segments", "changes", "scenes"), default="frames")
    evl.add_argument("--json", action="store_true")
    evx = evsub.add_parser("extract", help="Write a controlled evidence package for one segment (no AI call)")
    evx.add_argument("-w", "--workspace", required=True)
    evx.add_argument("-e", "--episode")
    evx.add_argument("--segment", type=int, required=True, help="Segment sequence number")
    evx.add_argument("--max-frames", type=int)
    evx.add_argument("--json", action="store_true")

    evc = evsub.add_parser("coverage", help="Compare adaptive selection with fixed-interval sampling")
    evc.add_argument("-w", "--workspace", required=True)
    evc.add_argument("-e", "--episode")
    evc.add_argument("--threshold", type=float, help="Per-cell match threshold (default visual.cell_change_threshold)")
    evc.add_argument("--min-interval", type=float, default=0.0, help="Only list gaps at least this long (s)")
    evc.add_argument("--json", action="store_true")

    ca = commands.add_parser("cache", help="Inspect or clean derived data (originals are never touched)")
    casub = ca.add_subparsers(dest="cache_command", required=True)
    ci = casub.add_parser("inspect")
    ci.add_argument("-w", "--workspace", required=True)
    ci.add_argument("--json", action="store_true")
    cc = casub.add_parser("clean", help="Dry run unless --yes")
    cc.add_argument("-w", "--workspace", required=True)
    cc.add_argument("what", choices=("analysis", "previews", "reinspect", "frames", "ai", "all"))
    cc.add_argument("-e", "--episode", action="append")
    cc.add_argument("--yes", action="store_true", help="Actually delete")
    cc.add_argument("--json", action="store_true")

    pi = _ws_parser(commands, "pilot", "Supervised Claude Code evidence-analysis pilot (one episode)")
    pi.add_argument("-e", "--episode")
    pi.add_argument("--segment", type=int, action="append", help="Segment seq (repeatable; default all)")
    pi.add_argument("--max-calls", type=int, default=10, help="Calls allowed in this run (capped by ai.max_calls_per_run)")
    pi.add_argument("--max-frames", type=int)
    pi.add_argument("--followup", action="store_true", help="Execute the model's validated reinspection requests once")
    pi.add_argument("--yes", action="store_true", help="Confirm you are supervising this run")

    st = commands.add_parser("selftest", help="Security self-tests that need a live Claude call")
    stsub = st.add_subparsers(dest="selftest_command", required=True)
    a4 = stsub.add_parser("ai4", help="Prompt-injection test (1 Claude call) on a synthetic episode")
    a4.add_argument("-w", "--workspace", default="selftest-ai4", help="Dedicated workspace (created if missing)")
    a4.add_argument("--yes", action="store_true")
    a4.add_argument("--json", action="store_true")
    sl = stsub.add_parser("learn", help="Prompt-injection regression through the V0.3 learning prompts (2 calls)")
    sl.add_argument("-w", "--workspace", default="selftest-learn", help="Dedicated workspace (created if missing)")
    sl.add_argument("--yes", action="store_true")
    sl.add_argument("--json", action="store_true")


def _add_v03_commands(commands) -> None:
    tr = commands.add_parser("transcript", help="Transcript revisions and human verification (UVLE never edits it)")
    trsub = tr.add_subparsers(dest="transcript_command", required=True)

    def ep(p):
        p.add_argument("-w", "--workspace", required=True)
        p.add_argument("-e", "--episode")
        p.add_argument("--json", action="store_true")
        return p
    st = ep(trsub.add_parser("status", help="Current revision, review state, on-disk check, stale work"))
    st.add_argument("--history", action="store_true", help="Include review events")
    ep(trsub.add_parser("revisions", help="All revisions with their review history"))
    ep(trsub.add_parser("refresh", help="Re-hash registered subtitle files; register changed content as a new "
                                         "revision (files are only read). To look without registering: "
                                         "`collection changes`"))
    for name, text in (("verify", "Confirm YOU reviewed a revision: sets HUMAN_VERIFIED (needs --yes)"),
                       ("review", "Mark a revision as under human review (HUMAN_REVIEW)"),
                       ("unverify", "Withdraw verification (back to HUMAN_REVIEW)")):
        p = ep(trsub.add_parser(name, help=text))
        p.add_argument("--revision", type=int, help="Revision number (default: current)")
        p.add_argument("--note", help="Short note stored in the review history")
        if name == "verify":
            p.add_argument("--yes", action="store_true", help="I reviewed this transcript against the video")
    cmp_ = ep(trsub.add_parser("compare", help="Cue-level comparison of two revisions (default: last two)"))
    cmp_.add_argument("--old", type=int)
    cmp_.add_argument("--new", type=int)
    ep(trsub.add_parser("findings", help="Re-check V0.2 pilot contradiction items against the current revision"))
    asx = ep(trsub.add_parser("assess", help="Deterministic findings for a revision: structural, heuristic and "
                                             "your cue decisions (never a verification; no AI)"))
    asx.add_argument("--revision", type=int, help="Revision number (default: current)")
    cr = ep(trsub.add_parser("cue-review", help="Record YOUR decision on cues of a revision (needs --yes; the "
                                                "transcript and its verification state are unchanged)"))
    cr.add_argument("--revision", type=int, help="Revision number (default: current)")
    cr.add_argument("--cues", required=True, help="1-based cue numbers: 3, 3-7 or 3,5,9-11")
    cr.add_argument("--decision", required=True, choices=("checked_ok", "needs_correction", "uncertain", "cleared"))
    cr.add_argument("--note", default="")
    cr.add_argument("--evidence", default="", help="What you checked against (e.g. audio, on-screen text)")
    cr.add_argument("--yes", action="store_true", help="I listened to these cues myself")

    le = commands.add_parser("learn", help="Multi-pass evidence-grounded learning (supervised Claude calls)")
    lesub = le.add_subparsers(dest="learn_command", required=True)
    for name, text in (("plan", "Stages, their state and the calls still needed (no AI)"),
                       ("status", "Same as plan: stage states, staleness, coverage, completion"),
                       ("coverage", "Evidence coverage per frame (no AI)"),
                       ("metrics", "Workload metrics from stored call records and task artifacts (read-only, no AI)"),
                       ("run", "Run the learning passes for one episode (supervised; needs --yes)"),
                       ("resume", "Continue from the last valid checkpoint (supervised; needs --yes)")):
        p = ep(lesub.add_parser(name, help=text))
        p.add_argument("--domain", help="Domain label for records (default: the episode's recorded domain, else "
                                        "domain.active, else 'general')")
        p.add_argument("--change-domain", action="store_true",
                       help="Allow a --domain that differs from the episode's recorded domain (transcript-dependent "
                            "stages become stale and are relearned)")
        if name == "coverage":
            p.add_argument("--all", action="store_true", help="List inspected frames too")
        if name == "metrics":
            p.add_argument("--run", type=int, help="Only calls of this run id")
            p.add_argument("--calls", action="store_true", help="Also list every call")
        if name in ("run", "resume"):
            p.add_argument("--yes", action="store_true", help="Confirm you are supervising this run")
            p.add_argument("--max-calls", type=int, default=12, help="Calls allowed (capped by ai.max_calls_per_run)")
            p.add_argument("--only", choices=("visual", "synthesis", "comprehension"), help="Run one stage type")
    lx = ep(lesub.add_parser("experiment", help="One supervised visual call on a recorded group, with a packaging "
                                                "variant, in an isolated workspace copy (needs --yes; one attempt; "
                                                "never changes learned state)"))
    lx.add_argument("--stage", required=True, nargs="+",
                    help="A defined visual group, e.g. visual:g04; several adjacent base groups (visual:g04 "
                         "visual:g05) are combined into one ephemeral experiment task")
    lx.add_argument("--variant", required=True, choices=("current", "grouped-reads"))
    lx.add_argument("--yes", action="store_true", help="Confirm you are supervising this call")

    kn = commands.add_parser("knowledge", help="Knowledge records (read-only views and deterministic validation)")
    knsub = kn.add_subparsers(dest="knowledge_command", required=True)
    kl = ep(knsub.add_parser("list", help="List knowledge records"))
    kl.add_argument("--kind")
    kl.add_argument("--status", choices=("supported", "flagged", "rejected", "needs_revalidation", "superseded"))
    kl.add_argument("--domain")
    ki = knsub.add_parser("inspect", help="Full record, evidence, validation and status history")
    ki.add_argument("-w", "--workspace", required=True)
    ki.add_argument("id", help="KNW-... id")
    ki.add_argument("--json", action="store_true")
    kv = ep(knsub.add_parser("validate", help="Re-run deterministic validation on stored results (no AI)"))
    kv.add_argument("--domain")
    from .commands_v04 import add_knowledge
    add_knowledge(knsub)

    co = commands.add_parser("comprehension", help="Synthetic comprehension tests of the extracted knowledge")
    cosub = co.add_subparsers(dest="comprehension_command", required=True)
    cc = ep(cosub.add_parser("cases", help="Show the generated cases and answer keys (no AI)"))
    cc.add_argument("--domain")
    cr = ep(cosub.add_parser("regrade", help="Re-grade the stored answers with the current grader into a separate "
                                             "score set (no AI)"))
    cr.add_argument("--domain")
    ct = ep(cosub.add_parser("test", help="Answer and grade the cases (1 supervised call; needs --yes)"))
    ct.add_argument("--yes", action="store_true")
    ct.add_argument("--max-calls", type=int, default=2)
    ct.add_argument("--domain")

    ad = commands.add_parser("adjudicate", help="Human adjudication score set (separate from original results; "
                                                "ADR-027)")
    adsub = ad.add_subparsers(dest="adjudicate_command", required=True)
    ar = ep(adsub.add_parser("record", help="Record the user's decisions from a reviewed decision file (needs --yes)"))
    ar.add_argument("--file", required=True, help="Decision file (JSON) written for the reviewed package")
    ar.add_argument("--yes", action="store_true", help="Confirm these are the user's own decisions")
    ep(adsub.add_parser("list", help="Show recorded human decisions (read-only)"))
    adg = ep(adsub.add_parser("digest", help="Hash of a subject as stored now, for a decision file (read-only)"))
    adg.add_argument("--kind", required=True, choices=("comprehension_case", "knowledge_record", "coverage_item"))
    adg.add_argument("--subject", required=True)

    rp = commands.add_parser("report", help="Reports")
    rpsub = rp.add_subparsers(dest="report_command", required=True)
    re_ = ep(rpsub.add_parser("episode", help="Write the private episode learning report into <ws>/reports/"))
    re_.add_argument("--domain")


def _console_utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def _dispatch_v02(args: argparse.Namespace, root: Path) -> int:
    from . import commands as c
    from .workspace import WorkspaceError
    from . import commands_v03 as c3
    from . import commands_v032 as c32
    from . import commands_v04 as c4
    handlers = {"skill": c4.cmd_skill, "workflow": c4.cmd_workflow, "collection": c32.cmd_collection, "session": c32.cmd_session, "review": c32.cmd_review,
                "transcript": c3.cmd_transcript, "learn": c3.cmd_learn, "knowledge": c3.cmd_knowledge,
                "comprehension": c3.cmd_comprehension, "report": c3.cmd_report, "adjudicate": c3.cmd_adjudicate, "workspace": c.cmd_workspace, "import": c.cmd_import, "episodes": c.cmd_episodes,
                "preprocess": c.cmd_preprocess, "resume": c.cmd_resume, "status": c.cmd_status,
                "inspect": c.cmd_inspect, "evidence": c.cmd_evidence, "cache": c.cmd_cache, "pilot": c.cmd_pilot,
                "selftest": c.cmd_selftest}
    try:
        config = load(None, root)
        return handlers[args.command](args, config, root)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2
    except (WorkspaceError, ValueError, FileNotFoundError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


def main(argv: list[str] | None = None) -> int:
    _console_utf8()
    args = build_parser().parse_args(argv)
    root = (args.project_root or find_project_root(Path.cwd())).resolve()
    if args.command not in ("doctor", "config"):
        return _dispatch_v02(args, root)

    if args.command == "doctor":
        checks = run_doctor(root, args.config)
        print(render_json(checks) if args.json else render_text(checks))
        return 1 if any(c.status == FAIL for c in checks) else 0

    if args.config_command == "init":
        try:
            path = init_file(root / CONFIG_FILENAME)
        except FileExistsError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        print(f"created {path}")
        return 0
    if args.config_command == "schema":
        print(json.dumps(json_schema(), indent=2))
        return 0
    if args.config_command == "validate":
        path = args.path or root / CONFIG_FILENAME
        if not path.is_file():
            print(f"error: {path} not found", file=sys.stderr)
            return 2
        try:
            errors = validate(parse_file(path))
        except ConfigError as exc:
            errors = exc.errors
        if errors:
            for error in errors:
                print(f"invalid: {error}", file=sys.stderr)
            return 1
        print(f"valid: {path}")
        return 0
    if args.config_command == "show":
        try:
            loaded = load(args.path, root)
        except ConfigError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        print(json.dumps({"source": str(loaded.path) if loaded.path else "defaults",
                          "values": loaded.values}, indent=2))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
