"""Evidence provenance: what is source evidence, what is derived from it, and what a person decided (ADR-039).

The video is the source: its audio, its burned-in captions and its pictures. Subtitle files made by speech
recognition, OCR text and model output are *derived*. Two derived artifacts of the same source channel are one
witness, not two: a Whisper subtitle and a second Whisper run hear the same audio with similar models and can share
the same mistake. Agreement therefore counts source channels, never the number of machine outputs.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

PROVENANCE_VERSION = "evidence-provenance-v1"
ORIGINAL, DERIVED, HUMAN = "original", "derived", "human"


@dataclass(frozen=True)
class EvidenceKind:
    name: str
    tier: str                         # original | derived | human
    derived_from: tuple[str, ...]     # direct inputs
    channel: str | None               # the source channel it witnesses: audio | caption | visual


KINDS = {k.name: k for k in (
    EvidenceKind("original_video", ORIGINAL, (), None),
    EvidenceKind("original_audio", ORIGINAL, ("original_video",), "audio"),
    EvidenceKind("embedded_caption", ORIGINAL, ("original_video",), "caption"),
    EvidenceKind("retained_frame", ORIGINAL, ("original_video",), "visual"),
    EvidenceKind("visual_observation", DERIVED, ("retained_frame",), "visual"),
    EvidenceKind("supplied_transcript", DERIVED, ("original_audio",), "audio"),          # origin not declared
    EvidenceKind("whisper_generated_srt", DERIVED, ("original_audio",), "audio"),
    EvidenceKind("local_asr_output", DERIVED, ("original_audio",), "audio"),
    EvidenceKind("local_ocr_output", DERIVED, ("embedded_caption",), "caption"),
    EvidenceKind("machine_reconciled_transcript", DERIVED, ("whisper_generated_srt", "local_ocr_output",
                                                            "local_asr_output"), None),
    EvidenceKind("human_reviewed_correction", HUMAN, ("original_video",), None),
    EvidenceKind("human_verified_transcript", HUMAN, ("original_video",), None),
)}
# What the owner may declare about supplied subtitle files. Nothing is inferred from a file name.
TRANSCRIPT_ORIGINS = ("whisper_generated_srt", "supplied_transcript")


def channels(kinds: Iterable[str]) -> set[str]:
    """Distinct source channels behind some evidence kinds. Unknown kinds are an error, not a witness."""
    return {KINDS[k].channel for k in kinds if KINDS[k].channel is not None}


def is_derived(kind: str) -> bool:
    return KINDS[kind].tier == DERIVED


__all__ = ["PROVENANCE_VERSION", "KINDS", "TRANSCRIPT_ORIGINS", "EvidenceKind", "channels", "is_derived",
           "ORIGINAL", "DERIVED", "HUMAN"]
