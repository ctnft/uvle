# Scalable Learning Architecture (design only)

Status: **PROPOSED design. Not approved, not implemented.** Implementation of V0.3.2 or V0.4 must not begin from this
document. It answers the post-audit directive on these topics:
- adaptive learning depth (§1);
- long videos (§2);
- the collection-level review queue (§3).

It links back to the audit findings in docs/SCALABILITY_AUDIT.md (S4–S6, S8–S10). Measured figures come from
docs/V0_3_1_PROPOSAL.md §1 (BASELINE). Everything else is design or HYPOTHESIS.

## 1. Adaptive learning depth

The levels are **scheduling policies**. They decide how much AI effort a piece of evidence receives and when.
They never decide that evidence may be dropped: every retained item stays in the coverage ledger (§2.4), and a
CRITICAL item still has to be inspected before an episode counts as learned (rule 18).

| Level | Name | Work | Typical triggers |
|---|---|---|---|
| 0 | Deterministic processing | Metadata, hashing, parsing, indexing, deduplication, cache validation, change detection, heuristic importance. No AI | Always runs first |
| 1 | Standard learning | Visual groups and synthesis as in V0.3 | Ordinary instructional content with sufficient transcript and visual evidence |
| 2 | Deep learning | Smaller groups, original-resolution crops, per-step procedure extraction, explicit condition, exception and number tables, cross-concept links | Dense procedures, complex visual demonstrations, numerical relationships, chart interpretation, conditions and exceptions |
| 3 | Targeted reinspection | Narrow follow-up tasks on specific intervals or crops | Ambiguous evidence, unresolved contradictions, illegible details, missing prerequisites, validator failures |

**Escalation.** An item or segment is promoted, and never silently demoted, when deterministic signals show the
current depth is insufficient:
- `unclear` observations;
- `needs_reinspection`;
- validator flags;
- a contradiction finding;
- a missing prerequisite;
- a CRITICAL frame without a meaningful description.

Each escalation is a recorded event (reason, rule version, from, to) and consumes the session's reinspection
allowance (PROPOSED ADR-026). Level 3 is the existing reinspection mechanism, generalised.

**Selection without extra AI calls.** The initial level comes from deterministic signals:
- density of CRITICAL frames;
- on-screen text change rate;
- numerals and conditional words in the verified transcript;
- the user's tag.

No AI classification call is added unless a later experiment shows a net benefit, measured in calls and coverage.

**No domain shortcuts.** The levels and signals are domain-neutral. A domain may add signals; it may never lower the
universal requirements: verified transcript, CRITICAL coverage, grounding, and no invented evidence.

## 2. Long-video architecture (V0.3.2)

### 2.1 Units

| Unit | Defined by | Purpose |
|---|---|---|
| Decode chunk | fixed source-time span (e.g. 5 min) plus overlap | Bounded memory for decoding and grid analysis (removes S6) |
| Analysis window | sliding window inside and across decode chunks | Change detection with carried state |
| Evidence window | interval around a retained frame or a reinspection request | What a frame or crop represents; the coverage unit |
| Instructional segment | transcript structure (existing `segments`) | Synthesis unit |
| Chapter | group of segments (explicit chapters or topic shift) | Budget and review unit for long videos |
| Episode | one source video | Learning, acceptance and the human gate |
| Collection | ordered set of episodes | Cross-episode knowledge (V0.4) and the review queue |

**Boundary state.** The last analysis state of a decode chunk is carried into the next one: previous grid rows, the
running baseline, a pending scene candidate, and an open visual change. A change that spans a boundary is detected
once and owned by exactly one chunk. Chunk identity is (source SHA-256, start_ms, end_ms, chunking version).

### 2.2 Frame budgets

- **Analysis frame rate.** It stays as configured. It is never lowered uniformly because a video is long; this
  removes S4.
- **Hierarchy.** Budgets are allocated from collection to episode to chapter to segment to evidence window, in
  proportion to deterministic density (change events, text changes, transcript density). Each level has a floor, so
  a dense region cannot starve the others (S5).
- **Local escalation.** A segment whose density exceeds its share can borrow from its chapter's reserve, and records
  the borrowing.
- **Global safety cap.** It may remain. Reaching it produces explicit `budget_excluded` candidates and
  `unanalyzed_interval` entries in the ledger, and the episode cannot report complete CRITICAL coverage while such
  gaps intersect candidate CRITICAL intervals.
- **Importance is classified before the cap is applied**, so a capped candidate can still be a CRITICAL gap. In V0.3,
  importance is classified after selection (S5). Completeness is never claimed merely because discarded candidates
  were never registered.

### 2.3 Importance: heuristic versus verified

- **`heuristic_importance`** (level 0) is computed from visual change, text and transcript signals. It is a
  prediction.
- **`verified_importance`** is set only after an AI observation or a human confirms the content.
- Reports show both, and acceptance gates use the stricter of the two.
- Heuristic analysis cannot guarantee that every important visual event is detected. The ledger therefore records
  analysed and unanalysed intervals, so a reviewer can see where nothing was looked at.

### 2.4 Coverage ledger

This is an append-only event table, extending `evidence_coverage` and ADR-025 `coverage_resolutions`. The current
state is the latest event per subject.

| Subject / disposition | Meaning |
|---|---|
| `analyzed_interval` | source interval processed by change detection (chunk id, fps, analysis version) |
| `unanalyzed_interval` | interval not processed (decode error, cap, interruption), with reason |
| `retained_evidence` | frame or crop kept, with heuristic importance |
| `suppressed_candidate` | candidate dropped by a deterministic rule (duplicate, below threshold), with rule and nearest retained frame |
| `budget_excluded_candidate` | candidate dropped only because of a budget or cap, with importance before the cap |
| `inspected` / `not_inspected` | AI observation state per retained item, with stage and task |
| `required_reinspection` | open reinspection need (from an observation, a validator or escalation) |
| `resolved_by_reinspection` | resolution under `reinspection-link-v1` or a successor rule |
| `unresolved_gap` | a CRITICAL or SUPPORTING item that is not inspected, is budget-excluded, or lies in an unanalysed interval |

Common fields: episode, chunk, subject id, interval, importance (heuristic and verified), disposition, reason,
rule version, stage key, task id, recorded at.

Release gate: an episode is "learned" only if no `unresolved_gap` with CRITICAL importance (heuristic or verified)
remains.

## 3. Collection-level review queue

**Problem (BASELINE).** One 2.6-minute episode produced 13 open review items. Over a collection, the items must not
be scattered across per-episode files.

### 3.1 Item classes

| Class | Examples | Blocking? |
|---|---|---|
| Blocking finding | CRITICAL coverage gap; non-recoverable validation failure; security violation; fabricated reference | Always. Stops affected downstream work |
| Non-blocking review finding | comprehension open answers; label mismatches with consistent content; flagged records that no Skill uses | No. Independent eligible tasks may continue, only if the approved supervision policy permits it |
| Source ambiguity | unstated measurement anchor; a drawing inconsistent with the narration | Non-blocking for learning; blocking for a Skill that would depend on it |
| Knowledge conflict | contradicting numbers or rules within or across episodes | Blocking for the affected records and their downstream synthesis and Skills |
| Transcript verification requirement | revision not HUMAN_VERIFIED; suspected transcript issue | Blocking for transcript-dependent stages (rule 18) |
| Skill release blocker | any unresolved blocking item referenced by a Skill draft | Blocks that Skill's release |

### 3.2 Behaviour

- **Storage.** A table `review_items` holds the current state, and `review_events` is append-only. Each item has:
  - its class, blocking flag and scope (affected records, stages, Skills);
  - `deterministic_status` (e.g. the `grade-v2` outcome and candidate) and the rule that created it;
  - evidence references, priority and state (`open`, `decided`, `superseded`).
- **Priority (deterministic):**
  1. blocking items, by scope size;
  2. Skill release blockers;
  3. knowledge conflicts;
  4. flagged numerical claims;
  5. label mismatches;
  6. open answers.
  Within a level, the oldest first.
- **Downstream control.** Before running, a stage checks for open blocking items in its scope and stops if any
  exist. Non-blocking items never stop work by themselves.
- **No automatic acceptance.** A pending item is never marked accepted by time, by count or by Claude Code. Decisions
  come only from `uvle review decide <item> --decision D [--note T] --yes`, run by the user. This mirrors
  `transcript verify` (ADR-015).
- **Decisions never edit originals.** A decision is a new disposition or score set linked by item id. The original
  output, score and record are unchanged.
- **Skills.** The compiler refuses any record or rule linked to an open blocking item (V0.4.1).
- **Batching.** The user can review by class across episodes (e.g. every "label mismatch, content consistent"
  case). Each decision is still recorded per item.
- **Staleness.** A new transcript revision or a re-run supersedes the affected open items and records the reason.
  Decided items are kept for history.
- **Commands.** `uvle review queue` and `uvle review show` are read-only views (ADR-025). Per-episode packets, like
  the private EP91 adjudication file, are generated from the queue.

## 4. Open questions for the user

1. Decode chunk length and overlap (proposed: 5 min with 5 s overlap).
2. Are chapters taken from explicit markers only, or also from detected topic shifts?
3. Is the review queue per workspace (proposed) or across workspaces?
