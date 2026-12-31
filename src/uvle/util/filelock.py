"""Advisory, non-blocking, process-held file locks (stdlib only; Windows ``msvcrt``, POSIX ``fcntl``).

A running learning session holds its lock for as long as the process lives; the operating system releases it when
the process ends in any way (exit, crash, kill). Crash recovery therefore treats a RUNNING session whose lock can be
taken as belonging to a process that ended, and leaves one whose lock is held alone. No privileged operation and no
permission change is involved; the lock file holds nothing but a marker byte.
"""
from __future__ import annotations

import os
import random
from pathlib import Path

if os.name == "nt":
    import msvcrt
else:
    import fcntl


class LockHeld(RuntimeError):
    pass


class FileLock:
    def __init__(self, path: Path):
        self.path = path
        self._fh = None

    def acquire(self) -> "FileLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self.path, "a+b")
        try:
            if os.name == "nt":
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            fh.close()
            raise LockHeld(f"{self.path.name} is held by another process") from exc
        self._fh = fh
        return self

    def release(self) -> None:
        fh, self._fh = self._fh, None
        if fh is None:
            return
        try:
            if os.name == "nt":
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        finally:
            fh.close()

    def __enter__(self) -> "FileLock":
        return self.acquire()

    def __exit__(self, *exc) -> None:
        self.release()


class CoordinationLock:
    """A lock many holders can share or one can hold alone; never waits. Windows has no shared byte-range lock in the
    standard library, so a shared holder locks one free byte of ``SLOTS`` and an exclusive holder locks all of them in
    one call. The operating system releases it when the process ends in any way."""

    SLOTS = 256

    def __init__(self, path: Path, *, exclusive: bool):
        self.path, self.exclusive = path, exclusive
        self._fh = None
        self._span = (0, self.SLOTS)

    def acquire(self) -> "CoordinationLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self.path, "a+b")
        try:
            if os.name != "nt":
                fcntl.flock(fh.fileno(), (fcntl.LOCK_EX if self.exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
            elif self.exclusive:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, self.SLOTS)
            else:
                start = random.randrange(self.SLOTS)
                for i in range(self.SLOTS):
                    slot = (start + i) % self.SLOTS
                    fh.seek(slot)
                    try:
                        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    except OSError:
                        continue
                    self._span = (slot, 1)
                    break
                else:
                    raise OSError("no free slot")
        except OSError as exc:
            fh.close()
            raise LockHeld(f"{self.path.name} is held by another process") from exc
        self._fh = fh
        return self

    def release(self) -> None:
        fh, self._fh = self._fh, None
        if fh is None:
            return
        try:
            if os.name == "nt":
                fh.seek(self._span[0])
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, self._span[1])
            else:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        finally:
            fh.close()

    def __enter__(self) -> "CoordinationLock":
        return self.acquire()

    def __exit__(self, *exc) -> None:
        self.release()


def workspace_lock_path(base: Path, name: str) -> Path:
    """Outside the workspace directory: an open file inside it would stop Windows from renaming the directory."""
    return base / ".locks" / f"{name}.lock"


def is_held(path: Path) -> bool:
    """True when another process (or another handle in this one) holds the lock."""
    if not path.is_file():
        return False
    probe = FileLock(path)
    try:
        probe.acquire()
    except LockHeld:
        return True
    probe.release()
    return False


def session_lock_path(db_path: Path, session_id: str) -> Path:
    return db_path.parent / "locks" / f"{session_id}.lock"


def ai_lock_path(db_path: Path) -> Path:
    """The workspace-wide model-invocation lock (V0.3.2 integrity fix): at most one process makes model calls in a
    workspace at a time, whatever command it runs (session, learn, comprehension, pilot, selftest, experiment)."""
    return db_path.parent / "locks" / "ai-invocation.lock"


_HELD: dict[str, list] = {}        # resolved lock path -> [FileLock, depth]; re-entrant within one process


class held:
    """Re-entrant, non-blocking hold of a lock file for this process. Raises :class:`LockHeld` at once when another
    process holds it (never waits, so a stuck process cannot make another one hang). Nested holds in the same process
    share one OS lock: a session holding the workspace AI lock for its whole run can still pass each call through
    the runner, which holds it again."""

    def __init__(self, path: Path):
        self.key = str(Path(path).resolve())
        self.path = Path(path)

    def __enter__(self) -> "held":
        entry = _HELD.get(self.key)
        if entry is None:
            _HELD[self.key] = [FileLock(self.path).acquire(), 1]
        else:
            entry[1] += 1
        return self

    def __exit__(self, *exc) -> None:
        entry = _HELD[self.key]
        entry[1] -= 1
        if entry[1] == 0:
            del _HELD[self.key]
            entry[0].release()
