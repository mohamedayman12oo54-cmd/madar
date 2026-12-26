"""MEAN_NORMALIZED_SCORES and the count-based ratio utilities. Pure: no database, no network, no LLM. They operate only
on ALREADY-SELECTED records; attempt selection is deliberately not implemented (see evidence_aggregation.py)."""
from decimal import Decimal
from fractions import Fraction as F

from django.test import SimpleTestCase

from . import evidence_testing as fx
from datetime import datetime, timedelta

from .evidence_aggregation import (
    AssessmentRecord, AttemptRecord, EligibleVideo, VideoCandidate, assessment_input, assessment_input_from_attempts,
    evaluate_video_candidates, mean_normalized_scores, normalize_score, ratio_input, select_latest_completed_attempts,
    video_completion_from_candidates, video_completion_input,
)
from .evidence_policy import DEFAULT_POLICY, Eligibility, PerformanceLevel

EX, QZ, AT, RE, VI = fx.EX, fx.QZ, fx.AT, fx.RE, fx.VI


def rec(score, max_score, assessment_id=None):
    return AssessmentRecord(score, max_score, assessment_id)


class Normalisation(SimpleTestCase):
    def test_normalized_percentage(self):
        self.assertEqual(normalize_score(18, 20), F(90))
        self.assertEqual(normalize_score(35, 50), F(70))
        self.assertEqual(normalize_score(0, 10), F(0))
        self.assertEqual(normalize_score(10, 10), F(100))
        self.assertEqual(normalize_score("7.5", "10"), F(75))
        self.assertEqual(normalize_score(1, 3), F(100, 3))                       # exact, never a float

    def test_invalid_scores_and_maximums_are_rejected_with_a_reason(self):
        cases = {
            "INVALID_MAX_SCORE": [(5, 0), (5, -10)],
            "INVALID_SCORE": [(-1, 10), ("x", 10), (None, 10), (True, 10), (5, "x"), (5, None), (float("nan"), 10)],
            "SCORE_EXCEEDS_MAX": [(11, 10), ("10.01", 10)],
        }
        for reason, inputs in cases.items():
            for score, max_score in inputs:
                with self.subTest(score=score, max_score=max_score):
                    with self.assertRaises(ValueError) as ctx:
                        normalize_score(score, max_score)
                    self.assertEqual(str(ctx.exception), reason)


class MeanOfNormalizedScores(SimpleTestCase):
    approved = [rec(18, 20, "a"), rec(35, 50, "b"), rec(80, 100, "c"), rec(30, 40, "d")]

    def test_the_approved_example(self):
        agg = mean_normalized_scores(self.approved)
        self.assertEqual((agg.percentage, agg.sample_size, agg.exclusions, agg.integrity_error), (F(7875, 100), 4, (), None))

    def test_the_approved_example_is_moderate_and_eligible_for_official_exams(self):
        source = assessment_input(EX, self.approved, scope=fx.SCOPE)
        snap = fx.build_evidence_snapshot(snapshot_id="s", reference_time=fx.REF, period=fx.CURRENT, context=fx.CONTEXT,
                                          indicators=[source])
        ev = snap.indicator(EX)
        self.assertEqual((ev.value_percent, ev.sample_size, ev.performance_level, ev.eligibility),
                         (Decimal("78.75"), 4, PerformanceLevel.MODERATE, Eligibility.ELIGIBLE))

    def test_each_assessment_counts_equally_regardless_of_its_maximum(self):
        # 1/2 (50%) and 90/100 (90%): the mean is 70, not the pooled 91/102
        self.assertEqual(mean_normalized_scores([rec(1, 2), rec(90, 100)]).percentage, F(70))

    def test_order_does_not_matter(self):
        self.assertEqual(mean_normalized_scores(list(reversed(self.approved))).percentage, F(7875, 100))

    def test_no_records_is_none_not_zero(self):
        agg = mean_normalized_scores([])
        self.assertEqual((agg.percentage, agg.sample_size, agg.integrity_error), (None, 0, None))
        source = assessment_input(EX, [], scope=fx.SCOPE)
        self.assertEqual((source.value_percent, source.sample_size), (None, None))

    def test_a_real_zero_is_a_value(self):
        agg = mean_normalized_scores([rec(0, 10), rec(0, 20)])
        self.assertEqual((agg.percentage, agg.sample_size), (F(0), 2))

    def test_invalid_records_are_excluded_explicitly_and_traceably(self):
        agg = mean_normalized_scores([rec(18, 20, "a"), rec(5, 0, "b"), rec(-1, 10, "c"), rec(11, 10, "d"), rec(35, 50, "e")])
        self.assertEqual((agg.percentage, agg.sample_size), (F(80), 2))
        self.assertEqual(agg.exclusions, (("b", "INVALID_MAX_SCORE"), ("c", "INVALID_SCORE"), ("d", "SCORE_EXCEEDS_MAX")))
        self.assertIsNone(agg.integrity_error)

    def test_exclusions_reach_the_snapshot(self):
        source = assessment_input(EX, [rec(18, 20, "a"), rec(5, 0, "b"), rec(35, 50, "c"), rec(4, 5, "d"), rec(9, 10, "e")], scope=fx.SCOPE)
        snap = fx.build_evidence_snapshot(snapshot_id="s", reference_time=fx.REF, period=fx.CURRENT, context=fx.CONTEXT,
                                          indicators=[source])
        item = next(i for i in snap.to_dict()["indicators"] if i["metric"] == "official_exams")
        self.assertEqual(item["excluded_records"], {"count": 1, "reasons": {"INVALID_MAX_SCORE": 1}})
        self.assertEqual(item["sample_size"], 4)                       # the invalid record is not in the denominator

    def test_nothing_valid_is_invalid_not_missing(self):
        agg = mean_normalized_scores([rec(5, 0, "a"), rec(-1, 10, "b")])
        self.assertEqual((agg.percentage, agg.integrity_error), (None, "NO_VALID_RECORDS"))
        source = assessment_input(EX, [rec(5, 0)], scope=fx.SCOPE)
        snap = fx.build_evidence_snapshot(snapshot_id="s", reference_time=fx.REF, period=fx.CURRENT, context=fx.CONTEXT,
                                          indicators=[source])
        self.assertEqual(snap.indicator(EX).eligibility, Eligibility.INVALID)

    def test_two_records_of_the_same_assessment_make_the_aggregate_invalid(self):
        # multiple attempts must not inflate the sample, and no first/latest/best rule is invented here
        agg = mean_normalized_scores([rec(10, 20, "exam-1"), rec(18, 20, "exam-1"), rec(15, 20, "exam-2")])
        self.assertEqual((agg.percentage, agg.sample_size, agg.integrity_error), (None, 0, "DUPLICATE_ASSESSMENT_RECORDS"))
        snap = fx.build_evidence_snapshot(
            snapshot_id="s", reference_time=fx.REF, period=fx.CURRENT, context=fx.CONTEXT,
            indicators=[assessment_input(EX, [rec(10, 20, "exam-1"), rec(18, 20, "exam-1")], scope=fx.SCOPE)])
        ev = snap.indicator(EX)
        self.assertEqual((ev.eligibility, ev.reason, ev.value_percent), (Eligibility.INVALID, "DUPLICATE_ASSESSMENT_RECORDS", None))

    def test_only_assessment_indicators_use_this_utility(self):
        with self.assertRaises(ValueError):
            assessment_input(AT, [rec(1, 2)], scope=fx.SCOPE)

    def test_minimum_sample_boundary_through_the_snapshot(self):
        for count, expected in ((3, Eligibility.LIMITED), (4, Eligibility.ELIGIBLE)):
            source = assessment_input(EX, [rec(8, 10, f"a{i}") for i in range(count)], scope=fx.SCOPE)
            snap = fx.build_evidence_snapshot(snapshot_id="s", reference_time=fx.REF, period=fx.CURRENT,
                                              context=fx.CONTEXT, indicators=[source])
            self.assertEqual(snap.indicator(EX).eligibility, expected, count)


class RatioInputs(SimpleTestCase):
    def build(self, source):
        return fx.build_evidence_snapshot(snapshot_id="s", reference_time=fx.REF, period=fx.CURRENT, context=fx.CONTEXT,
                                          indicators=[source]).indicator(source.indicator)

    def test_attendance_and_recitation_ratios(self):
        ev = self.build(ratio_input(AT, 17, 20, scope=fx.SCOPE))
        self.assertEqual((ev.value_percent, ev.sample_size, ev.performance_level, ev.eligibility),
                         (Decimal("85.00"), 20, PerformanceLevel.HIGH, Eligibility.ELIGIBLE))
        ev = self.build(ratio_input(RE, 4, 5, scope=fx.SCOPE))
        self.assertEqual((ev.value_percent, ev.performance_level), (Decimal("80.00"), PerformanceLevel.MODERATE))

    def test_attended_cannot_exceed_eligible_sessions(self):
        ev = self.build(ratio_input(AT, 11, 10, scope=fx.SCOPE))
        self.assertEqual((ev.eligibility, ev.reason, ev.value_percent), (Eligibility.INVALID, "COUNT_EXCEEDS_TOTAL", None))

    def test_negative_or_fractional_counts_are_invalid(self):
        for numerator, denominator in ((-1, 10), (1, -10), (1.5, 10), (True, 10)):
            ev = self.build(ratio_input(AT, numerator, denominator, scope=fx.SCOPE))
            self.assertEqual((ev.eligibility, ev.reason), (Eligibility.INVALID, "INVALID_COUNTS"), (numerator, denominator))

    def test_no_sessions_is_missing_not_zero(self):
        ev = self.build(ratio_input(AT, 0, 0, scope=fx.SCOPE))
        self.assertEqual((ev.eligibility, ev.value_percent), (Eligibility.MISSING, None))

    def test_real_zero_attendance_is_valid_evidence(self):
        ev = self.build(ratio_input(AT, 0, 8, scope=fx.SCOPE))
        self.assertEqual((ev.eligibility, ev.value_percent, ev.performance_level), (Eligibility.ELIGIBLE, Decimal("0.00"), PerformanceLevel.LOW))

    def test_minimum_samples(self):
        self.assertEqual(self.build(ratio_input(AT, 6, 6, scope=fx.SCOPE)).eligibility, Eligibility.LIMITED)
        self.assertEqual(self.build(ratio_input(AT, 7, 7, scope=fx.SCOPE)).eligibility, Eligibility.ELIGIBLE)


class VideoCompletion(SimpleTestCase):
    def build(self, videos):
        source = video_completion_input(videos, scope=fx.SCOPE)
        return source, fx.build_evidence_snapshot(snapshot_id="s", reference_time=fx.REF, period=fx.CURRENT,
                                                  context=fx.CONTEXT, indicators=[source]).indicator(VI)

    def videos(self, completed, total):
        return [EligibleVideo(f"v{i}", i < completed) for i in range(total)]

    def test_completed_over_total_eligible_distinct_videos(self):
        _, ev = self.build(self.videos(6, 8))
        self.assertEqual((ev.value_percent, ev.sample_size, ev.eligibility, ev.performance_level),
                         (Decimal("75.00"), 8, Eligibility.ELIGIBLE, PerformanceLevel.MODERATE))

    def test_playback_events_do_not_inflate_the_count(self):
        videos = self.videos(2, 8) + [EligibleVideo("v0", True), EligibleVideo("v0", True)]
        source, ev = self.build(videos)
        self.assertEqual((ev.sample_size, ev.value_percent), (8, Decimal("25.00")))
        self.assertEqual([r for _, r in source.exclusions], ["DUPLICATE_VIDEO_RECORD"] * 2)

    def test_missing_progress_tracking_is_never_zero_completion(self):
        videos = self.videos(4, 8) + [EligibleVideo("untracked", None)]
        source, ev = self.build(videos)
        self.assertEqual((ev.sample_size, ev.value_percent), (8, Decimal("50.00")))             # not 4/9, not 4/8-with-a-zero
        self.assertEqual(source.exclusions, (("untracked", "NO_VALID_PROGRESS_TRACKING"),))

    def test_no_eligible_videos_is_missing(self):
        _, ev = self.build([])
        self.assertEqual((ev.eligibility, ev.value_percent), (Eligibility.MISSING, None))
        _, ev = self.build([EligibleVideo("a", None), EligibleVideo("b", None)])
        self.assertEqual((ev.eligibility, ev.value_percent), (Eligibility.MISSING, None))

    def test_minimum_sample(self):
        self.assertEqual(self.build(self.videos(6, 6))[1].eligibility, Eligibility.LIMITED)
        self.assertEqual(self.build(self.videos(7, 7))[1].eligibility, Eligibility.ELIGIBLE)

    def test_stage_one_stays_usable_when_video_evidence_is_missing(self):
        snap = fx.missing_academic()
        self.assertEqual(snap.indicator(VI).eligibility, Eligibility.ELIGIBLE)                 # fixture has it...
        snap = fx.snapshot(indicators=[(EX, 80, 5), (QZ, 80, 8), (AT, 90, 10)], comparability=True)
        self.assertEqual(snap.indicator(VI).eligibility, Eligibility.MISSING)                  # ...and works without it
        self.assertIn(snap.sufficiency.value, {"HIGH", "MODERATE"})


class PreselectedRecords(SimpleTestCase):
    """24.D: the utilities take ALREADY-SELECTED records, never choose among attempts, and never alter their input."""

    def test_input_records_and_list_are_not_modified(self):
        records = [rec(18, 20, "a"), rec(5, 0, "b"), rec(35, 50, "c")]
        before = list(records)
        mean_normalized_scores(records)
        assessment_input(EX, records, scope=fx.SCOPE)
        self.assertEqual(records, before)
        self.assertEqual([r.score for r in records], [18, 5, 35])

    def test_no_selection_between_attempts_is_ever_made(self):
        # two attempts of one assessment are ambiguous: the aggregate is refused, not "first" / "latest" / "best"
        for pair in ([rec(10, 20, "x"), rec(18, 20, "x")], [rec(18, 20, "x"), rec(10, 20, "x")]):
            self.assertEqual(mean_normalized_scores(pair).integrity_error, "DUPLICATE_ASSESSMENT_RECORDS")

    def test_records_without_an_identity_are_accepted_as_distinct_preselected_assessments(self):
        self.assertEqual(mean_normalized_scores([rec(5, 10), rec(5, 10)]).sample_size, 2)

    def test_different_maximum_scores_are_weighted_equally(self):
        self.assertEqual(mean_normalized_scores([rec(5, 10, "a"), rec(10, 100, "b"), rec(1, 1, "c")]).percentage, F(160, 3))


# ================================================== policy 1.2.0: collector policies as pure logic ====
REF = fx.REF


def at(aid, score, max_score, hours_before=None, number=None):
    """An attempt completed `hours_before` the reference time (None = never completed)."""
    done = None if hours_before is None else REF - timedelta(hours=hours_before)
    return AttemptRecord(aid, score, max_score, done, number)


class LatestCompletedAttempt(SimpleTestCase):
    """Approved LATEST_COMPLETED_ATTEMPT: one record per distinct assessment, never the highest score."""

    def select(self, attempts, ref=REF):
        return select_latest_completed_attempts(attempts, ref)

    def test_the_latest_attempt_wins_even_when_a_better_one_exists(self):
        sel = self.select([at("a", 9, 10, 100, 1), at("a", 4, 10, 10, 2)])
        self.assertEqual([(r.assessment_id, r.score) for r in sel.records], [("a", 4)])           # NOT the 9/10
        # Madar's own best_attempt rule would have picked the 9 — that rule is left untouched and unused
        self.assertEqual(sel.previous["a"][0].score, 9)

    def test_each_distinct_assessment_counts_once(self):
        sel = self.select([at("a", 5, 10, 50, 1), at("a", 6, 10, 40, 2), at("a", 7, 10, 30, 3), at("b", 8, 10, 20, 1)])
        self.assertEqual([r.assessment_id for r in sel.records], ["a", "b"])
        agg = mean_normalized_scores(sel.records)
        self.assertEqual((agg.sample_size, agg.percentage), (2, F(75)))                            # (70 + 80) / 2

    def test_input_order_does_not_matter(self):
        attempts = [at("a", 5, 10, 50, 1), at("a", 6, 10, 40, 2), at("b", 8, 10, 20, 1)]
        self.assertEqual(self.select(attempts).records, self.select(list(reversed(attempts))).records)

    def test_incomplete_attempts_are_excluded_and_never_zero(self):
        sel = self.select([at("a", 5, 10, None, 1), at("b", 8, 10, 20, 1)])
        self.assertEqual([r.assessment_id for r in sel.records], ["b"])
        self.assertEqual(sel.exclusions, (("a#1", "INCOMPLETE_ATTEMPT"),))
        self.assertEqual(mean_normalized_scores(sel.records).sample_size, 1)                      # "a" is absent, not a 0

    def test_an_assessment_with_only_unusable_attempts_yields_no_record(self):
        sel = self.select([at("a", 5, 10, None, 1)])
        self.assertEqual((sel.records, mean_normalized_scores(sel.records).percentage), ((), None))

    def test_the_reference_time_boundary_is_half_open(self):
        before = AttemptRecord("a", 5, 10, REF - timedelta(seconds=1), 1)
        at_ref = AttemptRecord("b", 5, 10, REF, 1)
        after = AttemptRecord("c", 5, 10, REF + timedelta(seconds=1), 1)
        sel = self.select([before, at_ref, after])
        self.assertEqual([r.assessment_id for r in sel.records], ["a"])
        self.assertEqual({reason for _, reason in sel.exclusions}, {"COMPLETED_AT_OR_AFTER_REFERENCE_TIME"})

    def test_a_later_attempt_completed_after_the_reference_does_not_replace_the_earlier_one(self):
        sel = self.select([at("a", 5, 10, 48, 1), AttemptRecord("a", 10, 10, REF + timedelta(days=1), 2)])
        self.assertEqual([(r.assessment_id, r.score) for r in sel.records], [("a", 5)])

    def test_an_older_snapshot_sees_only_what_was_completed_by_then(self):
        attempts = [at("a", 5, 10, 24 * 40, 1), at("a", 9, 10, 24 * 2, 2)]
        earlier = self.select(attempts, REF - timedelta(days=10))
        self.assertEqual([r.score for r in earlier.records], [5])
        self.assertEqual([r.score for r in self.select(attempts).records], [9])

    def test_an_invalid_latest_attempt_is_excluded_explicitly_and_the_previous_valid_one_is_used(self):
        sel = self.select([at("a", 6, 10, 50, 1), at("a", 12, 10, 5, 2)])                          # score above max
        self.assertEqual([r.score for r in sel.records], [6])
        self.assertEqual(sel.exclusions, (("a#2", "SCORE_EXCEEDS_MAX"),))

    def test_invalid_scores_and_maximums_never_become_zero(self):
        sel = self.select([at("a", -1, 10, 5, 1), at("b", 5, 0, 5, 1), at("c", "x", 10, 5, 1)])
        self.assertEqual(sel.records, ())
        self.assertEqual({r for _, r in sel.exclusions}, {"INVALID_SCORE", "INVALID_MAX_SCORE"})

    def test_attempts_that_cannot_be_ordered_are_ambiguous_and_excluded_not_guessed(self):
        sel = self.select([at("a", 5, 10, 5, 1), at("a", 9, 10, 5, 1)])
        self.assertEqual((sel.records, sel.exclusions), ((), (("a", "AMBIGUOUS_LATEST_ATTEMPT"),)))

    def test_attempt_number_orders_attempts_completed_at_the_same_instant(self):
        sel = self.select([at("a", 5, 10, 5, 1), at("a", 9, 10, 5, 2)])
        self.assertEqual([r.score for r in sel.records], [9])

    def test_naive_timestamps_and_missing_identities_are_excluded(self):
        sel = self.select([AttemptRecord("a", 5, 10, datetime(2026, 11, 1), 1), AttemptRecord(None, 5, 10, REF - timedelta(days=1), 1),
                           AttemptRecord("", 5, 10, REF - timedelta(days=1), 1)])
        self.assertEqual(sel.records, ())
        self.assertEqual(sorted(r for _, r in sel.exclusions), ["MISSING_ASSESSMENT_ID", "MISSING_ASSESSMENT_ID", "NAIVE_COMPLETION_TIME"])

    def test_the_reference_time_must_be_explicit_and_timezone_aware(self):
        with self.assertRaises(ValueError):
            select_latest_completed_attempts([], datetime(2026, 11, 27))
        with self.assertRaises(TypeError):
            select_latest_completed_attempts([])

    def test_selection_feeds_the_snapshot_and_carries_every_exclusion(self):
        attempts = [at(f"e{i}", 8, 10, 24 * (i + 1), 1) for i in range(4)] + [at("e9", 5, 10, None, 1), at("e8", 50, 10, 10, 1)]
        source = assessment_input_from_attempts(EX, attempts, REF, scope=fx.SCOPE)
        self.assertEqual(source.evidence_at, REF - timedelta(hours=24))                            # the latest SELECTED completion, a real timestamp
        snap = fx.build_evidence_snapshot(snapshot_id="s", reference_time=REF, period=fx.CURRENT, context=fx.CONTEXT, indicators=[source])
        ev = snap.indicator(EX)
        self.assertEqual((ev.value_percent, ev.sample_size, ev.eligibility), (Decimal("80.00"), 4, Eligibility.ELIGIBLE))
        self.assertEqual(sorted(r for _, r in ev.exclusions), ["INCOMPLETE_ATTEMPT", "SCORE_EXCEEDS_MAX"])

    def test_existing_grading_code_is_neither_imported_nor_replaced(self):
        import ast
        import inspect
        from . import evidence_aggregation
        imported = {n.module or "" for n in ast.walk(ast.parse(inspect.getsource(evidence_aggregation))) if isinstance(n, ast.ImportFrom)}
        self.assertFalse({m for m in imported if m.startswith(("learning", "studentarea", "parents"))})
        self.assertNotIn("best_attempt(", inspect.getsource(evidence_aggregation))   # described in prose, never called


def vid(vid_id="v", *, hours=100, env=True, published=True, assigned=True, tracking=True, progress=100):
    available = None if hours is None else REF - timedelta(hours=hours)
    return VideoCandidate(vid_id, env, published, assigned, available, tracking, progress)


class VideoEligibilityAndCompletion(SimpleTestCase):
    """Approved: completed at >= 95 %, available >= 72 h before the reference time; distinct eligible videos only."""

    def evaluate(self, *candidates):
        return evaluate_video_candidates(candidates, REF)

    def test_completion_boundary_at_ninety_five_percent(self):
        for progress, completed in ((0, False), ("94.99", False), (94.999, False), (95, True), ("95.00", True), (95.01, True), (100, True)):
            eligible, _ = self.evaluate(vid(progress=progress))
            self.assertEqual(eligible[0].completed, completed, progress)

    def test_availability_boundary_at_seventy_two_hours(self):
        for hours, eligible in ((71.99, False), (72, True), (72.01, True), (500, True)):
            got, excluded = self.evaluate(vid(hours=hours))
            self.assertEqual(bool(got), eligible, hours)
            if not eligible:
                self.assertEqual(excluded[0][1], "VIDEO_AVAILABLE_LESS_THAN_MINIMUM")
        exact = evaluate_video_candidates([VideoCandidate("v", True, True, True, REF - timedelta(hours=72), True, 100)], REF)[0]
        self.assertEqual(len(exact), 1)
        short = evaluate_video_candidates([VideoCandidate("v", True, True, True, REF - timedelta(hours=72) + timedelta(seconds=1), True, 100)], REF)[0]
        self.assertEqual(short, ())

    def test_a_video_made_available_after_the_reference_time_is_not_eligible(self):
        got, excluded = self.evaluate(VideoCandidate("v", True, True, True, REF + timedelta(hours=1), True, 100))
        self.assertEqual((got, excluded[0][1]), ((), "VIDEO_AVAILABLE_LESS_THAN_MINIMUM"))

    def test_availability_is_never_invented(self):
        for available in (None, datetime(2026, 11, 1)):                                            # unknown, or a naive timestamp
            got, excluded = self.evaluate(VideoCandidate("v", True, True, True, available, True, 100))
            self.assertEqual((got, excluded[0][1]), ((), "VIDEO_AVAILABILITY_UNKNOWN"))

    def test_each_eligibility_requirement_is_enforced_and_unknown_is_not_true(self):
        cases = ((dict(env=False), "VIDEO_NOT_IN_AUTHORIZED_ENVIRONMENT"), (dict(env=None), "VIDEO_NOT_IN_AUTHORIZED_ENVIRONMENT"),
                 (dict(published=False), "VIDEO_NOT_PUBLISHED"), (dict(published=None), "VIDEO_NOT_PUBLISHED"),
                 (dict(assigned=False), "VIDEO_NOT_ASSIGNED_TO_STUDENT"), (dict(assigned=None), "VIDEO_NOT_ASSIGNED_TO_STUDENT"),
                 (dict(tracking=False), "NO_VALID_PROGRESS_TRACKING"), (dict(tracking=None), "NO_VALID_PROGRESS_TRACKING"))
        for kwargs, reason in cases:
            got, excluded = self.evaluate(vid(**kwargs))
            self.assertEqual((got, excluded[0][1]), ((), reason), kwargs)

    def test_unavailable_or_invalid_progress_is_excluded_never_counted_as_not_completed(self):
        for progress, reason in ((None, "VIDEO_PROGRESS_UNAVAILABLE"), (-1, "VIDEO_PROGRESS_INVALID"), (100.01, "VIDEO_PROGRESS_INVALID"),
                                 ("x", "VIDEO_PROGRESS_INVALID"), (True, "VIDEO_PROGRESS_INVALID")):
            got, excluded = self.evaluate(vid(progress=progress))
            self.assertEqual((got, excluded[0][1]), ((), reason), progress)

    def test_only_distinct_videos_count(self):
        got, excluded = self.evaluate(vid("v", progress=100), vid("v", progress=0), vid("w", progress=10))
        self.assertEqual([(e.video_id, e.completed) for e in got], [("v", True), ("w", False)])
        self.assertEqual(excluded, (("v", "DUPLICATE_VIDEO_RECORD"),))

    def test_completion_percentage_from_distinct_eligible_videos(self):
        candidates = [vid(f"v{i}", progress=100 if i < 6 else 10) for i in range(8)]
        candidates += [vid("too-new", hours=10), vid("untracked", tracking=False), vid("other-env", env=False)]
        source = video_completion_from_candidates(candidates, REF, scope=fx.SCOPE)
        snap = fx.build_evidence_snapshot(snapshot_id="s", reference_time=REF, period=fx.CURRENT, context=fx.CONTEXT, indicators=[source])
        ev = snap.indicator(VI)
        self.assertEqual((ev.value_percent, ev.sample_size, ev.eligibility, ev.performance_level),
                         (Decimal("75.00"), 8, Eligibility.ELIGIBLE, PerformanceLevel.MODERATE))
        self.assertEqual(sorted(r for _, r in ev.exclusions), ["NO_VALID_PROGRESS_TRACKING", "VIDEO_AVAILABLE_LESS_THAN_MINIMUM",
                                                               "VIDEO_NOT_IN_AUTHORIZED_ENVIRONMENT"])

    def test_no_eligible_video_is_unavailable_not_zero_and_a_small_sample_is_limited(self):
        snap = lambda source: fx.build_evidence_snapshot(snapshot_id="s", reference_time=REF, period=fx.CURRENT, context=fx.CONTEXT,   # noqa: E731
                                                         indicators=[source]).indicator(VI)
        none = snap(video_completion_from_candidates([vid("a", hours=1), vid("b", tracking=False)], REF, scope=fx.SCOPE))
        self.assertEqual((none.eligibility, none.value_percent), (Eligibility.MISSING, None))
        few = snap(video_completion_from_candidates([vid(f"v{i}") for i in range(6)], REF, scope=fx.SCOPE))
        self.assertEqual((few.eligibility, few.sample_size), (Eligibility.LIMITED, 6))
        enough = snap(video_completion_from_candidates([vid(f"v{i}") for i in range(7)], REF, scope=fx.SCOPE))
        self.assertEqual(enough.eligibility, Eligibility.ELIGIBLE)

    def test_the_reference_time_must_be_aware_and_explicit(self):
        with self.assertRaises(ValueError):
            evaluate_video_candidates([], datetime(2026, 11, 27))

    def test_existing_video_tracking_semantics_are_compatible_with_the_threshold(self):
        # content.VideoProgress.apply() flips `completed` at percent >= 95: the same boundary as the approved threshold
        from content.models import VideoProgress
        flipped = VideoProgress()
        flipped.apply(95, 100)
        below = VideoProgress()
        below.apply(94, 100)
        self.assertEqual((flipped.completed, below.completed), (True, False))
        self.assertEqual(DEFAULT_POLICY.video_completion_threshold, 95)

    def test_stage_one_stays_functional_when_video_evidence_is_missing(self):
        snap = fx.missing_video()
        self.assertEqual(snap.indicator(VI).eligibility, Eligibility.MISSING)
        self.assertEqual(snap.sufficiency.value, "HIGH")
