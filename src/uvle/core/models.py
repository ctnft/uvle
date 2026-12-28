"""Domain-independent evidence and knowledge records.

These types fix the provenance contract every later component must honour:

* every knowledge item says *where it came from* (``Origin``): what the source
  said, what an external source verified, or what the AI inferred;
* every source claim cites at least one piece of primary evidence
  (transcript cue, frame, or OCR) with a timestamp;
* validation status is explicit and starts at ``UNVALIDATED``; nothing is
  promoted to ``SUPPORTED`` without cited evidence;
* uncertainty and contradictions are first-class, never silently dropped.

Records are plain frozen dataclasses with ``to_dict``/``from_dict`` so they
round-trip through JSON and SQLite without third-party libraries.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any

# Prefix, then an alphanumeric body that may contain internal '-' or '_' so IDs can be
# stable and source-scoped, e.g. FRM-3f2a9c1d0b7e-t00012345 (V0.2, ADR-010).
ID_PATTERN = re.compile(
    r"^(SRC|CUE|FRM|ROI|SCN|SEG|OCR|USR|EXT|INF|CLM|CON)-[0-9A-Za-z](?:[0-9A-Za-z_-]{1,78}[0-9A-Za-z])?$")
EVIDENCE_PREFIXES = ("CUE", "FRM", "ROI", "SCN", "SEG", "OCR", "USR", "EXT", "INF")
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")


class RecordError(ValueError):
    """A record violates the provenance contract."""


class EvidenceKind(str, Enum):
    TRANSCRIPT = "transcript"   # subtitle cue or ASR segment
    FRAME = "frame"             # extracted still image
    REGION = "region"           # region-of-interest crop derived from a frame (original untouched)
    OCR = "ocr"                 # text read from a frame
    USER = "user"               # answer given by the operator
    EXTERNAL = "external"       # outside reference consulted for verification
    INFERENCE = "inference"     # AI reasoning step, not observation

    @property
    def is_primary(self) -> bool:
        return self in (EvidenceKind.TRANSCRIPT, EvidenceKind.FRAME, EvidenceKind.REGION, EvidenceKind.OCR)


class Origin(str, Enum):
    SOURCE_CLAIM = "source_claim"                 # the video asserts it
    EXTERNAL_VERIFICATION = "external_verification"
    AI_INFERENCE = "ai_inference"


class ValidationStatus(str, Enum):
    UNVALIDATED = "unvalidated"
    SUPPORTED = "supported"              # cited evidence confirms the record says what the source says
    CONTRADICTED = "contradicted"        # evidence shows the record misstates the source
    CONFLICTED = "conflicted"            # sources disagree; both positions preserved
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"
    REJECTED = "rejected"                # invalid output, removed from use


class TranscriptMethod(str, Enum):
    EMBEDDED_SUBTITLE = "embedded_subtitle"
    SIDECAR_SUBTITLE = "sidecar_subtitle"
    LOCAL_ASR = "local_asr"


def _check_id(value: str, prefix: str) -> None:
    if not isinstance(value, str) or not ID_PATTERN.fullmatch(value) or not value.startswith(prefix + "-"):
        raise RecordError(f"invalid {prefix} identifier: {value!r}")


def _check_time(start: float | None, end: float | None) -> None:
    if start is None and end is None:
        return
    if start is None or start < 0:
        raise RecordError("start time must be >= 0")
    if end is not None and end < start:
        raise RecordError("end time must be >= start time")


@dataclass(frozen=True)
class SourceRecord:
    """One original video. The file is referenced, never modified."""
    id: str
    display_name: str
    sha256: str
    duration_seconds: float
    path_hint: str  # path relative to the workspace, or a redacted label; never a secret

    def __post_init__(self) -> None:
        _check_id(self.id, "SRC")
        if not SHA256_PATTERN.fullmatch(self.sha256):
            raise RecordError("sha256 must be 64 lowercase hex characters")
        if self.duration_seconds < 0:
            raise RecordError("duration must be >= 0")


@dataclass(frozen=True)
class EvidenceRef:
    """A pointer to one piece of evidence with its location in the source."""
    id: str
    kind: EvidenceKind
    source_id: str | None = None
    start_seconds: float | None = None
    end_seconds: float | None = None
    artifact_path: str | None = None    # e.g. frames/frm-0001.jpg, relative to the workspace
    artifact_sha256: str | None = None
    excerpt: str | None = None          # short quoted text; untrusted data
    locator: str | None = None          # e.g. URL or citation for EXTERNAL

    def __post_init__(self) -> None:
        prefix = {EvidenceKind.TRANSCRIPT: "CUE", EvidenceKind.FRAME: "FRM", EvidenceKind.REGION: "ROI",
                  EvidenceKind.OCR: "OCR",
                  EvidenceKind.USER: "USR", EvidenceKind.EXTERNAL: "EXT", EvidenceKind.INFERENCE: "INF"}
        _check_id(self.id, prefix[self.kind])
        _check_time(self.start_seconds, self.end_seconds)
        if self.kind.is_primary:
            if self.source_id is None or self.start_seconds is None:
                raise RecordError(f"{self.id}: primary evidence needs source_id and start_seconds")
            _check_id(self.source_id, "SRC")
        if self.kind in (EvidenceKind.FRAME, EvidenceKind.REGION) and not self.artifact_path:
            raise RecordError(f"{self.id}: frame evidence needs artifact_path")
        if self.artifact_sha256 is not None and not SHA256_PATTERN.fullmatch(self.artifact_sha256):
            raise RecordError(f"{self.id}: artifact_sha256 must be 64 lowercase hex characters")
        if self.kind is EvidenceKind.EXTERNAL and not self.locator:
            raise RecordError(f"{self.id}: external evidence needs a locator")


@dataclass(frozen=True)
class Claim:
    """One atomic statement of knowledge with provenance and status."""
    id: str
    text: str
    origin: Origin
    evidence: tuple[str, ...]
    status: ValidationStatus = ValidationStatus.UNVALIDATED
    confidence: float | None = None     # model-reported, advisory only
    uncertainty: str | None = None      # what is unclear, in words
    contradicts: tuple[str, ...] = field(default_factory=tuple)
    domain: str | None = None           # e.g. "trading"; None for universal

    def __post_init__(self) -> None:
        _check_id(self.id, "CLM")
        if not self.text.strip():
            raise RecordError(f"{self.id}: text must not be empty")
        if self.confidence is not None and not 0.0 <= self.confidence <= 1.0:
            raise RecordError(f"{self.id}: confidence must be within [0, 1]")
        for item in self.contradicts:
            _check_id(item, "CLM")
        if self.status is ValidationStatus.CONFLICTED and not self.contradicts:
            raise RecordError(f"{self.id}: a conflicted claim must name the claims it conflicts with")

    def check_evidence(self, index: dict[str, EvidenceRef]) -> None:
        """Enforce origin-specific evidence rules against an evidence index."""
        missing = [item for item in self.evidence if item not in index]
        if missing:
            raise RecordError(f"{self.id}: unknown evidence {', '.join(missing)}")
        kinds = {index[item].kind for item in self.evidence}
        if self.origin is Origin.SOURCE_CLAIM and not any(k.is_primary for k in kinds):
            raise RecordError(f"{self.id}: a source claim must cite transcript, frame, or OCR evidence")
        if self.origin is Origin.EXTERNAL_VERIFICATION and EvidenceKind.EXTERNAL not in kinds:
            raise RecordError(f"{self.id}: an external verification must cite external evidence")
        if self.origin is Origin.AI_INFERENCE and not self.evidence:
            raise RecordError(f"{self.id}: an inference must cite what it was inferred from")
        if self.status is ValidationStatus.SUPPORTED and not self.evidence:
            raise RecordError(f"{self.id}: supported status requires evidence")


def to_dict(record: Any) -> dict:
    def convert(value: Any) -> Any:
        if isinstance(value, Enum):
            return value.value
        if isinstance(value, tuple):
            return [convert(v) for v in value]
        if isinstance(value, dict):
            return {k: convert(v) for k, v in value.items()}
        return value
    return convert(asdict(record))


def evidence_from_dict(data: dict) -> EvidenceRef:
    return EvidenceRef(**{**data, "kind": EvidenceKind(data["kind"])})


def claim_from_dict(data: dict) -> Claim:
    return Claim(**{
        **data,
        "origin": Origin(data["origin"]),
        "status": ValidationStatus(data.get("status", "unvalidated")),
        "evidence": tuple(data.get("evidence", ())),
        "contradicts": tuple(data.get("contradicts", ())),
    })
