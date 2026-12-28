"""UVLE command-line interface (V0.1: diagnostics and configuration only)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .config import CONFIG_FILENAME, ConfigError, json_schema, load
from .config.loader import init_file, parse_file
from .config.schema import validate
from .diagnostics.doctor import FAIL, render_json, render_text, run_doctor


def find_project_root(start: Path) -> Path:
    """Nearest ancestor containing pyproject.toml declaring the uvle project; else ``start``."""
    for candidate in (start, *start.parents):
        marker = candidate / "pyproject.toml"
        if marker.is_file() and 'name = "uvle"' in marker.read_text(encoding="utf-8", errors="replace"):
            return candidate
    return start


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="uvle", description="Universal Video Learning Engine")
    parser.add_argument("--version", action="version", version=f"uvle {__version__}")
    parser.add_argument("--project-root", type=Path, help="Project root (default: auto-detected)")
    commands = parser.add_subparsers(dest="command", required=True)

    doctor = commands.add_parser("doctor", help="Read-only environment and compatibility diagnostics")
    doctor.add_argument("--json", action="store_true", help="Machine-readable output")
    doctor.add_argument("--config", type=Path, help=f"Config file (default: <root>/{CONFIG_FILENAME})")

    config = commands.add_parser("config", help="Configuration utilities")
    sub = config.add_subparsers(dest="config_command", required=True)
    sub.add_parser("init", help=f"Create <root>/{CONFIG_FILENAME} from the example (never overwrites)")
    validate_cmd = sub.add_parser("validate", help="Validate a configuration file")
    validate_cmd.add_argument("path", type=Path, nargs="?")
    show = sub.add_parser("show", help="Print the effective configuration as JSON")
    show.add_argument("path", type=Path, nargs="?")
    sub.add_parser("schema", help="Print the generated JSON Schema")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    root = (args.project_root or find_project_root(Path.cwd())).resolve()

    if args.command == "doctor":
        checks = run_doctor(root, args.config)
        print(render_json(checks) if args.json else render_text(checks))
        return 1 if any(c.status == FAIL for c in checks) else 0

    if args.config_command == "init":
        try:
            path = init_file(root / CONFIG_FILENAME)
        except FileExistsError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        print(f"created {path}")
        return 0
    if args.config_command == "schema":
        print(json.dumps(json_schema(), indent=2))
        return 0
    if args.config_command == "validate":
        path = args.path or root / CONFIG_FILENAME
        if not path.is_file():
            print(f"error: {path} not found", file=sys.stderr)
            return 2
        try:
            errors = validate(parse_file(path))
        except ConfigError as exc:
            errors = exc.errors
        if errors:
            for error in errors:
                print(f"invalid: {error}", file=sys.stderr)
            return 1
        print(f"valid: {path}")
        return 0
    if args.config_command == "show":
        try:
            loaded = load(args.path, root)
        except ConfigError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        print(json.dumps({"source": str(loaded.path) if loaded.path else "defaults",
                          "values": loaded.values}, indent=2))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
