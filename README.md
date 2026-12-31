# UVLE — Universal Video Learning Engine

Private, local-first system that turns educational videos into **evidence-grounded knowledge**,
**validated procedures**, and reusable **Agent Skills**. It then tests those skills on unseen practical cases.
Trading education is the first domain. The core is domain-independent.

**Status: V0.3 (implemented; live learning run awaiting approval).** V0.2 evidence extraction (registration, subtitles,
adaptive visual selection, alignment, SQLite state, batch/resume, reinspection, supervised Claude pilot) plus:
human-verified transcript revisions with selective invalidation, a checkpointed multi-pass learning engine, evidence
coverage enforcement, structured knowledge records with deterministic validation, and comprehension tests. UVLE
never edits a transcript: semantic correction is the user's job. Skills and anything trading-specific come later.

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
can be omitted when the workspace has one episode. Every command below is covered by tests (`tests/test_cli_v02.py`,
`tests/test_cli_v03.py`) or was run on Episode 91. Every command that makes a model call needs `--yes`; an attached
terminal is not a confirmation (ADR-029).

| Command | Purpose |
|---|---|
| `uvle doctor [--json]` | Read-only environment, billing-guard and vendor-pin checks. Exit 1 on any FAIL |
| `uvle config init / validate / show / schema` | Manage `uvle.toml` ([schema](schemas/uvle-config.schema.json)) |
| `uvle workspace create <name>` · `uvle workspace list` | Create or list workspaces (name: `[a-z0-9-]`, 3–64 chars) |
| `uvle workspace clone <source> <name>` | Isolated copy for experiments: evidence, task packages and a consistent database snapshot; private reports and backups are not copied. The copy is marked `isolated_copy_of` |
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
| `uvle selftest learn --yes` | Live prompt-injection regression through the V0.3 learning prompts (2 calls) in `selftest-learn` |

### V0.3: transcript lifecycle (no AI; UVLE only reads subtitle files)

| Command | Purpose |
|---|---|
| `uvle transcript status -w <ws> [-e] [--history] [--json]` | Current revision, review state (RAW / HUMAN_REVIEW / HUMAN_VERIFIED / REVISED), on-disk check, stale work |
| `uvle transcript revisions -w <ws> [-e]` | Every revision with its review history |
| `uvle transcript refresh -w <ws> [-e]` | Re-hash the registered subtitle; changed content becomes a new revision. Then run `uvle preprocess` |
| `uvle transcript review -w <ws> [-e] [--revision N] [--note T]` | Mark a revision as under review |
| `uvle transcript verify -w <ws> [-e] [--revision N] [--note T] --yes` | **You** confirm you reviewed it against the video → HUMAN_VERIFIED. Refused without `--yes`, for a replaced revision, or if the file on disk changed |
| `uvle transcript unverify -w <ws> [-e] [--revision N]` | Withdraw verification |
| `uvle transcript compare -w <ws> [-e] [--old N --new M] [--json]` | Cue-level diff of two revisions (default: the last two) |
| `uvle transcript findings -w <ws> [-e] [--json]` | Re-check V0.2 pilot "contradiction" items against the current revision |

### V0.3: learning, knowledge, comprehension, reports

| Command | Purpose |
|---|---|
| `uvle learn plan -w <ws> [-e] [--domain D] [--json]` · `uvle learn status …` | Stages (visual groups, synthesis per segment, comprehension), state incl. `stale`/`blocked`, coverage, calls still needed. Read-only: inspection commands never write to the workspace database (ADR-025). No AI |
| `uvle learn coverage -w <ws> [-e] [--all] [--json]` | Per-frame importance (CRITICAL/SUPPORTING/CONTEXTUAL/REDUNDANT) and coverage status. No AI |
| `uvle learn experiment -w <copy> [-e] --stage visual:gNN [visual:gNN+1 …] --variant current\|grouped-reads --yes` | One supervised visual call on a recorded group (or several adjacent base groups combined into one ephemeral task) with a packaging variant, only in an isolated copy and only when every group has a recorded completion to compare with. One attempt (no retry, no follow-up); writes `ai/experiments/` and the call ledger only, never stages, groups, plans, knowledge or coverage. **Model call** |
| `uvle learn metrics -w <ws> [-e] [--run N] [--calls] [--json]` | Workload metrics from stored calls and task artifacts, per scope (run, kind, prompt version): turns, tool requests per assistant message, token categories (never summed), wall time, frames, payload bytes, validator results, logical vs physical storage. Concurrent execution is not observable and is never inferred. Read-only. No AI |
| `uvle learn run -w <ws> [-e] [--domain D] [--max-calls N] [--only visual\|synthesis\|comprehension] --yes` | **Supervised** learning run for one episode. Budget = min(`--max-calls` (default 12), `ai.max_calls_per_run`). Transcript-dependent stages need a HUMAN_VERIFIED revision. The first run records the episode's domain; later commands use it when `--domain` is omitted, and a different `--domain` needs `--change-domain` (ADR-025) |
| `uvle learn resume -w <ws> [-e] … --yes` | Continue from the last valid checkpoint (completed stages with matching fingerprints are reused) |
| `uvle knowledge list -w <ws> [-e] [--kind K] [--status S] [--json]` | Knowledge records (`supported`, `flagged`, `rejected`, `needs_revalidation`, `superseded`) |
| `uvle knowledge inspect -w <ws> KNW-…` | Full record with provenance, evidence, validation and status history |
| `uvle knowledge validate -w <ws> [-e]` | Re-run deterministic validation on stored results; archives a superseded `validation.json`, refreshes coverage and re-keys the comprehension checkpoint only if its stored answer package is identical (ADR-025). No AI |
| `uvle comprehension cases -w <ws> [-e] [--json]` | Synthetic cases and their answer keys. No AI |
| `uvle comprehension test -w <ws> [-e] [--max-calls N] --yes` | Answer and grade the cases (1 supervised call) |
| `uvle comprehension regrade -w <ws> [-e] [--json]` | Grade the stored answers again with the current grader into a separate score set; the original results are never changed. No AI |
| `uvle adjudicate record -w <ws> [-e] --file F --yes` · `uvle adjudicate list …` · `uvle adjudicate digest … --kind K --subject S` | Record **your** decisions on comprehension answers, knowledge records and coverage resolutions as a separate, append-only human score set bound to the exact stored subject (ADR-027). `list` and `digest` are read-only. No AI |
| `uvle report episode -w <ws> [-e]` | Write the private learning report to `workspaces/<ws>/reports/EPISODE_<n>_LEARNING_REPORT.md` |

V0.3.2 collections, sessions and the review queue (ADR-026, ADR-030–032; accepted 2026-12-30 as a deterministically tested milestone, live validation pending):

| Command | Purpose |
|---|---|
| `uvle collection create -w <ws> NAME [--depth 0-3]` · `add … COL SRC-… [--order given\|episode-number\|import] [--position N]` · `replace … COL ENTRY SRC-… --reason R` · `remove … COL ENTRY --reason R` | Ordered collection with stable entry ids. Ordering is explicit, duplicate sources are refused, a replacement keeps the earlier source as history and nothing is deleted. No AI |
| `uvle collection status\|plan\|coverage -w <ws> COL` | Entries and events, incremental progress and remaining-call estimate, coverage ledger summary. Read-only (`plan` writes only its cache) |
| `uvle collection refresh -w <ws> COL` · `depth … COL LEVEL [--entry E]` · `accept … COL ENTRY --yes` | Sync the review queue, chunk plans and ledger; set the requested depth (levels 2–3 are reported unavailable); record **your** acceptance of a technically learned episode. No AI |
| `uvle session create -w <ws> COL --calls N [--retries N] [--reinspection-calls N] [--wall-minutes M] [--disk-mb M] [--token-policy report_only\|estimated_limit --token-limit output_tokens=N …] [--operations …] [--entries …] [--expires-hours H]` | Draft a session manifest (PLANNED). It authorises nothing |
| `uvle session approve -w <ws> SES-… --yes` | Your authorisation of that exact manifest |
| `uvle session run\|resume -w <ws> SES-… --yes` · `… --dry-run` | Run sequentially within the approved budgets; every run or resume needs a renewed `--yes`. `--dry-run` starts no process |
| `uvle session status\|list -w <ws> [SES-…]` | Budgets by category (approved, reserved, attempted, completed, failed, unknown, released), events, approvals. Read-only. The remaining subscription quota is not visible to UVLE |
| `uvle session cancel\|extend\|recover -w <ws> SES-… … --yes` | Cancel; add budget or time as a new manifest revision; decide an invocation whose outcome is unknown (`--decision retry_task\|skip_task`) |
| `uvle review list\|show -w <ws> …` · `uvle review decide -w <ws> ITEM DECISION --note N --yes` | Review queue (blocking and non-blocking items, append-only history). Decisions are yours; blocking items are cleared only by the real action |

V0.4 / V0.4.1 local ingestion, global knowledge and Agent Skills (ADR-033–039; the provisional pathway of ADR-039 is active since 2026-12-31, only in marked copies;
none of these commands makes a model call). Step by step on Windows: [docs/QUICKSTART_WINDOWS.md](docs/QUICKSTART_WINDOWS.md).

| Command | Purpose |
|---|---|
| `uvle collection scan -w <ws> --path <folder> [--overrides f.json] [--no-probe]` | Recursive discovery and pairing; writes a scan manifest `SCN-…`. Registers nothing; never follows links or junctions; refuses drive roots and the home folder |
| `uvle collection import -w <ws> --scan SCN-… [--collection NAME] [--yes]` | Preview, then register the reviewed pairs as one collection (no video copies; ambiguous pairs are left for you) |
| `uvle collection prepare\|inventory\|rescan -w <ws> COL` | Deterministic preprocessing; files, gaps and states; detect new, changed, moved, missing and duplicate files (`rescan` stores only a scan manifest) |
| `uvle collection changes -w <ws> COL` · `uvle collection apply-changes -w <ws> TOKEN… --yes` | Strictly read-only list of edited subtitles and the revision each would become; register exactly the contents you choose as RAW (ADR-038) |
| `uvle collection caption-review -w <ws> COL [--entries …] [--asr off\|auto\|always] [--cached-only]` · `caption-report` | Compare each cue with the visible captions of retained frames (Windows OCR, offline) and optionally local Whisper; cached and resumable; changes no transcript and no state (ADR-038) |
| `uvle collection caption-candidates -w <ws> COL [--entries …]` | Separate, unverified candidate SRT files and diffs in the private reports folder; your files are never written |
| `uvle collection reconcile -w <ws> COL [--entries …]` · `evidence-status` · `declare-origin … --yes` | Separate machine-reconciled transcripts with a reason and evidence per change (never a revision, never verified); machine and human state side by side; record how the subtitles were made (ADR-039) |
| `uvle collection transcripts -w <ws> COL` · `uvle collection transcript-verify -w <ws> TOKEN… --note N --yes` | Revisions awaiting your verification; verify exactly the revisions you reviewed (`SRC-…@rev:sha`) |
| `uvle collection transcript-review -w <ws> COL [--order priority\|position]` · `uvle collection review-sheets -w <ws> COL [--entries …]` | Collection transcript statistics, deterministic findings and a review priority queue; static local HTML review sheets (video, cues, findings). Verifies nothing |
| `uvle transcript assess -w <ws> -e EP` · `uvle transcript cue-review -w <ws> -e EP --cues 3-7 --decision checked_ok\|needs_correction\|uncertain\|cleared [--note N] --yes` | Findings for one revision; your cue-level decisions, bound to the exact cue content (never transferred to an edited revision; never a verification) |
| `uvle collection verify-manifest -w <ws> COL [--entries …]` · `uvle collection transcript-verify -w <ws> --manifest F --note N --yes` | Bulk verification of exactly the revisions you kept in the manifest (full sha256 checked) |
| `uvle knowledge build -w <ws> [--collection COL]` · `search` · `relations` · `index-status` | Incremental cross-episode index (SQLite, FTS5 when available); roles authoritative / clarification-only / excluded |
| `uvle knowledge claims -w <ws> COL [--entries …]` · `claim-decide KNW-… DECISION --note N --yes` | Claim-level review: each record with its video times, frames, captions, open differences and limits. A decision covers one record and verifies no transcript (ADR-039) |
| `uvle knowledge relation-decide -w <ws> REL confirm\|reject --note N --yes` · `uvle knowledge relate … --yes` | Your decisions on relationship candidates (never merged or resolved automatically) |
| `uvle skill compile -w <ws> COL [--spec f.json]` · `list` · `inspect` · `validate` | Deterministic Skill packages from authoritative knowledge; immutable versions; structural gates |
| `uvle skill review\|release\|withdraw -w <ws> NAME --version N --note N --yes` | Your status decisions (never automatic) |
| `uvle skill export -w <ws> NAME [--version N] [--to DIR] [--zip] [--allow-draft]` | Local folder or ZIP copy; never installed into an agent or uploaded |
| `uvle workflow status\|advance -w <ws> COL` | Next step and exact command; run every due deterministic step (never starts a session) |
| `uvle workspace promote PILOT --into TARGET [--yes]` | Learning promotion: check, then replace a target with its isolated pilot copy (old target archived). Refuses unless every affected episode is learned and all records and outputs are consistent (ADR-041) |
| `uvle workspace technical-transfer PILOT --into TARGET [--yes]` | Same integrity checks, but keeps unfinished checkpoints and lists what is unfinished. Marks nothing as learned, accepted, reviewed or eligible for a Skill |
| `uvle workspace promotion-recover [TX] [--yes]` · `--keep-current --note N --yes` | After an interrupted replacement: show the plan, then finish or undo it. Deletes nothing; an unclear state is left to you (`--keep-current` records your decision and moves nothing) |
| `python -m uvle.util.distribution [--staged]` | Check the files Git would publish for private kinds (ADR-041). Read-only |

Typical V0.3 flow after correcting a subtitle yourself:

```powershell
python -m uvle transcript refresh -w lion-capital          # new revision (RAW); dependants marked stale
python -m uvle preprocess -w lion-capital                  # alignment rebuilt; visual evidence reused
python -m uvle transcript compare -w lion-capital
python -m uvle transcript verify -w lion-capital --revision 2 --yes --note "checked against the video"
python -m uvle learn plan -w lion-capital --domain trading # how many calls remain
python -m uvle learn run -w lion-capital --domain trading --max-calls 12 --yes
python -m uvle report episode -w lion-capital --domain trading
```

Exit codes: 0 ok · 1 failure · 2 usage or validation error · 3 paused (usage limit or resources) · 4 refused by
policy · 130 interrupted.

## Layout

```
src/uvle/            core/ (records + interfaces), config/, diagnostics/, one package per pipeline component,
                     domains/trading/ (interfaces only, no order execution)
tests/               unittest suite (stdlib only)
schemas/             generated JSON Schema for uvle.toml
docs/                audit, architecture, security, roadmap, acceptance criteria, dependency report, proposals, ADRs,
                     evidence manifest format, OCR evaluation, reports/ (acceptance, security tests, resource usage)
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
[V0.4 proposal](docs/V0_4_PROPOSAL.md) ·
[OCR evaluation](docs/OCR_EVALUATION.md) ·
[V0.3 acceptance](docs/reports/V0_3_ACCEPTANCE_REPORT.md) ·
[Evidence manifest](docs/EVIDENCE_MANIFEST.md) ·
[V0.2 acceptance](docs/reports/V0_2_ACCEPTANCE_REPORT.md) ·
[Security tests](docs/reports/SECURITY_TEST_REPORT.md) ·
[Resources](docs/reports/RESOURCE_USAGE_REPORT.md) ·
[Windows quick start](docs/QUICKSTART_WINDOWS.md) ·
[Local ASR feasibility](docs/TRANSCRIPT_ASR_FEASIBILITY.md) ·
[V0.4 implementation](docs/reports/V0_4_IMPLEMENTATION_REPORT.md) ·
[Decisions](docs/adr/DECISIONS.md)

## Principles

* Evidence first: every claim cites timestamps, frames, or cues. Missing information is marked missing, never invented.
* "Supported by the video" ≠ "true". Trading strategies from videos are untested until backtested and paper-traded.
* All video, subtitle, OCR, and model content is untrusted data. Nothing extracted is executed.
* Originals are read-only. Private material stays local. The code (never workspaces, media, subtitles or `uvle.toml`) is
  tracked at the user's GitHub remote `origin`; pushes happen only when the user explicitly asks.
* Transcripts are corrected by people only. UVLE validates structure and reports suspected issues; it never rewrites,
  paraphrases, translates or silently corrects them, and learns only from a revision you verified.
