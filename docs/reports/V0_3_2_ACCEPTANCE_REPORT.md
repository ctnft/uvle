# V0.3.2 acceptance report: Scalable Learning Infrastructure

**Status (2026-12-30): DETERMINISTICALLY ACCEPTED BY THE OWNER. LIVE VALIDATION PENDING.**
- **Accepted:** the owner approved V0.3.2 as a deterministically tested scalable learning infrastructure milestone,
  subject to the final regression and integrity verification (§8, §9). The owner authorised the commit and a normal
  push on that basis.
- **Pending:** controlled live validation. No V0.3.2 live AI call has been made, so live behaviour is not
  established by this report. It is folded into a productive pilot of at most 16 calls, which needs an exact session
  manifest and the owner's explicit confirmation (§9.5).
- **Limitations acknowledged by the owner:**
  - real long-video learning quality is not validated;
  - the 1,000-episode benchmark is synthetic;
  - long-video chunks provide accounting and coverage checkpoints, not chunk-native learning execution;
  - token budgets are estimates;
  - one invocation can exceed the time and disk limits;
  - adaptive visual packaging is not production-ready;
  - depth levels 2 and 3 are not implemented.
- Every benchmark below is simulated.

## 1. Phases (directive §28, steps 8–22)

| Phase | Content | State |
|---|---|---|
| P0 | ADR-026 amendments finalized (`PROPOSED_ADR_026…` §8), ADR-030–032, CLAUDE.md rule 12, AI-4 | done |
| P1 | Sessions and authorisation: manifest, binding, state machine, approvals | done |
| P2 | Persistent budgets, invocation ledger, checkpoints, crash recovery with OS lock | done |
| P3 | Collections, dependency scopes, incremental planner, acceptance | done |
| P4 | Long-video chunk plans, bounded-memory chunk summaries | done (accounting layer; see §6) |
| P5 | Coverage ledger (technical vs semantic) | done |
| P6 | Depth levels 0–3 (2–3 unavailable) | done |
| P7 | Review queue, continuation policy, eligibility | done |
| P8 | CLI (`collection`, `session`, `review`) and progress reporting | done |
| P9 | Tests, migration tests, simulated benchmarks | done |
| P10 | This report and the live-validation proposal | done |
| — | Adaptive visual packaging | architecture only (§7) |

## 2. What was built

- **Schema 7** (`orchestration/store.py`). Forward-only and transactional per version. Before migrating an
  existing database it writes a consistent copy to `backups/pre-schema7-from<N>-<stamp>.sqlite3`. New tables:
  - collections: entries, source revisions, events, acceptances;
  - sessions: manifests, events, approvals, invocations;
  - review items and events;
  - media chunks, the coverage ledger, depth events;
  - two nullable link columns on `ai_calls`.
- **Sessions** (`session/`).
  - `model.py`: manifest building, ceilings, binding, state machine, approve, cancel, extend, scope check.
  - `budget.py`: atomic reservation and usage derivation.
  - `runner.py`: a session-aware proxy around the unchanged `ClaudeCodeRunner`.
  - `scheduler.py`: run, resume, dry run, recover.
  - `util/filelock.py`: the OS-held session lock.
- **Collections** (`collection/`).
  - `manifest.py`, `scopes.py`, `planner.py`, `acceptance.py`.
  - `chunks.py`, `ledger.py`, `depth.py`, `review.py`.
- **CLI** (`commands_v032.py`). Inspection commands open the workspace as a view. `--dry-run` never constructs a
  runner.
- **Isolation fix.** `uvle workspace clone` now reads the source database through a read-only SQLite connection.
  - Before this fix, cloning an accepted workspace with V0.3.2 code would have migrated the source to schema 7.
  - Test: `test_clone_does_not_migrate_or_touch_the_source`.

## 3. Safeguards (directive §8–§10, §16, §17)

Each safeguard below is enforced in code and covered by a test.

**Authorisation and scope**
- Configuration is not authorisation: a created session is PLANNED and cannot run.
- `approve` without `--yes` is refused. `run` and `resume` each need a renewed `--yes`, recorded as a separate
  approval.
- Expiry leads to EXPIRED. A changed transcript revision, learning configuration, plan, locked field or policy
  version leads to VOID. In both cases no call is made.

**Budgets**
- Calls, retries, reinspection, wall time, disk and estimated tokens are reserved atomically.
- Exhausting the budget leads to BUDGET_EXHAUSTED, and nothing replenishes it after a restart.
- `extend --yes` adds a manifest revision. Consumed counts are unchanged.

**Interruptions**
- Ctrl+C during a call leaves one `unknown` invocation, counted as consumed, and raises a blocking review item.
  Resume is refused until `recover --yes`, and re-running the task then counts as a retry.
- A killed process: on reopen, reserved invocations are released and attempted ones become unknown. A session
  whose lock is held by a live process is left RUNNING.
- A usage limit leads to USAGE_LIMIT.

**Review and security**
- A read outside the task directory raises a blocking `security_violation` item. The session stops before its
  next call, and a resume is refused until the user records a decision.
- An unverified transcript limits the episode to visual work. The transcript stays RAW, and no adjudication or
  decision is created automatically.
- Blocking items are never downgraded by a re-sync. They clear only when the real action happened.
- Review history is append-only.
- Live AI is sequential: one episode and one invocation at a time.

## 4. Verification

- Full suite: **314** tests on Python 3.11, 3.12 and 3.13, with `-W error::ResourceWarning`: all OK (1 skipped).
  - 55 new V0.3.2 tests in `tests/test_v032_*.py`.
  - The three pre-existing migration tests were updated to strip schema 7 when they rebuild an older schema.
- Doctor: 17 ok, 0 warnings, 0 failures. The committed config JSON Schema is current.
- The accepted source workspace `workspaces/lion-capital` was not opened by V0.3.2 code. It is still schema 6, with
  18 `ai_calls` and the database mtime from before V0.3.

## 5. Benchmarks (SIMULATED; `benchmarks/collection_scaling.py`)

These measure UVLE's deterministic work on synthetic clones of one synthetic lesson. They say nothing about model
behaviour or real media.

**Chunk summaries** (synthetic 16×9 analysis grid at 2 fps, 5-minute chunks, windows of up to 2,000 frames):

| Duration | Chunks | Summarise | Peak Python allocation | Grid size | Resume |
|---|---|---|---|---|---|
| 3 min | 1 | 0.02 s | 179 KB | 0.16 MB | 1 reused |
| 30 min | 6 | 0.10 s | 299 KB | 1.56 MB | 6 reused |
| 2 h | 24 | 0.42 s | 327 KB | 6.22 MB | 24 reused |
| 4 h | 48 | 0.84 s | 360 KB | 12.44 MB | 48 reused |

Memory stays nearly flat while the grid grows 78×. The synthetic cues fell between nominal boundaries, so every
boundary stayed nominal. The unit tests exercise the cue-gap and inside-cue cases.

**Collection planning:**

| Episodes | First plan | Cached re-plan | +1 episode: plan (recomputed) | Reopen + plan |
|---|---|---|---|---|
| 100 | 3.14 s | 0.045 s | 0.083 s (1) | 0.041 s |
| 500 | 14.2 s | 0.18 s | 0.19 s (1) | 0.17 s |
| 1,000 | 32.8 s | 0.31 s | 0.33 s (1) | 0.42 s |

**Sessions:** a session over 5 clones made 15 fake-learner calls. A second session over the same completed episodes
made **0** calls and ended COMPLETED.

## 6. Limits and open items

- **No live validation.** Real CLI behaviour under sessions (usage reporting, timing, usage limits) is unverified.
  See `docs/V0_3_2_LIVE_VALIDATION_PROPOSAL.md`.
- **Long video.** Chunks are an accounting and checkpoint layer for extraction coverage. The learning engine still
  packages visual groups per episode as in V0.3. Learning quality on real long videos is not measured and is not
  claimed. Reliability over 1,000 real episodes is not claimed either.
- **Estimated limits.** Wall time and disk are known only after a call, so a call can overrun them by one call's
  worth. Token limits are estimates. The subscription quota is not visible.
- **First plan of a large collection is O(n).** About 33 ms per episode for 1,000 episodes. Re-plans are
  incremental. `collection add` checks duplicate content with one aggregate query per added episode (1.5 s for
  1,000).
- **The 14 → 9–10 invocation target stays open.** V0.3.1 arm 3 was inconclusive, and V0.3.2 does not change
  packaging.

## 7. Adaptive packaging: architecture only (§18)

Nothing was implemented. Where a future packaging variant would plug in:
- It would become a new learning-plan revision (ADR-024 immutability is unchanged) under a new `GROUPING_VERSION`.
- That version is part of the `visual` dependency scope. Changing it changes the learning fingerprint, which
  voids any session approved under the old one. Completed stages of the old plan remain as history.
- A session's operation types and budgets need no change.
- Adoption requires a measured benefit that holds across repeated live runs (ADR-028).

## 8. Final deterministic verification (owner directive §3–§8, 2026-12-30)

### 8.1 Integrity audit: two defects found and fixed

1. **Concurrent model calls across processes.**
   - The session lock covered one session only. A second session, or a `learn run`, could call the model in the
     same workspace at the same time, and could run or interleave the same learning task.
   - **Fix:** a workspace-wide invocation lock (`<ws>/locks/ai-invocation.lock`; see ADR-026 integrity fix).
     - It is held per call by `ClaudeCodeRunner`; a busy lock raises `AIBusy` before anything is recorded or
       started.
     - It is held for the whole run by `session run|resume` and `learn run|resume`.
     - It is re-entrant in one process and released by the OS when the process ends.
2. **Stale review decisions reused for a changed subject.**
   - A decision recorded on one failed attempt (`acknowledge_failure`), or on one reduced analysis rate
     (`accept_reduced_resolution`), kept unblocking a later, different condition under the same item id.
   - A stale adjudication could still be linked as a decision.
   - **Fix:** decisions are bound to the subject's identity, and a changed subject reopens the item; the history
     is kept (ADR-032 integrity fix).

Regression tests are in `tests/test_v032_integrity.py` (17 tests). Each audited condition maps to a test:

| Condition | Result | Evidence |
|---|---|---|
| Two processes spend one reservation | impossible | reservation in `BEGIN IMMEDIATE`; unique `(session_id, seq)` |
| Two sessions duplicate an active task | prevented | workspace AI lock; a second session over completed work makes 0 calls |
| Recovery marks a live process interrupted | prevented | OS lock probe (existing test) |
| Stale lock blocks recovery | no | test with a leftover lock file |
| Crash between reservation and launch | distinguishable | `reserved` is released; `attempted` becomes `unknown` |
| Crash after launch | never duplicated automatically | resume refused until `session recover --yes` |
| Unknown outcome charged until resolved | yes, and still after | test |
| Usage limit causes a retry loop | no | 1 call, then USAGE_LIMIT; resume needs a new `--yes` |
| Clone migrates or writes the source | no | read-only URI; test; real run (§9.1) |
| Clone shares mutable files | no | `copytree`/`copy2`; `samefile` test |
| Tests reach the real `claude` | no | `tests/__init__.py` guard |
| Windows NUL redirection bypasses `--yes` | no | ADR-029 tests |

Token, wall-time and disk limits are **not** claimed to be enforceable before a call. Wall time and disk are known
afterwards, and tokens are estimates (`session/budget.py`).

### 8.2 ADR amendments applied

| ADR | Status | Amendment |
|---|---|---|
| ADR-026 | accepted | workspace AI lock |
| ADR-030 | accepted with amendments | model provenance: requested and reported per call, `unknown` when absent, mixed-model flag, no automatic equivalence |
| ADR-031 | accepted as coverage and checkpoint infrastructure | explicit list of what V0.3.2 does not establish |
| ADR-032 | accepted | decisions bound to subjects; eligibility independent of acceptance |

The 360 KB figure in §5 is the peak Python allocation (`tracemalloc`) of the synthetic chunk-summary operation only.
It is not process memory and not FFmpeg memory.

### 8.3 Verification

- Tests: see §9.4.
- Doctor: 17 ok, 0 warnings, 0 failures.
- Config JSON Schema: current.

## 9. Isolated validation workspace and zero-call reuse (Phase Zero)

### 9.1 Clone integrity

- The validation workspace was created with `uvle workspace clone lion-capital lion-capital-v032-val`.
- **Source before and after** (`lion-capital`):
  - schema 6 and 18 `ai_calls`;
  - database and WAL bytes unchanged; the WAL is empty;
  - all 629 files unchanged in content.
- The only metadata change is the mtime of `project.sqlite3-shm`, SQLite's WAL index, which any connection maps,
  including a read-only one. Its content hash is identical.
- **Clone:**
  - migrated to schema 7;
  - every historical table identical to the source (for `ai_calls`, ignoring the two new nullable link columns);
  - its pre-migration backup is schema 6, passes `integrity_check`, and is identical to the source.

### 9.2 Episode 91 reuse (validation clone, no AI)

- **Learning state.** All 14 planned stages complete, including two reinspection follow-ups. CRITICAL 68, with 0
  uninspected. Learning complete.
- **Collection.** `collection create/add/refresh/plan` on `COL-57f1453192b9` gives:
  - technically learned and transcript verified (revision 3, HUMAN_VERIFIED);
  - 0 remaining calls, depth 1.
- **Plan reuse.**
  - The second plan reused the summary (0 recomputed).
  - `plan --verify` gives the same learning fingerprint.
  - The active plan is unchanged: `PLN-d5c1f641a29e-r1`, revision 1, and no new revision was created.
- **Review queue.** 2 non-blocking `suspected_transcript_issue` items and 3 `flagged_knowledge` items.
  - The flagged items were decided by linking the owner's existing adjudication set `EP91-V03-final` (2 ×
    `keep_flagged`, 1 × `reject_operational`).
  - The provenance is that set; no new decision was made.
- **Eligibility.** 35 records eligible, 3 not (the flagged ones).
- **Model provenance.** All 18 historical calls report `claude-haiku-5-5 + claude-opus-5-5`. The requested model is
  `unknown`, because it was not recorded before this amendment.

### 9.3 Zero-call session

A session needs approval, and Claude Code never creates or approves a session on the owner's behalf (CLAUDE.md
rule 12). The executed zero-call session therefore ran in a **disposable copy**, `lion-capital-v032-p0`, deleted
afterwards, as a deterministic harness:
- The runner factory raised on any use.
- The session ended COMPLETED with EP91 marked `already_learned`.
- 0 reservations; `ai_calls` stayed at 18.
- The runner factory was never invoked.
- A re-plan gave the same fingerprint.

No session exists in `lion-capital-v032-val`.

### 9.4 Regression results

The full suite passes on Python 3.11, 3.12 and 3.13 with `-W error::ResourceWarning`: **331 tests**, 1 skipped.

### 9.5 Live validation: blocked on a missing input

Phases A–C need a **new** episode, not yet learned, whose transcript the owner has verified personally.
- The accepted workspace contains only episode 91, which is already learned.
- EP.87–EP.90 media exist locally but none has a verified transcript.
- **Prepared on 2026-12-30 (no AI):** EP.90 (`SRC-d6a2af74ff1f`) was imported and preprocessed into
  `lion-capital-v032-val` only. Its transcript revision 1 is RAW and awaits the owner's own review. The source
  workspace was unchanged afterwards (database and file contents identical; only the `-shm` mtime differs).

Per directive §7, the campaign stops here and requests that input. No episode was substituted, and no transcript was
verified. The exact manifest and procedure are in `docs/V0_3_2_LIVE_VALIDATION_PROPOSAL.md` §8–§9.

**Consequence.** Live validation is still pending. The owner's later directive accepts V0.3.2 deterministically and
replaces the separate validation campaign with a productive pilot (at most 16 calls, owner-confirmed session).
V0.3.3 as a separate milestone is superseded by that directive.

## 10. Decisions needed from the owner

1. Provide the live-validation input: choose a new episode (proposed: EP.90), let it be imported and preprocessed
   into `lion-capital-v032-val` (no AI), and verify its transcript personally (`uvle transcript verify --yes`).
2. Create, approve and run the validation session yourself, with the commands in the proposal §9. Claude Code does
   not create or approve sessions on your behalf (CLAUDE.md rule 12). Alternatively, explicitly authorise a different
   procedure.
3. Resolved by the owner's later directive: deterministic acceptance, commit and push authorised; the live pilot
   remains to be confirmed.
