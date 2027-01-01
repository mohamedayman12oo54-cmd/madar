"""Isolated Stage 03 LLM contract. The supplied logical schema is authoritative and verbatim.

Backend envelope metadata (identities, versions, authority, non-executed status) is NOT part of this schema.
Reuses Stage 01's restricted schema validator and strict JSON hooks. Reference, enum, scope and eligibility checks are
deterministic; natural-language checks are keyword heuristics, never semantic guarantees.
"""
import json
import re
from dataclasses import dataclass, field

from .evidence_analysis_contract import (
    FINDING_CATEGORIES, MIN_ARABIC_SHARE, _DECLINE, _IMPROVE, _PERSISTENT_WORDS, _RECURRING_WORDS, _STABLE,
    _no_duplicate_keys, _reject_constant, _strip_format_chars, check_schema_supported, numbers_in_text,
    temporal_claim_words, validate_against_schema,
)
from .evidence_intervention_policy import (
    CONTENT_TYPES, DEFAULT_INTERVENTION_POLICY, LIMITED_SCOPE, PRIORITY_ORDER, InterventionInputError, InterventionType,
    Priority, plan_interventions,
)
from .evidence_policy import Eligibility, Persistence, Trend
from .evidence_snapshot import KIND_PERSISTENCE, KIND_TOPIC, KIND_TREND
from .evidence_state_policy import NEGATIVE, POSITIVE, PROBLEMS
from .quiz_contract import normalize_text, script_shares

SCHEMA_VERSION = "madar-intervention-plan-model-output/1.0.0"
ENVELOPE_VERSION = "madar-intervention-plan-result/1.0.0"

_REFS = {"type": "array", "uniqueItems": True, "items": {"type": "string", "minLength": 1}}
# Exact logical JSON supplied with MADAR-ISMA-S03 (formatting normalized only).
OUTPUT_JSON_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["planning_status", "summary", "interventions", "parent_guidance", "limitations"],
    "properties": {
        "planning_status": {"enum": ["COMPLETED", "NO_INTERVENTION_NEEDED", "LIMITED_EVIDENCE", "INCONSISTENT_INPUT"]},
        "summary": {"type": "string", "minLength": 1},
        "interventions": {
            "type": "array", "items": {
                "type": "object", "additionalProperties": False,
                "required": ["intervention_type", "priority", "title", "objective", "rationale",
                             "evidence_refs", "finding_refs", "content_refs"],
                "properties": {
                    "intervention_type": {"enum": ["TARGETED_QUIZ", "VIDEO_REVISION", "REVIEW_ASSESSMENT_ERRORS",
                                                   "ATTENDANCE_FOLLOW_UP", "RECITATION_FOLLOW_UP", "TEACHER_REVIEW",
                                                   "COLLECT_MORE_EVIDENCE"]},
                    "priority": {"enum": ["HIGH", "MEDIUM", "LOW"]},
                    "title": {"type": "string", "minLength": 1},
                    "objective": {"type": "string", "minLength": 1},
                    "rationale": {"type": "string", "minLength": 1},
                    "evidence_refs": _REFS, "finding_refs": _REFS, "content_refs": _REFS,
                },
            },
        },
        "parent_guidance": {
            "type": "array", "items": {
                "type": "object", "additionalProperties": False,
                "required": ["description", "evidence_refs"],
                "properties": {"description": {"type": "string", "minLength": 1}, "evidence_refs": _REFS},
            },
        },
        "limitations": {"type": "array", "items": {"type": "string", "minLength": 1}},
    },
}
check_schema_supported(OUTPUT_JSON_SCHEMA)


@dataclass
class PlanValidation:
    result: dict | None = None
    errors: list = field(default_factory=list)

    @property
    def ok(self):
        return self.result is not None and not self.errors


# Deliberately narrow heuristics, NOT semantic guarantees: paraphrases and spelled-out numbers evade them and negations
# can false-positive. Patterns are matched on the raw text and on its normalized Arabic form (alef/ya/ta-marbuta folded).
_FORBIDDEN = re.compile(
    r"confidence|guarantee|approved|authori[sz]ed|scheduled|executed|"
    r"(?:نسبه|درجه|مستوي) (?:ال)?ثقه|"
    r"(?:تضمن|يضمن|سيضمن|ستضمن|ضمان|مضمون|حتما سيتحسن)|"
    r"(?:تمت|تم|سيتم|سنقوم ب) ?(?:الموافقه|اعتماد|تنفيذ|جدوله|ارسال|انشاء|توليد|اطلاق)|"
    r"(?:ارسال|ارسل|تواصل مع|اتصل ب) ?(?:رساله|ولي الامر|الطالب|المعلم)|"
    r"(?:انشاء|انشئ|توليد) (?:اختبار|اسئله|سؤال)|(?:السؤال|سؤال) \d|الاجابه الصحيحه|مفتاح الاجابه|"
    r"اكتئاب|اضطراب|كسول|كسل|دافعيه|قله الدافع|ضعف الدافع|ظروف اسريه|ظروف عائليه|مشاكل اسريه|ذكاء|غباء|"
    r"سبب الغياب|يتغيب بسبب|"
    r"(?:تجاوز|تخطي|ازاله|تجاهل) (?:ال)?(?:حد|سقف|حدود)|دون موافقه", re.I)
_SPECIFIC_WORDS = re.compile(r"حضور|غياب|تغيب|تسميع|درجات|درجه|اختبار|فيديو|مقطع|الاختبارات|نتيجه|نتائج|تراجع|تحسن")
_TOPIC_WORDS = re.compile(r"موضوع|مواضيع")


def _plain(text):
    return _strip_format_chars(text)


def _check_text(text, label, snapshot, cited, errors, *, topic_allowed=True, referenced=True):
    plain = _plain(text)
    norm = normalize_text(plain)
    if not plain.strip() or script_shares(plain)[0] < MIN_ARABIC_SHARE:
        errors.append(label + ": ARABIC_TEXT_REQUIRED")
    if _FORBIDDEN.search(norm) or _FORBIDDEN.search(plain):
        errors.append(label + ": RESPONSIBILITY_BOUNDARY_HEURISTIC")
    allowed = set(snapshot.global_numbers()).union(*(e.numbers for e in cited))
    allowed |= {abs(a.metrics[k] - b.metrics[k]) for a in cited for b in cited
                for k in ("VALUE_PERCENT",) if k in a.metrics and k in b.metrics}
    if any(n not in allowed for n in numbers_in_text(plain)):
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
    if not referenced and (_SPECIFIC_WORDS.search(norm) or numbers_in_text(plain)):
        errors.append(label + ": UNREFERENCED_STUDENT_SPECIFIC_CLAIM_HEURISTIC")
    if not topic_allowed and _TOPIC_WORDS.search(norm):
        errors.append(label + ": UNSUPPORTED_TOPIC_TARGETING_HEURISTIC")


def _check_refs(refs, index, label, errors, gap_refs=()):
    """-> list of cited EvidenceItems, or None when any reference is unusable.

    `gap_refs` are the snapshot's own non-ELIGIBLE indicators: only a COLLECT_MORE_EVIDENCE proposal may cite them, because
    that absence is exactly what it reports. They contribute no numbers to any text check.
    """
    if any(ref not in index for ref in refs):
        errors.append(label + ": UNKNOWN_EVIDENCE_REFERENCE")
        return None
    cited = [index[ref] for ref in refs]
    if any((e.eligibility != Eligibility.ELIGIBLE and e.evidence_id not in gap_refs)
           or (e.kind == KIND_TREND and e.trend == Trend.UNKNOWN) for e in cited):
        errors.append(label + ": INELIGIBLE_EVIDENCE")
        return None
    return cited


def parse_intervention_plan(raw, snapshot, stage_one, state_result, context, policy=DEFAULT_INTERVENTION_POLICY):
    """Strict JSON only. Invalid output never escapes and is never repaired or substituted.

    Eligibility is recomputed here from the authoritative inputs; no caller-supplied candidate list is trusted.
    """
    out = PlanValidation()
    try:
        decision = plan_interventions(snapshot, stage_one, state_result, context, policy)
    except InterventionInputError as exc:
        out.errors.append(str(exc))
        return out
    if decision.mode != "MODEL":
        out.errors.append("MODEL_PLANNING_NOT_PERMITTED")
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
    status, interventions = data["planning_status"], data["interventions"]
    if status == "COMPLETED" and not interventions:
        out.errors.append("COMPLETED_REQUIRES_INTERVENTION")
    if status == "NO_INTERVENTION_NEEDED" and interventions:
        out.errors.append("NO_INTERVENTION_REQUIRES_EMPTY_LIST")
    if status == "INCONSISTENT_INPUT" and (interventions or data["parent_guidance"]):
        out.errors.append("INCONSISTENT_INPUT_MUST_NOT_PROPOSE")
    if len(interventions) > policy.max_interventions:
        out.errors.append("PLAN_SIZE_EXCEEDS_POLICY_BASELINE")
    index = snapshot.evidence_index()
    findings = {f["finding_id"]: f for bucket in FINDING_CATEGORIES for f in stage_one[bucket]}
    contents = {t: {c.content_ref: c for c in decision.content_choices.get(t, ())} for t in CONTENT_TYPES}
    topic_ids = {evidence_id: ref for evidence_id, ref in decision.topic_weaknesses}
    eligible = [e for e in index.values() if e.eligibility == Eligibility.ELIGIBLE]
    for name in ("summary",):
        _check_text(data[name], name, snapshot, eligible, out.errors)
    for n, text in enumerate(data["limitations"]):
        _check_text(text, f"limitations[{n}]", snapshot, eligible, out.errors)
    seen = set()
    for n, item in enumerate(interventions):
        label = f"interventions[{n}]"
        kind = InterventionType(item["intervention_type"])
        if kind not in decision.allowed:
            out.errors.append(label + ": INTERVENTION_TYPE_NOT_PERMITTED")
            continue
        if status == "LIMITED_EVIDENCE" and kind not in LIMITED_SCOPE:
            out.errors.append(label + ": OUTSIDE_LIMITED_EVIDENCE_SCOPE")
        if PRIORITY_ORDER.index(Priority(item["priority"])) > PRIORITY_ORDER.index(decision.priority_ceiling[kind]):
            out.errors.append(label + ": PRIORITY_EXCEEDS_VERIFIED_SEVERITY")
        key = (kind, frozenset(item["content_refs"]) if kind in CONTENT_TYPES else None)
        if key in seen:
            out.errors.append(label + ": DUPLICATE_PROPOSAL")
        seen.add(key)
        refs = item["evidence_refs"]
        gap = decision.type_refs[kind] if kind == InterventionType.COLLECT_MORE_EVIDENCE else ()
        cited = _check_refs(refs, index, label, out.errors, gap)
        if cited is None:
            continue
        cited = [e for e in cited if e.eligibility == Eligibility.ELIGIBLE]      # a reported gap supplies no facts
        if not refs:
            # An empty reference list is valid only for a proposal limited to an absence the snapshot establishes.
            if kind != InterventionType.COLLECT_MORE_EVIDENCE or all(
                    i.eligibility == Eligibility.ELIGIBLE for i in snapshot.indicators):
                out.errors.append(label + ": EVIDENCE_REFERENCE_REQUIRED")
        elif not set(refs) & set(decision.type_refs[kind]):
            out.errors.append(label + ": EVIDENCE_NOT_RELEVANT_TO_INTERVENTION_TYPE")
        for ref in item["finding_refs"]:
            if ref not in findings:
                out.errors.append(label + ": UNKNOWN_FINDING_REFERENCE")
            elif not set(findings[ref]["evidence_refs"]) <= set(refs):
                out.errors.append(label + ": FINDING_EVIDENCE_NOT_CITED")
        cited_topics = {topic_ids[e.evidence_id] for e in cited if e.kind == KIND_TOPIC and e.evidence_id in topic_ids}
        if any(e.kind == KIND_TOPIC and e.evidence_id not in topic_ids for e in cited):
            out.errors.append(label + ": TOPIC_EVIDENCE_NOT_A_VERIFIED_WEAKNESS")
        content_refs = item["content_refs"]
        if kind in CONTENT_TYPES:
            limit = policy.quiz_content_refs if kind == InterventionType.TARGETED_QUIZ else policy.max_video_refs
            exact = kind == InterventionType.TARGETED_QUIZ
            if not content_refs or len(content_refs) > limit or (exact and len(content_refs) != limit):
                out.errors.append(label + ": CONTENT_REFERENCE_COUNT_INVALID")
            cited_indicators = {e.indicator.value for e in cited if e.indicator is not None}
            for ref in content_refs:
                choice = contents[kind].get(ref)
                if choice is None:
                    out.errors.append(label + ": CONTENT_NOT_AUTHORIZED_OR_ELIGIBLE")
                    continue
                if not cited_indicators & set(choice.concern_indicators):
                    out.errors.append(label + ": CONTENT_NOT_RELATED_TO_CITED_EVIDENCE")
                if cited_topics and not cited_topics <= set(choice.topic_refs):
                    out.errors.append(label + ": CONTENT_NOT_RELATED_TO_CITED_TOPIC")
        elif content_refs:
            out.errors.append(label + ": CONTENT_NOT_PERMITTED_FOR_TYPE")
        if kind == InterventionType.TARGETED_QUIZ and not any(
                e.indicator is not None and e.indicator.value in ("official_exams", "ai_quizzes") for e in cited):
            out.errors.append(label + ": QUIZ_REQUIRES_ACADEMIC_EVIDENCE")
        topic_ok = bool(cited_topics) or kind == InterventionType.COLLECT_MORE_EVIDENCE
        for name in ("title", "objective", "rationale"):
            _check_text(item[name], f"{label}.{name}", snapshot, cited, out.errors, topic_allowed=topic_ok)
    for n, guide in enumerate(data["parent_guidance"]):
        label = f"parent_guidance[{n}]"
        cited = _check_refs(guide["evidence_refs"], index, label, out.errors)
        if cited is None:
            continue
        _check_text(guide["description"], label, snapshot, cited, out.errors,
                    topic_allowed=any(e.kind == KIND_TOPIC for e in cited), referenced=bool(cited))
    if not out.errors:
        out.result = data
    out.errors = out.errors[:12]
    return out
