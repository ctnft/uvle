# EP.90 learning pilot: progress

Status on 2026-12-31, for reviewers of this repository. **No model call of this pilot has run yet.** EP.90 is not
learned. This report quotes no lesson content; the evidence and databases stay in the private workspace.

## Where the pilot stands

| Step | State |
|---|---|
| ADR-040 (numerical differences are never hidden) | Accepted, committed (`fdd557f`) |
| Claim-level validation | Design direction accepted, **not implemented and not active** ([proposal](../CLAIM_VALIDATION_PROPOSAL.md)) |
| Isolated strict pilot workspace | Created; transcript revision 1 is RAW (not human-verified) |
| Visual-only session (6 calls) | Authorised in principle by the owner; session not yet created, approved or started |
| Provisional comparison copy | Not created; follows the visual session |
| Transcript correction and verification | Not started; the owner's task, after the provisional copy exists |
| Strict synthesis and comprehension | Not started |
| Provisional comparison | Not started; needs separate authorisation |
| Promotion, index update, next partial Skill | Not started |

## Order and budget

1. Visual passes in the strict pilot: at most 6 calls.
2. Copy that state into a permanently provisional workspace, before the corrected transcript is registered.
3. The owner corrects and verifies the transcript in the strict pilot.
4. Strict synthesis and comprehension: 4 calls expected, 7 at most.
5. Provisional synthesis and comprehension on the original machine reconciliation: 4 calls expected.

The strict pilot is limited to 13 calls in total, within an allowance of 16, with no retries. Calls are sequential and
run only in sessions that the owner approves and starts. Whether the comparison fits the allowance depends on what the
strict pilot uses.

## Checks made before the visual session (no model call)

The six visual task packages were built with the production code and their files inspected.

* Each package holds only its frames, `package.json` and `prompt.md`. No subtitle, reconciliation or ASR text was found,
  including shared four-word sequences. No knowledge records, answers or adjudications exist for EP.90.
* The packages cover all 85 selected frames, including all 69 CRITICAL frames.
* The exact manifest was validated in a rolled-back database view: visual work only, no scope problems.

### Known limitations

1. **The visual pass is not fully independent of the transcript.** Frame selection uses trigger words and cue timing
   from the subtitles. Without them 79 frames would be selected instead of 85. 56 frames carry the reason
   `transcript_cue` (6 have no other reason), and the model sees that label, but not the words. Both arms use the same
   frames, and a simulation of the known text corrections left the selection unchanged.
2. **The provisional copy must not be preprocessed after the subtitle file is edited.** In a rehearsal with a fake
   model, running preprocessing there cleared the stored cue segments. The recorded revision and reconciliation were
   kept. The provisional session will therefore run synthesis and comprehension only, without follow-ups.
3. **No retries.** One invalid model output stops the episode, and the remaining work is reported.

## Not claimed

No learning quality, transcript accuracy, cost saving or practical usefulness has been measured in this pilot.
The regression suite last passed before commit `2b15d88` (432 tests, 1 skipped, on Python 3.11, 3.12 and 3.13); no source
code has changed since.
