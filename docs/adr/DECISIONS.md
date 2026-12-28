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
