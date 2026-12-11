"""
Authorized evidence collection (pipeline Stage 00 collectors) for ONE enrollment inside ONE environment.

Two layers, so the rules are testable without a database:

  fetch_*       small, scoped, bulk queries (no per-row queries). Every one filters by the AUTHORISED environment and
                enrollment; nothing outside that scope is ever read, so nothing outside it can reach the snapshot or an LLM.
  build_*       pure functions: plain rows in, Stage 00 `IndicatorInput`s / `EvidenceSnapshot` out. They reuse the existing
                approved aggregation and the centralised policy; no threshold, minimum sample or window is repeated here.

Decisions (each is a limitation, never an invented fact):
* Windows are half-open [start, end) anchored at an EXPLICIT reference time. Primary 30 d, previous 30 d (history),
  persistence 3 x 14 d.
* Exams / quizzes: attempts COMPLETED inside the window; latest completed attempt per distinct assessment
  (`select_latest_completed_attempts`); no attempt -> no record (never 0). Madar's grading is read, never changed.
* Attendance / recitation: records of CLOSED sessions only (a planned/open session is not yet a fact). Records the system
  wrote when it closed a session (`auto_marked`) are authoritative per the existing domain rule and counted. A missing
  recitation record is "no record", not a failure.
* Video completion: distinct published, targeted videos, available >= 72 h (policy). `available_since` is the later of the
  publication instant and the enrollment creation instant. AUDIENCE-ASSIGNMENT HISTORY IS NOT STORED, so a video targeted
  to the student after publication is treated as available since publication: this is a documented overestimate, not a
  silent guess. Progress is cumulative (no history), so video evidence exists for the CURRENT window only; previous
  windows get none. A published, tracked video the student never opened has no progress row and counts as 0 % complete.
* Comparability of periods and of exams vs quizzes is NEVER asserted (None): the data has no scope history. Trends are
  therefore UNKNOWN unless a future backend can establish it; PERSISTENT / RECURRING do not need it.
* No topic-level evidence exists in Madar; none is built.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta

from .evidence_aggregation import (
    AttemptRecord, VideoCandidate, assessment_input_from_attempts, ratio_input, video_completion_from_candidates,
)
from .evidence_policy import DEFAULT_POLICY, Indicator, TimeWindow
from .evidence_snapshot import (
    AuthorizedContext, EvidenceScope, HistoricalInput, ObservationPeriod, PersistenceInput, PersistencePeriodInput,
    build_evidence_snapshot, new_snapshot_id,
)

QUIZ_ID_PREFIX, EXAM_ID_PREFIX = "quiz-", "exam-"


class CollectionScopeError(ValueError):
    """The enrollment does not belong to the authorised environment (raised BEFORE any evidence is read)."""


def scope_for(environment_id, enrollment_id) -> EvidenceScope:
    return EvidenceScope(f"env.{environment_id}", f"enr.{enrollment_id}")


# --------------------------------------------------------------------- plain rows (what fetch_* returns) --
@dataclass(frozen=True)
class AttemptRow:
    assessment_id: int
    score: object
    max_score: object
    completed_at: datetime | None
    number: int | None = None


@dataclass(frozen=True)
class CountRow:
    """A session-bound record: `positive` is attended / studied. `at` is the session's scheduled time."""
    positive: bool
    at: datetime


@dataclass(frozen=True)
class VideoRow:
    video_id: int
    published_at: datetime | None
    tracking_supported: bool
    progress_percent: int | None
    last_watched_at: datetime | None = None


@dataclass(frozen=True)
class EvidenceRows:
    """Everything the builders need, already restricted to ONE authorised enrollment."""
    exams: tuple = ()
    quizzes: tuple = ()
    attendance: tuple = ()
    recitation: tuple = ()
    videos: tuple = ()
    enrolled_at: datetime | None = None


# ---------------------------------------------------------------------------------------- windows --
def windows(reference_time, policy=DEFAULT_POLICY):
    """-> (primary, previous, persistence_periods[oldest..newest]) as (start, end) pairs, all half-open and anchored."""
    primary_len = timedelta(days=policy.window_days(TimeWindow.PRIMARY))
    persist_len = timedelta(days=policy.persistence_period_days)
    primary = (reference_time - primary_len, reference_time)
    previous = (reference_time - 2 * primary_len, reference_time - primary_len)
    persistence = [(reference_time - persist_len * k, reference_time - persist_len * (k - 1))
                   for k in range(policy.persistence_min_periods, 0, -1)]
    return primary, previous, persistence


def _within(value, start, end):
    return value is not None and start <= value < end


# ------------------------------------------------------------------------------------- pure builders --
def indicators_for_window(rows: EvidenceRows, start, end, scope, *, include_video, policy=DEFAULT_POLICY):
    """-> {Indicator: IndicatorInput} for one window. An indicator without any record is simply absent (MISSING)."""
    out = {}
    for indicator, source, prefix in ((Indicator.OFFICIAL_EXAMS, rows.exams, EXAM_ID_PREFIX),
                                      (Indicator.AI_QUIZZES, rows.quizzes, QUIZ_ID_PREFIX)):
        attempts = [AttemptRecord(f"{prefix}{r.assessment_id}", r.score, r.max_score, r.completed_at, r.number)
                    for r in source if _within(r.completed_at, start, end)]
        if attempts:
            out[indicator] = assessment_input_from_attempts(indicator, attempts, end, scope=scope, policy=policy)
    for indicator, source in ((Indicator.ATTENDANCE, rows.attendance), (Indicator.RECITATION, rows.recitation)):
        inside = [r for r in source if _within(r.at, start, end)]
        if inside:
            out[indicator] = ratio_input(indicator, sum(1 for r in inside if r.positive), len(inside), scope=scope,
                                         evidence_at=max(r.at for r in inside))
    if include_video:
        candidates = []
        for v in rows.videos:
            if not _within(v.published_at, start, end):
                continue
            since = v.published_at if rows.enrolled_at is None else max(v.published_at, rows.enrolled_at)
            progress = 0 if (v.tracking_supported and v.progress_percent is None) else v.progress_percent
            candidates.append(VideoCandidate(f"video-{v.video_id}", True, True, True, since, v.tracking_supported, progress))
        if candidates:
            watched = [v.last_watched_at for v in rows.videos if v.last_watched_at and v.last_watched_at < end]
            out[Indicator.VIDEO_COMPLETION] = video_completion_from_candidates(
                candidates, end, scope=scope, evidence_at=max(watched) if watched else None, policy=policy)
    return out


def build_snapshot(rows: EvidenceRows, *, environment_id, enrollment_id, reference_time, snapshot_id=None,
                   policy=DEFAULT_POLICY):
    """Pure: rows -> `EvidenceSnapshot`. The snapshot is frozen and is the ONLY evidence every later stage sees."""
    scope = scope_for(environment_id, enrollment_id)
    primary, previous, persistence = windows(reference_time, policy)
    current = indicators_for_window(rows, *primary, scope, include_video=True, policy=policy)
    before = indicators_for_window(rows, *previous, scope, include_video=False, policy=policy)
    history = []
    for indicator, item in before.items():
        history.append(HistoricalInput(
            indicator, ObservationPeriod(previous[0], previous[1], TimeWindow.PRIMARY), item.value_percent,
            item.sample_size, scope, comparable_scope=None, evidence_at=item.evidence_at,
            integrity_error=item.integrity_error))
    periods = {indicator: [] for indicator in Indicator}
    for start, end in persistence:
        got = indicators_for_window(rows, start, end, scope, include_video=False, policy=policy)
        for indicator in Indicator:
            item = got.get(indicator)
            if item is not None:
                periods[indicator].append(PersistencePeriodInput(
                    start, end, item.value_percent, item.sample_size, scope, item.evidence_at, item.integrity_error))
    persistence_inputs = [PersistenceInput(i, tuple(p), None) for i, p in periods.items() if p]
    return build_evidence_snapshot(
        snapshot_id=snapshot_id or new_snapshot_id(), reference_time=reference_time,
        period=ObservationPeriod(primary[0], primary[1], TimeWindow.PRIMARY),
        context=AuthorizedContext(scope), indicators=list(current.values()), history=history,
        persistence=persistence_inputs, academic_comparability=None, policy=policy)


# ------------------------------------------------------------------------------------ DB fetch layer --
def _authorize(environment, enrollment):
    if enrollment.environment_id != environment.id or not enrollment.is_active:
        raise CollectionScopeError("ENROLLMENT_NOT_IN_AUTHORIZED_ENVIRONMENT")


def fetch_rows(environment, enrollment, reference_time, policy=DEFAULT_POLICY) -> EvidenceRows:
    """Scoped bulk reads. The lower bound is the start of the oldest window, so no unbounded history is loaded."""
    from content.models import ContentItem, VideoProgress
    from learning.models import Attempt
    from scheduling.models import AttendanceRecord, RecitationRecord, SessionInstance
    from studentarea.models import QuizAttempt

    _authorize(environment, enrollment)
    earliest = reference_time - 2 * timedelta(days=policy.window_days(TimeWindow.PRIMARY))
    env_id = environment.id

    exams = tuple(AttemptRow(a.exam_id, a.score, a.max_score, a.submitted_at, a.number) for a in
                  Attempt.objects.filter(enrollment=enrollment, exam__environment_id=env_id, submitted_at__gte=earliest,
                                         submitted_at__lt=reference_time).only("exam_id", "score", "max_score", "submitted_at", "number"))
    quizzes = tuple(AttemptRow(a.quiz_id, a.score, a.total, a.submitted_at, 1) for a in
                    QuizAttempt.objects.filter(environment_id=env_id, quiz__enrollment=enrollment,
                                               submitted_at__gte=earliest, submitted_at__lt=reference_time))
    closed = dict(environment_id=env_id, enrollment=enrollment, session__environment_id=env_id,
                  session__status=SessionInstance.Status.CLOSED, session__scheduled_at__gte=earliest,
                  session__scheduled_at__lt=reference_time)
    attendance = tuple(CountRow(s == AttendanceRecord.Status.PRESENT, at) for s, at in
                       AttendanceRecord.objects.filter(**closed).values_list("status", "session__scheduled_at"))
    recitation = tuple(CountRow(s == RecitationRecord.Status.STUDIED, at) for s, at in
                       RecitationRecord.objects.filter(**closed).values_list("status", "session__scheduled_at"))

    # Targeted + published videos of THIS environment for THIS student (the same audience rule the student area uses).
    items = list(ContentItem.visible_to(enrollment).filter(
        environment_id=env_id, kind=ContentItem.Kind.VIDEO, published_at__gte=earliest, published_at__lt=reference_time
    ).only("id", "published_at", "source", "processing_status", "video_provider"))
    progress = {p.item_id: p for p in VideoProgress.objects.filter(enrollment=enrollment, environment_id=env_id,
                                                                    item_id__in=[i.id for i in items])}
    videos = []
    for item in items:
        row = progress.get(item.id)
        tracked = (item.processing_status == ContentItem.Processing.READY) if item.source == ContentItem.Source.UPLOAD \
            else item.video_provider != "none"
        videos.append(VideoRow(item.id, item.published_at, tracked, row.percent if row else None,
                               row.last_watched_at if row else None))
    return EvidenceRows(exams, quizzes, attendance, recitation, tuple(videos), enrollment.created_at)


def collect_snapshot(environment, enrollment, reference_time, **kw):
    """Authorise, read, build. Raises `CollectionScopeError` before reading anything for a foreign / inactive enrollment."""
    return build_snapshot(fetch_rows(environment, enrollment, reference_time),
                          environment_id=environment.id, enrollment_id=enrollment.id, reference_time=reference_time, **kw)
