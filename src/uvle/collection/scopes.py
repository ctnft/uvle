"""Dependency scopes (V0.3.2): which configuration fields and versions each kind of artifact depends on.

A single fingerprint over the whole configuration would make every unrelated change (a report option, a session
ceiling) look like a reason to relearn a whole collection. Instead every configuration field is assigned to the
scopes whose artifacts it can change, or to ``operational`` when it changes how work runs but not what it produces.
A test asserts that every field of the configuration schema is classified, so a new field cannot silently fall
outside invalidation.

Per-episode artifacts stay governed by their own fingerprints (pipeline stage fingerprints, learning-stage
fingerprints, ADR-024 plan membership): the scopes decide only which episodes a collection-level plan must look at
again. They never mark an artifact valid by themselves.
"""
from __future__ import annotations

from typing import Any

from ..learning import comprehension
from ..learning.engine import GROUPING_VERSION
from ..learning.records import (ANSWERS_PROMPT_VERSION, ANSWERS_SCHEMA, KNOWLEDGE_SCHEMA_VERSION,
                                SYNTHESIS_PROMPT_VERSION, SYNTHESIS_SCHEMA, VISUAL_PROMPT_VERSION, VISUAL_SCHEMA)
from ..learning.validate import RULES_VERSION
from ..orchestration.pipeline import STAGE_VERSIONS
from ..util.hashing import fingerprint

SCOPES_VERSION = "dependency-scopes-v1"

# scope -> configuration fields (section, key). A field may belong to several scopes.
SCOPE_FIELDS: dict[str, tuple[tuple[str, str], ...]] = {
    "extraction": (
        ("preprocess", "hwaccel"),
        *(("visual", k) for k in ("periodic_interval_seconds", "important_interval_seconds", "analysis_fps",
                                  "max_analysis_frames", "grid_columns", "cell_change_threshold", "scene_threshold",
                                  "settle_seconds", "dedup_cell_threshold", "merge_tolerance_seconds",
                                  "transcript_guided", "transcript_cue_terms", "colour_sensitive",
                                  "max_frames_per_video", "evidence_format", "preview_max_dimension")),
        *(("alignment", k) for k in ("segment_target_seconds", "segment_max_seconds", "context_cues")),
        *(("transcript", k) for k in ("source_order", "asr_engine", "asr_model", "asr_device", "asr_compute_type",
                                      "min_coverage_ratio")),
    ),
    "visual": (
        ("learning", "visual_group_max_frames"), ("learning", "min_observation_chars"),
        ("learning", "verify_file_access"), ("ai", "task_image"), ("visual", "dedup_cell_threshold"),
        ("visual", "max_reinspection_frames"), ("visual", "max_roi_upscale"),
    ),
    "synthesis": (("learning", "synthesis_reference_frames"), ("domain", "active")),
    "validation": (("learning", "min_observation_chars"),),
    "comprehension": (("learning", "max_comprehension_cases"),),
    "reports": (("security", "redact_pii_in_outputs"),),
    "long_video": tuple(("longvideo", k) for k in ("chunk_seconds", "overlap_seconds", "boundary_search_seconds",
                                                   "max_window_frames")),
    "collection_planning": (
        *(("session", k) for k in ("max_calls_ceiling", "max_episodes_ceiling", "max_duration_hours_ceiling",
                                   "max_disk_growth_mb_ceiling", "max_open_review_items_per_episode",
                                   "max_open_review_items_per_session", "token_estimate_margin")),
        ("collection", "default_depth"), ("learning", "max_followup_calls"), ("batch", "max_videos_per_run"),
    ),
}

# Fields that change how work runs (paths, tools, timeouts, call budgets, locked invariants) but not what an
# artifact contains. Changing ``ai.model`` does not invalidate completed stages, as in V0.3: the model is recorded
# per call in the ledger, and comparing outputs across models is a separate experiment.
OPERATIONAL: tuple[tuple[str, str], ...] = (
    ("meta", "schema_version"),
    *(("workspace", k) for k in ("root", "require_non_system_drive", "min_free_gb")),
    *(("sources", k) for k in ("video_extensions", "subtitle_extensions", "allow_remote_urls", "originals_read_only")),
    *(("preprocess", k) for k in ("ffmpeg", "ffprobe", "subprocess_timeout_seconds")),
    *(("resources", k) for k in ("min_available_ram_mb", "min_free_disk_gb")),
    *(("ai", k) for k in ("provider", "claude_executable", "required_auth_method", "allow_api_key_billing",
                          "call_timeout_seconds", "max_calls_per_run", "max_attempts_per_task", "on_usage_limit",
                          "unattended_batch", "model", "max_frames_per_task", "task_frames")),
    ("learning", "require_human_verified_transcript"), ("learning", "require_critical_coverage"),
    ("learning", "provisional_pathway"),
    ("batch", "sequential"),
    *(("security", k) for k in ("execute_extracted_commands", "treat_content_as_untrusted", "network_access")),
    ("domain", "trading_order_execution"),
    # review aids only: they rank where a person looks and never change evidence, learning or verification
    *(("transcript_review", k) for k in ("min_cue_ms", "max_cue_ms", "max_chars_per_second", "max_gap_seconds",
                                         "max_leading_seconds", "end_tolerance_seconds", "repeat_ngram_words",
                                         "glossary")),
    *(("caption_review", k) for k in ("region_left", "region_top", "region_width", "region_height", "ocr_language",
                                      "verbatim_share", "max_targeted_frames", "asr_python", "asr_model",
                                      "asr_language", "asr_min_ram_mb", "asr_timeout_seconds")),
)

VERSIONS: dict[str, dict[str, Any]] = {
    "extraction": {"stages": STAGE_VERSIONS},
    "visual": {"prompt": VISUAL_PROMPT_VERSION, "schema": fingerprint(VISUAL_SCHEMA)[:12],
               "grouping": GROUPING_VERSION},
    "synthesis": {"prompt": SYNTHESIS_PROMPT_VERSION, "schema": fingerprint(SYNTHESIS_SCHEMA)[:12],
                  "knowledge": KNOWLEDGE_SCHEMA_VERSION},
    "validation": {"rules": RULES_VERSION},
    "comprehension": {"prompt": ANSWERS_PROMPT_VERSION, "schema": fingerprint(ANSWERS_SCHEMA)[:12],
                      "grader": comprehension.GRADER_VERSION},
    "reports": {},
    "long_video": {},
    "collection_planning": {},
}

LEARNING_SCOPES = ("extraction", "visual", "synthesis", "validation", "comprehension")


def scope_fingerprints(cfg) -> dict[str, str]:
    out = {}
    for scope, fields in SCOPE_FIELDS.items():
        values = {f"{s}.{k}": cfg.get(s, k) for s, k in fields}
        out[scope] = fingerprint({"scope": scope, "version": SCOPES_VERSION, "config": values,
                                  "versions": VERSIONS[scope]})
    return out


def learning_fingerprint(cfg) -> str:
    """Everything an episode's learned artifacts can depend on, and nothing else."""
    fps = scope_fingerprints(cfg)
    return fingerprint({k: fps[k] for k in LEARNING_SCOPES})


def changed_scopes(before: dict[str, str], after: dict[str, str]) -> list[str]:
    return sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))


def classified_fields() -> set[tuple[str, str]]:
    return {f for fields in SCOPE_FIELDS.values() for f in fields} | set(OPERATIONAL)
