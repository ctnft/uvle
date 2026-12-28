"""Redaction of secrets and account identifiers from diagnostic text before it is stored or printed.

Applied to subprocess stderr/messages, AI call ledgers and issue records. It is a safety net, not a guarantee:
UVLE never reads credentials in the first place (ADR-003).
"""

from __future__ import annotations

import os
import re

_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"sk-ant-[A-Za-z0-9_-]{8,}"), "[REDACTED-ANTHROPIC-KEY]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"), "[REDACTED-KEY]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"), "[REDACTED-JWT]"),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/-]{12,}=*"), "Bearer [REDACTED]"),
    (re.compile(r"(?i)\b(api[_-]?key|access[_-]?token|refresh[_-]?token|auth[_-]?token|token|secret|password|"
                r"authorization|x-api-key)(\"?\s*[:=]\s*\"?)([^\s\"',;]{4,})"), r"\1\2[REDACTED]"),
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "[REDACTED-EMAIL]"),
    (re.compile(r"(?i)\b(org(?:anization)?[_ ]?(?:id|uuid)|account[_ ]?(?:id|uuid)|user[_ ]?id)(\"?\s*[:=]\s*\"?)"
                r"([0-9a-f-]{8,})"), r"\1\2[REDACTED-ID]"),
]


def _home_patterns() -> list[tuple[re.Pattern[str], str]]:
    result = []
    for value in {os.environ.get("USERPROFILE"), os.environ.get("HOME")}:
        if value and len(value) > 3:
            result.append((re.compile(re.escape(value).replace(r"\\", r"[\\/]"), re.I), "~"))
    return result


def redact(text: str | None) -> str:
    if not text:
        return text or ""
    out = text
    for pattern, replacement in _PATTERNS + _home_patterns():
        out = pattern.sub(replacement, out)
    return out
