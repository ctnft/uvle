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
