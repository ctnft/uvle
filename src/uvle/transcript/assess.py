"""Deterministic transcript assessment and the user's cue-level review record (ADR-037).

Findings help a person decide *where to look*. They are never corrections, never a verification and never an
accuracy score: a transcript without findings may still be wrong. Three categories are kept apart:

* ``structural``: the file or its timing is malformed (parse issues, empty cues, ordering, overlaps);
* ``heuristic``: rule-based concerns that often deserve a look (reading speed, gaps, numbers, term variants);
* ``confirmed``: only the user's own cue decisions (``needs_correction``) from ``transcript cue-review --yes``.

Rules come from ``[transcript_review]`` in uvle.toml and are versioned (``RULES_VERSION``); findings are cached per
transcript revision and rule set. Cue decisions are bound to the revision *and* to the exact cue content and timing
(``cue_sha256``). A new revision (an edited file) starts without decisions: nothing is transferred.
"""
from __future__ import annotations

import difflib
import json
import re
import uuid
from typing import Any

from ..orchestration.store import ProjectStore, now
from ..util.hashing import sha256_bytes
from .revisions import Revision, RevisionError, current_revision, get_revision, revision_cues, revisions

RULES_VERSION = "transcript-assessment-v1"
DECISIONS = ("checked_ok", "needs_correction", "uncertain", "cleared")
WEIGHTS = {("structural", "error"): 10, ("structural", "warning"): 4, ("heuristic", "warning"): 2,
           ("heuristic", "info"): 1, ("confirmed", "error"): 10}
_WORD = re.compile(r"[^\W_]+(?:['’-][^\W_]+)*", re.UNICODE)
_NUMBER = re.compile(r"\d")
_SPLIT_DECIMAL = re.compile(r"\d\s+[.,]\s*\d|\d[.,]\s+\d")
_MIXED_SEPARATORS = re.compile(r"\d+[.,]\d+[.,]\d+")
_UNCERTAIN = re.compile(r"\?\?|\(\?\)|\[\s*(?:inaudible|unclear|tidak jelas|\?)\s*\]|\*{2,}|_{3,}", re.IGNORECASE)
_PERCENT_WORDS = {"persen", "percent"}


class AssessmentError(ValueError):
    pass


def rules(config) -> dict[str, Any]:
    keys = ("min_cue_ms", "max_cue_ms", "max_chars_per_second", "max_gap_seconds", "max_leading_seconds",
            "end_tolerance_seconds", "repeat_ngram_words", "glossary")
    r = {k: config.get("transcript_review", k) for k in keys}
    r["glossary"] = sorted({t.strip() for t in r["glossary"] or [] if t.strip()})
    return r


def rules_sha(r: dict) -> str:
    return sha256_bytes(json.dumps([RULES_VERSION, r], sort_keys=True).encode("utf-8"))


def cue_sha(cue: dict) -> str:
    return sha256_bytes(f"{cue['start_ms']}|{cue['end_ms']}|{cue['text']}".encode("utf-8"))


def _f(category: str, severity: str, code: str, detail: str, cue: dict | None = None, **extra) -> dict:
    out = {"category": category, "severity": severity, "code": code, "detail": detail}
    if cue is not None:
        out |= {"seq": cue["seq"], "start_ms": cue["start_ms"], "end_ms": cue["end_ms"]}
    return out | extra


def _words(text: str) -> list[str]:
    return [w.casefold() for w in _WORD.findall(text)]


def assess_cues(cues: list[dict], duration_s: float | None, r: dict, parse_issues: list[dict] | None = None,
                disk: str = "unchanged") -> list[dict]:
    """Pure function: the findings for one revision's cues. Deterministic for equal input."""
    out: list[dict] = []
    for i in parse_issues or []:
        out.append(_f("structural", i["severity"], f"parse_{i['code']}", i.get("message") or i["code"],
                      line=i.get("line_number")))
    if disk == "changed_on_disk":
        out.append(_f("structural", "warning", "file_changed_on_disk",
                      "the subtitle file on disk no longer matches this revision; refresh before reviewing"))
    elif disk == "missing":
        out.append(_f("structural", "warning", "file_missing", "the subtitle file is not at its registered location"))
    if not cues:
        out.append(_f("structural", "error", "no_timed_cues", "no timed cues: timestamps are never invented"))
        return out
    prev = None
    for c in cues:
        text = c["text"].strip()
        dur = c["end_ms"] - c["start_ms"]
        if not text:
            out.append(_f("structural", "error", "empty_cue", "cue has no text", c))
        if dur <= 0:
            out.append(_f("structural", "error", "non_positive_duration", "cue ends at or before its start", c))
        if prev is not None:
            if c["start_ms"] < prev["start_ms"]:
                out.append(_f("structural", "error", "out_of_order", f"starts before cue {prev['seq']}", c))
            elif c["start_ms"] < prev["end_ms"]:
                out.append(_f("structural", "warning", "overlap",
                              f"overlaps cue {prev['seq']} by {prev['end_ms'] - c['start_ms']} ms", c))
            gap = (c["start_ms"] - prev["end_ms"]) / 1000
            if gap > r["max_gap_seconds"]:
                out.append(_f("heuristic", "warning", "long_gap", f"{gap:.1f} s without a cue before this one", c,
                              gap_start_ms=prev["end_ms"]))
            if text and text.casefold() == prev["text"].strip().casefold():
                out.append(_f("heuristic", "warning", "repeated_cue", f"same text as cue {prev['seq']}", c))
        if dur > 0 and text:
            if dur < r["min_cue_ms"]:
                out.append(_f("heuristic", "warning", "very_short_cue", f"{dur} ms", c))
            if dur > r["max_cue_ms"]:
                out.append(_f("heuristic", "warning", "very_long_cue", f"{dur / 1000:.1f} s", c))
            cps = len(re.sub(r"\s+", "", text)) / (dur / 1000)
            if cps > r["max_chars_per_second"]:
                out.append(_f("heuristic", "warning", "fast_reading_speed", f"{cps:.1f} characters per second", c))
        n = r["repeat_ngram_words"]
        words = _words(text)
        if n and len(words) >= 2 * n:
            grams = [tuple(words[k:k + n]) for k in range(len(words) - n + 1)]
            seen, rep = set(), None
            for k, g in enumerate(grams):
                if g in seen and not any(g == grams[j] for j in range(max(0, k - n + 1), k)):
                    rep = g
                    break
                seen.add(g)
            if rep:
                out.append(_f("heuristic", "warning", "repeated_phrase", "repeated: " + " ".join(rep), c))
        if _UNCERTAIN.search(text):
            out.append(_f("heuristic", "warning", "uncertainty_marker", "the transcript marks this as unclear", c))
        if _NUMBER.search(text) or "%" in text or set(words) & _PERCENT_WORDS:
            out.append(_f("heuristic", "info", "numeric_content",
                          "contains numbers: check them against the audio and the screen", c))
            if _SPLIT_DECIMAL.search(text):
                out.append(_f("heuristic", "warning", "split_number", "a number appears split by spaces", c))
            if _MIXED_SEPARATORS.search(text):
                out.append(_f("heuristic", "info", "ambiguous_number_separators",
                              "several separators in one number (thousands or decimals?)", c))
        prev = c
    first, last = cues[0], max(cues, key=lambda x: x["end_ms"])
    if first["start_ms"] / 1000 > r["max_leading_seconds"]:
        out.append(_f("heuristic", "warning", "late_first_cue", f"first cue at {first['start_ms'] / 1000:.1f} s",
                      first))
    if duration_s:
        end = last["end_ms"] / 1000
        if end < duration_s - r["end_tolerance_seconds"]:
            out.append(_f("heuristic", "warning", "transcript_ends_early",
                          f"last cue ends at {end:.1f} s of {duration_s:.1f} s", last))
        if end > duration_s + r["end_tolerance_seconds"]:
            out.append(_f("structural", "warning", "transcript_beyond_video",
                          f"last cue ends at {end:.1f} s, after the video ({duration_s:.1f} s)", last))
    out += _term_findings(cues, r["glossary"])
    return out


def _term_findings(cues: list[dict], glossary: list[str]) -> list[dict]:
    """Close spellings of glossary terms, and capitalised words with a close variant in the same transcript."""
    out = []
    gl = {g.casefold(): g for g in glossary}
    caps: dict[str, list[dict]] = {}
    for c in cues:
        for w in _WORD.findall(c["text"]):
            cf = w.casefold()
            if gl and cf not in gl and len(cf) >= 4:
                match = difflib.get_close_matches(cf, list(gl), n=1, cutoff=0.84)
                if match:
                    out.append(_f("heuristic", "warning", "possible_term_variant",
                                  f"'{w}' is close to the glossary term '{gl[match[0]]}'", c, term=gl[match[0]]))
            if w[:1].isupper() and len(w) >= 5 and not w.isupper():
                caps.setdefault(cf, []).append(c)
    names = sorted(caps)
    reported = set()
    for k, a in enumerate(names):
        for b in names[k + 1:]:
            if (a, b) in reported or a[:2] != b[:2]:
                continue
            if difflib.SequenceMatcher(None, a, b).ratio() >= 0.85:
                reported.add((a, b))
                c = caps[b][0]
                out.append(_f("heuristic", "info", "inconsistent_spelling",
                              f"'{a}' and '{b}' both appear; one may be a misspelling", c, variants=[a, b]))
    return out


# -- per revision --------------------------------------------------------------------------------------------
def _parse_issues(store: ProjectStore, rev: Revision) -> list[dict]:
    return [dict(r) for r in store.query("SELECT severity, code, message, line_number FROM subtitle_issues WHERE "
                                         "source_file_id=? ORDER BY id", (rev.source_file_id,))]


def assess(store: ProjectStore, rev: Revision, config, *, use_cache: bool = True) -> dict[str, Any]:
    """Findings and a summary for one revision. Cached by (revision, rules); the cache holds nothing that is not
    reproducible from the stored cues."""
    from .revisions import disk_status
    r = rules(config)
    rsha = rules_sha(r)
    disk = disk_status(store, rev)
    row = store.one("SELECT summary_json, findings_json FROM transcript_assessments WHERE revision_id=? AND "
                    "rules_sha256=?", (rev.id, rsha)) if use_cache else None
    if row is not None and json.loads(row["summary_json"]).get("disk") == disk:
        findings, summary = json.loads(row["findings_json"]), json.loads(row["summary_json"])
    else:
        cues = revision_cues(store, rev.id)
        ep = store.one("SELECT duration_seconds FROM episodes WHERE id=?", (rev.episode_id,))
        findings = assess_cues(cues, ep["duration_seconds"] if ep else None, r, _parse_issues(store, rev), disk)
        summary = _summarise(cues, findings) | {"disk": disk}
        with store.transaction():
            store.conn.execute("INSERT OR REPLACE INTO transcript_assessments(revision_id, rules_version, rules_sha256, "
                               "summary_json, findings_json, created_at) VALUES (?,?,?,?,?,?)",
                               (rev.id, RULES_VERSION, rsha, json.dumps(summary, sort_keys=True),
                                json.dumps(findings, sort_keys=True), now()))
    reviews = cue_decisions(store, rev)
    confirmed = [_f("confirmed", "error", "user_marked_needs_correction", d["note"] or "marked by you", d)
                 for d in reviews.values() if d["decision"] == "needs_correction"]
    flagged = {f["seq"] for f in findings if "seq" in f and f["severity"] != "info"}
    reviewed = {s for s, d in reviews.items() if d["decision"] != "cleared"}
    points = sum(WEIGHTS.get((f["category"], f["severity"]), 0) for f in findings + confirmed)
    return {"episode_id": rev.episode_id, "revision": rev.revision, "sha256": rev.sha256, "state": rev.review_state,
            "rules_version": RULES_VERSION, "rules_sha256": rsha[:12], "summary": summary,
            "findings": findings + confirmed,
            "cue_review": {"cues": summary["cues"], "reviewed": len(reviewed),
                           "checked_ok": sum(1 for d in reviews.values() if d["decision"] == "checked_ok"),
                           "needs_correction": len(confirmed),
                           "uncertain": sum(1 for d in reviews.values() if d["decision"] == "uncertain"),
                           "flagged_cues": len(flagged), "flagged_reviewed": len(flagged & reviewed),
                           "status": _review_status(rev, reviewed, summary["cues"], confirmed)},
            "review_priority_points": points,
            "note": "findings show where to look; they are not an accuracy score, not corrections and not a "
                    "verification. Only `transcript verify --yes` by you marks a revision HUMAN_VERIFIED."}


def _summarise(cues: list[dict], findings: list[dict]) -> dict[str, Any]:
    count: dict[str, int] = {}
    for f in findings:
        key = f"{f['category']}_{f['severity']}"
        count[key] = count.get(key, 0) + 1
    codes: dict[str, int] = {}
    for f in findings:
        codes[f["code"]] = codes.get(f["code"], 0) + 1
    speech_ms = sum(max(0, c["end_ms"] - c["start_ms"]) for c in cues)
    return {"cues": len(cues), "speech_seconds": round(speech_ms / 1000, 1),
            "span_seconds": round(max((c["end_ms"] for c in cues), default=0) / 1000, 1),
            "structurally_valid": not any(f["category"] == "structural" and f["severity"] == "error"
                                          for f in findings),
            "counts": dict(sorted(count.items())), "codes": dict(sorted(codes.items()))}


def _review_status(rev: Revision, reviewed: set, total: int, confirmed: list) -> str:
    if rev.review_state == "HUMAN_VERIFIED":
        return "verified_by_you"
    if confirmed:
        return "correction_needed"
    if not reviewed:
        return "not_reviewed"
    return "partially_reviewed" if len(reviewed) < total else "all_cues_reviewed_not_verified"


# -- the user's cue decisions ---------------------------------------------------------------------------------
def cue_decisions(store: ProjectStore, rev: Revision) -> dict[int, dict]:
    """Latest decision per cue of this revision, kept only while it matches the cue's content and timing."""
    cues = {c["seq"]: c for c in revision_cues(store, rev.id)}
    out: dict[int, dict] = {}
    for r in store.query("SELECT * FROM transcript_cue_reviews WHERE revision_id=? ORDER BY id", (rev.id,)):
        c = cues.get(r["seq"])
        if c is None or cue_sha(c) != r["cue_sha256"]:
            continue
        out[r["seq"]] = dict(r)
    return out


def parse_cue_spec(spec: str, total: int) -> list[int]:
    """``3``, ``3-7`` or ``3,5,9-11`` (1-based cue numbers)."""
    seqs: set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        m = re.fullmatch(r"(\d+)(?:-(\d+))?", part)
        if not m:
            raise AssessmentError(f"bad cue list {spec!r}: use 3, 3-7 or 3,5,9-11")
        a, b = int(m.group(1)), int(m.group(2) or m.group(1))
        if a < 1 or b < a or b > total:
            raise AssessmentError(f"cue range {part} is outside 1-{total}")
        seqs.update(range(a, b + 1))
    return sorted(seqs)


def record_cue_review(store: ProjectStore, episode_id: str, revision: int | None, cues_spec: str, decision: str, *,
                      note: str, evidence: str = "", confirmed: bool, config=None) -> dict[str, Any]:
    """Record YOUR decision on cues of one revision. Never changes the transcript or its verification state."""
    if not confirmed:
        raise AssessmentError("a cue review is your own decision: pass --yes after listening to those cues")
    if decision not in DECISIONS:
        raise AssessmentError(f"decision must be one of {DECISIONS}")
    if decision in ("needs_correction", "uncertain") and not note.strip():
        raise AssessmentError("say what is wrong or unclear in --note")
    rev = get_revision(store, episode_id, revision) if revision else current_revision(store, episode_id)
    if rev is None:
        raise AssessmentError(f"{episode_id} has no transcript revision")
    if rev.review_state == "REVISED":
        raise AssessmentError(f"revision {rev.revision} was replaced by a newer revision; review the current one")
    cues = {c["seq"]: c for c in revision_cues(store, rev.id)}
    seqs = parse_cue_spec(cues_spec, len(cues))
    concerns: dict[int, list[str]] = {}
    if config is not None:
        for f in assess(store, rev, config)["findings"]:
            if "seq" in f and f["category"] != "confirmed":
                concerns.setdefault(f["seq"], []).append(f["code"])
    batch = "CRV-" + uuid.uuid4().hex[:12]
    stamp = now()
    with store.transaction():
        store.conn.executemany(
            "INSERT INTO transcript_cue_reviews(revision_id, seq, cue_sha256, start_ms, end_ms, decision, "
            "concerns_json, note, evidence, actor, batch_id, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            [(rev.id, s, cue_sha(cues[s]), cues[s]["start_ms"], cues[s]["end_ms"], decision,
              json.dumps(sorted(set(concerns.get(s, [])))), note.strip(), evidence.strip(), "user", batch, stamp)
             for s in seqs])
    return {"episode_id": episode_id, "revision": rev.revision, "batch_id": batch, "decision": decision,
            "cues": seqs, "state": rev.review_state,
            "note": "recorded as your review of these cues only; the transcript and its verification state are "
                    "unchanged" + ("; correct the subtitle file yourself, then `uvle transcript refresh`"
                                   if decision == "needs_correction" else "")}


def open_corrections(store: ProjectStore, rev: Revision) -> list[int]:
    return sorted(s for s, d in cue_decisions(store, rev).items() if d["decision"] == "needs_correction")


def earlier_reviews_not_carried(store: ProjectStore, episode_id: str, rev: Revision) -> int:
    """Decisions on earlier revisions: reported, never transferred to the current one."""
    ids = [r.id for r in revisions(store, episode_id) if r.id != rev.id]
    if not ids:
        return 0
    marks = ",".join("?" * len(ids))
    return store.one(f"SELECT COUNT(DISTINCT revision_id || ':' || seq) FROM transcript_cue_reviews WHERE "
                     f"revision_id IN ({marks})", tuple(ids))[0]


__all__ = ["RULES_VERSION", "DECISIONS", "AssessmentError", "RevisionError", "rules", "rules_sha", "cue_sha",
           "assess_cues", "assess", "cue_decisions", "parse_cue_spec", "record_cue_review", "open_corrections",
           "earlier_reviews_not_carried"]
