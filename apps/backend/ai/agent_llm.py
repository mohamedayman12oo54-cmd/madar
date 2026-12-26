"""
Independent LLM provider for the Intelligent Student Monitoring Agent (Stage 05-A).

    AGENT_LLM_* settings -> AgentLLMConfig (validated lazily) -> OpenAICompatibleClient (ai/openai_compatible.py)
                                                            -> RecordingClient (usage / latency / budget instrumentation)

Guarantees
* The agent's Stage 01 / 02 / 03 services obtain their client ONLY from `get_agent_llm_client()`. It never returns, wraps
  or falls back to `ai.llm.get_llm_client()` (Gemini: AI Quiz, Study Assistant, transcription keep their own settings).
* Nothing is validated at import / Django start-up: missing agent credentials never stop Django, the workers or any other
  AI feature. Validation happens when an agent client is actually requested, and fails with `LLMConfigError`.
* The API key is never logged, never part of `describe()` / reports / exceptions, and must differ from GEMINI_API_KEY.
* Provider endpoints come from server-side settings only, restricted to an allow-list of HTTPS hosts.
"""
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
from decimal import Decimal, InvalidOperation

from django.conf import settings

from .llm import LLMConfigError, LLMError, LLMSettings
from .openai_compatible import (
    DEFAULT_HOST_PROFILES, PROFILES, STRUCTURED_MODES, TOKEN_PARAMETERS, OpenAICompatibleClient, validate_base_url,
)

SUPPORTED_PROVIDERS = ("openai_compatible",)
DEFAULT_ALLOWED_HOSTS = tuple(DEFAULT_HOST_PROFILES)


def _setting(name, default=""):
    value = getattr(settings, name, default)
    return default if value is None else value


def _text(name, default=""):
    value = _setting(name, default)
    return str(value).strip() if value is not None else default


def _bool(name, default=False):
    value = _setting(name, default)
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    return default if not text else text in ("1", "true", "yes", "on")


def _number(name, default, kind=float, *, minimum=None, maximum=None, allow_blank=False):
    raw = _setting(name, default)
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        if allow_blank:
            return None
        raw = default
    try:
        value = kind(str(raw).strip()) if isinstance(raw, str) else kind(raw)
    except (TypeError, ValueError):
        raise LLMConfigError(f"{name} must be a {'whole ' if kind is int else ''}number.") from None
    if (minimum is not None and value < minimum) or (maximum is not None and value > maximum):
        raise LLMConfigError(f"{name} must be between {minimum} and {maximum}.")
    return value


def _price(name):
    raw = _text(name, "")
    if not raw:
        return None
    try:
        value = Decimal(raw)
    except InvalidOperation:
        raise LLMConfigError(f"{name} must be a decimal number (price per million tokens).") from None
    if value < 0 or not value.is_finite():
        raise LLMConfigError(f"{name} must not be negative.")
    return value


# ------------------------------------------------------------------------------------------------- pricing --
@dataclass(frozen=True)
class ModelPricing:
    """Operator-supplied price metadata. `None` = unknown, never assumed free. Reasoning tokens are assumed to be billed
    inside the reported output tokens (the OpenAI-compatible convention); verify per provider."""
    input_per_million: Decimal | None = None
    output_per_million: Decimal | None = None
    currency: str = "USD"
    source: str = "AGENT_LLM_*_PRICE_PER_MILLION"

    @property
    def known(self):
        return self.input_per_million is not None and self.output_per_million is not None

    def cost(self, input_tokens, output_tokens):
        """-> Decimal, or None when the price or either token count is unknown."""
        if not self.known or input_tokens is None or output_tokens is None:
            return None
        return (Decimal(input_tokens) * self.input_per_million + Decimal(output_tokens) * self.output_per_million) / Decimal(1_000_000)

    def to_dict(self):
        return {"input_per_million": None if self.input_per_million is None else str(self.input_per_million),
                "output_per_million": None if self.output_per_million is None else str(self.output_per_million),
                "currency": self.currency, "source": self.source, "known": self.known}


# -------------------------------------------------------------------------------------------- configuration --
@dataclass(frozen=True)
class AgentLLMConfig:
    provider: str
    base_url: str
    model: str
    profile: str
    allowed_hosts: tuple
    structured_output: str
    strict_schema: bool
    token_parameter: str
    temperature: float | None
    top_p: float | None
    llm_settings: LLMSettings
    pricing: ModelPricing
    evaluation_enabled: bool
    api_key: str = field(default="", repr=False, compare=False)
    reasoning_effort: str | None = None
    reasoning_max_tokens: int | None = None
    stage_max_output_tokens: dict = field(default_factory=dict)

    @classmethod
    def from_settings(cls):
        """Validate the AGENT_LLM_* settings. Raises `LLMConfigError` (never ImproperlyConfigured: nothing here may
        block Django start-up). No network access."""
        provider = _text("AGENT_LLM_PROVIDER", "openai_compatible").lower()
        if provider not in SUPPORTED_PROVIDERS:
            raise LLMConfigError(
                f"AGENT_LLM_PROVIDER {provider!r} is not supported. Supported: {', '.join(SUPPORTED_PROVIDERS)}. "
                "The agent never falls back to the AI Quiz / Gemini provider.")
        api_key = _text("AGENT_LLM_API_KEY", "")
        if not api_key:
            raise LLMConfigError("AGENT_LLM_API_KEY is not set (the agent has its own key; GEMINI_API_KEY is never used).")
        for other in ("GEMINI_API_KEY", "TRANSCRIPT_API_KEY"):
            if api_key == _text(other, "") and api_key:
                raise LLMConfigError("AGENT_LLM_API_KEY must be an agent-specific key, not the AI Quiz / Gemini key.")
        hosts = tuple(h.strip().lower() for h in _text("AGENT_LLM_ALLOWED_HOSTS", ",".join(DEFAULT_ALLOWED_HOSTS)).split(",")
                      if h.strip())
        if not hosts:
            raise LLMConfigError("AGENT_LLM_ALLOWED_HOSTS must list at least one trusted host.")
        base_url = validate_base_url(_text("AGENT_LLM_BASE_URL", ""), hosts)
        host = base_url.split("/")[2].split(":")[0]
        profile = _text("AGENT_LLM_PROFILE", "").lower() or DEFAULT_HOST_PROFILES.get(host, "generic")
        if profile not in PROFILES:
            raise LLMConfigError(f"AGENT_LLM_PROFILE must be one of: {', '.join(sorted(PROFILES))}.")
        structured = _text("AGENT_LLM_STRUCTURED_OUTPUT", "json_object").lower()
        if structured not in STRUCTURED_MODES:
            raise LLMConfigError(f"AGENT_LLM_STRUCTURED_OUTPUT must be one of: {', '.join(STRUCTURED_MODES)}.")
        token_parameter = _text("AGENT_LLM_TOKEN_PARAMETER", "").lower() or PROFILES[profile].token_parameter
        if token_parameter not in TOKEN_PARAMETERS:
            raise LLMConfigError(f"AGENT_LLM_TOKEN_PARAMETER must be one of: {', '.join(TOKEN_PARAMETERS)}.")
        max_output = _number("AGENT_LLM_MAX_OUTPUT_TOKENS", 4096, int, minimum=0, maximum=1_000_000)
        llm_settings = LLMSettings(
            timeout_seconds=_number("AGENT_LLM_TIMEOUT_SECONDS", 60, float, minimum=1, maximum=600),
            max_output_tokens=max_output or None,
            max_retries=_number("AGENT_LLM_MAX_RETRIES", 1, int, minimum=0, maximum=3),
            retry_base_seconds=_number("AGENT_LLM_RETRY_BASE_SECONDS", 1, float, minimum=0, maximum=60),
            retry_max_wait_seconds=_number("AGENT_LLM_RETRY_MAX_WAIT_SECONDS", 30, float, minimum=0, maximum=300),
        )
        pricing = ModelPricing(_price("AGENT_LLM_INPUT_PRICE_PER_MILLION"), _price("AGENT_LLM_OUTPUT_PRICE_PER_MILLION"),
                               _text("AGENT_LLM_PRICE_CURRENCY", "USD") or "USD")
        cfg = cls(
            provider=provider, base_url=base_url, model=_text("AGENT_LLM_MODEL", ""), profile=profile,
            allowed_hosts=hosts, structured_output=structured, strict_schema=_bool("AGENT_LLM_STRICT_SCHEMA", True),
            token_parameter=token_parameter,
            temperature=_number("AGENT_LLM_TEMPERATURE", "0", float, minimum=0, maximum=2, allow_blank=True),
            top_p=_number("AGENT_LLM_TOP_P", "", float, minimum=0, maximum=1, allow_blank=True),
            llm_settings=llm_settings, pricing=pricing,
            evaluation_enabled=_bool("AGENT_LLM_EVALUATION_ENABLED", False), api_key=api_key,
            reasoning_effort=_text("AGENT_LLM_REASONING_EFFORT", "").lower() or None,
            reasoning_max_tokens=_number("AGENT_LLM_REASONING_MAX_TOKENS", "", int, minimum=1, maximum=100_000,
                                         allow_blank=True),
            stage_max_output_tokens=stage_output_limits())
        if cfg.reasoning_max_tokens is not None:
            for stage in STAGES:
                cap = cfg.stage_max_output_tokens.get(stage) or max_output
                if not cap or cap <= cfg.reasoning_max_tokens:
                    raise LLMConfigError(f"The {stage} output cap must be larger than AGENT_LLM_REASONING_MAX_TOKENS.")
        cfg.build_client()          # full adapter-level validation (model id, capability/mode compatibility); no I/O
        return cfg

    def capabilities(self):
        return replace(PROFILES[self.profile], token_parameter=self.token_parameter)

    def build_client(self, *, transport=None, sleep=None, model=None):
        kwargs = {"sleep": sleep} if sleep is not None else {}
        return OpenAICompatibleClient(
            base_url=self.base_url, api_key=self.api_key, model=model or self.model, allowed_hosts=self.allowed_hosts,
            capabilities=self.capabilities(), structured_output=self.structured_output, strict_schema=self.strict_schema,
            temperature=self.temperature, top_p=self.top_p, llm_settings=self.llm_settings, transport=transport,
            reasoning_effort=self.reasoning_effort, reasoning_max_tokens=self.reasoning_max_tokens, **kwargs)

    def describe(self):
        """Safe summary for logs/reports: never the key."""
        s = self.llm_settings
        return {"provider": self.provider, "profile": self.profile, "base_url": self.base_url, "model": self.model,
                "api_key": "configured (value not shown)", "structured_output": self.structured_output,
                "strict_schema": self.strict_schema, "token_parameter": self.token_parameter,
                "max_output_tokens": s.max_output_tokens, "temperature": self.temperature, "top_p": self.top_p,
                "timeout_seconds": s.timeout_seconds, "max_retries": s.max_retries,
                "retry_max_wait_seconds": s.retry_max_wait_seconds, "pricing": self.pricing.to_dict(),
                "reasoning_effort": self.reasoning_effort, "reasoning_max_tokens": self.reasoning_max_tokens,
                "stage_max_output_tokens": dict(self.stage_max_output_tokens),
                "evaluation_enabled": self.evaluation_enabled}


STAGES = ("stage_01", "stage_02", "stage_03")


def stage_output_limits():
    """{stage: output cap} from AGENT_LLM_STAGE01/02/03_MAX_OUTPUT_TOKENS; a blank stage is absent (the global
    AGENT_LLM_MAX_OUTPUT_TOKENS applies). Independent of credentials. Raises LLMConfigError on an invalid value."""
    out = {}
    for stage in STAGES:
        value = _number(f"AGENT_LLM_STAGE{stage[-2:]}_MAX_OUTPUT_TOKENS", "", int, minimum=1, maximum=1_000_000,
                        allow_blank=True)
        if value is not None:
            out[stage] = value
    return out


def get_agent_llm_client(**kwargs):
    """The Monitoring Agent's own client. Raises `LLMConfigError` when it cannot be built; never falls back."""
    return AgentLLMConfig.from_settings().build_client(**kwargs)


def configuration_problem():
    """-> None when the agent provider is configured, else a safe one-line reason (no secret)."""
    try:
        AgentLLMConfig.from_settings()
    except LLMError as exc:
        return str(exc)
    return None


def check_agent_llm_config(app_configs=None, **kwargs):
    """Django system check. Only a WARNING, and only when the agent or live evaluation is switched on: a missing key must
    never block start-up of Django, the workers or the other AI features."""
    from django.core.checks import Warning

    if not (_bool("AGENT_FEATURE_ENABLED", False) or _bool("AGENT_LLM_EVALUATION_ENABLED", False)):
        return []
    problem = configuration_problem()
    if problem is None:
        return []
    return [Warning(f"Monitoring Agent LLM provider is not usable: {problem}",
                    hint="Set the AGENT_LLM_* variables (see ai/AGENT_EVALUATION.md). Agent runs fail explicitly until then.",
                    id="ai.W001")]


# ------------------------------------------------------------------------------------------ instrumentation --
@dataclass
class CallRecord:
    """One logical `complete()` call (it may contain several HTTP attempts). Counts the provider did not report stay
    None: missing usage is never recorded as zero, and nothing is estimated here."""
    run_id: str
    stage: str
    provider: str
    model: str
    requests: int = 0
    retries: int = 0
    latency_ms: int = 0
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    reasoning_tokens: int | None = None
    usage_reported: bool = False
    finish_reason: str = ""
    truncated: bool = False
    outcome: str = "ok"                  # ok | error
    error_category: str = ""
    validation: str = ""                 # filled from the stage's own metadata afterwards
    prompt_version: str = ""
    policy_version: str = ""

    def to_dict(self):
        return asdict(self)


class RecordingClient:
    """Wraps any client with `.complete(request)`. Records metadata only (never prompt/response text or key). An optional
    `budget` (see ai/agent_eval.py) is reserved BEFORE dispatch and settled after; a refused reservation raises before any
    request is sent."""

    def __init__(self, inner, *, run_id="", budget=None, clock=time.monotonic, pacer=None):
        self.inner, self.run_id, self.budget, self._clock, self.pacer = inner, run_id, budget, clock, pacer
        self.records, self.stage_label = [], ""

    @property
    def name(self):
        return getattr(self.inner, "name", "unknown")

    @property
    def model(self):
        return getattr(self.inner, "model", "unknown")

    @contextmanager
    def stage(self, label):
        previous, self.stage_label = self.stage_label, label
        try:
            yield self
        finally:
            self.stage_label = previous

    def complete(self, request):
        reservation = self.budget.reserve(request) if self.budget is not None else None
        if self.pacer is not None:
            self.pacer.wait()                           # rate-limit pacing BEFORE the request, never inside retries
        record = CallRecord(self.run_id, self.stage_label, self.name, self.model)
        started = self._clock()
        try:
            response = self.inner.complete(request)
        except Exception as exc:
            record.outcome, record.error_category = "error", getattr(exc, "category", None) or "unexpected"
            record.requests = getattr(exc, "attempts", 1) or 1
            record.retries = record.requests - 1
            record.latency_ms = int((self._clock() - started) * 1000)
            self.records.append(record)
            if self.budget is not None:
                self.budget.settle(reservation, attempts=record.requests, usage=None)
            raise
        record.requests = getattr(response, "attempts", 1) or 1
        record.retries = record.requests - 1
        record.latency_ms = getattr(response, "latency_ms", 0) or int((self._clock() - started) * 1000)
        usage = getattr(response, "usage", None)
        if usage is not None:
            record.usage_reported = any(v is not None for v in (usage.prompt_tokens, usage.output_tokens, usage.total_tokens))
            record.input_tokens, record.output_tokens = usage.prompt_tokens, usage.output_tokens
            record.total_tokens, record.reasoning_tokens = usage.total_tokens, usage.thinking_tokens
        record.finish_reason, record.truncated = getattr(response, "finish_reason", ""), bool(getattr(response, "truncated", False))
        self.records.append(record)
        if self.budget is not None:
            self.budget.settle(reservation, attempts=record.requests, usage=usage)
        return response

    def records_for(self, stage):
        return [r for r in self.records if r.stage == stage]


class Pacer:
    """Minimum interval between dispatched calls (e.g. a free tier's tokens-per-minute window). Shared by a whole
    evaluation run. Injectable clock/sleep for tests."""

    def __init__(self, min_interval_seconds, *, clock=time.monotonic, sleep=time.sleep):
        self.interval, self._clock, self._sleep, self._last = float(min_interval_seconds), clock, sleep, None
        self.waited_seconds = 0.0

    def wait(self):
        now = self._clock()
        if self._last is not None:
            delay = self.interval - (now - self._last)
            if delay > 0:
                self._sleep(delay)
                self.waited_seconds += delay
                now = self._clock()
        self._last = now


def summarize_usage(records, pricing=None):
    """Aggregate CallRecords. Token totals are only summed over records that reported them; `usage_complete` says whether
    every call did. Cost is ESTIMATED (operator price metadata x reported usage) or UNKNOWN; never fabricated."""
    records = list(records)
    reported = [r for r in records if r.usage_reported and r.input_tokens is not None and r.output_tokens is not None]
    out = {
        "calls": len(records), "requests": sum(r.requests for r in records), "retries": sum(r.retries for r in records),
        "errors": sum(r.outcome != "ok" for r in records), "latency_ms_total": sum(r.latency_ms for r in records),
        "latency_ms_max": max((r.latency_ms for r in records), default=0),
        "usage_complete": bool(records) and len(reported) == len(records),
        "calls_without_usage": len(records) - len(reported),
        "input_tokens": sum(r.input_tokens for r in reported) if reported else None,
        "output_tokens": sum(r.output_tokens for r in reported) if reported else None,
        "total_tokens": sum((r.total_tokens if r.total_tokens is not None else r.input_tokens + r.output_tokens)
                            for r in reported) if reported else None,
        "reasoning_tokens": (sum(r.reasoning_tokens for r in reported if r.reasoning_tokens is not None)
                             if any(r.reasoning_tokens is not None for r in reported) else None),
        "token_counts": "REPORTED_BY_PROVIDER" if reported else ("NOT_REPORTED" if records else "NO_CALLS"),
    }
    cost = None
    if pricing is not None and pricing.known and out["usage_complete"]:
        cost = pricing.cost(out["input_tokens"], out["output_tokens"])
    out["cost"] = {"status": "ESTIMATED" if cost is not None else ("NO_CALLS" if not records else "UNKNOWN"),
                   "amount": None if cost is None else str(cost.quantize(Decimal("0.000001"))),
                   "currency": pricing.currency if pricing is not None else None,
                   "reason": None if cost is not None else (
                       "no provider calls" if not records else "price metadata missing" if pricing is None or not pricing.known
                       else "provider usage not reported for every call")}
    return out
