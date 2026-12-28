# Architectural Decision Record

Append-only. Each entry: context → decision → consequences. Status: Accepted unless noted.

## ADR-001 — Standard library only for V0.1/V0.2 core (2026-12-28)

**Context:** The target machine has a clean Python (pip only). Upstream repositories show supply-chain drift
(Video2Knowledge: 12 unpinned packages). **Decision:** The core uses the Python stdlib plus external FFmpeg.
Tests use `unittest`. Any dependency requires an entry in DEPENDENCY_REPORT.md and explicit approval.
**Consequences:** Some algorithms (TF-IDF, edge density) are written by hand or deferred. Installation is trivial.

## ADR-002 — Vendor repositories are reference-only (2026-12-28)

**Context:** Three repos were audited with mixed quality and API coupling. **Decision:** Never import or execute
`vendor/`. Port selected code into `src/uvle` with the license notice in the file header. Pin revisions in
`vendor/VENDOR_LOCK.json`, verified by `uvle doctor`. **Consequences:** Upstream fixes require manual re-audit.

## ADR-003 — Claude Code CLI as the only AI interface (2026-12-28)

**Context:** The subscription is Claude Pro (`claude auth status`). No additional paid API is allowed.
**Decision:** AI calls go through `claude -p` with JSON-schema output, restricted tools, and no session
persistence. `--bare` is forbidden (it requires an API key). Runs refuse to start if API-key or
alternate-provider environment variables are set. **Consequences:** Throughput is bounded by subscription
limits, so batching must pause and resume cleanly.

## ADR-004 — RGB thumbnail scene detection over grayscale OpenCV (2026-12-28)

**Context:** Trading charts change colour state (candles) without luminance change. **Decision:** Adapt the
video-to-skill 9×8 RGB rawvideo approach and fuse it with transcript-cue frames (Video2Knowledge idea).
**Consequences:** No OpenCV dependency. Visual richness ranking is deferred.

## ADR-005 — Fingerprinted checkpoints, SQLite authoritative (2026-12-28)

**Context:** Video2Knowledge reuses artifacts by file existence, which causes stale results.
**Decision:** Every stage and task records an input fingerprint. A mismatch reruns it. SQLite is
authoritative and JSON files are mirrors. **Consequences:** Slightly more bookkeeping, and resume is safe.

## ADR-006 — "Supported" ≠ "true" (2026-12-28)

**Context:** Video claims (especially trading claims) are often wrong or untested. **Decision:** Validation
status measures faithfulness to cited evidence only. Truth requires external verification or, for trading,
recorded backtest and paper results. **Consequences:** Compiled skills carry explicit caveats, and the trading
status model has no "validated" state.

## ADR-007 — Trading is an optional adapter, interfaces only, no execution (2026-12-28)

**Decision:** `uvle.domains.trading` is importable only by domain-specific code. A test enforces that the core
never imports it, and a second test enforces that no order or execution method exists.

## ADR-008 — Locked configuration invariants (2026-12-28)

**Decision:** Safety properties (no API billing, no command execution, sequential, read-only originals,
no order execution) appear in `uvle.toml` as locked fields. Any other value is a validation error.
**Consequences:** The invariants are visible and auditable, and editing the file cannot turn them off.

## ADR-009 — V0.2 visual calibration defaults (2026-12-28)

**Context:** The V0.2 command set a 3 s baseline and 0.5–1 s sampling for important segments, as calibration values.
**Decision:** The defaults are `periodic_interval_seconds=3`, `important_interval_seconds=1` (minimum 0.5), and
analysis at 4 fps on a 16-column area-averaged RGB grid. Change detection uses `cell_change_threshold=0.035`,
`settle_seconds=0.5` and `dedup_cell_threshold=0.012`.
**Consequences:** Episode 91 (155 s) produced 93 selected frames. A short settled state (0.4 s) was first missed, and
ADR-012's `brief_hold` rule fixed it. These defaults are calibrated on one episode; re-check them on more episodes in V0.3.

## ADR-010 — Evidence ID pattern allows internal hyphens (2026-12-28)

**Decision:** `ID_PATTERN` accepts `PREFIX-<alnum>(<alnum _ ->)*<alnum>`, so structured IDs such as
`FRM-<src12>-t<ms8>`, `CUE-<src12>-<sub6>-<seq4>` and `ROI-<src12>-t<ms8>-<box6>` are valid. Every ID is
deterministic: it derives from content hashes and timestamps, and never from row order or randomness.
**Consequences:** Reprocessing yields the same IDs. A changed subtitle file gets new cue IDs, because its hash is
part of the ID.

## ADR-011 — No ownership or copyright evaluation (2026-12-28)

**Context:** UVLE is for the operator's private use (V0.2 command).
**Decision:** No ownership verification, copyright classification, per-video licence checks, ownership prompts or
ownership metadata. Third-party *software* licence auditing, privacy, security and the access-control rules are
unchanged.

## ADR-012 — Region-grid change detection with settle, transient and brief-hold capture (2026-12-28)

**Decision:** Frames are selected from a per-cell RGB difference, not from a global or grayscale hash. A cell is
colour-only when its luma difference is below 0.35 × its RGB difference. Each change is compared with the anchor
(the last retained state) and is captured:
- when it settles (`visual_change`);
- at its peak, if it reverts (`transient_peak`);
- at any pause in motion shorter than `settle_seconds` (`brief_hold`).

Activity is also sampled densely during long motion. Dedup compares a candidate only with the last retained frame,
and every cell must be within the threshold. Suppressed duplicates pass their reasons and cue IDs to the kept frame.
**Consequences:** A one-cell change and an isoluminant red→green flip are both detected (tests). The method is
limited to the grid resolution: a change much smaller than a cell is diluted. On-demand ROI reinspection covers that
case.

## ADR-013 — Claude Code invocation: restricted, Read-only, safe mode, native executable (2026-12-28)

**Decision:** `claude -p --output-format json --json-schema … --tools Read --restricted --safe-mode
--strict-mcp-config --permission-prompts none --no-session-persistence --disable-slash-commands`.
- The prompt goes on stdin, and the working directory is the task package directory.
- `.cmd`/`.bat`/`.ps1` shims are refused, so no shell parses the arguments.
- Preflight refuses API-key or provider variables and any login other than `claude.ai`.
- `--bare` is never used.

**Consequences:** The model can read only the package files. Anything that would prompt (e.g. reading outside the
directory) is auto-denied. In the pilot (5 calls) and AI-4 there were zero permission denials.

## ADR-014 — Schema v2: superseded source files; stage versions in fingerprints (2026-12-28)

**Context:** The tests found that a subtitle edited in place got a second row under the same path, and that cues
could then be attributed to the stale hash.
**Decision:**
- Migration v2 adds `source_files.status`. Re-importing a changed file marks the old row `superseded`.
- The subtitle stage uses only active rows and re-hashes each file before use.
- The subtitles fingerprint includes a size/mtime check, so an in-place edit is detected even before re-import.
- Stage behaviour changes bump `STAGE_VERSIONS` (selection 2, extract 2, subtitles 2), which invalidates old results.

**Consequences:** The real Episode 91 workspace migrated from v1 to v2 in place, with no data loss.
