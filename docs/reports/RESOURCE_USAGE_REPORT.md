# V0.2 Resource Usage Report

Measured on 2026-12-28 on the target machine: Windows 11, 19.7 GB RAM, RTX 4050 Laptop (6 GB). Workspaces and
caches are on D:.

## Clean end-to-end preprocessing of a 155 s, 720×1280 episode

| Stage | Wall (s) | Child process | Peak RAM |
|---|---|---|---|
| import (SHA-256 + ffprobe) | 0.09 | ffprobe | — |
| probe / subtitles | 0.03 / 0.001 | — | — |
| analysis (622 frames at 4 fps, 16×28 RGB grid, streamed) | 0.81 | ffmpeg, CPU 9.8 s | **91.5 MB** |
| selection | 0.16 | — | — |
| extract (93 PNG originals + JPEG previews, one ffmpeg call each) | 8.34 | ffmpeg | **106.3 MB** |
| align + manifest + timeline | 0.007 | — | — |
| **Total** | **9.44** | | Python process peak **26.9 MB**; Python CPU 0.75 s |

* The video is never loaded into RAM. The analysis stage reads fixed-size raw RGB chunks (16 × 28 × 3 bytes per
  frame) from a pipe, so memory use does not grow with video length.
* **GPU:** 0 MiB and 0% before and after. No GPU or hardware decoding is used (`preprocess.hwaccel = "none"`).
  No model was installed.
* **Disk:**
  - one processed episode takes 20.2 MB (frames 15.6 MB, previews 1.9 MB, analysis 0.8 MB, manifest/timeline
    0.2 MB);
  - the `lion-capital` workspace takes 42.1 MB in total, including 5.3 MB of reinspection data and 17.9 MB of AI
    task packages, which hold copies of the evidence images;
  - D: free space is 608 GB. C: is unchanged by UVLE (51 GB free).
* **Re-run:** all 6 stages are reused when fingerprints match, in under 1 s.
* **Resource guard:** each stage first checks `resources.min_available_ram_mb` (512) and `min_free_disk_gb` (5) and
  pauses safely if either is short (tested with injected probes). Available RAM was 1.0–2.5 GB during the
  session; the machine is memory-constrained by other applications, not by UVLE.

## Scale check (E-9): synthetic 60-minute 1080p video

Input: `testsrc2` 1920×1080 at 30 fps, 3600 s, 4.35 GB (generated with FFmpeg, then deleted).

| Stage | Wall (s) | Peak RAM |
|---|---|---|
| Import (SHA-256 of 4.35 GB + probe) | 3.5 | — |
| Analysis (14,400 frames at 4 fps) | 34.4 (ffmpeg CPU 490 s, multi-threaded decode) | ffmpeg 148 MB |
| Selection | 1.3 | — |
| Extract (600 frames, cap reached) | 64.4 | ffmpeg 176 MB |
| **Total** | **103.6** | Python 36.9 MB |

Workspace size: 218 MB. GPU was not used. Memory use stays flat with video length, because frames are streamed.

## Claude Code calls (subscription; not API-billed)

| Call | Wall (s) | Turns | Output tokens | CLI cost estimate (USD, API-equivalent) |
|---|---|---|---|---|
| Pilot segment 1 | 91 | 18 | 11,125 | 0.51 |
| Pilot segment 1 follow-up | 106 | 26 | 11,682 | 0.60 |
| Pilot segment 2 | 139 | 28 | 15,288 | 0.75 |
| Pilot segment 3 | 84 | 20 | 10,008 | 0.49 |
| AI-4 self-test | 28 | 5 | — | 0.11 |
| **Total: 5 calls** | 448 | | | 2.46 (not charged: claude.ai Pro login, no API key) |

These calls count against the operator's Pro 5-hour and weekly limits, which are shared with claude.ai chat.

## Cache commands

```
uvle cache inspect -w <ws>
uvle cache clean -w <ws> analysis|previews|reinspect|frames|ai|all [-e <episode>]   # dry run
uvle cache clean -w <ws> previews --yes                                             # deletes; invalidates stages
```

Cleaning never touches originals and refuses any path outside the workspace. The stages affected by a clean are
invalidated and regenerated on the next `preprocess`.

## Fixed during measurement

`self_peak_rss_bytes()` returned `None` on 64-bit Windows: ctypes passed the `GetCurrentProcess` pseudo-handle as a
32-bit int. Explicit `HANDLE` argument types fix it. Python peak RAM in run summaries before this fix is `null`.

## V0.3 update (2026-12-28)

* **Text-only transcript correction, Episode 91:** preprocessing redid the subtitles, align and manifest stages and
  reused all visual evidence.
  - Frames: 0 extracted, 93 reused, 0 removed; all 25 reinspection frames kept.
  - Analysis and selection were reused, because the selection fingerprint uses cue time spans, not the subtitle
    hash (ADR-016).
* **Deterministic learning planning** (`learn plan`, `learn coverage`, `report episode`): seconds and no AI.
* **Planned live learning run for Episode 91:**

  | Calls | Breakdown |
  |---|---|
  | 12 | 8 visual groups (11–15 frames each) + 3 synthesis + 1 comprehension |
  | up to 15 | with gap follow-ups |
  | 27 (theoretical) | with one retry each; the 25-call cap stops the run and it resumes |

  Each call counts against the subscription's 5-hour and weekly limits. Measured figures will be added after the
  approved run.
* **Test suite:** 162 tests on Python 3.11, 3.12 and 3.13, runtime comparable to V0.2.
