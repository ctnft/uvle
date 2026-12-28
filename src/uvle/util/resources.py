"""Resource guards: stop safely before a stage when RAM or disk is insufficient."""

from __future__ import annotations

import ctypes
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Callable


class ResourceError(RuntimeError):
    """Insufficient resources; the stage did not start and nothing was written."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def available_ram_mb() -> float | None:
    if os.name != "nt":
        try:
            with open("/proc/meminfo", encoding="ascii") as handle:
                for line in handle:
                    if line.startswith("MemAvailable:"):
                        return int(line.split()[1]) / 1024
        except OSError:
            return None
        return None

    class MemoryStatus(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
    status = MemoryStatus()
    status.dwLength = ctypes.sizeof(MemoryStatus)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):  # type: ignore[attr-defined]
        return None
    return status.ullAvailPhys / 1024**2


def free_disk_gb(path: Path) -> float:
    anchor = path
    while not anchor.exists() and anchor != anchor.parent:
        anchor = anchor.parent
    return shutil.disk_usage(anchor).free / 1024**3


@dataclass
class ResourceGuard:
    min_ram_mb: float
    min_disk_gb: float
    ram_probe: Callable[[], float | None] = available_ram_mb
    disk_probe: Callable[[Path], float] = free_disk_gb

    def check(self, workspace: Path, *, extra_disk_gb: float = 0.0) -> dict:
        ram = self.ram_probe()
        disk = self.disk_probe(workspace)
        if ram is not None and ram < self.min_ram_mb:
            raise ResourceError("RESOURCE_RAM", f"available RAM {ram:.0f} MB < minimum {self.min_ram_mb:.0f} MB; "
                                "close other applications and resume")
        if disk < self.min_disk_gb + extra_disk_gb:
            raise ResourceError("RESOURCE_DISK", f"free disk {disk:.1f} GB < required "
                                f"{self.min_disk_gb + extra_disk_gb:.1f} GB on the workspace drive")
        return {"available_ram_mb": None if ram is None else round(ram), "free_disk_gb": round(disk, 1)}


def directory_size(path: Path) -> int:
    total = 0
    if not path.exists():
        return 0
    for item in path.rglob("*"):
        try:
            if item.is_file() and not item.is_symlink():
                total += item.stat().st_size
        except OSError:
            continue
    return total
