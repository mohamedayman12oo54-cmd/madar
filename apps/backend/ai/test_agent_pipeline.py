"""Stage 04 stage orchestration (`run_stages`) on synthetic snapshots with scripted mocked providers. No database,
no network, no live LLM."""

from django.test import SimpleTestCase

from . import evidence_testing as fx
from .agent_models import AgentRun
from .agent_pipeline import run_stages
from .llm import LLMTimeoutError
from .test_evidence_analysis import FakeClient, reply, valid_for
from .test_evidence_intervention_contract import item, plan, ref
from .test_evidence_intervention_policy import ctx, opt
from .test_evidence_state_contract import output as state_output


class ScriptedClient:
    """Returns the scripted outcomes in order (an Exception instance is raised); records every request."""

    def __init__(self, *outcomes):
        self.outcomes, self.requests = list(outcomes), []

    def complete(self, request):
        self.requests.append(request)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


S = AgentRun.Status


class Stages(SimpleTestCase):
    def setUp(self):
        self.snap = fx.high_attendance_low_academic()
        self.context = ctx(opt("c1"), opt("c2", quiz=False))
        self.one = reply(valid_for(self.snap))
        self.two = reply(state_output("NEEDS_FOLLOW_UP"))
        ex = ref(self.snap, fx.EX)
        self.three = reply(plan(item("TARGETED_QUIZ", [ex], ["c1"]), item("TEACHER_REVIEW", [ex], [])))

    def test_full_success_uses_one_snapshot_and_three_calls(self):
        client = ScriptedClient(self.one, self.two, self.three)
        out = run_stages(self.snap, self.context, client=client)
        self.assertEqual(out.status, S.COMPLETED)
        self.assertEqual(len(client.requests), 3)
        for key in ("stage_one", "stage_two", "stage_three"):
            self.assertIsNotNone(getattr(out, key))
        # explicit linkage: later stages carry the SAME snapshot id
        self.assertEqual(out.stage_one["evidence_snapshot_id"], self.snap.snapshot_id)
        self.assertEqual(out.stage_two["evidence_snapshot_id"], self.snap.snapshot_id)
        self.assertEqual(out.stage_three["evidence_snapshot_id"], self.snap.snapshot_id)
        self.assertEqual(out.stage_three["stage_one_ref"]["evidence_snapshot_id"], self.snap.snapshot_id)
        self.assertEqual(out.stage_three["plan_execution_status"], "NOT_EXECUTED")
        self.assertEqual(out.stage_three["plan_approval_status"], "NOT_APPROVED")
        self.assertEqual({"stage_01", "stage_02", "stage_03"}, set(out.metadata))

    def test_stage_one_failure_stops_everything_downstream(self):
        client = ScriptedClient(LLMTimeoutError("boom"))
        out = run_stages(self.snap, self.context, client=client)
        self.assertEqual((out.status, out.failure_stage), (S.FAILED, "stage_01"))
        self.assertEqual(len(client.requests), 1)
        self.assertIsNone(out.stage_one)
        self.assertIsNone(out.stage_two)
        self.assertIsNone(out.stage_three)

    def test_invalid_stage_one_output_is_a_failure_not_a_result(self):
        client = ScriptedClient(reply("not json"))
        out = run_stages(self.snap, self.context, client=client)
        self.assertEqual((out.status, out.failure_stage, out.failure_category), (S.FAILED, "stage_01", "invalid_output"))

    def test_stage_two_failure_keeps_stage_one_and_fabricates_nothing(self):
        client = ScriptedClient(self.one, LLMTimeoutError("boom"))
        out = run_stages(self.snap, self.context, client=client)
        self.assertEqual((out.status, out.failure_stage), (S.PARTIAL, "stage_02"))
        self.assertIsNotNone(out.stage_one)
        self.assertIsNone(out.stage_two)
        self.assertIsNone(out.stage_three)
        self.assertEqual(len(client.requests), 2)                       # stage 01 was NOT run again

    def test_stage_three_failure_keeps_stage_one_and_two(self):
        client = ScriptedClient(self.one, self.two, LLMTimeoutError("boom"))
        out = run_stages(self.snap, self.context, client=client)
        self.assertEqual((out.status, out.failure_stage), (S.PARTIAL, "stage_03"))
        self.assertIsNotNone(out.stage_one)
        self.assertIsNotNone(out.stage_two)
        self.assertIsNone(out.stage_three)
        self.assertEqual(len(client.requests), 3)

    def test_invalid_stage_three_output_is_rejected_and_earlier_results_kept(self):
        client = ScriptedClient(self.one, self.two, reply({"planning_status": "COMPLETED"}))
        out = run_stages(self.snap, self.context, client=client)
        self.assertEqual((out.status, out.failure_stage, out.failure_category), (S.PARTIAL, "stage_03", "invalid_output"))
        self.assertIsNone(out.stage_three)

    def test_insufficient_evidence_never_asks_the_model_to_classify(self):
        snap = fx.insufficient_samples()
        client = ScriptedClient(reply(fx.empty_output(snap)))           # ONLY stage 01 may call a provider
        out = run_stages(snap, ctx(), client=client)
        self.assertEqual(out.status, S.COMPLETED)
        self.assertEqual(len(client.requests), 1)
        self.assertEqual(out.stage_two["recommendation_status"], "INSUFFICIENT_EVIDENCE")
        self.assertIsNone(out.stage_two["recommended_state"])
        self.assertFalse(out.metadata["stage_02"]["provider_called"])
        self.assertFalse(out.metadata["stage_03"]["provider_called"])
        self.assertEqual(out.stage_three["planning_status"], "LIMITED_EVIDENCE")
        self.assertEqual({p["intervention_type"] for p in out.stage_three["interventions"]}, {"COLLECT_MORE_EVIDENCE"})

    def test_nothing_supplied_is_not_a_failure(self):
        snap = fx.nothing_supplied()
        out = run_stages(snap, ctx(), client=ScriptedClient(reply(fx.empty_output(snap))))
        self.assertEqual(out.status, S.COMPLETED)

    def test_a_technical_failure_is_never_reported_as_insufficient_evidence(self):
        out = run_stages(self.snap, self.context, client=ScriptedClient(self.one, LLMTimeoutError("x")))
        self.assertNotEqual((out.stage_two or {}).get("recommendation_status"), "INSUFFICIENT_EVIDENCE")

    def test_substituted_stage_one_is_rejected_by_stage_two(self):
        # Stage 01 output for ANOTHER snapshot must not be accepted downstream: the stage services revalidate identity.
        other = fx.nothing_supplied()
        from .evidence_analysis import EvidenceAnalysisResult
        from .evidence_state import StateRecommendationError, StateRecommendationService
        foreign = EvidenceAnalysisResult(fx.empty_output(other), {"validation": "passed"})
        with self.assertRaises(StateRecommendationError):
            StateRecommendationService(client=FakeClient(self.two)).recommend(self.snap, foreign)

    def test_model_output_cannot_authorise_execution(self):
        out = run_stages(self.snap, self.context, client=ScriptedClient(self.one, self.two, self.three))
        for proposal in out.stage_three["interventions"]:
            self.assertEqual((proposal["execution_status"], proposal["approval_status"]), ("NOT_EXECUTED", "NOT_APPROVED"))
        self.assertEqual(out.stage_three["autonomy_context"]["grants_execution"], False)

    def test_unexpected_exception_becomes_an_explicit_failure(self):
        class Boom:
            def complete(self, request):
                raise RuntimeError("secret provider text")

        out = run_stages(self.snap, self.context, client=Boom())
        self.assertEqual((out.status, out.failure_stage, out.failure_category), (S.FAILED, "stage_01", "unexpected"))
        self.assertNotIn("secret", repr(out.metadata))
