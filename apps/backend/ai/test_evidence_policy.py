"""Stage 00 policy v1.2.0: approved values, classification boundaries, numeric precision, minimum samples, missing-vs-zero,
eligibility and freshness, trend, recurrence/persistence, academic conflict and sufficiency. Pure functions — no
database, no network, no LLM."""
import random
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from fractions import Fraction as F

from django.test import SimpleTestCase, override_settings

from .evidence_policy import (
    DEFAULT_POLICY, INDICATOR_CATEGORY, POLICY_GAPS, POLICY_VERSION, ConflictStatus, Eligibility, Indicator,
    MetricCategory, MetricPolicy, PerformanceLevel, Persistence, PersistencePeriodResult, PolicyConfigError, Sufficiency,
    TimeWindow, Trend, anchored_period, assess_academic_conflict, classify_level, classify_persistence,
    classify_sufficiency, classify_trend, determine_eligibility, display_change, display_percent, get_policy,
    percent_from_counts, to_percent,
)

D = Decimal
EX, QZ, RE, AT, VI = (Indicator.OFFICIAL_EXAMS, Indicator.AI_QUIZZES, Indicator.RECITATION,
                      Indicator.ATTENDANCE, Indicator.VIDEO_COMPLETION)
REF = datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)

# The APPROVED policy: the v1.1.0 values verbatim, version 1.2.0, plus the sections that carry the 1.2.0 decisions (problem
# identity, resolving, isolated, collector policies).
APPROVED_POLICY_JSON = {
    "policy_version": "1.2.0",
    "architecture": "HYBRID",
    "classification_strategy": "RULE_CONSTRAINED_LLM",
    "metrics": {
        "official_exams": {"category": "ACADEMIC_PERFORMANCE", "priority": 90, "minimum_sample_size": 4, "low_below": 55, "high_from": 85},
        "ai_quizzes": {"category": "ACADEMIC_PERFORMANCE", "priority": 70, "minimum_sample_size": 6, "low_below": 50, "high_from": 85},
        "recitation": {"category": "STUDY_COMMITMENT", "priority": 80, "minimum_sample_size": 5, "low_below": 55, "high_from": 90},
        "attendance": {"category": "ENGAGEMENT", "priority": 90, "minimum_sample_size": 7, "low_below": 60, "high_from": 85},
        "video_completion": {"category": "ENGAGEMENT", "priority": 80, "minimum_sample_size": 7, "low_below": 60, "high_from": 85},
    },
    "observation_windows": {"short_term_days": 14, "primary_days": 30, "historical_days": 60},
    "trend_policy": {"meaningful_change_pp": 5, "significant_change_pp": 20, "require_comparable_periods": True,
                     "require_non_overlapping_periods": True},
    "persistence_policy": {"period_days": 14, "minimum_consecutive_periods": 3, "require_eligible_periods": True,
                           "require_non_overlapping_periods": True},
    "recurrence_policy": {"minimum_independent_occurrences": 2},
    "problem_identity_policy": {"scope": "METRIC_LEVEL", "derivation": "METRIC_ELIGIBLE_AND_LOW", "keys": {
        "official_exams": "LOW_OFFICIAL_EXAM_PERFORMANCE", "ai_quizzes": "LOW_AI_QUIZ_PERFORMANCE", "recitation": "LOW_RECITATION",
        "attendance": "LOW_ATTENDANCE", "video_completion": "LOW_VIDEO_COMPLETION"}},
    "resolving_policy": {"minimum_consecutive_periods": 3, "minimum_improvement_pp_per_step": 5,
                         "requires_previously_established_problem": True, "requires_comparable_periods": True},
    "isolated_policy": {"periods_examined": 3, "occurrences_required": 1, "requires_comparable_periods": True},
    "material_conflict_policy": {"minimum_difference_pp": 30, "require_eligible_academic_indicators": True,
                                 "require_comparable_scope": True, "require_opposite_performance_levels": True},
    "score_aggregation": {"method": "MEAN_NORMALIZED_SCORES"},
    "sample_size_policy": "SAME_THRESHOLDS",
    "single_eligible_academic_indicator_sufficiency": "LOW",
    "collector_policies": {"assessment_attempt_selection": "LATEST_COMPLETED_ATTEMPT",
                           "video": {"completion_threshold_percent": 95, "minimum_availability_hours": 72}},
}
APPROVED = {EX: (55, 85, 90, 4), QZ: (50, 85, 70, 6), RE: (55, 90, 80, 5), AT: (60, 85, 90, 7), VI: (60, 85, 80, 7)}


class ApprovedPolicyValues(SimpleTestCase):
    def test_policy_json_is_exactly_the_approved_policy(self):
        self.assertEqual(DEFAULT_POLICY.to_policy_json(), APPROVED_POLICY_JSON)
        self.assertEqual(DEFAULT_POLICY.to_prompt_dict(), APPROVED_POLICY_JSON)

    def test_version_is_1_2_0_and_is_defined_once(self):
        self.assertEqual((POLICY_VERSION, DEFAULT_POLICY.version), ("1.2.0", "1.2.0"))
        self.assertEqual(DEFAULT_POLICY.to_policy_json()["policy_version"], POLICY_VERSION)

    def test_the_v1_1_0_values_are_preserved(self):
        # every metric / window / threshold approved in 1.1.0 is unchanged
        meaningful = {k: v for k, v in APPROVED_POLICY_JSON.items() if k in ("metrics", "observation_windows", "trend_policy", "persistence_policy",
                                                                           "recurrence_policy", "material_conflict_policy", "score_aggregation",
                                                                           "sample_size_policy", "single_eligible_academic_indicator_sufficiency")}
        self.assertEqual({k: DEFAULT_POLICY.to_policy_json()[k] for k in meaningful}, meaningful)

    def test_metric_table(self):
        for indicator, (low, high, priority, min_sample) in APPROVED.items():
            m = DEFAULT_POLICY.metric(indicator)
            self.assertEqual((m.low_below, m.high_from, m.priority, m.min_sample), (D(low), D(high), priority, min_sample), indicator)

    def test_categories_keep_academic_commitment_and_engagement_apart(self):
        self.assertEqual({i: c.value for i, c in INDICATOR_CATEGORY.items()}, {
            EX: "ACADEMIC_PERFORMANCE", QZ: "ACADEMIC_PERFORMANCE", RE: "STUDY_COMMITMENT",
            AT: "ENGAGEMENT", VI: "ENGAGEMENT"})
        self.assertEqual(set(MetricCategory), {MetricCategory.ACADEMIC_PERFORMANCE, MetricCategory.STUDY_COMMITMENT,
                                              MetricCategory.ENGAGEMENT})

    def test_indicator_values_are_the_schema_metric_names(self):
        self.assertEqual([i.value for i in Indicator],
                         ["official_exams", "ai_quizzes", "recitation", "attendance", "video_completion"])

    def test_priorities_are_never_combined(self):
        # no weighted-score machinery exists anywhere in the policy module
        import inspect
        from . import evidence_policy
        source = inspect.getsource(evidence_policy).lower()
        for forbidden in ("weighted", "sum(m.priority", "priority *", "* m.priority", "/ total_priority"):
            self.assertNotIn(forbidden, source.replace("never combined", "").replace("not a weight", ""))
        self.assertIn("independent", DEFAULT_POLICY.metric(EX).__class__.__doc__.lower())

    def test_gaps_are_documented(self):
        joined = " ".join(POLICY_GAPS)
        for topic in ("COMPARABILITY", "STUDENT_LEVEL_TREND", "FRESHNESS_TIMESTAMP", "PROBLEM_IDENTITY_SCOPE", "RESOLVING_ESTABLISHED",
                      "ISOLATED_TOTAL_OCCURRENCES", "CLASSIFICATION_OVERLAP", "COLLECTORS"):
            self.assertIn(topic + ":", joined)
        for settled in ("DISPLAY_PRECISION:", "ATTEMPT_SELECTION:", "VIDEO_ELIGIBILITY:", "PROBLEM_IDENTITY:", "ISOLATED_COVERAGE:",
                        "PERSISTENCE_RECENCY:"):
            self.assertNotIn(settled, joined)          # approved in 1.2.0: no longer listed as open

    def test_invalid_policies_cannot_exist(self):
        cases = [
            lambda: MetricPolicy(EX, D(90), D(80), 90, 4),
            lambda: MetricPolicy(EX, D("55.005"), D(85), 90, 4),
            lambda: MetricPolicy(EX, D(55), D(85), 90, 0),
            lambda: replace(DEFAULT_POLICY, metrics=DEFAULT_POLICY.metrics[:4]),
            lambda: replace(DEFAULT_POLICY, short_term_days=30),
            lambda: replace(DEFAULT_POLICY, meaningful_change=D(20)),
            lambda: replace(DEFAULT_POLICY, score_aggregation="MEDIAN"),
            lambda: replace(DEFAULT_POLICY, sample_size_policy="SCALED_BY_WINDOW"),
            lambda: replace(DEFAULT_POLICY, single_eligible_academic_sufficiency="MODERATE"),
            lambda: replace(DEFAULT_POLICY, persistence_require_non_overlapping=False),
            lambda: replace(DEFAULT_POLICY, persistence_min_periods=1),
            lambda: replace(DEFAULT_POLICY, recurrence_min_occurrences=1),
            lambda: replace(DEFAULT_POLICY, conflict_min_difference_pp=D(0)),
        ]
        for build in cases:
            with self.assertRaises(PolicyConfigError):
                build()

    def test_get_policy_default_and_override(self):
        self.assertIs(get_policy(), DEFAULT_POLICY)
        custom = replace(DEFAULT_POLICY, version="custom-1")
        with override_settings(EVIDENCE_POLICY=custom):
            self.assertIs(get_policy(), custom)
        with override_settings(EVIDENCE_POLICY={"not": "a policy"}):
            with self.assertRaises(PolicyConfigError):
                get_policy()

    def test_window_lengths(self):
        self.assertEqual([DEFAULT_POLICY.window_days(w) for w in TimeWindow], [14, 30, 60])


class LevelBoundaries(SimpleTestCase):
    def test_the_documented_examples(self):
        for indicator, value, expected in (
            (EX, "54.99", "LOW"), (EX, 55, "MODERATE"), (EX, "84.99", "MODERATE"), (EX, 85, "HIGH"),
            (RE, "89.99", "MODERATE"), (RE, 90, "HIGH"),
        ):
            self.assertEqual(classify_level(indicator, value), PerformanceLevel(expected), (indicator, value))

    def test_every_indicator_at_every_boundary(self):
        for indicator, (low, high, _p, _n) in APPROVED.items():
            with self.subTest(indicator=indicator.value):
                self.assertEqual(classify_level(indicator, 0), PerformanceLevel.LOW)
                self.assertEqual(classify_level(indicator, D(low) - D("0.01")), PerformanceLevel.LOW)
                self.assertEqual(classify_level(indicator, low), PerformanceLevel.MODERATE)
                self.assertEqual(classify_level(indicator, D(high) - D("0.01")), PerformanceLevel.MODERATE)
                self.assertEqual(classify_level(indicator, high), PerformanceLevel.HIGH)
                self.assertEqual(classify_level(indicator, 100), PerformanceLevel.HIGH)

    def test_unusable_values_have_an_unknown_level(self):
        for bad in (None, "abc", True, -1, 100.01, float("nan"), D("Infinity")):
            self.assertEqual(classify_level(EX, bad), PerformanceLevel.UNKNOWN, repr(bad))

    def test_levels_are_exact_even_a_hair_below_a_boundary(self):
        self.assertEqual(classify_level(EX, F(5499999, 100000)), PerformanceLevel.LOW)       # 54.99999
        self.assertEqual(classify_level(EX, F(55000001, 1000000)), PerformanceLevel.MODERATE)


class NumericPrecision(SimpleTestCase):
    """The canonical value is an exact rational; the displayed value is floored. Consequences, pinned."""

    def test_canonical_value_is_exact(self):
        self.assertEqual(to_percent("78.75"), F(7875, 100))
        self.assertEqual(to_percent(D("0.1")) + to_percent(D("0.2")), F(3, 10))      # no float drift
        self.assertEqual(percent_from_counts(2, 3), F(200, 3))

    def test_display_floors_to_two_decimals(self):
        self.assertEqual(display_percent(F(200, 3)), D("66.66"))                      # NOT 66.67: documented consequence
        self.assertEqual(display_percent(F(100, 3)), D("33.33"))
        self.assertEqual(display_percent(to_percent("54.996")), D("54.99"))
        self.assertEqual(display_percent(F(100)), D("100.00"))
        self.assertEqual(display_percent(F(0)), D("0.00"))

    def test_displayed_value_never_contradicts_the_level(self):
        res = determine_eligibility(EX, "54.996", 5)
        self.assertEqual((res.value, res.level), (D("54.99"), PerformanceLevel.LOW))          # never "55.00 and LOW"
        self.assertEqual(determine_eligibility(EX, "55.00", 5).level, PerformanceLevel.MODERATE)

    def test_floor_display_and_exact_classification_always_agree(self):
        rng = random.Random(1101)
        for _ in range(4000):
            canonical = F(rng.randrange(0, 10_000_001), 100_000)                          # 0 .. 100 with 5 decimals
            for indicator in Indicator:
                exact = classify_level(indicator, canonical)
                shown = classify_level(indicator, display_percent(canonical))
                self.assertEqual(exact, shown, (indicator, canonical))

    def test_change_display_truncates_toward_zero(self):
        self.assertEqual(display_change(F(-4999, 1000)), D("-4.99"))
        self.assertEqual(display_change(F(5001, 1000)), D("5.00"))
        self.assertEqual(display_change(F(-5)), D("-5.00"))
        self.assertEqual(display_change(F(19999, 1000)), D("19.99"))

    def test_from_counts(self):
        self.assertEqual(percent_from_counts(11, 20), F(55))
        self.assertIsNone(percent_from_counts(0, 0))                                      # no records is not 0%
        self.assertEqual(percent_from_counts(0, 5), F(0))
        for args in ((-1, 5), (6, 5), (True, 5), (1, -1), (1.5, 5)):
            with self.assertRaises(ValueError, msg=args):
                percent_from_counts(*args)

    def test_float_noise_is_read_through_its_repr(self):
        self.assertEqual(to_percent(0.6 * 100), F(60))
        for bad in ("nan", "inf", "abc", "", True):
            with self.assertRaises(ValueError):
                to_percent(bad)


class MinimumSampleBoundaries(SimpleTestCase):
    def test_below_minimum_is_limited_at_minimum_is_eligible(self):
        for indicator, (_l, _h, _p, min_sample) in APPROVED.items():
            with self.subTest(indicator=indicator.value):
                below = determine_eligibility(indicator, 90, min_sample - 1)
                at = determine_eligibility(indicator, 90, min_sample)
                self.assertEqual((below.eligibility, below.reason), (Eligibility.LIMITED, "SAMPLE_BELOW_MINIMUM"))
                self.assertEqual(at.eligibility, Eligibility.ELIGIBLE)

    def test_same_thresholds_for_every_window(self):
        # "SAME_THRESHOLDS": the policy has no per-window minimum; a 14-day window needs the same sample as a 30-day one.
        for window in TimeWindow:
            self.assertEqual(DEFAULT_POLICY.metric(AT).min_sample, 7, window)
        self.assertEqual(DEFAULT_POLICY.sample_size_policy, "SAME_THRESHOLDS")

    def test_limited_still_carries_value_and_level(self):
        res = determine_eligibility(AT, 100, 6)
        self.assertEqual((res.value, res.level), (D("100.00"), PerformanceLevel.HIGH))


class MissingVersusZero(SimpleTestCase):
    def test_no_records_is_missing_with_no_value_and_unknown_level(self):
        for value, sample in ((None, None), (None, 0)):
            res = determine_eligibility(EX, value, sample)
            self.assertEqual((res.eligibility, res.value, res.level), (Eligibility.MISSING, None, PerformanceLevel.UNKNOWN))

    def test_real_zero_percent_is_valid_evidence(self):
        res = determine_eligibility(EX, 0, 5)
        self.assertEqual((res.eligibility, res.value, res.level), (Eligibility.ELIGIBLE, D("0.00"), PerformanceLevel.LOW))
        self.assertEqual(determine_eligibility(EX, "0.00", 1).eligibility, Eligibility.LIMITED)


class EligibilityRules(SimpleTestCase):
    def kind(self, value, sample, **kw):
        res = determine_eligibility(EX, value, sample, **kw)
        return res.eligibility, res.reason

    def test_invalid_inputs(self):
        cases = {
            "VALUE_OUT_OF_RANGE": [(101, 5), (-0.01, 5), ("100.01", 5)],
            "UNPARSEABLE_VALUE": [("abc", 5), (True, 5), (float("nan"), 5), (float("inf"), 5), ("", 5)],
            "INVALID_SAMPLE_SIZE": [(50, -1), (50, 2.5), (50, "5"), (50, True)],
            "SAMPLE_WITHOUT_VALUE": [(None, 5)],
            "VALUE_WITHOUT_SAMPLE": [(50, 0), (50, None)],
        }
        for expected, inputs in cases.items():
            for value, sample in inputs:
                with self.subTest(value=value, sample=sample):
                    self.assertEqual(self.kind(value, sample), (Eligibility.INVALID, expected))

    def test_upstream_integrity_errors_win(self):
        self.assertEqual(self.kind(80, 5, integrity_error="COUNT_EXCEEDS_TOTAL"), (Eligibility.INVALID, "COUNT_EXCEEDS_TOTAL"))
        self.assertEqual(self.kind(None, None, integrity_error="DUPLICATE_ASSESSMENT_RECORDS")[0], Eligibility.INVALID)

    def test_invalid_evidence_exposes_no_value_or_level(self):
        res = determine_eligibility(EX, 140, 5)
        self.assertEqual((res.canonical, res.value, res.sample_size, res.level), (None, None, None, PerformanceLevel.UNKNOWN))

    def test_freshness_is_judged_against_the_explicit_reference_time(self):
        lookback = DEFAULT_POLICY.historical_lookback
        inside = REF - lookback                                   # exactly at the lookback start: still fresh
        outside = REF - lookback - timedelta(seconds=1)
        self.assertEqual(self.kind(80, 5, evidence_at=inside, reference_time=REF), (Eligibility.ELIGIBLE, None))
        self.assertEqual(self.kind(80, 5, evidence_at=outside, reference_time=REF), (Eligibility.STALE, "OUTSIDE_FRESHNESS_WINDOW"))
        self.assertEqual(self.kind(80, 5, evidence_at=REF - timedelta(seconds=1), reference_time=REF)[0], Eligibility.ELIGIBLE)

    def test_stale_value_is_retained_but_not_current(self):
        res = determine_eligibility(EX, 90, 10, evidence_at=REF - timedelta(days=61), reference_time=REF)
        self.assertEqual((res.eligibility, res.value, res.level), (Eligibility.STALE, D("90.00"), PerformanceLevel.UNKNOWN))

    def test_the_same_evidence_is_not_stale_at_an_earlier_reference_time(self):
        # historical snapshots: the server clock is never consulted
        evidence_at = datetime(2026, 9, 1, tzinfo=timezone.utc)
        self.assertEqual(self.kind(80, 5, evidence_at=evidence_at, reference_time=datetime(2026, 9, 20, tzinfo=timezone.utc))[0],
                         Eligibility.ELIGIBLE)
        self.assertEqual(self.kind(80, 5, evidence_at=evidence_at, reference_time=REF)[0], Eligibility.STALE)

    def test_future_and_naive_timestamps_are_invalid(self):
        self.assertEqual(self.kind(80, 5, evidence_at=REF, reference_time=REF), (Eligibility.INVALID, "FUTURE_EVIDENCE"))
        self.assertEqual(self.kind(80, 5, evidence_at=REF + timedelta(days=1), reference_time=REF)[1], "FUTURE_EVIDENCE")
        self.assertEqual(self.kind(80, 5, evidence_at=datetime(2026, 11, 1), reference_time=REF), (Eligibility.INVALID, "NAIVE_TIMESTAMP"))
        self.assertEqual(self.kind(80, 5, evidence_at=REF - timedelta(days=1), reference_time=datetime(2026, 11, 27))[1], "NAIVE_TIMESTAMP")

    def test_precedence_invalid_over_missing_over_stale_over_limited(self):
        old = REF - timedelta(days=90)
        self.assertEqual(self.kind(140, 5, evidence_at=old, reference_time=REF)[0], Eligibility.INVALID)
        self.assertEqual(self.kind(None, None, evidence_at=old, reference_time=REF)[0], Eligibility.MISSING)
        self.assertEqual(self.kind(90, 1, evidence_at=old, reference_time=REF)[0], Eligibility.STALE)

    def test_numeric_strings_and_decimals_are_accepted(self):
        self.assertEqual(determine_eligibility(EX, "72.5", 4).value, D("72.50"))
        self.assertEqual(determine_eligibility(EX, D("72.5"), 4).value, D("72.50"))


class TrendBoundaries(SimpleTestCase):
    def trend(self, current, previous):
        t, change = classify_trend(to_percent(current), to_percent(previous))
        return t, change

    def test_positive_boundaries(self):
        self.assertEqual(self.trend("70.00", "65.01")[0], Trend.STABLE)                           # +4.99
        self.assertEqual(self.trend("70.00", "65.00"), (Trend.IMPROVING, F(5)))                   # +5.00 is meaningful
        self.assertEqual(self.trend("70.00", "50.01")[0], Trend.IMPROVING)                        # +19.99
        self.assertEqual(self.trend("70.00", "50.00"), (Trend.SIGNIFICANTLY_IMPROVING, F(20)))    # +20.00 is significant

    def test_negative_boundaries(self):
        self.assertEqual(self.trend("65.01", "70.00")[0], Trend.STABLE)                           # -4.99
        self.assertEqual(self.trend("65.00", "70.00"), (Trend.DECLINING, F(-5)))                  # -5.00
        self.assertEqual(self.trend("50.01", "70.00")[0], Trend.DECLINING)                        # -19.99
        self.assertEqual(self.trend("50.00", "70.00"), (Trend.SIGNIFICANTLY_DECLINING, F(-20)))   # -20.00

    def test_no_change_and_extremes(self):
        self.assertEqual(self.trend("80", "80"), (Trend.STABLE, F(0)))
        self.assertEqual(self.trend("100", "0")[0], Trend.SIGNIFICANTLY_IMPROVING)
        self.assertEqual(self.trend("0", "100")[0], Trend.SIGNIFICANTLY_DECLINING)

    def test_classification_uses_exact_values_not_rounded_ones(self):
        # 4.999 pp is STABLE even though it would display as 5.00 if rounded; 5.001 pp is IMPROVING
        self.assertEqual(self.trend("70.999", "66.000")[0], Trend.STABLE)
        self.assertEqual(self.trend("71.001", "66.000")[0], Trend.IMPROVING)

    def test_current_level_and_direction_are_independent(self):
        t, _ = classify_trend(F(50), F(40))
        self.assertEqual((t, classify_level(EX, 50)), (Trend.IMPROVING, PerformanceLevel.LOW))
        t, _ = classify_trend(F(86), F(96))
        self.assertEqual((t, classify_level(EX, 86)), (Trend.DECLINING, PerformanceLevel.HIGH))

    def test_custom_thresholds_are_respected(self):
        policy = replace(DEFAULT_POLICY, meaningful_change=D(10), significant_change=D(30))
        self.assertEqual(classify_trend(F(70), F(65), policy)[0], Trend.STABLE)
        self.assertEqual(classify_trend(F(70), F(40), policy)[0], Trend.SIGNIFICANTLY_IMPROVING)


def result(index, eligibility=Eligibility.ELIGIBLE, keys=frozenset({"p"}), days=14, canonical=None):
    start, end = anchored_period(REF, index, days)
    return PersistencePeriodResult(start, end, eligibility, PerformanceLevel.LOW, keys, canonical)


class RecurrenceAndPersistence(SimpleTestCase):
    def classify(self, periods, policy=DEFAULT_POLICY, ref=REF, comparable=True):
        return classify_persistence(periods, policy, ref, comparable)

    def test_the_unit_is_14_days_and_three_periods(self):
        self.assertEqual((DEFAULT_POLICY.persistence_period_days, DEFAULT_POLICY.persistence_min_periods), (14, 3))
        start, end = anchored_period(REF, 0, 14)
        self.assertEqual((end, end - start), (REF, timedelta(days=14)))
        self.assertEqual(anchored_period(REF, 1, 14)[1], REF - timedelta(days=14))              # consecutive, no gap

    def test_persistent_needs_the_same_problem_in_all_three_latest_eligible_periods(self):
        out = self.classify([result(0), result(1), result(2)])
        self.assertEqual((out.classification, out.problem_key), (Persistence.PERSISTENT, "p"))
        self.assertEqual(self.classify([result(2), result(0), result(1)]).classification, Persistence.PERSISTENT)   # order-free

    def test_a_different_problem_in_one_period_is_not_persistence(self):
        out = self.classify([result(0), result(1, keys=frozenset({"q"})), result(2)])
        self.assertEqual((out.classification, out.problem_key), (Persistence.RECURRING, "p"))   # p still recurs (periods 0 and 2)

    def test_recurring_needs_two_independent_eligible_occurrences(self):
        self.assertEqual(self.classify([result(0), result(1)]).classification, Persistence.RECURRING)
        out = self.classify([result(0), result(1, Eligibility.LIMITED), result(2)])
        self.assertEqual(out.classification, Persistence.RECURRING)          # the limited period is NOT counted as proof

    def test_an_ineligible_period_never_counts_toward_persistence(self):
        out = self.classify([result(0), result(1, Eligibility.LIMITED), result(2, Eligibility.LIMITED)])
        self.assertEqual((out.classification, out.reason), (Persistence.UNKNOWN, "INELIGIBLE_PERIOD"))
        out = self.classify([result(0), result(1, Eligibility.LIMITED), result(2, keys=frozenset())])
        self.assertEqual(out.classification, Persistence.UNKNOWN)

    def test_a_missing_period_is_not_proof_the_problem_disappeared(self):
        out = self.classify([result(0), result(2)])                          # period 1 is absent; p in 0 and 2
        self.assertEqual(out.classification, Persistence.RECURRING)          # recurring (2 occurrences), NOT persistent
        self.assertEqual(self.classify([result(0)]).reason, "INSUFFICIENT_PERIODS")

    def test_isolated_needs_full_coverage(self):
        out = self.classify([result(0), result(1, keys=frozenset()), result(2, keys=frozenset())])
        self.assertEqual((out.classification, out.reason), (Persistence.ISOLATED, "SINGLE_OCCURRENCE_WITH_FULL_COVERAGE"))
        # one occurrence but incomplete coverage must NOT be called isolated
        out = self.classify([result(0), result(1, keys=frozenset())])
        self.assertEqual(out.classification, Persistence.UNKNOWN)

    def test_no_problem_in_full_coverage_is_unknown_with_a_reason_not_persistence(self):
        out = self.classify([result(i, keys=frozenset()) for i in range(3)])
        self.assertEqual((out.classification, out.reason), (Persistence.UNKNOWN, "NO_PROBLEM_IDENTIFIED"))

    def test_problem_identification_unavailable_is_unknown(self):
        out = self.classify([result(i, keys=None) for i in range(3)])
        self.assertEqual((out.classification, out.reason), (Persistence.UNKNOWN, "PROBLEM_IDENTIFICATION_UNAVAILABLE"))

    def test_resolving_needs_values_so_keys_alone_never_resolve(self):
        # no exact period values were supplied (canonical None): the trajectory cannot be established
        for periods in ([result(0, keys=frozenset()), result(1), result(2)], [result(0, keys=frozenset()), result(1, keys=frozenset()), result(2)]):
            self.assertNotIn(Persistence.RESOLVING, self.classify(periods).verified)

    def test_overlapping_periods_are_not_independent(self):
        a, b = result(0), result(1)
        shifted = PersistencePeriodResult(b.start + timedelta(days=3), b.end + timedelta(days=3), b.eligibility, b.level, b.problem_keys)
        self.assertEqual(self.classify([a, shifted, result(2)]).reason, "OVERLAPPING_PERIODS")

    def test_periods_must_be_exactly_the_configured_length(self):
        self.assertEqual(self.classify([result(0, days=7), result(1, days=7)]).reason, "PERIOD_LENGTH_MISMATCH")

    def test_periods_must_be_anchored_to_the_reference_time(self):
        shifted = [PersistencePeriodResult(p.start - timedelta(days=1), p.end - timedelta(days=1), p.eligibility, p.level, p.problem_keys)
                   for p in (result(0), result(1), result(2))]
        self.assertEqual(self.classify(shifted).reason, "PERIODS_NOT_ANCHORED_TO_REFERENCE_TIME")
        self.assertEqual(self.classify([result(0)], ref=datetime(2026, 11, 27)).reason, "PERIODS_NOT_ANCHORED_TO_REFERENCE_TIME")

    def test_half_open_periods_touch_without_overlapping(self):
        a, b = result(0), result(1)
        self.assertEqual(b.end, a.start)                                      # end-exclusive meets start-inclusive
        self.assertNotEqual(self.classify([a, b]).reason, "OVERLAPPING_PERIODS")

    def test_no_periods(self):
        self.assertEqual(self.classify([]).reason, "NO_PERIOD_DATA")

    def test_the_same_record_cannot_fill_two_periods(self):
        # a period appears once per anchor index; the snapshot builder keeps one input per period, so duplicates of the
        # same anchor would overlap and be rejected
        self.assertEqual(self.classify([result(0), result(0), result(1)]).reason, "OVERLAPPING_PERIODS")


E, L, M, S, X = (Eligibility.ELIGIBLE, Eligibility.LIMITED, Eligibility.MISSING, Eligibility.STALE, Eligibility.INVALID)  # X = INVALID
N, C, U, NC, R, ND = (ConflictStatus.NONE, ConflictStatus.DETECTED, ConflictStatus.UNKNOWN, ConflictStatus.NOT_COMPARABLE,
                      ConflictStatus.RESOLVED, ConflictStatus.NOT_APPLICABLE)


def suff(ex=M, qz=M, re_=M, at=M, vi=M, conflict=N):
    return classify_sufficiency({EX: ex, QZ: qz, RE: re_, AT: at, VI: vi}, conflict)


class AcademicConflict(SimpleTestCase):
    def assess(self, exam, quiz, comparable=True, resolved=False, ex_n=5, qz_n=8):
        return assess_academic_conflict(determine_eligibility(EX, exam, ex_n), determine_eligibility(QZ, quiz, qz_n),
                                        comparable, resolved)

    def test_the_documented_example(self):
        out = self.assess(45, 95)
        self.assertEqual((out.status, out.difference_pp, out.higher, out.lower), (C, F(50), QZ, EX))
        self.assertEqual(classify_sufficiency({EX: E, QZ: E, RE: M, AT: E, VI: M}, out.status).level, Sufficiency.MODERATE)

    def test_either_direction(self):
        self.assertEqual(self.assess(95, 45).status, C)
        self.assertEqual(self.assess(95, 45).higher, EX)

    def test_conditions_must_all_hold(self):
        self.assertEqual(self.assess(60, 70).status, N)                              # same dimension, small gap
        self.assertEqual(self.assess(45, 70).status, N)                              # LOW vs MODERATE: not opposite
        self.assertEqual(self.assess(54.99, 85).status, C)                           # LOW vs HIGH, diff 30.01
        self.assertEqual(self.assess(40, 60).status, N)                              # LOW vs MODERATE
        self.assertEqual(self.assess(55, 95).status, N)                              # MODERATE vs HIGH: not opposite

    def test_thirty_point_boundary_with_a_tighter_policy_is_inclusive(self):
        policy = replace(DEFAULT_POLICY, conflict_min_difference_pp=D(40))
        low, high = determine_eligibility(EX, 45, 5), determine_eligibility(QZ, 85, 8)           # diff exactly 40
        self.assertEqual(assess_academic_conflict(low, high, True, False, policy).status, C)
        high = determine_eligibility(QZ, "84.99", 8)                                              # HIGH requires >= 85 -> MODERATE
        self.assertEqual(assess_academic_conflict(low, high, True, False, policy).status, N)

    def test_both_indicators_must_be_eligible(self):
        self.assertEqual(self.assess(45, 95, qz_n=5).status, ND)                    # quiz LIMITED (min 6)
        self.assertEqual(self.assess(45, 95, ex_n=3).status, ND)
        self.assertEqual(self.assess(45, None, qz_n=None).status, ND)

    def test_comparability_is_never_assumed(self):
        self.assertEqual(self.assess(45, 95, comparable=None).status, U)
        self.assertEqual(self.assess(45, 95, comparable=False).status, NC)
        self.assertEqual(self.assess(60, 70, comparable=None).status, U)             # unknown even when values are close

    def test_only_verified_backend_context_resolves_a_conflict(self):
        self.assertEqual(self.assess(45, 95, resolved=True).status, R)
        self.assertEqual(self.assess(45, 95, resolved=False).status, C)
        self.assertEqual(self.assess(60, 70, resolved=True).status, N)               # nothing to resolve

    def test_engagement_is_not_an_academic_assessment_instrument(self):
        # attendance 100 vs exam 35 is a discrepancy between distinct dimensions, not an academic conflict: the function
        # only ever accepts the two assessment indicators
        import inspect
        self.assertEqual(list(inspect.signature(assess_academic_conflict).parameters)[:2], ["exams", "quizzes"])
        self.assertEqual(suff(ex=E, qz=E, at=E, conflict=N).level, Sufficiency.HIGH)


class SufficiencyPolicy(SimpleTestCase):
    def level(self, *a, **kw):
        return suff(*a, **kw).level

    def test_insufficient(self):
        self.assertEqual(self.level(), Sufficiency.INSUFFICIENT)
        self.assertEqual(self.level(ex=X, qz=S, re_=L, at=L, vi=M), Sufficiency.INSUFFICIENT)
        self.assertEqual(self.level(re_=L, at=L, vi=L), Sufficiency.INSUFFICIENT)    # limited engagement alone is NOT low

    def test_historical_only_evidence_does_not_establish_current_sufficiency(self):
        self.assertEqual(self.level(ex=S, qz=S, at=S), Sufficiency.INSUFFICIENT)

    def test_low_rules(self):
        self.assertEqual(self.level(ex=E), Sufficiency.LOW)                          # exactly one academic eligible
        self.assertEqual(suff(ex=E).rule, "SINGLE_ELIGIBLE_ACADEMIC_WITHOUT_ANOTHER_ELIGIBLE_INDICATOR")
        self.assertEqual(self.level(qz=E, re_=L, at=L), Sufficiency.LOW)             # others are only limited
        self.assertEqual(self.level(at=E), Sufficiency.LOW)                          # engagement only
        self.assertEqual(self.level(re_=E, at=E, vi=E), Sufficiency.LOW)
        self.assertEqual(self.level(ex=L), Sufficiency.LOW)                          # valid but limited academic
        self.assertEqual(self.level(ex=L, qz=L, at=E), Sufficiency.LOW)
        self.assertEqual(suff(ex=L, qz=L).rule, "VALID_BUT_LIMITED_ACADEMIC_EVIDENCE")

    def test_single_eligible_academic_is_the_approved_low(self):
        self.assertEqual(DEFAULT_POLICY.single_eligible_academic_sufficiency, "LOW")
        self.assertEqual(self.level(ex=E, qz=L), Sufficiency.LOW)

    def test_moderate_rules(self):
        self.assertEqual(self.level(ex=E, at=E), Sufficiency.MODERATE)               # one academic + one other eligible
        self.assertEqual(self.level(qz=E, re_=E), Sufficiency.MODERATE)
        self.assertEqual(self.level(ex=E, qz=E), Sufficiency.MODERATE)               # both academic, nothing else
        self.assertEqual(suff(ex=E, qz=E).rule, "BOTH_ACADEMIC_ELIGIBLE_WITHOUT_ELIGIBLE_NON_ACADEMIC")
        self.assertEqual(self.level(ex=E, qz=L, at=E), Sufficiency.MODERATE)

    def test_high_needs_both_academic_one_other_and_a_verified_clean_comparison(self):
        for status in (N, R):
            self.assertEqual(self.level(ex=E, qz=E, at=E, conflict=status), Sufficiency.HIGH, status)
        self.assertEqual(suff(ex=E, qz=E, vi=E, conflict=N).rule, "BOTH_ACADEMIC_ELIGIBLE_PLUS_ELIGIBLE_NON_ACADEMIC_COMPARABLE_NO_CONFLICT")

    def test_high_is_capped_by_unresolved_conflict_or_comparability(self):
        for status in (C, U, NC, ND):
            out = suff(ex=E, qz=E, at=E, conflict=status)
            self.assertEqual((out.level, out.caps), (Sufficiency.MODERATE, (str(status),)), status)
            self.assertEqual(out.rule, "HIGH_CAPPED_BY_UNRESOLVED_CONFLICT_OR_COMPARABILITY")

    def test_ineligible_evidence_never_counts_as_eligible(self):
        self.assertEqual(self.level(ex=S, qz=X, at=E), Sufficiency.LOW)
        self.assertEqual(self.level(ex=E, qz=M, at=S, re_=X, vi=L), Sufficiency.LOW)

    def test_order_of_rules_is_deterministic_and_exhaustive(self):
        # every combination of the five eligibilities (x conflict states) yields exactly one defined level
        import itertools
        seen = set()
        for combo in itertools.product((E, L, M, S, X), repeat=5):
            for status in (N, C):
                seen.add(suff(*combo, conflict=status).level)
        self.assertEqual(seen, set(Sufficiency))

    def test_low_and_insufficient_never_become_a_confidence_number(self):
        self.assertFalse(hasattr(suff(ex=E), "confidence"))


# =============================================================== coverage additions (Section 24 A, B, C, F) ====
class ThresholdNeighbourhood(SimpleTestCase):
    """24.A: immediately below / exactly at / immediately above EVERY threshold and minimum sample; zero; 100; null; invalid."""

    def test_below_at_and_above_each_threshold(self):
        step = D("0.01")
        for indicator, (low, high, _p, _n) in APPROVED.items():
            expected = [(D(low) - step, "LOW"), (D(low), "MODERATE"), (D(low) + step, "MODERATE"),
                        (D(high) - step, "MODERATE"), (D(high), "HIGH"), (D(high) + step, "HIGH")]
            for value, level in expected:
                with self.subTest(indicator=indicator.value, value=str(value)):
                    res = determine_eligibility(indicator, value, 100)
                    self.assertEqual(res.level, PerformanceLevel(level))
                    self.assertEqual(res.eligibility, Eligibility.ELIGIBLE)

    def test_below_at_and_above_each_minimum_sample(self):
        for indicator, (_l, _h, _p, minimum) in APPROVED.items():
            got = [determine_eligibility(indicator, 50, n).eligibility for n in (minimum - 1, minimum, minimum + 1)]
            self.assertEqual(got, [Eligibility.LIMITED, Eligibility.ELIGIBLE, Eligibility.ELIGIBLE], indicator)

    def test_a_sample_of_one_and_of_zero(self):
        for indicator in Indicator:
            self.assertEqual(determine_eligibility(indicator, 50, 1).eligibility, Eligibility.LIMITED)
            self.assertEqual(determine_eligibility(indicator, None, 0).eligibility, Eligibility.MISSING)

    def test_zero_and_one_hundred_are_valid_values_for_every_indicator(self):
        for indicator, (_l, _h, _p, minimum) in APPROVED.items():
            zero, full = determine_eligibility(indicator, 0, minimum), determine_eligibility(indicator, 100, minimum)
            self.assertEqual((zero.eligibility, zero.level, zero.value), (Eligibility.ELIGIBLE, PerformanceLevel.LOW, D("0.00")))
            self.assertEqual((full.eligibility, full.level, full.value), (Eligibility.ELIGIBLE, PerformanceLevel.HIGH, D("100.00")))

    def test_null_and_invalid_percentages_for_every_indicator(self):
        for indicator in Indicator:
            self.assertEqual(determine_eligibility(indicator, None, None).eligibility, Eligibility.MISSING)
            for bad in (D("-0.01"), D("100.01"), -1, 101, "abc", float("nan"), True):
                with self.subTest(indicator=indicator.value, bad=repr(bad)):
                    self.assertEqual(determine_eligibility(indicator, bad, 50).eligibility, Eligibility.INVALID)

    def test_decimal_precision_around_the_boundaries(self):
        self.assertEqual(determine_eligibility(EX, "54.999999", 4).level, PerformanceLevel.LOW)
        self.assertEqual(determine_eligibility(EX, "54.999999", 4).value, D("54.99"))
        self.assertEqual(determine_eligibility(EX, "55.000001", 4).level, PerformanceLevel.MODERATE)
        self.assertEqual(determine_eligibility(EX, "84.999999", 4).level, PerformanceLevel.MODERATE)
        self.assertEqual(determine_eligibility(EX, "85.000000", 4).level, PerformanceLevel.HIGH)
        self.assertEqual(determine_eligibility(EX, F(8499999, 100000), 4).value, D("84.99"))


class SufficiencyTruthTable(SimpleTestCase):
    """24.B: every combination of (eligible academic count, limited academic count, eligible engagement/commitment count) x every
    conflict-assessment state, against an explicit table transcribed from the approved rules (not computed by the code)."""

    # (eligible academic, limited academic, eligible non-academic) -> level, for rows that do not depend on the conflict state
    FIXED = {
        (0, 0, 0): Sufficiency.INSUFFICIENT,
        (0, 1, 0): Sufficiency.LOW, (0, 2, 0): Sufficiency.LOW,                   # valid but limited academic evidence
        (0, 0, 1): Sufficiency.LOW, (0, 0, 2): Sufficiency.LOW, (0, 0, 3): Sufficiency.LOW,     # non-academic only
        (0, 1, 1): Sufficiency.LOW, (0, 2, 3): Sufficiency.LOW,
        (1, 0, 0): Sufficiency.LOW,                                               # ONE eligible academic indicator alone
        (1, 1, 0): Sufficiency.LOW,                                               # ...a limited second one is not "eligible"
        (1, 0, 1): Sufficiency.MODERATE, (1, 0, 2): Sufficiency.MODERATE, (1, 0, 3): Sufficiency.MODERATE,
        (1, 1, 1): Sufficiency.MODERATE, (1, 1, 3): Sufficiency.MODERATE,
        (2, 0, 0): Sufficiency.MODERATE,                                          # both academic, no non-academic eligible
    }
    CONFLICT_STATES = (ConflictStatus.NONE, ConflictStatus.RESOLVED, ConflictStatus.DETECTED, ConflictStatus.UNKNOWN,
                       ConflictStatus.NOT_COMPARABLE, ConflictStatus.NOT_APPLICABLE)
    NOISE = (Eligibility.MISSING, Eligibility.LIMITED, Eligibility.STALE, Eligibility.INVALID)

    @staticmethod
    def academic_orders(ea, la):
        base = [Eligibility.ELIGIBLE] * ea + [Eligibility.LIMITED] * la + [Eligibility.MISSING] * (2 - ea - la)
        return {tuple(base), tuple(reversed(base))}                                 # exam/quiz roles swapped

    def test_every_combination(self):
        import itertools
        checked = 0
        for (ea, la, eo), fixed in list(self.FIXED.items()) + [((2, 0, n), None) for n in (1, 2, 3)]:
            for academic in self.academic_orders(ea, la):
                for picks in itertools.combinations((RE, AT, VI), eo):
                    for noise in self.NOISE:                                        # non-eligible evidence must not matter
                        for status in self.CONFLICT_STATES:
                            states = {EX: academic[0], QZ: academic[1]}
                            for indicator in (RE, AT, VI):
                                states[indicator] = Eligibility.ELIGIBLE if indicator in picks else noise
                            got = classify_sufficiency(states, status).level
                            if fixed is not None:
                                expected = fixed
                            else:                                                   # both academic + >=1 non-academic eligible
                                expected = Sufficiency.HIGH if status in (ConflictStatus.NONE, ConflictStatus.RESOLVED) else Sufficiency.MODERATE
                            self.assertEqual(got, expected, (ea, la, eo, academic, picks, noise, status))
                            checked += 1
        self.assertGreater(checked, 1000)

    def test_one_eligible_academic_indicator_alone_is_low_for_either_indicator_and_every_conflict_state(self):
        for academic in ((E, M), (M, E), (E, L), (L, E)):
            for status in self.CONFLICT_STATES:
                states = {EX: academic[0], QZ: academic[1], RE: M, AT: L, VI: S}
                out = classify_sufficiency(states, status)
                self.assertEqual((out.level, out.rule), (Sufficiency.LOW, "SINGLE_ELIGIBLE_ACADEMIC_WITHOUT_ANOTHER_ELIGIBLE_INDICATOR"))

    def test_limited_academic_without_any_eligible_indicator_is_low_and_never_insufficient(self):
        for academic in ((L, M), (M, L), (L, L)):
            self.assertEqual(classify_sufficiency({EX: academic[0], QZ: academic[1], RE: M, AT: M, VI: M}, N).level, Sufficiency.LOW)

    def test_a_conflict_state_only_matters_when_high_would_otherwise_apply(self):
        for status in self.CONFLICT_STATES:
            self.assertEqual(classify_sufficiency({EX: E, QZ: M, RE: M, AT: E, VI: M}, status).level, Sufficiency.MODERATE)
            self.assertEqual(classify_sufficiency({EX: E, QZ: E, RE: M, AT: M, VI: M}, status).level, Sufficiency.MODERATE)

    def test_the_state_recommendation_predicate_follows_the_levels(self):
        from .evidence_policy import permits_state_recommendation
        self.assertEqual([permits_state_recommendation(s) for s in (Sufficiency.INSUFFICIENT, Sufficiency.LOW, Sufficiency.MODERATE, Sufficiency.HIGH)],
                         [False, False, True, True])


class ConflictBoundaries(SimpleTestCase):
    """24.C. Under the approved thresholds a LOW and a HIGH academic value are always MORE than 30 points apart, so the
    "difference below / equal to 30" cases cannot occur together with the required opposite levels. They are therefore
    tested on the generic calculation (opposite-levels requirement switched off in a test-only policy), and the unreachable
    approved-policy cases are proven unreachable instead of being fabricated."""

    generic = replace(DEFAULT_POLICY, conflict_require_opposite_levels=False)

    def diff_status(self, exam, quiz, policy=None):
        return assess_academic_conflict(determine_eligibility(EX, exam, 5), determine_eligibility(QZ, quiz, 8), True, False,
                                        policy or self.generic).status

    def test_generic_difference_below_equal_and_above_thirty(self):
        self.assertEqual(self.diff_status("55", "84.99"), ConflictStatus.NONE)               # 29.99
        self.assertEqual(self.diff_status("55", "85"), ConflictStatus.DETECTED)              # 30.00 (inclusive)
        self.assertEqual(self.diff_status("55", "85.01"), ConflictStatus.DETECTED)           # 30.01
        self.assertEqual(self.diff_status("85", "55"), ConflictStatus.DETECTED)              # either direction
        self.assertEqual(self.diff_status("84.99", "55"), ConflictStatus.NONE)

    def test_the_same_values_under_the_approved_policy_need_opposite_levels(self):
        self.assertEqual(self.diff_status("55", "85", DEFAULT_POLICY), ConflictStatus.NONE)  # MODERATE vs HIGH, diff exactly 30
        self.assertEqual(self.diff_status("54.99", "85", DEFAULT_POLICY), ConflictStatus.DETECTED)      # LOW vs HIGH, diff 30.01

    def test_exactly_thirty_is_unreachable_with_opposite_levels_under_the_approved_thresholds(self):
        smallest = {}
        for low_ind, high_ind in ((EX, QZ), (QZ, EX)):
            low_max = DEFAULT_POLICY.metric(low_ind).low_below - D("0.01")        # highest LOW value
            high_min = DEFAULT_POLICY.metric(high_ind).high_from                  # lowest HIGH value
            smallest[(low_ind, high_ind)] = high_min - low_max
        self.assertEqual(smallest, {(EX, QZ): D("30.01"), (QZ, EX): D("35.01")})
        self.assertTrue(all(d > 30 for d in smallest.values()))                   # so "below 30" / "= 30" never co-occur with LOW-vs-HIGH

    def test_the_boundary_value_just_inside_the_approved_policy_is_detected(self):
        self.assertEqual(self.diff_status("54.99", "85", DEFAULT_POLICY), ConflictStatus.DETECTED)
        self.assertEqual(self.diff_status("85", "49.99", DEFAULT_POLICY), ConflictStatus.DETECTED)

    def test_non_eligible_academic_indicators_are_never_assessed(self):
        for exam_n, quiz_n in ((3, 8), (5, 5), (3, 5)):
            out = assess_academic_conflict(determine_eligibility(EX, 45, exam_n), determine_eligibility(QZ, 95, quiz_n), True, False)
            self.assertEqual(out.status, ConflictStatus.NOT_APPLICABLE)
        for bad in (determine_eligibility(EX, 140, 5), determine_eligibility(EX, None, None),
                    determine_eligibility(EX, 80, 5, evidence_at=REF - timedelta(days=90), reference_time=REF)):
            self.assertEqual(assess_academic_conflict(bad, determine_eligibility(QZ, 95, 8), True, False).status, ConflictStatus.NOT_APPLICABLE)

    def test_engagement_versus_academic_never_reaches_the_conflict_function(self):
        # exam 35 vs attendance 100: assess_academic_conflict only takes the two assessment instruments
        exam, attendance = determine_eligibility(EX, 35, 5), determine_eligibility(AT, 100, 10)
        self.assertEqual((exam.level, attendance.level), (PerformanceLevel.LOW, PerformanceLevel.HIGH))
        # the discrepancy between distinct dimensions does not reduce sufficiency: one eligible academic + one eligible
        # engagement indicator is MODERATE by the ordinary rule, whatever the two values are
        self.assertEqual(suff(ex=E, at=E, conflict=ConflictStatus.NOT_APPLICABLE).level, Sufficiency.MODERATE)


class NonConsecutivePersistence(SimpleTestCase):
    """24.F additions: non-consecutive and not-latest periods."""

    def classify(self, indexes, keys=frozenset({"p"})):
        return classify_persistence([result(i, keys=keys) for i in indexes], DEFAULT_POLICY, REF)

    def test_anchored_but_non_consecutive_periods_are_recurring_not_persistent(self):
        for indexes in ((0, 2, 4), (0, 3), (1, 3, 5)):
            out = self.classify(indexes)
            self.assertEqual(out.classification, Persistence.RECURRING, indexes)

    def test_three_consecutive_periods_that_are_not_the_latest_are_not_persistent_now(self):
        self.assertEqual(self.classify((1, 2, 3)).classification, Persistence.RECURRING)

    def test_more_than_three_consecutive_periods_stay_persistent(self):
        self.assertEqual(self.classify((0, 1, 2, 3, 4)).classification, Persistence.PERSISTENT)

    def test_a_single_old_occurrence_is_insufficient_coverage(self):
        out = self.classify((4,))
        self.assertEqual((out.classification, out.reason), (Persistence.UNKNOWN, "INSUFFICIENT_PERIODS"))


# ================================================================ policy 1.2.0 decisions ====
from .evidence_policy import (  # noqa: E402  (grouped with the 1.2.0 tests that use them)
    PROBLEM_KEY, VIDEO_COMPLETION_THRESHOLD, VIDEO_MINIMUM_AVAILABILITY_HOURS, problem_keys_for,
)


def valued(index, value, *, eligibility=Eligibility.ELIGIBLE):
    """A persistence period whose exact value is `value` (key derived the way the snapshot builder derives it)."""
    start, end = anchored_period(REF, index, 14)
    res = determine_eligibility(EX, value, 4 if eligibility == Eligibility.ELIGIBLE else 3)
    return PersistencePeriodResult(start, end, res.eligibility, res.level, problem_keys_for(EX, res), res.canonical)


class DeterministicProblemIdentity(SimpleTestCase):
    def test_the_five_stable_metric_level_keys(self):
        self.assertEqual({i.value: k for i, k in PROBLEM_KEY.items()}, {
            "official_exams": "LOW_OFFICIAL_EXAM_PERFORMANCE", "ai_quizzes": "LOW_AI_QUIZ_PERFORMANCE", "recitation": "LOW_RECITATION",
            "attendance": "LOW_ATTENDANCE", "video_completion": "LOW_VIDEO_COMPLETION"})
        self.assertEqual(set(PROBLEM_KEY), set(Indicator))

    def test_a_key_exists_only_for_an_eligible_low_metric(self):
        for indicator, (low, _h, _p, minimum) in APPROVED.items():
            eligible_low = determine_eligibility(indicator, D(low) - D("0.01"), minimum)
            eligible_ok = determine_eligibility(indicator, low, minimum)
            self.assertEqual(problem_keys_for(indicator, eligible_low), frozenset({PROBLEM_KEY[indicator]}))
            self.assertEqual(problem_keys_for(indicator, eligible_ok), frozenset())          # assessed, no problem

    def test_no_key_from_missing_stale_invalid_or_limited_evidence(self):
        for res in (determine_eligibility(EX, None, None), determine_eligibility(EX, 10, 2),                       # missing, limited (LOW value!)
                    determine_eligibility(EX, 140, 5), determine_eligibility(EX, 10, 5, evidence_at=REF - timedelta(days=90), reference_time=REF)):
            self.assertIsNone(problem_keys_for(EX, res), res.eligibility)

    def test_keys_are_metric_level_never_topic_level(self):
        self.assertTrue(all(k.startswith("LOW_") for k in PROBLEM_KEY.values()))
        self.assertFalse(any("TOPIC" in k for k in PROBLEM_KEY.values()))


class ResolvingRules(SimpleTestCase):
    """Policy 1.2.0 §2.3: three consecutive eligible non-overlapping 14-day periods, comparable, same metric, an established problem,
    >= 5 pp improvement at BOTH steps."""

    def classify(self, values, comparable=True, **kw):
        periods = [valued(2 - i, v) for i, v in enumerate(values)]                    # oldest first -> index 2, 1, 0
        return classify_persistence(periods, DEFAULT_POLICY, REF, comparable)

    def test_the_approved_example(self):
        out = self.classify([30, 40, 55])
        # LOW, LOW, MODERATE: the problem appears in two periods (RECURRING, not PERSISTENT) and improved >= 5 pp twice (RESOLVING)
        self.assertEqual(out.verified, frozenset({Persistence.RECURRING, Persistence.RESOLVING}))
        self.assertEqual((out.classification, out.problem_key), (Persistence.RECURRING, "LOW_OFFICIAL_EXAM_PERFORMANCE"))

    def test_resolving_may_cross_its_original_threshold_and_stay_low_overall(self):
        self.assertIn(Persistence.RESOLVING, self.classify([30, 40, 50]).verified)       # never leaves LOW
        self.assertIn(Persistence.RESOLVING, self.classify([30, 40, 55]).verified)       # crosses 55 (LOW -> MODERATE)
        self.assertIn(Persistence.RESOLVING, self.classify([30, 40, 90]).verified)       # crosses into HIGH

    def test_each_step_must_improve_by_at_least_five_points(self):
        self.assertIn(Persistence.RESOLVING, self.classify([30, 35, 40]).verified)                   # exactly +5, +5
        self.assertNotIn(Persistence.RESOLVING, self.classify(["30", "34.99", "40"]).verified)       # first step +4.99
        self.assertNotIn(Persistence.RESOLVING, self.classify([30, 40, "44.99"]).verified)           # second step +4.99
        self.assertNotIn(Persistence.RESOLVING, self.classify([30, 31, 55]).verified)                # only one meaningful step
        self.assertNotIn(Persistence.RESOLVING, self.classify([30, 55, 56]).verified)

    def test_flat_or_declining_is_not_resolving(self):
        for values in ([40, 40, 40], [50, 40, 30], [30, 40, 30], [30, 50, 45]):
            self.assertNotIn(Persistence.RESOLVING, self.classify(values).verified, values)

    def test_the_problem_must_have_been_established_in_the_oldest_period(self):
        self.assertNotIn(Persistence.RESOLVING, self.classify([60, 70, 80]).verified)    # never a problem: improvement alone is not resolution
        self.assertNotIn(Persistence.RESOLVING, self.classify([56, 62, 70]).verified)

    def test_comparability_must_be_verified_never_assumed(self):
        for comparable in (None, False):
            self.assertEqual(self.classify([30, 40, 55], comparable).verified, frozenset({Persistence.RECURRING}))      # RESOLVING withheld
        # with nothing else verifiable, the reason is the missing comparability, never an inferred resolution
        for comparable, reason in ((None, "COMPARABILITY_UNVERIFIED"), (False, "PERIODS_NOT_COMPARABLE")):
            out = self.classify([50, 56, 70], comparable)
            self.assertEqual((out.classification, out.reason, out.verified), (Persistence.UNKNOWN, reason, frozenset()))

    def test_all_three_periods_must_be_present_and_eligible_no_gap_filling(self):
        base = [valued(2, 30), valued(1, 40), valued(0, 55)]
        for broken in ([base[0], base[2]], [base[0], valued(1, 40, eligibility=Eligibility.LIMITED), base[2]], [base[1], base[2]]):
            self.assertNotIn(Persistence.RESOLVING, classify_persistence(broken, DEFAULT_POLICY, REF, True).verified)
        # an older measurement cannot stand in for a missing middle period
        self.assertNotIn(Persistence.RESOLVING, classify_persistence([valued(3, 20), base[0], base[2]], DEFAULT_POLICY, REF, True).verified)

    def test_overlapping_periods_never_resolve(self):
        a, b, c = valued(2, 30), valued(1, 40), valued(0, 55)
        shifted = PersistencePeriodResult(b.start + timedelta(days=2), b.end + timedelta(days=2), b.eligibility, b.level, b.problem_keys, b.canonical)
        out = classify_persistence([a, shifted, c], DEFAULT_POLICY, REF, True)
        self.assertEqual((out.classification, out.reason), (Persistence.UNKNOWN, "OVERLAPPING_PERIODS"))

    def test_resolving_is_never_a_good_state_or_a_gone_problem(self):
        out = self.classify([30, 40, 50])
        self.assertIn(Persistence.PERSISTENT, out.verified)                              # still LOW in every period
        self.assertEqual(out.problem_key, "LOW_OFFICIAL_EXAM_PERFORMANCE")

    def test_unavailable_values_do_not_infer_resolution(self):
        periods = [result(2, keys=frozenset({"p"})), result(1, keys=frozenset({"p"})), result(0, keys=frozenset())]
        self.assertNotIn(Persistence.RESOLVING, classify_persistence(periods, DEFAULT_POLICY, REF, True).verified)


class IsolatedRules(SimpleTestCase):
    def classify(self, values, comparable=True, extra=()):
        periods = [valued(2 - i, v) for i, v in enumerate(values)] + list(extra)
        return classify_persistence(periods, DEFAULT_POLICY, REF, comparable)

    def test_the_approved_example_high_low_high(self):
        out = self.classify([90, 40, 90])
        self.assertEqual((out.classification, out.verified), (Persistence.ISOLATED, frozenset({Persistence.ISOLATED})))

    def test_the_isolated_period_may_be_any_of_the_three(self):
        for values in ([40, 90, 90], [90, 40, 90], [90, 90, 40]):
            self.assertEqual(self.classify(values).classification, Persistence.ISOLATED, values)

    def test_two_or_three_occurrences_are_not_isolated(self):
        self.assertNotIn(Persistence.ISOLATED, self.classify([40, 40, 90]).verified)
        self.assertEqual(self.classify([40, 40, 90]).classification, Persistence.RECURRING)
        self.assertNotIn(Persistence.ISOLATED, self.classify([40, 40, 40]).verified)

    def test_an_older_occurrence_makes_it_recurring_not_isolated(self):
        out = self.classify([90, 40, 90], extra=[valued(3, 30)])
        self.assertEqual(out.classification, Persistence.RECURRING)
        self.assertNotIn(Persistence.ISOLATED, out.verified)

    def test_missing_ineligible_or_incomparable_coverage_never_infers_isolation(self):
        base = [valued(2, 90), valued(1, 40), valued(0, 90)]
        for periods in ([base[0], base[1]], [base[1], base[2]], [base[0], base[2]],
                        [base[0], valued(1, 40, eligibility=Eligibility.LIMITED), base[2]]):
            out = classify_persistence(periods, DEFAULT_POLICY, REF, True)
            self.assertNotIn(Persistence.ISOLATED, out.verified)
            self.assertEqual(out.classification, Persistence.UNKNOWN)
        for comparable, reason in ((None, "COMPARABILITY_UNVERIFIED"), (False, "PERIODS_NOT_COMPARABLE")):
            out = self.classify([90, 40, 90], comparable)
            self.assertEqual((out.classification, out.reason), (Persistence.UNKNOWN, reason))

    def test_overlapping_periods_never_isolate(self):
        a, b, c = valued(2, 90), valued(1, 40), valued(0, 90)
        shifted = PersistencePeriodResult(b.start + timedelta(days=2), b.end + timedelta(days=2), b.eligibility, b.level, b.problem_keys, b.canonical)
        self.assertEqual(classify_persistence([a, shifted, c], DEFAULT_POLICY, REF, True).reason, "OVERLAPPING_PERIODS")

    def test_no_problem_at_all_is_not_isolated(self):
        out = self.classify([90, 90, 90])
        self.assertEqual((out.classification, out.reason), (Persistence.UNKNOWN, "NO_PROBLEM_IDENTIFIED"))


class CurrentPersistenceAndOverlap(SimpleTestCase):
    def classify(self, periods, comparable=True):
        return classify_persistence(periods, DEFAULT_POLICY, REF, comparable)

    def test_persistence_is_evaluated_on_the_latest_three_periods_only(self):
        full = [valued(i, 30) for i in range(5)]
        self.assertEqual(self.classify(full).classification, Persistence.PERSISTENT)
        # latest period missing: the three OLDER eligible periods must not be used instead
        out = self.classify(full[1:])
        self.assertNotEqual(out.classification, Persistence.PERSISTENT)
        self.assertNotIn(Persistence.PERSISTENT, out.verified)
        self.assertIn(Persistence.RECURRING, out.verified)                                # >= 2 independent occurrences remain true

    def test_an_ineligible_latest_period_is_not_skipped(self):
        periods = [valued(0, 30, eligibility=Eligibility.LIMITED), valued(1, 30), valued(2, 30), valued(3, 30)]
        out = self.classify(periods)
        self.assertNotIn(Persistence.PERSISTENT, out.verified)
        self.assertIn(Persistence.RECURRING, out.verified)

    def test_an_ineligible_middle_period_is_not_skipped(self):
        periods = [valued(0, 30), valued(1, 30, eligibility=Eligibility.LIMITED), valued(2, 30), valued(3, 30)]
        self.assertNotIn(Persistence.PERSISTENT, self.classify(periods).verified)

    def test_the_latest_three_periods_decide_not_the_oldest_three(self):
        # five periods: the latest three are LOW, the two older ones are fine -> PERSISTENT now
        latest_low = [valued(0, 30), valued(1, 30), valued(2, 30), valued(3, 90), valued(4, 90)]
        self.assertIn(Persistence.PERSISTENT, self.classify(latest_low).verified)
        # the reverse: the two latest are fine but the three OLDEST are LOW -> not persistent today
        oldest_low = [valued(0, 90), valued(1, 90), valued(2, 30), valued(3, 30), valued(4, 30)]
        out = self.classify(oldest_low)
        self.assertNotIn(Persistence.PERSISTENT, out.verified)
        self.assertIn(Persistence.RECURRING, out.verified)                                   # the history is still reported
        # one fine period inside the latest three breaks persistence even though older periods are all LOW
        broken = [valued(0, 30), valued(1, 90), valued(2, 30), valued(3, 30), valued(4, 30)]
        self.assertNotIn(Persistence.PERSISTENT, self.classify(broken).verified)

    def test_recurrence_still_needs_two_independent_valid_occurrences(self):
        self.assertNotIn(Persistence.RECURRING, self.classify([valued(0, 30), valued(1, 70), valued(2, 70)]).verified)
        self.assertIn(Persistence.RECURRING, self.classify([valued(0, 30), valued(1, 70), valued(2, 30)]).verified)

    def test_persistent_and_resolving_can_both_hold_and_both_are_reported(self):
        out = self.classify([valued(2, 30), valued(1, 40), valued(0, 50)])
        self.assertEqual(out.verified, frozenset({Persistence.PERSISTENT, Persistence.RECURRING, Persistence.RESOLVING}))
        self.assertEqual(out.classification, Persistence.PERSISTENT)                      # single-valued MIRROR, documented as not a precedence rule
        self.assertEqual(out.reason, "SAME_PROBLEM_IN_ALL_REQUIRED_PERIODS")

    def test_persistent_and_recurring_do_not_need_comparability(self):
        out = self.classify([valued(i, 30) for i in range(3)], comparable=None)
        self.assertEqual(out.classification, Persistence.PERSISTENT)

    def test_resolving_with_unverified_comparability_keeps_the_independently_verified_facts(self):
        out = self.classify([valued(2, 30), valued(1, 40), valued(0, 50)], comparable=None)
        self.assertEqual(out.verified, frozenset({Persistence.PERSISTENT, Persistence.RECURRING}))     # RESOLVING withheld, not the rest

    def test_isolated_and_resolving_can_hold_together(self):
        out = self.classify([valued(2, 50), valued(1, 56), valued(0, 70)])
        self.assertEqual(out.verified, frozenset({Persistence.ISOLATED, Persistence.RESOLVING}))
        self.assertEqual(out.classification, Persistence.ISOLATED)


class CollectorPolicyConfiguration(SimpleTestCase):
    def test_video_and_attempt_policy_constants_are_defined_once(self):
        self.assertEqual((VIDEO_COMPLETION_THRESHOLD, VIDEO_MINIMUM_AVAILABILITY_HOURS), (95, 72))
        self.assertEqual(DEFAULT_POLICY.video_completion_threshold, D(95))
        self.assertEqual(DEFAULT_POLICY.video_minimum_availability, timedelta(hours=72))
        self.assertEqual(DEFAULT_POLICY.attempt_selection, "LATEST_COMPLETED_ATTEMPT")

    def test_unsupported_collector_policies_are_refused(self):
        for build in (lambda: replace(DEFAULT_POLICY, attempt_selection="BEST_ATTEMPT"), lambda: replace(DEFAULT_POLICY, attempt_selection="FIRST_ATTEMPT"),
                      lambda: replace(DEFAULT_POLICY, video_completion_threshold=D(0)), lambda: replace(DEFAULT_POLICY, video_completion_threshold=D(101)),
                      lambda: replace(DEFAULT_POLICY, video_minimum_availability_hours=-1)):
            with self.assertRaises(PolicyConfigError):
                build()


class DisplayTruncationNearBoundaries(SimpleTestCase):
    """Policy 1.2.0 §2.1: exact arithmetic everywhere; truncated display; never a misleading near-boundary interpretation."""

    def test_displayed_values_can_mislead_about_a_change_but_the_classification_uses_the_exact_one(self):
        current, previous = F(71001, 1000), F(66009, 1000)                                  # shown 71.00 and 66.00
        self.assertEqual((display_percent(current), display_percent(previous)), (D("71.00"), D("66.00")))
        trend, change = classify_trend(current, previous)
        self.assertEqual((trend, change), (Trend.STABLE, F(4992, 1000)))                    # exact 4.992 < 5
        self.assertEqual(display_change(change), D("4.99"))                                 # the published change never reaches 5.00

    def test_exactly_five_points_is_a_meaningful_change_and_is_published_as_5_00(self):
        trend, change = classify_trend(F(70), F(65))
        self.assertEqual((trend, display_change(change)), (Trend.IMPROVING, D("5.00")))

    def test_the_level_never_contradicts_the_displayed_value_at_every_threshold(self):
        for indicator, (low, high, _p, _n) in APPROVED.items():
            for boundary in (D(low), D(high)):
                just_below = to_percent(boundary) - F(1, 1000)
                self.assertEqual(display_percent(just_below), boundary - D("0.01"))              # shown one cent below the boundary...
                self.assertNotEqual(classify_level(indicator, just_below), classify_level(indicator, boundary))   # ...and classified below it

    def test_the_serialised_snapshot_carries_the_precision_notice(self):
        from . import evidence_testing as fx
        block = fx.high_attendance_low_academic().to_dict()["value_precision"]
        self.assertEqual(block["displayed_percentages"], "TRUNCATED_TO_2_DECIMALS")
        self.assertEqual(block["displayed_change_percentage_points"], "TRUNCATED_TOWARD_ZERO_TO_2_DECIMALS")
        self.assertIn("never inputs to a calculation", block["note"])

    def test_calculations_never_use_the_displayed_value(self):
        # the 3rd-decimal part decides the level: 54.999 is LOW although it displays as 54.99 and 55.000 is MODERATE
        self.assertEqual(determine_eligibility(EX, "54.999", 4).level, PerformanceLevel.LOW)
        self.assertEqual(determine_eligibility(EX, "55.000", 4).level, PerformanceLevel.MODERATE)
        # and a conflict at exactly the 30 pp boundary is decided on exact values
        policy = replace(DEFAULT_POLICY, conflict_require_opposite_levels=False)
        low, high = determine_eligibility(EX, "55.000", 5), determine_eligibility(QZ, "84.999", 8)
        self.assertEqual(assess_academic_conflict(low, high, True, False, policy).status, ConflictStatus.NONE)       # 29.999 < 30
