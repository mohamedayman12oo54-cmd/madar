"""Stage 04 evidence collection rules on plain rows (pure builders). The DB fetch layer is covered in
`test_agent_db.py`, which needs PostgreSQL."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from django.test import SimpleTestCase

from .agent_collectors import (
    AttemptRow, CountRow, EvidenceRows, VideoRow, build_snapshot, scope_for, windows,
)
from .evidence_policy import Eligibility, Indicator, Persistence, Trend

REF = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
D = timedelta


def at(days_ago, hours=0):
    return REF - D(days=days_ago) + D(hours=hours)


def snap(rows):
    return build_snapshot(rows, environment_id=7, enrollment_id=9, reference_time=REF, snapshot_id="snap-agent-1")


def evidence(snapshot, indicator):
    return next(i for i in snapshot.indicators if i.indicator == indicator)


class Windows(SimpleTestCase):
    def test_primary_previous_and_persistence_are_half_open_and_anchored(self):
        primary, previous, persistence = windows(REF)
        self.assertEqual(primary, (REF - D(days=30), REF))
        self.assertEqual(previous, (REF - D(days=60), REF - D(days=30)))
        self.assertEqual(persistence, [(REF - D(days=42), REF - D(days=28)), (REF - D(days=28), REF - D(days=14)),
                                       (REF - D(days=14), REF)])

    def test_record_exactly_at_reference_time_is_excluded(self):
        rows = EvidenceRows(attendance=tuple(CountRow(True, at(1)) for _ in range(6)) + (CountRow(False, REF),))
        s = snap(rows)
        self.assertEqual(evidence(s, Indicator.ATTENDANCE).sample_size, 6)


class Assessments(SimpleTestCase):
    def rows(self, exams=(), quizzes=()):
        return EvidenceRows(exams=tuple(exams), quizzes=tuple(quizzes))

    def test_latest_completed_attempt_per_distinct_assessment_not_highest(self):
        exams = [AttemptRow(1, 10, 100, at(20), 1), AttemptRow(1, 90, 100, at(10), 2), AttemptRow(2, 50, 100, at(9), 1),
                 AttemptRow(3, 50, 100, at(8), 1), AttemptRow(4, 50, 100, at(7), 1)]
        # exam 1 counts once, with its LATER attempt (90): (90+50+50+50)/4 = 60
        ev = evidence(snap(self.rows(exams)), Indicator.OFFICIAL_EXAMS)
        self.assertEqual((ev.sample_size, ev.value_percent), (4, Decimal('60.00')))

    def test_incomplete_and_future_attempts_are_never_counted_and_absence_is_not_zero(self):
        exams = [AttemptRow(1, 80, 100, None, 1), AttemptRow(2, 80, 100, REF + D(days=1), 1)]
        ev = evidence(snap(self.rows(exams)), Indicator.OFFICIAL_EXAMS)
        self.assertEqual(ev.eligibility, Eligibility.MISSING)
        self.assertIsNone(ev.value_percent)

    def test_quizzes_are_distinct_assessments_and_prefixes_never_collide_with_exams(self):
        exams = [AttemptRow(1, 100, 100, at(5), 1)]
        quizzes = [AttemptRow(1, 0, 10, at(5), 1)]
        s = snap(self.rows(exams, quizzes))
        self.assertEqual(evidence(s, Indicator.OFFICIAL_EXAMS).value_percent, Decimal('100.00'))
        self.assertEqual(evidence(s, Indicator.AI_QUIZZES).value_percent, Decimal("0.00"))

    def test_invalid_scores_are_excluded_with_a_reason_not_zeroed(self):
        exams = [AttemptRow(i, 50, 100, at(i + 1), 1) for i in range(1, 5)] + [AttemptRow(9, 5, 0, at(2), 1)]
        ev = evidence(snap(self.rows(exams)), Indicator.OFFICIAL_EXAMS)
        self.assertEqual(ev.sample_size, 4)
        self.assertTrue(any(reason == "INVALID_MAX_SCORE" for _, reason in ev.exclusions))


class Ratios(SimpleTestCase):
    def test_attendance_and_recitation_use_only_the_supplied_records(self):
        att = tuple(CountRow(i < 6, at(i + 1)) for i in range(8))          # 6/8 present
        rec = tuple(CountRow(i < 2, at(i + 1)) for i in range(5))          # 2/5 studied (5 = minimum sample)
        s = snap(EvidenceRows(attendance=att, recitation=rec))
        self.assertEqual(evidence(s, Indicator.ATTENDANCE).value_percent, Decimal('75.00'))
        self.assertEqual(evidence(s, Indicator.RECITATION).value_percent, Decimal('40.00'))
        self.assertEqual(evidence(s, Indicator.RECITATION).performance_level.value, "LOW")

    def test_no_records_is_missing_never_zero(self):
        s = snap(EvidenceRows())
        for ev in s.indicators:
            self.assertEqual(ev.eligibility, Eligibility.MISSING)
            self.assertIsNone(ev.value_percent)

    def test_below_minimum_sample_is_limited(self):
        s = snap(EvidenceRows(attendance=tuple(CountRow(True, at(i + 1)) for i in range(3))))
        self.assertEqual(evidence(s, Indicator.ATTENDANCE).eligibility, Eligibility.LIMITED)


class Videos(SimpleTestCase):
    def rows(self, videos, enrolled=at(100)):
        return EvidenceRows(videos=tuple(videos), enrolled_at=enrolled)

    def test_threshold_is_95_percent_inclusive_and_72_hours_inclusive(self):
        vids = [VideoRow(i, at(10), True, 95 if i < 4 else 94) for i in range(8)]       # 4 complete / 8
        vids.append(VideoRow(100, REF - D(hours=72), True, 100))                         # exactly 72 h: eligible, +1 complete
        s = snap(self.rows(vids))
        ev = evidence(s, Indicator.VIDEO_COMPLETION)
        self.assertEqual((ev.sample_size, ev.value_percent), (9, Decimal('55.55')))                # 5/9

    def test_video_available_less_than_72_hours_is_excluded_not_incomplete(self):
        vids = [VideoRow(i, at(10), True, 100) for i in range(7)] + [VideoRow(99, REF - D(hours=71), True, 0)]
        ev = evidence(snap(self.rows(vids)), Indicator.VIDEO_COMPLETION)
        self.assertEqual((ev.sample_size, ev.value_percent), (7, Decimal('100.00')))
        self.assertTrue(any(r == "VIDEO_AVAILABLE_LESS_THAN_MINIMUM" for _, r in ev.exclusions))

    def test_availability_never_precedes_enrollment(self):
        vids = [VideoRow(i, at(20), True, 100) for i in range(7)]
        ev = evidence(snap(self.rows(vids, enrolled=REF - D(hours=10))), Indicator.VIDEO_COMPLETION)
        self.assertEqual(ev.eligibility, Eligibility.MISSING)            # enrolled 10 h ago: nothing was available 72 h

    def test_unpublished_untracked_and_unknown_progress_are_excluded_with_reasons(self):
        vids = [VideoRow(i, at(10), True, 100) for i in range(7)]
        vids.append(VideoRow(50, at(10), False, 100))                    # tracking unsupported
        vids.append(VideoRow(51, None, True, 100))                       # never published: outside every window
        ev = evidence(snap(self.rows(vids)), Indicator.VIDEO_COMPLETION)
        self.assertEqual(ev.sample_size, 7)
        self.assertTrue(any(r == "NO_VALID_PROGRESS_TRACKING" for _, r in ev.exclusions))

    def test_published_tracked_video_with_no_progress_row_counts_as_not_completed(self):
        vids = [VideoRow(i, at(10), True, 100) for i in range(6)] + [VideoRow(70, at(10), True, None)]
        ev = evidence(snap(self.rows(vids)), Indicator.VIDEO_COMPLETION)
        self.assertEqual((ev.sample_size, ev.value_percent), (7, Decimal('85.71')))

    def test_distinct_videos_only(self):
        vids = [VideoRow(1, at(10), True, 100)] * 3 + [VideoRow(i, at(10), True, 100) for i in range(2, 9)]
        ev = evidence(snap(self.rows(vids)), Indicator.VIDEO_COMPLETION)
        self.assertEqual(ev.sample_size, 8)

    def test_video_history_is_never_invented_for_previous_periods(self):
        vids = [VideoRow(i, at(10), True, 100) for i in range(8)]
        s = snap(self.rows(vids))
        trend = next(t for t in s.trends if t.indicator == Indicator.VIDEO_COMPLETION)
        self.assertEqual(trend.trend, Trend.UNKNOWN)


class HistoryAndPersistence(SimpleTestCase):
    def test_comparability_is_never_asserted_so_trends_stay_unknown(self):
        att_now = tuple(CountRow(True, at(i + 1)) for i in range(8))
        att_before = tuple(CountRow(False, at(31 + i)) for i in range(8))
        s = snap(EvidenceRows(attendance=att_now + att_before))
        trend = next(t for t in s.trends if t.indicator == Indicator.ATTENDANCE)
        self.assertEqual(trend.trend, Trend.UNKNOWN)
        self.assertEqual(trend.reason, "COMPARABILITY_UNVERIFIED")

    def test_three_consecutive_14_day_periods_give_persistent_problem(self):
        rows = []
        for period in range(3):                                           # each 14-day period: 7 sessions, 2 present
            base = 14 * period
            rows += [CountRow(i < 2, at(base + 1 + i)) for i in range(7)]
        s = snap(EvidenceRows(attendance=tuple(rows)))
        pers = next(p for p in s.persistence if p.indicator == Indicator.ATTENDANCE)
        self.assertIn(Persistence.PERSISTENT, pers.verified)

    def test_unauthorised_scope_cannot_enter_the_snapshot(self):
        from .evidence_snapshot import AuthorizedContext, EvidenceSnapshotError, IndicatorInput, ObservationPeriod, build_evidence_snapshot
        from .evidence_policy import TimeWindow
        foreign = IndicatorInput(Indicator.ATTENDANCE, 80, 8, scope_for(8, 9))
        with self.assertRaises(EvidenceSnapshotError):
            build_evidence_snapshot(
                snapshot_id="s1", reference_time=REF, period=ObservationPeriod(REF - D(days=30), REF, TimeWindow.PRIMARY),
                context=AuthorizedContext(scope_for(7, 9)), indicators=[foreign])

    def test_no_topic_level_evidence_is_ever_built(self):
        s = snap(EvidenceRows())
        self.assertEqual(s.topics, ())

    def test_scope_refs_carry_no_student_identity(self):
        s = snap(EvidenceRows())
        self.assertEqual(s.context.scope.environment_ref, "env.7")
        self.assertEqual(s.context.scope.enrollment_ref, "enr.9")
        self.assertIsNone(s.context.subject_label)
