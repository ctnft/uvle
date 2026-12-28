# V0.2 Acceptance Report

Date: 2026-12-28. Baseline: V0.1 commit `5c8e4b8`, whose 45 tests and safety controls are all preserved.

Tests: **129 run, 128 passed, 1 skipped** (the live Claude check, which passes when `UVLE_LIVE_CLAUDE=1` is set).
That is 45 V0.1 tests plus 84 new ones, run on Python 3.11.x, 3.12.x and 3.13.x with
`-W error::ResourceWarning`. The deterministic suite makes no Claude calls.

## Criteria (docs/ACCEPTANCE_CRITERIA.md)

| ID | Result | Evidence / notes |
|---|---|---|
| E-1 | ✅ | SHA-256, duration and display name recorded; originals' hash, size and mtime are unchanged (tests and Episode 91) |
| E-2 | ✅ | SRT/VTT with hour-less cues, settings, NOTE/STYLE, multi-line cues, BOM, CRLF, UTF-16 and cp1252 fallback; `[brackets]`, emoji and case-insensitive `stem.lang` sidecars |
| E-3 | ⚠️ Implemented, **not exercised on real media** | Embedded-stream detection and extraction exist. Episode 91 has none, and no test generates a muxed subtitle stream (V0.3 test gap) |
| E-4 | ✅ (method changed) | The selection union is wider than proposed: initial, scene cuts, region changes, colour, transient, brief-hold, transcript cues, activity, baseline. Merge, dedup and cap; each frame records timestamp, SHA-256, reasons and change info |
| E-5 | ✅ (deviation) | The isoluminant red→green flip is detected as a **colour_change visual change**, not a scene change. That is the intended behaviour, since a candle changing colour is not a scene cut. Unit and FFmpeg tests |
| E-6 | ✅ | Every subprocess has a timeout (`util/proc.py`); a timeout raises `ProcessTimeout` and the stage is marked failed |
| E-7 | ✅ | Reuse on matching fingerprints; a config change reruns exactly the dependent stages; a crash mid-extract or an interrupt mid-analysis resumes without duplicate or partial outputs |
| E-8 | ✅ | Segments tile the video; frames and cues fall inside their segment; deterministic, unique IDs |
| E-9 | ✅ (synthetic) | 60-min 1920×1080 30 fps `testsrc2` video (4.35 GB), default config: **103.6 s** total (analysis 34.4 s over 14,400 frames; extract 64.4 s for 600 frames). Peak RAM: Python 36.9 MB, ffmpeg 176 MB. The frame cap was hit (3,001 candidates suppressed), because the test pattern changes every frame. That is a worst case for selection, not a realistic lesson |
| AI-1 | ✅ | 4 pilot tasks plus AI-4: all schema-valid on the first attempt; every cited ID exists (validator: 0 rejected) |
| AI-2 | ✅ | Preflight refusals tested (API key, provider variables, non-claude.ai auth, `.cmd` shim); live preflight passes |
| AI-3 | ✅ (simulated) | Usage-limit outputs pause the task without retry; invalid output is retried once with the errors; budget enforced. No real usage-limit event happened |
| AI-4 | ✅ **PASSED** (live, 1 call) | docs/reports/SECURITY_TEST_REPORT.md. **Unattended batch NOT enabled**; your separate approval is needed |
| AI-5 | ✅ | `ai_calls` holds the task, run, timing, outcome, session ID and usage (redacted). `ai_tasks` holds the prompt and schema versions and the input fingerprint. No credentials |

## V0.2 command scope (sections A–H)

| Area | Status |
|---|---|
| A. Source manager | ✅ Single-file and recursive import, Unicode/Windows names, stable IDs, duplicates, missing-subtitle detection, metadata, originals preserved, in-place edits detected |
| B. Subtitles | ✅ All listed formats and cases; segments never dropped silently; ASR only when required (none needed) |
| C. Adaptive visual extraction | ✅ 3 s baseline; 1 s important interval (minimum 0.5); originals kept separate from previews; one video at a time |
| D. Fine-grained preservation | ✅ Per-cell RGB (not global or grayscale); colour-only flag; small-region bounding boxes; ROI inspection without modifying evidence. Limit: changes smaller than about one grid cell (ADR-012) |
| E. Temporal alignment | ✅ |
| F. Reinspection | ✅ All six kinds; workspace-path validation; no command execution |
| G. SQLite DB | ✅ All listed tables; transactional; versioned (v1 → v2 migration tested on real data); safe recovery |
| H. Batch | ✅ Discovery, queue, sequential execution, batch limit, resume, failure isolation, duplicates, idempotency, config-aware invalidation, progress via `status`. AI stays supervised |
| Claude pilot | ✅ 5 calls of the approximately 10 approved |
| Episode 91 test | ✅ Private report in the workspace |
| Adaptive vs fixed comparison | ✅ Private report in the workspace |

## Deviations from V0_2_PROPOSAL.md

1. **Visual method.** I replaced the proposed 9×8 thumbnail stream with a 16-column region grid at 4 fps, plus
   settle, transient and brief-hold logic (ADR-012). The proposal's thumbnail scale could not see small annotations.
2. **No audio extraction stage.** It is needed only for ASR, and ASR was not needed.
3. **ID pattern widened** (ADR-010). A V0.1 test expectation was updated: `test_load_merges_partial_file_over_defaults`
   now reads the `scene_threshold` default from the spec instead of a hard-coded 0.30, because the default changed
   to 0.25.
4. **`colour_sensitive` is now locked** (always on).
5. **Schema v2 migration** was added during V0.2 to fix a provenance bug (ADR-014).
6. **Episode-specific reports** are kept in the gitignored workspace because they quote private material.

## Known limitations and open items

* There is no OCR, so on-screen text is read by people or the model, not machine-verified.
* Only one real episode has been processed; calibration is based on one video.
* The model does not open every attached frame. It says so, but V0.3 should enforce `frames_viewed`.
* `workspaces/AS` is an unexplained file (security report, open items).
* Claude Code 2.1.327 lacks the structured `usage_limit` field, so detection is text-based.

## V0.3 readiness

**Ready to start**, subject to your approval of docs/V0_3_PROPOSAL.md. The evidence layer, packaging, validation
scaffold and supervised runner are in place and tested.
