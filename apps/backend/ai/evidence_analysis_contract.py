"""
The Educational Evidence Analysis (Stage 01) OUTPUT CONTRACT: the AUTHORITATIVE JSON Schema (supplied as the original
Stage 01 output contract, stored below verbatim) and the deterministic validation applied to whatever the model
returns. No prompt text and no provider calls live here — the prompt is ai/evidence_analysis_prompt.py, orchestration is
ai/evidence_analysis.py.

WHAT THIS PROVIDES — and what it does not
Everything checkable by code is checked here: JSON validity, schema (types, enums, required keys, patterns, no extra
keys), identifier matching, reference existence, eligibility constraints, consistency of a finding's category with the
metrics it cites, consistency of strengths/weaknesses with the backend performance levels, temporal and persistence
claims against the backend classifications, limitation types against the snapshot, and the status/sufficiency mapping.
A passing result means the output is STRUCTURALLY CONSISTENT WITH THE SNAPSHOT. It does NOT mean it is semantically
grounded: a valid evidence reference does not prove the sentence is true of that evidence; a matching number does not
prove it was attributed to the right metric; Arabic quality, tone, fairness and unstated recommendations are semantic
questions for human / model-based evaluation.

The lexical checks below (numbers in prose, change/stability words, persistence words, state/recommendation/confidence
expressions) are SUPPLEMENTARY HEURISTICS, not semantic validation. They can miss things (numbers spelled out in
Arabic words, synonyms, paraphrase) and can reject legitimate text that happens to use a flagged word. They are kept
narrow on purpose; tests cover both wrong acceptance and wrong rejection.

Output that violates the contract is REJECTED, never repaired, and never forwarded to a later stage. The only
tolerance is a single surrounding ```json fence (packaging, the same convention as ai/quiz_contract.py); the production
prompt still asks for raw JSON only.

CONTEXT-AWARE DIRECTION (policy 1.2.0 §2.9): a strength / weakness is judged by WHAT IT CLAIMS, not by a blanket level rule.
A current-performance claim (ACADEMIC_PERFORMANCE / ENGAGEMENT / STUDY_COMMITMENT) needs HIGH (strength) or LOW (weakness) metric
evidence; a TEMPORAL_CHANGE strength needs a verified positive trend and a weakness a verified negative one, whatever the current
level (an improvement to MODERATE is a valid positive finding; a decline that is still HIGH is a valid negative one); a
PROBLEM_PERSISTENCE weakness needs a verified PERSISTENT or RECURRING classification and a strength a verified RESOLVING one. An
UNKNOWN trend never establishes improvement, decline or stability: it may only be cited by a neutral OBSERVATION that explains the
absence of a valid comparison.

INSUFFICIENT evidence (§2.6): strengths, weaknesses, conflicts and topic findings stay empty; `detected_patterns` may carry
narrowly scoped descriptive OBSERVATIONS about LIMITED metrics (the schema has no neutral-observation array, so this is a
documented convention, not a schema feature), each needing relevant limitations, no evaluative wording, no interpretation.

SCHEMA SUPPORT: the validator implements exactly the keywords this schema uses (listed in `SUPPORTED_KEYWORDS`) and
FAILS CLOSED on any other keyword. It is NOT a general JSON Schema Draft 2020-12 implementation and must not be
described as one.
"""
import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass, field
from decimal import Decimal

from .evidence_policy import INDICATOR_CATEGORY, ConflictStatus, Eligibility, Indicator, MetricCategory, PerformanceLevel, Persistence, Sufficiency, Trend
from .evidence_snapshot import (
    INCOMPARABLE_REASONS, KIND_INDICATOR, KIND_PERSISTENCE, KIND_TOPIC, KIND_TREND, EvidenceSnapshot,
)
from .quiz_contract import normalize_text, script_shares

SCHEMA_VERSION = "madar-educational-evidence-analysis-output/original-1.0"

# ------------------------------------------------- authoritative schema ------
# Supplied as the original Stage 01 output contract. Do not edit: reconcile any change with its owner and bump
# SCHEMA_VERSION. (Python's `json` module reads it as-is.)
_AUTHORITATIVE_SCHEMA_JSON = r"""
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "title": "MadarEducationalEvidenceAnalysis",
  "type": "object",
  "additionalProperties": false,
  "required": [
    "evidence_snapshot_id",
    "policy_version",
    "analysis_status",
    "strengths",
    "weaknesses",
    "detected_patterns",
    "conflicting_indicators",
    "topic_level_findings",
    "limitations"
  ],
  "properties": {
    "evidence_snapshot_id": {
      "type": "string",
      "minLength": 1
    },
    "policy_version": {
      "type": "string",
      "minLength": 1
    },
    "analysis_status": {
      "type": "string",
      "enum": [
        "COMPLETED",
        "LIMITED_ANALYSIS",
        "INSUFFICIENT_DATA"
      ]
    },
    "strengths": {
      "type": "array",
      "items": {
        "$ref": "#/$defs/finding"
      }
    },
    "weaknesses": {
      "type": "array",
      "items": {
        "$ref": "#/$defs/finding"
      }
    },
    "detected_patterns": {
      "type": "array",
      "items": {
        "$ref": "#/$defs/finding"
      }
    },
    "conflicting_indicators": {
      "type": "array",
      "items": {
        "$ref": "#/$defs/conflict"
      }
    },
    "topic_level_findings": {
      "type": "array",
      "items": {
        "$ref": "#/$defs/topic_finding"
      }
    },
    "limitations": {
      "type": "array",
      "items": {
        "$ref": "#/$defs/limitation"
      }
    }
  },
  "$defs": {
    "evidence_refs": {
      "type": "array",
      "minItems": 1,
      "uniqueItems": true,
      "items": {
        "type": "string",
        "minLength": 1
      }
    },
    "finding": {
      "type": "object",
      "additionalProperties": false,
      "required": [
        "finding_id",
        "category",
        "claim_type",
        "description",
        "evidence_refs"
      ],
      "properties": {
        "finding_id": {
          "type": "string",
          "pattern": "^F[0-9]{3,}$"
        },
        "category": {
          "enum": [
            "ACADEMIC_PERFORMANCE",
            "ENGAGEMENT",
            "STUDY_COMMITMENT",
            "TEMPORAL_CHANGE",
            "PROBLEM_PERSISTENCE"
          ]
        },
        "claim_type": {
          "enum": [
            "OBSERVATION",
            "INTERPRETATION"
          ]
        },
        "description": {
          "type": "string",
          "minLength": 1
        },
        "evidence_refs": {
          "$ref": "#/$defs/evidence_refs"
        }
      }
    },
    "conflict": {
      "type": "object",
      "additionalProperties": false,
      "required": [
        "finding_id",
        "description",
        "evidence_refs"
      ],
      "properties": {
        "finding_id": {
          "type": "string",
          "pattern": "^F[0-9]{3,}$"
        },
        "description": {
          "type": "string",
          "minLength": 1
        },
        "evidence_refs": {
          "type": "array",
          "minItems": 2,
          "uniqueItems": true,
          "items": {
            "type": "string",
            "minLength": 1
          }
        }
      }
    },
    "topic_finding": {
      "type": "object",
      "additionalProperties": false,
      "required": [
        "finding_id",
        "topic_ref",
        "finding_type",
        "description",
        "evidence_refs"
      ],
      "properties": {
        "finding_id": {
          "type": "string",
          "pattern": "^F[0-9]{3,}$"
        },
        "topic_ref": {
          "type": "string",
          "minLength": 1
        },
        "finding_type": {
          "enum": [
            "STRENGTH",
            "WEAKNESS"
          ]
        },
        "description": {
          "type": "string",
          "minLength": 1
        },
        "evidence_refs": {
          "$ref": "#/$defs/evidence_refs"
        }
      }
    },
    "limitation": {
      "type": "object",
      "additionalProperties": false,
      "required": [
        "type",
        "description",
        "affected_metrics"
      ],
      "properties": {
        "type": {
          "enum": [
            "MISSING_DATA",
            "LIMITED_EVIDENCE",
            "STALE_DATA",
            "INVALID_DATA",
            "MISSING_HISTORY",
            "INCOMPARABLE_PERIODS",
            "MISSING_TOPIC_EVIDENCE",
            "UNRESOLVED_CONFLICT",
            "INSUFFICIENT_EVIDENCE"
          ]
        },
        "description": {
          "type": "string",
          "minLength": 1
        },
        "affected_metrics": {
          "type": "array",
          "uniqueItems": true,
          "items": {
            "enum": [
              "official_exams",
              "ai_quizzes",
              "recitation",
              "attendance",
              "video_completion"
            ]
          }
        }
      }
    }
  }
}
"""
OUTPUT_JSON_SCHEMA = json.loads(_AUTHORITATIVE_SCHEMA_JSON)


def schema_fingerprint(schema=None) -> str:
    """SHA-256 of the canonical (sorted, compact) JSON form: lets tests and the prompt prove they carry THE schema."""
    canonical = json.dumps(schema if schema is not None else OUTPUT_JSON_SCHEMA, sort_keys=True, separators=(",", ":"),
                           ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


COMPLETED, LIMITED_ANALYSIS, INSUFFICIENT_DATA = "COMPLETED", "LIMITED_ANALYSIS", "INSUFFICIENT_DATA"
ANALYSIS_STATUSES = tuple(OUTPUT_JSON_SCHEMA["properties"]["analysis_status"]["enum"])
FINDING_CATEGORIES = ("strengths", "weaknesses", "detected_patterns", "conflicting_indicators", "topic_level_findings")
TOP_LEVEL_FIELDS = tuple(OUTPUT_JSON_SCHEMA["properties"])
LIMITATION_TYPES = tuple(OUTPUT_JSON_SCHEMA["$defs"]["limitation"]["properties"]["type"]["enum"])
CLAIM_TYPES = tuple(OUTPUT_JSON_SCHEMA["$defs"]["finding"]["properties"]["claim_type"]["enum"])

# analysis_status is a function of the backend's overall sufficiency (not a matter of the model's judgement).
REQUIRED_STATUS = {
    Sufficiency.INSUFFICIENT: INSUFFICIENT_DATA, Sufficiency.LOW: LIMITED_ANALYSIS,
    Sufficiency.MODERATE: COMPLETED, Sufficiency.HIGH: COMPLETED,
}

MAX_REPORTED_ERRORS = 12
MIN_ARABIC_SHARE = 0.6

# --------------------------------------------------- minimal schema validator --
SUPPORTED_KEYWORDS = frozenset({
    "$schema", "title", "$defs", "$ref", "type", "enum", "required", "properties", "additionalProperties", "items",
    "minItems", "uniqueItems", "minLength", "pattern"})
_SCHEMA_VALUED = ("properties", "$defs")           # keywords whose value maps NAMES to sub-schemas
_SUPPORTED_TYPES = frozenset({"object", "array", "string", "integer", "number", "boolean", "null"})


class SchemaSupportError(ValueError):
    """The schema uses a keyword or form this validator does not implement. Raised instead of ignoring it."""


def check_schema_supported(schema, path="$"):
    """Walks a schema and raises `SchemaSupportError` for any keyword outside `SUPPORTED_KEYWORDS`: a keyword that is
    silently ignored would silently weaken validation."""
    if not isinstance(schema, dict):
        raise SchemaSupportError(f"{path}: a schema must be an object")
    for key, value in schema.items():
        if key not in SUPPORTED_KEYWORDS:
            raise SchemaSupportError(f"{path}: unsupported keyword {key!r}")
        if key in _SCHEMA_VALUED:
            for name, sub in value.items():
                check_schema_supported(sub, f"{path}.{key}.{name}")
        elif key == "items":
            check_schema_supported(value, f"{path}.items")
        elif key == "additionalProperties" and value is not False:
            raise SchemaSupportError(f"{path}: only additionalProperties:false is supported")
        elif key == "type" and value not in _SUPPORTED_TYPES:
            raise SchemaSupportError(f"{path}: unsupported type {value!r}")
        elif key == "$ref" and not (isinstance(value, str) and value.startswith("#/$defs/")):
            raise SchemaSupportError(f"{path}: only local '#/$defs/<name>' references are supported")


def _is_type(value, name):
    if name == "string":
        return isinstance(value, str)
    if name == "object":
        return isinstance(value, dict)
    if name == "array":
        return isinstance(value, list)
    if name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if name == "boolean":
        return isinstance(value, bool)
    return value is None                              # "null"


def _brief(value):
    return repr(value)[:40]


def _search(pattern, text):
    """ECMA-style `pattern` search. Python's `$` also matches before a trailing newline ("F001\\n"); a JSON Schema `$` does
    not, so a trailing `$` is made strict."""
    if pattern.endswith("$") and not pattern.endswith("\\$"):
        pattern = pattern[:-1] + r"\Z"
    return re.search(pattern, text) is not None


def validate_against_schema(value, schema, path, errs, root=None):
    root = OUTPUT_JSON_SCHEMA if root is None else root
    if "$ref" in schema:
        name = schema["$ref"][len("#/$defs/"):]
        target = root.get("$defs", {}).get(name)
        if target is None:
            errs.append(f"{path}: unresolved schema reference {schema['$ref']}")
            return
        validate_against_schema(value, target, path, errs, root)
    if "enum" in schema:
        if not any(value == option and type(value) is type(option) for option in schema["enum"]):
            errs.append(f"{path}: must be one of {schema['enum']}, got {_brief(value)}")
        return
    expected = schema.get("type")
    if expected is not None and not _is_type(value, expected):
        errs.append(f"{path}: must be of type {expected}, got {type(value).__name__}")
        return
    if expected == "string":
        if len(value) < schema.get("minLength", 0):
            errs.append(f"{path}: must not be empty")
        if "pattern" in schema and not _search(schema["pattern"], value):
            errs.append(f"{path}: does not match the required pattern")
    elif expected == "object":
        props = schema.get("properties", {})
        for key in schema.get("required", ()):
            if key not in value:
                errs.append(f"{path}: missing required field {key!r}")
        if schema.get("additionalProperties") is False:
            for key in value:
                if key not in props:
                    errs.append(f"{path}: unexpected field {key!r}")
        for key, sub in props.items():
            if key in value:
                validate_against_schema(value[key], sub, f"{path}.{key}", errs, root)
    elif expected == "array":
        if len(value) < schema.get("minItems", 0):
            errs.append(f"{path}: needs at least {schema['minItems']} item(s)")
        if schema.get("uniqueItems") and len({json.dumps(v, sort_keys=True) for v in value}) != len(value):
            errs.append(f"{path}: items must be unique")
        if "items" in schema:
            for i, item in enumerate(value):
                validate_against_schema(item, schema["items"], f"{path}[{i}]", errs, root)


check_schema_supported(OUTPUT_JSON_SCHEMA)           # import-time: the authoritative schema uses only what is implemented


# ------------------------------------------------------------- text checks ---
_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٫", "01234567890123456789.")
_NUMBER = re.compile(r"\d+(?:\.\d+)?")

# Heuristic backstops (normalised Arabic: no diacritics, alef/ya/ta-marbuta folded). They catch common ways a Stage-01
# output could drift into Stage 02/03 territory; they cannot catch every phrasing and can flag a legitimate sentence.
_FORBIDDEN_TEXT = re.compile(
    r"at[_ -]?risk|needs[_ -]?follow[_ -]?up|recommend|intervention|confidence"
    r"|معرض للخطر|يحتاج (الي )?متابعه|الحاله (الموصي بها|المقترحه|الرسميه)"
    r"|نوصي|نقترح|ننصح|ينصح|يوصي|يوصى|نوصيك"
    r"|خطه (تدخل|علاجيه|اسبوعيه|دراسيه)|جدول اسبوعي|برنامج علاجي|يجب علي (المعلم|ولي الامر|الطالب)"
    r"|(نسبه|درجه|مستوي) (ال)?ثقه",
    re.I,
)
_PREFIX = re.compile(r"^(?:و|ف)?(?:ب|ل|ك)?(?:ال)?")


def _stems(words):
    return {normalize_text(w) for w in words}


_IMPROVE = _stems(("تحسن", "تحسنت", "يتحسن", "تتحسن", "تحسنا", "تحسنه"))
_DECLINE = _stems(("تراجع", "تراجعت", "يتراجع", "تدهور", "تدهورت", "يتدهور"))
_STABLE = _stems(("استقرار", "مستقر", "مستقره", "ثبات", "ثابته"))
_PERSISTENT_WORDS = _stems(("مستمر", "مستمره", "مزمن", "مزمنه"))
_RECURRING_WORDS = _stems(("متكرر", "متكرره"))
_HIGH_WORDS = _stems(("مرتفع", "مرتفعة", "عالي", "عالية", "ممتاز", "ممتازة", "متميز", "متميزة", "يتميز", "متفوق"))
_LOW_WORDS = _stems(("منخفض", "منخفضة", "ضعيف", "ضعيفة", "متدني", "متدنية", "متدن"))
# Evaluative wording a limited factual observation (INSUFFICIENT evidence) must not use. Heuristic, keyword-based.
_EVALUATIVE_WORDS = _stems(("انتظام", "منتظم", "منتظمة", "التزام", "ملتزم", "ملتزمة", "يتميز", "متميز", "متميزة", "ممتاز", "ممتازة",
                            "متفوق", "مرتفع", "مرتفعة", "عالي", "عالية", "منخفض", "منخفضة", "ضعيف", "ضعيفة", "جيد", "جيدة"))
# Stage 05-B: a clause that only states that temporal evidence is UNAVAILABLE ("لا تتوفر مقارنة تاريخية لتحديد التحسن أو
# التراجع") makes no change / stability / persistence claim. It must contain BOTH an unavailability marker AND a reference
# to historical evidence; "لا يوجد تحسن" (no improvement) or "لم يتراجع" (did not decline) remain claims. Matched on
# normalised text, clause by clause, so "...، لكن الأداء تحسن" is still checked.
_UNAVAILABLE = re.compile(r"(?:^|\s)(?:لا تتوفر|لا يتوفر|لم تتوفر|لم يتوفر|لا توجد|لا يوجد|غير متاح|غير متوفر|عدم توفر"
                          r"|عدم وجود|تعذر|يتعذر|لا يمكن|لا تسمح|لا تتيح|غياب|بدون|دون)")
_HISTORY_REF = re.compile(r"مقارن|تاريخي|سابق|فتره|فترات|استمراري|اتجاه")
_CLAUSE_BREAK = re.compile(r"[.!?؟;؛,،\n]+|\s(?:لكن|ولكن|غير أن|إلا أن|الا ان|بينما|في حين)\s")


def temporal_claim_words(text):
    """`_words(text)` restricted to clauses that ASSERT something: words inside a clause stating that historical
    evidence is unavailable are dropped. Used only by the temporal / persistence keyword checks."""
    out = set()
    for clause in _CLAUSE_BREAK.split(str(text)):
        norm = normalize_text(clause)
        if norm and _UNAVAILABLE.search(norm) and _HISTORY_REF.search(norm):
            continue
        out |= _words(clause)
    return out


_IMPROVING_TRENDS = {Trend.IMPROVING, Trend.SIGNIFICANTLY_IMPROVING}
_DECLINING_TRENDS = {Trend.DECLINING, Trend.SIGNIFICANTLY_DECLINING}


def _words(text):
    """Normalised tokens, each also without its common Arabic clitic prefixes (و/ف + ب/ل/ك + ال), so "والتحسن" is seen
    as "تحسن"."""
    tokens = normalize_text(text).split()
    plain = set(tokens) | {_PREFIX.sub("", t) for t in tokens}
    # accusative tanwin ("مرتفعًا" -> "مرتفعا"): also match the bare form, so an inflected keyword is not missed
    return plain | {t[:-1] for t in plain if len(t) > 3 and t.endswith("ا")}


def numbers_in_text(text):
    """Every numeric literal in `text` (Arabic-Indic digits normalised), as Decimals."""
    return [Decimal(m) for m in _NUMBER.findall(str(text).translate(_ARABIC_DIGITS))]


def _allowed_numbers(snapshot, cited):
    allowed = set(snapshot.global_numbers())
    values = []
    for item in cited:
        allowed |= item.numbers
        if item.kind == KIND_INDICATOR and "VALUE_PERCENT" in item.metrics:
            values.append(item.metrics["VALUE_PERCENT"])
    for a in values:                       # the gap between two cited values is derivable from them
        for b in values:
            allowed.add(abs(a - b))
    return allowed


def _strip_format_chars(text):
    """Invisible format characters (zero-width space / joiners, bidi marks) are removed before any lexical check so that
    "ن​نصح" cannot slip past it."""
    return "".join(ch for ch in str(text) if unicodedata.category(ch) != "Cf")


def _check_text(description, where, snapshot, cited, errs, *, problem_claims=False):
    description = _strip_format_chars(description)
    words = temporal_claim_words(description)
    foreign = sorted({n for n in numbers_in_text(description) if n not in _allowed_numbers(snapshot, cited)})
    if foreign:
        errs.append(f"{where}: description contains number(s) not in the cited evidence: "
                    f"{', '.join(str(n) for n in foreign[:4])}")
    arabic, _latin = script_shares(description)
    if arabic < MIN_ARABIC_SHARE:
        errs.append(f"{where}: description must be written in Arabic (Arabic script is {arabic:.0%} of letters)")
    if _FORBIDDEN_TEXT.search(normalize_text(description)) or _FORBIDDEN_TEXT.search(str(description)):
        errs.append(f"{where}: description contains an educational-state, recommendation, intervention or "
                    "confidence expression, which this stage must not produce")
    trends = {i.trend for i in cited if i.kind == KIND_TREND and i.trend not in (None, Trend.UNKNOWN)}
    claims_change = bool(words & (_IMPROVE | _DECLINE))
    claims_stable = bool(words & _STABLE)
    verified = set().union(*(i.persistence_set for i in cited if i.kind == KIND_PERSISTENCE)) if cited else set()
    only_improvement = claims_change and not claims_stable and not words & _DECLINE
    if (claims_change or claims_stable) and not trends:
        # a verified RESOLVING trajectory (persistence evidence) supports improvement wording even without a trend item
        if not (Persistence.RESOLVING in verified and only_improvement):
            errs.append(f"{where}: description states a change or stability over time but cites no determined "
                        "historical comparison")
    elif trends & _IMPROVING_TRENDS and words & _DECLINE and not trends & _DECLINING_TRENDS:
        errs.append(f"{where}: description states a decline but the cited comparison is an improvement")
    elif trends & _DECLINING_TRENDS and words & _IMPROVE and not trends & _IMPROVING_TRENDS:
        errs.append(f"{where}: description states an improvement but the cited comparison is a decline")
    elif trends == {Trend.STABLE} and claims_change:
        errs.append(f"{where}: description states a change but the cited comparison is stable")
    # Persistence / recurrence words are checked only where a PROBLEM is being described (a weakness, or a
    # PROBLEM_PERSISTENCE finding): "حضور مستمر" in a strength is praise for steady attendance, not a persistence claim.
    if problem_claims and words & _PERSISTENT_WORDS and Persistence.PERSISTENT not in verified:
        errs.append(f"{where}: description calls a problem persistent but no cited persistence evidence is PERSISTENT")
    if problem_claims and words & _RECURRING_WORDS and not verified & {Persistence.RECURRING, Persistence.PERSISTENT}:
        errs.append(f"{where}: description calls a problem recurring but no cited persistence evidence is "
                    "RECURRING or PERSISTENT")


def _check_level_claims(description, where, cited, errs):
    """Keyword heuristic: wording that claims a HIGH / LOW current level needs a cited metric with that level."""
    items = [ev for ev in cited if ev.kind == KIND_INDICATOR]
    if not items:
        return
    words = _words(_strip_format_chars(description))
    levels = {ev.level for ev in items}
    if words & _HIGH_WORDS and PerformanceLevel.HIGH not in levels:
        errs.append(f"{where}: description claims a high level but no cited metric has performance level HIGH")
    if words & _LOW_WORDS and PerformanceLevel.LOW not in levels:
        errs.append(f"{where}: description claims a low level but no cited metric has performance level LOW")


# ---------------------------------------------------------- semantic checks --
@dataclass
class EvidenceAnalysisValidation:
    """Outcome of validating the model's raw output. `result` stays None until EVERY check has passed."""
    result: dict | None = None
    errors: list = field(default_factory=list)

    @property
    def ok(self):
        return self.result is not None and not self.errors


_CATEGORY_METRICS = {
    "ACADEMIC_PERFORMANCE": {i for i, c in INDICATOR_CATEGORY.items() if c == MetricCategory.ACADEMIC_PERFORMANCE},
    "ENGAGEMENT": {i for i, c in INDICATOR_CATEGORY.items() if c == MetricCategory.ENGAGEMENT},
    "STUDY_COMMITMENT": {i for i, c in INDICATOR_CATEGORY.items() if c == MetricCategory.STUDY_COMMITMENT},
}


def _resolve(item, where, index, errs, *, allow_topic=False, allow_unknown_trend=False):
    """-> the cited EvidenceItems, or None when any citation is unusable. MISSING / STALE / INVALID evidence, an
    undetermined trend and (for non-topic findings) topic evidence cannot support a finding. An UNKNOWN trend may be cited
    ONLY where `allow_unknown_trend` (a neutral observation explaining the absence of a comparison): it still establishes
    nothing, and the text checks reject any change / stability wording that is not backed by a determined comparison."""
    cited, ok = [], True
    for ref in item["evidence_refs"]:
        ev = index.get(ref)
        if ev is None:
            errs.append(f"{where}: unknown evidence reference {_brief(ref)}")
            ok = False
        elif ev.kind == KIND_TREND and ev.trend == Trend.UNKNOWN:
            if allow_unknown_trend:
                cited.append(ev)
            else:
                errs.append(f"{where}: {ref} is an undetermined historical comparison and cannot support a finding")
                ok = False
        elif ev.eligibility not in (Eligibility.ELIGIBLE, Eligibility.LIMITED):
            errs.append(f"{where}: {ref} is {ev.eligibility.value} and cannot support a finding")
            ok = False
        elif ev.kind == KIND_TOPIC and not allow_topic:
            errs.append(f"{where}: {ref} is topic-level evidence and cannot support a non-topic finding")
            ok = False
        else:
            cited.append(ev)
    return cited if ok else None


def _check_claim_strength(item, cited, where, errs):
    if all(ev.eligibility == Eligibility.LIMITED for ev in cited) and item.get("claim_type") == "INTERPRETATION":
        errs.append(f"{where}: LIMITED evidence alone cannot support an INTERPRETATION (only a cautious OBSERVATION)")


def _check_direction(item, where, bucket, cited, errs):
    """Context-aware strength / weakness validation (policy 1.2.0 §2.9): what the finding CLAIMS decides what it needs."""
    if bucket not in ("strengths", "weaknesses"):
        return
    positive = bucket == "strengths"
    noun = "strength" if positive else "weakness"
    category = item["category"]
    if category in _CATEGORY_METRICS:                                    # a claim about CURRENT performance
        want = PerformanceLevel.HIGH if positive else PerformanceLevel.LOW
        for ev in (e for e in cited if e.kind == KIND_INDICATOR):
            if ev.level != want:
                errs.append(f"{where}: {ev.evidence_id} has performance level {ev.level.value}, which does not support a "
                            f"{noun} about current performance")
    elif category == "TEMPORAL_CHANGE":                                  # a claim about DIRECTION, independent of the level
        want = _IMPROVING_TRENDS if positive else _DECLINING_TRENDS
        for ev in (e for e in cited if e.kind == KIND_TREND):
            if ev.trend not in want:
                errs.append(f"{where}: {ev.evidence_id} is {ev.trend.value}, which does not support a "
                            f"{'positive' if positive else 'negative'} temporal {noun}")
    elif category == "PROBLEM_PERSISTENCE":
        needed = {Persistence.RESOLVING} if positive else {Persistence.PERSISTENT, Persistence.RECURRING}
        for ev in (e for e in cited if e.kind == KIND_PERSISTENCE):
            if not ev.persistence_set & needed:
                errs.append(f"{where}: {ev.evidence_id} does not verify {' or '.join(sorted(v.value for v in needed))}, "
                            f"which a {noun} about a problem requires")


def _check_finding(item, where, bucket, snapshot, index, errs):
    unknown_trend_ok = bucket == "detected_patterns" and item["claim_type"] == "OBSERVATION" and item["category"] != "TEMPORAL_CHANGE"
    cited = _resolve(item, where, index, errs, allow_unknown_trend=unknown_trend_ok)
    if cited is None:
        return
    _check_claim_strength(item, cited, where, errs)
    category = item["category"]
    indicator_items = [ev for ev in cited if ev.kind == KIND_INDICATOR]
    if category in _CATEGORY_METRICS:
        if not indicator_items:
            errs.append(f"{where}: a {category} finding must cite at least one metric item")
        for ev in cited:
            if ev.indicator not in _CATEGORY_METRICS[category]:
                errs.append(f"{where}: {ev.evidence_id} is a {INDICATOR_CATEGORY[ev.indicator].value} metric, "
                            f"not {category}")
    elif category == "TEMPORAL_CHANGE":
        if not any(ev.kind == KIND_TREND for ev in cited):
            errs.append(f"{where}: a TEMPORAL_CHANGE finding must cite a determined historical comparison")
    elif category == "PROBLEM_PERSISTENCE":
        if not any(ev.kind == KIND_PERSISTENCE for ev in cited):
            errs.append(f"{where}: a PROBLEM_PERSISTENCE finding must cite backend persistence evidence")
    _check_direction(item, where, bucket, cited, errs)
    _check_level_claims(item["description"], where, cited, errs)
    _check_text(item["description"], where, snapshot, cited, errs,
                problem_claims=bucket == "weaknesses" or category == "PROBLEM_PERSISTENCE")


def _check_conflicts(items, snapshot, index, errs):
    for n, item in enumerate(items):
        where = f"conflicting_indicators[{n}]"
        cited = _resolve(item, where, index, errs)
        if cited is None:
            continue
        indicator_items = [ev for ev in cited if ev.kind == KIND_INDICATOR]
        if len({ev.indicator for ev in indicator_items}) < 2:
            errs.append(f"{where}: a conflict must cite metric items of at least two different metrics")
        elif len({ev.level for ev in indicator_items}) < 2:
            errs.append(f"{where}: the cited metrics do not have different backend performance levels")
        _check_level_claims(item["description"], where, cited, errs)
        _check_text(item["description"], where, snapshot, cited, errs)


def _check_topics(items, snapshot, index, errs):
    topics = {t.topic_ref: t for t in snapshot.topics}
    for n, item in enumerate(items):
        where = f"topic_level_findings[{n}]"
        topic = topics.get(item["topic_ref"])
        if topic is None:
            errs.append(f"{where}: unsupported topic reference {_brief(item['topic_ref'])}")
            continue
        cited = _resolve(item, where, index, errs, allow_topic=True)
        if cited is None:
            continue
        for ev in cited:
            if ev.kind != KIND_TOPIC or ev.topic_ref != topic.topic_ref:
                errs.append(f"{where}: {ev.evidence_id} is not the topic evidence of {topic.topic_ref!r}")
            elif ev.eligibility != Eligibility.ELIGIBLE:
                errs.append(f"{where}: topic evidence must be ELIGIBLE ({ev.evidence_id} is {ev.eligibility.value})")
            elif ev.signal != item["finding_type"]:
                errs.append(f"{where}: finding_type {item['finding_type']} does not match the backend signal ({ev.signal})")
        _check_text(item["description"], where, snapshot, cited, errs)


_LIMITATION_ELIGIBILITY = {"MISSING_DATA": Eligibility.MISSING, "LIMITED_EVIDENCE": Eligibility.LIMITED,
                           "STALE_DATA": Eligibility.STALE, "INVALID_DATA": Eligibility.INVALID}


def _check_limitations(items, snapshot, index, errs):
    trends = {t.indicator: t for t in snapshot.trends}
    persistence = {p.indicator: p for p in snapshot.persistence}
    metrics = {m.indicator: m for m in snapshot.indicators}
    for n, item in enumerate(items):
        where = f"limitations[{n}]"
        kind = item["type"]
        affected = [Indicator(m) for m in item["affected_metrics"]]
        scope = affected or list(Indicator)
        wanted = _LIMITATION_ELIGIBILITY.get(kind)
        if wanted is not None:
            if not affected:
                errs.append(f"{where}: {kind} must name the affected metrics")
            for indicator in affected:
                if metrics[indicator].eligibility != wanted:
                    errs.append(f"{where}: {indicator.value} is {metrics[indicator].eligibility.value}, not {wanted.value}")
        elif kind == "MISSING_HISTORY":
            if not any(trends[i].trend == Trend.UNKNOWN or persistence[i].classification == Persistence.UNKNOWN for i in scope) \
                    or any(trends[i].trend != Trend.UNKNOWN and persistence[i].classification != Persistence.UNKNOWN
                           for i in affected):
                errs.append(f"{where}: the stated metrics do not lack a historical comparison / persistence assessment")
        elif kind == "INCOMPARABLE_PERIODS":
            ok = [trends[i].reason in INCOMPARABLE_REASONS for i in scope]
            if not any(ok) or (affected and not all(ok)):
                errs.append(f"{where}: the stated metrics do not have incomparable periods")
        elif kind == "MISSING_TOPIC_EVIDENCE":
            if any(t.eligibility == Eligibility.ELIGIBLE for t in snapshot.topics):
                errs.append(f"{where}: the snapshot contains eligible topic-level evidence")
        elif kind == "UNRESOLVED_CONFLICT":
            if snapshot.conflict.status not in (ConflictStatus.DETECTED, ConflictStatus.UNKNOWN, ConflictStatus.NOT_COMPARABLE):
                errs.append(f"{where}: the backend reports no unresolved academic conflict "
                            f"({snapshot.conflict.status.value})")
        elif kind == "INSUFFICIENT_EVIDENCE":
            if snapshot.sufficiency not in (Sufficiency.INSUFFICIENT, Sufficiency.LOW):
                errs.append(f"{where}: overall evidence sufficiency is {snapshot.sufficiency.value}")
        related = [index[f"ev.{i.value}{suffix}"] for i in affected for suffix in ("", ".trend", ".persistence")
                   if f"ev.{i.value}{suffix}" in index]
        _check_text(item["description"], where, snapshot, related, errs)


def _check_insufficient(data, index, errs):
    """Policy 1.2.0 §2.6. With INSUFFICIENT evidence nothing is eligible, so no strength, weakness, conflict or topic finding can
    be supported. A narrowly scoped, factual, descriptive OBSERVATION about LIMITED metric evidence may be stated in
    `detected_patterns` (the original schema has no neutral-observation array: this convention is documented, and the
    category stays the metric's own), provided it is not an interpretation, uses no evaluative wording, and the result also
    states the relevant limitations. analysis_status is still INSUFFICIENT_DATA (checked separately)."""
    for name in ("strengths", "weaknesses", "conflicting_indicators", "topic_level_findings"):
        if data[name]:
            errs.append(f"{name}: must be empty when the evidence is insufficient (only limited factual observations in "
                        "detected_patterns are allowed)")
    observed = set()
    for n, item in enumerate(data["detected_patterns"]):
        where = f"detected_patterns[{n}]"
        if item["claim_type"] != "OBSERVATION":
            errs.append(f"{where}: with insufficient evidence only an OBSERVATION is allowed, not an INTERPRETATION")
        if item["category"] not in _CATEGORY_METRICS:
            errs.append(f"{where}: with insufficient evidence only a metric-category observation is allowed "
                        "(no temporal or persistence pattern)")
        for ref in item["evidence_refs"]:
            ev = index.get(ref)
            if ev is None:
                continue                                             # reported as an unknown reference by the finding check
            if ev.kind != KIND_INDICATOR or ev.eligibility != Eligibility.LIMITED:
                errs.append(f"{where}: {ref} must be LIMITED metric evidence")
            elif ev.indicator is not None:
                observed.add(ev.indicator)
        if _words(_strip_format_chars(item["description"])) & _EVALUATIVE_WORDS:
            errs.append(f"{where}: with insufficient evidence the observation must stay descriptive (no evaluative wording)")
    if observed:
        stated = {Indicator(m) for lim in data["limitations"] if lim["type"] == "LIMITED_EVIDENCE" for m in lim["affected_metrics"]}
        missing = sorted(i.value for i in observed - stated)
        if missing:
            errs.append(f"limitations: a LIMITED_EVIDENCE limitation naming {missing} is required for the observation(s)")
        if not any(lim["type"] == "INSUFFICIENT_EVIDENCE" for lim in data["limitations"]):
            errs.append("limitations: an INSUFFICIENT_EVIDENCE limitation is required alongside any observation")


def _check_semantics(data, snapshot: EvidenceSnapshot, errs):
    if data["evidence_snapshot_id"] != snapshot.snapshot_id:
        errs.append("evidence_snapshot_id does not match the snapshot that was analysed")
    if data["policy_version"] != snapshot.policy.version:
        errs.append("policy_version does not match the policy the snapshot was prepared with")

    required = REQUIRED_STATUS[snapshot.sufficiency]
    if data["analysis_status"] != required:
        errs.append(f"analysis_status {data['analysis_status']} is inconsistent with evidence sufficiency "
                    f"{snapshot.sufficiency.value} (required: {required})")
    if snapshot.sufficiency == Sufficiency.INSUFFICIENT:
        _check_insufficient(data, snapshot.evidence_index(), errs)

    ids, seen = [], set()
    duplicates = set()
    for name in FINDING_CATEGORIES:
        for item in data[name]:
            ids.append(item["finding_id"])
    for finding_id in ids:
        (duplicates if finding_id in seen else seen).add(finding_id)
    if duplicates:
        errs.append(f"finding_id values must be unique across all finding categories; repeated: {sorted(duplicates)[:4]}")

    index = snapshot.evidence_index()
    for bucket in ("strengths", "weaknesses", "detected_patterns"):
        for n, item in enumerate(data[bucket]):
            _check_finding(item, f"{bucket}[{n}]", bucket, snapshot, index, errs)
    _check_conflicts(data["conflicting_indicators"], snapshot, index, errs)
    _check_topics(data["topic_level_findings"], snapshot, index, errs)
    _check_limitations(data["limitations"], snapshot, index, errs)


# --------------------------------------------------------------- parsing -----
_FENCE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.S | re.I)


class _DuplicateKey(ValueError):
    pass


def _no_duplicate_keys(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise _DuplicateKey(key)
        out[key] = value
    return out


def _reject_constant(name):
    raise ValueError(f"non-finite number {name}")


def parse_evidence_analysis(raw, snapshot: EvidenceSnapshot) -> EvidenceAnalysisValidation:
    """Parse and validate the model's raw text against `snapshot`. Never repairs content."""
    out = EvidenceAnalysisValidation()
    text = (raw or "").strip()
    fence = _FENCE.match(text)
    if fence:
        text = fence.group(1)
    if not text:
        out.errors.append("output is empty")
        return out
    try:
        data = json.loads(text, object_pairs_hook=_no_duplicate_keys, parse_constant=_reject_constant)
    except _DuplicateKey:
        out.errors.append("output contains a duplicated JSON key")
        return out
    except ValueError:
        out.errors.append("output is not valid JSON")
        return out
    if not isinstance(data, dict):
        out.errors.append("output must be a JSON object")
        return out

    errs = []
    validate_against_schema(data, OUTPUT_JSON_SCHEMA, "$", errs)
    if not errs:      # semantic checks assume a schema-valid document
        _check_semantics(data, snapshot, errs)

    if len(errs) > MAX_REPORTED_ERRORS:
        errs = errs[:MAX_REPORTED_ERRORS] + [f"... and {len(errs) - MAX_REPORTED_ERRORS} more"]
    out.errors = errs
    if not errs:
        out.result = data
    return out
