"""Session-aware runner (V0.3.2): every model call of a session passes through :meth:`SessionRunner.call`.

The learning engine is unchanged: it receives this object in place of a :class:`ClaudeCodeRunner`. Before each call
the runner re-reads the session (cancellation by another command, expiry, a recorded security stop), classifies the
call (task, validator retry, reinspection follow-up), checks that its operation type is approved, and reserves budget
atomically. The reservation is marked *attempted* in its own committed transaction immediately before the CLI starts,
so a crash during the call leaves evidence of an unknown outcome rather than nothing. After the call it records the
outcome, the reported usage per token category, the AI wall time and the bytes of the task package, links the
``ai_calls`` row to the session, and stops the session on a security signal (a permission denial or a read outside
the task directory).
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from ..ai.runner import BudgetExceeded, CallResult, ClaudeCodeRunner
from ..orchestration.store import ProjectStore
from . import budget
from .budget import SessionStop

_FOLLOWUP_MARKERS = ("-visual-x",)


def _dir_bytes(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.stat(os.path.join(root, name)).st_size
            except OSError:
                pass
    return total


def operation_of(task_id: str) -> str:
    if any(m in task_id for m in _FOLLOWUP_MARKERS):
        return "followup"
    for op in ("visual", "synthesis", "comprehension"):
        if f"-{op}-" in task_id or task_id.endswith(f"-{op}"):
            return op
    return "unknown"


class SessionRunner:
    def __init__(self, inner: ClaudeCodeRunner, store: ProjectStore, session: dict, episode_id: str, margin: float):
        self.inner, self.store, self.session, self.episode_id, self.margin = inner, store, session, episode_id, margin
        self.security: list[str] = []
        self.stop: SessionStop | None = None
        self.usage_limit = False
        self.calls_made = 0

    def __getattr__(self, name: str) -> Any:          # calls_in_run, max_calls, preflight, ...
        return getattr(self.inner, name)

    def _check_session(self) -> None:
        row = self.store.one("SELECT state, expires_at FROM learning_sessions WHERE id=?", (self.session["id"],))
        from .model import is_expired
        if row["state"] != "RUNNING":
            raise SessionStop("state", f"session is {row['state']}")
        if is_expired({"manifest": {"expires_at": row["expires_at"]}}):
            raise SessionStop("expired", "the session expired")
        if self.security:
            raise SessionStop("security", "a security signal stopped the session")

    def call(self, *, task_id: str, run_id: int, prompt: str, schema: dict, cwd: Path,
             stream: bool = False) -> CallResult:
        try:
            self._check_session()
            op = operation_of(task_id)
            ops = self.session["manifest"]["operations"]
            if op not in ops:
                raise SessionStop("operation", f"operation {op!r} is not approved for this session "
                                               f"(approved: {', '.join(ops)})")
            b = self.session["manifest"]["budgets"]
            if budget.usage(self.store, self.session["id"], b)["remaining"]["calls"] <= 0:
                raise SessionStop("calls", f"session call budget exhausted ({b['calls']})")
            if self.inner.calls_in_run(run_id) >= self.inner.max_calls:
                raise SessionStop("run_cap", f"per-run call cap reached for this episode "
                                             f"({self.inner.max_calls}; ai.max_calls_per_run or the session's "
                                             f"remaining calls)")
            prior = self.store.one("SELECT COUNT(*) FROM session_invocations WHERE session_id=? AND task_id=? AND "
                                   "state<>'released'", (self.session["id"], task_id))[0]
            purpose = "retry" if prior else ("reinspection" if op == "followup" else "task")
            est = budget.estimate(self.store, op, self.margin)
            inv = budget.reserve(self.store, self.session["id"], self.session["manifest"]["budgets"],
                                 episode_id=self.episode_id, task_id=task_id, purpose=purpose, estimate_=est)
        except SessionStop as exc:
            self.stop = exc
            raise
        budget.mark(self.store, inv, "attempted")
        try:
            result = self.inner.call(task_id=task_id, run_id=run_id, prompt=prompt, schema=schema, cwd=cwd,
                                     stream=stream)
        except BudgetExceeded:
            # The inner runner refused before starting a process: nothing was consumed.
            budget.mark(self.store, inv, "released")
            raise
        except BaseException:
            # Ctrl+C or an unexpected error while the CLI may have been running: the outcome is unknown.
            budget.mark(self.store, inv, "unknown")
            raise
        call_row = self.store.one("SELECT id, duration_ms FROM ai_calls WHERE task_id=? ORDER BY id DESC LIMIT 1",
                                  (task_id,))
        with self.store.transaction():
            if call_row is not None:
                self.store.conn.execute("UPDATE ai_calls SET learning_session_id=?, session_invocation_id=? WHERE id=?",
                                        (self.session["id"], inv, call_row["id"]))
        reported = (result.usage or {}).get("usage") or {}
        budget.mark(self.store, inv, "completed" if result.outcome == "complete" else "failed",
                    ai_call_id=call_row["id"] if call_row else None, outcome=result.outcome,
                    usage_json={k: int(reported.get(k) or 0) for k in budget.TOKEN_CATEGORIES},
                    wall_ms=(call_row["duration_ms"] if call_row and call_row["duration_ms"] is not None else 0),
                    disk_bytes=_dir_bytes(Path(cwd)))
        self.calls_made += 1
        if result.outcome == "usage_limit":
            self.usage_limit = True
        if result.permission_denials:
            self.security.append(f"{task_id}: permission denial")
        if any(str(p).startswith("outside:") for p in (result.files_read or [])):
            self.security.append(f"{task_id}: read outside the task directory")
        return result
