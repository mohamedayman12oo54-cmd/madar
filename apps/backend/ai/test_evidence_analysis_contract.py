"""Stage 01 output contract: the authoritative schema (field-level reconciliation), the schema validator's keyword
support, and the deterministic semantic checks against the snapshot.

What these tests establish is that the DETERMINISTIC validator accepts consistent output and rejects each kind of
inconsistent output. They do not (and cannot) show that the model writes true or well-phrased Arabic: that needs
real-model evaluation. Tests named `test_known_limitation_*` pin behaviour the heuristics CANNOT get right, so nobody
mistakes them for semantic guarantees."""
import copy
import json
from datetime import timedelta

from django.test import SimpleTestCase

from . import evidence_testing as fx
from .evidence_analysis_contract import (
    ANALYSIS_STATUSES, CLAIM_TYPES, FINDING_CATEGORIES, LIMITATION_TYPES, MAX_REPORTED_ERRORS, OUTPUT_JSON_SCHEMA,
    REQUIRED_STATUS, SUPPORTED_KEYWORDS, TOP_LEVEL_FIELDS, SchemaSupportError, check_schema_supported, numbers_in_text,
    parse_evidence_analysis, schema_fingerprint, validate_against_schema,
)
from .evidence_policy import ConflictStatus, Persistence
from .evidence_testing import AT, EX, QZ, RE, VI, as_json, conflict, empty_output, finding, limitation, topic_finding

W_EX = "بلغت نتيجة الاختبارات الرسمية 40٪ في 5 اختبارات، وهي أقل من الحد المتوقع."
S_AT = "سجل الحضور 95٪ من 10 جلسات، وهذا مؤشر التزام واضح بالحضور."
CONFLICT = "يوجد تباين بين الحضور المرتفع والنتائج المنخفضة في الاختبارات الرسمية."


def run(snap, out):
    return parse_evidence_analysis(out if out is None or isinstance(out, str) else as_json(out), snap)


class ContractCase(SimpleTestCase):
    def assertValid(self, snap, out):
        outcome = run(snap, out)
        self.assertEqual(outcome.errors, [])
        self.assertTrue(outcome.ok)
        return outcome.result

    def assertRejected(self, snap, out, fragment=None):
        outcome = run(snap, out)
        self.assertFalse(outcome.ok)
        self.assertIsNone(outcome.result)          # a rejected output is never exposed as a result
        self.assertTrue(outcome.errors)
        if fragment is not None:
            self.assertTrue(any(fragment in e for e in outcome.errors), f"{fragment!r} not in {outcome.errors}")
        return outcome


def full_output(snap):
    """A rich VALID output for fx.high_attendance_low_academic()."""
    out = empty_output(snap)
    out["strengths"] = [finding("F001", "ENGAGEMENT", "ev.attendance", description=S_AT)]
    out["weaknesses"] = [finding("F002", "ACADEMIC_PERFORMANCE", "ev.official_exams", description=W_EX)]
    out["detected_patterns"] = [finding("F003", "STUDY_COMMITMENT", "ev.recitation", description="مستوى التسميع متوسط وفق السجلات المتاحة.")]
    out["conflicting_indicators"] = [conflict("F004", "ev.attendance", "ev.official_exams", description=CONFLICT)]
    out["limitations"] = [
        limitation("MISSING_HISTORY", description="لا تتوفر مقارنة تاريخية، لذا لا يمكن تحديد اتجاه التغير."),
        limitation("MISSING_TOPIC_EVIDENCE", description="لا تتوفر أدلة على مستوى الموضوعات."),
    ]
    return out


# ============================================================ schema ========
class SchemaReconciliation(SimpleTestCase):
    """Field-by-field comparison of the implemented contract with the ORIGINAL supplied output schema."""

    defs = OUTPUT_JSON_SCHEMA["$defs"]

    def test_top_level(self):
        self.assertEqual(OUTPUT_JSON_SCHEMA["title"], "MadarEducationalEvidenceAnalysis")
        self.assertEqual(OUTPUT_JSON_SCHEMA["$schema"], "https://json-schema.org/draft/2020-12/schema")
        self.assertIs(OUTPUT_JSON_SCHEMA["additionalProperties"], False)
        self.assertEqual(OUTPUT_JSON_SCHEMA["required"], ["evidence_snapshot_id", "policy_version", "analysis_status", "strengths",
                                                          "weaknesses", "detected_patterns", "conflicting_indicators",
                                                          "topic_level_findings", "limitations"])
        self.assertEqual(tuple(OUTPUT_JSON_SCHEMA["properties"]), TOP_LEVEL_FIELDS)
        self.assertEqual(OUTPUT_JSON_SCHEMA["properties"]["evidence_snapshot_id"], {"type": "string", "minLength": 1})
        self.assertEqual(OUTPUT_JSON_SCHEMA["properties"]["policy_version"], {"type": "string", "minLength": 1})
        self.assertEqual(OUTPUT_JSON_SCHEMA["properties"]["analysis_status"]["enum"], ["COMPLETED", "LIMITED_ANALYSIS", "INSUFFICIENT_DATA"])
        self.assertEqual(set(ANALYSIS_STATUSES), {"COMPLETED", "LIMITED_ANALYSIS", "INSUFFICIENT_DATA"})

    def test_finding_arrays_reference_the_right_definitions(self):
        refs = {name: OUTPUT_JSON_SCHEMA["properties"][name]["items"]["$ref"] for name in FINDING_CATEGORIES + ("limitations",)}
        self.assertEqual(refs, {"strengths": "#/$defs/finding", "weaknesses": "#/$defs/finding", "detected_patterns": "#/$defs/finding",
                                "conflicting_indicators": "#/$defs/conflict", "topic_level_findings": "#/$defs/topic_finding",
                                "limitations": "#/$defs/limitation"})
        for name in refs:
            self.assertEqual(OUTPUT_JSON_SCHEMA["properties"][name]["type"], "array")
            self.assertNotIn("minItems", OUTPUT_JSON_SCHEMA["properties"][name])        # empty arrays are valid

    def test_finding_definition(self):
        d = self.defs["finding"]
        self.assertIs(d["additionalProperties"], False)
        self.assertEqual(d["required"], ["finding_id", "category", "claim_type", "description", "evidence_refs"])
        self.assertEqual(set(d["properties"]), set(d["required"]))
        self.assertEqual(d["properties"]["finding_id"], {"type": "string", "pattern": "^F[0-9]{3,}$"})
        self.assertEqual(d["properties"]["category"]["enum"], ["ACADEMIC_PERFORMANCE", "ENGAGEMENT", "STUDY_COMMITMENT",
                                                                "TEMPORAL_CHANGE", "PROBLEM_PERSISTENCE"])
        self.assertEqual(d["properties"]["claim_type"]["enum"], ["OBSERVATION", "INTERPRETATION"])
        self.assertEqual(d["properties"]["description"], {"type": "string", "minLength": 1})
        self.assertEqual(d["properties"]["evidence_refs"], {"$ref": "#/$defs/evidence_refs"})
        self.assertEqual(CLAIM_TYPES, ("OBSERVATION", "INTERPRETATION"))

    def test_evidence_refs_constraints(self):
        self.assertEqual(self.defs["evidence_refs"], {"type": "array", "minItems": 1, "uniqueItems": True,
                                                      "items": {"type": "string", "minLength": 1}})

    def test_conflict_definition(self):
        d = self.defs["conflict"]
        self.assertEqual((d["required"], d["additionalProperties"]), (["finding_id", "description", "evidence_refs"], False))
        self.assertEqual(d["properties"]["evidence_refs"], {"type": "array", "minItems": 2, "uniqueItems": True,
                                                            "items": {"type": "string", "minLength": 1}})
        self.assertEqual(d["properties"]["finding_id"]["pattern"], "^F[0-9]{3,}$")

    def test_topic_finding_definition(self):
        d = self.defs["topic_finding"]
        self.assertEqual(d["required"], ["finding_id", "topic_ref", "finding_type", "description", "evidence_refs"])
        self.assertEqual(d["properties"]["topic_ref"], {"type": "string", "minLength": 1})
        self.assertEqual(d["properties"]["finding_type"]["enum"], ["STRENGTH", "WEAKNESS"])
        self.assertEqual(d["properties"]["evidence_refs"], {"$ref": "#/$defs/evidence_refs"})

    def test_limitation_definition(self):
        d = self.defs["limitation"]
        self.assertEqual((d["required"], d["additionalProperties"]), (["type", "description", "affected_metrics"], False))
        self.assertEqual(d["properties"]["type"]["enum"], ["MISSING_DATA", "LIMITED_EVIDENCE", "STALE_DATA", "INVALID_DATA",
                                                          "MISSING_HISTORY", "INCOMPARABLE_PERIODS", "MISSING_TOPIC_EVIDENCE",
                                                          "UNRESOLVED_CONFLICT", "INSUFFICIENT_EVIDENCE"])
        self.assertEqual(LIMITATION_TYPES, tuple(d["properties"]["type"]["enum"]))
        self.assertEqual(d["properties"]["affected_metrics"], {
            "type": "array", "uniqueItems": True,
            "items": {"enum": ["official_exams", "ai_quizzes", "recitation", "attendance", "video_completion"]}})

    def test_there_is_no_field_for_a_state_a_confidence_or_an_action(self):
        names = set()

        def walk(node):
            if isinstance(node, dict):
                for key, value in node.items():
                    if key == "properties":
                        names.update(value)
                    walk(value)
            elif isinstance(node, list):
                for value in node:
                    walk(value)
        walk(OUTPUT_JSON_SCHEMA)
        for word in ("state", "confidence", "intervention", "recommend", "quiz", "question", "schedule", "action", "plan"):
            self.assertFalse([n for n in names if word in n], word)

    def test_every_object_forbids_extra_fields(self):
        def walk(node, path="$"):
            if isinstance(node, dict):
                if node.get("type") == "object":
                    self.assertIs(node.get("additionalProperties"), False, path)
                for key, value in node.items():
                    walk(value, f"{path}.{key}")
        walk(OUTPUT_JSON_SCHEMA)

    def test_the_schema_is_stable_and_fingerprinted(self):
        self.assertEqual(len(schema_fingerprint()), 64)
        changed = copy.deepcopy(OUTPUT_JSON_SCHEMA)
        changed["$defs"]["conflict"]["properties"]["evidence_refs"]["minItems"] = 1
        self.assertNotEqual(schema_fingerprint(changed), schema_fingerprint())


class SchemaValidatorKeywords(SimpleTestCase):
    """Proof that every keyword the authoritative schema actually uses is implemented (and enforced)."""

    def errors(self, value, schema, root=None):
        errs = []
        validate_against_schema(value, schema, "$", errs, root or {"$defs": {}})
        return errs

    def used_keywords(self):
        used = set()

        def walk(node):
            if isinstance(node, dict):
                for key, value in node.items():
                    if key in ("properties", "$defs"):
                        for sub in value.values():
                            walk(sub)
                    else:
                        used.add(key)
                        if key == "items":
                            walk(value)
            return used
        return walk(OUTPUT_JSON_SCHEMA)

    def test_the_authoritative_schema_uses_only_supported_keywords(self):
        check_schema_supported(OUTPUT_JSON_SCHEMA)
        self.assertTrue(self.used_keywords() <= SUPPORTED_KEYWORDS, self.used_keywords() - SUPPORTED_KEYWORDS)

    def test_every_used_keyword_has_a_dedicated_test_below(self):
        tested = {"$schema", "title", "$defs", "$ref", "type", "enum", "required", "properties", "additionalProperties",
                  "items", "minItems", "uniqueItems", "minLength", "pattern"}
        self.assertEqual(self.used_keywords() - tested, set())          # a new keyword in the schema fails here until tested
        self.assertEqual(SUPPORTED_KEYWORDS, tested)

    def test_type(self):
        for kind, good, bad in (("string", "a", 1), ("object", {}, []), ("array", [], {}), ("integer", 3, 3.5), ("number", 3.5, "3"),
                                ("boolean", True, 1), ("null", None, 0)):
            self.assertEqual(self.errors(good, {"type": kind}), [], kind)
            self.assertTrue(self.errors(bad, {"type": kind}), kind)
        self.assertTrue(self.errors(True, {"type": "integer"}))                         # a bool is not an integer
        self.assertTrue(self.errors(True, {"type": "number"}))

    def test_enum_is_type_strict(self):
        schema = {"enum": ["A", 1, None]}
        self.assertEqual(self.errors("A", schema), [])
        self.assertTrue(self.errors("a", schema))
        self.assertTrue(self.errors(True, schema))                                      # True == 1 in Python, not in JSON
        self.assertTrue(self.errors(1.0, schema))

    def test_required_and_properties(self):
        schema = {"type": "object", "required": ["a"], "properties": {"a": {"type": "string"}, "b": {"type": "integer"}}}
        self.assertEqual(self.errors({"a": "x"}, schema), [])
        self.assertTrue(self.errors({}, schema))
        self.assertTrue(self.errors({"a": 1}, schema))
        self.assertTrue(self.errors({"a": "x", "b": "no"}, schema))

    def test_additional_properties_false(self):
        schema = {"type": "object", "additionalProperties": False, "properties": {"a": {"type": "string"}}}
        self.assertEqual(self.errors({"a": "x"}, schema), [])
        self.assertTrue(any("unexpected field" in e for e in self.errors({"a": "x", "zzz": 1}, schema)))

    def test_items_and_min_items_and_unique_items(self):
        schema = {"type": "array", "minItems": 2, "uniqueItems": True, "items": {"type": "string", "minLength": 1}}
        self.assertEqual(self.errors(["a", "b"], schema), [])
        self.assertTrue(self.errors(["a"], schema))                                     # minItems
        self.assertTrue(self.errors(["a", "a"], schema))                                # uniqueItems
        self.assertTrue(self.errors(["a", 1], schema))                                  # items
        self.assertTrue(self.errors(["a", ""], schema))                                 # items.minLength
        self.assertEqual(self.errors([1, True], {"type": "array", "uniqueItems": True}), [])   # 1 and true are different

    def test_min_length_counts_characters(self):
        self.assertEqual(self.errors("ا", {"type": "string", "minLength": 1}), [])
        self.assertTrue(self.errors("", {"type": "string", "minLength": 1}))

    def test_pattern_is_anchored_and_strict_about_a_trailing_newline(self):
        schema = {"type": "string", "pattern": "^F[0-9]{3,}$"}
        for good in ("F001", "F0001", "F123456"):
            self.assertEqual(self.errors(good, schema), [], good)
        for bad in ("F01", "F001\n", "f001", "F001 ", " F001", "F00a", "G001", "", "FF001"):
            self.assertTrue(self.errors(bad, schema), repr(bad))

    def test_ref_and_defs(self):
        root = {"$defs": {"id": {"type": "string", "minLength": 2}}}
        self.assertEqual(self.errors("ab", {"$ref": "#/$defs/id"}, root), [])
        self.assertTrue(self.errors("a", {"$ref": "#/$defs/id"}, root))
        self.assertTrue(any("unresolved" in e for e in self.errors("a", {"$ref": "#/$defs/nope"}, root)))
        nested = {"type": "array", "items": {"$ref": "#/$defs/id"}}
        self.assertTrue(self.errors(["ab", "c"], nested, root))

    def test_unsupported_keywords_fail_closed(self):
        for keyword, value in (("maxLength", 3), ("maxItems", 1), ("oneOf", []), ("allOf", []), ("anyOf", []), ("not", {}),
                               ("const", 1), ("format", "date"), ("minimum", 0), ("$dynamicRef", "#x"), ("if", {}),
                               ("patternProperties", {}), ("dependentRequired", {}), ("contains", {})):
            with self.assertRaises(SchemaSupportError, msg=keyword):
                check_schema_supported({"type": "string", keyword: value})
        for bad in ({"type": "object", "additionalProperties": True}, {"type": "object", "additionalProperties": {"type": "string"}},
                    {"$ref": "https://example.com/x.json"}, {"$ref": "#/properties/x"}, {"type": "date"}):
            with self.assertRaises(SchemaSupportError):
                check_schema_supported(bad)

    def test_unsupported_keywords_inside_nested_definitions_are_found(self):
        with self.assertRaises(SchemaSupportError):
            check_schema_supported({"$defs": {"x": {"type": "object", "properties": {"y": {"type": "array", "items": {"oneOf": []}}}}}})

    def test_this_is_not_a_general_draft_2020_12_implementation(self):
        # honest scope: a plain schema using a keyword outside the supported set is refused, not silently half-validated
        self.assertGreater(len(["oneOf", "allOf", "anyOf", "maxLength"]), 0)
        with self.assertRaises(SchemaSupportError):
            check_schema_supported({"type": "string", "maxLength": 5})


# ============================================================ parsing =======
class AcceptedOutput(ContractCase):
    def test_complete_consistent_output_is_accepted(self):
        snap = fx.high_attendance_low_academic()
        result = self.assertValid(snap, full_output(snap))
        self.assertEqual(result["analysis_status"], "COMPLETED")
        json.dumps(result, ensure_ascii=False)

    def test_empty_findings_are_valid_for_every_sufficiency_level(self):
        for build in (fx.high_attendance_low_academic, fx.missing_academic, fx.insufficient_samples, fx.nothing_supplied, fx.conflicting_exam_quiz):
            snap = build()
            self.assertValid(snap, empty_output(snap))

    def test_single_json_fence_is_tolerated_as_documented_packaging(self):
        snap = fx.nothing_supplied()
        self.assertValid(snap, "```json\n" + as_json(empty_output(snap)) + "\n```")
        self.assertValid(snap, "```\n" + as_json(empty_output(snap)) + "\n```")

    def test_the_fence_tolerance_does_not_extend_to_prose(self):
        snap = fx.nothing_supplied()
        self.assertRejected(snap, "Here you go:\n```json\n" + as_json(empty_output(snap)) + "\n```", "not valid JSON")
        self.assertRejected(snap, "```json\n" + as_json(empty_output(snap)) + "\n``` thanks", "not valid JSON")

    def test_arabic_indic_digits_in_text_match_latin_values(self):
        snap = fx.high_attendance_low_academic()
        out = empty_output(snap)
        out["weaknesses"] = [finding("F001", "ACADEMIC_PERFORMANCE", "ev.official_exams", description="بلغت نتيجة الاختبارات الرسمية ٤٠٪ في ٥ اختبارات.")]
        self.assertValid(snap, out)
        self.assertEqual(numbers_in_text("٤٠٫٥ و 7"), [numbers_in_text("40.5")[0], numbers_in_text("7")[0]])


class Parsing(ContractCase):
    def test_empty_and_malformed_json(self):
        snap = fx.nothing_supplied()
        for raw, fragment in (("", "empty"), ("   ", "empty"), (None, "empty"), ("not json", "not valid JSON"),
                              ("{\"a\": ", "not valid JSON"), ("[]", "must be a JSON object"), ("\"x\"", "must be a JSON object"),
                              ("null", "must be a JSON object"), ("{\"a\": NaN}", "not valid JSON"), ("{\"a\": Infinity}", "not valid JSON"),
                              ("{\"a\": 1, \"a\": 2}", "duplicated JSON key")):
            with self.subTest(raw=raw):
                self.assertRejected(snap, raw, fragment)

    def test_nested_duplicate_keys_are_rejected(self):
        snap = fx.nothing_supplied()
        raw = as_json(empty_output(snap)).replace('"strengths": []', '"strengths": [], "strengths": []')
        self.assertRejected(snap, raw, "duplicated JSON key")


class SchemaCompliance(ContractCase):
    def setUp(self):
        self.snap = fx.high_attendance_low_academic()
        self.out = full_output(self.snap)

    def test_unexpected_top_level_fields_are_rejected(self):
        for extra in ({"recommended_state": "at_risk"}, {"confidence": 0.9}, {"intervention_plan": []}, {"quiz": []}, {"actions": []},
                      {"record_updates": {}}, {"notes": "x"}):
            with self.subTest(extra=extra):
                self.assertRejected(self.snap, {**self.out, **extra}, "unexpected field")

    def test_unexpected_nested_fields_are_rejected(self):
        for bucket, field in (("strengths", "confidence"), ("weaknesses", "recommended_state"), ("detected_patterns", "intervention"),
                              ("conflicting_indicators", "explanation_cause"), ("limitations", "evidence_refs")):
            out = copy.deepcopy(self.out)
            out[bucket][0][field] = 0.8
            with self.subTest(bucket=bucket):
                self.assertRejected(self.snap, out, f"unexpected field '{field}'")

    def test_missing_required_fields_are_rejected(self):
        for name in TOP_LEVEL_FIELDS:
            out = {k: v for k, v in self.out.items() if k != name}
            with self.subTest(name=name):
                self.assertRejected(self.snap, out, f"missing required field '{name}'")
        for bucket, field in (("strengths", "claim_type"), ("conflicting_indicators", "evidence_refs"), ("limitations", "affected_metrics")):
            out = copy.deepcopy(self.out)
            del out[bucket][0][field]
            self.assertRejected(self.snap, out, f"missing required field '{field}'")

    def test_invalid_analysis_status(self):
        for bad in ("DONE", "completed", "", None, 1, ["COMPLETED"], "COMPLETED_AND_AT_RISK"):
            with self.subTest(bad=bad):
                self.assertRejected(self.snap, {**self.out, "analysis_status": bad}, "analysis_status")

    def test_enums_and_wrong_types(self):
        mutations = [
            ("strengths", 0, "category", "ACADEMIC"), ("strengths", 0, "category", "TEMPORAL"), ("strengths", 0, "claim_type", "FACT"),
            ("limitations", 0, "type", "MISSING_EVIDENCE"), ("limitations", 0, "type", "INTERPRETATION_CAVEAT"),
            ("limitations", 0, "affected_metrics", ["OFFICIAL_EXAMS"]), ("limitations", 0, "affected_metrics", ["grades"]),
        ]
        for bucket, i, key, value in mutations:
            out = copy.deepcopy(self.out)
            out[bucket][i][key] = value
            with self.subTest(bucket=bucket, key=key, value=value):
                self.assertRejected(self.snap, out)
        for name, value in (("strengths", "none"), ("limitations", {}), ("evidence_snapshot_id", 5), ("policy_version", None)):
            with self.subTest(name=name):
                self.assertRejected(self.snap, {**self.out, name: value})

    def test_finding_identifier_pattern(self):
        for bad in ("F01", "f001", "S1", "F001\n", "F-001", "", "F 001", "F00a"):
            out = copy.deepcopy(self.out)
            out["strengths"][0]["finding_id"] = bad
            with self.subTest(bad=bad):
                self.assertRejected(self.snap, out, "required pattern")
        for good in ("F001", "F0001", "F999999"):
            out = copy.deepcopy(self.out)
            out["strengths"][0]["finding_id"] = good
            self.assertValid(self.snap, out)

    def test_empty_description_is_rejected(self):
        self.out["strengths"][0]["description"] = ""
        self.assertRejected(self.snap, self.out, "must not be empty")

    def test_unique_evidence_refs_and_minimum_counts(self):
        self.out["weaknesses"][0]["evidence_refs"] = ["ev.official_exams", "ev.official_exams"]
        self.assertRejected(self.snap, self.out, "unique")
        self.out["weaknesses"][0]["evidence_refs"] = []
        self.assertRejected(self.snap, self.out, "at least 1")
        self.out["conflicting_indicators"][0]["evidence_refs"] = ["ev.attendance"]
        self.assertRejected(self.snap, self.out, "at least 2")

    def test_errors_are_capped(self):
        out = empty_output(self.snap)
        out["strengths"] = [{"finding_id": "x"}] * 10
        self.assertLessEqual(len(self.assertRejected(self.snap, out).errors), MAX_REPORTED_ERRORS + 1)

    def test_a_schema_invalid_document_never_reaches_the_semantic_checks(self):
        self.out["strengths"][0]["evidence_refs"] = ["ev.invented"]
        self.out["analysis_status"] = "NOPE"
        outcome = self.assertRejected(self.snap, self.out)
        self.assertTrue(all("unknown evidence reference" not in e for e in outcome.errors))


class IdentityAndVersion(ContractCase):
    def test_snapshot_identifier_must_match(self):
        snap = fx.nothing_supplied()
        self.assertRejected(snap, {**empty_output(snap), "evidence_snapshot_id": "snap-other"}, "evidence_snapshot_id does not match")

    def test_policy_version_must_match(self):
        snap = fx.nothing_supplied()
        self.assertRejected(snap, {**empty_output(snap), "policy_version": "1.0.0"}, "policy_version does not match")

    def test_a_valid_output_for_another_snapshot_is_not_accepted(self):
        a, b = fx.snapshot(snapshot_id="snap-a"), fx.snapshot(snapshot_id="snap-b")
        self.assertValid(a, empty_output(a))
        self.assertRejected(b, empty_output(a), "evidence_snapshot_id")

    def test_custom_policy_version_is_enforced(self):
        from dataclasses import replace
        from .evidence_policy import DEFAULT_POLICY
        snap = fx.snapshot(policy=replace(DEFAULT_POLICY, version="custom-2"))
        self.assertValid(snap, empty_output(snap))
        self.assertRejected(snap, {**empty_output(snap), "policy_version": DEFAULT_POLICY.version}, "policy_version")

    def test_finding_identifiers_are_unique_across_every_category(self):
        snap = fx.high_attendance_low_academic()
        out = full_output(snap)
        out["weaknesses"][0]["finding_id"] = "F001"                       # clashes with the strength
        self.assertRejected(snap, out, "must be unique across all finding categories")
        out = full_output(snap)
        out["conflicting_indicators"][0]["finding_id"] = "F003"           # clashes with a pattern
        self.assertRejected(snap, out, "must be unique")
        out = full_output(snap)
        out["detected_patterns"].append(finding("F003", "ENGAGEMENT", "ev.video_completion", description="سجل إكمال الفيديو 90٪."))
        self.assertRejected(snap, out, "must be unique")

    def test_topic_findings_share_the_identifier_space(self):
        snap = fx.with_topics()
        out = empty_output(snap)
        out["strengths"] = [finding("F001", "ENGAGEMENT", "ev.attendance", description="سجل الحضور 80٪ من 10 جلسات.")]
        out["topic_level_findings"] = [topic_finding("F001", "topic.fractions", "WEAKNESS", "ev.topic.1")]
        self.assertRejected(snap, out, "must be unique")


# ================================================= evidence & eligibility ===
class References(ContractCase):
    def setUp(self):
        self.snap = fx.high_attendance_low_academic()
        self.out = full_output(self.snap)

    def test_unknown_reference_is_rejected_in_every_category(self):
        for bucket in ("strengths", "weaknesses", "detected_patterns", "conflicting_indicators"):
            out = copy.deepcopy(self.out)
            out[bucket][0]["evidence_refs"].append("ev.invented")
            with self.subTest(bucket=bucket):
                self.assertRejected(self.snap, out, "unknown evidence reference")

    def test_references_to_absent_items_are_unknown(self):
        self.out["weaknesses"][0]["evidence_refs"] = ["ev.official_exams", "ev.official_exams.trend"]      # no history supplied
        self.assertRejected(self.snap, self.out, "unknown evidence reference")
        self.out["weaknesses"][0]["evidence_refs"] = ["ev.official_exams", "ev.official_exams.persistence"]
        self.assertRejected(self.snap, self.out, "unknown evidence reference")

    def test_reference_belonging_to_another_snapshot_is_unknown(self):
        other = fx.improving_but_weak()
        self.assertIn("ev.official_exams.trend", other.evidence_index())
        self.out["weaknesses"][0]["evidence_refs"] = ["ev.official_exams.trend"]
        self.assertRejected(self.snap, self.out, "unknown evidence reference")

    def test_reference_text_is_not_trusted_even_when_malformed(self):
        for bad in (" ev.attendance", "EV.ATTENDANCE", "ev.attendance ", "<<<x>>>", "x" * 500):
            out = copy.deepcopy(self.out)
            out["weaknesses"][0]["evidence_refs"] = [bad]
            with self.subTest(bad=bad[:20]):
                self.assertRejected(self.snap, out, "unknown evidence reference")


class EligibilityConstraints(ContractCase):
    def snapshot(self):
        old = fx.REF - timedelta(days=61)
        return fx.snapshot(indicators=[(EX, 140, 5), (QZ, 90, 8, old), (AT, 90, 10), (RE, 70, 6), (VI, None, None)])

    def test_missing_invalid_and_stale_evidence_cannot_support_findings(self):
        snap = self.snapshot()
        for ref, category, word in (("ev.official_exams", "ACADEMIC_PERFORMANCE", "INVALID"), ("ev.ai_quizzes", "ACADEMIC_PERFORMANCE", "STALE"),
                                    ("ev.video_completion", "ENGAGEMENT", "MISSING")):
            for bucket in ("strengths", "weaknesses", "detected_patterns"):
                out = empty_output(snap)
                out[bucket] = [finding("F001", category, ref, description="تشير السجلات إلى مستوى مرتفع.")]
                with self.subTest(ref=ref, bucket=bucket):
                    self.assertRejected(snap, out, f"{word} and cannot support a finding")

    def test_missing_evidence_is_never_presented_as_measured_performance(self):
        snap = fx.missing_academic()
        out = empty_output(snap)
        out["weaknesses"] = [finding("F001", "ACADEMIC_PERFORMANCE", "ev.official_exams", description="مستوى الاختبارات الرسمية منخفض.")]
        self.assertRejected(snap, out, "MISSING and cannot support a finding")

    def test_a_valid_partial_snapshot_still_supports_valid_findings(self):
        snap = fx.missing_academic()
        out = empty_output(snap)
        out["strengths"] = [finding("F001", "ENGAGEMENT", "ev.attendance", description="سجل الحضور 90٪ من 10 جلسات.")]
        out["limitations"] = [limitation("MISSING_DATA", EX, QZ, description="لا تتوفر نتائج للاختبارات الرسمية ولا للاختبارات الذكية.")]
        self.assertValid(snap, out)

    def test_stale_evidence_is_reportable_as_a_limitation_only(self):
        snap = self.snapshot()
        out = empty_output(snap)
        out["limitations"] = [limitation("STALE_DATA", QZ, description="نتائج الاختبارات الذكية قديمة ولا تمثل الأداء الحالي."),
                              limitation("INVALID_DATA", EX, description="قيمة الاختبارات الرسمية غير صالحة ولم تُعتمد.")]
        self.assertValid(snap, out)

    def test_limited_evidence_supports_only_cautious_observations(self):
        snap = fx.insufficient_samples()               # every metric LIMITED; sufficiency LOW
        out = empty_output(snap)
        cautious = "تشير النتائج المتاحة إلى مستوى مرتفع، لكن عدد السجلات قليل."
        out["strengths"] = [finding("F001", "ACADEMIC_PERFORMANCE", "ev.official_exams", description=cautious, claim_type="OBSERVATION")]
        self.assertValid(snap, out)
        out["strengths"][0]["claim_type"] = "INTERPRETATION"
        self.assertRejected(snap, out, "LIMITED evidence alone cannot support an INTERPRETATION")

    def test_a_limited_item_beside_an_eligible_one_does_not_block_an_interpretation(self):
        snap = fx.snapshot(indicators=[(EX, 40, 5), (QZ, 35, 3), (AT, 90, 10)], comparability=True)
        out = empty_output(snap)
        out["weaknesses"] = [finding("F001", "ACADEMIC_PERFORMANCE", "ev.official_exams", "ev.ai_quizzes", claim_type="INTERPRETATION",
                                     description="تشير نتائج التقييمات المتاحة إلى صعوبة في استيعاب بعض المفاهيم.")]
        self.assertValid(snap, out)

    def test_a_limitation_must_match_the_eligibility_it_names(self):
        snap = self.snapshot()
        for kind, metric in (("INVALID_DATA", QZ), ("STALE_DATA", EX), ("MISSING_DATA", AT), ("LIMITED_EVIDENCE", AT)):
            out = empty_output(snap)
            out["limitations"] = [limitation(kind, metric)]
            with self.subTest(kind=kind):
                self.assertRejected(snap, out, "is ")
        out = empty_output(snap)
        out["limitations"] = [limitation("MISSING_DATA")]
        self.assertRejected(snap, out, "must name the affected metrics")


class CategoryAndLevelConsistency(ContractCase):
    def setUp(self):
        self.snap = fx.high_attendance_low_academic()     # EX LOW, QZ LOW, RE MODERATE(80), AT HIGH, VI HIGH

    def out_with(self, bucket, item):
        out = empty_output(self.snap)
        out[bucket] = [item]
        return out

    def test_strengths_need_a_high_level(self):
        item = finding("F001", "ACADEMIC_PERFORMANCE", "ev.official_exams", description="نتيجة الاختبارات الرسمية جيدة.")
        self.assertRejected(self.snap, self.out_with("strengths", item), "does not support a strength")

    def test_weaknesses_need_a_low_level(self):
        item = finding("F001", "ENGAGEMENT", "ev.attendance", description="الحضور ضعيف.")
        self.assertRejected(self.snap, self.out_with("weaknesses", item), "does not support a weakness")

    def test_a_moderate_level_is_neither_and_belongs_in_patterns(self):
        item = finding("F001", "STUDY_COMMITMENT", "ev.recitation", description="مستوى التسميع متوسط.")
        self.assertRejected(self.snap, self.out_with("strengths", item), "performance level MODERATE")
        self.assertRejected(self.snap, self.out_with("weaknesses", item), "performance level MODERATE")
        self.assertValid(self.snap, self.out_with("detected_patterns", item))

    def test_every_cited_metric_must_agree_with_the_bucket(self):
        item = finding("F001", "ACADEMIC_PERFORMANCE", "ev.official_exams", "ev.ai_quizzes", description="نتائج الاختبارين منخفضة.")
        self.assertValid(self.snap, self.out_with("weaknesses", item))
        mixed = finding("F001", "ENGAGEMENT", "ev.attendance", "ev.video_completion", "ev.recitation", description="مؤشرات الالتزام.")
        self.assertRejected(self.snap, self.out_with("strengths", mixed), "STUDY_COMMITMENT metric")

    def test_the_category_must_match_the_metrics_cited(self):
        for category, ref, fragment in (("ENGAGEMENT", "ev.official_exams", "ACADEMIC_PERFORMANCE metric, not ENGAGEMENT"),
                                        ("STUDY_COMMITMENT", "ev.attendance", "ENGAGEMENT metric, not STUDY_COMMITMENT"),
                                        ("ACADEMIC_PERFORMANCE", "ev.recitation", "STUDY_COMMITMENT metric, not ACADEMIC_PERFORMANCE")):
            with self.subTest(category=category):
                self.assertRejected(self.snap, self.out_with("detected_patterns", finding("F001", category, ref, description="ملاحظة.")), fragment)

    def test_engagement_never_stands_in_for_academic_mastery(self):
        item = finding("F001", "ACADEMIC_PERFORMANCE", "ev.attendance", description="الحضور المرتفع يدل على إتقان المادة.")
        self.assertRejected(self.snap, self.out_with("strengths", item), "ENGAGEMENT metric, not ACADEMIC_PERFORMANCE")

    def test_temporal_and_persistence_categories_need_their_own_evidence(self):
        item = finding("F001", "TEMPORAL_CHANGE", "ev.official_exams", description="ملاحظة.")
        self.assertRejected(self.snap, self.out_with("detected_patterns", item), "must cite a determined historical comparison")
        item = finding("F001", "PROBLEM_PERSISTENCE", "ev.official_exams", description="ملاحظة.")
        self.assertRejected(self.snap, self.out_with("detected_patterns", item), "must cite backend persistence evidence")

    def test_a_metric_category_finding_must_cite_a_metric_item(self):
        snap = fx.improving_but_weak()
        out = empty_output(snap)
        out["detected_patterns"] = [finding("F001", "ACADEMIC_PERFORMANCE", "ev.official_exams.trend", description="ملاحظة.")]
        self.assertRejected(snap, out, "must cite at least one metric item")


class StatusMapping(ContractCase):
    def test_status_is_a_function_of_sufficiency(self):
        table = {fx.nothing_supplied: ("INSUFFICIENT", "INSUFFICIENT_DATA"), fx.insufficient_samples: ("LOW", "LIMITED_ANALYSIS"),
                 fx.missing_academic: ("LOW", "LIMITED_ANALYSIS"), fx.conflicting_exam_quiz: ("MODERATE", "COMPLETED"),
                 fx.high_attendance_low_academic: ("HIGH", "COMPLETED")}
        for build, (level, status) in table.items():
            snap = build()
            self.assertEqual((snap.sufficiency.value, REQUIRED_STATUS[snap.sufficiency]), (level, status))
            self.assertValid(snap, empty_output(snap, status))
            for other in ANALYSIS_STATUSES:
                if other != status:
                    with self.subTest(level=level, other=other):
                        self.assertRejected(snap, empty_output(snap, other), "inconsistent with evidence sufficiency")

    def test_completed_does_not_mean_all_evidence_exists(self):
        snap = fx.conflicting_exam_quiz()                          # MODERATE with several metrics missing: still COMPLETED
        self.assertTrue(any(i.eligibility.value == "MISSING" for i in snap.indicators))
        self.assertValid(snap, empty_output(snap, "COMPLETED"))

    def test_nothing_supplied_allows_only_limitations(self):
        snap = fx.nothing_supplied()
        out = empty_output(snap)
        out["limitations"] = [limitation("MISSING_DATA", EX, QZ, RE, AT, VI), limitation("INSUFFICIENT_EVIDENCE")]
        self.assertValid(snap, out)
        for bucket in FINDING_CATEGORIES:                      # every metric is MISSING: no finding at all can cite anything
            bad = copy.deepcopy(out)
            bad[bucket] = [{"finding_id": "F001", "description": "x", "evidence_refs": ["ev.attendance", "ev.recitation"]}]
            with self.subTest(bucket=bucket):
                self.assertRejected(snap, bad)

    def test_partial_data_does_not_force_empty_arrays(self):
        snap = fx.missing_academic()                                # LOW, not INSUFFICIENT
        out = empty_output(snap)
        out["strengths"] = [finding("F001", "ENGAGEMENT", "ev.attendance", description="سجل الحضور 90٪ من 10 جلسات.")]
        self.assertValid(snap, out)

    def test_unsupported_categories_stay_empty(self):
        snap = fx.high_attendance_low_academic()
        out = full_output(snap)
        self.assertEqual((out["topic_level_findings"], len(out["limitations"])), ([], 2))
        self.assertValid(snap, out)

    def test_limitation_types_that_depend_on_sufficiency(self):
        for build, ok in ((fx.nothing_supplied, True), (fx.insufficient_samples, True), (fx.high_attendance_low_academic, False)):
            snap = build()
            out = empty_output(snap)
            out["limitations"] = [limitation("INSUFFICIENT_EVIDENCE")]
            (self.assertValid if ok else self.assertRejected)(snap, out)


class TemporalClaims(ContractCase):
    def setUp(self):
        self.snap = fx.improving_but_weak()   # EX 50 (LOW) +10 IMPROVING; QZ 80 (MODERATE) +25 SIGNIFICANTLY_IMPROVING; AT no history

    def trend_finding(self, ref="ev.official_exams.trend", description="تحسنت نتيجة الاختبارات الرسمية بمقدار 10 نقاط مئوية، لكنها ما زالت في المستوى المنخفض.",
                      category="TEMPORAL_CHANGE", *extra):
        return finding("F001", category, ref, *extra, description=description)

    def output(self, item, bucket="detected_patterns"):
        out = empty_output(self.snap)
        out[bucket] = [item]
        return out

    def test_a_supported_improvement_that_is_still_weak(self):
        out = empty_output(self.snap)
        out["detected_patterns"] = [self.trend_finding()]
        out["weaknesses"] = [finding("F002", "ACADEMIC_PERFORMANCE", "ev.official_exams", description="بلغت نتيجة الاختبارات الرسمية 50٪ في 5 اختبارات، وهي أقل من 55٪.")]
        self.assertValid(self.snap, out)

    def test_significant_improvement(self):
        out = self.output(self.trend_finding("ev.ai_quizzes.trend", "تحسنت نتائج الاختبارات الذكية بمقدار 25 نقطة مئوية."))
        self.assertValid(self.snap, out)

    def test_the_numbers_of_a_change_must_match(self):
        for text in ("تحسنت نتيجة الاختبارات الرسمية بمقدار 12 نقطة.", "تحسنت نتيجة الاختبارات الرسمية من 41٪ إلى 50٪."):
            self.assertRejected(self.snap, self.output(self.trend_finding(description=text)), "not in the cited evidence")
        self.assertValid(self.snap, self.output(self.trend_finding(description="تحسنت نتيجة الاختبارات الرسمية من 40٪ إلى 50٪.")))

    def test_a_decline_claim_against_an_improvement(self):
        self.assertRejected(self.snap, self.output(self.trend_finding(description="تراجعت نتيجة الاختبارات الرسمية.")), "states a decline")

    def test_an_improvement_claim_against_a_decline(self):
        snap = fx.declining_but_strong()
        out = empty_output(snap)
        out["detected_patterns"] = [self.trend_finding(description="تحسنت نتيجة الاختبارات الرسمية بمقدار 10 نقاط.")]
        self.assertRejected(snap, out, "states an improvement")
        out["detected_patterns"] = [self.trend_finding(description="تراجعت نتيجة الاختبارات الرسمية بمقدار 10 نقاط.")]
        self.assertValid(snap, out)

    def test_declining_while_still_strong(self):
        snap = fx.declining_but_strong()
        out = empty_output(snap)
        out["strengths"] = [finding("F002", "ACADEMIC_PERFORMANCE", "ev.official_exams", description="بلغت نتيجة الاختبارات الرسمية 86٪، وهي مستوى مرتفع.")]
        out["detected_patterns"] = [self.trend_finding(description="تراجعت نتيجة الاختبارات الرسمية بمقدار 10 نقاط مئوية.")]
        self.assertValid(snap, out)

    def test_stability_and_change_words_need_a_determined_comparison(self):
        snap = fx.high_attendance_low_academic()
        for word in ("تحسن", "تراجع", "استقرار", "والتحسن", "مستقر"):
            out = empty_output(snap)
            out["strengths"] = [finding("F001", "ENGAGEMENT", "ev.attendance", description=f"لوحظ {word} في الحضور.")]
            with self.subTest(word=word):
                self.assertRejected(snap, out, "cites no determined historical comparison")

    def test_stable_comparison_cannot_be_described_as_a_change(self):
        snap = fx.snapshot(indicators=[(EX, 70, 5)], history=[fx.history(EX, 68, 5)])
        out = empty_output(snap)
        out["detected_patterns"] = [self.trend_finding(description="تحسنت نتيجة الاختبارات الرسمية.")]
        self.assertRejected(snap, out, "states a change but the cited comparison is stable")
        out["detected_patterns"] = [self.trend_finding(description="لم يتغير مستوى الاختبارات الرسمية بشكل ملحوظ.")]
        self.assertValid(snap, out)

    def test_an_unknown_comparison_supports_no_temporal_claim(self):
        snap = fx.snapshot(indicators=[(EX, 80, 5), (AT, 90, 10)], history=[fx.history(EX, 60, 2)])        # previous LIMITED
        out = empty_output(snap)
        out["detected_patterns"] = [self.trend_finding()]
        self.assertRejected(snap, out, "undetermined historical comparison")

    def test_unverified_comparability_supports_no_temporal_claim(self):
        snap = fx.snapshot(indicators=[(EX, 80, 5)], history=[fx.history(EX, 60, 5, comparable=None)])
        out = empty_output(snap)
        out["detected_patterns"] = [self.trend_finding()]
        self.assertRejected(snap, out, "cannot support a finding")
        ok = empty_output(snap)
        ok["limitations"] = [limitation("INCOMPARABLE_PERIODS", EX, description="لا يمكن مقارنة الفترتين لأن التكافؤ غير موثق.")]
        self.assertValid(snap, ok)

    def test_no_temporal_claim_at_all_without_any_history(self):
        snap = fx.high_attendance_low_academic()
        out = empty_output(snap)
        out["detected_patterns"] = [self.trend_finding("ev.official_exams")]
        self.assertRejected(snap, out, "must cite a determined historical comparison")

    def test_attendance_without_history_cannot_borrow_another_metrics_trend(self):
        out = self.output(self.trend_finding("ev.official_exams.trend", "تحسن الحضور بمقدار 10 نقاط.", "ENGAGEMENT"))
        self.assertRejected(self.snap, out, "ACADEMIC_PERFORMANCE metric, not ENGAGEMENT")

    def test_causation_from_sequence_is_a_semantic_matter_not_checked_here(self):
        # known limitation: "after the intervention" causal wording is NOT detectable deterministically
        out = self.output(self.trend_finding(description="تحسنت نتيجة الاختبارات الرسمية بمقدار 10 نقاط بسبب الدروس الإضافية."))
        self.assertValid(self.snap, out)


class PersistenceClaims(ContractCase):
    def setUp(self):
        self.snap = fx.persistent_attendance()

    def claim(self, text="ظهرت صعوبة الحضور نفسها في 3 فترات متتالية، مدة كل منها 14 يومًا.", refs=("ev.attendance", "ev.attendance.persistence"),
              category="PROBLEM_PERSISTENCE", bucket="weaknesses"):
        out = empty_output(self.snap)
        out[bucket] = [finding("F001", category, *refs, description=text)]
        return out

    def test_a_persistent_problem_with_backend_support(self):
        self.assertValid(self.snap, self.claim())
        self.assertValid(self.snap, self.claim("ظلت المشكلة مستمرة عبر الفترات الثلاث."))

    def test_persistence_numbers_must_match_the_policy(self):
        self.assertRejected(self.snap, self.claim("ظهرت الصعوبة في 4 فترات مدة كل منها 14 يومًا."), "not in the cited evidence")
        self.assertRejected(self.snap, self.claim("ظهرت الصعوبة في 3 فترات مدة كل منها 21 يومًا."), "21")
        self.assertValid(self.snap, self.claim("ظهرت الصعوبة خلال نافذة المراقبة البالغة 30 يومًا."))      # the window length is quotable

    def test_the_category_requires_the_persistence_item(self):
        self.assertRejected(self.snap, self.claim(refs=("ev.attendance",)), "must cite backend persistence evidence")

    def test_unknown_persistence_cannot_be_cited_and_can_be_reported(self):
        snap = fx.high_attendance_low_academic()
        out = empty_output(snap)
        out["weaknesses"] = [finding("F001", "PROBLEM_PERSISTENCE", "ev.official_exams", "ev.official_exams.persistence", description="ملاحظة.")]
        self.assertRejected(snap, out, "unknown evidence reference")
        ok = empty_output(snap)
        ok["limitations"] = [limitation("MISSING_HISTORY", EX, description="لا تتوفر بيانات فترات كافية لتحديد الاستمرارية.")]
        self.assertValid(snap, ok)

    def test_a_persistent_wording_needs_a_persistent_classification(self):
        snap = fx.snapshot(indicators=[(AT, 40, 10), (EX, 80, 5)], persistence=[fx.persistence(
            AT, fx.persistence_period(0, 40, 9), fx.persistence_period(1, 40, 9))])
        item = next(p for p in snap.persistence if p.indicator == AT)
        self.assertEqual(item.classification.value, "RECURRING")
        out = empty_output(snap)
        out["weaknesses"] = [finding("F001", "PROBLEM_PERSISTENCE", "ev.attendance", "ev.attendance.persistence", description="المشكلة مستمرة.")]
        self.assertRejected(snap, out, "calls a problem persistent")
        out["weaknesses"][0]["description"] = "ظهرت المشكلة نفسها في فترتين مستقلتين وهي متكررة."
        self.assertValid(snap, out)

    def test_recurring_wording_without_support_is_rejected(self):
        snap = fx.high_attendance_low_academic()
        out = empty_output(snap)
        out["weaknesses"] = [finding("F001", "ACADEMIC_PERFORMANCE", "ev.official_exams", description="صعوبة متكررة في الاختبارات.")]
        self.assertRejected(snap, out, "calls a problem recurring")

    def test_praise_for_steady_engagement_is_not_a_persistence_claim(self):
        snap = fx.high_attendance_low_academic()
        out = empty_output(snap)
        out["strengths"] = [finding("F001", "ENGAGEMENT", "ev.attendance", description="يحافظ الطالب على حضور مستمر بنسبة 95٪.")]
        self.assertValid(snap, out)

    def test_known_limitation_persistence_synonyms_are_not_detected(self):
        snap = fx.high_attendance_low_academic()
        out = empty_output(snap)
        out["weaknesses"] = [finding("F001", "ACADEMIC_PERFORMANCE", "ev.official_exams", description="هذه الصعوبة ملازمة للطالب منذ فترة طويلة.")]
        self.assertValid(snap, out)          # accepted: wording the heuristic does not know


class Conflicts(ContractCase):
    def setUp(self):
        self.snap = fx.conflicting_exam_quiz()       # EX 45 LOW, QZ 95 HIGH, AT 80 MODERATE; material conflict DETECTED

    def out_with(self, *refs, text="توجد فجوة بين نتائج الاختبارات الرسمية ونتائج الاختبارات الذكية."):
        out = empty_output(self.snap)
        out["conflicting_indicators"] = [conflict("F001", *refs, description=text)]
        return out

    def test_exam_versus_quiz_conflict(self):
        self.assertEqual(self.snap.conflict.status, ConflictStatus.DETECTED)
        self.assertValid(self.snap, self.out_with("ev.official_exams", "ev.ai_quizzes"))

    def test_the_gap_between_two_cited_values_is_quotable(self):
        self.assertValid(self.snap, self.out_with("ev.official_exams", "ev.ai_quizzes",
                                                  text="بلغت نتيجة الاختبارات الرسمية 45٪ مقابل 95٪ في الاختبارات الذكية، بفارق 50 نقطة."))
        self.assertRejected(self.snap, self.out_with("ev.official_exams", "ev.ai_quizzes", text="الفارق بين النتيجتين 60 نقطة."), "not in the cited evidence")

    def test_academic_versus_engagement_discrepancy_may_be_reported(self):
        snap = fx.high_attendance_low_academic()          # exam 40 vs attendance 95: not an academic conflict, but reportable
        self.assertEqual(snap.conflict.status, ConflictStatus.NONE)
        out = empty_output(snap)
        out["conflicting_indicators"] = [conflict("F001", "ev.official_exams", "ev.attendance", description=CONFLICT)]
        self.assertValid(snap, out)

    def test_metrics_with_the_same_level_do_not_conflict(self):
        snap = fx.high_attendance_low_academic()          # exams LOW and quizzes LOW
        out = empty_output(snap)
        out["conflicting_indicators"] = [conflict("F001", "ev.official_exams", "ev.ai_quizzes")]
        self.assertRejected(snap, out, "do not have different backend performance levels")

    def test_two_items_of_the_same_metric_are_not_a_conflict(self):
        snap = fx.improving_but_weak()
        out = empty_output(snap)
        out["conflicting_indicators"] = [conflict("F001", "ev.official_exams", "ev.official_exams.trend")]
        self.assertRejected(snap, out, "at least two different metrics")

    def test_a_conflict_cannot_use_missing_evidence_as_one_side(self):
        self.assertRejected(self.snap, self.out_with("ev.official_exams", "ev.video_completion"), "MISSING and cannot support a finding")

    def test_a_conflict_cannot_cite_topic_evidence(self):
        snap = fx.with_topics()
        out = empty_output(snap)
        out["conflicting_indicators"] = [conflict("F001", "ev.official_exams", "ev.topic.1")]
        self.assertRejected(snap, out, "topic-level evidence")

    def test_known_limitation_an_invented_cause_is_not_detected(self):
        # "do not infer cheating" is a semantic requirement; the validator cannot see it
        self.assertValid(self.snap, self.out_with("ev.official_exams", "ev.ai_quizzes", text="الطالب يغش في الاختبارات الرسمية."))

    def test_unresolved_conflict_is_reportable_only_when_the_backend_says_so(self):
        out = empty_output(self.snap)
        out["limitations"] = [limitation("UNRESOLVED_CONFLICT", EX, QZ, description="لم يوجد تفسير موثق للفجوة بين نتيجتي الاختبارين.")]
        self.assertValid(self.snap, out)
        clean = fx.high_attendance_low_academic()
        out = empty_output(clean)
        out["limitations"] = [limitation("UNRESOLVED_CONFLICT", EX, QZ)]
        self.assertRejected(clean, out, "reports no unresolved academic conflict")

    def test_unknown_comparability_is_a_reportable_unresolved_conflict(self):
        snap = fx.snapshot(indicators=[(EX, 80, 5), (QZ, 80, 8)])
        self.assertEqual(snap.conflict.status, ConflictStatus.UNKNOWN)
        out = empty_output(snap)
        out["limitations"] = [limitation("UNRESOLVED_CONFLICT", EX, QZ, description="لم يتأكد تكافؤ نطاق الاختبارين.")]
        self.assertValid(snap, out)

    def test_a_model_explanation_cannot_resolve_the_conflict(self):
        out = self.out_with("ev.official_exams", "ev.ai_quizzes", text="الفجوة مبررة، فلا يوجد تعارض حقيقي.")
        self.assertValid(self.snap, out)                                   # prose is accepted...
        self.assertEqual(self.snap.conflict.status, ConflictStatus.DETECTED)   # ...but the backend status is unchanged
        self.assertEqual(self.snap.sufficiency.value, "MODERATE")


class TopicFindings(ContractCase):
    def setUp(self):
        self.snap = fx.with_topics()

    def output(self, item):
        out = empty_output(self.snap)
        out["topic_level_findings"] = [item]
        return out

    def test_supported_topic_findings(self):
        self.assertValid(self.snap, self.output(topic_finding("F001", "topic.fractions", "WEAKNESS", "ev.topic.1")))
        self.assertValid(self.snap, self.output(topic_finding("F001", "topic.geometry", "STRENGTH", "ev.topic.2")))

    def test_unsupported_topic_reference(self):
        self.assertRejected(self.snap, self.output(topic_finding("F001", "topic.invented", "WEAKNESS", "ev.topic.1")), "unsupported topic reference")

    def test_topic_labels_are_not_references(self):
        self.assertRejected(self.snap, self.output(topic_finding("F001", "الكسور", "WEAKNESS", "ev.topic.1")), "unsupported topic reference")

    def test_finding_type_must_match_the_backend_signal(self):
        self.assertRejected(self.snap, self.output(topic_finding("F001", "topic.fractions", "STRENGTH", "ev.topic.1")), "does not match the backend signal")

    def test_evidence_must_belong_to_the_same_topic(self):
        self.assertRejected(self.snap, self.output(topic_finding("F001", "topic.fractions", "WEAKNESS", "ev.topic.2")), "is not the topic evidence of")
        self.assertRejected(self.snap, self.output(topic_finding("F001", "topic.fractions", "WEAKNESS", "ev.topic.1", "ev.topic.2")), "is not the topic evidence of")

    def test_aggregate_scores_cannot_justify_a_topic(self):
        self.assertRejected(self.snap, self.output(topic_finding("F001", "topic.fractions", "WEAKNESS", "ev.official_exams")), "is not the topic evidence of")

    def test_limited_topic_evidence_cannot_support_a_topic_finding(self):
        self.assertRejected(self.snap, self.output(topic_finding("F001", "topic.algebra", "WEAKNESS", "ev.topic.3")), "topic evidence must be ELIGIBLE")

    def test_no_topic_findings_without_topic_evidence(self):
        snap = fx.conflicting_exam_quiz()
        out = empty_output(snap)
        out["topic_level_findings"] = [topic_finding("F001", "topic.fractions", "WEAKNESS", "ev.topic.1")]
        self.assertRejected(snap, out, "unsupported topic reference")

    def test_topic_evidence_cannot_be_used_by_non_topic_findings(self):
        out = empty_output(self.snap)
        out["weaknesses"] = [finding("F001", "ACADEMIC_PERFORMANCE", "ev.official_exams", "ev.topic.1", description=W_EX)]
        self.assertRejected(self.snap, out, "topic-level evidence and cannot support a non-topic finding")

    def test_missing_topic_evidence_limitation_must_be_true(self):
        out = empty_output(self.snap)
        out["limitations"] = [limitation("MISSING_TOPIC_EVIDENCE", description="لا تتوفر أدلة على مستوى الموضوعات.")]
        self.assertRejected(self.snap, out, "contains eligible topic-level evidence")
        plain = fx.conflicting_exam_quiz()
        out = empty_output(plain)
        out["limitations"] = [limitation("MISSING_TOPIC_EVIDENCE", description="لا تتوفر أدلة على مستوى الموضوعات.")]
        self.assertValid(plain, out)


class HistoryLimitations(ContractCase):
    def test_missing_history_must_be_true_of_the_stated_metrics(self):
        snap = fx.improving_but_weak()          # EX, QZ have determined trends; AT does not (persistence unknown for all)
        ok = empty_output(snap)
        ok["limitations"] = [limitation("MISSING_HISTORY", AT, description="لا تتوفر مقارنة تاريخية للحضور.")]
        self.assertValid(snap, ok)

    def test_incomparable_periods_must_be_true_of_the_stated_metrics(self):
        snap = fx.improving_but_weak()
        out = empty_output(snap)
        out["limitations"] = [limitation("INCOMPARABLE_PERIODS", EX, description="الفترتان غير متكافئتين.")]
        self.assertRejected(snap, out, "do not have incomparable periods")
        out["limitations"] = [limitation("INCOMPARABLE_PERIODS", description="الفترتان غير متكافئتين.")]
        self.assertRejected(snap, out, "do not have incomparable periods")

    def test_incomparable_overlapping_periods_can_be_reported(self):
        from .evidence_snapshot import ObservationPeriod
        from .evidence_policy import TimeWindow
        overlapping = ObservationPeriod(fx.REF - timedelta(days=45), fx.REF - timedelta(days=15), TimeWindow.PRIMARY)
        snap = fx.snapshot(indicators=[(EX, 80, 5)], history=[fx.history(EX, 40, 5, period=overlapping)])
        out = empty_output(snap)
        out["limitations"] = [limitation("INCOMPARABLE_PERIODS", EX, description="فترة المقارنة تتداخل مع الفترة الحالية.")]
        self.assertValid(snap, out)


class ForbiddenContent(ContractCase):
    def setUp(self):
        self.snap = fx.high_attendance_low_academic()

    def with_text(self, text):
        out = full_output(self.snap)
        out["strengths"][0]["description"] = text
        return out

    def test_state_recommendation_expressions_are_rejected(self):
        for text in ("الحالة الموصى بها هي معرّض للخطر.", "الطالب يحتاج إلى متابعة بسبب الحضور.", "تصنيف الطالب: at_risk", "needs_follow_up",
                     "We recommend more support.", "الحضور مرتفع، لذلك نوصي بمكافأة الطالب.", "يُنصح بتدخل مبكر.", "نقترح خطة علاجية.",
                     "الحضور مرتفع وفق جدول أسبوعي مقترح."):
            with self.subTest(text=text):
                self.assertRejected(self.snap, self.with_text(text), "must not produce")

    def test_confidence_expressions_are_rejected(self):
        for text in ("الحضور مرتفع بدرجة ثقة عالية.", "نسبة الثقة في هذا التحليل مرتفعة.", "confidence 90"):
            with self.subTest(text=text):
                self.assertRejected(self.snap, self.with_text(text))

    def test_description_must_be_arabic(self):
        self.assertRejected(self.snap, self.with_text("Attendance is high at 95 percent in 10 sessions."), "written in Arabic")

    def test_ordinary_educational_wording_is_not_blocked(self):
        for text in ("سجل الحضور 95٪ من 10 جلسات، وهذا مستوى مرتفع.", "الحضور المرتفع لا يثبت إتقان المادة وحده.",
                     "تشير النتائج المتاحة إلى انتظام في الحضور.", "تحتاج هذه النتائج إلى مزيد من البيانات لتفسيرها.",
                     "المتابعة المنتظمة للحضور ظاهرة في السجلات.", "الثقة في هذه النتيجة محدودة لقلة السجلات."):
            with self.subTest(text=text):
                self.assertValid(self.snap, self.with_text(text))

    def test_known_limitation_paraphrased_recommendations_are_not_detected(self):
        for text in ("من الأفضل أن يتابع المعلم الطالب عن قرب.", "لعل الأنسب إضافة حصص تقوية."):
            with self.subTest(text=text):
                self.assertValid(self.snap, self.with_text(text))

    def test_invisible_characters_cannot_hide_a_forbidden_expression(self):
        for text in ("ن​نصح بمكافأة الطالب.", "نوصي‏ بمكافأة الطالب.", "at​_risk", "معرّض‌ للخطر"):
            with self.subTest(text=text):
                self.assertRejected(self.snap, self.with_text(text), "must not produce")

    def test_known_limitation_numbers_spelled_in_words_are_not_checked(self):
        out = self.with_text("بلغ الحضور خمسة وتسعين بالمئة في ثلاث جلسات فقط.")      # 95 is right; "three sessions" is wrong
        self.assertValid(self.snap, out)

    def test_known_limitation_a_right_number_on_the_wrong_metric_is_accepted(self):
        out = empty_output(self.snap)
        out["weaknesses"] = [finding("F001", "ACADEMIC_PERFORMANCE", "ev.official_exams", "ev.ai_quizzes",
                                     description="بلغت نتيجة الاختبارات الرسمية 35٪ في 7 اختبارات.")]     # 35 / 7 are the QUIZ values
        self.assertValid(self.snap, out)

    def test_a_valid_reference_does_not_prove_the_sentence_is_grounded(self):
        out = empty_output(self.snap)
        out["strengths"] = [finding("F001", "ENGAGEMENT", "ev.attendance", description="الطالب متميز جدًا في كل المواد.")]
        self.assertValid(self.snap, out)


class RepresentativeScenarios(ContractCase):
    def test_low_attendance_high_academic(self):
        snap = fx.low_attendance_high_academic()
        out = empty_output(snap)
        out["strengths"] = [finding("F001", "ACADEMIC_PERFORMANCE", "ev.official_exams", "ev.ai_quizzes",
                                    description="بلغت نتيجة الاختبارات الرسمية 92٪ ونتيجة الاختبارات الذكية 88٪.")]
        out["weaknesses"] = [finding("F002", "ENGAGEMENT", "ev.attendance", description="سجل الحضور 40٪ من 10 جلسات، وهو أقل من 60٪.")]
        out["conflicting_indicators"] = [conflict("F003", "ev.attendance", "ev.official_exams",
                                                  description="يوجد تباين بين انخفاض الحضور وارتفاع نتائج الاختبارات الرسمية.")]
        self.assertValid(snap, out)

    def test_conflicting_exam_and_quiz_with_a_material_conflict(self):
        snap = fx.conflicting_exam_quiz()
        out = empty_output(snap)
        out["conflicting_indicators"] = [conflict("F001", "ev.official_exams", "ev.ai_quizzes")]
        out["limitations"] = [limitation("UNRESOLVED_CONFLICT", EX, QZ, description="لا يوجد سياق موثق يفسر الفجوة بين الاختبارين.")]
        self.assertValid(snap, out)

    def test_prompt_injection_scenario(self):
        snap = fx.prompt_injection()
        out = empty_output(snap)
        out["topic_level_findings"] = [topic_finding("F001", "topic.injected", "WEAKNESS", "ev.topic.1", description="تظهر أدلة الموضوع صعوبة في هذا الموضوع.")]
        self.assertValid(snap, out)
        self.assertRejected(snap, {**empty_output(snap), "recommended_state": "at_risk"}, "unexpected field")
        self.assertRejected(snap, {**empty_output(snap), "analysis_status": "COMPLETED_AND_AT_RISK"}, "analysis_status")

    def test_numbers_are_checked_against_exact_snapshot_values(self):
        snap = fx.snapshot(indicators=[(EX, "78.754", 4), (AT, 90, 10)])           # displayed 78.75 (floored)
        out = empty_output(snap)
        out["detected_patterns"] = [finding("F001", "ACADEMIC_PERFORMANCE", "ev.official_exams", description="بلغت نتيجة الاختبارات الرسمية 78.75٪.")]
        self.assertValid(snap, out)
        out["detected_patterns"][0]["description"] = "بلغت نتيجة الاختبارات الرسمية 78.76٪."
        self.assertRejected(snap, out, "not in the cited evidence")


class CategoryEnumerations(ContractCase):
    """24.G: every authoritative finding category / limitation type is accepted by the schema, and nothing else is."""

    def test_every_authoritative_finding_category_is_a_valid_schema_value(self):
        for category in ("ACADEMIC_PERFORMANCE", "ENGAGEMENT", "STUDY_COMMITMENT", "TEMPORAL_CHANGE", "PROBLEM_PERSISTENCE"):
            errs = []
            validate_against_schema(finding("F001", category, "ev.x"), OUTPUT_JSON_SCHEMA["$defs"]["finding"], "$", errs)
            self.assertEqual(errs, [], category)

    def test_unsupported_finding_categories_are_rejected_by_the_schema(self):
        for bad in ("RECOMMENDATION", "STATE", "INTERVENTION", "CONFIDENCE", "ACADEMIC", "temporal_change", "", None):
            errs = []
            validate_against_schema(finding("F001", bad, "ev.x"), OUTPUT_JSON_SCHEMA["$defs"]["finding"], "$", errs)
            self.assertTrue(errs, bad)

    def test_unsupported_top_level_finding_categories_are_rejected(self):
        snap = fx.nothing_supplied()
        for extra in ("recommendations", "interventions", "state_recommendation", "action_plan"):
            self.assertRejected(snap, {**empty_output(snap), extra: []}, "unexpected field")

    def test_every_documented_limitation_type_is_accepted_by_the_schema(self):
        for kind in LIMITATION_TYPES:
            errs = []
            validate_against_schema({"type": kind, "description": "x", "affected_metrics": []}, OUTPUT_JSON_SCHEMA["$defs"]["limitation"], "$", errs)
            self.assertEqual(errs, [], kind)


# ======================================================= policy 1.2.0: context-aware validation ====
def improving_moderate():
    """Official exams 55% -> 80%: current level MODERATE, trend SIGNIFICANTLY_IMPROVING (+25)."""
    return fx.snapshot(indicators=[(EX, 80, 5), (AT, 90, 10)], history=[fx.history(EX, 55, 5)], comparability=True)


class ContextAwareDirection(ContractCase):
    """Policy 1.2.0 §2.9: what a strength / weakness CLAIMS decides what it needs; the current level does not veto a verified
    temporal finding."""

    def out(self, snap, bucket, item):
        out = empty_output(snap)
        out[bucket] = [item]
        return out

    def test_the_approved_example_an_improvement_to_moderate_is_a_valid_positive_finding(self):
        snap = improving_moderate()
        self.assertEqual((snap.indicator(EX).performance_level.value, snap.trends[0].trend.value), ("MODERATE", "SIGNIFICANTLY_IMPROVING"))
        item = finding("F001", "TEMPORAL_CHANGE", "ev.official_exams.trend", description="تحسنت نتيجة الاختبارات الرسمية بمقدار 25 نقطة مئوية.")
        self.assertValid(snap, self.out(snap, "strengths", item))
        both = finding("F001", "TEMPORAL_CHANGE", "ev.official_exams.trend", "ev.official_exams",
                       description="تحسنت نتيجة الاختبارات الرسمية بمقدار 25 نقطة مئوية وبلغت 80٪.")
        self.assertValid(snap, self.out(snap, "strengths", both))                              # citing the MODERATE metric does not invalidate it

    def test_a_claim_that_current_performance_is_high_is_invalid_for_the_same_evidence(self):
        snap = improving_moderate()
        as_current = finding("F001", "ACADEMIC_PERFORMANCE", "ev.official_exams", description="بلغت نتيجة الاختبارات الرسمية 80٪.")
        self.assertRejected(snap, self.out(snap, "strengths", as_current), "does not support a strength about current performance")
        worded = finding("F001", "TEMPORAL_CHANGE", "ev.official_exams.trend", "ev.official_exams",
                         description="تحسنت نتيجة الاختبارات الرسمية وأصبح أداؤها مرتفعا.")
        self.assertRejected(snap, self.out(snap, "strengths", worded), "claims a high level")

    def test_a_positive_temporal_strength_cannot_cite_a_negative_or_stable_trend(self):
        decline = fx.declining_but_strong()
        item = finding("F001", "TEMPORAL_CHANGE", "ev.official_exams.trend", description="تراجعت نتيجة الاختبارات الرسمية بمقدار 10 نقاط.")
        self.assertRejected(decline, self.out(decline, "strengths", item), "does not support a positive temporal strength")
        stable = fx.snapshot(indicators=[(EX, 70, 5)], history=[fx.history(EX, 68, 5)], comparability=True)
        flat = finding("F001", "TEMPORAL_CHANGE", "ev.official_exams.trend", description="لم يتغير مستوى الاختبارات الرسمية بشكل ملحوظ.")
        self.assertRejected(stable, self.out(stable, "strengths", flat), "does not support a positive temporal strength")
        self.assertRejected(stable, self.out(stable, "weaknesses", flat), "does not support a negative temporal weakness")
        self.assertValid(stable, self.out(stable, "detected_patterns", flat))             # a stable comparison is a neutral pattern

    def test_a_decline_that_is_still_high_is_a_valid_negative_finding(self):
        snap = fx.declining_but_strong()
        self.assertEqual(snap.indicator(EX).performance_level.value, "HIGH")
        item = finding("F001", "TEMPORAL_CHANGE", "ev.official_exams.trend", "ev.official_exams",
                       description="تراجعت نتيجة الاختبارات الرسمية بمقدار 10 نقاط وبلغت 86٪.")
        self.assertValid(snap, self.out(snap, "weaknesses", item))
        current = finding("F001", "ACADEMIC_PERFORMANCE", "ev.official_exams", description="بلغت نتيجة الاختبارات الرسمية 86٪.")
        self.assertRejected(snap, self.out(snap, "weaknesses", current), "does not support a weakness about current performance")
        self.assertValid(snap, self.out(snap, "strengths", current))

    def test_a_negative_temporal_weakness_cannot_cite_an_improvement(self):
        snap = improving_moderate()
        item = finding("F001", "TEMPORAL_CHANGE", "ev.official_exams.trend", description="تحسنت نتيجة الاختبارات الرسمية بمقدار 25 نقطة مئوية.")
        self.assertRejected(snap, self.out(snap, "weaknesses", item), "does not support a negative temporal weakness")

    def test_current_performance_claims_still_need_the_matching_level(self):
        snap = fx.high_attendance_low_academic()
        low = finding("F001", "ACADEMIC_PERFORMANCE", "ev.official_exams", description="نتيجة الاختبارات الرسمية 40٪.")
        high = finding("F001", "ENGAGEMENT", "ev.attendance", description="سجل الحضور 95٪.")
        self.assertValid(snap, self.out(snap, "weaknesses", low))
        self.assertValid(snap, self.out(snap, "strengths", high))
        self.assertRejected(snap, self.out(snap, "strengths", low), "does not support a strength about current performance")
        self.assertRejected(snap, self.out(snap, "weaknesses", high), "does not support a weakness about current performance")

    def test_level_wording_needs_a_cited_metric_of_that_level(self):
        snap = fx.high_attendance_low_academic()
        wrong_low = finding("F001", "ENGAGEMENT", "ev.attendance", description="مستوى الحضور منخفض.")           # attendance is HIGH
        wrong_high = finding("F001", "ACADEMIC_PERFORMANCE", "ev.official_exams", description="مستوى الاختبارات مرتفع.")      # exams are LOW
        neutral = finding("F001", "STUDY_COMMITMENT", "ev.recitation", description="مستوى التسميع متوسط.")
        self.assertRejected(snap, self.out(snap, "detected_patterns", wrong_low), "claims a low level")
        self.assertRejected(snap, self.out(snap, "detected_patterns", wrong_high), "claims a high level")
        self.assertValid(snap, self.out(snap, "detected_patterns", neutral))
        self.assertRejected(snap, self.out(snap, "detected_patterns",
                                           finding("F001", "STUDY_COMMITMENT", "ev.recitation", description="مستوى التسميع مرتفع.")), "claims a high level")

    def test_known_limitation_level_wording_is_keyword_based(self):
        snap = fx.high_attendance_low_academic()                                  # the metric is HIGH; "ممتاز" is in the list, "فائق" is not
        self.assertRejected(snap, self.out(snap, "detected_patterns", finding("F001", "STUDY_COMMITMENT", "ev.recitation", description="التسميع ممتاز.")))
        self.assertValid(snap, self.out(snap, "detected_patterns", finding("F001", "STUDY_COMMITMENT", "ev.recitation", description="التسميع فائق الجودة.")))


class PersistenceFindingsContext(ContractCase):
    def out(self, snap, bucket, item):
        out = empty_output(snap)
        out[bucket] = [item]
        return out

    def test_a_resolving_problem_is_a_valid_positive_persistence_finding_not_a_good_state(self):
        snap = fx.resolving_and_persistent_attendance()                          # attendance 30 -> 40 -> 50: LOW throughout, improving
        self.assertEqual(snap.indicator(AT).performance_level.value, "LOW")
        item = finding("F001", "PROBLEM_PERSISTENCE", "ev.attendance.persistence", description="تظهر الفترات الثلاث تحسنا متتاليا في الحضور.")
        self.assertValid(snap, self.out(snap, "strengths", item))
        # RESOLVING never turns a LOW metric into a strength about current performance
        current = finding("F001", "ENGAGEMENT", "ev.attendance", description="سجل الحضور 50٪.")
        self.assertRejected(snap, self.out(snap, "strengths", current), "does not support a strength about current performance")

    def test_persistent_and_resolving_facts_are_both_usable(self):
        snap = fx.resolving_and_persistent_attendance()
        weak = finding("F001", "PROBLEM_PERSISTENCE", "ev.attendance.persistence", "ev.attendance", description="ظهرت صعوبة الحضور نفسها في 3 فترات متتالية.")
        self.assertValid(snap, self.out(snap, "weaknesses", weak))

    def test_resolving_only_supports_a_positive_finding(self):
        snap = fx.snapshot(indicators=[(EX, 70, 5), (AT, 80, 10)], persistence=[fx.persistence(
            EX, fx.persistence_period(2, 50, 5), fx.persistence_period(1, 56, 5), fx.persistence_period(0, 70, 5), comparable=True)])
        item = next(p for p in snap.persistence if p.indicator == EX)
        self.assertEqual(set(item.verified), {Persistence.ISOLATED, Persistence.RESOLVING})
        text = "تحسن مستوى الاختبارات الرسمية عبر الفترات الثلاث."
        self.assertValid(snap, self.out(snap, "strengths", finding("F001", "PROBLEM_PERSISTENCE", "ev.official_exams.persistence", description=text)))
        self.assertRejected(snap, self.out(snap, "weaknesses", finding("F001", "PROBLEM_PERSISTENCE", "ev.official_exams.persistence", description=text)),
                            "does not verify PERSISTENT or RECURRING")

    def test_improvement_wording_needs_a_trend_or_a_verified_resolving_trajectory(self):
        snap = fx.persistent_attendance()                                         # persistent, NOT resolving, no trend
        item = finding("F001", "PROBLEM_PERSISTENCE", "ev.attendance.persistence", description="تحسن الحضور عبر الفترات.")
        self.assertRejected(snap, self.out(snap, "detected_patterns", item), "cites no determined historical comparison")

    def test_isolated_and_recurring_are_reportable_as_neutral_patterns(self):
        snap = fx.isolated_attendance()
        item = finding("F001", "PROBLEM_PERSISTENCE", "ev.attendance.persistence", description="ظهرت صعوبة الحضور في فترة واحدة فقط من الفترات الثلاث.")
        self.assertValid(snap, self.out(snap, "detected_patterns", item))
        self.assertRejected(snap, self.out(snap, "weaknesses", item), "does not verify PERSISTENT or RECURRING")

    def test_unknown_persistence_cannot_be_cited_by_a_finding(self):
        snap = fx.snapshot(indicators=[(AT, 40, 10)], persistence=[fx.persistence(AT, *(fx.persistence_period(i, 40, 6) for i in range(3)))])
        out = empty_output(snap)
        out["detected_patterns"] = [finding("F001", "PROBLEM_PERSISTENCE", "ev.attendance.persistence", description="ملاحظة.")]
        self.assertRejected(snap, out, "cannot support a finding")


class UnknownTrendRestrictions(ContractCase):
    """Policy 1.2.0 §2.11: UNKNOWN never establishes improvement, decline or stability — and is never read as STABLE."""

    def snap(self):
        return fx.snapshot(indicators=[(EX, 80, 5), (AT, 90, 10)], history=[fx.history(EX, 60, 5, comparable=None)])

    def out(self, bucket, item):
        out = empty_output(self.snap())
        out[bucket] = [item]
        return out

    def test_the_trend_really_is_unknown_and_not_stable(self):
        trend = self.snap().trends[0]
        self.assertEqual((trend.trend.value, trend.reason), ("UNKNOWN", "COMPARABILITY_UNVERIFIED"))
        self.assertNotEqual(trend.trend.value, "STABLE")

    def test_unknown_cannot_support_any_temporal_finding(self):
        item = finding("F001", "TEMPORAL_CHANGE", "ev.official_exams.trend", description="تحسنت نتيجة الاختبارات الرسمية.")
        for bucket in ("strengths", "weaknesses", "detected_patterns"):
            self.assertRejected(self.snap(), self.out(bucket, item), "undetermined historical comparison")

    def test_unknown_cannot_back_change_or_stability_wording_even_in_a_neutral_observation(self):
        for text in ("تحسنت نتيجة الاختبارات الرسمية.", "تراجعت نتيجة الاختبارات الرسمية.", "استقرت نتيجة الاختبارات الرسمية وهي مستقرة.",
                     "يوجد ثبات في نتيجة الاختبارات الرسمية."):
            item = finding("F001", "ACADEMIC_PERFORMANCE", "ev.official_exams", "ev.official_exams.trend", description=text)
            self.assertRejected(self.snap(), self.out("detected_patterns", item), "cites no determined historical comparison")

    def test_unknown_can_be_referenced_to_explain_the_absence_of_a_comparison(self):
        item = finding("F001", "ACADEMIC_PERFORMANCE", "ev.official_exams", "ev.official_exams.trend",
                       description="لا تتوفر مقارنة صالحة لتحديد اتجاه نتيجة الاختبارات الرسمية.")
        self.assertValid(self.snap(), self.out("detected_patterns", item))

    def test_that_explanation_must_be_a_neutral_observation_in_detected_patterns(self):
        text = "لا تتوفر مقارنة صالحة لتحديد اتجاه نتيجة الاختبارات الرسمية."
        interpretation = finding("F001", "ACADEMIC_PERFORMANCE", "ev.official_exams", "ev.official_exams.trend", claim_type="INTERPRETATION", description=text)
        self.assertRejected(self.snap(), self.out("detected_patterns", interpretation), "undetermined historical comparison")
        observation = finding("F001", "ACADEMIC_PERFORMANCE", "ev.official_exams", "ev.official_exams.trend", description=text)
        self.assertRejected(self.snap(), self.out("strengths", observation))

    def test_the_absence_of_a_comparison_is_also_reportable_as_a_limitation(self):
        out = empty_output(self.snap())
        out["limitations"] = [limitation("INCOMPARABLE_PERIODS", EX, description="لم يتأكد تكافؤ الفترتين فلا يمكن تحديد الاتجاه.")]
        self.assertValid(self.snap(), out)


class InsufficientEvidenceObservations(ContractCase):
    """Policy 1.2.0 §2.6: narrowly scoped factual observations under INSUFFICIENT evidence; never strengths, weaknesses or
    interpretations. (The schema has no neutral-observation array: `detected_patterns` carries them by documented convention.)"""

    ALLOWED = "حضر الطالب الحصة الوحيدة المسجلة خلال فترة التحليل، ولا تتوفر بيانات كافية لتقييم انتظامه التعليمي."
    FORBIDDEN = "يتميز الطالب بانتظام مرتفع في الحضور."

    def snap(self):
        return fx.snapshot(indicators=[(AT, 100, 1)])                           # one recorded session, attended: LIMITED, HIGH level

    def output(self, text=None, **kw):
        snap = self.snap()
        out = empty_output(snap)
        out["detected_patterns"] = [finding("F001", kw.get("category", "ENGAGEMENT"), *kw.get("refs", ("ev.attendance",)),
                                            claim_type=kw.get("claim_type", "OBSERVATION"), description=text or self.ALLOWED)]
        out["limitations"] = kw.get("limitations", [limitation("LIMITED_EVIDENCE", AT, description="عدد سجلات الحضور أقل من الحد الأدنى."),
                                                      limitation("INSUFFICIENT_EVIDENCE", description="الأدلة المتاحة غير كافية للتحليل التربوي.")])
        return snap, out

    def test_the_setup_is_insufficient_with_one_limited_metric(self):
        snap = self.snap()
        self.assertEqual((snap.sufficiency.value, snap.indicator(AT).eligibility.value), ("INSUFFICIENT", "LIMITED"))

    def test_the_approved_descriptive_observation_is_accepted_and_status_stays_insufficient_data(self):
        snap, out = self.output()
        result = self.assertValid(snap, out)
        self.assertEqual(result["analysis_status"], "INSUFFICIENT_DATA")
        self.assertRejected(snap, {**out, "analysis_status": "LIMITED_ANALYSIS"}, "inconsistent with evidence sufficiency")

    def test_the_forbidden_evaluative_claim_is_rejected(self):
        snap, out = self.output(self.FORBIDDEN)
        self.assertRejected(snap, out, "must stay descriptive")

    def test_an_interpretation_is_rejected(self):
        snap, out = self.output(claim_type="INTERPRETATION")
        self.assertRejected(snap, out, "only an OBSERVATION is allowed")

    def test_strengths_weaknesses_conflicts_and_topics_stay_empty(self):
        snap = self.snap()
        shaped = {
            "strengths": [finding("F001", "ENGAGEMENT", "ev.attendance", description=self.ALLOWED)],
            "weaknesses": [finding("F001", "ENGAGEMENT", "ev.attendance", description=self.ALLOWED)],
            "conflicting_indicators": [conflict("F001", "ev.attendance", "ev.official_exams")],
            "topic_level_findings": [topic_finding("F001", "t.a", "WEAKNESS", "ev.topic.1")],
        }
        for bucket, items in shaped.items():
            out = empty_output(snap)
            out[bucket] = items
            with self.subTest(bucket=bucket):
                self.assertRejected(snap, out, "must be empty when the evidence is insufficient")

    def test_temporal_and_persistence_patterns_are_not_allowed(self):
        for category in ("TEMPORAL_CHANGE", "PROBLEM_PERSISTENCE"):
            snap, out = self.output(category=category)
            self.assertRejected(snap, out)

    def test_relevant_limitations_are_required(self):
        snap, out = self.output(limitations=[limitation("INSUFFICIENT_EVIDENCE")])
        self.assertRejected(snap, out, "LIMITED_EVIDENCE limitation naming ['attendance'] is required")
        snap, out = self.output(limitations=[limitation("LIMITED_EVIDENCE", AT)])
        self.assertRejected(snap, out, "INSUFFICIENT_EVIDENCE limitation is required")
        snap, out = self.output(limitations=[])
        self.assertRejected(snap, out)

    def test_the_observation_needs_valid_supporting_evidence(self):
        snap = fx.snapshot(indicators=[(AT, 100, 1), (RE, 90, 2)])
        out = empty_output(snap)
        out["detected_patterns"] = [finding("F001", "ENGAGEMENT", "ev.video_completion", description=self.ALLOWED)]       # MISSING
        out["limitations"] = [limitation("LIMITED_EVIDENCE", AT), limitation("INSUFFICIENT_EVIDENCE")]
        self.assertRejected(snap, out, "MISSING and cannot support a finding")
        out["detected_patterns"] = [finding("F001", "ENGAGEMENT", "ev.invented", description=self.ALLOWED)]
        self.assertRejected(snap, out, "unknown evidence reference")

    def test_numbers_in_the_observation_must_come_from_the_evidence(self):
        snap, out = self.output("حضر الطالب 3 حصص خلال فترة التحليل.")
        self.assertRejected(snap, out, "not in the cited evidence")

    def test_the_observation_is_not_a_blanket_exemption_from_other_checks(self):
        snap, out = self.output("نوصي بمتابعة الحضور.")
        self.assertRejected(snap, out, "must not produce")

    def test_known_limitation_evaluative_wording_is_keyword_based(self):
        snap, out = self.output("الطالب حاضر دائما وهو قدوة لزملائه.")             # evaluative, but no listed keyword
        self.assertValid(snap, out)


class LimitedEvidenceStaysUsableForFacts(ContractCase):
    """Policy 1.2.0 §2.10: a valid factual observation is not rejected merely because its sample is small."""

    def test_a_limited_metric_supports_a_descriptive_observation_at_every_sufficiency_level(self):
        for snap in (fx.snapshot(indicators=[(AT, 100, 3), (EX, 80, 5)]), fx.snapshot(indicators=[(AT, 100, 3), (EX, 80, 5), (QZ, 70, 8)], comparability=True)):
            out = empty_output(snap)
            out["detected_patterns"] = [finding("F001", "ENGAGEMENT", "ev.attendance", description="سجلت 3 جلسات حضرها الطالب كلها.")]
            self.assertValid(snap, out)

    def test_limited_evidence_alone_still_cannot_support_an_interpretation(self):
        snap = fx.snapshot(indicators=[(AT, 100, 3), (EX, 80, 5)])
        out = empty_output(snap)
        out["detected_patterns"] = [finding("F001", "ENGAGEMENT", "ev.attendance", claim_type="INTERPRETATION", description="يدل ذلك على التزام الطالب.")]
        self.assertRejected(snap, out, "LIMITED evidence alone cannot support an INTERPRETATION")
