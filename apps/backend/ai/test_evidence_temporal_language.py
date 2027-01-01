"""Stage 05-B validator accuracy: temporal wording. A clause that only states that historical evidence is UNAVAILABLE is not
a change / stability / persistence claim; every real claim (positive, negative, negated) still needs a determined
comparison. Live trigger: MISSING_HISTORY limitations rejected 3 times in 2 cases (AGENT_EVALUATION.md §15.2)."""
import json

from django.test import SimpleTestCase

from . import evidence_testing as fx
from .evidence_analysis_contract import parse_evidence_analysis, temporal_claim_words
from .evidence_analysis_contract import _DECLINE, _IMPROVE, _PERSISTENT_WORDS, _STABLE
from .evidence_policy import Indicator
from .evidence_state_contract import parse_state_recommendation

TEMPORAL = _IMPROVE | _DECLINE | _STABLE | _PERSISTENT_WORDS
UNAVAILABLE = (
    "لا تتوفر مقارنة تاريخية لتحديد التحسن أو التراجع في هذه المؤشرات.",
    "لا يمكن تقييم استقرار الأداء لعدم وجود بيانات سابقة.",
    "لا تتوفر بيانات كافية لتقييم ما إذا كانت المشكلة مستمرة عبر الفترات.",
)
CLAIMS = (
    "تحسن أداء الطالب في الاختبارات.",                         # unsupported positive claim
    "تراجعت نتائج الاختبارات القصيرة.",                         # unsupported negative claim
    "لا يوجد تحسن في نتائج الاختبارات.",                        # negated = still a claim about change
    "لم يتراجع أداء الطالب مقارنة بالفترة السابقة.",            # negated decline = a stability claim
    "لا تتوفر مقارنة تاريخية، لكن الأداء تحسن.",                # a claim hidden behind an unavailability clause
)


def stage_one_with_limitation(snap, text):
    out = fx.empty_output(snap)
    out["limitations"] = [fx.limitation("MISSING_HISTORY", *list(Indicator), description=text)]
    return out


class ClauseHelper(SimpleTestCase):
    def test_unavailability_statements_are_not_claims(self):
        for text in UNAVAILABLE:
            with self.subTest(text=text):
                self.assertFalse(temporal_claim_words(text) & TEMPORAL)

    def test_real_claims_remain_claims(self):
        for text in CLAIMS:
            with self.subTest(text=text):
                self.assertTrue(temporal_claim_words(text) & TEMPORAL)


class StageOneLimitations(SimpleTestCase):
    def setUp(self):
        self.snap = fx.missing_history()                    # no determined comparison anywhere

    def check(self, text):
        return parse_evidence_analysis(json.dumps(stage_one_with_limitation(self.snap, text), ensure_ascii=False), self.snap)

    def test_statements_of_unavailable_history_are_accepted(self):
        for text in UNAVAILABLE:
            with self.subTest(text=text):
                self.assertTrue(self.check(text).ok, self.check(text).errors)

    def test_unsupported_and_negated_claims_are_still_rejected(self):
        for text in CLAIMS:
            with self.subTest(text=text):
                self.assertFalse(self.check(text).ok)


class SupportedTrendsStillWork(SimpleTestCase):
    def test_a_claim_backed_by_a_determined_comparison_is_accepted_and_a_wrong_direction_rejected(self):
        snap = fx.improving_but_weak()
        trend_ref = next(t.evidence_id for t in snap.trends if t.evidence_id and t.indicator == Indicator.OFFICIAL_EXAMS)

        def check(text):
            out = fx.empty_output(snap)
            out["detected_patterns"] = [fx.finding("F001", "TEMPORAL_CHANGE", trend_ref, description=text)]
            return parse_evidence_analysis(json.dumps(out, ensure_ascii=False), snap)

        self.assertTrue(check("تظهر المقارنة مع الفترة السابقة تحسنا في الاختبارات الرسمية.").ok)
        self.assertFalse(check("تظهر المقارنة مع الفترة السابقة تراجعا في الاختبارات الرسمية.").ok)

    def test_level_claims_and_fabricated_references_are_still_rejected(self):
        snap = fx.moderate_academic()                       # every level MODERATE
        out = fx.empty_output(snap)
        out["detected_patterns"] = [fx.finding("F001", "ACADEMIC_PERFORMANCE", "ev.official_exams",
                                               description="نتائج الاختبارات الرسمية مرتفعة.")]
        self.assertFalse(parse_evidence_analysis(json.dumps(out, ensure_ascii=False), snap).ok)
        out["detected_patterns"] = [fx.finding("F001", "ACADEMIC_PERFORMANCE", "ev.fabricated",
                                               description="تعرض السجلات نتيجة واضحة.")]
        self.assertFalse(parse_evidence_analysis(json.dumps(out, ensure_ascii=False), snap).ok)


class StageTwoAndThreeLimitations(SimpleTestCase):
    def test_stage_two_limitation_wording(self):
        snap = fx.high_attendance_low_academic()
        analysis = fx.empty_output(snap)
        base = fx.grounded_state_output(snap, "NEEDS_FOLLOW_UP")
        for text, ok in ((UNAVAILABLE[0], True), (CLAIMS[0], False), (CLAIMS[3], False)):
            with self.subTest(text=text):
                payload = {**base, "limitations": [text]}
                self.assertEqual(parse_state_recommendation(json.dumps(payload, ensure_ascii=False), snap, analysis).ok, ok)

    def test_stage_three_limitation_wording(self):
        from . import agent_eval as ev
        from . import agent_eval_dataset as ds
        from .evidence_intervention_contract import parse_intervention_plan
        from .evidence_intervention_policy import plan_interventions
        case = ds.BY_ID["dev-05-engaged-low-academic"]
        snap, context = case.snapshot(), case.context()
        one, two = ev.reference_upstream(case, snap)
        plan = ev.reference_stage03(plan_interventions(snap, one.result, two, context), snap)
        for text, ok in ((UNAVAILABLE[0], True), (CLAIMS[0], False)):
            with self.subTest(text=text):
                payload = {**plan, "limitations": [text]}
                self.assertEqual(parse_intervention_plan(json.dumps(payload, ensure_ascii=False), snap, one.result, two,
                                                         context).ok, ok)
