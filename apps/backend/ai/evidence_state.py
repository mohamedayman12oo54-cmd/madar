"""Stage 02 internal entry point: no ORM, dispatch, persistence or production activation.

An invalid Stage 02 never changes or substitutes the validated Stage 01 result. There is
one LLMClient.complete call (transport retries remain owned by that abstraction).
"""
import logging
from dataclasses import dataclass, field

from .evidence_analysis_prompt import PromptConstructionError
from .evidence_state_contract import (
    ENVELOPE_VERSION, OUTPUT_JSON_SCHEMA, SCHEMA_VERSION, parse_state_recommendation, validate_stage_one,
)
from .evidence_state_policy import (
    STATE_POLICY_VERSION, StateInputError, classify_candidates, recommendation_transition, resolve_history,
)
from .evidence_state_prompt import PROMPT_ID, PROMPT_VERSION, RUNTIME_TEMPLATE_VERSION, build_state_recommendation_prompt
from .agent_llm import get_agent_llm_client
from .llm import LLMError, LLMRequest
from .providers import AIProviderError

log = logging.getLogger(__name__)


class StateRecommendationError(AIProviderError):
    def __init__(self, category, metadata=None):
        super().__init__("تعذّر إعداد توصية تعليمية صالحة الآن.")
        self.category = category
        self.metadata = {**(metadata or {}), "validation": "failed", "failure_category": category}


@dataclass(frozen=True)
class StateRecommendationResult:
    result: dict
    metadata: dict = field(default_factory=dict)


def _envelope(model_result, snapshot, decision, history):
    """Backend-owned values cannot be supplied or overwritten by the model."""
    return {
        **model_result,
        "previous_recommendation": history["previous_recommendation"],
        "official_state": history["official_state"],
        "recommendation_transition": recommendation_transition(model_result["recommended_state"], history),
        "evidence_sufficiency": snapshot.sufficiency.value,
        "trends": {name: value["trend"] for name, value in decision.trends.items()},
        "trend_coverage": {name: value["coverage"] for name, value in decision.trends.items()},
        "requires_teacher_review": True,
        "evidence_policy_version": snapshot.policy.version,
        "state_policy_version": STATE_POLICY_VERSION,
        "evidence_snapshot_id": snapshot.snapshot_id,
        "backend_limitations": list(dict.fromkeys((*decision.limitations, *history["limitations"]))),
    }


class StateRecommendationService:
    def __init__(self, *, client=None, max_output_tokens=None, temperature=None):
        self._client = client
        self.max_output_tokens = max_output_tokens
        self.temperature = temperature

    def recommend(self, snapshot, analysis, *, history=None):
        # Validate identity/policy and detach Stage 01 data before even constructing a provider client.
        try:
            stage_one = validate_stage_one(snapshot, analysis)
            decision = classify_candidates(snapshot)
            historical = resolve_history(snapshot, history)
        except StateInputError as exc:
            raise StateRecommendationError("invalid_input", {"reason_code": str(exc)}) from None
        meta = {
            "prompt_id": PROMPT_ID, "prompt_version": PROMPT_VERSION,
            "runtime_template_version": RUNTIME_TEMPLATE_VERSION, "schema_version": SCHEMA_VERSION,
            "envelope_version": ENVELOPE_VERSION, "evidence_policy_version": snapshot.policy.version,
            "state_policy_version": STATE_POLICY_VERSION, "evidence_snapshot_id": snapshot.snapshot_id,
            "evidence_sufficiency": snapshot.sufficiency.value, "provider_called": False,
        }
        if not decision.allowed:
            result = {
                "recommendation_status": "INSUFFICIENT_EVIDENCE", "recommended_state": None,
                "summary": "الأدلة المتاحة لا تكفي لتقديم توصية بالحالة التعليمية.",
                "justification": "تتطلب التوصية أدلة كافية وفق السياسة المعتمدة، والقرار الرسمي للمعلم.",
                "recommendation_factors": [], "limitations": ["لم يُستدع نموذج التوصية لعدم كفاية الأدلة."],
            }
            return StateRecommendationResult(_envelope(result, snapshot, decision, historical),
                                             {**meta, "validation": "bypassed_insufficient_evidence"})
        try:
            prompt = build_state_recommendation_prompt(snapshot, stage_one, history)
        except (StateInputError, PromptConstructionError):
            raise StateRecommendationError("prompt_construction", meta) from None
        try:
            client = self._client if self._client is not None else get_agent_llm_client()
            request = LLMRequest(prompt=prompt.user, system=prompt.system, json_output=True,
                                 response_schema=OUTPUT_JSON_SCHEMA, response_schema_name="madar_stage02_state_recommendation",
                                 max_output_tokens=self.max_output_tokens, temperature=self.temperature)
            meta["provider_called"] = True
            response = client.complete(request)
        except LLMError as exc:
            log.warning("state recommendation: provider failure category=%s", exc.category)
            raise StateRecommendationError(exc.category, {**meta, "provider_attempts": exc.attempts}) from None
        usage = response.usage
        meta.update({
            "provider": response.provider, "model": response.model, "latency_ms": response.latency_ms,
            "provider_attempts": response.attempts,
            "usage": {"prompt_tokens": usage.prompt_tokens, "output_tokens": usage.output_tokens,
                      "total_tokens": usage.total_tokens} if usage else None,
        })
        if response.truncated:
            raise StateRecommendationError("truncated", meta)
        checked = parse_state_recommendation(response.text, snapshot, stage_one)
        if not checked.ok:
            # Schema diagnostics can contain untrusted model text: do not log or propagate them.
            raise StateRecommendationError("invalid_output", {**meta, "validation_error_count": len(checked.errors)})
        result = _envelope(checked.result, snapshot, decision, historical)
        status = "passed" if result["recommendation_status"] == "COMPLETED" else "inconsistent_input"
        return StateRecommendationResult(result, {**meta, "validation": status})
