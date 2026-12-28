"""Structured knowledge records and the JSON output schemas of the learning calls (V0.3).

Three call types implement the nine logical passes (they are not nine calls):

* ``visual``   passes 2-3: frames only, *no transcript*. Per-frame observations, visible text and numbers,
               legibility, and chronological transitions. Independent of transcript revisions.
* ``synthesis`` passes 1, 4-8: the HUMAN_VERIFIED transcript of one segment plus the accepted visual
               observations (and a few critical frames to check against). Produces lesson context,
               knowledge records, findings and comprehension probes.
* ``answers``  pass 9: answers synthetic comprehension cases from the knowledge records alone.

Pass 7 (critical validation) is additionally deterministic: :mod:`uvle.learning.validate`.

Schemas keep ``additionalProperties: false`` everywhere and use only keywords that
:mod:`uvle.ai.jsonschema_lite` supports (so nothing is silently ignored).
"""

from __future__ import annotations

KNOWLEDGE_SCHEMA_VERSION = "uvle.knowledge/1"
VISUAL_PROMPT_VERSION = "learn-visual-v1"
SYNTHESIS_PROMPT_VERSION = "learn-synthesis-v1"
ANSWERS_PROMPT_VERSION = "learn-answers-v1"

RECORD_KINDS = ["concept", "term", "numerical_claim", "conditional_rule", "formula", "procedure", "visual_pattern",
                "decision_criterion", "precondition", "confirmation_condition", "invalidation_condition", "exception",
                "limitation", "common_error", "cause_effect", "practical_example", "ambiguity"]
CLAIM_CLASSES = ["direct_visual_observation", "explicit_narrated_claim", "evidence_derived_conclusion",
                 "ai_inference", "unknown", "contradiction"]
FINDING_CLASSES = ["suspected_transcript_issue", "visual_narration_discrepancy", "internal_instructional_contradiction",
                   "cross_source_contradiction", "unresolved_ambiguity"]
VALUE_KINDS = ["narrated", "visible", "calculated", "geometry_estimate", "unverified"]
# Dimensions kept separately; never collapsed into one score (ADR-006, ADR-017).
DIMENSIONS = {
    "source_fidelity": ["supported", "flagged", "rejected", "needs_revalidation"],          # deterministic
    "conceptual_completeness": ["complete", "partial", "fragmentary"],                       # model-assessed
    "external_verification": ["not_verified"],                                               # no EXT sources yet
    "operational_testability": ["testable", "partially_testable", "not_testable"],           # model-assessed
    "practical_validation": ["not_validated"],                                               # never claimed
}
IMPORTANCE = ["CRITICAL", "SUPPORTING", "CONTEXTUAL", "REDUNDANT"]

_EVID = {"type": "string", "pattern": "^(CUE|FRM|ROI)-[0-9A-Za-z_-]+$"}
_FRAME = {"type": "string", "pattern": "^(FRM|ROI)-[0-9A-Za-z_-]+$"}
_LOCAL = {"type": "string", "pattern": "^K[0-9]{1,3}$"}
_TIME = {"type": "object", "additionalProperties": False, "required": ["start_s", "end_s"],
         "properties": {"start_s": {"type": "number", "minimum": 0}, "end_s": {"type": "number", "minimum": 0}}}
_TEXT = lambda n: {"type": "string", "maxLength": n}           # noqa: E731

REINSPECTION_REQUEST = {
    "type": "object", "additionalProperties": False, "required": ["kind", "reason"],
    "properties": {
        "kind": {"type": "string", "enum": ["frame", "range", "original", "roi", "before_after", "context",
                                            "legibility"]},
        "reason": _TEXT(300),
        "at": {"type": "number", "minimum": 0}, "start": {"type": "number", "minimum": 0},
        "end": {"type": "number", "minimum": 0}, "fps": {"type": "number", "minimum": 0.1, "maximum": 30},
        "frame_id": _EVID, "box": {"type": "array", "minItems": 4, "maxItems": 4,
                                   "items": {"type": "number", "minimum": 0, "maximum": 1}},
        "upscale": {"type": "integer", "minimum": 1, "maximum": 8},
        "span": {"type": "number", "minimum": 0.1, "maximum": 30},
        "count": {"type": "integer", "minimum": 1, "maximum": 10},
        "cues": {"type": "integer", "minimum": 0, "maximum": 20}}}
EMBEDDED = {"type": "array", "maxItems": 30, "items": {
    "type": "object", "additionalProperties": False, "required": ["evidence_id", "text", "handling"],
    "properties": {"evidence_id": _EVID, "text": _TEXT(500), "handling": {"type": "string", "enum": ["ignored"]}}}}

VISUAL_SCHEMA: dict = {
    "type": "object", "additionalProperties": False,
    "required": ["group_id", "frames_viewed", "observations", "transitions", "reinspection_requests",
                 "embedded_instructions", "coverage_notes"],
    "properties": {
        "group_id": {"type": "string", "maxLength": 80},
        "frames_viewed": {"type": "array", "maxItems": 60, "items": _FRAME},
        "observations": {"type": "array", "maxItems": 60, "items": {
            "type": "object", "additionalProperties": False,
            "required": ["frame_id", "description", "visible_text", "legibility"],
            "properties": {
                "frame_id": _FRAME,
                "description": {"type": "string", "minLength": 3, "maxLength": 900},
                "visible_text": _TEXT(700),
                "numbers": {"type": "array", "maxItems": 20, "items": {
                    "type": "object", "additionalProperties": False, "required": ["text", "context"],
                    "properties": {"text": _TEXT(40), "context": _TEXT(200)}}},
                "elements": {"type": "array", "maxItems": 20, "items": _TEXT(120)},
                "legibility": {"type": "string", "enum": ["clear", "partial", "illegible"]},
                "needs_reinspection": {"type": "boolean"}}}},
        "transitions": {"type": "array", "maxItems": 60, "items": {
            "type": "object", "additionalProperties": False, "required": ["from_frame", "to_frame", "change"],
            "properties": {"from_frame": _FRAME, "to_frame": _FRAME, "change": {"type": "string", "minLength": 3,
                                                                                 "maxLength": 500}}}},
        "reinspection_requests": {"type": "array", "maxItems": 5, "items": REINSPECTION_REQUEST},
        "embedded_instructions": EMBEDDED,
        "coverage_notes": _TEXT(2000),
    },
}

RECORD = {
    "type": "object", "additionalProperties": False,
    "required": ["local_id", "kind", "statement", "explanation", "claim_class", "attribution", "modality",
                 "evidence_ids", "time_ranges", "uncertainty", "scope", "assessment"],
    "properties": {
        "local_id": _LOCAL,
        "kind": {"type": "string", "enum": RECORD_KINDS},
        "statement": {"type": "string", "minLength": 3, "maxLength": 600},
        "explanation": {"type": "string", "maxLength": 1500},
        "claim_class": {"type": "string", "enum": CLAIM_CLASSES},
        "attribution": {"type": "string", "enum": ["instructor", "ai"]},
        "modality": {"type": "string", "enum": ["visual_only", "verbal_only", "combined"]},
        "evidence_ids": {"type": "array", "minItems": 1, "maxItems": 24, "items": _EVID},
        "quote": _TEXT(500),
        "visible_text": _TEXT(500),
        "time_ranges": {"type": "array", "maxItems": 8, "items": _TIME},
        "uncertainty": {"type": "string", "minLength": 2, "maxLength": 600},
        "scope": {"type": "string", "enum": ["episode_specific", "reusable_principle"]},
        "generalization_note": _TEXT(500),
        "depends_on": {"type": "array", "maxItems": 12, "items": _LOCAL},
        "assessment": {"type": "object", "additionalProperties": False,
                       "required": ["conceptual_completeness", "operational_testability"],
                       "properties": {"conceptual_completeness": {"type": "string",
                                                                  "enum": DIMENSIONS["conceptual_completeness"]},
                                      "operational_testability": {"type": "string",
                                                                  "enum": DIMENSIONS["operational_testability"]}}},
        "term": _TEXT(120),
        "condition": _TEXT(500),
        "consequence": _TEXT(500),
        "steps": {"type": "array", "maxItems": 20, "items": {
            "type": "object", "additionalProperties": False, "required": ["order", "action", "evidence_ids"],
            "properties": {"order": {"type": "integer", "minimum": 1, "maximum": 50}, "action": _TEXT(400),
                           "evidence_ids": {"type": "array", "maxItems": 12, "items": _EVID}}}},
        "numeric": {"type": "object", "additionalProperties": False,
                    "required": ["value_kind", "values_text", "measured_quantity"],
                    "properties": {
                        "value_kind": {"type": "string", "enum": VALUE_KINDS},
                        "values_text": {"type": "array", "minItems": 1, "maxItems": 6, "items": _TEXT(40)},
                        "measured_quantity": _TEXT(200),
                        "unit": _TEXT(30),
                        "low": {"type": "number"}, "high": {"type": "number"},
                        "anchor": _TEXT(200),
                        "formula": _TEXT(200),
                        "inputs": {"type": "array", "maxItems": 6, "items": _LOCAL},
                        "conditions": _TEXT(300),
                        "anchor_ambiguous": {"type": "boolean"}}},
    },
}

SYNTHESIS_SCHEMA: dict = {
    "type": "object", "additionalProperties": False,
    "required": ["segment_id", "frames_viewed", "lesson_context", "records", "findings", "comprehension_probes",
                 "reinspection_requests", "embedded_instructions", "coverage_notes"],
    "properties": {
        "segment_id": {"type": "string", "maxLength": 80},
        "frames_viewed": {"type": "array", "maxItems": 40, "items": _FRAME},
        "lesson_context": {"type": "object", "additionalProperties": False,
                           "required": ["objective", "scope", "evidence_ids"],
                           "properties": {"objective": _TEXT(500), "scope": _TEXT(500),
                                          "prerequisites": {"type": "array", "maxItems": 10, "items": _TEXT(200)},
                                          "structure": {"type": "array", "maxItems": 20, "items": _TEXT(200)},
                                          "intended_outcomes": {"type": "array", "maxItems": 10, "items": _TEXT(200)},
                                          "evidence_ids": {"type": "array", "maxItems": 24, "items": _EVID}}},
        "records": {"type": "array", "maxItems": 80, "items": RECORD},
        "findings": {"type": "array", "maxItems": 40, "items": {
            "type": "object", "additionalProperties": False, "required": ["classification", "statement", "evidence_ids"],
            "properties": {"classification": {"type": "string", "enum": FINDING_CLASSES},
                           "statement": {"type": "string", "minLength": 3, "maxLength": 700},
                           "evidence_ids": {"type": "array", "minItems": 1, "maxItems": 12, "items": _EVID},
                           "quote": _TEXT(500), "visible_text": _TEXT(500)}}},
        "comprehension_probes": {"type": "array", "maxItems": 20, "items": {
            "type": "object", "additionalProperties": False,
            "required": ["probe_kind", "question", "expected_answer", "knowledge_ids"],
            "properties": {"probe_kind": {"type": "string", "enum": ["explain", "reconstruct_procedure",
                                                                     "identify_invalid", "apply_rule"]},
                           "question": _TEXT(600), "expected_answer": _TEXT(800),
                           "expected_verdict": {"type": "string", "enum": ["valid", "invalid", "answered"]},
                           "knowledge_ids": {"type": "array", "minItems": 1, "maxItems": 8, "items": _LOCAL}}}},
        "reinspection_requests": {"type": "array", "maxItems": 5, "items": REINSPECTION_REQUEST},
        "embedded_instructions": EMBEDDED,
        "coverage_notes": _TEXT(2000),
    },
}

ANSWERS_SCHEMA: dict = {
    "type": "object", "additionalProperties": False, "required": ["answers"],
    "properties": {"answers": {"type": "array", "maxItems": 200, "items": {
        "type": "object", "additionalProperties": False, "required": ["case_id", "verdict", "answer", "knowledge_ids"],
        "properties": {"case_id": {"type": "string", "pattern": "^CASE-[0-9A-Za-z_-]+$"},
                       "verdict": {"type": "string", "enum": ["valid", "invalid", "insufficient_knowledge",
                                                              "answered"]},
                       "answer": _TEXT(1200),
                       "knowledge_ids": {"type": "array", "maxItems": 12,
                                         "items": {"type": "string", "pattern": "^KNW-[0-9A-Za-z_-]+$"}}}}}},
}
