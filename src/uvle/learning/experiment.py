"""Supervised packaging experiments (V0.3.1): one visual call on existing groups, in an isolated workspace copy.

An experiment measures how a prompt or packaging variant changes the model's tool use, token use and output on
the same evidence as recorded baseline calls. The evidence is one defined group, or (adaptive-packing experiments)
several ADJACENT defined groups of the active plan combined into one ephemeral task: the combination exists only
in the experiment package and its ``experiment.json``; group membership and the plan are never changed (ADR-024).
It never changes what the episode has learned:

* it runs only in a workspace created by ``uvle workspace clone`` (marked ``isolated_copy_of``);
* its package goes to ``ai/experiments/<id>/``; ``learning_stages``, ``visual_groups``, knowledge and coverage are
  never written, so the group keeps its recorded completion;
* exactly one attempt: no validator retry, no follow-up; a usage limit stops it (nothing is retried or bypassed);
* the call is recorded in ``ai_tasks`` (kind ``experiment_visual``) and ``ai_calls`` like any other call, and its
  output is validated by the production visual validator;
* the packaged frames are checked against their recorded SHA-256 before and after the call.
"""
from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path

from ..orchestration.store import ProjectStore, now
from ..util.hashing import fingerprint, sha256_bytes
from ..util.redact import redact
from ..workspace import Workspace, WorkspaceError
from . import prompts
from .engine import LearningBlocked, LearningEngine, Stage, package_changes
from .records import VISUAL_PROMPT_VERSION, VISUAL_SCHEMA
from .validate import validate_visual

EXPERIMENT_VERSION = "learn-experiment-v2"           # v2: combined adjacent groups, post-call integrity check
MAX_COMBINED_FRAMES = 60                                  # VISUAL_SCHEMA observations/frames_viewed maxItems
_READ_RULE = ("- Open EVERY listed frame with Read (file names are in package.frames[].file) and write exactly one "
              "observation\n  per frame you opened.")
GROUPED_READS_RULE = ("- Request the Read calls for all listed frames together: put several Read tool calls in one "
                      "message (all\n  frames of the group if you can) before writing any observation, instead of "
                      "opening one frame per turn.\n  Open a frame again only if you need another look at it.")
assert _READ_RULE in prompts.VISUAL, "visual prompt changed: review the experiment variants"
VARIANTS = {
    "current": (prompts.VISUAL, VISUAL_PROMPT_VERSION),
    "grouped-reads": (prompts.VISUAL.replace(_READ_RULE, _READ_RULE + "\n" + GROUPED_READS_RULE),
                      VISUAL_PROMPT_VERSION + "+grouped-reads-x1"),
}
_SKIP_ON_CLONE = {"project.sqlite3", "project.sqlite3-wal", "project.sqlite3-shm", "project.sqlite3-journal",
                  "backups", "reports"}


def clone_workspace(source: str, dest: str, config, project_root: Path) -> Workspace:
    """Copy a workspace for experiments: evidence, task packages and a consistent database snapshot (SQLite backup
    API). Private reports and backups are not copied. The copy records what it was copied from.

    The source database is read through a read-only SQLite connection and is never opened as a project store, so
    the source is not migrated, not recovered and not written: an accepted workspace keeps its schema. Only the copy
    is migrated, when it is opened."""
    from ..util.paths import PathIsolationError, safe_join
    from ..workspace import coordinate, workspaces_root
    try:
        src_root = safe_join(workspaces_root(config, project_root), source)
    except PathIsolationError as exc:
        raise WorkspaceError(str(exc)) from exc
    if not (src_root / "workspace.json").is_file() or not (src_root / "project.sqlite3").is_file():
        raise WorkspaceError(f"no workspace named '{source}'")
    with_source = coordinate(src_root.parent, source)       # a promotion cannot rename the source while it is copied
    try:
        _copy_workspace(src_root, source, dest, config, project_root)
    finally:
        with_source.release()
    return Workspace.open(dest, config, project_root)


def _copy_workspace(src_root: Path, source: str, dest: str, config, project_root: Path) -> None:
    src_db = src_root / "project.sqlite3"
    target = Workspace.create(dest, config, project_root)           # validates the name; refuses an existing path
    target.store.close()
    root = target.root
    for sub in ("episodes", "ai", "reports"):
        shutil.rmtree(root / sub)
    (root / "project.sqlite3").unlink()
    for item in src_root.iterdir():
        if item.name in _SKIP_ON_CLONE or item.name == "workspace.json":
            continue
        if item.is_dir():
            shutil.copytree(item, root / item.name)
        else:
            shutil.copy2(item, root / item.name)
    (root / "reports").mkdir(exist_ok=True)
    reader = sqlite3.connect(src_db.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        conn = sqlite3.connect(root / "project.sqlite3")
        try:
            reader.backup(conn)
        finally:
            conn.close()
        baseline = table_fingerprints(reader)
    finally:
        reader.close()
    stamp = now()
    meta = json.loads((src_root / "workspace.json").read_text(encoding="utf-8"))
    (root / "workspace.json").write_text(json.dumps(
        meta | {"name": dest, "isolated_copy_of": source, "copied_at": stamp}, indent=2) + "\n", encoding="utf-8")
    store = ProjectStore.open(root / "project.sqlite3", recover=False)       # migrates the copy only
    try:
        with store.transaction():
            store.conn.execute("UPDATE workspace SET name=? WHERE id=1", (dest,))
            store.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('isolated_copy_of', ?)",
                               (json.dumps({"source": source, "copied_at": stamp}),))
            store.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('clone_baseline', ?)",
                               (json.dumps(baseline, sort_keys=True),))
    finally:
        store.close()


def table_fingerprints(conn) -> dict[str, str]:
    """Content hash of every table of a database (read-only use), used to prove a workspace is unchanged."""
    import hashlib
    out = {}
    for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND "
                                "name NOT LIKE 'knowledge_fts%' ORDER BY name").fetchall():
        digest = hashlib.sha256()
        for row in conn.execute(f"SELECT * FROM [{name}] ORDER BY rowid"):
            digest.update(json.dumps(list(row), default=str, ensure_ascii=False).encode("utf-8"))
            digest.update(b"\n")
        out[name] = digest.hexdigest()
    return out


def isolated_copy_of(ws: Workspace) -> str | None:
    meta = json.loads((ws.root / "workspace.json").read_text(encoding="utf-8"))
    row = ws.store.one("SELECT value FROM meta WHERE key='isolated_copy_of'")
    if not meta.get("isolated_copy_of") or row is None:
        return None
    return meta["isolated_copy_of"]


def baseline_call(ws: Workspace, stage_key: str, episode_id: str) -> dict | None:
    """The recorded call that completed this group (the comparison baseline), if any."""
    row = ws.store.one("SELECT task_id FROM visual_groups WHERE episode_id=? AND stage_key=? AND status='complete' "
                       "ORDER BY rowid DESC LIMIT 1", (episode_id, stage_key))
    if row is None or not row["task_id"]:
        return None
    call = ws.store.one("SELECT id, run_id, duration_ms, usage_json FROM ai_calls WHERE task_id=? AND "
                        "outcome='complete' ORDER BY id DESC LIMIT 1", (row["task_id"],))
    return {"task_id": row["task_id"], "call_id": call["id"] if call else None,
            "run_id": call["run_id"] if call else None}


def prepare(engine: LearningEngine, stage_keys: list[str] | str, variant: str) -> tuple[Stage, list[dict]]:
    """Everything checked before any model call: isolated copy, known variant, defined groups of the active plan
    whose frames are all present, and a recorded completion of every group to compare with (a different grouping
    configuration would propose another plan, and its groups have no baseline). Several keys must name adjacent
    base groups; they are combined into one ephemeral stage (never recorded as a group)."""
    keys = [stage_keys] if isinstance(stage_keys, str) else list(stage_keys)
    ws = engine.ws
    if isolated_copy_of(ws) is None:
        raise LearningBlocked("experiments run only in an isolated workspace copy (`uvle workspace clone`)")
    if variant not in VARIANTS:
        raise LearningBlocked(f"unknown variant {variant!r}; known: {', '.join(VARIANTS)}")
    if not keys or len(set(keys)) != len(keys):
        raise LearningBlocked("name each group once")
    with engine._view():                               # resolving the stages must never record a plan (ADR-025)
        if engine.active_plan().get("_proposed"):
            raise LearningBlocked("this configuration would propose a new learning plan (grouping configuration "
                                  "differs from the one the workspace was learned with); experiments compare "
                                  "recorded groups only")
        by_key = {s.key: s for s in engine.visual_stages()}
        rows = {r["stage_key"]: r for r in engine.group_rows()}
    stages = []
    for key in keys:
        st = by_key.get(key)
        if st is None or st.payload.get("unregistered"):
            raise LearningBlocked(f"{key} is not a defined visual group of the active plan")
        if any(f not in engine.frames for f in st.payload["frame_ids"]):
            raise LearningBlocked(f"{key}: some frames of this group are no longer in the evidence manifest")
        stages.append(st)
    if len(stages) > 1:
        groups = sorted((rows[k] for k in keys), key=lambda r: r["seq"])
        if any(g["kind"] != "base" for g in groups):
            raise LearningBlocked("only base groups of the active plan can be combined")
        seqs = [g["seq"] for g in groups]
        if seqs != list(range(seqs[0], seqs[0] + len(seqs))):
            raise LearningBlocked(f"combined groups must be adjacent in the plan (sequence numbers {seqs})")
        stages = [by_key[g["stage_key"]] for g in groups]
    baselines = []
    for st in stages:
        baseline = baseline_call(ws, st.key, engine.episode_id)
        if baseline is None or baseline["call_id"] is None:
            raise LearningBlocked(f"{st.key}: no recorded completion of this group to compare with (is the copy "
                                  f"opened with the configuration it was learned with?)")
        baselines.append(baseline | {"stage_key": st.key})
    if len(stages) == 1:
        return stages[0], baselines
    ids = sorted((f for st in stages for f in st.payload["frame_ids"]), key=lambda f: engine.frames[f]["ms"])
    if len(ids) != len(set(ids)):
        raise LearningBlocked("the groups share frames; group membership is expected to be disjoint")
    if len(ids) > MAX_COMBINED_FRAMES:
        raise LearningBlocked(f"{len(ids)} frames exceed the visual output schema limit of {MAX_COMBINED_FRAMES}")
    combined_key = "+".join(st.key for st in stages)
    combined = Stage(combined_key, "visual", "2,3", False, engine._visual_fp(ids),
                     {"frame_ids": ids, "plan_id": stages[0].payload.get("plan_id"), "group_kind": "experiment",
                      "combined_from": [st.key for st in stages]})
    return combined, baselines


def run_experiment(engine: LearningEngine, runner, run_id: int, stage_keys: list[str] | str, variant: str) -> dict:
    ws = engine.ws
    st, baselines = prepare(engine, stage_keys, variant)
    instructions, version = VARIANTS[variant]
    n = ws.store.one("SELECT COUNT(*) FROM ai_tasks WHERE kind='experiment_visual' AND episode_id=?",
                     (engine.episode_id,))[0] + 1
    combined = st.payload.get("combined_from")
    label = ("-".join(k.split(":")[1] for k in combined) + "-combined") if combined else st.key.replace(":", "-")
    exp_id = f"exp-{engine.short}-{label}-{variant}-{n:02d}"
    entries = [engine._frame_entry(f) for f in st.payload["frame_ids"]]
    package = {"episode": engine._episode_block(), "group_id": st.key,
               "note": "Frames only. The narration is deliberately withheld from this pass.",
               "frames": [{k: v for k, v in e.items() if not k.startswith("_")} for e in entries]}
    task_id, task_dir, prompt = engine._write_task(st.key, st.fingerprint, package, entries, instructions,
                                                   f"The group_id to report is {st.key}.",
                                                   base=("ai", "experiments"), task_id=exp_id)
    supplied = {e["id"]: e for e in entries}
    config = {"experiment_version": EXPERIMENT_VERSION, "variant": variant, "prompt_version": version,
              "prompt_sha256": sha256_bytes(prompt.encode("utf-8")), "schema": fingerprint(VISUAL_SCHEMA)[:12],
              "stage_key": st.key, "frame_ids": st.payload["frame_ids"], "group_input_fingerprint": st.fingerprint,
              "model": ws.config.get("ai", "model") or "account default",
              "task_frames": ws.config.get("ai", "task_frames"), "task_image": ws.config.get("ai", "task_image"),
              "verify_file_access": bool(ws.config.get("learning", "verify_file_access")),
              "attempts_allowed": 1, "isolated_copy_of": isolated_copy_of(ws),
              "plan_id": st.payload.get("plan_id"), "combined_from": combined, "frames": len(entries),
              "baseline": baselines[0] if len(baselines) == 1 else None, "baselines": baselines,
              "created_at": now()}
    (task_dir / "experiment.json").write_text(json.dumps(config, indent=1), encoding="utf-8")
    stamp = now()
    with ws.store.transaction():
        ws.store.conn.execute(
            "INSERT INTO ai_tasks(id, episode_id, kind, status, prompt_version, schema_version, input_fingerprint, "
            "package_path, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (task_id, engine.episode_id, "experiment_visual", "running", version, fingerprint(VISUAL_SCHEMA)[:12],
             st.fingerprint, ws.relative(task_dir), stamp, stamp))
    call = runner.call(task_id=task_id, run_id=run_id, prompt=prompt, schema=VISUAL_SCHEMA, cwd=task_dir,
                       stream=config["verify_file_access"])
    (task_dir / "call-1.json").write_text(json.dumps(
        {"outcome": call.outcome, "message": redact(call.message), "schema_errors": call.schema_errors,
         "session_id": call.session_id, "usage": call.usage, "permission_denials": call.permission_denials,
         "files_read": call.files_read, "tool_uses": call.tool_uses, "tool_groups": call.tool_groups},
        indent=1, default=str), encoding="utf-8")
    status = {"complete": "complete", "usage_limit": "paused", "invalid_output": "rejected"}.get(call.outcome,
                                                                                               "failed")
    changed = package_changes(engine._packaged.get(str(task_dir), []))
    if changed:
        status, call.message = "failed", "evidence integrity failure: " + "; ".join(changed)
    summary = {"experiment": task_id, "variant": variant, "outcome": call.outcome, "status": status,
               "frames": len(entries), "combined_from": combined, "integrity_changes": changed,
               "message": redact(call.message)[:300]}
    if status == "complete" and call.structured is not None:
        (task_dir / "result.json").write_text(json.dumps(call.structured, ensure_ascii=False, indent=1), "utf-8")
        validation = validate_visual(call.structured, supplied, call.files_read,
                                     ws.config.get("learning", "min_observation_chars"))
        (task_dir / "validation.json").write_text(json.dumps(validation, ensure_ascii=False, indent=1), "utf-8")
        summary |= {"accepted": len(validation["accepted"]), "rejected": len(validation["rejected"]),
                    "access_verified": validation.get("access_verified")}
    with ws.store.transaction():
        ws.store.conn.execute(
            "UPDATE ai_tasks SET status=?, attempts=1, result_path=?, validation_json=?, updated_at=? WHERE id=?",
            (status, ws.relative(task_dir / "result.json") if (task_dir / "result.json").is_file() else None,
             json.dumps({k: summary[k] for k in ("accepted", "rejected", "access_verified") if k in summary}),
             now(), task_id))
    summary["models"] = sorted((call.usage or {}).get("modelUsage", {}) or {})
    summary["turns"] = (call.usage or {}).get("num_turns")
    return summary


__all__ = ["VARIANTS", "EXPERIMENT_VERSION", "MAX_COMBINED_FRAMES", "prepare", "clone_workspace", "run_experiment", "isolated_copy_of",
           "WorkspaceError"]
