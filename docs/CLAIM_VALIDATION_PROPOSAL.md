# Proposal: claim-level evidence validation (not approved, not implemented)

Status: design proposal, 2026-12-31. The owner approved the principles in section 11 as a *direction for the design*,
not their activation. Nothing here is active. ADR-039 stays in force: provisional records are never
authoritative, never compiled into a Skill and never promoted. Decisions needed are listed at the end.

## 1. Problem

Only a fully HUMAN_VERIFIED transcript produces Skill knowledge today. Provisional learning needs no verified
transcript, but its results are a dead end, so an episode would be learned twice. The question is whether a single
claim can become eligible after its own evidence is checked, without calling the whole transcript verified.

## 2. What the code already allows (verified)

- Visual passes receive frames only, no transcript. Their fingerprint covers prompt, schema, frame hashes and frame
  importance, not the transcript or the pathway. They may run on a RAW episode in the strict workspace.
- A provisional copy made afterwards reuses them without a call
  (`test_visual_results_made_before_the_copy_are_not_paid_again`).
- Of the 914 calls estimated for the 87 unlearned episodes, 587 (64 %) are visual, 240 synthesis and 87
  comprehension. Follow-ups and retries come on top.

**So most duplicate cost can be avoided with no policy change: finish visual passes first, once, in the strict
workspace, then copy.** The policy question below is only about the remaining 36 %.

## 3. Claim states

The states are separate dimensions. No dimension sets another one.

| State | Set by | Meaning |
|---|---|---|
| `machine_extracted` | validator | A record exists and its evidence ids are valid |
| `source_supported_candidate` | deterministic rules | Every rule in section 5 that a machine can check passes |
| `human_reviewed` | owner, `--yes` | The owner compared this claim with the video (bound to its digest) |
| `unresolved` | rules or owner | An open difference, missing evidence, or the owner is uncertain |
| `rejected` | owner or validator | Kept with its reason, never deleted |
| `eligible_claim_reviewed` | policy, **if ever approved** | `human_reviewed` and all of section 5; a Skill role of its own, not `authoritative` |

External verification (`not_verified`) and practical validation (`not_validated`) stay as they are in every state.

## 4. What a claim carries

Existing fields are reused; new ones are marked (+).

| Need | Source |
|---|---|
| Stable identity | `KNW-…`; (+) `CLM-…` for a derived claim, from source hash, evidence ids and normalised statement |
| Video identity and time | `source_video_sha256`, cue and frame times |
| Visual, caption and audio references | frame ids and hashes; caption reads with crop, engine and scale; ASR run id |
| Transcript provenance | revision id and hash, (+) reconciliation id, (+) comparison hash |
| Support and contradiction | cited cues with every open difference; source *channels*, not machine outputs (two Whisper runs are one witness) |
| Numbers | value, unit, anchor, formula inputs, (+) `caption_number_readings` and issue type for each value |
| Conditions, exceptions, uncertainty | record fields; dependencies on other claims |
| Decisions | append-only `claim_reviews`, stale when the digest changes |

## 5. Minimum requirements for eligibility

A machine checks 1 to 6 again at every index build. If one fails, the claim drops out. Number 7 is a person.

1. The source video, cited frames, revision, reconciliation and comparison are unchanged (hashes match).
2. No cited cue has an open numerical or meaning difference. An OCR split such as a lost decimal comma counts as open until the owner decides it.
3. Original source content that a person can inspect supports the claim: audio, visible caption, chart annotation,
   diagram, table or demonstration. OCR and ASR text only point to it; agreement between them is not support.
4. Every number has its value, unit and anchor supported by such content. A caption is not mandatory: the owner may
   confirm a spoken number by listening. A number without adequate support stays `unresolved` and out of
   operational Skill content.
5. Conditions, negations and exceptions of the cited passage are in the claim; a neighbouring cue that changes the
   meaning is cited or blocks it.
6. Every claim it depends on is eligible too.
7. The owner confirmed this claim against the video.

Risk tiers decide *how* the owner confirms, never whether:

| Tier | Kinds | Confirmation |
|---|---|---|
| A | numbers, ratios, units, anchors, direction, negation, preconditions, exceptions, procedures, invalidation, decision rules, risk and position management | one by one, with picture and playback; bulk refused |
| B | non-operational definitions, basic terms, descriptive concepts, formatting-only differences | may be confirmed as a listed batch of exact digests; every claim and its evidence is shown, and a claim with an unresolved material difference is refused |
| C | AI inference, contradictions, ambiguity | never eligible |

## 6. Derivation, not relabelling

An eligible claim is a **new record** (`CLM-…`) in the strict workspace with `derived_from` = provisional record id and
digest, workspace, session and prompt version. The provisional record keeps its mark for good. The importer
re-validates the claim against the strict workspace's own evidence, and copies no status and no call count. A
later verified transcript does not upgrade it. A strict relearning may supersede it.

Skills would show such claims in a separate role with the text "claim reviewed; transcript not verified", with
counts per role in the manifest. Only modules containing a changed claim are recompiled, as today.

## 7. What can be reused

| Artifact | Reuse | Condition |
|---|---|---|
| Frames, OCR, ASR, comparison | yes, today | same source hash and settings |
| Visual observations | yes, today | same frame hashes and importance; run before the copy |
| Evidence references | yes | ids and hashes resolve in the strict workspace |
| Concept and claim candidates | only as input to section 5 | new identity and re-validation |
| Comprehension results | no | they tested the provisional record set |
| Disputed claims | targeted follow-up | own approval and budget; only the disputed segment |

## 8. Expected effect (estimates, not measurements)

Calls, without follow-ups, for the 87 unlearned episodes:

| Approach | Calls |
|---|---|
| Provisional and strict, everything twice | 1 828 |
| Visual once, synthesis and comprehension twice (possible today) | 1 241 (−32 %) |
| One strict pass only (possible today, needs a verified transcript per episode) | 914 |
| Claim pathway, no strict relearning (needs approval) | 914 plus targeted follow-ups |

The claim pathway therefore saves **no calls** compared with one strict pass. What it could save is the second pass and
part of the transcript review. The figures assume that no visual group becomes stale. Disputed
claims, and so the follow-ups, are unmeasured.

Human effort is **not** clearly lower. In the only learned episode, 38 records cite 42 of its 46 cues, so confirming
every claim is about as much work as checking the transcript. Tier A holds 15 records citing 22 cues. A saving
is therefore plausible only if tier B is confirmed in batches. This is one episode; measure before deciding.

## 9. Controlled comparison of the two pathways

Use the same episode for both pathways; two different episodes cannot show whether the pathways are equivalent. The
provisional side must not see anything strict: no verified text, synthesis, record, answer or adjudication.

**A copy of a finished strict pilot is not a valid input.** It contains the strict records, and its current revision is the
verified one, so a reconciliation made there would derive from verified text. An earlier version of this section
proposed exactly that; it is withdrawn. An order that isolates the two sides with the existing commands:

1. Copy the production workspace while the episode still has its original unverified revision.
2. In that copy, run the visual passes only (an approved session with `--operations visual`). They receive frames only.
3. Copy it again with `--provisional`. This copy holds the visual results and the original reconciliation, nothing else.
4. In the first copy, register and verify the corrected transcript, then run synthesis and comprehension: the strict arm.
5. In the provisional copy, never refresh the transcript. Its synthesis and comprehension (4 calls, at most 7) need their
   own approved session and budget.

Compare: claims in both, in one only, changed numbers, terms or conditions, unsupported claims, procedure steps, critical
coverage, kept uncertainty, review actions and minutes, calls, tokens and run time. Judge both sides against the
video, not against each other. List input differences (verified text against reconciled text) apart from pathway
differences (prompt and stricter rules).

Limits: an episode with few differences says nothing about episodes with many. One run per side cannot separate the
pathway from normal model variation.

## 9a. Review effort: evidence reuse to investigate

Group claims by source time range, show a source segment once for all claims that cite it, put material differences
first, and reuse a decision only while the claim and evidence digests are unchanged. Measure review actions, unique
segments, minutes of video, human minutes, and accepted, rejected and unresolved claims. No saving is claimed before.

## 10. If approved: scope of the change

One migration (`derived_claims`, append-only), a deterministic eligibility check, `knowledge claim-derive` (preview
without `--yes`), one index role, Skill disclosure, and tests for each requirement in section 5. It needs amendments
to ADR-039, rules 17 and 18, and acceptance criterion L-2a. No new dependency.

## 11. Direction given by the owner (2026-12-31; not an activation)

1. A claim may become eligible without a fully verified transcript. Claim validation never changes the transcript state.
2. Provisional records stay provisional for good; an eligible claim is a separate, derived record with its policy version.
3. Tier B claims may be reviewed in listed groups; tier A claims one by one, never automatically.
4. Adequate inspectable source evidence is mandatory; an embedded caption is not.
5. A maximum of 7 calls is accepted as a planning ceiling for the comparison. Running it needs its own authorisation.

The final ADR and its acceptance criteria follow after the strict and provisional results are available.
