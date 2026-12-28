"""Component interfaces (structural Protocols).

Each pipeline component in docs/SYSTEM_ARCHITECTURE.md has one interface
here. V0.1 defines the contracts only; implementations start in V0.2. The
interfaces are deliberately narrow: components exchange files in a workspace
and records from ``uvle.core.models``, never live objects from each other.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Protocol, runtime_checkable

from .models import Claim, EvidenceRef, SourceRecord


@dataclass(frozen=True)
class StageResult:
    stage: str
    status: str                 # "complete" | "failed" | "paused" | "skipped"
    outputs: tuple[str, ...]    # workspace-relative paths produced
    detail: dict[str, Any]


@runtime_checkable
class SourceManager(Protocol):
    """Register original videos by content hash without modifying them."""
    def register(self, path: Path) -> SourceRecord: ...
    def verify(self, source: SourceRecord) -> bool: ...


@runtime_checkable
class Preprocessor(Protocol):
    """Probe media and derive working artifacts (audio, thumbnails) into the workspace."""
    def probe(self, source: SourceRecord) -> dict[str, Any]: ...
    def extract_audio(self, source: SourceRecord, target: Path) -> Path: ...


@runtime_checkable
class VisualExtractor(Protocol):
    """Adaptive frame selection: periodic + RGB scene change + transcript cues, deduplicated."""
    def select_frames(self, source: SourceRecord, cue_hints: Iterable[EvidenceRef]) -> list[EvidenceRef]: ...
    def reinspect(self, source: SourceRecord, start: float, end: float, fps: float) -> list[EvidenceRef]: ...


@runtime_checkable
class TranscriptParser(Protocol):
    """Produce timestamped transcript cues from embedded/sidecar subtitles or local ASR."""
    def transcript(self, source: SourceRecord) -> list[EvidenceRef]: ...


@runtime_checkable
class TemporalAligner(Protocol):
    """Group cues and frames into timestamped segments."""
    def align(self, cues: list[EvidenceRef], frames: list[EvidenceRef]) -> list[dict[str, Any]]: ...


@runtime_checkable
class ModelRunner(Protocol):
    """Run one bounded, schema-constrained task through an approved AI interface."""
    def run(self, task_id: str, prompt: str, json_schema: dict, attachments: list[Path]) -> dict[str, Any]: ...


@runtime_checkable
class KnowledgeExtractor(Protocol):
    """Turn an aligned segment into candidate claims citing evidence ids."""
    def extract(self, segment: dict[str, Any], evidence: dict[str, EvidenceRef]) -> list[Claim]: ...


@runtime_checkable
class EvidenceValidator(Protocol):
    """Deterministic checks: evidence exists, timestamps match, numbers and quotes appear in the source."""
    def validate(self, claim: Claim, evidence: dict[str, EvidenceRef]) -> Claim: ...


@runtime_checkable
class KnowledgeRepository(Protocol):
    """Persistent SQLite store of sources, evidence, claims, and their history."""
    def put_claims(self, claims: Iterable[Claim]) -> None: ...
    def claims(self, *, source_id: str | None = None, status: str | None = None) -> list[Claim]: ...


@runtime_checkable
class CrossEpisodeIntegrator(Protocol):
    """Merge knowledge across episodes; link duplicates, preserve contradictions."""
    def integrate(self, source_ids: list[str]) -> list[Claim]: ...


@runtime_checkable
class SkillCompiler(Protocol):
    """Compile validated knowledge into an Agent Skill folder (SKILL.md + references)."""
    def compile(self, name: str, claims: list[Claim], output: Path) -> Path: ...


@runtime_checkable
class PracticalEvaluator(Protocol):
    """Apply a compiled skill to held-out cases and score the result."""
    def evaluate(self, skill: Path, cases: Path) -> dict[str, Any]: ...


@runtime_checkable
class BatchOrchestrator(Protocol):
    """Sequential, resumable execution of stages across videos with checkpoints."""
    def run(self, workspace: Path, *, resume: bool) -> list[StageResult]: ...
