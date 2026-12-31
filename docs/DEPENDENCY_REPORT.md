# Dependency and Compatibility Report — UVLE V0.1

Measured 2026-12-28 on the target machine with `uvle doctor`. Re-run it to refresh.

## 1. Environment readiness

| Item | Found | Status | Notes |
|---|---|---|---|
| OS | Windows 11 Home 10.0.26300, AMD64 | ✅ | Target platform |
| CPU / RAM | i7-13650HX / 19.7 GB visible | ✅ | Only **2.1 GB was available** at measurement time. Close other apps before ASR. |
| GPU | RTX 4050 Laptop, 6141 MiB, driver 617.71 | ✅ | FFmpeg reports `cuda`, `d3d11va`, `qsv` hwaccels |
| Python | 3.13.17 default. 3.11, 3.12, 3.14 also installed (`py -0`) | ✅ | Tests pass on 3.11, 3.12, 3.13. 3.14 not tested. |
| pip / uv | pip 26.2.2, uv 0.11.18 | ✅ | No packages installed beyond pip |
| FFmpeg / FFprobe | 9.1 full build (gyan.dev) | ✅ | Required |
| Git | 2.56.1.windows.1 | ✅ | Local repo on branch `master`, no commits yet |
| SQLite | 3.50.4 (Python module) | ✅ | `sqlite3` CLI not on PATH (not needed) |
| Claude Code | 2.1.327, auth `claude.ai`, plan **Pro** | ✅ | No API-key variables set. Below 2.1.348 (no structured `usage_limit` field). |
| Node | 26.13.1 | — | Not used by UVLE |
| Disk D: | 609 GB free | ✅ | Workspace drive |
| Disk C: | **19 GB free (97% used)** | ⚠️ | Caches default to C:. Redirect `PIP_CACHE_DIR`, `UV_CACHE_DIR`, and `HF_HOME` to D: before installing ASR models. |
| Tesseract | not installed | optional | OCR |
| yt-dlp | not installed | optional | URL acquisition (disabled by config) |
| faster-whisper | not installed | optional | Local ASR for videos without subtitles |

## 2. UVLE dependencies

### Runtime (V0.1): none

Standard library only: `tomllib`, `sqlite3`, `json`, `argparse`, `subprocess`, `dataclasses`, `ctypes`.

### Development (V0.1): none

Tests use `unittest`: `python -m unittest discover -s tests -t .`

### Proposed for later versions (approval required, none installed)

| Package | Version pin (proposed) | Version | Purpose | Risk / notes |
|---|---|---|---|---|
| `faster-whisper` | exact pin at install time | V0.2 (optional) | Local ASR when no subtitles exist | Pulls `ctranslate2`, `onnxruntime`, `av`, `tokenizers`, `huggingface-hub` (~1 GB with models). CUDA needs cuBLAS/cuDNN for CUDA 12. `small`/`medium` int8 fits 6 GB VRAM. Models download from Hugging Face into `HF_HOME`, which must be on D:. |
| Tesseract OCR (binary) | 5.x installer (UB Mannheim) | V0.3 (optional) | OCR of slides/charts | External binary, not pip. Claude reading frames may make it unnecessary; measure first. |
| `pytest` | exact pin | optional dev | Nicer test runner | Not needed; unittest suffices. |
| `numpy` (+ `opencv-python-headless`) | exact pin | V0.3 (maybe) | Visual richness ranking | Only if the frame budget demands it. FFmpeg filters may substitute. |
| `yt-dlp` | exact pin | not planned | Public URL acquisition | Network egress, frequent releases, ToS considerations. Stays off. |

Rules: exact `==` pins, hashes recorded (`pip install --require-hashes` or `uv pip compile --generate-hashes`),
install into a project `.venv` on D:, and add an entry here before installing.

## 3. Upstream compatibility notes

| Repo | Windows status | Blocking issues for direct use |
|---|---|---|
| video-to-skill | Likely works for the basics, never CI-tested on Windows | VTT cues without hours dropped. `[`/`]` in filenames break subtitle lookup. Key file permissions. `python3` in SKILL.md. |
| Video2Knowledge | Python portable, Docker/Streamlit out of scope | Requires `GEMINI_API_KEY`. Unpinned dependencies. |
| anthropics/skills (`skill-creator`) | Validator and eval runner fail on Windows | `read_text()` without encoding (cp1252). CRLF frontmatter regex. `select()` on pipes. Needs PyYAML. |

## 4. Claude Code compatibility

Verified against official docs on 2026-12-28 (code.claude.com/docs: headless, legal-and-compliance, costs;
support article "Using Claude Code with your Pro or Max plan"):

* `claude -p` with `--output-format json` and `--json-schema` is supported. The result is in `structured_output`
  (check that it is present). `is_error=true` signals API errors, including rate limits, even when `subtype` is `"success"`.
* Subscription OAuth is intended for "ordinary use of Claude Code". An individual running the unmodified
  binary with their own subscription is permitted. Third parties must not collect or route subscription
  credentials. UVLE is a personal local tool that shells out to the unmodified binary, which falls within
  ordinary individual use. **Residual uncertainty:** the docs do not quantify how much scripted volume counts
  as "ordinary". UVLE therefore defaults to attended, budgeted runs (`ai.max_calls_per_run = 25`,
  `ai.unattended_batch = false`).
* Limits on Pro are a 5-hour session limit plus a weekly limit, **shared with claude.ai chat usage**.
* If `ANTHROPIC_API_KEY` is set, Claude Code uses it and bills the API. UVLE refuses to run in that case.
* `--bare` ignores the subscription login, so it is not used.
* Flags confirmed present in 2.1.327: `--json-schema`, `--output-format`, `--tools`, `--restricted`,
  `--strict-mcp-config`, `--permission-prompts`, `--no-session-persistence`, `--disable-slash-commands`, `--model`.
  **Not yet exercised.** The V0.2 spike must confirm real behaviour (especially `--restricted` + `--tools Read` reading images).

## V0.2 update (2026-12-28)

No dependencies were added in V0.2. The project still uses only the standard library plus external FFmpeg/FFprobe and the
Claude Code CLI 2.1.327 (native `.exe`). faster-whisper was **not** installed: the Episode 91 SRT is usable
(coverage 99.6%). OCR remains uninstalled; the V0.3 proposal asks for approval to *evaluate* candidates.

## V0.3 update (2026-12-28)

No dependencies were added in V0.3. The learning engine, schemas, validation, coverage and comprehension use only the
standard library. Learning calls use Claude Code's `--output-format stream-json --verbose`, a documented option of
the same CLI; nothing new was installed. OCR was evaluated without installing anything (docs/OCR_EVALUATION.md); any
install needs separate approval, an exact pin and an entry here.

## ADR-038 update (2026-12-31)

No Python dependency was added. Two optional tools that already exist on the machine can be called as subprocesses:

| Tool | Version | Licence | Use | Without it |
|---|---|---|---|---|
| Windows OCR (`Windows.Media.Ocr`) through Windows PowerShell 5.1 | part of Windows; the build is recorded with each reading | OS component | reads burned-in captions, offline | no caption evidence |
| openai-whisper with PyTorch (CPU) in a separate interpreter | 20250625 / 2.15.0 | MIT / BSD-3-Clause | comparison evidence, off unless `caption_review.asr_python` and `asr_model` are set | no audio comparison |

The Whisper model is a local file given by path; UVLE never downloads one.
