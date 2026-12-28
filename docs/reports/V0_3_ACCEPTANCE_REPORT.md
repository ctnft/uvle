# V0.3 Acceptance Report

**V0.3 status: ACCEPTED (2026-12-29)**, on the user's authorization after the final verification below. The live
run and the remediation of 2026-12-28 are unchanged further down.

| # | Criterion | State |
|---|---|---|
| 1 | Technical learning pipeline complete | ✅ Episode 91: all 14 stages valid, `learning complete: True`, 0 calls still needed |
| 2 | Registered evidence coverage | ✅ CRITICAL 68/68 inspected; 0 unresolved CRITICAL gaps among *registered* CRITICAL evidence. This is coverage of the frames UVLE registered, not a guarantee that every important moment of the video was detected (heuristic selection; see docs/SCALABLE_LEARNING_ARCHITECTURE.md §2.3) |
| 3 | Knowledge validation, with documented flags | ✅ 35 supported, 3 flagged, 0 rejected by the validator. Human dispositions are recorded separately: 2 kept flagged, 1 rejected as operational knowledge (kept, excluded from authoritative use), 1 confirmed supported |
| 4 | Comprehension evaluation | ✅ Original automatic: 9 pass, 8 needs_review, 1 fail, 1 fail_declined (unchanged). Re-grade `grade-v2`: 9 pass, 10 needs review. Human set (ADR-027): 10 correct. Combined: 19/19 semantically correct, with 3 citation deficiencies and 2 verdict-classification mismatches kept |
| 5 | Software defects from the audit | ✅ D1–D5 fixed with regression tests (ADR-025) |
| 6 | Human adjudication | ✅ 15 decisions recorded in set `EP91-V03-final` (10 comprehension, 4 knowledge, 1 coverage), bound by hash to the reviewed subjects |
| 7 | Migration integrity | ✅ Schema 6. Migrations 4→5→6 tested; each live step diffed table by table against a backup; backups kept for every step |
| 8 | No AI during finalization | ✅ `ai_calls` unchanged at 18 |

The comprehension result is evidence of consistency with the source only. It is not proof of trading competence,
profitability, external factual validity or Agent Skill performance. The original automatic evaluation remains
9/19 passes and is not reported as 19/19.

**Call counts.**
* The 14-call baseline is run 13 only: the V0.3 learning run of Episode 91 (10 visual, 3 synthesis,
  1 comprehension). It is the only valid basis for V0.3.1 performance comparisons.
* The 18 rows in the workspace `ai_calls` table are run 13 plus 4 V0.2 pilot calls (runs 7–9: different prompts,
  schema and task kinds).
* The V0.3 live authorization counted 17 of 18 approved calls: run 13 (14) plus 3 self-test calls in separate
  self-test workspaces.
* Do not compare across these scopes.

This summary contains no lesson content. The detailed report is private:
`workspaces/lion-capital/reports/V0_3_FINAL_ACCEPTANCE_EP91.md`.

## Acceptance fixes (2026-12-29, ADR-025)

| Area | Result |
|---|---|
| Defects | D1: negated practical-claim wording was flagged. D2: verdict-label ambiguity was auto-failed, and absence answers had no distinct class. D3: `needs_reinspection` was not cleared by a clear linked reinspection. D4: the domain was not persisted, so status without `--domain` showed 4 stages stale and a run would have spent 4 calls. D5: inspection commands wrote; status persisted coverage rows and recorded a plan on a fresh episode, a view with another config superseded the plan, and any view open marked running work interrupted. |
| Reproduction | Each defect reproduced on `af48bee` with synthetic fixtures before the fix (27 tests in `tests/test_v03_acceptance_fixes.py`, including no-logical-write checks per inspection command, migration 4→5, and unknown or mixed domains). |
| Semantics | D1 (`learn-validate-v2`): exempts only direct negation, uncertainty and warnings; affirmative, ambiguous and mixed sentences still flag. D2 (`grade-v2`): seven semantic classes; label mismatches go to `needs_review_*` with a candidate class; no absence answer is auto-correct; no v1 failure can pass. D3 (`reinspection-link-v1`): timestamp overlap alone never resolves; resolution history is append-only. D4: backfill only for a single unambiguous domain, with provenance. D5: rolled-back views without crash recovery. |
| Migration | A first version of migration 5 had been applied before the semantics were tightened. It was archived, not edited, and the workspace was restored to schema 4 and checked identical to its backup before the final migration was applied. |
| Applied to Episode 91 | Migration 5 backfilled domain `trading` (all 38 knowledge records agree). `knowledge validate`: 1 record flagged → supported (history recorded; superseded validation files archived byte-identical). The comprehension checkpoint was re-keyed after verifying that the stored answer package was identical. `comprehension regrade`: 2 cases fail → needs review (separate score set). 1 SUPPORTING frame needs_reinspection → inspected via its linked reinspection request. **0 Claude calls** (`ai_calls` still 18). |
| Preserved | Unchanged against the backup: visual groups, learning plans, original comprehension results, AI call log, frames, knowledge evidence links, findings, reinspection requests, transcript revisions. Every task and episode file is byte-identical except the three archived validation files. Transcript file hash unchanged. |
| Tests | 211, OK on Python 3.11, 3.12 and 3.13 with `-W error::ResourceWarning`, 1 skipped (after ADR-027 and the fixture cleanup). Doctor: 17 ok. |
| Remaining | None for V0.3. Flagged and rejected knowledge is preserved by design and does not block acceptance. |

## Live acceptance (2026-12-28)

| Area | Result |
|---|---|
| Transcript | Revision 3 HUMAN_VERIFIED by the user. The full SHA-256 matched on disk before learning. Refresh found no new revision. Alignment was rebuilt for rev 3 and visual evidence reused. Revisions 1–2 kept. No automatic correction. |
| Claude calls | **17 of 18 approved**: AI-4 1, learning security 2, Episode 91 run 14 (`--max-calls 15`). 0 retries, 0 invalid outputs, 0 usage-limit pauses. Subscription login only, no API key. |
| AI-4 security | Pass (fresh call in a new workspace; the old one would have reused a V0.2 result) |
| Learning security | Failed as run, only because Claude Code's `StructuredOutput` was not on the allowed-tool list. Passes when re-evaluated under ADR-022 (0 calls). Both reports kept. |
| Structured output | Compatible. All 17 calls schema-valid. |
| Evidence access | Verified from stream-json tool logs: 111/111 frames supplied to visual calls were read. `StructuredOutput` is not counted as access. |
| CRITICAL coverage | 68/68 accessed and described. 48 cited by knowledge. 0 gaps. Reinspection added 7 frames (1 SUPPORTING, 6 REDUNDANT, 0 CRITICAL). |
| Knowledge | 38 records: 34 supported, 4 flagged (3 ambiguous measurement anchor or drawing-geometry inference, 1 probable validator false positive), 0 rejected. 17 findings (2 suspected transcript issues, 12 ambiguities, 3 visual–narration discrepancies). |
| Comprehension | 19 cases (17 model-generated probes, 2 controls), answer keys not exposed. 9 pass, 8 needs_review, 2 fail. Both failures are verdict-label mismatches with correct content. |
| Historical findings | 19 V0.2 items: 13 resolved by human correction, 2 suspected transcript issues, 1 ambiguity, 1 minor visual–narration discrepancy, 2 unresolved discrepancies kept open. 0 instructional contradictions. |
| Resources | Learning run 14 min 19 s wall, 857.6 s model time, 103,337 output tokens, API-equivalent $4.36 (not billed). |
| Defects found and fixed (uncommitted) | ADR-022 (allowed tools); ADR-023 (answer key was written into the model's directory before the call, though not read; revalidation without `--domain` rewrote the record domain and made comprehension stale). Each has a regression test. |
| Tests | 174 (164 before the remediation; an earlier version of this report said 165, a counting error), OK on Python 3.11, 3.12 and 3.13 with `-W error::ResourceWarning`, 1 skipped. |
| Remediation (ADR-024) | Visual group membership is persisted per learning plan (store schema v4); added evidence goes to follow-ups; explicit invalidation for modified, removed or reclassified evidence, source, plan, prompt and schema revisions; completion requires the stage record, the fingerprints and the output hash to agree. The two stale groups were recovered from recorded membership after independent verification (fingerprint, output hash against a pre-change snapshot, access log, reproduced validation): complete with **0 calls**. Knowledge records and comprehension results are unchanged. |

**Resolved: the regrouping blocker.** One frame added by reinspection had shifted a chunk boundary of the
recomputed groups. With membership now fixed (ADR-024), the two groups were verified and recovered with 0 calls. 1
of the 18 approved calls remains unused.

**Remaining blockers:**
* human adjudication of 8 open and 2 failed comprehension answers, and of 4 flagged records;
* the user's review of the uncommitted fixes before any commit.

Suspected evaluator defects (verdict semantics for "none given" and "not shown" questions; a negated "not
guaranteed" triggering the practical-claim flag) are documented, not patched.

**Efficiency notes (measured).** Baseline is 12 calls per ~2.5-minute episode. Ways to reduce it:
* Drop REDUNDANT frames from follow-ups and merge follow-ups into one call (−1 call).
* ~~Pin group membership~~ done (ADR-024).
* Clear `needs_reinspection` once a follow-up covers the time range.
* Make comprehension verdicts explicit for "not shown" and "none given" answers.

**V0.4:** not started. Not ready until human adjudication is complete and the reviewed fixes are committed.

## Repository configuration (audited 2026-12-28)

* Remote `origin` = `https://github.com/ctnft/uvle.git`, branch `main`, created by the user for development
  tracking. Visibility **public** at the time of the audit (the user's temporary choice).
* One push (`d3c8441`, V0.3 code) was made at the user's explicit request. Pushes happen only on explicit user
  authorisation. The V0.3 live-acceptance changes are uncommitted, pending review.
* 106 tracked files. No workspace, subtitle, media, frame, database, `uvle.toml` or vendor code is tracked.
  `.gitignore` covers them.
* Test fixtures (updated):
  * A scan of tracked files against all transcript revisions found source-derived sentences in
    `tests/test_learning.py` and `tests/test_transcript_revisions.py`.
  * Both are now replaced locally with synthetic, domain-neutral fixtures, with the same coverage.
  * One generic phrase remains in the AI-4 synthetic episode (`src/uvle/ai/security_test.py`); changing it would
    invalidate the live AI-4 evidence.
  * **The earlier text remains in the already-published commit `d3c8441` and its history.** The working-tree change
    does not remove it. History rewriting or a visibility change needs explicit user authorisation.

---

## Deterministic phase (before the live run, kept for history)

## Summary

| Area | Result |
|---|---|
| V0.2 baseline | Committed locally as `7d4d477`. (No remote at that time; see Repository configuration above.) Workspaces, media, config and models are excluded. |
| `workspaces/AS` | Closed: user-confirmed and resolved. Not recreated. |
| Tests | 162 (the 129 from V0.2 unchanged, plus 33 new), OK on Python 3.11, 3.12 and 3.13 with `-W error::ResourceWarning`, 1 skipped (the opt-in live Claude check; it passes when run with `UVLE_LIVE_CLAUDE=1`). |
| Live checks | No-model live check OK. Doctor: 17 ok. |
| AI calls in V0.3 | **0** |
| New dependencies | None |

## Criteria

| ID | Status | Evidence |
|---|---|---|
| T-1 never edit the transcript | Pass | Hashes checked in tests; no write path exists in code. |
| T-2 revisions and snapshots | Pass | Episode 91: rev 1 REVISED, rev 2 registered with 46 cues. |
| T-3 HUMAN_VERIFIED only from the user | Pass | Rev 2 is RAW and waits for your `transcript verify`. |
| T-4 selective invalidation | Pass (deterministic) | Tests. On Episode 91 there was no prior learning to invalidate. |
| T-5 visual reuse | Pass | Episode 91: 0 extracted, 93 reused, 0 removed; 25 reinspection frames kept. |
| L-1 checkpoints / resume | Pass (fake Claude) | test_learning |
| L-2 verification gate | Pass | Synthesis and comprehension are blocked on RAW. |
| L-3 record schema | Pass | records.py, validate.py |
| L-4 validation rejects fabrication | Pass on the seeded set | test_learning. A seeded set is not a real-world rate. |
| C-1 coverage classes and gaps | Pass (deterministic) | Episode 91 plan: CRITICAL 68, SUPPORTING 30, CONTEXTUAL 6, REDUNDANT 14. |
| C-2 access verified from tool logs | **Pending live** | Parsing is tested with a fake stream; the real stream-json format still needs confirming. |
| Q-1 comprehension grading | Pass (deterministic) | test_learning. No real comprehension result yet. |
| S-1 security | Deterministic pass; **live pending** | SECURITY_TEST_REPORT.md V0.3 section |
| E-91 Episode 91 | **Partial** | Revision compared. 19 items re-checked (see below). Learning run pending. |

## Episode 91, the 19 V0.2 contradiction items (summary; details in the private workspace report)

| Outcome | Count |
|---|---|
| Resolved by human revision | 10 |
| Partially resolved | 1 |
| Still present as a suspected transcript issue | 4 |
| Visual-narration discrepancy, unresolved (target order; next-episode card; minor pill wording) | 3 |
| Unresolved ambiguity | 1 |
| Partly unsupported V0.2 claim | 1 (part of one item) |

None is shown to be an internal instructional contradiction. The target-order and next-episode-card discrepancies
are not resolved; they need the V0.3 visual pass and remain open if the evidence cannot decide them.

## Known limits and uncertainties

* Whether Claude Code 2.1.327's stream-json result includes `structured_output` is unverified. The engine refuses to
  accept a stream without it and does not retry, so the first live call will show it.
* Frame importance comes from deterministic heuristics (grid change, dedup, triggers), not from understanding.
* OCR is still not installed. docs/OCR_EVALUATION.md recommends none yet.
* Comprehension cases are synthetic and generated from the knowledge base itself. They test consistency with the
  source, not practical skill, and certainly not trading performance.
