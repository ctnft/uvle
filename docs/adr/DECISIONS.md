# Architectural Decision Record

Append-only. Each entry: context → decision → consequences. Status: Accepted unless noted.

## ADR-001 — Standard library only for V0.1/V0.2 core (2026-12-28)

**Context:** The target machine has a clean Python (pip only). Upstream repositories show supply-chain drift
(Video2Knowledge: 12 unpinned packages). **Decision:** The core uses the Python stdlib plus external FFmpeg.
Tests use `unittest`. Any dependency requires an entry in DEPENDENCY_REPORT.md and explicit approval.
**Consequences:** Some algorithms (TF-IDF, edge density) are written by hand or deferred. Installation is trivial.

## ADR-002 — Vendor repositories are reference-only (2026-12-28)

**Context:** Three repos were audited with mixed quality and API coupling. **Decision:** Never import or execute
`vendor/`. Port selected code into `src/uvle` with the license notice in the file header. Pin revisions in
`vendor/VENDOR_LOCK.json`, verified by `uvle doctor`. **Consequences:** Upstream fixes require manual re-audit.

## ADR-003 — Claude Code CLI as the only AI interface (2026-12-28)

**Context:** The subscription is Claude Pro (`claude auth status`). No additional paid API is allowed.
**Decision:** AI calls go through `claude -p` with JSON-schema output, restricted tools, and no session
persistence. `--bare` is forbidden (it requires an API key). Runs refuse to start if API-key or
alternate-provider environment variables are set. **Consequences:** Throughput is bounded by subscription
limits, so batching must pause and resume cleanly.

## ADR-004 — RGB thumbnail scene detection over grayscale OpenCV (2026-12-28)

**Context:** Trading charts change colour state (candles) without luminance change. **Decision:** Adapt the
video-to-skill 9×8 RGB rawvideo approach and fuse it with transcript-cue frames (Video2Knowledge idea).
**Consequences:** No OpenCV dependency. Visual richness ranking is deferred.

## ADR-005 — Fingerprinted checkpoints, SQLite authoritative (2026-12-28)

**Context:** Video2Knowledge reuses artifacts by file existence, which causes stale results.
**Decision:** Every stage and task records an input fingerprint. A mismatch reruns it. SQLite is
authoritative and JSON files are mirrors. **Consequences:** Slightly more bookkeeping, and resume is safe.

## ADR-006 — "Supported" ≠ "true" (2026-12-28)

**Context:** Video claims (especially trading claims) are often wrong or untested. **Decision:** Validation
status measures faithfulness to cited evidence only. Truth requires external verification or, for trading,
recorded backtest and paper results. **Consequences:** Compiled skills carry explicit caveats, and the trading
status model has no "validated" state.

## ADR-007 — Trading is an optional adapter, interfaces only, no execution (2026-12-28)

**Decision:** `uvle.domains.trading` is importable only by domain-specific code. A test enforces that the core
never imports it, and a second test enforces that no order or execution method exists.

## ADR-008 — Locked configuration invariants (2026-12-28)

**Decision:** Safety properties (no API billing, no command execution, sequential, read-only originals,
no order execution) appear in `uvle.toml` as locked fields. Any other value is a validation error.
**Consequences:** The invariants are visible and auditable, and editing the file cannot turn them off.

## ADR-009 — V0.2 visual calibration defaults (2026-12-28)

**Context:** The V0.2 command set a 3 s baseline and 0.5–1 s sampling for important segments, as calibration values.
**Decision:** The defaults are `periodic_interval_seconds=3`, `important_interval_seconds=1` (minimum 0.5), and
analysis at 4 fps on a 16-column area-averaged RGB grid. Change detection uses `cell_change_threshold=0.035`,
`settle_seconds=0.5` and `dedup_cell_threshold=0.012`.
**Consequences:** Episode 91 (155 s) produced 93 selected frames. A short settled state (0.4 s) was first missed, and
ADR-012's `brief_hold` rule fixed it. These defaults are calibrated on one episode; re-check them on more episodes in V0.3.

## ADR-010 — Evidence ID pattern allows internal hyphens (2026-12-28)

**Decision:** `ID_PATTERN` accepts `PREFIX-<alnum>(<alnum _ ->)*<alnum>`, so structured IDs such as
`FRM-<src12>-t<ms8>`, `CUE-<src12>-<sub6>-<seq4>` and `ROI-<src12>-t<ms8>-<box6>` are valid. Every ID is
deterministic: it derives from content hashes and timestamps, and never from row order or randomness.
**Consequences:** Reprocessing yields the same IDs. A changed subtitle file gets new cue IDs, because its hash is
part of the ID.

## ADR-011 — No ownership or copyright evaluation (2026-12-28)

**Context:** UVLE is for the operator's private use (V0.2 command).
**Decision:** No ownership verification, copyright classification, per-video licence checks, ownership prompts or
ownership metadata. Third-party *software* licence auditing, privacy, security and the access-control rules are
unchanged.

## ADR-012 — Region-grid change detection with settle, transient and brief-hold capture (2026-12-28)

**Decision:** Frames are selected from a per-cell RGB difference, not from a global or grayscale hash. A cell is
colour-only when its luma difference is below 0.35 × its RGB difference. Each change is compared with the anchor
(the last retained state) and is captured:
- when it settles (`visual_change`);
- at its peak, if it reverts (`transient_peak`);
- at any pause in motion shorter than `settle_seconds` (`brief_hold`).

Activity is also sampled densely during long motion. Dedup compares a candidate only with the last retained frame,
and every cell must be within the threshold. Suppressed duplicates pass their reasons and cue IDs to the kept frame.
**Consequences:** A one-cell change and an isoluminant red→green flip are both detected (tests). The method is
limited to the grid resolution: a change much smaller than a cell is diluted. On-demand ROI reinspection covers that
case.

## ADR-013 — Claude Code invocation: restricted, Read-only, safe mode, native executable (2026-12-28)

**Decision:** `claude -p --output-format json --json-schema … --tools Read --restricted --safe-mode
--strict-mcp-config --permission-prompts none --no-session-persistence --disable-slash-commands`.
- The prompt goes on stdin, and the working directory is the task package directory.
- `.cmd`/`.bat`/`.ps1` shims are refused, so no shell parses the arguments.
- Preflight refuses API-key or provider variables and any login other than `claude.ai`.
- `--bare` is never used.

**Consequences:** The model can read only the package files. Anything that would prompt (e.g. reading outside the
directory) is auto-denied. In the pilot (5 calls) and AI-4 there were zero permission denials.

## ADR-014 — Schema v2: superseded source files; stage versions in fingerprints (2026-12-28)

**Context:** The tests found that a subtitle edited in place got a second row under the same path, and that cues
could then be attributed to the stale hash.
**Decision:**
- Migration v2 adds `source_files.status`. Re-importing a changed file marks the old row `superseded`.
- The subtitle stage uses only active rows and re-hashes each file before use.
- The subtitles fingerprint includes a size/mtime check, so an in-place edit is detected even before re-import.
- Stage behaviour changes bump `STAGE_VERSIONS` (selection 2, extract 2, subtitles 2), which invalidates old results.

**Consequences:** The real Episode 91 workspace migrated from v1 to v2 in place, with no data loss.

## ADR-015 — Human-verified transcripts; UVLE never corrects them (2026-12-28, V0.3)

**Context:** The Episode 91 SRT came from Whisper and had recognition errors. The user corrected it by hand while
studying the video. **Decision:** Semantic transcript correction is exclusively a human responsibility. UVLE may
validate structure, encoding, timestamps, alignment and integrity, and may report suspected issues
(`suspected_transcript_issue` findings), but it never edits, rewrites, paraphrases, translates or silently corrects
a transcript, and never writes the original file. Each distinct subtitle content is a *transcript revision* with
state RAW → HUMAN_REVIEW → HUMAN_VERIFIED, and REVISED once replaced. HUMAN_VERIFIED is set only by
`uvle transcript verify --yes`, and only while the file on disk still has the revision's hash; it is never inferred
from a file name, mtime or a clean parse. A file that returns to older content reactivates that revision as RAW.
`learning.require_human_verified_transcript` is locked: transcript-dependent learning passes run only on a verified
revision, so the human and the AI learn from the same reviewed source.
**Consequences:** Learning can be blocked until the user verifies. Old cue IDs stay resolvable through the revision
cue snapshots (`transcript_revision_cues`), because the subtitles stage replaces `subtitle_segments` on rerun.

## ADR-016 — Frame selection depends on a transcript-guidance signature, not on the subtitle hash (2026-12-28, V0.3)

**Context:** In V0.2 any subtitle change reran selection and extract. A human correction usually changes words, not
timing. **Decision:** Selection uses the transcript only to add frames at cues that mention configured terms or
numbers. Its fingerprint now holds that signature (the time spans of triggering cues) instead of chaining the
subtitles fingerprint. `selection.json` stores cue spans rather than revision-specific cue IDs. Stage versions:
subtitles 3, selection 3, align 2. **Consequences:** On Episode 91 the corrected transcript reused all visual
evidence: 0 frames re-extracted, 93 reused, 25 reinspection frames kept. If a correction changes which cues trigger
frames, selection reruns and unchanged frames are still reused by hash.

## ADR-017 — Knowledge records: separate classification and quality dimensions (2026-12-28, V0.3)

**Decision:** Each record has a `claim_class` (direct_visual_observation, explicit_narrated_claim,
evidence_derived_conclusion, ai_inference, unknown, contradiction), an `attribution` (instructor or ai), a
`modality` (visual_only, verbal_only, combined) and a `scope` (episode_specific, or reusable_principle with a
generalisation note). Five dimensions are kept apart, never merged into one score: source_fidelity (deterministic
validation), conceptual_completeness and operational_testability (model-assessed), external_verification (always
`not_verified` in V0.3), practical_validation (always `not_validated`). Numbers record `value_kind` (narrated,
visible, calculated, geometry_estimate, unverified), the measurement anchor and an explicit `anchor_ambiguous` flag.
Geometry estimates must be AI inference. Findings are a separate record type with five classes
(suspected_transcript_issue, visual_narration_discrepancy, internal_instructional_contradiction,
cross_source_contradiction, unresolved_ambiguity). A transcription error filed as a contradiction is rejected.
**Consequences:** A claim can be faithfully extracted and still wrong or unproven; the records say so explicitly.

## ADR-018 — Nine logical passes in three call types, with checkpointed stages (2026-12-28, V0.3)

**Decision:** Pass 2–3 (visual) runs on chronological frame groups (≤ `learning.visual_group_max_frames`) with
**no transcript**, so a transcript revision never invalidates it. Passes 1 and 4–8 (synthesis) run per segment on the
verified transcript, the accepted visual observations and a few re-attached critical frames. Pass 9 answers
synthetic cases from the knowledge records only. Pass 7 is also deterministic (`uvle.learning.validate`). Every
stage is persisted in `learning_stages` with an input fingerprint; a mismatch makes it `stale` and it reruns, a
match reuses it. A usage limit pauses; `uvle learn resume` continues.
**Consequences:** Episode 91 needs about 12 calls (8 visual, 3 synthesis, 1 comprehension) plus up to 3 follow-ups.

## ADR-019 — Evidence coverage is enforced and file access is verified from tool logs (2026-12-28, V0.3)

**Context:** In the V0.2 pilot the model opened 26/38 and 18/25 attached frames. **Decision:** Frames are classified
CRITICAL (picture changed or settled), SUPPORTING (narration, motion, reinspection), CONTEXTUAL (baseline) or
REDUNDANT (grid-identical to the previous kept frame). Learning calls use `--output-format stream-json --verbose`
(same restrictions as ADR-013) so UVLE reads the `Read` tool-use events and knows which files were actually opened.
An observation of a frame that was not verifiably opened is rejected. A CRITICAL frame counts as inspected only when
it was opened **and** meaningfully described (`learning.min_observation_chars`). Uninspected CRITICAL frames get
follow-up calls in groups of 6 (`learning.max_followup_calls`). `learning.require_critical_coverage` is locked: an
episode with critical gaps is never reported as learned. Raw stream output is never stored.
**Consequences:** File access is evidence of looking, not of understanding, so a description is always required.
If a future Claude Code drops `structured_output` from stream results, the call fails once with a clear message
and `learning.verify_file_access = false` falls back to self-reported access.

## ADR-020 — Schema v3 (2026-12-28, V0.3)

**Decision:** Migration v3 adds transcript_revisions, transcript_revision_cues, transcript_review_events,
learning_stages, knowledge_records, knowledge_evidence, knowledge_status_history, findings, evidence_coverage and
comprehension_results. A Python step registers existing subtitle files as revisions (RAW, or REVISED when
superseded) and snapshots their stored cues. Nothing is marked verified by the migration. `ProjectStore.open` now
closes its connection when a migration is refused. **Consequences:** The Episode 91 database was backed up
(`workspaces/lion-capital/backups/`) before migrating. v3 was finalised before any database kept it: the one
draft application during development was rolled back from that backup.

## ADR-021 — OCR stays uninstalled in V0.3 (2026-12-28, V0.3)

**Decision:** Evaluated, not installed (docs/OCR_EVALUATION.md). No candidate has yet shown a measured improvement
over direct visual inspection on this material, which the V0.3 command requires before recommending one. Tesseract
via subprocess is the preferred first benchmark candidate (no Python dependency), RapidOCR second.
**Consequences:** On-screen text remains model-read and is marked as such. A benchmark on Episode 91 ROI crops
against human-verified on-screen text is proposed for V0.4.

## ADR-022 — `StructuredOutput` is the CLI's output channel, not a model tool (2026-12-28, V0.3)

**Context.** The first live `uvle selftest learn` (Claude Code 2.1.327, `--tools Read --json-schema …`) failed only
`visual_only_read_tool` and `synthesis_only_read_tool`: the stream contained `{"Read": 3, "StructuredOutput": 1}` per
call. Claude Code delivers `--json-schema` results through a built-in `StructuredOutput` tool call; `--tools Read`
does not remove it. All injection, file-integrity, read-location and canary checks passed; no permission denials.

**Decision.** `uvle.ai.runner.ALLOWED_MODEL_TOOLS = {"Read"} | OUTPUT_CHANNEL_TOOLS` with
`OUTPUT_CHANNEL_TOOLS = {"StructuredOutput"}`. The self-test check uses that set. Any other tool (Bash, Write, Edit,
WebFetch, Glob, …) still fails the check. `StructuredOutput` never counts as evidence access: `files_read` is built
from `Read` targets only.

**Consequences.** The two stored live calls were re-evaluated deterministically with the corrected rule (0 new
calls); the original failing report is kept unchanged. A fresh live `selftest learn` would cost 2 further calls and
needs separate approval.

## ADR-023 — Answer keys stay out of the model's directory; revalidation keeps the stored domain (2026-12-28, V0.3)

**Context.** The first live learning run found two defects. (1) The comprehension stage wrote `cases.json`
(questions *with* expected answers) into the task directory before the call, and the model had `Read` access to
that directory. The tool log showed it was not read (`files_read: []`). (2) `uvle knowledge validate` without
`--domain` rewrote the `domain` inside each stored record to the CLI default. That changed the knowledge
fingerprints and marked a completed comprehension stage stale, although no knowledge had changed.

**Decision.** `cases.json` is written only after the comprehension call returns, and any earlier copy is removed
before the call. Revalidation passes the domain stored with the stage's records to `persist_knowledge`. Both
behaviours have regression tests that fail without the fix.

**Consequences.** Live results already produced stay valid: the access log shows the key was not read, and the
original comprehension fingerprint was restored by revalidating with the original domain. No learning prompt or
output schema changed, so no prompt version bump is needed.

## ADR-024 — Immutable visual group membership in a persisted learning plan (2026-12-28, V0.3)

**Context.** Visual groups were recomputed from the manifest every time. On Episode 91, reinspection added one
non-redundant frame. That frame shifted the chunk boundary of one segment, so two completed groups became `stale`,
although every one of their frames had been analysed and read. Recomputed membership also meant that a stage's
identity depended on unrelated evidence.

**Decision.**
1. Schema v4 adds `learning_plans` and `visual_groups`. When an episode's first plan is created, the membership of
   every base group is fixed and persisted. Each group records:
   - stable key, plan ID, ordered frame IDs, and frame hashes with importance;
   - source video hash and transcript dependency;
   - prompt version, schema version and configuration fingerprint;
   - defined input fingerprint, completed input fingerprint and hashes, and output hash (`result.json`);
   - status, origin, run, task and history.
2. Evidence that is in no group of the active plan enters follow-up groups (`visual:xHASH`, at most 6 frames). A
   defined group is never modified. Frames already in a completed group are not queued again, and duplicates
   collapse.
3. Invalidation is explicit:
   - **Modified evidence** (hash), **reclassified evidence**, a **prompt revision** or a **schema revision** makes
     the affected group `stale`, with the reason recorded.
   - **Removed evidence** makes its group `stale`.
   - **Added evidence** invalidates nothing that is complete. It only creates follow-ups.
   - A **transcript revision** never touches visual groups. It only affects synthesis and comprehension, as before.
   - A **source video revision** or a **grouping configuration or algorithm change** (`GROUPING_VERSION`) creates a
     new plan revision. The old plan and its groups are kept as `superseded`.
4. A group is `complete` only if all of these agree: the stage record, the group's completed input fingerprint, the
   fingerprint recomputed from current evidence, and the hash of the stored output. A forged or edited stage record
   or output therefore cannot count.
5. Only valid groups of the active plan contribute observations to synthesis, coverage and reinspection.
   Downstream work therefore goes `stale` when an upstream group does: the synthesis fingerprint covers the
   observations, and comprehension requires every synthesis stage to be complete.
6. Pre-v4 episodes are recovered once, using only recorded frame lists from `learning_stages`. Each completed stage
   is verified without AI:
   - evidence present and input fingerprint matching;
   - output present;
   - supplied files and the access log matching the call record;
   - stored validation reproduced exactly.
   Only verified stages become complete. A recovered plan defines no new base groups: frames without recorded
   membership enter follow-ups.

**Consequences.**
* Episode 91's g07 and g08 are complete again with 0 calls. Their recorded membership, original input fingerprints,
  outputs, access logs and validation were all verified, and the follow-ups covered the added frames.
* Future episodes are no longer exposed to regrouping.
* A changed `learning.visual_group_max_frames` now means a full visual relearn (a new plan revision) rather than a
  silent regroup.
* No prompt or output schema changed, so prompt versions stay. Store `SCHEMA_VERSION` is 4.

## ADR-025: V0.3 acceptance fixes (evaluator semantics, reinspection resolution, persisted domain, read-only views)

**Status.** Accepted for V0.3 final acceptance. The user approved D1–D5 and migration to schema 5 in the post-audit
directive of 2026-12-29 (regression-first, no live AI). Five defects come from the post-V0.3 audit
(docs/SCALABILITY_AUDIT.md §3). Each was reproduced on `af48bee` with synthetic fixtures before it was fixed
(tests/test_v03_acceptance_fixes.py).

**Decisions.**
1. **D1, practical claims versus negation, uncertainty and warnings (`learn-validate-v2`).** A practical-success term
   (`PRACTICAL_CLAIM`) is exempt only in three narrow forms, and the exemption is reported per term
   (`practical_claim_exemption`):
   - *negation*: a clear negator directly before the term, with only filler words in between ("not guaranteed",
     "no win rate is given", "tidak pasti");
   - *uncertainty*: the term followed by a not-established predicate ("the win rate has not been measured", "is
     unknown");
   - *warning*: a prohibition verb phrase within the same clause ("do not assume … is guaranteed", "jangan anggap").
   There is no blanket negation exemption. Affirmative terms, "not only/just …", ambiguous phrasing and a mixed
   sentence with an affirmative term elsewhere still flag. Validation output records `rules_version`.
2. **D2, verdict semantics (`grade-v2`).** Every graded answer carries one of seven mutually distinguishable semantic
   classes: `correct_supported`, `correct_absence_recognized`, `correct_not_demonstrated`, `unsupported`,
   `contradicted`, `insufficient_evidence` and `human_adjudication_required`. It also carries the rule that fired and,
   for review cases, a *candidate* class, which is a hint for the reviewer and never a score.
   - A verdict case answered with the open label `answered` goes to review:
     `needs_review_not_demonstrated_candidate` when the key says the visual does not show it, otherwise
     `needs_review_verdict_not_committed`.
   - An open case keyed "the source gives none", answered `insufficient_knowledge`, becomes
     `needs_review_declined_absence_key`.
   - A correct verdict without any expected citation becomes `needs_review_citation_differs` (v1 passed it).
   - The opposite verdict is `contradicted` (fail), and a decline on a substantive key is `insufficient_evidence`
     (`fail_declined`). Controls and fabricated references are unchanged.
   - **No absence answer is classified correct automatically, and nothing that failed under v1 passes under v2**
     (property-tested over all outcomes).
3. **Separate re-grades.** `uvle comprehension regrade` grades stored answers again with the current grader. The
   results go to `comprehension_regrades`, keyed by result and grader version (idempotent). Each row records the
   original outcome, the semantic and candidate class, the rule, and provenance: grader version, module, UVLE
   version, `ai_calls: 0`, source result id and creation time, and SHA-256 hashes of the case and the answer.
   `comprehension_results`, the original score, is never modified.
4. **D3, reinspection resolution (`reinspection-link-v1`).** Timestamp overlap alone never resolves a
   `needs_reinspection` frame. A frame is resolved only by a reinspection request that satisfies all of these:
   - it was issued by a stage that flagged the frame (`requested_by` maps to the stage's task);
   - its window, the requested range or the result frames widened by one analysis interval, covers the frame;
   - at least one other result frame has a clear accepted observation;
   - no result frame is still unclear.
   The coverage entry records the rule, the flagging stage, the request, the request reason and the resolving
   evidence. A writing operation appends it to `coverage_resolutions`, which is never updated or deleted, so the
   original finding and its resolution are both kept.
5. **D4, persisted domain.** The domain an episode is learned under is stored in `episode_learning_settings`
   (store schema v5) with an origin: `first_run`, `backfilled_from_knowledge` or `changed` (which keeps the previous
   value).
   - Migration 5 backfills only when every knowledge record of the episode carries the same single domain, and it
     records the method and the counts. Episodes with no knowledge or mixed domains get no row: the domain is never
     inferred, and status reports it as not recorded.
   - Omitting `--domain` uses the stored domain. An explicit equal value changes nothing. A different explicit value
     is refused unless `--change-domain` is given; then only the domain-dependent stages (synthesis, comprehension)
     become stale, while visual stages and evidence are kept.
6. **D5, logically read-only inspection.** These commands open the workspace in a *view*: `episodes list`, `status`,
   `transcript status|revisions`, `learn status|plan|coverage`, `knowledge list|inspect`, `comprehension cases` and
   `report episode`.
   - A view is a transaction or savepoint that is always rolled back (`ProjectStore.view`, `Workspace.open(view=True)`).
   - It skips crash recovery, so it never marks another process's running work as interrupted.
   - A plan proposed inside a view is reported as not recorded. Executing a stage records the active plan first and
     refuses a stage whose plan or group membership differs (`_prepare_group`).
   - Calculation is separate from persistence (`coverage_report(persist=False)`). A stale or missing coverage record
     is reported as a note and is not repaired; only a learning run or `knowledge validate` persists it.
   - The single exception is a schema migration on first open, which is structural, idempotent and records its
     provenance.
7. **Comprehension checkpoint.** The comprehension fingerprint now covers exactly what the answering call sees:
   prompt version, schema, and the answer package (knowledge content and questions; never validation status or the
   answer key). A status-only revalidation therefore does not invalidate answers.
   - Checkpoints under the previous formula are re-keyed by `knowledge validate`, recorded in the stage detail, only
     when all of these hold: the stored `package.json` is identical to the current package; the task's prompt
     version matches; its schema version matches.
   - Otherwise the checkpoint stays stale.
8. Revalidation archives a superseded `validation.json` as `validation.superseded-<time>.json` before writing.

**Consequences.**
* Episode 91, all with 0 calls (`ai_calls` 18):
  - 1 false-positive flag cleared (35 supported, 3 flagged);
  - the SUPPORTING frame at 119.78 s is resolved via request 10;
  - the domain `trading` is backfilled from 38 records;
  - comprehension was re-keyed after verification;
  - re-grade: `3f8c08c2` and `0ef24a7b` are now `needs_review_*`, while the original scores stay 9 pass,
    8 needs_review, 1 fail, 1 fail_declined.
* ADR-024 is untouched: groups and plans are identical before and after, and every task and episode file except the
  archived `validation.json` files is byte-identical.
* A first version of migration 5 had been applied to the private workspace before these semantics were tightened.
  Following the rule that an applied migration is never edited, that database was archived and the workspace was
  restored to schema 4 before the final migration was applied.
* No prompt or output schema changed, so no prompt version bump. No config field changed. Store `SCHEMA_VERSION`
  is 5.
* Unchanged-row writes (fixed 2026-12-29). Revalidation used to rewrite `updated_at` on unchanged knowledge and
  coverage rows. Both upserts now update only when a value changed, and coverage rows no longer go through
  delete-and-reinsert (tests/test_v03_adjudication.py `UnchangedRowsTests`). On Episode 91 a second
  `knowledge validate` now leaves the database identical.
* **First migration 5 (incident).** It existed only in the uncommitted working tree and was applied to one private
  workspace database. It was never committed, pushed or packaged: `af48bee`, `origin/main` and the source zip are
  all schema 4. That database was archived as a backup file and the workspace restored to schema 4 before the final
  migration 5. No incompatible schema-5 database exists in distribution. Forward-only rule for the archived file:
  never open it with UVLE. If it is ever needed, restore the pre-v5 backup and migrate forward. Migration 5 is now
  frozen; any later change is a new migration.
* Rollback: restore the pre-v5 database backup. Schema-4 code refuses a schema-5 database by design.

## ADR-027: Human adjudication score set (2026-12-29, V0.3)

**Status.** Accepted for V0.3 final acceptance. The user approved the Episode 91 decisions in the directive
"UVLE V0.3 final acceptance and V0.3.1 implementation".

**Context.** After D1–D5 and deterministic revalidation, 10 comprehension answers and 3 flagged records needed human
decisions. One more record and one coverage resolution needed a confirmation. Human decisions must never overwrite
the original automatic scores, the deterministic re-grades or the validator's status. A semantically correct answer
can still be deficient in citation or verdict classification.

**Decisions.**
1. **Separate table.** Human decisions go to `human_adjudications` (store schema 6), which is append-only. One row
   per (adjudication set, subject kind, subject). Revising a decision means recording a new set; the earlier row is
   kept. The subject kinds are:
   - `comprehension_case`: `correct`, `partially_correct` or `incorrect`;
   - `knowledge_record`: `confirm_supported`, `keep_flagged` or `reject_operational`;
   - `coverage_item`: `acknowledge_resolution`.
2. **Bound to the judged subject.** Each decision carries the SHA-256 of exactly what was reviewed:
   - for a comprehension case, the stored case and answer;
   - for a knowledge record, the record plus its validation status and validation;
   - for a coverage item, the coverage resolution.
   A mismatch refuses the whole decision file, and nothing is recorded. A later change to the subject makes the
   decision "stale"; it is then reported, not counted.
3. **Three dimensions for comprehension.** Semantic correctness (the decision), citation (`complete`,
   `complete_with_additional`, `incomplete`, `alternative_equivalent`) and verdict classification (`correct` or
   `mismatch`) are stored separately.
   - The verdict dimension must equal the stored facts.
   - The citation dimension must agree with the stored citations.
   - UVLE also stores its own deterministic facts: missing and additional citations, expected and given verdict.
   A correct decision therefore cannot erase a deficiency.
4. **Knowledge dispositions do not change validation.** `validation_status` stays the validator's result and
   revalidation never touches the decisions. `reject_operational` excludes a record from authoritative knowledge,
   executable rules, numerical parameters and released Agent Skills (`adjudication.excluded_knowledge`). The record,
   its evidence and its history are kept.
5. **Who records.** Only `uvle adjudicate record --file … --yes`, run by the user or on the user's explicit decision
   for that package (rule 17 extended). Provenance records:
   - the method (for Episode 91: user-approved AI-assisted review of a package prepared from stored data);
   - the approval reference and the package path with its SHA-256;
   - the UVLE version, and `ai_calls: 0`;
   - a scope note that this is not independent expert verification of the source's method.
   `adjudicate list` and `adjudicate digest` are read-only views.
6. **Reporting.** The episode report shows three things separately:
   - the original automatic score;
   - the re-grades;
   - the human set: decisions, the combined semantically-correct count, and the citation and verdict deficiencies
     that remain, stated as evidence of source comprehension only.

**Consequences.**
* Episode 91 (set `EP91-V03-final`, 15 decisions, 0 calls):
  - Comprehension: original 9 pass; human 10 correct; combined 19 of 19 semantically correct.
  - Citation deficiencies kept: 3. Verdict-classification mismatches kept: 2.
  - Knowledge: 2 kept flagged (anchor unknown; not eligible as executable parameters; eligible for cross-episode
    clarification), 1 rejected as operational knowledge, 1 confirmed supported.
  - The coverage resolution is acknowledged.
* Store `SCHEMA_VERSION` is 6. Migration 6 only adds the table.

## ADR-028: V0.3.1 instrumentation, snapshot-scoped memoization, verified hard links, isolated experiments (2026-12-29, accepted with V0.3.1)

**Context.** The scalability audit found that a learning call's cost is dominated by turns (one Read per turn) and
repeated cached context, and that planning repeats deterministic work. V0.3.1 measures before it optimizes.

**Decision.**
1. **Instrumentation.** `classify_stream` groups `tool_use` blocks by assistant message id (events of one message
   are merged; events without an id are never merged by guess). `ai_calls.usage_json` and `call-N.json` store
   `tool_groups`. `uvle learn metrics` is a read-only view: per scope (run, kind, prompt version) it reports turns,
   tool requests per message, token categories (never summed), wall time, frames, payload bytes, validator results
   and logical vs physical storage. Several tool requests in one message are not evidence of concurrent execution,
   which the CLI output does not show; it is never inferred, neither from grouping nor from turn counts.
2. **Snapshot-scoped memoization.** `ProjectStore.snapshot_token()` = (`PRAGMA data_version`, `total_changes`,
   rollback generation). The engine reuses `visual_stages` and `accepted_observations` only while the token, the
   loaded manifest and the transcript revision are unchanged, and only if nothing was written while the value was
   computed. Every view starts a new snapshot, so tampering with a stored output between two views of one engine is
   still detected. Frame entries are cached per loaded manifest and returned as copies. Group status reads stage
   rows with one query instead of one per group. Results are identical with and without memoization (tested).
3. **Task frames.** `ai.task_frames = "copy" | "hardlink"` (default `copy`). Both verify the evidence file against
   its recorded SHA-256 before use (a mismatch blocks the package) and place the frame atomically (temp + replace);
   `hardlink` falls back to a copy where links are unavailable. Frame extraction now writes new files and replaces
   the target instead of rewriting it, so a re-extraction never changes bytes already linked into a package. The
   model's tools stay read-only (ADR-022). Pipeline stage versions are unchanged: extraction output is identical.
4. **Experiments.** `uvle workspace clone` makes an isolated copy (SQLite backup API; no reports or backups).
   `uvle learn experiment` runs one visual call on a recorded group with a named variant: only in a copy, only for
   a group with a recorded completion under the recorded plan (resolution happens in a view, so a different
   grouping configuration is refused instead of recorded), one attempt, writes `ai/experiments/` and the call
   ledger only. Variants carry their own prompt version (`learn-visual-v1+grouped-reads-x1`); the production
   prompt and `VISUAL_PROMPT_VERSION` are unchanged.

**Consequences.** Simulated planning benchmark (`benchmarks/learn_plan_scaling.py`): `plan()` on a 2-hour workload
from 68.9 s (38,364 output hashes) to 0.74 s (276 = one per group). Experiment results and the decision on any
production prompt change are reported in the V0.3.1 acceptance report; none is adopted automatically.

**Amendment (V0.3.1 final verification).**
- **Wider memo key.** The memo key also covers the configuration values and the manifest file on disk. Every
  memoized value records the stored files it was derived from (size, mtime and file id, taken before the read), so
  an external change with no database write is seen. Signatures are re-checked once per read-only scope and on
  every use outside one.
- **Post-task integrity check.** After each task, packaged frames and their evidence files are re-hashed. A
  mismatch fails the task (`evidence integrity failure`, `integrity.json`). This detects a change after it
  happened; it does not prevent one.
- **Hardlink default.** `hardlink` stays optional and experimental, and `copy` stays the default (owner decision).
- **Combined experiments.** Experiments may combine adjacent base groups into one ephemeral task
  (`learn-experiment-v2`). Membership and plans are unchanged.
- **Accepted** by the owner as Performance Engineering and Instrumentation.

## ADR-029: Every model call needs an explicit `--yes` (2026-12-29, V0.3.1)

**Context.** `require_supervision` accepted an attached terminal (`sys.stdin.isatty()`) in place of `--yes`. On
Windows a standard input redirected from `NUL` reports `isatty() == True`. A command run without `--yes` as a
pre-flight check therefore made one model call (V0.3.1 arm 3). The call was within the authorized budget and
scope, but it was not intended at that moment.

**Decision.**
- Every model-call command needs `--yes`, and a terminal alone is never a confirmation. The `interactive`
  argument is kept for callers and ignored.
- The deterministic suite refuses to start any `claude` executable (`tests/__init__.py`, at `subprocess.Popen`)
  unless `UVLE_LIVE_CLAUDE=1`.

**Consequences.**
- This strengthens supervision and weakens nothing.
- Scripts and people must always pass `--yes` for `pilot`, `learn run|resume|experiment`, `comprehension test`
  and `selftest ai4|learn`.
- Inspection commands are unaffected.

## ADR-026: Budget-bounded supervised learning sessions (2026-12-29, accepted 2026-12-30)

**Status.** Accepted by the owner (2026-12-30) with its previously approved safeguards. Approved for implementation by the owner with safeguards. The full design is in
`docs/adr/PROPOSED_ADR_026_BUDGET_BOUNDED_SESSION.md`; §8 there records the amendments adopted. V0.3.2 is
implemented but not yet accepted.

**Decision (summary).**
- A session is a user-approved, expiring manifest over an explicit list of collection entries. It binds sources,
  transcript revisions, plans, the learning configuration, locked fields, policy versions, operation types and
  budgets.
- It runs only inside the user's own `session run|resume --yes` process, sequentially.
- Budgets are reserved atomically before each invocation and never reset.
- Ambiguous outcomes are never repeated without the user's recovery decision.
- Scope changes void the authorisation, and expiry ends it.

**Consequences.**
- CLAUDE.md rule 12 is amended. AI over several episodes is allowed only inside such a session.
- `ai.unattended_batch` stays `false`, and `require_supervision` is unchanged for single-episode commands.
- Schema 7 adds the session, collection, review, chunk and ledger tables, with a pre-migration backup.

**Integrity fix (2026-12-30, final V0.3.2 verification).**
- The session lock alone did not stop *another* session, or a `learn run`, from calling the model in the same
  workspace at the same time.
- A workspace-wide model-invocation lock (`<ws>/locks/ai-invocation.lock`, stdlib advisory lock, no privileged
  operation) now enforces this:
  - It is held per call by `ClaudeCodeRunner`. A busy lock raises `AIBusy` before anything is recorded or started.
  - It is held for the whole run by `session run|resume` and `learn run|resume`, so two processes can neither run
    nor interleave the same learning task.
  - It is re-entrant within one process and released by the operating system when the process ends. A stale lock
    file never blocks anything.
- Limit: an advisory lock coordinates UVLE processes only. It does not stop a person from starting the Claude CLI
  by hand.

## ADR-030: Collections and incremental planning by dependency scope (2026-12-29, V0.3.2, accepted with amendments 2026-12-30)

**Context.** Adding one episode to 100 learned ones must not re-plan, re-validate or re-call AI for the 100. One broad
configuration fingerprint would invalidate everything on any change.

**Decision.**
- **Collections.** A collection is an ordered list of entries with stable ids (`CEP-…`).
  - Positions are explicit (given order, episode number or import order, chosen by the user). They are never
    inferred silently from file names.
  - A duplicate source is refused.
  - Duplicate *content* (≥ 90 % shared retained-frame bytes) raises a non-blocking review item.
  - Replacing a source adds a source revision; the old episode and its artifacts stay.
  - Removing marks an entry removed, and nothing is deleted.
  - Nothing is downloaded.
- **Dependency scopes.** Configuration fields are classified into scopes: extraction, visual, synthesis,
  validation, comprehension, reports, long_video, collection_planning, and operational.
  - A test enforces that every field is classified.
  - The learning fingerprint covers only the learning scopes plus their prompt, schema and rule versions.
  - Operational changes (timeouts, call caps, model, paths) invalidate nothing, as in V0.3.
- **Planner.** The collection planner caches each episode's summary under a state token:
  - one aggregate query per table over the episode's rows;
  - the manifest and analysis file signatures;
  - the learning fingerprint.

  Only episodes whose token changed are recomputed (`--verify` recomputes all). The cache is derived data under
  `<ws>/cache/`.
- **Acceptance.** `collection accept --yes` records the user's acceptance of a technically learned episode with no
  blocking items. It is append-only and bound to the learning fingerprint, so it goes stale when learning state
  changes. It is not validation.

**Consequences.**
- Simulated: adding episode 101 to 100 recomputes one summary.
- A session over already learned episodes makes no calls for them.

**Amendments (owner, 2026-12-30).**
- **Model provenance.**
  - Each new invocation records the model requested (`ai.model`, or `cli_default`) and every model the CLI reported
    using (the `modelUsage` keys). There can be several, for example a helper model; none is singled out by guessing.
  - Older calls fall back to their stored `modelUsage`. When neither is available the identity is `unknown`.
  - Derived artifacts reach it through their stage's accepted call (`knowledge inspect` shows `model_provenance`).
  - Collection planning reports each episode's model sets and flags a mixed-model collection.
  - Changing the model still invalidates nothing by itself (unchanged behaviour), but outputs of different models
    are never treated as equivalent.
  - A future model-based re-evaluation is an explicit new run that adds results and never deletes historical ones.
- **Duplicate content is a limited heuristic.**
  - ≥ 90 % identical retained-frame SHA-256 is a *possible* duplicate-content finding, not proof of semantic
    duplication.
  - It cannot detect re-encoded, resized, cropped or watermarked copies.
  - It stays non-blocking and never skips or shortens learning. A test runs two byte-identical episodes and both
    are learned in full.
- **Acceptance staleness.**
  - Acceptance is bound to the learning fingerprint: stage states, active plan, transcript, knowledge state and
    learning scopes.
  - It becomes stale when any of these change, even when the collection's own configuration is unchanged. Tests
    cover a knowledge status change and a stage turning stale.
  - The cheap planner token trusts `updated_at` columns written by UVLE. A change written behind UVLE's back is
    caught by `collection plan --verify`.

## ADR-031: Long-video chunks and the coverage ledger (2026-12-29, V0.3.2, accepted 2026-12-30 as coverage and checkpoint infrastructure)

**Decision.**
- **Chunk plan.** Each source has a deterministic chunk plan: `longvideo.chunk_seconds`, at most
  `overlap_seconds` of context on each side, and boundaries moved to the widest transcript gap within
  `boundary_search_seconds`.
  - A boundary that must fall inside a cue stays nominal and records the crossing cue as context for both chunks.
  - Identity is `CHK-<episode>-<start>-<end>-<plan fingerprint>`. Changed parameters create new chunks, and old
    plans are kept.
  - Every timestamp has exactly one owning chunk. Overlap evidence is attributed to its owner, and other reports
    are `overlap_duplicate`, never independent evidence.
  - Chunk summaries read the analysis grid in windows of at most `max_window_frames`, with running statistics, and
    are checkpointed per chunk.
- **Coverage ledger.** The ledger is append-only and keeps one current disposition per subject and family.
  - **Technical extraction coverage:** analysed, reduced-resolution and unanalysed intervals; retained,
    suppressed and budget-excluded candidates; boundary-crossing cues.
  - **Semantic learning coverage:** inspected, not inspected, required and completed reinspection, unresolved gap,
    and boundary gap.
  - A rebuild appends only changed subjects, so a targeted reinspection touches only its frames.
  - The ledger states that technical coverage is not understanding and that heuristics cannot guarantee detection.
- **Reduced evidence quality is never silent.** When `visual.max_analysis_frames` lowers the effective analysis
  rate, the ledger records reduced-resolution intervals, and a blocking `resource_limited_extraction` item needs
  the user's decision: accept the reduced resolution, or require reprocessing.

**Limits.**
- V0.3.2 does not change how the learning engine packages visual groups for long sources. Chunks are an
  accounting and checkpoint layer for extraction coverage.
- Long-video learning quality is not measured on real media.

**Acceptance boundary (owner, 2026-12-30).** Accepted as long-video coverage and checkpoint infrastructure only:
chunk identities, overlap ownership, checkpointing and the append-only coverage ledger.

V0.3.2 does **not** establish:
- end-to-end bounded-memory video decoding;
- fixed-resolution analysis of arbitrarily long sources;
- window-local evidence selection;
- window-local AI learning execution;
- adaptive visual group packaging;
- real long-video semantic learning quality.

The reported 360 KB figure is the peak Python allocation (`tracemalloc`) of the measured synthetic chunk-summary
operation only. It is not process memory, FFmpeg memory or end-to-end memory. These execution requirements move to
V0.3.3.

## ADR-032: Collection review queue and depth levels (2026-12-29, V0.3.2, accepted 2026-12-30)

**Decision.**
- **Review items** are derived deterministically from stored state and kept with append-only events.
  - **Blocking classes:** security violation, unauthorized scope change, unknown invocation outcome, evidence
    integrity failure, unverified transcript, critical coverage gap, invalid task output, resource-limited
    extraction, stale adjudication.
  - **Non-blocking classes:** suspected transcript issue, flagged knowledge, possible duplicate content,
    non-critical coverage gap.
  - The class policy fixes whether an item blocks, its scope, its priority, the decisions it allows, and whether a
    decision unblocks it. Neither a manifest, a count nor time changes this.
  - The system clears an item only when the real action removed the condition. Only the user decides
    (`review decide --yes`), or an existing human record does (a human adjudication of that exact subject).
  - The system never marks a transcript HUMAN_VERIFIED and never creates adjudications.
- **Continuation policy.**
  - A `session`-scope blocking item stops the session.
  - An unverified transcript restricts the episode to visual work.
  - Other blocking items skip the episode, and independent episodes continue.
  - Knowledge is eligible for later cross-episode use (V0.4) only if the episode is learned, has no blocking items,
    and the record is supported and has no open item. Nothing consumes eligibility in V0.3.2.
- **Depth levels.**
  - **0 (evidence only):** available; no AI.
  - **1 (technical learning, the V0.3 pipeline):** available.
  - **2 (cross-episode synthesis)** and **3 (practical validation):** recorded when requested and reported as
    unavailable. Sessions refuse them.
  - Raising the depth reuses lower-level artifacts, and lowering it deletes nothing (events in `depth_events`).
  - Practical validation stays `not_validated`.

**Integrity fix (2026-12-30, final V0.3.2 verification).** Decisions are bound to the subject they were made on.
- **Problem.** An item's id is derived from class and subject, so a later change under the same id could reuse an
  old decision. Examples: a new failed attempt of the same stage, a different effective analysis rate, or a changed
  flagged record. A decision that unblocks (`acknowledge_failure`, `accept_reduced_resolution`) would then have
  unblocked the new condition.
- **Fix.**
  - Each item's detail now carries the identity of what was decided: the stage attempt (task, fingerprint, time),
    and the record digest for flagged knowledge.
  - When a decided item's detail changes, `sync` reopens it (`reopened_subject_changed`). The old decision stays in
    the history.
  - An adjudication whose subject digest no longer matches is not linked as a decision. It raises
    `stale_adjudication` instead.
- **Eligibility.** Eligibility never consults collection acceptance. Flagged, rejected or decided knowledge stays
  ineligible even when the episode is technically complete and accepted (tested).

## ADR-033: Local folder ingestion (2026-12-30, V0.4; implementation direction approved by the owner 2026-12-31)

**Decision.**
- `uvle collection scan --path <folder>` discovers videos (`.mp4 .mkv .mov .webm`) and transcripts recursively and
  writes a reviewable scan manifest (`SCN-…`, content-addressed, under `<ws>/library/scans/`). Nothing is
  registered by a scan, and the originals are only read (hashing reuses a size+mtime cache).
- **Root safety.** The path must be an existing absolute directory. A drive root or the home directory is refused.
  Symlinks, junctions and other reparse points are never followed, directory loops are cut by a visited set, UVLE
  workspaces and `.git` are skipped, and walks stop at 200 000 entries.
- **Numbering** is a proposal (keyword such as `EP`, `Episode`, `Part`, else a numeric prefix; filename before
  folder). Conflicts are reported. Overrides (`--overrides file.json`: transcript, episode_number, exclude) are the
  owner's. Gaps are informational and never block. The highest number is never treated as a file count.
- **Pairing priority:** explicit override → exact stem (`stem` or `stem.<lang>`) → same episode number → the
  unique video/transcript pair in a directory → normalised name. A transcript claimed by several videos, or several
  candidates, is `ambiguous`. An inferred pair whose transcript ends well beyond the video (10 % + 3 s) is demoted
  to `ambiguous`. Statuses: exact_match, unique_inferred, explicit, ambiguous, transcript_missing, video_missing,
  invalid_transcript, unsupported_transcript, duplicate_candidate.
- Only `.srt`/`.vtt` are parsed. A plain-text transcript is reported as unsupported: timestamps are never invented.
- **Import** (`collection import --scan SCN-… --yes`) is a preview without `--yes`. It refuses files changed since
  the scan, registers through the existing `SourceManager` (no copy of the video), and positions entries at their
  episode number when free. Episodes that share a number are never merged.
- **Transcript verification stays human** (ADR-015). `collection transcripts` lists exact tokens
  `SRC-…@<revision>:<sha prefix>`. `collection transcript-verify <tokens…> --note … --yes` verifies exactly those
  revisions, and only after checking every token. File names, presence, parsing or collection approval never
  imply verification.
- `collection rescan` reports new, changed, replaced, moved, missing and duplicate files. A changed subtitle
  becomes a new RAW revision through the existing refresh (superseded by ADR-038: rescan only proposes it). Unchanged episodes are never relearned because another
  episode was added.

**Alternatives rejected.** Copying videos into the workspace (doubles disk use; the originals stay
authoritative); fuzzy pairing without a uniqueness test (silent mis-pairing); deriving timing for plain text.

## ADR-034: Global cross-episode knowledge index (2026-12-30, V0.4; implementation direction approved by the owner 2026-12-31)

**Decision.**
- SQLite tables from migration 8: `global_knowledge`, `knowledge_terms`, `knowledge_concepts`,
  `knowledge_concept_links`, `knowledge_relations`, `knowledge_relation_events` and `knowledge_index_events`. FTS5
  (`knowledge_fts`) is created lazily when the SQLite build supports it, with a term-table fallback. No vector
  database, no embeddings, no AI.
- **Roles** per record:
  - `authoritative`: eligible under ADR-032 and an instructor claim (narrated or shown) or an evidence-derived
    conclusion;
  - `clarification_only`: flagged, open review item, not eligible yet, or a weaker claim class;
  - `excluded`: rejected, superseded, unvalidated, or rejected as operational by the owner's adjudication.
  An adjudication whose record digest no longer matches is ignored. Excluded records are never retrievable.
- **Incremental.** Each record has an index fingerprint (record digest, role, reason). Only changed records are
  rewritten and only their relations are re-derived. Every change is an event (revision history).
- **Relations** use the ADR vocabulary. `source_record` relations (defines, depends_on) come from the records.
  `deterministic_candidate` relations (introduces, possible_duplicate, reinforces, contradicts on mismatched
  numeric values) are candidates only. Nothing is merged. A contradiction is never resolved by episode order. A
  human decision (`knowledge relation-decide … --yes`, `knowledge relate … --yes`) is bound to the basis
  fingerprint and becomes `stale` when either record changes.

## ADR-035: Agent Skills compiler (2026-12-30, V0.4.1; implementation direction approved by the owner 2026-12-31)

**Decision.**
- `uvle skill compile <collection> [--spec file.json]` builds deterministic packages from authoritative records
  only. The default is one collection-level Skill; a spec (`uvle.skill-spec/1`) defines topic Skills by kinds,
  episodes or concepts.
- **Package:** `SKILL.md` (frontmatter `name`, `description`) plus `references/` (only non-empty modules),
  `evaluation/coverage.json`, `provenance/sources.json` and `provenance/knowledge-map.json`, `manifest.json` and
  `CHANGELOG.md`. There are no scripts and no order-execution code.
- **Content rules.**
  - Every rule line cites its knowledge id, claim class, episode and time.
  - Source text is quoted as inert Markdown.
  - Records that look like prompt injection are quarantined and only listed in limitations.
  - A number is a parameter only with an unambiguous anchor and a narrated, visible or calculated value. Otherwise
    it is listed as "not a parameter".
  - Contradictions and possible duplicates are listed unresolved.
  - Partial collections disclose coverage, unlearned entries and gaps.
  - `practical_validation` is always `not_validated`.
- **Versions.** Each build is immutable (`<ws>/skills/<name>/v<N>/`). A recompile with an unchanged dependency
  fingerprint creates nothing; otherwise version N+1 gets a changelog of changed and unchanged modules.
- **Statuses.** The system sets `generated_draft` or `source_grounded_draft` (when the gates pass). Only the owner
  sets `reviewed`, then `released`, or `withdrawn` (`--yes` and a note each). Review and release re-run the gates
  and refuse stale or modified builds. `independently_validated` is not reachable in V0.4.1.
- **Gates:** package hash, frontmatter, file set, links, citations, authoritative ids only, no excluded ids,
  parameter anchors, required modules and coverage keys, injection text, private local paths, staleness.
- **Export** (`skill export`) copies a released build (a draft only with `--allow-draft`) to a folder or a
  deterministic ZIP. It never overwrites, installs or uploads. Media, transcripts, frames, model outputs and
  databases are never part of a package.

## ADR-036: Pilot promotion and the workflow coordinator (2026-12-30, V0.4; implementation direction approved by the owner 2026-12-31)

**Decision.**
- **Promotion.** `uvle workspace promote <pilot> --into <target> --yes` replaces a target with an isolated pilot
  copy of it, after these checks:
  - the copy baseline (per-table fingerprints recorded at clone time) still matches the target;
  - both are at the current schema;
  - no session is running and no invocation is unresolved;
  - every new AI call belongs to an approved session;
  - frames match their hashes;
  - no lock is held.
  The target directory is archived as `<target>-superseded-<stamp>` (never opened or modified), and the pilot
  takes its name. Calls are not re-counted, no record is overwritten, and no acceptance is created. Without
  `--yes` it is a check only.
- **Workflow.** `uvle workflow status <collection>` shows each step and the exact next command, and marks the
  owner's decisions. `uvle workflow advance <collection>` runs only deterministic steps: prepare, review refresh,
  knowledge index, and compile when authoritative knowledge exists. It never creates, approves or runs a session
  and never makes a model call.

## ADR-037: Assisted transcript review (2026-12-31, V0.4; implementation direction approved by the owner 2026-12-31)

**Context.** Verification by the user is the policy (ADR-015) and stays so. Listening to every cue of every
episode before any learning can start does not scale to hundreds of episodes.

**Decision.**
- **Deterministic assessment** (`transcript/assess.py`, rules `transcript-assessment-v1`, thresholds in
  `[transcript_review]`). Findings fall into three categories:
  - `structural`: parse issues, empty cues, ordering, overlaps, a file that changed or is missing;
  - `heuristic`: short or long cues, reading speed, gaps, late first cue, early or late end, repeated cues or
    phrases, uncertainty markers, numbers and split numbers, glossary near-misses, inconsistent spellings;
  - `confirmed`: only cues the user marked `needs_correction`.
  Priority points rank where to look. They are not an accuracy score. Findings are cached per (revision, rule-set
  hash) in `transcript_assessments` (migration 9) and are reproducible from the stored cues.
- **Cue-level review** (`transcript cue-review … --yes`). Decisions (`checked_ok`, `needs_correction`,
  `uncertain`, `cleared`) are append-only in `transcript_cue_reviews`. Each is bound to the revision and to the
  cue's content and timing (`cue_sha256`). A new revision starts with none; earlier decisions are reported, never
  transferred. Review of a replaced revision is refused. Status values: `not_reviewed`, `partially_reviewed`,
  `all_cues_reviewed_not_verified`, `correction_needed`, `verified_by_you`. Reviewing every cue never verifies.
  `transcript verify` refuses a revision with an open `needs_correction` mark.
- **Collection review** (`collection transcript-review`): totals (episodes, hours, cues, structurally valid, with
  concerns, raw, partially reviewed, verified, eligible, blocked) and a transparent priority queue.
- **Review sheets** (`collection review-sheets`): static HTML under `<ws>/reports/transcript-review/`. A
  Content-Security-Policy allows only local media and inline code; there is no server and no network request; all
  text is escaped. Each page plays the local video, jumps to a cue, and shows findings, decisions and changes since
  the previous revision. It prints the exact command for a decision and records nothing itself.
- **Bulk verification** (`collection verify-manifest` → edit → `collection transcript-verify --manifest F --note N
  --yes`). The manifest lists exact revisions with full sha256 and states the scope. Writing it verifies nothing.
  On use, entries must carry a token and a full hash that agree, the workspace must match, and every listed
  revision is checked against its content before any change. Pruned entries stay RAW, and stale entries are
  refused one by one.
- **Local ASR** is a proposal only (docs/TRANSCRIPT_ASR_FEASIBILITY.md). Its output would be heuristic machine
  evidence, never verification.
- Review aids are classified as operational configuration: they never change evidence or learning fingerprints.

## ADR-038: Read-only change detection and caption-grounded transcript review (2026-12-31, V0.4; approved by the owner 2026-12-31)

**Context.** `collection rescan` registered three subtitles the owner was still editing as new revisions, although it
was run only to look. Separately, 87 transcripts wait for human verification, and the videos show burned-in captions
that can be compared with the transcript.

**Decision.**
- **Looking and applying are separate.** `collection changes` is strictly read-only (it opens a view). `collection
  rescan` stores a scan manifest and only *proposes* transcript revisions. `collection import` no longer replaces the
  transcript of a registered episode as a side effect. New revisions come only from `collection apply-changes
  TOKEN --yes` (the token names the exact content; a file edited again is refused) or `transcript refresh -e EP`.
- **Caption evidence** (`transcript/captions.py`, `caption_reads`, migration 10). The caption region of retained
  frames is read first; frames, ids and hashes are untouched. Extra crops are extracted only inside cues without
  usable evidence (at most `max_targeted_frames`), as separate `CAP-…` files. The region is configured as fractions
  of the frame. Each image is read at two sizes; frames whose readings contradict each other (cross-fades) are
  unreadable.
- **OCR** is the engine built into Windows (`Windows.Media.Ocr`), called through Windows PowerShell with an argv
  list and a timeout. It is offline and adds no dependency. Without it, caption evidence is simply missing.
- **Comparison** (`transcript/caption_compare.py`, `textnorm.py`) aligns the whole transcript with the caption
  timeline word by word where the times are compatible. Only formatting is normalised; sign, decimals, percent,
  ranges, negation, direction and conditions stay distinct, and ambiguous separators are never resolved. Episodes
  whose captions *summarise* the speech are recognised, and their missing words are left unresolved rather than
  reported as conflicts.
- **Speech recognition is optional** (`transcript/asr.py`): a configured interpreter with openai-whisper and a local
  model file, run as an isolated subprocess (`-I`, minimal environment, timeout, RAM check). UVLE imports neither
  Whisper nor Torch, and downloads nothing. One run per episode, cached by audio, model, settings and helper hash.
- **Proposals, not corrections.** A proposal is built only from words visible in the caption and carries its evidence
  and certainty. `caption-candidates` writes a separate candidate SRT and a diff into the private reports folder, as
  the owner's directive of 2026-12-31 permits. Proposals contradicted by the audio are left out. Subtitle files,
  revisions, cue decisions and verification states are never changed.
- **Rule 17 amendment** (approved by the owner 2026-12-31). CLAUDE.md rule 17 now permits separately stored,
  machine-generated candidates and reconciled transcripts, provided that the original SRT and video are unchanged,
  every modification is traceable, evidence is preserved, unresolved differences stay visible, and the artifact is
  marked machine-generated, cannot pass for a verified revision and cannot silently replace the active transcript.
  Still prohibited: modifying originals, silent correction, invented speech, automatic HUMAN_VERIFIED.
- **Where the texts come from.** A subtitle file made by speech recognition is a derived artifact, not a transcript by
  the author of the video. The video, its audio and its burned-in captions are the source. Captions may be
  condensed, so they are not assumed to be a verbatim transcript either.
- Agreement with a caption, or of caption and audio, never verifies a transcript.

**Alternatives rejected.** Tesseract or RapidOCR (a new dependency that is not needed for these captions);
comparing one midpoint frame per cue (captions and cues have different boundaries); the FFmpeg `whisper` filter (needs a
model download, and showed no measured advantage); AI calls for OCR (cost).

## ADR-039: Evidence provenance, transcript reconciliation and a provisional multimodal pathway (2026-12-31; part D approved and activated by the owner 2026-12-31)

**Context.** The owner clarified that every supplied subtitle file was generated with Whisper. The author of the
videos publishes no transcript; the videos carry burned-in captions. The subtitles are therefore a derived machine
artifact, and requiring a person to perfect each one before any learning does not scale (88 episodes, 4 026 cues).

**A. Provenance** (`core/provenance.py`). Source evidence: video, audio, burned-in captions, frames. Derived: the
supplied SRT, OCR text, local ASR, visual observations, reconciled transcripts. Human: reviewed corrections, verified
revisions. Agreement counts *source channels* (audio, caption, visual), never machine outputs: a Whisper SRT and a
second Whisper run are one witness. The origin of a collection's subtitles is recorded only as the owner's statement
(`collection declare-origin … --yes`); it is never inferred.

**B. Reconciliation** (`library/reconcile.py`, `collection reconcile`, migration 11). A separate artifact built from
the stored ADR-038 comparison; nothing is extracted again. Each difference has a category, a disposition, a reason and
its evidence.
- Applied: a close spelling or technical term that the captions show repeatedly in the course, or other words where
  caption and audio agree against the transcript.
- Never applied: anything with a number, unit, direction, strength, negation, condition or trading side; a transcript
  word that is itself a word used in the course; another form of a word; a spelling the captions show only once.
- Unresolved, with both readings kept: condensed captions, missing speech, unreadable evidence.
- Formatting differences keep the original wording.
- The artifact is stale when the revision or its comparison changes. It is not a revision and never becomes one by
  itself.

**Two dimensions, no new transcript state.** `collection evidence-status` shows the machine dimension (`NOT_ASSESSED`,
`MACHINE_ASSESSED`, `MACHINE_RECONCILED`) next to the human one (`RAW`, `HUMAN_REVIEW`, `HUMAN_VERIFIED`, plus whether
cues were partially reviewed). The machine dimension is derived from artifacts and never sets the human one.

**C. Claim-level review** (`library/claims.py`, `knowledge claims`, `knowledge claim-decide … --yes`). Each knowledge
record is shown with its video times, frames, transcript, caption and ASR text, open differences, limits and index
role. Decisions are append-only and bound to the record's digest. A decision covers one record. It does not verify a
transcript and does not change the record's role.

**D. Provisional learning pathway** (`learning/provisional.py`), activated by the owner on 2026-12-31.
- It exists only in an isolated copy marked at creation (`workspace clone --provisional`); the mark is permanent.
- The locked field `learning.provisional_pathway` is the switch. It was `false` until the approval; were it `false`,
  the runner, the learning engine and session creation would refuse every model call in such a workspace. The strict
  pathway never reads the reconciled text, whatever the value.
- Activation authorises no model call. In a provisional workspace calls run only inside an approved session with its
  own budget and `--yes`; `learn run`, `pilot`, self-tests and experiments are refused there. The approved
  EP90 pilot budget belongs to the strict pathway.
- Its synthesis prompt (`learn-synthesis-provisional-v1`) says that the transcript is machine-generated, passes the
  captions and undecided readings along, and forbids choosing between them.
- On top of the unchanged validator, a record that rests on an undecided difference, or a narrated number that no
  caption confirms, is lowered to `flagged`.
- Records carry `pathway: provisional` and their support labels for good, even if the transcript is verified later.
  They are never `authoritative`, a provisional workspace compiles no Skill, and it can never be promoted.
- Sessions name the pathway and the exact reconciliation of each episode in their manifest. A strict approval cannot be used for provisional work or the reverse.

**Policy changes made with the activation (approved by the owner 2026-12-31)**

| Existing rule | Conflict | Change |
|---|---|---|
| CLAUDE.md rule 18; `learning.require_human_verified_transcript` (locked) | "Transcript-dependent learning passes run only on a HUMAN_VERIFIED revision" | Added to rule 18: "Exception (ADR-039): in a workspace marked provisional, inside an approved provisional session, they may run on a machine-reconciled transcript. The results are never authoritative." The field stays locked and true |
| `learning.provisional_pathway` (locked); CLAUDE.md rule 10 | Locked fields are invariants | The locked value changed from `false` to `true` with this approval; the field stays locked |
| ADR-015 (transcript-dependent learning needs verification) | Same as the first row | ADR-015 stays in force for the strict pathway; ADR-039 is named as its only exception |
| docs/ACCEPTANCE_CRITERIA.md L-2 | Passes refuse a transcript that is not HUMAN_VERIFIED | L-2 is limited to the strict pathway; L-2a covers the isolation of provisional results |
| ADR-026, CLAUDE.md rule 12 | Existing approvals cover strict work only | No change: a provisional session needs its own manifest, budget and approval |
| ADR-032, ADR-034, ADR-035, ADR-036 | Eligibility, index, Skills and promotion assume verified transcripts | No change: provisional results stay outside all four |

**Open question for a later decision (not implemented).** Whether a confirmed claim could make one record
authoritative without verification of the whole transcript. If the owner wants it, the proposed minimum is: the
record is re-derived in a strict workspace, every cited cue has a current `checked_ok` decision, no cited cue has an
undecided difference, the claim decision matches the current digest, and the Skill discloses "claim reviewed,
transcript not verified". Until then only the strict pathway produces authoritative knowledge.

**Alternatives rejected.** Relaxing the locked rule (silently weakens every existing guarantee); a new value in the
transcript state enum (mixes machine and human dimensions); storing provisional records next to strict ones (one missed
filter would leak them into a Skill).

## ADR-040: Numerical differences are never hidden (accepted by the owner 2026-12-31)

**Context.** The review sheet of one episode showed a decimal number in the transcript and the same digits without the
decimal comma in the OCR text, labelled `normalized_match`. The number normalisation was not the cause: it kept the two values
apart. The comparison dropped any difference as soon as *one* OCR reading agreed with the transcript, and a test
fixed that behaviour. The picture shows the comma; OCR lost it in some of the readings.

**Decision** (`textnorm-v5`, `caption-compare-v7`, `transcript-reconcile-v3`; ADR-038 and ADR-039 otherwise unchanged).
- New outcome `numerical_uncertain`: the readings of a caption disagree about a number, only one reading shows it, or a
  number was heard but not read. It counts as material and goes to the owner even if one reading, or a second
  Whisper run, agrees with the transcript. It also applies when the chosen reading agrees and another does not.
- Every numerical difference names its issue: separator, value, sign, unit, range, label or missing.
- Currencies, a missing unit, fractions (`1/2`), a negative number after another number, and leading zeros (`0618`)
  are no longer lost in normalisation. `Rp100` equals `100 rupiah`, not `$100` or `100`.
- A label with other digits (`M15`/`M5`) is a numerical difference. In capital labels only, `1`/`I` and `0`/`O` count as
  the same glyph (`TP1` read as `TPI`); two different digits never do.
- A number is never part of a proposal, so candidate SRT files no longer contain changed numbers (35 before). Those 35
  existed only in stored comparisons and in the separate, unverified correction candidates (ADR-038). An audit of all
  264 stored reconciliations (three rule versions, 88 episodes each) found no changed number in any of them, so
  provisional learning could never have received one. Older comparisons stay stored as history with
  `is_current=0`; no report, candidate, reconciliation or session reads them.
- The first reconciliation rules (v1) did change words of direction or result in 17 cues. They were replaced by v2
  before the provisional pathway was activated; v2 and v3 contain no such change.
- `collection caption-review --cached-only` compares again from stored readings and extracts nothing.

**Limits.** The counts are detected differences, not transcript errors and not an accuracy score. If transcript and all
readings share a wrong number, or no frame shows it, nothing is detected. Two
similar captions that follow each other can still be merged; their numbers then appear as uncertain, which costs a look
but hides nothing.

## ADR-041: Promotion integrity, recoverable replacement, support dimensions, publication check (accepted by the owner 2026-12-31: deterministic engineering acceptance, not live learning acceptance)

**Context.** An independent audit found that `workspace promote` accepted incomplete learning, missing or edited
outputs, changed sources and calls without a session record; that a change or an interruption during the replacement
could leave the target without its name or a change only in the archive; that a record citing a cue and a frame was
labelled `cross_modal_agreement` although nothing had been compared; and that a ZIP of the project folder contains
private files. All were reproduced on synthetic workspaces before the change.

**Decision.**
- *Two operations.* `workspace promote` (learning promotion) and `workspace technical-transfer`. Both require the
  current schema on both sides, an unchanged target, the strict pathway, unchanged sources and images, outputs that match
  their recorded hashes, knowledge that is derived again identically from those outputs, and every model call of the
  pilot linked to an approved and confirmed session, in scope, in time and within budget. Learning promotion also needs
  complete learning of every affected episode. Technical transfer lists and records what is unfinished instead. Neither
  creates an acceptance or a review decision. Only episodes that differ from the target are examined.
- *Workspace lock.* `workspaces/.locks/<name>.lock`, outside the renamed directories. Opening a workspace takes it shared,
  the replacement takes it exclusively; nobody waits, so nothing can deadlock.
- *Journal.* `workspaces/.promotions/active-<tx>.json`, written durably before the first rename. While it is open, both
  names are closed to other commands. A failure before the replacement is confirmed is undone at once. After a kill,
  `workspace promotion-recover` finishes or undoes it only if every directory has exactly the recorded content;
  otherwise it lists the copies and leaves the decision to the owner. Nothing is deleted or overwritten.
- *Support.* `evidence-support-v2` describes seven independent dimensions: availability, citation, machine agreement,
  semantic support, human review, external verification, practical validation. Agreement needs a stored comparison and
  names it. For numbers, value, unit, anchor, direction, condition and exception are listed separately. Meaning is
  `not_assessed`: UVLE does not judge it. Labels of older records are kept and shown as stored. Eligibility,
  ADR-039 and claim-level validation are unchanged.
- *Publication.* `uvle.util.distribution` checks the Git index for private kinds; archives, prompts and model files are
  ignored by Git.

**Compatibility.** No schema change (11), no stage, prompt or output schema version change. Visual fingerprints are the
same, so no completed model call has to be repeated. New synthesis and comprehension stages also record the hashes of
their output files; for older stages only the derivation is checked.

**Acceptance record.** What is established, and by what:

| Aspect | State |
|---|---|
| Implemented safeguards | The decision above; `workspace promote`, `technical-transfer`, `promotion-recover` |
| Regression-tested guarantees | Synthetic workspaces only, Python 3.11, 3.12 and 3.13: refusals, interruption at each step, repeated recovery, both copies kept, support dimensions, publication rules |
| Platform-specific validation | Locks, renames and recovery run natively on Windows. Linux and macOS locking is not validated natively |
| Historical artifacts | Synthesis and comprehension outputs completed before this decision may have no recorded output hash; only their derivation is checked. Hashes are never added afterwards, and nothing is learned again to obtain them. Outputs completed from now on record them at completion |
| Live learning validation | None. No real workspace has been promoted, transferred or recovered with this code |

**Remaining operational risks.**
- The locks protect cooperating UVLE operations, not arbitrary external programs (nor an older UVLE). The comparison
  after the renames detects a database change up to that moment, not later.
- Integrity hashes detect inconsistencies. They do not protect against a coordinated change of every artifact and its
  recorded hash.
- Citing evidence does not establish that the evidence supports the meaning of a claim.
- The publication check does not guarantee the absence of all private information.
- On Windows an open file in a workspace makes the rename fail; the replacement is then undone.
