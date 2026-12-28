# V0.3 Acceptance Report

Status as of 2026-12-28. The deterministic implementation is complete. **The live learning run has not happened
yet:** it needs a human-verified transcript and approval of a call budget. Test passes show that the mechanics work,
not that UVLE has comprehended anything.

## Summary

| Area | Result |
|---|---|
| V0.2 baseline | Committed locally as `7d4d477`. No remote. Workspaces, media, config and models are excluded. |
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
