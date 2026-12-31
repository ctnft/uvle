# OCR Evaluation (V0.3) — evaluated, not installed

Date: 2026-12-28. Status: **no OCR engine installed.** Per the V0.3 command, an engine is recommended only if it
measurably improves on direct visual inspection. That has not been measured yet, so the result here is a shortlist and a
benchmark protocol (ADR-021).

**Source of the figures.** Sizes, versions and requirements below come from general knowledge of these projects, not from
downloads or measurements on this machine. Treat them as approximate. Re-check each one against the official release
page before any install request, and record the result in docs/DEPENDENCY_REPORT.md.

**Update 2026-12-31 (ADR-038).** The OCR engine built into Windows is now used for burned-in *captions* only (large,
high-contrast text). Chart labels remain out of scope, and the shortlist below still applies to them.

## Requirements (from the V0.3 command and CLAUDE.md)

* Windows 11, Python 3.11–3.13, CPU-friendly (i7-13650HX, 20 GB RAM; the 6 GB GPU is optional).
* Offline after installation; no cloud OCR.
* Reliable digits, `%` and Indonesian decimal commas ("12,5"); small chart labels; Indonesian plus English text.
* Few dependencies, exact pins, licence compatible with private use; called via argv subprocess with a timeout
  (rule 8) or as a pinned library.
* Optional. Output is **untrusted evidence**, never ground truth, and goes through the same prompt escaping as subtitles.

## Candidates

| Candidate | Licence | Windows / Python | Footprint (approx.) | Languages | Integration | Assessment |
|---|---|---|---|---|---|---|
| **Tesseract 5** (UB Mannheim Windows build) | Apache-2.0 | Native `.exe`. No Python dependency, so Python-version independent | Installer tens of MB; `eng` + `ind` traineddata a few MB (fast) to ~10–15 MB each (best); CPU only, low RAM | `ind` and `eng` traineddata exist | `tesseract <crop.png> stdout -l ind+eng --psm 6/7` via `util.proc.run` (argv, timeout). `uvle doctor` already reports `optional-tesseract` | **First benchmark candidate.** Smallest attack surface and simplest integration. Known weakness: stylised text on coloured or gradient backgrounds and very small glyphs; needs upscaled ROI crops (already available: `inspect --roi --upscale`) |
| **RapidOCR** (ONNX Runtime, PP-OCR models) | Apache-2.0 | Wheels; ONNX Runtime supports 3.11–3.13 (confirm for the pinned version) | Models ~10–20 MB; pulls numpy, opencv-python, pyclipper, shapely, Pillow and onnxruntime | Latin recognition model covers Indonesian | In-process library | **Second candidate.** Often better on scene-style text. About six transitive packages to pin and audit |
| PaddleOCR | Apache-2.0 | paddlepaddle wheels; heavy | Hundreds of MB | Many | Library | Rejected for now: footprint and dependency tree |
| EasyOCR | Apache-2.0 | PyTorch | ~1 GB+ with CUDA wheels | Indonesian supported | Library | Rejected for now: PyTorch footprint for a narrow need |
| docTR | Apache-2.0 | PyTorch or TensorFlow | Large | Mostly Latin | Library | Rejected for now: footprint |
| Windows.Media.Ocr (built into Windows) | OS component (proprietary) | Needs WinRT projection packages, or a PowerShell bridge | No download if the language's OCR pack is installed | Only installed OCR languages (Indonesian availability to be checked) | Subprocess or WinRT | Possible zero-download option. Accuracy on small chart labels unknown; harder to pin and reproduce |
| Surya | GPL-3.0 code; model weights under separate terms | PyTorch | Large | Many | Library | Rejected: licensing complexity plus footprint |

## Why nothing is recommended yet

1. **No measured gain.** The V0.2 pilot found that the model read the burned-in captions and labels well at
   original resolution (including small percentage labels with decimal commas), and that the burned-in captions were more
   accurate than the SRT. The open problems were *coverage* (frames not opened) and *legibility timing* (labels still
   fading in on the sampled frame). V0.3 addresses both with verified file access, follow-ups and `legibility` reinspection.
2. **OCR would add an independent check, not truth.** Its main value is cross-checking visible numbers that the
   model reports, which V0.3 currently can only ground in the model's own observation.

## Benchmark protocol (proposed for V0.4; needs approval to install one candidate)

1. Build a ground-truth set from Episode 91: about 30 ROI crops (ratio labels, zone labels, checklist items, header,
   small footer), with the visible text **typed by the user** from the original frames. This follows the
   human-verification policy: the text is not taken from OCR or the model.
2. Run the candidate on the crops at upscale 1×, 2× and 4×.
3. Compare with the V0.3 visual-pass observations of the same frames.
4. Metrics:
   * numeric exact-match rate (value, `%` and decimal comma);
   * character error rate;
   * hallucinated-text rate on text-free crops;
   * seconds per crop and peak RAM;
   * agreement and disagreement with the model.
5. Adopt only if numeric exact-match is at least the model's and the disagreements reveal real model errors. If
   adopted, OCR output becomes `OCR-` evidence, can only confirm or flag model-read numbers, and never replaces them
   silently.

## Decision requested (separately)

Approve installing **one** candidate for the benchmark, with an exact version pin (recommended: Tesseract 5 with
`ind` + `eng`), or keep OCR out of scope.
