"""SQLite project database (authoritative state, ADR-005).

* One database per workspace: ``<workspace>/project.sqlite3`` (WAL, foreign keys on).
* Schema versioned through ``meta.schema_version`` with ordered migrations.
* All multi-row writes go through :meth:`ProjectStore.transaction` (BEGIN IMMEDIATE),
  so an interrupted stage leaves no partial rows.
* On open, stages left ``running`` by a crash become ``interrupted`` and are rerun.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from ..util.redact import redact

SCHEMA_VERSION = 11
STAGE_STATES = ("pending", "running", "complete", "failed", "interrupted", "paused", "skipped")

MIGRATIONS: dict[int, str] = {
    1: """
    CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE TABLE workspace (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        name TEXT NOT NULL,
        created_at TEXT NOT NULL,
        uvle_version TEXT NOT NULL
    );
    CREATE TABLE episodes (
        id TEXT PRIMARY KEY,                       -- SRC-<sha256[:12]>
        sha256 TEXT NOT NULL UNIQUE,
        display_name TEXT NOT NULL,
        episode_number INTEGER,
        size_bytes INTEGER NOT NULL,
        duration_seconds REAL,
        width INTEGER, height INTEGER, fps REAL,
        video_codec TEXT, audio_codec TEXT, has_audio INTEGER,
        embedded_subtitle_streams INTEGER NOT NULL DEFAULT 0,
        probe_json TEXT,
        queue_position INTEGER NOT NULL,
        imported_at TEXT NOT NULL
    );
    CREATE TABLE source_files (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        episode_id TEXT NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
        kind TEXT NOT NULL CHECK (kind IN ('video', 'subtitle', 'embedded_subtitle')),
        path TEXT NOT NULL,                        -- absolute local path; never exported
        sha256 TEXT NOT NULL,
        size_bytes INTEGER NOT NULL,
        mtime_ns INTEGER,
        language TEXT,
        format TEXT,
        short_id TEXT NOT NULL,                    -- sha256[:6], used in cue IDs
        registered_at TEXT NOT NULL,
        UNIQUE (episode_id, kind, sha256)
    );
    CREATE TABLE runs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        command TEXT NOT NULL,
        started_at TEXT NOT NULL,
        finished_at TEXT,
        status TEXT NOT NULL,
        config_fingerprint TEXT NOT NULL,
        uvle_version TEXT NOT NULL,
        summary_json TEXT NOT NULL DEFAULT '{}'
    );
    CREATE TABLE config_fingerprints (
        fingerprint TEXT PRIMARY KEY,
        config_json TEXT NOT NULL,
        first_seen TEXT NOT NULL
    );
    CREATE TABLE stages (
        episode_id TEXT NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
        stage TEXT NOT NULL,
        status TEXT NOT NULL,
        fingerprint TEXT,
        attempts INTEGER NOT NULL DEFAULT 0,
        run_id INTEGER REFERENCES runs(id),
        started_at TEXT, finished_at TEXT,
        detail_json TEXT NOT NULL DEFAULT '{}',
        PRIMARY KEY (episode_id, stage)
    );
    CREATE TABLE subtitle_segments (
        id TEXT PRIMARY KEY,                       -- CUE-<src12>-<sub6>-<seq>
        episode_id TEXT NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
        source_file_id INTEGER NOT NULL REFERENCES source_files(id) ON DELETE CASCADE,
        seq INTEGER NOT NULL,
        original_index TEXT,
        start_ms INTEGER NOT NULL, end_ms INTEGER NOT NULL,
        text TEXT NOT NULL,
        raw_text TEXT NOT NULL,
        line_number INTEGER NOT NULL,
        flags_json TEXT NOT NULL DEFAULT '[]'
    );
    CREATE INDEX idx_cues_time ON subtitle_segments(episode_id, start_ms);
    CREATE TABLE subtitle_issues (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        source_file_id INTEGER NOT NULL REFERENCES source_files(id) ON DELETE CASCADE,
        line_number INTEGER NOT NULL,
        severity TEXT NOT NULL CHECK (severity IN ('info', 'warning', 'error')),
        code TEXT NOT NULL,
        message TEXT NOT NULL,
        raw TEXT NOT NULL
    );
    CREATE TABLE frames (
        id TEXT PRIMARY KEY,                       -- FRM-<src12>-t<ms>
        episode_id TEXT NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
        timestamp_ms INTEGER NOT NULL,
        path TEXT NOT NULL,                        -- workspace-relative
        sha256 TEXT NOT NULL,
        width INTEGER NOT NULL, height INTEGER NOT NULL,
        preview_path TEXT, preview_sha256 TEXT,
        reasons_json TEXT NOT NULL,
        change_json TEXT NOT NULL DEFAULT '{}',
        origin TEXT NOT NULL DEFAULT 'selection' CHECK (origin IN ('selection', 'reinspection')),
        UNIQUE (episode_id, timestamp_ms)
    );
    CREATE TABLE suppressed_candidates (
        episode_id TEXT NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
        timestamp_ms INTEGER NOT NULL,
        reasons_json TEXT NOT NULL,
        suppressed_because TEXT NOT NULL,
        duplicate_of_ms INTEGER,
        PRIMARY KEY (episode_id, timestamp_ms)
    );
    CREATE TABLE scene_boundaries (
        id TEXT PRIMARY KEY,                       -- SCN-<src12>-t<ms>
        episode_id TEXT NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
        timestamp_ms INTEGER NOT NULL,
        score REAL NOT NULL
    );
    CREATE TABLE visual_changes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        episode_id TEXT NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
        start_ms INTEGER NOT NULL, settled_ms INTEGER NOT NULL,
        max_cell REAL NOT NULL, changed_cells INTEGER NOT NULL,
        colour_only INTEGER NOT NULL,
        bbox_json TEXT NOT NULL                    -- normalised [x0, y0, x1, y1]
    );
    CREATE TABLE segments (
        id TEXT PRIMARY KEY,                       -- SEG-<src12>-<n>
        episode_id TEXT NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
        seq INTEGER NOT NULL,
        start_ms INTEGER NOT NULL, end_ms INTEGER NOT NULL
    );
    CREATE TABLE alignments (
        episode_id TEXT NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
        frame_id TEXT NOT NULL,
        cue_id TEXT,
        relation TEXT NOT NULL CHECK (relation IN ('during', 'previous', 'next')),
        offset_ms INTEGER NOT NULL,
        segment_id TEXT
    );
    CREATE INDEX idx_align_frame ON alignments(frame_id);
    CREATE TABLE regions (
        id TEXT PRIMARY KEY,                       -- ROI-<src12>-t<ms>-<box6>
        episode_id TEXT NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
        frame_id TEXT,
        timestamp_ms INTEGER NOT NULL,
        box_json TEXT NOT NULL,                    -- normalised [x0, y0, x1, y1]
        upscale INTEGER NOT NULL,
        path TEXT NOT NULL, sha256 TEXT NOT NULL,
        width INTEGER NOT NULL, height INTEGER NOT NULL,
        created_at TEXT NOT NULL
    );
    CREATE TABLE reinspection_requests (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        episode_id TEXT NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
        requested_by TEXT NOT NULL,
        request_json TEXT NOT NULL,
        status TEXT NOT NULL,
        result_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL
    );
    CREATE TABLE ai_tasks (
        id TEXT PRIMARY KEY,
        episode_id TEXT REFERENCES episodes(id) ON DELETE CASCADE,
        kind TEXT NOT NULL,
        status TEXT NOT NULL,
        prompt_version TEXT NOT NULL,
        schema_version TEXT NOT NULL,
        input_fingerprint TEXT NOT NULL,
        package_path TEXT NOT NULL,
        attempts INTEGER NOT NULL DEFAULT 0,
        result_path TEXT,
        validation_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL
    );
    CREATE TABLE ai_calls (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        task_id TEXT NOT NULL REFERENCES ai_tasks(id) ON DELETE CASCADE,
        run_id INTEGER REFERENCES runs(id),
        started_at TEXT NOT NULL, finished_at TEXT,
        duration_ms INTEGER,
        exit_code INTEGER,
        is_error INTEGER,
        outcome TEXT NOT NULL,
        session_id TEXT,
        usage_json TEXT NOT NULL DEFAULT '{}'
    );
    CREATE TABLE issues (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        run_id INTEGER REFERENCES runs(id),
        episode_id TEXT,
        stage TEXT,
        severity TEXT NOT NULL CHECK (severity IN ('info', 'warning', 'error')),
        code TEXT NOT NULL,
        message TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    """,
    # v2: a subtitle edited in place gets a new row; the old row is kept for provenance but marked superseded.
    2: """
    ALTER TABLE source_files ADD COLUMN status TEXT NOT NULL DEFAULT 'active';
    CREATE INDEX source_files_path ON source_files(episode_id, kind, path);
    """,
    # v3 (V0.3): transcript revisions + human review lifecycle, learning stages, knowledge records,
    # findings, evidence coverage and comprehension results. Existing subtitle rows become revisions
    # by the Python step in ProjectStore.migrate (cue text is snapshotted so provenance survives reruns).
    3: """
    CREATE TABLE transcript_revisions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        episode_id TEXT NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
        source_file_id INTEGER NOT NULL UNIQUE REFERENCES source_files(id) ON DELETE CASCADE,
        revision INTEGER NOT NULL,                 -- 1, 2, ... per episode
        sha256 TEXT NOT NULL,
        short_id TEXT NOT NULL,
        cue_count INTEGER NOT NULL DEFAULT 0,
        review_state TEXT NOT NULL DEFAULT 'RAW'
            CHECK (review_state IN ('RAW', 'HUMAN_REVIEW', 'HUMAN_VERIFIED', 'REVISED')),
        previous_revision_id INTEGER REFERENCES transcript_revisions(id),
        registered_at TEXT NOT NULL,
        verified_at TEXT,
        UNIQUE (episode_id, revision)
    );
    CREATE TABLE transcript_revision_cues (
        revision_id INTEGER NOT NULL REFERENCES transcript_revisions(id) ON DELETE CASCADE,
        seq INTEGER NOT NULL,
        cue_id TEXT NOT NULL,
        start_ms INTEGER NOT NULL, end_ms INTEGER NOT NULL,
        text TEXT NOT NULL,
        raw_text TEXT NOT NULL,
        PRIMARY KEY (revision_id, seq)
    );
    CREATE INDEX idx_revision_cues_id ON transcript_revision_cues(cue_id);
    CREATE TABLE transcript_review_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        revision_id INTEGER NOT NULL REFERENCES transcript_revisions(id) ON DELETE CASCADE,
        from_state TEXT, to_state TEXT NOT NULL,
        actor TEXT NOT NULL CHECK (actor IN ('user', 'system')),
        note TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL
    );
    CREATE TABLE learning_stages (
        episode_id TEXT NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
        stage_key TEXT NOT NULL,                   -- visual:g01, synthesis:s01, comprehension:answers, ...
        pass_names TEXT NOT NULL,                  -- logical passes covered, e.g. "2,3"
        status TEXT NOT NULL CHECK (status IN ('pending', 'running', 'complete', 'failed', 'paused',
                                                'rejected', 'interrupted', 'stale')),
        fingerprint TEXT,
        transcript_revision_id INTEGER REFERENCES transcript_revisions(id),
        depends_on_transcript INTEGER NOT NULL,
        task_id TEXT,
        result_path TEXT,
        detail_json TEXT NOT NULL DEFAULT '{}',
        updated_at TEXT NOT NULL,
        PRIMARY KEY (episode_id, stage_key)
    );
    CREATE TABLE knowledge_records (
        id TEXT PRIMARY KEY,                       -- KNW-<src12>-<hash10>
        episode_id TEXT NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
        kind TEXT NOT NULL,
        domain TEXT NOT NULL,
        claim_class TEXT NOT NULL,
        statement TEXT NOT NULL,
        source_video_sha256 TEXT NOT NULL,
        transcript_revision_id INTEGER REFERENCES transcript_revisions(id),
        stage_key TEXT NOT NULL,
        record_json TEXT NOT NULL,
        validation_status TEXT NOT NULL CHECK (validation_status IN
            ('unvalidated', 'supported', 'flagged', 'rejected', 'needs_revalidation', 'superseded')),
        validation_json TEXT NOT NULL DEFAULT '{}',
        record_version INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL
    );
    CREATE INDEX idx_knowledge_episode ON knowledge_records(episode_id, kind);
    CREATE TABLE knowledge_evidence (
        knowledge_id TEXT NOT NULL REFERENCES knowledge_records(id) ON DELETE CASCADE,
        evidence_id TEXT NOT NULL,
        PRIMARY KEY (knowledge_id, evidence_id)
    );
    CREATE TABLE knowledge_status_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        knowledge_id TEXT NOT NULL,
        from_status TEXT, to_status TEXT NOT NULL,
        reason TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    CREATE TABLE findings (
        id TEXT PRIMARY KEY,                       -- FND-<src12>-<hash10>
        episode_id TEXT NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
        classification TEXT NOT NULL CHECK (classification IN ('suspected_transcript_issue',
            'visual_narration_discrepancy', 'internal_instructional_contradiction', 'cross_source_contradiction',
            'unresolved_ambiguity')),
        statement TEXT NOT NULL,
        evidence_json TEXT NOT NULL,
        origin TEXT NOT NULL,                      -- ai:<stage_key> | deterministic | legacy:<task>
        transcript_revision_id INTEGER REFERENCES transcript_revisions(id),
        status TEXT NOT NULL DEFAULT 'open'
            CHECK (status IN ('open', 'stale', 'rejected', 'resolved_by_revision', 'superseded')),
        detail_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL
    );
    CREATE TABLE evidence_coverage (
        episode_id TEXT NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
        evidence_id TEXT NOT NULL,
        importance TEXT NOT NULL CHECK (importance IN ('CRITICAL', 'SUPPORTING', 'CONTEXTUAL', 'REDUNDANT')),
        importance_reason TEXT NOT NULL,
        supplied_in TEXT NOT NULL DEFAULT '[]',
        accessed_in TEXT NOT NULL DEFAULT '[]',
        described_in TEXT NOT NULL DEFAULT '[]',
        cited_by TEXT NOT NULL DEFAULT '[]',
        status TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (episode_id, evidence_id)
    );
    CREATE TABLE comprehension_results (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        episode_id TEXT NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
        case_id TEXT NOT NULL,
        case_json TEXT NOT NULL,
        answer_json TEXT,
        outcome TEXT NOT NULL,
        knowledge_fingerprint TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    """,
    4: """
    CREATE TABLE learning_plans (
        id TEXT PRIMARY KEY,                       -- PLN-<src12>-r<revision>
        episode_id TEXT NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
        revision INTEGER NOT NULL,                 -- 1, 2, ... per episode; a new one only on a plan revision
        source_video_sha256 TEXT NOT NULL,
        config_fingerprint TEXT NOT NULL,          -- grouping algorithm + grouping configuration
        config_json TEXT NOT NULL,
        origin TEXT NOT NULL CHECK (origin IN ('planned', 'recovered')),
        status TEXT NOT NULL CHECK (status IN ('active', 'superseded')),
        reason TEXT NOT NULL DEFAULT '',
        detail_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL,
        superseded_at TEXT,
        UNIQUE (episode_id, revision)
    );
    CREATE TABLE visual_groups (
        plan_id TEXT NOT NULL REFERENCES learning_plans(id) ON DELETE CASCADE,
        stage_key TEXT NOT NULL,                   -- stable group ID: visual:g01, visual:r2g01, visual:x<hash>
        episode_id TEXT NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
        kind TEXT NOT NULL CHECK (kind IN ('base', 'followup')),
        seq INTEGER NOT NULL,
        frame_ids_json TEXT NOT NULL,              -- ordered membership; never rewritten once defined
        frame_hashes_json TEXT NOT NULL,           -- [[frame_id, sha256, importance]] at definition
        source_video_sha256 TEXT NOT NULL,
        transcript_dependency TEXT NOT NULL,       -- 'none': visual passes never see the transcript
        prompt_version TEXT NOT NULL,
        schema_version TEXT NOT NULL,
        config_fingerprint TEXT NOT NULL,
        defined_fingerprint TEXT NOT NULL,         -- input fingerprint when the group was defined
        input_fingerprint TEXT,                    -- input fingerprint of the completed output
        input_hashes_json TEXT,                    -- [[frame_id, sha256, importance]] of the completed output
        output_fingerprint TEXT,                   -- sha256 of result.json of the completed output
        status TEXT NOT NULL CHECK (status IN ('defined', 'complete')),
        origin TEXT NOT NULL CHECK (origin IN ('planned', 'recovered', 'followup')),
        run_id INTEGER,
        task_id TEXT,
        detail_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL,
        completed_at TEXT,
        PRIMARY KEY (plan_id, stage_key)
    );
    CREATE INDEX idx_visual_groups_episode ON visual_groups(episode_id, kind, seq);
    """,
    5: """
    CREATE TABLE episode_learning_settings (
        episode_id TEXT PRIMARY KEY REFERENCES episodes(id) ON DELETE CASCADE,
        domain TEXT NOT NULL,
        origin TEXT NOT NULL,                      -- first_run | backfilled_from_knowledge | changed
        detail_json TEXT NOT NULL DEFAULT '{}',    -- provenance (backfill evidence, previous domains)
        updated_at TEXT NOT NULL
    );
    CREATE TABLE comprehension_regrades (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        episode_id TEXT NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
        result_id INTEGER NOT NULL REFERENCES comprehension_results(id) ON DELETE CASCADE,
        case_id TEXT NOT NULL,
        grader_version TEXT NOT NULL,
        original_outcome TEXT NOT NULL,
        outcome TEXT NOT NULL,
        knowledge_fingerprint TEXT NOT NULL,
        detail_json TEXT NOT NULL DEFAULT '{}',    -- semantic class, rule, evaluator and source provenance
        created_at TEXT NOT NULL,
        UNIQUE (result_id, grader_version)
    );
    CREATE TABLE coverage_resolutions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        episode_id TEXT NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
        evidence_id TEXT NOT NULL,                 -- the frame whose observation asked for a closer look
        flagged_in TEXT NOT NULL,                  -- visual stage key that flagged it
        request_id INTEGER NOT NULL,               -- reinspection_requests.id issued by that stage
        resolved_by_json TEXT NOT NULL,            -- clearly described reinspection frames and their stages
        rule_version TEXT NOT NULL,
        detail_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL,
        UNIQUE (episode_id, evidence_id, request_id, rule_version)
    );
    """,
    6: """
    CREATE TABLE human_adjudications (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        episode_id TEXT NOT NULL REFERENCES episodes(id) ON DELETE CASCADE,
        adjudication_set TEXT NOT NULL,            -- one reviewed package, e.g. EP91-V03-final
        subject_kind TEXT NOT NULL CHECK (subject_kind IN ('comprehension_case', 'knowledge_record', 'coverage_item')),
        subject_id TEXT NOT NULL,
        subject_ref TEXT,                          -- comprehension_results.id or coverage_resolutions.id judged
        subject_sha256 TEXT NOT NULL,              -- hash of the exact stored answer / record / resolution judged
        decision TEXT NOT NULL,
        dimensions_json TEXT NOT NULL DEFAULT '{}',
        findings_json TEXT NOT NULL DEFAULT '[]',
        deterministic_json TEXT NOT NULL DEFAULT '{}',   -- facts computed by UVLE at recording time
        note TEXT NOT NULL DEFAULT '',
        provenance_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        UNIQUE (adjudication_set, subject_kind, subject_id)
    );
    CREATE INDEX idx_human_adjudications_subject ON human_adjudications(subject_kind, subject_id);
    """,
    7: """
    CREATE TABLE collections (
        id TEXT PRIMARY KEY,                       -- COL-<random>, stable for the collection's lifetime
        name TEXT NOT NULL UNIQUE,
        description TEXT NOT NULL DEFAULT '',
        default_depth INTEGER NOT NULL DEFAULT 1 CHECK (default_depth BETWEEN 0 AND 3),
        created_at TEXT NOT NULL,
        detail_json TEXT NOT NULL DEFAULT '{}'
    );
    CREATE TABLE collection_entries (
        id TEXT PRIMARY KEY,                       -- CEP-<random>: the episode's identity in the collection
        collection_id TEXT NOT NULL REFERENCES collections(id),
        position INTEGER NOT NULL,                 -- user-defined order; never inferred from file names
        label TEXT NOT NULL DEFAULT '',
        episode_number INTEGER,
        depth_override INTEGER CHECK (depth_override IS NULL OR depth_override BETWEEN 0 AND 3),
        status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'removed')),
        created_at TEXT NOT NULL,
        UNIQUE (collection_id, position)
    );
    CREATE TABLE collection_entry_sources (
        entry_id TEXT NOT NULL REFERENCES collection_entries(id),
        revision INTEGER NOT NULL,
        episode_id TEXT NOT NULL REFERENCES episodes(id),
        source_sha256 TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('current', 'superseded')),
        reason TEXT NOT NULL DEFAULT '',
        recorded_at TEXT NOT NULL,
        PRIMARY KEY (entry_id, revision)
    );
    CREATE INDEX idx_entry_sources_episode ON collection_entry_sources(episode_id);
    CREATE TABLE collection_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        collection_id TEXT NOT NULL REFERENCES collections(id),
        entry_id TEXT,
        kind TEXT NOT NULL,
        actor TEXT NOT NULL,
        detail_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL
    );
    CREATE TABLE episode_acceptances (
        id INTEGER PRIMARY KEY AUTOINCREMENT,      -- append-only; the latest one bound to the current fingerprint counts
        entry_id TEXT NOT NULL REFERENCES collection_entries(id),
        episode_id TEXT NOT NULL REFERENCES episodes(id),
        learning_fingerprint TEXT NOT NULL,
        depth INTEGER NOT NULL,
        note TEXT NOT NULL DEFAULT '',
        actor TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    CREATE TABLE learning_sessions (
        id TEXT PRIMARY KEY,                       -- SES-<sha256 of the canonical manifest>[:16]
        collection_id TEXT NOT NULL REFERENCES collections(id),
        manifest_json TEXT NOT NULL,               -- never edited; an extension adds a new manifest revision
        manifest_sha256 TEXT NOT NULL,
        manifest_revision INTEGER NOT NULL DEFAULT 1,
        state TEXT NOT NULL CHECK (state IN ('DRAFT', 'PLANNED', 'APPROVED', 'RUNNING', 'PAUSED', 'REVIEW_REQUIRED',
            'BUDGET_EXHAUSTED', 'USAGE_LIMIT', 'INTERRUPTED', 'COMPLETED', 'CANCELLED', 'FAILED', 'EXPIRED', 'VOID')),
        pause_reason TEXT,
        current_entry TEXT,
        current_task TEXT,
        checkpoint_json TEXT NOT NULL DEFAULT '{}',
        expires_at TEXT NOT NULL,
        started_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE TABLE session_manifests (
        session_id TEXT NOT NULL REFERENCES learning_sessions(id),
        revision INTEGER NOT NULL,
        manifest_json TEXT NOT NULL,
        manifest_sha256 TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY (session_id, revision)
    );
    CREATE TABLE session_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,      -- append-only
        session_id TEXT NOT NULL REFERENCES learning_sessions(id),
        kind TEXT NOT NULL,
        from_state TEXT,
        to_state TEXT,
        actor TEXT NOT NULL,
        detail_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL
    );
    CREATE TABLE session_approvals (
        id INTEGER PRIMARY KEY AUTOINCREMENT,      -- append-only authorization provenance
        session_id TEXT NOT NULL REFERENCES learning_sessions(id),
        kind TEXT NOT NULL CHECK (kind IN ('approval', 'resume_confirmation', 'execution_confirmation', 'extension',
            'recovery_decision', 'cancellation')),
        manifest_revision INTEGER NOT NULL,
        manifest_sha256 TEXT NOT NULL,
        scope_json TEXT NOT NULL,
        actor TEXT NOT NULL,
        confirmed_by TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    CREATE TABLE session_invocations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id TEXT NOT NULL REFERENCES learning_sessions(id),
        seq INTEGER NOT NULL,
        episode_id TEXT NOT NULL,
        task_id TEXT NOT NULL,
        purpose TEXT NOT NULL CHECK (purpose IN ('task', 'retry', 'reinspection')),
        state TEXT NOT NULL CHECK (state IN ('reserved', 'attempted', 'completed', 'failed', 'unknown', 'released')),
        ai_call_id INTEGER,
        outcome TEXT,
        usage_json TEXT NOT NULL DEFAULT '{}',
        estimate_json TEXT NOT NULL DEFAULT '{}',
        wall_ms INTEGER,
        disk_bytes INTEGER,
        resolution TEXT,
        reserved_at TEXT NOT NULL,
        attempted_at TEXT,
        finished_at TEXT,
        UNIQUE (session_id, seq)
    );
    ALTER TABLE ai_calls ADD COLUMN learning_session_id TEXT;
    ALTER TABLE ai_calls ADD COLUMN session_invocation_id INTEGER;
    CREATE TABLE review_items (
        id TEXT PRIMARY KEY,                       -- RVI-<sha256 of class, episode and subject>[:16]
        collection_id TEXT,
        entry_id TEXT,
        episode_id TEXT,
        class TEXT NOT NULL,
        blocking INTEGER NOT NULL,
        scope TEXT NOT NULL,
        subject_kind TEXT NOT NULL,
        subject_id TEXT NOT NULL,
        state TEXT NOT NULL CHECK (state IN ('open', 'decided', 'cleared', 'superseded')),
        priority INTEGER NOT NULL,
        policy_version TEXT NOT NULL,
        detail_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE INDEX idx_review_items_episode ON review_items(episode_id, state);
    CREATE TABLE review_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,      -- append-only review history
        item_id TEXT NOT NULL REFERENCES review_items(id),
        kind TEXT NOT NULL,
        from_state TEXT,
        to_state TEXT,
        actor TEXT NOT NULL,
        detail_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL
    );
    CREATE TABLE media_chunks (
        id TEXT PRIMARY KEY,                       -- CHK-<episode short>-<start_ms>-<end_ms>-<plan fingerprint>
        episode_id TEXT NOT NULL REFERENCES episodes(id),
        seq INTEGER NOT NULL,
        start_ms INTEGER NOT NULL,
        end_ms INTEGER NOT NULL,
        context_start_ms INTEGER NOT NULL,
        context_end_ms INTEGER NOT NULL,
        chunking_version TEXT NOT NULL,
        source_sha256 TEXT NOT NULL,
        boundary_reason TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL CHECK (status IN ('pending', 'complete', 'failed')),
        summary_json TEXT NOT NULL DEFAULT '{}',
        plan_fingerprint TEXT NOT NULL,            -- chunk length, overlap, search distance, version
        updated_at TEXT NOT NULL,
        UNIQUE (episode_id, plan_fingerprint, seq)
    );
    CREATE TABLE coverage_ledger (
        id INTEGER PRIMARY KEY AUTOINCREMENT,      -- append-only; the current state is the latest row per subject
        episode_id TEXT NOT NULL REFERENCES episodes(id),
        subject_kind TEXT NOT NULL,
        subject_id TEXT NOT NULL,
        chunk_id TEXT,
        start_ms INTEGER,
        end_ms INTEGER,
        disposition TEXT NOT NULL,
        importance TEXT,
        reason TEXT NOT NULL DEFAULT '',
        rule_version TEXT NOT NULL,
        stage_key TEXT,
        task_id TEXT,
        detail_json TEXT NOT NULL DEFAULT '{}',
        recorded_at TEXT NOT NULL
    );
    CREATE INDEX idx_ledger_subject ON coverage_ledger(episode_id, subject_kind, subject_id, id);
    CREATE TABLE depth_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,      -- append-only
        collection_id TEXT NOT NULL REFERENCES collections(id),
        entry_id TEXT,
        from_level INTEGER,
        to_level INTEGER,
        reason TEXT NOT NULL DEFAULT '',
        actor TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    """,
    # V0.4 / V0.4.1: local library discovery, the global knowledge index and compiled Agent Skills (ADR-033..036).
    8: """
    CREATE TABLE library_scans (
        id TEXT PRIMARY KEY,                       -- SCN-<sha256 of the manifest content>[:12]
        root_path TEXT NOT NULL,                   -- the user-selected directory (local, private)
        manifest_path TEXT NOT NULL,               -- workspace-relative
        manifest_sha256 TEXT NOT NULL,
        summary_json TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    CREATE TABLE library_roots (
        collection_id TEXT PRIMARY KEY REFERENCES collections(id),
        root_path TEXT NOT NULL,
        last_scan_id TEXT,
        updated_at TEXT NOT NULL
    );
    CREATE TABLE library_hash_cache (
        path_key TEXT PRIMARY KEY,                 -- normcase of the absolute path
        size_bytes INTEGER NOT NULL,
        mtime_ns INTEGER NOT NULL,
        sha256 TEXT NOT NULL,
        hashed_at TEXT NOT NULL
    );
    CREATE TABLE global_knowledge (
        knowledge_id TEXT PRIMARY KEY REFERENCES knowledge_records(id),
        episode_id TEXT NOT NULL REFERENCES episodes(id),
        kind TEXT NOT NULL,
        attribution TEXT NOT NULL,
        claim_class TEXT NOT NULL,
        role TEXT NOT NULL CHECK (role IN ('authoritative', 'clarification_only', 'excluded')),
        role_reason TEXT NOT NULL,
        record_sha256 TEXT NOT NULL,
        index_fingerprint TEXT NOT NULL,           -- record digest + role + index version
        terms_json TEXT NOT NULL DEFAULT '[]',
        index_version TEXT NOT NULL,
        indexed_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE INDEX idx_global_knowledge_episode ON global_knowledge(episode_id, role);
    CREATE TABLE knowledge_terms (
        knowledge_id TEXT NOT NULL REFERENCES global_knowledge(knowledge_id) ON DELETE CASCADE,
        term TEXT NOT NULL,
        PRIMARY KEY (knowledge_id, term)
    );
    CREATE INDEX idx_knowledge_terms_term ON knowledge_terms(term);
    CREATE TABLE knowledge_concepts (
        id TEXT PRIMARY KEY,                       -- CON-<sha256 of the normalised label>[:12]
        label TEXT NOT NULL,
        normalized TEXT NOT NULL UNIQUE,
        created_at TEXT NOT NULL
    );
    CREATE TABLE knowledge_concept_links (
        knowledge_id TEXT NOT NULL REFERENCES global_knowledge(knowledge_id) ON DELETE CASCADE,
        concept_id TEXT NOT NULL REFERENCES knowledge_concepts(id),
        how TEXT NOT NULL,                         -- term_field | defined_term_mention
        PRIMARY KEY (knowledge_id, concept_id)
    );
    CREATE TABLE knowledge_relations (
        id TEXT PRIMARY KEY,                       -- REL-<sha256 of from, to, relation, method>[:16]
        from_id TEXT NOT NULL,
        to_id TEXT NOT NULL,
        to_kind TEXT NOT NULL CHECK (to_kind IN ('knowledge', 'concept')),
        relation TEXT NOT NULL CHECK (relation IN ('introduces', 'defines', 'explains', 'demonstrates', 'extends',
            'clarifies', 'reinforces', 'contradicts', 'qualifies', 'supersedes', 'depends_on', 'example_of',
            'possible_duplicate')),
        origin TEXT NOT NULL CHECK (origin IN ('source_record', 'deterministic_candidate', 'human')),
        status TEXT NOT NULL CHECK (status IN ('candidate', 'source_stated', 'confirmed', 'rejected', 'stale')),
        method TEXT NOT NULL,
        score REAL,
        basis_fingerprint TEXT NOT NULL,           -- digests of both ends when it was derived
        detail_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE INDEX idx_knowledge_relations_from ON knowledge_relations(from_id);
    CREATE INDEX idx_knowledge_relations_to ON knowledge_relations(to_id);
    CREATE TABLE knowledge_relation_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,      -- append-only
        relation_id TEXT NOT NULL REFERENCES knowledge_relations(id),
        from_status TEXT,
        to_status TEXT NOT NULL,
        actor TEXT NOT NULL,
        note TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL
    );
    CREATE TABLE knowledge_index_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,      -- append-only revision history of the global index
        knowledge_id TEXT NOT NULL,
        event TEXT NOT NULL,                       -- indexed | updated | role_changed | removed
        detail_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL
    );
    CREATE TABLE skill_builds (
        id TEXT PRIMARY KEY,                       -- SKB-<skill>-v<version>
        skill_name TEXT NOT NULL,
        version INTEGER NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('generated_draft', 'source_grounded_draft', 'reviewed', 'released',
            'withdrawn')),
        compiler_version TEXT NOT NULL,
        spec_sha256 TEXT NOT NULL,
        collection_id TEXT REFERENCES collections(id),
        package_path TEXT NOT NULL,                -- workspace-relative, immutable once written
        package_sha256 TEXT NOT NULL,
        dependency_fingerprint TEXT NOT NULL,
        manifest_json TEXT NOT NULL,
        validation_json TEXT NOT NULL,
        parent_build_id TEXT,
        created_at TEXT NOT NULL,
        UNIQUE (skill_name, version)
    );
    CREATE TABLE skill_modules (
        build_id TEXT NOT NULL REFERENCES skill_builds(id),
        path TEXT NOT NULL,
        sha256 TEXT NOT NULL,
        dependency_fingerprint TEXT NOT NULL,
        PRIMARY KEY (build_id, path)
    );
    CREATE TABLE skill_status_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,      -- append-only
        build_id TEXT NOT NULL REFERENCES skill_builds(id),
        from_status TEXT,
        to_status TEXT NOT NULL,
        actor TEXT NOT NULL,
        note TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL
    );
    """,
    9: """
    CREATE TABLE transcript_assessments (                -- cache of deterministic findings; never a verification
        revision_id INTEGER NOT NULL REFERENCES transcript_revisions(id) ON DELETE CASCADE,
        rules_version TEXT NOT NULL,
        rules_sha256 TEXT NOT NULL,
        summary_json TEXT NOT NULL,
        findings_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY (revision_id, rules_sha256)
    );
    CREATE TABLE transcript_cue_reviews (                -- append-only; the user's own cue/range decisions
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        revision_id INTEGER NOT NULL REFERENCES transcript_revisions(id) ON DELETE CASCADE,
        seq INTEGER NOT NULL,
        cue_sha256 TEXT NOT NULL,                        -- binds the decision to the exact cue content and timing
        start_ms INTEGER NOT NULL, end_ms INTEGER NOT NULL,
        decision TEXT NOT NULL CHECK (decision IN ('checked_ok', 'needs_correction', 'uncertain', 'cleared')),
        concerns_json TEXT NOT NULL DEFAULT '[]',
        note TEXT NOT NULL DEFAULT '',
        evidence TEXT NOT NULL DEFAULT '',
        actor TEXT NOT NULL CHECK (actor = 'user'),
        batch_id TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    CREATE INDEX idx_cue_reviews_revision ON transcript_cue_reviews(revision_id, seq);
    """,
    10: """
    CREATE TABLE caption_reads (                         -- text read from a frame's caption region (untrusted data)
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        episode_id TEXT NOT NULL REFERENCES episodes(id),
        source_sha256 TEXT NOT NULL,
        timestamp_ms INTEGER NOT NULL,
        frame_id TEXT,                                   -- the retained frame it was read from, if any
        origin TEXT NOT NULL CHECK (origin IN ('retained', 'targeted')),
        image_path TEXT NOT NULL,                        -- workspace-relative
        crop_json TEXT NOT NULL,                         -- [x, y, width, height] in frame pixels
        scale REAL NOT NULL,
        engine TEXT NOT NULL,                            -- engine, language, OS build and script hash
        lines_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        UNIQUE (episode_id, source_sha256, timestamp_ms, origin, crop_json, scale, engine, image_path)
    );
    CREATE TABLE asr_runs (                              -- machine-generated comparison evidence, never a verification
        episode_id TEXT NOT NULL REFERENCES episodes(id),
        source_sha256 TEXT NOT NULL,
        config_sha256 TEXT NOT NULL,                     -- model content, language, interpreter, helper version
        meta_json TEXT NOT NULL,
        segments_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY (episode_id, source_sha256, config_sha256)
    );
    CREATE TABLE transcript_comparisons (                -- findings and proposals for one exact revision
        revision_id INTEGER NOT NULL REFERENCES transcript_revisions(id) ON DELETE CASCADE,
        inputs_sha256 TEXT NOT NULL,
        engine TEXT NOT NULL,
        is_current INTEGER NOT NULL DEFAULT 0,
        summary_json TEXT NOT NULL,
        results_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY (revision_id, inputs_sha256)
    );
    """,
    11: """
    CREATE TABLE transcript_origins (                    -- the owner's statement of how the subtitles were made
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        collection_id TEXT NOT NULL REFERENCES collections(id),
        origin TEXT NOT NULL,
        note TEXT NOT NULL,
        declared_at TEXT NOT NULL
    );
    CREATE TABLE transcript_reconciliations (            -- machine-generated artifacts, never a transcript revision
        id TEXT PRIMARY KEY,
        revision_id INTEGER NOT NULL REFERENCES transcript_revisions(id) ON DELETE CASCADE,
        comparison_sha256 TEXT NOT NULL,
        is_current INTEGER NOT NULL DEFAULT 0,
        result_json TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    CREATE INDEX idx_reconciliations_revision ON transcript_reconciliations(revision_id, is_current);
    CREATE TABLE claim_reviews (                         -- append-only decisions about single knowledge records
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        knowledge_id TEXT NOT NULL REFERENCES knowledge_records(id),
        episode_id TEXT NOT NULL REFERENCES episodes(id),
        record_sha256 TEXT NOT NULL,
        decision TEXT NOT NULL CHECK (decision IN ('claim_confirmed', 'claim_rejected', 'needs_correction', 'uncertain')),
        note TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    """,
}


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class StoreError(RuntimeError):
    pass


class ProjectStore:
    def __init__(self, path: Path):
        self.path = path
        self.conn = sqlite3.connect(str(path), isolation_level=None, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self._depth = 0
        self._views = 0
        self._on_close: list = []
        self.generation = 0        # bumped when a view or transaction ends with a rollback (see snapshot_token)

    # -- lifecycle -------------------------------------------------------
    @classmethod
    def create(cls, path: Path, name: str, uvle_version: str) -> "ProjectStore":
        if path.exists():
            raise StoreError(f"database already exists: {path}")
        store = cls(path)
        store.migrate()
        with store.transaction():
            store.conn.execute("INSERT INTO workspace(id, name, created_at, uvle_version) VALUES (1, ?, ?, ?)",
                               (name, now(), uvle_version))
        return store

    @classmethod
    def open(cls, path: Path, *, recover: bool = True) -> "ProjectStore":
        if not path.is_file():
            raise StoreError(f"no project database at {path}")
        store = cls(path)
        try:
            store.migrate()
            if recover:                         # views must not mark another process's running work
                store.recover_interrupted()
        except BaseException:
            store.close()
            raise
        return store

    def on_close(self, callback) -> None:
        """Run ``callback`` once, after the connection is closed (the workspace coordination lock, ADR-041)."""
        self._on_close.append(callback)

    def close(self) -> None:
        self.conn.close()
        while self._on_close:
            self._on_close.pop()()

    def schema_version(self) -> int:
        exists = self.conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='meta'").fetchone()
        if not exists:
            return 0
        row = self.conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        return int(row["value"]) if row else 0

    def migrate(self) -> None:
        current = self.schema_version()
        if current > SCHEMA_VERSION:
            raise StoreError(f"database schema {current} is newer than this UVLE ({SCHEMA_VERSION})")
        if 0 < current < SCHEMA_VERSION:
            self.backup_before_migration(current)
        for version in range(current + 1, SCHEMA_VERSION + 1):
            with self.transaction():
                for statement in _split_sql(MIGRATIONS[version]):
                    self.conn.execute(statement)
                if version == 3:
                    self._backfill_revisions()
                if version == 5:
                    self._backfill_learning_domains()
                self.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', ?)",
                                  (str(version),))

    def backup_before_migration(self, current: int) -> Path:
        """Consistent copy of an existing database before it is migrated (SQLite backup API), next to it under
        ``backups/``. Migrations are transactional per version; the copy additionally keeps the pre-migration state of
        an accepted workspace."""
        folder = self.path.parent / "backups"
        folder.mkdir(exist_ok=True)
        stamp = now().replace(":", "").replace("-", "").replace(".", "")[:15]
        target = folder / f"pre-schema{SCHEMA_VERSION}-from{current}-{stamp}.sqlite3"
        dest = sqlite3.connect(str(target))
        try:
            self.conn.backup(dest)
        finally:
            dest.close()
        return target

    def recover_interrupted(self) -> int:
        with self.transaction():
            cursor = self.conn.execute(
                "UPDATE stages SET status='interrupted', finished_at=? WHERE status='running'", (now(),))
            self.conn.execute("UPDATE runs SET status='interrupted', finished_at=? WHERE status='running'", (now(),))
            self.conn.execute("UPDATE ai_tasks SET status='interrupted', updated_at=? WHERE status='running'", (now(),))
            if self.schema_version() >= 3:
                self.conn.execute("UPDATE learning_stages SET status='interrupted', updated_at=? WHERE status='running'",
                                  (now(),))
            if self.schema_version() >= 7:
                self._recover_sessions()
        return cursor.rowcount

    def _recover_sessions(self) -> None:
        """A session still RUNNING when the database is opened belongs to a process that ended (crash, kill,
        restart). Its reserved-but-unstarted invocations are released; an invocation that was started but has no
        recorded outcome becomes ``unknown`` and is never retried automatically (V0.3.2, ADR-026 §3.5)."""
        from ..util.filelock import is_held, session_lock_path
        stamp = now()
        for row in self.conn.execute("SELECT id FROM learning_sessions WHERE state='RUNNING'").fetchall():
            if is_held(session_lock_path(self.path, row["id"])):
                continue                        # a live process is running it
            self.conn.execute("UPDATE session_invocations SET state='released', finished_at=? WHERE session_id=? AND "
                              "state='reserved'", (stamp, row["id"]))
            unknown = self.conn.execute("UPDATE session_invocations SET state='unknown', finished_at=? WHERE "
                                        "session_id=? AND state='attempted'", (stamp, row["id"])).rowcount
            self.conn.execute("UPDATE learning_sessions SET state='INTERRUPTED', pause_reason=?, updated_at=? WHERE "
                              "id=?", ("process ended while running" + (f"; {unknown} invocation(s) with unknown "
                                       "outcome" if unknown else ""), stamp, row["id"]))
            self.conn.execute("INSERT INTO session_events(session_id, kind, from_state, to_state, actor, detail_json, "
                              "created_at) VALUES (?, 'interrupted', 'RUNNING', 'INTERRUPTED', 'system', ?, ?)",
                              (row["id"], json.dumps({"unknown_invocations": unknown}), stamp))

    def _backfill_learning_domains(self) -> None:
        """v5 migration step. The domain is recorded only where stored data states it unambiguously: every
        knowledge record of the episode carries the same domain. Episodes without records, or with mixed domains,
        stay unknown (no row); nothing is guessed from configuration (ADR-025)."""
        stamp = now()
        for row in self.conn.execute(
                "SELECT episode_id, MIN(domain) AS domain, COUNT(*) AS n, COUNT(DISTINCT stage_key) AS stages "
                "FROM knowledge_records GROUP BY episode_id HAVING COUNT(DISTINCT domain) = 1").fetchall():
            detail = {"method": "all knowledge records of the episode carry this domain", "records": row["n"],
                      "stages": row["stages"]}
            self.conn.execute("INSERT INTO episode_learning_settings(episode_id, domain, origin, detail_json, "
                              "updated_at) VALUES (?, ?, 'backfilled_from_knowledge', ?, ?)",
                              (row["episode_id"], row["domain"], json.dumps(detail), stamp))

    def _backfill_revisions(self) -> None:
        """v3 migration step: register every existing subtitle file as a transcript revision (RAW, or REVISED
        when superseded) and snapshot the cues that are currently stored for it. No state is inferred as
        human-verified: verification only ever comes from an explicit user command."""
        stamp = now()
        counters: dict[str, int] = {}
        previous: dict[str, int] = {}
        for row in self.conn.execute("SELECT * FROM source_files WHERE kind IN ('subtitle', 'embedded_subtitle') "
                                     "ORDER BY episode_id, id").fetchall():
            ep = row["episode_id"]
            counters[ep] = counters.get(ep, 0) + 1
            state = "REVISED" if row["status"] == "superseded" else "RAW"
            cur = self.conn.execute(
                "INSERT INTO transcript_revisions(episode_id, source_file_id, revision, sha256, short_id, review_state, "
                "previous_revision_id, registered_at) VALUES (?,?,?,?,?,?,?,?)",
                (ep, row["id"], counters[ep], row["sha256"], row["short_id"], state, previous.get(ep),
                 row["registered_at"]))
            rev_id = int(cur.lastrowid)
            previous[ep] = rev_id
            cues = self.conn.execute("SELECT * FROM subtitle_segments WHERE source_file_id=? ORDER BY seq",
                                     (row["id"],)).fetchall()
            for c in cues:
                self.conn.execute("INSERT INTO transcript_revision_cues VALUES (?,?,?,?,?,?,?)",
                                  (rev_id, c["seq"], c["id"], c["start_ms"], c["end_ms"], c["text"], c["raw_text"]))
            self.conn.execute("UPDATE transcript_revisions SET cue_count=? WHERE id=?", (len(cues), rev_id))
            self.conn.execute("INSERT INTO transcript_review_events(revision_id, from_state, to_state, actor, note, "
                              "created_at) VALUES (?,?,?,?,?,?)",
                              (rev_id, None, state, "system", "registered by schema v3 migration", stamp))

    @contextmanager
    def view(self) -> Iterator[sqlite3.Connection]:
        """A logically read-only scope (ADR-025): anything written inside it is rolled back on exit. Nested
        ``transaction()`` calls neither begin nor commit while it is open."""
        if self._depth == 0:
            self.conn.execute("BEGIN")
        else:
            self.conn.execute("SAVEPOINT uvle_view")
        self._depth += 1
        self._views += 1
        try:
            yield self.conn
        finally:
            self._depth -= 1
            self._views -= 1
            if self._depth == 0:
                self.conn.execute("ROLLBACK")
            else:
                self.conn.execute("ROLLBACK TO uvle_view")
                self.conn.execute("RELEASE uvle_view")
            self.generation += 1

    def snapshot_token(self) -> tuple[int, int, int]:
        """Identifies the database state seen by this connection: ``PRAGMA data_version`` changes when another
        connection commits, ``total_changes`` when this one writes, ``generation`` when a rollback reverts this
        connection's writes (``total_changes`` never goes back). Equal tokens mean nothing was written in
        between, so derived values may be reused (V0.3.1 snapshot-scoped memoization)."""
        return (self.conn.execute("PRAGMA data_version").fetchone()[0], self.conn.total_changes, self.generation)

    @property
    def in_view(self) -> bool:
        return self._views > 0

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Re-entrant transaction: the outermost level commits or rolls back."""
        if self._depth == 0:
            self.conn.execute("BEGIN IMMEDIATE")
        self._depth += 1
        try:
            yield self.conn
        except BaseException:
            self._depth -= 1
            if self._depth == 0:
                self.conn.execute("ROLLBACK")
                self.generation += 1
            raise
        else:
            self._depth -= 1
            if self._depth == 0:
                self.conn.execute("COMMIT")

    # -- helpers -----------------------------------------------------------
    def query(self, sql: str, params: tuple | dict = ()) -> list[sqlite3.Row]:
        return self.conn.execute(sql, params).fetchall()

    def one(self, sql: str, params: tuple | dict = ()) -> sqlite3.Row | None:
        return self.conn.execute(sql, params).fetchone()

    def workspace_name(self) -> str:
        row = self.one("SELECT name FROM workspace WHERE id=1")
        return row["name"] if row else "?"

    def register_config(self, fingerprint: str, config: dict) -> None:
        with self.transaction():
            self.conn.execute("INSERT OR IGNORE INTO config_fingerprints(fingerprint, config_json, first_seen) "
                              "VALUES (?, ?, ?)", (fingerprint, json.dumps(config, sort_keys=True), now()))

    def start_run(self, command: str, config_fingerprint: str, uvle_version: str) -> int:
        with self.transaction():
            cur = self.conn.execute("INSERT INTO runs(command, started_at, status, config_fingerprint, uvle_version) "
                                    "VALUES (?, ?, 'running', ?, ?)", (command, now(), config_fingerprint, uvle_version))
        return int(cur.lastrowid)

    def finish_run(self, run_id: int, status: str, summary: dict[str, Any]) -> None:
        with self.transaction():
            self.conn.execute("UPDATE runs SET status=?, finished_at=?, summary_json=? WHERE id=?",
                              (status, now(), json.dumps(summary, sort_keys=True, default=str), run_id))

    def issue(self, severity: str, code: str, message: str, *, run_id: int | None = None,
              episode_id: str | None = None, stage: str | None = None) -> None:
        with self.transaction():
            self.conn.execute("INSERT INTO issues(run_id, episode_id, stage, severity, code, message, created_at) "
                              "VALUES (?, ?, ?, ?, ?, ?, ?)", (run_id, episode_id, stage, severity, code, redact(message), now()))

    # -- stages ------------------------------------------------------------
    def stage(self, episode_id: str, stage: str) -> sqlite3.Row | None:
        return self.one("SELECT * FROM stages WHERE episode_id=? AND stage=?", (episode_id, stage))

    def set_stage(self, episode_id: str, stage: str, status: str, *, fingerprint: str | None = None,
                  run_id: int | None = None, detail: dict | None = None) -> None:
        if status not in STAGE_STATES:
            raise StoreError(f"invalid stage status {status}")
        stamp = now()
        with self.transaction():
            existing = self.stage(episode_id, stage)
            if existing is None:
                self.conn.execute(
                    "INSERT INTO stages(episode_id, stage, status, fingerprint, attempts, run_id, started_at, "
                    "finished_at, detail_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (episode_id, stage, status, fingerprint, 1 if status == "running" else 0, run_id,
                     stamp if status == "running" else None, None if status == "running" else stamp,
                     json.dumps(detail or {}, sort_keys=True, default=str)))
            else:
                attempts = existing["attempts"] + (1 if status == "running" else 0)
                self.conn.execute(
                    "UPDATE stages SET status=?, fingerprint=COALESCE(?, fingerprint), attempts=?, run_id=COALESCE(?, run_id), "
                    "started_at=CASE WHEN ?='running' THEN ? ELSE started_at END, "
                    "finished_at=CASE WHEN ?='running' THEN NULL ELSE ? END, "
                    "detail_json=CASE WHEN ? IS NULL THEN detail_json ELSE ? END "
                    "WHERE episode_id=? AND stage=?",
                    (status, fingerprint, attempts, run_id, status, stamp, status, stamp,
                     None if detail is None else 1, json.dumps(detail or {}, sort_keys=True, default=str),
                     episode_id, stage))

    def invalidate_stages(self, episode_id: str, stages: list[str]) -> None:
        with self.transaction():
            for stage in stages:
                self.conn.execute("UPDATE stages SET status='pending', fingerprint=NULL WHERE episode_id=? AND stage=?",
                                  (episode_id, stage))


def _split_sql(script: str) -> list[str]:
    # Migration SQL contains no string literals with '--' or ';', so comments can be stripped per line.
    lines = [line.split("--", 1)[0] for line in script.splitlines()]
    return [part.strip() for part in "\n".join(lines).split(";") if part.strip()]
