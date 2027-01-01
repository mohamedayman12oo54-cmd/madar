"""
OpenAI-compatible Chat Completions adapter for `ai.llm.LLMClient` (Stage 05-A).

Used ONLY by the Intelligent Student Monitoring Agent, through `ai.agent_llm` (its own configuration, its own key). It
is deliberately NOT registered in `ai.llm._CLIENTS`, so `LLM_PROVIDER` / the AI Quiz / the Study Assistant can never
select it by accident, and it never reads a Gemini setting.

* One HTTP attempt per `_complete_once`; retries stay in `LLMClient.complete` (one bounded loop, Retry-After honoured).
* Transport = the existing standard-library transport of `ai.gemini` (no new dependency): redirects are refused so the
  `Authorization` header can never be forwarded elsewhere, and TLS certificates are verified (urllib's default context;
  nothing here disables it).
* Provider differences are handled by an explicit `ProviderCapabilities` profile (structured-output modes, token
  parameter name, sampling parameters). A configured mode the profile does not support is a configuration error, and a
  mode the provider rejects at runtime is an `LLMUnsupportedParameterError`; nothing is ever silently downgraded.
* Provider-side structured output never replaces backend validation: the caller still parses and validates the text.

Unverified against a live account (no credentials exist in the repo, and Stage 05-A forbids live calls): request and
response handling follow the providers' published OpenAI-compatible references and are covered by mocked HTTP only.
"""
import json
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from .gemini import _int_or_none, _parse_retry_after, _urllib_transport
from .llm import (
    LLMAuthError, LLMBadRequestError, LLMBlockedError, LLMClient, LLMConfigError, LLMModelNotFoundError,
    LLMProviderError, LLMQuotaError, LLMRateLimitError, LLMRequest, LLMResponse, LLMResponseError, LLMSettings,
    LLMUnsupportedParameterError, TokenUsage, redact,
)

STRUCTURED_MODES = ("json_schema", "json_object", "none")
REASONING_EFFORTS = ("low", "medium", "high")
TOKEN_PARAMETERS = ("max_tokens", "max_completion_tokens")
_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+\-]{0,199}$")
_KEY_SHAPES = re.compile(r"(?:gsk_|sk-or-v1-|sk-)[A-Za-z0-9_\-]{16,}")
_SCHEMA_NAME_RE = re.compile(r"[^A-Za-z0-9_\-]")
_MAX_ERROR_CHARS = 200
# Stage 05-B: Groq's Cloudflare edge answers 403 "Error 1010 browser_signature_banned" to urllib's default
# "Python-urllib/3.x" User-Agent. A fixed, generic client name is sent instead (no user, host or project detail).
USER_AGENT = "madar-monitoring-agent/1.0"
_META_CHARS = 120


@dataclass(frozen=True)
class ProviderCapabilities:
    """What a provider profile is KNOWN to accept. Model-level support can still differ (e.g. strict JSON Schema only on
    some models): the provider then answers 400 and the call fails as `unsupported_parameter`, never downgraded."""
    profile: str
    structured_output_modes: frozenset
    token_parameter: str = "max_tokens"
    supports_temperature: bool = True
    supports_top_p: bool = True
    supports_strict_schema: bool = False
    # OpenRouter only: route exclusively to upstreams that honour every sent parameter (response_format included).
    require_parameters_routing: bool = False
    # How reasoning is bounded, if at all: "openrouter" = unified `reasoning` object ({"effort"} or {"max_tokens"}),
    # "groq" = `reasoning_effort` (no token budget), None = the profile accepts no reasoning control.
    reasoning_style: str | None = None


PROFILES = {
    "groq": ProviderCapabilities("groq", frozenset(STRUCTURED_MODES), "max_completion_tokens",
                                 supports_strict_schema=True, reasoning_style="groq"),
    "openrouter": ProviderCapabilities("openrouter", frozenset(STRUCTURED_MODES), "max_tokens",
                                       supports_strict_schema=True, require_parameters_routing=True,
                                       reasoning_style="openrouter"),
    # Unknown OpenAI-compatible server: only what virtually every implementation accepts. JSON Schema output must be
    # enabled by choosing a known profile, not assumed.
    "generic": ProviderCapabilities("generic", frozenset({"json_object", "none"}), "max_tokens"),
}
# Hosts trusted by default (server-side configuration only) and the profile each one implies.
DEFAULT_HOST_PROFILES = {"api.groq.com": "groq", "openrouter.ai": "openrouter"}


def _scrub(text, *secrets):
    return _KEY_SHAPES.sub("[redacted]", redact(text, *secrets))


def validate_base_url(base_url, allowed_hosts):
    """-> normalised base URL. HTTPS only, an allow-listed host, no credentials / query / fragment."""
    raw = (base_url or "").strip()
    if not raw:
        raise LLMConfigError("AGENT_LLM_BASE_URL is not set.")
    try:
        parts = urlsplit(raw)
        port = parts.port
    except ValueError:
        raise LLMConfigError("AGENT_LLM_BASE_URL is not a valid URL.") from None
    if parts.scheme != "https":
        raise LLMConfigError("AGENT_LLM_BASE_URL must use https.")
    if not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
        raise LLMConfigError("AGENT_LLM_BASE_URL must be a plain https://host/path URL (no credentials, query or fragment).")
    host = parts.hostname.lower()
    if host not in {h.lower() for h in allowed_hosts}:
        raise LLMConfigError(f"AGENT_LLM_BASE_URL host {host!r} is not in the trusted host list (AGENT_LLM_ALLOWED_HOSTS).")
    netloc = host + (f":{port}" if port else "")
    return f"https://{netloc}{parts.path.rstrip('/')}"


def _error_fields(raw):
    """-> (message, code, type, param) from an OpenAI-style error body; tolerant of anything else."""
    try:
        data = json.loads(raw.decode("utf-8", "replace")) if isinstance(raw, (bytes, bytearray)) else raw
    except ValueError:
        return "", "", "", ""
    err = data.get("error") if isinstance(data, dict) else None
    if isinstance(err, str):
        return err, "", "", ""
    if not isinstance(err, dict):
        return "", "", "", ""
    def pick(key):
        value = err.get(key)
        return str(value) if isinstance(value, (str, int)) and not isinstance(value, bool) else ""

    return pick("message"), pick("code"), pick("type"), pick("param")


_UNSUPPORTED_HINTS = ("response_format", "json_schema", "json_object", "not supported", "unsupported",
                      "does not support", "temperature", "top_p", "max_completion_tokens", "max_tokens")
_PARAMS = {"response_format", "temperature", "top_p", "max_tokens", "max_completion_tokens", "json_schema"}


class OpenAICompatibleClient(LLMClient):
    name = "openai_compatible"

    def __init__(self, *, base_url, api_key, model, allowed_hosts, capabilities, structured_output="json_object",
                 strict_schema=True, temperature=None, top_p=None, llm_settings=None, transport=None,
                 reasoning_effort=None, reasoning_max_tokens=None, **kwargs):
        key = (api_key or "").strip()
        if not key:
            raise LLMConfigError("AGENT_LLM_API_KEY is not set.")
        if any(c.isspace() for c in key) or not key.isprintable():
            raise LLMConfigError("AGENT_LLM_API_KEY contains whitespace or control characters.")
        model = (model or "").strip()
        if not model:
            raise LLMConfigError("AGENT_LLM_MODEL is not set. Choose a model id from the provider's current list; "
                                 "none is assumed by default.")
        if not _MODEL_RE.match(model):
            raise LLMConfigError("AGENT_LLM_MODEL contains invalid characters.")
        if not isinstance(capabilities, ProviderCapabilities):
            raise LLMConfigError("Unknown provider capability profile.")
        if structured_output not in STRUCTURED_MODES:
            raise LLMConfigError(f"AGENT_LLM_STRUCTURED_OUTPUT must be one of: {', '.join(STRUCTURED_MODES)}.")
        if structured_output not in capabilities.structured_output_modes:
            raise LLMConfigError(f"Structured output mode {structured_output!r} is not supported by the "
                                 f"{capabilities.profile!r} profile.")
        if structured_output == "json_schema" and strict_schema and not capabilities.supports_strict_schema:
            raise LLMConfigError(f"Strict JSON Schema output is not supported by the {capabilities.profile!r} profile.")
        if temperature is not None and not capabilities.supports_temperature:
            raise LLMConfigError(f"The {capabilities.profile!r} profile does not accept a temperature; unset it.")
        if top_p is not None and not capabilities.supports_top_p:
            raise LLMConfigError(f"The {capabilities.profile!r} profile does not accept top_p; unset it.")
        if reasoning_effort is not None or reasoning_max_tokens is not None:
            style = capabilities.reasoning_style
            if style is None:
                raise LLMConfigError(f"The {capabilities.profile!r} profile accepts no reasoning control; unset "
                                     "AGENT_LLM_REASONING_EFFORT / AGENT_LLM_REASONING_MAX_TOKENS.")
            if reasoning_effort is not None and reasoning_max_tokens is not None:
                raise LLMConfigError("Set either AGENT_LLM_REASONING_EFFORT or AGENT_LLM_REASONING_MAX_TOKENS, not both.")
            if reasoning_effort is not None and reasoning_effort not in REASONING_EFFORTS:
                raise LLMConfigError(f"AGENT_LLM_REASONING_EFFORT must be one of: {', '.join(REASONING_EFFORTS)}.")
            if reasoning_max_tokens is not None and (style != "openrouter" or reasoning_max_tokens <= 0):
                raise LLMConfigError("AGENT_LLM_REASONING_MAX_TOKENS is supported only by the openrouter profile "
                                     "and must be positive.")
        super().__init__(llm_settings or LLMSettings(), model=model, **kwargs)
        self.reasoning_effort, self.reasoning_max_tokens = reasoning_effort, reasoning_max_tokens
        self.base_url = validate_base_url(base_url, allowed_hosts)
        self.capabilities = capabilities
        self.structured_output = structured_output
        self.strict_schema = bool(strict_schema)
        self.temperature = temperature
        self.top_p = top_p
        self._api_key = key
        # (url, headers, payload, timeout) -> (status, headers, body). Injected in tests; the real one never redirects.
        self._transport = transport or _urllib_transport

    def __repr__(self):  # never include the key
        return f"OpenAICompatibleClient(profile={self.capabilities.profile!r}, model={self.model!r})"

    # -------------------------------------------------------------- request --
    def build_body(self, request: LLMRequest) -> dict:
        if request.media:
            raise LLMUnsupportedParameterError("This adapter does not send media.")
        messages = []
        if request.system.strip():
            messages.append({"role": "system", "content": request.system})
        messages.append({"role": "user", "content": request.prompt})
        body = {"model": self.model, "messages": messages, "stream": False}
        max_tokens = request.max_output_tokens or self.llm_settings.max_output_tokens
        if max_tokens:
            body[self.capabilities.token_parameter] = max_tokens
        temperature = request.temperature if request.temperature is not None else self.temperature
        if temperature is not None:
            if not self.capabilities.supports_temperature:
                raise LLMUnsupportedParameterError("temperature is not supported by this provider profile.")
            body["temperature"] = temperature
        if self.top_p is not None:
            body["top_p"] = self.top_p
        if self.reasoning_max_tokens is not None:
            # The reasoning budget is part of the completion: a cap that cannot also hold the answer would truncate it.
            if not max_tokens or max_tokens <= self.reasoning_max_tokens:
                raise LLMConfigError("The output cap must be larger than AGENT_LLM_REASONING_MAX_TOKENS.")
            body["reasoning"] = {"max_tokens": self.reasoning_max_tokens}
        elif self.reasoning_effort is not None:
            if self.capabilities.reasoning_style == "openrouter":
                body["reasoning"] = {"effort": self.reasoning_effort}
            else:
                body["reasoning_effort"] = self.reasoning_effort
        if request.json_output:
            if self.structured_output == "json_schema":
                if not isinstance(request.response_schema, dict):
                    # Configured strict/schema mode is never downgraded to json_object behind the caller's back.
                    raise LLMUnsupportedParameterError("json_schema output is configured but the request has no schema.")
                name = _SCHEMA_NAME_RE.sub("_", request.response_schema_name or "madar_output")[:64] or "madar_output"
                body["response_format"] = {"type": "json_schema", "json_schema": {
                    "name": name, "schema": request.response_schema, "strict": self.strict_schema}}
            elif self.structured_output == "json_object":
                body["response_format"] = {"type": "json_object"}
            # "none": plain text, parsed and validated locally by the caller.
        if self.capabilities.require_parameters_routing and ("response_format" in body or "reasoning" in body):
            # Only upstreams honouring EVERY sent parameter; none -> an explicit provider error, never a silent drop.
            body["provider"] = {"require_parameters": True}
        return body

    def _complete_once(self, request: LLMRequest) -> LLMResponse:
        url = f"{self.base_url}/chat/completions"
        headers = {"Content-Type": "application/json", "Accept": "application/json",
                   "Authorization": f"Bearer {self._api_key}", "User-Agent": USER_AGENT}
        try:
            payload = json.dumps(self.build_body(request), ensure_ascii=False, allow_nan=False).encode("utf-8")
        except (ValueError, TypeError) as exc:
            raise LLMBadRequestError("The request could not be encoded as JSON/UTF-8.") from exc
        status, resp_headers, raw = self._transport(url, headers, payload, self.llm_settings.timeout_seconds)
        if status != 200:
            raise self._error_for(status, resp_headers, raw)
        return self._parse(raw)

    # --------------------------------------------------------------- errors --
    def _error_for(self, status, headers, raw):
        message, code, etype, param = _error_fields(raw)
        safe = _scrub(message, self._api_key)[:_MAX_ERROR_CHARS]
        detail = f"Provider HTTP {status}" + (f" {code}" if code else "") + (f": {safe}" if safe else "")
        low, code_l = message.lower(), f"{code} {etype}".lower()
        head = bytes(raw[:2000]).lower() if isinstance(raw, (bytes, bytearray)) else b""
        if status == 403 and b"1010" in head and b"cloudflare" in head:
            return LLMUnsupportedParameterError(
                "Provider edge (Cloudflare 1010) refused the client signature; this is not a credential problem.", status=status)
        if status in (401, 403):
            return LLMAuthError(detail, status=status)
        if status == 402 or "insufficient_quota" in code_l or "exceeded your current quota" in low or (
                status == 429 and ("per day" in low or "(tpd)" in low or "(rpd)" in low)):
            # Daily limits (Groq "tokens per day (TPD)") do not reset within any acceptable wait: never retried.
            return LLMQuotaError(detail, status=status)
        if status == 429:
            return LLMRateLimitError(detail, status=status, retry_after=_parse_retry_after(headers.get("retry-after")))
        if "model_not_found" in code_l or "model_decommissioned" in code_l or (
                status == 404 and "model" in low) or ("model" in low and ("does not exist" in low or "not found" in low)):
            return LLMModelNotFoundError(detail, status=status)
        if "json_validate_failed" in code_l:
            # The provider generated text that failed ITS JSON check: an invalid-output event, not a bad request.
            return LLMResponseError(detail, status=status)
        if "context_length_exceeded" in code_l or status == 413:
            return LLMBadRequestError(detail, status=status)
        if status in (400, 422) and (param in _PARAMS or any(h in low for h in _UNSUPPORTED_HINTS)):
            return LLMUnsupportedParameterError(detail, status=status)
        if status == 408 or status >= 500:
            return LLMProviderError(detail, status=status, retryable=True)
        if 400 <= status < 500:
            return LLMBadRequestError(detail, status=status)
        return LLMProviderError(detail, status=status)

    # ------------------------------------------------------------- response --
    def _parse(self, raw) -> LLMResponse:
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError, AttributeError) as exc:
            raise LLMResponseError("The LLM provider returned a response that is not valid JSON.") from exc
        if not isinstance(data, dict):
            raise LLMResponseError("The LLM provider returned an unexpected response shape.")
        if data.get("error"):                              # some gateways report failures inside a 200 body
            code = _error_fields(data)[1]
            status = int(code) if code.isdigit() else 502
            raise self._error_for(status, {}, raw)
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise LLMResponseError("The LLM provider returned no choices.")
        choice = choices[0]
        finish = choice.get("finish_reason") if isinstance(choice.get("finish_reason"), str) else ""
        message = choice.get("message") if isinstance(choice.get("message"), dict) else {}
        refusal = message.get("refusal")
        if isinstance(refusal, str) and refusal.strip():
            raise LLMBlockedError("The model refused the request.")
        if finish == "content_filter":
            raise LLMBlockedError("The provider stopped generation (content_filter).")
        if finish in ("tool_calls", "function_call") or message.get("tool_calls"):
            raise LLMResponseError("The provider answered with a tool call instead of text.")
        content = message.get("content")
        if isinstance(content, list):                       # some servers return content parts
            content = "".join(p.get("text", "") for p in content
                              if isinstance(p, dict) and isinstance(p.get("text"), str))
        text = content if isinstance(content, str) else ""
        truncated = finish == "length"
        if not text.strip() and not truncated:
            raise LLMResponseError("The LLM provider returned an empty response.")
        return LLMResponse(text=text, provider=self.name, model=self.model, finish_reason=finish, truncated=truncated,
                           usage=self._usage(data.get("usage")), provider_metadata=self._metadata(data))

    @staticmethod
    def _usage(meta):
        if not isinstance(meta, dict):
            return None                                     # NOT reported (distinct from zero)
        details = meta.get("completion_tokens_details")
        reasoning = _int_or_none(details.get("reasoning_tokens")) if isinstance(details, dict) else None
        return TokenUsage(prompt_tokens=_int_or_none(meta.get("prompt_tokens")),
                          output_tokens=_int_or_none(meta.get("completion_tokens")),
                          total_tokens=_int_or_none(meta.get("total_tokens")), thinking_tokens=reasoning)

    def _metadata(self, data):
        out = {"profile": self.capabilities.profile, "structured_output": self.structured_output}
        for key, name in (("id", "response_id"), ("model", "served_model"), ("system_fingerprint", "system_fingerprint"),
                          ("provider", "upstream_provider")):
            value = data.get(key)
            if isinstance(value, str) and value:
                out[name] = _scrub(value, self._api_key)[:_META_CHARS]
        return out
