# UVLE quick start on Windows (PowerShell)

From a folder of course videos to a reviewed, exported Agent Skill. Every step is local. Only the session steps
call Claude Code, and only after you approve the exact manifest and confirm each run.

```powershell
cd D:\AI\UVLE
$env:PYTHONPATH = "src"; $env:PYTHONIOENCODING = "utf-8"
python -m uvle doctor
python -m uvle workspace create my-course
```

## 1. First import of a local collection

```powershell
# discovery and pairing; registers nothing; originals are only read
python -m uvle collection scan -w my-course --path "E:\Courses\My Course"
# read the report: pairing status per file, numbering gaps (informational), ambiguous pairs.
# Fix ambiguities with an overrides file and scan again:
#   {"E:\\Courses\\My Course\\Ep 12.mp4": {"transcript": "E:\\Courses\\My Course\\subs\\12.srt"}}
python -m uvle collection scan -w my-course --path "E:\Courses\My Course" --overrides overrides.json
python -m uvle collection import -w my-course --scan SCN-xxxxxxxxxxxx              # preview
python -m uvle collection import -w my-course --scan SCN-xxxxxxxxxxxx --yes        # register
python -m uvle collection prepare -w my-course my-course                           # evidence, no AI
python -m uvle collection inventory -w my-course my-course
```

## 2. Transcript review (yours, assisted)

UVLE never corrects or verifies a transcript. It shows where to look first:

```powershell
python -m uvle collection transcript-review -w my-course my-course        # totals and a priority queue
python -m uvle collection review-sheets -w my-course my-course            # local HTML: video + cues + findings
start .\workspaces\my-course\reports\transcript-review\index.html
python -m uvle transcript assess -w my-course -e 12                       # one episode in the terminal
```

While listening, record your own cue decisions (optional; they never verify anything):

```powershell
python -m uvle transcript cue-review -w my-course -e 12 --cues 1-20 --decision checked_ok --yes
python -m uvle transcript cue-review -w my-course -e 12 --cues 21 --decision needs_correction --note "audio says 38,6" --yes
```

If the videos show captions, compare the transcripts with them first (offline, no AI call). The review sheets then
show the caption, the differences and a proposal next to each cue:

```powershell
python -m uvle collection caption-review -w my-course my-course --asr off   # add --asr auto if Whisper is configured
python -m uvle collection caption-report -w my-course my-course             # totals; easiest episodes first
python -m uvle collection caption-candidates -w my-course my-course --entries 12   # separate SRT copy + diff
python -m uvle collection review-sheets -w my-course my-course
```

A caption that agrees is evidence, not verification: captions can be wrong, and short "summary" captions do not
show every spoken word.

If a cue is wrong, correct the subtitle file yourself. Looking never registers anything; applying is a separate step:

```powershell
python -m uvle collection changes -w my-course my-course                    # read-only: what changed on disk
python -m uvle collection apply-changes -w my-course SRC-...@new:... --yes  # registers exactly that content (RAW)
python -m uvle transcript refresh -w my-course -e 12                        # or: one episode, when you finished editing
python -m uvle collection prepare -w my-course my-course                    # rebuild the transcript alignment
```

Verify exactly the revisions you checked, one at a time or in bulk:

```powershell
python -m uvle transcript verify -w my-course -e 12 --note "checked against the video" --yes
python -m uvle collection verify-manifest -w my-course my-course --entries 12 13 14
# open the VMF-....json it names, delete any entry you did not review, then:
python -m uvle collection transcript-verify -w my-course --manifest .\workspaces\my-course\library\verify-manifests\VMF-xxxxxxxxxxxx.json --note "checked against the videos" --yes
```

Learning can start with the episodes you verified; the others keep their place in the collection.

## 3. A bounded learning session

```powershell
python -m uvle collection plan -w my-course my-course                  # estimate (no AI)
python -m uvle session create -w my-course my-course --entries 1 2 --calls 16 --retries 0
python -m uvle session status -w my-course SES-xxxxxxxxxxxx            # read the manifest
python -m uvle session approve -w my-course SES-xxxxxxxxxxxx --yes     # your authorisation
python -m uvle session run -w my-course SES-xxxxxxxxxxxx --dry-run
python -m uvle session run -w my-course SES-xxxxxxxxxxxx --yes
```

### Learning before a transcript is verified (provisional, ADR-039)

Work in a marked copy. Its results help you to see what an episode contains and what needs review. They are never
authoritative, compile no Skill and cannot be promoted. For those, use the strict steps above.

```powershell
python -m uvle collection caption-review -w my-course my-course --asr off
python -m uvle collection reconcile -w my-course my-course              # machine-reconciled transcripts (no AI)
python -m uvle workspace clone my-course my-course-prov --provisional   # permanent mark
python -m uvle session create -w my-course-prov my-course --entries 3 --calls 13 --retries 0
# then status, approve, --dry-run and run as above, with -w my-course-prov
python -m uvle knowledge claims -w my-course-prov my-course             # review the claims
```

## 4. Resume after a usage limit

A usage limit pauses the session (exit code 3). Budgets are never reset or increased automatically.

```powershell
python -m uvle session status -w my-course SES-xxxxxxxxxxxx
python -m uvle session resume -w my-course SES-xxxxxxxxxxxx --yes
```

## 5. Adding one new episode later

```powershell
python -m uvle collection rescan -w my-course my-course       # new / changed / moved / missing files
python -m uvle collection scan -w my-course --path "E:\Courses\My Course"
python -m uvle collection import -w my-course --scan SCN-yyyyyyyyyyyy --collection my-course --yes
python -m uvle workflow status -w my-course my-course         # shows the next command
```

Unchanged, learned episodes are reused; only the new episode needs a session.

## 6. Knowledge and a partial-collection Skill

```powershell
python -m uvle workflow advance -w my-course my-course        # prepare, review refresh, index, compile; no AI
python -m uvle knowledge index-status -w my-course
python -m uvle knowledge relations -w my-course               # candidates only; decide them yourself
python -m uvle skill inspect -w my-course my-course           # coverage, gates, partial-collection disclosure
```

## 7. Review, release and export

```powershell
python -m uvle skill review  -w my-course my-course --version 1 --note "read every module" --yes
python -m uvle skill release -w my-course my-course --version 1 --note "release v1" --yes
python -m uvle skill export  -w my-course my-course --zip        # to <workspace>\exports; nothing is installed
```

Installing an exported Skill into an agent is your own step. The Skill is source comprehension, not independently
verified and not practically validated.
