"""Text sanitisation for untrusted content.

``sanitize_text`` is adapted from video-to-skill (MIT, (c) 2026 APDEV,
vendor/video-to-skill/video_to_skill/sanitize.py at ab8a63f): it removes
control characters and bidirectional overrides and normalises newlines.
"""

from __future__ import annotations

import re
import unicodedata

_BIDI = re.compile("[‪-‮⁦-⁩‎‏]")
_CONTROL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def sanitize_text(value: str) -> str:
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    return unicodedata.normalize("NFC", _CONTROL.sub("", _BIDI.sub("", value)))


_NUMBER = re.compile(r"(?<![\w.])(\d+(?:[.,]\d+)*)(?:\s?%)?")


def numbers_in(text: str) -> set[str]:
    """Canonical numbers in text. Decimal comma and point are both accepted ("161,8" == "161.8")."""
    found = set()
    for match in _NUMBER.finditer(text):
        raw = match.group(1)
        if raw.count(",") == 1 and raw.count(".") == 0:
            raw = raw.replace(",", ".")          # Indonesian/European decimal comma
        else:
            raw = raw.replace(",", "")           # thousands separators
        try:
            value = float(raw)
        except ValueError:
            continue
        found.add(f"{value:g}")
    return found


def normalise_for_quote(text: str) -> str:
    return " ".join(sanitize_text(text).casefold().split())
