"""Evidence support is described in separate dimensions (ADR-041)."""
from __future__ import annotations

import json
import unittest

from uvle.learning import provisional as pr
from uvle.learning.records import SYNTHESIS_PROMPT_VERSION, VISUAL_PROMPT_VERSION

CUE = {"comparisons": [], "open": [], "text": "nilai 40 sampai 65 persen"}


def cue(**agree):
    return CUE | {"comparisons": [pr.comparison(k, v, "test") for k, v in agree.items()]}


def support(ids, cues=None, frames=("FRM-1",), status="supported", **rec):
    return pr.classify_support({"evidence_ids": ids, "statement": "s"} | rec, {"CUE-1": CUE} if cues is None else cues,
                               status=status, frames=frames)


class SupportTests(unittest.TestCase):
    def test_citing_a_cue_and_a_frame_is_not_agreement(self):
        s = support(["CUE-1", "FRM-1"])
        self.assertEqual(s["labels"], ["cue_cited", "frame_cited"])
        self.assertEqual(s["dimensions"]["machine_agreement"]["status"], "not_compared")
        self.assertEqual(s["dimensions"]["machine_agreement"]["comparisons"], [])

    def test_agreement_needs_a_comparison_and_names_it(self):
        s = support(["CUE-1", "FRM-1"], {"CUE-1": cue(caption_text=True)})
        agreement = s["dimensions"]["machine_agreement"]
        self.assertEqual((agreement["status"], agreement["comparisons"][0]["source"], agreement["comparisons"][0]["derived"]),
                         ("agrees", "test", True))
        self.assertIn("cue_text_matches_caption", s["labels"])
        self.assertEqual(support(["CUE-1"], {"CUE-1": cue(caption_text=False)})["dimensions"]["machine_agreement"]["status"],
                         "does_not_agree")
        two = support(["CUE-1", "CUE-2"], {"CUE-1": cue(caption_text=True), "CUE-2": CUE})       # one never compared
        self.assertNotIn("cue_text_matches_caption", two["labels"])

    def test_two_recognisers_are_one_witness(self):
        s = support(["CUE-1"], {"CUE-1": cue(second_asr=True)})
        self.assertEqual(s["dimensions"]["machine_agreement"]["status"], "partial_or_same_channel")
        self.assertEqual(s["dimensions"]["machine_agreement"]["comparisons"][0]["channel"], "audio")

    def test_evidence_that_does_not_exist(self):
        s = support(["CUE-9", "FRM-9"])
        self.assertEqual(s["labels"], ["missing_evidence"])
        self.assertEqual(s["dimensions"]["evidence_availability"], {"status": "missing", "missing": ["CUE-9", "FRM-9"]})
        self.assertIn("missing_evidence", support([])["labels"])
        val = {"records": [{"status": "supported", "reasons": []}], "counts": {}}
        out = pr.annotate({"records": [{"evidence_ids": ["CUE-1", "FRM-9"]}]}, val,
                          {"cues": {"CUE-1": {"text": "a b"}}, "frames": {}})
        self.assertEqual(out["records"][0]["status"], "rejected")

    def test_no_dimension_implies_another(self):
        s = support(["CUE-1", "FRM-1"], {"CUE-1": cue(caption_text=True, second_asr=True)})
        d = s["dimensions"]
        self.assertEqual((d["semantic_support"]["status"], d["human_review"]["status"], d["external_verification"]["status"],
                          d["practical_validation"]["status"]),
                         ("not_assessed", "not_reviewed", "not_verified", "not_validated"))

    def test_a_number_is_described_part_by_part(self):
        s = support(["CUE-1"], numeric={"value_kind": "narrated", "values_text": ["40", "65"], "unit": "%",
                                        "measured_quantity": "q", "anchor": "start", "anchor_ambiguous": True})
        num = s["dimensions"]["semantic_support"]["numeric"]
        self.assertEqual(set(num), {"value", "unit", "anchor", "direction", "condition", "applicable_exception"})
        self.assertTrue(num["value"]["literal_in_cited_cues"])
        self.assertEqual((num["value"]["status"], num["anchor"]["status"], num["direction"]["status"]),
                         ("not_assessed", "ambiguous", "not_stated_separately"))
        other = support(["CUE-1"], numeric={"value_kind": "narrated", "values_text": ["41"], "measured_quantity": "q"})
        self.assertFalse(other["dimensions"]["semantic_support"]["numeric"]["value"]["literal_in_cited_cues"])

    def test_model_inputs_did_not_change(self):
        # Labels are computed after the call: no prompt or schema version moves, so no paid pass becomes stale.
        self.assertEqual((VISUAL_PROMPT_VERSION, SYNTHESIS_PROMPT_VERSION, pr.PROVISIONAL_PROMPT_VERSION),
                         ("learn-visual-v1", "learn-synthesis-v1", "learn-synthesis-provisional-v1"))
        json.dumps(support(["CUE-1"]))


if __name__ == "__main__":
    unittest.main()
