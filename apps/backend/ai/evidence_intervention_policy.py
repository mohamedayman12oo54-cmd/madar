"""Stage 03 deterministic intervention eligibility. Internal: no database, provider, ORM or execution.

Everything numeric here is a CONFIGURABLE EVALUATION BASELINE (``InterventionPolicy``), not an educational standard.
Eligibility is recomputed from the authoritative snapshot; a caller-supplied candidate list is never trusted.
A content catalog entry's ``relevant_indicators`` / ``topic_refs`` are backend ASSERTIONS: Madar has no
content-to-concern or content-to-topic source today (see INTERVENTION_PLANNING.md), so without that assertion a
quiz/video proposal is simply not eligible. Nothing here approves, schedules or executes anything.
"""
import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from .evidence_policy import (
    ACADEMIC_INDICATORS, ConflictStatus, Eligibility, Indicator, PerformanceLevel, Sufficiency, Trend,
)
from .evidence_snapshot import EvidenceScope
from .evidence_state import StateRecommendationResult
from .evidence_state_contract import parse_state_recommendation, validate_stage_one
from .evidence_state_policy import (
    DEFAULT_STATE_POLICY, PROBLEMS, STATE_POLICY_VERSION, EducationalState, StateInputError, classify_candidates,
    validate_snapshot, verified_problems,
)

INTERVENTION_POLICY_VERSION = "1.0.0"


class InterventionInputError(ValueError):
    """Safe reason code only; never retain student, content or provider text."""


class InterventionType(StrEnum):
    TARGETED_QUIZ = "TARGETED_QUIZ"
    VIDEO_REVISION = "VIDEO_REVISION"
    REVIEW_ASSESSMENT_ERRORS = "REVIEW_ASSESSMENT_ERRORS"
    ATTENDANCE_FOLLOW_UP = "ATTENDANCE_FOLLOW_UP"
    RECITATION_FOLLOW_UP = "RECITATION_FOLLOW_UP"
    TEACHER_REVIEW = "TEACHER_REVIEW"
    COLLECT_MORE_EVIDENCE = "COLLECT_MORE_EVIDENCE"


class Priority(StrEnum):
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


PRIORITY_ORDER = (Priority.LOW, Priority.MEDIUM, Priority.HIGH)
LIMITED_SCOPE = (InterventionType.COLLECT_MORE_EVIDENCE,)
CONTENT_TYPES = (InterventionType.TARGETED_QUIZ, InterventionType.VIDEO_REVISION)
AUTONOMY_MODES = ("SUGGEST_ONLY", "CREATE_WITH_APPROVAL", "AUTOMATIC_WITHIN_LIMITS")


@dataclass(frozen=True)
class InterventionPolicy:
    version: str = INTERVENTION_POLICY_VERSION
    state_policy_version: str = STATE_POLICY_VERSION
    evidence_policy_version: str = DEFAULT_STATE_POLICY.evidence_policy_version
    # Centralised, documented evaluation baselines (never educational standards):
    max_interventions: int = 5
    max_video_refs: int = 3
    quiz_content_refs: int = 1            # the existing pipeline generates ONE quiz from ONE content item
    duplicate_window_weeks: int = 2

    def to_dict(self):
        return {
            "intervention_policy_version": self.version, "state_policy_version": self.state_policy_version,
            "evidence_policy_version": self.evidence_policy_version,
            "status": "SYNTHETIC_EVALUATION_BASELINE_NOT_EDUCATIONAL_STANDARD",
            "max_interventions": self.max_interventions, "max_video_refs_per_proposal": self.max_video_refs,
            "quiz_content_refs_per_proposal": self.quiz_content_refs,
            "duplicate_window_weeks": self.duplicate_window_weeks,
            "limited_evidence_scope": [t.value for t in LIMITED_SCOPE],
            "authority": "ADVISORY_NON_EXECUTED_REQUIRES_FUTURE_BACKEND_VALIDATION_AND_AUTHORIZATION",
        }


DEFAULT_INTERVENTION_POLICY = InterventionPolicy()


# ------------------------------------------------------------------ backend-provided context ---
@dataclass(frozen=True)
class ContentOption:
    """One authorized catalog entry. ``quiz_eligible`` / ``video_eligible`` are the backend's verdicts, produced by the
    EXISTING rules (published, tenant-scoped, upload => READY transcript, external => teacher text of the minimum length).
    This module never re-derives them, and never invents titles, ids or transcript data."""
    content_ref: str
    scope: EvidenceScope
    kind: str = "VIDEO"                   # opaque label; no capability is inferred from it
    published: bool = False
    quiz_eligible: bool = False
    video_eligible: bool = False
    relevant_indicators: frozenset = frozenset()
    topic_refs: frozenset = frozenset()


@dataclass(frozen=True)
class HistoryItem:
    intervention_type: str
    scope: EvidenceScope
    proposed_at: datetime
    source_ref: str                        # trusted provenance; never model-generated
    content_refs: tuple = ()


@dataclass(frozen=True)
class InterventionContext:
    """Trusted backend context. ``assessment_review_available`` lists indicators for which the backend can really show
    the student's existing assessment results; no question-level data is ever carried here.
    ``autonomy_mode`` is informational only: Madar has no autonomy/approval setting, and planning grants nothing."""
    catalog: tuple = ()
    history: tuple = ()
    assessment_review_available: frozenset = frozenset()
    autonomy_mode: str = "SUGGEST_ONLY"


# ------------------------------------------------------------------ upstream validation ---
def validate_stage_two(snapshot, stage_one, state_result):
    """Revalidate a Stage 02 outcome against the snapshot. Never mutates it, never repairs it.

    INCONSISTENT_INPUT and every failed/unknown shape are rejected (an upstream failure is not 'no concern').
    Proves consistency of the supplied dictionary, not authenticity of a hand-built one.
    """
    metadata = {}
    if isinstance(state_result, StateRecommendationResult):
        metadata, data = state_result.metadata, state_result.result
    else:
        data = state_result
    if not isinstance(metadata, dict) or not isinstance(data, dict):
        raise InterventionInputError("INVALID_STAGE_02_RESULT")
    if metadata.get("validation") not in (None, "passed", "bypassed_insufficient_evidence"):
        raise InterventionInputError("STAGE_02_NOT_VALID")
    decision = classify_candidates(snapshot)
    expected = {"evidence_snapshot_id": snapshot.snapshot_id, "evidence_policy_version": snapshot.policy.version,
                "state_policy_version": STATE_POLICY_VERSION, "evidence_sufficiency": snapshot.sufficiency.value}
    if any(data.get(key) != value for key, value in expected.items()) or data.get("requires_teacher_review") is not True:
        raise InterventionInputError("STAGE_02_IDENTITY_OR_POLICY_MISMATCH")
    if any(data.get("trends", {}).get(name) != value["trend"] for name, value in decision.trends.items()) \
            or set(data.get("trends") or {}) != set(decision.trends):
        raise InterventionInputError("STAGE_02_TREND_MISMATCH")
    status = data.get("recommendation_status")
    if status == "INSUFFICIENT_EVIDENCE":
        if decision.allowed or data.get("recommended_state") is not None:
            raise InterventionInputError("STAGE_02_INSUFFICIENCY_INCONSISTENT")
        return {"status": status, "state": None, "decision": decision}
    if status != "COMPLETED":
        raise InterventionInputError("STAGE_02_NOT_COMPLETED")        # INCONSISTENT_INPUT or unknown
    model_fields = ("recommendation_status", "recommended_state", "summary", "justification",
                    "recommendation_factors", "limitations")
    try:
        raw = json.dumps({key: data[key] for key in model_fields}, ensure_ascii=False, allow_nan=False)
    except (KeyError, ValueError, TypeError, RecursionError):
        raise InterventionInputError("INVALID_STAGE_02_RESULT") from None
    checked = parse_state_recommendation(raw, snapshot, stage_one)
    if not checked.ok:
        raise InterventionInputError("STAGE_02_CONTRACT_MISMATCH")
    return {"status": status, "state": data["recommended_state"], "decision": decision}


# ------------------------------------------------------------------ concerns and eligibility ---
@dataclass(frozen=True)
class Concern:
    code: str
    evidence_refs: tuple
    high_severity: bool = False
    indicator: Indicator | None = None


@dataclass(frozen=True)
class ContentChoice:
    content_ref: str
    eligible_for: tuple                    # subset of CONTENT_TYPES
    topic_refs: tuple = ()
    concern_indicators: tuple = ()         # indicator values this content is asserted relevant to AND that have a concern


@dataclass(frozen=True)
class InterventionDecision:
    mode: str                              # BYPASS_LIMITED_EVIDENCE | MODEL | NO_CONCERN
    allowed: tuple
    blocked: dict                          # type -> tuple(reason codes)
    concerns: tuple
    type_refs: dict                        # type -> tuple(evidence ids that justify it)
    priority_ceiling: dict                 # type -> Priority
    content_choices: dict                  # type -> tuple(ContentChoice)
    topic_weaknesses: tuple                # (topic evidence id, topic_ref)
    limitations: tuple
    sufficiency: str
    state: str | None

    def to_dict(self):
        return {
            "intervention_policy_version": INTERVENTION_POLICY_VERSION, "evidence_sufficiency": self.sufficiency,
            "recommended_state_context": self.state, "planning_mode": self.mode,
            "allowed_intervention_types": [t.value for t in self.allowed],
            "blocked_intervention_types": {t.value: list(codes) for t, codes in self.blocked.items()},
            "verified_concerns": [{"code": c.code, "evidence_refs": list(c.evidence_refs),
                                   "high_severity": c.high_severity} for c in self.concerns],
            "supporting_evidence_by_type": {t.value: list(refs) for t, refs in self.type_refs.items()},
            "priority_ceiling_by_type": {t.value: p.value for t, p in self.priority_ceiling.items()},
            "eligible_content": {t.value: [{"content_ref": c.content_ref, "topic_refs": list(c.topic_refs)}
                                           for c in choices] for t, choices in self.content_choices.items()},
            "verified_topic_weaknesses": [ref for _, ref in self.topic_weaknesses],
            "limitations": list(self.limitations),
        }


def _low(ev):
    return ev.eligibility == Eligibility.ELIGIBLE and ev.performance_level == PerformanceLevel.LOW


def validate_context(snapshot, context, policy=DEFAULT_INTERVENTION_POLICY):
    if not isinstance(context, InterventionContext) or policy != DEFAULT_INTERVENTION_POLICY:
        raise InterventionInputError("INVALID_INTERVENTION_CONTEXT")
    if context.autonomy_mode not in AUTONOMY_MODES:
        raise InterventionInputError("INVALID_AUTONOMY_CONTEXT")
    if not isinstance(context.catalog, tuple) or not isinstance(context.history, tuple):
        raise InterventionInputError("INVALID_INTERVENTION_CONTEXT")
    seen = set()
    for item in context.catalog:
        if (not isinstance(item, ContentOption) or not isinstance(item.content_ref, str) or not item.content_ref.strip()
                or item.content_ref in seen):
            raise InterventionInputError("INVALID_CONTENT_CATALOG")
        seen.add(item.content_ref)
        if item.scope != snapshot.context.scope:
            raise InterventionInputError("CONTENT_SCOPE_MISMATCH")      # cross-enrollment / cross-tenant
        if not all(isinstance(i, Indicator) for i in item.relevant_indicators):
            raise InterventionInputError("INVALID_CONTENT_CATALOG")
    for item in context.history:
        if (not isinstance(item, HistoryItem) or item.scope != snapshot.context.scope
                or item.intervention_type not in tuple(InterventionType)
                or not isinstance(item.source_ref, str) or not item.source_ref.strip()
                or not isinstance(item.proposed_at, datetime) or item.proposed_at.tzinfo is None
                or item.proposed_at > snapshot.reference_time):
            raise InterventionInputError("INVALID_INTERVENTION_HISTORY")


def _recent(context, snapshot, policy, kind):
    cutoff = snapshot.reference_time - timedelta(weeks=policy.duplicate_window_weeks)
    return [h for h in context.history if h.intervention_type == kind and h.proposed_at >= cutoff]


def verified_topic_weaknesses(snapshot):
    return tuple((t.evidence_id, t.topic_ref) for t in snapshot.topics
                 if t.eligibility == Eligibility.ELIGIBLE and t.signal == "WEAKNESS")


def plan_interventions(snapshot, stage_one, state_result, context, policy=DEFAULT_INTERVENTION_POLICY):
    """Full upstream validation + deterministic eligibility. Raises InterventionInputError (safe codes)."""
    try:
        validate_snapshot(snapshot)
        validate_stage_one(snapshot, stage_one)
    except StateInputError as exc:
        raise InterventionInputError(str(exc)) from None
    validate_context(snapshot, context, policy)
    upstream = validate_stage_two(snapshot, stage_one, state_result)
    state = upstream["state"]
    limitations = list(upstream["decision"].limitations)
    gaps = tuple(i for i in snapshot.indicators if i.eligibility != Eligibility.ELIGIBLE)
    gap_refs = tuple(i.evidence_id for i in gaps if i.evidence_id)
    blocked, type_refs, ceiling, choices = {}, {}, {}, {}
    if snapshot.sufficiency in (Sufficiency.LOW, Sufficiency.INSUFFICIENT):
        # Deterministic limited-evidence outcome: no strongly personalised proposal, no provider call.
        concern = Concern("EVIDENCE_GAP", gap_refs)
        for kind in InterventionType:
            if kind not in LIMITED_SCOPE:
                blocked[kind] = ("LIMITED_EVIDENCE_SCOPE",)
        type_refs[InterventionType.COLLECT_MORE_EVIDENCE] = gap_refs
        ceiling[InterventionType.COLLECT_MORE_EVIDENCE] = Priority.MEDIUM
        recent = _recent(context, snapshot, policy, InterventionType.COLLECT_MORE_EVIDENCE)
        allowed = () if recent else LIMITED_SCOPE
        if recent:
            blocked[InterventionType.COLLECT_MORE_EVIDENCE] = ("RECENTLY_PROPOSED",)
            limitations.append("ALL_ELIGIBLE_INTERVENTIONS_RECENTLY_PROPOSED")
        return InterventionDecision("BYPASS_LIMITED_EVIDENCE", allowed, blocked, (concern,), type_refs, ceiling, {},
                                    (), tuple(dict.fromkeys(limitations)), snapshot.sufficiency.value, state)

    concerns, by_type = [], {kind: [] for kind in InterventionType}
    topic_weak = verified_topic_weaknesses(snapshot)
    risk = bool(upstream["decision"].risk_paths)
    for indicator in ACADEMIC_INDICATORS:
        ev = snapshot.indicator(indicator)
        if not _low(ev):
            continue
        problems = verified_problems(snapshot, indicator) & PROBLEMS
        refs = [ev.evidence_id]
        trend = next(t for t in snapshot.trends if t.indicator == indicator)
        deteriorating = (trend.trend == Trend.SIGNIFICANTLY_DECLINING and trend.eligibility == Eligibility.ELIGIBLE
                         and trend.evidence_id is not None and not trend.reason and trend.comparison_period is not None)
        if problems:
            refs.append(next(p for p in snapshot.persistence if p.indicator == indicator).evidence_id)
        if deteriorating:
            refs.append(trend.evidence_id)
        high = bool(problems) or deteriorating or risk
        concerns.append(Concern("ACADEMIC_WEAKNESS", tuple(refs), high, indicator))
        for kind in (InterventionType.TARGETED_QUIZ, InterventionType.VIDEO_REVISION):
            by_type[kind].append(Concern("ACADEMIC_WEAKNESS", tuple(refs), high, indicator))
        if indicator in context.assessment_review_available:
            by_type[InterventionType.REVIEW_ASSESSMENT_ERRORS].append(concerns[-1])
        by_type[InterventionType.TEACHER_REVIEW].append(concerns[-1])
    for indicator, kind, code in ((Indicator.ATTENDANCE, InterventionType.ATTENDANCE_FOLLOW_UP, "ATTENDANCE_CONCERN"),
                                  (Indicator.RECITATION, InterventionType.RECITATION_FOLLOW_UP, "RECITATION_CONCERN")):
        ev = snapshot.indicator(indicator)
        if _low(ev):
            refs = [ev.evidence_id]
            problems = verified_problems(snapshot, indicator) & PROBLEMS
            if problems:
                refs.append(next(p for p in snapshot.persistence if p.indicator == indicator).evidence_id)
            concern = Concern(code, tuple(refs), bool(problems), indicator)
            concerns.append(concern)
            by_type[kind].append(concern)
    video = snapshot.indicator(Indicator.VIDEO_COMPLETION)
    if _low(video):
        concern = Concern("VIDEO_COMPLETION_CONCERN", (video.evidence_id,), False, Indicator.VIDEO_COMPLETION)
        concerns.append(concern)
        by_type[InterventionType.VIDEO_REVISION].append(concern)
    if snapshot.conflict.status == ConflictStatus.DETECTED and snapshot.conflict.evidence_ids:
        concern = Concern("UNRESOLVED_ACADEMIC_CONFLICT", tuple(snapshot.conflict.evidence_ids), False)
        concerns.append(concern)
        by_type[InterventionType.TEACHER_REVIEW].append(concern)
    if state in (EducationalState.NEEDS_FOLLOW_UP, EducationalState.AT_RISK) and concerns and risk:
        refs = tuple(dict.fromkeys(r for p in upstream["decision"].risk_paths for r in p.evidence_refs))
        concern = Concern("VERIFIED_ACADEMIC_RISK_PATH", refs, True)
        concerns.append(concern)
        by_type[InterventionType.TEACHER_REVIEW].append(concern)
    if snapshot.conflict.status in (ConflictStatus.UNKNOWN, ConflictStatus.NOT_COMPARABLE) or (
            snapshot.sufficiency == Sufficiency.MODERATE and gaps):
        concern = Concern("EVIDENCE_GAP", gap_refs)
        concerns.append(concern)
        by_type[InterventionType.COLLECT_MORE_EVIDENCE].append(concern)

    # Content eligibility: authorized + backend-eligible + a backend-asserted relation to a verified concern.
    for kind in CONTENT_TYPES:
        flag = "quiz_eligible" if kind == InterventionType.TARGETED_QUIZ else "video_eligible"
        related = {c.indicator for c in by_type[kind] if c.indicator is not None}
        recent_refs = {r for h in _recent(context, snapshot, policy, kind) for r in h.content_refs}
        options = []
        for item in context.catalog:
            if not (item.published and getattr(item, flag)):
                continue
            if not (set(item.relevant_indicators) & related):
                continue
            if item.content_ref in recent_refs:
                continue
            topics = tuple(sorted(item.topic_refs & {ref for _, ref in topic_weak}))
            shared = tuple(sorted(i.value for i in set(item.relevant_indicators) & related))
            options.append(ContentChoice(item.content_ref, (kind,), topics, shared))
        choices[kind] = tuple(options)
        if not by_type[kind]:
            blocked[kind] = ("NO_VERIFIED_CONCERN",)
        elif not options:
            blocked[kind] = ("NO_RELEVANT_AUTHORIZED_CONTENT",)
    for kind in InterventionType:
        if kind in CONTENT_TYPES:
            continue
        if not by_type[kind]:
            blocked[kind] = ("NO_VERIFIED_CONCERN" if kind != InterventionType.REVIEW_ASSESSMENT_ERRORS
                             or not any(by_type[InterventionType.TARGETED_QUIZ]) else "ASSESSMENT_REVIEW_UNAVAILABLE",)
        elif _recent(context, snapshot, policy, kind):
            blocked[kind] = ("RECENTLY_PROPOSED",)
    allowed = tuple(kind for kind in InterventionType if kind not in blocked)
    for kind in allowed:
        type_refs[kind] = tuple(dict.fromkeys(r for c in by_type[kind] for r in c.evidence_refs))
        ceiling[kind] = Priority.HIGH if any(c.high_severity for c in by_type[kind]) else Priority.MEDIUM
    if not snapshot.topics:
        limitations.append("TOPIC_EVIDENCE_NOT_AVAILABLE")
    if any("RECENTLY_PROPOSED" in codes for codes in blocked.values()):
        limitations.append("SOME_INTERVENTIONS_SUPPRESSED_BY_HISTORY")
        if not allowed:
            limitations.append("ALL_ELIGIBLE_INTERVENTIONS_RECENTLY_PROPOSED")
    mode = "MODEL" if allowed else "NO_CONCERN"
    return InterventionDecision(mode, allowed, blocked, tuple(concerns), type_refs, ceiling, choices, topic_weak,
                                tuple(dict.fromkeys(limitations)), snapshot.sufficiency.value, state)
