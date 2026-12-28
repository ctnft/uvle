# UVLE — Universal Video Learning Engine

Private, local-first system that turns educational videos into **evidence-grounded knowledge**,
**validated procedures**, and reusable **Agent Skills**. It then tests those skills on unseen practical cases.
Trading education is the first domain. The core is domain-independent.

**Status: V0.2.** Deterministic evidence extraction is in place: registration, subtitles, adaptive visual selection, alignment, SQLite state, batch/resume and reinspection. One supervised Claude Code evidence-analysis pilot has also run. Knowledge extraction, skills and anything trading-specific come later.

## Quick start (Windows 11)

```powershell
cd D:\AI\UVLE
$env:PYTHONPATH = "src"          # or: py -m pip install -e .  (no dependencies)
python -m uvle doctor            # read-only environment check
python -m uvle config init       # creates uvle.toml from the example (never overwrites)
python -m uvle config validate
python -m unittest discover -s tests -t .   # deterministic; no Claude calls
# live check, no model call: $env:UVLE_LIVE_CLAUDE="1"; python -m unittest tests.test_live_claude
```

Requirements: Python ≥ 3.11, FFmpeg/FFprobe on PATH, Git, and Claude Code signed in with a claude.ai
subscription. **`ANTHROPIC_API_KEY` must not be set.** UVLE never uses API billing.

## Commands

Run with `$env:PYTHONPATH="src"; python -m uvle …` (or `uvle …` after `pip install -e .`). `-w` names a workspace
under `workspace.root` (default `workspaces/`). `-e` takes an episode ID (`SRC-…`) or an episode number (`91`). It
can be omitted when the workspace has one episode. Every command below is covered by tests (`tests/test_cli_v02.py`)
or was run on Episode 91.

| Command | Purpose |
|---|---|
| `uvle doctor [--json]` | Read-only environment, billing-guard and vendor-pin checks. Exit 1 on any FAIL |
| `uvle config init / validate / show / schema` | Manage `uvle.toml` ([schema](schemas/uvle-config.schema.json)) |
| `uvle workspace create <name>` · `uvle workspace list` | Create or list workspaces (name: `[a-z0-9-]`, 3–64 chars) |
| `uvle import -w <ws> <paths…> [-r]` | Register videos and matching `.srt`/`.vtt` (same stem, or `stem.<lang>`). Reports imported / duplicate / updated / failed, plus orphan subtitles. Originals are never modified |
| `uvle episodes list -w <ws> [--json]` | Episodes with stage progress, frame and cue counts |
| `uvle preprocess -w <ws> [-e <ep>]` | Deterministic pipeline for one episode: probe → subtitles → analysis → selection → extract → align. No AI |
| `uvle preprocess -w <ws> --batch [-e …] [--max-episodes N]` | Sequential batch. Completed stages are reused; failures are isolated |
| `uvle resume -w <ws>` | Continue unfinished, failed, interrupted or paused episodes from their checkpoints |
| `uvle status -w <ws> [--json]` | Progress, recent runs and issues, AI call ledger |
| `uvle inspect -w <ws> [-e] --at S` · `--range A B [--fps F]` · `--original FRM-…` · `--roi X0 Y0 X1 Y1 (--at S\|--frame FRM-…) [--upscale N]` · `--before-after FRM-… [--span S --count N]` · `--context (--at S\|--frame …) [--cues N]` · `--request-file f.json` | On-demand reinspection at original resolution. Requests are validated and logged. New frames are added to the manifest |
| `uvle evidence list -w <ws> [--kind frames\|cues\|segments\|changes\|scenes] [--json]` | Read the evidence manifest |
| `uvle evidence extract -w <ws> --segment N [--max-frames N]` | Write a controlled AI evidence package (no AI call) |
| `uvle evidence coverage -w <ws> [--threshold T]` | Compare adaptive selection with fixed-interval sampling |
| `uvle cache inspect -w <ws>` · `uvle cache clean -w <ws> <analysis\|previews\|reinspect\|frames\|ai\|all> [-e …] [--yes]` | Disk use per category. Clean is a dry run unless `--yes`; affected stages are invalidated |
| `uvle pilot -w <ws> [-e] [--segment N …] [--max-calls N] [--max-frames N] [--followup] --yes` | **Supervised** Claude Code evidence analysis, one episode. Budget = min(`--max-calls`, `ai.max_calls_per_run`) |
| `uvle selftest ai4 --yes` | Live prompt-injection test (1 call) in workspace `selftest-ai4` |

Exit codes: 0 ok · 1 failure · 2 usage or validation error · 3 paused (usage limit or resources) · 4 refused by
policy · 130 interrupted.

## Layout

```
src/uvle/            core/ (records + interfaces), config/, diagnostics/, one package per pipeline component,
                     domains/trading/ (interfaces only, no order execution)
tests/               unittest suite (stdlib only)
schemas/             generated JSON Schema for uvle.toml
docs/                audit, architecture, security, roadmap, acceptance criteria, dependency report, proposals, ADRs,
                     evidence manifest format, reports/ (V0.2 acceptance, security tests, resource usage)
vendor/              audited third-party repos (reference only, pinned in VENDOR_LOCK.json, git-ignored)
workspaces/          private material and derived data (git-ignored)
```

## Documents

[Repository audit](docs/REPOSITORY_AUDIT.md) ·
[Architecture](docs/SYSTEM_ARCHITECTURE.md) ·
[Security & privacy](docs/SECURITY_AND_PRIVACY.md) ·
[Roadmap](docs/DEVELOPMENT_ROADMAP.md) ·
[Acceptance criteria](docs/ACCEPTANCE_CRITERIA.md) ·
[Dependencies](docs/DEPENDENCY_REPORT.md) ·
[V0.2 proposal](docs/V0_2_PROPOSAL.md) ·
[V0.3 proposal](docs/V0_3_PROPOSAL.md) ·
[Evidence manifest](docs/EVIDENCE_MANIFEST.md) ·
[V0.2 acceptance](docs/reports/V0_2_ACCEPTANCE_REPORT.md) ·
[Security tests](docs/reports/SECURITY_TEST_REPORT.md) ·
[Resources](docs/reports/RESOURCE_USAGE_REPORT.md) ·
[Decisions](docs/adr/DECISIONS.md)

## Principles

* Evidence first: every claim cites timestamps, frames, or cues. Missing information is marked missing, never invented.
* "Supported by the video" ≠ "true". Trading strategies from videos are untested until backtested and paper-traded.
* All video, subtitle, OCR, and model content is untrusted data. Nothing extracted is executed.
* Originals are read-only. Private material stays local. Nothing is pushed anywhere.
