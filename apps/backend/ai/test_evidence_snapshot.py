"""Stage 00 snapshot: assembly, reference time and windows, authorisation guard, eligibility / freshness / sufficiency
wiring, like-for-like trends, persistence, topics, invalid and contradictory inputs, and the synthetic scenario
fixtures. No database, no network, no LLM."""
import json
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal

from django.test import SimpleTestCase

from . import evidence_testing as fx
from .evidence_policy import (
    DEFAULT_POLICY, ConflictStatus, Eligibility, Indicator, PerformanceLevel, Persistence, Sufficiency, TimeWindow, Trend,
)
from .evidence_snapshot import (
    AuthorizedContext, EvidenceScope, EvidenceSnapshotError, IndicatorInput, PersistencePeriodInput, ObservationPeriod,
    TopicInput, UnauthorizedEvidenceError, build_evidence_snapshot, clean_label, new_snapshot_id,
)

EX, QZ, RE, AT, VI = fx.EX, fx.QZ, fx.RE, fx.AT, fx.VI
REF = fx.REF


def section(snap, indicator):
    return next(i for i in snap.to_dict()["indicators"] if i["metric"] == indicator.value)


class SnapshotShape(SimpleTestCase):
    def test_all_five_indicators_are_always_present(self):
        snap = fx.nothing_supplied()
        self.assertEqual([i.indicator for i in snap.indicators], list(Indicator))
        for ev in snap.indicators:
            self.assertEqual((ev.eligibility, ev.value_percent, ev.performance_level),
                             (Eligibility.MISSING, None, PerformanceLevel.UNKNOWN))

    def test_serialised_missing_value_is_null_not_zero(self):
        for item in fx.nothing_supplied().to_dict()["indicators"]:
            self.assertEqual((item["metric_value_percent"], item["sample_size"], item["performance_level"]), (None, None, "UNKNOWN"))

    def test_identifier_policy_reference_time_and_period(self):
        data = fx.high_attendance_low_academic().to_dict()
        self.assertEqual(data["evidence_snapshot_id"], "snap-test-1")
        self.assertEqual(data["policy_version"], "1.2.0")
        self.assertEqual(data["reference_time"], "2026-11-27T12:00:00+00:00")
        self.assertEqual(data["observation_period"]["start"], "2026-10-28T12:00:00+00:00")
        self.assertEqual((data["observation_period"]["end"], data["observation_period"]["days"], data["observation_period"]["window"]),
                         (data["reference_time"], 30, "PRIMARY"))
        self.assertEqual(data["observation_period"]["interval"], "HALF_OPEN_START_INCLUSIVE_END_EXCLUSIVE")

    def test_priorities_are_independent_scores_and_never_combined(self):
        data = fx.high_attendance_low_academic().to_dict()
        self.assertEqual({i["metric"]: i["evidence_priority"] for i in data["indicators"]},
                         {"official_exams": 90, "ai_quizzes": 70, "recitation": 80, "attendance": 90, "video_completion": 80})
        text = json.dumps(data).lower()
        for forbidden in ("weighted", "combined_score", "overall_score", "composite"):
            self.assertNotIn(forbidden, text)

    def test_metric_names_and_categories_in_the_payload(self):
        cats = {i["metric"]: i["category"] for i in fx.nothing_supplied().to_dict()["indicators"]}
        self.assertEqual(cats, {"official_exams": "ACADEMIC_PERFORMANCE", "ai_quizzes": "ACADEMIC_PERFORMANCE",
                                "recitation": "STUDY_COMMITMENT", "attendance": "ENGAGEMENT", "video_completion": "ENGAGEMENT"})

    def test_serialisation_is_deterministic_and_round_trips(self):
        a, b = fx.with_topics(), fx.with_topics()
        self.assertEqual(a.to_json(), b.to_json())
        self.assertIn("الكسور", a.to_json())
        self.assertEqual(json.loads(a.to_json())["evidence_snapshot_id"], "snap-test-1")

    def test_no_personal_identifiers_or_scope_references_are_serialised(self):
        text = fx.high_attendance_low_academic().to_json().lower()
        for forbidden in ("name", "phone", "email", "environment_ref", "enrollment_ref", "student_id", "env.synthetic", "enr.synthetic"):
            self.assertNotIn(forbidden, text)

    def test_evidence_ids_are_stable_unique_and_snapshot_scoped(self):
        index = fx.improving_but_weak().evidence_index()
        self.assertIn("ev.official_exams", index)
        self.assertIn("ev.official_exams.trend", index)
        self.assertNotIn("ev.attendance.trend", index)
        self.assertEqual(len(index), len(set(index)))

    def test_new_snapshot_id_matches_the_identifier_rule(self):
        a, b = new_snapshot_id(), new_snapshot_id()
        self.assertNotEqual(a, b)
        fx.snapshot(snapshot_id=a)


class ScenarioFixtures(SimpleTestCase):
    def test_high_attendance_low_academic_is_not_an_academic_conflict(self):
        snap = fx.high_attendance_low_academic()
        self.assertEqual(snap.indicator(AT).performance_level, PerformanceLevel.HIGH)
        self.assertEqual(snap.indicator(EX).performance_level, PerformanceLevel.LOW)
        self.assertEqual(snap.conflict.status, ConflictStatus.NONE)               # engagement vs academic is not that
        self.assertEqual(snap.sufficiency, Sufficiency.HIGH)                       # and it does not reduce sufficiency

    def test_low_attendance_high_academic(self):
        snap = fx.low_attendance_high_academic()
        self.assertEqual((snap.indicator(AT).performance_level, snap.indicator(EX).performance_level),
                         (PerformanceLevel.LOW, PerformanceLevel.HIGH))
        self.assertEqual(snap.sufficiency, Sufficiency.HIGH)

    def test_missing_academic_evidence(self):
        snap = fx.missing_academic()
        self.assertEqual(snap.sufficiency, Sufficiency.LOW)
        codes = [(lim.code, lim.indicators) for lim in snap.limitations]
        self.assertIn(("MISSING_DATA", (EX,)), codes)
        self.assertIn(("MISSING_DATA", (QZ,)), codes)
        self.assertIn(("INSUFFICIENT_EVIDENCE", ()), codes)

    def test_insufficient_samples_are_limited_not_eligible(self):
        snap = fx.insufficient_samples()
        self.assertTrue(all(i.eligibility == Eligibility.LIMITED for i in snap.indicators))
        self.assertEqual(snap.sufficiency, Sufficiency.LOW)
        self.assertEqual(snap.indicator(EX).performance_level, PerformanceLevel.HIGH)

    def test_nothing_supplied_is_insufficient(self):
        self.assertEqual(fx.nothing_supplied().sufficiency, Sufficiency.INSUFFICIENT)

    def test_material_academic_conflict_caps_sufficiency_at_moderate(self):
        snap = fx.conflicting_exam_quiz()
        self.assertEqual((snap.conflict.status, snap.conflict.difference_pp, snap.sufficiency),
                         (ConflictStatus.DETECTED, 50, Sufficiency.MODERATE))
        block = snap.to_dict()["material_academic_conflict"]
        self.assertEqual((block["status"], block["difference_percentage_points"], block["higher_indicator"], block["lower_indicator"]),
                         ("DETECTED", 50, "ai_quizzes", "official_exams"))
        self.assertEqual(snap.to_dict()["overall_evidence_sufficiency"]["capped_by"], ["DETECTED"])
        self.assertIn("UNRESOLVED_CONFLICT", [lim.code for lim in snap.limitations])

    def test_unknown_comparability_is_never_assumed_and_blocks_high(self):
        snap = fx.snapshot(indicators=[(EX, 80, 5), (QZ, 80, 8), (AT, 90, 10)])                  # comparability not stated
        self.assertEqual((snap.conflict.status, snap.sufficiency), (ConflictStatus.UNKNOWN, Sufficiency.MODERATE))
        snap = fx.snapshot(indicators=[(EX, 80, 5), (QZ, 80, 8), (AT, 90, 10)], comparability=False)
        self.assertEqual((snap.conflict.status, snap.sufficiency), (ConflictStatus.NOT_COMPARABLE, Sufficiency.MODERATE))

    def test_a_resolving_context_must_come_from_the_backend_and_restores_high(self):
        snap = fx.snapshot(indicators=[(EX, 45, 5), (QZ, 95, 8), (AT, 90, 10)], comparability=True, resolved=True)
        self.assertEqual((snap.conflict.status, snap.sufficiency), (ConflictStatus.RESOLVED, Sufficiency.HIGH))

    def test_missing_history_missing_topics_and_unknown_persistence(self):
        snap = fx.high_attendance_low_academic()
        for item in snap.to_dict()["indicators"]:
            hc = item["historical_comparison"]
            self.assertEqual((hc["trend"], hc["reason"], hc["evidence_id"]), ("UNKNOWN", "NO_HISTORICAL_DATA", None))
            self.assertEqual((item["problem_persistence"]["classification"], item["problem_persistence"]["evidence_id"]),
                             ("UNKNOWN", None))
        topics = snap.to_dict()["topic_level_evidence"]
        self.assertEqual((topics["status"], topics["items"]), ("UNAVAILABLE", []))
        codes = [lim.code for lim in snap.limitations]
        self.assertIn("MISSING_HISTORY", codes)
        self.assertIn("MISSING_TOPIC_EVIDENCE", codes)


class EligibilityAndFreshness(SimpleTestCase):
    def test_each_eligibility_value_is_reachable(self):
        old = REF - timedelta(days=61)
        snap = fx.snapshot(indicators=[(EX, 80, 4), (QZ, 80, 5), (RE, None, None), (AT, 80, 7, old), (VI, 140, 8)])
        self.assertEqual({i.indicator: i.eligibility for i in snap.indicators},
                         {EX: Eligibility.ELIGIBLE, QZ: Eligibility.LIMITED, RE: Eligibility.MISSING,
                          AT: Eligibility.STALE, VI: Eligibility.INVALID})

    def test_invalid_is_visible_with_a_reason_and_no_value(self):
        snap = fx.snapshot(indicators=[(VI, 140, 8)])
        item = section(snap, VI)
        self.assertEqual((item["evidence_eligibility"], item["eligibility_reason"], item["metric_value_percent"], item["performance_level"]),
                         ("INVALID", "VALUE_OUT_OF_RANGE", None, "UNKNOWN"))
        self.assertIn(("INVALID_DATA", (VI,)), [(lim.code, lim.indicators) for lim in snap.limitations])

    def test_stale_value_is_kept_but_is_not_current_performance(self):
        item = section(fx.snapshot(indicators=[(AT, 90, 10, REF - timedelta(days=61))]), AT)
        self.assertEqual((item["evidence_eligibility"], item["metric_value_percent"], item["performance_level"]), ("STALE", 90, "UNKNOWN"))

    def test_freshness_uses_the_explicit_reference_time(self):
        evidence_at = datetime(2026, 9, 20, tzinfo=REF.tzinfo)
        later = fx.snapshot(indicators=[(AT, 90, 10, evidence_at)])
        self.assertEqual(later.indicator(AT).eligibility, Eligibility.STALE)
        earlier_ref = datetime(2026, 10, 1, tzinfo=REF.tzinfo)
        earlier = fx.snapshot(indicators=[(AT, 90, 10, evidence_at)], reference_time=earlier_ref,
                              period=ObservationPeriod(earlier_ref - timedelta(days=30), earlier_ref, TimeWindow.PRIMARY))
        self.assertEqual(earlier.indicator(AT).eligibility, Eligibility.ELIGIBLE)

    def test_historical_only_evidence_does_not_establish_current_sufficiency(self):
        old = REF - timedelta(days=90)
        snap = fx.snapshot(indicators=[(EX, 80, 5, old), (QZ, 80, 8, old), (AT, 90, 10, old)], comparability=True)
        self.assertEqual(snap.sufficiency, Sufficiency.INSUFFICIENT)

    def test_future_evidence_is_invalid(self):
        snap = fx.snapshot(indicators=[(EX, 80, 5, REF + timedelta(hours=1))])
        self.assertEqual((snap.indicator(EX).eligibility, snap.indicator(EX).reason), (Eligibility.INVALID, "FUTURE_EVIDENCE"))


class ReferenceTimeAndWindows(SimpleTestCase):
    def test_reference_time_is_required_and_must_be_timezone_aware(self):
        with self.assertRaises(EvidenceSnapshotError):
            fx.snapshot(reference_time=datetime(2026, 11, 27, 12, 0))
        with self.assertRaises(TypeError):
            build_evidence_snapshot(snapshot_id="s", period=fx.CURRENT, context=fx.CONTEXT)         # no implicit "now"

    def test_the_period_must_end_at_the_reference_time(self):
        with self.assertRaises(EvidenceSnapshotError):
            fx.snapshot(reference_time=REF + timedelta(days=1))

    def test_each_window_has_exactly_its_policy_duration(self):
        for window, days in ((TimeWindow.SHORT_TERM, 14), (TimeWindow.PRIMARY, 30), (TimeWindow.HISTORICAL, 60)):
            period = ObservationPeriod(REF - timedelta(days=days), REF, window)
            self.assertEqual(fx.snapshot(period=period).period.days, days)
            bad = ObservationPeriod(REF - timedelta(days=days + 1), REF, window)
            with self.assertRaises(EvidenceSnapshotError):
                fx.snapshot(period=bad)

    def test_naive_reversed_or_wrongly_typed_periods_are_rejected(self):
        naive = ObservationPeriod(datetime(2026, 10, 28), datetime(2026, 11, 27), TimeWindow.PRIMARY)
        reversed_ = ObservationPeriod(REF, REF - timedelta(days=30), TimeWindow.PRIMARY)
        for period in (naive, reversed_, ObservationPeriod(REF - timedelta(days=30), REF, "PRIMARY")):
            with self.assertRaises(EvidenceSnapshotError):
                period.check(DEFAULT_POLICY)

    def test_short_term_and_primary_are_distinct_snapshots_not_independent_observations(self):
        short = fx.snapshot(period=fx.SHORT, indicators=[(AT, 90, 7)])
        primary = fx.snapshot(indicators=[(AT, 90, 10)])
        self.assertNotEqual(short.period.window, primary.period.window)
        self.assertEqual(short.period.end, primary.period.end)                          # they overlap: never combined


class Authorization(SimpleTestCase):
    other = EvidenceScope("env.synthetic.2", "enr.synthetic.9")

    def test_foreign_scope_is_rejected_before_a_snapshot_exists(self):
        foreign = IndicatorInput(EX, 80, 5, self.other)
        with self.assertRaises(UnauthorizedEvidenceError):
            build_evidence_snapshot(snapshot_id="s", reference_time=REF, period=fx.CURRENT, context=fx.CONTEXT, indicators=[foreign])

    def test_missing_scope_is_rejected_too(self):
        with self.assertRaises(UnauthorizedEvidenceError):
            build_evidence_snapshot(snapshot_id="s", reference_time=REF, period=fx.CURRENT, context=fx.CONTEXT,
                                    indicators=[IndicatorInput(EX, 80, 5)])

    def test_one_foreign_item_among_valid_ones_rejects_everything(self):
        good = IndicatorInput(AT, 80, 10, fx.SCOPE)
        bad = IndicatorInput(EX, 80, 5, EvidenceScope(fx.SCOPE.environment_ref, "enr.synthetic.9"))     # same tenant, other student
        with self.assertRaises(UnauthorizedEvidenceError):
            build_evidence_snapshot(snapshot_id="s", reference_time=REF, period=fx.CURRENT, context=fx.CONTEXT, indicators=[good, bad])

    def test_foreign_history_persistence_and_topics_are_rejected(self):
        with self.assertRaises(UnauthorizedEvidenceError):
            fx.snapshot(indicators=[(EX, 80, 5)], history=[fx.history(EX, 60, 5, scope=self.other)])
        with self.assertRaises(UnauthorizedEvidenceError):
            fx.snapshot(indicators=[(AT, 40, 10)], persistence=[fx.persistence(AT, fx.persistence_period(0, 40, 8, scope=self.other))])
        with self.assertRaises(UnauthorizedEvidenceError):
            fx.snapshot(topics=[TopicInput("t.a", "A", EX, Eligibility.ELIGIBLE, "WEAKNESS", self.other)])

    def test_it_is_not_merely_labelled_invalid(self):
        try:
            build_evidence_snapshot(snapshot_id="s", reference_time=REF, period=fx.CURRENT, context=fx.CONTEXT,
                                    indicators=[IndicatorInput(EX, 80, 5, self.other)])
        except UnauthorizedEvidenceError as exc:
            self.assertNotIn("synthetic", str(exc))                                    # no identifiers in the message
        else:
            self.fail("cross-tenant evidence must not produce a snapshot")

    def test_scope_references_must_be_well_formed(self):
        with self.assertRaises(EvidenceSnapshotError):
            EvidenceScope("bad ref!", "x")


class Inputs(SimpleTestCase):
    def test_duplicate_indicator_is_rejected(self):
        with self.assertRaises(EvidenceSnapshotError):
            fx.snapshot(indicators=[(EX, 80, 5), (EX, 70, 5)])

    def test_unknown_indicator_is_rejected(self):
        with self.assertRaises(EvidenceSnapshotError):
            build_evidence_snapshot(snapshot_id="s", reference_time=REF, period=fx.CURRENT, context=fx.CONTEXT,
                                    indicators=[IndicatorInput("grades", 50, 5, fx.SCOPE)])

    def test_snapshot_identifier_must_be_well_formed(self):
        for bad in ("", " ", "has space", "a" * 65, None, "x;y", "<<<END>>>"):
            with self.assertRaises(EvidenceSnapshotError, msg=repr(bad)):
                fx.snapshot(snapshot_id=bad)

    def test_a_context_is_required(self):
        with self.assertRaises(EvidenceSnapshotError):
            fx.snapshot(context=None)

    def test_comparability_is_tri_state(self):
        for ok in (True, False, None):
            fx.snapshot(comparability=ok)
        with self.assertRaises(EvidenceSnapshotError):
            fx.snapshot(comparability="yes")

    def test_labels_are_normalised_and_never_silently_truncated(self):
        self.assertEqual(clean_label("a\nb\x00c d"), "a b c d")
        self.assertIsNone(clean_label("   "))
        self.assertEqual(len(clean_label("x" * 200)), 200)
        with self.assertRaises(EvidenceSnapshotError):
            clean_label("x" * 201)
        ctx = AuthorizedContext(fx.SCOPE, "مادة\nرياضيات", None).to_dict()
        self.assertEqual(ctx["subject_label"], "مادة رياضيات")
        with self.assertRaises(EvidenceSnapshotError):
            AuthorizedContext(fx.SCOPE, "x" * 300).to_dict()


class LikeForLikeTrends(SimpleTestCase):
    def trend_of(self, snap, indicator):
        return next(t for t in snap.trends if t.indicator == indicator)

    def test_trend_classes_and_change(self):
        snap = fx.improving_but_weak()
        ex, qz = self.trend_of(snap, EX), self.trend_of(snap, QZ)
        self.assertEqual((ex.trend, ex.change_points, ex.eligibility), (Trend.IMPROVING, Decimal("10.00"), Eligibility.ELIGIBLE))
        self.assertEqual((qz.trend, qz.change_points), (Trend.SIGNIFICANTLY_IMPROVING, Decimal("25.00")))
        self.assertEqual(snap.indicator(EX).performance_level, PerformanceLevel.LOW)           # improving while weak

    def test_declining_but_strong(self):
        snap = fx.declining_but_strong()
        tr = self.trend_of(snap, EX)
        self.assertEqual((tr.trend, tr.change_points), (Trend.DECLINING, Decimal("-10.00")))
        self.assertEqual(snap.indicator(EX).performance_level, PerformanceLevel.HIGH)

    def test_boundaries_through_the_snapshot(self):
        for current, previous, expected in ((70, 65, Trend.IMPROVING), ("69.99", 65, Trend.STABLE), (70, 50, Trend.SIGNIFICANTLY_IMPROVING),
                                            (70, "50.01", Trend.IMPROVING), (65, 70, Trend.DECLINING), ("65.01", 70, Trend.STABLE),
                                            (50, 70, Trend.SIGNIFICANTLY_DECLINING), ("50.01", 70, Trend.DECLINING)):
            snap = fx.snapshot(indicators=[(EX, current, 5)], history=[fx.history(EX, previous, 5)])
            self.assertEqual(self.trend_of(snap, EX).trend, expected, (current, previous))

    def test_serialised_comparison_block(self):
        hc = section(fx.improving_but_weak(), EX)["historical_comparison"]
        self.assertEqual((hc["trend"], hc["previous_value_percent"], hc["change_percentage_points"], hc["current_value_percent"],
                          hc["previous_sample_size"]), ("IMPROVING", 40, 10, 50, 5))
        self.assertEqual(hc["comparison_period"]["start"], "2026-09-28T12:00:00+00:00")

    def test_comparability_must_be_asserted_by_the_backend(self):
        for comparable, reason, eligibility in ((None, "COMPARABILITY_UNVERIFIED", Eligibility.MISSING),
                                                (False, "SCOPE_NOT_COMPARABLE", Eligibility.INVALID)):
            snap = fx.snapshot(indicators=[(EX, 80, 5)], history=[fx.history(EX, 60, 5, comparable=comparable)])
            tr = self.trend_of(snap, EX)
            self.assertEqual((tr.trend, tr.reason, tr.eligibility), (Trend.UNKNOWN, reason, eligibility))
            self.assertIn("INCOMPARABLE_PERIODS", [lim.code for lim in snap.limitations])

    def test_the_same_minimum_sample_applies_to_the_previous_period(self):
        tr = self.trend_of(fx.snapshot(indicators=[(EX, 80, 5)], history=[fx.history(EX, 60, 3)]), EX)       # previous LIMITED
        self.assertEqual((tr.trend, tr.reason, tr.eligibility), (Trend.UNKNOWN, "PREVIOUS_EVIDENCE_NOT_ELIGIBLE", Eligibility.LIMITED))
        self.assertIsNone(tr.change_points)

    def test_current_evidence_not_eligible_means_unknown(self):
        tr = self.trend_of(fx.snapshot(indicators=[(EX, 80, 3)], history=[fx.history(EX, 60, 5)]), EX)
        self.assertEqual((tr.trend, tr.reason), (Trend.UNKNOWN, "CURRENT_EVIDENCE_NOT_ELIGIBLE"))

    def test_missing_or_invalid_previous_period(self):
        tr = self.trend_of(fx.snapshot(indicators=[(EX, 80, 5)], history=[fx.history(EX, None, None)]), EX)
        self.assertEqual((tr.trend, tr.eligibility), (Trend.UNKNOWN, Eligibility.MISSING))
        tr = self.trend_of(fx.snapshot(indicators=[(EX, 80, 5)], history=[fx.history(EX, 180, 5)]), EX)
        self.assertEqual((tr.trend, tr.eligibility), (Trend.UNKNOWN, Eligibility.INVALID))

    def test_overlapping_comparison_period_is_never_compared(self):
        overlapping = ObservationPeriod(REF - timedelta(days=45), REF - timedelta(days=15), TimeWindow.PRIMARY)
        tr = self.trend_of(fx.snapshot(indicators=[(EX, 80, 5)], history=[fx.history(EX, 40, 5, period=overlapping)]), EX)
        self.assertEqual((tr.trend, tr.reason), (Trend.UNKNOWN, "COMPARISON_PERIOD_OVERLAPS_CURRENT"))

    def test_half_open_touching_periods_do_not_overlap(self):
        touching = fx.PREVIOUS                                                       # ends exactly where CURRENT starts
        self.assertEqual(touching.end, fx.CURRENT.start)
        tr = self.trend_of(fx.snapshot(indicators=[(EX, 80, 5)], history=[fx.history(EX, 40, 5, period=touching)]), EX)
        self.assertEqual(tr.trend, Trend.SIGNIFICANTLY_IMPROVING)

    def test_the_previous_period_must_precede_the_current_one(self):
        later = ObservationPeriod(REF, REF + timedelta(days=30), TimeWindow.PRIMARY)
        tr = self.trend_of(fx.snapshot(indicators=[(EX, 80, 5)], history=[fx.history(EX, 40, 5, period=later)]), EX)
        self.assertEqual((tr.trend, tr.reason), (Trend.UNKNOWN, "COMPARISON_PERIOD_NOT_BEFORE_CURRENT"))

    def test_durations_must_be_like_for_like(self):
        short = ObservationPeriod(REF - timedelta(days=44), REF - timedelta(days=30), TimeWindow.SHORT_TERM)    # 14 days vs 30
        tr = self.trend_of(fx.snapshot(indicators=[(EX, 80, 5)], history=[fx.history(EX, 40, 5, period=short)]), EX)
        self.assertEqual((tr.trend, tr.reason), (Trend.UNKNOWN, "PERIODS_NOT_LIKE_FOR_LIKE"))

    def test_a_previous_period_older_than_the_lookback_is_not_used(self):
        old = ObservationPeriod(REF - timedelta(days=90), REF - timedelta(days=60), TimeWindow.PRIMARY)
        tr = self.trend_of(fx.snapshot(indicators=[(EX, 80, 5)], history=[fx.history(EX, 40, 5, period=old)]), EX)
        self.assertEqual((tr.trend, tr.reason, tr.eligibility), (Trend.UNKNOWN, "PREVIOUS_PERIOD_OUTSIDE_HISTORICAL_LOOKBACK", Eligibility.STALE))

    def test_short_term_trend_compares_two_14_day_windows_inside_the_lookback(self):
        previous = ObservationPeriod(REF - timedelta(days=28), REF - timedelta(days=14), TimeWindow.SHORT_TERM)
        snap = fx.snapshot(period=fx.SHORT, indicators=[(AT, 90, 7)], history=[fx.history(AT, 60, 7, period=previous)])
        self.assertEqual(self.trend_of(snap, AT).trend, Trend.SIGNIFICANTLY_IMPROVING)

    def test_no_student_level_trend_exists(self):
        self.assertNotIn("overall_trend", fx.improving_but_weak().to_dict())

    def test_wrong_window_for_a_comparison_period_is_rejected(self):
        wrong = ObservationPeriod(REF - timedelta(days=61), REF - timedelta(days=30), TimeWindow.PRIMARY)    # 31 days
        with self.assertRaises(EvidenceSnapshotError):
            fx.snapshot(indicators=[(EX, 80, 5)], history=[fx.history(EX, 40, 5, period=wrong)])

    def test_duplicate_history_is_rejected(self):
        with self.assertRaises(EvidenceSnapshotError):
            fx.snapshot(indicators=[(EX, 80, 5)], history=[fx.history(EX, 40, 5), fx.history(EX, 41, 5)])


class Persistence_(SimpleTestCase):
    def persistence_of(self, snap, indicator=AT):
        return next(p for p in snap.persistence if p.indicator == indicator)

    def test_persistent_attendance_with_a_derived_problem_identity(self):
        snap = fx.persistent_attendance()
        p = self.persistence_of(snap)
        self.assertEqual((p.classification, p.evidence_id, p.problem_key),
                         (Persistence.PERSISTENT, "ev.attendance.persistence", "LOW_ATTENDANCE"))
        self.assertEqual(p.verified, (Persistence.PERSISTENT, Persistence.RECURRING))
        self.assertEqual(len(p.periods), 3)
        block = section(snap, AT)["problem_persistence"]
        self.assertEqual(block["periods_assessed"][-1]["end"], "2026-11-27T12:00:00+00:00")     # oldest first, latest anchored at ref
        self.assertEqual(block["periods_assessed"][0]["start"], "2026-10-16T12:00:00+00:00")
        self.assertEqual(block["verified_classifications"], ["PERSISTENT", "RECURRING"])
        self.assertEqual({q["problem_identification"] for q in block["periods_assessed"]}, {"DERIVED"})
        self.assertEqual({q["problem_present"] for q in block["periods_assessed"]}, {True})

    def test_the_problem_identity_cannot_be_supplied_by_the_caller(self):
        import dataclasses
        self.assertNotIn("problem_keys", {f.name for f in dataclasses.fields(PersistencePeriodInput)})

    def test_each_period_needs_the_same_minimum_sample_and_limited_periods_have_no_problem_identity(self):
        snap = fx.snapshot(indicators=[(AT, 40, 10)], persistence=[fx.persistence(
            AT, fx.persistence_period(0, 40, 6), fx.persistence_period(1, 45, 9), fx.persistence_period(2, 30, 10))])
        p = self.persistence_of(snap)
        self.assertEqual(p.periods[-1].eligibility, Eligibility.LIMITED)                 # sorted by start: index 0 is last
        self.assertIsNone(p.periods[-1].problem_keys)                                     # never a key from LIMITED evidence
        self.assertEqual(p.classification, Persistence.RECURRING)                         # 2 eligible occurrences, not 3
        periods = section(snap, AT)["problem_persistence"]["periods_assessed"]
        self.assertEqual((periods[-1]["problem_identification"], periods[-1]["problem_present"]), ("NOT_AVAILABLE", None))

    def test_no_problem_identity_from_missing_stale_or_invalid_periods(self):
        old = fx.REF - timedelta(days=90)
        stale = PersistencePeriodInput(*fx.anchored_period(fx.REF, 1, 14), 40, 9, fx.SCOPE, old)
        invalid = PersistencePeriodInput(*fx.anchored_period(fx.REF, 2, 14), 140, 9, fx.SCOPE)
        missing = PersistencePeriodInput(*fx.anchored_period(fx.REF, 0, 14), None, None, fx.SCOPE)
        snap = fx.snapshot(indicators=[(AT, 40, 10)], persistence=[fx.persistence(AT, missing, stale, invalid)])
        p = self.persistence_of(snap)
        self.assertEqual([q.problem_keys for q in p.periods], [None, None, None])
        self.assertEqual([q.eligibility for q in p.periods], [Eligibility.INVALID, Eligibility.STALE, Eligibility.MISSING])
        self.assertEqual(p.classification, Persistence.UNKNOWN)

    def test_aggregate_only_snapshots_never_fabricate_recurrence(self):
        for p in fx.high_attendance_low_academic().persistence:
            self.assertEqual((p.classification, p.reason, p.verified), (Persistence.UNKNOWN, "NO_PERIOD_DATA", ()))

    def test_resolving_exam_example(self):
        snap = fx.resolving_exam()
        p = self.persistence_of(snap, EX)
        self.assertEqual(p.verified, (Persistence.RECURRING, Persistence.RESOLVING))
        self.assertEqual(p.problem_key, "LOW_OFFICIAL_EXAM_PERFORMANCE")
        self.assertEqual(snap.indicator(EX).performance_level, PerformanceLevel.MODERATE)     # crossed 55: still a "resolving" problem

    def test_resolving_and_persistent_are_both_reported_without_a_precedence_rule(self):
        p = self.persistence_of(fx.resolving_and_persistent_attendance())
        self.assertEqual(set(p.verified), {Persistence.PERSISTENT, Persistence.RECURRING, Persistence.RESOLVING})
        block = section(fx.resolving_and_persistent_attendance(), AT)["problem_persistence"]
        self.assertEqual(set(block["verified_classifications"]), {"PERSISTENT", "RECURRING", "RESOLVING"})

    def test_resolving_and_isolated_need_asserted_comparability(self):
        for build in (fx.resolving_exam, fx.isolated_attendance):
            for comparable in (None, False):
                snap = build(comparable)
                indicator = EX if build is fx.resolving_exam else AT
                verified = set(self.persistence_of(snap, indicator).verified)
                self.assertFalse(verified & {Persistence.RESOLVING, Persistence.ISOLATED}, (build.__name__, comparable))
        self.assertEqual(self.persistence_of(fx.isolated_attendance(), AT).classification, Persistence.ISOLATED)

    def test_isolated_attendance_example(self):
        p = self.persistence_of(fx.isolated_attendance(), AT)
        self.assertEqual((p.classification, p.verified, p.problem_key), (Persistence.ISOLATED, (Persistence.ISOLATED,), "LOW_ATTENDANCE"))

    def test_comparable_scope_must_be_tri_state(self):
        with self.assertRaises(EvidenceSnapshotError):
            fx.snapshot(indicators=[(AT, 40, 10)], persistence=[fx.persistence(AT, fx.persistence_period(0, 40, 9), comparable="yes")])

    def test_invalid_period_bounds_are_rejected(self):
        bad = replace(fx.persistence_period(0, 40, 9), start=datetime(2026, 11, 1))
        with self.assertRaises(EvidenceSnapshotError):
            fx.snapshot(indicators=[(AT, 40, 10)], persistence=[fx.persistence(AT, bad)])

    def test_overlapping_persistence_periods_are_unknown(self):
        a, b = fx.persistence_period(0, 40, 9), fx.persistence_period(1, 40, 9)
        shifted = replace(b, start=b.start + timedelta(days=3), end=b.end + timedelta(days=3))
        snap = fx.snapshot(indicators=[(AT, 40, 10)], persistence=[fx.persistence(AT, a, shifted)])
        self.assertEqual(self.persistence_of(snap).reason, "OVERLAPPING_PERIODS")

    def test_the_latest_three_periods_are_used_and_a_missing_one_is_not_skipped(self):
        periods = [fx.persistence_period(i, 40, 9) for i in (1, 2, 3)]                  # the latest (0) is absent
        snap = fx.snapshot(indicators=[(AT, 40, 10)], persistence=[fx.persistence(AT, *periods)])
        p = self.persistence_of(snap)
        self.assertNotIn(Persistence.PERSISTENT, p.verified)
        self.assertIn(Persistence.RECURRING, p.verified)

    def test_problem_identity_is_scoped_to_the_authorised_context(self):
        other = EvidenceScope("env.synthetic.2", "enr.synthetic.9")
        with self.assertRaises(UnauthorizedEvidenceError):
            fx.snapshot(indicators=[(AT, 40, 10)], persistence=[fx.persistence(AT, fx.persistence_period(0, 40, 9, scope=other))])


class Topics(SimpleTestCase):
    def test_topic_evidence_is_exposed_with_exact_references(self):
        snap = fx.with_topics()
        topics = snap.to_dict()["topic_level_evidence"]
        self.assertEqual(topics["status"], "AVAILABLE")
        self.assertEqual([t["topic_ref"] for t in topics["items"]], ["topic.fractions", "topic.geometry", "topic.algebra"])
        self.assertEqual([t["evidence_id"] for t in topics["items"]], ["ev.topic.1", "ev.topic.2", "ev.topic.3"])
        self.assertNotIn("MISSING_TOPIC_EVIDENCE", [lim.code for lim in snap.limitations])

    def test_only_limited_topic_evidence_is_still_missing_topic_evidence(self):
        snap = fx.snapshot(topics=[TopicInput("t.a", "A", EX, Eligibility.LIMITED, None, fx.SCOPE)])
        self.assertIn("MISSING_TOPIC_EVIDENCE", [lim.code for lim in snap.limitations])

    def test_contradictory_topic_signals_become_invalid(self):
        snap = fx.snapshot(topics=[TopicInput("t.a", "A", EX, Eligibility.LIMITED, "WEAKNESS", fx.SCOPE),
                                   TopicInput("t.b", "B", EX, Eligibility.ELIGIBLE, None, fx.SCOPE),
                                   TopicInput("t.c", "C", EX, Eligibility.ELIGIBLE, "MASTERY", fx.SCOPE)])
        for topic in snap.topics:
            self.assertEqual((topic.eligibility, topic.signal, topic.reason), (Eligibility.INVALID, None, "TOPIC_SIGNAL_INCONSISTENT"))

    def test_topic_reference_must_be_well_formed_and_unique(self):
        with self.assertRaises(EvidenceSnapshotError):
            fx.snapshot(topics=[TopicInput("bad ref!", "x", EX, Eligibility.ELIGIBLE, "WEAKNESS", fx.SCOPE)])
        with self.assertRaises(EvidenceSnapshotError):
            fx.snapshot(topics=[TopicInput("t.a", "x", EX, Eligibility.ELIGIBLE, "WEAKNESS", fx.SCOPE),
                                TopicInput("t.a", "y", EX, Eligibility.ELIGIBLE, "STRENGTH", fx.SCOPE)])

    def test_no_topic_mastery_percentage_exists_in_the_serialised_item(self):
        item = fx.with_topics().to_dict()["topic_level_evidence"]["items"][0]
        self.assertEqual(set(item), {"evidence_id", "topic_ref", "topic_label", "source_metric", "evidence_eligibility", "signal",
                                     "eligibility_reason"})

    def test_no_topic_mapping_is_inferred_from_aggregates(self):
        snap = fx.conflicting_exam_quiz()                                           # LOW exam average, but no topic evidence
        self.assertEqual(snap.topics, ())
        self.assertEqual(snap.to_dict()["topic_level_evidence"]["status"], "UNAVAILABLE")


class Immutability(SimpleTestCase):
    def test_snapshot_values_cannot_be_changed_after_construction(self):
        snap = fx.high_attendance_low_academic()
        with self.assertRaises(Exception):
            snap.sufficiency = Sufficiency.INSUFFICIENT
        with self.assertRaises(Exception):
            snap.indicators[0].value_percent = Decimal(1)
        self.assertIsInstance(snap.indicators, tuple)

    def test_to_dict_returns_fresh_data_every_time(self):
        snap = fx.high_attendance_low_academic()
        first = snap.to_dict()
        first["indicators"].clear()
        self.assertEqual(len(snap.to_dict()["indicators"]), 5)


class ExactWindowBoundariesAndTimezones(SimpleTestCase):
    """24.E: exact 14 / 30 / 60-day boundaries (one second either side) and timezone-aware reference timestamps."""

    def test_each_window_rejects_one_second_too_short_or_too_long(self):
        for window, days in ((TimeWindow.SHORT_TERM, 14), (TimeWindow.PRIMARY, 30), (TimeWindow.HISTORICAL, 60)):
            exact = ObservationPeriod(REF - timedelta(days=days), REF, window)
            fx.snapshot(period=exact)
            for delta in (timedelta(seconds=-1), timedelta(seconds=1)):
                with self.assertRaises(EvidenceSnapshotError, msg=(window, delta)):
                    fx.snapshot(period=ObservationPeriod(REF - timedelta(days=days) + delta, REF, window))

    def test_the_sixty_day_lookback_is_inclusive_at_its_start_and_stale_one_second_before(self):
        boundary = REF - timedelta(days=60)
        self.assertEqual(fx.snapshot(indicators=[(EX, 80, 5, boundary)]).indicator(EX).eligibility, Eligibility.ELIGIBLE)
        self.assertEqual(fx.snapshot(indicators=[(EX, 80, 5, boundary - timedelta(seconds=1))]).indicator(EX).eligibility, Eligibility.STALE)

    def test_a_non_utc_reference_time_gives_identical_decisions(self):
        from datetime import timezone as tz
        cairo = tz(timedelta(hours=2))
        ref = REF.astimezone(cairo)
        period = ObservationPeriod(fx.CURRENT.start.astimezone(cairo), ref, TimeWindow.PRIMARY)
        evidence = (REF - timedelta(days=60)).astimezone(tz(timedelta(hours=-5)))        # a third offset, same instant as the boundary
        local = fx.snapshot(indicators=[(EX, 80, 5, evidence), (QZ, 40, 8), (AT, 90, 10)], comparability=True,
                            reference_time=ref, period=period)
        utc = fx.snapshot(indicators=[(EX, 80, 5, evidence), (QZ, 40, 8), (AT, 90, 10)], comparability=True)
        self.assertEqual([(i.eligibility, i.performance_level) for i in local.indicators],
                         [(i.eligibility, i.performance_level) for i in utc.indicators])
        self.assertEqual((local.sufficiency, local.conflict.status), (utc.sufficiency, utc.conflict.status))
        self.assertEqual(local.to_dict()["reference_time"], "2026-11-27T14:00:00+02:00")      # offset preserved, same instant

    def test_comparison_periods_in_a_different_offset_are_still_compared_by_instant(self):
        from datetime import timezone as tz
        previous = ObservationPeriod(fx.PREVIOUS.start.astimezone(tz(timedelta(hours=3))), fx.PREVIOUS.end.astimezone(tz(timedelta(hours=3))),
                                     TimeWindow.PRIMARY)
        snap = fx.snapshot(indicators=[(EX, 80, 5)], history=[fx.history(EX, 60, 5, period=previous)])
        self.assertEqual(next(t for t in snap.trends if t.indicator == EX).trend, Trend.SIGNIFICANTLY_IMPROVING)

    def test_naive_timestamps_anywhere_are_rejected_or_invalid(self):
        with self.assertRaises(EvidenceSnapshotError):
            fx.snapshot(reference_time=datetime(2026, 11, 27, 12, 0))
        naive = datetime(2026, 11, 1)
        self.assertEqual(fx.snapshot(indicators=[(EX, 80, 5, naive)]).indicator(EX).reason, "NAIVE_TIMESTAMP")
        previous = ObservationPeriod(datetime(2026, 9, 28), datetime(2026, 10, 28), TimeWindow.PRIMARY)
        with self.assertRaises(EvidenceSnapshotError):
            fx.snapshot(indicators=[(EX, 80, 5)], history=[fx.history(EX, 60, 5, period=previous)])

    def test_an_explicit_reference_time_means_history_is_reproducible(self):
        a, b = fx.snapshot(indicators=[(EX, 80, 5)]), fx.snapshot(indicators=[(EX, 80, 5)])
        self.assertEqual(a.to_json(), b.to_json())


class PrecisionNotice(SimpleTestCase):
    def test_value_precision_block_and_authoritative_change(self):
        snap = fx.snapshot(indicators=[(EX, "71.001", 5)], history=[fx.history(EX, "66.009", 5)])
        data = snap.to_dict()
        self.assertEqual(data["value_precision"]["displayed_percentages"], "TRUNCATED_TO_2_DECIMALS")
        item = section(snap, EX)
        hc = item["historical_comparison"]
        self.assertEqual((item["metric_value_percent"], hc["previous_value_percent"]), (71, 66))        # 71.00 and 66.00 as displayed
        self.assertEqual((hc["trend"], hc["change_percentage_points"]), ("STABLE", 4.99))                # exact 4.992: NOT improving

    def test_a_displayed_value_never_crosses_a_level_boundary(self):
        item = section(fx.snapshot(indicators=[(EX, "54.999", 5)]), EX)
        self.assertEqual((item["metric_value_percent"], item["performance_level"]), (54.99, "LOW"))
