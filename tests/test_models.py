import json
import unittest

import tests  # noqa: F401  (sets sys.path)
from uvle.core.models import (Claim, EvidenceKind, EvidenceRef, Origin, RecordError, SourceRecord,
                              ValidationStatus, claim_from_dict, evidence_from_dict, to_dict)

SHA = "a" * 64


def cue(i="0001", start=10.0):
    return EvidenceRef(f"CUE-{i}", EvidenceKind.TRANSCRIPT, "SRC-001", start, start + 3, excerpt="text")


class EvidenceTests(unittest.TestCase):
    def test_source_record_requires_valid_hash_and_id(self):
        SourceRecord("SRC-001", "Episode 1", SHA, 600.0, "sources/ep1.mp4")
        with self.assertRaises(RecordError):
            SourceRecord("SRC-001", "Episode 1", "nothex", 600.0, "x")
        with self.assertRaises(RecordError):
            SourceRecord("VID-001", "Episode 1", SHA, 600.0, "x")

    def test_primary_evidence_requires_source_and_timestamp(self):
        with self.assertRaises(RecordError):
            EvidenceRef("CUE-0001", EvidenceKind.TRANSCRIPT)
        with self.assertRaises(RecordError):
            EvidenceRef("FRM-0001", EvidenceKind.FRAME, "SRC-001", 5.0)  # no artifact
        EvidenceRef("FRM-0001", EvidenceKind.FRAME, "SRC-001", 5.0, artifact_path="frames/frm-0001.jpg",
                    artifact_sha256=SHA)

    def test_prefix_must_match_kind(self):
        with self.assertRaises(RecordError):
            EvidenceRef("FRM-0001", EvidenceKind.TRANSCRIPT, "SRC-001", 1.0)

    def test_time_order_enforced(self):
        with self.assertRaises(RecordError):
            EvidenceRef("CUE-0001", EvidenceKind.TRANSCRIPT, "SRC-001", 10.0, 5.0)

    def test_external_requires_locator(self):
        with self.assertRaises(RecordError):
            EvidenceRef("EXT-0001", EvidenceKind.EXTERNAL)


class ClaimTests(unittest.TestCase):
    def setUp(self):
        self.index = {
            "CUE-0001": cue(),
            "INF-0001": EvidenceRef("INF-0001", EvidenceKind.INFERENCE, excerpt="reasoning"),
            "EXT-0001": EvidenceRef("EXT-0001", EvidenceKind.EXTERNAL, locator="https://example.org/doc"),
        }

    def test_source_claim_must_cite_primary_evidence(self):
        Claim("CLM-0001", "x", Origin.SOURCE_CLAIM, ("CUE-0001",)).check_evidence(self.index)
        with self.assertRaises(RecordError):
            Claim("CLM-0002", "x", Origin.SOURCE_CLAIM, ("INF-0001",)).check_evidence(self.index)

    def test_external_verification_must_cite_external(self):
        with self.assertRaises(RecordError):
            Claim("CLM-0001", "x", Origin.EXTERNAL_VERIFICATION, ("CUE-0001",)).check_evidence(self.index)
        Claim("CLM-0001", "x", Origin.EXTERNAL_VERIFICATION, ("EXT-0001",)).check_evidence(self.index)

    def test_inference_needs_basis_and_unknown_ids_rejected(self):
        with self.assertRaises(RecordError):
            Claim("CLM-0001", "x", Origin.AI_INFERENCE, ()).check_evidence(self.index)
        with self.assertRaises(RecordError):
            Claim("CLM-0001", "x", Origin.SOURCE_CLAIM, ("CUE-9999",)).check_evidence(self.index)

    def test_default_status_is_unvalidated(self):
        self.assertIs(Claim("CLM-0001", "x", Origin.SOURCE_CLAIM, ("CUE-0001",)).status,
                      ValidationStatus.UNVALIDATED)

    def test_conflict_must_name_counterpart_and_confidence_bounded(self):
        with self.assertRaises(RecordError):
            Claim("CLM-0001", "x", Origin.SOURCE_CLAIM, ("CUE-0001",), status=ValidationStatus.CONFLICTED)
        Claim("CLM-0001", "x", Origin.SOURCE_CLAIM, ("CUE-0001",), status=ValidationStatus.CONFLICTED,
              contradicts=("CLM-0002",))
        with self.assertRaises(RecordError):
            Claim("CLM-0001", "x", Origin.SOURCE_CLAIM, ("CUE-0001",), confidence=1.5)

    def test_empty_text_rejected(self):
        with self.assertRaises(RecordError):
            Claim("CLM-0001", "  ", Origin.SOURCE_CLAIM, ("CUE-0001",))

    def test_json_round_trip(self):
        claim = Claim("CLM-0001", "Support holds", Origin.SOURCE_CLAIM, ("CUE-0001",),
                      uncertainty="timeframe not stated", domain="trading")
        data = json.loads(json.dumps(to_dict(claim)))
        self.assertEqual(claim_from_dict(data), claim)
        ref = cue()
        self.assertEqual(evidence_from_dict(json.loads(json.dumps(to_dict(ref)))), ref)


if __name__ == "__main__":
    unittest.main()
