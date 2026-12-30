# V0.3.2 controlled live-validation proposal

**Status: PROPOSAL. Approved in principle (16 calls); not executed.** No V0.3.2 live AI call has been made. None may
be made until the owner approves the exact session manifest and confirms the session themselves. The owner's later
directive folds this campaign into a productive pilot over previously unlearned local episodes. Unused V0.3.1 experiment calls do not carry over (V0.3.1
acceptance directive §1.7).

## 1. Purpose

V0.3.2 was verified only deterministically, using synthetic media and a fake learner. A live validation would show
whether the session layer behaves the same with the real Claude Code CLI under the subscription login. It covers
reservation, linking, usage reporting, pause and resume, and the security stop. It also shows whether episodes
learned in a session meet the same quality bar as supervised single-episode runs.

It does **not** measure:
- long-video learning quality;
- reliability over hundreds of real episodes;
- practical validity of any knowledge.

## 2. Isolation

- **Workspace copy.** Work in a fresh isolated copy, `uvle workspace clone lion-capital lion-capital-v032-val`.
  - Since V0.3.2 the clone reads the source through a read-only SQLite connection. The accepted source is not
    migrated, recovered or written, and only the copy is migrated to schema 7.
  - Before and after the validation, verify the source database SHA-256 and its schema version (6).
- **No AI on the source.** No AI runs against `lion-capital`, and no V0.3.2 command opens it.
- **Private material stays local.** Reports go to `workspaces/lion-capital-v032-val/reports/`, which is
  gitignored. Nothing private is committed.

## 3. Proposed sources and scope

| Item | Proposal |
|---|---|
| Source videos | Only episodes already in the accepted workspace with a HUMAN_VERIFIED transcript (currently episode 91, 2.6 min). If the owner adds a second short episode and verifies its transcript, a two-episode session can also be tested. The owner chooses; Claude Code never verifies. |
| Duration | Short episodes (< 5 min each). No long video: long-video learning quality is out of scope. |
| Depth | 1 (technical learning). Levels 2 and 3 are unavailable. |
| Tasks | A session over the clone. Episode 91 is already learned in the clone, so the session must make **0 calls** for it (the incremental check). To exercise real calls, a second, unlearned verified episode is needed. Alternatively, re-run one visual group under a new plan in a further copy, which needs an owner decision because it invalidates that copy's results. |
| Max calls | **Proposed ceiling: 16 calls total.** About 14 for one new short episode at the measured V0.3 density, plus 2 spare. Retries 1, reinspection 3, wall time 60 min, disk 512 MB, token policy `report_only`. |
| Operations | visual, synthesis, comprehension, followup |
| Expiry | 4 h from approval |

## 4. Recovery tests (live, inside the same budget)

1. **Usage limit.** Observed only if it happens naturally; never provoked, never bypassed.
2. **Pause at a completed-task boundary.** Press Ctrl+C only after a call has completed and its result is recorded.
   - Expected: INTERRUPTED, with no unknown invocation.
   - Then reopen the workspace (`session status`), and resume with a renewed `--yes`. The completed call is not
     repeated.
3. **In-flight interruption: not live.** Per owner directive §9, an active invocation is never interrupted
   deliberately. Ambiguous in-flight recovery is covered by deterministic fault injection (`tests/test_v032_session.py`,
   `tests/test_v032_integrity.py`).
4. **Reopen during a run.** Run `session status` from a second terminal while the session runs.
   - Expected: the view shows RUNNING, recovery does not interrupt it (the lock is held), and a second
     `session run`/`learn run` is refused (workspace AI lock).

## 5. Quality criteria (against the V0.3 acceptance baseline)

- Every new episode reaches `learning_complete` with 0 CRITICAL gaps, and file access is verified for every visual
  call.
- Every call is linked to the session (`ai_calls.learning_session_id`).
- Invocation counts satisfy completed + failed + unknown = consumed, and these match `ai_calls`.
- Reported tokens are recorded per category, and nothing is claimed about the remaining quota.
- No permission denial and no read outside the task directory. Any occurrence stops the session.
- Knowledge records are validated deterministically, and flagged records are listed as review items.
- The transcript state is unchanged, and no review decision or adjudication was created automatically.

## 6. Stop conditions

Stop immediately, and report, on any of these:
- the provider reports a usage limit;
- a security signal;
- an unknown invocation;
- any scope change;
- the call ceiling is reached;
- an unexpected exception;
- any sign that the source workspace changed.

Do not spend remaining calls to "finish" a criterion, and do not retry beyond the approved retry budget.

## 7. Owner decisions (2026-12-30)

- **Approved:** at most **16** invocations for this campaign. This is a maximum, not a target.
- **Phase allocation:**
  - Phase A: smoke test, ≤ 2.
  - Phase B: continuation of the same episode, ≤ 12.
  - Phase C: contingency (reinspection or recovery) only, ≤ 2.
- No carry-over, and no automatic retries.
- Every attempted invocation counts conservatively: failed, aborted, timed out or unknown.

## 8. Validation manifest (prepared 2026-12-30; incomplete until the owner supplies the episode)

| Field | Value |
|---|---|
| Workspace | `lion-capital-v032-val` (isolated copy; schema 7; source `lion-capital` stays schema 6, 18 calls) |
| Collection | `COL-57f1453192b9` (`lion-capital-val`) |
| Reuse check (Phase Zero) | `CEP-c7068a880aaa` = SRC-d5c1f641a29e (EP.91), source SHA-256 `d5c1f641…f3331`, transcript r3 HUMAN_VERIFIED, plan `PLN-d5c1f641a29e-r1`: learned, **0 calls** |
| **Validation episode** | **Prepared, transcript NOT verified.** EP.90 = `SRC-d6a2af74ff1f`, source SHA-256 `d6a2af74ff1f0ebb…761f6ff416`, 160.7 s, 720×1280. Imported and preprocessed (no AI) on 2026-12-30. Transcript revision 1 (`d01e42`, 41 cues) is **RAW**: only the owner can verify it. Planned (view): `PLN-d6a2af74ff1f-r1`, 6 visual groups, 3 synthesis segments, comprehension; 69 CRITICAL frames. The plan and verified revision are fixed when the session is created. |
| Config fingerprints | learning `1fb70fdb879a4085…`, full `61a80d58f7c5dee2…` (as of 2026-12-30; the session binds the current values) |
| Model | `ai.model` = "" (CLI default; recorded as `cli_default`, with the reported models per call) |
| Operations | visual, synthesis, comprehension, followup |
| Call budget | 16 (`--calls 16`) |
| Retry policy | `--retries 0`: no automatic retries (directive §7). A validator retry of the same task would stop the session instead; any re-run needs a new owner decision. |
| Reinspection policy | `--reinspection-calls 2` (Phase C contingency) |
| Token policy | `report_only` (tokens are reported per category after each call; not enforceable beforehand) |
| Time budget | `--wall-minutes 60` (known after each call; one call can overrun by up to `ai.call_timeout_seconds` = 900 s) |
| Disk budget | `--disk-mb 512` (measured after each call) |
| Expiry | `--expires-hours 4` |
| Review policy | `review-policy-v1`: fixed blocking classes; session caps from `session.*` config |
| Task-frame policy | `copy` (hardlinks not used) |
| Expected task sequence | `visual:g01`…`g06`, then any reinspection follow-ups, then `synthesis:s01`…`s03`, then `comprehension`. `learn plan` estimate: 10 calls, up to 13 with follow-ups. The worst case with retries (23) is excluded by `--retries 0`. |
| Stop conditions | §6, plus: a material authorisation, integrity, accounting or persistence defect in Phase A |

## 9. Procedure (each step needing approval is run by the owner)

```
# 1. Owner chooses the episode; preprocessing has no AI (it can be run by Claude Code on request)
uvle import  -w lion-capital-v032-val "<EP.90 video>"      # the sidecar .srt with the same name is picked up
uvle preprocess -w lion-capital-v032-val --episode <SRC-id>
# 2. Owner reviews and verifies the transcript personally (never done by Claude Code)
uvle transcript verify -w lion-capital-v032-val --episode <SRC-id> --note "<your note>" --yes
# 3. Collection and estimate (no AI)
uvle collection add  -w lion-capital-v032-val lion-capital-val <SRC-id> --label "EP.90"
uvle learn plan      -w lion-capital-v032-val --episode <SRC-id>
# 4. Owner drafts and approves the session (PLANNED authorises nothing; approve needs --yes)
uvle session create  -w lion-capital-v032-val lion-capital-val --entries <CEP-id> --calls 16 --retries 0 \
     --reinspection-calls 2 --wall-minutes 60 --disk-mb 512 --expires-hours 4
uvle session run <session-id> -w lion-capital-v032-val --dry-run
uvle session approve <session-id> -w lion-capital-v032-val --yes
# 5. Phase A: the owner runs it and pauses after at most 2 completed calls (Ctrl+C at a completed-task boundary)
uvle session run <session-id> -w lion-capital-v032-val --yes
uvle session status <session-id> -w lion-capital-v032-val
# 6. Phase B/C: resume needs a renewed --yes
uvle session resume <session-id> -w lion-capital-v032-val --yes
```

Claude Code evaluates each phase from
the stored records and stops at any stop condition.

A session has no per-phase call cap. A pause between Phase A and Phase B therefore depends on the owner stopping at a
completed-task boundary. An alternative that needs no manual stop: a first session with `--calls 2` for Phase A,
then a second session with `--calls 14` for Phase B/C. Both are approved by the owner, and the total stays 16.
