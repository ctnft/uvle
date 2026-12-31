"""Successor promotion of a pilot workspace (ADR-036).

A productive pilot runs in an isolated copy (``uvle workspace clone <production> <pilot>``). Its useful results are
kept by *promoting the whole copy*, not by copying rows between databases: the pilot already contains every record
of production as it was when copied, plus what the pilot added. No identifier is remapped, no AI call is counted
twice, and all provenance (calls, sessions, approvals, plans, evidence, validation, review) stays exactly as it was
recorded.

Promotion is allowed only when every check passes:

* the pilot is a recorded isolated copy of the target and carries the target's table fingerprints at copy time;
* the target is at the current schema (an accepted older workspace is never opened or migrated) and is unchanged
  since the copy (same fingerprint for every table): nothing in production would be lost or overwritten;
* no session in the pilot is running, and no invocation is reserved, attempted or unknown;
* every model call recorded after the copy belongs to a session with a recorded approval (authorised);
* every retained frame of every episode the pilot changed still matches its recorded SHA-256;
* no lock is held on either workspace.

The action renames the target to ``<target>-superseded-<stamp>`` (kept intact, never deleted) and the pilot to the
target's name. The archived database is not opened or written (its internal name stays the old one). Technical
completion is not turned into acceptance: no acceptance or review decision is created.
If a check fails nothing changes, and the pilot stays as it is.
"""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any

from ..learning.experiment import table_fingerprints
from ..orchestration.store import SCHEMA_VERSION, now
from ..util.filelock import FileLock, LockHeld, ai_lock_path
from ..util.hashing import sha256_file
from ..util.paths import PathIsolationError, safe_relative
from ..workspace import Workspace, WorkspaceError, workspaces_root


class PromotionError(RuntimeError):
    pass


def _ro(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def check(config, project_root: Path, pilot: str, target: str) -> dict[str, Any]:
    base = workspaces_root(config, project_root)
    p_root, t_root = base / pilot, base / target
    problems: list[str] = []
    facts: dict[str, Any] = {"pilot": pilot, "target": target}
    for root in (p_root, t_root):
        if not (root / "workspace.json").is_file():
            raise PromotionError(f"no workspace at {root.name}")
    meta = json.loads((p_root / "workspace.json").read_text(encoding="utf-8"))
    if meta.get("isolated_copy_of") != target:
        problems.append(f"{pilot} is not an isolated copy of {target} (copy of {meta.get('isolated_copy_of')!r})")
    pc = _ro(p_root / "project.sqlite3")
    tc = _ro(t_root / "project.sqlite3")
    try:
        way = pc.execute("SELECT value FROM meta WHERE key='learning_pathway'").fetchone()
        if way is not None and way["value"] != "strict":
            problems.append(f"the pilot uses the {way['value']} learning pathway: its knowledge never replaces a strict "
                            "workspace (ADR-039)")
        row = pc.execute("SELECT value FROM meta WHERE key='clone_baseline'").fetchone()
        if row is None:
            problems.append("the pilot has no recorded baseline of the target (copied before V0.4); it cannot be "
                            "promoted safely; keep it as it is")
            baseline = {}
        else:
            baseline = json.loads(row["value"])
        t_schema = int(tc.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0])
        facts["target_schema"] = t_schema
        if t_schema != SCHEMA_VERSION:
            problems.append(f"the target is at schema {t_schema}, not {SCHEMA_VERSION}: an accepted older workspace is "
                            "never a promotion target")
        if baseline:
            now_fp = table_fingerprints(tc)
            changed = sorted(t for t in set(baseline) | set(now_fp) if baseline.get(t) != now_fp.get(t))
            facts["target_tables_changed_since_copy"] = changed
            if changed:
                problems.append("the target changed since the pilot was copied (" + ", ".join(changed[:8]) + "): "
                                "promotion would lose those changes")
            base_calls = 0
            if "ai_calls" in baseline:
                base_calls = tc.execute("SELECT COALESCE(MAX(id), 0) FROM ai_calls").fetchone()[0]
        else:
            base_calls = 10 ** 12
        running = pc.execute("SELECT id FROM learning_sessions WHERE state IN ('RUNNING')").fetchall()
        if running:
            problems.append("a session is running in the pilot: " + ", ".join(r["id"] for r in running))
        open_inv = pc.execute("SELECT session_id, seq, state FROM session_invocations WHERE state IN ('reserved', "
                              "'attempted', 'unknown')").fetchall()
        if open_inv:
            problems.append(f"{len(open_inv)} invocation(s) are not resolved (reserved, attempted or unknown); "
                            "resolve them with `uvle session recover --yes` first")
        new_calls = pc.execute("SELECT id, learning_session_id FROM ai_calls WHERE id>?", (base_calls,)).fetchall()
        unauthorised = []
        for c in new_calls:
            sid = c["learning_session_id"]
            approved = sid and pc.execute("SELECT 1 FROM session_approvals WHERE session_id=? AND kind='approval'",
                                          (sid,)).fetchone()
            if not approved:
                unauthorised.append(c["id"])
        facts["model_calls_added_by_pilot"] = len(new_calls)
        if unauthorised:
            problems.append(f"{len(unauthorised)} model call(s) after the copy are not linked to an approved "
                            "session; nothing unauthorised is promoted")
        touched = sorted({r[0] for r in pc.execute(
            "SELECT DISTINCT t.episode_id FROM ai_calls c JOIN ai_tasks t ON t.id = c.task_id WHERE c.id>?",
            (base_calls,))})
        facts["episodes_learned_or_changed"] = touched
        mismatched = []
        for ep in touched:
            for f in pc.execute("SELECT id, path, sha256 FROM frames WHERE episode_id=?", (ep,)):
                try:
                    path = safe_relative(p_root, f["path"])
                except PathIsolationError:
                    mismatched.append(f["id"])
                    continue
                if not path.is_file() or sha256_file(path) != f["sha256"]:
                    mismatched.append(f["id"])
        if mismatched:
            problems.append(f"{len(mismatched)} retained frame(s) no longer match their recorded hash")
        facts["frames_verified"] = not mismatched
    finally:
        pc.close()
        tc.close()
    for name, root in ((pilot, p_root), (target, t_root)):
        try:
            FileLock(ai_lock_path(root / "project.sqlite3")).acquire().release()
        except LockHeld:
            problems.append(f"another process is using {name}")
    return {"ok": not problems, "problems": problems, "facts": facts}


def promote(config, project_root: Path, pilot: str, target: str, *, confirmed: bool) -> dict[str, Any]:
    result = check(config, project_root, pilot, target)
    if not result["ok"] or not confirmed:
        return result | {"promoted": False,
                         "message": None if result["ok"] else "nothing changed; the pilot is kept as it is"}
    base = workspaces_root(config, project_root)
    stamp = now().replace(":", "").replace("-", "").replace(".", "")[:15].lower()
    archive = f"{target}-superseded-{stamp}"[:64].rstrip("-")
    p_root, t_root, a_root = base / pilot, base / target, base / archive
    if a_root.exists():
        raise PromotionError(f"{archive} already exists")
    os.replace(t_root, a_root)
    try:
        os.replace(p_root, t_root)
    except OSError:
        os.replace(a_root, t_root)
        raise
    for root, name, extra in ((t_root, target, {"promoted_from": pilot, "promoted_at": stamp}),
                              (a_root, archive, {"superseded_by_promotion_of": pilot, "superseded_at": stamp})):
        meta = json.loads((root / "workspace.json").read_text(encoding="utf-8"))
        meta.pop("isolated_copy_of", None)
        (root / "workspace.json").write_text(json.dumps(meta | {"name": name} | extra, indent=2) + "\n",
                                             encoding="utf-8")
    ws = Workspace.open(target, config, project_root)
    try:
        with ws.store.transaction():
            ws.store.conn.execute("UPDATE workspace SET name=? WHERE id=1", (target,))
            ws.store.conn.execute("DELETE FROM meta WHERE key='isolated_copy_of'")
            ws.store.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('promotion', ?)",
                                  (json.dumps({"from": pilot, "superseded": archive, "at": now(),
                                               "facts": result["facts"]}, sort_keys=True),))
    finally:
        ws.close()
    return result | {"promoted": True, "archived_previous_as": archive,
                     "note": "technical results only: no acceptance or review decision was created"}


__all__ = ["check", "promote", "PromotionError", "WorkspaceError"]
