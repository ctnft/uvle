# UVLE V0.4 / V0.4.1 implementation report

**Status: IMPLEMENTED AND DETERMINISTICALLY TESTED. DIRECTION APPROVED BY THE OWNER (2026-12-31). NO LIVE CALLS MADE.**
Date: 2026-12-30, updated 2026-12-31. Decisions: ADR-033 (ingestion), ADR-034 (global index), ADR-035 (Skills
compiler), ADR-036 (promotion, workflow) and ADR-037 (assisted transcript review), direction approved by the owner. This report quotes no private content.

## Scope delivered

| Area | Modules | Commands |
|---|---|---|
| Local folder ingestion | `library/scan.py`, `library/importer.py` | `collection scan / import / prepare / inventory / transcripts / transcript-verify / rescan` |
| Global knowledge (V0.4) | `kb/index.py`, migration 8 | `knowledge build / search / relations / relation-decide / relate / index-status` |
| Agent Skills (V0.4.1) | `skills/compiler.py`, `skills/gates.py` | `skill compile / list / inspect / validate / review / release / withdraw / export` |
| Integrated workflow | `workflow.py`, `collection/sync.py` | `workflow status / advance` |
| Assisted transcript review | `transcript/assess.py`, `transcript/review_sheet.py`, `library/transcript_review.py`, migration 9 | `transcript assess / cue-review`, `collection transcript-review / review-sheets / verify-manifest`, `collection transcript-verify --manifest` |
| Pilot promotion | `library/promote.py`, clone baseline in `learning/experiment.py` | `workspace promote` |

Schema 9 (migrations 8 and 9, additive; a backup is taken before migrating). No new dependencies. No AI path was added:
every new command is deterministic.

## Tests

`python -W error::ResourceWarning -m unittest discover -s tests -t .`: **380 tests OK (1 skipped)** on Python 3.11,
3.12 and 3.13. New suites:

- `tests/test_v04_library.py` (18): numbering; recursive and Unicode discovery; skipping workspaces and links;
  unsafe roots; pairing priority and ambiguity; shared numbers never merged; overrides and manifest integrity; the
  hash cache; originals untouched; preview then confirmed import; RAW transcripts; no video copies; idempotence;
  refusal of files changed since the scan; bulk verification of exact tokens only; rescan diff; prepare pausing a
  missing source with zero AI calls; demotion on a duration mismatch.
- `tests/test_v04_skills.py` (21): roles (flagged → clarification only; rejected and reject_operational →
  excluded and not retrievable); unlearned episodes are never authoritative; incremental rebuild and events;
  relation candidates are never merged, decisions need `--yes` and become stale; numeric contradiction candidates;
  package structure and provenance; excluded and flagged knowledge never becomes an instruction; partial-collection
  disclosure; unchanged recompile and version 2 changelog with version 1 intact; unanchored numbers are not
  parameters; injection quarantine; topic specs; review, release and export by the owner only, with ZIP export and
  no overwrite; stale or modified builds refused; gates catching leaks, links and paths; the workflow makes no
  model call and starts no session; promotion keeps calls uncounted twice and creates no acceptance, and refuses a
  target changed since the copy.

`uvle doctor`: 17 ok, 0 warnings, 0 failures.

## Deterministic draft demo (EP91, isolated copy)

`workspace clone lion-capital lion-capital-v04-demo` (the source is read through a read-only connection; its
database and files were unchanged afterwards except the SQLite `-shm` timestamp). Then `collection create`,
`collection add` and `workflow advance`, with no model call:

- index: 38 records (34 authoritative, 3 clarification only, 1 excluded); FTS5 available; source-stated relations
  (defines, depends_on) and introduction candidates;
- Skill `lion-capital` v1: `source_grounded_draft`, gates passed, one warning (partial collection draft: 1 of 1
  registered episode, 90 numbering gaps); 14 files; `SKILL.md` 52 lines;
- export with `--allow-draft --zip` into the demo workspace's `exports/` (private, not in Git).

Timing on that workspace (whole CLI process, cold Python start): incremental `knowledge build` about 0.33 s,
unchanged `skill compile` about 0.31 s, `skill validate` about 0.36 s, `workflow status` about 0.28 s.

## Limitations

- Pairing has no content-based matching: identical stems, episode numbers or uniqueness only. Everything else is
  reported as ambiguous for the owner.
- Plain-text transcripts are reported as unsupported (no fabricated timing).
- Relations are lexical candidates (term overlap, numeric mismatch). Semantic relations need human decisions or a
  later AI-assisted stage, which is not implemented.
- A Skill built from one episode is a partial draft. Its quality depends on the learned records; nothing is
  externally verified or practically validated.
- Flagging or changing a record after learning makes that episode's records non-authoritative until it is
  re-validated or relearned (ADR-032 eligibility). This is intended.
- The live productive pilot (16 calls at most) has not run. Model provenance, invocation counts and the 14→9/10
  target are therefore not claimed.

## Fixes found during the first real collection import

- **One stalled file aborted the whole import.** An ffprobe call exceeded its 120 s timeout once; the same file
  then probed in 0.09 s. The importer now records such a file as refused and continues. Running the same import
  again registers only what is missing (tested).
- **A moved file was not relocated.** `source_files` is unique per (episode, kind, sha256), so the same content at a
  new path was silently ignored. The episode then looked unreachable, and a subtitle at a vanished path would have
  read as "changed on disk". When every recorded location of identical content is gone, the record now moves to
  the new path. Content identity, transcript revisions and stage fingerprints are unchanged (tested). The DB schema
  is unchanged.

## Assisted transcript review (2026-12-31)

Tests: `tests/test_v04_transcript_review.py` (10) covers the following.
- The rule set: structural and heuristic codes, determinism, the clean case, config-driven rules and the cache key.
- Cue specs.
- Assessment changes no state.
- Cue decisions need `--yes` and a note for `needs_correction`. They never verify, and an open correction blocks
  verification.
- An edited transcript starts without decisions, and the old revision is closed for review.
- The bulk manifest verifies only kept entries. It refuses tampered, foreign or unconfirmed use, and refuses
  stale entries.
- Review sheets are static, CSP-restricted, escaped, Unicode-path safe and remote-free.

`tests/test_v04_skills.py` adds tests for:
- human-reviewed knowledge marking;
- progressive learning: only verified entries are proposed for a session, the others stay queued and unlearned,
  and the Skill discloses them.

Collection-wide result on the real workspace (verification states unchanged: 87 RAW, 1 HUMAN_VERIFIED):

- 88 transcripts, 4 026 cues, 3.97 h span, 3.80 h of speech; all 88 structurally valid (no parse errors);
- concerns in 16 transcripts, as numbers of findings (episodes): repeated phrase 10 (9), inconsistent spelling 15
  (13), very long cue 4 (3), split number 3 (2), repeated cue 2 (1); numeric content (information only) 486 cues in
  87 transcripts;
- three subtitle files changed on disk after import (the owner was editing them). A `collection rescan` registered
  them as new RAW revisions; nothing was verified.

These are heuristics. A transcript without findings may still be wrong.

## Performance (real workspace, whole CLI process including Python start)

| Operation | Time |
|---|---|
| Scan of 176 files (88 videos with probe, 88 transcripts) | 3.9 s |
| Import, 88 videos (full hash, probe, subtitle revisions) | first attempt over 10 min, including one probe stalled for its full 120 s timeout; the rerun registered the 25 remaining files and skipped the rest |
| Preprocessing, 87 new episodes | 999 s (about 11.5 s per episode); repeat run with everything reused: no stage recomputed |
| Collection transcript assessment, 88 transcripts (cold, cache written) | 0.47 s; warm 0.28 s |
| Review sheets, 88 pages plus index | 0.35–0.40 s; 1.9 MB |
| `collection rescan` (no probe) | 1.7 s |
| Global index build plus compile via `workflow advance` (88 entries) | 8.3 s first, 4.7 s unchanged |
| `skill compile` (changed: sources only) | 0.46 s |
| Local ASR feasibility probe (not integrated) | 34.7 s for 160 s of audio, peak 1.65 GB, CPU |

Storage: workspace 1.8 GB for 88 episodes (no video copies). AI calls per completed episode: not measured yet (no
new live call; EP91's earlier run is the only data point).

## Caption-grounded review (ADR-038)

Deterministic comparison of each subtitle cue with the caption burned into the video. No model calls. Every
verification state is unchanged (87 RAW, 1 HUMAN_VERIFIED) and no subtitle file was written.

| Measure (88 episodes, 4 026 cues) | Result |
|---|---|
| Cues with a readable caption | 4 021 (3 without a caption, 2 unreadable) |
| Matching the caption (exact / formatting only) | 2 266 (771 / 1 495) |
| Close-spelling differences / technical terms | 952 / 162 |
| Numerical conflicts / uncertain numbers / semantic conflicts | 48 / 8 / 181 (before ADR-040: 36 / 0 / 197) |
| Unresolved, mostly because 18 episodes use condensed captions | 404 |
| Cues to check | 1 760 (44 %) |
| Frames read | 8 511 retained frames reused, 867 crops extracted (37.7 MB) |
| OCR time | about 6–10 s per episode, once; recomputing all 88 from the cache takes about 25 s |
| Local speech recognition (optional) | about 29 s per 160 s of audio, peak 1.7 GB; run on one episode only |

Quality checks on real content:

- In two pilot episodes, 46 of 49 flagged cues were true subtitle/caption differences; the 3 false alarms were fixed.
- A review of all 78 numerical conflicts found many that were notation only ("2R" and "dua R", "+100" and "plus
  seratus", "2 juta 500 ribu" and "Rp2.500.000"). After the narrow normalisation in `textnorm-v4`, 36 remained.
- Numerical integrity audit (ADR-040): 20 cues were newly classed as numerical. Four of them had been labelled a match;
  in all four the picture agrees with the transcript (two OCR misreadings, two merged neighbouring captions). The
  others had been shown as another kind of difference. No reconciled text changed.
- Not measured: how many errors the comparison misses. A cue that matches its caption may still differ from the
  speech, because a caption is not the audio.
