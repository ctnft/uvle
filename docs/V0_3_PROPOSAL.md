# V0.3 Proposal — Knowledge extraction and deterministic validation

Status: **proposal; awaiting approval.** It builds on V0.2 without redesigning it.

## 1. Goals

1. Turn V0.2 evidence packages into **candidate knowledge records**: claims, definitions, procedures, conditions
   and warnings. Each cites `CUE`/`FRM`/`ROI` IDs that exist, and keeps an `Origin` (source claim vs AI inference).
2. **Deterministic validation** (`uvle.validation`) before anything is stored as `supported`:
   - IDs exist;
   - time ranges are consistent;
   - quotes are verbatim;
   - numbers are grounded;
   - origin rules hold;
   - seeded fabrications are rejected at ≥95% (acceptance V0.3).
3. **Knowledge repository** tables (claims, procedures, status history, evidence links) in the existing SQLite
   store, added by migration v3.

## 2. Lessons from the V0.2 pilot that shape V0.3

| Observation | V0.3 change |
|---|---|
| The model filed speech-recognition differences as `contradiction` (16 of 19 contradictions in Episode 91) | Add a `transcription_discrepancy` category. Keep `contradiction` for disagreements in content |
| Burned-in captions were more accurate than the SRT | **Optional local OCR** of caption and label regions. Needs dependency approval and the DEPENDENCY_REPORT process; candidates are evaluated, not installed. Until then, model-read on-screen text stays marked as model-read |
| Attached ≠ viewed (26/38 and 18/25 frames opened) | Require `frames_viewed[]` in the output schema, and validate that every cited frame was viewed. Attach contact sheets (labelled grids of previews) plus a few originals, to cut tool turns |
| `max_frames_per_task = 16` was too small for 60 s of a dense explainer | Size tasks by frame count (≤ 24) rather than a fixed 60 s; split segments when needed |
| The model made pixel-ratio estimates from a drawing | Keep them as `inference` with explicit `derived_by: "pixel_estimate"`. They must never be promoted to source claims |
| Labels still fading in on the sampled frame | Add "legibility" reinspection: when a change is still fading, also capture +0.5 s and +1 s |
| The follow-up loop worked (3/3 requests answered) | Keep one follow-up per segment, budgeted. Store follow-up answers linked to the original items |
| Timestamps in prose triggered number warnings (fixed in V0.2) | Ask for a structured `time_s` instead of timestamps in statements |

## 3. Scope

* `uvle extract -w <ws> -e <ep> --yes`: supervised, segment-wise knowledge extraction, reusing pilot tasks where
  their inputs match.
* `uvle validate -w <ws>`: deterministic and re-runnable; produces a report of rejected and flagged items.
* `uvle knowledge list|show`: read-only views.
* A seeded-fabrication test set: synthetic packages with planted wrong numbers, quotes and IDs.
* Calibration on 2–3 more episodes (if you supply them) to re-check the ADR-009 visual defaults.

**Out of scope:** skills compilation (V0.4), cross-episode integration (V0.4), anything trading-specific,
unattended AI (separate approval).

## 4. Budget and resources

Expected Claude usage is 1–2 calls per segment, plus at most one follow-up per segment. Episode 91 has 3 segments,
so about 4–8 calls per episode. The per-run cap stays at 25. Preprocessing cost does not change.

## 5. Decisions requested

1. Approve V0.3 scope as above.
2. Approve evaluating, not installing, a local OCR engine. Any install needs a separate approval with a pin.
3. Provide additional episodes for calibration (optional).
4. Separately: whether to enable `ai.unattended_batch` now that AI-4 has passed (recommendation: **not yet**; keep
   supervised runs through V0.3).
