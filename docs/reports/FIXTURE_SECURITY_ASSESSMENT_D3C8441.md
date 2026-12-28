# Historical fixture security assessment: commit d3c8441

Date: 2026-12-29. Scope: the tree of commit `d3c8441` (reachable on the public remote through `main` at `af48bee`),
compared with `5c8e4b8`, `7d4d477`, `af48bee` and the working tree. `vendor/` was excluded. This report does not
reproduce the assessed text. File and line references are in the private workspace report.

Method:
- `git grep` over each commit tree for lesson-specific phrases and on-screen labels;
- credential patterns (Anthropic key prefixes, `key=value` secrets, passwords, tokens);
- e-mail addresses, user names, absolute paths, and machine and account identifiers.
Every match was classified by reading it locally.

No history was rewritten, nothing was force-pushed, and no branch or tag was deleted or changed.

## Findings

| Category | d3c8441 | Current `main` (af48bee) | Assessment |
|---|---|---|---|
| Private learning material | **Yes.** Two test files contain fixture strings derived from one private lesson: 4 subtitle lines with their original speech-recognition errors, 2 near-verbatim narrated sentences with a numeric range, short on-screen labels including the episode number and pattern name, and 3 test statements quoting a transcription error | Removed from both files in `af48bee` (replaced by neutral text). Residual: one distinctive speech-recognition artifact word, used in a neutral sentence | Low volume (about 10 short lines). It remains readable in public history at `d3c8441` |
| Personal information | No personal data in file content. Only `example.com` placeholder addresses | Same | Commit metadata carries the author name and a personal e-mail address, as in every commit. This is normal git behaviour; note it if anonymity on the public remote matters |
| Credentials | None. All 8 distinct key-like literals are synthetic test values for redaction tests (e.g. "…-test-not-real", "…-must-never-be-printed") | Same | No real secret, token or API key in any tree |
| Copyright-sensitive source excerpts | The lesson-derived fragments above are short excerpts of the source | Removed, except the residual word and generic ratio values (below) | Reported as a category only. No ownership or copyright evaluation is made (ADR-011, CLAUDE.md rule 16) |
| Internal workspace information | The workspace name, the episode number, a source-hash prefix, a local project path and the hardware model appear in docs and reports | Same (README, reports, ADRs) | Low. These identify the private workspace and the episode, not their content |
| Other | Generic ratio values from the lesson domain (e.g. widely published Fibonacci levels) are used in tests in `7d4d477` onwards and in the OCR evaluation doc, with one timestamp reference into the private video | Same | Low. Generic domain numbers, not verbatim excerpts |

## Conclusion

No credentials or personal data are in file content. The main exposure is a small amount of private lesson-derived
text in the public history at `d3c8441`. It was removed from `main` in `af48bee`. The remaining residue (one artifact word, lesson-derived ratio values in
tests and docs, and a timestamp reference into the private video) is replaced by synthetic content in the V0.3
final commit. That is option 2 below, executed on the user's instruction of 2026-12-29; history is unchanged.

## Remediation options (presented, not executed)

1. **Accept and document** (no action). The exposure is small and already removed from `main`.
2. **Remove the residual from `main`.** In a normal new commit, replace the residual artifact word and, optionally,
   the timestamp reference in the OCR doc. This does not affect history.
3. **Change the repository visibility to private.** The user does this in GitHub settings. It stops new public reads.
   It does not recall existing clones or forks.
4. **Rewrite history.** Use `git filter-repo` with a replace-text list for the affected blobs, then force-push
   `main`. This is destructive:
   - every commit hash from `d3c8441` on changes;
   - existing clones and forks keep the old objects;
   - GitHub may keep cached views until support purges them.
   It requires the user's explicit authorization, a full backup clone first, and an audit of the rewritten tree before
   pushing. It is not recommended unless the exposure is judged material.
5. **Optional, for future commits.** Author with a GitHub no-reply e-mail address, if commit metadata should not
   carry a personal address. This applies only going forward.

Status (2026-12-29):
* Options 1 and 2 are done.
* Option 3 (visibility) is the user's decision; the visibility has not been changed.
* Option 4 has not been done and is not planned without an explicit decision.
* The text of `d3c8441` remains readable in public history.
