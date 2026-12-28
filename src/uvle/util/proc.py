"""Subprocess execution: argv lists only, mandatory timeouts, resource measurement.

On Windows the child's peak working set and CPU time are read from the
process handle after it exits (psapi/kernel32 via ctypes; no dependencies).
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import IO, Callable, Iterator


class ProcessError(RuntimeError):
    def __init__(self, message: str, returncode: int | None = None, stderr: str = ""):
        super().__init__(message)
        self.returncode = returncode
        self.stderr = stderr


class ProcessTimeout(ProcessError):
    pass


@dataclass
class ProcStats:
    wall_seconds: float = 0.0
    cpu_seconds: float | None = None
    peak_rss_bytes: int | None = None


@dataclass
class ProcResult:
    returncode: int
    stdout: bytes
    stderr: str
    stats: ProcStats


def _win_api():
    """psapi/kernel32 functions with explicit HANDLE types (64-bit safe; the defaults truncate to c_int)."""
    from ctypes import wintypes
    k32, psapi = ctypes.windll.kernel32, ctypes.windll.psapi  # type: ignore[attr-defined]
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.GetCurrentProcess.argtypes = []
    psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
    psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
    k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.c_void_p] * 4
    k32.GetProcessTimes.restype = wintypes.BOOL
    return k32, psapi


def _windows_stats(proc: subprocess.Popen) -> tuple[float | None, int | None]:
    if os.name != "nt":
        return None, None
    handle = getattr(proc, "_handle", None)
    if handle is None:
        return None, None

    class PMC(ctypes.Structure):
        _fields_ = [("cb", ctypes.c_ulong), ("PageFaultCount", ctypes.c_ulong),
                    ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]
    peak = cpu = None
    try:
        counters = PMC()
        counters.cb = ctypes.sizeof(PMC)
        k32, psapi = _win_api()
        if psapi.GetProcessMemoryInfo(int(handle), ctypes.byref(counters), counters.cb):
            peak = int(counters.PeakWorkingSetSize)
        times = [ctypes.c_ulonglong() for _ in range(4)]
        if k32.GetProcessTimes(int(handle), *[ctypes.byref(t) for t in times]):
            cpu = (times[2].value + times[3].value) / 1e7
    except (AttributeError, OSError, ValueError):
        pass
    return cpu, peak


def self_peak_rss_bytes() -> int | None:
    if os.name != "nt":
        try:
            import resource
            return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024
        except (ImportError, OSError):
            return None

    class PMC(ctypes.Structure):
        _fields_ = [("cb", ctypes.c_ulong), ("PageFaultCount", ctypes.c_ulong),
                    ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                    ("a", ctypes.c_size_t), ("b", ctypes.c_size_t), ("c", ctypes.c_size_t),
                    ("d", ctypes.c_size_t), ("e", ctypes.c_size_t), ("f", ctypes.c_size_t)]
    counters = PMC()
    counters.cb = ctypes.sizeof(PMC)
    try:
        k32, psapi = _win_api()
        if psapi.GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
            return int(counters.PeakWorkingSetSize)
    except (AttributeError, OSError):
        pass
    return None


def run(args: list[str], *, timeout: float, input_bytes: bytes | None = None,
        cwd: str | None = None, env: dict[str, str] | None = None) -> ProcResult:
    """Run a command to completion. Never uses a shell."""
    if not isinstance(args, list) or not args or not all(isinstance(a, str) for a in args):
        raise ValueError("args must be a non-empty list of strings")
    start = time.monotonic()
    try:
        proc = subprocess.Popen(args, stdin=subprocess.PIPE if input_bytes is not None else subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd, env=env)
    except OSError as exc:
        raise ProcessError(f"cannot start {os.path.basename(args[0])}: {exc}") from exc
    try:
        stdout, stderr = proc.communicate(input=input_bytes, timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        raise ProcessTimeout(f"{os.path.basename(args[0])} exceeded {timeout:.0f}s timeout")
    cpu, peak = _windows_stats(proc)
    stats = ProcStats(time.monotonic() - start, cpu, peak)
    return ProcResult(proc.returncode, stdout, stderr.decode("utf-8", errors="replace"), stats)


def stream(args: list[str], *, chunk_size: int, timeout: float,
           on_stats: Callable[[ProcStats], None] | None = None) -> Iterator[bytes]:
    """Yield fixed-size stdout chunks as they arrive (bounded memory). Raises on failure or timeout."""
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")
    start = time.monotonic()
    try:
        proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as exc:
        raise ProcessError(f"cannot start {os.path.basename(args[0])}: {exc}") from exc
    stderr_chunks: list[bytes] = []
    reader = threading.Thread(target=_drain, args=(proc.stderr, stderr_chunks), daemon=True)
    reader.start()
    timer = threading.Timer(timeout, proc.kill)
    timer.start()
    completed = False
    try:
        assert proc.stdout is not None
        while True:
            block = proc.stdout.read(chunk_size)
            if not block:
                break
            if len(block) < chunk_size:      # short read: keep reading until full or EOF
                rest = bytearray(block)
                while len(rest) < chunk_size:
                    more = proc.stdout.read(chunk_size - len(rest))
                    if not more:
                        break
                    rest.extend(more)
                if len(rest) < chunk_size:
                    break                       # trailing partial frame is ignored by contract
                block = bytes(rest)
            yield block
        proc.wait()
        completed = True
    finally:
        timer.cancel()
        if not completed:
            proc.kill()
            proc.wait()
        reader.join(timeout=5)
        for handle in (proc.stdout, proc.stderr):
            if handle is not None:
                handle.close()
    elapsed = time.monotonic() - start
    cpu, peak = _windows_stats(proc)
    if on_stats:
        on_stats(ProcStats(elapsed, cpu, peak))
    stderr = b"".join(stderr_chunks).decode("utf-8", errors="replace")
    if elapsed >= timeout and proc.returncode != 0:
        raise ProcessTimeout(f"{os.path.basename(args[0])} exceeded {timeout:.0f}s timeout")
    if proc.returncode != 0:
        raise ProcessError(stderr.strip()[-2000:] or f"exit code {proc.returncode}", proc.returncode, stderr)


def _drain(handle: IO[bytes] | None, sink: list[bytes]) -> None:
    if handle is None:
        return
    for block in iter(lambda: handle.read(65536), b""):
        sink.append(block)
