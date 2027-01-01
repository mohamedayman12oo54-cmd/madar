"""Isolated Stage 02 LLM contract. The six-field supplied schema is authoritative.

Backend envelope metadata is deliberately NOT part of this schema. Reuses Stage 01's
restricted schema validator, strict JSON hooks, evidence index and validation. Reference
and categorical checks are deterministic; natural-language checks are only heuristics.
"""
import json
import re
from dataclasses import dataclass, field

from .evidence_analysis import EvidenceAnalysisResult
from .evidence_analysis_contract import (
    FINDING_CATEGORIES, MIN_ARABIC_SHARE, SCHEMA_VERSION as STAGE_ONE_SCHEMA_VERSION, _no_duplicate_keys, _reject_constant,
    _strip_format_chars, _IMPROVE, _DECLINE, _STABLE, _PERSISTENT_WORDS,
    _RECURRING_WORDS, check_schema_supported, numbers_in_text, parse_evidence_analysis, temporal_claim_words,
    validate_against_schema,
)
from .evidence_policy import ACADEMIC_INDICATORS, ConflictStatus, Eligibility, PerformanceLevel, Persistence, Trend
from .evidence_snapshot import KIND_INDICATOR, KIND_PERSISTENCE, KIND_TREND
from .evidence_state_policy import (
    NEGATIVE, POSITIVE, PROBLEMS, EducationalState, StateInputError, classify_candidates, validate_snapshot,
)
from .quiz_contract import normalize_text, script_shares

SCHEMA_VERSION = "madar-state-recommendation-model-output/1.0.0"
ENVELOPE_VERSION = "madar-state-recommendation-result/1.0.0"

# Exact logical JSON supplied with MADAR-ISMA-S02 (formatting normalized only).
OUTPUT_JSON_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["recommendation_status", "recommended_state", "summary", "justification",
                 "recommendation_factors", "limitations"],
    "properties": {
        "recommendation_status": {"type": "string", "enum": ["COMPLETED", "INCONSISTENT_INPUT"]},
        "recommended_state": {"enum": ["GOOD", "NEEDS_FOLLOW_UP", "AT_RISK", None]},
        "summary": {"type": "string", "minLength": 1},
        "justification": {"type": "string", "minLength": 1},
        "recommendation_factors": {
            "type": "array", "items": {
                "type": "object", "additionalProperties": False,
                "required": ["factor_type", "description", "evidence_refs", "finding_refs"],
                "properties": {
                    "factor_type": {"enum": ["ACADEMIC_STRENGTH", "ACADEMIC_WEAKNESS", "ENGAGEMENT_STRENGTH",
                        "ENGAGEMENT_CONCERN", "POSITIVE_TREND", "NEGATIVE_TREND", "PERSISTENT_PROBLEM",
                        "RESOLVING_PROBLEM", "EVIDENCE_CONFLICT"]},
                    "description": {"type": "string", "minLength": 1},
                    "evidence_refs": {"type": "array", "minItems": 1, "uniqueItems": True,
                                      "items": {"type": "string", "minLength": 1}},
                    "finding_refs": {"type": "array", "uniqueItems": True, "items": {"type": "string"}},
                },
            },
        },
        "limitations": {"type": "array", "items": {"type": "string", "minLength": 1}},
    },
}
check_schema_supported(OUTPUT_JSON_SCHEMA)


def validate_stage_one(snapshot, analysis):
    """Revalidate even an EvidenceAnalysisResult: its dictionary is mutable. Never mutate it.

    This proves identity/version and contract consistency, not authenticity of a manually
    constructed result. Trusted callers must preserve the snapshot/Stage 01 association.
    """
    validate_snapshot(snapshot)
    if isinstance(analysis, EvidenceAnalysisResult):
        if not isinstance(analysis.metadata, dict):
            raise StateInputError("INVALID_STAGE_01_METADATA")
        expected = {"evidence_snapshot_id": snapshot.snapshot_id, "policy_version": snapshot.policy.version,
                    "schema_version": STAGE_ONE_SCHEMA_VERSION, "validation": "passed"}
        if any(key in analysis.metadata and analysis.metadata[key] != value for key, value in expected.items()):
            raise StateInputError("STAGE_01_METADATA_MISMATCH")
    data = analysis.result if isinstance(analysis, EvidenceAnalysisResult) else analysis
    if not isinstance(data, dict):
        raise StateInputError("INVALID_STAGE_01_RESULT")
    try:
        raw = json.dumps(data, ensure_ascii=False, allow_nan=False)
    except (ValueError, TypeError, RecursionError):
        raise StateInputError("INVALID_STAGE_01_RESULT") from None
    checked = parse_evidence_analysis(raw, snapshot)
    if not checked.ok:
        raise StateInputError("STAGE_01_SNAPSHOT_OR_CONTRACT_MISMATCH")
    return checked.result


@dataclass
class StateValidation:
    result: dict | None = None
    errors: list = field(default_factory=list)

    @property
    def ok(self):
        return self.result is not None and not self.errors


def factor_supported(kind, cited, snapshot):
    metrics = [e for e in cited if e.kind == KIND_INDICATOR]
    academic = [e for e in metrics if e.indicator in ACADEMIC_INDICATORS]
    engagement = [e for e in metrics if e.indicator not in ACADEMIC_INDICATORS]
    trends = {e.trend for e in cited if e.kind == KIND_TREND}
    persistence = set().union(*(e.persistence_set for e in cited if e.kind == KIND_PERSISTENCE))
    return {
        "ACADEMIC_STRENGTH": any(e.level == PerformanceLevel.HIGH for e in academic),
        "ACADEMIC_WEAKNESS": any(e.level == PerformanceLevel.LOW for e in academic),
        "ENGAGEMENT_STRENGTH": any(e.level == PerformanceLevel.HIGH for e in engagement),
        "ENGAGEMENT_CONCERN": any(e.level == PerformanceLevel.LOW for e in engagement),
        "POSITIVE_TREND": bool(trends & POSITIVE),
        "NEGATIVE_TREND": bool(trends & NEGATIVE),
        "PERSISTENT_PROBLEM": Persistence.PERSISTENT in persistence,
        "RESOLVING_PROBLEM": Persistence.RESOLVING in persistence,
        "EVIDENCE_CONFLICT": (snapshot.conflict.status == ConflictStatus.DETECTED
                              and bool(snapshot.conflict.evidence_ids)
                              and set(snapshot.conflict.evidence_ids) <= {e.evidence_id for e in cited}),
    }[kind]


_FINDING_CATEGORIES = {
    "ACADEMIC_STRENGTH": {"ACADEMIC_PERFORMANCE"}, "ACADEMIC_WEAKNESS": {"ACADEMIC_PERFORMANCE"},
    "ENGAGEMENT_STRENGTH": {"ENGAGEMENT", "STUDY_COMMITMENT"},
    "ENGAGEMENT_CONCERN": {"ENGAGEMENT", "STUDY_COMMITMENT"},
    "POSITIVE_TREND": {"TEMPORAL_CHANGE"}, "NEGATIVE_TREND": {"TEMPORAL_CHANGE"},
    "PERSISTENT_PROBLEM": {"PROBLEM_PERSISTENCE"}, "RESOLVING_PROBLEM": {"PROBLEM_PERSISTENCE"},
}


def _finding_supports(kind, bucket, finding):
    if kind == "EVIDENCE_CONFLICT":
        return bucket == "conflicting_indicators"
    if bucket in ("conflicting_indicators", "topic_level_findings"):
        # There is no topic-factor enum. Never turn topic-only findings into aggregate strength/weakness.
        return False
    if finding["category"] not in _FINDING_CATEGORIES[kind]:
        return False
    positive = kind in ("ACADEMIC_STRENGTH", "ENGAGEMENT_STRENGTH", "POSITIVE_TREND", "RESOLVING_PROBLEM")
    return bucket != ("weaknesses" if positive else "strengths")


# These deliberately narrow heuristics are NOT semantic guarantees. In particular,
# paraphrases and spelled-out numbers evade lexical matching; negations can false-positive.
_FORBIDDEN = re.compile(
    r"confidence|intervention plan|create (?:a )?quiz|schedule|execute|"
    r"(?:نسبه|درجه|مستوي) (?:ال)?ثقه|خطه (?:تدخل|علاجيه|اسبوعيه|دراسيه)|"
    r"جدول اسبوعي|برنامج علاجي|(?:انشاء|انشئ|توليد) (?:اختبار|اسئله)|"
    r"(?:عدلت|عدل|تعديل|تغيير|غيرت|تحديث) الحاله الرسميه|"
    r"(?:ارسال|ارسل|تواصل مع) (?:رساله|ولي الامر|الطالب|المعلم)", re.I)


def _check_text(text, label, snapshot, cited, errors):
    plain = _strip_format_chars(text)
    if not plain.strip() or script_shares(plain)[0] < MIN_ARABIC_SHARE:
        errors.append(label + ": ARABIC_TEXT_REQUIRED")
    if _FORBIDDEN.search(normalize_text(plain)) or _FORBIDDEN.search(plain):
        errors.append(label + ": RESPONSIBILITY_BOUNDARY_HEURISTIC")
    allowed_numbers = set(snapshot.global_numbers()).union(*(e.numbers for e in cited))
    if any(n not in allowed_numbers for n in numbers_in_text(plain)):
        errors.append(label + ": UNSUPPORTED_NUMBER_HEURISTIC")
    words = temporal_claim_words(plain)
    trends = {e.trend for e in cited if e.kind == KIND_TREND and e.trend != Trend.UNKNOWN}
    persistence = set().union(*(e.persistence_set for e in cited if e.kind == KIND_PERSISTENCE))
    if words & _IMPROVE and not (trends & POSITIVE or Persistence.RESOLVING in persistence):
        errors.append(label + ": UNSUPPORTED_IMPROVEMENT_HEURISTIC")
    if words & _DECLINE and not trends & NEGATIVE:
        errors.append(label + ": UNSUPPORTED_DECLINE_HEURISTIC")
    if words & _STABLE and Trend.STABLE not in trends:
        errors.append(label + ": UNSUPPORTED_STABILITY_HEURISTIC")
    if words & _PERSISTENT_WORDS and Persistence.PERSISTENT not in persistence:
        errors.append(label + ": UNSUPPORTED_PERSISTENCE_HEURISTIC")
    if words & _RECURRING_WORDS and not persistence & PROBLEMS:
        errors.append(label + ": UNSUPPORTED_RECURRENCE_HEURISTIC")


FACTOR_TYPES = tuple(OUTPUT_JSON_SCHEMA["properties"]["recommendation_factors"]["items"]["properties"]["factor_type"]["enum"])


def supportable_factor_types(snapshot):
    """Factor types the snapshot's ELIGIBLE evidence can support at all (same rule as `factor_supported`)."""
    eligible = [e for e in snapshot.evidence_index().values()
                if e.eligibility == Eligibility.ELIGIBLE and not (e.kind == KIND_TREND and e.trend == Trend.UNKNOWN)]
    return tuple(kind for kind in FACTOR_TYPES if factor_supported(kind, eligible, snapshot))


def _check_grounding(data, snapshot, decision, errors):
    """Stage 05-A hardening (STATE_RECOMMENDATION.md, "Recommendation grounding"). Not a schema change: the supplied
    schema still permits an empty array, which is required for snapshots whose eligible evidence supports NO factor type
    (e.g. only MODERATE levels and no determined trend) — there is no factor type for MODERATE performance.
    * A COMPLETED recommendation must carry at least one factor whenever any factor type is supportable.
    * AT_RISK must carry a factor citing evidence of a verified academic risk path."""
    factors = data["recommendation_factors"]
    if not factors and supportable_factor_types(snapshot):
        errors.append("COMPLETED_REQUIRES_RECOMMENDATION_FACTOR")
    if data["recommended_state"] == EducationalState.AT_RISK and decision.risk_paths:
        risk_refs = {ref for path in decision.risk_paths for ref in path.evidence_refs}
        if not any(set(f["evidence_refs"]) & risk_refs for f in factors):
            errors.append("AT_RISK_REQUIRES_RISK_PATH_FACTOR")


def parse_state_recommendation(raw, snapshot, analysis):
    """Strict JSON only (including duplicate-key rejection). Invalid results never escape.

    All eligibility decisions are recomputed here; arbitrary caller-supplied candidate
    lists are never authoritative. INCONSISTENT_INPUT is valid only with a null state.
    """
    out = StateValidation()
    try:
        stage_one = validate_stage_one(snapshot, analysis)
    except StateInputError as exc:
        out.errors.append(str(exc))
        return out
    decision = classify_candidates(snapshot)
    if not decision.allowed:
        out.errors.append("INSUFFICIENT_EVIDENCE_FOR_STATE")
        return out
    if not isinstance(raw, str):
        out.errors.append("INVALID_JSON")
        return out
    try:
        data = json.loads(raw, object_pairs_hook=_no_duplicate_keys, parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        out.errors.append("INVALID_JSON")
        return out
    validate_against_schema(data, OUTPUT_JSON_SCHEMA, "$", out.errors, root=OUTPUT_JSON_SCHEMA)
    if out.errors:
        return out
    state = data["recommended_state"]
    if data["recommendation_status"] == "COMPLETED":
        if state not in decision.allowed:
            out.errors.append("STATE_NOT_ALLOWED")
        if state == EducationalState.AT_RISK and not decision.risk_paths:
            out.errors.append("ACADEMIC_RISK_NOT_VERIFIED")
    elif state is not None:
        out.errors.append("INCONSISTENT_INPUT_REQUIRES_NULL_STATE")
    index = snapshot.evidence_index()
    findings = {f["finding_id"]: (bucket, f) for bucket in FINDING_CATEGORIES for f in stage_one[bucket]}
    all_cited = [e for e in index.values() if e.eligibility == Eligibility.ELIGIBLE]
    for name in ("summary", "justification"):
        _check_text(data[name], name, snapshot, all_cited, out.errors)
    for n, text in enumerate(data["limitations"]):
        _check_text(text, f"limitations[{n}]", snapshot, all_cited, out.errors)
    for n, factor in enumerate(data["recommendation_factors"]):
        label = f"recommendation_factors[{n}]"
        refs = factor["evidence_refs"]
        if any(ref not in index for ref in refs):
            out.errors.append(label + ": UNKNOWN_EVIDENCE_REFERENCE")
            continue
        cited = [index[ref] for ref in refs]
        if any(e.eligibility != Eligibility.ELIGIBLE or (e.kind == KIND_TREND and e.trend == Trend.UNKNOWN)
               for e in cited):
            out.errors.append(label + ": INELIGIBLE_EVIDENCE")
        kind = factor["factor_type"]
        if not factor_supported(kind, cited, snapshot):
            out.errors.append(label + ": FACTOR_NOT_SUPPORTED")
        for ref in factor["finding_refs"]:
            if ref not in findings:
                out.errors.append(label + ": UNKNOWN_FINDING_REFERENCE")
                continue
            bucket, finding = findings[ref]
            if not set(finding["evidence_refs"]) <= set(refs):
                out.errors.append(label + ": FINDING_EVIDENCE_NOT_CITED")
            if not _finding_supports(kind, bucket, finding):
                out.errors.append(label + ": FINDING_FACTOR_MISMATCH")
            finding_items = [index[r] for r in finding["evidence_refs"]]
            if not factor_supported(kind, finding_items, snapshot):
                out.errors.append(label + ": FINDING_DOES_NOT_SUPPORT_FACTOR")
        _check_text(factor["description"], label, snapshot, cited, out.errors)
    if data["recommendation_status"] == "COMPLETED":
        _check_grounding(data, snapshot, decision, out.errors)
    if not out.errors:
        out.result = data
    out.errors = out.errors[:12]
    return out
