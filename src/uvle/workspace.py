"""A workspace: one directory + one SQLite database holding all derived data.

Layout (all names are UVLE-generated ASCII; source titles never reach a path)::

    <workspace.root>/<name>/
        workspace.json          marker (name, created, version)
        project.sqlite3         authoritative state
        episodes/<SRC-id>/      analysis/, frames/, previews/, reinspect/, roi/, subtitles/,
                                manifest.json, timeline.jsonl
        ai/tasks/<task-id>/     evidence package, prompt, result
        reports/
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from . import __version__
from .config import LoadedConfig
from .orchestration.store import ProjectStore, now
from .util.filelock import CoordinationLock, LockHeld, workspace_lock_path
from .util.paths import PathIsolationError, check_component, safe_join, safe_relative

WORKSPACE_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}[a-z0-9]$")
EPISODE_SUBDIRS = ("analysis", "frames", "previews", "reinspect", "roi", "subtitles")


class WorkspaceError(RuntimeError):
    pass


def workspaces_root(config: LoadedConfig, project_root: Path) -> Path:
    root = Path(config.get("workspace", "root"))
    return root if root.is_absolute() else project_root / root


def unfinished_promotions(base: Path) -> list[dict]:
    """Journals of promotions that neither completed nor were rolled back (ADR-041). An unreadable journal counts
    for every workspace: what it covered is not known."""
    out = []
    for path in sorted((base / ".promotions").glob("active-*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            names = [data["pilot"], data["target"], data["archive"]]
        except (OSError, ValueError, KeyError, TypeError):
            data, names = {"transaction": path.stem.removeprefix("active-")}, None
        out.append(data | {"path": path, "names": names})
    return out


def coordinate(base: Path, name: str, *, exclusive: bool = False, allow_unfinished: bool = False) -> CoordinationLock:
    """Take part in workspace coordination: every open workspace holds its lock shared; promotion and recovery hold it
    alone while they check and rename directories. Raises instead of waiting, so nothing can deadlock."""
    lock = CoordinationLock(workspace_lock_path(base, name), exclusive=exclusive)
    try:
        lock.acquire()
    except LockHeld as exc:
        raise WorkspaceError(f"workspace '{name}' is in use by another UVLE process: close it, then retry" if exclusive else
                             f"workspace '{name}' is being promoted or recovered: retry when that has finished") from exc
    for j in [] if allow_unfinished else unfinished_promotions(base):
        if j["names"] is None or name in j["names"]:
            lock.release()
            raise WorkspaceError(f"workspace '{name}' belongs to the unfinished promotion {j['transaction']}: run "
                                 "`uvle workspace promotion-recover` (it shows the plan and deletes nothing)")
    return lock


@dataclass
class Workspace:
    root: Path
    store: ProjectStore
    config: LoadedConfig

    @property
    def name(self) -> str:
        return self.root.name

    # -- creation / opening ---------------------------------------------
    @classmethod
    def create(cls, name: str, config: LoadedConfig, project_root: Path) -> "Workspace":
        if not WORKSPACE_NAME.fullmatch(name):
            raise WorkspaceError("workspace name must be 3-64 chars of lowercase letters, digits and '-'")
        base = workspaces_root(config, project_root)
        base.mkdir(parents=True, exist_ok=True)
        root = safe_join(base, name)
        if root.exists():
            raise WorkspaceError(f"{root} already exists")
        lock = coordinate(base, name)
        try:
            root.mkdir()
            (root / "workspace.json").write_text(json.dumps(
                {"uvle_workspace": 1, "name": name, "created_at": now(), "uvle_version": __version__}, indent=2) + "\n",
                encoding="utf-8")
            for sub in ("episodes", "ai", "reports"):
                (root / sub).mkdir()
            store = ProjectStore.create(root / "project.sqlite3", name, __version__)
        except BaseException:
            lock.release()
            raise
        store.on_close(lock.release)
        return cls(root, store, config)

    @classmethod
    def open(cls, name: str, config: LoadedConfig, project_root: Path, *, view: bool = False,
             coordinated: bool = True) -> "Workspace":
        """``view=True`` opens for a status or inspection command (ADR-025): no crash recovery of running work,
        and everything written while it is open is rolled back on close. Schema migration still applies.
        ``coordinated=False`` is only for promotion, which already holds the workspace's lock."""
        try:
            root = safe_join(workspaces_root(config, project_root), name)
        except PathIsolationError as exc:
            raise WorkspaceError(str(exc)) from exc
        lock = coordinate(root.parent, name) if coordinated and root.parent.is_dir() else None
        try:
            if not (root / "workspace.json").is_file():
                raise WorkspaceError(f"no workspace named '{name}' (expected {root / 'workspace.json'})")
            store = ProjectStore.open(root / "project.sqlite3", recover=not view)
        except BaseException:
            if lock is not None:
                lock.release()
            raise
        if lock is not None:
            store.on_close(lock.release)
        ws = cls(root, store, config)
        if view:
            ws._view = ws.store.view()
            ws._view.__enter__()
        return ws

    def close(self) -> None:
        view = getattr(self, "_view", None)
        if view is not None:
            self._view = None
            view.__exit__(None, None, None)
        self.store.close()

    # -- paths -----------------------------------------------------------
    def path(self, *parts: str) -> Path:
        return safe_join(self.root, *parts)

    def resolve(self, relative: str) -> Path:
        return safe_relative(self.root, relative)

    def relative(self, path: Path) -> str:
        return path.resolve().relative_to(self.root.resolve()).as_posix()

    def episode_dir(self, episode_id: str, *sub: str) -> Path:
        check_component(episode_id)
        target = self.path("episodes", episode_id, *sub)
        target.mkdir(parents=True, exist_ok=True)
        return target
