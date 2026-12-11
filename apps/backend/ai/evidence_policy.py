"""
Educational Evidence POLICY (pipeline Stage 00 foundation), approved policy version 1.2.0: the single, versioned
place that holds the approved thresholds, minimum samples, priorities and windows, plus the pure, deterministic
functions that apply them (performance level, eligibility, temporal trend, recurrence/persistence, academic
conflict, overall sufficiency).

No LLM call, no database access and no Django import happens here (except `get_policy`, lazily), so every rule is
testable at its boundaries. The Stage 01 prompt tells the model to USE these values exactly and never recompute them.

NUMERIC MODEL — read this before touching a number
* The CANONICAL value of a metric is an exact rational (`fractions.Fraction`) percentage. Classification (level,
  eligibility, trend, conflict) always compares canonical values, never a rounded copy, so no float or rounding
  error can move a value across a boundary. Inputs may be int / Decimal / numeric str / float (a float is read via
  its shortest repr, so 0.1+0.2 style noise is the caller's, not ours).
* The DISPLAYED value (what a snapshot shows and what prose may quote) is the canonical value FLOORED to 2 decimals
  (a change in percentage points is TRUNCATED toward zero). Flooring is the only simple display rule that can never
  contradict the classification: every approved threshold is a multiple of 0.01 (enforced), so floor(x) and x are
  always on the same side of every threshold — 54.996 is shown as 54.99 and is LOW, never "55.00 and LOW".
* Consequence, stated plainly: 66.666… is shown as 66.66 (not 66.67); a value is never shown higher than it is.
  This exact-arithmetic + truncated-display approach is APPROVED (policy 1.2.0 §2.1). The displayed value is NEVER an input
  to any calculation. A snapshot also tells the model so (`value_precision`), because two displayed values can differ from
  the exact change that was classified: 71.001 and 66.009 are shown as 71.00 and 66.00 (a visible +5.00) while the exact
  change is 4.992 pp and the trend is STABLE. The published `change_percentage_points` (truncated toward zero: 4.99) is
  authoritative, and the model is told never to recompute it from displayed values.

Nothing here invents policy. Where the approved policy is silent the conservative behaviour is implemented and the
gap is listed in `POLICY_GAPS`.

Bump `POLICY_VERSION` on ANY change to an approved value; test_evidence_policy.py pins the approved JSON, so a
silent change fails the suite.
"""
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import ROUND_DOWN, ROUND_FLOOR, Decimal, InvalidOperation
from enum import StrEnum
from fractions import Fraction

POLICY_VERSION = "1.2.0"

# Approved collector-level policies (1.2.0 §2.7, §2.8). They are configuration + pure logic only: no database collector
# exists yet. Defined ONCE here; nothing else in the codebase repeats these numbers.
VIDEO_COMPLETION_THRESHOLD = 95            # percent watched at/above which a distinct eligible video counts as completed
VIDEO_MINIMUM_AVAILABILITY_HOURS = 72      # a video must have been available to the student at least this long before the reference time
ATTEMPT_SELECTION = "LATEST_COMPLETED_ATTEMPT"

_HUNDRED = Fraction(100)
_CENT = Decimal("0.01")


# ------------------------------------------------------------- vocabulary ----
class Indicator(StrEnum):
    OFFICIAL_EXAMS = "official_exams"
    AI_QUIZZES = "ai_quizzes"
    RECITATION = "recitation"
    ATTENDANCE = "attendance"
    VIDEO_COMPLETION = "video_completion"


class MetricCategory(StrEnum):
    ACADEMIC_PERFORMANCE = "ACADEMIC_PERFORMANCE"
    STUDY_COMMITMENT = "STUDY_COMMITMENT"
    ENGAGEMENT = "ENGAGEMENT"


INDICATOR_CATEGORY = {
    Indicator.OFFICIAL_EXAMS: MetricCategory.ACADEMIC_PERFORMANCE,
    Indicator.AI_QUIZZES: MetricCategory.ACADEMIC_PERFORMANCE,
    Indicator.RECITATION: MetricCategory.STUDY_COMMITMENT,
    Indicator.ATTENDANCE: MetricCategory.ENGAGEMENT,
    Indicator.VIDEO_COMPLETION: MetricCategory.ENGAGEMENT,
}
# Stable, metric-level problem identities (1.2.0 §2.2). A key exists for a metric only while that metric is ELIGIBLE and LOW.
# Keys are scoped by the snapshot's authorised enrollment/environment context (the scope guard); they are never topic-level.
PROBLEM_KEY = {
    Indicator.OFFICIAL_EXAMS: "LOW_OFFICIAL_EXAM_PERFORMANCE",
    Indicator.AI_QUIZZES: "LOW_AI_QUIZ_PERFORMANCE",
    Indicator.RECITATION: "LOW_RECITATION",
    Indicator.ATTENDANCE: "LOW_ATTENDANCE",
    Indicator.VIDEO_COMPLETION: "LOW_VIDEO_COMPLETION",
}
ACADEMIC_INDICATORS = (Indicator.OFFICIAL_EXAMS, Indicator.AI_QUIZZES)
# Sufficiency speaks of "academic" vs "engagement or commitment" indicators.
NON_ACADEMIC_INDICATORS = (Indicator.RECITATION, Indicator.ATTENDANCE, Indicator.VIDEO_COMPLETION)


class Eligibility(StrEnum):
    ELIGIBLE = "ELIGIBLE"
    LIMITED = "LIMITED"
    MISSING = "MISSING"
    STALE = "STALE"
    INVALID = "INVALID"


class Sufficiency(StrEnum):
    INSUFFICIENT = "INSUFFICIENT"
    LOW = "LOW"
    MODERATE = "MODERATE"
    HIGH = "HIGH"


class PerformanceLevel(StrEnum):
    LOW = "LOW"
    MODERATE = "MODERATE"
    HIGH = "HIGH"
    UNKNOWN = "UNKNOWN"


class Trend(StrEnum):
    SIGNIFICANTLY_IMPROVING = "SIGNIFICANTLY_IMPROVING"
    IMPROVING = "IMPROVING"
    STABLE = "STABLE"
    DECLINING = "DECLINING"
    SIGNIFICANTLY_DECLINING = "SIGNIFICANTLY_DECLINING"
    UNKNOWN = "UNKNOWN"


class Persistence(StrEnum):
    ISOLATED = "ISOLATED"
    RECURRING = "RECURRING"
    PERSISTENT = "PERSISTENT"
    RESOLVING = "RESOLVING"
    UNKNOWN = "UNKNOWN"


class ConflictStatus(StrEnum):
    """Material ACADEMIC evidence conflict assessment (Official Exams vs AI Quizzes)."""
    NOT_APPLICABLE = "NOT_APPLICABLE"      # fewer than two ELIGIBLE academic indicators
    UNKNOWN = "UNKNOWN"                    # comparability not established (unresolved: never assumed)
    NOT_COMPARABLE = "NOT_COMPARABLE"      # backend says the scopes are not comparable
    NONE = "NONE"                          # comparable, and the conflict conditions are not met
    DETECTED = "DETECTED"                  # all conditions met, nothing resolves it
    RESOLVED = "RESOLVED"                  # all conditions met, a verified backend context resolves it


class TimeWindow(StrEnum):
    SHORT_TERM = "SHORT_TERM"
    PRIMARY = "PRIMARY"
    HISTORICAL = "HISTORICAL"


# Reason codes: stable, machine-readable, never user-facing text.
VALUE_OUT_OF_RANGE = "VALUE_OUT_OF_RANGE"
UNPARSEABLE_VALUE = "UNPARSEABLE_VALUE"
INVALID_SAMPLE_SIZE = "INVALID_SAMPLE_SIZE"
VALUE_WITHOUT_SAMPLE = "VALUE_WITHOUT_SAMPLE"
SAMPLE_WITHOUT_VALUE = "SAMPLE_WITHOUT_VALUE"
SAMPLE_BELOW_MINIMUM = "SAMPLE_BELOW_MINIMUM"
NO_RECORDS = "NO_RECORDS"
OUTSIDE_FRESHNESS_WINDOW = "OUTSIDE_FRESHNESS_WINDOW"
FUTURE_EVIDENCE = "FUTURE_EVIDENCE"
NAIVE_TIMESTAMP = "NAIVE_TIMESTAMP"


class PolicyConfigError(ValueError):
    """The policy itself violates its own invariants. Raised on construction, so an invalid policy cannot exist."""


# ----------------------------------------------------------------- policy ----
@dataclass(frozen=True)
class MetricPolicy:
    """Thresholds, priority and minimum sample for ONE indicator.

    LOW below `low_below`; MODERATE from `low_below` up to (excluding) `high_from`; HIGH from `high_from`.
    `priority` is an independent product-defined importance score: it is NOT a weight, the five scores are never
    normalised or combined, and the academic / commitment / engagement distinction is preserved regardless."""
    indicator: Indicator
    low_below: Decimal
    high_from: Decimal
    priority: int
    min_sample: int

    def __post_init__(self):
        if not (Decimal(0) < self.low_below < self.high_from <= Decimal(100)):
            raise PolicyConfigError(f"{self.indicator}: need 0 < low_below < high_from <= 100.")
        for name, value in (("low_below", self.low_below), ("high_from", self.high_from)):
            if value != value.quantize(_CENT):
                raise PolicyConfigError(f"{self.indicator}: {name} must have at most 2 decimals "
                                        "(the displayed, floored value must never contradict the level).")
        if isinstance(self.priority, bool) or not isinstance(self.priority, int) or self.priority < 0:
            raise PolicyConfigError(f"{self.indicator}: priority must be a non-negative integer.")
        if isinstance(self.min_sample, bool) or not isinstance(self.min_sample, int) or self.min_sample < 1:
            raise PolicyConfigError(f"{self.indicator}: min_sample must be an integer >= 1.")

    @property
    def low_fraction(self) -> Fraction:
        return Fraction(self.low_below)

    @property
    def high_fraction(self) -> Fraction:
        return Fraction(self.high_from)


def _m(indicator, low, high, priority, min_sample):
    return MetricPolicy(indicator, Decimal(str(low)), Decimal(str(high)), priority, min_sample)


# The APPROVED v1.1.0 metrics (low below / high from / priority / minimum sample).
_APPROVED_METRICS = (
    _m(Indicator.OFFICIAL_EXAMS, 55, 85, 90, 4),
    _m(Indicator.AI_QUIZZES, 50, 85, 70, 6),
    _m(Indicator.RECITATION, 55, 90, 80, 5),
    _m(Indicator.ATTENDANCE, 60, 85, 90, 7),
    _m(Indicator.VIDEO_COMPLETION, 60, 85, 80, 7),
)

# Approved choices this code actually implements. Any other value is refused at construction rather than ignored.
SUPPORTED_AGGREGATION = "MEAN_NORMALIZED_SCORES"
SUPPORTED_SAMPLE_POLICY = "SAME_THRESHOLDS"
SUPPORTED_SINGLE_ACADEMIC_SUFFICIENCY = "LOW"
SUPPORTED_ATTEMPT_SELECTION = ATTEMPT_SELECTION


@dataclass(frozen=True)
class EvidencePolicy:
    version: str = POLICY_VERSION
    architecture: str = "HYBRID"
    classification_strategy: str = "RULE_CONSTRAINED_LLM"
    metrics: tuple = _APPROVED_METRICS
    short_term_days: int = 14
    primary_days: int = 30
    historical_days: int = 60
    meaningful_change: Decimal = Decimal("5")        # percentage points
    significant_change: Decimal = Decimal("20")      # percentage points
    require_comparable_periods: bool = True
    require_non_overlapping_trend_periods: bool = True
    persistence_period_days: int = 14
    persistence_min_periods: int = 3
    persistence_require_eligible_periods: bool = True
    persistence_require_non_overlapping: bool = True
    recurrence_min_occurrences: int = 2
    conflict_min_difference_pp: Decimal = Decimal("30")
    conflict_require_eligible_academic: bool = True
    conflict_require_comparable_scope: bool = True
    conflict_require_opposite_levels: bool = True
    score_aggregation: str = SUPPORTED_AGGREGATION
    sample_size_policy: str = SUPPORTED_SAMPLE_POLICY
    single_eligible_academic_sufficiency: str = SUPPORTED_SINGLE_ACADEMIC_SUFFICIENCY
    attempt_selection: str = SUPPORTED_ATTEMPT_SELECTION
    video_completion_threshold: Decimal = Decimal(VIDEO_COMPLETION_THRESHOLD)
    video_minimum_availability_hours: int = VIDEO_MINIMUM_AVAILABILITY_HOURS

    def __post_init__(self):
        if not isinstance(self.version, str) or not self.version.strip():
            raise PolicyConfigError("policy version must be a non-empty string.")
        by_indicator = {m.indicator: m for m in self.metrics}
        if len(by_indicator) != len(self.metrics) or set(by_indicator) != set(Indicator):
            raise PolicyConfigError("metrics must contain exactly one MetricPolicy for each of the five indicators.")
        if not 0 < self.short_term_days < self.primary_days < self.historical_days:
            raise PolicyConfigError("windows must satisfy 0 < short_term < primary < historical.")
        if not Decimal(0) < self.meaningful_change < self.significant_change:
            raise PolicyConfigError("need 0 < meaningful_change < significant_change.")
        for name, value in (("meaningful_change", self.meaningful_change), ("significant_change", self.significant_change),
                            ("conflict_min_difference_pp", self.conflict_min_difference_pp)):
            if value != value.quantize(_CENT):
                raise PolicyConfigError(f"{name} must have at most 2 decimals.")
        if self.conflict_min_difference_pp <= 0:
            raise PolicyConfigError("conflict_min_difference_pp must be positive.")
        if self.persistence_period_days < 1 or self.persistence_min_periods < 2:
            raise PolicyConfigError("persistence needs period_days >= 1 and minimum_consecutive_periods >= 2.")
        if self.recurrence_min_occurrences < 2:
            raise PolicyConfigError("recurrence needs at least 2 independent occurrences.")
        if not (self.require_comparable_periods and self.require_non_overlapping_trend_periods
                and self.persistence_require_eligible_periods and self.persistence_require_non_overlapping):
            raise PolicyConfigError("comparable / non-overlapping / eligible period requirements cannot be switched off: "
                                    "the implementation has no looser mode.")
        if self.score_aggregation != SUPPORTED_AGGREGATION:
            raise PolicyConfigError(f"unsupported score_aggregation {self.score_aggregation!r}.")
        if self.sample_size_policy != SUPPORTED_SAMPLE_POLICY:
            raise PolicyConfigError(f"unsupported sample_size_policy {self.sample_size_policy!r}.")
        if self.single_eligible_academic_sufficiency != SUPPORTED_SINGLE_ACADEMIC_SUFFICIENCY:
            raise PolicyConfigError("unsupported single_eligible_academic_indicator_sufficiency.")
        if self.attempt_selection != SUPPORTED_ATTEMPT_SELECTION:
            raise PolicyConfigError(f"unsupported attempt_selection {self.attempt_selection!r}.")
        if not Decimal(0) < self.video_completion_threshold <= Decimal(100):
            raise PolicyConfigError("video_completion_threshold must be in (0, 100].")
        if isinstance(self.video_minimum_availability_hours, bool) or not isinstance(self.video_minimum_availability_hours, int) \
                or self.video_minimum_availability_hours < 0:
            raise PolicyConfigError("video_minimum_availability_hours must be a non-negative integer.")

    def metric(self, indicator) -> MetricPolicy:
        for m in self.metrics:
            if m.indicator == indicator:
                return m
        raise KeyError(indicator)

    def window_days(self, window: TimeWindow) -> int:
        return {TimeWindow.SHORT_TERM: self.short_term_days, TimeWindow.PRIMARY: self.primary_days,
                TimeWindow.HISTORICAL: self.historical_days}[window]

    @property
    def historical_lookback(self) -> timedelta:
        return timedelta(days=self.historical_days)

    @property
    def meaningful_fraction(self) -> Fraction:
        return Fraction(self.meaningful_change)

    @property
    def significant_fraction(self) -> Fraction:
        return Fraction(self.significant_change)

    @property
    def conflict_min_fraction(self) -> Fraction:
        return Fraction(self.conflict_min_difference_pp)

    @property
    def video_completion_fraction(self) -> Fraction:
        return Fraction(self.video_completion_threshold)

    @property
    def video_minimum_availability(self) -> timedelta:
        return timedelta(hours=self.video_minimum_availability_hours)

    def to_policy_json(self) -> dict:
        """The TRUSTED policy configuration handed to the model: the approved v1.1.0 shape, extended by the approved 1.2.0
        sections (problem identity, resolving, collector policies). Interpretation constraints only; the model never
        recomputes anything with it. JSON-serialisable."""
        return {
            "policy_version": self.version,
            "architecture": self.architecture,
            "classification_strategy": self.classification_strategy,
            "metrics": {
                m.indicator.value: {
                    "category": INDICATOR_CATEGORY[m.indicator].value, "priority": m.priority,
                    "minimum_sample_size": m.min_sample, "low_below": _num(m.low_below), "high_from": _num(m.high_from),
                } for m in self.metrics
            },
            "observation_windows": {"short_term_days": self.short_term_days, "primary_days": self.primary_days,
                                    "historical_days": self.historical_days},
            "trend_policy": {"meaningful_change_pp": _num(self.meaningful_change),
                             "significant_change_pp": _num(self.significant_change),
                             "require_comparable_periods": self.require_comparable_periods,
                             "require_non_overlapping_periods": self.require_non_overlapping_trend_periods},
            "persistence_policy": {"period_days": self.persistence_period_days,
                                   "minimum_consecutive_periods": self.persistence_min_periods,
                                   "require_eligible_periods": self.persistence_require_eligible_periods,
                                   "require_non_overlapping_periods": self.persistence_require_non_overlapping},
            "recurrence_policy": {"minimum_independent_occurrences": self.recurrence_min_occurrences},
            "problem_identity_policy": {
                "scope": "METRIC_LEVEL", "derivation": "METRIC_ELIGIBLE_AND_LOW",
                "keys": {m.indicator.value: PROBLEM_KEY[m.indicator] for m in self.metrics}},
            "resolving_policy": {
                "minimum_consecutive_periods": self.persistence_min_periods,
                "minimum_improvement_pp_per_step": _num(self.meaningful_change),
                "requires_previously_established_problem": True, "requires_comparable_periods": True},
            "isolated_policy": {"periods_examined": self.persistence_min_periods, "occurrences_required": 1,
                                "requires_comparable_periods": True},
            "material_conflict_policy": {
                "minimum_difference_pp": _num(self.conflict_min_difference_pp),
                "require_eligible_academic_indicators": self.conflict_require_eligible_academic,
                "require_comparable_scope": self.conflict_require_comparable_scope,
                "require_opposite_performance_levels": self.conflict_require_opposite_levels},
            "score_aggregation": {"method": self.score_aggregation},
            "sample_size_policy": self.sample_size_policy,
            "single_eligible_academic_indicator_sufficiency": self.single_eligible_academic_sufficiency,
            "collector_policies": {
                "assessment_attempt_selection": self.attempt_selection,
                "video": {"completion_threshold_percent": _num(self.video_completion_threshold),
                          "minimum_availability_hours": self.video_minimum_availability_hours}},
        }

    to_prompt_dict = to_policy_json


DEFAULT_POLICY = EvidencePolicy()


def get_policy() -> EvidencePolicy:
    """The policy in force: `settings.EVIDENCE_POLICY` (an `EvidencePolicy`) when a deployment sets one, else the
    approved default."""
    from django.conf import settings

    configured = getattr(settings, "EVIDENCE_POLICY", None)
    if configured is None:
        return DEFAULT_POLICY
    if not isinstance(configured, EvidencePolicy):
        raise PolicyConfigError("settings.EVIDENCE_POLICY must be an EvidencePolicy instance.")
    return configured


# What is STILL open after policy 1.2.0. Everything the 1.2.0 decisions settled (display precision, problem identity,
# RESOLVING, ISOLATED, persistence recency, attempt selection, video completion/availability) is implemented or recorded as
# approved-and-deferred in EVIDENCE_ANALYSIS.md and is no longer a gap. Each item below keeps a conservative behaviour.
POLICY_GAPS = (
    "COMPARABILITY: whether two assessment scopes, two trend periods or the persistence periods are comparable can only be "
    "asserted by trusted backend input; without it the result is UNKNOWN. No collector asserts it yet.",
    "STUDENT_LEVEL_TREND: no student-level (MIXED) trend aggregation; metric-level trends are authoritative.",
    "FRESHNESS_TIMESTAMP: staleness is judged from the most recent evidence timestamp supplied with a metric; a metric supplied "
    "without one is not judged stale.",
    "PROBLEM_IDENTITY_SCOPE: only the five metric-level problem keys exist; 'explicitly verified' non-metric problems and any "
    "topic-level problem identity are not supported.",
    "RESOLVING_ESTABLISHED: 'previously established problem' is read as: the metric's problem key is present in the OLDEST of "
    "the three periods. A problem established earlier than that window is not looked up.",
    "ISOLATED_TOTAL_OCCURRENCES: an older (4th+) occurrence of the same problem makes it RECURRING, not ISOLATED.",
    "CLASSIFICATION_OVERLAP: PERSISTENT/RECURRING/ISOLATED (occurrence pattern) and RESOLVING (trajectory) can hold together. "
    "All verified values are published (`verified_classifications`); `classification` is a single-valued mirror in the "
    "fixed order PERSISTENT, RECURRING, ISOLATED, RESOLVING and is NOT a precedence rule over the facts.",
    "COLLECTORS: database collectors, attempt selection, video eligibility inputs, comparability and availability timestamps are "
    "approved but not built; the pure logic exists and takes already-established facts.",
)


# -------------------------------------------------------------- arithmetic ---
def _num(value):
    """JSON-friendly number: an int when integral, else a float that round-trips a 2-decimal value."""
    if isinstance(value, Fraction):
        value = Decimal(value.numerator) / Decimal(value.denominator)
    return int(value) if value == value.to_integral_value() else float(value)


def to_percent(value) -> Fraction:
    """Parse a supplied percentage into its exact canonical `Fraction`. Raises ValueError for anything that is not a
    finite number (bool, NaN, inf, text). Range is NOT checked here — see `determine_eligibility`."""
    if isinstance(value, bool):
        raise ValueError("a boolean is not a percentage")
    if isinstance(value, Fraction):
        return value
    try:
        dec = value if isinstance(value, Decimal) else Decimal(str(value).strip())
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError("not a number") from None
    if not dec.is_finite():
        raise ValueError("not a finite number")
    return Fraction(dec)


def display_percent(canonical: Fraction) -> Decimal:
    """What a snapshot shows: the canonical value floored to 2 decimals (see the module docstring)."""
    return _quantize(canonical, ROUND_FLOOR)


def display_change(canonical_change: Fraction) -> Decimal:
    """A percentage-point change shown truncated toward zero, so |shown| <= |exact| and the trend class never
    contradicts it."""
    return _quantize(canonical_change, ROUND_DOWN)


def _quantize(value: Fraction, rounding) -> Decimal:
    """Exact integer arithmetic (no Decimal division, so no rounding step can sneak across a boundary)."""
    units, remainder = divmod(value.numerator * 100, value.denominator)      # units = floor(value * 100)
    if rounding == ROUND_DOWN and units < 0 and remainder:                   # toward zero for negative values
        units += 1
    return Decimal(units).scaleb(-2).quantize(_CENT)


def percent_from_counts(numerator, denominator):
    """`numerator / denominator` as an exact canonical percentage, or None when there is nothing to divide
    (denominator 0 is "no records", never 0%). Raises ValueError for negative or inconsistent counts."""
    for n in (numerator, denominator):
        if isinstance(n, bool) or not isinstance(n, int) or n < 0:
            raise ValueError("counts must be non-negative integers")
    if numerator > denominator:
        raise ValueError("numerator exceeds denominator")
    if denominator == 0:
        return None
    return Fraction(numerator * 100, denominator)


# ------------------------------------------------------------ classification --
def classify_level(indicator, value, policy: "EvidencePolicy" = None) -> PerformanceLevel:
    """LOW strictly below the low boundary; MODERATE from it up to (excluding) the high boundary; HIGH from the high
    boundary. `value` is canonical (Fraction) or anything `to_percent` accepts; an unusable value is UNKNOWN."""
    policy = policy or DEFAULT_POLICY
    try:
        canonical = to_percent(value)
    except ValueError:
        return PerformanceLevel.UNKNOWN
    if not 0 <= canonical <= _HUNDRED:
        return PerformanceLevel.UNKNOWN
    m = policy.metric(indicator)
    if canonical < m.low_fraction:
        return PerformanceLevel.LOW
    if canonical >= m.high_fraction:
        return PerformanceLevel.HIGH
    return PerformanceLevel.MODERATE


@dataclass(frozen=True)
class EligibilityResult:
    eligibility: Eligibility
    reason: str | None
    canonical: Fraction | None      # exact value, ONLY when the evidence carries a usable value
    sample_size: int | None
    level: PerformanceLevel         # UNKNOWN unless ELIGIBLE / LIMITED: a stale value is never "current"

    @property
    def value(self):
        """The displayed (floored) value, or None."""
        return None if self.canonical is None else display_percent(self.canonical)


def _aware(moment) -> bool:
    return isinstance(moment, datetime) and moment.tzinfo is not None and moment.utcoffset() is not None


def determine_eligibility(indicator, value, sample_size, policy: "EvidencePolicy" = None, *, evidence_at=None,
                          reference_time=None, integrity_error=None) -> EligibilityResult:
    """Precedence: INVALID > MISSING > STALE > LIMITED > ELIGIBLE.

    * INVALID — contradictory or malformed input: an upstream `integrity_error` (e.g. attended > eligible sessions),
      value outside 0..100, unparseable value, negative / non-integer sample, a value with no sample, a sample with no
      value, a naive or future evidence timestamp. Never silently corrected.
    * MISSING — no value and no records (value None and sample None/0). NEVER interpreted as 0.
    * STALE   — the most recent evidence is older than the historical lookback relative to the EXPLICIT reference time.
    * LIMITED — a valid, fresh value whose sample is below the indicator's minimum (same minimums for every window).
    * ELIGIBLE — a valid, fresh value at or above the minimum sample."""
    policy = policy or DEFAULT_POLICY

    def invalid(reason):
        return EligibilityResult(Eligibility.INVALID, reason, None, None, PerformanceLevel.UNKNOWN)

    if integrity_error:
        return invalid(integrity_error)
    if sample_size is not None and (isinstance(sample_size, bool) or not isinstance(sample_size, int) or sample_size < 0):
        return invalid(INVALID_SAMPLE_SIZE)
    canonical = None
    if value is not None:
        try:
            canonical = to_percent(value)
        except ValueError:
            return invalid(UNPARSEABLE_VALUE)
        if not 0 <= canonical <= _HUNDRED:
            return invalid(VALUE_OUT_OF_RANGE)

    if canonical is None and not sample_size:
        return EligibilityResult(Eligibility.MISSING, NO_RECORDS, None, None, PerformanceLevel.UNKNOWN)
    if canonical is None:                    # records exist but no value
        return invalid(SAMPLE_WITHOUT_VALUE)
    if not sample_size:                      # a value, but zero / unknown records behind it
        return invalid(VALUE_WITHOUT_SAMPLE)

    if evidence_at is not None:
        if not _aware(evidence_at) or not _aware(reference_time):
            return invalid(NAIVE_TIMESTAMP)
        if evidence_at >= reference_time:    # half-open: nothing at or after the reference time belongs to this view
            return invalid(FUTURE_EVIDENCE)
        if evidence_at < reference_time - policy.historical_lookback:
            return EligibilityResult(Eligibility.STALE, OUTSIDE_FRESHNESS_WINDOW, canonical, sample_size,
                                     PerformanceLevel.UNKNOWN)
    level = classify_level(indicator, canonical, policy)
    if sample_size < policy.metric(indicator).min_sample:
        return EligibilityResult(Eligibility.LIMITED, SAMPLE_BELOW_MINIMUM, canonical, sample_size, level)
    return EligibilityResult(Eligibility.ELIGIBLE, None, canonical, sample_size, level)


def classify_trend(current, previous, policy: "EvidencePolicy" = None):
    """-> (Trend, change_in_percentage_points as an exact Fraction). change = current - previous.
    change >= 20 SIGNIFICANTLY_IMPROVING; 5 <= change < 20 IMPROVING; -5 < change < 5 STABLE;
    -20 < change <= -5 DECLINING; change <= -20 SIGNIFICANTLY_DECLINING."""
    policy = policy or DEFAULT_POLICY
    change = to_percent(current) - to_percent(previous)
    meaningful, significant = policy.meaningful_fraction, policy.significant_fraction
    if change >= significant:
        return Trend.SIGNIFICANTLY_IMPROVING, change
    if change >= meaningful:
        return Trend.IMPROVING, change
    if change > -meaningful:
        return Trend.STABLE, change
    if change > -significant:
        return Trend.DECLINING, change
    return Trend.SIGNIFICANTLY_DECLINING, change


# ----------------------------------------------------- periods / persistence --
def periods_overlap(a_start, a_end, b_start, b_end) -> bool:
    """Half-open intervals [start, end): touching end-to-start does NOT overlap."""
    return a_start < b_end and b_start < a_end


def anchored_period(reference_time: datetime, index: int, days: int):
    """Persistence period `index` (0 = most recent) as a half-open [start, end): end = reference - index * days."""
    end = reference_time - timedelta(days=days * index)
    return end - timedelta(days=days), end


@dataclass(frozen=True)
class PersistencePeriodResult:
    start: datetime
    end: datetime
    eligibility: Eligibility
    level: PerformanceLevel
    # Problem keys present in this period, derived deterministically (see `problem_keys_for`). None = no problem
    # identification was possible (the period's evidence is not ELIGIBLE); an empty frozenset = assessed, no problem.
    problem_keys: frozenset | None = None
    # Exact metric value of the period (None when unusable). Needed for the RESOLVING trajectory test.
    canonical: Fraction | None = None


@dataclass(frozen=True)
class PersistenceResult:
    classification: Persistence                  # single-valued MIRROR of `verified` (see POLICY_GAPS: not a precedence rule)
    reason: str
    problem_key: str | None = None
    verified: frozenset = frozenset()            # EVERY independently verified value (e.g. {PERSISTENT, RECURRING, RESOLVING})


_MIRROR_ORDER = (Persistence.PERSISTENT, Persistence.RECURRING, Persistence.ISOLATED, Persistence.RESOLVING)

P_NO_PERIODS = "NO_PERIOD_DATA"
P_OVERLAP = "OVERLAPPING_PERIODS"
P_LENGTH = "PERIOD_LENGTH_MISMATCH"
P_NOT_ANCHORED = "PERIODS_NOT_ANCHORED_TO_REFERENCE_TIME"
P_INSUFFICIENT = "INSUFFICIENT_PERIODS"
P_INELIGIBLE = "INELIGIBLE_PERIOD"
P_NO_PROBLEM_IDS = "PROBLEM_IDENTIFICATION_UNAVAILABLE"
P_NO_PROBLEM = "NO_PROBLEM_IDENTIFIED"
P_PERSISTENT = "SAME_PROBLEM_IN_ALL_REQUIRED_PERIODS"
P_RECURRING = "SAME_PROBLEM_IN_MULTIPLE_INDEPENDENT_PERIODS"
P_ISOLATED = "SINGLE_OCCURRENCE_WITH_FULL_COVERAGE"
P_RESOLVING = "SUSTAINED_IMPROVEMENT_OF_AN_ESTABLISHED_PROBLEM"
P_COMPARABILITY_UNVERIFIED = "COMPARABILITY_UNVERIFIED"
P_NOT_COMPARABLE = "PERIODS_NOT_COMPARABLE"
P_NOT_ESTABLISHED = "PATTERN_NOT_ESTABLISHED"
_P_REASON = {Persistence.PERSISTENT: P_PERSISTENT, Persistence.RECURRING: P_RECURRING, Persistence.ISOLATED: P_ISOLATED,
             Persistence.RESOLVING: P_RESOLVING}


def problem_keys_for(indicator, result: EligibilityResult):
    """The deterministic metric-level problem identity of ONE period (1.2.0 §2.2): `{key}` when the metric is ELIGIBLE and
    LOW, `frozenset()` when it is ELIGIBLE and not LOW (assessed, no problem), and `None` — no identity at all — for
    MISSING, STALE, INVALID or LIMITED evidence (a key is never generated from evidence that cannot establish a problem)."""
    if result.eligibility != Eligibility.ELIGIBLE:
        return None
    return frozenset({PROBLEM_KEY[indicator]}) if result.level == PerformanceLevel.LOW else frozenset()


def classify_persistence(periods, policy: "EvidencePolicy" = None, reference_time: datetime = None,
                         comparable_scope=None) -> PersistenceResult:
    """Occurrence pattern and trajectory of ONE metric-level problem over anchored, non-overlapping 14-day periods.

    Verified independently (the result carries every value that holds; nothing is dropped by a precedence rule):
    * PERSISTENT — the same problem key in each of the LATEST `persistence_min_periods` anchored periods, all ELIGIBLE. An
      ineligible or missing period is never skipped to find older eligible ones.
    * RECURRING  — the same key in at least `recurrence_min_occurrences` distinct ELIGIBLE periods (PERSISTENT implies it).
    * ISOLATED   — the latest periods are all ELIGIBLE and COMPARABLE, and the problem is present in exactly one of them and
      nowhere else in the supplied history.
    * RESOLVING  — the latest periods are all ELIGIBLE and COMPARABLE, the problem was established in the oldest of them, and
      the metric improved by at least the meaningful change between each consecutive pair (30 -> 40 -> 55 qualifies). The
      metric may still be LOW; RESOLVING never means "gone" or "good".
    * UNKNOWN    — nothing above can be established: overlap, wrong length, periods not anchored to the reference time, too
      few periods, ineligible evidence, or comparability not verified for ISOLATED/RESOLVING. Nothing is inferred."""
    policy = policy or DEFAULT_POLICY
    periods = list(periods)
    if not periods:
        return PersistenceResult(Persistence.UNKNOWN, P_NO_PERIODS)
    if not _aware(reference_time):
        return PersistenceResult(Persistence.UNKNOWN, P_NOT_ANCHORED)
    length = timedelta(days=policy.persistence_period_days)
    periods.sort(key=lambda p: (p.end, p.start))
    for earlier, later in zip(periods, periods[1:]):
        if periods_overlap(earlier.start, earlier.end, later.start, later.end):
            return PersistenceResult(Persistence.UNKNOWN, P_OVERLAP)
    if any(not (_aware(p.start) and _aware(p.end)) or p.end - p.start != length for p in periods):
        return PersistenceResult(Persistence.UNKNOWN, P_LENGTH)
    by_index = {}
    for p in periods:
        offset = reference_time - p.end
        if offset < timedelta(0) or offset % length:
            return PersistenceResult(Persistence.UNKNOWN, P_NOT_ANCHORED)
        by_index[offset // length] = p

    required = policy.persistence_min_periods
    latest = [by_index.get(k) for k in range(required)]                  # newest first
    eligible = [p for p in by_index.values() if p.eligibility == Eligibility.ELIGIBLE]
    if any(p is None for p in latest) and len(eligible) < policy.recurrence_min_occurrences:
        return PersistenceResult(Persistence.UNKNOWN, P_INSUFFICIENT)

    def usable(p):
        return p is not None and p.eligibility == Eligibility.ELIGIBLE and p.problem_keys is not None

    usable_periods = [p for p in by_index.values() if usable(p)]
    if not usable_periods:
        return PersistenceResult(Persistence.UNKNOWN, P_NO_PROBLEM_IDS if eligible else P_INELIGIBLE)

    full = all(usable(p) for p in latest)
    counts = {}
    for p in usable_periods:
        for key in p.problem_keys:
            counts[key] = counts.get(key, 0) + 1

    verified, keys = set(), {}
    if full:
        common = frozenset.intersection(*(p.problem_keys for p in latest))
        if common:
            verified.add(Persistence.PERSISTENT)
            keys[Persistence.PERSISTENT] = sorted(common)[0]
    repeated = sorted(k for k, n in counts.items() if n >= policy.recurrence_min_occurrences)
    if repeated:
        verified.add(Persistence.RECURRING)
        keys[Persistence.RECURRING] = repeated[0]

    # ISOLATED and RESOLVING need comparable periods; without verified comparability they are NOT inferred.
    would_isolate = would_resolve = False
    if full:
        singles = sorted(k for k, n in counts.items() if n == 1 and any(k in p.problem_keys for p in latest))
        would_isolate = bool(singles)               # a key seen once in the whole supplied history, inside the latest periods
        chronological = list(reversed(latest))                             # oldest first
        oldest = chronological[0]
        if oldest.problem_keys and all(p.canonical is not None for p in chronological):
            step = policy.meaningful_fraction
            would_resolve = all(later.canonical - earlier.canonical >= step
                                for earlier, later in zip(chronological, chronological[1:]))
            if would_resolve:
                keys[Persistence.RESOLVING] = sorted(oldest.problem_keys)[0]
        if would_isolate:
            keys[Persistence.ISOLATED] = singles[0]
    held_back = None
    if would_isolate or would_resolve:
        if comparable_scope is True:
            if would_isolate:
                verified.add(Persistence.ISOLATED)
            if would_resolve:
                verified.add(Persistence.RESOLVING)
        else:
            held_back = P_COMPARABILITY_UNVERIFIED if comparable_scope is None else P_NOT_COMPARABLE

    if not verified:
        if held_back:
            return PersistenceResult(Persistence.UNKNOWN, held_back)
        if full and not counts:
            return PersistenceResult(Persistence.UNKNOWN, P_NO_PROBLEM)
        reason = P_INELIGIBLE if any(p is None or p.eligibility != Eligibility.ELIGIBLE for p in latest) else P_NOT_ESTABLISHED
        return PersistenceResult(Persistence.UNKNOWN, reason)
    primary = next(v for v in _MIRROR_ORDER if v in verified)
    return PersistenceResult(primary, _P_REASON[primary], keys.get(primary), frozenset(verified))


# --------------------------------------------------------- academic conflict --
@dataclass(frozen=True)
class ConflictAssessment:
    status: ConflictStatus
    difference_pp: Fraction | None = None
    higher: Indicator | None = None
    lower: Indicator | None = None


def assess_academic_conflict(exams: EligibilityResult, quizzes: EligibilityResult, comparable_scope,
                             resolved_by_verified_context=False, policy: "EvidencePolicy" = None) -> ConflictAssessment:
    """Material ACADEMIC evidence conflict between Official Exams and AI Quizzes.

    All must hold: both ELIGIBLE; scopes verified comparable; one HIGH and the other LOW; absolute difference >= the
    configured minimum (30 pp); no verified context resolving the discrepancy. Comparability is NEVER assumed:
    `comparable_scope=None` -> UNKNOWN, `False` -> NOT_COMPARABLE. Only trusted backend input can pass
    `resolved_by_verified_context=True`; model text can never resolve a conflict. Attendance, recitation and video
    completion are not academic assessment instruments and are never part of this assessment."""
    policy = policy or DEFAULT_POLICY
    if not (exams.eligibility == Eligibility.ELIGIBLE and quizzes.eligibility == Eligibility.ELIGIBLE):
        return ConflictAssessment(ConflictStatus.NOT_APPLICABLE)
    if comparable_scope is None:
        return ConflictAssessment(ConflictStatus.UNKNOWN)
    if comparable_scope is not True:
        return ConflictAssessment(ConflictStatus.NOT_COMPARABLE)
    difference = abs(exams.canonical - quizzes.canonical)
    levels = {exams.level, quizzes.level}
    opposite = levels == {PerformanceLevel.HIGH, PerformanceLevel.LOW}
    if policy.conflict_require_opposite_levels and not opposite:
        return ConflictAssessment(ConflictStatus.NONE, difference)
    if difference < policy.conflict_min_fraction:
        return ConflictAssessment(ConflictStatus.NONE, difference)
    higher, lower = ((Indicator.OFFICIAL_EXAMS, Indicator.AI_QUIZZES) if exams.canonical >= quizzes.canonical
                     else (Indicator.AI_QUIZZES, Indicator.OFFICIAL_EXAMS))
    status = ConflictStatus.RESOLVED if resolved_by_verified_context else ConflictStatus.DETECTED
    return ConflictAssessment(status, difference, higher, lower)


# -------------------------------------------------------------- sufficiency --
# Overall sufficiency that may support a FUTURE advisory state recommendation (Stage 02, not implemented). LOW and
# INSUFFICIENT must never trigger a state-classification call. Stage 01 itself never assigns or recommends a state.
STATE_RECOMMENDATION_SUFFICIENCY = frozenset({Sufficiency.MODERATE, Sufficiency.HIGH})


def permits_state_recommendation(sufficiency) -> bool:
    """Policy fact only (approved 1.1.0 §8). It is one of several future activation gates (feature flag, entitlement,
    environment activation, authorisation, autonomy) — not a switch, and nothing calls it yet."""
    return sufficiency in STATE_RECOMMENDATION_SUFFICIENCY



R_INSUFFICIENT = "NO_ACADEMIC_EVIDENCE_AND_NO_ELIGIBLE_INDICATOR"
R_HIGH = "BOTH_ACADEMIC_ELIGIBLE_PLUS_ELIGIBLE_NON_ACADEMIC_COMPARABLE_NO_CONFLICT"
R_MODERATE_CAPPED = "HIGH_CAPPED_BY_UNRESOLVED_CONFLICT_OR_COMPARABILITY"
R_MODERATE_BOTH_ACADEMIC = "BOTH_ACADEMIC_ELIGIBLE_WITHOUT_ELIGIBLE_NON_ACADEMIC"
R_MODERATE = "ELIGIBLE_ACADEMIC_PLUS_ANOTHER_ELIGIBLE_INDICATOR"
R_LOW_SINGLE_ACADEMIC = "SINGLE_ELIGIBLE_ACADEMIC_WITHOUT_ANOTHER_ELIGIBLE_INDICATOR"
R_LOW_NON_ACADEMIC_ONLY = "ELIGIBLE_NON_ACADEMIC_ONLY"
R_LOW_LIMITED_ACADEMIC = "VALID_BUT_LIMITED_ACADEMIC_EVIDENCE"


@dataclass(frozen=True)
class SufficiencyResult:
    level: Sufficiency
    rule: str
    # Why a would-be HIGH was capped (empty otherwise).
    caps: tuple = field(default_factory=tuple)


def classify_sufficiency(eligibility_by_indicator, conflict_status) -> SufficiencyResult:
    """The approved v1.1.0 sufficiency rules, evaluated in a fixed order (INSUFFICIENT, HIGH, MODERATE, LOW).

    `eligibility_by_indicator`: {Indicator: Eligibility} for all five. "Valid" academic evidence = ELIGIBLE or LIMITED
    (MISSING / STALE / INVALID are not valid; historical-only evidence is STALE or a separate comparison and never
    counts). `conflict_status`: a `ConflictStatus`. HIGH requires comparability to be VERIFIED and no unresolved
    conflict: NONE or RESOLVED. Everything else that would qualify is capped at MODERATE.
    Limited non-academic evidence alone is INSUFFICIENT, never LOW."""
    academic = [eligibility_by_indicator[i] for i in ACADEMIC_INDICATORS]
    others = [eligibility_by_indicator[i] for i in NON_ACADEMIC_INDICATORS]
    eligible_academic = sum(e == Eligibility.ELIGIBLE for e in academic)
    eligible_other = sum(e == Eligibility.ELIGIBLE for e in others)
    valid_academic = sum(e in (Eligibility.ELIGIBLE, Eligibility.LIMITED) for e in academic)

    if valid_academic == 0 and eligible_academic + eligible_other == 0:
        return SufficiencyResult(Sufficiency.INSUFFICIENT, R_INSUFFICIENT)
    if eligible_academic == 2 and eligible_other >= 1:
        if conflict_status in (ConflictStatus.NONE, ConflictStatus.RESOLVED):
            return SufficiencyResult(Sufficiency.HIGH, R_HIGH)
        return SufficiencyResult(Sufficiency.MODERATE, R_MODERATE_CAPPED, (str(conflict_status),))
    if eligible_academic == 2:
        return SufficiencyResult(Sufficiency.MODERATE, R_MODERATE_BOTH_ACADEMIC)
    if eligible_academic == 1 and eligible_other >= 1:
        return SufficiencyResult(Sufficiency.MODERATE, R_MODERATE)
    if eligible_academic == 1:
        return SufficiencyResult(Sufficiency.LOW, R_LOW_SINGLE_ACADEMIC)
    if eligible_other >= 1:
        return SufficiencyResult(Sufficiency.LOW, R_LOW_NON_ACADEMIC_ONLY)
    return SufficiencyResult(Sufficiency.LOW, R_LOW_LIMITED_ACADEMIC)
