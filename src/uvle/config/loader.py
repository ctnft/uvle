"""Load, validate, and merge uvle.toml with schema defaults."""

from __future__ import annotations

import copy
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import schema

CONFIG_FILENAME = "uvle.toml"
EXAMPLE_PATH = Path(__file__).with_name("uvle.example.toml")


class ConfigError(ValueError):
    def __init__(self, path: Path | None, errors: list[str]):
        self.path = path
        self.errors = errors
        where = f"{path}: " if path else ""
        super().__init__(where + "; ".join(errors))


@dataclass(frozen=True)
class LoadedConfig:
    values: dict[str, dict[str, Any]]
    path: Path | None  # None when only defaults were used

    def get(self, section: str, key: str) -> Any:
        return self.values[section][key]


def parse_file(path: Path) -> dict:
    try:
        with path.open("rb") as handle:
            return tomllib.load(handle)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(path, [f"invalid TOML: {exc}"]) from exc
    except OSError as exc:
        raise ConfigError(path, [f"cannot read file: {exc}"]) from exc


def merge(data: dict) -> dict[str, dict[str, Any]]:
    merged = schema.defaults()
    for section, values in data.items():
        merged[section].update(copy.deepcopy(values))
    return merged


def load(path: Path | None = None, project_root: Path | None = None) -> LoadedConfig:
    """Load configuration from ``path`` or ``<project_root>/uvle.toml``; defaults if absent."""
    if path is None:
        candidate = (project_root or Path.cwd()) / CONFIG_FILENAME
        if not candidate.is_file():
            return LoadedConfig(schema.defaults(), None)
        path = candidate
    data = parse_file(path)
    errors = schema.validate(data)
    if errors:
        raise ConfigError(path, errors)
    return LoadedConfig(merge(data), path)


def init_file(target: Path) -> Path:
    """Write the example configuration to ``target``; never overwrites."""
    if target.exists():
        raise FileExistsError(f"{target} already exists; not overwriting")
    target.write_bytes(EXAMPLE_PATH.read_bytes())
    return target
