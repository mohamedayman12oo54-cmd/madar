"""Deterministic contract rejection plus explicitly pinned semantic limits."""
import copy
import json
from dataclasses import replace

from django.test import SimpleTestCase

from . import evidence_testing as fx
from .evidence_analysis import EvidenceAnalysisResult
from .evidence_state_contract import OUTPUT_JSON_SCHEMA, parse_state_recommendation, validate_stage_one
from .evidence_state_policy import StateInputError
from .test_evidence_state_policy import persistent_exam


def output(state="NEEDS_FOLLOW_UP", snap=None, **changes):
    """A model output. Unless factors are given explicitly, they are the GROUNDED factors of `snap` (default: the
    module's main fixture), because a COMPLETED recommendation must cite a factor whenever one is supportable."""
    factors = fx.grounded_factors(snap or fx.high_attendance_low_academic()) if state is not None else []
    return {"recommendation_status": "COMPLETED", "recommended_state": state,
            "summary": "تشير الأدلة المتاحة إلى حاجة تعليمية تستحق المتابعة.",
            "justification": "تستند التوصية إلى الأدلة التعليمية المتاحة، ويبقى القرار النهائي للمعلم.",
            "recommendation_factors": factors, "limitations": [], **changes}


def factor(kind, *refs, findings=(), description="توضح السجلات المتاحة هذا الجانب التعليمي."):
    return {"factor_type": kind, "description": description, "evidence_refs": list(refs), "finding_refs": list(findings)}


class Contract(SimpleTestCase):
    def setUp(self):
        self.snap = fx.high_attendance_low_academic()
        self.stage_one = fx.empty_output(self.snap)

    def check(self, payload, snap=None, analysis=None):
        snap = self.snap if snap is None else snap
        analysis = fx.empty_output(snap) if analysis is None else analysis
        return parse_state_recommendation(payload if isinstance(payload, str) else json.dumps(payload), snap, analysis)

    def test_supplied_schema_has_only_six_model_fields(self):
        self.assertEqual(set(OUTPUT_JSON_SCHEMA["properties"]), {"recommendation_status", "recommended_state",
                         "summary", "justification", "recommendation_factors", "limitations"})
        self.assertTrue(self.check(output()).ok)

    def test_all_backend_or_action_fields_are_rejected(self):
        for name in ("previous_recommendation", "official_state", "recommendation_transition", "evidence_sufficiency",
                     "trends", "requires_teacher_review", "evidence_policy_version", "state_policy_version",
                     "evidence_snapshot_id", "confidence", "quiz", "actions", "intervention_plan"):
            result = self.check(output(**{name: None}))
            self.assertFalse(result.ok, name)
            self.assertIsNone(result.result)

    def test_missing_fields_wrong_types_and_invalid_enum(self):
        for name in OUTPUT_JSON_SCHEMA["required"]:
            data = output()
            del data[name]
            self.assertFalse(self.check(data).ok, name)
        for change in ({"recommended_state": "good"}, {"recommended_state": "OTHER"},
                       {"recommendation_status": "INSUFFICIENT_EVIDENCE"}, {"summary": ""}, {"summary": 7},
                       {"limitations": {}}, {"recommendation_factors": None}):
            self.assertFalse(self.check(output(**change)).ok)

    def test_json_is_strict_no_fences_duplicate_keys_or_nonfinite_numbers(self):
        for raw in ("", "{}{}", "[]", "null", "```json\n" + json.dumps(output()) + "\n```",
                    '{"summary":1,"summary":2}', '{"summary":NaN}'):
            self.assertFalse(self.check(raw).ok, raw)

    def test_status_state_consistency(self):
        self.assertFalse(self.check(output(None)).ok)
        self.assertFalse(self.check(output(recommendation_status="INCONSISTENT_INPUT")).ok)
        self.assertTrue(self.check(output(None, recommendation_status="INCONSISTENT_INPUT")).ok)

    def test_states_outside_candidates_and_unverified_risk_are_rejected(self):
        self.assertFalse(self.check(output("GOOD")).ok)
        self.assertFalse(self.check(output("AT_RISK")).ok)
        severe = fx.severe_academic_weakness()
        self.assertTrue(self.check(output("AT_RISK", snap=severe), severe).ok)
        self.assertTrue(self.check(output(snap=severe), severe).ok)

    def test_valid_academic_engagement_and_finding_refs(self):
        stage = fx.empty_output(self.snap)
        stage["weaknesses"] = [fx.finding("F001", "ACADEMIC_PERFORMANCE", "ev.official_exams")]
        payload = output(recommendation_factors=[
            factor("ACADEMIC_WEAKNESS", "ev.official_exams", findings=["F001"]),
            factor("ENGAGEMENT_STRENGTH", "ev.attendance")])
        self.assertTrue(self.check(payload, analysis=stage).ok)

    def test_unknown_duplicate_empty_and_ineligible_evidence_refs(self):
        for refs in ([], ["unknown"], ["ev.official_exams", "ev.official_exams"], ["ev.topic.1"]):
            self.assertFalse(self.check(output(recommendation_factors=[factor("ACADEMIC_WEAKNESS", *refs)])).ok)
        snap = fx.snapshot(indicators=[(fx.EX, 40, 5), (fx.AT, 80, 10), (fx.QZ, 20, 1)])
        self.assertFalse(self.check(output(recommendation_factors=[factor("ACADEMIC_WEAKNESS", "ev.ai_quizzes")]), snap).ok)

    def test_factor_types_cannot_invent_levels_trends_or_persistence(self):
        for kind, ref in (("ACADEMIC_STRENGTH", "ev.official_exams"), ("ENGAGEMENT_CONCERN", "ev.attendance"),
                          ("ACADEMIC_WEAKNESS", "ev.attendance"), ("POSITIVE_TREND", "ev.official_exams"),
                          ("NEGATIVE_TREND", "ev.official_exams"), ("PERSISTENT_PROBLEM", "ev.official_exams"),
                          ("RESOLVING_PROBLEM", "ev.official_exams"), ("EVIDENCE_CONFLICT", "ev.official_exams")):
            self.assertFalse(self.check(output(recommendation_factors=[factor(kind, ref)])).ok, kind)

    def test_finding_must_exist_and_its_original_evidence_must_be_cited(self):
        stage = fx.empty_output(self.snap)
        stage["weaknesses"] = [fx.finding("F001", "ACADEMIC_PERFORMANCE", "ev.ai_quizzes")]
        for ref in ("F999", "F001"):
            payload = output(recommendation_factors=[factor("ACADEMIC_WEAKNESS", "ev.official_exams", findings=[ref])])
            self.assertFalse(self.check(payload, analysis=stage).ok)

    def test_finding_direction_and_category_must_match_factor(self):
        snap = fx.improving_but_weak()
        stage = fx.empty_output(snap)
        stage["strengths"] = [fx.finding("F001", "TEMPORAL_CHANGE", "ev.official_exams.trend")]
        payload = output(recommendation_factors=[factor("ACADEMIC_WEAKNESS", "ev.official_exams",
                                                         "ev.official_exams.trend", findings=["F001"])])
        self.assertFalse(self.check(payload, snap, stage).ok)

    def test_valid_trends_and_conflict(self):
        snap = fx.improving_but_weak()
        self.assertTrue(self.check(output(recommendation_factors=[factor("POSITIVE_TREND", "ev.official_exams.trend")]), snap).ok)
        self.assertFalse(self.check(output(recommendation_factors=[factor("NEGATIVE_TREND", "ev.official_exams.trend")]), snap).ok)
        snap = fx.conflicting_exam_quiz()
        self.assertTrue(self.check(output(recommendation_factors=[factor("EVIDENCE_CONFLICT", "ev.official_exams", "ev.ai_quizzes")]), snap).ok)
        self.assertFalse(self.check(output(recommendation_factors=[factor("EVIDENCE_CONFLICT", "ev.official_exams")]), snap).ok)

    def test_persistent_and_resolving_factors_both_valid(self):
        snap = persistent_exam()
        self.assertTrue(self.check(output(recommendation_factors=[
            factor("PERSISTENT_PROBLEM", "ev.official_exams.persistence"),
            factor("RESOLVING_PROBLEM", "ev.official_exams.persistence")]), snap).ok)

    def test_unknown_trend_neutral_observation_cannot_support_a_trend_factor(self):
        snap = fx.snapshot(indicators=[(fx.EX, 40, 5), (fx.AT, 80, 10)], history=[fx.history(fx.EX, 50, 5, comparable=None)])
        stage = fx.empty_output(snap)
        stage["detected_patterns"] = [fx.finding("F001", "TEMPORAL_CHANGE", "ev.official_exams.trend",
            description="لا تتوفر مقارنة صالحة لهذا المؤشر.")]
        payload = output(recommendation_factors=[factor("POSITIVE_TREND", "ev.official_exams.trend", findings=["F001"])])
        self.assertFalse(self.check(payload, snap, stage).ok)

    def test_snapshot_id_policy_status_or_invalid_stage_one_rejected(self):
        for changes in ({"evidence_snapshot_id": "another"}, {"policy_version": "1.1.0"},
                        {"analysis_status": "LIMITED_ANALYSIS"}, {"unexpected": True}):
            bad = {**self.stage_one, **changes}
            with self.assertRaises(StateInputError):
                validate_stage_one(self.snap, bad)
        with self.assertRaises(StateInputError):
            validate_stage_one(self.snap, None)

    def test_stage_one_wrapper_is_revalidated_and_not_mutated(self):
        source = EvidenceAnalysisResult(copy.deepcopy(self.stage_one), {"validation": "passed"})
        before = copy.deepcopy(source)
        self.assertTrue(self.check(output(), analysis=source).ok)
        self.assertEqual(source, before)
        source.result["evidence_snapshot_id"] = "different"
        self.assertFalse(self.check(output(), analysis=source).ok)

    def test_inconsistent_stage_one_metadata_is_rejected(self):
        for meta in ({"evidence_snapshot_id": "different"}, {"policy_version": "1.1.0"},
                     {"schema_version": "other"}, {"validation": "failed"}):
            with self.assertRaises(StateInputError):
                validate_stage_one(self.snap, EvidenceAnalysisResult(self.stage_one, meta))

    def test_inconsistent_sufficiency_cannot_enable_provider(self):
        with self.assertRaises(StateInputError):
            validate_stage_one(replace(self.snap, sufficiency="LOW"), self.stage_one)

    def test_boundary_and_numeric_text_heuristics(self):
        for text in ("نسبة الثقة 95 بالمئة.", "إنشاء اختبار جديد للطالب.", "تعديل الحالة الرسمية للطالب.",
                     "خطة علاجية للطالب.", "نتيجة الطالب 999 بالمئة.", "تتحسن النتائج التعليمية."):
            self.assertFalse(self.check(output(summary=text)).ok, text)

    def test_unsupported_temporal_prose_rejected(self):
        payload = output(recommendation_factors=[factor("ACADEMIC_WEAKNESS", "ev.official_exams",
                                                       description="تحسن الأداء الأكاديمي.")])
        self.assertFalse(self.check(payload).ok)

    def test_known_semantic_limitation_valid_ref_does_not_prove_sentence_truth(self):
        payload = output(recommendation_factors=[factor("ACADEMIC_WEAKNESS", "ev.official_exams",
                                                       description="سبب هذه النتيجة هو ظروف الأسرة.")])
        self.assertTrue(self.check(payload).ok)  # Semantic review remains necessary; no causal proof claimed.

    def test_known_numeric_limitation_summary_can_misattribute_a_real_number(self):
        self.assertTrue(self.check(output(summary="بلغت نتيجة الاختبار 95 بالمئة.")).ok)
        # 95 is attendance, not an exam score. Literal checks are NOT attribution validation.


class RecommendationGrounding(SimpleTestCase):
    """Stage 05-A hardening: a COMPLETED recommendation must be grounded (see STATE_RECOMMENDATION.md)."""

    def check(self, payload, snap):
        return parse_state_recommendation(json.dumps(payload, ensure_ascii=False), snap, fx.empty_output(snap))

    def errors(self, payload, snap):
        return self.check(payload, snap).errors

    def test_completed_recommendation_without_factors_is_rejected_when_a_factor_is_supportable(self):
        for state, snap in (("NEEDS_FOLLOW_UP", fx.high_attendance_low_academic()), ("GOOD", fx.high_academic_and_engagement()),
                            ("AT_RISK", fx.severe_academic_weakness())):
            with self.subTest(state=state):
                self.assertIn("COMPLETED_REQUIRES_RECOMMENDATION_FACTOR",
                              self.errors(output(state, recommendation_factors=[]), snap))
                self.assertTrue(self.check(output(state, snap=snap), snap).ok)

    def test_at_risk_must_cite_risk_path_evidence(self):
        snap = fx.snapshot(indicators=[(fx.EX, 42, 5), (fx.QZ, 45, 8), (fx.AT, 95, 10)], comparability=True, persistence=[
            fx.persistence(fx.EX, fx.persistence_period(2, 45, 5), fx.persistence_period(1, 40, 5),
                           fx.persistence_period(0, 42, 5), comparable=True)])
        unrelated = [factor("ENGAGEMENT_STRENGTH", "ev.attendance"), factor("ACADEMIC_WEAKNESS", "ev.ai_quizzes")]
        self.assertIn("AT_RISK_REQUIRES_RISK_PATH_FACTOR", self.errors(output("AT_RISK", recommendation_factors=unrelated), snap))
        grounded = output("AT_RISK", snap=snap)["recommendation_factors"]
        self.assertIn("PERSISTENT_PROBLEM", {f["factor_type"] for f in grounded})
        self.assertTrue(self.check(output("AT_RISK", recommendation_factors=grounded), snap).ok)

    def test_unsupported_or_fabricated_grounding_is_still_rejected(self):
        snap = fx.high_attendance_low_academic()
        for bad in ([factor("ACADEMIC_STRENGTH", "ev.official_exams")],          # exams are LOW: not a strength
                    [factor("ACADEMIC_WEAKNESS", "ev.fabricated")],              # unknown evidence
                    [factor("NEGATIVE_TREND", "ev.official_exams")]):            # no determined comparison
            with self.subTest(bad=bad):
                self.assertFalse(self.check(output(recommendation_factors=bad), snap).ok)

    def test_documented_exception_snapshots_with_no_supportable_factor_may_have_none(self):
        from .evidence_state_contract import supportable_factor_types
        snap = fx.moderate_academic()                                            # every level MODERATE, no trend
        self.assertEqual(supportable_factor_types(snap), ())
        self.assertTrue(self.check(output("NEEDS_FOLLOW_UP", recommendation_factors=[]), snap).ok)
        self.assertTrue(self.check(output("GOOD", recommendation_factors=[]), snap).ok)

    def test_the_supplied_schema_itself_is_unchanged(self):
        items = OUTPUT_JSON_SCHEMA["properties"]["recommendation_factors"]
        self.assertNotIn("minItems", items)                                      # grounding is a validator rule
