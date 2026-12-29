# UVLE V0.3.1 acceptance report

**Status: ACCEPTED by the owner as _Performance Engineering and Instrumentation_.** The owner approved it subject
to the final verification conditions, and those checks passed (§3). Not every original research target was
achieved (§6). Commit and push were authorized for V0.3.1 only.

Sanitized: counts and measurements only. Episode content, outputs and per-frame details stay in the private
workspace copy.

## 1. Classification of results

| Category | Items |
|---|---|
| **Implemented and regression-tested** | Tool-request grouping per assistant message (`tool_groups`). `uvle learn metrics` (read-only). Memoized planning, with invalidation on database, configuration, manifest, revision and stored-file changes. Group status read in one query. `ai.task_frames = copy \| hardlink` with SHA-256 checks before and after the task, atomic placement and a copy fallback. Atomic frame extraction. `uvle workspace clone`. `uvle learn experiment`, including combined adjacent groups. Explicit `--yes` for every model call (ADR-029). Tests can no longer start the real Claude CLI. |
| **Simulated measurements** | Planning, status and storage benchmarks (§4). Synthetic media and a synthetic manifest; deterministic work only. |
| **Preliminary live observations (n = 1 per arm)** | Calls 19, 20 and 21 (§5). |
| **Rejected hypotheses** | "Visual turns are one Read per round trip." "A grouped-reads prompt reduces turns and cache reads." "Combining adjacent groups is a free efficiency gain." |
| **Unverified research targets** | Calls per episode 14 → 9–10. Cache read −50–75%. Both stay open (§6). |
| **Deferred engineering work** | An adaptive packing policy that keeps per-frame observations self-contained. Making hardlink the default (separate owner decision). Replicating arm 3 on a more demanding group (needs a new authorization). |

## 2. Scope delivered

| Directive item | Delivered | Status |
|---|---|---|
| Instrumentation | `tool_groups` in `ai_calls` and `call-N.json`. `uvle learn metrics` (read-only view). | done, tested |
| Deterministic optimizations | Memoization of visual stages and accepted observations, a frame-entry cache, one query for group status, and the cue set built once per segment. | done, tested, benchmarked |
| Hard links | Optional and experimental; the default stays `copy` (owner decision). | done, tested (§7) |
| Live experiment | `uvle workspace clone`. `uvle learn experiment --stage <group> [<adjacent group> ...]`. | 3 of 4 calls used |
| Adaptive packing | One experiment with two adjacent groups (arm 3). | measured, not adopted |
| ADR-026 | Design approved for V0.3.2 with amendments; implementation is V0.3.2. | — |

## 3. Final verification (owner conditions)

| Check | Result |
|---|---|
| Deterministic tests | 259 passing (1 skipped; V0.3: 211) on Python 3.11, 3.12 and 3.13 with `-W error::ResourceWarning` |
| Doctor | 17 ok, 0 warnings, 0 failures |
| Config schema | regenerated and current; example TOML matches the defaults |
| Source workspace unchanged | The database was last written before the V0.3 acceptance commit. It holds 18 AI call records, 1 plan, 38 knowledge records (35 supported, 3 flagged), 15 adjudications and 0 experiment tasks. |
| Accepted V0.3 artifacts | No V0.3 document, migration or record was modified. The schema version stays 6. |
| Experiments cannot create or replace accepted plans | Refused if the configuration would propose a plan (`test_cli_needs_yes_and_an_isolated_copy`). |
| Experiments cannot change stages, knowledge or coverage | Table snapshots are equal before and after a single-group or combined-group experiment. |
| Tests cannot reach the real Claude CLI | `tests/__init__.py` refuses any `claude` executable at `subprocess.Popen` unless `UVLE_LIVE_CLAUDE=1` is set (`tests/test_v031_isolation.py`). |
| Metrics are read-only | No database or file change (`test_v031_metrics`). |
| Planning cache invalidation | One long-lived engine equals a freshly built one after each of: a database write; an external stored-output or validation-file change (no database write); a configuration change; a transcript revision change; an evidence manifest change; a plan revision change; reopening the workspace; an interrupted run (`KeyboardInterrupt` mid-call); a failed computation (not memoized). See `CacheInvalidationTests`. |
| Experiment isolation | The database is a separate copy (SQLite backup API). Evidence and task packages are separate copies: no file is shared with the source, including under hardlink mode (tested). Reports and backups are not copied. Experiment packages live under `ai/experiments/`. |

**Remaining limitations of the cache.**
- File changes are detected by size, modification time and file id, recorded before each read. A rewrite that
  keeps all three is not detected by the cache. Execution still re-verifies evidence by SHA-256 before packaging
  and after each task.
- Signatures are re-checked once per read-only scope. A file changed while a single `plan()` or `status()` runs
  is seen at the next one.
- The configuration is the project-level `uvle.toml`, shared by a workspace and its clone. Experiments never write
  it, but a clone has no configuration of its own.

## 4. Deterministic benchmarks (SIMULATED)

`benchmarks/learn_plan_scaling.py` builds a synthetic FFmpeg lesson and runs it through the real pipeline.
- For larger cases it substitutes a synthetic manifest whose densities follow a measured episode, per minute:
  48.2 frames, 17.7 cues and 52 s segments.
- The episode is then learned end to end with the suite's deterministic fake learner.
- The numbers describe UVLE's own deterministic work only, not model behaviour or real media.

| Workload (simulated) | Frames / segments / groups | `plan()` before | `plan()` after | Output hashes before → after | SQL statements before → after |
|---|---|---|---|---|---|
| synthetic lesson, 14 s | 5 / 1 / 1 | 0.006 s | 0.004 s | 2 → 1 | 17 → 18 |
| 30 min | 1,446 / 35 / 70 | 3.83 s | 0.15 s | 2,520 → 70 | 2,705 → 86 |
| 120 min | 5,784 / 138 / 276 | 68.9 s | 0.74 s | 38,364 → 276 | 39,064 → 292 |
| collection: 20 short episodes | 100 / 20 / 20 | 0.154 s | 0.102 s | 40 → 20 | 340 → 360 |

- `status()` behaves like `plan()`: 66.7 s becomes 0.76 s for the 120-minute workload.
- `coverage_report()` was already linear and is unchanged.
- Frame-entry builds for the 120-minute `plan()`: 404,752 → 2,896.
- End-to-end fake learning of the 120-minute workload: 295 s → 84 s.

**Storage (simulated, 30 min).**
- With `hardlink`, the task directories hold the same 4.12 MB logical but 2.79 MB physical.
- For the measured episode, frame copies in task directories were an estimated 23.9 MB of 70.1 MB of derived
  storage. Hardlinks were not applied to any real workspace.

These measurements were taken before the cache gained configuration and file-signature checks. The extra cost is
one configuration fingerprint plus one stat per tracked file per memo lookup, re-checked once per read-only scope.
The benchmark script measures the current code when it is re-run.

## 5. Live experiments (preliminary, n = 1 per arm)

**Budget: 3 of the 4 authorized calls used** (calls 19, 20 and 21; there were no failures or retries). The fourth
call was not spent, and unused calls do not carry over. All calls ran in an isolated workspace copy with:
- the subscription login;
- the account-default model, matching the baselines;
- Read and StructuredOutput only;
- verified file access;
- one attempt.

### 5.1 Arms 1–2: grouped tool requests (group of 13 frames)

| | Prompt | CLI `num_turns` | Messages with tool requests | Cache creation | Cache read | Output | Wall | Accepted |
|---|---|---|---|---|---|---|---|---|
| baseline (V0.3 run) | learn-visual-v1 | 15 | not recorded | 21,315 | 30,651 | 6,796 | 56.5 s | 13/13 |
| call 19 | learn-visual-v1 | 15 | 2 (all 13 Reads in one) | 25,921 | 9,103 | 5,837 | 48.1 s | 13/13 |
| call 20 | + grouped-reads-x1 | 15 | 2 (all 13 Reads in one) | 21,798 | 13,390 | 7,221 | 55.6 s | 13/13 |

- **`num_turns` is not a round-trip count.** The current prompt already requested all Reads in one assistant
  message, yet 15 turns were reported.
- **Grouped requests are not concurrency.** Multiple tool requests in one message show grouping only. Concurrent
  execution is not observable and is not claimed.
- **The grouped-reads variant gave no measurable benefit** and is not adopted.
- **Correction to the earlier submission.** It said "identical number sets on 13/13 frames". That holds for the
  number-label sets (13/13 in both calls). The numbers contained in the visible text matched the baseline on 7/13
  frames in call 19 and 13/13 in call 20. Visible-text similarity was 0.688 and 0.972. That is run-to-run
  variation of the unchanged prompt.
- **Cache reads vary widely between runs:** the same group and the same prompt gave 9,103 versus 30,651. No cache
  saving is claimed from single-run comparisons.

### 5.2 Arm 3: adaptive packing, two adjacent groups in one task (26 frames)

**Evidence.** Two adjacent base groups of the active plan, in the same manifest segment, with comparable
complexity. Both had complete baselines with verified access.
- The frames are the union of both groups at the same resolution and with the same files.
- No frame was removed, and no CRITICAL frame was dropped.
- Group membership and the plan are unchanged; the combination exists only in the experiment package.
- The production prompt was used, unchanged.

| | Union of the 2 baseline calls | 1 combined call | Change |
|---|---|---|---|
| AI invocations | 2 | 1 | −50% |
| Wall time | 111.9 s | 113.3 s | +1% |
| Uncached input | 10 | 10 | = |
| Cache creation | 42,584 | 45,593 | +7% |
| Cache read | 43,512 | 100,797 | +132% |
| Output | 13,947 | 13,382 | −4% |
| Frame payload bytes | 4.61 MB | 4.61 MB | = |
| Tool-request grouping | not recorded | 4 messages (7/7/6/6 Reads) | |
| Accepted / rejected | 26 / 0 | 26 / 0 | |
| Verified frame access | 26/26 | 26/26 | |
| CRITICAL frames inspected | 16/16 | 16/16 | |
| Visible-text number sets equal to baseline | — | 26/26 | no missing or extra numbers |
| Number-label sets equal to baseline | — | 25/26 | |
| Visible-text similarity | — | mean 0.990, min 0.965 | |
| Description length | 100% | 77% | first half +2%, second half −46% |
| Listed elements | 100% | 69% | |
| "partial" legibility markers | 4 | 1 | |
| Reinspection requests | 0 | 0 | |
| Transitions (errors) | 24 (0) | 25 (0) | +1 across the former boundary |
| Embedded instructions | 0 | 0 | |

**Reading.**
- **Numerical and small-text fidelity was preserved.**
- **Descriptive completeness dropped in the second half.** The largest change is a CRITICAL frame that opens a new
  section. As the first frame of its own group it had received a full, self-contained description. In the
  combined task it received only a short description of what changed from the previous frame.
- **Fewer legibility caveats were preserved.**
- **Cache reads more than doubled.** This is consistent with each later round trip re-reading the images already
  in context; that is an explanation, not a measurement.
- **Verified file access is not semantic inspection.** Semantic equivalence of the descriptions cannot be
  established without a human review or another model call.

**The semantic quality result is inconclusive, with a negative signal.** Larger groups are **not adopted**, and
no complete episode-level comparison was made. The 14 → 9–10 target therefore remains open.

### 5.3 Incident: a model call made without `--yes`

- **What happened.** The arm-3 call was launched by a command run without `--yes`, with standard input
  redirected from the null device. It was intended as a pre-flight check that the supervision gate would refuse.
- **Cause.** `require_supervision` accepted "stdin is a terminal" in place of `--yes`, and on Windows a stdin
  redirected from `NUL` reports `isatty() == True`.
- **Scope.** The call was within the authorized budget, arm and isolated workspace. The pre-execution
  configuration record for arm 3 was written after the call.
- **Fix (ADR-029).** Every model call now needs an explicit `--yes`, and a terminal alone is never a confirmation.
  This is tested at the policy function and at the CLI.
- **Consequence.** The fourth call was not spent.

An earlier development incident is also recorded: a test reached `claude auth status`, a status check and not a
model call. Tests now cannot start the real CLI at all (§3).

## 6. Research targets

| Target | Result |
|---|---|
| Visual turns 13 → 2–4 | Rejected premise: turns are not round trips, and the current prompt already groups its Reads. |
| Cache read −50–75% | Not achieved. Variation between runs is of that size. Combining groups increased cache reads. |
| Calls 14 → 9–10 | **Open research target, not an acceptance criterion.** Combining two groups halves their calls at equal wall time and higher cache reads, with a negative descriptive-completeness signal. Not pursued at the cost of evidence quality. |
| No repeated hashes, no N+1 queries | Achieved for planning and status. |
| Zero calls for unchanged artifacts | True (fingerprinted stages are reused). Experiments never mark stages complete. |
| Lower storage amplification | Available through `ai.task_frames = "hardlink"` (experimental). The default stays `copy`. |

## 7. Hard-link safety audit

- **Default.** `copy`. `hardlink` is optional and experimental; changing the default needs a separate owner
  decision.
- **Before a task.**
  - Each frame's SHA-256 must equal the recorded value, or the package is refused.
  - The target is written as a temporary file, verified, then atomically replaced.
  - A stale temporary file from an interrupted placement is rebuilt.
  - A failed placement leaves no partial target (tested with a forced disk-full error).
- **After a task.**
  - Every packaged frame and its evidence file are re-hashed.
  - A mismatch fails the task with `evidence integrity failure` and writes `integrity.json`. The output is not
    accepted (tested in copy and hardlink mode).
  - Changed evidence is refused for every later package. **This detects a modification after it happened; it
    does not prevent one.**
- **Fallback.**
  - A link failure (another volume, an unsupported filesystem, a permission error, `NotImplementedError`) falls
    back to a verified copy (tested by forcing each).
  - Windows/NTFS links were exercised for real. Other filesystems were tested only through the forced fallback.
- **Writers audited.**
  - FFmpeg frame extraction and reinspection write a temporary file and replace the target, so they never write
    into a linked file.
  - Pilot packaging copies only when the target is absent.
  - Pipeline cleanup unlinks one name only.
  - Workspace clone copies file contents, so a clone never shares an evidence file with its source.
  - The model's tools are Read-only.
- **Residual risk.**
  - In hardlink mode, any process outside UVLE that opens a packaged frame for writing in place changes the
    evidence file too, for example an image editor saving over the file.
  - This cannot be prevented without changing file permissions. That is not done: no privileged or unsafe
    permission changes are made.
  - It is detected by the checks above. Frames are derived artifacts and can be regenerated from the read-only
    source video by `uvle preprocess`.
  - **Recommendation:** keep `copy` for authoritative workspaces. Use `hardlink` only where disk space matters and
    no other tool edits task packages.

## 8. Compatibility

- Schema version unchanged (6), no new migration.
- Pipeline `STAGE_VERSIONS` unchanged: extraction output is identical.
- The production learning prompt and schema versions are unchanged. Experiment variants carry their own versions
  and are not used in production.
- `EXPERIMENT_VERSION` is now `learn-experiment-v2`, adding combined groups and the post-call integrity check.
- No new dependencies.
- Behaviour change: model-call commands now require `--yes` in every case (ADR-029). Before, an attached terminal
  was accepted.
