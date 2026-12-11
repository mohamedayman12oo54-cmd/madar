"""Stage 02 synthetic-evaluation baseline. Internal, deterministic, no database or provider.

The two severe thresholds are proposed product policy, not educational standards.
Corroboration uses a second comparable LOW academic metric; material engagement is
conservatively limited to current LOW plus verified PERSISTENT/RECURRING evidence.
These qualitative operational choices and their limits are documented in STATE_RECOMMENDATION.md.
"""
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from fractions import Fraction

from .evidence_policy import (
    ACADEMIC_INDICATORS, NON_ACADEMIC_INDICATORS, DEFAULT_POLICY, POLICY_VERSION as EVIDENCE_POLICY_VERSION, ConflictStatus,
    Eligibility, Indicator, PerformanceLevel, Persistence, Sufficiency, Trend, classify_sufficiency,
    permits_state_recommendation,
)
from .evidence_snapshot import EvidenceScope, EvidenceSnapshot

STATE_POLICY_VERSION = "1.0.0"


class EducationalState(StrEnum):
    GOOD = "GOOD"
    NEEDS_FOLLOW_UP = "NEEDS_FOLLOW_UP"
    AT_RISK = "AT_RISK"


class StateInputError(ValueError):
    """Safe reason code only; never retain student/provider text."""


@dataclass(frozen=True)
class StatePolicy:
    version: str = STATE_POLICY_VERSION
    evidence_policy_version: str = EVIDENCE_POLICY_VERSION
    official_severe_below: Decimal = Decimal("35")
    quiz_severe_below: Decimal = Decimal("30")

    def to_dict(self):
        return {
            "state_policy_version": self.version,
            "evidence_policy_version": self.evidence_policy_version,
            "status": "SYNTHETIC_EVALUATION_BASELINE_NOT_EDUCATIONAL_STANDARD",
            "severe_weakness_strictly_below": {
                "official_exams": int(self.official_severe_below), "ai_quizzes": int(self.quiz_severe_below)},
            "corroboration": "SECOND_ELIGIBLE_LOW_COMPARABLE_ACADEMIC_METRIC",
            "material_engagement": "CURRENT_ELIGIBLE_LOW_WITH_VERIFIED_PERSISTENT_OR_RECURRING_PROBLEM",
            "risk_paths": list(RISK_PATH_CODES),
            "missing_history": "UNKNOWN_NOT_ABSENCE_OF_PROBLEMS",
            "authority": "ADVISORY_REQUIRES_TEACHER_REVIEW",
        }


DEFAULT_STATE_POLICY = StatePolicy()
SEVERE = "SEVERE_CORROBORATED_ACADEMIC_WEAKNESS"
PERSISTENT = "PERSISTENT_ACADEMIC_WEAKNESS"
DECLINE = "SIGNIFICANT_ACADEMIC_DECLINE_WITH_SUPPORT"
RECURRING = "RECURRING_ACADEMIC_WEAKNESS_WITH_MATERIAL_ENGAGEMENT"
RISK_PATH_CODES = (SEVERE, PERSISTENT, DECLINE, RECURRING)
POSITIVE = frozenset({Trend.IMPROVING, Trend.SIGNIFICANTLY_IMPROVING})
NEGATIVE = frozenset({Trend.DECLINING, Trend.SIGNIFICANTLY_DECLINING})
PROBLEMS = frozenset({Persistence.PERSISTENT, Persistence.RECURRING})


def validate_snapshot(snapshot, policy=DEFAULT_STATE_POLICY):
    """Accept only this exact evidence/state baseline, not merely matching version strings.

    Snapshot constructors are a trusted backend boundary, not a public JSON API.
    This verifies shape/identity and sufficiency, not the provenance of raw observations.
    """
    if not isinstance(snapshot, EvidenceSnapshot):
        raise StateInputError("INVALID_SNAPSHOT")
    if (snapshot.policy != DEFAULT_POLICY or policy != DEFAULT_STATE_POLICY
            or snapshot.policy.version != policy.evidence_policy_version):
        raise StateInputError("POLICY_MISMATCH")
    if any(len(rows) != len(Indicator) or {row.indicator for row in rows} != set(Indicator)
           for rows in (snapshot.indicators, snapshot.trends, snapshot.persistence)):
        raise StateInputError("INVALID_METRIC_SET")
    if not isinstance(snapshot.context.scope, EvidenceScope) or not snapshot.snapshot_id:
        raise StateInputError("INVALID_SNAPSHOT_IDENTITY")
    if (not isinstance(snapshot.sufficiency, Sufficiency) or not isinstance(snapshot.conflict.status, ConflictStatus)
            or any(not isinstance(i.eligibility, Eligibility) or not isinstance(i.performance_level, PerformanceLevel)
                   for i in snapshot.indicators)
            or any(not isinstance(t.trend, Trend) for t in snapshot.trends)
            or any(any(not isinstance(v, Persistence) or v == Persistence.UNKNOWN for v in p.verified)
                   for p in snapshot.persistence)):
        raise StateInputError("INVALID_BACKEND_CLASSIFICATION")
    computed = classify_sufficiency({i.indicator: i.eligibility for i in snapshot.indicators}, snapshot.conflict.status)
    if (snapshot.sufficiency, snapshot.sufficiency_rule, snapshot.sufficiency_caps) != (computed.level, computed.rule, computed.caps):
        raise StateInputError("INCONSISTENT_SUFFICIENCY")
    identifiers = [i.evidence_id for group in (snapshot.indicators, snapshot.trends, snapshot.persistence, snapshot.topics)
                   for i in group if i.evidence_id is not None]
    if len(identifiers) != len(set(identifiers)):
        raise StateInputError("DUPLICATE_EVIDENCE_ID")


def aggregate_trends(known):
    """No numeric averaging. UNKNOWN is excluded, never coerced to STABLE."""
    values = set(known)
    if not values <= set(Trend):
        raise StateInputError("INVALID_METRIC_TREND")
    values.discard(Trend.UNKNOWN)
    if not values:
        return "UNKNOWN"
    if values & POSITIVE and values & NEGATIVE:
        return "MIXED"
    if values == {Trend.SIGNIFICANTLY_IMPROVING}:
        return "SIGNIFICANTLY_IMPROVING"
    if values == {Trend.SIGNIFICANTLY_DECLINING}:
        return "SIGNIFICANTLY_DECLINING"
    if values & POSITIVE:
        return "IMPROVING"
    if values & NEGATIVE:
        return "DECLINING"
    return "STABLE"


def trend_context(snapshot):
    usable = {t.indicator: t for t in snapshot.trends
              if t.trend != Trend.UNKNOWN and t.eligibility == Eligibility.ELIGIBLE
              and t.comparison_period is not None and not t.reason
              and t.evidence_id is not None
              and snapshot.indicator(t.indicator).eligibility == Eligibility.ELIGIBLE}
    output = {}
    for name, dimensions in (("academic", ACADEMIC_INDICATORS), ("engagement", NON_ACADEMIC_INDICATORS),
                             ("overall", tuple(Indicator))):
        included = [i for i in dimensions if i in usable]
        missing = [i for i in dimensions if i not in usable]
        output[name] = {
            "trend": aggregate_trends(usable[i].trend for i in included),
            "coverage": {"known": len(included), "total": len(dimensions), "complete": not missing,
                         "included_metrics": [i.value for i in included],
                         "missing_metrics": [i.value for i in missing],
                         "evidence_refs": [usable[i].evidence_id for i in included]},
        }
    return output


@dataclass(frozen=True)
class RiskPath:
    reason_code: str
    evidence_refs: tuple


@dataclass(frozen=True)
class ClassificationDecision:
    allowed: tuple
    blocked: tuple
    reasons: tuple
    risk_paths: tuple
    trends: dict
    limitations: tuple
    sufficiency: str

    def to_dict(self):
        return {
            "evidence_policy_version": DEFAULT_STATE_POLICY.evidence_policy_version,
            "state_policy_version": STATE_POLICY_VERSION,
            "evidence_sufficiency": self.sufficiency,
            "allowed_state_candidates": list(self.allowed), "blocked_states": list(self.blocked),
            "reason_codes": list(self.reasons),
            "verified_risk_paths": list(dict.fromkeys(p.reason_code for p in self.risk_paths)),
            "risk_path_evidence": [{"reason_code": p.reason_code, "evidence_refs": list(p.evidence_refs)}
                                   for p in self.risk_paths],
            **{name + "_trend": value["trend"] for name, value in self.trends.items()},
            "trend_coverage": {name: value["coverage"] for name, value in self.trends.items()},
            "limitations": list(self.limitations),
        }


def _low(ev):
    return ev.eligibility == Eligibility.ELIGIBLE and ev.performance_level == PerformanceLevel.LOW


def is_severe(ev, policy=DEFAULT_STATE_POLICY):
    threshold = {Indicator.OFFICIAL_EXAMS: policy.official_severe_below,
                 Indicator.AI_QUIZZES: policy.quiz_severe_below}.get(ev.indicator)
    return (threshold is not None and _low(ev) and ev.canonical is not None
            and ev.canonical < Fraction(threshold))


def verified_problems(snapshot, indicator):
    """The complete SET is authoritative; never use the single-valued mirror."""
    row = next(p for p in snapshot.persistence if p.indicator == indicator)
    return frozenset(row.verified) if row.evidence_id is not None else frozenset()


def material_engagement(snapshot):
    return tuple(i for i in NON_ACADEMIC_INDICATORS
                 if _low(snapshot.indicator(i)) and verified_problems(snapshot, i) & PROBLEMS)


def _corroborators(snapshot, indicator):
    if snapshot.conflict.status not in (ConflictStatus.NONE, ConflictStatus.RESOLVED):
        return ()
    return tuple(snapshot.indicator(i).evidence_id for i in ACADEMIC_INDICATORS
                 if i != indicator and _low(snapshot.indicator(i)))


def severe_path(snapshot, indicator, policy=DEFAULT_STATE_POLICY):
    ev = snapshot.indicator(indicator)
    support = _corroborators(snapshot, indicator)
    # Existing eligibility minima already require multiple academic measurements (4/6).
    if is_severe(ev, policy) and support:
        return RiskPath(SEVERE, (ev.evidence_id, *support))


def persistent_path(snapshot, indicator):
    if (indicator in ACADEMIC_INDICATORS and _low(snapshot.indicator(indicator))
            and Persistence.PERSISTENT in verified_problems(snapshot, indicator)):
        ps = next(p for p in snapshot.persistence if p.indicator == indicator)
        return RiskPath(PERSISTENT, (snapshot.indicator(indicator).evidence_id, ps.evidence_id))


def decline_path(snapshot, indicator):
    tr = next(t for t in snapshot.trends if t.indicator == indicator)
    support = _corroborators(snapshot, indicator)
    if (indicator in ACADEMIC_INDICATORS and _low(snapshot.indicator(indicator))
            and support and tr.trend == Trend.SIGNIFICANTLY_DECLINING
            and tr.eligibility == Eligibility.ELIGIBLE and not tr.reason
            and tr.comparison_period is not None and tr.evidence_id):
        return RiskPath(DECLINE, (snapshot.indicator(indicator).evidence_id, tr.evidence_id, *support))


def recurring_path(snapshot, indicator):
    engagement = material_engagement(snapshot)
    if (indicator in ACADEMIC_INDICATORS and _low(snapshot.indicator(indicator)) and engagement
            and Persistence.RECURRING in verified_problems(snapshot, indicator)):
        by = {p.indicator: p for p in snapshot.persistence}
        refs = [snapshot.indicator(indicator).evidence_id, by[indicator].evidence_id]
        for i in engagement:
            refs.extend((snapshot.indicator(i).evidence_id, by[i].evidence_id))
        return RiskPath(RECURRING, tuple(refs))


def classify_candidates(snapshot, policy=DEFAULT_STATE_POLICY):
    validate_snapshot(snapshot, policy)
    trends = trend_context(snapshot)
    limitations = [lim.code for lim in snapshot.limitations]
    if any(not group["coverage"]["complete"] for group in trends.values()):
        limitations.append("PARTIAL_OR_UNKNOWN_TREND_COVERAGE")
    if any(not p.verified for p in snapshot.persistence):
        limitations.append("PROBLEM_HISTORY_NOT_FULLY_ESTABLISHED")
    reasons, paths = [], []
    if not permits_state_recommendation(snapshot.sufficiency):
        return ClassificationDecision((), tuple(EducationalState), ("INSUFFICIENT_EVIDENCE_FOR_STATE",), (),
                                      trends, tuple(dict.fromkeys(limitations)), snapshot.sufficiency.value)
    if any(_low(snapshot.indicator(i)) for i in ACADEMIC_INDICATORS):
        reasons.append("CURRENT_ACADEMIC_WEAKNESS")
    if any(verified_problems(snapshot, i) & PROBLEMS for i in ACADEMIC_INDICATORS):
        reasons.append("VERIFIED_ACADEMIC_PROBLEM_HISTORY")
    if any(t.indicator in ACADEMIC_INDICATORS and t.trend == Trend.SIGNIFICANTLY_DECLINING
           and t.eligibility == Eligibility.ELIGIBLE and t.evidence_id and not t.reason
           and t.comparison_period is not None for t in snapshot.trends):
        reasons.append("SIGNIFICANT_ACADEMIC_DETERIORATION")
    if material_engagement(snapshot):
        reasons.append("MATERIAL_ENGAGEMENT_PROBLEM")
    if snapshot.conflict.status == ConflictStatus.DETECTED:
        reasons.append("UNRESOLVED_ACADEMIC_CONFLICT")
    if snapshot.conflict.status in (ConflictStatus.UNKNOWN, ConflictStatus.NOT_COMPARABLE):
        reasons.append("ACADEMIC_COMPARABILITY_NOT_ESTABLISHED")
    for i in ACADEMIC_INDICATORS:
        for path in (severe_path(snapshot, i, policy), persistent_path(snapshot, i),
                     decline_path(snapshot, i), recurring_path(snapshot, i)):
            if path is not None:
                paths.append(path)
    allowed = [EducationalState.NEEDS_FOLLOW_UP]
    if not reasons:
        allowed.insert(0, EducationalState.GOOD)
    if paths:
        allowed.append(EducationalState.AT_RISK)
    blocked = tuple(state for state in EducationalState if state not in allowed)
    return ClassificationDecision(tuple(allowed), blocked, tuple(reasons), tuple(paths), trends,
                                  tuple(dict.fromkeys(limitations)), snapshot.sufficiency.value)


@dataclass(frozen=True)
class HistoricalState:
    state: str
    scope: EvidenceScope
    observed_at: datetime
    source: str                 # AI_RECOMMENDATION or TEACHER_OFFICIAL
    source_ref: str             # trusted provenance reference; never a model-generated assertion


@dataclass(frozen=True)
class HistoricalContext:
    previous: HistoricalState | None = None
    official: HistoricalState | None = None


def resolve_history(snapshot, history=None):
    history = history if history is not None else HistoricalContext()
    if not isinstance(history, HistoricalContext):
        raise StateInputError("INVALID_HISTORY_CONTEXT")
    out = {"previous_recommendation": None, "official_state": None, "limitations": [],
           "previous_validity": "ABSENT" if history.previous is None else "INVALID"}
    for key, item, source in (("previous_recommendation", history.previous, "AI_RECOMMENDATION"),
                              ("official_state", history.official, "TEACHER_OFFICIAL")):
        if item is None:
            continue
        valid = (isinstance(item, HistoricalState) and item.state in tuple(EducationalState)
                 and item.scope == snapshot.context.scope and item.source == source
                 and isinstance(item.source_ref, str) and bool(item.source_ref.strip())
                 and isinstance(item.observed_at, datetime) and item.observed_at.tzinfo is not None
                 and item.observed_at.utcoffset() is not None
                 and (item.observed_at < snapshot.reference_time if key == "previous_recommendation"
                      else item.observed_at <= snapshot.reference_time))
        if not valid:
            out["limitations"].append("INVALID_" + key.upper() + "_CONTEXT")
            continue
        out[key] = str(item.state)
        out[key + "_at"] = item.observed_at.isoformat()
        if key == "previous_recommendation":
            out["previous_validity"] = "VALID"
    return out


def recommendation_transition(current, resolved_history):
    if current not in tuple(EducationalState) or resolved_history["previous_validity"] == "INVALID":
        return "NOT_ASSESSED"
    previous = resolved_history["previous_recommendation"]
    if previous is None:
        return "INITIAL"
    order = tuple(EducationalState)
    change = order.index(current) - order.index(previous)
    return "UNCHANGED" if change == 0 else "IMPROVED" if change < 0 else "WORSENED"
