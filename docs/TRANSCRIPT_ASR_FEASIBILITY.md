# Local speech recognition as review evidence: feasibility (2026-12-31)

**Status: decided. The owner approved option A (the already installed openai-whisper) as optional comparison evidence
on 2026-12-31; see ADR-038. Nothing was installed or downloaded.** A machine transcript can only be *machine-generated evidence* for where a person should listen.
It never verifies a transcript (ADR-015, ADR-037).

## What is already on this machine

| Item | Found | Notes |
|---|---|---|
| openai-whisper 20250625 (MIT) | Python 3.12 only, installed by the user outside UVLE | Not a declared UVLE dependency; not importable from 3.11 or 3.13 |
| PyTorch 2.15.0 **CPU build** | Python 3.12 | `torch.cuda.is_available()` is False, so the RTX 4050 (6 GB) is unused |
| Whisper `small` model | `~/.cache/whisper/small.pt`, 461 MB | Already downloaded; no download was made |
| FFmpeg 9.1 `whisper` filter | built in | Needs a whisper.cpp GGML model file; none is present |
| faster-whisper, whisper.cpp CLI, WhisperX, Vosk | not installed | — |
| Hardware | i7-13650HX (20 threads), 19.7 GB RAM, RTX 4050 Laptop 6 GB | |

## Measurement (one 160 s Indonesian episode, offline, CPU)

A throw-away probe (scratchpad only, not in the repository) extracted 16 kHz mono audio with FFmpeg and ran
`whisper.transcribe(model="small", language="id", word_timestamps=True)`.

| Step | Result |
|---|---|
| Audio extraction | 0.2 s |
| Model load | 1.6–2.0 s |
| Transcription | 34.7–37.0 s (about 0.22× real time) |
| Peak working set | 1.65 GB |
| Collection estimate (3.97 h of transcripts) | about 53 min CPU, sequential |

Comparison with the existing subtitle, per cue (word tokens inside the cue's time range ±0.3 s): median agreement
0.875, mean 0.832; 3 of 41 cues below 0.6 and 10 below 0.8; 4 cues with a different set of numbers.

Inspection of those cues showed that almost every disagreement was a normalisation artefact, not a transcript
error:
- spelling variants of the same word;
- digits versus number words;
- decimals tokenised as "38 ,2";
- a web address spoken as words;
- words of the neighbouring cue that fall inside the time margin.

With normalisation (number words to digits, decimal joining, boundary tolerance), the comparison can rank cues for
listening. It cannot decide which side is right, so its findings would be `heuristic`.

## Options

| Option | Dependencies | GPU | Windows | Notes |
|---|---|---|---|---|
| A. openai-whisper, already installed (CPU) | openai-whisper, torch, numba, tiktoken (exact pins, report entry) | no (CPU torch) | yes | Works today on 3.12 only. About 0.22× real time on CPU. Must stay an optional subprocess so the stdlib core and 3.11/3.13 are unaffected |
| B. faster-whisper (CTranslate2) | faster-whisper, ctranslate2, av, tokenizers, huggingface-hub | yes with CUDA 12 cuBLAS/cuDNN | yes | Usually 2–4× faster than A on CPU and much faster on GPU. `small`/`medium` int8 fit 6 GB. New install and model download required |
| C. FFmpeg `whisper` filter (whisper.cpp) | none in Python; one GGML model file (`ggml-small.bin`, about 466 MB) | via the FFmpeg build's backend | yes | No Python dependency. Runs through the existing FFmpeg subprocess wrapper. Needs a model download and a check of this build's GPU support |
| D. Forced alignment (wav2vec2 / MMS) | torch, torchaudio, model | optional | yes | Aligns the existing text instead of re-transcribing. Weak at showing wrong words; mostly a timing check |

**Recommendation.** Option C if you approve downloading one model file: it adds no Python dependency and fits the
existing subprocess rules (argv list, timeout, UTF-8). Otherwise option A as an optional, separately launched
helper on Python 3.12, with exact pins in docs/DEPENDENCY_REPORT.md.

In both cases the design is the same:
- results stored as machine evidence per transcript revision;
- `asr_disagreement` findings in the `heuristic` category;
- no effect on verification state, learning eligibility or the transcript file.

## Decisions needed

1. Whether to integrate local ASR comparison at all.
2. Which option, and approval of the exact dependency or model download (location on D:).
3. Whether CPU-only is acceptable (about 53 min for the current collection) or GPU setup is wanted.
