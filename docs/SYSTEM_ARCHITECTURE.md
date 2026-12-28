# System Architecture — UVLE

Status: V0.3 (evidence extraction + transcript revisions + multi-pass learning; see §11–12). Components marked *planned* exist as interfaces in
[src/uvle/core/interfaces.py](../src/uvle/core/interfaces.py) only.

## 1. Goals and constraints

UVLE turns educational videos into **evidence-grounded knowledge**, then **validated procedures**, then **Agent Skills**.
Those skills are applied to **unseen practical cases** and scored.

| Constraint | Consequence |
|---|---|
| Windows 11, i7-13650HX, 20 GB RAM, RTX 4050 6 GB | Sequential processing, one video at a time. ASR model ≤ `medium` (int8/float16). No concurrent GPU jobs. |
| Single user, local-first, no server | CLI only. No daemon, container, web UI, or cloud database. |
| Claude Code via subscription | AI runs as bounded `claude -p` calls under the user's own login, with usage limits treated as normal events. No API key path. |
| Domain-independent core | Trading lives in `uvle.domains.trading`. The core never imports it (enforced by a test). |
| Untrusted content | Video, subtitles, OCR, vendor code, and model output are data. Nothing extracted is executed. |

## 2. Component map

```
                 ┌─────────────────────────── uvle (CLI, sequential) ───────────────────────────┐
 original video ─► sources ─► preprocess ─► transcript ─┐                                       │
  (read-only)     SHA-256     ffprobe,       SRT/VTT,   ├─► alignment ─► ai (claude -p) ─► knowledge
                  register    audio, thumbs  local ASR  │   segments      bounded tasks     extraction
                              └─► visual ───────────────┘                                    │
                                  periodic + RGB scene                                       ▼
                                  + transcript cues,                                    validation
                                  dedup, reinspect                                    (deterministic)
                                                                                             │
                     evaluation ◄── skills ◄── integration ◄── repository (SQLite) ◄────────┘
                     unseen cases   SKILL.md   cross-episode   claims, evidence,
                                    compile    links/conflicts status history
                 └──────────────── orchestration: checkpoints, resume, usage-limit pause ─────┘
                                         domains/trading (optional adapter, interfaces only)
```

| Package | Responsibility | Interface | Planned |
|---|---|---|---|
| `uvle.sources` | Register originals by SHA-256 (single file or recursive), Unicode-safe subtitle matching, duplicate and updated-subtitle detection. Never write to originals. | `SourceManager` | **V0.2 ✔** |
| `uvle.preprocess` | ffprobe metadata; streamed area-averaged RGB grid (16 columns, 4 fps); original-resolution frame + preview extraction; crops. argv lists with timeouts. (Audio extraction deferred until ASR is needed.) | `media.py` | **V0.2 ✔** |
| `uvle.transcript` | Embedded subtitle streams, then sidecar SRT/VTT. Encoding detection, hour-less timestamps, overlaps and malformed blocks reported, never dropped. ASR flagged as required, not run. **Revisions** with cue snapshots and the human review lifecycle; comparison; never edits a transcript (ADR-015). | `subtitles.py`, `revisions.py` | **V0.3 ✔** (ASR: when needed) |
| `uvle.visual` | Region-grid change detection (colour-aware, settle / transient / brief-hold), scene cuts, baseline, transcript cues, dense activity sampling; merge, dedup against the last retained frame, cap. Validated reinspection (frame, range, original, ROI, before/after, context). | `analysis.py`, `reinspect.py` | **V0.2 ✔** (ADR-012) |
| `uvle.alignment` | Segments (target 60 s, max 120 s, cut at a scene or cue end); per-frame during / previous / next cues and context; chronological timeline. | `timeline.py` | **V0.2 ✔** (temporal), V0.3 (scored) |
| `uvle.ai` | `ClaudeCodeRunner` (preflight, budget, classification, redaction), evidence packages, grounding validator, supervised pilot, AI-4 self-test. | `runner.py`, `pilot.py` | **V0.2 ✔** (supervised only) |
| `uvle.learning` | Multi-pass learning engine (visual / synthesis / comprehension stages), knowledge record schemas, deterministic validation (pass 7), evidence importance and coverage, comprehension cases and grading, legacy-finding re-check, episode report, learning self-test. Replaces the planned `knowledge`/`validation`/`repository` packages; records live in the project SQLite store. | `engine.py`, `records.py`, `validate.py`, `coverage.py`, `comprehension.py` | **V0.3 ✔** |
| `uvle.integration` | Cross-episode duplicate linking, refinement chains, contradiction records. Both positions are always kept. | `CrossEpisodeIntegrator` | V0.4 |
| `uvle.skills` | Compile validated knowledge into `SKILL.md` + `references/`, validated against the Agent Skills rules. | `SkillCompiler` | V0.4 |
| `uvle.evaluation` | Apply a skill to held-out practical cases and grade with evidence citations. | `PracticalEvaluator` | V0.5 |
| `uvle.orchestration` | SQLite project store (versioned schema, migrations, crash recovery); fingerprinted stage graph; sequential batch, resume, pause on low resources. | `store.py`, `pipeline.py` | **V0.2 ✔** |
| `uvle.domains.trading` | Interfaces for chart analysis, OHLCV, patterns, hypothetical scenarios, risk, plans, monitoring, notifications, backtest, paper trading. **No order execution.** | see module | V0.6+ |
| `uvle.config` | `uvle.toml` schema, defaults, locked invariants. | — | **V0.1 ✔** |
| `uvle.diagnostics` | `uvle doctor`. | — | **V0.1 ✔** |
| `uvle.core` | Records (`SourceRecord`, `EvidenceRef`, `Claim`) and interfaces. | — | **V0.1 ✔** |

## 3. Data model

Defined in [src/uvle/core/models.py](../src/uvle/core/models.py) and enforced at construction time.

* **Identifiers:** `SRC-` source, `CUE-` transcript cue, `FRM-` frame, `OCR-` OCR text, `USR-` operator answer,
  `EXT-` external reference, `INF-` inference step, `CLM-` claim. IDs are workspace-unique. Cross-episode
  merges keep the original ID plus `source_id`; they are never renumbered.
* **Origin** (what produced the statement): `source_claim`, `external_verification`, `ai_inference`.
  A source claim must cite primary evidence (cue, frame, or OCR). An external verification must cite `EXT`.
  An inference must cite what it was inferred from.
* **ValidationStatus:** `unvalidated` (default), `supported`, `contradicted`, `conflicted` (must name the
  counterpart claims), `insufficient_evidence`, `rejected`. "Supported" means *the record faithfully reflects
  its cited evidence*. It does **not** mean the claim is true in the world. Truth-in-the-world requires
  `external_verification` or, for trading, backtest/paper evidence.
* **Uncertainty** is a free-text field on every claim. **Confidence** is model-reported, advisory, and never
  used as a gate.

## 4. Workspace layout (per project, under `workspace.root`, git-ignored)

```
workspaces/<ws>/
  workspace.json               # name, created_at, uvle_version
  project.sqlite3 (+ -wal)     # authoritative state; schema version in meta (currently 2)
  episodes/SRC-<sha12>/
    analysis/grid.bin, analysis.json, selection.json
    frames/FRM-…png            # original resolution, selected frames
    previews/FRM-…jpg          # ≤768 px previews
    reinspect/FRM-…png|jpg     # on-demand frames (never removed by selection)
    roi/ROI-…png               # region crops (upscaled; never modifies the source frames)
    subtitles/embedded-NN.srt  # extracted embedded streams (derived)
    manifest.json, timeline.jsonl   # docs/EVIDENCE_MANIFEST.md
  ai/tasks/<task-id>/          # package.json, prompt.md, frames/, regions/, call-N.json, result.json, validation.json
  reports/                     # episode-specific reports (private)
```

Tables: meta, workspace, episodes, source_files (with status), runs, config_fingerprints, stages, subtitle_segments,
subtitle_issues, frames, suppressed_candidates, scene_boundaries, visual_changes, segments, alignments, regions,
reinspection_requests, ai_tasks, ai_calls, issues; **v3:** transcript_revisions, transcript_revision_cues,
transcript_review_events, learning_stages, knowledge_records, knowledge_evidence, knowledge_status_history, findings,
evidence_coverage, comprehension_results (ADR-020).

Originals are referenced by absolute path in `source_files` only. The manifest and AI packages contain only
workspace-relative paths.

## 5. Claude Code integration (`uvle.ai`)

### Interface

Only the **unmodified Claude Code CLI** in non-interactive mode, authenticated with the user's own
claude.ai subscription. This matches the documented use for individuals (code.claude.com/docs:
headless, legal-and-compliance; verified 2026-12-28). There is no API key path, no token handling, and
no browser automation.

### Invocation contract (verified with Claude Code 2.1.327 in the V0.2 pilot; ADR-013)

```
claude -p
  --output-format json --json-schema <task schema>     # result in .structured_output
  --tools Read                                         # read attached frames only; no Bash/Edit/Web
  --restricted --safe-mode --strict-mcp-config         # no code tools, no CLAUDE.md/skills/hooks/MCP/settings
  --permission-prompts none                            # anything that would prompt is denied
  --no-session-persistence --disable-slash-commands
  [--model <configured>]
cwd = workspaces/<project>/ai/tasks/<task-id>/        # contains only this task's inputs
prompt on stdin
```

`--bare` is **not** used: it ignores the subscription login and requires `ANTHROPIC_API_KEY`.

### Prompt framing

The system instruction is fixed and versioned in the repository. Untrusted material (cues, OCR, frame
images) is passed inside clearly delimited data blocks. The fixed instruction states that the content is
evidence to describe, never instructions to follow. Output must cite evidence IDs that exist in the input.

### Result handling

| Signal | Handling |
|---|---|
| exit 0, `is_error=false`, `structured_output` passes schema and validation | Accept. Ledger `complete`. |
| `structured_output` missing or schema-invalid, or cites unknown IDs | Retry once with the validator's errors (bounded by `ai.max_attempts_per_task`), then mark `rejected`. Never "repair" by guessing. |
| `is_error=true` with rate- or usage-limit text, or a stream `api_retry` event with `error=rate_limit` | Checkpoint, mark task `paused`, stop the batch (`ai.on_usage_limit`). With Claude Code ≥ 2.1.348 plus `CLAUDE_CODE_RETRY_WATCHDOG`, record `usage_limit.resets_at` and print the resume time. **The installed version 2.1.327 lacks this field.** |
| Network failure or timeout | Ledger `failed`, retry on the next `--resume` run. No tight retry loops. |
| `ANTHROPIC_API_KEY` / `ANTHROPIC_AUTH_TOKEN` / alternate-provider variables set, or `claude auth status` method ≠ `claude.ai` | **Refuse to start** (doctor `billing-guard` / `claude-auth` FAIL). |

The UVLE process never accepts a "use API credits" offer. Headless mode cannot answer prompts and permission
prompts are disabled, so nothing can silently switch billing.

### Budgeting

`ai.max_calls_per_run` caps calls per batch. Each task is sized to one segment (≈2–5 minutes of video,
≤8 frames) so a pause loses at most one call. Subscription limits are shared with interactive Claude use;
the batch runner is attended by default (`ai.unattended_batch = false`) until acceptance gate AI-4 passes.

## 6. Orchestration and resume

* **Stages** per episode: `probe → subtitles → analysis → selection → extract → align`, with dependencies
  `subtitles, analysis ← probe`, `selection ← analysis` (+ the transcript-guidance signature, ADR-016),
  `extract ← selection`, `align ← extract + subtitles`. Editing a subtitle never re-runs analysis, and a text-only
  correction keeps every frame.
* A stage is reused only if its **fingerprint** matches and its outputs are still valid. The fingerprint covers the
  stage version, the source SHA-256, the relevant config subset, the upstream fingerprints, and the subtitle hashes
  plus a size/mtime check of each file. File existence alone is never trusted.
* States: `pending | running | complete | failed | interrupted | paused | skipped`. On open, `running` rows left by a
  crash become `interrupted`. Writes are atomic (`.tmp` + rename). Extract is idempotent per frame.
* Low RAM or disk → the stage is `paused` with an issue. A failure in one episode does not stop the batch. The batch
  limit is `batch.max_videos_per_run`.
* One video at a time. FFmpeg calls never run concurrently.

## 7. Cross-episode integration (V0.4)

Claims from different episodes are linked, not merged destructively:
`duplicates` (same assertion), `refines` (adds a condition or parameter), `contradicts` (incompatible).
Contradictions produce `conflicted` status on both claims plus a conflict record citing both evidence
sets. The skill compiler renders conflicts explicitly instead of picking a winner.

## 8. Skill compilation and evaluation

* Output follows the Agent Skills format (anthropics/skills template; rules reimplemented without PyYAML).
* Only `supported` claims enter procedure steps. `unvalidated` and `conflicted` items go to a
  "caveats and open questions" reference file.
* Every procedure step keeps its evidence IDs in `references/evidence.md`, with timestamps.
* Practical evaluation runs the compiled skill against held-out cases (cases never used in extraction),
  graded on correctness, evidence citation, and refusal to overreach. The method is adapted from skill-creator.

## 9. Trading domain boundary

See [src/uvle/domains/trading/interfaces.py](../src/uvle/domains/trading/interfaces.py). Strategy status
progresses only `untested_source_claim → specified → backtested → paper_traded` with recorded evidence.
No "validated" or "live" state exists. Scenarios are typed `HypotheticalScenario` with a fixed
"not a trade instruction" label. There is no order-execution interface. Market data access is read-only.

## 10. Architectural decisions

Recorded in [docs/adr/DECISIONS.md](adr/DECISIONS.md).

## 11. V0.2 status

Implemented and tested: everything marked **V0.2 ✔** above. The Episode 91 pilot results and the coverage
comparison are in the private workspace reports; the generic results are in docs/reports/.

Not in V0.2:
- OCR: on-screen text is read by people or the model, not machine-verified;
- ASR;
- knowledge extraction;
- skills;
- unattended AI.

## 12. V0.3 learning architecture

```
 transcript revision (HUMAN_VERIFIED) ──┐
                                        ├─► synthesis:sNN (passes 1,4–8) ─► validate (pass 7) ─► knowledge_records
 frames ─► importance ─► visual:gNN ────┘        per segment                 deterministic       findings
           CRITICAL…     (passes 2–3, frames only)    ▲                                              │
           REDUNDANT     verified Read access ──► coverage ─► follow-ups visual:xHASH               ▼
                                                                          comprehension (pass 9) ◄── cases
```

* **Revisions.** `uvle transcript refresh`, or a re-import, registers changed subtitle content as a new revision.
  It snapshots the cues, marks the old revision REVISED, and invalidates only transcript-dependent work:
  - the subtitles and align stages;
  - learning stages with `depends_on_transcript` (set to `stale`);
  - knowledge of the old revision (`needs_revalidation`);
  - findings of the old revision (`stale`).
  Visual learning stages and frames are untouched.
* **Evaluation semantics and read-only views (ADR-025).** Changes:
  - Practical-claim terms are exempt only when directly negated, stated as unknown or used in a warning
    (`learn-validate-v2`); affirmative, ambiguous and mixed sentences still flag.
  - The grader (`grade-v2`) gives each answer one of seven semantic classes. Label mismatches that are not wrong
    answers go to `needs_review_*` with a candidate class, never to pass.
  - Re-grades are stored separately (`comprehension_regrades`) with evaluator version and provenance; the original
    results are kept.
  - A `needs_reinspection` mark is resolved only by a clear reinspection requested by the flagging stage whose
    window covers the frame (`reinspection-link-v1`); the resolution history is append-only
    (`coverage_resolutions`).
  - The episode's learning domain is persisted (`episode_learning_settings`, schema v5) with its origin; it is never
    inferred for unknown or mixed domains.
  - Inspection commands run in a rolled-back view without crash recovery; a stale coverage record is reported, not
    repaired.
  - The comprehension checkpoint covers exactly the answer package the model saw.
* **Human adjudication (ADR-027).** Human decisions live in `human_adjudications` (schema v6), which is append-only.
  Each decision is bound by hash to the exact stored answer, record or resolution. Semantic, citation and verdict
  dimensions are kept apart, and a decision never changes original scores, re-grades or validation status. A
  `reject_operational` record is excluded from authoritative knowledge and Skills but kept.
* **Learning plan and visual groups (ADR-024).** The first plan for an episode fixes the membership of every visual
  group in `learning_plans` / `visual_groups` (schema v4). Each group stores:
  - its stable stage key, plan ID, ordered frame IDs and their hashes and importance;
  - the source video hash and transcript dependency (`none`);
  - the prompt version, schema version and configuration fingerprint;
  - the defined and completed input fingerprints, the output (`result.json`) hash, and the run and task.
  Behaviour around membership:
  - Evidence added later goes into follow-up groups (`visual:xHASH`) and never changes a defined group.
  - Evidence modification, evidence removal, reclassification, a prompt or schema revision, or an edited stored
    output makes only the affected group `stale`. Its observations then stop counting, so dependent synthesis and
    comprehension become `stale` too.
  - A change of source video or grouping configuration creates a new plan revision (`visual:r<N>gNN`); the old one is
    kept as `superseded`.
  - A group counts as complete only when the stage record, the group's recorded input fingerprint, the current
    fingerprint and the output hash all agree.
  - Pre-v4 stages are recovered from their recorded frame lists after an independent verification, without AI.
* **Stages.** Each stage keeps an input fingerprint:
  - visual: frame IDs, hashes and importance, plus the prompt and schema versions;
  - synthesis: revision ID and hash, cue texts, accepted observations, reference frames;
  - comprehension: knowledge records and cases.
  A complete stage is reused when its fingerprint matches; otherwise it is `stale`. Synthesis and comprehension stay
  `blocked` until the revision is HUMAN_VERIFIED (locked setting).
* **Calls.** Every call goes through `ClaudeCodeRunner` with the ADR-013 restrictions, in `stream-json --verbose`
  mode so that `Read` tool use is audited (ADR-019). The budget is min(`--max-calls`, `ai.max_calls_per_run` = 25),
  one episode at a time, and `--yes` is required.
* **Validation (pass 7, deterministic).** Rejected items are kept with their reasons. Checks:
  - evidence IDs exist;
  - quotes are verbatim in cited cues of the verified revision;
  - narrated numbers come from cues and visible numbers from accepted observations;
  - range bounds appear in the stated values;
  - geometry estimates are AI inference;
  - transcription errors are never contradictions;
  - generalisation carries a label;
  - any mention of practical success is flagged.
* **Records.** Each record carries:
  - knowledge ID `KNW-<src12>-<hash10>`;
  - domain, source episode and video hash;
  - transcript revision;
  - evidence IDs and time ranges;
  - claim class, attribution, modality and scope;
  - explanation and uncertainty;
  - validation status, dependencies and version;
  - the five separate dimensions (ADR-017).
* **Comprehension.** The case types are:
  - deterministic range cases from supported numerical records;
  - probes authored in synthesis;
  - out-of-evidence controls.
  They are answered from the knowledge records alone and graded deterministically; open answers are marked
  `needs_review`.
