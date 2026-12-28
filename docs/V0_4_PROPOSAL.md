# V0.4 Proposal (draft; depends on V0.3 live results)

Do not start this before the V0.3 Episode 91 live run has been reviewed.

## Goals

1. **Cross-episode knowledge, still supervised.** Run one episode at a time, as now. Add deterministic linking of
   knowledge records across episodes: same concept, cross-source contradiction findings, dependency graph.
   `unattended_batch` stays false.
2. **Skill drafts from verified knowledge only.** Use only `supported` records from human-verified revisions with
   complete CRITICAL coverage. Drafts are marked as drafts, carry provenance and are never called validated. The
   user reviews each one before it is a Skill.
3. **A human review workflow for findings:** `uvle findings review` to accept, reject or annotate. A user-accepted
   `suspected_transcript_issue` points the user to their own SRT edit; UVLE still never edits the SRT.
4. **OCR, if justified.** Only if a measurement on the user's episodes shows a gain (docs/OCR_EVALUATION.md), and
   only with approval and a pinned dependency.
5. **Practical-validation scaffolding:** a schema for recording external evidence (backtests run by the user,
   literature), kept separate from source fidelity. UVLE does not run trades or market data.
6. **Cost and quality tuning from measured V0.3 data:** visual group size, follow-up policy, cases per episode.

## Out of scope

Live market monitoring, broker integration, order execution, GUI, deployment, other AI providers, unattended
batches.

## Open questions for the user

* After the V0.3 run, is the knowledge useful enough to justify V0.4's cross-episode work?
* Which episodes come next, and do they have subtitles you can verify?
