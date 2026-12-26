"""
Stage 01 — Educational Evidence Analysis, as an independently usable internal capability:

    EvidenceSnapshot  ->  build_evidence_analysis_prompt  ->  LLMClient.complete (json mode)
                      ->  parse_evidence_analysis (deterministic validation)  ->  validated result, or an explicit failure

* Provider access goes ONLY through Madar's `ai.llm.LLMClient` (never Gemini directly), exactly like
  ai/quiz_generation.py: the client owns retries, back-off and error normalisation.
* ONE model call. There is no corrective regeneration here: output that violates the contract is rejected and the
  stage fails explicitly; the caller (a future worker) decides whether to run the stage again. A failed or invalid
  stage output is never returned as a result, so nothing downstream can receive it.
* It reads no database and writes none: it takes a snapshot, returns a validated dict. It is NOT wired into
  `ai.dispatch` / `ai.processing` / `AIOperation` — Stage 02 does not exist yet, and shipping Stage 01 alone as a
  user-visible "success" would present an incomplete pipeline as a finished feature. See the work-unit report for the
  integration points.
* It does not produce or recommend an educational state, a confidence value, an intervention or a quiz; the schema
  has no field for any of them, and the validator rejects extras.

Failures never leak provider detail: the message is chosen from a fixed table (safe to show); the category,
attempts and (capped) validation errors go to `EvidenceAnalysisError.metadata` for operators.
"""
import logging
from dataclasses import dataclass, field

from .evidence_analysis_contract import OUTPUT_JSON_SCHEMA, SCHEMA_VERSION, parse_evidence_analysis
from .evidence_analysis_prompt import (
    PROMPT_ID, PROMPT_VERSION, RUNTIME_TEMPLATE_VERSION, PromptConstructionError, build_evidence_analysis_prompt,
)
from .evidence_snapshot import EvidenceSnapshot
from .agent_llm import get_agent_llm_client
from .llm import LLMError, LLMRequest
from .providers import AIProviderError

log = logging.getLogger(__name__)

_BUSY = "خدمة تحليل الأدلة التعليمية مشغولة حاليًا. حاول مرة أخرى بعد قليل."
_INVALID = "تعذّر إنتاج تحليل صالح للأدلة التعليمية. حاول مرة أخرى."
_GENERIC = "تعذّر إجراء تحليل الأدلة التعليمية الآن."
INVALID_OUTPUT, TRUNCATED, INVALID_SNAPSHOT = "invalid_output", "truncated", "invalid_snapshot"
PROMPT_ERROR = "prompt_construction"
_FAILURE_MESSAGES = {
    "config": "خدمة تحليل الأدلة التعليمية غير مهيأة بعد.",
    "rate_limit": _BUSY, "timeout": _BUSY, "network": _BUSY, "provider": _BUSY,
    INVALID_OUTPUT: _INVALID, TRUNCATED: _INVALID, "malformed_response": _INVALID, "blocked": _INVALID,
    INVALID_SNAPSHOT: _GENERIC, PROMPT_ERROR: _GENERIC,
}
MAX_LOGGED_ERRORS = 5


class EvidenceAnalysisError(AIProviderError):
    """An explicit, categorised Stage 01 failure. `str(exc)` is a fixed Arabic message; `metadata` is for operators."""

    def __init__(self, category, metadata=None):
        super().__init__(_FAILURE_MESSAGES.get(category, _GENERIC))
        self.category = category
        self.metadata = {**(metadata or {}), "validation": "failed", "failure_category": category}


@dataclass(frozen=True)
class EvidenceAnalysisResult:
    """`result` is the validated output object (plain JSON types). `metadata` records HOW it was produced; it
    contains no lesson text and no student evidence."""
    result: dict
    metadata: dict = field(default_factory=dict)


class EvidenceAnalysisService:
    def __init__(self, *, client=None, max_output_tokens=None, temperature=None):
        self._client = client
        self.max_output_tokens = max_output_tokens
        self.temperature = temperature

    def analyze(self, snapshot: EvidenceSnapshot) -> EvidenceAnalysisResult:
        """-> a validated `EvidenceAnalysisResult`, or raises `EvidenceAnalysisError`."""
        if not isinstance(snapshot, EvidenceSnapshot):
            raise EvidenceAnalysisError(INVALID_SNAPSHOT, {"detail": "snapshot must be an EvidenceSnapshot"})
        meta = {
            "prompt_id": PROMPT_ID, "prompt_version": PROMPT_VERSION, "runtime_template_version": RUNTIME_TEMPLATE_VERSION,
            "schema_version": SCHEMA_VERSION, "policy_version": snapshot.policy.version,
            "evidence_snapshot_id": snapshot.snapshot_id, "evidence_sufficiency": snapshot.sufficiency.value,
        }
        try:
            client = self._client or get_agent_llm_client()
        except LLMError as exc:
            log.error("evidence analysis: LLM client unavailable (%s)", exc.category)
            raise EvidenceAnalysisError(exc.category, meta) from exc

        try:
            prompt = build_evidence_analysis_prompt(snapshot)
        except PromptConstructionError as exc:       # nothing is sent when the prompt cannot be built safely
            log.error("evidence analysis: prompt construction failed")
            raise EvidenceAnalysisError(PROMPT_ERROR, meta) from exc
        try:
            response = client.complete(LLMRequest(
                prompt=prompt.user, system=prompt.system, json_output=True,
                response_schema=OUTPUT_JSON_SCHEMA, response_schema_name="madar_stage01_evidence_analysis",
                max_output_tokens=self.max_output_tokens, temperature=self.temperature))
        except LLMError as exc:
            # Transient errors were already retried (bounded) inside the client; whatever survives is final here.
            log.warning("evidence analysis: LLM call failed category=%s", exc.category)
            raise EvidenceAnalysisError(exc.category, {**meta, "provider_attempts": exc.attempts}) from exc

        usage = response.usage
        meta.update({
            "provider": response.provider, "model": response.model, "latency_ms": response.latency_ms,
            "provider_attempts": response.attempts,
            "usage": {"prompt_tokens": usage.prompt_tokens, "output_tokens": usage.output_tokens,
                      "total_tokens": usage.total_tokens} if usage else None,
        })
        if response.truncated:   # an incomplete JSON document is never validated, let alone returned
            log.warning("evidence analysis: truncated output")
            raise EvidenceAnalysisError(TRUNCATED, meta)

        outcome = parse_evidence_analysis(response.text, snapshot)
        if not outcome.ok:
            log.warning("evidence analysis: invalid output errors=%d", len(outcome.errors))
            raise EvidenceAnalysisError(INVALID_OUTPUT, {**meta, "validation_errors": outcome.errors[:MAX_LOGGED_ERRORS]})

        log.info("evidence analysis ok prompt=%s status=%s", PROMPT_ID, outcome.result["analysis_status"])
        return EvidenceAnalysisResult(outcome.result, {**meta, "validation": "passed"})
