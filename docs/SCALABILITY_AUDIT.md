# Scalability Audit and Milestone Proposal (post-V0.3)

Status: **audit and proposal only**. Nothing below is implemented unless it says "implemented". Written
2026-12-29 against commit `af48bee` (working tree clean). No model calls were made for this audit. No private
episode content appears here; measurements come from the stored call log of one learning run (`ai_calls`).

## 1. Baseline

Environment verified: Windows 11, i7-13650HX (20 logical CPUs), 19.7 GB RAM, RTX 4050 Laptop (6 GB), SQLite
3.50.4 with FTS5 available. Python 3.11, 3.12, 3.13 (and 3.14, not a supported target) installed.

Tests: `python -W error::ResourceWarning -m unittest discover -s tests -t .` gives 174 tests, OK (1 skipped) on 3.11,
3.12 and 3.13. Doctor: 17 ok, 0 warnings, 0 failures.

| Area | State | Evidence |
|---|---|---|
| Source import, sha256 dedup | Implemented and tested | `sources/manager.py` (duplicate by `episodes.sha256`) |
| Preprocess, FFmpeg streaming grid decode | Implemented and tested | `orchestration/pipeline.py` `_stage_analysis`, `util/proc.stream` |
| Change detection, selection, dedup, frame cap | Implemented and tested | `visual/analysis.py` `detect`, `select` |
| Reinspection (dense window) | Implemented, live-tested once | `visual/reinspect.py`, `LearningEngine.execute_reinspection` |
| Transcript revisions, HUMAN_VERIFIED gate | Implemented, live-tested | `transcript/revisions.py`, ADR-015 |
| Supervised learning (visual/synthesis/comprehension) | Implemented, live-tested on 1 episode | `learning/engine.py`, run 13 |
| Immutable visual group membership | Implemented, tested, verified recovery on 1 episode | ADR-024, `VisualGroupMembershipTests` |
| Knowledge records + validation + history | Implemented, per episode only | `learning/validate.py`, store migration 3 |
| Comprehension cases and grading | Implemented, verdict cases auto-graded only | `learning/comprehension.py` `grade` |
| `knowledge/`, `skills/`, `repository/`, `validation/`, `integration/`, `evaluation/` packages | **Placeholder docstrings only** (V0.1 stubs) | each `__init__.py`, under 200 bytes |
| Cross-episode knowledge, collections, queue, Skill compiler, independent evaluation | Proposed only | `docs/V0_4_PROPOSAL.md`, `DEVELOPMENT_ROADMAP.md` |

`DEVELOPMENT_ROADMAP.md` is out of date: V0.2/V0.3 are not ticked, and the V0.3 row still describes a 3-episode
sample and optional ASR.

## 2. Measured learning cost (one 2.6-minute episode, run 13)

The official CLI result **does** expose token usage; it is stored in `ai_calls.usage_json`. The numbers below are
actual reported values, not estimates.

| Stage | Calls | Wall time | Turns | Cache-creation input | Cache-read input | Output |
|---|---|---|---|---|---|---|
| Visual (8 base + 2 follow-up) | 10 | 516.5 s | 132 | 187,201 | 242,594 | 62,407 |
| Synthesis | 3 | 310.2 s | 19 | 72,403 | 92,509 | 37,090 |
| Comprehension | 1 | 30.9 s | 2 | 16,680 | 0 | 3,840 |
| **Total** | **14** | **857.6 s** | **153** | **276,284** | **335,103** | **103,337** |

Uncached input was 68 tokens in total. The reference figure "about 12 calls per episode" is corrected to **14**.

Finding M1, the dominant cost driver: **turns, not calls.** Visual calls average 13.2 turns for about 11 supplied
frames. The model reads roughly one frame per turn, and every turn re-reads the growing context, so cache-read
input grows roughly quadratically with group size. The biggest visual call (17 turns) read 51k cached tokens, the
smallest (4 turns) 18k.

## 3. Defects and V0.3 acceptance blockers

| ID | Kind | Finding | Evidence |
|---|---|---|---|
| D1 | Validator defect | `PRACTICAL_CLAIM` matches negated wording ("not guaranteed") and flags it as a practical claim | `learning/validate.py:23`; 1 of 4 flagged records |
| D2 | Grader defect | Verdict labels overlap for "the source gives none" and "not shown" questions: a correct abstention is graded `fail_declined`, and a correct "No" is graded `fail` | `learning/comprehension.py` `grade` (lines 104–119) |
| D3 | Coverage defect | `needs_reinspection` is not cleared when a later follow-up covers the time range | private acceptance report R4 |
| D4 | Design defect (new) | Domain is a CLI argument, not persisted per episode. Without `--domain`, all synthesis stages and comprehension report `stale` (verified read-only), and a run would re-learn them (4 calls) | `LearningEngine.__init__` lines 73–74; same class of defect as ADR-023 |
| D5 | Side effect | `status()` writes: `coverage_report()` deletes and reinserts `evidence_coverage` on every status or plan display | `engine.py` `status` → `coverage.persist` |
| H1 | Human | 10 comprehension cases (8 needs_review, 1 fail, 1 fail_declined) await adjudication | private review file, unchanged since generation |
| H2 | Human | Disposition of 4 flagged knowledge records | private flag review file |

The local changes noted as pending review are resolved: they are committed in `af48bee` and pushed.

**Update 2026-12-29:** D1–D5 are fixed under ADR-025, each with failing-first regression tests
(`tests/test_v03_acceptance_fixes.py`). They were applied to the stored learning outputs with 0 calls. H1 and H2
remain with the user.

## 4. Scalability findings (source level)

| ID | Finding | Evidence | Impact |
|---|---|---|---|
| S1 | `plan()` recomputes `visual_stages()` once per synthesis segment (through `_synthesis_fp` → `_segment_inputs` → `accepted_observations` → `valid_visual_keys`). Each pass hashes every group's result file and queries its stage row. | Measured: `sha256_file` called 40 times = G×(S+1) with G=10, S=3; `_frame_entry` called 492 times for 125 frames | O(S·G) file hashes and JSON parses per plan, and `status()` adds more. Projected (not measured) for 2 h: S≈120, G≥34, so about 4,000+ hashes per plan |
| S2 | `_segment_inputs` rebuilds `set(seg["cue_ids"])` for every cue; `synthesis_package` uses a linear `next()` per frame | `engine.py` `_segment_inputs`, `synthesis_package` | O(C²)-like at a few thousand cues |
| S3 | `coverage_report` runs one `knowledge_evidence` query per record (N+1) | `engine.py` `coverage_report` | Grows with knowledge size, and later across episodes |
| S4 | Long videos lower analysis fps **uniformly** once duration × fps exceeds `max_analysis_frames` = 30,000 (about 2 h 05 m at 4 fps) | `pipeline.py:335` `analysis_fps(...)` | Directive conflict: quality drops just because a video is long |
| S5 | A **global** cap of 600 retained frames is ranked over the whole video. Frames dropped by the cap are recorded as `frame_cap`, but importance is classified after selection, so a capped frame never becomes a CRITICAL gap. | `analysis.py:285–290`, `coverage.classify` | At the measured density (118 retained frames per 155 s), a 2 h video wants about 5,500 frames, roughly 9× the cap. Dense regions can starve others. |
| S6 | The whole `grid.bin` is read into RAM | `pipeline.py:361–362` | Bounded (about 40 MB at the cap) only because of S4. Removing S4 needs chunked detection with boundary state. |
| S7 | Every task copies its frames into the task directory | `engine.py` `_write_task` (`shutil.copyfile`) | `ai/tasks` is 43 MB against 26 MB of episode evidence for one episode |
| S8 | Calls scale linearly with duration (about 5.4 calls per minute measured), and runs are capped at 25 calls | `ai.max_calls_per_run` | A 2 h episode extrapolates to hundreds of calls over many supervised runs. Call density, not orchestration, is the first scalability limit. |
| S9 | Comprehension sends all episode knowledge in one package | `run_comprehension` | Fine per episode, unbounded across episodes; needs retrieval scoping |
| S10 | No collection, queue or cross-episode tables; episode order comes only from filename parsing | store migrations 1–4, `sources/manager.py` | Prerequisite for V0.3.2 and V0.4 |

## 5. Proposed milestones

### V0.3-final: close the acceptance gate (0 model calls)

Fix D1–D5 with failing-first regression tests:

* D1: negation-aware claim rule, conservative: only clear negations directly before the term are exempt.
* D2: probe kinds `none_given` / `not_shown`, with a grader version bump. Stored answers are re-graded
  deterministically into a *separate* score set; the original score is kept unchanged.
* D3: clear `needs_reinspection` when a later follow-up covers the time range.
* D4: persist the domain per learning plan (migration 5) and refuse a conflicting `--domain` without an explicit
  revision.
* D5: make `status()` and `plan()` read-only.

Then human adjudication (H1, H2) closes the gate. Preserve ADR-024 behaviour.

### V0.3.1: efficiency (measure, then optimise)

1. `uvle learn metrics` (no AI): per-stage calls, turns, tokens, wall time, package and image bytes, read from
   `ai_calls` and the task directories. This is the baseline report format.
2. Simulated-scale benchmark tests: synthetic manifests for 30 min and 2 h equivalents, without media. They count
   hashes, queries and parses, and assert bounds.
3. Per-plan memoisation of visual group status and accepted observations, invalidated on writes. Fixes S1–S3.
4. Turn efficiency: a visual prompt revision that asks for all frame reads in one parallel tool turn, plus a check
   that this CLI version honours parallel `Read`. Needs a small approved live budget.
5. Follow-up consolidation and REDUNDANT exclusion (R2 in the private report).
6. Task-directory frames as hardlinks where the filesystem allows, with copy as the fallback. The access-log
   verification is unchanged.
7. Only after 1–4 are measured: group-size and segment-size tuning, with quality guards (accepted-observation rate,
   CRITICAL coverage, validator rejects).

### V0.3.2: long videos and collection infrastructure

1. Chunked change detection with carried boundary state; constant analysis fps (S4, S6).
2. Hierarchical, per-window evidence budgets in place of the global cap. Over-budget CRITICAL candidates become
   explicit coverage gaps that pause the run (S5).
3. Separate abstractions for decode chunk, evidence window, learning segment and chapter.
4. Collections: identity, explicit ordering, prerequisites, ongoing or complete, per-episode state.
5. SQLite learning queue with transactional states (pending, ready, blocked, running, paused, failed, complete,
   stale, needs_review), stale-run recovery and idempotent completion.
6. Collection budgets (calls, estimated context, time, disk, episodes, retries). `batch plan` runs without AI.
   Execution remains one supervised episode per approved run; anything else needs an ADR and approval
   (CLAUDE.md rule 12).

### V0.4 (revised): incremental cross-episode knowledge

Global knowledge repository on SQLite: atomic records, versions, aliases, and an FTS5 index (`LIKE` fallback).
Relation table (equivalent, supports, contradicts, depends_on, extends, example_of, exception_to, supersedes,
related_to) with explicit cycle handling. Deterministic novelty candidates first; AI adjudication only for uncertain
pairs. Revision propagation along Source → Evidence → Observation → Knowledge → Skill → Evaluation, invalidating only
affected artifacts. Retrieval-scoped comprehension. `uvle findings review` (from the original V0.4 proposal).

### V0.4.1: Skill compiler. V0.5: independent evaluation

As in the roadmap, with progressive-disclosure packages, provenance, drafts, diffs and rollback. No automatic
installation. Independent evaluation uses human-authored and held-out cases, separates generation, answering and
grading, and compares against a baseline.

## 6. Dependency graph

```
V0.3-final (D1-D5, human H1/H2)
   └─> V0.3.1  metrics ─> scale benchmarks ─> memoisation ─> turn efficiency ─> follow-up/group tuning
          └─> V0.3.2  chunked detection ─> window budgets ─┐
                      collections ─> queue ─> collection budgets ─┤
                                                                  └─> V0.4  knowledge repo ─> relations ─> novelty
                                                                             ─> revision propagation ─> scoped comprehension
                                                                                └─> V0.4.1 Skill compiler ─> V0.5 evaluation
```

## 7. Acceptance criteria (proposed)

| Milestone | Criteria |
|---|---|
| V0.3-final | Regression tests reproduce D1–D5 before the fix and pass after it. Re-grading uses 0 calls, and the original scores are unchanged in the DB. `status()` performs no writes (test). Domain mismatch is refused (test). H1 and H2 are recorded by the user. |
| V0.3.1 | Metrics report matches `ai_calls` exactly. Plan on the 2 h simulation is O(G+S) file hashes (test bound). Unchanged rerun gives 0 calls (already true; regression test kept). Live verification of the turn-efficiency prompt on an approved budget shows fewer visual turns with no loss of CRITICAL coverage and no rise in validator rejects. |
| V0.3.2 | 2 h simulation: peak RSS bounded independently of duration (measured). Constant analysis fps. Capped CRITICAL candidates appear as gaps. Queue survives a killed process and resumes without redoing complete work (test). 500-episode `batch plan` with no AI and bounded memory. |
| V0.4 | Adding episode N+1 touches no earlier episode's learning stages (test). Conflicts are never merged (test). A revision change invalidates only dependent records (test). |

## 8. Hypotheses (not results)

* Parallel frame reads cut visual turns from about 13 to about 2–4 per call, and visual cache-read input by roughly
  50–75%. Calls are unchanged.
* Follow-up consolidation plus a larger group size, once turns are flat, could bring the measured episode from 14
  calls to about 9–10 (−30 to −35%). This must be gated by quality metrics.
* S1–S3 fixes make no visible difference at 2.6 minutes (plan takes 59 ms today) and matter only at long-video or
  collection scale.
