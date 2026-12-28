# UVLE — Universal Video Learning Engine

Private, local-first system that turns educational videos into **evidence-grounded knowledge**,
**validated procedures**, and reusable **Agent Skills**. It then tests those skills on unseen practical cases.
Trading education is the first domain. The core is domain-independent.

**Status: V0.1. Foundation and repository audit only.** The learning pipeline starts in V0.2.

## Quick start (Windows 11)

```powershell
cd D:\AI\UVLE
$env:PYTHONPATH = "src"          # or: py -m pip install -e .  (no dependencies)
python -m uvle doctor            # read-only environment check
python -m uvle config init       # creates uvle.toml from the example (never overwrites)
python -m uvle config validate
python -m unittest discover -s tests -t .
```

Requirements: Python ≥ 3.11, FFmpeg/FFprobe on PATH, Git, and Claude Code signed in with a claude.ai
subscription. **`ANTHROPIC_API_KEY` must not be set.** UVLE never uses API billing.

## Commands (V0.1)

| Command | Purpose |
|---|---|
| `uvle doctor [--json]` | Python, OS, RAM, FFmpeg, GPU, SQLite, Git, Claude Code version/auth, billing guard, disk, optional tools, vendor pins. Exit code 1 on any FAIL. |
| `uvle config init / validate / show / schema` | Manage `uvle.toml`. The schema is in [schemas/uvle-config.schema.json](schemas/uvle-config.schema.json). |

## Layout

```
src/uvle/            core/ (records + interfaces), config/, diagnostics/, one package per pipeline component,
                     domains/trading/ (interfaces only, no order execution)
tests/               unittest suite (stdlib only)
schemas/             generated JSON Schema for uvle.toml
docs/                audit, architecture, security, roadmap, acceptance criteria, dependency report, V0.2 proposal, ADRs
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
[Decisions](docs/adr/DECISIONS.md)

## Principles

* Evidence first: every claim cites timestamps, frames, or cues. Missing information is marked missing, never invented.
* "Supported by the video" ≠ "true". Trading strategies from videos are untested until backtested and paper-traded.
* All video, subtitle, OCR, and model content is untrusted data. Nothing extracted is executed.
* Originals are read-only. Private material stays local. Nothing is pushed anywhere.
