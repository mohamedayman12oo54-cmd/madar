"""Stage 05-A: the Monitoring Agent's independent provider (config, OpenAI-compatible adapter, routing, instrumentation).

Mocked HTTP only. Every test runs with urllib's opener patched to fail, so no test can reach a network."""
import json
import re
from decimal import Decimal
from pathlib import Path
from unittest import mock

from django.test import SimpleTestCase, override_settings

from . import agent_llm, evidence_analysis, evidence_intervention, evidence_state
from . import evidence_testing as fx
from .agent_eval import MockLLMClient
from .agent_eval_dataset import BY_ID
from .agent_llm import AgentLLMConfig, ModelPricing, RecordingClient, check_agent_llm_config, summarize_usage
from .agent_models import AgentRun
from .agent_pipeline import run_stages
from .evidence_analysis_contract import OUTPUT_JSON_SCHEMA as S1_SCHEMA
from .evidence_intervention_contract import OUTPUT_JSON_SCHEMA as S3_SCHEMA
from .evidence_state_contract import OUTPUT_JSON_SCHEMA as S2_SCHEMA
from .gemini import GeminiClient, _urllib_transport
from .llm import (
    _CLIENTS, LLMAuthError, LLMBlockedError, LLMConfigError, LLMModelNotFoundError, LLMProviderError, LLMQuotaError,
    LLMRateLimitError, LLMRequest, LLMResponse, LLMResponseError, LLMSettings, LLMTimeoutError,
    LLMUnsupportedParameterError, TokenUsage, get_llm_client,
)
from .openai_compatible import PROFILES, OpenAICompatibleClient

HERE = Path(__file__).parent
KEY = "gsk_test0123456789abcdefTESTKEY"
GROQ = {"AGENT_LLM_API_KEY": KEY, "AGENT_LLM_BASE_URL": "https://api.groq.com/openai/v1", "AGENT_LLM_MODEL": "test-model"}


def completion(text='{"ok": true}', *, finish="stop", usage=True, **extra):
    body = {"id": "chatcmpl-1", "model": "test-model", "choices": [
        {"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": finish}], **extra}
    if usage:
        body["usage"] = {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150,
                         "completion_tokens_details": {"reasoning_tokens": 10}}
    return json.dumps(body).encode()


def err(message, code="", status_type="invalid_request_error", param=None):
    return json.dumps({"error": {"message": message, "type": status_type, "code": code, "param": param}}).encode()


class Transport:
    """Scripted (status, headers, body) answers; records every call. An exception instance is raised."""

    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []

    def __call__(self, url, headers, payload, timeout):
        self.calls.append({"url": url, "headers": headers, "body": json.loads(payload), "timeout": timeout})
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def ok(body=None, headers=None):
    return 200, headers or {}, body if body is not None else completion()


def client(transport, *, profile="groq", structured="json_object", retries=1, max_wait=30, **kw):
    return OpenAICompatibleClient(
        base_url="https://api.groq.com/openai/v1" if profile != "openrouter" else "https://openrouter.ai/api/v1",
        api_key=KEY, model="test-model", allowed_hosts=("api.groq.com", "openrouter.ai"), capabilities=PROFILES[profile],
        structured_output=structured, llm_settings=LLMSettings(max_retries=retries, retry_max_wait_seconds=max_wait,
                                                               max_output_tokens=512),
        transport=transport, sleep=kw.pop("sleep", lambda s: None), random_fn=lambda: 1.0, **kw)


class NoNetwork(SimpleTestCase):
    def setUp(self):
        patcher = mock.patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("network access in a test"))
        patcher.start()
        self.addCleanup(patcher.stop)


# ------------------------------------------------------------------------------------------------- config --
class Configuration(NoNetwork):
    def test_missing_credentials_are_a_lazy_config_error_not_a_startup_failure(self):
        with self.assertRaises(LLMConfigError):
            AgentLLMConfig.from_settings()           # Django itself started fine (this test is running)
        self.assertIsNotNone(agent_llm.configuration_problem())

    def test_system_check_is_silent_while_disabled_and_only_warns_when_enabled(self):
        self.assertEqual(check_agent_llm_config(), [])
        with override_settings(AGENT_FEATURE_ENABLED=True):
            warnings = check_agent_llm_config()
        self.assertEqual([w.id for w in warnings], ["ai.W001"])
        self.assertEqual(warnings[0].level, 30)       # WARNING, never ERROR: start-up is never blocked
        with override_settings(AGENT_LLM_EVALUATION_ENABLED=True, **GROQ):
            self.assertEqual(check_agent_llm_config(), [])

    @override_settings(**GROQ)
    def test_valid_groq_configuration(self):
        cfg = AgentLLMConfig.from_settings()
        self.assertEqual((cfg.provider, cfg.profile, cfg.token_parameter), ("openai_compatible", "groq", "max_completion_tokens"))
        self.assertEqual(cfg.llm_settings.max_retries, 1)
        self.assertEqual(cfg.llm_settings.max_output_tokens, 4096)
        self.assertEqual(cfg.temperature, 0.0)
        self.assertNotIn(KEY, json.dumps(cfg.describe(), default=str))
        self.assertNotIn(KEY, repr(cfg))
        self.assertNotIn(KEY, repr(cfg.build_client()))

    @override_settings(AGENT_LLM_API_KEY="sk-or-v1-abcdefabcdefabcdef", AGENT_LLM_BASE_URL="https://openrouter.ai/api/v1/",
                       AGENT_LLM_MODEL="meta-llama/llama-3.3-70b-instruct:free", AGENT_LLM_TEMPERATURE="")
    def test_openrouter_profile_model_ids_and_blank_temperature(self):
        cfg = AgentLLMConfig.from_settings()
        self.assertEqual((cfg.profile, cfg.base_url, cfg.temperature), ("openrouter", "https://openrouter.ai/api/v1", None))

    def test_invalid_configurations_fail_clearly(self):
        cases = {
            "AGENT_LLM_BASE_URL": ["http://api.groq.com/openai/v1", "https://evil.example.com/v1",
                                   "https://user:pw@api.groq.com/v1", "https://api.groq.com/v1?x=1", "not a url"],
            "AGENT_LLM_MODEL": ["", "bad model", "x" * 300],
            "AGENT_LLM_TEMPERATURE": ["hot", "3"],
            "AGENT_LLM_MAX_RETRIES": ["9", "x"],
            "AGENT_LLM_PROVIDER": ["gemini", "anthropic"],
            "AGENT_LLM_PROFILE": ["unknown"],
            "AGENT_LLM_STRUCTURED_OUTPUT": ["xml"],
            "AGENT_LLM_TOKEN_PARAMETER": ["max_output"],
            "AGENT_LLM_INPUT_PRICE_PER_MILLION": ["-1", "abc"],
        }
        for name, values in cases.items():
            for value in values:
                with self.subTest(setting=name, value=value), override_settings(**{**GROQ, name: value}):
                    with self.assertRaises(LLMConfigError):
                        AgentLLMConfig.from_settings()

    def test_unlisted_host_needs_explicit_allow_list_and_generic_profile_limits_modes(self):
        custom = {**GROQ, "AGENT_LLM_BASE_URL": "https://llm.internal.example/v1"}
        with override_settings(**custom), self.assertRaises(LLMConfigError):
            AgentLLMConfig.from_settings()
        with override_settings(**custom, AGENT_LLM_ALLOWED_HOSTS="llm.internal.example"):
            self.assertEqual(AgentLLMConfig.from_settings().profile, "generic")
        with override_settings(**custom, AGENT_LLM_ALLOWED_HOSTS="llm.internal.example",
                               AGENT_LLM_STRUCTURED_OUTPUT="json_schema"), self.assertRaises(LLMConfigError):
            AgentLLMConfig.from_settings()            # not supported by "generic": refused, never downgraded

    def test_the_agent_never_reuses_the_ai_quiz_key(self):
        with override_settings(**GROQ, GEMINI_API_KEY=KEY), self.assertRaises(LLMConfigError) as ctx:
            AgentLLMConfig.from_settings()
        self.assertNotIn(KEY, str(ctx.exception))

    def test_settings_and_env_example_document_safe_defaults(self):
        text = (HERE.parent / "config" / "settings.py").read_text(encoding="utf-8")
        self.assertIn('AGENT_LLM_EVALUATION_ENABLED = env_bool("AGENT_LLM_EVALUATION_ENABLED", False)', text)
        self.assertRegex(text, r'if "test" in sys.argv:\n    # Hermetic tests[^\n]*\n(?:    #[^\n]*\n)*    AGENT_LLM_API_KEY = ""')
        self.assertIn('AGENT_LLM_REASONING_EFFORT = AGENT_LLM_REASONING_MAX_TOKENS = ""', text)   # local tuning never leaks
        example = (HERE.parent / ".env.example").read_text(encoding="utf-8")
        for name in ("AGENT_LLM_PROVIDER", "AGENT_LLM_BASE_URL", "AGENT_LLM_API_KEY", "AGENT_LLM_MODEL",
                     "AGENT_LLM_TIMEOUT_SECONDS", "AGENT_LLM_MAX_RETRIES", "AGENT_LLM_TEMPERATURE",
                     "AGENT_LLM_EVALUATION_ENABLED", "AGENT_LLM_MAX_OUTPUT_TOKENS"):
            self.assertRegex(example, rf"# {name}=", name)
        self.assertNotRegex(example, r"(?m)^AGENT_LLM_API_KEY=\S")     # never a real value


# ------------------------------------------------------------------------------------------------ adapter --
class RequestShape(NoNetwork):
    def test_chat_completion_request(self):
        t = Transport(ok())
        client(t).complete(LLMRequest(prompt="user text", system="system text", json_output=True))
        call = t.calls[0]
        self.assertEqual(call["url"], "https://api.groq.com/openai/v1/chat/completions")
        self.assertEqual(call["headers"]["Authorization"], f"Bearer {KEY}")
        body = call["body"]
        self.assertEqual(body["messages"], [{"role": "system", "content": "system text"},
                                            {"role": "user", "content": "user text"}])
        self.assertEqual((body["model"], body["max_completion_tokens"], body["stream"]), ("test-model", 512, False))
        self.assertEqual(body["response_format"], {"type": "json_object"})
        self.assertNotIn("temperature", body)

    def test_json_schema_mode_sends_the_authoritative_schema_strictly(self):
        t = Transport(ok())
        client(t, structured="json_schema", temperature=0).complete(LLMRequest(
            prompt="p", json_output=True, response_schema=S2_SCHEMA, response_schema_name="madar_stage02_state_recommendation"))
        fmt = t.calls[0]["body"]["response_format"]
        self.assertEqual(fmt["type"], "json_schema")
        self.assertEqual(fmt["json_schema"], {"name": "madar_stage02_state_recommendation", "schema": S2_SCHEMA, "strict": True})
        self.assertEqual(t.calls[0]["body"]["temperature"], 0)

    def test_json_schema_mode_without_a_schema_is_refused_before_sending(self):
        t = Transport()
        with self.assertRaises(LLMUnsupportedParameterError):
            client(t, structured="json_schema").complete(LLMRequest(prompt="p", json_output=True))
        self.assertEqual(t.calls, [])

    def test_openrouter_requires_parameter_support_and_uses_max_tokens(self):
        t = Transport(ok())
        client(t, profile="openrouter").complete(LLMRequest(prompt="p", json_output=True))
        body = t.calls[0]["body"]
        self.assertEqual(body["provider"], {"require_parameters": True})
        self.assertEqual(body["max_tokens"], 512)

    def test_text_mode_sends_no_response_format(self):
        t = Transport(ok())
        client(t, structured="none").complete(LLMRequest(prompt="p", json_output=True))
        self.assertNotIn("response_format", t.calls[0]["body"])

    def test_media_is_refused(self):
        with self.assertRaises(LLMUnsupportedParameterError):
            client(Transport()).complete(LLMRequest(prompt="p", media=(("audio/wav", b"x"),)))

    def test_default_transport_is_the_existing_no_redirect_tls_verifying_one(self):
        c = OpenAICompatibleClient(base_url="https://api.groq.com/openai/v1", api_key=KEY, model="m",
                                   allowed_hosts=("api.groq.com",), capabilities=PROFILES["groq"])
        self.assertIs(c._transport, _urllib_transport)
        source = (HERE / "openai_compatible.py").read_text(encoding="utf-8")
        self.assertNotRegex(source, r"CERT_NONE|_create_unverified_context|check_hostname\s*=\s*False|verify\s*=\s*False")


class ResponseParsing(NoNetwork):
    def test_success_with_usage_reasoning_tokens_and_metadata(self):
        r = client(Transport(ok(completion("hello", system_fingerprint="fp_1")))).complete(LLMRequest(prompt="p"))
        self.assertEqual((r.text, r.provider, r.finish_reason, r.truncated, r.attempts), ("hello", "openai_compatible", "stop", False, 1))
        self.assertEqual(r.usage, TokenUsage(120, 30, 150, 10))
        self.assertEqual(r.provider_metadata["response_id"], "chatcmpl-1")
        self.assertEqual(r.provider_metadata["system_fingerprint"], "fp_1")

    def test_missing_usage_is_none_not_zero(self):
        r = client(Transport(ok(completion(usage=False)))).complete(LLMRequest(prompt="p"))
        self.assertIsNone(r.usage)

    def test_output_token_exhaustion_is_flagged_as_truncated(self):
        r = client(Transport(ok(completion('{"a": ', finish="length")))).complete(LLMRequest(prompt="p"))
        self.assertTrue(r.truncated)
        r = client(Transport(ok(completion("", finish="length")))).complete(LLMRequest(prompt="p"))
        self.assertEqual((r.text, r.truncated), ("", True))

    def test_unusable_answers(self):
        cases = [
            (completion(""), LLMResponseError),
            (b"<html>gateway</html>", LLMResponseError),
            (json.dumps({"choices": []}).encode(), LLMResponseError),
            (json.dumps({"choices": [{"message": {"content": None, "refusal": "I can't"}, "finish_reason": "stop"}]}).encode(),
             LLMBlockedError),
            (completion("x", finish="content_filter"), LLMBlockedError),
            (json.dumps({"choices": [{"message": {"content": None, "tool_calls": [{}]}, "finish_reason": "tool_calls"}]}).encode(),
             LLMResponseError),
            (json.dumps({"error": {"message": "upstream", "code": 502}}).encode(), LLMProviderError),
        ]
        for body, error in cases:
            with self.subTest(body=body[:60]), self.assertRaises(error):
                client(Transport(ok(body), ok(body)), retries=0).complete(LLMRequest(prompt="p"))


class Errors(NoNetwork):
    def run_client(self, *answers, retries=1, max_wait=30):
        t, sleeps = Transport(*answers), []
        c = client(t, retries=retries, max_wait=max_wait, sleep=sleeps.append)
        return c, t, sleeps

    def test_classification(self):
        cases = [
            ((401, {}, err("Invalid API Key", "invalid_api_key")), LLMAuthError, "auth"),
            ((403, {}, err("forbidden")), LLMAuthError, "auth"),
            ((402, {}, err("Insufficient credits")), LLMQuotaError, "quota"),
            ((429, {}, err("You exceeded your current quota", "insufficient_quota")), LLMQuotaError, "quota"),
            ((404, {}, err("The model `x` does not exist", "model_not_found")), LLMModelNotFoundError, "invalid_model"),
            ((400, {}, err("model decommissioned", "model_decommissioned")), LLMModelNotFoundError, "invalid_model"),
            ((400, {}, err("response_format json_schema is not supported", param="response_format")),
             LLMUnsupportedParameterError, "unsupported_parameter"),
            ((400, {}, err("Failed to generate JSON", "json_validate_failed")), LLMResponseError, "malformed_response"),
            ((400, {}, err("context too long", "context_length_exceeded")), Exception, "bad_request"),
        ]
        for answer, error, category in cases:
            c, t, sleeps = self.run_client(answer, ok())
            with self.subTest(status=answer[0], category=category), self.assertRaises(error) as ctx:
                c.complete(LLMRequest(prompt="p"))
            self.assertEqual(ctx.exception.category, category)
            self.assertEqual(len(t.calls), 1)               # permanent errors are never retried
            self.assertEqual(sleeps, [])

    def test_rate_limit_honours_retry_after_and_is_bounded(self):
        c, t, sleeps = self.run_client((429, {"retry-after": "2"}, err("Rate limit reached", "rate_limit_exceeded")), ok())
        r = c.complete(LLMRequest(prompt="p"))
        self.assertEqual((r.attempts, sleeps, len(t.calls)), (2, [2.0], 2))
        c, t, sleeps = self.run_client(*[(429, {"retry-after": "1"}, err("rate"))] * 3)
        with self.assertRaises(LLMRateLimitError) as ctx:
            c.complete(LLMRequest(prompt="p"))
        self.assertEqual((ctx.exception.attempts, len(t.calls)), (2, 2))        # 1 + AGENT_LLM_MAX_RETRIES(1)

    def test_retry_after_longer_than_the_cap_fails_fast(self):
        c, t, sleeps = self.run_client((429, {"retry-after": "600"}, err("rate")), ok(), max_wait=30)
        with self.assertRaises(LLMRateLimitError):
            c.complete(LLMRequest(prompt="p"))
        self.assertEqual((len(t.calls), sleeps), (1, []))

    def test_transient_failures_and_timeouts_are_retried_within_the_bound(self):
        c, t, _ = self.run_client((503, {}, err("overloaded")), ok())
        self.assertEqual(c.complete(LLMRequest(prompt="p")).attempts, 2)
        c, t, _ = self.run_client(LLMTimeoutError("t"), LLMTimeoutError("t"), ok())
        with self.assertRaises(LLMTimeoutError):
            c.complete(LLMRequest(prompt="p"))
        self.assertEqual(len(t.calls), 2)
        c, t, _ = self.run_client((500, {}, b""), ok(), retries=0)
        with self.assertRaises(LLMProviderError):
            c.complete(LLMRequest(prompt="p"))
        self.assertEqual(len(t.calls), 1)

    def test_secrets_echoed_by_a_provider_are_redacted(self):
        echoed = err(f"Invalid API Key {KEY} and sk-or-v1-0123456789abcdefghij")
        c, _, _ = self.run_client((401, {}, echoed))
        with self.assertRaises(LLMAuthError) as ctx:
            c.complete(LLMRequest(prompt="p"))
        self.assertNotIn(KEY, str(ctx.exception))
        self.assertNotIn("sk-or-v1-0123456789abcdefghij", str(ctx.exception))


# ------------------------------------------------------------------------------------------------ routing --
class Reply:
    def __init__(self):
        self.requests = []

    def complete(self, request):
        self.requests.append(request)
        raise LLMTimeoutError("scripted")


class Routing(NoNetwork):
    def test_stage_services_use_the_agent_client_and_never_the_global_one(self):
        snap = fx.high_attendance_low_academic()
        for module, call in (
                (evidence_analysis, lambda: evidence_analysis.EvidenceAnalysisService().analyze(snap)),
                (evidence_state, lambda: evidence_state.StateRecommendationService().recommend(snap, fx.empty_output(snap))),
        ):
            fake = Reply()
            with self.subTest(module=module.__name__), \
                    mock.patch("ai.llm.get_llm_client", side_effect=AssertionError("global client used")), \
                    mock.patch.object(module, "get_agent_llm_client", return_value=fake), self.assertRaises(Exception):
                call()
            self.assertEqual(len(fake.requests), 1)
        for module in (evidence_analysis, evidence_state, evidence_intervention):
            source = Path(module.__file__).read_text(encoding="utf-8")
            self.assertNotIn("get_llm_client()", source.replace("get_agent_llm_client()", ""), module.__name__)

    def test_without_agent_configuration_the_pipeline_fails_explicitly_and_never_falls_back_to_gemini(self):
        with override_settings(LLM_PROVIDER="gemini", GEMINI_API_KEY="AIzaFAKEFAKEFAKEFAKEFAKEFAKE", GEMINI_MODEL="g"), \
                mock.patch.object(GeminiClient, "_complete_once", side_effect=AssertionError("Gemini used")):
            out = run_stages(fx.high_attendance_low_academic(), BY_ID["dev-05-engaged-low-academic"].context())
        self.assertEqual((out.status, out.failure_stage, out.failure_category), (AgentRun.Status.FAILED, "stage_01", "config"))
        self.assertFalse(out.metadata["stage_01"]["provider_called"])

    @override_settings(**GROQ, AGENT_LLM_STRUCTURED_OUTPUT="json_schema", LLM_PROVIDER="gemini",
                       GEMINI_API_KEY="AIzaFAKEFAKEFAKEFAKEFAKEFAKE", GEMINI_MODEL="gemini-model-should-not-appear")
    def test_end_to_end_through_settings_adapter_and_all_three_stages(self):
        case = BY_ID["dev-05-engaged-low-academic"]
        reference = MockLLMClient(case)
        seen = []

        def transport(url, headers, payload, timeout):
            body = json.loads(payload)
            schema = body["response_format"]["json_schema"]
            seen.append((schema["name"], schema["schema"], headers["Authorization"], timeout))
            self.assertTrue(url.startswith("https://api.groq.com/openai/v1/"))       # AGENT_LLM_BASE_URL
            self.assertEqual(body["model"], "test-model")                             # AGENT_LLM_MODEL, never GEMINI_MODEL
            self.assertEqual(headers["Authorization"], f"Bearer {KEY}")               # AGENT_LLM_API_KEY
            self.assertNotIn("AIza", payload.decode())
            answer = reference.complete(LLMRequest(prompt="x", json_output=True, response_schema_name=schema["name"]))
            return 200, {}, completion(answer.text)

        with mock.patch("ai.openai_compatible._urllib_transport", transport), \
                mock.patch("ai.llm.get_llm_client", side_effect=AssertionError("global client used")):
            out = run_stages(case.snapshot(), case.context(), run_id="t-1")
        self.assertEqual(out.status, AgentRun.Status.COMPLETED)
        self.assertEqual([s[0] for s in seen], ["madar_stage01_evidence_analysis", "madar_stage02_state_recommendation",
                                                "madar_stage03_intervention_plan"])
        self.assertEqual([s[1] for s in seen], [S1_SCHEMA, S2_SCHEMA, S3_SCHEMA])        # authoritative, not weakened
        self.assertEqual({s[3] for s in seen}, {60.0})
        for stage in ("stage_01", "stage_02", "stage_03"):
            calls = out.metadata[stage]["llm_calls"]
            self.assertEqual(len(calls), 1)
            self.assertEqual((calls[0]["provider"], calls[0]["input_tokens"], calls[0]["reasoning_tokens"], calls[0]["run_id"]),
                             ("openai_compatible", 120, 10, "t-1"))
        self.assertNotIn(KEY, json.dumps(out.metadata, default=str))
        self.assertEqual(out.stage_three["plan_execution_status"], "NOT_EXECUTED")


class GeminiUnchanged(NoNetwork):
    @override_settings(AGENT_FEATURE_ENABLED=True, AGENT_LLM_API_KEY="", AI_PROVIDER="llm", QUIZ_LANGUAGE="ar-msa",
                       LLM_PROVIDER="gemini", GEMINI_API_KEY="AIzaFAKEFAKEFAKEFAKEFAKEFAKE", GEMINI_MODEL="g")
    def test_missing_agent_credentials_do_not_affect_other_ai_operations(self):
        from .providers import get_provider
        self.assertIsNotNone(agent_llm.configuration_problem())                  # the agent is NOT usable...
        self.assertEqual([w.level for w in check_agent_llm_config()], [30])      # ...which is only a warning
        self.assertIsInstance(get_llm_client(), GeminiClient)                    # the global client is unaffected
        answer = LLMResponse("إجابة من مادة الدرس.", "gemini", "g", "STOP", usage=TokenUsage(5, 5, 10, None))
        with mock.patch.object(GeminiClient, "_complete_once", return_value=answer) as gemini, \
                mock.patch.object(agent_llm.AgentLLMConfig, "from_settings", side_effect=AssertionError("agent used")):
            text = get_provider().generate("ما الفكرة الرئيسية؟", "نص الدرس المنشور")
        self.assertEqual(gemini.call_count, 1)                                   # Study Assistant -> Gemini, as before
        self.assertIn("إجابة", text)


    def test_global_factory_and_registry_are_unchanged(self):
        self.assertEqual(_CLIENTS, {"gemini": "ai.gemini.GeminiClient"})
        with override_settings(LLM_PROVIDER="gemini", GEMINI_API_KEY="AIzaFAKEFAKEFAKEFAKEFAKEFAKE", GEMINI_MODEL="g", **GROQ):
            self.assertIsInstance(get_llm_client(), GeminiClient)

    def test_gemini_ignores_the_new_optional_request_fields(self):
        g = GeminiClient(api_key="AIzaFAKEFAKEFAKEFAKEFAKEFAKE", model="g")
        plain = LLMRequest(prompt="p", system="s", json_output=True)
        schema = LLMRequest(prompt="p", system="s", json_output=True, response_schema=S1_SCHEMA, response_schema_name="n")
        self.assertEqual(g._build_body(plain), g._build_body(schema))

    def test_existing_ai_features_do_not_reference_the_agent_provider(self):
        for name in ("providers.py", "processing.py", "dispatch.py", "quiz_generation.py", "gemini.py", "llm.py",
                     "views.py", "tutor_prompt.py", "quiz_prompt.py", "content_validation_prompt.py"):
            text = (HERE / name).read_text(encoding="utf-8")
            self.assertNotRegex(text, r"agent_llm|openai_compatible|AGENT_LLM_", name)
        settings_text = (HERE.parent / "config" / "settings.py").read_text(encoding="utf-8")
        for line in ('LLM_PROVIDER = env_str("LLM_PROVIDER", "gemini")', 'GEMINI_API_KEY = env_str("GEMINI_API_KEY", "")',
                     'GEMINI_MODEL = env_str("GEMINI_MODEL", "")', 'LLM_MAX_RETRIES = env_int("LLM_MAX_RETRIES", 2)'):
            self.assertIn(line, settings_text)

    def test_agent_modules_never_reach_the_global_client(self):
        import ast
        for name in ("agent_llm.py", "openai_compatible.py", "agent_eval.py", "agent_pipeline.py"):
            tree = ast.parse((HERE / name).read_text(encoding="utf-8"))      # code only: docstrings may name it
            names = ({n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
                     | {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
                     | {a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) for a in n.names})
            self.assertFalse(names & {"get_llm_client", "GeminiClient", "GEMINI_MODEL"}, name)


# ---------------------------------------------------------------------------------------- instrumentation --
class Instrumentation(NoNetwork):
    def test_recording_client_records_metadata_only(self):
        inner = mock.Mock()
        inner.name, inner.model = "p", "m"
        inner.complete.return_value = LLMResponse("secret text", "p", "m", "stop", usage=TokenUsage(10, 5, 15, None),
                                                  latency_ms=42, attempts=2)
        rec = RecordingClient(inner, run_id="r")
        with rec.stage("stage_02"):
            rec.complete(LLMRequest(prompt="secret prompt"))
        row = rec.records[0].to_dict()
        self.assertEqual((row["stage"], row["requests"], row["retries"], row["latency_ms"], row["input_tokens"]),
                         ("stage_02", 2, 1, 42, 10))
        self.assertNotIn("secret", json.dumps(row))
        inner.complete.side_effect = LLMRateLimitError("x")
        with self.assertRaises(LLMRateLimitError):
            rec.complete(LLMRequest(prompt="p"))
        self.assertEqual((rec.records[1].outcome, rec.records[1].error_category), ("error", "rate_limit"))

    def test_missing_usage_is_distinguished_from_zero_and_cost_is_unknown(self):
        from .agent_llm import CallRecord
        rows = [CallRecord("r", "stage_01", "p", "m", requests=1)]
        out = summarize_usage(rows, ModelPricing(Decimal("1"), Decimal("2")))
        self.assertEqual((out["input_tokens"], out["token_counts"], out["usage_complete"]), (None, "NOT_REPORTED", False))
        self.assertEqual(out["cost"]["status"], "UNKNOWN")
        self.assertEqual(summarize_usage([])["token_counts"], "NO_CALLS")

    def test_cost_is_estimated_only_from_reported_usage_and_known_prices(self):
        from .agent_llm import CallRecord
        rows = [CallRecord("r", "s", "p", "m", requests=1, input_tokens=1_000_000, output_tokens=500_000,
                           total_tokens=1_500_000, usage_reported=True)]
        out = summarize_usage(rows, ModelPricing(Decimal("0.5"), Decimal("1.5")))
        self.assertEqual((out["cost"]["status"], out["cost"]["amount"]), ("ESTIMATED", "1.250000"))
        self.assertEqual(summarize_usage(rows, ModelPricing())["cost"]["status"], "UNKNOWN")       # never assumed free
        rows.append(CallRecord("r", "s", "p", "m", requests=1))
        self.assertEqual(summarize_usage(rows, ModelPricing(Decimal("0.5"), Decimal("1.5")))["cost"]["status"], "UNKNOWN")
        self.assertIsNone(summarize_usage(rows)["reasoning_tokens"])

    def test_no_secret_shapes_in_new_sources(self):
        for name in ("agent_llm.py", "openai_compatible.py", "agent_eval.py", "agent_eval_dataset.py"):
            text = (HERE / name).read_text(encoding="utf-8")
            self.assertIsNone(re.search(r"(gsk_|sk-or-v1-|AIza)[A-Za-z0-9_\-]{16,}", text), name)


class Stage05BCompatibility(NoNetwork):
    def test_an_explicit_generic_user_agent_is_sent(self):
        from .openai_compatible import USER_AGENT
        t = Transport(ok())
        client(t).complete(LLMRequest(prompt="p"))
        self.assertEqual(t.calls[0]["headers"]["User-Agent"], USER_AGENT)
        self.assertNotRegex(USER_AGENT, r"(?i)python-urllib|@|madarplatform")

    def test_cloudflare_1010_is_a_compatibility_failure_not_an_auth_failure(self):
        body = json.dumps({"title": "Error 1010: Access denied", "error_code": 1010, "error_name": "browser_signature_banned",
                           "type": "https://developers.cloudflare.com/support/troubleshooting/error-1010/"}).encode()
        t = Transport((403, {"server": "cloudflare"}, body), ok())
        with self.assertRaises(LLMUnsupportedParameterError) as ctx:
            client(t).complete(LLMRequest(prompt="p"))
        self.assertEqual((ctx.exception.category, len(t.calls)), ("unsupported_parameter", 1))      # never retried
        with self.assertRaises(LLMAuthError):
            client(Transport((403, {}, err("forbidden")))).complete(LLMRequest(prompt="p"))

    def test_daily_limits_are_quota_failures_never_retried(self):
        t = Transport((429, {"retry-after": "5"}, err("Rate limit reached on tokens per day (TPD): Limit 200000", "rate_limit_exceeded")), ok())
        with self.assertRaises(LLMQuotaError):
            client(t).complete(LLMRequest(prompt="p"))
        self.assertEqual(len(t.calls), 1)

    def test_pacer_spaces_calls_without_touching_retries(self):
        from .agent_llm import Pacer
        now, slept = [0.0], []
        pacer = Pacer(65, clock=lambda: now[0], sleep=lambda s: (slept.append(s), now.__setitem__(0, now[0] + s)))
        pacer.wait()
        now[0] += 10
        pacer.wait()
        self.assertEqual(slept, [55.0])
        self.assertEqual(pacer.waited_seconds, 55.0)


OPENROUTER = {**GROQ, "AGENT_LLM_BASE_URL": "https://openrouter.ai/api/v1"}


class Stage05BOptimisation(NoNetwork):
    def test_openrouter_reasoning_budget_and_effort_are_sent_only_when_configured(self):
        t = Transport(ok(), ok(), ok())
        client(t, profile="openrouter").complete(LLMRequest(prompt="p", json_output=True))
        self.assertNotIn("reasoning", t.calls[0]["body"])
        client(t, profile="openrouter", reasoning_max_tokens=256).complete(LLMRequest(prompt="p", json_output=True))
        self.assertEqual(t.calls[1]["body"]["reasoning"], {"max_tokens": 256})
        self.assertEqual(t.calls[1]["body"]["provider"], {"require_parameters": True})   # unsupported -> explicit error
        client(t, profile="openrouter", reasoning_effort="low").complete(LLMRequest(prompt="p"))
        self.assertEqual(t.calls[2]["body"]["reasoning"], {"effort": "low"})
        self.assertEqual(t.calls[2]["body"]["provider"], {"require_parameters": True})

    def test_groq_effort_and_unsupported_reasoning_controls(self):
        t = Transport(ok())
        client(t, profile="groq", reasoning_effort="low").complete(LLMRequest(prompt="p"))
        self.assertEqual(t.calls[0]["body"]["reasoning_effort"], "low")
        for kwargs in ({"profile": "groq", "reasoning_max_tokens": 512}, {"profile": "openrouter", "reasoning_effort": "max"},
                       {"profile": "openrouter", "reasoning_effort": "low", "reasoning_max_tokens": 512}):
            with self.subTest(kwargs=kwargs), self.assertRaises(LLMConfigError):
                client(Transport(), **kwargs)
        with self.assertRaises(LLMConfigError):            # generic profile: never sent silently
            OpenAICompatibleClient(base_url="https://llm.internal.example/v1", api_key=KEY, model="m",
                                   allowed_hosts=("llm.internal.example",), capabilities=PROFILES["generic"],
                                   reasoning_effort="low")

    def test_a_cap_that_cannot_hold_the_answer_is_refused_before_sending(self):
        t = Transport()
        with self.assertRaises(LLMConfigError):
            client(t, profile="openrouter", reasoning_max_tokens=1024).complete(LLMRequest(prompt="p", max_output_tokens=900))
        self.assertEqual(t.calls, [])

    @override_settings(**OPENROUTER, AGENT_LLM_REASONING_MAX_TOKENS="1024",
                       AGENT_LLM_STAGE01_MAX_OUTPUT_TOKENS="3300", AGENT_LLM_STAGE02_MAX_OUTPUT_TOKENS="2100",
                       AGENT_LLM_STAGE03_MAX_OUTPUT_TOKENS="2500")
    def test_stage_caps_reach_each_stage_request(self):
        cfg = AgentLLMConfig.from_settings()
        self.assertEqual((cfg.reasoning_max_tokens, cfg.stage_max_output_tokens),
                         (1024, {"stage_01": 3300, "stage_02": 2100, "stage_03": 2500}))
        case = BY_ID["dev-05-engaged-low-academic"]
        reference, seen = MockLLMClient(case), []

        class Spy:
            name, model = "spy", "spy"

            def complete(self, request):
                seen.append(request.max_output_tokens)
                return reference.complete(request)

        out = run_stages(case.snapshot(), case.context(), client=Spy())
        self.assertEqual(out.status, AgentRun.Status.COMPLETED)
        self.assertEqual(seen, [3300, 2100, 2500])

    @override_settings(**OPENROUTER, AGENT_LLM_REASONING_MAX_TOKENS="2000",
                       AGENT_LLM_STAGE02_MAX_OUTPUT_TOKENS="1500")
    def test_configuration_rejects_a_stage_cap_below_the_reasoning_budget(self):
        with self.assertRaises(LLMConfigError):
            AgentLLMConfig.from_settings()

    def test_prompts_are_compact_versioned_and_fully_rendered(self):
        from . import agent_eval as ev
        from .evidence_analysis_prompt import RUNTIME_TEMPLATE_VERSION as V1, build_evidence_analysis_prompt
        from .evidence_intervention_prompt import RUNTIME_TEMPLATE_VERSION as V3, build_intervention_prompt
        from .evidence_state_prompt import RUNTIME_TEMPLATE_VERSION as V2, build_state_recommendation_prompt
        from .evidence_state_contract import validate_stage_one
        self.assertEqual((V1, V2, V3), ("evidence-analysis-runtime-2.2.0", "state-recommendation-runtime/1.1.0",
                                        "intervention-planning-runtime/1.1.0"))
        case = BY_ID["dev-05-engaged-low-academic"]
        snap = case.snapshot()
        one, two = ev.reference_upstream(case, snap)
        prompts = (build_evidence_analysis_prompt(snap), build_state_recommendation_prompt(snap, validate_stage_one(snap, one)),
                   build_intervention_prompt(snap, one.result, two, case.context()))
        for p in prompts:
            text = p.system + p.user
            self.assertNotIn("{{", text)                               # Stage 02 used to leave {{STAGE_01_RESULT_JSON}}
            self.assertNotIn('":  ', text)
            self.assertNotIn('{\n  "', text)                           # no indentation
            self.assertIn("Be concise" if p is not prompts[0] else "Be concise. Report only", p.system)
        self.assertIn('"evidence_policy_version":', prompts[2].system)
        self.assertNotIn('"low_below"', prompts[2].system)          # Stage 03 needs only the evidence-policy version
        self.assertIn('"low_below"', prompts[1].system)             # Stage 02 keeps the evidence policy it interprets
