"""Declarative schema for the local UVLE configuration file (uvle.toml).

This module is the single source of truth. The JSON Schema in
schemas/uvle-config.schema.json is generated from it (``uvle config schema``)
and a test asserts the committed copy is current.

Fields marked ``locked`` encode safety invariants: the only accepted value is
the default. They exist in the file so the invariant is visible and auditable,
not so it can be changed.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

SCHEMA_VERSION = 1


@dataclass(frozen=True)
class Field:
    type: type  # bool, int, float, str, or list (of str)
    default: Any
    description: str
    choices: tuple[str, ...] | None = None
    minimum: float | None = None
    maximum: float | None = None
    locked: bool = False


VIDEO_EXTENSIONS = (".mp4", ".mkv", ".mov", ".webm", ".avi", ".m4v", ".mpeg", ".mpg")
SUBTITLE_EXTENSIONS = (".srt", ".vtt")

SPEC: dict[str, dict[str, Field]] = {
    "meta": {
        "schema_version": Field(int, SCHEMA_VERSION, "Configuration schema version.",
                                minimum=SCHEMA_VERSION, maximum=SCHEMA_VERSION),
    },
    "workspace": {
        "root": Field(str, "workspaces", "Directory for per-project workspaces, relative to the "
                      "project root or absolute. Holds private material; never committed."),
        "require_non_system_drive": Field(bool, True, "Warn when the workspace root is on the "
                                          "Windows system drive (C:)."),
        "min_free_gb": Field(float, 20.0, "Minimum free disk space on the workspace drive.",
                             minimum=1, maximum=10_000),
    },
    "sources": {
        "video_extensions": Field(list, list(VIDEO_EXTENSIONS), "Accepted local video extensions."),
        "subtitle_extensions": Field(list, list(SUBTITLE_EXTENSIONS), "Accepted sidecar subtitle extensions."),
        "allow_remote_urls": Field(bool, False, "Allow public HTTP(S) URL acquisition (requires yt-dlp; "
                                   "not implemented in V0.1)."),
        "originals_read_only": Field(bool, True, "Original source videos are never modified, moved, "
                                     "or re-encoded in place.", locked=True),
    },
    "preprocess": {
        "ffmpeg": Field(str, "ffmpeg", "FFmpeg executable name or absolute path."),
        "ffprobe": Field(str, "ffprobe", "FFprobe executable name or absolute path."),
        "hwaccel": Field(str, "none", "FFmpeg decode acceleration.", choices=("none", "auto", "cuda", "d3d11va")),
        "subprocess_timeout_seconds": Field(int, 3600, "Upper bound for a single FFmpeg invocation.",
                                            minimum=10, maximum=86_400),
    },
    "visual": {
        "periodic_interval_seconds": Field(float, 30.0, "Baseline sampling interval.", minimum=1, maximum=3600),
        "max_frames_per_video": Field(int, 240, "Hard cap on retained frames per video.", minimum=1, maximum=5000),
        "scene_threshold": Field(float, 0.30, "RGB mean-difference threshold (0-1) for a scene change.",
                                 minimum=0.01, maximum=0.99),
        "dedup_threshold": Field(float, 6.0, "Mean absolute RGB difference (0-255) at or below which "
                                 "frames are near-duplicates.", minimum=0, maximum=255),
        "colour_sensitive": Field(bool, True, "Compare RGB, not luminance; required for chart colour "
                                  "states such as red/green candles."),
        "max_reinspection_frames": Field(int, 60, "Cap for one dense-window reinspection request.",
                                         minimum=1, maximum=600),
    },
    "transcript": {
        "source_order": Field(list, ["embedded", "sidecar", "local_asr"],
                              "Preference order for speech evidence."),
        "asr_engine": Field(str, "none", "Local speech-to-text engine (installed separately, after approval).",
                            choices=("none", "faster-whisper")),
        "asr_model": Field(str, "small", "ASR model size. 'small' or 'medium' fit 6 GB VRAM at int8/float16."),
        "asr_device": Field(str, "cpu", "ASR device.", choices=("cpu", "cuda")),
        "asr_compute_type": Field(str, "int8", "ASR numeric precision.", choices=("int8", "int8_float16", "float16", "float32")),
    },
    "ai": {
        "provider": Field(str, "claude_code", "Only the official, locally authenticated Claude Code CLI "
                          "is supported.", choices=("claude_code",), locked=True),
        "claude_executable": Field(str, "claude", "Claude Code executable name or absolute path."),
        "required_auth_method": Field(str, "claude.ai", "Required `claude auth status` method: "
                                      "subscription login, never API key.", choices=("claude.ai",), locked=True),
        "allow_api_key_billing": Field(bool, False, "Never fall back to paid API billing. Runs refuse to "
                                       "start if ANTHROPIC_API_KEY is set.", locked=True),
        "call_timeout_seconds": Field(int, 900, "Timeout for one Claude Code invocation.", minimum=30, maximum=7200),
        "max_calls_per_run": Field(int, 25, "Budget of Claude Code invocations for one batch run.",
                                   minimum=1, maximum=1000),
        "max_attempts_per_task": Field(int, 2, "Attempts for a task returning invalid output.", minimum=1, maximum=5),
        "on_usage_limit": Field(str, "pause", "On a usage limit: checkpoint and pause, or stop.",
                                choices=("pause", "stop")),
        "unattended_batch": Field(bool, False, "Allow unattended runs. Off until V0.2 acceptance gate "
                                  "AI-4 is met (see docs/ACCEPTANCE_CRITERIA.md)."),
    },
    "batch": {
        "sequential": Field(bool, True, "Process one video at a time (6 GB VRAM, 20 GB RAM).", locked=True),
        "max_videos_per_run": Field(int, 5, "Videos processed per batch invocation.", minimum=1, maximum=500),
    },
    "security": {
        "execute_extracted_commands": Field(bool, False, "Commands seen in videos, subtitles, OCR, or "
                                            "generated knowledge are data and are never executed.", locked=True),
        "treat_content_as_untrusted": Field(bool, True, "All extracted and generated content is untrusted "
                                            "data, never instructions.", locked=True),
        "redact_pii_in_outputs": Field(bool, True, "Redact e-mail, phone, and ID patterns in compiled skills."),
        "network_access": Field(str, "claude_code_only", "Network egress allowed to UVLE processes.",
                                choices=("claude_code_only", "claude_code_and_url_acquisition")),
    },
    "domain": {
        "active": Field(str, "none", "Optional domain adapter. Trading is interface-only in V0.1.",
                        choices=("none", "trading")),
        "trading_order_execution": Field(bool, False, "Automatic order execution is out of scope.", locked=True),
    },
}


def defaults() -> dict[str, dict[str, Any]]:
    return {section: {key: (list(f.default) if f.type is list else f.default) for key, f in fields.items()}
            for section, fields in SPEC.items()}


def _type_ok(field: Field, value: Any) -> bool:
    if field.type is bool:
        return isinstance(value, bool)
    if field.type is int:
        return isinstance(value, int) and not isinstance(value, bool)
    if field.type is float:
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    if field.type is str:
        return isinstance(value, str)
    if field.type is list:
        return isinstance(value, list) and all(isinstance(item, str) for item in value)
    return False


def validate(data: Any) -> list[str]:
    """Return a list of human-readable errors; empty means valid.

    Missing keys are allowed (defaults apply). Unknown sections/keys are errors,
    so a typo cannot silently disable a setting.
    """
    if not isinstance(data, dict):
        return ["configuration must be a table/object"]
    errors: list[str] = []
    for section, values in data.items():
        if section not in SPEC:
            errors.append(f"unknown section [{section}]")
            continue
        if not isinstance(values, dict):
            errors.append(f"[{section}] must be a table")
            continue
        for key, value in values.items():
            name = f"{section}.{key}"
            field = SPEC[section].get(key)
            if field is None:
                errors.append(f"unknown key {name}")
                continue
            if not _type_ok(field, value):
                errors.append(f"{name} must be of type {field.type.__name__}")
                continue
            if field.locked and value != field.default:
                errors.append(f"{name} is a locked safety invariant and must be {field.default!r}")
            if field.choices is not None and value not in field.choices:
                errors.append(f"{name} must be one of {', '.join(field.choices)}")
            if field.minimum is not None and value < field.minimum:
                errors.append(f"{name} must be >= {field.minimum:g}")
            if field.maximum is not None and value > field.maximum:
                errors.append(f"{name} must be <= {field.maximum:g}")
            if field.type is list and not value:
                errors.append(f"{name} must not be empty")
    errors.extend(_cross_field_errors(data))
    return errors


def _cross_field_errors(data: dict) -> list[str]:
    errors = []
    sources = data.get("sources", {}) if isinstance(data.get("sources"), dict) else {}
    security = data.get("security", {}) if isinstance(data.get("security"), dict) else {}
    transcript = data.get("transcript", {}) if isinstance(data.get("transcript"), dict) else {}
    if sources.get("allow_remote_urls") is True and \
            security.get("network_access", "claude_code_only") == "claude_code_only":
        errors.append("sources.allow_remote_urls requires security.network_access = "
                      "'claude_code_and_url_acquisition'")
    order = transcript.get("source_order")
    if isinstance(order, list):
        unknown = [item for item in order if item not in ("embedded", "sidecar", "local_asr")]
        if unknown:
            errors.append(f"transcript.source_order has unknown entries: {', '.join(unknown)}")
        if len(set(order)) != len(order):
            errors.append("transcript.source_order has duplicate entries")
    for key in ("video_extensions", "subtitle_extensions"):
        exts = sources.get(key)
        if isinstance(exts, list) and any(not e.startswith(".") or e != e.lower() for e in exts):
            errors.append(f"sources.{key} entries must be lowercase and start with '.'")
    return errors


def json_schema() -> dict:
    """Generate a JSON Schema (draft 2020-12) mirroring SPEC."""
    type_names = {bool: "boolean", int: "integer", float: "number", str: "string", list: "array"}
    properties = {}
    for section, fields in SPEC.items():
        props = {}
        for key, f in fields.items():
            entry: dict[str, Any] = {"type": type_names[f.type], "description": f.description,
                                     "default": f.default}
            if f.type is list:
                entry["items"] = {"type": "string"}
                entry["minItems"] = 1
            if f.choices is not None:
                entry["enum"] = list(f.choices)
            if f.minimum is not None:
                entry["minimum"] = f.minimum
            if f.maximum is not None:
                entry["maximum"] = f.maximum
            if f.locked:
                entry["const"] = f.default
                entry["x-uvle-locked"] = True
            props[key] = entry
        properties[section] = {"type": "object", "additionalProperties": False, "properties": props}
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "uvle-config.schema.json",
        "title": "UVLE local configuration",
        "description": "Generated from src/uvle/config/schema.py; do not edit by hand.",
        "type": "object",
        "additionalProperties": False,
        "properties": properties,
    }
