"""Claude Code runner: the only AI interface (ADR-003, ADR-013).

* Unmodified ``claude`` CLI, headless (``-p``), under the operator's claude.ai subscription login.
* Preflight refuses to run if API-key/provider variables are set or the login is not ``claude.ai``.
* Tools: ``Read`` only, ``--restricted`` (no code-running tools, file tools confined to the task dir),
  ``--safe-mode`` (no CLAUDE.md, skills, plugins, hooks, MCP), ``--strict-mcp-config``,
  ``--permission-prompts none`` (anything that would prompt is denied), no session persistence.
* ``--bare`` is never used (it ignores the subscription and requires an API key).
* Hard call budget per run, enforced from the ledger before every invocation.
* Usage limits, auth failures, timeouts and invalid output are classified and recorded; a usage
  limit pauses the work (nothing is retried in a loop, no fallback to API billing).
* Credentials are never read or stored; only non-identifying auth fields are inspected.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from ..orchestration.store import ProjectStore, now
from ..util.proc import ProcessError, ProcessTimeout, ProcResult, run
from ..util.redact import redact
from .jsonschema_lite import check_schema, validate
from .provenance import call_fields

BLOCKED_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX",
               "CLAUDE_CODE_USE_FOUNDRY", "ANTHROPIC_BASE_URL")
# Variables removed from the child environment (nesting markers of an enclosing Claude Code session).
STRIP_ENV = ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SSE_PORT")
USAGE_LIMIT = re.compile(r"usage limit|rate limit|rate_limit|limit reached|limit will reset|resets? at|"
                         r"out of (?:extra )?usage|5-hour limit|weekly limit|overloaded", re.I)
AUTH_ERROR = re.compile(r"not logged in|please run /login|authentication|invalid api key|oauth", re.I)



# Claude Code delivers ``--json-schema`` output through its own built-in ``StructuredOutput`` tool call. It is
# the CLI's output channel, not a file, shell or network tool, and ``--tools Read`` does not remove it (ADR-022).
OUTPUT_CHANNEL_TOOLS = frozenset({"StructuredOutput"})
ALLOWED_MODEL_TOOLS = frozenset({"Read"}) | OUTPUT_CHANNEL_TOOLS

class AIPolicyError(RuntimeError):
    """Refused for policy reasons (billing, auth, budget, supervision)."""


class BudgetExceeded(AIPolicyError):
    pass


class AIBusy(BudgetExceeded):
    """Another process is making model calls in this workspace. Raised before anything is recorded or started."""


@dataclass
class CallResult:
    outcome: str                         # complete | invalid_output | usage_limit | auth_error | timeout | error
    structured: dict | None = None
    schema_errors: list[str] = field(default_factory=list)
    session_id: str | None = None
    is_error: bool | None = None
    exit_code: int | None = None
    message: str = ""
    usage: dict[str, Any] = field(default_factory=dict)
    permission_denials: list[Any] = field(default_factory=list)
    raw_stdout: str = ""
    # stream mode only: files the model actually opened with Read (task-relative POSIX paths), from tool-use events
    files_read: list[str] | None = None
    tool_uses: dict[str, int] = field(default_factory=dict)
    # stream mode only: tool requests grouped by assistant message, in stream order (V0.3.1 instrumentation).
    # Several tool_use blocks in one assistant message are *requests issued together*; whether the CLI then executed
    # them concurrently is not observable from its output and is never inferred.
    tool_groups: list[dict] | None = None


Runner = Callable[..., ProcResult]


@dataclass
class ClaudeCodeRunner:
    store: ProjectStore
    executable: str = "claude"
    timeout: float = 900
    model: str = ""
    max_calls: int = 25
    env: dict[str, str] | None = None
    run_fn: Runner = run
    lock_path: Path | None = None

    def __post_init__(self) -> None:
        self.env = dict(os.environ) if self.env is None else dict(self.env)
        if self.lock_path is None and isinstance(getattr(self.store, "path", None), Path):
            from ..util.filelock import ai_lock_path
            self.lock_path = ai_lock_path(self.store.path)

    # -- policy --------------------------------------------------------------
    def preflight(self) -> dict:
        import shutil
        resolved = shutil.which(self.executable)
        if not resolved:
            raise AIPolicyError(f"Claude Code executable {self.executable!r} not found")
        if Path(resolved).suffix.lower() in (".cmd", ".bat", ".ps1"):
            raise AIPolicyError("Claude Code resolves to a shell shim; UVLE requires the native executable so "
                                "arguments are passed without shell interpretation")
        self.executable = resolved
        present = [name for name in BLOCKED_ENV if self.env.get(name)]
        if present:
            raise AIPolicyError(f"refusing to run: {', '.join(present)} set (would bypass the subscription login); "
                                "unset it. Values are not shown.")
        try:
            result = self.run_fn([self.executable, "auth", "status"], timeout=60, env=self._child_env())
        except ProcessError as exc:
            raise AIPolicyError(f"cannot run Claude Code: {exc}") from exc
        try:
            status = json.loads(result.stdout.decode("utf-8", errors="replace"))
        except json.JSONDecodeError as exc:
            raise AIPolicyError("could not read `claude auth status`") from exc
        if status.get("loggedIn") is not True:
            raise AIPolicyError("Claude Code is not logged in (`claude auth login`)")
        if status.get("authMethod") != "claude.ai":
            raise AIPolicyError(f"auth method {status.get('authMethod')!r} is not the claude.ai subscription login")
        return {"authMethod": status.get("authMethod"), "subscriptionType": status.get("subscriptionType")}

    def calls_in_run(self, run_id: int) -> int:
        return self.store.one("SELECT COUNT(*) FROM ai_calls WHERE run_id=?", (run_id,))[0]

    def _child_env(self) -> dict[str, str]:
        env = {k: v for k, v in (self.env or {}).items() if k not in STRIP_ENV and k not in BLOCKED_ENV}
        return env

    def command(self, schema: dict, stream: bool = False) -> list[str]:
        # stream-json (+ --verbose, required by -p) adds per-message events, so tool use can be audited.
        output = ["--output-format", "stream-json", "--verbose"] if stream else ["--output-format", "json"]
        args = [self.executable, "-p", *output,
                "--json-schema", json.dumps(schema, separators=(",", ":")),
                "--tools", "Read", "--restricted", "--safe-mode", "--strict-mcp-config",
                "--permission-prompts", "none", "--no-session-persistence", "--disable-slash-commands"]
        if self.model:
            args += ["--model", self.model]
        return args

    # -- invocation -------------------------------------------------------------
    def call(self, *, task_id: str, run_id: int, prompt: str, schema: dict, cwd: Path,
             stream: bool = False) -> CallResult:
        check_schema(schema)
        used = self.calls_in_run(run_id)
        if used >= self.max_calls:
            raise BudgetExceeded(f"AI call budget exhausted for this run ({used}/{self.max_calls})")
        if self.lock_path is None:
            return self._call(task_id=task_id, run_id=run_id, prompt=prompt, schema=schema, cwd=cwd, stream=stream)
        from ..util.filelock import LockHeld, held
        hold = held(self.lock_path)
        try:
            hold.__enter__()
        except LockHeld as exc:
            raise AIBusy("another UVLE process is making model calls in this workspace; live AI is sequential, so "
                         "this call was not started") from exc
        try:
            return self._call(task_id=task_id, run_id=run_id, prompt=prompt, schema=schema, cwd=cwd, stream=stream)
        finally:
            hold.__exit__(None, None, None)

    def _call(self, *, task_id: str, run_id: int, prompt: str, schema: dict, cwd: Path, stream: bool) -> CallResult:
        with self.store.transaction():
            cur = self.store.conn.execute("INSERT INTO ai_calls(task_id, run_id, started_at, outcome) VALUES (?,?,?,?)",
                                          (task_id, run_id, now(), "running"))
        call_id = cur.lastrowid
        try:
            proc = self.run_fn(self.command(schema, stream), timeout=self.timeout, input_bytes=prompt.encode("utf-8"),
                               cwd=str(cwd), env=self._child_env())
            result = self.classify_stream(proc, schema, cwd) if stream else self.classify(proc, schema)
            duration = round(proc.stats.wall_seconds * 1000)
        except ProcessTimeout as exc:
            result, duration = CallResult("timeout", message=str(exc)), round(self.timeout * 1000)
        except ProcessError as exc:
            result, duration = CallResult("error", message=str(exc)), None
        result.message = redact(result.message)
        result.raw_stdout = ""          # never persisted; structured output is kept separately
        with self.store.transaction():
            self.store.conn.execute(
                "UPDATE ai_calls SET finished_at=?, duration_ms=?, exit_code=?, is_error=?, outcome=?, session_id=?, "
                "usage_json=? WHERE id=?",
                (now(), duration, result.exit_code, None if result.is_error is None else int(result.is_error),
                 result.outcome, result.session_id,
                 json.dumps({"usage": result.usage, **call_fields(self.model, result.usage),
                             "permission_denials": result.permission_denials,
                             "message": result.message[:500], "files_read": result.files_read,
                             "tool_uses": result.tool_uses, "tool_groups": result.tool_groups}, default=str), call_id))
        return result

    @classmethod
    def classify_stream(cls, proc: ProcResult, schema: dict, cwd: Path) -> CallResult:
        """Parse ``stream-json`` (one JSON event per line): the final ``result`` event is classified like
        ``json`` output; ``tool_use`` blocks give the files actually opened. Unparseable lines are ignored."""
        text = proc.stdout.decode("utf-8", errors="replace")
        events = []
        for line in text.splitlines():
            line = line.strip()
            if line.startswith("{"):
                try:
                    events.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        final = next((e for e in reversed(events) if isinstance(e, dict) and e.get("type") == "result"), None)
        if final is None:
            fake = ProcResult(proc.returncode, b"not-json", proc.stderr, proc.stats)
            result = cls.classify(fake, schema)
            result.message = result.message.replace("stdout was not JSON", "no result event in stream")
            result.files_read, result.raw_stdout = [], text
            return result
        result = cls.classify(ProcResult(proc.returncode, json.dumps(final).encode("utf-8"), proc.stderr, proc.stats),
                              schema)
        files: list[str] = []
        tools: dict[str, int] = {}
        groups: dict[str, list[str]] = {}         # assistant message id -> tool names, insertion = stream order
        base = Path(cwd).resolve()
        for n, event in enumerate(events):
            message = event.get("message") if isinstance(event, dict) else None
            content = message.get("content") if isinstance(message, dict) else None
            if event.get("type") != "assistant" or not isinstance(content, list):
                continue
            # The CLI may emit one event per content block of the same message; group by message id.
            mid = str(message.get("id") or f"event-{n}")
            groups.setdefault(mid, [])
            for block in content:
                if not isinstance(block, dict) or block.get("type") != "tool_use":
                    continue
                name = str(block.get("name"))
                tools[name] = tools.get(name, 0) + 1
                groups[mid].append(name)
                target = (block.get("input") or {}).get("file_path") if isinstance(block.get("input"), dict) else None
                if name == "Read" and isinstance(target, str):
                    files.append(_task_relative(base, target))
        result.files_read, result.tool_uses, result.raw_stdout = files, tools, text
        result.tool_groups = [{"message": i, "tools": names} for i, (_, names) in enumerate(groups.items())]
        return result

    @staticmethod
    def classify(proc: ProcResult, schema: dict) -> CallResult:
        text = proc.stdout.decode("utf-8", errors="replace")
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            combined = text + "\n" + proc.stderr
            if USAGE_LIMIT.search(combined):
                return CallResult("usage_limit", exit_code=proc.returncode, message=combined[-500:], raw_stdout=text)
            if AUTH_ERROR.search(combined):
                return CallResult("auth_error", exit_code=proc.returncode, message=combined[-500:], raw_stdout=text)
            return CallResult("invalid_output" if proc.returncode == 0 else "error", exit_code=proc.returncode,
                              message="stdout was not JSON: " + combined[-500:], raw_stdout=text)
        if isinstance(payload, list):           # stream-like array: take the final result object
            payload = next((p for p in reversed(payload) if isinstance(p, dict) and p.get("type") == "result"), {})
        is_error = bool(payload.get("is_error"))
        base = dict(session_id=payload.get("session_id"), is_error=is_error, exit_code=proc.returncode,
                    usage={k: payload.get(k) for k in ("usage", "total_cost_usd", "num_turns", "duration_ms",
                                                       "duration_api_ms", "modelUsage") if k in payload},
                    permission_denials=payload.get("permission_denials") or [], raw_stdout=text)
        message = str(payload.get("result") or "")
        if is_error or proc.returncode != 0:
            if USAGE_LIMIT.search(message + proc.stderr):
                return CallResult("usage_limit", message=message[-500:], **base)
            if AUTH_ERROR.search(message + proc.stderr):
                return CallResult("auth_error", message=message[-500:], **base)
            return CallResult("error", message=(message or proc.stderr)[-500:], **base)
        structured = payload.get("structured_output")
        if not isinstance(structured, dict):
            return CallResult("invalid_output", message="structured_output missing", **base)
        errors = validate(structured, schema)
        if errors:
            return CallResult("invalid_output", structured=structured, schema_errors=errors[:50],
                              message="schema validation failed", **base)
        return CallResult("complete", structured=structured, **base)


def _task_relative(base: Path, target: str) -> str:
    """Task-relative POSIX path of a Read target, or ``outside:<name>`` when it is not inside the task dir."""
    path = Path(target)
    path = path if path.is_absolute() else base / path
    try:
        return path.resolve().relative_to(base).as_posix()
    except (ValueError, OSError):
        return "outside:" + path.name[:80]
