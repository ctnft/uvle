# V0.2 Implementation Proposal — Evidence Extraction and Claude Code Spike

**Goal:** turn one real episode into a validated, hashed, timestamped evidence set (no AI), and prove one
Claude Code task end-to-end under the subscription with safe failure handling.

**Not in V0.2:** knowledge extraction at scale, the knowledge repository, cross-episode integration, skill
compilation, the trading domain.

## Decisions required from the operator before starting

1. **Sample material:** 1–3 episodes of the first trading course, with or without subtitles, placed outside
   the repo (e.g. `D:\UVLE-sources\`). Confirm you have the right to process them.
2. **ASR:** if the episodes have no subtitles, approve `faster-whisper` (pinned, installed into `.venv` on D:,
   `HF_HOME` on D:). Otherwise skip ASR in V0.2.
3. **AI spike budget:** about 10 `claude -p` calls on the Pro plan, attended.
4. **Optional:** update Claude Code to ≥ 2.1.348 for the structured `usage_limit.resets_at` signal.

## Work packages (in order)

| # | Package | Content | Tests |
|---|---|---|---|
| 1 | `uvle.orchestration.store` | SQLite project DB: `sources`, `stages`, `tasks`, `events`, `ai_calls`. Fingerprint helper (SHA-256 of canonical JSON of inputs, config subset, upstream hashes, code/prompt version). Crash recovery (`running` → `failed`). | Stage reuse/rerun on fingerprint change. Interrupted-run recovery. |
| 2 | `uvle.sources` | `uvle source add <path> --project <name>`: hash, probe, register, read-only. | Original bytes and mtime unchanged. Duplicate detection by hash. |
| 3 | `uvle.preprocess` | `ffprobe` JSON, audio extraction, thumbnail rawvideo stream (adapted from video-to-skill, MIT attribution). Timeouts and optional hwaccel. | Real FFmpeg on `lavfi` synthetic clips. Timeout path. |
| 4 | `uvle.transcript` | Subtitle parser rewrite (E-2), embedded stream extraction (E-3), sanitization (ported), optional ASR adapter behind config. | Fixture SRT/VTT edge cases. Bracketed filenames. |
| 5 | `uvle.visual` | RGB scene detection + anchor, periodic, transcript-cue candidates (pluggable lexicon; trading lexicon lives in the domain package and is injected by the CLI), fusion, dedup, cap, reinspection with digest check. | Isoluminant red↔green clip (E-5). Cap/even-downsample. Dedup. |
| 6 | `uvle.alignment` | Fixed-window segmentation snapped to cue boundaries (target 2–5 min), frames assigned by timestamp, boundary frames flagged for V0.3 scoring. | Bounds and uniqueness (E-8). |
| 7 | `uvle.ai` spike | `ClaudeCodeRunner(ModelRunner)`: preflight (doctor billing/auth checks), per-task directory, invocation contract from SYSTEM_ARCHITECTURE §5, JSON parse, `is_error` handling, schema validation (stdlib subset validator), retry policy, ledger. One task type: `segment_digest` (topics + key statements, each citing `CUE`/`FRM` IDs). | Fake-CLI tests for success, invalid JSON, usage-limit, timeout, API-key refusal. Live: AI-1 and AI-4 with the operator present. |
| 8 | CLI | `uvle project init`, `uvle source add`, `uvle extract <project> [--resume]`, `uvle status <project>`, `uvle ai spike <project> --segment N`. | CLI smoke tests. |

## Key design details

* **Thumbnail stream:** `ffmpeg -v error [-hwaccel X] -i src -map 0:v:0 -an -vf fps=F,scale=9:8 -pix_fmt rgb24 -f rawvideo -`
  with F = min(2, max(0.1, 7200/duration)). This is streamed and parsed incrementally, not buffered in full.
* **Frame extraction:** input-seeking `-ss T -i src -frames:v 1 -q:v 2`, scaled to ≤1280 px wide for Claude
  (bounds tokens), with an original-resolution copy only on reinspection.
* **Cue-guided candidates:** cue midpoint frames for cues matching the lexicon. Fused within ±2 s,
  keeping `selection_sources`.
* **Task sizing for AI:** one segment of ≤8 frames and ≤4k transcript tokens per call.
* **Schema validator:** a stdlib subset (type, required, properties, items, enum, pattern, min/max) covering
  only the constructs UVLE schemas use. It is tested against the task schemas.

## Risks

| Risk | Mitigation |
|---|---|
| `--restricted` + `--tools Read` may not allow image reading as expected | Spike first (package 7 before scale). Fallback: pass frames via `--add-dir` with Read only. Document actual behaviour. |
| Pro limits are small and shared with chat | Attended runs, a call budget, pause and resume. |
| RAM pressure (only 2 GB free observed) | Stream thumbnails, one FFmpeg at a time, measure RSS (E-9). |
| C: nearly full | All caches and venvs on D:. Doctor warns. |

## Estimated size

About 1,500–2,000 lines of code plus about 1,000 lines of tests. 8 packages, each independently testable.
