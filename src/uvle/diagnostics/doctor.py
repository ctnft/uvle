"""`uvle doctor`: read-only environment diagnostics.

Rules:
* Read-only. Nothing is installed, downloaded, or modified.
* Every subprocess has a timeout and receives a fixed argument list (no shell).
* Secrets are never printed: environment variables are reported as set/unset,
  and from `claude auth status` only the login method and plan type are kept.
"""

from __future__ import annotations

import ctypes
import json
import os
import platform
import re
import shutil
import sqlite3
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from importlib.util import find_spec
from pathlib import Path
from typing import Callable, Mapping

from ..config import ConfigError, LoadedConfig, defaults, load

OK, WARN, FAIL, INFO = "ok", "warn", "fail", "info"

# Environment variables that make Claude Code bill or route outside the subscription.
BILLING_ENV_VARS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
ROUTING_ENV_VARS = ("CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY",
                    "ANTHROPIC_BASE_URL")
# Claude Code version from which stream-json retry events carry usage_limit.resets_at.
USAGE_LIMIT_FIELD_VERSION = (2, 1, 348)


@dataclass
class Check:
    name: str
    status: str
    detail: str
    remedy: str | None = None


@dataclass
class Probe:
    """Side-effect boundary; replaced by fakes in tests."""
    which: Callable[[str], str | None] = shutil.which
    env: Mapping[str, str] = field(default_factory=lambda: os.environ)
    disk_free_gb: Callable[[Path], float] = lambda p: shutil.disk_usage(p).free / 1024**3
    has_module: Callable[[str], bool] = lambda name: find_spec(name) is not None

    def run(self, args: list[str], timeout: float = 30) -> tuple[int, str, str]:
        try:
            result = subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                                    encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError) as exc:
            return -1, "", str(exc)
        return result.returncode, result.stdout or "", result.stderr or ""


def _first_line(text: str) -> str:
    return text.strip().splitlines()[0] if text.strip() else ""


def _version_tuple(text: str) -> tuple[int, ...] | None:
    match = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", text)
    return tuple(int(part) for part in match.groups() if part is not None) if match else None


def check_python() -> list[Check]:
    version = sys.version_info
    bits = 64 if sys.maxsize > 2**32 else 32
    detail = f"{platform.python_implementation()} {version.major}.{version.minor}.{version.micro} ({bits}-bit)"
    if version < (3, 11):
        return [Check("python", FAIL, detail, "Python 3.11+ is required (tomllib).")]
    if bits != 64:
        return [Check("python", WARN, detail, "Use 64-bit Python for media workloads.")]
    return [Check("python", OK, detail)]


def check_platform() -> list[Check]:
    detail = f"{platform.system()} {platform.release()} ({platform.version()}) {platform.machine()}"
    status = OK if platform.system() == "Windows" else WARN
    return [Check("platform", status, detail, None if status == OK else "Target platform is Windows 11 x64.")]


def check_memory() -> list[Check]:
    if platform.system() != "Windows":
        return [Check("memory", INFO, "not measured on this platform")]

    class MemoryStatus(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
    status = MemoryStatus()
    status.dwLength = ctypes.sizeof(MemoryStatus)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):  # type: ignore[attr-defined]
        return [Check("memory", INFO, "could not query")]
    total, free = status.ullTotalPhys / 1024**3, status.ullAvailPhys / 1024**3
    level = OK if total >= 15 else WARN
    return [Check("memory", level, f"{total:.1f} GB total, {free:.1f} GB available",
                  None if level == OK else "16 GB+ recommended for ASR plus FFmpeg.")]


def check_config(loaded: LoadedConfig | None, error: ConfigError | None) -> list[Check]:
    if error is not None:
        return [Check("config", FAIL, "; ".join(error.errors[:5]), f"Fix {error.path} or run `uvle config validate`.")]
    assert loaded is not None
    if loaded.path is None:
        return [Check("config", INFO, "no uvle.toml found; using schema defaults", "Run `uvle config init` to create one.")]
    return [Check("config", OK, f"{loaded.path} is valid")]


def check_media(probe: Probe, config: LoadedConfig) -> list[Check]:
    checks = []
    for key in ("ffmpeg", "ffprobe"):
        executable = config.get("preprocess", key)
        path = probe.which(executable)
        if not path:
            checks.append(Check(key, FAIL, f"'{executable}' not found on PATH",
                                "Install an FFmpeg build (e.g. gyan.dev full build) and add it to PATH."))
            continue
        code, out, err = probe.run([path, "-hide_banner", "-version"], timeout=20)
        line = _first_line(out) or _first_line(err)
        checks.append(Check(key, OK if code == 0 else FAIL, line or f"exit code {code}"))
        if key == "ffmpeg" and code == 0:
            code, out, _ = probe.run([path, "-hide_banner", "-hwaccels"], timeout=20)
            methods = [line.strip() for line in out.splitlines()[1:] if line.strip()]
            checks.append(Check("ffmpeg-hwaccel", INFO, ", ".join(methods) or "none reported"))
    return checks


def check_git(probe: Probe) -> list[Check]:
    path = probe.which("git")
    if not path:
        return [Check("git", WARN, "git not found", "Install Git for Windows; used for local versioning.")]
    code, out, _ = probe.run([path, "--version"], timeout=10)
    return [Check("git", OK if code == 0 else WARN, _first_line(out) or f"exit code {code}")]


def check_sqlite() -> list[Check]:
    version = sqlite3.sqlite_version_info
    detail = f"SQLite {sqlite3.sqlite_version} (Python sqlite3 module)"
    if version < (3, 35, 0):
        return [Check("sqlite", FAIL, detail, "SQLite 3.35+ needed (JSON functions, RETURNING).")]
    return [Check("sqlite", OK, detail)]


def check_gpu(probe: Probe) -> list[Check]:
    path = probe.which("nvidia-smi")
    if not path:
        return [Check("gpu", WARN, "nvidia-smi not found; CPU-only processing",
                      "Install the NVIDIA driver to enable CUDA ASR/decoding.")]
    code, out, _ = probe.run([path, "--query-gpu=name,memory.total,driver_version",
                              "--format=csv,noheader,nounits"], timeout=15)
    line = _first_line(out)
    if code != 0 or not line:
        return [Check("gpu", WARN, "nvidia-smi failed to report a GPU")]
    parts = [part.strip() for part in line.split(",")]
    try:
        name, vram_mb, driver = parts[0], int(float(parts[1])), parts[2]
    except (IndexError, ValueError):
        return [Check("gpu", INFO, line)]
    detail = f"{name}, {vram_mb} MiB VRAM, driver {driver}"
    if vram_mb < 5800:
        return [Check("gpu", WARN, detail, "Below 6 GB VRAM; keep ASR on CPU int8.")]
    return [Check("gpu", OK, detail)]


def check_claude(probe: Probe, config: LoadedConfig) -> list[Check]:
    checks = []
    executable = config.get("ai", "claude_executable")
    path = probe.which(executable)
    if not path:
        return [Check("claude-cli", WARN, f"'{executable}' not found; AI stages unavailable",
                      "Install Claude Code and sign in with `claude auth login`.")]
    code, out, _ = probe.run([path, "--version"], timeout=30)
    line = _first_line(out)
    version = _version_tuple(line)
    checks.append(Check("claude-cli", OK if code == 0 else FAIL, line or f"exit code {code}"))
    if version and version < USAGE_LIMIT_FIELD_VERSION:
        checks.append(Check("claude-usage-limit-signal", INFO,
                            f"version {'.'.join(map(str, version))} predates the structured usage_limit "
                            "retry field (2.1.348); UVLE will rely on is_error and message text",
                            "Update Claude Code when convenient (`claude update`)."))

    code, out, err = probe.run([path, "auth", "status"], timeout=30)
    try:
        status = json.loads(out)
    except json.JSONDecodeError:
        status = None
    if not isinstance(status, dict):
        checks.append(Check("claude-auth", WARN, "could not read `claude auth status` output",
                            "Run `claude auth status` manually."))
    else:
        # Keep only non-identifying fields. Never echo e-mail, org, or token data.
        logged_in = status.get("loggedIn") is True
        method = str(status.get("authMethod", "unknown"))
        plan = str(status.get("subscriptionType", "unknown"))
        required = config.get("ai", "required_auth_method")
        if not logged_in:
            checks.append(Check("claude-auth", FAIL, "not logged in", "Run `claude auth login`."))
        elif method != required:
            checks.append(Check("claude-auth", FAIL, f"auth method '{method}' (plan '{plan}')",
                                f"UVLE requires '{required}' subscription login, not API-key billing."))
        else:
            checks.append(Check("claude-auth", OK, f"auth method '{method}', plan '{plan}'"))

    for name in BILLING_ENV_VARS:
        if probe.env.get(name):
            checks.append(Check("billing-guard", FAIL, f"{name} is set (value not shown)",
                                f"Unset {name}: Claude Code would bill the API instead of the subscription."))
    for name in ROUTING_ENV_VARS:
        if probe.env.get(name):
            checks.append(Check("billing-guard", FAIL, f"{name} is set (value not shown)",
                                f"Unset {name}: it routes Claude Code away from the subscription login."))
    if not any(c.name == "billing-guard" for c in checks):
        checks.append(Check("billing-guard", OK, "no API-key or alternate-provider variables set"))
    return checks


def check_disk(probe: Probe, config: LoadedConfig, project_root: Path) -> list[Check]:
    checks = []
    root = Path(config.get("workspace", "root"))
    root = root if root.is_absolute() else project_root / root
    anchor = root if root.exists() else project_root
    minimum = config.get("workspace", "min_free_gb")
    try:
        free = probe.disk_free_gb(anchor)
    except OSError as exc:
        return [Check("disk-workspace", WARN, f"cannot measure {anchor}: {exc}")]
    level = OK if free >= minimum else WARN
    checks.append(Check("disk-workspace", level, f"{free:.0f} GB free at {anchor.anchor or anchor}",
                        None if level == OK else f"Free space below workspace.min_free_gb ({minimum:g})."))
    system_drive = probe.env.get("SystemDrive", "C:")
    on_system = platform.system() == "Windows" and str(anchor.resolve()).upper().startswith(system_drive.upper())
    if on_system and config.get("workspace", "require_non_system_drive"):
        checks.append(Check("disk-workspace-drive", WARN, f"workspace is on the system drive {system_drive}",
                            "Place workspace.root on a data drive."))
    if platform.system() == "Windows":
        try:
            sys_free = probe.disk_free_gb(Path(system_drive + "\\"))
        except OSError:
            sys_free = None
        if sys_free is not None:
            level = OK if sys_free >= 25 else WARN
            checks.append(Check("disk-system", level, f"{sys_free:.0f} GB free on {system_drive}",
                                None if level == OK else
                                "pip/uv and model caches default to the user profile on the system drive; "
                                "set PIP_CACHE_DIR, UV_CACHE_DIR, and HF_HOME to a data drive before installing "
                                "ASR models."))
    return checks


def check_optional(probe: Probe) -> list[Check]:
    checks = []
    for tool, purpose in (("tesseract", "OCR"), ("yt-dlp", "public URL acquisition")):
        found = probe.which(tool)
        checks.append(Check(f"optional-{tool}", INFO, f"found: {found}" if found else f"not installed ({purpose}; optional)"))
    for module, purpose in (("faster_whisper", "local ASR"),):
        present = probe.has_module(module)
        checks.append(Check(f"optional-{module}", INFO, "installed" if present else f"not installed ({purpose}; optional)"))
    return checks


def check_vendor(probe: Probe, project_root: Path) -> list[Check]:
    lock_path = project_root / "vendor" / "VENDOR_LOCK.json"
    if not lock_path.is_file():
        return [Check("vendor-lock", INFO, "vendor/VENDOR_LOCK.json not found")]
    try:
        lock = json.loads(lock_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return [Check("vendor-lock", FAIL, f"invalid JSON: {exc}")]
    git = probe.which("git")
    checks = []
    for repo in lock.get("repositories", []):
        name, expected = repo.get("name", "?"), repo.get("commit", "")
        path = project_root / repo.get("path", "")
        if not path.is_dir():
            checks.append(Check(f"vendor-{name}", WARN, "checkout missing"))
            continue
        if not git:
            checks.append(Check(f"vendor-{name}", INFO, "git unavailable; pin not verified"))
            continue
        code, out, _ = probe.run([git, "-C", str(path), "rev-parse", "HEAD"], timeout=15)
        actual = out.strip()
        if code != 0 or actual != expected:
            checks.append(Check(f"vendor-{name}", WARN, f"HEAD {actual[:12] or '?'} != pinned {expected[:12]}",
                                "Re-audit the change and update vendor/VENDOR_LOCK.json."))
            continue
        code, out, _ = probe.run([git, "-C", str(path), "status", "--porcelain"], timeout=15)
        if out.strip():
            checks.append(Check(f"vendor-{name}", WARN, f"pinned {expected[:12]} but working tree modified"))
        else:
            checks.append(Check(f"vendor-{name}", OK, f"pinned {expected[:12]}"))
    return checks


def run_doctor(project_root: Path, config_path: Path | None = None, probe: Probe | None = None) -> list[Check]:
    probe = probe or Probe()
    error = None
    try:
        loaded = load(config_path, project_root)
    except ConfigError as exc:
        error, loaded = exc, None
    checks = check_python() + check_platform() + check_memory() + check_config(loaded, error)
    effective = loaded or LoadedConfig(defaults(), None)  # keep diagnosing with defaults if config is invalid
    checks += check_media(probe, effective)
    checks += check_git(probe) + check_sqlite() + check_gpu(probe)
    checks += check_claude(probe, effective)
    checks += check_disk(probe, effective, project_root)
    checks += check_optional(probe)
    checks += check_vendor(probe, project_root)
    return checks


def summarize(checks: list[Check]) -> dict[str, int]:
    return {level: sum(c.status == level for c in checks) for level in (OK, WARN, FAIL, INFO)}


def render_text(checks: list[Check]) -> str:
    labels = {OK: "OK  ", WARN: "WARN", FAIL: "FAIL", INFO: "INFO"}
    width = max(len(c.name) for c in checks)
    lines = []
    for c in checks:
        lines.append(f"[{labels[c.status]}] {c.name.ljust(width)}  {c.detail}")
        if c.remedy and c.status in (WARN, FAIL):
            lines.append(f"       {' ' * width}  -> {c.remedy}")
    counts = summarize(checks)
    lines.append("")
    lines.append(f"{counts[OK]} ok, {counts[WARN]} warning(s), {counts[FAIL]} failure(s), {counts[INFO]} info")
    return "\n".join(lines)


def render_json(checks: list[Check]) -> str:
    return json.dumps({"checks": [asdict(c) for c in checks], "summary": summarize(checks)}, indent=2)
