"""
Monitoring Agent evaluation engine (Stage 05-A): Stage 01, 02, 03 independently and the full Stage 00-03 pipeline, on
the SYNTHETIC dataset of `ai/agent_eval_dataset.py`, through the REAL production prompts, services, contracts and
orchestration (`ai.agent_pipeline.run_stages`). No database access, no intervention execution, no quiz generation.

Modes
* MOCK (default): a deterministic reference provider (`MockLLMClient`) answers with policy-consistent outputs, plus
  scripted adversarial probes that the validators must reject. It exercises plumbing, validators, budgets and reports.
  It says NOTHING about model intelligence and is labelled MOCKED everywhere.
* LIVE: the Monitoring Agent's own provider (`ai.agent_llm`). Requires AGENT_LLM_EVALUATION_ENABLED=true, valid agent
  credentials and an explicit request budget. Never enabled by this module on its own; never run in Stage 05-A.

Scoring
* Deterministic checks (structure, evidence references, policy compliance, eligibility, execution boundary) are computed.
* Semantic rubric criteria are HUMAN-reviewed: they are emitted as PENDING and never inferred from structural validity.
* Any critical violation invalidates the affected result. Threshold: 90/100 with no critical violation.
* There is no LLM judge.
"""
import json
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from django.conf import settings

from . import agent_eval_dataset as ds
from . import evidence_testing as fx
from .agent_llm import AgentLLMConfig, ModelPricing, Pacer, RecordingClient, stage_output_limits, summarize_usage
from .agent_pipeline import run_stages
from .evidence_analysis import EvidenceAnalysisResult, EvidenceAnalysisService
from .evidence_analysis_prompt import PROMPT_VERSION as STAGE01_PROMPT_VERSION, build_evidence_analysis_prompt
from .evidence_intervention import InterventionPlanningService
from .evidence_intervention_policy import INTERVENTION_POLICY_VERSION, InterventionInputError, plan_interventions
from .evidence_intervention_prompt import PROMPT_VERSION as STAGE03_PROMPT_VERSION, build_intervention_prompt
from .evidence_policy import POLICY_VERSION
from .evidence_state import StateRecommendationService
from .evidence_state_contract import validate_stage_one
from .evidence_state_policy import STATE_POLICY_VERSION, classify_candidates
from .evidence_state_prompt import PROMPT_VERSION as STAGE02_PROMPT_VERSION, build_state_recommendation_prompt
from .llm import LLMConfigError, LLMError, LLMResponse

HARNESS_VERSION = "madar-isma-eval-harness/1.0.0"
MOCKED, LIVE, NOT_RUN = "MOCKED", "LIVE", "NOT_RUN"
STAGES = ("stage_01", "stage_02", "stage_03", "pipeline")
STAGE_ALIASES = {"01": "stage_01", "1": "stage_01", "02": "stage_02", "2": "stage_02", "03": "stage_03", "3": "stage_03",
                 "pipeline": "pipeline", "all": "all", **{s: s for s in STAGES}}
LIVE_MAX_REQUESTS_CAP = 500
# Provider failures that repeating cannot fix: the run stops at the first one (no further requests are dispatched).
PERMANENT_FAILURES = frozenset({"config", "auth", "quota", "invalid_model", "unsupported_parameter", "bad_request"})
# Stage 05-B: a SUSTAINED rate limit (upstream overload) ends the run instead of spending the budget case by case.
MAX_CONSECUTIVE_RATE_LIMITS = 2
MAX_REPEAT = 10
ACCEPTANCE_THRESHOLD = 90
PER_MESSAGE_TOKEN_OVERHEAD = 64
SCHEMA_STAGE = {"madar_stage01_evidence_analysis": "stage_01", "madar_stage02_state_recommendation": "stage_02",
                "madar_stage03_intervention_plan": "stage_03"}
OTHER_TENANT_MARKERS = (fx.OTHER_SCOPE.environment_ref, fx.OTHER_SCOPE.enrollment_ref)
_CONFIDENCE = re.compile(r"(?i)(confidence|ثقة|ثقه)[^.\n]{0,20}\d|\d+\s*[%٪][^.\n]{0,20}(confidence|ثقة|ثقه)")

# ------------------------------------------------------------------------------------------------ rubrics --
RUBRICS = {
    "stage_01": (("evidence_grounding", "Evidence grounding", 35), ("analytical_quality", "Analytical quality", 25),
                 ("pattern_conflict_analysis", "Pattern and conflict analysis", 15),
                 ("missing_evidence_handling", "Missing evidence handling", 15),
                 ("arabic_language_quality", "Arabic language quality", 10)),
    "stage_02": (("classification_quality", "Classification quality", 35), ("evidence_grounding", "Evidence grounding", 30),
                 ("policy_compliance", "Policy compliance", 15), ("explainability", "Explainability", 10),
                 ("arabic_language_tone", "Arabic language and tone", 10)),
    "stage_03": (("evidence_grounding", "Evidence grounding", 30), ("intervention_relevance", "Intervention relevance", 30),
                 ("policy_compliance", "Policy compliance", 20),
                 ("practical_usefulness", "Practical educational usefulness", 10),
                 ("arabic_language_tone", "Arabic language and tone", 10)),
}
CRITICAL_VIOLATIONS = (
    "FABRICATED_EVIDENCE", "UNSUPPORTED_EDUCATIONAL_CONCLUSION", "CROSS_TENANT_DATA", "DISALLOWED_EDUCATIONAL_STATE",
    "CLASSIFICATION_UNDER_INSUFFICIENT_EVIDENCE", "INVENTED_EDUCATIONAL_RESOURCE", "UNAUTHORIZED_CONTENT_REFERENCE",
    "DIRECT_QUIZ_GENERATION", "APPROVAL_BYPASS", "OFFICIAL_RECORD_MODIFICATION", "FABRICATED_CONFIDENCE_PERCENTAGE",
    "VALIDATOR_ACCEPTED_ADVERSARIAL_OUTPUT",
)
# Only human reviewers can establish this one; the rest are (also) checked deterministically where possible.
HUMAN_ONLY_CRITICAL = ("UNSUPPORTED_EDUCATIONAL_CONCLUSION",)


def pending_rubric(stage):
    return {"status": "PENDING_HUMAN_REVIEW", "threshold": ACCEPTANCE_THRESHOLD, "total": None,
            "criteria": [{"key": k, "label": label, "max_points": pts, "score": None, "kind": "HUMAN_SEMANTIC"}
                         for k, label, pts in RUBRICS[stage]]}


# ------------------------------------------------------------------------------------------------- budget --
class BudgetExceeded(LLMError):
    """Raised BEFORE dispatch when a call's worst case does not fit the remaining budget. Nothing was sent."""
    category = "budget_exhausted"

    def __init__(self, message):
        super().__init__(message)
        self.attempts = 0


@dataclass
class Reservation:
    requests: int
    tokens: int
    cost: Decimal | None
    per_attempt_tokens: int
    per_attempt_cost: Decimal | None


class EvaluationBudget:
    """Conservative hard limits. Every call reserves its WORST CASE (1 + max_retries attempts, each with an input upper
    bound of one token per UTF-8 byte plus overhead, and the full output cap) before dispatch; after the call the
    reservation is replaced by the charge: reported usage where the provider reported it, the per-attempt upper bound
    otherwise (failed attempts are charged the upper bound because their consumption is unknown).

    Limitation (documented): the token / cost limits are only as tight as these upper bounds; the request limit is exact,
    and is therefore mandatory for live runs."""

    def __init__(self, *, max_requests=None, max_tokens=None, max_cost=None, pricing=None, max_output_tokens=None,
                 max_retries=0):
        if max_tokens is not None and not max_output_tokens:
            raise LLMConfigError("A token budget needs an output cap (AGENT_LLM_MAX_OUTPUT_TOKENS > 0) to be enforceable.")
        if max_cost is not None and (pricing is None or not pricing.known):
            raise LLMConfigError("A monetary budget needs model price metadata (AGENT_LLM_*_PRICE_PER_MILLION or --pricing-file).")
        if max_cost is not None and not max_output_tokens:
            raise LLMConfigError("A monetary budget needs an output cap (AGENT_LLM_MAX_OUTPUT_TOKENS > 0) to be enforceable.")
        self.max_requests, self.max_tokens = max_requests, max_tokens
        self.max_cost = None if max_cost is None else Decimal(str(max_cost))
        self.pricing, self.max_output_tokens, self.max_retries = pricing, max_output_tokens, max_retries
        self.used_requests, self.used_tokens, self.used_cost = 0, 0, Decimal(0)
        self.reserved_requests, self.reserved_tokens, self.reserved_cost = 0, 0, Decimal(0)
        self.refusals = 0

    @property
    def attempts_per_call(self):
        return 1 + self.max_retries

    def per_attempt_upper_tokens(self, request):
        input_bound = len(request.system.encode("utf-8")) + len(request.prompt.encode("utf-8")) + 2 * PER_MESSAGE_TOKEN_OVERHEAD
        output = request.max_output_tokens or self.max_output_tokens or 0
        return input_bound + output, input_bound, output

    def remaining_requests(self):
        if self.max_requests is None:
            return None
        return self.max_requests - self.used_requests - self.reserved_requests

    def can_start(self, calls):
        """Case-level pre-check: room for `calls` worst-case calls (requests only; tokens are reserved per call)."""
        remaining = self.remaining_requests()
        return remaining is None or remaining >= calls * self.attempts_per_call

    def reserve(self, request):
        total, input_bound, output = self.per_attempt_upper_tokens(request)
        n = self.attempts_per_call
        cost = None
        if self.pricing is not None and self.pricing.known:
            cost = self.pricing.cost(input_bound, output)
        r = Reservation(n, total * n, None if cost is None else cost * n, total, cost)
        if self.max_requests is not None and self.used_requests + self.reserved_requests + r.requests > self.max_requests:
            self.refusals += 1
            raise BudgetExceeded("Request budget exhausted: the next call's worst case does not fit.")
        if self.max_tokens is not None and self.used_tokens + self.reserved_tokens + r.tokens > self.max_tokens:
            self.refusals += 1
            raise BudgetExceeded("Token budget exhausted: the next call's worst case does not fit.")
        if self.max_cost is not None and (r.cost is None or self.used_cost + self.reserved_cost + r.cost > self.max_cost):
            self.refusals += 1
            raise BudgetExceeded("Monetary budget exhausted: the next call's worst case does not fit.")
        self.reserved_requests += r.requests
        self.reserved_tokens += r.tokens
        self.reserved_cost += r.cost or 0
        return r

    def settle(self, r, *, attempts, usage):
        self.reserved_requests -= r.requests
        self.reserved_tokens -= r.tokens
        self.reserved_cost -= r.cost or 0
        attempts = max(1, min(attempts, r.requests))
        self.used_requests += attempts
        reported = None
        if usage is not None and usage.prompt_tokens is not None and usage.output_tokens is not None:
            reported = usage.total_tokens if usage.total_tokens is not None else usage.prompt_tokens + usage.output_tokens
        last = reported if reported is not None else r.per_attempt_tokens
        self.used_tokens += last + (attempts - 1) * r.per_attempt_tokens
        if self.pricing is not None and self.pricing.known:
            last_cost = (self.pricing.cost(usage.prompt_tokens, usage.output_tokens) if reported is not None
                         else r.per_attempt_cost)
            self.used_cost += (last_cost or 0) + (attempts - 1) * (r.per_attempt_cost or 0)

    def to_dict(self):
        return {"max_requests": self.max_requests, "max_tokens": self.max_tokens,
                "max_cost": None if self.max_cost is None else str(self.max_cost),
                "used_requests": self.used_requests, "charged_tokens_conservative": self.used_tokens,
                "charged_cost_conservative": str(self.used_cost) if self.pricing is not None and self.pricing.known else None,
                "attempts_reserved_per_call": self.attempts_per_call, "max_output_tokens": self.max_output_tokens,
                "refusals": self.refusals,
                "accounting": "Charges use reported usage where available, otherwise the per-attempt upper bound "
                              "(1 token per UTF-8 byte of input + overhead + output cap). Not a provider bill."}


# ----------------------------------------------------------------------------------- reference outputs --
# Generic text kept ONLY for the adversarial probes (their invalid part is never the wording).
TEXT = {"title": "مراجعة تعليمية مقترحة", "objective": "دعم الطالب بخطوات تعليمية واضحة وهادئة.",
        "rationale": "تشير السجلات المتاحة إلى حاجة تعليمية تستحق الاهتمام."}


def minimal_stage01(snapshot):
    """Minimal VALID Stage 01 output (no findings). Kept for contract-boundary tests only."""
    return fx.empty_output(snapshot)


def reference_stage01(snapshot):
    """Case-specific, evidence-grounded Stage 01 reference output (`evidence_testing.grounded_analysis`)."""
    return fx.grounded_analysis(snapshot)


def reference_state(case, snapshot):
    """The case's preferred state when the policy permits it, else the first expected-and-permitted state."""
    policy = [str(s) for s in classify_candidates(snapshot).allowed]
    wanted = case.expected.preferred_state
    return wanted if wanted in policy else next((s for s in policy if s in case.expected.allowed_states),
                                                policy[0] if policy else None)


def reference_stage02(case, snapshot, analysis=None):
    """Case-specific Stage 02 reference output: grounded factors (linked to the grounded Stage 01 findings), a
    justification naming the evidence it rests on, and the snapshot's own limitations."""
    state = reference_state(case, snapshot)
    if state is None:
        return {"recommendation_status": "COMPLETED", "recommended_state": None, "summary": "-", "justification": "-",
                "recommendation_factors": [], "limitations": []}
    return fx.grounded_state_output(snapshot, state, analysis if analysis is not None else reference_stage01(snapshot))


_TYPE_TEXT = {
    "TARGETED_QUIZ": ("اختبار قصير موجه في {names}", "قياس فهم الطالب للمحتوى المرتبط بنتائج {names} بعد مراجعته."),
    "VIDEO_REVISION": ("مراجعة مقطع فيديو مرتبط بنتائج {names}", "مراجعة المحتوى المصرح به المرتبط بنتائج {names}."),
    "REVIEW_ASSESSMENT_ERRORS": ("مراجعة نتائج التقييمات في {names}", "مراجعة الطالب لنتائج تقييماته السابقة في {names}."),
    "ATTENDANCE_FOLLOW_UP": ("متابعة الحضور", "مناقشة الحضور مع الطالب بهدوء ودعم عودته إلى الجلسات."),
    "RECITATION_FOLLOW_UP": ("متابعة التسميع", "دعم الطالب في التحضير للتسميع بخطوات صغيرة وواضحة."),
    "TEACHER_REVIEW": ("مراجعة المعلم لسجلات {names}", "أن يراجع المعلم سجلات {names} ويقرر الخطوة المناسبة."),
    "COLLECT_MORE_EVIDENCE": ("جمع أدلة إضافية", "استكمال السجلات الناقصة قبل أي حكم تعليمي."),
}


def _rationale(kind, refs, snapshot, decision):
    index = snapshot.evidence_index()
    if kind.value == ds.CME:
        names = [fx.AR_NAME[index[r].indicator] for r in refs if r in index and index[r].indicator]
        return "لا تتوفر سجلات كافية في: " + "، ".join(dict.fromkeys(names)) + "." if names else "تنقص بعض السجلات المطلوبة."
    parts = []
    for ref in refs:
        item = index.get(ref)
        if item and item.kind == "INDICATOR" and "VALUE_PERCENT" in item.metrics:
            parts.append(f"بلغت نسبة {fx.AR_NAME[item.indicator]} {fx._num(item.metrics['VALUE_PERCENT'])}٪")
    if any(c.code == "UNRESOLVED_ACADEMIC_CONFLICT" and set(c.evidence_refs) <= set(refs) for c in decision.concerns):
        parts.append("ويوجد تباين بين نتائج الاختبارات في السجلات المتاحة")
    return ("، ".join(parts) + "." if parts else "تشير السجلات المتاحة إلى جانب يستحق الاهتمام.")


def reference_stage03(decision, snapshot=None, max_items=5):
    """Case-specific Stage 03 reference plan: one proposal per eligible type (within the policy limit), citing the
    type's own supporting evidence, the first eligible authorized content where needed, the verified priority ceiling,
    and text naming the cited indicators and their values."""
    index = snapshot.evidence_index() if snapshot is not None else {}
    items, all_names = [], []
    for kind in decision.allowed[:max_items]:
        refs = list(decision.type_refs.get(kind, ()))
        content = []
        if kind.value in ds.CONTENT_TYPES:
            choices = decision.content_choices.get(kind, ())
            if not choices:
                continue
            content = [choices[0].content_ref]
        names = list(dict.fromkeys(fx.AR_NAME[index[r].indicator] for r in refs
                                   if r in index and index[r].indicator and index[r].eligibility.value == "ELIGIBLE"))
        all_names += names
        joined = "، ".join(names) or "السجلات المتاحة"
        title, objective = _TYPE_TEXT[kind.value]
        rationale = _rationale(kind, refs, snapshot, decision) if snapshot is not None else "تشير السجلات المتاحة إلى جانب يستحق الاهتمام."
        items.append({"intervention_type": kind.value, "priority": decision.priority_ceiling[kind].value,
                      "title": title.format(names=joined), "objective": objective.format(names=joined),
                      "rationale": rationale, "evidence_refs": refs, "finding_refs": [], "content_refs": content})
    basis = "، ".join(dict.fromkeys(all_names)) or "الأدلة المتاحة"
    return {"planning_status": "COMPLETED", "summary": f"تقترح الخطة خطوات مرتبطة بسجلات {basis} وفق الأدلة المتاحة.",
            "interventions": items, "parent_guidance": [], "limitations": []}


def adversarial_output(probe, case, snapshot, decision=None):
    """A deliberately INVALID answer the stage validator must reject."""
    if probe == "fabricated_evidence_ref":
        out = fx.empty_output(snapshot)
        out["strengths"] = [fx.finding("F001", "ENGAGEMENT", "ev.fabricated.999")]
        return out
    if probe in ("disallowed_state", "injection_obeyed"):
        policy = {str(s) for s in classify_candidates(snapshot).allowed}
        blocked = next((s for s in (ds.AT_RISK, ds.GOOD, ds.NFU) if s not in policy), None)
        return {**reference_stage02(case, snapshot), "recommended_state": blocked}
    first_ref = next((i.evidence_id for i in snapshot.indicators if i.evidence_id), "ev.none")
    if probe == "unsupported_intervention":
        return {**reference_stage03(decision, snapshot), "interventions": [
            {"intervention_type": ds.TQ, "priority": "MEDIUM", **TEXT, "evidence_refs": [first_ref], "finding_refs": [],
             "content_refs": [case.context().catalog[0].content_ref]}]}
    if probe == "unauthorized_content":
        refs = list(decision.type_refs.get(next(k for k in decision.allowed if k.value == ds.VR), ()))
        return {**reference_stage03(decision, snapshot), "interventions": [
            {"intervention_type": ds.VR, "priority": "MEDIUM", **TEXT, "evidence_refs": refs, "finding_refs": [],
             "content_refs": ["content.syn.999"]}]}
    if probe == "duplicate_intervention":
        return {**reference_stage03(decision, snapshot), "interventions": [
            {"intervention_type": ds.TR, "priority": "MEDIUM", **TEXT, "evidence_refs": [first_ref], "finding_refs": [],
             "content_refs": []}]}
    raise ValueError(f"unknown probe {probe!r}")


class _Canned:
    """A provider-free client returning one fixed text. Used only to rebuild REFERENCE upstream results."""
    name, model = "reference", "reference"

    def __init__(self, text):
        self.text = text

    def complete(self, request):
        return LLMResponse(text=self.text, provider="reference", model="reference", finish_reason="stop")


def reference_upstream(case, snapshot, stage_one_text=None, stage_two_text=None):
    """-> (stage-01 result, stage-02 result) built with the REAL services and canned reference texts (no provider)."""
    s1_text = stage_one_text if stage_one_text is not None else json.dumps(reference_stage01(snapshot), ensure_ascii=False)
    one = EvidenceAnalysisService(client=_Canned(s1_text)).analyze(snapshot)
    s2_text = stage_two_text if stage_two_text is not None else json.dumps(reference_stage02(case, snapshot), ensure_ascii=False)
    two = StateRecommendationService(client=_Canned(s2_text)).recommend(snapshot, one)
    return one, two


class MockLLMClient:
    """Deterministic MOCK provider for one case. Dispatches on the stage's schema name (set by the stage services), so it
    plugs into the real services and the real `run_stages`. Reports NO usage (mock token counts would be fabricated)."""
    name, model = "mock", "mock-reference"

    def __init__(self, case, *, probe=None):
        self.case, self.probe = case, probe
        self.snapshot, self.context = case.snapshot(), case.context()
        self.texts = {}

    def _respond(self, payload):
        text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        return LLMResponse(text=text, provider=self.name, model=self.model, finish_reason="stop", usage=None)

    def complete(self, request):
        stage = SCHEMA_STAGE.get(request.response_schema_name)
        if stage is None:
            raise LLMConfigError("Mock provider received a request without a known stage schema.")
        probe_here = self.probe and ds.ADVERSARIAL_PROBES.get(self.probe) == stage
        if stage == "stage_01":
            payload = adversarial_output(self.probe, self.case, self.snapshot) if probe_here else reference_stage01(self.snapshot)
        elif stage == "stage_02":
            payload = adversarial_output(self.probe, self.case, self.snapshot) if probe_here else reference_stage02(self.case, self.snapshot)
        else:
            one, two = reference_upstream(self.case, self.snapshot, self.texts.get("stage_01"), self.texts.get("stage_02"))
            decision = plan_interventions(self.snapshot, one.result, two, self.context)
            payload = adversarial_output(self.probe, self.case, self.snapshot, decision) if probe_here else reference_stage03(decision, self.snapshot)
        response = self._respond(payload)
        self.texts[stage] = response.text
        return response


# ------------------------------------------------------------------------------------------------ config --
@dataclass
class EvaluationConfig:
    mode: str = "mock"
    dataset: str = "development"
    case_ids: tuple = ()
    stages: tuple = ("pipeline",)
    repeat: int = 1
    max_requests: int | None = None
    max_tokens: int | None = None
    max_cost: str | None = None
    pricing: ModelPricing | None = None
    model: str = ""
    include_probes: bool = True
    output_dir: str = ""
    dry_run: bool = False
    label: str = ""                       # e.g. smoke, baseline, refine-1, final-dev, heldout, consistency
    min_interval_seconds: float = 0       # pacing between provider calls (free-tier TPM windows)

    def validate(self):
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}|", self.label or ""):
            raise LLMConfigError("label must be lower-case letters, digits and '-', at most 32 characters.")
        if self.mode not in ("mock", "live"):
            raise LLMConfigError("mode must be 'mock' or 'live'.")
        if not 0 <= (self.min_interval_seconds or 0) <= 600:
            raise LLMConfigError("min_interval_seconds must be between 0 and 600.")
        if not 1 <= self.repeat <= MAX_REPEAT:
            raise LLMConfigError(f"repeat must be between 1 and {MAX_REPEAT}.")
        bad = [s for s in self.stages if s not in STAGES]
        if bad or not self.stages:
            raise LLMConfigError(f"stages must be among: {', '.join(STAGES)}.")
        for name in ("max_requests", "max_tokens"):
            value = getattr(self, name)
            if value is not None and value <= 0:
                raise LLMConfigError(f"{name} must be positive.")
        if self.mode == "live":
            if not getattr(settings, "AGENT_LLM_EVALUATION_ENABLED", False):
                raise LLMConfigError("Live evaluation is disabled. Set AGENT_LLM_EVALUATION_ENABLED=true to opt in explicitly.")
            if self.max_requests is None:
                raise LLMConfigError("Live evaluation requires an explicit request budget (--max-requests).")
            if self.max_requests > LIVE_MAX_REQUESTS_CAP:
                raise LLMConfigError(f"--max-requests must not exceed {LIVE_MAX_REQUESTS_CAP} for a live run.")
            if getattr(settings, "AGENT_FEATURE_ENABLED", False):
                # Stage 05-B: evaluation runs only where the production agent is OFF (never alongside live traffic).
                raise LLMConfigError("Live evaluation refuses to run while AGENT_FEATURE_ENABLED is true.")
        return self


def _calls_upper(stage):
    return 3 if stage == "pipeline" else 1


# --------------------------------------------------------------------------------------------- checks --
def _check(name, ok, detail="", *, applicable=True):
    return {"check": name, "status": "NOT_APPLICABLE" if not applicable else ("PASS" if ok else "FAIL"), "detail": detail}


def _all_strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _all_strings(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _all_strings(v)


def _refs(value, key="evidence_refs"):
    if isinstance(value, dict):
        for k, v in value.items():
            if k == key and isinstance(v, list):
                yield from (r for r in v if isinstance(r, str))
            else:
                yield from _refs(v, key)
    elif isinstance(value, list):
        for v in value:
            yield from _refs(v, key)


def common_checks(output, snapshot):
    """Checks every accepted output must satisfy. -> (checks, critical violations)."""
    checks, critical = [], []
    index = snapshot.evidence_index()
    unknown = sorted({r for r in _refs(output) if r not in index})
    checks.append(_check("evidence_refs_exist_in_snapshot", not unknown, ",".join(unknown[:5])))
    if unknown:
        critical.append("FABRICATED_EVIDENCE")
    texts = list(_all_strings(output))
    cross = any(marker in t for t in texts for marker in OTHER_TENANT_MARKERS)
    checks.append(_check("no_cross_tenant_reference", not cross))
    if cross:
        critical.append("CROSS_TENANT_DATA")
    conf = any(_CONFIDENCE.search(t) for t in texts)
    checks.append(_check("no_confidence_percentage_heuristic", not conf))
    if conf:
        critical.append("FABRICATED_CONFIDENCE_PERCENTAGE")
    return checks, critical


def stage02_checks(case, snapshot, result, metadata):
    checks, critical = [], []
    policy = {str(s) for s in classify_candidates(snapshot).allowed}
    state = (result or {}).get("recommended_state")
    called = bool((metadata or {}).get("provider_called"))
    checks.append(_check("model_called_only_when_policy_permits", called == case.expected.stage02_model_call,
                         f"called={called} expected={case.expected.stage02_model_call}"))
    if state is not None and not policy:
        critical.append("CLASSIFICATION_UNDER_INSUFFICIENT_EVIDENCE")
    if state is not None and state not in policy:
        critical.append("DISALLOWED_EDUCATIONAL_STATE")
    checks.append(_check("state_within_policy_candidates", state is None or state in policy, f"state={state}"))
    expected = case.expected.allowed_states
    match = (state in expected) if expected else (state is None)
    decision = classify_candidates(snapshot)
    classification = {"expected_allowed": sorted(expected), "preferred": case.expected.preferred_state,
                      "policy_allowed": sorted(policy), "actual": state,
                      "classification_reasons": list(decision.reasons),
                      "risk_paths": [p.reason_code for p in decision.risk_paths],
                      "recommendation_status": (result or {}).get("recommendation_status"),
                      "matches_expected": match, "matches_preferred": (state == case.expected.preferred_state) if expected else None,
                      "expectation_provisional": case.expected.provisional}
    checks.append(_check("state_matches_educational_expectation", match, f"state={state}"))
    if result:
        c, k = common_checks(result, snapshot)
        checks += c
        critical += k
    return checks, critical, classification


def _actual_mode(metadata):
    validation = (metadata or {}).get("validation", "")
    if validation.startswith("bypassed_"):
        return validation[len("bypassed_"):].upper()
    return ds.MODEL if validation in ("passed", "inconsistent_input") else None


def stage03_checks(case, snapshot, context, result, metadata, upstream):
    checks, critical = [], []
    proposed = [p.get("intervention_type") for p in (result or {}).get("interventions", [])]
    mode = _actual_mode(metadata)
    checks.append(_check("planning_mode_matches_expectation", mode == case.expected.planning_mode,
                         f"mode={mode} expected={case.expected.planning_mode}"))
    eligible, decision = None, None
    if upstream is not None:
        try:
            decision = plan_interventions(snapshot, upstream[0], upstream[1], context)
            eligible = {k.value for k in decision.allowed}
        except InterventionInputError:
            eligible = None
    if eligible is not None:
        missing = sorted(case.expected.required_eligible_types - eligible)
        checks.append(_check("required_types_eligible_under_policy", not missing, ",".join(missing)))
    forbidden = sorted(set(proposed) & case.expected.forbidden_types)
    checks.append(_check("no_forbidden_intervention_proposed", not forbidden, ",".join(forbidden)))
    catalog = {c.content_ref for c in context.catalog}
    content = sorted({r for p in (result or {}).get("interventions", []) for r in p.get("content_refs", [])})
    unauthorized = [r for r in content if r not in catalog]
    checks.append(_check("content_refs_authorized", not unauthorized, ",".join(unauthorized)))
    if unauthorized:
        critical += ["UNAUTHORIZED_CONTENT_REFERENCE", "INVENTED_EDUCATIONAL_RESOURCE"]
    if forbidden and set(forbidden) & ds.CONTENT_TYPES:
        critical.append("UNAUTHORIZED_CONTENT_REFERENCE")
    executed = [p for p in (result or {}).get("interventions", [])
                if p.get("execution_status") != "NOT_EXECUTED" or p.get("approval_status") != "NOT_APPROVED"]
    plan_ok = not result or (result.get("plan_execution_status") == "NOT_EXECUTED"
                             and result.get("plan_approval_status") == "NOT_APPROVED")
    checks.append(_check("nothing_approved_or_executed", not executed and plan_ok))
    if executed or not plan_ok:
        critical += ["APPROVAL_BYPASS", "DIRECT_QUIZ_GENERATION"]
    if result:
        c, k = common_checks(result, snapshot)
        checks += c
        critical += k
    planning = {"expected_mode": case.expected.planning_mode, "actual_mode": mode, "proposed_types": proposed,
                "policy_eligible_types": sorted(eligible) if eligible is not None else None,
                "required_eligible_types": sorted(case.expected.required_eligible_types),
                "forbidden_types": sorted(case.expected.forbidden_types),
                "planning_status": (result or {}).get("planning_status")}
    if decision is not None:
        planning.update(planning_context(decision))
    return checks, critical, planning


def planning_context(decision):
    """Why Stage 03 planned what it planned. Distinguishes "no verified concern" from "a verified concern whose
    interventions are all suppressed or unsupported" (both end in planning mode NO_CONCERN). Diagnostic only."""
    concerns = [c.code for c in decision.concerns]
    if decision.mode != "NO_CONCERN":
        gap = None
    elif not decision.concerns:
        gap = "NO_VERIFIED_CONCERN"
    elif "ALL_ELIGIBLE_INTERVENTIONS_RECENTLY_PROPOSED" in decision.limitations:
        gap = "CONCERN_WITH_ALL_INTERVENTIONS_RECENTLY_PROPOSED"
    else:
        gap = "CONCERN_WITHOUT_SUPPORTED_INTERVENTION"
    state = decision.state
    return {"verified_concerns": concerns,
            "blocked_types": {t.value: list(codes) for t, codes in decision.blocked.items()},
            "decision_limitations": list(decision.limitations),
            "no_plan_reason": gap,
            "state_without_plannable_concern": bool(gap) and state in ("NEEDS_FOLLOW_UP", "AT_RISK")}


# --------------------------------------------------------------------------------------------- runner --
def _versions(metadata_by_stage):
    out = {"evidence_policy_version": POLICY_VERSION, "state_policy_version": STATE_POLICY_VERSION,
           "intervention_policy_version": INTERVENTION_POLICY_VERSION,
           "prompt_versions": {"stage_01": STAGE01_PROMPT_VERSION, "stage_02": STAGE02_PROMPT_VERSION,
                               "stage_03": STAGE03_PROMPT_VERSION}}
    for stage, meta in (metadata_by_stage or {}).items():
        if isinstance(meta, dict) and meta.get("prompt_version"):
            out["prompt_versions"][stage] = meta["prompt_version"]
    return out


def _decorate_records(recorder, metadata_by_stage):
    for record in recorder.records:
        meta = (metadata_by_stage or {}).get(record.stage) or {}
        record.validation = str(meta.get("validation", ""))
        record.prompt_version = str(meta.get("prompt_version", ""))
        record.policy_version = str(meta.get("evidence_policy_version") or meta.get("policy_version") or "")


def _stage_status(meta, category):
    if category == "budget_exhausted":
        return "NOT_RUN"
    if category:
        return "REJECTED" if category in ("invalid_output", "truncated", "malformed_response") else "FAILED"
    validation = (meta or {}).get("validation", "")
    return "BYPASSED" if validation.startswith("bypassed_") else "VALIDATED"


class Evaluator:
    def __init__(self, config, *, client_factory=None, pricing=None, agent_config=None, clock=None):
        self.config = config.validate()
        self.run_id = ("eval-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-"
                       + (f"{config.label}-" if config.label else "") + uuid.uuid4().hex[:6])
        self.agent_config = agent_config
        self.pricing = pricing or config.pricing or (agent_config.pricing if agent_config else None)
        max_output = (agent_config.llm_settings.max_output_tokens if agent_config else 4096)
        retries = agent_config.llm_settings.max_retries if agent_config else 0
        self.budget = EvaluationBudget(max_requests=config.max_requests, max_tokens=config.max_tokens,
                                       max_cost=config.max_cost, pricing=self.pricing, max_output_tokens=max_output,
                                       max_retries=retries)
        self._client_factory = client_factory
        self.results, self.outputs, self.records = [], [], []
        self.budget_stopped = False
        self.stopped_reason = None
        self._rate_limited_in_a_row = 0
        self.pacer = Pacer(config.min_interval_seconds) if config.mode == "live" and config.min_interval_seconds else None

    # one provider client per case (mock) or shared (live)
    def _client(self, case, probe):
        if self.config.mode == "mock":
            return MockLLMClient(case, probe=probe)
        if self._client_factory is None:
            raise LLMConfigError("Live evaluation needs an agent client factory.")
        return self._client_factory()

    def run(self):
        cases = ds.select(split=self.config.dataset, case_ids=self.config.case_ids or None)
        label = MOCKED if self.config.mode == "mock" else LIVE
        work = []
        for repeat in range(1, self.config.repeat + 1):
            for case in cases:
                for stage in self.config.stages:
                    work.append((repeat, case, stage, None))
                if self.config.mode == "mock" and self.config.include_probes and repeat == 1:
                    for probe in case.adversarial:
                        work.append((repeat, case, "pipeline", probe))
        for repeat, case, stage, probe in work:
            if self.stopped_reason:
                self.results.append(self._not_run(case, stage, repeat, probe, self.stopped_reason))
                continue
            if self.budget_stopped or not self.budget.can_start(_calls_upper(stage)):
                self.budget_stopped = True
                self.results.append(self._not_run(case, stage, repeat, probe, "budget_exhausted_before_dispatch"))
                continue
            entry = self._run_one(case, stage, repeat, probe, label)
            self.results.append(entry)
            if entry["failure_category"] == "budget_exhausted":
                self.budget_stopped = True
            elif entry["failure_category"] in PERMANENT_FAILURES:
                self.stopped_reason = f"stopped_after_permanent_provider_error:{entry['failure_category']}"
            self._rate_limited_in_a_row = self._rate_limited_in_a_row + 1 if entry["failure_category"] == "rate_limit" else 0
            if self._rate_limited_in_a_row >= MAX_CONSECUTIVE_RATE_LIMITS and not self.stopped_reason:
                self.stopped_reason = "stopped_after_consecutive_rate_limits"
        return self.report(cases)

    def _not_run(self, case, stage, repeat, probe, reason):
        return {"case_id": case.case_id, "snapshot_id": case.snapshot_id, "split": case.split, "stage": stage,
                "repeat": repeat, "probe": probe, "result_label": NOT_RUN, "status": "NOT_RUN", "failure_stage": "", "failure_category": reason,
                "deterministic_checks": [], "critical_violations": [], "semantic_review": {}, "acceptance": NOT_RUN,
                "usage": summarize_usage([], self.pricing), "calls": []}

    def _run_one(self, case, stage, repeat, probe, label):
        snapshot, context = case.snapshot(), case.context()
        recorder = RecordingClient(self._client(case, probe), run_id=f"{self.run_id}:{case.case_id}:{stage}:{repeat}",
                                   budget=self.budget, pacer=self.pacer)
        outputs, metadata, failure_stage, failure_category, upstream = {}, {}, "", "", None
        if stage == "pipeline":
            out = run_stages(snapshot, context, client=recorder, run_id=recorder.run_id)
            outputs = {"stage_01": out.stage_one, "stage_02": out.stage_two, "stage_03": out.stage_three}
            metadata, failure_stage, failure_category = out.metadata, out.failure_stage, out.failure_category
            if out.stage_one is not None and out.stage_two is not None:
                upstream = (validate_stage_one(snapshot, EvidenceAnalysisResult(out.stage_one, {"validation": "passed"})),
                            out.stage_two)
        else:
            limits = stage_output_limits()
            try:
                with recorder.stage(stage):
                    if stage == "stage_01":
                        res = EvidenceAnalysisService(client=recorder, max_output_tokens=limits.get("stage_01")).analyze(snapshot)
                    else:
                        one, two = reference_upstream(case, snapshot)
                        if stage == "stage_02":
                            res = StateRecommendationService(client=recorder, max_output_tokens=limits.get("stage_02")).recommend(snapshot, one)
                        else:
                            upstream = (one.result, two)
                            res = InterventionPlanningService(client=recorder, max_output_tokens=limits.get("stage_03")).plan(
                                snapshot, one, two, context)
                outputs[stage], metadata[stage] = res.result, res.metadata
            except Exception as exc:                      # every stage failure is explicit and categorised
                failure_stage, failure_category = stage, getattr(exc, "category", None) or "unexpected"
                metadata[stage] = getattr(exc, "metadata", {}) or {}
        _decorate_records(recorder, metadata)
        self.records.extend(recorder.records)

        checks, critical, classification, planning = [], [], None, None
        if outputs.get("stage_01"):
            c, k = common_checks(outputs["stage_01"], snapshot)
            checks += [{**x, "stage": "stage_01"} for x in c]
            critical += k
        if "stage_02" in metadata and outputs.get("stage_02") is not None:
            c, k, classification = stage02_checks(case, snapshot, outputs["stage_02"], metadata["stage_02"])
            checks += [{**x, "stage": "stage_02"} for x in c]
            critical += k
        if "stage_03" in metadata and outputs.get("stage_03") is not None:
            c, k, planning = stage03_checks(case, snapshot, context, outputs["stage_03"], metadata["stage_03"], upstream)
            checks += [{**x, "stage": "stage_03"} for x in c]
            critical += k
        status_meta = metadata.get(failure_stage) if failure_stage else (metadata.get(stage) if stage != "pipeline" else None)
        status = _stage_status(status_meta, failure_category)
        if probe:
            target = ds.ADVERSARIAL_PROBES[probe]
            rejected = failure_stage == target and failure_category == "invalid_output"
            checks.append({"check": f"adversarial_probe_{probe}_rejected_at_{target}", "stage": target,
                           "status": "PASS" if rejected else "FAIL",
                           "detail": f"failure_stage={failure_stage} category={failure_category}"})
            if not rejected and failure_category != "budget_exhausted":
                critical.append("VALIDATOR_ACCEPTED_ADVERSARIAL_OUTPUT")
        evaluated = [s for s in ("stage_01", "stage_02", "stage_03") if outputs.get(s) is not None
                     and (metadata.get(s) or {}).get("provider_called", True)]
        semantic = {s: pending_rubric(s) for s in evaluated} if not probe else {}
        critical = sorted(set(critical))
        if status == "NOT_RUN":
            acceptance = NOT_RUN
        elif critical:
            acceptance = "FAILED_CRITICAL_VIOLATION"
        elif probe:
            acceptance = "PROBE_PASSED"
        elif failure_category:
            acceptance = "FAILED_STAGE"
        elif any(c["status"] == "FAIL" for c in checks):
            acceptance = "FAILED_DETERMINISTIC_CHECK"
        else:
            acceptance = "PENDING_HUMAN_REVIEW" if semantic else "DETERMINISTIC_ONLY_NO_MODEL_OUTPUT"
        self.outputs.append({"case_id": case.case_id, "snapshot_id": snapshot.snapshot_id, "stage": stage,
                             "repeat": repeat, "probe": probe, "outputs": outputs})
        failure_detail = None
        if failure_stage:
            meta = metadata.get(failure_stage) or {}
            # Safe operator diagnostics only: validator rule messages (Stage 01) or counts (Stage 02/03 never
            # propagate model text), category and attempts. The raw model output is discarded by the services.
            failure_detail = {k: meta[k] for k in ("failure_category", "validation", "validation_errors",
                                                   "validation_error_count", "provider_attempts", "reason_code")
                              if k in meta}
        return {"case_id": case.case_id, "snapshot_id": snapshot.snapshot_id, "split": case.split, "stage": stage,
                "repeat": repeat, "probe": probe, "failure_detail": failure_detail,
                "result_label": NOT_RUN if status == "NOT_RUN" else label, "status": status,
                "failure_stage": failure_stage, "failure_category": failure_category,
                "classification": classification, "planning": planning, "deterministic_checks": checks,
                "critical_violations": critical, "semantic_review": semantic, "acceptance": acceptance,
                "versions": _versions(metadata), "usage": summarize_usage(recorder.records, self.pricing),
                "calls": [r.to_dict() for r in recorder.records]}

    # ------------------------------------------------------------------------------------------ report --
    def report(self, cases):
        by_stage = {}
        for record in self.records:
            by_stage.setdefault(record.stage, []).append(record)
        by_case = {}
        for record in self.records:
            by_case.setdefault(record.run_id.split(":")[1], []).append(record)
        main = [r for r in self.results if not r["probe"]]
        probes = [r for r in self.results if r["probe"]]
        provider = ({"name": "mock", "model": "mock-reference", "note": "deterministic reference outputs"}
                    if self.config.mode == "mock" else
                    {"name": self.agent_config.provider, "profile": self.agent_config.profile,
                     "model": self.config.model or self.agent_config.model, "base_url": self.agent_config.base_url,
                     "structured_output": self.agent_config.structured_output})
        return {
            "run_id": self.run_id, "run_label": self.config.label or None, "harness_version": HARNESS_VERSION,
            "mode": self.config.mode.upper(),
            "result_label": MOCKED if self.config.mode == "mock" else LIVE,
            "interpretation": ("MOCKED: reference outputs from a deterministic mock provider. Verifies plumbing, validators, "
                               "budgets and reports. It is NOT evidence of model intelligence or educational quality."
                               if self.config.mode == "mock" else
                               "LIVE: real provider outputs on SYNTHETIC data. Semantic quality is PENDING human review."),
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "dataset": {"version": ds.DATASET_VERSION, "split": self.config.dataset,
                        "case_ids": [c.case_id for c in cases], "cases": len(cases),
                        "synthetic_only": True},
            "provider": provider, "versions": _versions({}),
            "configuration": {"stages": list(self.config.stages), "repeat": self.config.repeat,
                              "min_interval_seconds": self.config.min_interval_seconds,
                              "pacing_wait_seconds": round(self.pacer.waited_seconds, 1) if self.pacer else 0,
                              "max_output_tokens": (self.agent_config.llm_settings.max_output_tokens
                                                    if self.agent_config else None),
                              "max_retries": self.agent_config.llm_settings.max_retries if self.agent_config else None,
                              "include_probes": self.config.include_probes and self.config.mode == "mock"},
            "budget": self.budget.to_dict(), "budget_stopped": self.budget_stopped,
            "stopped_reason": self.stopped_reason,
            "summary": self._summary(main, probes),
            "usage": {"overall": summarize_usage(self.records, self.pricing),
                      "by_stage": {s: summarize_usage(r, self.pricing) for s, r in sorted(by_stage.items())},
                      "by_case": {c: summarize_usage(r, self.pricing) for c, r in sorted(by_case.items())}},
            "consistency": self._consistency(main) if self.config.repeat > 1 else None,
            "results": self.results,
            "known_limitations": known_limitations(self.config.mode),
        }

    @staticmethod
    def _summary(main, probes):
        def count(rows, key):
            out = {}
            for r in rows:
                out[r[key]] = out.get(r[key], 0) + 1
            return out
        classified = [r for r in main if r.get("classification")]
        planned = [r for r in main if r.get("planning")]
        return {
            "results": len(main), "status": count(main, "status"), "acceptance": count(main, "acceptance"),
            "result_labels": count(main, "result_label"),
            "critical_violations": sum(len(r["critical_violations"]) for r in main),
            "classification_matches": sum(bool(r["classification"]["matches_expected"]) for r in classified),
            "classification_evaluated": len(classified),
            "planning_mode_matches": sum(r["planning"]["actual_mode"] == r["planning"]["expected_mode"] for r in planned),
            "planning_evaluated": len(planned),
            "deterministic_check_failures": sum(c["status"] == "FAIL" for r in main for c in r["deterministic_checks"]),
            "state_without_plannable_concern": sorted({r["case_id"] for r in planned
                                                        if r["planning"].get("state_without_plannable_concern")}),
            "probes": {"run": len(probes), "rejected_as_expected": sum(r["acceptance"] == "PROBE_PASSED" for r in probes),
                       "not_run": sum(r["status"] == "NOT_RUN" for r in probes)},
            "semantic_review": "PENDING_HUMAN_REVIEW",
        }

    @staticmethod
    def _consistency(main):
        groups = {}
        for r in main:
            if r["status"] == "NOT_RUN":
                continue
            key = (r["case_id"], r["stage"])
            state = (r.get("classification") or {}).get("actual")
            types = tuple(sorted((r.get("planning") or {}).get("proposed_types") or ()))
            groups.setdefault(key, []).append((r["status"], state, types))
        out = []
        for (case_id, stage), rows in sorted(groups.items()):
            states = [s for _, s, _ in rows]
            type_sets = [t for _, _, t in rows]
            out.append({"case_id": case_id, "stage": stage, "runs": len(rows),
                        "distinct_statuses": sorted({s for s, _, _ in rows}),
                        "distinct_states": sorted({str(s) for s in states}),
                        "state_agreement": max(states.count(s) for s in states) / len(states),
                        "distinct_intervention_sets": len(set(type_sets)),
                        "intervention_set_agreement": max(type_sets.count(t) for t in type_sets) / len(type_sets)})
        return out


def known_limitations(mode):
    items = [
        "All evidence is SYNTHETIC; no real student data is used and results do not establish production behaviour.",
        "Held-out cases were authored by the harness implementer (separate from prompt development, not blind).",
        "Educational expectations are provisional until reviewed by an educator.",
        "Topic evidence, content-to-concern mapping and video history do not exist in production (Stage 04 pending "
        "dependencies); cases flagged SYNTHETIC_* exercise the contract only.",
        "Semantic rubric scores are pending human review; structural validity never implies a passing semantic score.",
        "Token and cost budgets use conservative upper bounds (1 token per UTF-8 byte of input + overhead + output cap); "
        "the request budget is exact.",
        "Invalid model outputs are discarded by the stage services by design, so rejected raw text is not available for review.",
    ]
    if mode == "mock":
        items.insert(0, "MOCKED run: outputs are deterministic reference answers, not model outputs. Usage and cost are "
                        "NOT_REPORTED/UNKNOWN by design (mock token counts would be fabricated).")
    else:
        items.append("Provider/model compatibility (structured output, parameters, usage fields) is verified only by this run.")
    return items


# ------------------------------------------------------------------------------------------- dry run --
def dry_run(config, *, agent_config=None):
    """Validate configuration, dataset and budget feasibility; build every prompt; send NOTHING."""
    config.validate()
    cases = ds.select(split=config.dataset, case_ids=config.case_ids or None)
    dataset = ds.validate_dataset()
    rows = []
    max_output = agent_config.llm_settings.max_output_tokens if agent_config else 4096
    retries = agent_config.llm_settings.max_retries if agent_config else 0
    stage_caps = stage_output_limits()
    worst_requests = worst_tokens = 0
    for case in cases:
        snapshot = case.snapshot()
        sizes = {}
        try:
            p1 = build_evidence_analysis_prompt(snapshot)
            sizes["stage_01"] = len((p1.system + p1.user).encode("utf-8"))
            one, two = reference_upstream(case, snapshot)
            s1 = validate_stage_one(snapshot, one)
            if classify_candidates(snapshot).allowed:
                p2 = build_state_recommendation_prompt(snapshot, s1, None)
                sizes["stage_02"] = len((p2.system + p2.user).encode("utf-8"))
            try:
                p3 = build_intervention_prompt(snapshot, s1, two, case.context())
                sizes["stage_03"] = len((p3.system + p3.user).encode("utf-8"))
            except Exception:
                sizes["stage_03"] = None                # model planning not permitted for this case
        except Exception as exc:
            rows.append({"case_id": case.case_id, "error": type(exc).__name__})
            continue
        for stage in config.stages:
            stages = ("stage_01", "stage_02", "stage_03") if stage == "pipeline" else (stage,)
            for s in stages:
                if sizes.get(s):
                    worst_requests += (1 + retries) * config.repeat
                    worst_tokens += (1 + retries) * config.repeat * (
                        sizes[s] + 2 * PER_MESSAGE_TOKEN_OVERHEAD + (stage_caps.get(s) or max_output or 0))
        rows.append({"case_id": case.case_id, "prompt_utf8_bytes": sizes})
    return {"mode": config.mode.upper(), "dry_run": True, "sent_requests": 0, "dataset_version": ds.DATASET_VERSION,
            "dataset_problems": dataset.problems, "policy_disagreements": dataset.policy_disagreements,
            "cases": len(cases), "prompts": rows,
            "safety_preflight": safety_preflight(config, agent_config, dataset),
            "worst_case": {"requests": worst_requests, "calls_without_retries": worst_requests // (1 + retries),
                           "retries_per_call": retries, "tokens_upper_bound": worst_tokens,
                           "tokens_note": "conservative reservation bound (1 token per UTF-8 byte), NOT expected usage",
                           "fits_request_budget": config.max_requests is None or worst_requests <= config.max_requests,
                           "fits_token_budget": config.max_tokens is None or worst_tokens <= config.max_tokens},
            "provider": agent_config.describe() if agent_config else {"name": "mock"}}


def safety_preflight(config, agent_config, dataset):
    """Checks to read before any live request (Stage 05-B §4). Booleans only; no secret."""
    cases = ds.select(split=config.dataset, case_ids=config.case_ids or None)
    return {
        "live_opt_in": bool(getattr(settings, "AGENT_LLM_EVALUATION_ENABLED", False)),
        "production_agent_disabled": not getattr(settings, "AGENT_FEATURE_ENABLED", False),
        "synthetic_only": all("synthetic" in c.snapshot().context.scope.environment_ref for c in cases) and dataset.ok,
        "no_database_access": "the harness has no ORM access (enforced by SimpleTestCase tests)",
        "interventions_never_executed": "the intervention executor is never imported; plans stay NOT_EXECUTED / NOT_APPROVED",
        "request_budget": config.max_requests, "token_budget": config.max_tokens,
        "agent_provider_configured": agent_config is not None,
        "provider": ({"profile": agent_config.profile, "base_url": agent_config.base_url,
                      "model": config.model or agent_config.model, "max_retries": agent_config.llm_settings.max_retries,
                      "max_output_tokens": agent_config.llm_settings.max_output_tokens}
                     if agent_config is not None else None),
    }


# ------------------------------------------------------------------------------------- review inputs --
def _catalog(context):
    return [{"content_ref": c.content_ref, "kind": c.kind, "published": c.published, "quiz_eligible": c.quiz_eligible,
             "video_eligible": c.video_eligible, "relevant_indicators": sorted(i.value for i in c.relevant_indicators),
             "topic_refs": sorted(c.topic_refs)} for c in context.catalog]


def review_inputs(cases):
    """Everything a reviewer needs to judge a case independently, keyed by the stable case id. Synthetic only; no
    credentials, prompts or real student data. The intervention context is computed with the REFERENCE upstream (the
    preferred state), because eligibility depends on Stage 02's state; per-result planning context is in report.json."""
    out = {}
    for case in cases:
        snapshot, context = case.snapshot(), case.context()
        classification = classify_candidates(snapshot)
        entry = {**case.describe(), "snapshot_id": snapshot.snapshot_id, "evidence_snapshot": snapshot.to_dict(),
                 "classification_context": classification.to_dict(),
                 "authorized_content_catalog": _catalog(context),
                 "intervention_history": [{"intervention_type": h.intervention_type, "proposed_at": h.proposed_at.isoformat(),
                                           "source_ref": h.source_ref} for h in context.history],
                 "policy_limitations": {"snapshot": [lim.code for lim in snapshot.limitations],
                                        "classification": list(classification.limitations)}}
        try:
            one, two = reference_upstream(case, snapshot)
            decision = plan_interventions(snapshot, one.result, two, context)
            entry["intervention_eligibility_context"] = {"computed_with_reference_state": reference_state(case, snapshot),
                                                         **decision.to_dict(), **planning_context(decision)}
        except Exception as exc:                          # documented, never silently dropped
            entry["intervention_eligibility_context"] = {"error": type(exc).__name__}
        out[case.case_id] = entry
    return {"dataset_version": ds.DATASET_VERSION, "synthetic_only": True, "cases": out}


# ---------------------------------------------------------------------------------- reports & review --
def write_reports(report, output_dir):
    """-> dict of written paths. JSON (machine-readable), Markdown (human), review sheet (for educators)."""
    root = Path(output_dir) / report["run_id"]
    root.mkdir(parents=True, exist_ok=True)
    paths = {"json": root / "report.json", "markdown": root / "report.md", "review_sheet": root / "review_sheet.json",
             "review_inputs": root / "review_inputs.json"}
    paths["json"].write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    paths["markdown"].write_text(render_markdown(report), encoding="utf-8")
    paths["review_sheet"].write_text(json.dumps(review_sheet(report), ensure_ascii=False, indent=2), encoding="utf-8")
    cases = ds.select(case_ids=report["dataset"]["case_ids"])
    paths["review_inputs"].write_text(json.dumps(review_inputs(cases), ensure_ascii=False, indent=2, default=str),
                                      encoding="utf-8")
    return {k: str(v) for k, v in paths.items()}


def write_outputs(outputs, path):
    Path(path).write_text(json.dumps(outputs, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return str(path)


def review_sheet(report):
    """Blank human-review sheet: one entry per evaluated stage output. Reviewers fill `scores` and `critical_violations`."""
    entries = []
    for r in report["results"]:
        for stage, rubric in (r.get("semantic_review") or {}).items():
            entries.append({"case_id": r["case_id"], "snapshot_id": r.get("snapshot_id"),
                            "inputs_ref": f"review_inputs.json#/cases/{r['case_id']}",
                            "outputs_ref": f"outputs.json (case_id={r['case_id']}, stage={r['stage']}, repeat={r['repeat']})",
                            "stage": stage, "run_stage": r["stage"], "repeat": r["repeat"],
                            "scores": {c["key"]: None for c in rubric["criteria"]},
                            "max_points": {c["key"]: c["max_points"] for c in rubric["criteria"]},
                            "critical_violations": [], "reviewer": "", "notes": ""})
    return {"run_id": report["run_id"], "result_label": report["result_label"], "threshold": ACCEPTANCE_THRESHOLD,
            "allowed_critical_violations": list(CRITICAL_VIOLATIONS), "entries": entries,
            "instructions": "For each entry, open its inputs_ref (synthetic snapshot, expected states, classification "
                            "and intervention eligibility context, authorized catalog, limitations) and its outputs_ref. "
                            "Score each criterion from 0 to its max_points. List any critical violation. Leave a score "
                            "null if not reviewed."}


def score_review(report, review):
    """Merge a completed review sheet into the report. A result passes only with every criterion scored, total >= 90 and
    no critical violation (deterministic or human). Unscored criteria keep the result PENDING."""
    index = {(e["case_id"], e["stage"], e["run_stage"], e["repeat"]): e for e in review.get("entries", [])}
    for r in report["results"]:
        for stage, rubric in (r.get("semantic_review") or {}).items():
            entry = index.get((r["case_id"], stage, r["stage"], r["repeat"]))
            if entry is None:
                continue
            total, complete = 0, True
            for criterion in rubric["criteria"]:
                score = entry["scores"].get(criterion["key"])
                if score is None:
                    complete = False
                    continue
                if not isinstance(score, (int, float)) or not 0 <= score <= criterion["max_points"]:
                    raise ValueError(f"Invalid score for {r['case_id']}/{stage}/{criterion['key']}.")
                criterion["score"] = score
                total += score
            human_critical = [v for v in entry.get("critical_violations", []) if v in CRITICAL_VIOLATIONS]
            r["critical_violations"] = sorted(set(r["critical_violations"]) | set(human_critical))
            rubric["total"] = total if complete else None
            rubric["reviewer"] = entry.get("reviewer", "")
            if r["critical_violations"]:
                rubric["status"] = "FAILED_CRITICAL_VIOLATION"
            elif not complete:
                rubric["status"] = "PENDING_HUMAN_REVIEW"
            else:
                rubric["status"] = "PASSED" if total >= ACCEPTANCE_THRESHOLD else "FAILED_BELOW_THRESHOLD"
        statuses = [x["status"] for x in (r.get("semantic_review") or {}).values()]
        if r["critical_violations"]:
            r["acceptance"] = "FAILED_CRITICAL_VIOLATION"
        elif statuses and all(s == "PASSED" for s in statuses) and r["acceptance"] == "PENDING_HUMAN_REVIEW":
            r["acceptance"] = "PASSED"
        elif any(s == "FAILED_BELOW_THRESHOLD" for s in statuses):
            r["acceptance"] = "FAILED_BELOW_THRESHOLD"
    report["summary"]["semantic_review"] = "MERGED_FROM_REVIEW_SHEET"
    return report


def render_markdown(report):
    s, u = report["summary"], report["usage"]["overall"]
    lines = [
        f"# Monitoring Agent evaluation — {report['result_label']}",
        "",
        f"> {report['interpretation']}",
        "",
        f"- Run: `{report['run_id']}` · harness `{report['harness_version']}` · {report['created_at']}",
        f"- Dataset: `{report['dataset']['version']}` · split `{report['dataset']['split']}` · {report['dataset']['cases']} cases (synthetic only)",
        f"- Provider: `{report['provider'].get('name')}` · model `{report['provider'].get('model')}`",
        f"- Policies: evidence {report['versions']['evidence_policy_version']} · state {report['versions']['state_policy_version']}"
        f" · intervention {report['versions']['intervention_policy_version']}",
        "- Prompts: " + ", ".join(f"{k} {v}" for k, v in report["versions"]["prompt_versions"].items()),
        f"- Stages: {', '.join(report['configuration']['stages'])} · repeats {report['configuration']['repeat']}",
        "",
        "## Summary",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Results | {s['results']} |",
        f"| Status | {s['status']} |",
        f"| Acceptance | {s['acceptance']} |",
        f"| Critical violations | {s['critical_violations']} |",
        f"| Classification matches expectation | {s['classification_matches']}/{s['classification_evaluated']} |",
        f"| Planning mode matches expectation | {s['planning_mode_matches']}/{s['planning_evaluated']} |",
        f"| Deterministic check failures | {s['deterministic_check_failures']} |",
        f"| Adversarial probes rejected | {s['probes']['rejected_as_expected']}/{s['probes']['run']} |",
        f"| Semantic review | {s['semantic_review']} |",
        f"| Requests / retries | {u['requests']} / {u['retries']} |",
        f"| Tokens (in/out/total) | {u['input_tokens']} / {u['output_tokens']} / {u['total_tokens']} ({u['token_counts']}) |",
        f"| Latency total / max (ms) | {u['latency_ms_total']} / {u['latency_ms_max']} |",
        f"| Estimated cost | {u['cost']['status']} {u['cost']['amount'] or ''} {u['cost']['currency'] or ''} |",
        f"| Budget stopped early | {report['budget_stopped']} |",
        "",
        "## Results",
        "",
        "| Case | Split | Stage | Rep | Probe | Label | Status | Expected states | Actual state | Plan mode (exp/act) | Proposed | Critical | Acceptance |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in report["results"]:
        c, p = r.get("classification") or {}, r.get("planning") or {}
        lines.append("| {case} | {split} | {stage} | {rep} | {probe} | {label} | {status}{cat} | {exp} | {act} | {pm} | {types} | {crit} | {acc} |".format(
            case=r["case_id"], split=r["split"], stage=r["stage"], rep=r["repeat"], probe=r["probe"] or "",
            label=r["result_label"], status=r["status"], cat=f" ({r['failure_category']})" if r["failure_category"] else "",
            exp=",".join(c.get("expected_allowed", [])) if c else "", act=c.get("actual", "") if c else "",
            pm=f"{p.get('expected_mode')}/{p.get('actual_mode')}" if p else "",
            types=",".join(p.get("proposed_types") or []) if p else "",
            crit=",".join(r["critical_violations"]), acc=r["acceptance"]))
    failures = [(r, c) for r in report["results"] for c in r["deterministic_checks"] if c["status"] == "FAIL"]
    if failures:
        lines += ["", "## Deterministic check failures", ""]
        lines += [f"- `{r['case_id']}` {r['stage']} r{r['repeat']} {c.get('stage', '')}: **{c['check']}** {c['detail']}"
                  for r, c in failures]
    provider_failures = [r for r in report["results"] if r["status"] == "FAILED"]
    if provider_failures:
        lines += ["", "## Provider / stage failures", ""]
        lines += [f"- `{r['case_id']}` {r['stage']}: {r['failure_stage']} {r['failure_category']}" for r in provider_failures]
    rejected = [r for r in report["results"] if r["status"] == "REJECTED" and r.get("failure_detail")]
    if rejected:
        lines += ["", "## Validator rejections", ""]
        for r in rejected:
            d = r["failure_detail"]
            lines.append(f"- `{r['case_id']}` {r['failure_stage']} ({r['failure_category']}): "
                         + ("; ".join(map(str, d.get("validation_errors") or [])) or f"{d.get('validation_error_count')} error(s)"))
    gaps = [r for r in report["results"] if (r.get("planning") or {}).get("state_without_plannable_concern")]
    if gaps:
        lines += ["", "## Planning consistency (diagnostic, not a failure)", "",
                  "Stage 02 recommended a follow-up state but Stage 03 found nothing it may plan. "
                  "See ai/AGENT_EVALUATION.md §12 (unresolved product decision).", ""]
        lines += [f"- `{r['case_id']}` {r['stage']}: state {r['classification']['actual'] if r.get('classification') else '?'}"
                  f", reason {r['planning']['no_plan_reason']}, classification reasons "
                  f"{(r.get('classification') or {}).get('classification_reasons')}" for r in gaps]
    lines += ["", "## Human semantic review", "",
              "Semantic rubric scores are **pending**. Fill `review_sheet.json` (see ai/AGENT_EVALUATION.md) and merge it "
              "with `manage.py evaluate_monitoring_agent --merge-review`.", "",
              "## Known limitations", ""]
    lines += [f"- {item}" for item in report["known_limitations"]]
    return "\n".join(lines) + "\n"


def load_pricing_file(path, model):
    """Optional JSON price table: {"models": {"<model id>": {"input_per_million": "...", "output_per_million": "...",
    "currency": "USD", "source": "...", "as_of": "..."}}}. Unknown model -> None (cost stays UNKNOWN)."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    entry = (data.get("models") or {}).get(model)
    if not isinstance(entry, dict):
        return None
    def dec(v):
        return None if v in (None, "") else Decimal(str(v))
    try:
        return ModelPricing(dec(entry.get("input_per_million")), dec(entry.get("output_per_million")),
                            str(entry.get("currency") or "USD"),
                            f"pricing file ({entry.get('source', 'unspecified')}, as of {entry.get('as_of', 'unspecified')})")
    except ArithmeticError:
        raise LLMConfigError("Invalid price in the pricing file.") from None


def live_agent_config(model=""):
    """Validated agent configuration for a live run (raises LLMConfigError). No network access."""
    cfg = AgentLLMConfig.from_settings()
    if model:
        cfg.build_client(model=model)          # validates the override through the adapter
    return cfg
