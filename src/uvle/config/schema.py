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
    allow_empty: bool = False   # lists only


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
        # Calibration parameters (V0.2 initial values), not universal rules.
        "periodic_interval_seconds": Field(float, 3.0, "Fixed-interval baseline sampling.", minimum=0.5, maximum=3600),
        "important_interval_seconds": Field(float, 1.0, "Sampling interval inside visual-activity windows "
                                            "(important segments).", minimum=0.5, maximum=10),
        "analysis_fps": Field(float, 4.0, "Rate of the low-resolution analysis stream used for change "
                              "detection. Must be >= 2 / important_interval_seconds.", minimum=0.5, maximum=30),
        "max_analysis_frames": Field(int, 30000, "Upper bound on analysis frames per video; fps is lowered "
                                     "for long videos.", minimum=100, maximum=500_000),
        "grid_columns": Field(int, 16, "Region grid width in cells (rows follow the aspect ratio). Change "
                              "detection is per cell, so small local changes are not averaged away.",
                              minimum=4, maximum=64),
        "cell_change_threshold": Field(float, 0.035, "Per-cell mean absolute RGB difference (0-1) that counts "
                                       "as a local visual change.", minimum=0.005, maximum=0.5),
        "scene_threshold": Field(float, 0.25, "Whole-frame mean RGB difference (0-1) for a scene cut.",
                                 minimum=0.01, maximum=0.99),
        "settle_seconds": Field(float, 0.5, "A change is captured once the region has been stable this long.",
                                minimum=0, maximum=10),
        "dedup_cell_threshold": Field(float, 0.012, "Two frames are duplicates only if EVERY cell differs by "
                                      "at most this (0-1). Global similarity is never sufficient.",
                                      minimum=0, maximum=0.2),
        "merge_tolerance_seconds": Field(float, 0.25, "Candidates closer than this are merged (reasons kept).",
                                         minimum=0, maximum=5),
        "transcript_guided": Field(bool, True, "Sample frames at subtitle cues that mention visual or "
                                   "numeric content."),
        "transcript_cue_terms": Field(list, ["this", "here", "look", "see", "notice", "chart", "figure",
                                             "ini", "lihat", "perhatikan", "contoh", "gambar"],
                                      "Lower-case cue terms (any language). Numbers and % always qualify. "
                                      "Domain terms belong in the local uvle.toml."),
        "colour_sensitive": Field(bool, True, "Compare RGB, not luminance; required for chart colour "
                                  "states such as red/green candles.", locked=True),
        "max_frames_per_video": Field(int, 600, "Hard cap on retained frames per video; overflow is "
                                      "recorded, never silent.", minimum=1, maximum=20000),
        "evidence_format": Field(str, "png", "Original-resolution evidence frame format.", choices=("png", "jpg")),
        "preview_max_dimension": Field(int, 768, "Longest side of the separate preview image.",
                                       minimum=128, maximum=4096),
        "max_reinspection_frames": Field(int, 60, "Cap for one dense-window reinspection request.",
                                         minimum=1, maximum=600),
        "max_roi_upscale": Field(int, 4, "Largest upscale factor for a region-of-interest crop.",
                                 minimum=1, maximum=8),
    },
    "alignment": {
        "segment_target_seconds": Field(float, 60.0, "Preferred segment length for evidence packages.",
                                        minimum=5, maximum=1800),
        "segment_max_seconds": Field(float, 120.0, "Hard maximum segment length.", minimum=10, maximum=3600),
        "context_cues": Field(int, 2, "Cues before/after a frame recorded as context.", minimum=0, maximum=20),
    },
    "resources": {
        "min_available_ram_mb": Field(int, 512, "Stop safely before a stage if available RAM is lower.",
                                      minimum=64, maximum=65536),
        "min_free_disk_gb": Field(float, 5.0, "Stop safely before a stage if the workspace drive has less "
                                  "free space.", minimum=0.5, maximum=10000),
    },
    "transcript": {
        "source_order": Field(list, ["embedded", "sidecar", "local_asr"],
                              "Preference order for speech evidence."),
        "asr_engine": Field(str, "none", "Local speech-to-text engine (installed separately, after approval).",
                            choices=("none", "faster-whisper")),
        "asr_model": Field(str, "small", "ASR model size. 'small' or 'medium' fit 6 GB VRAM at int8/float16."),
        "asr_device": Field(str, "cpu", "ASR device.", choices=("cpu", "cuda")),
        "asr_compute_type": Field(str, "int8", "ASR numeric precision.", choices=("int8", "int8_float16", "float16", "float32")),
        "min_coverage_ratio": Field(float, 0.3, "Subtitles covering less of the video than this are "
                                    "reported as not usable (ASR would be required).", minimum=0, maximum=1),
    },
    "transcript_review": {
        "min_cue_ms": Field(int, 300, "Cues shorter than this are listed for review (heuristic).", minimum=0,
                            maximum=60000),
        "max_cue_ms": Field(int, 10000, "Cues longer than this are listed for review (heuristic).", minimum=500,
                            maximum=600000),
        "max_chars_per_second": Field(float, 25.0, "Reading speeds above this are listed for review (heuristic).",
                                      minimum=1, maximum=200),
        "max_gap_seconds": Field(float, 8.0, "Silence between cues longer than this is listed for review.",
                                 minimum=0.5, maximum=3600),
        "max_leading_seconds": Field(float, 15.0, "A first cue starting later than this is listed for review.",
                                     minimum=0, maximum=3600),
        "end_tolerance_seconds": Field(float, 10.0, "Transcript ending this much before the video, or after it, is "
                                       "listed for review.", minimum=0, maximum=3600),
        "repeat_ngram_words": Field(int, 3, "Word n-gram length used to detect repeated phrases (0 = off).",
                                    minimum=0, maximum=10),
        "glossary": Field(list, [], "Technical terms you expect; close variants in a transcript are listed for "
                          "review (never replaced).", allow_empty=True),
    },
    "caption_review": {
        "region_left": Field(float, 0.0, "Caption region: left edge as a fraction of the frame width.", minimum=0,
                             maximum=1),
        "region_top": Field(float, 0.735, "Caption region: top edge as a fraction of the frame height.", minimum=0,
                            maximum=1),
        "region_width": Field(float, 1.0, "Caption region: width as a fraction of the frame width.", minimum=0.05,
                              maximum=1),
        "region_height": Field(float, 0.2, "Caption region: height as a fraction of the frame height.", minimum=0.02,
                               maximum=1),
        "ocr_language": Field(str, "en-US", "Installed Windows OCR language used to read captions (Latin script)."),
        "verbatim_share": Field(float, 0.9, "Share of transcript words found in the captions from which captions count "
                                "as verbatim; below it they are treated as summaries.", minimum=0.5, maximum=1),
        "max_targeted_frames": Field(int, 60, "Extra caption crops per episode where retained frames show no usable "
                                     "caption (0 = none).", minimum=0, maximum=1000),
        "asr_python": Field(str, "", "Absolute path of a Python that has openai-whisper installed. Empty: local "
                            "speech recognition is off."),
        "asr_model": Field(str, "", "Absolute path of a local Whisper model file. Nothing is ever downloaded."),
        "asr_language": Field(str, "id", "Spoken language code for local speech recognition."),
        "asr_min_ram_mb": Field(int, 2200, "Do not start speech recognition with less available RAM.", minimum=512,
                                maximum=65536),
        "asr_timeout_seconds": Field(int, 3600, "Upper bound for one speech recognition run.", minimum=30,
                                     maximum=86400),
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
        "unattended_batch": Field(bool, False, "Allow unattended runs. Off until AI-4 passes AND the operator "
                                  "separately approves (see docs/ACCEPTANCE_CRITERIA.md)."),
        "model": Field(str, "", "Claude Code model alias; empty uses the account default."),
        "max_frames_per_task": Field(int, 16, "Images attached to one AI task.", minimum=1, maximum=64),
        "task_image": Field(str, "original", "Image sent to Claude: original-resolution evidence or preview.",
                            choices=("original", "preview")),
        "task_frames": Field(str, "copy", "How frames are placed in a task package: an independent copy, or a "
                             "hard link to the immutable evidence file (verified against its recorded SHA-256; "
                             "falls back to a copy across volumes or where links are unsupported).",
                             choices=("copy", "hardlink")),
    },
    "learning": {
        "visual_group_max_frames": Field(int, 18, "Frames per visual-understanding call (chronological groups; "
                                         "smaller groups improve per-frame inspection).", minimum=1, maximum=40),
        "synthesis_reference_frames": Field(int, 8, "Critical frames re-attached to a synthesis call so the "
                                            "model can check visual claims.", minimum=0, maximum=24),
        "require_human_verified_transcript": Field(bool, True, "Transcript-dependent learning passes run only on a "
                                                   "HUMAN_VERIFIED transcript revision.", locked=True),
        "provisional_pathway": Field(bool, True, "Provisional multimodal learning, only in separate, marked workspaces "
                                     "and approved sessions; never authoritative (ADR-039, activated by the owner "
                                     "2026-12-31).", locked=True),
        "require_critical_coverage": Field(bool, True, "An episode is never marked learned while CRITICAL "
                                           "evidence is uninspected.", locked=True),
        "verify_file_access": Field(bool, True, "Read Claude Code's tool-use events (stream-json) to verify which "
                                    "attached files were actually opened."),
        "max_followup_calls": Field(int, 3, "Supervised extra calls per learning run for uninspected critical "
                                    "frames or validated reinspection requests.", minimum=0, maximum=10),
        "min_observation_chars": Field(int, 20, "Shortest frame description counted as a meaningful observation.",
                                       minimum=5, maximum=400),
        "max_comprehension_cases": Field(int, 40, "Upper bound on synthetic comprehension cases per episode.",
                                         minimum=1, maximum=200),
    },
    "session": {
        "max_calls_ceiling": Field(int, 150, "Upper bound on the AI calls one approved learning session may "
                                   "declare (ADR-026). A manifest above it cannot be approved.", minimum=1,
                                   maximum=2000),
        "max_episodes_ceiling": Field(int, 10, "Upper bound on the episodes one session may list.", minimum=1,
                                      maximum=1000),
        "max_duration_hours_ceiling": Field(float, 24.0, "Upper bound on a session's declared wall-clock limit "
                                            "and on its expiry.", minimum=0.1, maximum=720.0),
        "max_disk_growth_mb_ceiling": Field(int, 2048, "Upper bound on a session's declared disk growth (task "
                                            "packages written by its calls).", minimum=1, maximum=1_000_000),
        "max_open_review_items_per_episode": Field(int, 20, "Open review items per episode above which a session "
                                                   "pauses for review.", minimum=1, maximum=10_000),
        "max_open_review_items_per_session": Field(int, 100, "Open review items across a session's episodes "
                                                   "above which it pauses for review.", minimum=1, maximum=100_000),
        "token_estimate_margin": Field(float, 1.5, "Safety factor applied to per-task token estimates before a "
                                       "call (estimates only: provider-side usage is not known in advance).",
                                       minimum=1.0, maximum=10.0),
    },
    "longvideo": {
        "chunk_seconds": Field(int, 300, "Nominal decode/analysis chunk length for long videos (stable chunk "
                               "identities; bounded memory).", minimum=10, maximum=3600),
        "overlap_seconds": Field(float, 5.0, "Boundary context kept on each side of a chunk; overlap evidence "
                                 "is owned by exactly one chunk and never counted twice.", minimum=0.0,
                                 maximum=120.0),
        "boundary_search_seconds": Field(float, 20.0, "A chunk boundary may move up to this far to the widest "
                                         "transcript gap so a cue is not split (0 = fixed boundaries).",
                                         minimum=0.0, maximum=300.0),
        "max_window_frames": Field(int, 2000, "Analysis-grid frames read into memory at once when a chunk is "
                                   "summarised.", minimum=10, maximum=200_000),
    },
    "collection": {
        "default_depth": Field(int, 1, "Learning depth for new collections: 0 deterministic only, 1 standard "
                               "learning. Levels 2-3 are defined but not available in V0.3.2.", minimum=0,
                               maximum=3),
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
            if field.type is list and not value and not field.allow_empty:
                errors.append(f"{name} must not be empty")
    errors.extend(_cross_field_errors(data))
    return errors


def _num(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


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
    visual = data.get("visual", {}) if isinstance(data.get("visual"), dict) else {}
    vd = SPEC["visual"]
    fps = visual.get("analysis_fps", vd["analysis_fps"].default)
    important = visual.get("important_interval_seconds", vd["important_interval_seconds"].default)
    if _num(fps) and _num(important) and fps * important < 2 - 1e-9:
        errors.append("visual.analysis_fps must be >= 2 / visual.important_interval_seconds")
    review = data.get("transcript_review", {}) if isinstance(data.get("transcript_review"), dict) else {}
    glossary = review.get("glossary")
    if isinstance(glossary, list) and any(not isinstance(t, str) or not t.strip() for t in glossary):
        errors.append("transcript_review.glossary entries must be non-empty strings")
    caption = data.get("caption_review", {}) if isinstance(data.get("caption_review"), dict) else {}
    for start, size in (("region_left", "region_width"), ("region_top", "region_height")):
        a = caption.get(start, SPEC["caption_review"][start].default)
        b = caption.get(size, SPEC["caption_review"][size].default)
        if _num(a) and _num(b) and a + b > 1.0001:
            errors.append(f"caption_review.{start} + caption_review.{size} must be <= 1")
    terms = visual.get("transcript_cue_terms")
    if isinstance(terms, list) and any(t != t.lower() or not t.strip() for t in terms if isinstance(t, str)):
        errors.append("visual.transcript_cue_terms entries must be non-empty lower-case strings")
    alignment = data.get("alignment", {}) if isinstance(data.get("alignment"), dict) else {}
    target = alignment.get("segment_target_seconds", SPEC["alignment"]["segment_target_seconds"].default)
    maximum = alignment.get("segment_max_seconds", SPEC["alignment"]["segment_max_seconds"].default)
    if _num(target) and _num(maximum) and target > maximum:
        errors.append("alignment.segment_target_seconds must be <= alignment.segment_max_seconds")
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
                if not f.allow_empty:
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
