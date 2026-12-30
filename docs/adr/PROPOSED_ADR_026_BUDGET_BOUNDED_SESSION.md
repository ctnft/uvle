# Proposed ADR-026: Budget-Bounded Supervised Learning Session

**Status: APPROVED FOR V0.3.2 IMPLEMENTATION, with the amendments in §8 (owner decision, V0.3.1 acceptance
directive §1.5 and §8). Implemented in V0.3.2; V0.3.2 itself is NOT yet accepted, committed or pushed.**

History: the user approved the direction on 2026-12-29 (V0.3.1 directive §12) and asked for the design to be
finalized only (§3.5–§3.7). The V0.3.1 acceptance directive then approved it for V0.3.2 implementation subject to
the safeguards recorded in §8. §2 describes the model that applied before V0.3.2 and still applies to every
single-episode command (`learn run|resume`, `pilot`, `comprehension test`, selftests): one episode per supervised run,
`ai.unattended_batch = false`.

## 1. Context

**Goal (user, 2026-12-29).** Process collections of more than 100 episodes without a manual approval for every
routine task, while keeping supervision meaningful.

**Measured basis (BASELINE, docs/V0_3_1_PROPOSAL.md §1).**
- Episode 91 (2.6 min) needed 14 learning calls in one supervised run.
- At the measured density of about 5.4 calls per source minute, a collection of 100 such episodes extrapolates to
  roughly 1,400 calls. This is an extrapolation, not a measurement. V0.3.1 efficiency work is expected to change it.
- Under the current model, every run needs a separate `--yes` approval, and every episode needs its own run.
- V0.3.1 measurement correction. The CLI's `num_turns` is not a count of model round trips. One visual call reported
  15 turns although all 13 of its Reads were requested in a single assistant message. Budgets in this ADR are
  therefore expressed in calls and per-category tokens, never in turns.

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

Resuming after a pause needs a user command (`uvle session resume <id> --yes`). Conditions 5, 8, 9 and 10 cannot
be resumed and need a new session. Condition 1 needs an extension, which is a new approval. The full table is in
§3.6. An interruption of the process is an additional pause reason (§3.5).

### 3.4 Prohibitions (unchanged and restated)

- Provider usage-limit failures are never retried in a loop. The session pauses; there is no automatic re-check
  schedule.
- No credential or account rotation, and no change of login. Preflight still requires the `claude.ai` subscription
  login, with no API key (ADR-003, ADR-013).
- No attempt to bypass Claude Code subscription limits. No `--bare`, no API, no browser automation.
- No change to the tools available to the model.

### 3.5 Persistence across interruptions

A session is durable state in the workspace database. It never lives in process memory alone.

| Record | Content | Mutability |
|---|---|---|
| `learning_sessions` | session id (SHA-256 of the canonical manifest JSON); the manifest itself; approval time; expiry; current state (`approved`, `running`, `paused`, `completed`, `cancelled`, `expired`, `void`) with the pause reason | state column only; the manifest is never edited |
| `session_events` | approval, start, task start and end, pause with reason, resume, extension, cancel, expiry, void | append-only |
| `session_budget` | one row per task: projected and actual cost in every declared dimension (calls, each token category separately, wall time, disk bytes, retries, reinspection) | append-only; remaining budget is always recomputed from it |
| `ai_calls.session_id` | links every call to its session (a migration, never an edit of an applied one) | set on insert |

- The approved manifest is stored in the database at approval. Editing or deleting the manifest file afterwards
  changes nothing: the stored copy and its hash govern.
- **Interruption** covers a process crash, a killed terminal, Ctrl-C, sleep or a reboot. The existing crash
  recovery marks the in-flight task and call as interrupted. A call that was started counts against the budget,
  whatever its outcome. The session moves to `paused` with reason `interrupted`.
- **Nothing resumes by itself.** UVLE has no scheduler and no automatic re-check, and no wake-up timer is set after a
  usage limit.
- Each task stays checkpointed through the existing stage machinery (fingerprints, ADR-024 plan membership,
  validation and coverage). A resumed session starts at the next incomplete task and never repeats a completed
  one.
- `uvle session status <id>` is a read-only view (ADR-025): state, events, budget used and remaining per dimension,
  and open review items.

### 3.6 Resume approval

Every resume is a new, explicit user action: `uvle session resume <id> --yes`, run by the user. It is recorded as
an event. Claude Code never resumes, extends or re-approves a session on the user's behalf. A resume reconfirms the
existing manifest; it never widens it. Before the first task after a resume, UVLE re-checks all of the following
and refuses on any mismatch:
- the stored manifest hash;
- expiry;
- each listed episode's source SHA-256 and current transcript revision;
- prompt and schema versions;
- locked configuration fields;
- the subscription login (preflight).

| Pause reason | Resumable with `session resume --yes` | What must happen first |
|---|---|---|
| interrupted | yes | nothing; the interrupted call already counts |
| usage limit | yes | the user decides that the provider limit has reset; there is no automatic retry |
| budget exhausted (any dimension) | no | an **extension**: a new approval event with its own manifest hash and new limits |
| transcript verification missing | yes | the user verifies the revision (`uvle transcript verify … --yes`) |
| CRITICAL coverage insufficient | yes | the shortfall is resolved (reinspection within the allowance, or an extension) |
| blocking human decision | yes | the decision is recorded (`uvle adjudicate record … --yes`) |
| non-recoverable validation failure | yes, with that task skipped and recorded | the user acknowledges the failure; the task stays failed |
| open non-blocking items above the cap (§3.7) | yes | the user reviews items until the count is under the cap |
| security violation | no (session becomes `void`) | investigation; a new session |
| scope changed | no (`void`) | a new session over the new scope |
| expired | no | a new session |
| cancelled | no | a new session |

### 3.7 Queue of non-blocking findings

Findings that need a human but should not stop independent work go to a `review_items` queue (append-only status
history; per-episode and per-session views). Each item records:
- its class;
- the episode and the task that raised it;
- its evidence ids;
- whether it blocks;
- status: `open`, `decided` or `deferred_by_user`.

Whether an item blocks is decided by a **fixed class policy** in code. A manifest cannot relax it.

| Class | Blocking | What it blocks |
|---|---|---|
| security violation, unexpected tool, read outside the task directory | yes | the whole session (void) |
| transcript not HUMAN_VERIFIED | yes | that episode's transcript-dependent tasks |
| CRITICAL frame uninspected after the reinspection allowance | yes | that episode's synthesis, comprehension and learned status |
| contradiction between evidence affecting a record cited by a pending task | yes | the dependent tasks of that episode |
| `suspected_transcript_issue` | no | nothing; queued for the user (never corrected; rule 17) |
| flagged knowledge record (including an ambiguous numeric anchor) | no | nothing in V0.3; excluded from executable parameters and Skills until decided |
| citation or verdict-classification deficiency in comprehension | no | nothing; reported separately (ADR-027) |
| non-CRITICAL coverage gap, reinspection request beyond the allowance | no | nothing; queued |

- Independent tasks continue while non-blocking items are open. Tasks that depend on a blocking item wait. The
  rest of the session continues where the class policy allows (for example, other episodes).
- Items are never resolved automatically and never decided by Claude Code. Decisions use the existing human paths:
  `uvle adjudicate record --yes` and `uvle transcript verify --yes`.
- To prevent silent accumulation, the manifest declares `max_open_review_items`, with a per-episode and a session
  cap. Exceeding it pauses the session (§3.6).
- At every pause and at completion, `session status` lists the open items, oldest first, by class.
- An episode is never reported as learned while a blocking item for it is open. Open non-blocking items appear in
  its report.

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

## 7. Decisions requested from the user (before any V0.3.2 implementation)

1. Approve this final design for implementation, amend it, or reject it.
2. If approved, the exact replacement wording for CLAUDE.md rule 12 and the Commands section (§6 proposes text).
3. Ceiling values. Proposed starting points: at most 10 episodes, 150 calls and 24 h per session. V0.3.1 did not
   change the call count per episode (14 for Episode 91), so these stay placeholders.
4. Confirm the resume table (§3.6), in particular that a budget exhaustion always needs an extension rather than
   a plain resume.
5. Confirm the class policy (§3.7) and a default for `max_open_review_items`. Proposed: 20 per episode, 100 per
   session.

## 8. Amendments adopted for implementation (V0.3.2)

The owner's approval came with these safeguards. Each one is implemented as stated; where the design above differs,
this section wins.

1. **A session is not unattended execution.** `ai.unattended_batch` stays `false` and is not read by the session
   path. `require_supervision` is unchanged for single-episode commands. A session runs only while the user's own
   `uvle session run|resume <id> --yes` process runs; live AI stays sequential (one episode, one invocation at a
   time, `batch.sequential` locked).
2. **Configuration is never authorisation.** `session create` only drafts a manifest (state PLANNED). Authorisation
   is the user's `session approve <id> --yes`, recorded in `session_approvals` with the manifest revision and its
   SHA-256. The configured `session.*_ceiling` values only bound what a manifest may ask for.
3. **Binding.** The manifest (canonical JSON, SHA-256, revisioned in `session_manifests`) binds: workspace,
   collection id, entry ids and positions, episode ids, source SHA-256 and source revision, transcript revision and
   its SHA-256, the active learning plan id where one exists (ADR-024), the learning fingerprint and its per-scope
   fingerprints, every locked configuration value, prompt and policy versions (session, review, depth, scopes,
   visual, synthesis, answers), approved operation types (`visual`, `synthesis`, `comprehension`, `followup`),
   budgets (calls, retries, reinspection calls, AI wall time, disk growth, token policy `report_only` or
   `estimated_limit` with per-category limits), review caps, expiry and a nonce.
4. **`--yes` bypasses nothing.** Every run and every resume needs a renewed `--yes`, recorded as
   `execution_confirmation` or `resume_confirmation`. Before any process starts, the scheduler refuses: a state
   other than APPROVED (run) or a resumable state (resume); expiry (→ EXPIRED); any scope difference (→ VOID:
   changed source, transcript revision, plan, learning configuration, locked field or policy version); an unresolved
   invocation with unknown outcome; an exhausted call budget. Per episode it further refuses work that review items
   block (below). An unverified transcript restricts that episode to visual work; sessions never verify transcripts
   and never record adjudications or review decisions.
5. **Budgets are persistent and never reset.** Every invocation is reserved atomically (`BEGIN IMMEDIATE`) in
   `session_invocations` before the CLI starts, then marked attempted (own committed transaction), then completed or
   failed. Counts are always derived from that table: approved, reserved, attempted, completed, failed, unknown and
   released invocations; retries and reinspection calls; AI wall time; disk bytes of task packages; reported tokens
   per category. A resume continues from the stored numbers. More budget requires `session extend --yes`, which adds
   a new manifest revision; BUDGET_EXHAUSTED → APPROVED only through it.
6. **Ambiguous interruptions are never repeated automatically.** A crash, kill or Ctrl+C during a call leaves the
   invocation `unknown` (counted as consumed). The session cannot run again until the user decides it with
   `session recover <id> <seq> --decision retry_task|skip_task --yes`; re-running is then a retry and needs retry
   budget. A RUNNING session found on open is recovered only if its OS lock (`locks/<id>.lock`, released by the OS
   when the process ends) is free, so a second command never marks a live session interrupted.
7. **Limits UVLE cannot see are not claimed.** The remaining subscription quota is not visible; `session status`
   says so. Token limits are estimates (largest recorded usage of the same call kind × `session.token_estimate_margin`)
   checked before the call; wall time and disk are known after a call, so one call can overrun them by at most one
   call's worth. A provider usage limit stops the session (USAGE_LIMIT); resuming after the reset is a new `--yes`.
8. **Review policy is fixed, not negotiable per session.** Blocking classes are never downgraded automatically;
   a `session`-scope blocking item (security violation, unknown invocation outcome) stops the session; any other
   blocking item skips that episode and the session continues with independent episodes, which never consume the
   blocked episode's knowledge. Open-item caps per episode and per session stop the session for review.
9. **Security stops.** A permission denial or a Read outside the task directory in a session call raises a
   blocking `security_violation` item derived from the stored call record; the session stops before its next call.
10. **States.** DRAFT, PLANNED, APPROVED, RUNNING, PAUSED, REVIEW_REQUIRED, BUDGET_EXHAUSTED, USAGE_LIMIT, INTERRUPTED,
    COMPLETED, CANCELLED, FAILED, plus EXPIRED and VOID (authorisation no longer valid). Every transition is atomic
    with an event in `session_events`.

**Rule amendments made:** CLAUDE.md rule 12 and the Commands section (see CLAUDE.md); ACCEPTANCE_CRITERIA AI-4
clarified (sessions are not unattended mode and do not set `ai.unattended_batch`).
