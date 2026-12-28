"""Multi-pass learning engine (V0.3): checkpointed, resumable, supervised, transcript-revision aware.

Stages (each persisted in ``learning_stages`` with an input fingerprint):

  visual:gNN       passes 2-3  chronological frame groups, frames only (no transcript)
  visual:xHASH     passes 2-3  follow-up for CRITICAL frames still uninspected, smaller groups, plus
                               frames produced by validated reinspection requests
  synthesis:sNN    passes 1,4-8 one manifest segment: verified transcript + accepted observations
  comprehension    pass 9      answers synthetic cases from the knowledge records only

A completed stage is reused only if its fingerprint still matches; a mismatch (e.g. a new transcript
revision) makes it ``stale`` and it reruns. Visual stages do not depend on the transcript, so a
transcript revision never reruns them. Every call goes through :class:`ClaudeCodeRunner` (budget,
preflight, ledger). A usage limit pauses; ``uvle learn resume`` continues from the last checkpoint.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from ..ai.pilot import escape_for_prompt
from ..ai.runner import BudgetExceeded, CallResult, ClaudeCodeRunner
from ..orchestration.pipeline import Pipeline
from ..orchestration.store import now
from ..transcript import revisions as rv
from ..util.hashing import fingerprint
from ..util.redact import redact
from ..visual.reinspect import Reinspector, RequestError
from ..workspace import Workspace
from . import comprehension, coverage, prompts
from .records import (ANSWERS_PROMPT_VERSION, ANSWERS_SCHEMA, KNOWLEDGE_SCHEMA_VERSION, SYNTHESIS_PROMPT_VERSION,
                      SYNTHESIS_SCHEMA, VISUAL_PROMPT_VERSION, VISUAL_SCHEMA)
from .validate import evidence_index, validate_synthesis, validate_visual

FOLLOWUP_GROUP = 6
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


def _task_dir_name(episode_id: str, key: str, fp: str) -> str:
    return f"learn-{episode_id[4:]}-{key.replace(':', '-')}-{fp[:8]}"


class LearningEngine:
    def __init__(self, ws: Workspace, episode_id: str, *, domain: str | None = None,
                 log: Callable[[str], None] = lambda _m: None):
        self.ws, self.store, self.episode_id, self.log = ws, ws.store, episode_id, log
        self.short = episode_id[4:]
        active = ws.config.get("domain", "active")
        self.domain = domain or ("general" if active == "none" else active)
        self.cfg = ws.config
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
        self.revision = rv.current_revision(self.store, self.episode_id)

    def transcript_ready(self) -> tuple[bool, str]:
        rev = self.revision
        if rev is None:
            return False, "the episode has no transcript revision"
        mt = self.manifest.get("transcript", {})
        if mt.get("revision") != rev.revision or mt.get("revision_sha256") != rev.sha256:
            return False, "the evidence manifest was built from another transcript revision: run `uvle preprocess`"
        if self.cfg.get("learning", "require_human_verified_transcript") and rev.review_state != "HUMAN_VERIFIED":
            return False, (f"transcript revision {rev.revision} is {rev.review_state}; transcript-dependent passes "
                           f"need HUMAN_VERIFIED (`uvle transcript verify ... --revision {rev.revision} --yes` after "
                           f"you have reviewed it)")
        return True, ""

    # -- planning ----------------------------------------------------------------------------------
    def _frame_entry(self, fid: str) -> dict:
        f = self.frames[fid]
        imp, why = self.importance.get(fid, ("CONTEXTUAL", "unknown"))
        src = f["path"] if self.cfg.get("ai", "task_image") == "original" else (f.get("preview_path") or f["path"])
        return {"id": fid, "time_s": round(f["ms"] / 1000, 3), "file": f"frames/{fid}{Path(src).suffix}", "_src": src,
                "_sha": f["sha256"] if src == f["path"] else f.get("preview_sha256"), "importance": imp,
                "importance_reason": why, "selected_because": f.get("reasons", []),
                "previous_frame": f.get("previous_frame"), "next_frame": f.get("next_frame"),
                "width": f.get("width"), "height": f.get("height")}

    def visual_groups(self) -> list[list[str]]:
        limit = self.cfg.get("learning", "visual_group_max_frames")
        groups: list[list[str]] = []
        for seg in self.manifest["segments"]:
            ids = [fid for fid in seg["frame_ids"] if self.importance.get(fid, ("",))[0] != "REDUNDANT"]
            ids.sort(key=lambda i: self.frames[i]["ms"])
            if not ids:
                continue
            n = -(-len(ids) // limit)
            size = -(-len(ids) // n)                  # balanced chronological chunks
            groups += [ids[i:i + size] for i in range(0, len(ids), size)]
        return groups

    def _visual_fp(self, frame_ids: list[str]) -> str:
        entries = [self._frame_entry(f) for f in frame_ids]
        return fingerprint({"prompt": VISUAL_PROMPT_VERSION, "schema": fingerprint(VISUAL_SCHEMA),
                            "frames": [(e["id"], e["_sha"], e["importance"]) for e in entries],
                            "min_chars": self.cfg.get("learning", "min_observation_chars")})

    def plan(self) -> list[Stage]:
        stages = []
        for n, group in enumerate(self.visual_groups(), 1):
            stages.append(Stage(f"visual:g{n:02d}", "visual", "2,3", False, self._visual_fp(group),
                                {"frame_ids": group}))
        for row in self.store.query("SELECT stage_key, detail_json FROM learning_stages WHERE episode_id=? AND "
                                    "stage_key LIKE 'visual:x%' ORDER BY stage_key", (self.episode_id,)):
            ids = [f for f in json.loads(row["detail_json"]).get("frame_ids", []) if f in self.frames]
            if ids:
                stages.append(Stage(row["stage_key"], "visual", "2,3", False, self._visual_fp(ids), {"frame_ids": ids,
                                                                                                    "followup": True}))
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
            if st.status != "blocked":
                st.status, st.note = self._stored_status(st)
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
                    header: str) -> tuple[str, Path, str]:
        task_id = _task_dir_name(self.episode_id, key, fp)
        task_dir = self.ws.path("ai", "tasks", task_id)
        (task_dir / "frames").mkdir(parents=True, exist_ok=True)
        for entry in files:
            target = task_dir / entry["file"]
            if not target.is_file():
                shutil.copyfile(self.ws.resolve(entry["_src"]), target)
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
        """Latest accepted observation per frame from complete visual stages (follow-ups win)."""
        result: dict[str, dict] = {}
        rows = self.store.query("SELECT stage_key, result_path, detail_json FROM learning_stages WHERE episode_id=? AND "
                                "stage_key LIKE 'visual:%' AND status='complete' ORDER BY "
                                "CASE WHEN stage_key LIKE 'visual:x%' THEN 1 ELSE 0 END, stage_key", (self.episode_id,))
        for row in rows:
            validation = self._load(row["result_path"], "validation.json")
            for obs in (validation or {}).get("accepted", []):
                if obs["frame_id"] in self.frames:
                    result[obs["frame_id"]] = obs | {"stage_key": row["stage_key"]}
        return result

    def _load(self, result_path: str | None, name: str) -> dict | None:
        if not result_path:
            return None
        path = self.ws.resolve(result_path).parent / name
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None

    def _segment_inputs(self, seg: dict) -> tuple[list[dict], list[dict], list[dict]]:
        cues = [c for c in self.manifest["cues"] if c["id"] in set(seg["cue_ids"])]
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
        fp = fingerprint({"prompt": SYNTHESIS_PROMPT_VERSION, "schema": fingerprint(SYNTHESIS_SCHEMA),
                          "revision": [rev.id, rev.sha256], "cues": [(c["id"], c["text"]) for c in cues],
                          "observations": obs, "files": [(f["id"], f["_sha"]) for f in files], "domain": self.domain})
        return fp, {"segment": seg["seq"]}

    def synthesis_package(self, st: Stage) -> tuple[str, Path, str, dict]:
        seg = next(s for s in self.manifest["segments"] if s["seq"] == st.payload["segment"])
        cues, obs, files = self._segment_inputs(seg)
        rev = self.revision
        package = {"episode": self._episode_block(),
                   "segment": {"id": seg["id"], "seq": seg["seq"], "start_s": seg["start_ms"] / 1000,
                               "end_s": seg["end_ms"] / 1000},
                   "transcript": {"revision": rev.revision, "review_state": rev.review_state,
                                  "note": "Human-verified by the user. Never corrected, paraphrased or translated by "
                                          "UVLE or by you."},
                   "cues": [{"id": c["id"], "start_s": c["start_ms"] / 1000, "end_s": c["end_ms"] / 1000,
                             "text": c["text"]} for c in cues],
                   "visual_observations": obs,
                   "frames_without_observation": [f for f in seg["frame_ids"] if f not in {o["frame_id"] for o in obs}]}
        task_id, task_dir, prompt = self._write_task(st.key, st.fingerprint, package, files, prompts.SYNTHESIS,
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
                 "files_read": call.files_read, "tool_uses": call.tool_uses}, indent=1, default=str), encoding="utf-8")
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
    def run_visual(self, st: Stage, runner: ClaudeCodeRunner, run_id: int) -> str:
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
        return "complete"

    def run_synthesis(self, st: Stage, runner: ClaudeCodeRunner, run_id: int) -> str:
        task_id, task_dir, prompt, index = self.synthesis_package(st)
        call, status = self._call(runner, run_id, st.key, task_id, task_dir, prompt, SYNTHESIS_SCHEMA,
                                  "learn_synthesis", st.fingerprint, SYNTHESIS_PROMPT_VERSION, True)
        if status != "complete":
            self._set_stage(st.key, "synthesis", status, st.fingerprint, True,
                            detail={"outcome": call.outcome, "error": call.message[:300]})
            return status
        (task_dir / "index.json").write_text(json.dumps(index, ensure_ascii=False, indent=1), "utf-8")
        validation = validate_synthesis(call.structured, index, self.short)
        (task_dir / "validation.json").write_text(json.dumps(validation, ensure_ascii=False, indent=1), "utf-8")
        self._set_stage(st.key, "synthesis", "complete", st.fingerprint, True,
                        result_path=self.ws.relative(task_dir / "result.json"),
                        detail={"outcome": call.outcome, "counts": validation["counts"], "files_read": call.files_read,
                                "reinspection_requests": call.structured.get("reinspection_requests", [])})
        self.persist_knowledge(st.key, call.structured, validation, index, task_id)
        return "complete"

    # -- knowledge persistence ---------------------------------------------------------------------------
    def knowledge_id(self, key: str, rec: dict) -> str:
        return "KNW-{}-{}".format(self.short, fingerprint({"revision": self.revision.id if self.revision else None,
                                                           "stage": key, "kind": rec["kind"],
                                                           "statement": " ".join(rec["statement"].split()).casefold(),
                                                           "evidence": sorted(rec["evidence_ids"])})[:10])

    def persist_knowledge(self, key: str, output: dict, validation: dict, index: dict, task_id: str) -> list[str]:
        rev = self.revision
        local_to_id = {r["local_id"]: self.knowledge_id(key, r) for r in output.get("records", [])}
        stamp, ids = now(), []
        with self.store.transaction():
            for rec, v in zip(output.get("records", []), validation["records"]):
                kid = local_to_id[rec["local_id"]]
                ids.append(kid)
                deps = [local_to_id.get(d, d) for d in rec.get("depends_on", []) or []]
                status = v["status"]
                full = {"schema": KNOWLEDGE_SCHEMA_VERSION, "knowledge_id": kid, "domain": self.domain,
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
                                    "prompt": SYNTHESIS_PROMPT_VERSION}}
                previous = self.store.one("SELECT validation_status FROM knowledge_records WHERE id=?", (kid,))
                self.store.conn.execute(
                    "INSERT INTO knowledge_records(id, episode_id, kind, domain, claim_class, statement, "
                    "source_video_sha256, transcript_revision_id, stage_key, record_json, validation_status, "
                    "validation_json, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(id) DO UPDATE SET record_json=excluded.record_json, "
                    "validation_status=excluded.validation_status, validation_json=excluded.validation_json, "
                    "updated_at=excluded.updated_at",
                    (kid, self.episode_id, rec["kind"], self.domain, rec["claim_class"], rec["statement"],
                     self.episode["sha256"], rev.id, key, json.dumps(full, ensure_ascii=False), status,
                     json.dumps(v, ensure_ascii=False), stamp, stamp))
                self.store.conn.execute("DELETE FROM knowledge_evidence WHERE knowledge_id=?", (kid,))
                for eid in sorted(set(rec["evidence_ids"])):
                    self.store.conn.execute("INSERT INTO knowledge_evidence VALUES (?,?)", (kid, eid))
                if previous is None or previous["validation_status"] != status:
                    self._history(kid, previous["validation_status"] if previous else None, status,
                                  "deterministic validation" + (f": {'; '.join(v['reasons'])}" if v["reasons"] else ""))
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
            validation = validate_synthesis(output, index, self.short)
            (task_dir / "validation.json").write_text(json.dumps(validation, ensure_ascii=False, indent=1), "utf-8")
            self.persist_knowledge(row["stage_key"], output, validation, index, row["task_id"])
            for k, v in validation["counts"].items():
                counts[k] = counts.get(k, 0) + v
        return counts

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

    def _comprehension_fp(self) -> tuple[str, list[dict], list[dict]]:
        knowledge = self.active_knowledge()
        cases = self.cases()
        fp = fingerprint({"prompt": ANSWERS_PROMPT_VERSION, "schema": fingerprint(ANSWERS_SCHEMA),
                          "knowledge": [(k["id"], fingerprint(k["record"])) for k in knowledge],
                          "cases": [(c["case_id"], c["question"]) for c in cases]})
        return fp, knowledge, cases

    def run_comprehension(self, runner: ClaudeCodeRunner, run_id: int) -> str:
        fp, knowledge, cases = self._comprehension_fp()
        if not knowledge:
            raise LearningBlocked("no supported knowledge records for the current transcript revision")
        kb = [{"id": k["id"], "kind": k["kind"], "statement": k["record"]["statement"],
               "explanation": k["record"].get("explanation", ""),
               **{f: k["record"][f] for f in ("condition", "consequence", "term") if k["record"].get(f)},
               **({"steps": [s["action"] for s in k["record"]["steps"]]} if k["record"].get("steps") else {}),
               **({"numeric": {f: v for f, v in k["record"]["numeric"].items() if f != "inputs"}}
                  if k["record"].get("numeric") else {}),
               "uncertainty": k["record"].get("uncertainty", "")} for k in knowledge]
        package = {"episode": self._episode_block(), "knowledge_records": kb,
                   "cases": [{"case_id": c["case_id"], "question": c["question"]} for c in cases]}
        task_id, task_dir, prompt = self._write_task("comprehension", fp, package, [], prompts.ANSWERS,
                                                     "Answer every case.")
        (task_dir / "cases.json").write_text(json.dumps(cases, ensure_ascii=False, indent=1), "utf-8")
        call, status = self._call(runner, run_id, "comprehension", task_id, task_dir, prompt, ANSWERS_SCHEMA,
                                  "learn_comprehension", fp, ANSWERS_PROMPT_VERSION, True)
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
                        detail={"counts": graded["counts"], "cases": len(cases), "auto_graded": graded["auto_graded"],
                                "auto_passed": graded["auto_passed"], "files_read": call.files_read})
        return "complete"

    # -- coverage ------------------------------------------------------------------------------------------
    def coverage_report(self) -> dict:
        stages = []
        for row in self.store.query("SELECT * FROM learning_stages WHERE episode_id=? AND stage_key LIKE 'visual:%' "
                                    "AND status='complete'", (self.episode_id,)):
            detail = json.loads(row["detail_json"])
            validation = self._load(row["result_path"], "validation.json") or {}
            stages.append({"stage_key": row["stage_key"], "supplied": detail.get("supplied", {}),
                           "files_read": detail.get("files_read"), "frames_viewed": detail.get("frames_viewed", []),
                           "accepted": validation.get("accepted", [])})
        knowledge = []
        for r in self.store.query("SELECT id, validation_status FROM knowledge_records WHERE episode_id=? AND "
                                  "transcript_revision_id=?", (self.episode_id, self.revision.id if self.revision else -1)):
            ev = [e["evidence_id"] for e in self.store.query("SELECT evidence_id FROM knowledge_evidence WHERE "
                                                             "knowledge_id=?", (r["id"],))]
            knowledge.append({"id": r["id"], "evidence_ids": ev, "status": r["validation_status"]})
        report = coverage.compute(self.importance, stages, knowledge, self.cfg.get("learning", "min_observation_chars"))
        coverage.persist(self.store, self.episode_id, report)
        return report

    # -- follow-ups ----------------------------------------------------------------------------------------
    def execute_reinspection(self, limit: int = 10) -> list[str]:
        """Run validated reinspection requests from complete visual stages once each; return new frame IDs."""
        done = {r["requested_by"] for r in self.store.query("SELECT DISTINCT requested_by FROM reinspection_requests "
                                                            "WHERE episode_id=?", (self.episode_id,))}
        new: list[str] = []
        executed = 0
        for row in self.store.query("SELECT stage_key, task_id, detail_json FROM learning_stages WHERE episode_id=? AND "
                                    "stage_key LIKE 'visual:%' AND status='complete' ORDER BY stage_key",
                                    (self.episode_id,)):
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
        gaps = [f for f in report["critical_gaps"] if f in self.frames]
        wanted = sorted(set(gaps) | {f for f in extra_frames if f in self.frames}, key=lambda i: self.frames[i]["ms"])
        stages = []
        for i in range(0, len(wanted), FOLLOWUP_GROUP):
            ids = wanted[i:i + FOLLOWUP_GROUP]
            fp = self._visual_fp(ids)
            key = f"visual:x{fingerprint(ids)[:6]}"
            st = Stage(key, "visual", "2,3", False, fp, {"frame_ids": ids, "followup": True})
            st.status, st.note = self._stored_status(st)
            if st.status != "complete":
                self._set_stage(key, "visual", "pending", fp, False, detail={"frame_ids": ids})
                stages.append(st)
        return stages

    # -- orchestration ---------------------------------------------------------------------------------------
    def run(self, runner: ClaudeCodeRunner, run_id: int, *, only: str | None = None) -> dict:
        summary: dict[str, Any] = {"ran": [], "reused": [], "status": "complete", "messages": []}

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
            if only in (None, "visual"):
                for st in [s for s in self.plan() if s.kind == "visual"]:
                    if not execute(st):
                        return summary
                followups_used = 0
                new_frames = self.execute_reinspection()
                report = self.coverage_report()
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
        state = self.status()
        summary["learning_complete"] = state["learning_complete"]
        summary["incomplete_because"] = state["incomplete_because"]
        if summary["status"] == "complete" and not state["learning_complete"]:
            summary["status"] = "incomplete"
        return summary

    def status(self) -> dict:
        stages = self.plan()
        report = self.coverage_report()
        reasons = []
        for st in stages:
            if st.status != "complete":
                reasons.append(f"{st.key}: {st.status}" + (f" ({st.note})" if st.note else ""))
        for row in self.store.query("SELECT stage_key, status FROM learning_stages WHERE episode_id=? AND "
                                    "stage_key LIKE 'visual:x%' AND status<>'complete'", (self.episode_id,)):
            if not any(s.key == row["stage_key"] for s in stages):
                reasons.append(f"{row['stage_key']}: {row['status']}")
        if report["critical_gaps"] and self.cfg.get("learning", "require_critical_coverage"):
            reasons.append(f"{len(report['critical_gaps'])} CRITICAL frame(s) not inspected")
        counts = {r["validation_status"]: r["n"] for r in self.store.query(
            "SELECT validation_status, COUNT(*) AS n FROM knowledge_records WHERE episode_id=? GROUP BY validation_status",
            (self.episode_id,))}
        return {"episode": self.episode_id, "domain": self.domain,
                "transcript": {"revision": self.revision.revision if self.revision else None,
                               "review_state": self.revision.review_state if self.revision else None},
                "stages": [{"key": s.key, "kind": s.kind, "passes": s.passes, "status": s.status, "note": s.note,
                            "depends_on_transcript": s.depends_on_transcript} for s in stages],
                "coverage": {"totals": report["totals"], "critical_total": report["critical_total"],
                             "critical_gaps": len(report["critical_gaps"]), "access_verified": report["access_verified"],
                             "frames_supporting_knowledge": report["frames_supporting_knowledge"]},
                "knowledge": counts, "estimate": self.estimate(stages),
                "learning_complete": not reasons, "incomplete_because": reasons}
