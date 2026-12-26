"""Stage 02 policy boundaries with synthetic Stage 01 fixtures; no database/network."""
from dataclasses import replace
from datetime import timedelta
from fractions import Fraction
from itertools import product

from django.test import SimpleTestCase

from . import evidence_testing as fx
from .evidence_policy import Eligibility, Indicator, Persistence, Trend
from .evidence_state_policy import (
    DECLINE, PERSISTENT, RECURRING, SEVERE, DEFAULT_STATE_POLICY, EducationalState as State,
    HistoricalContext, HistoricalState, StateInputError, aggregate_trends, classify_candidates,
    is_severe, recommendation_transition, resolve_history, trend_context,
)


def persistent_exam():
    return fx.snapshot(indicators=[(fx.EX, 50, 5), (fx.AT, 80, 10)], persistence=[
        fx.persistence(fx.EX, fx.persistence_period(2, 30, 5), fx.persistence_period(1, 40, 5),
                       fx.persistence_period(0, 50, 5), comparable=True)])


def recurring_exam_with_engagement():
    return fx.snapshot(indicators=[(fx.EX, 40, 5), (fx.AT, 40, 10)], persistence=[
        fx.persistence(fx.EX, fx.persistence_period(2, 80, 5), fx.persistence_period(1, 45, 5),
                       fx.persistence_period(0, 40, 5)),
        fx.persistence(fx.AT, fx.persistence_period(2, 40, 8), fx.persistence_period(1, 40, 8),
                       fx.persistence_period(0, 40, 8))])


class CandidateEligibility(SimpleTestCase):
    def paths(self, snap):
        return {p.reason_code for p in classify_candidates(snap).risk_paths}

    def test_high_and_moderate_performance_allow_good(self):
        for build in (fx.high_academic_and_engagement, fx.moderate_academic, fx.academic_and_engagement):
            self.assertEqual(classify_candidates(build()).allowed, (State.GOOD, State.NEEDS_FOLLOW_UP))

    def test_low_and_insufficient_have_no_candidates(self):
        for build in (fx.missing_academic, fx.insufficient_samples, fx.one_academic_only, fx.nothing_supplied):
            result = classify_candidates(build())
            self.assertEqual(result.allowed, ())
            self.assertEqual(set(result.blocked), set(State))

    def test_low_academic_without_risk_requires_follow_up(self):
        result = classify_candidates(fx.high_attendance_low_academic())
        self.assertEqual(result.allowed, (State.NEEDS_FOLLOW_UP,))
        self.assertIn("CURRENT_ACADEMIC_WEAKNESS", result.reasons)

    def test_eligibility_is_not_a_mandate(self):
        result = classify_candidates(fx.severe_academic_weakness())
        self.assertEqual(result.allowed, (State.NEEDS_FOLLOW_UP, State.AT_RISK))
        self.assertEqual(self.paths(fx.severe_academic_weakness()), {SEVERE})

    def test_strict_severe_boundaries_exact_arithmetic(self):
        for metric, boundary, sample in ((fx.EX, 35, 5), (fx.QZ, 30, 8)):
            for delta, expected in ((Fraction(-1, 10000), True), (0, False), (Fraction(1, 10000), False)):
                snap = fx.snapshot(indicators=[(metric, Fraction(boundary) + delta, sample)])
                self.assertEqual(is_severe(snap.indicator(metric)), expected)

    def test_missing_limited_stale_invalid_do_not_establish_severe_weakness(self):
        for value, sample, when in ((None, 0, None), (20, 1, None), (20, 5, fx.REF - timedelta(days=75)),
                                    (-1, 5, None)):
            snap = fx.snapshot(indicators=[(fx.EX, value, sample, when), (fx.QZ, 40, 8)], comparability=True)
            self.assertNotIn(SEVERE, self.paths(snap))

    def test_severe_needs_comparable_academic_corroboration(self):
        for indicators, comparability in (([(fx.EX, 20, 5), (fx.AT, 40, 10)], None),
                                          ([(fx.EX, 20, 5), (fx.QZ, 70, 8)], True),
                                          ([(fx.EX, 20, 5), (fx.QZ, 20, 8)], None),
                                          ([(fx.EX, 20, 5), (fx.QZ, 20, 8)], False)):
            self.assertNotIn(SEVERE, self.paths(fx.snapshot(indicators=indicators, comparability=comparability)))

    def test_severe_corroborator_need_not_itself_be_severe(self):
        snap = fx.snapshot(indicators=[(fx.EX, 34, 5), (fx.QZ, 49, 8)], comparability=True)
        self.assertIn(SEVERE, self.paths(snap))

    def test_material_conflict_defaults_to_follow_up(self):
        result = classify_candidates(fx.conflicting_exam_quiz())
        self.assertEqual(result.allowed, (State.NEEDS_FOLLOW_UP,))
        self.assertIn("UNRESOLVED_ACADEMIC_CONFLICT", result.reasons)

    def test_conflict_does_not_erase_independent_persistent_academic_path(self):
        base = persistent_exam()
        snap = fx.snapshot(indicators=[(fx.EX, 50, 5), (fx.QZ, 95, 8), (fx.AT, 80, 10)], comparability=True)
        snap = replace(snap, persistence=base.persistence)
        self.assertIn(PERSISTENT, self.paths(snap))
        self.assertNotIn(State.GOOD, classify_candidates(snap).allowed)

    def test_persistent_and_resolving_are_both_preserved(self):
        snap = persistent_exam()
        ps = next(p for p in snap.persistence if p.indicator == fx.EX)
        self.assertTrue({Persistence.PERSISTENT, Persistence.RESOLVING} <= set(ps.verified))
        self.assertIn(PERSISTENT, self.paths(snap))
        # A changed mirror must not hide or fabricate verified facts.
        altered = replace(snap, persistence=tuple(replace(p, classification=Persistence.RESOLVING)
                          if p.indicator == fx.EX else p for p in snap.persistence))
        self.assertEqual(self.paths(snap), self.paths(altered))

    def test_mirror_alone_cannot_fabricate_persistence(self):
        snap = fx.high_attendance_low_academic()
        snap = replace(snap, persistence=tuple(replace(p, classification=Persistence.PERSISTENT)
                       for p in snap.persistence))
        self.assertNotIn(PERSISTENT, self.paths(snap))

    def test_significant_decline_requires_low_current_and_support(self):
        def build(exam=40, old=70, quiz=40, comparable=True):
            return fx.snapshot(indicators=[(fx.EX, exam, 5), (fx.QZ, quiz, 8)],
                               history=[fx.history(fx.EX, old, 5)], comparability=comparable)
        self.assertIn(DECLINE, self.paths(build()))
        for snap in (build(exam=60, old=90), build(old=45), build(quiz=80), build(comparable=None)):
            self.assertNotIn(DECLINE, self.paths(snap))

    def test_significant_decline_can_require_follow_up_without_risk(self):
        snap = fx.snapshot(indicators=[(fx.EX, 60, 5), (fx.AT, 80, 10)], history=[fx.history(fx.EX, 90, 5)])
        result = classify_candidates(snap)
        self.assertEqual(result.allowed, (State.NEEDS_FOLLOW_UP,))
        self.assertIn("SIGNIFICANT_ACADEMIC_DETERIORATION", result.reasons)

    def test_invalid_backend_enums_are_rejected(self):
        snap = fx.moderate_academic()
        for bad in (replace(snap, sufficiency="HIGH"),
                    replace(snap, trends=tuple(replace(t, trend="MADE_UP") for t in snap.trends)),
                    replace(snap, persistence=tuple(replace(p, verified=("MADE_UP",)) for p in snap.persistence))):
            with self.assertRaises(StateInputError):
                classify_candidates(bad)

    def test_recurring_academic_with_material_engagement(self):
        snap = recurring_exam_with_engagement()
        self.assertIn(RECURRING, self.paths(snap))
        self.assertNotIn(PERSISTENT, self.paths(snap))
        self.assertIn("MATERIAL_ENGAGEMENT_PROBLEM", classify_candidates(snap).reasons)

    def test_single_low_engagement_is_not_material_or_academic_risk(self):
        result = classify_candidates(fx.low_attendance_high_academic())
        self.assertIn(State.GOOD, result.allowed)
        self.assertEqual(result.risk_paths, ())
        self.assertNotIn("MATERIAL_ENGAGEMENT_PROBLEM", result.reasons)

    def test_persistent_engagement_blocks_good_but_never_establishes_academic_risk(self):
        for build in (fx.persistent_attendance, fx.resolving_and_persistent_attendance):
            result = classify_candidates(build())
            self.assertEqual(result.allowed, (State.NEEDS_FOLLOW_UP,))
            self.assertEqual(result.risk_paths, ())

    def test_recurrence_requires_current_low_academic_and_material_engagement(self):
        snap = recurring_exam_with_engagement()
        no_engagement_history = replace(snap, persistence=tuple(
            replace(p, verified=()) if p.indicator == fx.AT else p for p in snap.persistence))
        self.assertNotIn(RECURRING, self.paths(no_engagement_history))
        recovered = fx.snapshot(indicators=[(fx.EX, 70, 5), (fx.AT, 40, 10)])
        recovered = replace(recovered, persistence=snap.persistence)
        self.assertNotIn(RECURRING, self.paths(recovered))

    def test_unknown_history_and_topics_remain_explicit_limitations(self):
        result = classify_candidates(fx.missing_history())
        self.assertIn("PROBLEM_HISTORY_NOT_FULLY_ESTABLISHED", result.limitations)
        self.assertIn("MISSING_TOPIC_EVIDENCE", result.limitations)
        self.assertIn("PARTIAL_OR_UNKNOWN_TREND_COVERAGE", result.limitations)
        self.assertIn(State.GOOD, result.allowed)

    def test_same_version_with_different_thresholds_is_rejected(self):
        snap = fx.moderate_academic()
        changed = replace(snap.policy, meaningful_change=snap.policy.meaningful_change + 1)
        for bad in (replace(snap, policy=changed), replace(snap, policy=replace(snap.policy, version="0.0.0"))):
            with self.assertRaises(StateInputError):
                classify_candidates(bad)
        with self.assertRaises(StateInputError):
            classify_candidates(snap, replace(DEFAULT_STATE_POLICY, official_severe_below=40))

    def test_all_stage_one_scenarios_have_consistent_candidate_partition(self):
        for name, build in fx.SCENARIOS.items():
            with self.subTest(name=name):
                result = classify_candidates(build())
                self.assertFalse(set(result.allowed) & set(result.blocked))
                self.assertEqual(set(result.allowed) | set(result.blocked), set(State))
                if State.AT_RISK in result.allowed:
                    self.assertTrue(result.risk_paths)


class Trends(SimpleTestCase):
    def test_aggregation_rules(self):
        cases = [([], "UNKNOWN"), ([Trend.UNKNOWN], "UNKNOWN"), ([Trend.STABLE, Trend.UNKNOWN], "STABLE"),
                 ([Trend.IMPROVING, Trend.DECLINING], "MIXED"),
                 ([Trend.SIGNIFICANTLY_IMPROVING], "SIGNIFICANTLY_IMPROVING"),
                 ([Trend.SIGNIFICANTLY_IMPROVING, Trend.STABLE], "IMPROVING"),
                 ([Trend.SIGNIFICANTLY_IMPROVING, Trend.IMPROVING], "IMPROVING"),
                 ([Trend.SIGNIFICANTLY_DECLINING], "SIGNIFICANTLY_DECLINING"),
                 ([Trend.SIGNIFICANTLY_DECLINING, Trend.STABLE], "DECLINING")]
        for values, expected in cases:
            self.assertEqual(aggregate_trends(values), expected)

    def test_order_and_duplicates_do_not_change_aggregation(self):
        for a, b in product(Trend, repeat=2):
            self.assertEqual(aggregate_trends([a, b]), aggregate_trends([b, a, a]))

    def test_partial_trends_keep_coverage(self):
        result = trend_context(fx.improving_but_weak())
        self.assertEqual(result["academic"]["trend"], "IMPROVING")
        self.assertTrue(result["academic"]["coverage"]["complete"])
        self.assertEqual(result["engagement"]["trend"], "UNKNOWN")
        self.assertFalse(result["overall"]["coverage"]["complete"])
        self.assertEqual(result["overall"]["coverage"]["known"], 2)

    def test_invalid_or_incomparable_trends_are_not_aggregated(self):
        for history in (fx.history(fx.EX, 20, 5, comparable=None), fx.history(fx.EX, 20, 5, comparable=False),
                        fx.history(fx.EX, 20, 1), fx.history(fx.EX, 20, 5, period=fx.CURRENT)):
            snap = fx.snapshot(indicators=[(fx.EX, 70, 5), (fx.AT, 80, 10)], history=[history])
            self.assertEqual(trend_context(snap)["academic"]["trend"], "UNKNOWN")

    def test_opposing_academic_and_engagement_trends_are_mixed(self):
        snap = fx.snapshot(indicators=[(fx.EX, 70, 5), (fx.AT, 60, 10)],
                           history=[fx.history(fx.EX, 40, 5), fx.history(fx.AT, 90, 10)])
        self.assertEqual(trend_context(snap)["overall"]["trend"], "MIXED")

    def test_invalid_metric_trend_rejected(self):
        with self.assertRaises(StateInputError):
            aggregate_trends(["MIXED"])


class Transitions(SimpleTestCase):
    def history(self, initial_state, **changes):
        return replace(HistoricalState(initial_state, fx.SCOPE, fx.REF - timedelta(days=1), "AI_RECOMMENDATION", "synthetic.old"), **changes)

    def test_all_nine_state_transitions(self):
        for previous, current in product(State, repeat=2):
            h = resolve_history(fx.moderate_academic(), HistoricalContext(previous=self.history(previous)))
            expected = "UNCHANGED" if previous == current else "IMPROVED" if list(State).index(current) < list(State).index(previous) else "WORSENED"
            self.assertEqual(recommendation_transition(current, h), expected)

    def test_absent_previous_is_initial_not_official_state(self):
        official = self.history(State.AT_RISK, source="TEACHER_OFFICIAL")
        h = resolve_history(fx.moderate_academic(), HistoricalContext(official=official))
        self.assertEqual(h["official_state"], "AT_RISK")
        self.assertEqual(recommendation_transition(State.GOOD, h), "INITIAL")

    def test_cross_context_future_wrong_provenance_and_invalid_history_are_ignored(self):
        cases = [{"scope": fx.OTHER_SCOPE}, {"observed_at": fx.REF}, {"observed_at": fx.REF + timedelta(days=1)},
                 {"observed_at": fx.REF.replace(tzinfo=None)}, {"state": "good"}, {"source": "TEACHER_OFFICIAL"},
                 {"source_ref": ""}]
        for changes in cases:
            h = resolve_history(fx.moderate_academic(), HistoricalContext(previous=self.history(State.AT_RISK, **changes)))
            self.assertIsNone(h["previous_recommendation"])
            self.assertEqual(recommendation_transition(State.GOOD, h), "NOT_ASSESSED")

    def test_no_current_state_is_not_assessed(self):
        self.assertEqual(recommendation_transition(None, resolve_history(fx.moderate_academic())), "NOT_ASSESSED")

    def test_official_at_snapshot_time_is_valid_but_future_is_not(self):
        for delta, expected in ((0, State.AT_RISK), (1, None)):
            h = resolve_history(fx.moderate_academic(), HistoricalContext(official=self.history(
                State.AT_RISK, source="TEACHER_OFFICIAL", observed_at=fx.REF + timedelta(seconds=delta))))
            self.assertEqual(h["official_state"], expected)
