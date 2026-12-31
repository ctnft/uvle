"""Deterministic comparison of transcript cues with visible captions and local speech recognition (ADR-038).

The caption readings become a timeline of caption segments. The whole transcript is aligned with that timeline word
by word, in order and only where the times are compatible, so a caption that spans two cues (or a cue that spans two
captions) is compared correctly and neighbouring captions are never mixed in. Differences are classified; nothing is
corrected. Agreement with a caption is not agreement with the audio, and neither is a verification.

Captions are of two kinds. *Verbatim* captions show the spoken words: differences are meaningful. *Summary* captions
shorten the speech: missing or different words are expected, so only close spellings and values enclosed by matching
words are reported, and everything else is left unresolved.
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from typing import Any

from .textnorm import Token, critical, joined, numbers, tokenize

COMPARE_VERSION = "caption-compare-v6"
OUTCOMES = ("exact_match", "normalized_match", "possible_typo", "terminology_difference", "numerical_conflict",
            "semantic_conflict", "timing_mismatch", "caption_unavailable", "caption_unreadable", "audio_uncertain",
            "unresolved")
MATERIAL = ("numerical_conflict", "semantic_conflict", "timing_mismatch")
_RANK = {"numerical_conflict": 0, "semantic_conflict": 1, "terminology_difference": 2, "possible_typo": 3,
         "caption_unreadable": 4, "unresolved": 5, "formatting": 6}
_TIME_SLACK_MS = 1200
_MAX_UNSEEN_MS = 4000          # how long a caption may have been visible before or after the frames that show it
_READ_I = re.compile(r"(?<![^\W_])l(?=[A-Z])")         # "lD" is a misread "ID"
_READ_AI = re.compile(r"(?<![^\W_])Al(?![^\W_])")     # "Al" on its own is a misread "AI"
_READ_IA = re.compile(r"(?<![^\W_])la(?![^\W_])")     # "la" on its own is a misread "Ia"
_CONFUSABLE = str.maketrans({"l": "i", "1": "i", "|": "i"})


@dataclass
class Segment:
    first: int
    last: int
    text: str
    variants: list[str]
    images: list[dict] = field(default_factory=list)
    start: int = 0            # from when it may have been visible (end of the previous one)
    end: int = 0


def _ratio(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()


def _norms(text: str) -> list[str]:
    return [t.norm for t in tokenize(text)]


def segments(readings: list[dict]) -> tuple[list[Segment], list[int]]:
    """(caption segments, times of unreadable frames). A frame whose readings contradict each other (a cross-fade)
    is unreadable; a caption that is still being written out is merged into its completed form."""
    segs: list[Segment] = []
    unreadable = []
    for r in readings:
        texts = [t for t in r["texts"] if t.strip()]
        if not texts:
            continue
        sets = [" ".join(_norms(t)) for t in texts]
        if len(r["texts"]) > 1 and (len(texts) < len(r["texts"]) or _ratio(sets[0], sets[-1]) < 0.8):
            unreadable.append(r["t"])
            continue
        prev = segs[-1] if segs else None
        if prev is not None:
            a, b = " ".join(_norms(prev.text)), sets[0]
            growing = b.startswith(a) or a.startswith(b)
            if _ratio(a, b) >= 0.75 or (growing and min(len(a), len(b)) >= 4):
                if growing and len(b) > len(a) * 1.15:
                    prev.variants = []                              # only completed captions are evidence
                if not (growing and len(a) > len(b) * 1.15):
                    prev.variants += texts
                prev.images.append(r)
                prev.last = r["t"]
                prev.text = _medoid(prev.variants) if prev.variants else prev.text
                continue
        segs.append(Segment(r["t"], r["t"], _medoid(texts), list(texts), [r]))
    for i, s in enumerate(segs):
        s.start = max(segs[i - 1].last if i else 0, s.first - _MAX_UNSEEN_MS)
        s.end = min(segs[i + 1].first if i + 1 < len(segs) else s.last + _MAX_UNSEEN_MS, s.last + _MAX_UNSEEN_MS)
    return segs, unreadable


def _medoid(texts: list[str]) -> str:
    distinct = list(dict.fromkeys(texts))
    if len(distinct) == 1:
        return distinct[0]
    keys = {t: " ".join(_norms(t)) for t in distinct}
    return max(distinct, key=lambda t: (sum(texts.count(o) * _ratio(keys[t], keys[o]) for o in distinct),
                                        -distinct.index(t)))


@dataclass
class _Side:
    tokens: list[Token]
    owner: list[int]                  # index of the cue or segment each token belongs to


def _flat(texts: list[str]) -> _Side:
    toks, owner = [], []
    for i, t in enumerate(texts):
        for tok in tokenize(t):
            toks.append(tok)
            owner.append(i)
    return _Side(toks, owner)


def _same(a: Token, b: Token) -> bool:
    if a.norm == b.norm:
        return True
    if not a.kind == b.kind == "word":
        return False
    if a.norm.translate(_CONFUSABLE) == b.norm.translate(_CONFUSABLE):
        return True
    return len(a.norm) >= 3 and b.norm == a.norm + "t"        # a comma after a word is sometimes read as "t"


def align(a: _Side, b: _Side, compatible: list[list[bool]]) -> list[tuple[int | None, int | None]]:
    """Global word alignment; only words of time-compatible owners may be paired."""
    n, m = len(a.tokens), len(b.tokens)
    gap = -0.7
    cache: dict[tuple[str, str], float] = {}

    def score(i: int, j: int) -> float:
        if not compatible[a.owner[i]][b.owner[j]]:
            return -9.0
        x, y = a.tokens[i], b.tokens[j]
        if _same(x, y):
            return 2.0
        if x.numeric != y.numeric:
            return -1.3
        if x.numeric:
            return 0.2 if x.kind == y.kind else -1.3
        key = (x.norm, y.norm)
        if key not in cache:
            r = _ratio(*key)
            cache[key] = 2 * r - 0.4 if r >= 0.6 else -1.0
        return cache[key]
    prev = [gap * j for j in range(m + 1)]
    back = [bytearray(m + 1) for _ in range(n + 1)]
    for j in range(1, m + 1):
        back[0][j] = 2
    for i in range(1, n + 1):
        cur = [gap * i] + [0.0] * m
        bi = back[i]
        bi[0] = 1
        for j in range(1, m + 1):
            best, how = prev[j] + gap, 1
            left = cur[j - 1] + gap
            if left > best:
                best, how = left, 2
            diag = prev[j - 1] + score(i - 1, j - 1)
            if diag >= best:
                best, how = diag, 0
            cur[j] = best
            bi[j] = how
        prev = cur
    i, j, out = n, m, []
    while i or j:
        how = back[i][j]
        if how == 0:
            i, j = i - 1, j - 1
            out.append((i, j))
        elif how == 1:
            i -= 1
            out.append((i, None))
        else:
            j -= 1
            out.append((None, j))
    return out[::-1]


def _contains(texts: list[str], tokens: list[Token], context: Token | None) -> int:
    want = " ".join(t.norm for t in ([context] if context else []) + tokens)
    if not want:
        return 0
    return sum(1 for t in texts if f" {want} " in f" {' '.join(_norms(t))} ")


def _span(tokens: list[Token], owner: list[int], idx: list[int], texts: list[str]) -> str:
    if not idx:
        return ""
    if owner[idx[0]] == owner[idx[-1]]:
        return texts[owner[idx[0]]][tokens[idx[0]].start:tokens[idx[-1]].end]
    return " ".join(tokens[k].raw for k in idx)


def _classify(x: list[Token], y: list[Token], terms: set[str]) -> tuple[str, str]:
    """(kind, reason) for a difference with words on both sides."""
    jx, jy = joined(x), joined(y)
    if numbers(x) == numbers(y) and jx == jy:
        return "formatting", "spacing or hyphenation only"
    if numbers(x) != numbers(y):
        amb = any(t.kind == "ambiguous_number" for t in x + y)
        return "numerical_conflict", ("a number whose separator is ambiguous differs" if amb else
                                      "numbers, sign, percent or range differ")
    sim = _ratio(jx, jy)
    cx, cy = critical(x), critical(y)
    if cx != cy and cx:
        return "semantic_conflict", f"meaning-bearing words differ ({', '.join(cx) or '-'} / {', '.join(cy) or '-'})"
    if sim >= 0.6 and min(len(jx), len(jy)) >= 3 or sim >= 0.75 and min(len(jx), len(jy)) == 2:
        if any(t.norm in terms for t in y):
            return "terminology_difference", "close spelling of a technical term"
        return "possible_typo", ("close spelling; the caption word carries direction, negation or a condition" if cy else
                                 "close spelling")
    return "semantic_conflict", "different words"


def caption_terms(segs: list[Segment], glossary: list[str]) -> set[str]:
    """Words the captions capitalise inside a sentence, plus the configured glossary."""
    out = {g.casefold() for g in glossary}
    for s in segs:
        for m in re.finditer(r"(?<=[^\W\d_,] )([A-Z][^\W\d_]{2,})", s.text):
            out.add(m.group(1).casefold())
    return out


def _compatible(cues: list[dict], spans: list[tuple[int, int]]) -> list[list[bool]]:
    return [[c["start_ms"] - _TIME_SLACK_MS <= e and s <= c["end_ms"] + _TIME_SLACK_MS for s, e in spans] for c in cues]


def _sim(a: _Side, b: _Side, x: list[int], y: list[int]) -> float:
    return _ratio(joined([a.tokens[i] for i in x]), joined([b.tokens[j] for j in y])) if x and y else 0.0


def _rebalance(blocks: list[list[dict]], a: _Side, b: _Side) -> None:
    """Caption words at a cue boundary go to the cue whose words they resemble."""
    for k in range(len(blocks) - 1):
        if not blocks[k] or not blocks[k + 1]:
            continue
        p, q = blocks[k][-1], blocks[k + 1][0]
        if p["right"] or not p["y"] or not q["y"] or q["y"][0] != p["y"][-1] + 1:
            continue
        while q["y"] and p["x"] and _sim(a, b, p["x"], p["y"] + q["y"][:1]) > _sim(a, b, p["x"], p["y"]):
            p["y"].append(q["y"].pop(0))
        while p["y"] and q["x"] and _sim(a, b, q["x"], p["y"][-1:] + q["y"]) > _sim(a, b, q["x"], q["y"]):
            q["y"].insert(0, p["y"].pop())
    for bls in blocks:
        bls[:] = [bl for bl in bls if bl["x"] or bl["y"]]


def _refine(bl: dict, a: _Side, b: _Side) -> list[dict]:
    """Split a block into its most similar passage and the unmatched words around it."""
    x, y = bl["x"], bl["y"]
    if len(x) * len(y) <= 1 or len(x) > 8 or len(y) > 8:
        return [bl]
    if numbers([a.tokens[i] for i in x]) or numbers([b.tokens[j] for j in y]):
        return [bl]
    best = (_sim(a, b, x, y) + 0.01 * (len(x) + len(y)), 0, len(x), 0, len(y))
    for i in range(len(x)):
        for i2 in range(i + 1, len(x) + 1):
            for j in range(len(y)):
                for j2 in range(j + 1, len(y) + 1):
                    s = _sim(a, b, x[i:i2], y[j:j2]) + 0.01 * (i2 - i + j2 - j)
                    if s > best[0] + 1e-9:
                        best = (s, i, i2, j, j2)
    _, i, i2, j, j2 = best
    if (i, i2, j, j2) == (0, len(x), 0, len(y)) or _sim(a, b, x[i:i2], y[j:j2]) < 0.6:
        return [bl]
    side = {"left": bl["left"], "right": bl["right"]}
    parts = [{"x": x[:i], "y": y[:j]} | side, {"x": x[i:i2], "y": y[j:j2]} | side, {"x": x[i2:], "y": y[j2:]} | side]
    return [p for p in parts if p["x"] or p["y"]]


def _blocks(cues: list[dict], a: _Side, b: _Side, pairs,
            compatible) -> tuple[list[list[dict]], list[int], list[int]]:
    """Per cue: difference blocks; also the number of tokens and of matched tokens."""
    blocks: list[list[dict]] = [[] for _ in cues]
    total, matched = [0] * len(cues), [0] * len(cues)
    cur: dict | None = None
    owner = 0
    last_equal: tuple[int, int] | None = None
    for i, j in pairs:
        if i is not None:
            if a.owner[i] != owner:
                cur = None
            owner = a.owner[i]
            total[owner] += 1
        if i is not None and j is not None and _same(a.tokens[i], b.tokens[j]):
            matched[owner] += 1
            if cur is not None:
                cur["right"] = True
            cur = None
            last_equal = (i, j)
            continue
        if cur is None:
            cur = {"x": [], "y": [], "left": last_equal, "right": False}
            blocks[owner].append(cur)
        if i is not None:
            cur["x"].append(i)
        if j is not None:
            cur["y"].append(j)
    for k, bls in enumerate(blocks):                          # words of captions shown at another time do not belong here
        for bl in bls:
            bl["y"] = [j for j in bl["y"] if compatible[k][b.owner[j]]]
    _rebalance(blocks, a, b)
    return [[p for bl in bls for p in _refine(bl, a, b)] for bls in blocks], total, matched


def compare(cues: list[dict], readings: list[dict], asr: list[dict] | None, *, glossary: list[str] | None = None,
            verbatim_share: float = 0.9) -> dict[str, Any]:
    """Pure function: comparison results per cue for one transcript revision."""
    segs, unreadable = segments(readings)
    terms = caption_terms(segs, glossary or [])
    texts = [c["text"] for c in cues]
    a = _flat(texts)
    cap_texts = [s.text for s in segs]
    b = _flat(cap_texts)
    fits = _compatible(cues, [(s.start, s.end) for s in segs])
    pairs = align(a, b, fits) if segs else [(i, None) for i in range(len(a.tokens))]
    blocks, total, matched = _blocks(cues, a, b, pairs, fits)
    close = [m + sum(1 for bl in bls if bl["x"] and bl["y"] and _ratio(
        joined([a.tokens[i] for i in bl["x"]]), joined([b.tokens[j] for j in bl["y"]])) >= 0.6 for _ in bl["x"])
        for m, bls in zip(matched, blocks)]
    covered = [k for k in range(len(cues)) if total[k] and any(s.first <= cues[k]["end_ms"] and
                                                               s.last >= cues[k]["start_ms"] for s in segs)]
    share = (sum(close[k] for k in covered) / max(1, sum(total[k] for k in covered))) if covered else 0.0
    style = "none" if not covered else ("verbatim" if share >= verbatim_share else "summary")
    owners: dict[int, set[int]] = {}
    for i, j in pairs:
        if i is not None and j is not None and _same(a.tokens[i], b.tokens[j]):
            owners.setdefault(a.owner[i], set()).add(b.owner[j])
    asr_by_cue = _asr_compare(cues, a, asr, terms) if asr else {}
    results = []
    for k, c in enumerate(cues):
        results.append(_cue_result(k, c, style, segs, unreadable, a, b, cap_texts, blocks[k], total[k], matched[k],
                                   close[k], terms, asr_by_cue.get(k), owners.get(k, set())))
    return {"caption_style": style, "caption_word_share": round(share, 3), "caption_segments": len(segs),
            "unreadable_frames": len(unreadable), "audio_compared": bool(asr), "cues": results}


def _asr_compare(cues, a: _Side, asr: list[dict], terms) -> dict[int, dict]:
    texts = [s["text"] for s in asr]
    b = _flat(texts)
    spans = [(s["start_ms"], s["end_ms"]) for s in asr]
    fits = _compatible(cues, spans)
    pairs = align(a, b, fits)
    blocks, total, matched = _blocks(cues, a, b, pairs, fits)
    by_cue: dict[int, list[int]] = {}
    for i, j in pairs:
        if i is not None and j is not None:
            by_cue.setdefault(a.owner[i], []).append(j)
    out = {}
    for k in range(len(cues)):
        idx = by_cue.get(k)
        diffs = []
        for bl in blocks[k]:
            if bl["x"] and bl["y"]:
                x, y = [a.tokens[i] for i in bl["x"]], [b.tokens[j] for j in bl["y"]]
                kind, reason = _classify(x, y, terms)
                diffs.append({"kind": kind, "reason": reason, "transcript": _span(a.tokens, a.owner, bl["x"],
                              [c["text"] for c in cues]), "audio": _span(b.tokens, b.owner, bl["y"], texts)})
            elif bl["x"]:
                diffs.append({"kind": "unresolved", "reason": "words not heard by the recogniser", "transcript":
                              _span(a.tokens, a.owner, bl["x"], [c["text"] for c in cues]), "audio": ""})
        span = list(range(min(idx), max(idx) + 1)) if idx else []
        out[k] = {"text": _span(b.tokens, b.owner, span, texts), "agrees": bool(idx) and not any(
            d["kind"] != "formatting" for d in diffs), "matched_words": matched[k], "words": total[k], "diffs": diffs}
    return out


def _cue_result(k, c, style, segs, unreadable, a, b, cap_texts, blocks, total, matched, close, terms, asr,
                owned) -> dict[str, Any]:
    text = c["text"]
    # Only captions seen during the cue, or sharing its words, are evidence for it; others are not mixed in.
    used = sorted(owned | {i for i, s in enumerate(segs) if s.first <= c["end_ms"] and s.last >= c["start_ms"]})
    blocks = [bl | {"y": [j for j in bl["y"] if b.owner[j] in used]} for bl in blocks]
    blocks = [bl for bl in blocks if bl["x"] or bl["y"]]
    near = [segs[i] for i in used]
    images = [im for s in near for im in s.images if c["start_ms"] - _TIME_SLACK_MS <= im["t"] <= c["end_ms"] + _TIME_SLACK_MS]
    in_cue = [im for im in images if c["start_ms"] <= im["t"] <= c["end_ms"]] or images
    differing = {id(im) for bl in blocks for j in bl["y"] for im in segs[b.owner[j]].images}
    pick = sorted(in_cue, key=lambda im: (id(im) not in differing, im["origin"] != "retained",
                                          abs(im["t"] - (c["start_ms"] + c["end_ms"]) // 2)))[:2]
    res: dict[str, Any] = {"seq": c["seq"], "cue_id": c.get("cue_id"), "start_ms": c["start_ms"], "end_ms": c["end_ms"],
                           "text": text, "caption_text": " ".join(s.text for s in near) or None,
                           "caption_agreeing_readings": sum(len(s.variants) for s in near),
                           "evidence": [{key: im.get(key) for key in ("t", "frame_id", "origin", "image", "crop")}
                                        for im in pick],
                           "audio_text": asr["text"] if asr else None, "differences": []}
    if not total:
        return res | {"outcome": "unresolved", "reason": "the cue has no words"}
    caption_share = close / total
    if not near or matched == 0 and caption_share < 0.5:
        res |= _without_caption(c, asr, near, unreadable, segs, text)
        return res
    diffs = []
    for bl in blocks:
        x, y = [a.tokens[i] for i in bl["x"]], [b.tokens[j] for j in bl["y"]]
        anchored = bl["left"] is not None and bl["right"]
        left = a.tokens[bl["left"][0]] if bl["left"] and a.owner[bl["left"][0]] == k else None
        variants = [v for s in near for v in s.variants]
        if x and y:
            kind, reason = _classify(x, y, terms)
        elif x:
            kind, reason = "unresolved", "words of the transcript are not in the caption"
            if style == "verbatim" and matched / total >= 0.5 and (critical(x) or numbers(x)):
                kind, reason = (("numerical_conflict", "a number is not in the caption") if numbers(x) else
                                ("semantic_conflict", "meaning-bearing words are not in the caption"))
        else:
            kind, reason = "unresolved", "the caption has words the transcript lacks"
            if style == "verbatim" and anchored and (critical(y) or numbers(y)):
                kind, reason = (("numerical_conflict", "the caption has a number the transcript lacks") if numbers(y) else
                                ("semantic_conflict", "the caption has meaning-bearing words the transcript lacks"))
        if x and kind != "formatting" and _contains(variants, x, left):
            continue                                                 # another reading of the caption agrees with the cue
        if x and not y and asr and _contains([asr["text"]], x, None):
            continue                                                 # not read in the caption, but heard in the audio
        support = _contains(variants, y, None) if y else 0
        if y and kind not in ("formatting", "unresolved") and support < 2:
            kind, reason = "caption_unreadable", "the caption readings of this passage disagree with each other"
        if style == "summary" and kind in ("possible_typo", "terminology_difference"):
            jx, jy = joined(x), joined(y)
            if (jx in jy or jy in jx) and abs(len(jx) - len(jy)) >= 2:
                kind, reason = "unresolved", "another form of the word; the caption summarises the speech here"
        if style == "summary" and kind in ("semantic_conflict", "numerical_conflict", "unresolved"):
            if not (kind == "numerical_conflict" and x and y and anchored and numbers(x) and numbers(y)):
                kind, reason = "unresolved", "the caption summarises the speech here"
        d: dict[str, Any] = {"kind": kind, "reason": reason,
                             "transcript": _span(a.tokens, a.owner, bl["x"], [""] * k + [text]) if x else "",
                             "caption": _span(b.tokens, b.owner, bl["y"], cap_texts), "readings": support}
        if x:
            d["span"] = [x[0].start, x[-1].end]
        if asr and (x or y):
            d["audio"] = _vote([asr["text"]], x, y, kind)
        diffs.append(d)
    res["differences"] = diffs
    kinds = sorted({d["kind"] for d in diffs}, key=_RANK.get)
    top = kinds[0] if kinds else None
    if style == "summary" and top == "unresolved" and caption_share < 0.999:
        res |= {"outcome": "audio_uncertain" if asr and not asr["agrees"] else "unresolved",
                "reason": "the caption summarises the speech; it does not confirm every word"}
    elif top in (None, "formatting"):
        flat = re.sub(r"\s+", " ", text).strip()
        exact = top is None and any(flat in v for s in near for v in s.variants + [cap for cap in cap_texts])
        res |= {"outcome": "exact_match" if exact else "normalized_match",
                "reason": "identical to the visible caption" if exact else "differs from the caption only in formatting"}
    else:
        res |= {"outcome": top, "reason": next(d["reason"] for d in diffs if d["kind"] == top)}
    if asr:
        res["audio_agrees_with_transcript"] = asr["agrees"]
        res["audio_differences"] = [d for d in asr["diffs"] if d["kind"] != "formatting"]
    res["proposal"] = _proposal(text, diffs, style)
    return res


def _without_caption(c, asr, near, unreadable, segs, text) -> dict[str, Any]:
    want = " ".join(_norms(text))
    if len(want) >= 8 and any(want in " ".join(_norms(s.text)) and abs(s.first - c["start_ms"]) < 15000 for s in segs):
        return {"outcome": "timing_mismatch", "reason": "the same words are captioned at a different time",
                "proposal": None}
    if near:
        out = {"outcome": "unresolved", "reason": "the caption visible here shows other words"}
    elif any(c["start_ms"] <= t <= c["end_ms"] for t in unreadable):
        out = {"outcome": "caption_unreadable", "reason": "the caption was in transition in every frame read"}
    else:
        out = {"outcome": "caption_unavailable", "reason": "no caption was found during this cue"}
    if asr:
        out["audio_agrees_with_transcript"] = asr["agrees"]
        out["audio_differences"] = [d for d in asr["diffs"] if d["kind"] != "formatting"]
        if not asr["agrees"]:
            out |= {"outcome": "audio_uncertain", "reason": "no usable caption, and speech recognition heard other words"}
    return out | {"proposal": None}


def _vote(audio: list[str], x: list[Token], y: list[Token], kind: str) -> str:
    text = re.sub(r"[\W_]+", "", " ".join(_norms(audio[0])))
    jx, jy = ("".join(re.sub(r"[\W_]+", "", t.norm) for t in s) for s in (x, y))
    if kind == "numerical_conflict":
        norm = f" {' '.join(_norms(audio[0]))} "
        hx = bool(x) and f" {' '.join(t.norm for t in x)} " in norm
        hy = bool(y) and f" {' '.join(t.norm for t in y)} " in norm
    else:
        hx, hy = bool(jx) and jx in text, bool(jy) and jy in text
    if hx and hy:
        return "ambiguous"
    return "supports_caption" if hy else ("supports_transcript" if hx else "neither")


def _as_read(caption: str) -> str:
    """Undo three capital-I misreadings of the caption font before the words are shown in a proposal."""
    return _READ_AI.sub("AI", _READ_IA.sub("Ia", _READ_I.sub("I", caption)))


def _proposal(text: str, diffs: list[dict], style: str) -> dict[str, Any] | None:
    """A reviewable replacement built only from words that are visible in the caption. Never applied by UVLE."""
    use = [d for d in diffs if d.get("span") and d["caption"] and d["kind"] not in ("unresolved", "caption_unreadable")]
    if not use:
        return None
    out = text
    for d in sorted(use, key=lambda d: -d["span"][0]):
        out = out[:d["span"][0]] + _as_read(d["caption"]) + out[d["span"][1]:]
    if out == text:
        return None
    real = [d for d in use if d["kind"] != "formatting"]
    votes = [d.get("audio") for d in real]
    # close spellings can sound alike: only different words or numbers can be contradicted by the audio
    hard = [d.get("audio") for d in real if d["kind"] in MATERIAL]
    if not real:
        certainty = "formatting_only"
    elif any(v == "supports_transcript" for v in hard):
        certainty = "evidence_conflict"
    elif votes and all(v == "supports_caption" for v in votes):
        certainty = "caption_and_audio"
    else:
        certainty = "caption_only"
    left = [d for d in diffs if d["kind"] in ("unresolved", "caption_unreadable")]
    return {"suggested_text": out, "certainty": certainty,
            "changes": [{"from": d["transcript"], "to": d["caption"], "kind": d["kind"], "reason": d["reason"],
                         "caption_readings": d["readings"], "audio": d.get("audio")} for d in use],
            "still_unresolved": len(left),
            "note": "proposal only: check it against the video before you edit your subtitle file"}


__all__ = ["COMPARE_VERSION", "OUTCOMES", "MATERIAL", "Segment", "segments", "compare", "align"]
