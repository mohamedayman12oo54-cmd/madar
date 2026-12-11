"""
Pure, database-free aggregation utilities (pipeline Stage 00 foundation) that turn ALREADY-SELECTED, already-authorised
records into the `IndicatorInput` the snapshot builder consumes. Approved method: `MEAN_NORMALIZED_SCORES`.

    normalized_percentage = score / max_score * 100                      (exact rational, no float)
    aggregate_percentage  = sum(normalized_percentages) / valid_count    (each distinct assessment counts equally)

What this module deliberately does NOT do
* It reads no database. COLLECTORS are separate work. The approved collector policies (policy 1.2.0) are implemented here as
  pure functions over already-fetched facts: `select_latest_completed_attempts` (approved `LATEST_COMPLETED_ATTEMPT`: the
  latest valid attempt completed BEFORE the reference time, one per distinct assessment, never the highest score; Madar's own
  `learning.services.best_attempt` and `percent()` are neither used nor modified) and `evaluate_video_candidates` (95 %
  completion, 72 h availability). `mean_normalized_scores` itself still takes ONE already-selected record per assessment: two
  records with the same `assessment_id` make the whole aggregate INVALID instead of being silently de-duplicated.
* It never drops a record silently: every excluded record is returned with a reason and travels into the snapshot
  (`IndicatorInput.exclusions`).
* A missing value is never zero: no records -> MISSING (value None).
"""
from dataclasses import dataclass, replace
from datetime import datetime
from fractions import Fraction

from .evidence_policy import DEFAULT_POLICY, Indicator, _aware, percent_from_counts, to_percent
from .evidence_snapshot import IndicatorInput

# Exclusion / integrity reason codes.
INVALID_MAX_SCORE = "INVALID_MAX_SCORE"
INVALID_SCORE = "INVALID_SCORE"
SCORE_EXCEEDS_MAX = "SCORE_EXCEEDS_MAX"
DUPLICATE_ASSESSMENT = "DUPLICATE_ASSESSMENT_RECORDS"
NO_VALID_RECORDS = "NO_VALID_RECORDS"
COUNT_EXCEEDS_TOTAL = "COUNT_EXCEEDS_TOTAL"
INVALID_COUNTS = "INVALID_COUNTS"
NO_PROGRESS_TRACKING = "NO_VALID_PROGRESS_TRACKING"
DUPLICATE_VIDEO = "DUPLICATE_VIDEO_RECORD"
# attempt selection
MISSING_ASSESSMENT_ID = "MISSING_ASSESSMENT_ID"
INCOMPLETE_ATTEMPT = "INCOMPLETE_ATTEMPT"
NAIVE_COMPLETION_TIME = "NAIVE_COMPLETION_TIME"
COMPLETED_AT_OR_AFTER_REFERENCE = "COMPLETED_AT_OR_AFTER_REFERENCE_TIME"
AMBIGUOUS_LATEST_ATTEMPT = "AMBIGUOUS_LATEST_ATTEMPT"
# video eligibility
VIDEO_NOT_IN_ENVIRONMENT = "VIDEO_NOT_IN_AUTHORIZED_ENVIRONMENT"
VIDEO_NOT_PUBLISHED = "VIDEO_NOT_PUBLISHED"
VIDEO_NOT_ASSIGNED = "VIDEO_NOT_ASSIGNED_TO_STUDENT"
AVAILABILITY_UNKNOWN = "VIDEO_AVAILABILITY_UNKNOWN"
AVAILABLE_TOO_RECENTLY = "VIDEO_AVAILABLE_LESS_THAN_MINIMUM"
PROGRESS_UNAVAILABLE = "VIDEO_PROGRESS_UNAVAILABLE"
INVALID_PROGRESS = "VIDEO_PROGRESS_INVALID"


@dataclass(frozen=True)
class AssessmentRecord:
    """One already-selected assessment result. `assessment_id` identifies the ASSESSMENT (not the attempt) and is how
    multiple attempts of the same assessment are detected."""
    score: object
    max_score: object
    assessment_id: str | None = None


@dataclass(frozen=True)
class AggregateResult:
    percentage: Fraction | None          # canonical exact mean, None when nothing valid
    sample_size: int                     # number of valid, distinct assessments
    exclusions: tuple = ()               # ((reference, reason), ...) explicit and traceable
    integrity_error: str | None = None   # the whole aggregate is unusable (-> INVALID)


def normalize_score(score, max_score) -> Fraction:
    """score / max_score * 100 as an exact Fraction. Raises ValueError with a reason code in the message."""
    try:
        s, m = to_percent(score), to_percent(max_score)
    except ValueError:
        raise ValueError(INVALID_SCORE) from None
    if m <= 0:
        raise ValueError(INVALID_MAX_SCORE)
    if s < 0:
        raise ValueError(INVALID_SCORE)
    if s > m:
        raise ValueError(SCORE_EXCEEDS_MAX)
    return s / m * 100


def mean_normalized_scores(records) -> AggregateResult:
    records = list(records)
    ids = [r.assessment_id for r in records if r.assessment_id is not None]
    if len(ids) != len(set(ids)):
        return AggregateResult(None, 0, (), DUPLICATE_ASSESSMENT)
    normalized, exclusions = [], []
    for n, record in enumerate(records):
        try:
            normalized.append(normalize_score(record.score, record.max_score))
        except ValueError as exc:
            exclusions.append((record.assessment_id or f"record[{n}]", str(exc)))
    if not normalized:
        return AggregateResult(None, 0, tuple(exclusions), NO_VALID_RECORDS if exclusions else None)
    return AggregateResult(sum(normalized, Fraction(0)) / len(normalized), len(normalized), tuple(exclusions))


@dataclass(frozen=True)
class AttemptRecord:
    """One attempt at one assessment, as a collector will hand it over. `completed_at` None = the attempt was never
    completed. `attempt_number` only breaks an exact tie of completion times."""
    assessment_id: str
    score: object
    max_score: object
    completed_at: datetime | None
    attempt_number: int | None = None


@dataclass(frozen=True)
class AttemptSelection:
    records: tuple                 # AssessmentRecord, exactly one per distinct selected assessment, ordered by assessment id
    previous: dict                 # assessment_id -> earlier VALID completed attempts, newest first (optional history)
    exclusions: tuple = ()         # ((reference, reason), ...)
    latest_completed_at: datetime | None = None


def select_latest_completed_attempts(attempts, reference_time, policy=DEFAULT_POLICY) -> AttemptSelection:
    """Approved `LATEST_COMPLETED_ATTEMPT` (policy 1.2.0 §2.7).

    For each DISTINCT assessment: the latest VALID attempt that was COMPLETED strictly before `reference_time`. Excluded,
    explicitly and with a reason: attempts without an assessment id, never completed, completed at-or-after the reference
    time (half-open), naive timestamps, and attempts whose score is not valid. The highest score is NEVER preferred; an
    assessment with no usable attempt simply yields no record (it is absent, not 0); two attempts that cannot be ordered
    (same completion time and number) make that assessment ambiguous and it is excluded, not guessed. Earlier valid attempts
    are returned in `previous` as optional history."""
    if policy.attempt_selection != "LATEST_COMPLETED_ATTEMPT":
        raise ValueError("unsupported attempt selection policy")
    if not _aware(reference_time):
        raise ValueError("reference_time must be a timezone-aware datetime")
    valid, exclusions = {}, []
    for n, attempt in enumerate(attempts):
        ref = f"{attempt.assessment_id}#{attempt.attempt_number if attempt.attempt_number is not None else n}"
        if not isinstance(attempt.assessment_id, str) or not attempt.assessment_id:
            exclusions.append((f"attempt[{n}]", MISSING_ASSESSMENT_ID))
        elif attempt.completed_at is None:
            exclusions.append((ref, INCOMPLETE_ATTEMPT))
        elif not _aware(attempt.completed_at):
            exclusions.append((ref, NAIVE_COMPLETION_TIME))
        elif attempt.completed_at >= reference_time:
            exclusions.append((ref, COMPLETED_AT_OR_AFTER_REFERENCE))
        else:
            try:
                normalize_score(attempt.score, attempt.max_score)
            except ValueError as exc:
                exclusions.append((ref, str(exc)))
            else:
                valid.setdefault(attempt.assessment_id, []).append(attempt)
    records, previous, latest_at = [], {}, None
    for assessment_id in sorted(valid):
        ordered = sorted(valid[assessment_id], key=lambda a: (a.completed_at, a.attempt_number if a.attempt_number is not None else -1),
                         reverse=True)
        top = ordered[0]
        if len(ordered) > 1 and (ordered[1].completed_at, ordered[1].attempt_number) == (top.completed_at, top.attempt_number):
            exclusions.append((assessment_id, AMBIGUOUS_LATEST_ATTEMPT))
            continue
        records.append(AssessmentRecord(top.score, top.max_score, assessment_id))
        if len(ordered) > 1:
            previous[assessment_id] = tuple(ordered[1:])
        latest_at = top.completed_at if latest_at is None else max(latest_at, top.completed_at)
    return AttemptSelection(tuple(records), previous, tuple(exclusions), latest_at)


def assessment_input_from_attempts(indicator, attempts, reference_time, *, scope, evidence_at=None,
                                   policy=DEFAULT_POLICY) -> IndicatorInput:
    """Select (latest completed attempt per assessment) then aggregate (mean of normalised scores). Exclusions of BOTH steps are
    carried into the snapshot. `evidence_at` defaults to the latest selected completion time (a real timestamp, never invented)."""
    selection = select_latest_completed_attempts(attempts, reference_time, policy)
    source = assessment_input(indicator, selection.records, scope=scope, evidence_at=evidence_at or selection.latest_completed_at)
    return replace(source, exclusions=tuple(selection.exclusions) + tuple(source.exclusions))


def assessment_input(indicator, records, *, scope, evidence_at=None) -> IndicatorInput:
    """Official Exams / AI Quizzes: mean of normalised scores over already-selected assessments."""
    if indicator not in (Indicator.OFFICIAL_EXAMS, Indicator.AI_QUIZZES):
        raise ValueError("assessment_input is for official_exams and ai_quizzes only")
    agg = mean_normalized_scores(records)
    return IndicatorInput(indicator, agg.percentage, agg.sample_size or None, scope, evidence_at, agg.integrity_error,
                          agg.exclusions)


def ratio_input(indicator, numerator, denominator, *, scope, evidence_at=None) -> IndicatorInput:
    """Attendance (attended / eligible sessions), recitation (studied / recorded sessions) or any count ratio. Counts
    that contradict each other (numerator > denominator, negatives, non-integers) make the metric INVALID; a zero
    denominator is "no records" (MISSING), never 0%."""
    try:
        value = percent_from_counts(numerator, denominator)
    except ValueError as exc:
        reason = COUNT_EXCEEDS_TOTAL if "exceeds" in str(exc) else INVALID_COUNTS
        return IndicatorInput(indicator, None, None, scope, evidence_at, reason)
    return IndicatorInput(indicator, value, denominator or None, scope, evidence_at)


@dataclass(frozen=True)
class EligibleVideo:
    """A video ALREADY established as eligible by trusted code (authorised environment, published, assigned to the
    student, available in the window, ...). `completed` None = no valid progress tracking for this video."""
    video_id: str
    completed: bool | None


def video_completion_input(videos, *, scope, evidence_at=None) -> IndicatorInput:
    """completed_eligible_videos / total_eligible_videos * 100, counting DISTINCT videos (never playback events).
    A video without valid progress tracking is not eligible (excluded explicitly, never counted as 0% completed). The
    eligibility rules themselves — minimum availability duration and the completion criterion — are NOT approved yet and
    are NOT implemented here: callers must pass only videos they have already established as eligible."""
    seen, completed, total, exclusions = set(), 0, 0, []
    for video in videos:
        if video.video_id in seen:
            exclusions.append((video.video_id, DUPLICATE_VIDEO))
            continue
        seen.add(video.video_id)
        if video.completed is None:
            exclusions.append((video.video_id, NO_PROGRESS_TRACKING))
            continue
        total += 1
        completed += bool(video.completed)
    return IndicatorInput(Indicator.VIDEO_COMPLETION, percent_from_counts(completed, total), total or None, scope,
                          evidence_at, None, tuple(exclusions))


@dataclass(frozen=True)
class VideoCandidate:
    """A video as a collector will hand it over, BEFORE eligibility is decided. The booleans are facts the collector must
    establish from the real content/audience data; None means "could not be established" and is never read as True.
    `progress_percent` is the distinct student's recorded progress for THIS video (0..100); None = unavailable."""
    video_id: str
    in_authorized_environment: bool | None
    published: bool | None
    assigned_to_student: bool | None
    available_since: datetime | None
    tracking_supported: bool | None
    progress_percent: object = None


def evaluate_video_candidates(candidates, reference_time, policy=DEFAULT_POLICY):
    """Applies the approved eligibility rules (1.2.0 §2.8) -> (tuple[EligibleVideo], exclusions).

    A video is eligible only when: it belongs to the authorised environment, is published, is assigned to the student, was
    available to the student for AT LEAST `video_minimum_availability_hours` (72 h; exactly 72 h qualifies) before the
    reference time, and supports valid progress tracking. Completed = progress >= `video_completion_threshold` (95 %,
    inclusive; compatible with `VideoProgress.completed`, which flips at percent >= 95). Nothing is invented: an unknown
    availability timestamp, an unknown fact or an unavailable progress value EXCLUDES the video (explicitly, with a reason);
    it is never counted as not completed. Distinct videos only."""
    if not _aware(reference_time):
        raise ValueError("reference_time must be a timezone-aware datetime")
    eligible, exclusions, seen = [], [], set()
    for candidate in candidates:
        vid = candidate.video_id
        if vid in seen:
            exclusions.append((vid, DUPLICATE_VIDEO))
            continue
        seen.add(vid)
        if candidate.in_authorized_environment is not True:
            exclusions.append((vid, VIDEO_NOT_IN_ENVIRONMENT))
        elif candidate.published is not True:
            exclusions.append((vid, VIDEO_NOT_PUBLISHED))
        elif candidate.assigned_to_student is not True:
            exclusions.append((vid, VIDEO_NOT_ASSIGNED))
        elif not _aware(candidate.available_since):
            exclusions.append((vid, AVAILABILITY_UNKNOWN))
        elif reference_time - candidate.available_since < policy.video_minimum_availability:
            exclusions.append((vid, AVAILABLE_TOO_RECENTLY))             # also covers "available only after the reference time"
        elif candidate.tracking_supported is not True:
            exclusions.append((vid, NO_PROGRESS_TRACKING))
        elif candidate.progress_percent is None:
            exclusions.append((vid, PROGRESS_UNAVAILABLE))
        else:
            try:
                progress = to_percent(candidate.progress_percent)
            except ValueError:
                exclusions.append((vid, INVALID_PROGRESS))
                continue
            if not 0 <= progress <= 100:
                exclusions.append((vid, INVALID_PROGRESS))
                continue
            eligible.append(EligibleVideo(vid, progress >= policy.video_completion_fraction))
    return tuple(eligible), tuple(exclusions)


def video_completion_from_candidates(candidates, reference_time, *, scope, evidence_at=None,
                                     policy=DEFAULT_POLICY) -> IndicatorInput:
    """Eligibility (above) then completed / total distinct eligible videos. Exclusions travel into the snapshot; no eligible
    video means MISSING (null), and fewer than the minimum sample means LIMITED — never 0 %."""
    eligible, exclusions = evaluate_video_candidates(candidates, reference_time, policy)
    source = video_completion_input(eligible, scope=scope, evidence_at=evidence_at)
    return replace(source, exclusions=tuple(exclusions) + tuple(source.exclusions))
