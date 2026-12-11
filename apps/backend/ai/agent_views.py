"""
Teacher-facing API for the Intelligent Student Monitoring Agent (Stage 04). Everything is under /api/v1/ai/agent/.

* Owner teacher only (IsTeacher + environment-owner membership). Students and guardians have NO route here: the pipeline
  output is teacher-owned and Madar defines no parent authority over teacher actions.
* Disabled by default: with AGENT_FEATURE_ENABLED off every route except `status` answers 404, so an inactive agent is
  invisible; `status` says honestly that it is off.
* Ids from the client are only ever used inside environment-scoped queries; a foreign id is a plain 404.
* The official teacher-finalised State and the AI recommendation are returned in separate, labelled objects. There is no
  confidence figure anywhere: Madar's contracts do not define one.
"""
from django.db.models import Q
from django.shortcuts import get_object_or_404
from rest_framework import status as http
from rest_framework.exceptions import NotFound
from rest_framework.response import Response
from rest_framework.views import APIView

from academics.models import Enrollment
from accounts.throttles import AISubmitRateThrottle
from evaluation.models import StudentState

from . import agent_execution as ex
from . import agent_gates
from .agent_models import AgentAuditEvent, AgentRun, InterventionProposal
from .views import IS_ENV_OWNER

HISTORY_LIMIT = 20
ACTIVITY_LIMIT = 100
HTTP_FOR_REASON = {ex.NO_SUCH: http.HTTP_404_NOT_FOUND, ex.ANALYSIS_TOO_SOON: http.HTTP_429_TOO_MANY_REQUESTS,
                   ex.KEY_CONFLICT: http.HTTP_409_CONFLICT, ex.ALREADY_EXECUTED: http.HTTP_409_CONFLICT,
                   ex.BAD_TRANSITION: http.HTTP_409_CONFLICT, ex.RUN_STALE: http.HTTP_409_CONFLICT,
                   ex.EXPIRED: http.HTTP_409_CONFLICT, ex.QUOTA_EXCEEDED: http.HTTP_429_TOO_MANY_REQUESTS}


def _refusal(reason):
    return Response({"code": reason, "detail": "الإجراء غير مسموح به."},
                    status=HTTP_FOR_REASON.get(reason, http.HTTP_403_FORBIDDEN))


def _require_feature():
    if not agent_gates.feature_enabled():
        raise NotFound()


def _enrollment(request, pk):
    return get_object_or_404(Enrollment.objects.select_related("grade"), pk=pk, environment=request.environment, is_active=True)


# ------------------------------------------------------------------------------------------------ payloads --
def official_state(enrollment):
    row = StudentState.objects.filter(enrollment=enrollment).order_by("-month").first()
    return None if row is None else {"source": "TEACHER_OFFICIAL", "month": row.month.strftime("%Y-%m"),
                                     "state": row.state, "label": row.get_state_display()}


def proposal_payload(p):
    ex.sync_proposal(p)
    payload = p.payload or {}
    return {"proposal_id": p.proposal_id, "run_id": p.run_id, "enrollment_id": p.enrollment_id, "type": p.intervention_type,
            "priority": p.priority, "title": payload.get("title", ""), "objective": payload.get("objective", ""),
            "rationale": payload.get("rationale", ""), "status": p.status, "autonomy_mode": p.autonomy_mode,
            "executable": p.intervention_type in ex.EXECUTABLE_TYPES, "content_id": p.content_id,
            "expires_at": p.expires_at, "decided_at": p.decided_at, "created_at": p.created_at,
            # Quiz progress is reported from the real operation, never from the proposal alone.
            "quiz": None if p.quiz_operation_id is None else {
                "operation_id": p.quiz_operation_id, "operation_status": p.quiz_operation.status,
                "generated": hasattr(p.quiz_operation, "quiz"), "error": p.execution_error}}


def run_payload(run, *, detail=True):
    meta = run.stage_metadata or {}
    base = {"id": run.id, "enrollment_id": run.enrollment_id, "status": run.status, "is_current": run.is_current,
            "created_at": run.created_at, "completed_at": run.completed_at, "reference_time": run.reference_time,
            "snapshot_id": run.snapshot_id, "evidence_sufficiency": run.evidence_sufficiency,
            "failure": {"stage": run.failure_stage, "category": run.failure_category} if run.failure_stage else None}
    if not detail:
        return base
    ai = {"source": "AI_ADVISORY", "official": False}
    return {**base, "evidence": run.snapshot or None, "analysis": run.stage_one,
            "state_recommendation": None if run.stage_two is None else {**ai, **run.stage_two},
            "intervention_plan": None if run.stage_three is None else {**ai, **run.stage_three},
            "versions": {k: {"policy": v.get("evidence_policy_version"), "prompt": v.get("prompt_version"),
                             "validation": v.get("validation"), "provider_called": v.get("provider_called")}
                         for k, v in meta.items() if isinstance(v, dict)}}


def activation_payload(environment):
    gate = agent_gates.check_environment_gates(environment)
    activation = agent_gates.get_activation(environment)
    return {"feature_enabled": agent_gates.feature_enabled(), "available": bool(gate), "reason": gate.reason,
            "enabled": bool(activation and activation.enabled),
            "autonomy_mode": activation.autonomy_mode if activation else "SUGGEST_ONLY",
            "limits": {"quiz_weekly_limit": activation.quiz_weekly_limit if activation else None,
                       "min_analysis_interval_hours": activation.min_analysis_interval_hours if activation else None,
                       "approval_ttl_hours": activation.approval_ttl_hours if activation else None},
            "automatic_execution_available": bool(activation and activation.quiz_weekly_limit
                                                  and activation.autonomy_mode == "AUTOMATIC_WITHIN_LIMITS")}


# ---------------------------------------------------------------------------------------------------- views --
class AgentStatusView(APIView):
    permission_classes = IS_ENV_OWNER

    def get(self, request):
        return Response(activation_payload(request.environment))


class AgentSettingsView(APIView):
    permission_classes = IS_ENV_OWNER

    def get(self, request):
        _require_feature()
        return Response(activation_payload(request.environment))

    def put(self, request):
        _require_feature()
        try:
            ex.update_activation(request.environment, request.user, request.data)
        except ex.Refused as refused:
            return _refusal(refused.reason) if refused.reason != "INVALID_VALUE" else Response(
                {"code": refused.reason, "detail": "قيمة غير صالحة."}, status=http.HTTP_400_BAD_REQUEST)
        return Response(activation_payload(request.environment))


class AgentAnalysisSubmitView(APIView):
    permission_classes = IS_ENV_OWNER
    throttle_classes = [AISubmitRateThrottle]

    def post(self, request):
        _require_feature()
        enrollment_id = request.data.get("enrollment_id")
        if isinstance(enrollment_id, bool) or not isinstance(enrollment_id, int):
            return Response({"code": "INVALID_VALUE", "detail": "طالب غير صالح."}, status=http.HTTP_400_BAD_REQUEST)
        enrollment = _enrollment(request, enrollment_id)
        key = request.data.get("idempotency_key")
        key = key.strip()[:64] if isinstance(key, str) and key.strip() else None
        result = ex.submit_analysis(request.environment, request.user, enrollment, idempotency_key=key)
        if not result.ok:
            return _refusal(result.reason)
        return Response(run_payload(result.run, detail=False), status=http.HTTP_202_ACCEPTED if result.created else http.HTTP_200_OK)


class AgentRunDetailView(APIView):
    permission_classes = IS_ENV_OWNER

    def get(self, request, pk):
        _require_feature()
        run = get_object_or_404(AgentRun.objects.filter(environment=request.environment), pk=pk)
        return Response(run_payload(run))


class AgentEnrollmentOverviewView(APIView):
    """Current result, short history, open proposals and the OFFICIAL state, side by side but distinct."""

    permission_classes = IS_ENV_OWNER

    def get(self, request, pk):
        _require_feature()
        enrollment = _enrollment(request, pk)
        runs = list(AgentRun.objects.filter(environment=request.environment, enrollment=enrollment)[:HISTORY_LIMIT])
        proposals = (InterventionProposal.objects.filter(environment=request.environment, enrollment=enrollment)
                     .select_related("quiz_operation")[:50])
        in_flight = next((r for r in runs if r.status in AgentRun.ACTIVE), None)
        current = next((r for r in runs if r.is_current), None)
        return Response({
            "enrollment_id": enrollment.id, "official_state": official_state(enrollment),
            "current": None if current is None else run_payload(current),
            "in_flight": None if in_flight is None else run_payload(in_flight, detail=False),
            "history": [run_payload(r, detail=False) for r in runs],
            "proposals": [proposal_payload(p) for p in proposals],
        })


class AgentProposalListView(APIView):
    permission_classes = IS_ENV_OWNER

    def get(self, request):
        _require_feature()
        qs = InterventionProposal.objects.filter(environment=request.environment).select_related("quiz_operation")
        wanted = request.query_params.get("status")
        if wanted:
            qs = qs.filter(status__in=[s for s in wanted.split(",") if s in InterventionProposal.Status.values])
        return Response({"results": [proposal_payload(p) for p in qs[:100]]})


class AgentProposalActionView(APIView):
    permission_classes = IS_ENV_OWNER
    throttle_classes = [AISubmitRateThrottle]
    ACTIONS = {"approve": ex.approve, "reject": ex.reject, "cancel": ex.cancel}

    def post(self, request, proposal_id, action):
        _require_feature()
        if action == "execute":
            result = ex.execute_proposal(request.environment, request.user, proposal_id)
        elif action in self.ACTIONS:
            result = self.ACTIONS[action](request.environment, request.user, proposal_id)
        else:
            raise NotFound()
        if not result.ok:
            return _refusal(result.reason)
        return Response(proposal_payload(InterventionProposal.objects.select_related("quiz_operation").get(pk=result.proposal.pk)))


class AgentActivityView(APIView):
    permission_classes = IS_ENV_OWNER

    def get(self, request):
        _require_feature()
        qs = AgentAuditEvent.objects.filter(environment=request.environment)
        enrollment_id = request.query_params.get("enrollment_id")
        if enrollment_id and enrollment_id.isdigit():
            qs = qs.filter(Q(enrollment_id=int(enrollment_id)))
        return Response({"results": [
            {"id": e.id, "event": e.event, "allowed": e.allowed, "reason": e.reason, "enrollment_id": e.enrollment_id,
             "run_id": e.run_id, "proposal_id": e.proposal.proposal_id if e.proposal_id else None, "created_at": e.created_at}
            for e in qs.select_related("proposal")[:ACTIVITY_LIMIT]]})
