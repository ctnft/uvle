"""Transparent text normalisation for comparing transcripts with captions and speech recognition (ADR-038).

Normalisation is used for *comparison only*. Every token keeps its original text and offsets; nothing here writes or
corrects a transcript. What may be treated as equal is limited to formatting: Unicode form, case, punctuation,
``%`` versus "persen", a decimal comma versus a decimal point, spoken versus written numbers and amounts
("2 juta 500 ribu", "2,5 juta", "Rp100"/"100 rupiah", "2R", "ke 4"/"keempat", "plus"/"+") and a few common spelling
variants. Sign, decimal placement, percentages, currencies, a missing unit, fractions, ranges, negation, direction and
conditions stay distinct. Punctuation is never removed from a number: ``127,2`` is not ``1272``.
A number such as ``1.250`` (thousands or decimals?) or ``0618`` (a lost separator?) is ambiguous and never resolved.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

NORM_VERSION = "textnorm-v5"

_TOKEN = re.compile(r"(?P<cur>[Rr][Pp]\.?(?=\s?\d)|(?:US)?\$(?=\s?\d))|(?P<slash>(?<=\d)\s?/\s?(?=\d))|(?P<rr>\d+(?=[Rr]\b))|(?P<mixed>[^\W_]*[^\W\d_][^\W_]*(?:['’`][^\W\d_]+)*)|(?P<num>\d+(?:[.,:]\d+)*)|(?P<pct>%)|"
                    r"(?P<dash>[-−–—])|(?P<plus>\+)|(?P<amp>&)|(?P<sym>[<>=≥≤≠])")
UNITS = {"nol": 0, "satu": 1, "dua": 2, "tiga": 3, "empat": 4, "lima": 5, "enam": 6, "tujuh": 7, "delapan": 8,
         "sembilan": 9}
_FIXED = {"sepuluh": 10, "sebelas": 11}
_SCALE = {"ribu": 1000, "juta": 1000000}
_NUMERAL = set(UNITS) | set(_FIXED) | {"seratus", "seribu", "belas", "puluh", "ratus", "ribu", "juta"}
_PERCENT = {"persen", "percent", "persennya"}
_ENGLISH = {"two": "2", "three": "3", "four": "4", "five": "5"}
# "keempat" = "ke 4", "persatu" = "per satu": split into the preposition and the number
_PREFIXED = re.compile(r"(ke|per)(satu|dua|tiga|empat|lima|enam|tujuh|delapan|sembilan|sepuluh)")
_RANGE = {"sampai", "hingga"}
# spelling only; no variant changes the meaning of a sentence
VARIANTS = {"tau": "tahu", "kalo": "kalau", "trend": "tren", "rp": "rupiah", "dollar": "dolar", "usd": "dolar"}
CURRENCY = {"rupiah", "dolar"}
_AMOUNT_NEXT = re.compile(r"\s*(?:[Rr][Pp]\.?\s?|(?:US)?\$\s?)?\d")
NEGATION = frozenset("tidak bukan jangan tanpa belum tak nggak enggak gak no not never".split())
DIRECTION = frozenset("naik turun atas bawah bullish bearish beli jual buy sell long short support resistance high low "
                      "tinggi rendah tertinggi terendah lebih kurang positif negatif sebelum sesudah setelah kiri kanan "
                      "masuk keluar bid ask buyer seller menembus tertahan".split())
CONDITION = frozenset("kalau jika bila kecuali hanya selama asalkan harus wajib boleh minimal maksimal "
                      "sampai hingga".split())
CRITICAL = NEGATION | DIRECTION | CONDITION


@dataclass(frozen=True)
class Token:
    raw: str
    norm: str
    kind: str          # word | number | ambiguous_number | percent | sign | range | ratio | symbol
    start: int         # offsets in the original text
    end: int

    @property
    def numeric(self) -> bool:
        return self.kind in ("number", "ambiguous_number", "percent", "sign", "range", "ratio")


def canonical_number(raw: str) -> tuple[str, str]:
    """(kind, normal form). ``38,2`` and ``38.2`` are equal; ``1.250`` is ambiguous and kept as written."""
    if ":" in raw:
        return "number", raw
    seps = [c for c in raw if c in ".,"]
    if not seps:
        if len(raw) > 1 and raw[0] == "0":                                   # "0618" may be a misread "0,618"
            return "ambiguous_number", raw
        return "number", str(int(raw))
    parts = re.split(r"[.,]", raw)
    grouped = all(len(p) == 3 for p in parts[1:]) and 1 <= len(parts[0]) <= 3 and parts[0].strip("0") != ""
    if len(seps) == 1:
        if grouped:
            return "ambiguous_number", raw
        return "number", _dec(parts[0] + "." + parts[1])
    if len(set(seps)) == 1:
        return ("number", str(int("".join(parts)))) if grouped else ("ambiguous_number", raw)
    if len(set(seps[:-1])) == 1 and seps[-1] != seps[0]:                      # 1.250,5 or 1,250.5
        return "number", _dec("".join(parts[:-1]) + "." + parts[-1])
    return "ambiguous_number", raw


def _dec(text: str) -> str:
    try:
        d = Decimal(text)
    except InvalidOperation:
        return text
    s = format(d.normalize(), "f")
    return s


def tokenize(text: str) -> list[Token]:
    out: list[Token] = []
    for m in _TOKEN.finditer(text):
        raw, kind = m.group(), m.lastgroup
        prev = out[-1] if out else None
        before = text[m.start() - 1] if m.start() else " "
        after = text[m.end()] if m.end() < len(text) else " "
        if kind == "cur":                                                    # joined with its amount below
            out.append(Token(raw, "dolar" if "$" in raw else "rupiah", "word", m.start(), m.end()))
            continue
        if kind == "slash":
            out.append(Token(raw, "/", "ratio", m.start(), m.end()))
            continue
        if kind in ("num", "rr"):
            k, norm = canonical_number(unicodedata.normalize("NFKC", raw))
            out.append(Token(raw, norm, k, m.start(), m.end()))
        elif kind == "pct":
            out.append(Token(raw, "%", "percent", m.start(), m.end()))
        elif kind == "dash":
            after_number = prev is not None and (prev.kind in ("number", "ambiguous_number", "percent") or prev.norm in
                                                 _SCALE or prev.norm in CURRENCY) \
                and text[prev.end:m.start()].strip() == ""
            if not _AMOUNT_NEXT.match(text, m.end()):
                continue                                                     # hyphenated words, trailing dashes
            if after_number and not (before.isspace() and after.isdigit()):  # "10 -20" may be a negative number
                out.append(Token(raw, "..", "range", m.start(), m.end()))
            elif not before.isalnum():
                out.append(Token(raw, "-", "sign", m.start(), m.end()))
        elif kind == "plus":
            if after.isdigit() and not before.isalnum():
                out.append(Token(raw, "+", "sign", m.start(), m.end()))
        elif kind == "amp":
            out.append(Token(raw, "dan", "word", m.start(), m.end()))
        elif kind == "sym":
            out.append(Token(raw, raw, "symbol", m.start(), m.end()))
        else:
            word = re.sub(r"['’`]", "", unicodedata.normalize("NFKC", raw)).casefold()
            split = _PREFIXED.fullmatch(word) if len(word) == len(raw) else None
            if word == "nya" and prev is not None and prev.raw == "%" and prev.end == m.start():
                continue                                                     # "50%nya" = "lima puluh persennya"
            if word == "nya" and [t.norm for t in out[-2:]] == ["ke", "dua"] and m.start() - out[-1].end <= 1:
                start = out[-2].start                                        # "kedua-nya" = "keduanya" ("both")
                out[-2:] = [Token(text[start:m.end()], "keduanya", "word", start, m.end())]
            elif split:
                mid = m.start() + len(split[1])
                out.append(Token(text[m.start():mid], split[1], "word", m.start(), mid))
                out.append(Token(text[mid:m.end()], split[2], "word", mid, m.end()))
            elif word in _ENGLISH:
                out.append(Token(raw, _ENGLISH[word], "number", m.start(), m.end()))
            elif word == "tiga" and prev is not None and prev.norm == "segi":
                out[-1] = Token(text[prev.start:m.end()], "segitiga", "word", prev.start, m.end())
            elif word in _PERCENT:
                out.append(Token(raw, "%", "percent", m.start(), m.end()))
            else:
                out.append(Token(raw, VARIANTS.get(word, word), "word", m.start(), m.end()))
    return _merge_ranges(_merge_currency(_merge_amounts(_merge_spoken(out, text), text), text))


def _merge_spoken(toks: list[Token], text: str) -> list[Token]:
    out: list[Token] = []
    i = 0
    while i < len(toks):
        t = toks[i]
        if t.kind == "word" and t.norm in ("minus", "plus") and i + 1 < len(toks) and (
                toks[i + 1].kind == "number" or toks[i + 1].norm in _NUMERAL):
            out.append(Token(t.raw, "-" if t.norm == "minus" else "+", "sign", t.start, t.end))
            i += 1
            continue
        if t.kind == "word" and t.norm in _NUMERAL:
            value, j = _spoken(toks, i)
            if value is not None:
                out.append(Token(text[t.start:toks[j - 1].end], value, "number", t.start, toks[j - 1].end))
                i = j
                continue
        out.append(t)
        i += 1
    return out


def _spoken(toks: list[Token], i: int) -> tuple[str | None, int]:
    """Parse one Indonesian number starting at ``i``. Digit sequences ("satu dua") are not joined."""
    words = [t.norm if t.kind == "word" else "" for t in toks]
    n = len(words)

    def below_1000(k: int) -> tuple[int | None, int]:
        total, got = 0, False
        if k < n and words[k] == "seratus":
            total, k, got = 100, k + 1, True
        elif k + 1 < n and words[k] in UNITS and words[k + 1] == "ratus":
            total, k, got = UNITS[words[k]] * 100, k + 2, True
        if k < n and words[k] in _FIXED:
            return total + _FIXED[words[k]], k + 1
        if k + 1 < n and words[k] in UNITS and words[k + 1] == "belas":
            return total + 10 + UNITS[words[k]], k + 2
        if k + 1 < n and words[k] in UNITS and words[k + 1] == "puluh":
            total, k, got = total + UNITS[words[k]] * 10, k + 2, True
        if k < n and words[k] in UNITS and not (k + 1 < n and words[k + 1] in ("ratus", "puluh", "belas")):
            return total + UNITS[words[k]], k + 1
        return (total, k) if got else (None, k)

    total, k, got = 0, i, False
    while k < n:
        if words[k] == "seribu":
            total, k, got = total + 1000, k + 1, True
            continue
        part, j = below_1000(k)
        if part is None:
            break
        if j < n and words[j] in _SCALE:
            total, k, got = total + part * _SCALE[words[j]], j + 1, True
            continue
        total, k, got = total + part, j, True
        break
    if not got:
        return None, i
    value = str(total)
    if k + 1 < n and words[k] == "koma" and words[k + 1] in UNITS:
        k += 1
        digits = ""
        while k < n and words[k] in UNITS:
            digits += str(UNITS[words[k]])
            k += 1
        value = _dec(f"{total}.{digits}")
    return value, k


def _merge_amounts(toks: list[Token], text: str) -> list[Token]:
    """``2 juta 500 ribu``, ``2,5 juta`` and ``2.500.000`` are one amount. Without its unit, "2 juta 500" is not."""
    out: list[Token] = []
    i = 0
    while i < len(toks):
        total, j, last = Decimal(0), i, None
        while j + 1 < len(toks) and toks[j].kind == "number" and toks[j + 1].norm in _SCALE and ":" not in toks[j].norm:
            scale = _SCALE[toks[j + 1].norm]
            if last is not None and scale >= last:
                break
            total, last, j = total + Decimal(toks[j].norm) * scale, scale, j + 2
        if last is None:
            out.append(toks[i])
            i += 1
            continue
        start, end = toks[i].start, toks[j - 1].end
        out.append(Token(text[start:end], _dec(str(total)), "number", start, end))
        i = j
    return out


def _merge_currency(toks: list[Token], text: str) -> list[Token]:
    """``Rp100`` and ``100 rupiah`` are one amount; ``100`` without a unit and ``$100`` are others."""
    out: list[Token] = []
    for t in toks:
        prev = out[-1] if out else None
        amount = ("number", "ambiguous_number")
        if prev is not None and t.kind in amount and prev.kind == "word" and prev.norm in CURRENCY and \
                re.fullmatch(r"[Rr][Pp]\.?|(?:US)?\$", prev.raw):
            out[-1] = Token(text[prev.start:t.end], f"{t.norm} {prev.norm}", t.kind, prev.start, t.end)
        elif prev is not None and t.kind == "word" and t.norm in CURRENCY and prev.kind in amount and (
                " " not in prev.norm or prev.norm.endswith(" " + t.norm)) and not re.search(r"[$]", t.raw):
            out[-1] = Token(text[prev.start:t.end], f"{prev.norm.split(' ')[0]} {t.norm}", prev.kind, prev.start, t.end)
        else:
            out.append(t)
    return out


def _merge_ranges(toks: list[Token]) -> list[Token]:
    """``38,2 sampai 61,8`` and ``38,2-61,8`` express the same range."""
    out = list(toks)
    for i in range(1, len(out) - 1):
        if out[i].kind == "word" and out[i].norm in _RANGE and out[i - 1].kind in ("number", "percent") \
                and out[i + 1].kind == "number":
            out[i] = Token(out[i].raw, "..", "range", out[i].start, out[i].end)
    return out


def joined(tokens) -> str:
    """The letters and digits of some tokens without spacing (spacing and hyphen differences are formatting)."""
    return "".join(re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", t.raw)).casefold() for t in tokens)


def numbers(tokens) -> list[str]:
    return [t.norm for t in tokens if t.numeric]


def number_issue(x, y) -> str:
    """What is different between two unequal numeric passages. A description, never a resolution."""
    marks_only = {t.kind for t in (*x, *y) if t.numeric}
    if marks_only and marks_only <= {"percent", "sign", "range", "ratio"}:
        return "unit" if "percent" in marks_only else ("sign" if "sign" in marks_only else "range")
    if not numbers(x) or not numbers(y):
        return "label" if any(c.isdigit() for t in (*x, *y) for c in t.norm) and x and y and not numbers(x + y) \
            else "missing"
    values = lambda toks: [t.norm.split(" ")[0] for t in toks if t.kind in ("number", "ambiguous_number")]  # noqa: E731
    marks = lambda toks, k: [t.norm for t in toks if t.kind == k]                                 # noqa: E731
    if values(x) == values(y):
        if marks(x, "sign") != marks(y, "sign"):
            return "sign"
        return "range" if any(marks(x, k) != marks(y, k) for k in ("range", "ratio")) else "unit"
    digits = lambda toks: re.sub(r"\D", "", "".join(t.raw if re.search(r"\d", t.raw) else t.norm   # noqa: E731
                                                    for t in toks if t.numeric))
    return "separator" if digits(x) == digits(y) else "value"


def critical(tokens) -> list[str]:
    return sorted(t.norm for t in tokens if t.norm in CRITICAL)


__all__ = ["NORM_VERSION", "Token", "tokenize", "canonical_number", "joined", "numbers", "number_issue", "critical", "CRITICAL",
           "CURRENCY"]
