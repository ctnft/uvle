# Proposed ADR-026: Budget-Bounded Supervised Learning Session

**Status: PROPOSED.** Not accepted, not implemented, not active. No invariant, configuration field, CLAUDE.md rule or
code path has been changed for this proposal. Adopting it requires the user's explicit approval of this ADR,
including the rule amendments in §6. Until then the current model (§2) applies in full: one episode per supervised
run, `ai.unattended_batch = false`.

## 1. Context

**Goal (user, 2026-12-29).** Process collections of more than 100 episodes without a manual approval for every
routine task, while keeping supervision meaningful.

**Measured basis (BASELINE, docs/V0_3_1_PROPOSAL.md §1).**
- Episode 91 (2.6 min) needed 14 learning calls in one supervised run.
- At the measured density of about 5.4 calls per source minute, a collection of 100 such episodes extrapolates to
  roughly 1,400 calls. This is an extrapolation, not a measurement. V0.3.1 efficiency work is expected to change it.
- Under the current model, every run needs a separate `--yes` approval, and every episode needs its own run.

## 2. Current supervision model

| Element | Current rule | Where |
|---|---|---|
| Who starts AI work | The user, per run, with `--yes` (interactive confirmation otherwise) | `require_supervision` (`ai/pilot.py`), CLI |
| Scope of one approval | One episode; more than one episode is refused unless `ai.unattended_batch = true` | `require_supervision`; CLAUDE.md rule 12 |
| Unattended mode | `ai.unattended_batch = false`; AI-4 passing does not enable it | config, ACCEPTANCE_CRITERIA AI-4, rule 12 |
| Call budget | `--max-calls` (default 12), capped by `ai.max_calls_per_run` (25); follow-ups capped by `learning.max_followup_calls` (3) | config, `learn run` |
| Retries | `ai.max_attempts_per_task` (2), for invalid output only | config |
| Usage limit | checkpoint and pause (`ai.on_usage_limit`); `learn resume` continues | ADR-003, ADR-018 |
| Execution | sequential (`batch.sequential`, locked) | ADR-008 |
| Transcript gate | HUMAN_VERIFIED revision required; only the user verifies | ADR-015, rule 17, `require_human_verified_transcript` (locked) |
| Coverage gate | never "learned" with CRITICAL uninspected | ADR-019, rule 18, `require_critical_coverage` (locked) |
| Tool restriction | `Read` plus the CLI `StructuredOutput` channel; restricted, safe mode | ADR-013, ADR-022 |

## 3. Proposed decision

### 3.1 The session manifest

A user may approve one **session**: a bounded, declared batch plan covering several episodes. Before approval,
`uvle session plan` (no AI) produces a manifest. The user approves it with `uvle session approve <manifest> --yes`.
Claude Code never approves, extends or resumes a session on the user's behalf.

The manifest must declare every field below. A missing field means the manifest cannot be approved.

| Field | Content |
|---|---|
| Collection identity | workspace name plus a collection id; the manifest SHA-256 becomes the session id |
| Eligible episodes | explicit list of episode ids **and source SHA-256s**; nothing outside the list is eligible |
| Approved task types | subset of `visual`, `synthesis`, `comprehension`, `followup`; anything else needs its own approval |
| Maximum AI calls | integer for the whole session (also per episode); below a configured ceiling |
| Maximum estimated token workload | per CLI-reported category (cache creation, cache read, output), each declared and tracked **separately**; an estimate from plan projections, not a quota measure |
| Maximum elapsed time | wall-clock limit from the first call |
| Maximum disk growth | bytes added under the workspace |
| Maximum retries | across the session (invalid-output retries); usage-limit events are never retried |
| Maximum reinspection allowance | follow-up calls and frames, session-wide and per episode |
| Required transcript state | HUMAN_VERIFIED for transcript-dependent tasks (locked; cannot be lowered) |
| Review requirements | which review-item classes block which downstream work (docs/SCALABLE_LEARNING_ARCHITECTURE.md §3); blocking classes are fixed and cannot be relaxed by the manifest |
| Session expiration | absolute timestamp; after it, nothing starts |
| Cancellation mechanism | `uvle session cancel <id>` (recorded); checked before every task; an in-flight call is not interrupted mid-output and ends within `ai.call_timeout_seconds` |

### 3.2 Execution

- **Sequential.** One task at a time, one episode at a time, as today. Parallel execution would need a separate
  approval.
- **Checkpointed and auditable per task.** Each task runs through the existing stage machinery: fingerprints, plan
  membership (ADR-024), validation, coverage, and the `ai_calls` ledger. Every call is linked to the session id.
  `session_events` (append-only) records approval, start, each task, every pause and its reason, resume, cancel and
  expiry.
- **Budget accounting before each task.** A task starts only if its projected cost fits the remaining budget in
  every declared dimension. Otherwise the session pauses with `budget_exhausted`, and the task is not started.
- **Approval is not open-ended.** Approving a collection does not cover future episodes. An episode added later
  needs a new session, or an explicit extension. An extension is a new approval event with its own manifest hash.

### 3.3 Automatic pause conditions

The session pauses, records the reason, and starts nothing further when any of these occurs:

1. The approved budget is exhausted, in any dimension.
2. A provider usage limit is detected.
3. A required transcript verification is missing.
4. CRITICAL evidence coverage is insufficient for a task's prerequisites.
5. A security violation is detected (permission denial, unexpected tool, read outside the task directory, an
   injection test failure).
6. A non-recoverable validation failure occurs.
7. A required human decision is encountered: a blocking review item in scope.
8. The approved scope changes: an episode's source hash, its transcript revision, a prompt or schema version, or a
   locked configuration field.
9. The session expires.
10. The user cancels the session.

Resuming after a pause needs a user command (`uvle session resume <id> --yes`). Conditions 5, 8 and 9 cannot be
resumed and need a new session.

### 3.4 Prohibitions (unchanged and restated)

- Provider usage-limit failures are never retried in a loop. The session pauses; there is no automatic re-check
  schedule.
- No credential or account rotation, and no change of login. Preflight still requires the `claude.ai` subscription
  login, with no API key (ADR-003, ADR-013).
- No attempt to bypass Claude Code subscription limits. No `--bare`, no API, no browser automation.
- No change to the tools available to the model.

## 4. Consequences

* **Positive.** One informed approval can cover a bounded, auditable batch. Pauses are explicit. Every task stays
  individually checkpointed and reviewable.
* **Negative or risky.** Supervision moves from "every run" to "every session". Errors inside a session are found at
  pause points or in review rather than immediately. This is mitigated by the pause conditions and per-episode caps,
  and by keeping blocking review items blocking.
* **Not changed.** Sequential execution, the transcript and coverage gates, tool restrictions, never inventing
  evidence, and knowledge never presented as validated (ADR-006, ADR-017).

## 5. Comparison

| Aspect | Current | Proposed |
|---|---|---|
| Approval unit | one run of one episode | one session manifest (listed episodes, task types, budgets, expiry) |
| Episodes per approval | 1 | the listed set; additions need a new or extended session |
| Budget dimensions | calls per run, follow-ups, retries | calls, per-category token estimates, time, disk, retries, reinspection, all declared |
| Stop behaviour | budget or usage limit stops or pauses the run | ten pause conditions, all recorded; three non-resumable |
| Resume | `learn resume` | `session resume --yes` by the user, only for resumable reasons |
| Execution | sequential | sequential (unchanged) |
| Audit | `ai_calls`, `runs`, stage records | the same, plus `learning_sessions`, `session_events`, session id on calls |

## 6. Affected rules and ADRs (amendments needed on approval)

**CLAUDE.md:**
- **Rule 12** (*`ai.unattended_batch` stays `false` … Never run AI over several episodes at once, and never weaken
  `require_supervision`*). Must be amended. The proposal keeps `unattended_batch = false` but allows several
  episodes under an approved, unexpired session. That is a change to `require_supervision` and needs explicit
  approval. Proposed wording: AI over several episodes only inside a user-approved, unexpired session whose manifest
  lists them; never unattended without such a session.
- **"Commands" section** (*Model calls happen only through … and only with the user's approval for that run and its
  call budget*). Amend to "for that run, or for an approved session and its budgets", and add the `session` commands.
- **Rule 3.** Unchanged and restated: subscription CLI only, no limit bypass.
- **Rule 10.** Unchanged: locked fields stay locked. `batch.sequential` stays `true`.
- **Rules 17 and 18.** Unchanged: a session can never verify a transcript or relax the gates; they become pause
  conditions.
- **Rule 11.** This ADR is recorded on acceptance.
- **Rule 15.** Session logs go through `redact`.

**ADRs:**
- **ADR-003.** Consequences extended: pause and resume at session level.
- **ADR-008.** The new session ceilings become configuration. `sequential` stays locked.
- **ADR-013 and ADR-022.** Unchanged tool restrictions; a violation pauses the session (non-resumable).
- **ADR-015.** Unchanged: HUMAN_VERIFIED by the user only.
- **ADR-018.** Pause and resume semantics extended from run to session.
- **ADR-019.** Coverage gate unchanged; a coverage shortfall pauses dependent tasks.
- **ADR-024.** Plans stay per episode and immutable; the session references the plan ids it approved.
- **ADR-025.** `session status` is a read-only view.

**Other:**
- **docs/ACCEPTANCE_CRITERIA.md, AI-4.** It is the gate for `unattended_batch = true`. Clarify that sessions are
  not unattended mode and do not set that flag.
- **Configuration.**
  - `ai.unattended_batch` keeps its default `false`.
  - New fields (proposed): `session.max_calls_ceiling`, `session.max_episodes_ceiling`,
    `session.max_duration_hours_ceiling`, `session.max_disk_growth_mb_ceiling`.
  - `ai.max_calls_per_run` keeps its meaning for single-episode runs.

## 7. Decisions requested from the user

1. Approve, amend or reject this ADR.
2. If approved: the exact replacement wording for CLAUDE.md rule 12 and the Commands section.
3. Ceiling values (proposed starting points: at most 10 episodes and at most 150 calls per session, expiry at most
   24 h). These are placeholders to be set after V0.3.1 measurements.
4. Whether non-blocking review items may stay pending while independent tasks proceed (§3.1 Review requirements).
