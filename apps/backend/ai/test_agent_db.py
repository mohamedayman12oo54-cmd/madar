"""Stage 04 integration on a real database (PostgreSQL in CI): gates, persistence, approval lifecycle, autonomy modes,
quotas, quiz adapter, API contract and the collectors' scoped reads. All data is synthetic, providers are mocked, the
entitlement decision is stubbed (billing has its own suite), and no live LLM is ever called."""
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

from django.test import override_settings
from django.utils import timezone

from accounts.testing import make_enrollment
from billing import capabilities
from environments.tenancy_testing import TenantTestCase

from . import agent_execution as ex
from . import agent_gates
from . import evidence_testing as fx
from .agent_collectors import CollectionScopeError, fetch_rows
from .agent_models import AgentActivation, AgentAuditEvent, AgentRun, AutonomyMode, InterventionProposal
from .agent_pipeline import run_agent_operation
from .llm import LLMTimeoutError
from .models import AIOperation
from .test_agent_pipeline import ScriptedClient
from .test_evidence_analysis import reply, valid_for
from .test_evidence_intervention_contract import item as plan_item, plan, ref
from .test_evidence_intervention_policy import ctx, opt
from .test_evidence_state_contract import output as state_output

BASE = "/api/v1/ai/agent/"
P = InterventionProposal.Status
ALL_CAPS = SimpleNamespace(capabilities=capabilities.ALL_CAPABILITIES)
NO_CAPS = SimpleNamespace(capabilities=frozenset())


def stub_entitlements(decision=ALL_CAPS):
    return mock.patch("billing.entitlements.decide", return_value=decision)


@override_settings(AGENT_FEATURE_ENABLED=True)
class AgentBase(TenantTestCase):
    def setUp(self):
        super().setUp()
        from academics.models import Grade, Group
        from content.models import ContentItem

        patcher = stub_entitlements()
        patcher.start()
        self.addCleanup(patcher.stop)
        self.grade = Grade.objects.create(environment=self.env_a, name="g")
        self.group = Group.objects.create(environment=self.env_a, grade=self.grade, name="G1")
        self.enrollment = make_enrollment(self.env_a, self.make_student_in(self.env_a, "201066600001"), self.grade, self.group)
        self.item = ContentItem.objects.create(environment=self.env_a, title="درس", description="d" * 80,
                                               published_at=timezone.now() - timedelta(days=5))
        self.item.target_grades.add(self.grade)
        self.activation = AgentActivation.objects.create(environment=self.env_a, enabled=True)

    # -- helpers ---------------------------------------------------------------------------------------------------
    def set_mode(self, mode, **limits):
        self.activation.autonomy_mode = mode
        for key, value in limits.items():
            setattr(self.activation, key, value)
        self.activation.save()

    def submit(self, **kw):
        out = ex.submit_analysis(self.env_a, self.teacher_a, self.enrollment, **kw)
        self.assertTrue(out.ok, out.reason)
        return out.run

    def scripted(self, snap):
        e = ref(snap, fx.EX)
        three = reply(plan(plan_item("TARGETED_QUIZ", [e], [f"content.{self.item.id}"]), plan_item("TEACHER_REVIEW", [e], [])))
        return ScriptedClient(reply(valid_for(snap)), reply(state_output("NEEDS_FOLLOW_UP", snap=snap)), three)

    def run_pipeline(self, run=None, client=None):
        """Run the worker entry for `run` on a fixture snapshot / catalog (the collectors are tested separately)."""
        run = run or self.submit()
        snap = fx.high_attendance_low_academic()
        client = client or self.scripted(snap)
        context = ctx(opt(f"content.{self.item.id}"), mode=self.activation.autonomy_mode)
        op = AIOperation.objects.get(pk=run.operation_id)
        AIOperation.objects.filter(pk=op.pk).update(status=AIOperation.Status.PROCESSING)
        op.refresh_from_db()
        with mock.patch("ai.agent_pipeline.collect_snapshot", return_value=snap), \
                mock.patch("ai.agent_pipeline.build_intervention_context", return_value=context):
            result = run_agent_operation(op, client=client)
        run.refresh_from_db()
        return run, result, client

    def quiz_proposal(self, run):
        return run.proposals.get(intervention_type="TARGETED_QUIZ")

    def grade_b(self):
        from academics.models import Grade
        return Grade.objects.create(environment=self.env_b, name="gb")


class Gates(AgentBase):
    def test_disabled_flag_blocks_submit_and_hides_every_route_but_status(self):
        with override_settings(AGENT_FEATURE_ENABLED=False):
            self.assertEqual(ex.submit_analysis(self.env_a, self.teacher_a, self.enrollment).reason, agent_gates.FEATURE_DISABLED)
            status = self.client_a.get(BASE + "status/", **self.with_env(self.env_a.id))
            self.assertEqual(status.status_code, 200)
            self.assertFalse(status.json()["available"])
            for url in ("settings/", "proposals/", "activity/", f"enrollments/{self.enrollment.id}/"):
                r = self.client_a.get(BASE + url, **self.with_env(self.env_a.id))
                self.assertEqual(r.status_code, 404, url)
            r = self.client_a.post(BASE + "analyses/", {"enrollment_id": self.enrollment.id}, format="json", **self.with_env(self.env_a.id))
            self.assertEqual(r.status_code, 404)
        self.assertEqual(AIOperation.objects.filter(kind="monitoring_agent").count(), 0)

    def test_flag_default_is_off(self):
        from config import settings as project_settings
        self.assertFalse(project_settings.env_bool("AGENT_FEATURE_ENABLED_UNSET_FOR_TEST", False))
        with override_settings():
            from django.conf import settings
            del settings.AGENT_FEATURE_ENABLED
            self.assertFalse(agent_gates.feature_enabled())

    def test_missing_entitlement_blocks(self):
        with stub_entitlements(NO_CAPS):
            self.assertEqual(ex.submit_analysis(self.env_a, self.teacher_a, self.enrollment).reason, agent_gates.NO_ENTITLEMENT)

    def test_environment_not_activated_blocks(self):
        self.activation.enabled = False
        self.activation.save()
        self.assertEqual(ex.submit_analysis(self.env_a, self.teacher_a, self.enrollment).reason, agent_gates.NOT_ACTIVATED)
        AgentActivation.objects.all().delete()
        self.assertEqual(ex.submit_analysis(self.env_a, self.teacher_a, self.enrollment).reason, agent_gates.NOT_ACTIVATED)

    def test_only_the_environment_owner_may_request(self):
        self.assertEqual(ex.submit_analysis(self.env_a, self.teacher_b, self.enrollment).reason, agent_gates.NOT_ENVIRONMENT_OWNER)

    def test_foreign_enrollment_is_refused_and_invisible_through_the_api(self):
        other = make_enrollment(self.env_b, self.make_student_in(self.env_b, "201066600002"), self.grade_b(), None)
        self.assertEqual(ex.submit_analysis(self.env_a, self.teacher_a, other).reason, agent_gates.ENROLLMENT_NOT_AUTHORIZED)
        r = self.client_a.post(BASE + "analyses/", {"enrollment_id": other.id}, format="json", **self.with_env(self.env_a.id))
        self.assertEqual(r.status_code, 404)

    def test_cross_tenant_header_is_denied(self):
        r = self.client_b.get(BASE + "proposals/", **self.with_env(self.env_a.id))
        self.assertEqual(r.status_code, 403)

    def test_anonymous_has_no_access(self):
        from rest_framework.test import APIClient
        self.assertIn(APIClient().get(BASE + "status/").status_code, (401, 403))

    def test_worker_revalidates_a_gate_withdrawn_after_submit(self):
        run = self.submit()
        with override_settings(AGENT_FEATURE_ENABLED=False):
            run, result, client = self.run_pipeline(run)
        self.assertEqual((run.status, run.failure_category), (AgentRun.Status.REJECTED, agent_gates.FEATURE_DISABLED))
        self.assertEqual(client.requests, [])                                # no provider call for a refused run
        self.assertEqual(result, "failed")
        self.assertFalse(run.proposals.exists())

    def test_worker_refuses_after_entitlement_is_lost(self):
        run = self.submit()
        with stub_entitlements(NO_CAPS):
            run, _, client = self.run_pipeline(run)
        self.assertEqual((run.status, run.failure_category), (AgentRun.Status.REJECTED, agent_gates.NO_ENTITLEMENT))
        self.assertEqual(client.requests, [])


class Submit(AgentBase):
    def test_submit_creates_pending_operation_and_never_calls_a_model(self):
        with mock.patch("ai.agent_pipeline.run_stages") as stages:
            run = self.submit()
        stages.assert_not_called()
        self.assertEqual((run.status, run.operation.kind, run.operation.status), (AgentRun.Status.PENDING, "monitoring_agent", "pending"))

    def test_idempotency_key_returns_the_same_run(self):
        a = self.submit(idempotency_key="k1")
        b = ex.submit_analysis(self.env_a, self.teacher_a, self.enrollment, idempotency_key="k1")
        self.assertEqual((b.ok, b.run.id), (True, a.id))
        self.assertEqual(AIOperation.objects.filter(kind="monitoring_agent").count(), 1)

    def test_in_flight_run_blocks_a_duplicate_execution(self):
        a = self.submit()
        b = ex.submit_analysis(self.env_a, self.teacher_a, self.enrollment)
        self.assertEqual((b.ok, b.created, b.run.id), (True, False, a.id))
        self.assertEqual(AgentRun.objects.filter(enrollment=self.enrollment).count(), 1)

    def test_min_interval_is_enforced_only_when_configured(self):
        self.run_pipeline()
        self.assertTrue(ex.submit_analysis(self.env_a, self.teacher_a, self.enrollment).ok)   # no interval configured
        AgentRun.objects.filter(status=AgentRun.Status.PENDING).delete()
        self.set_mode(AutonomyMode.SUGGEST_ONLY, min_analysis_interval_hours=24)
        out = ex.submit_analysis(self.env_a, self.teacher_a, self.enrollment)
        self.assertEqual((out.ok, out.reason), (False, ex.ANALYSIS_TOO_SOON))

    def test_api_submit_returns_202_then_200_for_the_in_flight_run(self):
        body = {"enrollment_id": self.enrollment.id}
        first = self.client_a.post(BASE + "analyses/", body, format="json", **self.with_env(self.env_a.id))
        again = self.client_a.post(BASE + "analyses/", body, format="json", **self.with_env(self.env_a.id))
        self.assertEqual((first.status_code, again.status_code), (202, 200))
        self.assertEqual(first.json()["id"], again.json()["id"])

    def test_legacy_operation_listing_never_shows_agent_runs(self):
        self.submit()
        r = self.client_a.get("/api/v1/ai/operations/", **self.with_env(self.env_a.id))
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(len(body["results"]) if isinstance(body, dict) else len(body), 0)


class Persistence(AgentBase):
    def test_successful_run_persists_linked_results_and_audit(self):
        run, result, _ = self.run_pipeline()
        self.assertEqual((result, run.status, run.is_current), ("completed", AgentRun.Status.COMPLETED, True))
        self.assertEqual(run.snapshot_id, run.stage_one["evidence_snapshot_id"])
        self.assertEqual(run.snapshot_id, run.stage_two["evidence_snapshot_id"])
        self.assertEqual(run.snapshot_id, run.stage_three["evidence_snapshot_id"])
        self.assertEqual(run.operation.status, "completed")
        self.assertEqual(run.proposals.count(), 2)
        events = set(AgentAuditEvent.objects.filter(run=run).values_list("event", flat=True))
        self.assertTrue({"analysis_requested", "run_completed", "proposal_created"} <= events)

    def test_suggest_only_proposals_are_advisory_and_not_approvable(self):
        run, *_ = self.run_pipeline()
        self.assertEqual(set(run.proposals.values_list("status", flat=True)), {P.PROPOSED})
        out = ex.approve(self.env_a, self.teacher_a, self.quiz_proposal(run).proposal_id)
        self.assertEqual((out.ok, out.reason), (False, ex.BAD_TRANSITION))

    def test_new_completed_run_supersedes_the_previous_current_one(self):
        first, *_ = self.run_pipeline()
        second, *_ = self.run_pipeline()
        first.refresh_from_db()
        self.assertEqual((first.is_current, second.is_current), (False, True))
        self.assertEqual(AgentRun.objects.filter(enrollment=self.enrollment, is_current=True).count(), 1)

    def test_stage_two_failure_is_partial_not_current_and_has_no_proposals(self):
        snap = fx.high_attendance_low_academic()
        run, result, _ = self.run_pipeline(client=ScriptedClient(reply(valid_for(snap)), LLMTimeoutError("t")))
        self.assertEqual((run.status, run.failure_stage, run.is_current), (AgentRun.Status.PARTIAL, "stage_02", False))
        self.assertIsNotNone(run.stage_one)
        self.assertIsNone(run.stage_two)
        self.assertFalse(run.proposals.exists())
        self.assertEqual(result, "completed")                                    # usable partial output, explicitly flagged

    def test_stage_one_failure_is_failed_and_the_operation_fails(self):
        run, result, _ = self.run_pipeline(client=ScriptedClient(LLMTimeoutError("t")))
        self.assertEqual((run.status, run.operation.status, result), (AgentRun.Status.FAILED, "failed", "failed"))

    def test_a_failed_run_never_replaces_the_current_result(self):
        good, *_ = self.run_pipeline()
        bad, *_ = self.run_pipeline(client=ScriptedClient(LLMTimeoutError("t")))
        good.refresh_from_db()
        self.assertTrue(good.is_current)
        self.assertFalse(bad.is_current)

    def test_gate_withdrawn_while_the_model_was_working_publishes_nothing(self):
        client = self.scripted(fx.high_attendance_low_academic())
        original = client.complete

        def complete(request):
            AgentActivation.objects.filter(environment=self.env_a).update(enabled=False)
            return original(request)

        client.complete = complete
        run, *_ = self.run_pipeline(client=client)
        self.assertEqual(run.status, AgentRun.Status.REJECTED)
        self.assertFalse(run.proposals.exists())
        self.assertFalse(run.is_current)

    def test_official_educational_records_are_never_touched(self):
        from evaluation.models import StudentState
        StudentState.objects.create(environment=self.env_a, enrollment=self.enrollment, month=timezone.now().date().replace(day=1),
                                    state="good", finalized_by=self.teacher_a)
        before = list(StudentState.objects.values_list("id", "state", "updated_at"))
        self.set_mode(AutonomyMode.AUTOMATIC_WITHIN_LIMITS, quiz_weekly_limit=3)
        self.run_pipeline()
        self.assertEqual(list(StudentState.objects.values_list("id", "state", "updated_at")), before)


class Approval(AgentBase):
    def setUp(self):
        super().setUp()
        self.set_mode(AutonomyMode.CREATE_WITH_APPROVAL)
        self.run, *_ = self.run_pipeline()
        self.quiz = self.quiz_proposal(self.run)

    def test_proposals_wait_for_approval(self):
        self.assertEqual(set(self.run.proposals.values_list("status", flat=True)), {P.PENDING_APPROVAL})

    def test_execution_requires_approval(self):
        out = ex.execute_proposal(self.env_a, self.teacher_a, self.quiz.proposal_id)
        self.assertEqual((out.ok, out.reason), (False, ex.NOT_APPROVED))
        self.assertEqual(AIOperation.objects.filter(kind="quiz_generation").count(), 0)

    def test_approved_quiz_becomes_one_existing_quiz_operation(self):
        self.assertTrue(ex.approve(self.env_a, self.teacher_a, self.quiz.proposal_id).ok)
        out = ex.execute_proposal(self.env_a, self.teacher_a, self.quiz.proposal_id)
        self.assertTrue(out.ok, out.reason)
        op = AIOperation.objects.get(kind="quiz_generation")
        self.assertEqual((op.enrollment_id, op.content_id, op.environment_id), (self.enrollment.id, self.item.id, self.env_a.id))
        self.assertEqual(op.status, "pending")
        self.quiz.refresh_from_db()
        self.assertEqual(self.quiz.status, P.EXECUTING)                          # requested, NOT yet generated / available
        self.assertEqual(self.quiz.quiz_operation_id, op.id)
        self.assertTrue(AgentAuditEvent.objects.filter(proposal=self.quiz, event="execution_allowed", allowed=True).exists())

    def test_duplicate_execution_creates_no_second_quiz(self):
        ex.approve(self.env_a, self.teacher_a, self.quiz.proposal_id)
        ex.execute_proposal(self.env_a, self.teacher_a, self.quiz.proposal_id)
        again = ex.execute_proposal(self.env_a, self.teacher_a, self.quiz.proposal_id)
        self.assertEqual((again.ok, again.reason), (False, ex.ALREADY_EXECUTED))
        self.assertEqual(AIOperation.objects.filter(kind="quiz_generation").count(), 1)

    def test_approval_cannot_be_replayed_or_reused_across_proposals(self):
        other = self.run.proposals.get(intervention_type="TEACHER_REVIEW")
        self.assertTrue(ex.approve(self.env_a, self.teacher_a, self.quiz.proposal_id).ok)
        replay = ex.approve(self.env_a, self.teacher_a, self.quiz.proposal_id)
        self.assertEqual((replay.ok, replay.reason), (False, ex.BAD_TRANSITION))
        other.refresh_from_db()
        self.assertEqual(other.status, P.PENDING_APPROVAL)                       # approving one never approves another
        self.assertEqual(ex.execute_proposal(self.env_a, self.teacher_a, other.proposal_id).reason, ex.NOT_EXECUTABLE_TYPE)

    def test_rejected_or_cancelled_proposals_cannot_execute(self):
        self.assertTrue(ex.reject(self.env_a, self.teacher_a, self.quiz.proposal_id).ok)
        self.assertEqual(ex.execute_proposal(self.env_a, self.teacher_a, self.quiz.proposal_id).reason, ex.NOT_APPROVED)
        self.assertEqual(ex.approve(self.env_a, self.teacher_a, self.quiz.proposal_id).reason, ex.BAD_TRANSITION)
        run, *_ = self.run_pipeline()
        second = self.quiz_proposal(run)
        ex.approve(self.env_a, self.teacher_a, second.proposal_id)
        self.assertTrue(ex.cancel(self.env_a, self.teacher_a, second.proposal_id).ok)
        self.assertEqual(ex.execute_proposal(self.env_a, self.teacher_a, second.proposal_id).reason, ex.NOT_APPROVED)

    def test_only_the_owner_decides_and_foreign_ids_are_not_found(self):
        self.assertEqual(ex.approve(self.env_a, self.teacher_b, self.quiz.proposal_id).reason, agent_gates.NOT_ENVIRONMENT_OWNER)
        self.assertEqual(ex.approve(self.env_b, self.teacher_b, self.quiz.proposal_id).reason, ex.NO_SUCH)
        self.assertEqual(ex.execute_proposal(self.env_b, self.teacher_b, self.quiz.proposal_id).reason, ex.NO_SUCH)
        self.assertFalse(ex.approve(self.env_a, None, self.quiz.proposal_id).ok)            # no agent / anonymous approver

    def test_refused_decisions_are_audited(self):
        ex.execute_proposal(self.env_a, self.teacher_a, self.quiz.proposal_id)
        self.assertTrue(AgentAuditEvent.objects.filter(event="execution_refused", allowed=False, reason=ex.NOT_APPROVED).exists())

    def test_pending_approval_expires_when_a_ttl_is_configured(self):
        self.activation.approval_ttl_hours = 1
        self.activation.save()
        run, *_ = self.run_pipeline()
        q = self.quiz_proposal(run)
        later = timezone.now() + timedelta(hours=2)
        self.assertEqual(ex.approve(self.env_a, self.teacher_a, q.proposal_id, now=later).reason, ex.EXPIRED)
        q.refresh_from_db()
        self.assertEqual(q.status, P.EXPIRED)                                    # the EXPIRED state really committed

    def test_approved_but_expired_proposal_does_not_execute(self):
        self.activation.approval_ttl_hours = 1
        self.activation.save()
        run, *_ = self.run_pipeline()
        q = self.quiz_proposal(run)
        ex.approve(self.env_a, self.teacher_a, q.proposal_id)
        out = ex.execute_proposal(self.env_a, self.teacher_a, q.proposal_id, now=timezone.now() + timedelta(hours=2))
        self.assertEqual((out.ok, out.reason), (False, ex.EXPIRED))
        self.assertEqual(AIOperation.objects.filter(kind="quiz_generation").count(), 0)

    def test_authorization_is_revalidated_at_execution_time(self):
        ex.approve(self.env_a, self.teacher_a, self.quiz.proposal_id)
        with override_settings(AGENT_FEATURE_ENABLED=False):
            self.assertEqual(ex.execute_proposal(self.env_a, self.teacher_a, self.quiz.proposal_id).reason, agent_gates.FEATURE_DISABLED)
        with stub_entitlements(NO_CAPS):
            self.assertEqual(ex.execute_proposal(self.env_a, self.teacher_a, self.quiz.proposal_id).reason, agent_gates.NO_ENTITLEMENT)
        self.enrollment.is_active = False
        self.enrollment.save()
        self.assertEqual(ex.execute_proposal(self.env_a, self.teacher_a, self.quiz.proposal_id).reason, agent_gates.ENROLLMENT_NOT_AUTHORIZED)
        self.assertEqual(AIOperation.objects.filter(kind="quiz_generation").count(), 0)

    def test_stale_run_cannot_be_executed_and_a_fresh_one_can_be_approved(self):
        ex.approve(self.env_a, self.teacher_a, self.quiz.proposal_id)
        newer, *_ = self.run_pipeline()                                           # supersedes self.run
        self.assertEqual(ex.execute_proposal(self.env_a, self.teacher_a, self.quiz.proposal_id).reason, ex.RUN_STALE)
        self.assertTrue(ex.approve(self.env_a, self.teacher_a, self.quiz_proposal(newer).proposal_id).ok)

    def test_content_must_still_be_published(self):
        ex.approve(self.env_a, self.teacher_a, self.quiz.proposal_id)
        self.item.published_at = None
        self.item.save()
        self.assertEqual(ex.execute_proposal(self.env_a, self.teacher_a, self.quiz.proposal_id).reason, ex.CONTENT_UNAVAILABLE)

    def test_uploaded_video_without_a_ready_transcript_is_refused(self):
        from content.models import ContentItem
        ex.approve(self.env_a, self.teacher_a, self.quiz.proposal_id)
        ContentItem.objects.filter(pk=self.item.pk).update(source=ContentItem.Source.UPLOAD)
        self.assertEqual(ex.execute_proposal(self.env_a, self.teacher_a, self.quiz.proposal_id).reason, ex.CONTENT_UNAVAILABLE)

    def test_missing_quiz_entitlement_blocks_execution(self):
        ex.approve(self.env_a, self.teacher_a, self.quiz.proposal_id)
        only_analysis = SimpleNamespace(capabilities=frozenset({capabilities.AI_PERFORMANCE_ANALYSIS}))
        with stub_entitlements(only_analysis):
            self.assertEqual(ex.execute_proposal(self.env_a, self.teacher_a, self.quiz.proposal_id).reason, ex.NO_QUIZ_CAPABILITY)

    def test_suggest_only_mode_never_executes_even_for_an_approved_row(self):
        ex.approve(self.env_a, self.teacher_a, self.quiz.proposal_id)
        self.set_mode(AutonomyMode.SUGGEST_ONLY)
        self.assertEqual(ex.execute_proposal(self.env_a, self.teacher_a, self.quiz.proposal_id).reason, ex.MODE_SUGGEST_ONLY)

    def test_weekly_limit_applies_to_approved_execution_when_configured(self):
        self.set_mode(AutonomyMode.CREATE_WITH_APPROVAL, quiz_weekly_limit=1)
        ex.approve(self.env_a, self.teacher_a, self.quiz.proposal_id)
        self.assertTrue(ex.execute_proposal(self.env_a, self.teacher_a, self.quiz.proposal_id).ok)
        run, *_ = self.run_pipeline()
        second = self.quiz_proposal(run)
        ex.approve(self.env_a, self.teacher_a, second.proposal_id)
        out = ex.execute_proposal(self.env_a, self.teacher_a, second.proposal_id)
        self.assertEqual((out.ok, out.reason), (False, ex.QUOTA_EXCEEDED))
        self.assertEqual(AIOperation.objects.filter(kind="quiz_generation").count(), 1)

    def test_quota_window_rolls_after_seven_days(self):
        self.set_mode(AutonomyMode.CREATE_WITH_APPROVAL, quiz_weekly_limit=1)
        ex.approve(self.env_a, self.teacher_a, self.quiz.proposal_id)
        ex.execute_proposal(self.env_a, self.teacher_a, self.quiz.proposal_id)
        run, *_ = self.run_pipeline()
        second = self.quiz_proposal(run)
        later = timezone.now() + timedelta(days=8)
        ex.approve(self.env_a, self.teacher_a, second.proposal_id, now=later)
        self.assertTrue(ex.execute_proposal(self.env_a, self.teacher_a, second.proposal_id, now=later).ok)


class Automatic(AgentBase):
    def test_automatic_mode_without_a_configured_limit_executes_nothing(self):
        self.set_mode(AutonomyMode.AUTOMATIC_WITHIN_LIMITS)
        run, *_ = self.run_pipeline()
        self.assertEqual(AIOperation.objects.filter(kind="quiz_generation").count(), 0)
        self.assertEqual(self.quiz_proposal(run).status, P.PENDING_APPROVAL)
        self.assertTrue(AgentAuditEvent.objects.filter(reason=ex.AUTO_NOT_CONFIGURED).exists())

    def test_automatic_mode_executes_only_permitted_types_within_the_limit(self):
        self.set_mode(AutonomyMode.AUTOMATIC_WITHIN_LIMITS, quiz_weekly_limit=1)
        run, *_ = self.run_pipeline()
        self.assertEqual(self.quiz_proposal(run).status, P.EXECUTING)
        self.assertEqual(run.proposals.get(intervention_type="TEACHER_REVIEW").status, P.PENDING_APPROVAL)
        self.assertEqual(AIOperation.objects.filter(kind="quiz_generation").count(), 1)
        run2, *_ = self.run_pipeline()                                            # the weekly limit of 1 is now used up
        self.assertEqual(self.quiz_proposal(run2).status, P.PENDING_APPROVAL)
        self.assertEqual(AIOperation.objects.filter(kind="quiz_generation").count(), 1)

    def test_automatic_execution_is_blocked_by_a_disabled_flag(self):
        self.set_mode(AutonomyMode.AUTOMATIC_WITHIN_LIMITS, quiz_weekly_limit=2)
        run = self.submit()
        with override_settings(AGENT_FEATURE_ENABLED=False):
            self.run_pipeline(run)
        self.assertEqual(AIOperation.objects.filter(kind="quiz_generation").count(), 0)

    def test_a_limit_alone_never_enables_automatic_execution(self):
        self.set_mode(AutonomyMode.SUGGEST_ONLY, quiz_weekly_limit=5)
        self.run_pipeline()
        self.assertEqual(AIOperation.objects.filter(kind="quiz_generation").count(), 0)


class QuizProgress(AgentBase):
    def setUp(self):
        super().setUp()
        self.set_mode(AutonomyMode.CREATE_WITH_APPROVAL)
        run, *_ = self.run_pipeline()
        self.p = self.quiz_proposal(run)
        ex.approve(self.env_a, self.teacher_a, self.p.proposal_id)
        ex.execute_proposal(self.env_a, self.teacher_a, self.p.proposal_id)
        self.p.refresh_from_db()

    def test_executing_is_not_reported_as_generated(self):
        from .agent_views import proposal_payload
        payload = proposal_payload(self.p)
        self.assertEqual(payload["status"], P.EXECUTING)
        self.assertFalse(payload["quiz"]["generated"])

    def test_completed_operation_with_a_quiz_marks_the_proposal_completed(self):
        from studentarea.models import Quiz
        op = self.p.quiz_operation
        Quiz.objects.create(environment=self.env_a, enrollment=self.enrollment, content=self.item, operation=op, questions=[])
        AIOperation.objects.filter(pk=op.pk).update(status="completed")
        ex.on_operation_finished(AIOperation.objects.get(pk=op.pk))
        self.p.refresh_from_db()
        self.assertEqual(self.p.status, P.COMPLETED)

    def test_failed_operation_marks_the_proposal_failed(self):
        op = self.p.quiz_operation
        AIOperation.objects.filter(pk=op.pk).update(status="failed")
        ex.on_operation_finished(AIOperation.objects.get(pk=op.pk))
        self.p.refresh_from_db()
        self.assertEqual((self.p.status, self.p.execution_error), (P.FAILED, "quiz_generation_failed"))


class Api(AgentBase):
    def get(self, path):
        return self.client_a.get(BASE + path, **self.with_env(self.env_a.id))

    def post(self, path, body=None):
        return self.client_a.post(BASE + path, body or {}, format="json", **self.with_env(self.env_a.id))

    def test_overview_separates_official_state_from_ai_and_has_no_confidence(self):
        from evaluation.models import StudentState
        StudentState.objects.create(environment=self.env_a, enrollment=self.enrollment, month=timezone.now().date().replace(day=1),
                                    state="at_risk", finalized_by=self.teacher_a)
        self.run_pipeline()
        data = self.get(f"enrollments/{self.enrollment.id}/").json()
        self.assertEqual((data["official_state"]["source"], data["official_state"]["state"]), ("TEACHER_OFFICIAL", "at_risk"))
        self.assertEqual(data["current"]["state_recommendation"]["source"], "AI_ADVISORY")
        self.assertFalse(data["current"]["state_recommendation"]["official"])
        self.assertNotIn("confidence", str(data).lower())

    def test_overview_without_any_run_is_honest_not_fabricated(self):
        data = self.get(f"enrollments/{self.enrollment.id}/").json()
        self.assertEqual((data["current"], data["in_flight"], data["history"], data["proposals"]), (None, None, [], []))
        self.assertIsNone(data["official_state"])

    def test_settings_roundtrip_validates_values(self):
        r = self.client_a.put(BASE + "settings/", {"autonomy_mode": "CREATE_WITH_APPROVAL", "quiz_weekly_limit": 2},
                              format="json", **self.with_env(self.env_a.id))
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["limits"]["quiz_weekly_limit"], 2)
        for bad in ({"autonomy_mode": "FULL_AUTO"}, {"quiz_weekly_limit": 0}, {"quiz_weekly_limit": "3"}, {"enabled": "yes"},
                    {"approval_ttl_hours": True}):
            r = self.client_a.put(BASE + "settings/", bad, format="json", **self.with_env(self.env_a.id))
            self.assertEqual(r.status_code, 400, bad)
        self.assertTrue(AgentAuditEvent.objects.filter(event="settings_changed").exists())

    def test_settings_default_is_suggest_only_and_automatic_unavailable(self):
        AgentActivation.objects.all().delete()
        data = self.get("settings/").json()
        self.assertEqual((data["autonomy_mode"], data["enabled"], data["automatic_execution_available"]), ("SUGGEST_ONLY", False, False))

    def test_action_endpoints_refuse_foreign_proposals_and_replays(self):
        self.set_mode(AutonomyMode.CREATE_WITH_APPROVAL)
        run, *_ = self.run_pipeline()
        pid = self.quiz_proposal(run).proposal_id
        r = self.client_b.post(f"{BASE}proposals/{pid}/approve/", {}, format="json", **self.with_env(self.env_b.id))
        self.assertEqual(r.status_code, 404)
        self.assertEqual(self.post(f"proposals/{pid}/approve/").status_code, 200)
        self.assertEqual(self.post(f"proposals/{pid}/approve/").status_code, 409)
        self.assertEqual(self.post(f"proposals/{pid}/explode/").status_code, 404)

    def test_execute_via_api_and_activity_log(self):
        self.set_mode(AutonomyMode.CREATE_WITH_APPROVAL)
        run, *_ = self.run_pipeline()
        pid = self.quiz_proposal(run).proposal_id
        self.post(f"proposals/{pid}/approve/")
        r = self.post(f"proposals/{pid}/execute/")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["status"], "executing")
        self.assertFalse(r.json()["quiz"]["generated"])
        self.assertIn("execution_allowed", [e["event"] for e in self.get("activity/").json()["results"]])

    def test_refusal_never_leaks_internal_detail(self):
        self.set_mode(AutonomyMode.CREATE_WITH_APPROVAL)
        run, *_ = self.run_pipeline()
        r = self.post(f"proposals/{self.quiz_proposal(run).proposal_id}/execute/")
        self.assertEqual(r.status_code, 403)
        self.assertEqual(set(r.json()), {"code", "detail"})


class CollectorsOnDatabase(AgentBase):
    def setUp(self):
        super().setUp()
        self.ref = timezone.now().replace(microsecond=0) + timedelta(hours=1)   # after every row created 'now'

    def test_foreign_enrollment_is_rejected_before_any_read(self):
        other = make_enrollment(self.env_b, self.make_student_in(self.env_b, "201066600003"), self.grade_b(), None)
        with self.assertRaises(CollectionScopeError):
            fetch_rows(self.env_a, other, self.ref)

    def test_inactive_enrollment_is_rejected(self):
        self.enrollment.is_active = False
        self.enrollment.save()
        with self.assertRaises(CollectionScopeError):
            fetch_rows(self.env_a, self.enrollment, self.ref)

    def test_reads_only_this_enrollments_records(self):
        from learning.models import Attempt, Exam
        from scheduling.models import AttendanceRecord, SessionInstance
        from studentarea.models import Quiz, QuizAttempt

        mine = self.enrollment
        theirs = make_enrollment(self.env_a, self.make_student_in(self.env_a, "201066600004"), self.grade, self.group)
        exam = Exam.objects.create(environment=self.env_a, title="e", published_at=self.ref - timedelta(days=20))
        Attempt.objects.create(exam=exam, enrollment=mine, number=1, deadline_at=self.ref,
                               submitted_at=self.ref - timedelta(days=3), score=8, max_score=10)
        Attempt.objects.create(exam=exam, enrollment=theirs, number=1, deadline_at=self.ref,
                               submitted_at=self.ref - timedelta(days=2), score=1, max_score=10)
        Attempt.objects.create(exam=exam, enrollment=mine, number=2, deadline_at=self.ref)          # never submitted
        quiz = Quiz.objects.create(environment=self.env_a, enrollment=mine, questions=[])
        QuizAttempt.objects.create(environment=self.env_a, quiz=quiz, answers=[], score=4, total=5)
        closed = SessionInstance.objects.create(environment=self.env_a, group=self.group,
                                                scheduled_at=self.ref - timedelta(days=4), status=SessionInstance.Status.CLOSED)
        planned = SessionInstance.objects.create(environment=self.env_a, group=self.group, scheduled_at=self.ref - timedelta(days=5))
        for session in (closed, planned):
            AttendanceRecord.objects.create(environment=self.env_a, session=session, enrollment=mine, status="present")
            AttendanceRecord.objects.create(environment=self.env_a, session=session, enrollment=theirs, status="absent")
        rows = fetch_rows(self.env_a, mine, self.ref)
        self.assertEqual([(r.score, r.max_score) for r in rows.exams], [(8.0, 10.0)])
        self.assertEqual(len(rows.quizzes), 1)
        self.assertEqual([r.positive for r in rows.attendance], [True])           # closed sessions only, this student only

    def test_query_count_does_not_grow_with_the_number_of_records(self):
        from learning.models import Attempt, Exam

        def count_queries():
            from django.db import connection
            from django.test.utils import CaptureQueriesContext
            with CaptureQueriesContext(connection) as ctx_:
                fetch_rows(self.env_a, self.enrollment, self.ref)
            return len(ctx_)

        baseline = count_queries()
        for i in range(12):
            exam = Exam.objects.create(environment=self.env_a, title=f"e{i}", published_at=self.ref - timedelta(days=20))
            Attempt.objects.create(exam=exam, enrollment=self.enrollment, number=1, deadline_at=self.ref,
                                   submitted_at=self.ref - timedelta(days=3), score=5, max_score=10)
        self.assertEqual(count_queries(), baseline)

    def test_video_rows_follow_the_student_audience_and_published_state(self):
        from content.models import ContentItem, VideoProgress
        hidden = ContentItem.objects.create(environment=self.env_a, title="draft")                  # unpublished
        VideoProgress.objects.create(environment=self.env_a, item=self.item, enrollment=self.enrollment, percent=96, completed=True)
        rows = fetch_rows(self.env_a, self.enrollment, self.ref)
        ids = [v.video_id for v in rows.videos]
        self.assertIn(self.item.id, ids)
        self.assertNotIn(hidden.id, ids)
        self.assertEqual(next(v for v in rows.videos if v.video_id == self.item.id).progress_percent, 96)
