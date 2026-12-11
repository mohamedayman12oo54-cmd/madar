"""
The Evidence Snapshot (pipeline Stage 00 foundation): the typed, backend-prepared, authoritative description of ONE
student's educational evidence that Stage 01 (ai/evidence_analysis_*.py) interprets. Policy version 1.2.0.

This module builds a snapshot from ALREADY-AGGREGATED metric inputs (a canonical percentage and the sample behind
it, see ai/evidence_aggregation.py for the approved aggregation utilities). It deliberately does NOT read the
database: the collectors that turn exam attempts, quiz attempts, attendance / recitation records and video progress
into those inputs are a separate Stage 00 work item. Everything that can be decided from the inputs alone IS decided
here, deterministically, with ai/evidence_policy.py: performance level, eligibility, freshness, like-for-like trend,
recurrence/persistence, academic conflict, overall sufficiency and the explicit limitations. The model never
recomputes any of it.

Design rules
* The snapshot has an EXPLICIT reference time (timezone-aware). Windows are half-open [start, end) and anchored at it:
  the current view ends exactly at the reference time. Nothing reads the server clock.
* All five indicators are always present. An indicator that was not supplied is MISSING with value null — never 0.
* Invalid / contradictory input is reported as INVALID with a reason, never repaired. Evidence that does not belong
  to the authorised context is REJECTED before a snapshot exists (`UnauthorizedEvidenceError`): it is never labelled
  INVALID and sent on. The scope check is defence in depth — the collectors remain responsible for reading only
  authorised rows through the existing tenancy rules (`environments.tenancy`, `academics.Enrollment`).
* Environment/enrollment references and the problem-key vocabulary are opaque; no student name, phone or identity is
  representable, and the scope references are never serialised into the provider payload.
* Free text (labels) is stripped of control characters and REJECTED, not silently truncated, when too long.
* Serialisation is deterministic (stable key order, stable list order).
"""
import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from fractions import Fraction

from .evidence_policy import (
    ACADEMIC_INDICATORS, DEFAULT_POLICY, INDICATOR_CATEGORY, ConflictStatus, Eligibility, EligibilityResult, EvidencePolicy,
    Indicator, PerformanceLevel, Persistence, PersistencePeriodResult, Sufficiency, TimeWindow, Trend, _aware, _num,
    assess_academic_conflict, classify_persistence, classify_sufficiency, classify_trend, determine_eligibility,
    display_change, periods_overlap, problem_keys_for,
)

REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:\-]{0,63}$")
MAX_LABEL_CHARS = 200
TOPIC_SIGNALS = ("STRENGTH", "WEAKNESS")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f  ]+")

# Evidence item kinds (what an `evidence_id` points at).
KIND_INDICATOR, KIND_TREND, KIND_PERSISTENCE, KIND_TOPIC = "INDICATOR", "TREND", "PERSISTENCE", "TOPIC"

_SEVERITY = {Eligibility.ELIGIBLE: 0, Eligibility.LIMITED: 1, Eligibility.STALE: 2,
             Eligibility.MISSING: 3, Eligibility.INVALID: 4}

# Reason codes added by this module (policy-level ones live in evidence_policy).
NOT_SUPPLIED = "NOT_SUPPLIED"
NO_HISTORICAL_DATA = "NO_HISTORICAL_DATA"
PERIODS_NOT_LIKE_FOR_LIKE = "PERIODS_NOT_LIKE_FOR_LIKE"
COMPARISON_OVERLAPS_CURRENT = "COMPARISON_PERIOD_OVERLAPS_CURRENT"
COMPARISON_NOT_BEFORE_CURRENT = "COMPARISON_PERIOD_NOT_BEFORE_CURRENT"
PREVIOUS_OUTSIDE_LOOKBACK = "PREVIOUS_PERIOD_OUTSIDE_HISTORICAL_LOOKBACK"
COMPARABILITY_UNVERIFIED = "COMPARABILITY_UNVERIFIED"
SCOPE_NOT_COMPARABLE = "SCOPE_NOT_COMPARABLE"
CURRENT_EVIDENCE_NOT_ELIGIBLE = "CURRENT_EVIDENCE_NOT_ELIGIBLE"
PREVIOUS_EVIDENCE_NOT_ELIGIBLE = "PREVIOUS_EVIDENCE_NOT_ELIGIBLE"
TOPIC_SIGNAL_INCONSISTENT = "TOPIC_SIGNAL_INCONSISTENT"
# Trend reasons that mean "the two periods cannot be compared" (as opposed to "an input is unusable").
INCOMPARABLE_REASONS = frozenset({
    PERIODS_NOT_LIKE_FOR_LIKE, COMPARISON_OVERLAPS_CURRENT, COMPARISON_NOT_BEFORE_CURRENT, PREVIOUS_OUTSIDE_LOOKBACK,
    COMPARABILITY_UNVERIFIED, SCOPE_NOT_COMPARABLE})

# Backend limitation codes: the SAME vocabulary as the Stage 01 output `limitations[].type` enum.
L_MISSING, L_LIMITED, L_STALE, L_INVALID = "MISSING_DATA", "LIMITED_EVIDENCE", "STALE_DATA", "INVALID_DATA"
L_NO_HISTORY, L_INCOMPARABLE = "MISSING_HISTORY", "INCOMPARABLE_PERIODS"
L_NO_TOPICS, L_CONFLICT, L_INSUFFICIENT = "MISSING_TOPIC_EVIDENCE", "UNRESOLVED_CONFLICT", "INSUFFICIENT_EVIDENCE"
_ELIGIBILITY_LIMITATION = {Eligibility.MISSING: L_MISSING, Eligibility.LIMITED: L_LIMITED,
                           Eligibility.STALE: L_STALE, Eligibility.INVALID: L_INVALID}


class EvidenceSnapshotError(ValueError):
    """The snapshot cannot be represented (bad identifier, wrong window, duplicate indicator...). Raised before
    any model call: a malformed snapshot never reaches the LLM."""


class UnauthorizedEvidenceError(EvidenceSnapshotError):
    """Evidence outside the authorised environment / enrollment scope. Rejected, never repaired or forwarded."""


def new_snapshot_id() -> str:
    return f"snap-{uuid.uuid4().hex}"


def clean_label(text, field_name="label"):
    """Single-line, control-character-free free text (a label is data shown to the model). Control characters and
    runs of whitespace are normalised; text longer than MAX_LABEL_CHARS is REJECTED rather than silently cut."""
    if text is None:
        return None
    if not isinstance(text, str):
        raise EvidenceSnapshotError(f"{field_name} must be text.")
    cleaned = " ".join(_CONTROL.sub(" ", text).split())
    if len(cleaned) > MAX_LABEL_CHARS:
        raise EvidenceSnapshotError(f"{field_name} is longer than {MAX_LABEL_CHARS} characters.")
    return cleaned or None


def _ref(value, field_name):
    if not isinstance(value, str) or not REF_RE.match(value):
        raise EvidenceSnapshotError(f"{field_name} must match {REF_RE.pattern}.")
    return value


# ------------------------------------------------------------------- inputs --
@dataclass(frozen=True)
class EvidenceScope:
    """Opaque references to the authorised environment and enrollment. Used only for the authorisation guard;
    never serialised into the snapshot payload."""
    environment_ref: str
    enrollment_ref: str

    def __post_init__(self):
        _ref(self.environment_ref, "environment_ref")
        _ref(self.enrollment_ref, "enrollment_ref")


@dataclass(frozen=True)
class AuthorizedContext:
    scope: EvidenceScope
    subject_label: str | None = None
    grade_label: str | None = None

    def to_dict(self):
        return {"scope": "SINGLE_STUDENT_SINGLE_ENVIRONMENT", "subject_label": clean_label(self.subject_label, "subject_label"),
                "grade_label": clean_label(self.grade_label, "grade_label")}


@dataclass(frozen=True)
class ObservationPeriod:
    """A half-open [start, end) range of timezone-aware instants tagged with the policy window it is meant to be."""
    start: datetime
    end: datetime
    window: TimeWindow

    @property
    def days(self) -> int:
        return (self.end - self.start).days

    def check(self, policy: EvidencePolicy, what="observation_period"):
        if not (_aware(self.start) and _aware(self.end)):
            raise EvidenceSnapshotError(f"{what}: start and end must be timezone-aware datetimes.")
        if self.end <= self.start:
            raise EvidenceSnapshotError(f"{what}: end must be after start.")
        if not isinstance(self.window, TimeWindow):
            raise EvidenceSnapshotError(f"{what}: window must be a TimeWindow.")
        expected = timedelta(days=policy.window_days(self.window))
        if self.end - self.start != expected:
            raise EvidenceSnapshotError(
                f"{what}: duration {self.end - self.start} does not match the {self.window.value} window ({expected}).")

    def to_dict(self):
        return {"start": self.start.isoformat(), "end": self.end.isoformat(), "window": self.window.value,
                "days": self.days, "interval": "HALF_OPEN_START_INCLUSIVE_END_EXCLUSIVE"}


@dataclass(frozen=True)
class IndicatorInput:
    """One indicator's already-aggregated metric over the snapshot's observation period.
    `value_percent` None + `sample_size` None/0 = no records. `evidence_at` is the most recent evidence timestamp (used
    for freshness; None = not judged). `integrity_error` is set by the aggregation utilities when the underlying counts
    were contradictory. `exclusions` lists records the aggregation explicitly left out: ((reference, reason), ...)."""
    indicator: Indicator
    value_percent: object = None
    sample_size: int | None = None
    scope: EvidenceScope | None = None
    evidence_at: datetime | None = None
    integrity_error: str | None = None
    exclusions: tuple = ()


@dataclass(frozen=True)
class HistoricalInput:
    """The same indicator over an EARLIER period. `comparable_scope` must be asserted True by trusted backend code
    (same metric definition and a sufficiently comparable assessment scope); None/False => the trend is UNKNOWN."""
    indicator: Indicator
    period: ObservationPeriod
    value_percent: object = None
    sample_size: int | None = None
    scope: EvidenceScope | None = None
    comparable_scope: bool | None = None
    evidence_at: datetime | None = None
    integrity_error: str | None = None


@dataclass(frozen=True)
class PersistencePeriodInput:
    """The metric over ONE persistence period (a half-open range of exactly `persistence_period_days`, anchored at the
    reference time). The problem identity is NOT supplied: it is derived deterministically from this period's metric
    (`problem_keys_for`: ELIGIBLE and LOW -> the metric's key; never from missing / stale / invalid / limited evidence)."""
    start: datetime
    end: datetime
    value_percent: object = None
    sample_size: int | None = None
    scope: EvidenceScope | None = None
    evidence_at: datetime | None = None
    integrity_error: str | None = None


@dataclass(frozen=True)
class PersistenceInput:
    """The periods of ONE metric plus the backend's assertion that they are comparable (same metric definition, comparable
    assessment scope). `comparable_scope` None/False => ISOLATED and RESOLVING are never inferred (PERSISTENT/RECURRING
    do not need it)."""
    indicator: Indicator
    periods: tuple = ()
    comparable_scope: bool | None = None


@dataclass(frozen=True)
class TopicInput:
    """Explicit topic-level evidence from a (future) backend that can really link results to a topic. Madar has no such
    source today, so this is only ever built from fixtures. The backend decides `signal`; this module never infers a
    topic's mastery from an aggregate."""
    topic_ref: str
    label: str | None
    source_indicator: Indicator
    eligibility: Eligibility
    signal: str | None = None
    scope: EvidenceScope | None = None


# ------------------------------------------------------------------ outputs --
@dataclass(frozen=True)
class IndicatorEvidence:
    indicator: Indicator
    evidence_id: str
    canonical: Fraction | None
    value_percent: Decimal | None          # displayed (floored) value
    sample_size: int | None
    min_sample_size: int
    performance_level: PerformanceLevel
    eligibility: Eligibility
    reason: str | None
    priority: int
    exclusions: tuple = ()


@dataclass(frozen=True)
class TrendEvidence:
    indicator: Indicator
    evidence_id: str | None
    trend: Trend
    reason: str
    eligibility: Eligibility | None = None
    comparison_period: ObservationPeriod | None = None
    current_value_percent: Decimal | None = None
    previous_value_percent: Decimal | None = None
    previous_sample_size: int | None = None
    change_points: Decimal | None = None


@dataclass(frozen=True)
class PersistenceEvidence:
    indicator: Indicator
    evidence_id: str | None
    classification: Persistence               # single-valued mirror; NOT a precedence rule (see POLICY_GAPS)
    reason: str
    problem_key: str | None = None
    periods: tuple = ()                       # PersistencePeriodResult
    verified: tuple = ()                      # every independently verified Persistence value, sorted


@dataclass(frozen=True)
class TopicEvidence:
    evidence_id: str
    topic_ref: str
    label: str | None
    source_indicator: Indicator
    eligibility: Eligibility
    signal: str | None
    reason: str | None = None


@dataclass(frozen=True)
class ConflictEvidence:
    status: ConflictStatus
    difference_pp: Fraction | None = None
    higher: Indicator | None = None
    lower: Indicator | None = None
    evidence_ids: tuple = ()


@dataclass(frozen=True)
class SnapshotLimitation:
    code: str
    indicators: tuple = ()
    evidence_ids: tuple = ()

    def to_dict(self):
        return {"code": self.code, "indicators": [i.value for i in self.indicators], "evidence_ids": list(self.evidence_ids)}


@dataclass(frozen=True)
class EvidenceItem:
    """What an `evidence_id` resolves to, for output validation. `metrics` are the exact numbers an item exposes;
    `numbers` is every numeric literal a description citing this item may contain."""
    evidence_id: str
    kind: str
    eligibility: Eligibility
    indicator: Indicator | None = None
    topic_ref: str | None = None
    level: PerformanceLevel | None = None
    trend: Trend | None = None
    persistence: Persistence | None = None            # single-valued mirror
    persistence_set: frozenset = frozenset()          # every verified value (a claim needs ITS value in this set)
    signal: str | None = None
    metrics: dict = field(default_factory=dict)
    numbers: frozenset = frozenset()


@dataclass(frozen=True)
class EvidenceSnapshot:
    snapshot_id: str
    policy: EvidencePolicy
    reference_time: datetime
    period: ObservationPeriod
    context: AuthorizedContext
    indicators: tuple
    trends: tuple
    persistence: tuple
    topics: tuple
    conflict: ConflictEvidence
    sufficiency: Sufficiency
    sufficiency_rule: str
    sufficiency_caps: tuple
    limitations: tuple

    # --------------------------------------------------------- lookups -----
    def indicator(self, indicator) -> IndicatorEvidence:
        return next(i for i in self.indicators if i.indicator == indicator)

    def evidence_index(self) -> dict:
        """{evidence_id: EvidenceItem} for every citable item in this snapshot."""
        policy, index = self.policy, {}
        for ev in self.indicators:
            m = policy.metric(ev.indicator)
            metrics = {k: v for k, v in (("VALUE_PERCENT", ev.value_percent), ("SAMPLE_SIZE", ev.sample_size),
                                         ("MIN_SAMPLE_SIZE", ev.min_sample_size)) if v is not None}
            index[ev.evidence_id] = EvidenceItem(
                ev.evidence_id, KIND_INDICATOR, ev.eligibility, indicator=ev.indicator, level=ev.performance_level,
                metrics={k: Decimal(v) for k, v in metrics.items()},
                numbers=frozenset(Decimal(v) for v in (*metrics.values(), m.low_below, m.high_from)))
        for tr in self.trends:
            if tr.evidence_id is None:
                continue
            metrics = {k: v for k, v in (
                ("CURRENT_VALUE_PERCENT", tr.current_value_percent), ("PREVIOUS_VALUE_PERCENT", tr.previous_value_percent),
                ("PREVIOUS_SAMPLE_SIZE", tr.previous_sample_size), ("CHANGE_POINTS", tr.change_points)) if v is not None}
            nums = {Decimal(v) for v in metrics.values()}
            if tr.change_points is not None:
                nums.add(abs(tr.change_points))
            nums |= {policy.meaningful_change, policy.significant_change}
            index[tr.evidence_id] = EvidenceItem(
                tr.evidence_id, KIND_TREND, tr.eligibility or Eligibility.MISSING, indicator=tr.indicator, trend=tr.trend,
                metrics={k: Decimal(v) for k, v in metrics.items()}, numbers=frozenset(nums))
        for ps in self.persistence:
            if ps.evidence_id is None:
                continue
            nums = {Decimal(policy.persistence_period_days), Decimal(policy.persistence_min_periods),
                    Decimal(policy.recurrence_min_occurrences)}
            # A backend-computed classification. UNKNOWN means "cannot be determined": treated like MISSING evidence, so
            # only a limitation may mention it.
            index[ps.evidence_id] = EvidenceItem(
                ps.evidence_id, KIND_PERSISTENCE,
                Eligibility.MISSING if ps.classification == Persistence.UNKNOWN else Eligibility.ELIGIBLE,
                indicator=ps.indicator, persistence=ps.classification, persistence_set=frozenset(ps.verified),
                numbers=frozenset(nums))
        for tp in self.topics:
            index[tp.evidence_id] = EvidenceItem(
                tp.evidence_id, KIND_TOPIC, tp.eligibility, indicator=tp.source_indicator, topic_ref=tp.topic_ref,
                signal=tp.signal)
        return index

    def global_numbers(self) -> frozenset:
        """Numeric literals any text may use regardless of what it cites: the observation window length and, when a
        conflict was assessed, the configured minimum difference."""
        nums = {Decimal(self.period.days)}
        if self.conflict.status != ConflictStatus.NOT_APPLICABLE:
            nums.add(self.policy.conflict_min_difference_pp)
        if self.conflict.difference_pp is not None:
            nums.add(display_change(self.conflict.difference_pp))
        return frozenset(nums)

    # ------------------------------------------------------ serialisation --
    def to_dict(self) -> dict:
        trend_by = {t.indicator: t for t in self.trends}
        pers_by = {p.indicator: p for p in self.persistence}
        indicators = []
        for ev in self.indicators:
            tr, ps = trend_by[ev.indicator], pers_by[ev.indicator]
            reasons = {}
            for _ref_, reason in ev.exclusions:
                reasons[reason] = reasons.get(reason, 0) + 1
            indicators.append({
                "evidence_id": ev.evidence_id,
                "metric": ev.indicator.value,
                "category": INDICATOR_CATEGORY[ev.indicator].value,
                "metric_value_percent": None if ev.value_percent is None else _num(ev.value_percent),
                "sample_size": ev.sample_size,
                "minimum_sample_size": ev.min_sample_size,
                "performance_level": ev.performance_level.value,
                "evidence_eligibility": ev.eligibility.value,
                "eligibility_reason": ev.reason,
                "evidence_priority": ev.priority,
                "excluded_records": {"count": len(ev.exclusions), "reasons": dict(sorted(reasons.items()))},
                "historical_comparison": {
                    "evidence_id": tr.evidence_id,
                    "trend": tr.trend.value,
                    "reason": tr.reason or None,
                    "evidence_eligibility": tr.eligibility.value if tr.eligibility else None,
                    "comparison_period": tr.comparison_period.to_dict() if tr.comparison_period else None,
                    "current_value_percent": None if tr.current_value_percent is None else _num(tr.current_value_percent),
                    "previous_value_percent": None if tr.previous_value_percent is None else _num(tr.previous_value_percent),
                    "previous_sample_size": tr.previous_sample_size,
                    "change_percentage_points": None if tr.change_points is None else _num(tr.change_points),
                },
                "problem_persistence": {
                    "evidence_id": ps.evidence_id,
                    "classification": ps.classification.value,
                    "verified_classifications": [v.value for v in ps.verified],
                    "reason": ps.reason,
                    "problem_key": ps.problem_key,
                    "periods_assessed": [{"start": p.start.isoformat(), "end": p.end.isoformat(),
                                          "evidence_eligibility": p.eligibility.value,
                                          "performance_level": p.level.value,
                                          "problem_identification": "NOT_AVAILABLE" if p.problem_keys is None else "DERIVED",
                                          "problem_present": None if p.problem_keys is None else bool(p.problem_keys)}
                                         for p in ps.periods],
                },
            })
        return {
            "evidence_snapshot_id": self.snapshot_id,
            "policy_version": self.policy.version,
            "reference_time": self.reference_time.isoformat(),
            "value_precision": {
                "authoritative_values": "EXACT_INTERNAL_VALUES_NOT_SHOWN",
                "displayed_percentages": "TRUNCATED_TO_2_DECIMALS",
                "displayed_change_percentage_points": "TRUNCATED_TOWARD_ZERO_TO_2_DECIMALS",
                "note": "Displayed values are never inputs to a calculation. Levels, trends and conflicts were classified on the "
                        "exact values: use change_percentage_points and the stated classifications, never a difference of "
                        "two displayed values."},
            "observation_period": self.period.to_dict(),
            "authorized_context": self.context.to_dict(),
            "overall_evidence_sufficiency": {
                "level": self.sufficiency.value, "rule": self.sufficiency_rule,
                "capped_by": list(self.sufficiency_caps)},
            "material_academic_conflict": {
                "status": self.conflict.status.value,
                "difference_percentage_points": None if self.conflict.difference_pp is None
                else _num(display_change(self.conflict.difference_pp)),
                "higher_indicator": self.conflict.higher.value if self.conflict.higher else None,
                "lower_indicator": self.conflict.lower.value if self.conflict.lower else None,
                "evidence_ids": list(self.conflict.evidence_ids)},
            "indicators": indicators,
            "topic_level_evidence": {
                "status": "AVAILABLE" if self.topics else "UNAVAILABLE",
                "items": [{"evidence_id": t.evidence_id, "topic_ref": t.topic_ref, "topic_label": t.label,
                           "source_metric": t.source_indicator.value,
                           "evidence_eligibility": t.eligibility.value, "signal": t.signal,
                           "eligibility_reason": t.reason} for t in self.topics],
            },
            "evidence_limitations": [lim.to_dict() for lim in self.limitations],
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=2)


# ------------------------------------------------------------------ builder --
def _worst(a: Eligibility, b: Eligibility) -> Eligibility:
    return a if _SEVERITY[a] >= _SEVERITY[b] else b


def _evidence_id(indicator: Indicator, suffix="") -> str:
    return f"ev.{indicator.value}{suffix}"


def _authorize(items, context: AuthorizedContext, what):
    """Reject — before anything is built — evidence that is not scoped to the authorised context."""
    for item in items:
        scope = getattr(item, "scope", None)
        if scope is None or scope != context.scope:
            raise UnauthorizedEvidenceError(f"{what}: evidence is not scoped to the authorised environment/enrollment.")


def _build_indicator(indicator, supplied, policy, reference_time):
    metric = policy.metric(indicator)
    if supplied is None:
        res = EligibilityResult(Eligibility.MISSING, NOT_SUPPLIED, None, None, PerformanceLevel.UNKNOWN)
        exclusions = ()
    else:
        res = determine_eligibility(indicator, supplied.value_percent, supplied.sample_size, policy,
                                    evidence_at=supplied.evidence_at, reference_time=reference_time,
                                    integrity_error=supplied.integrity_error)
        exclusions = tuple(supplied.exclusions)
    return IndicatorEvidence(indicator, _evidence_id(indicator), res.canonical, res.value, res.sample_size,
                             metric.min_sample, res.level, res.eligibility, res.reason, metric.priority, exclusions), res


def _build_trend(indicator, current: IndicatorEvidence, current_res, hist, period, reference_time, policy) -> TrendEvidence:
    if hist is None:
        return TrendEvidence(indicator, None, Trend.UNKNOWN, NO_HISTORICAL_DATA)
    eid = _evidence_id(indicator, ".trend")
    prev = determine_eligibility(indicator, hist.value_percent, hist.sample_size, policy, evidence_at=hist.evidence_at,
                                 reference_time=reference_time, integrity_error=hist.integrity_error)
    base = dict(indicator=indicator, evidence_id=eid, comparison_period=hist.period,
                previous_value_percent=prev.value, previous_sample_size=prev.sample_size)

    def unknown(reason, eligibility):
        return TrendEvidence(trend=Trend.UNKNOWN, reason=reason, eligibility=eligibility, **base)

    if hist.period.window != period.window:
        return unknown(PERIODS_NOT_LIKE_FOR_LIKE, Eligibility.INVALID)
    if hist.period.start >= period.end:
        return unknown(COMPARISON_NOT_BEFORE_CURRENT, Eligibility.INVALID)
    if periods_overlap(hist.period.start, hist.period.end, period.start, period.end):
        return unknown(COMPARISON_OVERLAPS_CURRENT, Eligibility.INVALID)
    if hist.period.start < reference_time - policy.historical_lookback:
        return unknown(PREVIOUS_OUTSIDE_LOOKBACK, Eligibility.STALE)
    if hist.comparable_scope is None:
        return unknown(COMPARABILITY_UNVERIFIED, Eligibility.MISSING)
    if hist.comparable_scope is not True:
        return unknown(SCOPE_NOT_COMPARABLE, Eligibility.INVALID)
    combined = _worst(current.eligibility, prev.eligibility)
    if combined != Eligibility.ELIGIBLE:
        reason = CURRENT_EVIDENCE_NOT_ELIGIBLE if _SEVERITY[current.eligibility] >= _SEVERITY[prev.eligibility] \
            else PREVIOUS_EVIDENCE_NOT_ELIGIBLE
        return unknown(reason, combined)
    trend, change = classify_trend(current_res.canonical, prev.canonical, policy)
    return TrendEvidence(trend=trend, reason="", eligibility=Eligibility.ELIGIBLE,
                         current_value_percent=current.value_percent, change_points=display_change(change), **base)


def _build_persistence(indicator, supplied, context, policy, reference_time) -> PersistenceEvidence:
    if supplied is None or not supplied.periods:
        out = classify_persistence((), policy, reference_time)
        return PersistenceEvidence(indicator, None, out.classification, out.reason)
    if supplied.comparable_scope not in (True, False, None):
        raise EvidenceSnapshotError("persistence comparable_scope must be True, False or None (not established).")
    _authorize(supplied.periods, context, f"persistence[{indicator.value}]")
    results = []
    for p in supplied.periods:
        if not (_aware(p.start) and _aware(p.end)) or p.end <= p.start:
            raise EvidenceSnapshotError(f"{indicator.value}: persistence period bounds must be timezone-aware, start < end.")
        res = determine_eligibility(indicator, p.value_percent, p.sample_size, policy, evidence_at=p.evidence_at,
                                    reference_time=reference_time, integrity_error=p.integrity_error)
        results.append(PersistencePeriodResult(p.start, p.end, res.eligibility, res.level, problem_keys_for(indicator, res),
                                               res.canonical))
    outcome = classify_persistence(results, policy, reference_time, supplied.comparable_scope)
    return PersistenceEvidence(indicator, _evidence_id(indicator, ".persistence"), outcome.classification, outcome.reason,
                               outcome.problem_key, tuple(sorted(results, key=lambda r: r.start)),
                               tuple(sorted(outcome.verified)))


def _build_topics(topics, context) -> tuple:
    _authorize(topics, context, "topic_level_evidence")
    out, seen = [], set()
    for n, t in enumerate(topics, 1):
        ref = _ref(t.topic_ref, "topic_ref")
        if ref in seen:
            raise EvidenceSnapshotError(f"duplicate topic_ref {ref!r}.")
        seen.add(ref)
        if not isinstance(t.source_indicator, Indicator):
            raise EvidenceSnapshotError("topic source_indicator must be an Indicator.")
        if not isinstance(t.eligibility, Eligibility):
            raise EvidenceSnapshotError("topic eligibility must be an Eligibility.")
        eligibility, signal, reason = t.eligibility, t.signal, None
        consistent = (signal in TOPIC_SIGNALS) if eligibility == Eligibility.ELIGIBLE else signal is None
        if not consistent:
            # Contradictory (e.g. a WEAKNESS signal on LIMITED evidence, or ELIGIBLE with no signal): reported as
            # INVALID, not repaired.
            eligibility, signal, reason = Eligibility.INVALID, None, TOPIC_SIGNAL_INCONSISTENT
        out.append(TopicEvidence(f"ev.topic.{n}", ref, clean_label(t.label, "topic label"), t.source_indicator,
                                 eligibility, signal, reason))
    return tuple(out)


def build_evidence_snapshot(*, snapshot_id, reference_time, period: ObservationPeriod, context: AuthorizedContext,
                            indicators=(), history=(), persistence=(), topics=(), academic_comparability=None,
                            conflict_resolved_by_verified_context=False,
                            policy: EvidencePolicy = DEFAULT_POLICY) -> EvidenceSnapshot:
    """Assemble and classify a snapshot at an EXPLICIT reference time.

    Raises `EvidenceSnapshotError` for inputs that cannot be represented at all (bad identifier / window / duplicate)
    and `UnauthorizedEvidenceError` for evidence outside the authorised scope. Bad METRIC values are classified INVALID
    inside the snapshot instead (they must stay visible).

    `academic_comparability` (True / False / None) states whether Official Exams and AI Quizzes cover a sufficiently
    comparable educational and temporal scope; only trusted backend code may assert it. None = not established (never
    assumed). `conflict_resolved_by_verified_context` may only be set by trusted backend code."""
    _ref(snapshot_id, "snapshot_id")
    if not _aware(reference_time):
        raise EvidenceSnapshotError("reference_time must be a timezone-aware datetime (never the implicit server time).")
    period.check(policy)
    if period.end != reference_time:
        raise EvidenceSnapshotError("the observation period must end exactly at the reference time.")
    if not isinstance(context, AuthorizedContext):
        raise EvidenceSnapshotError("an AuthorizedContext is required.")
    if academic_comparability not in (True, False, None):
        raise EvidenceSnapshotError("academic_comparability must be True, False or None (not established).")

    indicators, history, persistence, topics = list(indicators), list(history), list(persistence), list(topics)
    _authorize(indicators, context, "indicators")
    _authorize(history, context, "history")

    def by_indicator(items, label):
        found = {}
        for item in items:
            if not isinstance(item.indicator, Indicator):
                raise EvidenceSnapshotError(f"{label}: indicator must be an Indicator.")
            if item.indicator in found:
                raise EvidenceSnapshotError(f"{label}: duplicate entry for {item.indicator.value}.")
            found[item.indicator] = item
        return found

    supplied = by_indicator(indicators, "indicators")
    hist = by_indicator(history, "history")
    pers = by_indicator(persistence, "persistence")
    for h in hist.values():
        h.period.check(policy, f"history[{h.indicator.value}].period")

    built = {i: _build_indicator(i, supplied.get(i), policy, reference_time) for i in Indicator}
    current = tuple(built[i][0] for i in Indicator)
    trends = tuple(_build_trend(i, built[i][0], built[i][1], hist.get(i), period, reference_time, policy) for i in Indicator)
    persistences = tuple(_build_persistence(i, pers.get(i), context, policy, reference_time) for i in Indicator)
    topic_items = _build_topics(topics, context)

    exams, quizzes = (built[i][1] for i in ACADEMIC_INDICATORS)
    assessed = assess_academic_conflict(exams, quizzes, academic_comparability, conflict_resolved_by_verified_context, policy)
    conflict = ConflictEvidence(
        assessed.status, assessed.difference_pp, assessed.higher, assessed.lower,
        tuple(built[i][0].evidence_id for i in ACADEMIC_INDICATORS) if assessed.status != ConflictStatus.NOT_APPLICABLE else ())
    suff = classify_sufficiency({c.indicator: c.eligibility for c in current}, conflict.status)

    limitations = []
    for c in current:
        if c.eligibility in _ELIGIBILITY_LIMITATION:
            limitations.append(SnapshotLimitation(_ELIGIBILITY_LIMITATION[c.eligibility], (c.indicator,), (c.evidence_id,)))
    no_history = tuple(t.indicator for t in trends if t.reason == NO_HISTORICAL_DATA)
    if no_history:
        limitations.append(SnapshotLimitation(L_NO_HISTORY, no_history))
    incomparable = tuple(t.indicator for t in trends if t.reason in INCOMPARABLE_REASONS)
    if incomparable:
        limitations.append(SnapshotLimitation(L_INCOMPARABLE, incomparable,
                                              tuple(t.evidence_id for t in trends if t.indicator in incomparable)))
    if not any(t.eligibility == Eligibility.ELIGIBLE for t in topic_items):
        limitations.append(SnapshotLimitation(L_NO_TOPICS))
    if conflict.status in (ConflictStatus.DETECTED, ConflictStatus.UNKNOWN, ConflictStatus.NOT_COMPARABLE):
        limitations.append(SnapshotLimitation(L_CONFLICT, ACADEMIC_INDICATORS, conflict.evidence_ids))
    if suff.level in (Sufficiency.INSUFFICIENT, Sufficiency.LOW):
        limitations.append(SnapshotLimitation(L_INSUFFICIENT))

    return EvidenceSnapshot(
        snapshot_id=snapshot_id, policy=policy, reference_time=reference_time, period=period, context=context,
        indicators=current, trends=trends, persistence=persistences, topics=topic_items, conflict=conflict,
        sufficiency=suff.level, sufficiency_rule=suff.rule, sufficiency_caps=suff.caps, limitations=tuple(limitations))
