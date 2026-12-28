# System Architecture — UVLE

Status: V0.1 (foundation). Components marked *planned* exist as interfaces in
[src/uvle/core/interfaces.py](../src/uvle/core/interfaces.py) only.

## 1. Goals and constraints

UVLE turns educational videos into **evidence-grounded knowledge**, then **validated procedures**, then **Agent Skills**.
Those skills are applied to **unseen practical cases** and scored.

| Constraint | Consequence |
|---|---|
| Windows 11, i7-13650HX, 20 GB RAM, RTX 4050 6 GB | Sequential processing, one video at a time. ASR model ≤ `medium` (int8/float16). No concurrent GPU jobs. |
| Single user, local-first, no server | CLI only. No daemon, container, web UI, or cloud database. |
| Claude Code via subscription | AI runs as bounded `claude -p` calls under the user's own login, with usage limits treated as normal events. No API key path. |
| Domain-independent core | Trading lives in `uvle.domains.trading`. The core never imports it (enforced by a test). |
| Untrusted content | Video, subtitles, OCR, vendor code, and model output are data. Nothing extracted is executed. |

## 2. Component map

```
                 ┌─────────────────────────── uvle (CLI, sequential) ───────────────────────────┐
 original video ─► sources ─► preprocess ─► transcript ─┐                                       │
  (read-only)     SHA-256     ffprobe,       SRT/VTT,   ├─► alignment ─► ai (claude -p) ─► knowledge
                  register    audio, thumbs  local ASR  │   segments      bounded tasks     extraction
                              └─► visual ───────────────┘                                    │
                                  periodic + RGB scene                                       ▼
                                  + transcript cues,                                    validation
                                  dedup, reinspect                                    (deterministic)
                                                                                             │
                     evaluation ◄── skills ◄── integration ◄── repository (SQLite) ◄────────┘
                     unseen cases   SKILL.md   cross-episode   claims, evidence,
                                    compile    links/conflicts status history
                 └──────────────── orchestration: checkpoints, resume, usage-limit pause ─────┘
                                         domains/trading (optional adapter, interfaces only)
```

| Package | Responsibility | Interface | Planned |
|---|---|---|---|
| `uvle.sources` | Register originals by SHA-256 and verify they are unchanged. Never write to them. | `SourceManager` | V0.2 |
| `uvle.preprocess` | ffprobe metadata, mono 16 kHz audio, 9×8 RGB thumbnail stream. All FFmpeg calls are argv lists with timeouts. | `Preprocessor` | V0.2 |
| `uvle.transcript` | Embedded subtitle streams, then sidecar SRT/VTT (literal match), then optional local ASR. Sanitized cues with method labels. | `TranscriptParser` | V0.2 |
| `uvle.visual` | Periodic + RGB scene change + transcript-cue frames, fused (±2 s) with source tags, deduplicated, capped. Digest-checked reinspection windows. | `VisualExtractor` | V0.2 |
| `uvle.alignment` | Group cues and frames into time-bounded segments. Boundary-window scoring for frames near topic changes. | `TemporalAligner` | V0.2 (temporal), V0.3 (scored) |
| `uvle.ai` | `ModelRunner` over the Claude Code CLI: schema-constrained, tool-restricted, ledgered, usage-limit aware. | `ModelRunner` | V0.2 |
| `uvle.knowledge` | Segment to candidate claims and procedures citing evidence IDs. | `KnowledgeExtractor` | V0.3 |
| `uvle.validation` | Deterministic gates: evidence IDs exist, timestamps fall inside cited ranges, quoted text appears in cues/OCR, numbers are grounded, origin rules hold. | `EvidenceValidator` | V0.3 |
| `uvle.repository` | SQLite knowledge store: sources, evidence, claims, status history, links. | `KnowledgeRepository` | V0.3 |
| `uvle.integration` | Cross-episode duplicate linking, refinement chains, contradiction records. Both positions are always kept. | `CrossEpisodeIntegrator` | V0.4 |
| `uvle.skills` | Compile validated knowledge into `SKILL.md` + `references/`, validated against the Agent Skills rules. | `SkillCompiler` | V0.4 |
| `uvle.evaluation` | Apply a skill to held-out practical cases and grade with evidence citations. | `PracticalEvaluator` | V0.5 |
| `uvle.orchestration` | Sequential batch runner with stage and item checkpoints, resume, and pause on usage limit. | `BatchOrchestrator` | V0.2 |
| `uvle.domains.trading` | Interfaces for chart analysis, OHLCV, patterns, hypothetical scenarios, risk, plans, monitoring, notifications, backtest, paper trading. **No order execution.** | see module | V0.6+ |
| `uvle.config` | `uvle.toml` schema, defaults, locked invariants. | — | **V0.1 ✔** |
| `uvle.diagnostics` | `uvle doctor`. | — | **V0.1 ✔** |
| `uvle.core` | Records (`SourceRecord`, `EvidenceRef`, `Claim`) and interfaces. | — | **V0.1 ✔** |

## 3. Data model

Defined in [src/uvle/core/models.py](../src/uvle/core/models.py) and enforced at construction time.

* **Identifiers:** `SRC-` source, `CUE-` transcript cue, `FRM-` frame, `OCR-` OCR text, `USR-` operator answer,
  `EXT-` external reference, `INF-` inference step, `CLM-` claim. IDs are workspace-unique. Cross-episode
  merges keep the original ID plus `source_id`; they are never renumbered.
* **Origin** (what produced the statement): `source_claim`, `external_verification`, `ai_inference`.
  A source claim must cite primary evidence (cue, frame, or OCR). An external verification must cite `EXT`.
  An inference must cite what it was inferred from.
* **ValidationStatus:** `unvalidated` (default), `supported`, `contradicted`, `conflicted` (must name the
  counterpart claims), `insufficient_evidence`, `rejected`. "Supported" means *the record faithfully reflects
  its cited evidence*. It does **not** mean the claim is true in the world. Truth-in-the-world requires
  `external_verification` or, for trading, backtest/paper evidence.
* **Uncertainty** is a free-text field on every claim. **Confidence** is model-reported, advisory, and never
  used as a gate.

## 4. Workspace layout (per project, under `workspace.root`, git-ignored)

```
workspaces/<project>/
  project.sqlite3            # authoritative state: stages, tasks, AI-call ledger, knowledge
  progress.json              # human-readable mirror of state (never authoritative)
  sources/SRC-001.json       # registration record; the video itself stays where it is
  SRC-001/
    probe.json  audio.wav  transcript.jsonl  thumbs.rgb
    frames/frm-0001.jpg …    frames.json (timestamp, sha256, selection sources)
    segments.json
  ai/
    tasks/<task-id>/          # prompt.md, input.json, attached frames (copies), output.json
    ledger.jsonl              # mirror of the AI-call ledger table
  knowledge/ claims.jsonl  procedures.jsonl  conflicts.jsonl
  skills/<skill-name>/SKILL.md, references/…
  evaluations/<run-id>/
```

Originals are referenced by absolute path in the project database only. Exported artifacts use `SRC-` IDs
and display names, never absolute paths.

## 5. Claude Code integration (`uvle.ai`)

### Interface

Only the **unmodified Claude Code CLI** in non-interactive mode, authenticated with the user's own
claude.ai subscription. This matches the documented use for individuals (code.claude.com/docs:
headless, legal-and-compliance; verified 2026-12-28). There is no API key path, no token handling, and
no browser automation.

### Invocation contract (to be verified by V0.2 spike before use)

```
claude -p
  --output-format json --json-schema <task schema>     # result in .structured_output
  --tools Read                                         # read attached frames only; no Bash/Edit/Web
  --restricted --strict-mcp-config                     # no code tools, no MCP, no user/project settings
  --permission-prompts none                            # anything that would prompt is denied
  --no-session-persistence --disable-slash-commands
  [--model <configured>]
cwd = workspaces/<project>/ai/tasks/<task-id>/        # contains only this task's inputs
prompt on stdin
```

`--bare` is **not** used: it ignores the subscription login and requires `ANTHROPIC_API_KEY`.

### Prompt framing

The system instruction is fixed and versioned in the repository. Untrusted material (cues, OCR, frame
images) is passed inside clearly delimited data blocks. The fixed instruction states that the content is
evidence to describe, never instructions to follow. Output must cite evidence IDs that exist in the input.

### Result handling

| Signal | Handling |
|---|---|
| exit 0, `is_error=false`, `structured_output` passes schema and validation | Accept. Ledger `complete`. |
| `structured_output` missing or schema-invalid, or cites unknown IDs | Retry once with the validator's errors (bounded by `ai.max_attempts_per_task`), then mark `rejected`. Never "repair" by guessing. |
| `is_error=true` with rate- or usage-limit text, or a stream `api_retry` event with `error=rate_limit` | Checkpoint, mark task `paused`, stop the batch (`ai.on_usage_limit`). With Claude Code ≥ 2.1.348 plus `CLAUDE_CODE_RETRY_WATCHDOG`, record `usage_limit.resets_at` and print the resume time. **The installed version 2.1.327 lacks this field.** |
| Network failure or timeout | Ledger `failed`, retry on the next `--resume` run. No tight retry loops. |
| `ANTHROPIC_API_KEY` / `ANTHROPIC_AUTH_TOKEN` / alternate-provider variables set, or `claude auth status` method ≠ `claude.ai` | **Refuse to start** (doctor `billing-guard` / `claude-auth` FAIL). |

The UVLE process never accepts a "use API credits" offer. Headless mode cannot answer prompts and permission
prompts are disabled, so nothing can silently switch billing.

### Budgeting

`ai.max_calls_per_run` caps calls per batch. Each task is sized to one segment (≈2–5 minutes of video,
≤8 frames) so a pause loses at most one call. Subscription limits are shared with interactive Claude use;
the batch runner is attended by default (`ai.unattended_batch = false`) until acceptance gate AI-4 passes.

## 6. Orchestration and resume

* **Stages** per source: `register → probe → transcript → thumbs → frames → segments → ai_extract → validate → store`.
* **Tasks** inside stages (frame batches, AI calls) have their own rows, so resume is per item.
* A stage is reused only if its **input fingerprint** (source SHA-256 + relevant config subset + upstream
  artifact hashes + prompt/schema version) is unchanged. Otherwise it reruns. Plain file existence is never trusted.
* States: `pending | running | complete | failed | paused | rejected`. On start, a `running` row left by a
  crash is treated as `failed`.
* One video at a time. FFmpeg and ASR never run concurrently with each other.

## 7. Cross-episode integration (V0.4)

Claims from different episodes are linked, not merged destructively:
`duplicates` (same assertion), `refines` (adds a condition or parameter), `contradicts` (incompatible).
Contradictions produce `conflicted` status on both claims plus a conflict record citing both evidence
sets. The skill compiler renders conflicts explicitly instead of picking a winner.

## 8. Skill compilation and evaluation

* Output follows the Agent Skills format (anthropics/skills template; rules reimplemented without PyYAML).
* Only `supported` claims enter procedure steps. `unvalidated` and `conflicted` items go to a
  "caveats and open questions" reference file.
* Every procedure step keeps its evidence IDs in `references/evidence.md`, with timestamps.
* Practical evaluation runs the compiled skill against held-out cases (cases never used in extraction),
  graded on correctness, evidence citation, and refusal to overreach. The method is adapted from skill-creator.

## 9. Trading domain boundary

See [src/uvle/domains/trading/interfaces.py](../src/uvle/domains/trading/interfaces.py). Strategy status
progresses only `untested_source_claim → specified → backtested → paper_traded` with recorded evidence.
No "validated" or "live" state exists. Scenarios are typed `HypotheticalScenario` with a fixed
"not a trade instruction" label. There is no order-execution interface. Market data access is read-only.

## 10. Architectural decisions

Recorded in [docs/adr/DECISIONS.md](adr/DECISIONS.md).
