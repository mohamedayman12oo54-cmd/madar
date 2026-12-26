"""Stage 03 internal entry point: no ORM, dispatch, persistence, quiz generation, notification or production activation.

Plans PROPOSE; they never execute, approve, schedule or contact anyone. An invalid or failed Stage 03 never changes or
substitutes the validated Stage 01/02 results. At most one LLMClient.complete call (transport retries stay in that layer).
"""
import hashlib
import json
import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone

from .evidence_analysis_prompt import PromptConstructionError
from .evidence_intervention_contract import ENVELOPE_VERSION, OUTPUT_JSON_SCHEMA, SCHEMA_VERSION, parse_intervention_plan
from .evidence_intervention_policy import (
    INTERVENTION_POLICY_VERSION, InterventionInputError, InterventionType, Priority,
    plan_interventions,
)
from .evidence_intervention_prompt import PROMPT_ID, PROMPT_VERSION, RUNTIME_TEMPLATE_VERSION, build_intervention_prompt
from .evidence_state_contract import validate_stage_one
from .evidence_state_policy import STATE_POLICY_VERSION, StateInputError
from .agent_llm import get_agent_llm_client
from .llm import LLMError, LLMRequest
from .providers import AIProviderError

log = logging.getLogger(__name__)


class InterventionPlanningError(AIProviderError):
    def __init__(self, category, metadata=None):
        super().__init__("تعذّر إعداد خطة تدخل تعليمي صالحة الآن.")
        self.category = category
        self.metadata = {**(metadata or {}), "validation": "failed", "failure_category": category}


@dataclass(frozen=True)
class InterventionPlanResult:
    result: dict
    metadata: dict = field(default_factory=dict)


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def _envelope(model_result, snapshot, stage_one, state_data, decision, context, now):
    """Backend-owned values cannot be supplied or overwritten by the model. Nothing is approved or executed."""
    plan_id = "plan-" + uuid.uuid4().hex
    proposals = [{
        **item, "proposal_id": f"{plan_id}.p{n + 1}", "execution_status": "NOT_EXECUTED",
        "approval_status": "NOT_APPROVED", "generated_artifact": None,
    } for n, item in enumerate(model_result["interventions"])]
    return {
        **model_result, "interventions": proposals,
        "plan_id": plan_id, "evidence_snapshot_id": snapshot.snapshot_id,
        "stage_one_ref": {"evidence_snapshot_id": snapshot.snapshot_id, "result_sha256": _digest(stage_one)},
        "stage_two_ref": {"recommendation_status": state_data["recommendation_status"],
                          "result_sha256": _digest(state_data)},
        "evidence_sufficiency": snapshot.sufficiency.value, "evidence_policy_version": snapshot.policy.version,
        "state_policy_version": STATE_POLICY_VERSION, "intervention_policy_version": INTERVENTION_POLICY_VERSION,
        "authorized_scope": {"environment_ref": snapshot.context.scope.environment_ref,
                             "enrollment_ref": snapshot.context.scope.enrollment_ref},
        "created_at": now.isoformat(), "authority": "ADVISORY_PROPOSALS_ONLY",
        "plan_execution_status": "NOT_EXECUTED", "plan_approval_status": "NOT_APPROVED",
        "autonomy_context": {"mode": context.autonomy_mode, "grants_execution": False},
        "requires_teacher_review": True,
        "backend_limitations": list(decision.limitations),
    }


def _bypass(decision):
    """Deterministic outcomes; the model is never called for them."""
    if decision.mode == "BYPASS_LIMITED_EVIDENCE":
        items = []
        if InterventionType.COLLECT_MORE_EVIDENCE in decision.allowed:
            items.append({
                "intervention_type": "COLLECT_MORE_EVIDENCE", "priority": Priority.MEDIUM.value,
                "title": "استكمال الأدلة التعليمية المتاحة",
                "objective": "توفير سجلات إضافية حتى يمكن فهم وضع الطالب بصورة أوضح.",
                "rationale": "الأدلة الحالية غير كافية لاقتراح تدخلات مخصصة للطالب.",
                "evidence_refs": list(decision.type_refs[InterventionType.COLLECT_MORE_EVIDENCE]),
                "finding_refs": [], "content_refs": []})
        return {
            "planning_status": "LIMITED_EVIDENCE",
            "summary": "الأدلة المتاحة لا تكفي لاقتراح تدخلات مخصصة؛ يُقترح استكمال الأدلة أولًا.",
            "interventions": items,
            "parent_guidance": [{"description": "يمكن تشجيع الطالب على المذاكرة بانتظام والتواصل مع المعلم عند الحاجة.",
                                 "evidence_refs": []}],
            "limitations": ["لم يُستدعَ نموذج التخطيط لأن الأدلة غير كافية."],
        }
    return {
        "planning_status": "NO_INTERVENTION_NEEDED",
        "summary": "لا توجد حاجة تعليمية موثقة تستدعي اقتراح تدخل جديد في الوقت الحالي.",
        "interventions": [], "parent_guidance": [],
        "limitations": ["لم يُستدعَ نموذج التخطيط لعدم وجود تدخل مسموح به."],
    }


class InterventionPlanningService:
    def __init__(self, *, client=None, max_output_tokens=None, temperature=None, clock=None):
        self._client = client
        self.max_output_tokens = max_output_tokens
        self.temperature = temperature
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def plan(self, snapshot, analysis, state_result, context):
        # Validate identity, scope, policy and upstream integrity before even constructing a provider client.
        try:
            stage_one = validate_stage_one(snapshot, analysis)
            decision = plan_interventions(snapshot, stage_one, state_result, context)
        except (StateInputError, InterventionInputError) as exc:
            raise InterventionPlanningError("invalid_input", {"reason_code": str(exc)}) from None
        state_data = state_result.result if hasattr(state_result, "result") else state_result
        meta = {
            "prompt_id": PROMPT_ID, "prompt_version": PROMPT_VERSION,
            "runtime_template_version": RUNTIME_TEMPLATE_VERSION, "schema_version": SCHEMA_VERSION,
            "envelope_version": ENVELOPE_VERSION, "evidence_policy_version": snapshot.policy.version,
            "state_policy_version": STATE_POLICY_VERSION, "intervention_policy_version": INTERVENTION_POLICY_VERSION,
            "evidence_snapshot_id": snapshot.snapshot_id, "evidence_sufficiency": snapshot.sufficiency.value,
            "provider_called": False,
        }
        if decision.mode != "MODEL":
            result = _envelope(_bypass(decision), snapshot, stage_one, state_data, decision, context, self._clock())
            return InterventionPlanResult(result, {**meta, "validation": "bypassed_" + decision.mode.lower()})
        try:
            prompt = build_intervention_prompt(snapshot, stage_one, state_result, context)
        except (StateInputError, InterventionInputError, PromptConstructionError):
            raise InterventionPlanningError("prompt_construction", meta) from None
        try:
            client = self._client if self._client is not None else get_agent_llm_client()
            request = LLMRequest(prompt=prompt.user, system=prompt.system, json_output=True,
                                 response_schema=OUTPUT_JSON_SCHEMA, response_schema_name="madar_stage03_intervention_plan",
                                 max_output_tokens=self.max_output_tokens, temperature=self.temperature)
            meta["provider_called"] = True
            response = client.complete(request)
        except LLMError as exc:
            log.warning("intervention planning: provider failure category=%s", exc.category)
            raise InterventionPlanningError(exc.category, {**meta, "provider_attempts": exc.attempts}) from None
        usage = response.usage
        meta.update({
            "provider": response.provider, "model": response.model, "latency_ms": response.latency_ms,
            "provider_attempts": response.attempts,
            "usage": {"prompt_tokens": usage.prompt_tokens, "output_tokens": usage.output_tokens,
                      "total_tokens": usage.total_tokens} if usage else None,
        })
        if response.truncated:
            raise InterventionPlanningError("truncated", meta)
        checked = parse_intervention_plan(response.text, snapshot, stage_one, state_result, context)
        if not checked.ok:
            # Diagnostics can contain untrusted model text: never log or propagate them.
            raise InterventionPlanningError("invalid_output", {**meta, "validation_error_count": len(checked.errors)})
        result = _envelope(checked.result, snapshot, stage_one, state_data, decision, context, self._clock())
        status = "inconsistent_input" if result["planning_status"] == "INCONSISTENT_INPUT" else "passed"
        return InterventionPlanResult(result, {**meta, "validation": status})
