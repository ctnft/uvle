"""Successor promotion of a pilot workspace (ADR-036, integrity and recovery: ADR-041).

A productive pilot runs in an isolated copy (``uvle workspace clone <production> <pilot>``). Its useful results are
kept by *promoting the whole copy*, not by copying rows between databases: the pilot already contains every record
of production as it was when copied, plus what the pilot added. No identifier is remapped, no AI call is counted
twice, and all provenance stays exactly as it was recorded.

Two modes, two commands:

* **learning promotion** (``workspace promote``, the default): every episode the pilot affected must be learned (all
  stages complete, HUMAN_VERIFIED transcript, no CRITICAL gap, no blocking review item);
* **technical transfer** (``workspace technical-transfer``): keeps unfinished checkpoints. What is unfinished is listed
  and recorded. It marks nothing as learned, accepted, reviewed or eligible.

Both need: the same current schema on both sides, an unchanged target, a strict pilot, unchanged sources, intact and
consistent learning outputs, and a complete record from every model call to an approved session. Anything missing,
unreadable or inconsistent refuses. Only affected episodes are examined; the rest is identical to the target.

The replacement renames two directories while this process alone holds both workspace locks (``coordinate``), with a
durable journal outside both. The target is kept as ``<target>-superseded-<stamp>``. Nothing is ever deleted or
overwritten. A failure before the replacement is confirmed is rolled back at once; after a kill, both names stay closed
until ``uvle workspace promotion-recover``, which moves directories only when they are provably the recorded ones.

These checks find accidents and inconsistencies. They are not a defence against someone who rewrites the files, the
hashes and the database together.
"""
from __future__ import annotations

import json
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from ..collection import planner, review
from ..learning.engine import LearningEngine
from ..learning.experiment import table_fingerprints
from ..learning.provisional import is_provisional_record
from ..orchestration.store import SCHEMA_VERSION, ProjectStore, now
from ..session.budget import usage
from ..session.runner import operation_of
from ..util.filelock import FileLock, LockHeld, ai_lock_path
from ..util.hashing import canonical_json, sha256_bytes, sha256_file
from ..util.paths import PathIsolationError, safe_join, safe_relative
from ..workspace import Workspace, WorkspaceError, coordinate, unfinished_promotions, workspaces_root

LEARNING, TECHNICAL = "learning", "technical_transfer"
JOURNALS = ".promotions"
RECOVER = "run `uvle workspace promotion-recover` (it shows the plan and deletes nothing)"
# A difference in one of these makes an episode affected. Queue, ledger and index tables are derived from them.
LEARNING_TABLES = ("source_files", "frames", "regions", "reinspection_requests", "transcript_revisions", "ai_tasks",
                   "learning_plans", "visual_groups", "learning_stages", "knowledge_records", "findings",
                   "evidence_coverage", "coverage_resolutions", "comprehension_results", "comprehension_regrades",
                   "episode_learning_settings", "human_adjudications", "claim_reviews", "episode_acceptances")
# Rows of these are never changed once written, so the pilot must still hold all of the target's.
APPEND_ONLY = ("ai_calls", "transcript_review_events", "knowledge_status_history", "human_adjudications", "claim_reviews",
               "comprehension_results")
# Review classes that say something is wrong, not merely unfinished: no mode accepts them.
NEVER_ACCEPTED = {"security_violation", "unauthorized_scope_change", "unknown_invocation_outcome",
                  "evidence_integrity_failure"}


class PromotionError(RuntimeError):
    pass


def _ro(root: Path) -> sqlite3.Connection:
    conn = sqlite3.connect((root / "project.sqlite3").resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _tables(root: Path) -> dict[str, str]:
    """Content of a workspace database apart from its own name and markers, which promotion updates."""
    conn = _ro(root)
    try:
        return {k: v for k, v in table_fingerprints(conn).items() if k not in ("meta", "workspace")}
    finally:
        conn.close()


@contextmanager
def _coordination(base: Path, names: list[str], *, exclusive: bool, recovering: bool = False) -> Iterator[None]:
    held = []
    try:
        for name in sorted(set(names)):
            try:
                held.append(coordinate(base, name, exclusive=exclusive, allow_unfinished=recovering))
            except WorkspaceError as exc:
                raise PromotionError(str(exc)) from exc
        yield
    finally:
        for lock in held:
            lock.release()


# -- checks ---------------------------------------------------------------------------------------------------------
def check(config, project_root: Path, pilot: str, target: str, *, mode: str = LEARNING) -> dict[str, Any]:
    """Read-only. ``problems`` refuse the mode; ``incomplete`` lists unfinished learning either way."""
    base = _roots(config, project_root, pilot, target)
    with _coordination(base, [pilot, target], exclusive=False):
        return _check(config, project_root, base, pilot, target, mode)


def _roots(config, project_root: Path, pilot: str, target: str) -> Path:
    base = workspaces_root(config, project_root)
    if pilot == target:
        raise PromotionError("the pilot and the target are the same workspace")
    for name in (pilot, target):
        try:
            root = safe_join(base, name)
        except PathIsolationError as exc:
            raise PromotionError(str(exc)) from exc
        if not (root / "workspace.json").is_file() or not (root / "project.sqlite3").is_file():
            hint = f"; a promotion is unfinished: {RECOVER}" if unfinished_promotions(base) else ""
            raise PromotionError(f"no workspace at {name}{hint}")
    return base


def _check(config, project_root: Path, base: Path, pilot: str, target: str, mode: str) -> dict[str, Any]:
    if mode not in (LEARNING, TECHNICAL):
        raise PromotionError(f"unknown mode {mode!r}")
    p_root, t_root = base / pilot, base / target
    problems: list[str] = []
    incomplete: list[str] = []
    facts: dict[str, Any] = {"pilot": pilot, "target": target, "mode": mode, "episodes": {}}

    def result() -> dict[str, Any]:
        out = list(dict.fromkeys(problems + (incomplete if mode == LEARNING else [])))
        return {"ok": not out, "mode": mode, "problems": out, "incomplete": list(dict.fromkeys(incomplete)),
                "facts": facts}

    for name, root in ((pilot, p_root), (target, t_root)):          # also seen by a UVLE without workspace locks
        try:
            FileLock(ai_lock_path(root / "project.sqlite3")).acquire().release()
        except LockHeld:
            problems.append(f"another process is making model calls in {name}")
    try:
        pc, tc = _ro(p_root), _ro(t_root)
    except sqlite3.Error as exc:
        raise PromotionError(f"cannot read a workspace database: {exc}") from exc
    try:
        if not _identity(p_root, t_root, pc, tc, pilot, target, problems, facts):
            return result()                                         # the rest is meaningless, or would migrate
        affected = _affected(pc, tc, facts)
        _provenance(pc, tc, problems, facts)
    except (sqlite3.Error, ValueError, KeyError, TypeError) as exc:
        problems.append(f"the workspace records cannot be read: {type(exc).__name__}: {exc}")
        return result()
    finally:
        pc.close()
        tc.close()
    if not affected and mode == LEARNING:
        problems.append("the pilot adds no learning to the target")
    ws = Workspace.open(pilot, config, project_root, view=True, coordinated=False)      # rolled back on close
    try:
        for ep in affected:
            try:
                _episode(ws, ep, mode, problems, incomplete, facts)
            except Exception as exc:  # noqa: BLE001 - whatever cannot be read cannot be vouched for
                problems.append(f"{ep}: learning outputs cannot be verified ({type(exc).__name__}: {str(exc)[:160]})")
    finally:
        ws.close()
    facts["episodes_learned_or_changed"] = affected
    return result()


def _identity(p_root: Path, t_root: Path, pc, tc, pilot: str, target: str, problems: list[str], facts: dict) -> bool:
    """Schemas, copy relation, pathway and the unchanged target. False when no further check makes sense."""
    meta = {n: {r["key"]: r["value"] for r in c.execute("SELECT key, value FROM meta")} for n, c in (("p", pc), ("t", tc))}
    schemas = {"pilot": int(meta["p"].get("schema_version", 0)), "target": int(meta["t"].get("schema_version", 0))}
    facts["schemas"] = schemas
    for side, version in schemas.items():
        if version != SCHEMA_VERSION:
            problems.append(f"the {side} is at schema {version}, not {SCHEMA_VERSION}: both must be at the current schema "
                            "(an accepted older workspace is never a promotion target)")
    if problems and any(v != SCHEMA_VERSION for v in schemas.values()):
        return False
    marked = json.loads((p_root / "workspace.json").read_text(encoding="utf-8")).get("isolated_copy_of")
    recorded = json.loads(meta["p"].get("isolated_copy_of") or "{}").get("source")
    if marked != target or recorded != target:
        problems.append(f"{pilot} is not an isolated copy of {target} (file: {marked!r}, database: {recorded!r})")
    for name, m in ((pilot, meta["p"]), (target, meta["t"])):
        if m.get("learning_pathway", "strict") != "strict":
            problems.append(f"{name} uses the {m['learning_pathway']} learning pathway: its knowledge never replaces or "
                            "joins a strict workspace (ADR-039)")
    if any(is_provisional_record(r["record_json"]) for r in pc.execute("SELECT record_json FROM knowledge_records")):
        problems.append("the pilot holds provisional knowledge records: they stay provisional (ADR-039)")
    baseline = json.loads(meta["p"].get("clone_baseline") or "{}")
    if not baseline:
        problems.append("the pilot has no recorded baseline of the target (copied before V0.4); it cannot be promoted "
                        "safely; keep it as it is")
        return False
    current = table_fingerprints(tc)
    changed = sorted(t for t in set(baseline) | set(current) if baseline.get(t) != current.get(t))
    facts["target_tables_changed_since_copy"] = changed
    if changed:
        problems.append("the target changed since the pilot was copied (" + ", ".join(changed[:8]) + "): promotion would "
                        "lose those changes")
    for table in APPEND_ONLY:
        kept = {tuple(r) for r in pc.execute(f"SELECT * FROM {table}")}
        lost = sum(1 for r in tc.execute(f"SELECT * FROM {table}") if tuple(r) not in kept)
        if lost:
            problems.append(f"{lost} row(s) of the target's {table} history are missing or changed in the pilot")
    return True


def _affected(pc, tc, facts: dict) -> list[str]:
    def by_episode(conn, table: str, key: str) -> dict[str, str]:
        rows: dict[str, list] = {}
        for r in conn.execute(f"SELECT * FROM {table} ORDER BY rowid"):
            rows.setdefault(r[key], []).append(tuple(r))
        return {ep: sha256_bytes(canonical_json(v).encode("utf-8")) for ep, v in rows.items()}

    def differing(table: str, key: str = "episode_id") -> set[str]:
        a, b = by_episode(pc, table, key), by_episode(tc, table, key)
        return {ep for ep in set(a) | set(b) if ep is not None and a.get(ep) != b.get(ep)}

    found = differing("episodes", "id")
    for table in LEARNING_TABLES:
        found |= differing(table)
    others = {t: len(d) for t in _episode_tables(pc) if t not in LEARNING_TABLES and (d := differing(t))}
    facts["other_tables_with_episode_changes"] = others
    return sorted(found)


def _episode_tables(conn) -> list[str]:
    names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    return [n for n in names if any(c["name"] == "episode_id" for c in conn.execute(f"PRAGMA table_info([{n}])"))]


def _provenance(pc, tc, problems: list[str], facts: dict) -> None:
    """Every call the pilot made: approved session, confirmed run, recorded invocation, within scope and budget."""
    base_id = tc.execute("SELECT COALESCE(MAX(id), 0) FROM ai_calls").fetchone()[0]
    calls = [dict(r) for r in pc.execute("SELECT c.*, t.episode_id FROM ai_calls c LEFT JOIN ai_tasks t ON t.id=c.task_id "
                                         "WHERE c.id>? ORDER BY c.id", (base_id,))]
    facts["model_calls_added_by_pilot"] = len(calls)
    old = {r["id"] for r in tc.execute("SELECT id FROM session_invocations")}
    invocations = {r["id"]: dict(r) for r in pc.execute("SELECT * FROM session_invocations") if r["id"] not in old}
    for state in ("reserved", "attempted", "unknown"):
        n = pc.execute("SELECT COUNT(*) FROM session_invocations WHERE state=?", (state,)).fetchone()[0]
        if n:
            problems.append(f"{n} invocation(s) are {state}: what happened is not established")
    running = [r["id"] for r in pc.execute("SELECT id FROM learning_sessions WHERE state='RUNNING'")]
    if running:
        problems.append("a session is running in the pilot: " + ", ".join(running))
    n = pc.execute("SELECT COUNT(*) FROM ai_tasks WHERE status='running'").fetchone()[0]
    if n:
        problems.append(f"{n} model task(s) are still marked running")
    sessions = {c["learning_session_id"] for c in calls} | {i["session_id"] for i in invocations.values()}
    manifests = {sid: _session(pc, sid, problems) for sid in sessions if sid}
    linked: set[int] = set()
    for c in calls:
        who = f"model call {c['id']}"
        sid, inv = c["learning_session_id"], invocations.get(c["session_invocation_id"])
        if not sid or manifests.get(sid) is None:
            problems.append(f"{who} is not linked to an approved session; nothing unauthorised is promoted")
            continue
        if inv is None or inv["ai_call_id"] != c["id"] or inv["session_id"] != sid or inv["task_id"] != c["task_id"]:
            problems.append(f"{who} has no matching invocation in its session's budget record")
            continue
        linked.add(inv["id"])
        s = manifests[sid]
        if inv["state"] not in ("completed", "failed") or inv["outcome"] != c["outcome"]:
            problems.append(f"{who}: its outcome differs from the budget record ({c['outcome']} / {inv['outcome']})")
        if operation_of(c["task_id"]) not in s["operations"]:
            problems.append(f"{who}: operation {operation_of(c['task_id'])!r} was not approved")
        if c["episode_id"] not in s["episodes"] or inv["episode_id"] != c["episode_id"]:
            problems.append(f"{who}: its episode was not in the approved scope")
        if not s["from"] <= c["started_at"] <= s["until"]:
            problems.append(f"{who} started outside the approved period")
    for i in invocations.values():
        if i["state"] in ("completed", "failed") and i["id"] not in linked:
            problems.append(f"invocation {i['seq']} of {i['session_id']} has no recorded model call")
    for sid, s in manifests.items():
        if s is None:
            continue
        left = usage(_Query(pc), sid, s["budgets"])["remaining"]
        over = [k for k in ("calls", "retries", "reinspection_calls") if left[k] < 0]
        if over:
            problems.append(f"session {sid} used more than its approved {', '.join(over)}")


class _Query:
    """The one method :func:`usage` needs, on a read-only connection."""

    def __init__(self, conn):
        self.conn = conn

    def query(self, sql: str, params: tuple = ()) -> list:
        return self.conn.execute(sql, params).fetchall()


def _session(pc, sid: str, problems: list[str]) -> dict[str, Any] | None:
    """The approved scope of a session, or None when its approval record is not complete."""
    row = pc.execute("SELECT * FROM learning_sessions WHERE id=?", (sid,)).fetchone()
    if row is None:
        problems.append(f"session {sid} is not recorded")
        return None
    approvals = [dict(r) for r in pc.execute("SELECT * FROM session_approvals WHERE session_id=? ORDER BY id", (sid,))]
    revisions = [dict(r) for r in pc.execute("SELECT * FROM session_manifests WHERE session_id=? ORDER BY revision", (sid,))]
    bad = []
    for r in revisions:
        kind = "approval" if r["revision"] == 1 else "extension"
        if sha256_bytes(r["manifest_json"].encode("utf-8")) != r["manifest_sha256"]:
            bad.append(f"manifest r{r['revision']} was changed")
        if not any(a["kind"] == kind and a["manifest_revision"] == r["revision"] and
                   a["manifest_sha256"] == r["manifest_sha256"] for a in approvals):
            bad.append(f"manifest r{r['revision']} has no matching {kind}")
    if not revisions or (row["manifest_revision"], row["manifest_sha256"]) != (revisions[-1]["revision"],
                                                                                revisions[-1]["manifest_sha256"]) \
            or row["manifest_json"] != revisions[-1]["manifest_json"]:
        bad.append("its current manifest is not the last recorded one")
    runs = [a["created_at"] for a in approvals if a["kind"] in ("execution_confirmation", "resume_confirmation")]
    if not runs:
        bad.append("no confirmed run")
    if bad:
        problems.append(f"session {sid} has no complete approval record: " + "; ".join(bad))
        return None
    m = json.loads(row["manifest_json"])
    return {"operations": m["operations"], "budgets": m["budgets"], "episodes": {e["episode_id"] for e in m["episodes"]},
            "from": min(runs), "until": m["expires_at"]}


def _episode(ws: Workspace, ep: str, mode: str, problems: list[str], incomplete: list[str], facts: dict) -> None:
    store = ws.store
    problems += [f"{ep}: {p}" for p in _sources(ws, ep)]
    summary = planner.summarise_episode(ws, ep)
    review.sync(ws, ep, summary=summary)                            # inside the view: judged now, never stored
    blocking = sorted({b["class"] for b in review.blocking(store, ep)})
    problems += [f"{ep}: review item {c}" for c in blocking if c in NEVER_ACCEPTED]
    missing = [f"blocking review item {c}" for c in blocking if c not in NEVER_ACCEPTED]
    if not summary["transcript_verified"]:
        missing.append("the current transcript revision is not HUMAN_VERIFIED")
    if summary["critical_gaps"]:
        missing.append(f"{summary['critical_gaps']} CRITICAL frame(s) not inspected")
    if not summary["learning_complete"]:
        missing.append("not learned: " + ("; ".join(summary.get("incomplete_because", [])) or summary.get("note", "")))
    incomplete += [f"{ep}: {m}" for m in missing]
    facts["episodes"][ep] = {"learning_complete": summary["learning_complete"], "critical_gaps": summary["critical_gaps"],
                             "blocking": blocking, "stages": summary["stages"], "transcript": summary["transcript_state"]}
    if ws.path("episodes", ep, "manifest.json").is_file():
        problems += [f"{ep}: {p}" for p in _outputs(LearningEngine(ws, ep))]


def _sources(ws: Workspace, ep: str) -> list[str]:
    """The files on disk are the registered ones (always hashed), and every retained image is unchanged."""
    store, out = ws.store, []
    episode = store.one("SELECT sha256 FROM episodes WHERE id=?", (ep,))
    if episode is None:
        return ["the episode is not registered"]
    rows = store.query("SELECT kind, path, sha256 FROM source_files WHERE episode_id=? AND status='active' AND kind IN "
                       "('video', 'subtitle')", (ep,))
    videos = [r for r in rows if r["kind"] == "video"]
    if not videos or any(r["sha256"] != episode["sha256"] for r in videos):
        out.append("the registered source video does not match the episode")
    for r in rows:
        path = Path(r["path"])
        if not path.is_file() or sha256_file(path) != r["sha256"]:
            out.append(f"the {r['kind']} file is missing or differs from the registered revision")
    rev = store.one("SELECT r.*, f.status AS file_status, f.sha256 AS file_sha FROM transcript_revisions r JOIN "
                    "source_files f ON f.id=r.source_file_id WHERE r.episode_id=? AND r.review_state<>'REVISED' ORDER BY "
                    "r.revision DESC LIMIT 1", (ep,))
    if rev is not None:
        cues = store.one("SELECT COUNT(*) FROM transcript_revision_cues WHERE revision_id=?", (rev["id"],))[0]
        if rev["file_status"] != "active" or rev["file_sha"] != rev["sha256"] or cues != rev["cue_count"]:
            out.append(f"transcript revision {rev['revision']} does not match its subtitle source")
    bad = 0
    for table in ("frames", "regions"):
        for f in store.query(f"SELECT path, sha256 FROM {table} WHERE episode_id=?", (ep,)):
            try:
                path = safe_relative(ws.root, f["path"])
                bad += not path.is_file() or sha256_file(path) != f["sha256"]
            except PathIsolationError:
                bad += 1
    if bad:
        out.append(f"{bad} retained image(s) no longer match their recorded hash")
    return out


def _outputs(eng: LearningEngine) -> list[str]:
    """Stored outputs against their recorded hashes, and the knowledge derived again from them (no AI)."""
    store, ep, out = eng.store, eng.episode_id, []
    current = {s.key: s.status for s in eng.visual_stages()}
    rows = {r["stage_key"]: dict(r) for r in store.query("SELECT * FROM learning_stages WHERE episode_id=?", (ep,))}
    for g in store.query("SELECT * FROM visual_groups WHERE episode_id=? AND status='complete'", (ep,)):
        key, row = g["stage_key"], rows.get(g["stage_key"])
        path = eng.ws.resolve(row["result_path"]) if row and row["result_path"] else None
        if path is None or not path.is_file() or sha256_file(path) != g["output_fingerprint"]:
            out.append(f"{key}: the stored output is missing or changed")
        elif current.get(key) == "complete" and not eng.verify_recorded_output(row, json.loads(g["frame_ids_json"]))["verified"]:
            out.append(f"{key}: the stored output does not agree with its recorded inputs")
    for key, row in rows.items():
        if row["status"] != "complete":
            continue
        path = eng.ws.resolve(row["result_path"]) if row["result_path"] else None
        if path is None or not path.is_file():
            out.append(f"{key}: the stored output is missing")
            continue
        recorded = json.loads(row["detail_json"]).get("artifacts") or {}
        changed = [n for n, sha in recorded.items()
                   if not (path.parent / n).is_file() or sha256_file(path.parent / n) != sha]
        if changed:
            out.append(f"{key}: {', '.join(changed)} changed after the stage completed")
    if out:
        return out                                                  # deriving from changed outputs proves nothing
    return _knowledge(eng, rows) + _answers(eng, rows)


def _knowledge(eng: LearningEngine, rows: dict[str, dict]) -> list[str]:
    store, ep, out = eng.store, eng.episode_id, []
    rev = eng.revision.id if eng.revision else -1
    derived: set[str] = set()
    for key, row in rows.items():
        if not key.startswith("synthesis:") or row["status"] != "complete" or row["transcript_revision_id"] != rev:
            continue
        folder = eng.ws.resolve(row["result_path"]).parent
        output, index, stored = (json.loads((folder / n).read_text(encoding="utf-8"))
                                 for n in ("result.json", "index.json", "validation.json"))
        validation = eng._validate_synthesis(output, index)
        if json.loads(json.dumps(validation)) != stored:
            out.append(f"{key}: the stored knowledge validation cannot be reproduced; `uvle knowledge validate` first if "
                       "the rules changed")
            continue
        domain = store.one("SELECT domain FROM knowledge_records WHERE episode_id=? AND stage_key=? AND "
                           "transcript_revision_id=? ORDER BY created_at LIMIT 1", (ep, key, rev))
        # Two records of one output can share an id (same statement and evidence); the last one is the one stored.
        wanted = {r["id"]: r for r in eng.knowledge_rows(key, output, validation, row["task_id"],
                                                         domain[0] if domain else eng.domain)}
        derived |= set(wanted)
        for want in wanted.values():
            have = store.one("SELECT * FROM knowledge_records WHERE id=?", (want["id"],))
            fields = ("kind", "claim_class", "statement", "record_json", "validation_status", "validation_json")
            cited = [r[0] for r in store.query("SELECT evidence_id FROM knowledge_evidence WHERE knowledge_id=? ORDER BY "
                                               "evidence_id", (want["id"],))]
            if have is None or any(have[f] != want[f] for f in fields) or cited != want["evidence"]:
                out.append(f"knowledge record {want['id']} differs from the validated output of {key}")
    extra = [k["id"] for k in eng.active_knowledge() if k["id"] not in derived]
    if extra:
        out.append(f"{len(extra)} knowledge record(s) come from no completed synthesis output")
    return out


def _answers(eng: LearningEngine, rows: dict[str, dict]) -> list[str]:
    row = rows.get("comprehension")
    if row is None or row["status"] != "complete":
        return []
    output = json.loads(eng.ws.resolve(row["result_path"]).read_text(encoding="utf-8"))
    answers = {a["case_id"]: a for a in output["answers"]}
    last = eng.store.one("SELECT knowledge_fingerprint FROM comprehension_results WHERE episode_id=? ORDER BY id DESC "
                         "LIMIT 1", (eng.episode_id,))
    stored = eng.store.query("SELECT case_id, answer_json FROM comprehension_results WHERE episode_id=? AND "
                             "knowledge_fingerprint=?", (eng.episode_id, last[0])) if last else []
    if not stored or any(json.loads(r["answer_json"] or "null") != answers.get(r["case_id"]) for r in stored):
        return ["comprehension: the graded answers differ from the stored output"]
    return []


# -- replacement ----------------------------------------------------------------------------------------------------
def _write_json(path: Path, data: dict) -> None:
    """Durable and atomic: a reader sees the old file or the new one, also after a power loss."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp-{os.getpid()}")
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _move(src: Path, dst: Path) -> None:
    """Rename a workspace directory; never onto an existing name. Short retries: on Windows a virus scanner or the
    search index can hold a file for a moment."""
    for attempt in range(5):
        if dst.exists():
            raise PromotionError(f"{dst.name} already exists; nothing is overwritten")
        try:
            os.rename(src, dst)
            return
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(0.2)


class _Journal:
    def __init__(self, path: Path, data: dict):
        self.path, self.data = path, data

    def phase(self, name: str, **fields: Any) -> None:
        self.data |= fields | {"phase": name}
        self.data["history"] = self.data.get("history", []) + [{"phase": name, "at": now()}]
        _write_json(self.path, self.data)

    def close(self, name: str, **fields: Any) -> None:
        self.phase(name, **fields)
        os.replace(self.path, self.path.with_name(self.path.name.replace("active-", "closed-", 1)))

    def root(self, base: Path, which: str) -> Path:
        return safe_join(base, self.data[which])


def _archive_name(target: str, stamp: str) -> str:
    suffix = f"-superseded-{stamp}"
    return target[:64 - len(suffix)].rstrip("-") + suffix


def promote(config, project_root: Path, pilot: str, target: str, *, confirmed: bool, mode: str = LEARNING) -> dict[str, Any]:
    if not confirmed:
        return check(config, project_root, pilot, target, mode=mode) | {"promoted": False, "message": None}
    base = _roots(config, project_root, pilot, target)
    with _coordination(base, [pilot, target], exclusive=True):
        result = _check(config, project_root, base, pilot, target, mode)
        if not result["ok"]:
            return result | {"promoted": False, "message": "nothing changed; the pilot is kept as it is"}
        return _replace(base, pilot, target, result)


def _replace(base: Path, pilot: str, target: str, result: dict) -> dict[str, Any]:
    stamp = now().replace(":", "").replace("-", "").replace(".", "")[:15].lower()
    archive = _archive_name(target, stamp)
    if safe_join(base, archive).exists():
        raise PromotionError(f"{archive} already exists")
    tx = f"PRM-{stamp}-{secrets.token_hex(4)}"
    j = _Journal(base / JOURNALS / f"active-{tx}.json", {
        "transaction": tx, "pilot": pilot, "target": target, "archive": archive, "mode": result["mode"], "stamp": stamp,
        "expected": {"pilot": _tables(base / pilot), "target": _tables(base / target)},
        "incomplete": result["incomplete"], "facts": result["facts"]})
    try:
        j.phase("prepared")
        _move(j.root(base, "target"), j.root(base, "archive"))
        j.phase("target_archived")
        _move(j.root(base, "pilot"), j.root(base, "target"))
        j.phase("pilot_installed")
        changed = [n for n, which, side in ((target, "target", "pilot"), (archive, "archive", "target"))
                   if _tables(j.root(base, which)) != j.data["expected"][side]]
        if changed:
            _roll_back(base, j)
            return result | {"ok": False, "promoted": False, "message": "rolled back; both workspaces are kept",
                             "problems": ["a workspace changed while it was being replaced, although UVLE held its lock"]}
    except BaseException as exc:
        if j.path.is_file():
            try:
                _roll_back(base, j)
            except Exception as again:  # noqa: BLE001 - the journal stays open and closes both names
                raise PromotionError(f"promotion {tx} stopped ({type(exc).__name__}) and could not be rolled back "
                                     f"({again}): {RECOVER}") from exc
        raise
    _finish(base, j)
    return result | {"promoted": True, "archived_previous_as": archive, "transaction": tx,
                     "note": "technical results only: no acceptance or review decision was created"}


def _layout(base: Path, j: _Journal) -> tuple[bool, bool, bool]:
    return tuple(j.root(base, w).exists() for w in ("pilot", "target", "archive"))      # type: ignore[return-value]


def _roll_back(base: Path, j: _Journal) -> None:
    """Undo the moves this process made. Where the directories are decides, not how far the journal got."""
    if _layout(base, j) == (False, True, True):
        _move(j.root(base, "target"), j.root(base, "pilot"))
    if _layout(base, j) == (True, False, True):
        _move(j.root(base, "archive"), j.root(base, "target"))
    if _layout(base, j) != (True, True, False):
        raise PromotionError("the directories are not where the journal expects them")
    j.close("rolled_back")


def _mark_target_file(root: Path, d: dict) -> None:
    meta = json.loads((root / "workspace.json").read_text(encoding="utf-8"))
    meta.pop("isolated_copy_of", None)
    _write_json(root / "workspace.json", meta | {"name": d["target"], "promoted_from": d["pilot"],
                                                 "promoted_at": d["stamp"], "promotion_mode": d["mode"]})


def _mark_target_database(root: Path, d: dict) -> None:
    store = ProjectStore.open(root / "project.sqlite3", recover=False)
    try:
        with store.transaction():
            store.conn.execute("UPDATE workspace SET name=? WHERE id=1", (d["target"],))
            store.conn.execute("DELETE FROM meta WHERE key='isolated_copy_of'")
            store.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('promotion', ?)", (json.dumps(
                {"transaction": d["transaction"], "mode": d["mode"], "from": d["pilot"], "superseded": d["archive"],
                 "at": now(), "incomplete": d["incomplete"], "facts": d["facts"]}, sort_keys=True),))
    finally:
        store.close()


def _mark_archive_file(root: Path, d: dict) -> None:
    meta = json.loads((root / "workspace.json").read_text(encoding="utf-8"))
    _write_json(root / "workspace.json", meta | {"name": d["archive"], "superseded_by_promotion_of": d["pilot"],
                                                 "superseded_at": d["stamp"]})


def _finish(base: Path, j: _Journal) -> None:
    """Both directories are in place and verified: update names and markers. Every step can be repeated."""
    try:
        _mark_target_file(j.root(base, "target"), j.data)
        j.phase("target_file_marked")
        _mark_target_database(j.root(base, "target"), j.data)
        j.phase("target_database_marked")
        _mark_archive_file(j.root(base, "archive"), j.data)
        j.close("completed")
    except Exception as exc:  # noqa: BLE001 - reported with the way on; an interrupt passes through unchanged
        raise PromotionError(f"both workspaces are in place, but promotion {j.data['transaction']} is not finished "
                             f"({type(exc).__name__}: {exc}): {RECOVER}") from exc


# -- recovery -------------------------------------------------------------------------------------------------------
def _diagnose(base: Path, j: _Journal) -> dict[str, Any]:
    """The only action that is provably right, or ``owner_decision`` with the copies that exist."""
    expected, copies, holds = j.data["expected"], [], {}
    for which in ("pilot", "target", "archive"):
        root = j.root(base, which)
        content = None
        if root.exists():
            try:
                tables = _tables(root)
                content = next((side for side in ("pilot", "target") if tables == expected[side]), "changed")
            except (sqlite3.Error, OSError):
                content = "unreadable"
        holds[which] = content
        copies.append({"name": root.name, "exists": root.exists(), "content": content})
    if holds["archive"] is None and None not in (holds["pilot"], holds["target"]):
        action = "close"                                            # nothing was moved: both keep their names
    elif holds == {"pilot": "pilot", "target": None, "archive": "target"}:
        action = "restore"
    elif holds == {"pilot": None, "target": "pilot", "archive": "target"}:
        action = "finish"
    else:
        action = "owner_decision"
    return {"action": action, "copies": copies}


def recover(config, project_root: Path, *, confirmed: bool = False, transaction: str | None = None,
            keep_current: bool = False, note: str = "") -> dict[str, Any]:
    """Finish or undo an interrupted promotion. Without ``confirmed`` it only shows the plan. ``keep_current`` is the
    owner's own decision when the copies are not the recorded ones: it reopens the names and moves nothing."""
    base = workspaces_root(config, project_root)
    open_ = [u for u in unfinished_promotions(base) if transaction in (None, u["transaction"])]
    if not open_:
        return {"state": "nothing_to_recover", "recovered": False}
    if len(open_) > 1:
        raise PromotionError("several promotions are unfinished; name one: " + ", ".join(u["transaction"] for u in open_))
    if open_[0]["names"] is None:
        raise PromotionError(f"the journal {open_[0]['path'].name} cannot be read; nothing was changed. Keep every "
                             f"workspace directory and check them by hand")
    path = open_[0]["path"]
    with _coordination(base, open_[0]["names"], exclusive=True, recovering=True):
        if not path.is_file():                                      # another process finished it meanwhile
            return {"state": "nothing_to_recover", "recovered": False}
        j = _Journal(path, json.loads(path.read_text(encoding="utf-8")))
        out = {"transaction": j.data["transaction"], "phase": j.data.get("phase"), "recovered": False} | _diagnose(base, j)
        if keep_current:
            if out["action"] != "owner_decision":
                raise PromotionError(f"no decision is needed: recovery can {out['action']} safely")
            if not confirmed or not note.strip():
                raise PromotionError("keeping the directories as they are is your decision: pass --yes and --note")
            j.close("resolved_by_owner", note=note.strip(), copies=out["copies"])
            return out | {"state": "resolved_by_owner", "recovered": True}
        if out["action"] == "owner_decision":
            return out | {"state": "owner_decision_required"}
        if not confirmed:
            return out | {"state": "planned"}
        if out["action"] == "finish":
            _finish(base, j)
            return out | {"state": "completed", "recovered": True}
        _roll_back(base, j)
        return out | {"state": "rolled_back", "recovered": True}


__all__ = ["LEARNING", "TECHNICAL", "check", "promote", "recover", "PromotionError", "WorkspaceError"]
