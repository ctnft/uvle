# Evidence Manifest Format — `uvle.evidence-manifest/1`

The pipeline's align stage writes one manifest per episode: `workspaces/<ws>/episodes/<SRC-id>/manifest.json`.
Beside it is `timeline.jsonl`. Both are derived files: you can regenerate them with `uvle preprocess`, and they are
excluded from Git.

## Rules

* **No absolute paths.** All `path` values are relative to the workspace root and are resolved with path
  isolation (`Workspace.resolve`). Original video locations exist only in the SQLite database.
* **Stable IDs** (ADR-010): reprocessing the same inputs gives the same IDs.

| Prefix | Form | Meaning |
|---|---|---|
| `SRC` | `SRC-<sha256[:12]>` | The episode, identified by the video's content hash |
| `CUE` | `CUE-<src12>-<subtitle sha[:6]>-<seq4>` | A subtitle cue, tied to the exact subtitle file version |
| `FRM` | `FRM-<src12>-t<ms8>` | A frame at a millisecond timestamp, at the original resolution |
| `ROI` | `ROI-<src12>-t<ms8>-<box6>` | A region crop; the crop box is hashed into the ID |
| `SCN` | `SCN-<src12>-t<ms8>` | A scene boundary |
| `SEG` | `SEG-<src12>-<nnn>` | A processing segment of about 60 s |
| `KNW` | `KNW-<src12>-<hash10>` | A knowledge record (V0.3). The hash covers the transcript revision, stage, kind, statement and evidence |
| `FND` | `FND-<src12>-<hash10>` | A finding (V0.3): suspected transcript issue, discrepancy, contradiction or ambiguity |
| `CASE` | `CASE-<src12>-<source>-<hash8>` | A synthetic comprehension case (V0.3) |

* **Integrity:** every image has a `sha256`. Frames store the original-resolution PNG (`path`) and a separate
  preview JPEG (`preview_path`, at most 768 px).
* **Gaps are explicit:**
  - subtitle problems appear in `transcript.issues`;
  - `transcript.asr_required` is true when no usable subtitle exists;
  - suppressed candidates are counted in `suppressed_candidates`.

## Top-level keys

| Key | Content |
|---|---|
| `schema`, `uvle_version`, `generated_at` | Format identification |
| `episode` | `id`, `display_name`, `episode_number`, `sha256`, `duration_seconds`, `width`, `height`, `fps`, `has_audio` |
| `sources[]` | Per file: `kind` (video / subtitle / embedded_subtitle), `sha256`, `short_id`, `format`, `language`, `status` (active / superseded), `primary` |
| `processing` | `config_fingerprint`, `stage_fingerprints`, the analysis settings (fps, grid), and the selection parameters |
| `transcript` | `primary_source`, `method`, `asr_required`, `revision`, `review_state`, `revision_sha256` (V0.3), per-file parse summary (`cues`, `coverage`, `encoding`, `accounted`), `issues[]` |
| `cues[]` | `id`, `start_ms`, `end_ms`, `text` (sanitised, tags removed), `raw_text` (the block exactly as written), `flags` (overlaps_previous, out_of_order, zero_duration, empty_text), `source` |
| `frames[]` | See below |
| `scene_boundaries[]` | `id`, `ms`, `score` |
| `visual_changes[]` | `start_ms`, `settled_ms`, `max_cell`, `changed_cells`, `colour_only`, `transient`, `bbox` (normalised `[x0,y0,x1,y1]`) |
| `segments[]` | `id`, `seq`, `start_ms`, `end_ms`, `cue_ids`, `frame_ids`, `scene_ids` |
| `suppressed_candidates` | `{reason: count}`. Reasons are `duplicate` and `frame_cap`; the details are in the `suppressed_candidates` table |

### `frames[]`

`id`, `ms`, `path`, `sha256`, `width`, `height`, `preview_path`, `preview_sha256`, `origin`, `reasons[]`, `change`,
`cues_during[]`, `previous_cue`, `next_cue`, `context_before[]`, `context_after[]`, `previous_frame`, `next_frame`,
`segment_id`.

* `origin` is `selection` (from the adaptive selector) or `reinspection` (requested on demand). Reinspection frames
  are never replaced or deleted by a later selection. If selection also picks the same timestamp, the selection
  reasons are added to the existing reinspection frame.
* `reasons` are, in priority order:
  - `initial`
  - `scene_cut`, `pre_scene_cut`
  - `visual_change`, `colour_change`, `transient_peak`, `brief_hold`
  - `reinspection`
  - `transcript_cue`
  - `activity_sequence`
  - `baseline`
  - `final`
* `change` holds the region-grid description of the change that caused the capture: `max_cell`, `changed_cells`,
  `colour_only`, `bbox` and `global`.

## `timeline.jsonl`

One JSON event per line, in chronological order. Events are sorted by time, then by type
(segment_start < scene_boundary < visual_change < cue < frame), then by ID.

| `type` | Fields |
|---|---|
| `segment_start` | `id` |
| `scene_boundary` | `id`, `score` |
| `visual_change` | `settled_ms`, `transient`, `colour_only`, `bbox` |
| `cue` | `id`, `end_ms`, `text` |
| `frame` | `id`, `reasons` |

## AI task packages

`uvle evidence extract` and `uvle pilot` write `ai/tasks/<task-id>/` containing:
- `package.json`: a subset of the manifest;
- copies of the images, under `frames/` and `regions/`;
- `prompt.md`.

The task ID includes a fingerprint of the package, prompt version and schema version, so identical inputs reuse the
same task. In `prompt.md`, the evidence JSON is wrapped in `<evidence>…</evidence>`. Every `<` and `>` inside it is
escaped as `<` / `>`, so untrusted text cannot close the wrapper.

## V0.3 additions

* A CUE ID embeds the subtitle hash, so each transcript revision has its own cue IDs. Every revision's cues are
  snapshotted in `transcript_revision_cues`, so IDs cited by older results (for example the V0.2 pilot) still
  resolve after the subtitle changes (`revisions.find_cue`).
* `analysis/selection.json` (selection stage v3) records `cue_spans` (`[start_ms, end_ms]`) instead of cue IDs,
  because selection no longer depends on the transcript text (ADR-016).
* Learning task packages are written to `ai/tasks/learn-<src12>-<stage>-<fp8>/`:
  - `package.json`, `prompt.md`, `frames/`;
  - `call-N.json`, holding the outcome, usage, `files_read` and `tool_uses`, but never raw output;
  - `result.json`, `validation.json`;
  - for synthesis, `index.json` (the evidence index that validation used);
  - for comprehension, `cases.json` and `grading.json`.
  The visual package contains frames only and no cues.
