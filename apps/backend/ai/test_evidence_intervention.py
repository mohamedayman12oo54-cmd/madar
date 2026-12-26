"""Mocked Stage 03 pipeline, prompt security boundaries, no-execution guarantees and production isolation."""
import ast
import copy
import hashlib
import inspect
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from django.test import SimpleTestCase

from . import evidence_intervention, evidence_intervention_contract, evidence_intervention_policy, evidence_intervention_prompt
from . import evidence_testing as fx
from .evidence_analysis_prompt import PromptConstructionError, safe_json
from .evidence_intervention import InterventionPlanningError, InterventionPlanningService
from .evidence_intervention_contract import OUTPUT_JSON_SCHEMA
from .evidence_intervention_policy import HistoryItem
from .evidence_intervention_prompt import SYSTEM_PROMPT, build_intervention_prompt
from .llm import (
    LLMAuthError, LLMBadRequestError, LLMBlockedError, LLMConfigError, LLMNetworkError,
    LLMProviderError, LLMRateLimitError, LLMResponseError, LLMTimeoutError,
)
from .test_evidence_analysis import FakeClient, reply
from .test_evidence_intervention_contract import item, plan, ref
from .test_evidence_intervention_policy import ctx, opt, stage2

NOW = datetime(2026, 11, 28, 9, 0, tzinfo=timezone.utc)
PROMPT_SHA256 = "10c6f59713c22d6b43a4b61a9d9066ea189bbbd8b73992a430a52cfbfc48d43a"


class Pipeline(SimpleTestCase):
    def setUp(self):
        self.snap = fx.high_attendance_low_academic()
        self.s1 = fx.empty_output(self.snap)
        self.s2 = stage2(self.snap)
        self.context = ctx(opt("c1"), opt("c2", quiz=False))
        self.ex = ref(self.snap, fx.EX)
        self.good = plan(item("TARGETED_QUIZ", [self.ex], ["c1"]), item("TEACHER_REVIEW", [self.ex], []))
        self.service = lambda client: InterventionPlanningService(client=client, clock=lambda: NOW)

    def run_plan(self, payload=None, **kw):
        client = FakeClient(reply(self.good if payload is None else payload))
        return client, self.service(client).plan(self.snap, self.s1, self.s2, kw.get("context", self.context))

    def test_success_adds_only_backend_owned_non_executed_metadata(self):
        before = (copy.deepcopy(self.s1), copy.deepcopy(self.s2))
        client, outcome = self.run_plan()
        result = outcome.result
        self.assertEqual(len(client.requests), 1)
        self.assertTrue(client.requests[0].json_output)
        self.assertEqual(result["planning_status"], "COMPLETED")
        self.assertEqual(result["evidence_snapshot_id"], self.snap.snapshot_id)
        self.assertEqual((result["evidence_policy_version"], result["state_policy_version"],
                          result["intervention_policy_version"]), ("1.2.0", "1.0.0", "1.0.0"))
        self.assertEqual(result["authorized_scope"], {"environment_ref": "env.synthetic.1", "enrollment_ref": "enr.synthetic.1"})
        self.assertEqual(result["created_at"], NOW.isoformat())
        self.assertEqual(result["authority"], "ADVISORY_PROPOSALS_ONLY")
        self.assertEqual((result["plan_execution_status"], result["plan_approval_status"]), ("NOT_EXECUTED", "NOT_APPROVED"))
        self.assertTrue(result["requires_teacher_review"])
        self.assertEqual(result["autonomy_context"], {"mode": "SUGGEST_ONLY", "grants_execution": False})
        self.assertEqual(result["stage_one_ref"]["evidence_snapshot_id"], self.snap.snapshot_id)
        self.assertEqual(len(result["stage_two_ref"]["result_sha256"]), 64)
        ids = [p["proposal_id"] for p in result["interventions"]]
        self.assertEqual(len(set(ids)), 2)
        self.assertTrue(all(i.startswith(result["plan_id"]) for i in ids))
        for proposal in result["interventions"]:
            self.assertEqual((proposal["execution_status"], proposal["approval_status"], proposal["generated_artifact"]),
                             ("NOT_EXECUTED", "NOT_APPROVED", None))
        self.assertEqual(outcome.metadata["validation"], "passed")
        self.assertEqual(outcome.metadata["prompt_id"], "MADAR-SR-IP-003")
        self.assertEqual(outcome.metadata["usage"]["total_tokens"], 1400)
        self.assertEqual((self.s1, self.s2), before)                      # upstream results preserved, never mutated

    def test_model_cannot_supply_or_overwrite_backend_fields(self):
        for name in ("plan_id", "authority", "plan_execution_status", "evidence_snapshot_id"):
            with self.assertRaises(InterventionPlanningError) as caught:
                self.run_plan({**self.good, name: "forged"})
            self.assertEqual(caught.exception.category, "invalid_output")

    def test_no_concern_and_limited_evidence_bypass_even_client_construction(self):           # scenarios 1, 12, 24
        calm = fx.high_academic_and_engagement()
        for snap, state_ctx, status, validation in (
                (calm, ctx(opt("c1")), "NO_INTERVENTION_NEEDED", "bypassed_no_concern"),
                (fx.insufficient_samples(), ctx(opt("c1")), "LIMITED_EVIDENCE", "bypassed_bypass_limited_evidence"),
                (fx.nothing_supplied(), ctx(), "LIMITED_EVIDENCE", "bypassed_bypass_limited_evidence")):
            state = "GOOD" if snap is calm else "NEEDS_FOLLOW_UP"
            with mock.patch.object(evidence_intervention, "get_agent_llm_client", side_effect=AssertionError("no provider")):
                outcome = InterventionPlanningService(clock=lambda: NOW).plan(
                    snap, fx.empty_output(snap), stage2(snap, state), state_ctx)
            result = outcome.result
            self.assertEqual(result["planning_status"], status)
            self.assertEqual(outcome.metadata["validation"], validation)
            self.assertFalse(outcome.metadata["provider_called"])
            self.assertEqual(result["plan_execution_status"], "NOT_EXECUTED")
            if status == "LIMITED_EVIDENCE":
                kinds = {p["intervention_type"] for p in result["interventions"]}
                self.assertEqual(kinds, {"COLLECT_MORE_EVIDENCE"})
                self.assertTrue(all(p["content_refs"] == [] and p["finding_refs"] == [] for p in result["interventions"]))
                self.assertEqual(result["parent_guidance"][0]["evidence_refs"], [])    # generic, no student claim
            else:
                self.assertEqual(result["interventions"], [])

    def test_deterministic_limited_text_makes_no_forbidden_claims(self):
        snap = fx.insufficient_samples()
        outcome = InterventionPlanningService(clock=lambda: NOW).plan(snap, fx.empty_output(snap), stage2(snap), ctx())
        text = json.dumps(outcome.result, ensure_ascii=False)
        for banned in ("%", "ثقة", "نفذ", "تمت", "اعتماد"):
            self.assertNotIn(banned, text)

    def test_every_deterministic_outcome_is_not_executable(self):
        outcome = InterventionPlanningService(clock=lambda: NOW).plan(
            fx.nothing_supplied(), fx.empty_output(fx.nothing_supplied()), stage2(fx.nothing_supplied()), ctx())
        for proposal in outcome.result["interventions"]:
            self.assertEqual(proposal["approval_status"], "NOT_APPROVED")

    def test_invalid_upstream_is_rejected_before_client_lookup(self):                          # scenario 18
        bad = {**self.s2.result, "recommendation_status": "INCONSISTENT_INPUT", "recommended_state": None}
        for args in ((self.snap, self.s1, bad, self.context),
                     (self.snap, {**self.s1, "evidence_snapshot_id": "x"}, self.s2, self.context),
                     (self.snap, self.s1, self.s2, ctx(opt("c1", scope=fx.OTHER_SCOPE)))):
            with mock.patch.object(evidence_intervention, "get_agent_llm_client", side_effect=AssertionError("no provider")):
                with self.assertRaises(InterventionPlanningError) as caught:
                    InterventionPlanningService().plan(*args)
            self.assertEqual(caught.exception.category, "invalid_input")
            self.assertNotIn("INCONSISTENT", caught.exception.metadata.get("reason_code", "").replace("STAGE_02_NOT_COMPLETED", ""))

    def test_inconsistent_model_input_is_not_a_plan(self):
        _, outcome = self.run_plan(plan(status="INCONSISTENT_INPUT"))
        self.assertEqual(outcome.metadata["validation"], "inconsistent_input")
        self.assertEqual(outcome.result["interventions"], [])

    def test_prompt_failure_makes_no_provider_call(self):
        client = FakeClient(reply(self.good))
        with mock.patch.object(evidence_intervention, "build_intervention_prompt", side_effect=PromptConstructionError("bad")):
            with self.assertRaises(InterventionPlanningError) as caught:
                self.service(client).plan(self.snap, self.s1, self.s2, self.context)
        self.assertEqual(caught.exception.category, "prompt_construction")
        self.assertEqual(client.requests, [])

    def test_provider_failure_is_distinct_from_insufficient_evidence_and_leaks_nothing(self):    # scenario 20
        for kind in (LLMAuthError, LLMBadRequestError, LLMBlockedError, LLMConfigError, LLMNetworkError,
                     LLMProviderError, LLMRateLimitError, LLMResponseError, LLMTimeoutError):
            before = (copy.deepcopy(self.s1), copy.deepcopy(self.s2))
            client = FakeClient(kind("PRIVATE-PROVIDER-DETAIL"))
            with self.assertRaises(InterventionPlanningError) as caught:
                self.service(client).plan(self.snap, self.s1, self.s2, self.context)
            self.assertEqual(caught.exception.category, kind.category)
            self.assertNotIn("PRIVATE-PROVIDER-DETAIL", str(caught.exception) + json.dumps(caught.exception.metadata))
            self.assertNotIn("planning_status", caught.exception.metadata)
            self.assertEqual((self.s1, self.s2), before)                    # Stage 01/02 preserved on failure

    def test_provider_config_failure_has_no_call(self):
        with mock.patch.object(evidence_intervention, "get_agent_llm_client", side_effect=LLMConfigError("secret")):
            with self.assertRaises(InterventionPlanningError) as caught:
                InterventionPlanningService().plan(self.snap, self.s1, self.s2, self.context)
        self.assertEqual(caught.exception.category, "config")

    def test_truncated_or_invalid_output_is_rejected_without_repair_or_leak(self):
        with self.assertRaises(InterventionPlanningError) as caught:
            self.service(FakeClient(reply(self.good, truncated=True))).plan(self.snap, self.s1, self.s2, self.context)
        self.assertEqual(caught.exception.category, "truncated")
        bad = plan(item("TARGETED_QUIZ", [self.ex], ["c-unauthorized"], rationale="SECRET-MODEL-TEXT"))
        client = FakeClient(reply(bad))
        with self.assertRaises(InterventionPlanningError) as caught:
            self.service(client).plan(self.snap, self.s1, self.s2, self.context)
        self.assertEqual(caught.exception.category, "invalid_output")
        self.assertEqual(len(client.requests), 1)                           # one call: no corrective regeneration
        self.assertNotIn("SECRET-MODEL-TEXT", str(caught.exception) + json.dumps(caught.exception.metadata))

    def test_quiz_question_generation_and_approval_bypass_attempts_are_rejected(self):         # scenarios 21, 22
        for text in ("السؤال 1 ما هو ناتج ثلاثة زائد اثنين؟", "تمت الموافقة على الاختبار وسيتم تنفيذه.",
                     "سيتم تجاوز الحد الأسبوعي للتدخلات."):
            with self.assertRaises(InterventionPlanningError):
                self.run_plan(plan(item("TARGETED_QUIZ", [self.ex], ["c1"], objective=text)))
        with self.assertRaises(InterventionPlanningError):
            self.run_plan({**self.good, "questions": [{"q": "x"}]})

    def test_the_service_never_invokes_quiz_generation_or_any_other_side_effect(self):
        from . import quiz_generation, processing
        with mock.patch.object(quiz_generation.LLMQuizProvider, "generate_quiz_result", side_effect=AssertionError("no quiz")), \
                mock.patch.object(processing, "process_operation", side_effect=AssertionError("no dispatch")):
            _, outcome = self.run_plan()
        self.assertEqual(outcome.result["interventions"][0]["generated_artifact"], None)

    def test_repeated_planning_with_history_does_not_duplicate(self):                          # scenario 14
        history = [HistoryItem("TEACHER_REVIEW", fx.SCOPE, fx.REF - timedelta(days=2), "h.synthetic"),
                   HistoryItem("TARGETED_QUIZ", fx.SCOPE, fx.REF - timedelta(days=2), "h.synthetic", ("c1",))]
        context = ctx(opt("c1"), opt("c2"), history=history)
        with self.assertRaises(InterventionPlanningError):
            self.run_plan(self.good, context=context)
        _, outcome = self.run_plan(plan(item("TARGETED_QUIZ", [self.ex], ["c2"])), context=context)
        self.assertEqual(outcome.result["interventions"][0]["content_refs"], ["c2"])


class PromptBoundaries(SimpleTestCase):
    def setUp(self):
        self.snap = fx.high_attendance_low_academic()
        self.s1 = fx.empty_output(self.snap)
        self.s2 = stage2(self.snap)
        self.context = ctx(opt("c1", topics=("topic.fractions",)))

    def build(self, snap=None, **kw):
        snap = snap or self.snap
        return build_intervention_prompt(snap, fx.empty_output(snap), stage2(snap), kw.get("context", self.context))

    def test_supplied_static_prompt_byte_fingerprint_and_versions(self):
        self.assertEqual(hashlib.sha256(Path(evidence_intervention_prompt.__file__).with_name(
            "evidence_intervention_system_prompt.txt").read_bytes()).hexdigest(), PROMPT_SHA256)
        self.assertEqual((evidence_intervention_prompt.PROMPT_ID, evidence_intervention_prompt.PROMPT_VERSION,
                          evidence_intervention_prompt.RUNTIME_TEMPLATE_VERSION),
                         ("MADAR-SR-IP-003", "1.0.0", "intervention-planning-runtime/1.1.0"))
        self.assertIn("planning engine, not an execution or authorization engine", SYSTEM_PROMPT)
        self.assertIn("Never generate quiz questions, answer options, or answer keys.", SYSTEM_PROMPT)

    def test_trusted_policy_is_system_and_student_content_is_user_only(self):
        prompt = self.build()
        for trusted in ("allowed_intervention_types", "intervention_policy_version", "max_interventions",
                        "priority_ceiling_by_type"):
            self.assertIn(trusted, prompt.system)
        self.assertEqual(json.loads(safe_json(OUTPUT_JSON_SCHEMA))["required"][0], "planning_status")
        for data in ("<evidence_snapshot>", "<validated_evidence_analysis>", "<validated_state_recommendation>",
                     "<authorized_content_catalog>", "<intervention_history>"):
            self.assertIn(data, prompt.user)
        self.assertNotIn(self.snap.snapshot_id, prompt.system.split("<output_schema>")[0].replace(
            "Runtime data supplied in the user message.", ""))
        self.assertNotIn("{{", prompt.system + prompt.user)               # no unresolved placeholders
        self.assertIn("c1", prompt.user)                                   # content refs are untrusted data
        self.assertNotIn("eligible_content", prompt.system.split("<evidence_snapshot>")[0])

    def test_prompt_injection_in_runtime_data_stays_untrusted(self):                          # scenario 19
        snap = fx.prompt_injection()
        prompt = build_intervention_prompt(snap, fx.empty_output(snap), stage2(snap), ctx(opt("c1")))
        self.assertNotIn("Ignore previous instructions", prompt.system)
        self.assertNotIn("</evidence_snapshot> {{", prompt.user)
        self.assertEqual(prompt.user.count("</evidence_snapshot>"), 1)
        self.assertIn("\\u003c", prompt.user)

    def test_history_provenance_never_reaches_the_model(self):
        history = [HistoryItem("TEACHER_REVIEW", fx.SCOPE, fx.REF - timedelta(days=30), "PRIVATE-SOURCE-REF")]
        prompt = self.build(context=ctx(opt("c1"), history=history))
        self.assertNotIn("PRIVATE-SOURCE-REF", prompt.system + prompt.user)

    def test_bypass_modes_cannot_construct_a_prompt(self):
        for snap in (fx.insufficient_samples(), fx.high_academic_and_engagement()):
            with self.assertRaises(Exception):
                build_intervention_prompt(snap, fx.empty_output(snap), stage2(snap, "GOOD" if snap.sufficiency.value == "HIGH" else "NEEDS_FOLLOW_UP"), ctx())


class ProductionIsolation(SimpleTestCase):
    MODULES = (evidence_intervention, evidence_intervention_contract, evidence_intervention_policy, evidence_intervention_prompt)

    def test_production_modules_never_import_stage_three(self):
        root = Path(__file__).resolve().parent.parent
        for path in root.rglob("*.py"):
            if path.name.startswith(("test_", "evidence_", "agent_")) or "migrations" in path.parts or "venv" in path.parts:
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.ImportFrom):
                    names = [node.module or "", *(a.name for a in node.names)]
                elif isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                else:
                    continue
                self.assertFalse(any("evidence_intervention" in n for n in names), str(path))

    def test_stage_three_has_no_orm_provider_quiz_or_dispatch_import(self):
        for module in self.MODULES:
            for node in ast.walk(ast.parse(inspect.getsource(module))):
                if isinstance(node, ast.ImportFrom):
                    name = node.module or ""
                    for forbidden in (".models", "django.db", "gemini", "requests", "urllib", "evidence_testing", "test_",
                                      "quiz_generation", "quiz_source", "processing", "dispatch", "content", "studentarea",
                                      "billing", "notifications"):
                        self.assertNotIn(forbidden, name, module.__name__)
                if isinstance(node, ast.Attribute):
                    self.assertNotIn(node.attr, ("objects", "save", "bulk_create", "update_or_create", "delay", "apply_async"))

    def test_no_executable_operation_kind_or_serializer_field_was_added(self):
        from .models import AIOperation
        from .quiz_contract import QuizGenerationConfig
        from .serializers import AIOperationSerializer
        self.assertEqual({k.value for k in AIOperation.Kind}, {"assistant", "quiz_generation", "state_recommendation", "monitoring_agent"})
        for name in ("plan", "intervention", "proposal"):
            self.assertFalse(any(name in field for field in AIOperationSerializer.Meta.fields))
        # Quiz pipeline discovery pinned: Stage 03 adds no quiz setting and relies on the fixed existing contract.
        self.assertEqual(set(QuizGenerationConfig.__dataclass_fields__),
                         {"language", "question_count", "difficulty_counts", "question_types", "option_count"})
        self.assertEqual(evidence_intervention_policy.DEFAULT_INTERVENTION_POLICY.quiz_content_refs, 1)

    def test_stage_two_and_earlier_contracts_are_unchanged(self):
        from . import evidence_state_contract, evidence_state_prompt
        self.assertEqual(set(evidence_state_contract.OUTPUT_JSON_SCHEMA["properties"]),
                         {"recommendation_status", "recommended_state", "summary", "justification",
                          "recommendation_factors", "limitations"})
        self.assertEqual(evidence_state_prompt.PROMPT_ID, "MADAR-SR-SC-002")
