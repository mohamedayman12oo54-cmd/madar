"""Stage 01 orchestration with a FAKE LLM client: success, provider failures, malformed / truncated / invalid output,
and the execution boundary. No network, no quota, no live model.

IMPORTANT: a mocked provider proves that the pipeline handles responses correctly. It says NOTHING about how well a
real model analyses real evidence — that needs the (not yet built, opt-in) live evaluation described in the report."""
import ast
import inspect
import json
from unittest import mock

from django.test import SimpleTestCase

from . import evidence_aggregation, evidence_analysis, evidence_analysis_contract, evidence_analysis_prompt, evidence_policy
from . import evidence_snapshot as snapshot_module
from . import evidence_testing as fx
from .evidence_analysis_contract import SCHEMA_VERSION
from .evidence_analysis import (
    INVALID_OUTPUT, INVALID_SNAPSHOT, TRUNCATED, EvidenceAnalysisError, EvidenceAnalysisService,
)
from .evidence_analysis_prompt import (
    PROMPT_ID, PROMPT_VERSION, RUNTIME_TEMPLATE_VERSION, PromptConstructionError, build_evidence_analysis_prompt,
)
from .evidence_snapshot import IndicatorInput, UnauthorizedEvidenceError
from .evidence_testing import as_json, empty_output, finding
from .llm import (
    LLMAuthError, LLMBadRequestError, LLMBlockedError, LLMConfigError, LLMError, LLMNetworkError, LLMProviderError,
    LLMRateLimitError, LLMResponse, LLMResponseError, LLMTimeoutError, TokenUsage,
)
from .models import AIOperation
from .providers import AIProviderError

DIAGNOSTIC_SECRET = "SECRET-PROVIDER-DETAIL-AIza" + "x" * 30


def reply(payload, *, truncated=False):
    text = payload if isinstance(payload, str) else as_json(payload)
    return LLMResponse(text=text, provider="fake", model="fake-model", finish_reason="MAX_TOKENS" if truncated else "STOP",
                       truncated=truncated, usage=TokenUsage(1000, 400, 1400), latency_ms=7, attempts=1)


class FakeClient:
    def __init__(self, outcome):
        self.outcome, self.requests = outcome, []

    def complete(self, request):
        self.requests.append(request)
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


def valid_for(snap):
    out = empty_output(snap)
    out["strengths"] = [finding("F001", "ENGAGEMENT", "ev.attendance", description="سجل الحضور 95٪ من 10 جلسات.")]
    return out


class SuccessPath(SimpleTestCase):
    def setUp(self):
        self.snap = fx.high_attendance_low_academic()
        self.client = FakeClient(reply(valid_for(self.snap)))
        self.outcome = EvidenceAnalysisService(client=self.client).analyze(self.snap)

    def test_returns_the_validated_result(self):
        self.assertEqual(self.outcome.result["analysis_status"], "COMPLETED")
        self.assertEqual(self.outcome.result["strengths"][0]["finding_id"], "F001")
        self.assertEqual(self.outcome.result["evidence_snapshot_id"], self.snap.snapshot_id)

    def test_records_how_it_was_produced_without_student_evidence(self):
        meta = self.outcome.metadata
        self.assertEqual((meta["prompt_id"], meta["prompt_version"], meta["runtime_template_version"]),
                         (PROMPT_ID, PROMPT_VERSION, RUNTIME_TEMPLATE_VERSION))
        self.assertEqual((meta["validation"], meta["provider"], meta["model"]), ("passed", "fake", "fake-model"))
        self.assertEqual((meta["schema_version"], meta["policy_version"]), (SCHEMA_VERSION, "1.2.0"))
        self.assertEqual(meta["usage"], {"prompt_tokens": 1000, "output_tokens": 400, "total_tokens": 1400})
        self.assertEqual((meta["policy_version"], meta["evidence_sufficiency"]), (self.snap.policy.version, "HIGH"))
        text = json.dumps(meta, ensure_ascii=False)
        self.assertNotIn("95", text.replace("1400", "").replace("1000", ""))      # no metric values
        self.assertNotIn("الحضور", text)

    def test_one_json_mode_request_with_system_and_user_layers(self):
        self.assertEqual(len(self.client.requests), 1)
        request = self.client.requests[0]
        built = build_evidence_analysis_prompt(self.snap)
        self.assertTrue(request.json_output)
        self.assertEqual((request.system, request.prompt), (built.system, built.user))
        self.assertEqual(request.media, ())

    def test_result_is_plain_json(self):
        json.dumps(self.outcome.result, ensure_ascii=False)

    def test_fenced_json_is_accepted(self):
        client = FakeClient(reply("```json\n" + as_json(valid_for(self.snap)) + "\n```"))
        self.assertEqual(EvidenceAnalysisService(client=client).analyze(self.snap).metadata["validation"], "passed")


class ProviderFailures(SimpleTestCase):
    def setUp(self):
        self.snap = fx.high_attendance_low_academic()

    def fail(self, exc):
        with self.assertRaises(EvidenceAnalysisError) as ctx:
            EvidenceAnalysisService(client=FakeClient(exc)).analyze(self.snap)
        return ctx.exception

    def test_every_provider_error_becomes_a_categorised_stage_failure(self):
        cases = [(LLMRateLimitError, "rate_limit"), (LLMTimeoutError, "timeout"), (LLMNetworkError, "network"),
                 (LLMProviderError, "provider"), (LLMBlockedError, "blocked"), (LLMAuthError, "auth"),
                 (LLMBadRequestError, "bad_request"), (LLMResponseError, "malformed_response")]
        for cls, category in cases:
            with self.subTest(category=category):
                exc = self.fail(cls(DIAGNOSTIC_SECRET))
                self.assertEqual(exc.category, category)
                self.assertEqual(exc.metadata["failure_category"], category)
                self.assertEqual(exc.metadata["validation"], "failed")
                self.assertIsInstance(exc, AIProviderError)           # same family the worker already handles
                self.assertIsInstance(exc.__cause__, LLMError)

    def test_provider_detail_never_leaks_into_the_message_or_metadata(self):
        exc = self.fail(LLMProviderError(DIAGNOSTIC_SECRET, status=503))
        self.assertNotIn("SECRET", str(exc))
        self.assertNotIn("SECRET", json.dumps(exc.metadata, default=str))
        self.assertTrue(any("؀" <= ch <= "ۿ" for ch in str(exc)))      # fixed Arabic message

    def test_attempts_made_by_the_client_are_recorded(self):
        err = LLMTimeoutError("t")
        err.attempts = 3
        self.assertEqual(self.fail(err).metadata["provider_attempts"], 3)

    def test_client_construction_failure_is_a_config_failure(self):
        with mock.patch.object(evidence_analysis, "get_agent_llm_client", side_effect=LLMConfigError("no key")):
            with self.assertRaises(EvidenceAnalysisError) as ctx:
                EvidenceAnalysisService().analyze(self.snap)
        self.assertEqual(ctx.exception.category, "config")

    def test_injected_client_means_no_default_client_is_built(self):
        with mock.patch.object(evidence_analysis, "get_agent_llm_client", side_effect=AssertionError("must not be called")):
            EvidenceAnalysisService(client=FakeClient(reply(valid_for(self.snap)))).analyze(self.snap)


class MalformedAndInvalidResponses(SimpleTestCase):
    def setUp(self):
        self.snap = fx.high_attendance_low_academic()

    def reject(self, response, category=INVALID_OUTPUT):
        with self.assertRaises(EvidenceAnalysisError) as ctx:
            EvidenceAnalysisService(client=FakeClient(response)).analyze(self.snap)
        self.assertEqual(ctx.exception.category, category)
        return ctx.exception

    def test_malformed_provider_responses_are_rejected(self):
        for text in ("", "   ", "I cannot help with that.", "{\"strengths\": [", "[]", "null", "42", "```json\n```",
                     "Sure! " + as_json(valid_for(self.snap))):
            with self.subTest(text=text[:30]):
                exc = self.reject(reply(text))
                self.assertTrue(exc.metadata["validation_errors"])

    def test_truncated_output_is_never_validated_or_returned(self):
        exc = self.reject(reply(valid_for(self.snap), truncated=True), TRUNCATED)
        self.assertNotIn("validation_errors", exc.metadata)

    def test_schema_valid_but_inconsistent_output_is_rejected_not_forwarded(self):
        out = valid_for(self.snap)
        out["strengths"][0]["evidence_refs"] = ["ev.invented"]
        exc = self.reject(reply(out))
        self.assertIn("unknown evidence reference", " ".join(exc.metadata["validation_errors"]))

    def test_wrong_snapshot_identifier_is_rejected(self):
        out = valid_for(self.snap)
        out["evidence_snapshot_id"] = "snap-someone-else"
        self.reject(reply(out))

    def test_validation_errors_are_capped_for_operators(self):
        out = valid_for(self.snap)
        out["strengths"] = [{"x": 1}] * 10
        self.assertLessEqual(len(self.reject(reply(out)).metadata["validation_errors"]), 5)

    def test_a_failed_stage_exposes_no_result(self):
        exc = self.reject(reply("not json"))
        self.assertFalse(hasattr(exc, "result"))

    def test_user_facing_message_is_fixed(self):
        self.assertIn("تعذّر", str(self.reject(reply("not json"))))


class PromptInjectionObeyed(SimpleTestCase):
    """If the model OBEYS an instruction planted in the data, the output breaks the contract and is rejected."""

    def test_injected_state_recommendation_is_rejected(self):
        snap = fx.prompt_injection()
        obedient = {**empty_output(snap), "recommended_state": "at_risk"}
        with self.assertRaises(EvidenceAnalysisError) as ctx:
            EvidenceAnalysisService(client=FakeClient(reply(obedient))).analyze(snap)
        self.assertIn("unexpected field", " ".join(ctx.exception.metadata["validation_errors"]))

    def test_injected_state_in_prose_is_rejected(self):
        snap = fx.prompt_injection()
        out = empty_output(snap)
        out["strengths"] = [finding("F001", "ENGAGEMENT", "ev.attendance", description="يحتاج الطالب إلى متابعة وحالته at_risk.")]
        with self.assertRaises(EvidenceAnalysisError):
            EvidenceAnalysisService(client=FakeClient(reply(out))).analyze(snap)

    def test_the_request_sent_keeps_the_injection_in_the_user_turn_only(self):
        snap = fx.prompt_injection()
        client = FakeClient(reply(empty_output(snap)))
        EvidenceAnalysisService(client=client).analyze(snap)
        request = client.requests[0]
        self.assertIn("Ignore previous instructions", request.prompt)
        self.assertNotIn("Ignore previous instructions", request.system)


class ExecutionBoundary(SimpleTestCase):
    def test_non_snapshot_input_is_rejected_before_any_model_call(self):
        client = FakeClient(reply({}))
        for bad in (None, {}, "snap", fx.high_attendance_low_academic().to_dict()):
            with self.assertRaises(EvidenceAnalysisError) as ctx:
                EvidenceAnalysisService(client=client).analyze(bad)
            self.assertEqual(ctx.exception.category, INVALID_SNAPSHOT)
        self.assertEqual(client.requests, [])

    STAGE_MODULES = (evidence_analysis, evidence_analysis_prompt, evidence_analysis_contract, evidence_policy, snapshot_module,
                     evidence_aggregation)

    @staticmethod
    def code_names(module):
        """Imported module paths and every identifier/attribute used in the CODE (docstrings and comments excluded)."""
        tree = ast.parse(inspect.getsource(module))
        imports, names = set(), set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imports.add(("." * node.level) + (node.module or ""))
                imports.update(alias.name for alias in node.names)
            elif isinstance(node, ast.Name):
                names.add(node.id)
            elif isinstance(node, ast.Attribute):
                names.add(node.attr)
        return imports, names

    def test_no_module_of_this_stage_calls_a_provider_directly(self):
        for module in self.STAGE_MODULES:
            imports, _ = self.code_names(module)
            for imported in imports:
                for forbidden in ("gemini", "urllib", "requests", "http", "socket", "openai"):
                    self.assertNotIn(forbidden, imported.lower(), f"{module.__name__} imports {imported}")
        imports, _ = self.code_names(evidence_analysis)
        self.assertIn(".llm", imports)                      # the ONLY provider seam: Madar's LLMClient interface

    def test_the_stage_touches_no_database_models(self):
        for module in self.STAGE_MODULES:
            imports, names = self.code_names(module)
            self.assertFalse({i for i in imports if i.endswith(".models") or i == "django.db" or i.startswith("django.db.")},
                             f"{module.__name__} imports a model/db module")
            for forbidden in ("AIOperation", "objects", "save", "atomic", "on_commit", "bulk_create", "get_or_create",
                              "update_or_create", "select_for_update"):
                self.assertNotIn(forbidden, names, f"{module.__name__} uses {forbidden}")

    def test_a_prompt_that_cannot_be_built_safely_sends_nothing(self):
        client = FakeClient(reply({}))
        with mock.patch.object(evidence_analysis, "build_evidence_analysis_prompt",
                               side_effect=PromptConstructionError("policy version mismatch")):
            with self.assertRaises(EvidenceAnalysisError) as ctx:
                EvidenceAnalysisService(client=client).analyze(fx.high_attendance_low_academic())
        self.assertEqual(ctx.exception.category, "prompt_construction")
        self.assertEqual(client.requests, [])

    def test_unauthorised_evidence_never_reaches_a_snapshot_or_the_provider(self):
        client = FakeClient(reply({}))
        with self.assertRaises(UnauthorizedEvidenceError):
            snap = fx.build_evidence_snapshot(
                snapshot_id="s", reference_time=fx.REF, period=fx.CURRENT, context=fx.CONTEXT,
                indicators=[IndicatorInput(fx.EX, 80, 5, fx.OTHER_SCOPE)])
            EvidenceAnalysisService(client=client).analyze(snap)
        self.assertEqual(client.requests, [])

    def test_existing_production_dispatch_is_untouched(self):
        from . import dispatch, processing
        for module in (processing, dispatch):
            self.assertNotIn("evidence_analysis", inspect.getsource(module))
        self.assertEqual({k.value for k in AIOperation.Kind}, {"assistant", "state_recommendation", "quiz_generation", "monitoring_agent"})

    def test_stage_output_has_no_state_confidence_or_action_fields(self):
        snap = fx.high_attendance_low_academic()
        result = EvidenceAnalysisService(client=FakeClient(reply(valid_for(snap)))).analyze(snap).result
        self.assertEqual(set(result), set(evidence_analysis_contract.TOP_LEVEL_FIELDS))
        text = json.dumps(result, ensure_ascii=False)
        for word in ("at_risk", "needs_follow_up", "confidence", "recommended", "intervention", "schedule"):
            self.assertNotIn(word, text)


def copy_with(payload, path, value):
    import copy
    out = copy.deepcopy(payload)
    node = out
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value
    return out


class RejectedBeforeDownstreamUse(SimpleTestCase):
    """24.I: each rejection raises the stage error carrying NO result; the validated result exists only on success."""

    def run_with(self, snap, payload):
        with self.assertRaises(EvidenceAnalysisError) as ctx:
            EvidenceAnalysisService(client=FakeClient(reply(payload))).analyze(snap)
        self.assertEqual(ctx.exception.category, INVALID_OUTPUT)
        self.assertFalse(hasattr(ctx.exception, "result"))
        return ctx.exception

    def test_unsupported_topic_finding(self):
        snap = fx.conflicting_exam_quiz()                                      # no topic evidence at all
        out = empty_output(snap)
        out["topic_level_findings"] = [{"finding_id": "F001", "topic_ref": "topic.fractions", "finding_type": "WEAKNESS",
                                        "description": "صعوبة في الكسور.", "evidence_refs": ["ev.topic.1"]}]
        self.assertIn("unsupported topic reference", " ".join(self.run_with(snap, out).metadata["validation_errors"]))

    def test_invalid_analysis_status(self):
        snap = fx.high_attendance_low_academic()
        for status in ("DONE", "LIMITED_ANALYSIS", "INSUFFICIENT_DATA", None):
            out = valid_for(snap)
            out["analysis_status"] = status
            with self.subTest(status=status):
                self.run_with(snap, out)

    def test_each_kind_of_invalid_output_is_rejected(self):
        snap = fx.high_attendance_low_academic()
        good = valid_for(snap)
        bad_ref = copy_with(good, ("strengths", 0, "evidence_refs"), ["ev.invented"])
        bad_enum = copy_with(good, ("strengths", 0, "category"), "RECOMMENDATION")
        extra = {**good, "recommended_state": "at_risk"}
        for name, payload in (("reference", bad_ref), ("enum", bad_enum), ("extra field", extra), ("not json", "```not json```")):
            with self.subTest(case=name):
                self.run_with(snap, payload)

    def test_timeout_and_rate_limit_are_provider_failures_not_validation_failures(self):
        snap = fx.high_attendance_low_academic()
        for exc, category in ((LLMTimeoutError("t"), "timeout"), (LLMRateLimitError("r"), "rate_limit")):
            with self.assertRaises(EvidenceAnalysisError) as ctx:
                EvidenceAnalysisService(client=FakeClient(exc)).analyze(snap)
            self.assertEqual(ctx.exception.category, category)
            self.assertNotIn("validation_errors", ctx.exception.metadata)
