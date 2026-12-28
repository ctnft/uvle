# Development Roadmap — UVLE

Each version ends at an acceptance gate ([ACCEPTANCE_CRITERIA.md](ACCEPTANCE_CRITERIA.md)). No version starts
until the previous gate passes and the operator approves.

| Version | Theme | Scope | Exit evidence |
|---|---|---|---|
| **V0.1** ✔ | Foundation and audit | Repository audit and pins, architecture, security, config schema, `uvle doctor`, core records and interfaces, trading interfaces, tests | 45 tests passing on Python 3.11–3.13. Doctor 0 failures. |
| **V0.2** | Evidence extraction + Claude Code spike | `sources`, `preprocess`, `transcript` (SRT/VTT/embedded), `visual` (RGB scene + periodic + cue-guided, dedup, reinspect), temporal `alignment`, `orchestration` (fingerprinted resume), `ai` runner spike with one schema-constrained task | One real episode becomes a segments file with hashed frames, with no AI involved. One AI task round-trips under the subscription with a usage-limit simulation. See [V0_2_PROPOSAL.md](V0_2_PROPOSAL.md). |
| **V0.3** | Knowledge extraction and validation | `knowledge` extraction tasks per segment, `validation` gates (IDs, timestamps, quotes, numeric grounding), `repository` (SQLite knowledge store with status history), optional local ASR | Each claim on a 3-episode sample cites existing evidence. The validator rejects seeded hallucinations. |
| **V0.4** | Cross-episode integration and skills | `integration` (duplicates/refines/contradicts), `skills` compiler + stdlib SKILL.md validator, approval digest, PII redaction | A multi-episode skill compiles, validates, and renders conflicts explicitly. |
| **V0.5** | Practical evaluation | Held-out case format, sequential eval runner, grading rubric (correctness, citation, overreach refusal), regression baseline | A skill is scored on unseen cases, and the score is reproducible within tolerance. |
| **V0.6** | Trading domain: data | OHLCV import and validation, chart-screenshot description task, pattern definitions compiled from skills, plan versioning | OHLCV validator test suite. Plans immutable per version. |
| **V0.7** | Trading domain: testing | Backtester, paper broker (recorded bars only), risk evaluation, invalidation detection | Strategy status advances only with recorded evidence. |
| **V0.8** | Trading domain: monitoring | Read-only market data polling, Windows toast notifications, invalidation alerts | Alerts are informational. No execution path exists (test-enforced). |

## Standing rules

* Sequential, local, CLI-first. No servers or containers.
* Every new dependency is approved first, then pinned exactly with hashes, then recorded in DEPENDENCY_REPORT.md.
* Every architectural decision gets an ADR entry.
* Every implemented behaviour gets tests. Real-FFmpeg tests use synthetic `lavfi` media, never private videos.
* No push without explicit user authorisation (remote `origin`, see SECURITY_AND_PRIVACY.md).
