# Repository Audit — UVLE V0.1

Date: 2026-12-28 · Auditor: Claude Code (Opus 5.5), static review · Pins: [vendor/VENDOR_LOCK.json](../vendor/VENDOR_LOCK.json)

## Method and limits

* **Static review only.** No third-party dependency was installed and no third-party script, test,
  or build was executed. Each repository's own test suite therefore has **not** been run on this machine.
  Two Windows defects were confirmed by evaluating the exact regular expression and glob pattern in
  isolation (`python -I`), not by running the projects.
* Every Python source file of `video-to-skill` was read. For `Video2Knowledge`, the ingestion,
  visual-selection, alignment, schema, provider, and checkpoint code was read in full, and the synthesis,
  verification, and reporting modules were skimmed. For `anthropics/skills`, the spec, the template,
  the marketplace manifest, and `skill-creator` were read; other skills were surveyed by license and purpose.
* Classification: **ADOPT** (use as-is, ported into `src/uvle` with attribution), **ADAPT** (port and modify),
  **REIMPLEMENT** (keep the idea, write new code), **REFERENCE ONLY** (consult, no code), **REJECT**.
* Nothing in `vendor/` is imported at runtime. "Adopt" and "adapt" mean copying code into `src/uvle`
  with the upstream license notice kept in the file header.

## Summary

| Repository | Revision | License | Size | Verdict |
|---|---|---|---|---|
| AndersonPaulinoDev/video-to-skill | `ab8a63f` (v1.0.0, 2026-09-03, 13 commits) | MIT | ~1.7k LOC, 49 tests | **Primary design reference.** Zero runtime dependencies, no network or AI calls in the core, strong provenance discipline. Adapt the extraction, workspace, and evidence patterns. |
| Ghiathash/Video2Knowledge | `c48f03a` (unversioned, 5 commits on 2026-09-12) | MIT | ~7.4k LOC, 42 tests | **Idea mine only.** Gemini API is hard-wired for vision, synthesis, and verification. 12 unpinned dependencies, Streamlit and Docker, no prompt-injection handling. Adapt three algorithms (transcript-guided frames, hybrid alignment, numeric grounding). Reject the rest. |
| anthropics/skills | `719bc4d` (2026-12-22, 67 commits) | Apache-2.0 per skill | — | **Output-format authority.** Adopt the SKILL.md format and template. Reimplement the validator for Windows. Use the eval methodology as reference only. |

---

## 1. AndersonPaulinoDev/video-to-skill

### Profile

* **License:** MIT (© 2026 APDEV). It is duplicated as `LICENSE` and `LICENSE.md`. Copying and modification
  are permitted if the notice is kept.
* **Structure:** `video_to_skill/` holds the package (`ingest/`, `extract/`, `analyze/`, `generate/`, `evals/`,
  `workspace.py`, `course.py`, `lifecycle.py`, `redaction.py`). The repository also has `SKILL.md` (agent
  workflow), `references/` (contracts), `evals/fixtures/` (4 synthetic cases), and `tests/` (14 files).
* **History:** 13 commits. The CHANGELOG says "five earlier iterations were private". Single maintainer.
  The project is young and has no tags.
* **Python:** `>=3.10`. **Runtime dependencies: none.** Optional extras are `yt-dlp>=2025.1.1` and
  `faster-whisper>=1.1.0`, with lower bounds only. Dev extras are `pytest`, `ruff`.
* **External tools:** `ffmpeg`/`ffprobe` (required), `tesseract`, `whisper`, `yt-dlp` (optional).
* **API and auth:** none. The deterministic CLI makes no network or model calls. The AI agent (any host)
  does the semantic work by following `SKILL.md`. `agents/openai.yaml` targets ChatGPT/Codex surfaces.
  It is irrelevant here.
* **Tests:** 49 test functions cover sanitization, subtitles, visual detection, resume, course merge,
  lifecycle tampering, redaction, the validator, and evals. CI runs on **Ubuntu only**, with Python 3.11
  and real FFmpeg.

### Technical findings

| Area | Finding |
|---|---|
| Media extraction | `ffprobe` JSON probe. Audio is extracted as mono 16 kHz WAV. Frames come from one `ffmpeg -ss … -frames:v 1` per timestamp (fast input seeking). All calls use argument lists. **No timeouts** on any subprocess (ffmpeg, tesseract, whisper). |
| Visual sampling | Periodic timestamps are combined with **RGB** scene detection on 9×8 thumbnails streamed as rawvideo at ≤2 fps (bounded to ~7,200 thumbnails, so ~1.5 MB of memory). The detector compares against both the previous frame and the last anchor, which catches gradual drift. Down-sampling is even when over the cap. Dedup is a mean absolute RGB difference against all kept frames. **This suits chart videos: red/green candle state changes are isoluminant and luminance-only detectors miss them.** |
| Reinspection | `inspect-frame` and `inspect-window` (≤60 frames, ≤10 fps) check the source digest before extracting, then promote new frames into the same `FRM-###` namespace. |
| Transcript | Order: embedded/sidecar subtitles, then faster-whisper (`small`, **CPU int8 hard-coded**), then the whisper CLI. On failure it records a gap and sets status `partial` instead of fabricating. **Defects:** (1) the cue regex requires an hour field, so WebVTT cues written `MM:SS.mmm --> MM:SS.mmm` (valid per the spec) are **silently dropped**. This was confirmed by evaluating the regex. (2) The sidecar lookup uses `glob(f"{stem}*.vtt")`, so a filename with `[`/`]` (common in course downloads such as `Ep [01].mp4`) **fails to find its own subtitle**. This was confirmed with `PurePath.match`. Embedded subtitle streams are mentioned in the docs but not extracted in code. |
| Temporal alignment | None beyond timestamps on records. Frames and cues are not linked into segments. |
| Evidence provenance | Strong. It hashes the source media and every frame, uses prefixed IDs (`VID`, `FRM`, `USR`, `WEB`, `INF`), and validates `knowledge.json`/`research.json` so every record must cite known evidence IDs. It separates video, user, external, and inferred evidence. Research statuses are `confirmed/updated/conflicted/unverified/not-researched`. Sanitization strips control and bidi characters. It stores the absolute local path of the working media in the manifest, which is a privacy concern for any exported artifact. |
| Checkpoint/resume | SQLite (WAL) stage table plus an events log. Resume requires an identical source string, an identical configuration, and a matching media digest. Completed stages are reused and the failed stage reruns. `progress.json` mirrors the state, but the database is authoritative. **Pattern to adapt.** Granularity is per stage, not per item. |
| Multi-video | `course-analyze` runs isolated per-source workspaces and merges them with globally renumbered IDs. Failed sources are kept in a coverage record and block approval. Duplicate claims are matched by **exact normalized text only**. Distinct claims stay separate, but no actual contradiction detection exists. |
| Claims | `candidate_claims` keeps any cue matching a keyword regex (`is|are|will|must|should…`). This is very noisy and is only a seed for the agent. |
| Skill generation | `generate` validates contracts, renders `SKILL.md` and references, then writes a digest over the candidate. The lifecycle is `approve`, then `install`/`package`, with a local HMAC key. Redaction covers e-mail, US-style phone numbers, SSN, and explicit names. |
| Windows | Mostly portable (pathlib, list-argv subprocess). Issues: the two transcript defects above. `chmod(0o600)` on the approval key is effectively a no-op on NTFS, so the key is readable by anything running as the user. `SKILL.md` invokes `python3`. CI never runs on Windows. |
| Claude Code | `SKILL.md` is a valid Agent Skill (name/description frontmatter). It works as a Claude Code skill in agent-in-the-loop mode. It is not designed for unattended batches. |
| Security | Good intent. It rejects URL credentials, never executes extracted commands, refuses to overwrite non-empty outputs, and blocks symlinks in candidates. Gaps: no subprocess timeouts, the absolute path leak, the Windows key permissions, and `yt-dlp` invoked with `--write-auto-subs` across all languages (large downloads). |

### Component decisions

| Component | Decision | Reasoning |
|---|---|---|
| RGB thumbnail scene detection + anchor comparison (`extract/visual.py`) | **ADAPT** | Best algorithm of the three repos for this domain. It is colour-sensitive, memory-bounded, and needs no dependencies. Add subprocess timeouts, optional `-hwaccel`, configurable thumbnail size, and per-video caps from `uvle.toml`. |
| Near-duplicate suppression | **ADAPT** | Same signature, reused, no extra decode. Keep the O(n·k) comparison against kept frames. Add a sliding window option for long videos. |
| Bounded reinspection with digest check | **ADAPT** | Matches the "evidence-first, narrow investigation" principle. Becomes `VisualExtractor.reinspect`. |
| SRT/VTT parser | **REIMPLEMENT** | Fix the hour-less VTT cues, handle cue settings and NOTE/STYLE blocks, extract embedded subtitle streams via ffprobe/ffmpeg, and do literal (non-glob) sidecar matching. |
| ASR fallback | **REIMPLEMENT** | Must be configurable (device, model, compute type) for the 6 GB GPU, run in a subprocess with a timeout, and label confidence. The dependency needs approval. |
| Tesseract OCR | **REIMPLEMENT** (deferred) | Add a timeout and language selection. Optional; Tesseract is not installed. |
| `sanitize_text` | **ADOPT** | Correct and minimal (control and bidi removal). Port with attribution. |
| `sha256_file`, digest-bound artifacts | **ADOPT** | Trivial and correct. |
| SQLite stage workspace + resume integrity checks | **ADAPT** | Extend to per-item tasks (per frame batch, per AI call), an AI-call ledger, and a paused state for usage limits. |
| Evidence ID scheme + knowledge/research input validation | **ADAPT** | Basis for `uvle.core.models` (`CUE/FRM/OCR/USR/EXT/INF/CLM`). The UVLE version adds `Origin` and `ValidationStatus`, and makes contradictions explicit. |
| Keyword candidate claims | **REJECT** | Too noisy. Replaced by schema-constrained AI extraction plus deterministic validation. |
| Course inventory + coverage reporting | **ADAPT** | Failed-source disclosure is essential. Keep the coverage record. |
| Exact-text claim merge | **REFERENCE ONLY** | Insufficient for cross-episode integration. UVLE needs semantic linking with preserved contradictions. |
| Candidate digest + HMAC approval + confined install | **ADAPT** (V0.4) | Good tamper evidence. On Windows, protect the key with an NTFS ACL (`icacls`) or DPAPI. Single-user, so keep it simple. |
| PII redaction | **ADAPT** | US-centric patterns. Extend for the formats actually present in the material. Applies to compiled outputs only. |
| Synthetic eval fixtures (ffmpeg `lavfi` + authored SRT) | **ADAPT** | Lets tests exercise real FFmpeg without private videos. |
| `yt-dlp` acquisition | **REFERENCE ONLY** | Out of scope until remote sources are approved. The design (no playlists by default, no credentials) carries over. |
| `agents/openai.yaml` | **REJECT** | Irrelevant to Claude Code. |

---

## 2. Ghiathash/Video2Knowledge

### Profile

* **License:** MIT (© 2026 Video2Knowledge contributors).
* **Structure:** `main.py` (976-line staged pipeline), `src/` (ingestion, preprocessing, transcription,
  segmentation, visuals, alignment, synthesis, verification, reporting, providers), `ui/` (Streamlit),
  Dockerfile + compose (CPU/GPU), `tests/`.
* **History:** 5 commits, all on 2026-09-12 ("Complete MVP", then a provider/UI redesign, then URL ingestion).
  Young and unstable.
* **Python:** 3.11 (Docker/CI). `requirements.txt` lists **12 packages with no versions pinned**: pytest,
  faster-whisper, opencv-python, numpy, scikit-learn, google-genai, pydantic, python-dotenv, reportlab,
  Pillow, streamlit, yt-dlp.
* **API and auth:** `src/visuals/vlm_analyzer.py`, `src/synthesis/synthesizer.py`, and
  `src/verification/faithfulness.py` import `google.genai` directly and **require `GEMINI_API_KEY`**.
  Provider classes for OpenAI-compatible endpoints and Ollama exist, but the synthesis and verification
  modules reviewed are Gemini-bound. This conflicts with the "no additional paid AI API" requirement.
  Secrets come from `.env` via `python-dotenv`.
* **Tests:** 42 functions covering ingestion, preprocessing, providers, segmentation, transcription,
  URL validation, and UI import. **There are no tests for visual selection, alignment, synthesis,
  verification, or reporting**, the components most relevant to UVLE. CI is Ubuntu-only and includes a Docker build.

### Technical findings

| Area | Finding |
|---|---|
| Media extraction | FFmpeg for audio. OpenCV `VideoCapture` for frames. |
| Visual sampling | Scene detection **decodes every frame** with OpenCV (`capture.read()` in a loop, skipping by modulo), which is slow for long videos. It works on **grayscale** 320×180, so it misses colour-only changes. A min-gap of 2 s and a threshold of 0.10 apply. **Transcript-guided candidates:** frames are grabbed at the midpoint of cues mentioning `chart, graph, table, slide, diagram, screen…`. This is a good idea and directly useful for trading ("this chart", "look at this candle"). **Fusion** merges scene and transcript candidates within ±2 s, preferring the scene frame and keeping the cue text as evidence. **Ranking** scores visual richness (contrast + Canny edge density) and filters blank frames. Dedup is O(n²) with a re-read from disk per comparison. |
| Transcript | faster-whisper with a configurable model/device/compute type (`LOCAL_ASR_*`). It records language probability. |
| Temporal alignment | `align_visuals_to_sections`: a visual inside one section is assigned temporally. Near a boundary (±5 s) it is scored 0.8·TF-IDF similarity (visual description vs section text) plus 0.2·temporal proximity. **A sound design for the "slide changes slightly before the speaker" problem.** It depends on scikit-learn and on VLM descriptions. |
| Segmentation | TF-IDF similarity across cue boundaries plus English transition phrases (`"moving on"`, `"next"`…). English-only. |
| Evidence provenance | Report sections carry start/end and visual timestamps. **There are no per-claim evidence IDs** and no frame hashes. |
| Verification | **Numeric grounding check**: every number in generated text (normalized, including number words and k/m/b/% suffixes) must appear in the trusted source text, or the section is rejected. **Highly relevant to trading**, where hallucinated prices and percentages are the main hazard. The LLM faithfulness check itself runs on Gemini. |
| Checkpoint/resume | Per-stage file reuse: `if _valid_json(path): reuse`. **There is no fingerprint of source or settings, so stale artifacts are silently reused after a configuration change.** Synthesis and verification use a section-level fingerprint checkpoint, which is better. |
| Multi-video | None. |
| Skill generation | None. The output is a PDF knowledge report (reportlab). |
| Prompt injection | **None.** Transcript and OCR text are interpolated into model prompts with no untrusted-data framing. |
| URL ingestion | Good SSRF guard: it resolves the host and rejects non-global IPs and localhost. There is a residual DNS-rebinding window because yt-dlp resolves the host again. `restrictfilenames`, no playlists. |
| Windows | Python code is portable. Docker/compose and the Streamlit server are out of scope. The `.env` workflow encourages keys on disk. |
| Claude Code | No integration. |
| Security | Unpinned dependencies (supply-chain drift), API keys in `.env`, Streamlit binding `0.0.0.0` in Docker, no prompt-injection handling, stale-checkpoint reuse. |

### Component decisions

| Component | Decision | Reasoning |
|---|---|---|
| Transcript-guided frame candidates | **ADAPT** | Cheap, high-value signal. Make the cue lexicon pluggable per domain (trading adds candle, support, resistance, breakout, timeframe…) and multilingual. Reimplement with FFmpeg seeking instead of OpenCV. |
| Candidate fusion (± tolerance, source tags) | **ADAPT** | Keep the `sources=[scene_change, transcript_cue, periodic]` provenance tags on each frame. |
| Hybrid temporal/semantic boundary alignment | **ADAPT** | Adopt the decision rule (temporal inside a section, scored only near boundaries). Replace sklearn TF-IDF with a small stdlib TF-IDF or let the scored alignment be a Claude task with cited IDs. Defer to V0.3. |
| Numeric grounding validator | **ADAPT** | Port into `uvle.validation` as a deterministic gate. Extend for prices with many decimals, ranges, and percent/pip/point units. |
| Visual richness ranking (contrast + edges) | **REFERENCE ONLY** | Useful to drop blank or talking-head frames, but needs OpenCV/numpy. Revisit in V0.3 if the frame budget is tight. FFmpeg `signalstats`/`edgedetect` may substitute. |
| Grayscale OpenCV scene detector, O(n²) dedup | **REJECT** | Inferior to the RGB thumbnail stream (decodes every frame, colour-blind). |
| TF-IDF + English transition-phrase segmentation | **REFERENCE ONLY** | Language-bound heuristic. |
| Gemini VLM, synthesis, faithfulness verification | **REJECT** | Requires a paid API key. UVLE routes AI through Claude Code only. |
| OpenAI-compatible / Ollama providers | **REJECT** (V0.1) | Out of scope. A local VLM may be reconsidered later as an optional offline path. |
| File-existence checkpoint reuse | **REJECT** | Unsafe. UVLE fingerprints inputs and settings (video-to-skill pattern). |
| Section-level fingerprint checkpoint (verification) | **REFERENCE ONLY** | Confirms per-item checkpointing for AI stages. |
| Public-URL SSRF guard | **ADAPT** (deferred) | Use if `sources.allow_remote_urls` is ever enabled. |
| Streamlit UI, Docker, compose, reportlab PDF | **REJECT** | No servers or containers. Markdown output. |
| `hardware.py` (nvidia-smi probe with timeout) | **REFERENCE ONLY** | Equivalent logic was written in `uvle doctor`. |

---

## 3. anthropics/skills

### Profile

* **License:** each skill ships `LICENSE.txt` (Apache-2.0), including docx/pdf/pptx/xlsx per the current
  README. **`skills/doc-coauthoring` has no license file.** Treat it as unlicensed and do not copy from it.
  `THIRD_PARTY_NOTICES.md` (46 KB) lists bundled third-party material.
* **Structure:** `skills/<name>/SKILL.md` plus scripts, references, and assets. `spec/agent-skills-spec.md` is now
  only a pointer to <https://agentskills.io/specification>. `template/SKILL.md`. `.claude-plugin/marketplace.json`
  defines two plugins (`document-skills`, `example-skills`).
* **History:** 67 commits, actively maintained by Anthropic staff. Last change 2026-12-22.
* **Dependencies:** per skill. `skill-creator/scripts` needs **PyYAML**. Eval scripts call the `claude` CLI.
* **API and auth:** skills themselves need nothing. `skill-creator/scripts/run_eval.py` runs `claude -p`
  with the user's own login, which counts against subscription limits.

### Technical findings

| Area | Finding |
|---|---|
| Skill format | YAML frontmatter. Allowed keys per `quick_validate.py`: `name`, `description`, `license`, `allowed-tools`, `metadata`, `compatibility`. `name` is kebab-case and ≤64 characters. `description` is ≤1024 characters with no `<`/`>`. `compatibility` is ≤500 characters. The body is Markdown, kept small, and links to `references/` for progressive disclosure. |
| Validator on Windows | `quick_validate.py` uses `read_text()` with **no encoding**, so a UTF-8 SKILL.md with non-ASCII characters fails or garbles under cp1252. Its regex `^---\n(.*?)\n---` **does not match CRLF files**, which Git for Windows may produce. |
| Eval runner on Windows | `run_eval.py` uses `select.select()` on a subprocess pipe. On Windows `select` supports sockets only, so **the runner cannot work on Windows as written**. It also runs evals in a `ProcessPoolExecutor`, which conflicts with sequential, usage-limited operation. It creates temporary files in `.claude/commands/` of the project to make the skill discoverable. |
| Methodology | `skill-creator` evaluates trigger accuracy (should/should-not-trigger queries) and output quality (grader, comparator, and analyzer agent prompts; JSON schemas in `references/schemas.md`; benchmark aggregation with variance). Good model for UVLE practical evaluation. |
| Packaging | `package_skill.py` zips a validated skill. `marketplace.json` shows how to expose local skills as a Claude Code plugin. |

### Component decisions

| Component | Decision | Reasoning |
|---|---|---|
| SKILL.md format and `template/SKILL.md` | **ADOPT** | The compile target for `uvle.skills`. It is the native Claude Code format. |
| `quick_validate.py` rules | **REIMPLEMENT** | Same rules, stdlib only (constrained frontmatter parser, no PyYAML), explicit UTF-8, CRLF-tolerant. |
| Eval methodology (trigger evals, grader/comparator prompts, `references/schemas.md`) | **ADAPT** | Basis of `uvle.evaluation`. Adapt the schemas to "apply skill to unseen practical case" scoring with evidence citations. |
| `run_eval.py` / `run_loop.py` | **REFERENCE ONLY** | Not Windows-compatible, parallel by design, and writes into `.claude/commands/`. UVLE writes its own sequential runner on the `uvle.ai` adapter. |
| `package_skill.py`, `marketplace.json` | **REFERENCE ONLY** | For optional local plugin packaging in V0.4+. |
| `claude-api` skill | **REFERENCE ONLY** | Documents the API. UVLE deliberately does not use API billing. |
| Document skills (docx/pdf/pptx/xlsx), creative and enterprise skills | **REJECT** | Out of scope. |
| `doc-coauthoring` | **REJECT** | No license file. |

---

## Cross-cutting conclusions

1. **No repository is adopted wholesale.** video-to-skill is closest, but it is a single-pass,
   agent-in-the-loop tool. UVLE needs a persistent knowledge repository, cross-episode integration,
   unattended-capable AI stages, and practical evaluation, none of which exist in any of the three.
2. **Dependency posture:** UVLE V0.1 and V0.2 run on the standard library plus FFmpeg. Optional dependencies
   (faster-whisper, Tesseract, numpy/OpenCV) are gated behind approval and recorded in
   [DEPENDENCY_REPORT.md](DEPENDENCY_REPORT.md).
3. **Prompt injection** is unaddressed in Video2Knowledge and handled by policy (not mechanism) in
   video-to-skill. UVLE adds mechanism: untrusted-content framing, no tool permissions for extraction calls,
   and schema-validated outputs. See [SECURITY_AND_PRIVACY.md](SECURITY_AND_PRIVACY.md).
4. **Windows** is untested upstream for all three. Four concrete defects were identified (VTT hour-less cues,
   glob brackets, validator encoding/CRLF, `select` on pipes). UVLE's tests run on Windows.

## Re-audit triggers

Update a pin only after reviewing `git log <old>..<new>` and the diff of any component marked ADOPT or ADAPT.
`uvle doctor` warns when a checkout's HEAD differs from the lock or its tree is modified.
