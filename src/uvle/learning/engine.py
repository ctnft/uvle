"""Multi-pass learning engine (V0.3): checkpointed, resumable, supervised, transcript-revision aware.

Stages (each persisted in ``learning_stages`` with an input fingerprint):

  visual:gNN       passes 2-3  chronological frame groups, frames only (no transcript)
  visual:xHASH     passes 2-3  follow-up for CRITICAL frames still uninspected, smaller groups, plus
                               frames produced by validated reinspection requests
  synthesis:sNN    passes 1,4-8 one manifest segment: verified transcript + accepted observations
  comprehension    pass 9      answers synthetic cases from the knowledge records only

Visual group membership is fixed when the learning plan is created and persisted in ``visual_groups``
(ADR-024): evidence added later (reinspection, re-selection) enters follow-up groups and never changes a
defined group. A completed stage is reused only if its fingerprint still matches; a mismatch (e.g. a new transcript
revision) makes it ``stale`` and it reruns. Visual stages do not depend on the transcript, so a
transcript revision never reruns them. Every call goes through :class:`ClaudeCodeRunner` (budget,
preflight, ledger). A usage limit pauses; ``uvle learn resume`` continues from the last checkpoint.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable

from .. import __version__
from ..ai.pilot import escape_for_prompt
from ..ai.runner import BudgetExceeded, CallResult, ClaudeCodeRunner
from ..orchestration.pipeline import Pipeline
from ..orchestration.store import now
from ..transcript import revisions as rv
from ..util.hashing import fingerprint, sha256_file
from ..util.redact import redact
from ..visual.reinspect import Reinspector, RequestError
from ..workspace import Workspace
from . import comprehension, coverage, prompts, provisional
from .records import (ANSWERS_PROMPT_VERSION, ANSWERS_SCHEMA, KNOWLEDGE_SCHEMA_VERSION, SYNTHESIS_PROMPT_VERSION,
                      SYNTHESIS_SCHEMA, VISUAL_PROMPT_VERSION, VISUAL_SCHEMA)
from .validate import evidence_index, validate_synthesis, validate_visual

FOLLOWUP_GROUP = 6
GROUPING_VERSION = 1               # base-group chunking algorithm; changing it is a learning-plan revision
_LEGACY_BASE_KEY = re.compile(r"^visual:g(\d+)$")
ACTIVE_KNOWLEDGE = ("supported", "flagged")


class LearningBlocked(RuntimeError):
    """A precondition is not met (e.g. the transcript is not human-verified). Nothing was called."""


@dataclass
class Stage:
    key: str
    kind: str                      # visual | synthesis | comprehension
    passes: str
    depends_on_transcript: bool
    fingerprint: str
    payload: dict = field(default_factory=dict)
    status: str = "pending"        # derived: complete | stale | pending | blocked | failed | paused | rejected
    note: str = ""


def place_frame(src: Path, target: Path, expected_sha: str | None, mode: str) -> str:
    """Put one evidence frame into a task package; returns ``linked``, ``copied`` or ``kept``.

    The source must still match the SHA-256 recorded for it, otherwise the package is refused (the evidence changed
    after preprocessing; nothing is invented or silently substituted). ``hardlink`` shares the immutable evidence
    file: the model's tools are read-only (ADR-022) and evidence writers replace files instead of rewriting them,
    so neither side can change the other's bytes. Links fall back to a copy where they are unavailable (another
    volume, a filesystem without links, a permission error). The target appears atomically (temp file + replace)."""
    if expected_sha is None or sha256_file(src) != expected_sha:
        raise LearningBlocked(f"evidence file {src.name} no longer matches its recorded SHA-256: run `uvle preprocess`")
    if target.is_file() and sha256_file(target) == expected_sha:
        return "kept"
    tmp = target.with_name(f".{target.name}.tmp-{os.getpid()}")
    tmp.unlink(missing_ok=True)
    how = "copied"
    try:
        if mode == "hardlink":
            try:
                os.link(src, tmp)
                how = "linked"
            except (OSError, NotImplementedError):
                tmp.unlink(missing_ok=True)
        if how == "copied":
            shutil.copyfile(src, tmp)
        if sha256_file(tmp) != expected_sha:
            raise LearningBlocked(f"evidence file {src.name} changed while it was placed in the task package")
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)
    return how


def package_changes(placed: list[tuple[Path, Path, str]]) -> list[str]:
    """Frames whose packaged copy or evidence file no longer has the SHA-256 it was packaged with (checked after a
    task ran). This detects a modification after it happened; it cannot prevent one."""
    changed = []
    for src, target, sha in placed:
        for role, path in (("package", target), ("evidence", src)):
            if not path.is_file() or sha256_file(path) != sha:
                changed.append(f"{role} file {path.name} changed")
    return changed


def _file_signature(path: Path) -> tuple | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_size, st.st_mtime_ns, st.st_ino, st.st_dev)


def _artifact_hashes(task_dir: Path, *names: str) -> dict[str, str]:
    """Recorded with a completed stage, so a later change of its stored output is detected (ADR-041)."""
    return {n: sha256_file(task_dir / n) for n in names}


def _task_dir_name(episode_id: str, key: str, fp: str) -> str:
    return f"learn-{episode_id[4:]}-{key.replace(':', '-')}-{fp[:8]}"


class LearningEngine:
    def __init__(self, ws: Workspace, episode_id: str, *, domain: str | None = None,
                 allow_domain_change: bool = False, log: Callable[[str], None] = lambda _m: None):
        self.ws, self.store, self.episode_id, self.log = ws, ws.store, episode_id, log
        self.short = episode_id[4:]
        self.cfg = ws.config
        self.pathway = provisional.pathway(self.store)
        self._proposed_plans: set[str] = set()
        self._memo_token: tuple | None = None
        self._memo_values: dict[str, tuple] = {}
        self._watching: dict[Path, tuple] | None = None
        self._epoch = self._epochs = 0
        self._cfg_fp = ""
        self._entries: dict[str, dict] = {}
        self.placements: dict[str, int] = {"linked": 0, "copied": 0, "kept": 0}
        self._packaged: dict[str, list[tuple[Path, Path, str]]] = {}
        # The domain an episode is learned under is persisted (ADR-025): omitting --domain uses it, and a
        # different explicit domain is refused unless the caller deliberately changes it.
        active = ws.config.get("domain", "active")
        stored = self.store.one("SELECT domain, origin FROM episode_learning_settings WHERE episode_id=?",
                                (episode_id,))
        self.stored_domain = stored["domain"] if stored is not None else None
        if domain and self.stored_domain is not None and domain != self.stored_domain and not allow_domain_change:
            raise LearningBlocked(f"this episode is learned under domain '{self.stored_domain}'; omit --domain, or "
                                  f"pass --change-domain to relearn its transcript-dependent stages under '{domain}'")
        self.domain = domain or self.stored_domain or ("general" if active == "none" else active)
        self.domain_origin = (stored["origin"] if stored is not None and self.domain == self.stored_domain
                              else "argument" if domain else "configuration")
        self.reload()

    # -- evidence state ------------------------------------------------------------------------------
    def reload(self) -> None:
        path = self.ws.episode_dir(self.episode_id) / "manifest.json"
        if not path.is_file():
            raise LearningBlocked("no evidence manifest: run `uvle preprocess` first")
        self.manifest = json.loads(path.read_text(encoding="utf-8"))
        self.episode = self.store.one("SELECT * FROM episodes WHERE id=?", (self.episode_id,))
        self.frames = {f["id"]: f for f in self.manifest["frames"]}
        try:
            grid = Pipeline(self.ws).load_grid(self.episode_id)
        except (OSError, ValueError, KeyError):
            grid = None
        self.importance = coverage.classify(self.manifest["frames"], grid, self.cfg.get("visual", "dedup_cell_threshold"))
        self.analysis_fps = grid.fps if grid is not None else self.cfg.get("visual", "analysis_fps")
        self.revision = rv.current_revision(self.store, self.episode_id)
        self._entries, self._memo_token, self._memo_values = {}, None, {}

    # -- snapshot-scoped memoization (V0.3.1) ------------------------------------------------------------
    def _token(self) -> tuple:
        manifest = self.ws.episode_dir(self.episode_id) / "manifest.json"
        cfg_fp = fingerprint(self.cfg.values)
        if cfg_fp != self._cfg_fp:                     # an in-process configuration change (tests, embedding):
            self._entries, self._cfg_fp = {}, cfg_fp   # frame entries depend on ai.task_image
        return (*self.store.snapshot_token(), id(self.manifest), self.revision.id if self.revision else None,
                _file_signature(manifest), cfg_fp)

    def _watch(self, path: Path) -> None:
        """Record a file a memoized value was derived from, with its signature taken *before* it is read."""
        if self._watching is not None and path not in self._watching:
            self._watching[path] = _file_signature(path)

    def _memo(self, name: str, compute: Callable[[], Any]) -> Any:
        """Reuse a derived value while its inputs are unchanged (V0.3.1). Inputs are the database snapshot
        (``ProjectStore.snapshot_token``: any write, commit by another connection or rollback), the loaded evidence
        manifest and transcript revision (``reload``), the manifest file on disk, the configuration values, and
        every stored output file the value was derived from (size, mtime and file id, recorded before the file was
        read). Evidence classification is derived at ``reload`` (a new engine, as every CLI command builds, or an
        explicit reload picks up a classification setting). A value is kept only if nothing was
        written while it was computed. File signatures are re-checked once per read-only scope (plan, status,
        coverage) and on every use outside one. Stored outputs are therefore re-hashed once per snapshot, not once
        per use (plan() used to re-derive every visual group once per synthesis segment)."""
        token = self._token()
        hit = self._memo_values.get(name) if self._memo_token == token else None
        if hit is not None:
            value, deps, verified = hit
            if verified == self._epoch != 0 or all(_file_signature(p) == sig for p, sig in deps.items()):
                self._memo_values[name] = (value, deps, self._epoch)
                if self._watching is not None:
                    for p, sig in deps.items():
                        self._watching.setdefault(p, sig)
                return value
        outer, self._watching = self._watching, {}
        try:
            value = compute()
        finally:
            deps, self._watching = self._watching, outer
        if outer is not None:
            for p, sig in deps.items():
                outer.setdefault(p, sig)
        if self._token() == token:
            if self._memo_token != token:
                self._memo_token, self._memo_values = token, {}
            self._memo_values[name] = (value, deps, self._epoch)
        return value

    def _record_domain(self) -> None:
        """Persist the domain at the start of a supervised run (first run, or a deliberate change)."""
        if self.stored_domain == self.domain:
            return
        origin = "first_run" if self.stored_domain is None else "changed"
        detail = {} if self.stored_domain is None else {"previous": self.stored_domain}
        with self.store.transaction():
            self.store.conn.execute(
                "INSERT INTO episode_learning_settings(episode_id, domain, origin, detail_json, updated_at) "
                "VALUES (?,?,?,?,?) ON CONFLICT(episode_id) DO UPDATE SET domain=excluded.domain, "
                "origin=excluded.origin, detail_json=excluded.detail_json, updated_at=excluded.updated_at",
                (self.episode_id, self.domain, origin, json.dumps(detail), now()))
        self.stored_domain, self.domain_origin = self.domain, origin

    def transcript_ready(self) -> tuple[bool, str]:
        rev = self.revision
        if rev is None:
            return False, "the episode has no transcript revision"
        mt = self.manifest.get("transcript", {})
        if mt.get("revision") != rev.revision or mt.get("revision_sha256") != rev.sha256:
            return False, "the evidence manifest was built from another transcript revision: run `uvle preprocess`"
        if self.pathway == provisional.PROVISIONAL:
            return provisional.ready(self.ws, rev)
        if self.cfg.get("learning", "require_human_verified_transcript") and rev.review_state != "HUMAN_VERIFIED":
            return False, (f"transcript revision {rev.revision} is {rev.review_state}; transcript-dependent passes "
                           f"need HUMAN_VERIFIED (`uvle transcript verify ... --revision {rev.revision} --yes` after "
                           f"you have reviewed it)")
        return True, ""

    # -- planning ----------------------------------------------------------------------------------
    def _frame_entry(self, fid: str) -> dict:
        entry = self._entries.get(fid)
        if entry is None:
            entry = self._entries[fid] = self._build_frame_entry(fid)
        return dict(entry)

    def _build_frame_entry(self, fid: str) -> dict:
        f = self.frames[fid]
        imp, why = self.importance.get(fid, ("CONTEXTUAL", "unknown"))
        src = f["path"] if self.cfg.get("ai", "task_image") == "original" else (f.get("preview_path") or f["path"])
        return {"id": fid, "time_s": round(f["ms"] / 1000, 3), "file": f"frames/{fid}{Path(src).suffix}", "_src": src,
                "_sha": f["sha256"] if src == f["path"] else f.get("preview_sha256"), "importance": imp,
                "importance_reason": why, "selected_because": f.get("reasons", []),
                "previous_frame": f.get("previous_frame"), "next_frame": f.get("next_frame"),
                "width": f.get("width"), "height": f.get("height")}

    # -- learning plan: immutable visual group membership (ADR-024) --------------------------------------
    def _plan_config(self) -> dict:
        return {"grouping_version": GROUPING_VERSION,
                "visual_group_max_frames": self.cfg.get("learning", "visual_group_max_frames")}

    def _schema_version(self) -> str:
        return fingerprint(VISUAL_SCHEMA)[:12]

    def _hashes(self, frame_ids: list[str]) -> list[list]:
        out = []
        for fid in frame_ids:
            if fid in self.frames:
                e = self._frame_entry(fid)
                out.append([fid, e["_sha"], e["importance"]])
            else:
                out.append([fid, None, None])
        return out

    def _fresh_groups(self, exclude: set[str] = frozenset()) -> list[list[str]]:
        """Balanced chronological chunks of the non-redundant frames of each segment (grouping version 1)."""
        limit = self.cfg.get("learning", "visual_group_max_frames")
        groups: list[list[str]] = []
        for seg in self.manifest["segments"]:
            ids = [fid for fid in seg["frame_ids"] if fid in self.frames and fid not in exclude
                   and self.importance.get(fid, ("",))[0] != "REDUNDANT"]
            ids.sort(key=lambda i: self.frames[i]["ms"])
            if not ids:
                continue
            n = -(-len(ids) // limit)
            size = -(-len(ids) // n)
            groups += [ids[i:i + size] for i in range(0, len(ids), size)]
        return groups

    def active_plan(self) -> dict:
        """The episode's active learning plan, created (or recovered from pre-v4 stage records) on first use.
        A new plan revision is created only when the source video or the grouping configuration changes."""
        cfg = self._plan_config()
        cfg_fp = fingerprint(cfg)
        row = self.store.one("SELECT * FROM learning_plans WHERE episode_id=? AND status='active'", (self.episode_id,))
        reason = ""
        if row is not None:
            if row["source_video_sha256"] != self.episode["sha256"]:
                reason = "source revision: the video changed"
            elif row["config_fingerprint"] != cfg_fp:
                reason = "learning plan revision: grouping configuration or algorithm changed"
            else:
                return self._plan_row(row["id"])
        last = self.store.one("SELECT MAX(revision) FROM learning_plans WHERE episode_id=?", (self.episode_id,))[0]
        return self._create_plan((last or 0) + 1, reason, cfg, cfg_fp, row)

    def _create_plan(self, revision: int, reason: str, cfg: dict, cfg_fp: str, old: Any) -> dict:
        plan_id = f"PLN-{self.short}-r{revision}"
        prefix = "visual:g" if revision == 1 else f"visual:r{revision}g"
        recovered = self._legacy_stage_rows() if revision == 1 else {"base": [], "followup": []}
        assigned = {f for r in recovered["base"] + recovered["followup"] for f in r["frame_ids"]}
        planned = []
        if not recovered["base"]:
            # A recovered plan defines no new base groups: frames without recorded membership (added later, or
            # never reached by an interrupted pre-v4 run) are not known to belong to the original plan, so they
            # enter follow-up groups like any other added evidence.
            for seq, ids in enumerate(self._fresh_groups(exclude=assigned), 1):
                planned.append((f"{prefix}{seq:02d}", seq, ids))
        origin = "recovered" if recovered["base"] or recovered["followup"] else "planned"
        stamp = now()
        with self.store.transaction():
            if old is not None:
                self.store.conn.execute("UPDATE learning_plans SET status='superseded', superseded_at=? WHERE id=?",
                                        (stamp, old["id"]))
            self.store.conn.execute(
                "INSERT INTO learning_plans(id, episode_id, revision, source_video_sha256, config_fingerprint, "
                "config_json, origin, status, reason, detail_json, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (plan_id, self.episode_id, revision, self.episode["sha256"], cfg_fp, json.dumps(cfg), origin,
                 "active", reason, json.dumps({"recovered_base": len(recovered["base"]),
                                               "recovered_followups": len(recovered["followup"]),
                                               "planned_base": len(planned)}), stamp))
            for r in recovered["base"] + recovered["followup"]:
                self._insert_recovered_group(plan_id, r)
            for key, n, ids in planned:
                self._insert_group(plan_id, key, "base", n, ids, "planned")
        if self.store.in_view:                        # created inside a view: shown, then rolled back
            self._proposed_plans.add(plan_id)
        return self._plan_row(plan_id)

    def _plan_row(self, plan_id: str) -> dict:
        plan = dict(self.store.one("SELECT * FROM learning_plans WHERE id=?", (plan_id,)))
        plan["_proposed"] = plan_id in self._proposed_plans
        return plan

    @contextmanager
    def _view(self):
        """Logically read-only scope (ADR-025): writes are rolled back; plans proposed inside it are forgotten."""
        outermost = not self.store.in_view
        if outermost:
            self._epochs += 1                          # file signatures of memoized values are re-checked once
            self._epoch = self._epochs                 # per read-only scope
        try:
            with self.store.view():
                yield
        finally:
            if not self.store.in_view:
                self._proposed_plans.clear()
            if outermost:
                self._epoch = 0                        # outside a view: re-checked on every use

    def _insert_group(self, plan_id: str, key: str, kind: str, seq: int, ids: list[str], origin: str,
                      detail: dict | None = None) -> None:
        missing = [f for f in ids if f not in self.frames]
        self.store.conn.execute(
            "INSERT INTO visual_groups(plan_id, stage_key, episode_id, kind, seq, frame_ids_json, frame_hashes_json, "
            "source_video_sha256, transcript_dependency, prompt_version, schema_version, config_fingerprint, "
            "defined_fingerprint, status, origin, detail_json, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (plan_id, key, self.episode_id, kind, seq, json.dumps(ids), json.dumps(self._hashes(ids)),
             self.episode["sha256"], "none", VISUAL_PROMPT_VERSION, self._schema_version(),
             fingerprint({"min_chars": self.cfg.get("learning", "min_observation_chars"),
                          "task_image": self.cfg.get("ai", "task_image")}),
             "" if missing else self._visual_fp(ids), "defined", origin, json.dumps(detail or {}), now()))

    # -- recovery of pre-v4 stage records (no membership is invented: only recorded frame lists are used) --------
    def _legacy_stage_rows(self) -> dict[str, list[dict]]:
        out: dict[str, list[dict]] = {"base": [], "followup": []}
        for row in self.store.query("SELECT * FROM learning_stages WHERE episode_id=? AND stage_key LIKE 'visual:%' "
                                    "ORDER BY stage_key", (self.episode_id,)):
            ids = json.loads(row["detail_json"]).get("frame_ids")
            if not isinstance(ids, list) or not ids:
                continue                            # no recorded membership: not recoverable, frames get regrouped
            m = _LEGACY_BASE_KEY.match(row["stage_key"])
            kind = "base" if m else "followup" if row["stage_key"].startswith("visual:x") else None
            if kind is None:
                continue
            out[kind].append({"row": dict(row), "kind": kind, "seq": int(m.group(1)) if m else len(out[kind]) + 1,
                              "frame_ids": [str(f) for f in ids]})
        return out

    def verify_recorded_output(self, row: dict, frame_ids: list[str]) -> dict:
        """Independent check of a completed visual stage against its recorded inputs (no AI): the input
        fingerprint, the stored files, the logged file access and the stored validation must all agree."""
        checks: dict[str, Any] = {}
        missing = [f for f in frame_ids if f not in self.frames]
        checks["evidence_present"] = not missing
        checks["input_fingerprint_matches"] = bool(not missing and row.get("fingerprint")
                                                   and self._visual_fp(frame_ids) == row["fingerprint"])
        result = self.ws.resolve(row["result_path"]) if row.get("result_path") else None
        checks["output_present"] = bool(result and result.is_file())
        detail = json.loads(row.get("detail_json") or "{}")
        info: dict[str, Any] = {"missing_frames": missing}
        if checks["output_present"] and not missing:
            task_dir = result.parent
            output = json.loads(result.read_text(encoding="utf-8"))
            stored = self._load(row["result_path"], "validation.json") or {}
            calls = sorted(task_dir.glob("call-*.json"), key=lambda p: int(p.stem.split("-")[1]))
            last = json.loads(calls[-1].read_text(encoding="utf-8")) if calls else {}
            supplied = {e["id"]: e for e in (self._frame_entry(f) for f in frame_ids)}
            checks["supplied_files_match"] = detail.get("supplied") == {k: v["file"] for k, v in supplied.items()}
            checks["access_log_matches"] = (last.get("outcome") == "complete" and last.get("files_read") is not None
                                            and last.get("files_read") == detail.get("files_read"))
            again = validate_visual(output, supplied, detail.get("files_read"),
                                    self.cfg.get("learning", "min_observation_chars"))
            checks["validation_reproduces"] = (again["accepted"] == stored.get("accepted")
                                               and again["rejected"] == stored.get("rejected"))
            read = set(detail.get("files_read") or [])
            info |= {"accepted_observations": len(again["accepted"]),
                     "frames_read": sum(1 for v in supplied.values() if v["file"] in read),
                     "frames_supplied": len(supplied),
                     "output_sha256": sha256_file(result)}
        else:
            checks |= {"supplied_files_match": False, "access_log_matches": False, "validation_reproduces": False}
        checks["stage_complete"] = row.get("status") == "complete"
        return {"verified": all(checks.values()), "checks": checks, **info}

    def _insert_recovered_group(self, plan_id: str, r: dict) -> None:
        row, ids = r["row"], r["frame_ids"]
        result = self.verify_recorded_output(row, ids)
        detail = {"recovery": {"source": "learning_stages (pre-v4)", "recorded_fingerprint": row["fingerprint"],
                               "recorded_updated_at": row["updated_at"], **result,
                               "note": "frame hashes captured at recovery; equal to the original ones because the "
                                       "recorded input fingerprint (which covers them) still matches"}}
        self._insert_group(plan_id, row["stage_key"], r["kind"], r["seq"], ids, "recovered", detail)
        self.store.conn.execute("UPDATE visual_groups SET defined_fingerprint=? WHERE plan_id=? AND stage_key=?",
                                (row["fingerprint"] or "", plan_id, row["stage_key"]))
        if not result["verified"]:
            return                                   # stays 'defined': the stage reruns, nothing is forced
        task = self.store.one("SELECT prompt_version, schema_version FROM ai_tasks WHERE id=?", (row["task_id"],))
        run = self.store.one("SELECT run_id FROM ai_calls WHERE task_id=? ORDER BY id DESC LIMIT 1", (row["task_id"],))
        self.store.conn.execute(
            "UPDATE visual_groups SET status='complete', input_fingerprint=?, input_hashes_json=?, output_fingerprint=?, "
            "prompt_version=?, schema_version=?, run_id=?, task_id=?, completed_at=? WHERE plan_id=? AND stage_key=?",
            (row["fingerprint"], json.dumps(self._hashes(ids)), result["output_sha256"],
             task["prompt_version"] if task else VISUAL_PROMPT_VERSION,
             task["schema_version"] if task else self._schema_version(), run["run_id"] if run else None,
             row["task_id"], row["updated_at"], plan_id, row["stage_key"]))

    # -- planning ---------------------------------------------------------------------------------------------
    def group_rows(self) -> list[dict]:
        plan = self.active_plan()
        return [dict(r) for r in self.store.query(
            "SELECT * FROM visual_groups WHERE plan_id=? ORDER BY CASE kind WHEN 'base' THEN 0 ELSE 1 END, seq, "
            "stage_key", (plan["id"],))]

    def visual_groups(self) -> list[list[str]]:
        return [json.loads(g["frame_ids_json"]) for g in self.group_rows() if g["kind"] == "base"]

    def _visual_fp(self, frame_ids: list[str]) -> str:
        entries = [self._frame_entry(f) for f in frame_ids]
        return fingerprint({"prompt": VISUAL_PROMPT_VERSION, "schema": fingerprint(VISUAL_SCHEMA),
                            "frames": [(e["id"], e["_sha"], e["importance"]) for e in entries],
                            "min_chars": self.cfg.get("learning", "min_observation_chars")})

    def visual_stages(self) -> list[Stage]:
        """Defined groups of the active plan (fixed membership), then follow-ups for evidence not in any group."""
        return [replace(st) for st in self._memo("visual_stages", self._visual_stages)]

    def _visual_stages(self) -> list[Stage]:
        rows = self.group_rows()
        recorded = {r["stage_key"]: r for r in self.store.query(
            "SELECT * FROM learning_stages WHERE episode_id=? AND stage_key LIKE 'visual:%'", (self.episode_id,))}
        stages, assigned = [], set()
        for g in rows:
            ids = json.loads(g["frame_ids_json"])
            assigned |= set(ids)
            missing = [f for f in ids if f not in self.frames]
            st = Stage(g["stage_key"], "visual", "2,3", False, "" if missing else self._visual_fp(ids),
                       {"frame_ids": ids, "plan_id": g["plan_id"], "group_kind": g["kind"],
                        **({"followup": True} if g["kind"] == "followup" else {})})
            st.status, st.note = self._group_status(st, g, missing, recorded.get(g["stage_key"]))
            stages.append(st)
        new = sorted((f for f in self.frames if f not in assigned
                      and self.importance.get(f, ("",))[0] != "REDUNDANT"), key=lambda i: self.frames[i]["ms"])
        for i in range(0, len(new), FOLLOWUP_GROUP):
            ids = new[i:i + FOLLOWUP_GROUP]
            st = Stage(f"visual:x{fingerprint(ids)[:6]}", "visual", "2,3", False, self._visual_fp(ids),
                       {"frame_ids": ids, "plan_id": rows[0]["plan_id"] if rows else self.active_plan()["id"],
                        "group_kind": "followup", "followup": True, "unregistered": True})
            st.status, st.note = "pending", "evidence added after the plan was defined"
            stages.append(st)
        return stages

    def _group_status(self, st: Stage, g: dict, missing: list[str], row: Any) -> tuple[str, str]:
        if missing:
            return "stale", f"evidence removed: {len(missing)} frame(s) of this group are no longer in the manifest"
        if row is None:
            return "pending", ""
        if row["status"] != "complete":
            return row["status"], json.loads(row["detail_json"]).get("error", "")
        if g["status"] != "complete" or not g["output_fingerprint"] or not g["input_fingerprint"]:
            return "stale", "no verified completion is recorded for this group definition"
        result = self.ws.resolve(row["result_path"]) if row["result_path"] else None
        if result is not None:
            self._watch(result)
        if result is None or not result.is_file():
            return "stale", "stored output missing"
        if sha256_file(result) != g["output_fingerprint"]:
            return "stale", "stored output changed since completion"
        if row["fingerprint"] != g["input_fingerprint"]:
            return "stale", "stage record does not match the group's completed input"
        if st.fingerprint == g["input_fingerprint"]:
            return "complete", ""
        return "stale", self._invalidation_reason(g)

    def _invalidation_reason(self, g: dict) -> str:
        reasons = []
        if g["prompt_version"] != VISUAL_PROMPT_VERSION:
            reasons.append(f"prompt revision ({g['prompt_version']} -> {VISUAL_PROMPT_VERSION})")
        if g["schema_version"] != self._schema_version():
            reasons.append("schema revision")
        before = {h[0]: h for h in json.loads(g["input_hashes_json"] or "[]")}
        now_h = {h[0]: h for h in self._hashes(json.loads(g["frame_ids_json"]))}
        modified = [f for f in now_h if before.get(f, [f, None, None])[1] != now_h[f][1]]
        reclassified = [f for f in now_h if before.get(f, [f, None, None])[2] != now_h[f][2] and f not in modified]
        if modified:
            reasons.append(f"evidence modified: {len(modified)} frame(s)")
        if reclassified:
            reasons.append(f"evidence reclassified: {len(reclassified)} frame(s)")
        return "; ".join(reasons) or "configuration changed"

    def valid_visual_keys(self) -> set[str]:
        return {s.key for s in self.visual_stages() if s.status == "complete"}

    def plan(self) -> list[Stage]:
        with self._view():                            # logically read-only (ADR-025)
            return self._plan()

    def _plan(self) -> list[Stage]:
        stages = self.visual_stages()
        ready, why = self.transcript_ready()
        for seg in self.manifest["segments"]:
            key = f"synthesis:s{seg['seq']:02d}"
            fp, payload = self._synthesis_fp(seg) if ready else ("", {"segment": seg["seq"]})
            st = Stage(key, "synthesis", "1,4,5,6,7,8", True, fp, payload)
            if not ready:
                st.status, st.note = "blocked", why
            stages.append(st)
        comp = Stage("comprehension", "comprehension", "9", True, "", {})
        if not ready:
            comp.status, comp.note = "blocked", why
        stages.append(comp)
        for st in stages:
            if st.kind != "visual" and st.status != "blocked":
                st.status, st.note = self._stored_status(st)
        upstream = [s.key for s in stages if s.kind == "synthesis" and s.status != "complete"]
        if comp.status == "complete" and upstream:      # downstream dependency: answers rest on the synthesis
            comp.status, comp.note = "stale", f"upstream not complete: {', '.join(upstream)}"
        return stages

    def _stored_status(self, st: Stage) -> tuple[str, str]:
        row = self.store.one("SELECT * FROM learning_stages WHERE episode_id=? AND stage_key=?",
                             (self.episode_id, st.key))
        if row is None:
            return "pending", ""
        if st.kind == "comprehension":
            st.fingerprint = self._comprehension_fp()[0]
        if row["status"] == "complete":
            if row["fingerprint"] == st.fingerprint and row["result_path"] and self.ws.resolve(row["result_path"]).is_file():
                return "complete", ""
            return "stale", "inputs changed since this stage ran"
        return row["status"], json.loads(row["detail_json"]).get("error", "")

    def estimate(self, stages: list[Stage] | None = None) -> dict:
        stages = stages or self.plan()
        todo = [s for s in stages if s.status not in ("complete", "blocked")]
        blocked = [s for s in stages if s.status == "blocked"]
        attempts = self.cfg.get("ai", "max_attempts_per_task")
        followups = self.cfg.get("learning", "max_followup_calls")
        base = len(todo) + len(blocked)
        return {"stages_to_run": [s.key for s in todo], "blocked": [s.key for s in blocked],
                "calls_minimum": base, "calls_with_followups": base + followups,
                "calls_worst_case": base * attempts + followups,
                "cap_per_run": self.cfg.get("ai", "max_calls_per_run")}

    # -- packages -------------------------------------------------------------------------------------
    def _write_task(self, key: str, fp: str, package: dict, files: list[dict], instructions: str,
                    header: str, *, base: tuple[str, ...] = ("ai", "tasks"),
                    task_id: str | None = None) -> tuple[str, Path, str]:
        task_id = task_id or _task_dir_name(self.episode_id, key, fp)
        task_dir = self.ws.path(*base, task_id)
        (task_dir / "frames").mkdir(parents=True, exist_ok=True)
        mode = self.cfg.get("ai", "task_frames")
        placed = []
        for entry in files:
            src, target = self.ws.resolve(entry["_src"]), task_dir / entry["file"]
            self.placements[place_frame(src, target, entry["_sha"], mode)] += 1
            placed.append((src, target, entry["_sha"]))
        self._packaged[str(task_dir)] = placed
        text = json.dumps(package, ensure_ascii=False, indent=1)
        (task_dir / "package.json").write_text(text + "\n", encoding="utf-8")
        prompt = f"{instructions}\n\n{header}\n\n<evidence>\n{escape_for_prompt(text)}\n</evidence>\n"
        (task_dir / "prompt.md").write_text(prompt, encoding="utf-8")
        return task_id, task_dir, prompt

    def _episode_block(self) -> dict:
        e = self.manifest["episode"]
        return {"id": e["id"], "episode_number": e.get("episode_number"), "duration_seconds": e["duration_seconds"],
                "width": e.get("width"), "height": e.get("height"), "domain": self.domain}

    def visual_package(self, st: Stage) -> tuple[str, Path, str, dict]:
        entries = [self._frame_entry(f) for f in st.payload["frame_ids"]]
        package = {"episode": self._episode_block(), "group_id": st.key,
                   "note": "Frames only. The narration is deliberately withheld from this pass.",
                   "frames": [{k: v for k, v in e.items() if not k.startswith("_")} for e in entries]}
        task_id, task_dir, prompt = self._write_task(st.key, st.fingerprint, package, entries, prompts.VISUAL,
                                                     f"The group_id to report is {st.key}.")
        return task_id, task_dir, prompt, {e["id"]: e for e in entries}

    def accepted_observations(self) -> dict[str, dict]:
        """Latest accepted observation per frame from complete visual stages (follow-ups win). Treat as read-only:
        the mapping is shared while the snapshot is unchanged."""
        return self._memo("accepted_observations", self._accepted_observations)

    def _accepted_observations(self) -> dict[str, dict]:
        result: dict[str, dict] = {}
        valid = self.valid_visual_keys()               # stale or superseded groups contribute nothing
        rows = self.store.query("SELECT stage_key, result_path, detail_json FROM learning_stages WHERE episode_id=? AND "
                                "stage_key LIKE 'visual:%' AND status='complete' ORDER BY "
                                "CASE WHEN stage_key LIKE 'visual:x%' THEN 1 ELSE 0 END, stage_key", (self.episode_id,))
        for row in rows:
            if row["stage_key"] not in valid:
                continue
            validation = self._load(row["result_path"], "validation.json")
            for obs in (validation or {}).get("accepted", []):
                if obs["frame_id"] in self.frames:
                    result[obs["frame_id"]] = obs | {"stage_key": row["stage_key"]}
        return result

    def _load(self, result_path: str | None, name: str) -> dict | None:
        if not result_path:
            return None
        path = self.ws.resolve(result_path).parent / name
        self._watch(path)
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None

    def _segment_inputs(self, seg: dict) -> tuple[list[dict], list[dict], list[dict]]:
        wanted = set(seg["cue_ids"])
        cues = [c for c in self.manifest["cues"] if c["id"] in wanted]
        if self.pathway == provisional.PROVISIONAL:
            cues = provisional.cue_view(self.ws, self.revision, cues)
        observations = self.accepted_observations()
        frame_ids = sorted(seg["frame_ids"], key=lambda i: self.frames[i]["ms"])
        limit = self.cfg.get("learning", "synthesis_reference_frames")
        critical = [f for f in frame_ids if self.importance.get(f, ("",))[0] == "CRITICAL"]
        ranked = sorted(critical, key=lambda f: (-len((observations.get(f) or {}).get("numbers", []) or []),
                                                 -len((observations.get(f) or {}).get("visible_text", "")),
                                                 self.frames[f]["ms"]))
        attached = sorted(ranked[:limit], key=lambda f: self.frames[f]["ms"])
        obs = []
        for fid in frame_ids:
            o = observations.get(fid)
            if o is None:
                continue
            obs.append({"frame_id": fid, "time_s": round(self.frames[fid]["ms"] / 1000, 3),
                        "importance": self.importance[fid][0], "description": o.get("description", ""),
                        "visible_text": o.get("visible_text", ""), "numbers": o.get("numbers", []),
                        "legibility": o.get("legibility"), "attached": fid in attached,
                        **({"file": self._frame_entry(fid)["file"]} if fid in attached else {})})
        return cues, obs, [self._frame_entry(f) for f in attached]

    def _synthesis_fp(self, seg: dict) -> tuple[str, dict]:
        cues, obs, files = self._segment_inputs(seg)
        rev = self.revision
        prov = self.pathway == provisional.PROVISIONAL
        fp = fingerprint({"prompt": self._synthesis_prompt()[1], "schema": fingerprint(SYNTHESIS_SCHEMA),
                          "revision": [rev.id, rev.sha256], "cues": [(c["id"], c["text"]) for c in cues],
                          **({"cue_evidence": [{k: c.get(k) for k in provisional.PACKAGE_CUE_KEYS} for c in cues]}
                             if prov else {}),
                          "observations": obs, "files": [(f["id"], f["_sha"]) for f in files], "domain": self.domain})
        return fp, {"segment": seg["seq"]}

    def _synthesis_prompt(self) -> tuple[str, str]:
        if self.pathway == provisional.PROVISIONAL:
            return provisional.SYNTHESIS, provisional.PROVISIONAL_PROMPT_VERSION
        return prompts.SYNTHESIS, SYNTHESIS_PROMPT_VERSION

    def _validate_synthesis(self, output: dict, index: dict) -> dict:
        validation = validate_synthesis(output, index, self.short)
        return provisional.annotate(output, validation, index) if self.pathway == provisional.PROVISIONAL else validation

    def synthesis_package(self, st: Stage) -> tuple[str, Path, str, dict]:
        seg = next(s for s in self.manifest["segments"] if s["seq"] == st.payload["segment"])
        cues, obs, files = self._segment_inputs(seg)
        rev = self.revision
        package = {"episode": self._episode_block(),
                   "segment": {"id": seg["id"], "seq": seg["seq"], "start_s": seg["start_ms"] / 1000,
                               "end_s": seg["end_ms"] / 1000},
                   "transcript": {"revision": rev.revision, "review_state": rev.review_state,
                                  "note": "Machine-generated and reconciled with on-screen captions. NOT human-verified."
                                  if self.pathway == provisional.PROVISIONAL else
                                  "Human-verified by the user. Never corrected, paraphrased or translated by "
                                  "UVLE or by you."},
                   "cues": [{"id": c["id"], "start_s": c["start_ms"] / 1000, "end_s": c["end_ms"] / 1000,
                             "text": c["text"], **{k: c[k] for k in provisional.PACKAGE_CUE_KEYS if k in c}}
                            for c in cues],
                   "visual_observations": obs,
                   "frames_without_observation": [f for f in seg["frame_ids"] if f not in {o["frame_id"] for o in obs}]}
        task_id, task_dir, prompt = self._write_task(st.key, st.fingerprint, package, files, self._synthesis_prompt()[0],
                                                     f"The segment_id to report is {seg['id']}.")
        frames = []
        for fid in seg["frame_ids"]:
            o = next((x for x in obs if x["frame_id"] == fid), None)
            frames.append({"id": fid, "time_s": self.frames[fid]["ms"] / 1000, "attached": bool(o and o["attached"]),
                           "observation": o})
        index = evidence_index(package["cues"], frames)
        return task_id, task_dir, prompt, index

    # -- calls ------------------------------------------------------------------------------------------
    def _call(self, runner: ClaudeCodeRunner, run_id: int, key: str, task_id: str, task_dir: Path, prompt: str,
              schema: dict, kind: str, fp: str, prompt_version: str, depends: bool) -> tuple[CallResult, str]:
        provisional.require_active(self.store, self.cfg, in_session=getattr(runner, "session", None) is not None)
        stamp = now()
        with self.store.transaction():
            if self.store.one("SELECT 1 FROM ai_tasks WHERE id=?", (task_id,)) is None:
                self.store.conn.execute(
                    "INSERT INTO ai_tasks(id, episode_id, kind, status, prompt_version, schema_version, input_fingerprint, "
                    "package_path, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (task_id, self.episode_id, kind, "running", prompt_version, fingerprint(schema)[:12], fp,
                     self.ws.relative(task_dir), stamp, stamp))
            else:
                self.store.conn.execute("UPDATE ai_tasks SET status='running', updated_at=? WHERE id=?", (stamp, task_id))
            self._set_stage(key, kind.removeprefix("learn_"), "running", fp, depends, task_id=task_id)
        stream = bool(self.cfg.get("learning", "verify_file_access"))
        current, call = prompt, None
        for attempt in range(1, self.cfg.get("ai", "max_attempts_per_task") + 1):
            call = runner.call(task_id=task_id, run_id=run_id, prompt=current, schema=schema, cwd=task_dir,
                               stream=stream)
            with self.store.transaction():
                self.store.conn.execute("UPDATE ai_tasks SET attempts=attempts+1, updated_at=? WHERE id=?",
                                        (now(), task_id))
            (task_dir / f"call-{attempt}.json").write_text(json.dumps(
                {"outcome": call.outcome, "message": redact(call.message), "schema_errors": call.schema_errors,
                 "session_id": call.session_id, "usage": call.usage, "permission_denials": call.permission_denials,
                 "files_read": call.files_read, "tool_uses": call.tool_uses, "tool_groups": call.tool_groups},
                indent=1, default=str), encoding="utf-8")
            if call.outcome != "invalid_output":
                break
            if stream and call.structured is None and "structured_output missing" in call.message:
                # A format problem, not a content problem: retrying would spend a call for nothing.
                call.message = ("stream-json result carried no structured_output; set learning.verify_file_access "
                                "= false to use plain JSON output (file access then is self-reported only)")
                break
            current = (prompt + "\n\nYour previous output was rejected by the validator:\n- "
                       + "\n- ".join(call.schema_errors or [call.message]) + "\nReturn corrected structured output.")
        assert call is not None
        status = {"complete": "complete", "usage_limit": "paused", "invalid_output": "rejected"}.get(call.outcome,
                                                                                                   "failed")
        changed = package_changes(self._packaged.get(str(task_dir), []))
        if changed:
            # Detection, not prevention: the bytes changed while the task ran (a hard-linked package shares them
            # with the evidence). The output is not accepted; the evidence must be re-preprocessed.
            status, call.message = "failed", ("evidence integrity failure: " + "; ".join(changed))
            (task_dir / "integrity.json").write_text(json.dumps({"changed": changed, "checked_at": now()}, indent=1),
                                                     encoding="utf-8")
        if status == "complete" and call.structured is not None:
            (task_dir / "result.json").write_text(json.dumps(call.structured, ensure_ascii=False, indent=1), "utf-8")
        with self.store.transaction():
            self.store.conn.execute("UPDATE ai_tasks SET status=?, result_path=?, updated_at=? WHERE id=?",
                                    (status, self.ws.relative(task_dir / "result.json") if status == "complete" else None,
                                     now(), task_id))
        return call, status

    def _set_stage(self, key: str, kind: str, status: str, fp: str, depends: bool, *, task_id: str | None = None,
                   result_path: str | None = None, detail: dict | None = None) -> None:
        passes = {"visual": "2,3", "synthesis": "1,4,5,6,7,8", "comprehension": "9"}[kind]
        rev_id = self.revision.id if (depends and self.revision) else None
        with self.store.transaction():
            row = self.store.one("SELECT detail_json FROM learning_stages WHERE episode_id=? AND stage_key=?",
                                 (self.episode_id, key))
            merged = (json.loads(row["detail_json"]) if row else {}) | (detail or {})
            self.store.conn.execute(
                "INSERT INTO learning_stages(episode_id, stage_key, pass_names, status, fingerprint, "
                "transcript_revision_id, depends_on_transcript, task_id, result_path, detail_json, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(episode_id, stage_key) DO UPDATE SET status=excluded.status, "
                "fingerprint=excluded.fingerprint, transcript_revision_id=excluded.transcript_revision_id, "
                "task_id=COALESCE(excluded.task_id, task_id), result_path=COALESCE(excluded.result_path, result_path), "
                "detail_json=excluded.detail_json, updated_at=excluded.updated_at",
                (self.episode_id, key, passes, status, fp, rev_id, int(depends), task_id, result_path,
                 json.dumps(merged, ensure_ascii=False, default=str), now()))

    # -- stage execution ---------------------------------------------------------------------------------
    def _prepare_group(self, st: Stage) -> None:
        """Register a follow-up group before its first call; a re-run clears the previous completion (kept in
        the group's history) so a failed attempt can never leave the group marked complete."""
        # A stage may come from a view (plan(), status()), where a newly proposed plan was rolled back. Executing it
        # records the active plan first; its membership must be the one the stage was planned with (ADR-024/025).
        plan_id = self.active_plan()["id"]
        if st.payload.get("plan_id") not in (None, plan_id):
            raise LearningBlocked(f"{st.key} was planned under {st.payload['plan_id']}, but the active plan is "
                                  f"{plan_id}: plan again")
        with self.store.transaction():
            g = self.store.one("SELECT * FROM visual_groups WHERE plan_id=? AND stage_key=?", (plan_id, st.key))
            if g is not None and json.loads(g["frame_ids_json"]) != st.payload["frame_ids"]:
                raise LearningBlocked(f"{st.key}: recorded group membership differs from the planned stage: plan again")
            if g is None:
                seq = self.store.one("SELECT COALESCE(MAX(seq), 0) + 1 FROM visual_groups WHERE plan_id=? AND "
                                     "kind='followup'", (plan_id,))[0]
                self._insert_group(plan_id, st.key, "followup", seq, st.payload["frame_ids"], "followup")
                return
            if g["status"] == "complete":
                detail = json.loads(g["detail_json"])
                detail.setdefault("previous_completions", []).append(
                    {k: g[k] for k in ("input_fingerprint", "output_fingerprint", "task_id", "run_id", "completed_at")})
                self.store.conn.execute(
                    "UPDATE visual_groups SET status='defined', input_fingerprint=NULL, input_hashes_json=NULL, "
                    "output_fingerprint=NULL, completed_at=NULL, detail_json=? WHERE plan_id=? AND stage_key=?",
                    (json.dumps(detail), plan_id, st.key))

    def _complete_group(self, st: Stage, result: Path, run_id: int, task_id: str) -> None:
        plan_id = st.payload.get("plan_id") or self.active_plan()["id"]
        with self.store.transaction():
            self.store.conn.execute(
                "UPDATE visual_groups SET status='complete', input_fingerprint=?, input_hashes_json=?, "
                "output_fingerprint=?, prompt_version=?, schema_version=?, run_id=?, task_id=?, completed_at=? "
                "WHERE plan_id=? AND stage_key=?",
                (st.fingerprint, json.dumps(self._hashes(st.payload["frame_ids"])), sha256_file(result),
                 VISUAL_PROMPT_VERSION, self._schema_version(), run_id, task_id, now(), plan_id, st.key))

    def run_visual(self, st: Stage, runner: ClaudeCodeRunner, run_id: int) -> str:
        self._prepare_group(st)
        task_id, task_dir, prompt, supplied = self.visual_package(st)
        call, status = self._call(runner, run_id, st.key, task_id, task_dir, prompt, VISUAL_SCHEMA, "learn_visual",
                                  st.fingerprint, VISUAL_PROMPT_VERSION, False)
        detail = {"frame_ids": st.payload["frame_ids"], "outcome": call.outcome}
        if status != "complete":
            self._set_stage(st.key, "visual", status, st.fingerprint, False, detail=detail | {"error": call.message[:300]})
            return status
        validation = validate_visual(call.structured, supplied, call.files_read,
                                     self.cfg.get("learning", "min_observation_chars"))
        (task_dir / "validation.json").write_text(json.dumps(validation, ensure_ascii=False, indent=1), "utf-8")
        detail |= {"supplied": {k: v["file"] for k, v in supplied.items()}, "files_read": call.files_read,
                   "frames_viewed": call.structured.get("frames_viewed", []), "accepted": len(validation["accepted"]),
                   "rejected": len(validation["rejected"]),
                   "reinspection_requests": call.structured.get("reinspection_requests", [])}
        self._set_stage(st.key, "visual", "complete", st.fingerprint, False,
                        result_path=self.ws.relative(task_dir / "result.json"), detail=detail)
        self._complete_group(st, task_dir / "result.json", run_id, task_id)
        return "complete"

    def run_synthesis(self, st: Stage, runner: ClaudeCodeRunner, run_id: int) -> str:
        task_id, task_dir, prompt, index = self.synthesis_package(st)
        call, status = self._call(runner, run_id, st.key, task_id, task_dir, prompt, SYNTHESIS_SCHEMA,
                                  "learn_synthesis", st.fingerprint, self._synthesis_prompt()[1], True)
        if status != "complete":
            self._set_stage(st.key, "synthesis", status, st.fingerprint, True,
                            detail={"outcome": call.outcome, "error": call.message[:300]})
            return status
        (task_dir / "index.json").write_text(json.dumps(index, ensure_ascii=False, indent=1), "utf-8")
        validation = self._validate_synthesis(call.structured, index)
        (task_dir / "validation.json").write_text(json.dumps(validation, ensure_ascii=False, indent=1), "utf-8")
        self._set_stage(st.key, "synthesis", "complete", st.fingerprint, True,
                        result_path=self.ws.relative(task_dir / "result.json"),
                        detail={"outcome": call.outcome, "counts": validation["counts"], "files_read": call.files_read,
                                "reinspection_requests": call.structured.get("reinspection_requests", []),
                                "artifacts": _artifact_hashes(task_dir, "result.json", "index.json")})
        self.persist_knowledge(st.key, call.structured, validation, index, task_id)
        return "complete"

    # -- knowledge persistence ---------------------------------------------------------------------------
    def knowledge_id(self, key: str, rec: dict) -> str:
        return "KNW-{}-{}".format(self.short, fingerprint({"revision": self.revision.id if self.revision else None,
                                                           "stage": key, "kind": rec["kind"],
                                                           "statement": " ".join(rec["statement"].split()).casefold(),
                                                           "evidence": sorted(rec["evidence_ids"])})[:10])

    def knowledge_rows(self, key: str, output: dict, validation: dict, task_id: str, domain: str) -> list[dict]:
        """What :meth:`persist_knowledge` stores for each record of one synthesis output (no write). Promotion derives
        the rows again to prove that the stored records still come from the stored output (ADR-041)."""
        rev = self.revision
        local_to_id = {r["local_id"]: self.knowledge_id(key, r) for r in output.get("records", [])}
        rows = []
        for rec, v in zip(output.get("records", []), validation["records"]):
            kid = local_to_id[rec["local_id"]]
            deps = [local_to_id.get(d, d) for d in rec.get("depends_on", []) or []]
            status = v["status"]
            full = {"schema": KNOWLEDGE_SCHEMA_VERSION, "knowledge_id": kid, "domain": domain,
                    "source_episode": self.episode_id, "source_video_sha256": self.episode["sha256"],
                    "transcript_revision": {"number": rev.revision, "sha256": rev.sha256,
                                            "review_state": rev.review_state},
                    **{k: v2 for k, v2 in rec.items() if k not in ("local_id", "depends_on")},
                    "local_id": rec["local_id"], "dependencies": deps,
                    "dimensions": {"source_fidelity": status if status != "rejected" else "rejected",
                                   "conceptual_completeness": rec["assessment"]["conceptual_completeness"],
                                   "external_verification": "not_verified",
                                   "operational_testability": rec["assessment"]["operational_testability"],
                                   "practical_validation": "not_validated"},
                    "version": {"record_version": 1, "stage_key": key, "task_id": task_id,
                                "prompt": self._synthesis_prompt()[1]}}
            if self.pathway == provisional.PROVISIONAL:
                full |= {"pathway": provisional.PROVISIONAL, "support": v["support"]}
            rows.append({"id": kid, "kind": rec["kind"], "domain": domain, "claim_class": rec["claim_class"],
                         "statement": rec["statement"], "record_json": json.dumps(full, ensure_ascii=False),
                         "validation_status": status, "validation_json": json.dumps(v, ensure_ascii=False),
                         "evidence": sorted(set(rec["evidence_ids"])), "reasons": v["reasons"]})
        return rows

    def persist_knowledge(self, key: str, output: dict, validation: dict, index: dict, task_id: str,
                          domain: str | None = None) -> list[str]:
        rev = self.revision
        domain = domain or self.domain
        stamp, ids = now(), []
        with self.store.transaction():
            for r in self.knowledge_rows(key, output, validation, task_id, domain):
                kid, status = r["id"], r["validation_status"]
                ids.append(kid)
                previous = self.store.one("SELECT validation_status FROM knowledge_records WHERE id=?", (kid,))
                self.store.conn.execute(
                    "INSERT INTO knowledge_records(id, episode_id, kind, domain, claim_class, statement, "
                    "source_video_sha256, transcript_revision_id, stage_key, record_json, validation_status, "
                    "validation_json, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(id) DO UPDATE SET record_json=excluded.record_json, "
                    "validation_status=excluded.validation_status, validation_json=excluded.validation_json, "
                    "updated_at=excluded.updated_at WHERE (knowledge_records.record_json, "
                    "knowledge_records.validation_status, knowledge_records.validation_json) IS NOT "
                    "(excluded.record_json, excluded.validation_status, excluded.validation_json)",
                    (kid, self.episode_id, r["kind"], domain, r["claim_class"], r["statement"],
                     self.episode["sha256"], rev.id, key, r["record_json"], status, r["validation_json"], stamp, stamp))
                self.store.conn.execute("DELETE FROM knowledge_evidence WHERE knowledge_id=?", (kid,))
                for eid in r["evidence"]:
                    self.store.conn.execute("INSERT INTO knowledge_evidence VALUES (?,?)", (kid, eid))
                if previous is None or previous["validation_status"] != status:
                    self._history(kid, previous["validation_status"] if previous else None, status,
                                  "deterministic validation" + (f": {'; '.join(r['reasons'])}" if r["reasons"] else ""))
            for old in self.store.query("SELECT id, validation_status FROM knowledge_records WHERE episode_id=? AND "
                                        "stage_key=? AND transcript_revision_id=? AND validation_status<>'superseded'",
                                        (self.episode_id, key, rev.id)):
                if old["id"] not in ids:
                    self.store.conn.execute("UPDATE knowledge_records SET validation_status='superseded', updated_at=? "
                                            "WHERE id=?", (stamp, old["id"]))
                    self._history(old["id"], old["validation_status"], "superseded", f"replaced by a new run of {key}")
            self.store.conn.execute("UPDATE findings SET status='superseded' WHERE episode_id=? AND origin=? AND "
                                    "transcript_revision_id=? AND status IN ('open', 'rejected')",
                                    (self.episode_id, f"ai:{key}", rev.id))
            for f, v in zip(output.get("findings", []), validation["findings"]):
                fid = "FND-{}-{}".format(self.short, fingerprint({"rev": rev.id, "stage": key, "c": f["classification"],
                                                                  "s": f["statement"], "e": sorted(f["evidence_ids"])})[:10])
                self.store.conn.execute(
                    "INSERT INTO findings(id, episode_id, classification, statement, evidence_json, origin, "
                    "transcript_revision_id, status, detail_json, created_at) VALUES (?,?,?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(id) DO UPDATE SET status=excluded.status, detail_json=excluded.detail_json",
                    (fid, self.episode_id, f["classification"], f["statement"], json.dumps(f["evidence_ids"]),
                     f"ai:{key}", rev.id, v["status"], json.dumps({"reasons": v["reasons"],
                                                                     **{k: f[k] for k in ("quote", "visible_text")
                                                                        if k in f}}, ensure_ascii=False), stamp))
        return ids

    def _history(self, kid: str, before: str | None, after: str, reason: str) -> None:
        self.store.conn.execute("INSERT INTO knowledge_status_history(knowledge_id, from_status, to_status, reason, "
                                "created_at) VALUES (?,?,?,?,?)", (kid, before, after, reason[:1000], now()))

    def revalidate(self) -> dict:
        """Re-run deterministic validation on stored synthesis results (no AI): validator improvements apply
        without new calls. Records of older transcript revisions stay ``needs_revalidation``."""
        counts: dict[str, int] = {}
        for row in self.store.query("SELECT * FROM learning_stages WHERE episode_id=? AND stage_key LIKE 'synthesis:%' "
                                    "AND status='complete' AND transcript_revision_id=?",
                                    (self.episode_id, self.revision.id if self.revision else -1)):
            task_dir = self.ws.resolve(row["result_path"]).parent
            output = json.loads((task_dir / "result.json").read_text(encoding="utf-8"))
            index = json.loads((task_dir / "index.json").read_text(encoding="utf-8"))
            validation = self._validate_synthesis(output, index)
            text = json.dumps(validation, ensure_ascii=False, indent=1)
            target = task_dir / "validation.json"
            if target.is_file() and target.read_text(encoding="utf-8") != text:   # keep the audit trail
                stamp = now().replace(":", "").replace(".", "").replace("+", "Z")
                shutil.copyfile(target, task_dir / f"validation.superseded-{stamp}.json")
            target.write_text(text, encoding="utf-8")
            # Keep the domain the records were learned under: revalidating must not rewrite it (and thereby
            # invalidate comprehension) just because the command was run without --domain.
            stored = self.store.one("SELECT domain FROM knowledge_records WHERE episode_id=? AND stage_key=? AND "
                                    "transcript_revision_id=? ORDER BY created_at LIMIT 1",
                                    (self.episode_id, row["stage_key"], row["transcript_revision_id"]))
            self.persist_knowledge(row["stage_key"], output, validation, index, row["task_id"],
                                   domain=stored["domain"] if stored else None)
            for k, v in validation["counts"].items():
                counts[k] = counts.get(k, 0) + v
        self.last_rekey = self.rekey_comprehension()
        self.coverage_report(persist=True)
        return counts

    def rekey_comprehension(self) -> dict | None:
        """Move a complete comprehension checkpoint to the current fingerprint only when its stored answer package
        is identical to the package that would be sent now, under the same prompt and schema (verified, ADR-025).
        Otherwise it stays stale and needs a supervised call."""
        row = self.store.one("SELECT * FROM learning_stages WHERE episode_id=? AND stage_key='comprehension'",
                             (self.episode_id,))
        if row is None or row["status"] != "complete" or not row["result_path"] or not self.transcript_ready()[0]:
            return None
        fp = self._comprehension_fp()[0]
        if row["fingerprint"] == fp:
            return None
        stored_path = self.ws.resolve(row["result_path"]).parent / "package.json"
        stored = json.loads(stored_path.read_text(encoding="utf-8")) if stored_path.is_file() else None
        task = self.store.one("SELECT prompt_version, schema_version FROM ai_tasks WHERE id=?", (row["task_id"],))
        checks = {"package_identical": stored == self._answers_package()[0],
                  "prompt_matches": task is not None and task["prompt_version"] == ANSWERS_PROMPT_VERSION,
                  "schema_matches": task is not None and task["schema_version"] == fingerprint(ANSWERS_SCHEMA)[:12]}
        if not all(checks.values()):
            return {"rekeyed": False, "checks": checks}
        detail = json.loads(row["detail_json"])
        detail.setdefault("rekeyed", []).append({"from": row["fingerprint"], "to": fp, "at": now(), "checks": checks,
                                                 "reason": "stored answer package identical to the current package"})
        with self.store.transaction():
            self.store.conn.execute("UPDATE learning_stages SET fingerprint=?, detail_json=?, updated_at=? WHERE "
                                    "episode_id=? AND stage_key='comprehension'",
                                    (fp, json.dumps(detail, ensure_ascii=False), now(), self.episode_id))
        return {"rekeyed": True, "checks": checks}

    def regrade_comprehension(self) -> dict:
        """Grade the stored answers of the latest comprehension run again with the current grader (no AI). The
        re-grade is a separate score set: ``comprehension_results`` is never modified (ADR-025)."""
        latest = self.store.one("SELECT knowledge_fingerprint FROM comprehension_results WHERE episode_id=? ORDER BY "
                                "id DESC LIMIT 1", (self.episode_id,))
        if latest is None:
            raise LearningBlocked("no stored comprehension answers to re-grade")
        rows = self.store.query("SELECT * FROM comprehension_results WHERE episode_id=? AND knowledge_fingerprint=? "
                                "ORDER BY id", (self.episode_id, latest[0]))
        cases = [json.loads(r["case_json"]) for r in rows]
        answers = [a for a in (json.loads(r["answer_json"] or "null") for r in rows) if a]
        graded = comprehension.grade(cases, answers, {k["id"] for k in self.active_knowledge()})
        inserted, stamp = 0, now()
        with self.store.transaction():
            for row, res in zip(rows, graded["results"]):
                cur = self.store.conn.execute(
                    "INSERT OR IGNORE INTO comprehension_regrades(episode_id, result_id, case_id, grader_version, "
                    "original_outcome, outcome, knowledge_fingerprint, detail_json, created_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?)",
                    (self.episode_id, row["id"], row["case_id"], graded["grader_version"], row["outcome"],
                     res["outcome"], latest[0], json.dumps({
                         "semantic": res["semantic"], "candidate": res["candidate"], "rule": res["rule"],
                         "evaluator": {"grader_version": graded["grader_version"], "module": comprehension.__name__,
                                       "uvle_version": __version__, "ai_calls": 0},
                         "source": {"comprehension_result_id": row["id"], "original_created_at": row["created_at"],
                                    "case_sha256": fingerprint(json.loads(row["case_json"])),
                                    "answer_sha256": fingerprint(json.loads(row["answer_json"] or "null"))}},
                         ensure_ascii=False), stamp))
                inserted += cur.rowcount
        changed = [{"case_id": r["case_id"], "original": r["outcome"], "regraded": res["outcome"],
                    "semantic": res["semantic"], "candidate": res["candidate"]}
                   for r, res in zip(rows, graded["results"]) if r["outcome"] != res["outcome"]]
        return {"grader_version": graded["grader_version"], "inserted": inserted, "counts": graded["counts"],
                "original_counts": {o: sum(1 for r in rows if r["outcome"] == o) for o in {r["outcome"] for r in rows}},
                "changed": changed}

    # -- comprehension --------------------------------------------------------------------------------------
    def active_knowledge(self) -> list[dict]:
        rev_id = self.revision.id if self.revision else -1
        return [{"id": r["id"], "kind": r["kind"], "status": r["validation_status"], "stage_key": r["stage_key"],
                 "record": json.loads(r["record_json"])}
                for r in self.store.query("SELECT * FROM knowledge_records WHERE episode_id=? AND transcript_revision_id=? "
                                          "AND validation_status IN ('supported','flagged') ORDER BY id",
                                          (self.episode_id, rev_id))]

    def _probes(self) -> tuple[list[dict], dict[str, str]]:
        probes: list[dict] = []
        local_map: dict[str, str] = {}
        for row in self.store.query("SELECT stage_key, result_path FROM learning_stages WHERE episode_id=? AND "
                                    "stage_key LIKE 'synthesis:%' AND status='complete' AND transcript_revision_id=?",
                                    (self.episode_id, self.revision.id if self.revision else -1)):
            output = json.loads(self.ws.resolve(row["result_path"]).read_text(encoding="utf-8"))
            validation = self._load(row["result_path"], "validation.json") or {}
            ids = {r["local_id"]: self.knowledge_id(row["stage_key"], r) for r in output.get("records", [])}
            prefix = row["stage_key"].split(":")[1]
            for p, v in zip(output.get("comprehension_probes", []), validation.get("probes", [])):
                if v.get("status") == "accepted":
                    probes.append(p | {"knowledge_ids": [f"{prefix}:{k}" for k in p["knowledge_ids"]]})
            local_map.update({f"{prefix}:{k}": v for k, v in ids.items()})
        return probes, local_map

    def cases(self) -> list[dict]:
        knowledge = [k for k in self.active_knowledge() if k["status"] == "supported"]
        if not knowledge:
            return []                                    # nothing to test yet (controls alone mean nothing)
        probes, local_map = self._probes()
        active_ids = {k["id"] for k in self.active_knowledge()}
        local_map = {k: v for k, v in local_map.items() if v in active_ids}
        return comprehension.build_cases(knowledge, probes, local_map, self.short,
                                         self.cfg.get("learning", "max_comprehension_cases"))

    def _answers_package(self) -> tuple[dict, list[dict], list[dict]]:
        """The exact package the answering call sees: knowledge content and questions, never the answer key and
        never validation status."""
        knowledge = self.active_knowledge()
        cases = self.cases()
        kb = [{"id": k["id"], "kind": k["kind"], "statement": k["record"]["statement"],
               "explanation": k["record"].get("explanation", ""),
               **{f: k["record"][f] for f in ("condition", "consequence", "term") if k["record"].get(f)},
               **({"steps": [s["action"] for s in k["record"]["steps"]]} if k["record"].get("steps") else {}),
               **({"numeric": {f: v for f, v in k["record"]["numeric"].items() if f != "inputs"}}
                  if k["record"].get("numeric") else {}),
               "uncertainty": k["record"].get("uncertainty", "")} for k in knowledge]
        package = {"episode": self._episode_block(), "knowledge_records": kb,
                   "cases": [{"case_id": c["case_id"], "question": c["question"]} for c in cases]}
        return package, knowledge, cases

    def _comprehension_fp(self) -> tuple[str, list[dict], list[dict]]:
        # ADR-025: the checkpoint covers what the model saw (prompt, schema, package). A validation-status change
        # that leaves the package identical does not invalidate the answers; grading is re-run separately.
        package, knowledge, cases = self._answers_package()
        fp = fingerprint({"prompt": ANSWERS_PROMPT_VERSION, "schema": fingerprint(ANSWERS_SCHEMA), "package": package})
        return fp, knowledge, cases

    def run_comprehension(self, runner: ClaudeCodeRunner, run_id: int) -> str:
        fp, knowledge, cases = self._comprehension_fp()
        if not knowledge:
            raise LearningBlocked("no supported knowledge records for the current transcript revision")
        package = self._answers_package()[0]
        task_id, task_dir, prompt = self._write_task("comprehension", fp, package, [], prompts.ANSWERS,
                                                     "Answer every case.")
        # The answer key is written only after the call: the model's working directory must never hold it.
        (task_dir / "cases.json").unlink(missing_ok=True)
        call, status = self._call(runner, run_id, "comprehension", task_id, task_dir, prompt, ANSWERS_SCHEMA,
                                  "learn_comprehension", fp, ANSWERS_PROMPT_VERSION, True)
        (task_dir / "cases.json").write_text(json.dumps(cases, ensure_ascii=False, indent=1), "utf-8")
        if status != "complete":
            self._set_stage("comprehension", "comprehension", status, fp, True,
                            detail={"outcome": call.outcome, "error": call.message[:300]})
            return status
        graded = comprehension.grade(cases, call.structured["answers"], {k["id"] for k in knowledge})
        (task_dir / "grading.json").write_text(json.dumps(graded, ensure_ascii=False, indent=1), "utf-8")
        stamp = now()
        answers = {a["case_id"]: a for a in call.structured["answers"]}
        with self.store.transaction():
            for case, res in zip(cases, graded["results"]):
                self.store.conn.execute(
                    "INSERT INTO comprehension_results(episode_id, case_id, case_json, answer_json, outcome, "
                    "knowledge_fingerprint, created_at) VALUES (?,?,?,?,?,?,?)",
                    (self.episode_id, case["case_id"], json.dumps(case, ensure_ascii=False),
                     json.dumps(answers.get(case["case_id"]), ensure_ascii=False), res["outcome"], fp, stamp))
        self._set_stage("comprehension", "comprehension", "complete", fp, True,
                        result_path=self.ws.relative(task_dir / "result.json"),
                        detail={"grader_version": graded["grader_version"], "counts": graded["counts"],
                                "cases": len(cases), "auto_graded": graded["auto_graded"],
                                "auto_passed": graded["auto_passed"], "files_read": call.files_read,
                                "artifacts": _artifact_hashes(task_dir, "result.json", "cases.json")})
        return "complete"

    # -- coverage ------------------------------------------------------------------------------------------
    def coverage_report(self, persist: bool = False) -> dict:
        """Coverage of the current evidence, computed in a read-only scope. Persisted to ``evidence_coverage`` (and
        resolution history to ``coverage_resolutions``) only when a writing operation asks for it: a learning run or
        revalidation (ADR-025)."""
        with self._view():
            report = self._coverage()
        if persist:
            coverage.persist(self.store, self.episode_id, report)
        return report

    def _coverage(self) -> dict:
        stages = []
        valid = self.valid_visual_keys()
        for row in self.store.query("SELECT * FROM learning_stages WHERE episode_id=? AND stage_key LIKE 'visual:%' "
                                    "AND status='complete'", (self.episode_id,)):
            if row["stage_key"] not in valid:
                continue
            detail = json.loads(row["detail_json"])
            validation = self._load(row["result_path"], "validation.json") or {}
            stages.append({"stage_key": row["stage_key"], "supplied": detail.get("supplied", {}),
                           "files_read": detail.get("files_read"), "frames_viewed": detail.get("frames_viewed", []),
                           "accepted": validation.get("accepted", [])})
        knowledge: dict[str, dict] = {}
        for r in self.store.query("SELECT k.id, k.validation_status, e.evidence_id FROM knowledge_records k LEFT JOIN "
                                  "knowledge_evidence e ON e.knowledge_id = k.id WHERE k.episode_id=? AND "
                                  "k.transcript_revision_id=? ORDER BY k.id, e.evidence_id",
                                  (self.episode_id, self.revision.id if self.revision else -1)):
            k = knowledge.setdefault(r["id"], {"id": r["id"], "evidence_ids": [], "status": r["validation_status"]})
            if r["evidence_id"] is not None:
                k["evidence_ids"].append(r["evidence_id"])
        report = coverage.compute(self.importance, stages, list(knowledge.values()),
                                  self.cfg.get("learning", "min_observation_chars"),
                                  reinspections=self._reinspection_links(valid),
                                  frame_ms={fid: f["ms"] for fid, f in self.frames.items()},
                                  resolution_ms=1000.0 / self.analysis_fps)
        return report

    def _reinspection_links(self, valid: set[str]) -> list[dict]:
        """Executed reinspection requests issued by valid visual stages, with their windows and result frames."""
        by_task = {r["task_id"]: r for r in self.store.query(
            "SELECT stage_key, task_id, detail_json FROM learning_stages WHERE episode_id=? AND stage_key LIKE "
            "'visual:%' AND task_id IS NOT NULL", (self.episode_id,))}
        links = []
        for req in self.store.query("SELECT id, requested_by, request_json, result_json FROM reinspection_requests "
                                    "WHERE episode_id=? AND status='complete' ORDER BY id", (self.episode_id,)):
            stage = by_task.get(req["requested_by"].removeprefix("ai:"))
            if stage is None or stage["stage_key"] not in valid:
                continue
            spec, result = json.loads(req["request_json"]), json.loads(req["result_json"] or "{}")
            frames = [f for f in result.get("frames", []) if isinstance(f, dict) and f.get("id")]
            points = [f["ms"] for f in frames if isinstance(f.get("ms"), int)]
            for k in ("start", "end", "at"):
                if isinstance(spec.get(k), (int, float)):
                    points.append(int(round(spec[k] * 1000)))
            if not points:
                continue
            asked = json.loads(stage["detail_json"]).get("reinspection_requests", [])
            reason = next((a.get("reason", "") for a in asked
                           if all(a.get(k) == spec.get(k) for k in ("kind", "start", "end", "at"))), "")
            links.append({"request_id": req["id"], "stage_key": stage["stage_key"], "start_ms": min(points),
                          "end_ms": max(points), "frames": [f["id"] for f in frames], "reason": reason})
        return links

    def coverage_record_state(self, report: dict) -> dict:
        """Compare computed coverage with the persisted ``evidence_coverage`` rows without changing them: current,
        stale (statuses differ) or missing. Views report this; only writing operations refresh the record."""
        stored = {r["evidence_id"]: r["status"] for r in self.store.query(
            "SELECT evidence_id, status FROM evidence_coverage WHERE episode_id=?", (self.episode_id,))}
        if not stored:
            return {"state": "missing", "differing": len(report["entries"])}
        computed = {fid: e["status"] for fid, e in report["entries"].items()}
        differing = sorted(f for f in set(stored) | set(computed) if stored.get(f) != computed.get(f))
        return {"state": "stale" if differing else "current", "differing": len(differing),
                "examples": differing[:5]}

    # -- follow-ups ----------------------------------------------------------------------------------------
    def execute_reinspection(self, limit: int = 10) -> list[str]:
        """Run validated reinspection requests from complete visual stages once each; return new frame IDs."""
        done = {r["requested_by"] for r in self.store.query("SELECT DISTINCT requested_by FROM reinspection_requests "
                                                            "WHERE episode_id=?", (self.episode_id,))}
        new: list[str] = []
        executed = 0
        valid = self.valid_visual_keys()
        for row in self.store.query("SELECT stage_key, task_id, detail_json FROM learning_stages WHERE episode_id=? AND "
                                    "stage_key LIKE 'visual:%' AND status='complete' ORDER BY stage_key",
                                    (self.episode_id,)):
            if row["stage_key"] not in valid:
                continue
            who = f"ai:{row['task_id']}"
            requests = json.loads(row["detail_json"]).get("reinspection_requests", [])
            if who in done or not requests:
                continue
            batch = [{k: v for k, v in r.items() if k != "reason"} for r in requests][:max(0, limit - executed)]
            if not batch:
                break
            executed += len(batch)
            try:
                results = Reinspector(self.ws, self.episode_id, who).execute_batch(batch)
            except RequestError:
                continue
            for item in results:
                for f in (item.get("result") or {}).get("frames", []):
                    if f["id"] not in self.frames:
                        new.append(f["id"])
        if new:
            Pipeline(self.ws).process_episode(self.episode_id)      # promote new frames into the manifest
            self.reload()
        return sorted(set(new))

    def plan_followups(self, report: dict, extra_frames: list[str]) -> list[Stage]:
        """Follow-up groups for CRITICAL gaps and for new evidence. New evidence already in a completed group is
        not queued again; duplicates collapse. Defined groups are never modified."""
        existing = {s.key: s for s in self.visual_stages()}
        covered = {f for s in existing.values() if s.status == "complete" and not s.payload.get("unregistered")
                   for f in s.payload["frame_ids"]}
        gaps = {f for f in report["critical_gaps"] if f in self.frames}
        extra = {f for f in extra_frames if f in self.frames and f not in covered}
        wanted = sorted(gaps | extra, key=lambda i: self.frames[i]["ms"])
        plan_id = self.active_plan()["id"]
        stages = []
        for i in range(0, len(wanted), FOLLOWUP_GROUP):
            ids = wanted[i:i + FOLLOWUP_GROUP]
            key = f"visual:x{fingerprint(ids)[:6]}"
            prior = existing.get(key)
            if prior is not None and prior.status == "complete":
                continue
            st = Stage(key, "visual", "2,3", False, self._visual_fp(ids),
                       {"frame_ids": ids, "plan_id": plan_id, "group_kind": "followup", "followup": True})
            st.status, st.note = (prior.status, prior.note) if prior is not None else ("pending", "")
            with self.store.transaction():
                if self.store.one("SELECT 1 FROM visual_groups WHERE plan_id=? AND stage_key=?",
                                  (plan_id, key)) is None:
                    seq = self.store.one("SELECT COALESCE(MAX(seq), 0) + 1 FROM visual_groups WHERE plan_id=? AND "
                                         "kind='followup'", (plan_id,))[0]
                    self._insert_group(plan_id, key, "followup", seq, ids, "followup",
                                       {"reason": sorted({"critical_gap" if f in gaps else "new_evidence"
                                                          for f in ids})})
                self._set_stage(key, "visual", "pending", st.fingerprint, False, detail={"frame_ids": ids})
            stages.append(st)
        return stages

    # -- orchestration ---------------------------------------------------------------------------------------
    def run(self, runner: ClaudeCodeRunner, run_id: int, *, only: str | None = None) -> dict:
        summary: dict[str, Any] = {"ran": [], "reused": [], "status": "complete", "messages": []}
        provisional.require_active(self.store, self.cfg, in_session=getattr(runner, "session", None) is not None)

        def execute(st: Stage) -> bool:
            if st.status == "complete":
                summary["reused"].append(st.key)
                return True
            self.log(f"{st.key}: running (passes {st.passes})")
            fn = {"visual": lambda: self.run_visual(st, runner, run_id),
                  "synthesis": lambda: self.run_synthesis(st, runner, run_id)}[st.kind]
            outcome = fn()
            summary["ran"].append({"stage": st.key, "outcome": outcome})
            self.log(f"{st.key}: {outcome}")
            if outcome == "paused":
                summary["status"] = "paused"
                return False
            return True

        try:
            self._record_domain()
            if only in (None, "visual"):
                for st in self.visual_stages():
                    if not execute(st):
                        return summary
                followups_used = 0
                new_frames = self.execute_reinspection()
                report = self.coverage_report(persist=True)
                for st in self.plan_followups(report, new_frames):
                    if followups_used >= self.cfg.get("learning", "max_followup_calls"):
                        summary["messages"].append("follow-up budget reached; critical gaps remain")
                        break
                    followups_used += 1
                    if not execute(st):
                        return summary
            if only in (None, "synthesis"):
                ready, why = self.transcript_ready()
                if not ready:
                    summary["status"] = "blocked"
                    summary["messages"].append(why)
                    return summary
                for st in [s for s in self.plan() if s.kind == "synthesis"]:
                    if not execute(st):
                        return summary
            if only in (None, "comprehension"):
                ready, why = self.transcript_ready()
                if not ready:
                    summary["status"] = "blocked"
                    summary["messages"].append(why)
                    return summary
                comp = next(s for s in self.plan() if s.kind == "comprehension")
                if comp.status == "complete":
                    summary["reused"].append("comprehension")
                else:
                    self.log("comprehension: running (pass 9)")
                    outcome = self.run_comprehension(runner, run_id)
                    summary["ran"].append({"stage": "comprehension", "outcome": outcome})
                    if outcome == "paused":
                        summary["status"] = "paused"
                        return summary
        except BudgetExceeded as exc:
            summary["status"] = "budget_exhausted"
            summary["messages"].append(str(exc))
        except LearningBlocked as exc:
            summary["status"] = "blocked"
            summary["messages"].append(str(exc))
        finally:
            summary["calls"] = runner.calls_in_run(run_id)
        self.coverage_report(persist=True)
        state = self.status()
        summary["learning_complete"] = state["learning_complete"]
        summary["incomplete_because"] = state["incomplete_because"]
        if summary["status"] == "complete" and not state["learning_complete"]:
            summary["status"] = "incomplete"
        return summary

    def status(self) -> dict:
        with self._view():                            # logically read-only (ADR-025)
            return self._status()

    def _status(self) -> dict:
        stages = self._plan()
        report = self._coverage()
        reasons = []
        for st in stages:
            if st.status != "complete":
                reasons.append(f"{st.key}: {st.status}" + (f" ({st.note})" if st.note else ""))
        if report["critical_gaps"] and self.cfg.get("learning", "require_critical_coverage"):
            reasons.append(f"{len(report['critical_gaps'])} CRITICAL frame(s) not inspected")
        counts = {r["validation_status"]: r["n"] for r in self.store.query(
            "SELECT validation_status, COUNT(*) AS n FROM knowledge_records WHERE episode_id=? GROUP BY validation_status",
            (self.episode_id,))}
        plan = self.active_plan()
        notices = []
        if self.stored_domain is None:
            notices.append(f"domain not recorded yet: the next supervised run records '{self.domain}' "
                           f"({self.domain_origin})")
        record = self.coverage_record_state(report)
        if record["state"] != "current":
            notices.append(f"persisted coverage record is {record['state']} ({record['differing']} frame(s) differ); "
                           f"views do not refresh it: `uvle knowledge validate` or the next run does")
        return {"notices": notices, "episode": self.episode_id, "domain": self.domain, "domain_origin": self.domain_origin,
                "domain_recorded": self.stored_domain is not None,
                "coverage_record": record,
                "plan": {"id": plan["id"], "revision": plan["revision"], "origin": plan["origin"],
                         "created_at": plan["created_at"], "recorded": not plan.get("_proposed", False)},
                "transcript": {"revision": self.revision.revision if self.revision else None,
                               "review_state": self.revision.review_state if self.revision else None},
                "stages": [{"key": s.key, "kind": s.kind, "passes": s.passes, "status": s.status, "note": s.note,
                            "depends_on_transcript": s.depends_on_transcript} for s in stages],
                "coverage": {"totals": report["totals"], "critical_total": report["critical_total"],
                             "critical_gaps": len(report["critical_gaps"]), "access_verified": report["access_verified"],
                             "frames_supporting_knowledge": report["frames_supporting_knowledge"]},
                "knowledge": counts, "estimate": self.estimate(stages),
                "learning_complete": not reasons, "incomplete_because": reasons}
