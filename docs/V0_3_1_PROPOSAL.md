# V0.3.1 Proposal: Efficiency of Supervised Learning

Status: **PROPOSED, not approved for implementation.** V0.3.1 starts only after V0.3 final acceptance and a separate
user approval. The original audit is docs/SCALABILITY_AUDIT.md, kept unchanged as the original record. This document
revises its §5 "V0.3.1" and answers findings S1–S8 there. Long videos, adaptive depth and the review queue are in
docs/SCALABLE_LEARNING_ARCHITECTURE.md. Supervision is in docs/adr/PROPOSED_ADR_026_BUDGET_BOUNDED_SESSION.md.

> **Measurement correction (V0.3.1, 2026-12-29).** This proposal read the CLI's `num_turns` (about Reads + 2) as
> one Read per round trip. V0.3.1 instrumentation showed that the unchanged prompt already requested all 13 Reads of
> a group in one assistant message, while `num_turns` was still 15. The turn-reduction premise below is therefore
> not supported. The grouped-reads variant gave no measurable benefit and is not adopted. Results:
> docs/reports/V0_3_1_ACCEPTANCE_REPORT.md. The text below is kept as the original proposal.

Labels used in this document:
* **BASELINE** — measured from stored artifacts.
* **IMPLEMENTED** — in the working tree.
* **PROPOSED** — not built.
* **APPROVED** — user approved.
* **MEASURED** — result of an experiment.
* **HYPOTHESIS** — unverified expectation.

## 1. Verified baseline (BASELINE)

Source: `ai_calls.usage_json` of run 13 (calls 5–18) in the private Episode 91 workspace. The figures were re-read
from the database and task directories for this proposal. Calls 1–4 were V0.2 pilot calls and are excluded. Source:
155.52 s (2.592 min), 1280×720, 30 fps, 4.26 MB.

| Task kind | Calls | Wall s | Turns | Uncached input | Cache creation | Cache read | Output (of which thinking) | Reads |
|---|---|---|---|---|---|---|---|---|
| Visual | 10 | 516.5 | 132 | 54 | 187,201 | 242,594 | 62,407 (619) | 111 |
| Synthesis | 3 | 310.2 | 19 | 12 | 72,403 | 92,509 | 37,090 (5,173) | 13 |
| Comprehension | 1 | 30.9 | 2 | 2 | 16,680 | 0 | 3,840 (230) | 0 |
| **Total** | **14** | **857.6** | **153** | **68** | **276,284** | **335,103** | **103,337 (6,022)** | **124** |

Per visual task: 13.2 turns and 11.1 supplied frames (111 frames over 10 tasks). `files_read` equals the supplied set
in every call. All 14 tasks completed on their first attempt.

**Token categories are different quantities and are never added together.**
* *Uncached input* is new prompt text billed at the full rate.
* *Cache creation* is prompt text written to the prompt cache.
* *Cache read* is previously cached prefix re-read on later requests of the same session.
* *Output* is generated text, including thinking.

The CLI reports these per call. Their sum is not a measure of subscription quota consumption. This proposal makes no
assumption about how the subscription counts usage or what its limits are.

**Observation (BASELINE) and inference (HYPOTHESIS).** In every visual call, `num_turns` = Read calls +
StructuredOutput calls + 1. For example, 15 Reads → 17 turns, and 1 Read + 2 StructuredOutput → 4 turns. This is
consistent with one Read per assistant turn, i.e. sequential reads. The stored record keeps only per-call totals and
the final `iterations` entry, so it cannot prove it.

Each extra turn re-sends the growing context, which is one plausible source of cache read. Cache read is *not*
assumed to be avoidable work: cached prefixes may be the cheapest way to provide the needed context.

Other baseline figures:
* Calls 13–14 were reinspection follow-ups (`visual:x…`): 7 frames, 54.8 s, cache creation 15,442, cache read 29,450,
  output 5,943.
* Coverage: 125 retained frames (93 selection, 32 reinspection) and 63 suppressed candidates. CRITICAL 68/68
  inspected; 14 REDUNDANT frames skipped by rule.
* Knowledge: 38 records, 0 rejected, 3 flagged now (4 at the run).
* Derived storage: 70.1 MB for a 4.26 MB source (16.5×). 23.9 MB of it (34 %) are byte copies of frames in task
  directories (visual 19.7 MB, synthesis 4.2 MB; `shutil.copyfile`, engine.py). Those frames already exist under
  `episodes/<id>/frames` and `reinspect`.
* Human review: 13 open items (10 comprehension cases, 3 flagged records) for one 2.6-minute episode.

## 2. Metrics (definitions)

Every metric is computed per call from stored artifacts and aggregated by task type (visual, synthesis,
comprehension, follow-up), per episode and per run. Definitions:
* "Source minute" = `episodes.duration_seconds / 60`.
* "Accepted record" = a knowledge record with `source_fidelity = supported`.

| Metric | Definition | Episode 91 baseline |
|---|---|---|
| calls_by_task_type | count of `ai_calls` per task kind | visual 10 (2 follow-ups), synthesis 3, comprehension 1 |
| turns_by_task_type | Σ `num_turns` per task kind | 132 / 19 / 2 |
| frames_per_visual_task | supplied frames / visual calls | 11.1 |
| turns_per_frame | Σ visual `num_turns` / Σ supplied visual frames | 1.19 |
| output_tokens_per_frame | visual output tokens / supplied visual frames | 562 |
| reads_per_assistant_message | Read tool_use blocks per distinct assistant `message.id`; max and mean per call | not recorded (§4.1) |
| parallel_read_ratio | assistant messages with ≥ 2 Read blocks / assistant messages with ≥ 1 Read block | not recorded (§4.1) |
| token_categories | uncached input, cache creation, cache read, output, thinking: each reported separately | table §1 |
| tokens_per_source_minute | each category / source minutes, separately | output 39,867; cache creation 106,588; cache read 129,280; uncached input 26 |
| tokens_per_accepted_record | each category over all learning calls / accepted records | output 2,952; cache creation 7,894; cache read 9,574 (35 records) |
| context_package_bytes | bytes of `prompt.md` + attached frame files per call (the package is embedded in the prompt) | visual prompt 3.1–9.0 KB + frames 0.19–2.6 MB; synthesis prompt 31–41 KB |
| cache_reuse | cache read / (cache read + cache creation + uncached input), per call: share of input context served from cache | visual 56 %; synthesis 56 %; comprehension 0 % |
| cache_read_per_turn | cache read / `num_turns` | visual 1,838; synthesis 4,869 |
| cache_read_amplification | cache read / cache creation per task kind. Descriptive only: values above 1 mean cached context was re-read more than once on average. It is not a waste measure | visual 1.30; synthesis 1.28 |
| retry_overhead | calls beyond the first attempt per task / all calls, and their token categories | 0 / 14 |
| reinspection_overhead | follow-up visual calls / visual calls; their frames / visual frames; their tokens per category | 2 / 10 calls; 7 / 111 frames; output 5,943 |
| validator_rejection_rate | rejected / produced records, plus flagged / produced records | 0 / 38; flagged 3 / 38 (7.9 %) |
| evidence_coverage | inspected / required per importance class; plus unresolved and budget-excluded counts | CRITICAL 68/68; SUPPORTING 31/31 |
| execution_time | wall seconds per call and per task type; deterministic stage seconds recorded separately | 857.6 s AI; deterministic not yet recorded |
| wall_seconds_per_source_minute | Σ call wall seconds / source minutes | 330.9 |
| storage_amplification | bytes under `episodes/<id>` plus `ai/tasks/*<id>*` / source video bytes | 16.5 |
| duplicate_evidence_bytes | task-directory files byte-identical to an episode evidence file | 23.9 MB |
| human_review_items_per_source_minute | open review items / source minutes | 5.0 |

## 3. Optimization targets, in priority order (PROPOSED)

Each item names its metric. The expected effect is a hypothesis until measured.

1. **Internal turn reduction.** Visual calls should read their frames in one assistant message, or in few, if Claude
   Code executes parallel tool calls (§4). Metric: `turns_by_task_type`, `turns_per_frame`.
2. **Repeated context reduction.**
   - A shorter stable preamble.
   - Evidence manifests that list frame IDs, times and importance without repeating what the frames show.
   - No repeated file discovery: the prompt names exact paths.
   Metric: `context_package_bytes`, cache creation per call.
3. **Cache-read amplification reduction.** Expected to follow from 1, but measured, not assumed. Metric:
   `cache_read_per_turn`, `cache_read_amplification`.
4. **Output token efficiency.**
   - Compact observations for REDUNDANT and CONTEXTUAL frames; full descriptions for CRITICAL and SUPPORTING frames.
   - This is a prompt change, so the prompt version is bumped (rule 20).
   Metric: `output_tokens_per_frame`, with no loss of CRITICAL coverage.
5. **AI invocation reduction.**
   - Consolidate compatible follow-up tasks: the baseline needed 2 calls for 7 frames.
   - Context-aware grouping that keeps a visual demonstration in one group.
   - These change plan behaviour, so the stage version is bumped, and they apply to new plans only (ADR-024).
6. **Deterministic processing efficiency** (§5).
7. **Storage efficiency** (§5.2).
8. **Human review efficiency.** The review queue (docs/SCALABLE_LEARNING_ARCHITECTURE.md §3).

## 4. Live experiment: visual read packaging (PROPOSED; ≤ 4 calls provisionally approved)

The user provisionally approved at most **4** live calls, to be used only after V0.3 final acceptance and after this
exact plan is presented. The approval covers nothing else. Nothing below has run.

### 4.1 Prerequisites (deterministic, 0 calls)

1. **Instrumentation.** The runner already parses `stream-json`, but it stores only total tool counts. Add this per
   call:
   - tool_use blocks grouped by assistant `message.id` (the CLI may emit one event per content block), stored as an
     ordered list of `(message_id, [tool names])`;
   - `reads_per_assistant_message` (max and mean) and `parallel_read_ratio`.
   Unit-test it with synthetic stream fixtures for these cases:
   - sequential: one Read per message;
   - parallel: several Reads in one message;
   - one message split over several events;
   - a malformed line.
   The redacted raw stream stays in the task directory only (rule 15).
2. **Isolated copy.**
   - Create a new workspace (e.g. `<workspace>-exp-v031`): the database through the SQLite backup API, plus the
     episode and task files.
   - Verify the copy table by table and by file hash.
   - The original workspace is never opened for writing during the experiment; its accepted artifacts are not touched.
3. **Comparable configuration.**
   - Same model and CLI version (recorded).
   - Same tools, exactly `Read` and `StructuredOutput`.
   - Same frames, same importance classes, same output schema.
   - Each prompt variant has its own prompt version.
   - No new tool, no API, no `--bare`.

### 4.2 Calls

| # | Arm | Group (frames) | Purpose |
|---|---|---|---|
| 1 | A: current prompt, unchanged | g04 (13) | Run-to-run control against baseline call 8 (15 turns; cache creation 21,315; cache read 30,651; output 6,796) |
| 2 | B: the prompt asks to issue all Read calls in one message, then analyse | g04 (13) | Whether parallel reads occur, and their effect |
| 3 | B | g07 (12) | A second group, so one result is not over-read |
| 4 | Reserve. If B produced no parallel reads, C: a bounded alternative packaging, chosen from §4.4. If B worked, a repeat of B on g04 for variance. Otherwise unused | g04 | Alternative or variance |

**Stop conditions.** Stop the experiment, with no retry, on any of these:
- after the 4th call;
- any permission denial or a tool other than Read and StructuredOutput;
- a read outside the task directory;
- a usage-limit or authentication error, which is never retried;
- schema failures on two calls.

### 4.3 Evaluation (deterministic)

- **Parallelism.** Real parallel tool use is accepted only from the recorded CLI stream: at least one assistant
  message with ≥ 2 Read blocks. The prompt asking for it is not evidence.
- **Measured per arm:**
  - turns;
  - the token categories;
  - wall time;
  - validator results;
  - evidence coverage (every supplied frame read, the same CRITICAL frames inspected, no rise in `unclear`);
  - a human spot-check of CRITICAL descriptions against arm A.
- **Limits.** With 1–2 calls per arm, the results are indications, not statistics. They are reported as MEASURED with
  these limits stated, and they do not change the original workspace.

### 4.4 Alternatives if parallel reads are unavailable or unreliable

None of these needs a new tool. Each would get its own test and approval.

- **Context-aware grouping.** Fewer, coherent groups.
- **Original-resolution targeted inspection.** Crops only where detail matters.
- **Reduced file discovery and leaner manifests.**
- **Consolidated follow-up tasks.**
- **Contact sheets for low-detail evidence only.** A contact sheet never replaces a legible original where small text,
  chart labels, numbers or visual details matter, and is never used for CRITICAL frames.

## 5. Deterministic engine optimizations (PROPOSED unless marked)

### 5.1 Findings and scope

| Item | Where | Proposed change |
|---|---|---|
| Repeated hashing inside `plan()` (audit S1) | `visual_stages()` recomputed per synthesis segment; group result files hashed G×(S+1) = 40 times per plan for Episode 91 | one hash per file per command, keyed by (path, size, `mtime_ns`); verified against the manifest hash |
| Repeated visual group status computation (S1) | `status()`, `plan()` and `run()` each derive every group's state, and `plan()` repeats it per segment | compute once per command scope; recompute after any write in the same scope |
| Repeated manifest parsing (S1) | `_frame_entry` called 492 times for 125 frames in one plan | load once per command, keyed by (size, `mtime_ns`, SHA-256) |
| N+1 coverage queries (S3) | coverage computation | **IMPLEMENTED** (ADR-025): one JOIN |
| Repeated observation loading | visual `result.json` files read for coverage, synthesis packaging and reports | load once per command, keyed by the recorded output hash |
| Repeated JSON serialization | canonical JSON produced several times for the same object when fingerprinting | serialize once per fingerprint computation |
| Unnecessary evidence copies (S7) | task-directory frame copies, 23.9 MB | hardlink with fallback (§5.2) |
| Repeated fingerprint computation | stage fingerprints recomputed in status loops | memoize per command, keyed by their inputs |
| Quadratic lookups (S2) | `_segment_inputs` rebuilds a set per cue; `synthesis_package` uses a linear search per frame | build each index once per call |

**Memoization rule.** A cached value lives only for one command invocation, inside one store connection. It is keyed
by everything that could change it:
- SQLite `PRAGMA data_version`;
- file size, `mtime_ns` and SHA-256.

Any write through the engine clears the scope. There is no cross-process or on-disk cache of derived state. Each
memoized function gets a test showing that a changed input (database row, file content, transcript revision)
invalidates it.

### 5.2 Hardlinks for immutable evidence

- **Scope.** Only frame images copied into task directories. Extraction writes them once and never modifies them.
  Originals (source videos and subtitles) are never linked or touched (rule 5).
- **Policy:**
  1. Verify that the source SHA-256 equals the manifest hash.
  2. `os.link`.
  3. On any `OSError`, fall back to `shutil.copyfile`. This covers a cross-volume path, FAT/exFAT, permissions, and
     the NTFS limit of 1024 links per file.
  4. Record the method per file.
- **Task processes cannot modify evidence.** The model's tools are only `Read` and `StructuredOutput` (ADR-022), and
  permission denials are audited. UVLE writers must write a new file and `os.replace` it, which breaks a link
  instead of changing the shared content. A test asserts this for every evidence writer. Where immutability cannot
  be guaranteed, copy.
- **Integrity.**
  - `doctor` and the integrity check compare hashes, whatever the method.
  - A mismatch means copy and report, never link.
  - Setting the read-only attribute would apply to all links of a file on Windows, so it is not used as the guard.
- **Cleanup.** `cache clean ai` unlinks task files, which removes only the link. A test verifies that the episode
  frame and its hash survive cleanup.
- **Windows.**
  - NTFS hardlinks need no admin rights.
  - Symlinks (which need a privilege) and junctions are not used.
  - Tests exercise the fallback where links are refused.
- **Expected saving (HYPOTHESIS):** up to 23.9 MB of 70.1 MB for Episode 91.

Source integrity is not traded for disk savings.

### 5.3 Measurement

- **Stage timings.** Record wall time per deterministic stage, for `deterministic_seconds_per_source_minute`.
- **Plan projections.** `uvle learn plan` shows the §2 projections before any call: calls, frames per call, expected
  turns under the current prompt. No AI is needed.

## 6. Benchmark matrix (PROPOSED)

The initial measured baseline is Episode 91 (§1). Development and regression use deterministic synthetic workloads
from `uvle.util.synth` (FFmpeg `lavfi`, text via `textfile`), with 0 AI calls. They measure:
- preprocessing time and peak RAM;
- disk per category;
- retained and suppressed frames;
- importance classes;
- groups;
- the `learn plan` estimate;
- queue behaviour.

| Scenario | Synthetic construction | Main questions |
|---|---|---|
| Short static lecture | 5 min, one static slide per minute, dense subtitles | Few frames; transcript-led plan; no wasted visual calls |
| Short slide-based explanation | 5 min, slide change every ~20 s, captions on slides | Text-bearing frames classified CRITICAL; group sizes |
| Short dense chart tutorial | 5 min, drawn charts with small labels and numbers changing every few seconds | Legibility preserved; no contact sheets for labels; frame budget escalation |
| Rapid visual demonstration | 3 min, scene change every ~2 s | Suppression is recorded, not silent; coverage-ledger gaps |
| Long instructional video | 60 and 120 min, mixed segments | Chunking, boundary state, hierarchical budgets (V0.3.2) |
| Repetitive multi-episode series | 20 episodes sharing slides and phrases | Deduplication and reuse across episodes (V0.4) |
| Collection with contradictory knowledge | 2–5 episodes with planted contradicting numbers | Conflicts surface as review items, never auto-resolved |
| Collection receiving new episodes | add episodes to an existing collection | Scope rules: new episodes need a new or extended session |
| Scale: 100 and 500 episodes | simulated episode records and queue items, no media decode | Plan, status, queue and ledger time and memory; database size |

Simulated workloads test the deterministic engine and the queue. They are **not** evidence of AI learning quality.
Real material is used only after the user provides it and approves its live budget. No 100-episode live run is
needed to validate the queue architecture.

## 7. Out of scope for V0.3.1

- **Unattended or batch AI over several episodes.** This is still forbidden by CLAUDE.md rule 12; see
  docs/adr/PROPOSED_ADR_026_BUDGET_BOUNDED_SESSION.md.
- **Long-video chunking** (V0.3.2).
- **Cross-episode knowledge** (V0.4).
