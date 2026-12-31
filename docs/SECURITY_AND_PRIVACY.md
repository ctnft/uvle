# Security and Privacy — UVLE

## 1. Threat model

Single user, single machine, no network service. Assets: private learning material (videos, transcripts,
frames), derived knowledge, the Claude subscription session, and the integrity of compiled skills.

| Threat | Vector | Control |
|---|---|---|
| **Prompt injection** | Spoken words, subtitles, on-screen text/OCR, file names, video metadata, vendor repo text, or earlier model output that contains instructions ("ignore previous…", "run this command") | All such content is *data*. AI calls run with `--tools Read`, `--restricted`, `--strict-mcp-config`, `--permission-prompts none`, in a per-task directory holding only that task's inputs. Output must match a JSON schema and cite existing evidence IDs. Free text is never interpreted as a command. Config lock `security.treat_content_as_untrusted`. |
| **Command execution from content** | Tutorials that show shell commands, scripts, or "install X" steps | Never executed (`security.execute_extracted_commands` is locked `false`). Commands are stored as quoted evidence and rendered in skills inside code blocks with their provenance. |
| **Unintended API billing** | `ANTHROPIC_API_KEY`/`ANTHROPIC_AUTH_TOKEN` in the environment take precedence over the subscription. `--bare` mode. Alternate provider variables. Accepting an "API credits" offer at a limit. | `uvle doctor` FAILs (and V0.2 runs refuse to start) if any are set. `--bare` is never used. Headless calls cannot answer prompts. `ai.allow_api_key_billing` and `ai.required_auth_method` are locked. |
| **Credential exposure** | Logging environment variables, `claude auth status` output, or tokens | UVLE never reads, stores, or transmits Claude credentials or tokens. Doctor prints env vars as *set/unset* only, and from `auth status` keeps only `loggedIn`, `authMethod`, and `subscriptionType`. Tests assert a fake key and an e-mail never appear in output. |
| **Usage-policy violation** | Automating unofficial endpoints or bypassing limits | Only the unmodified `claude` binary under the user's own login. Usage limits pause the batch; there is no rotation, no multi-account use, and no limit evasion. |
| **Private material leakage** | Committing workspaces, absolute paths in exports, sharing skills that quote private content | `workspaces/`, `uvle.toml`, media, and models are git-ignored. Exports use `SRC-` IDs, not paths. Compiled skills redact e-mail, phone, and ID patterns (`security.redact_pii_in_outputs`). Code-only pushes to the user's `origin`, only on explicit user request. |
| **Source tampering** | A pipeline writing to the original video | Originals are opened read-only. SHA-256 is recorded at registration and re-checked before reinspection and resume (`sources.originals_read_only` is locked). |
| **Malicious media** | Crafted files exploiting decoders | FFmpeg runs as the user with argv lists (no shell), timeouts, and output confined to the workspace. Keep FFmpeg updated. Do not process media from untrusted origins. |
| **Supply chain** | Unpinned or unreviewed dependencies, vendor scripts | Zero runtime dependencies in V0.1. New dependencies need approval plus an exact version pin plus a DEPENDENCY_REPORT entry. Vendor code is never executed. Pins are verified by doctor. |
| **Stale or poisoned checkpoints** | Reusing artifacts after source or config changes | Fingerprinted stages (ADR-005). |
| **Path traversal** | Model output naming files, skill names | Skill names are validated kebab-case ≤64 characters. All writes resolve inside the workspace. Symlinks are refused. |
| **Trading harm** | Treating video claims as tested strategies, or automatic orders | No order-execution interface (test-enforced). Strategy states exclude "validated" and "live". Scenarios are labelled hypothetical. |

## 2. Data handling rules

1. Original videos are never modified, moved, or re-encoded in place.
2. Derived artifacts live only under `workspace.root` on the data drive (D:).
3. Data sent to Claude: one task's transcript excerpt, selected frames, and fixed instructions. Nothing else
   from the workspace. Subscription usage is governed by the user's Anthropic account settings.
4. Network egress from UVLE processes: Claude Code only (`security.network_access`). URL acquisition stays off
   unless explicitly enabled in config.
5. Deletion: removing `workspaces/<project>/` removes every derived artifact. Originals are untouched.

## 3. Findings from the V0.1 audit

| ID | Finding | Severity | Disposition |
|---|---|---|---|
| S-1 | `video-to-skill`: no timeouts on ffmpeg/tesseract/whisper subprocesses (hang risk in unattended runs) | Medium | All UVLE subprocesses take a timeout (`preprocess.subprocess_timeout_seconds`). |
| S-2 | `video-to-skill`: absolute local media path stored in the manifest | Low (privacy) | Paths stay in the local database only. Exports use IDs. |
| S-3 | `video-to-skill`: approval key `chmod 0600` is a no-op on NTFS | Low | Use an NTFS ACL or DPAPI if HMAC approval is adopted (V0.4). |
| S-4 | `Video2Knowledge`: transcript/OCR interpolated into prompts with no untrusted-data framing | High (if adopted) | Rejected. UVLE prompt framing plus tool restriction. |
| S-5 | `Video2Knowledge`: 12 unpinned dependencies, API keys in `.env`, Streamlit on `0.0.0.0` in Docker | Medium | Rejected components. |
| S-6 | `Video2Knowledge`: checkpoint reuse by file existence | Medium (integrity) | Rejected (ADR-005). |
| S-7 | `anthropics/skills`: `run_eval.py` writes into `.claude/commands/` and runs parallel `claude -p` | Low | Reference only. UVLE uses a sequential runner and no settings writes. |
| S-8 | Environment: Claude Code 2.1.327 lacks the structured `usage_limit` retry field (≥ 2.1.348) | Info | Detect limits through `is_error` plus message text. Update later. |
| S-9 | Environment: no `ANTHROPIC_API_KEY` or provider variables set. Auth method `claude.ai`, plan Pro. | — | Compliant. |

## 4. Operator checklist

* Keep `ANTHROPIC_API_KEY` unset in the user environment. Run `uvle doctor` before batches.
* Keep vendor checkouts unmodified. Re-audit before moving pins.
* Never paste credentials into `uvle.toml`. The schema has no field that accepts one.
* Push only to the user's `origin` (GitHub, development tracking) and only when the user explicitly asks. The remote
  may be public: audit tracked files and `.gitignore` before every commit. Private material is never committed; back it
  up to a local or encrypted target instead.
* Before a commit run `python -m uvle.util.distribution --staged`; without `--staged` it checks every tracked file. It
  reads the staged bytes and reports local configuration, credentials, databases, media, subtitles, private prompts,
  model files, virtual environments, archives and home directory paths. It is a filter, not a proof: it cannot
  recognise every private sentence.
* To share the source, never zip the project folder: that includes `.git`, `.venv`, `uvle.toml` and untracked private
  files. Use `git archive --format=zip -o ../uvle-source.zip HEAD`. It exports only the files tracked in that commit,
  without history. It does not judge them, so it is no substitute for reviewing the contents before sharing.
