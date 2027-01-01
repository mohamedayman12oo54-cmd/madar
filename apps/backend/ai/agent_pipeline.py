"""
Pipeline orchestration (Stage 04): authorise -> collect -> snapshot -> Stage 01 -> Stage 02 (only when the evidence
permits) -> Stage 03 -> validated, backend-owned result -> persisted.

Rules this module enforces
* ONE `EvidenceSnapshot` per run; every stage receives that same object. Stage 02 / 03 services revalidate their
  upstream input against it, so a substituted or edited result is rejected there, not repaired here.
* Provider access only through the existing stage services (`ai.llm.LLMClient`). No stage is added; no retry loop is
  added: transport retries stay inside the client, and a failed stage is not retried and never re-runs earlier stages.
* The stage runner (`run_stages`) touches no database. Persistence is a separate short transaction, so no transaction
  is ever open across an LLM request.
* Failure policy: Stage 00 / 01 failure -> no dependent stage runs (FAILED). Stage 02 / 03 failure -> the validated
  earlier outputs are kept (PARTIAL); nothing is fabricated. A failed stage is a technical failure, never reported as
  "insufficient evidence" (that is a deterministic Stage 02 / 03 outcome with its own status).
* Model output is untrusted until the stage's own deterministic validation accepted it; backend-owned envelope fields
  (ids, versions, approval/execution status, authority) are set by the stage services and cannot come from the model.
"""
import logging
from dataclasses import dataclass, field
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from . import agent_gates
from .agent_collectors import CollectionScopeError, collect_snapshot, scope_for
from .agent_llm import RecordingClient, get_agent_llm_client, stage_output_limits
from .agent_models import AgentAuditEvent, AgentRun, AutonomyMode, InterventionProposal
from .evidence_analysis import EvidenceAnalysisService
from .evidence_intervention import InterventionPlanningService
from .evidence_intervention_policy import ContentOption, HistoryItem, InterventionContext
from .evidence_state import StateRecommendationService
from .llm import LLMError
from .models import AIOperation

log = logging.getLogger(__name__)

COMPLETED, FAILED = "completed", "failed"          # same strings processing.py uses
GATE_ERROR = "تعذّر تشغيل وكيل المتابعة لهذا الطالب."
FAILED_ERROR = "تعذّر إكمال تحليل وكيل المتابعة."
MAX_CATALOG = 50
HISTORY_LOOKBACK_WEEKS = 8


@dataclass
class StageOutcome:
    status: str = AgentRun.Status.COMPLETED
    stage_one: dict | None = None
    stage_two: dict | None = None
    stage_three: dict | None = None
    metadata: dict = field(default_factory=dict)
    failure_stage: str = ""
    failure_category: str = ""


def _category(exc):
    return getattr(exc, "category", None) or "unexpected"


def _with_calls(meta, recorder, stage):
    """Attach the stage's provider-call metadata (usage / latency / attempts; never text or key) to its metadata."""
    return {**(meta if isinstance(meta, dict) else {}), "llm_calls": [r.to_dict() for r in recorder.records_for(stage)]}


def run_stages(snapshot, context, *, client=None, run_id="") -> StageOutcome:
    """Run Stage 01 -> 02 -> 03 on one snapshot. No database access.

    Without an injected `client`, the Monitoring Agent's OWN provider is built once (`ai.agent_llm`, AGENT_LLM_*) and
    shared by the three stages. It never falls back to the AI Quiz / Gemini provider: an unusable agent configuration is
    an explicit Stage 01 `config` failure with no provider call."""
    out = StageOutcome()
    try:
        limits = stage_output_limits()               # AGENT_LLM_STAGE0x_MAX_OUTPUT_TOKENS (blank -> global cap)
    except LLMError as exc:
        out.status, out.failure_stage, out.failure_category = AgentRun.Status.FAILED, "stage_01", exc.category
        out.metadata["stage_01"] = {"validation": "failed", "failure_category": exc.category, "provider_called": False}
        return out
    if client is None:
        try:
            client = get_agent_llm_client()
        except LLMError as exc:
            log.warning("agent: monitoring-agent provider unavailable category=%s", exc.category)
            out.status, out.failure_stage, out.failure_category = AgentRun.Status.FAILED, "stage_01", exc.category
            out.metadata["stage_01"] = {"validation": "failed", "failure_category": exc.category, "provider_called": False}
            return out
    recorder = client if isinstance(client, RecordingClient) else RecordingClient(client, run_id=run_id)
    try:
        with recorder.stage("stage_01"):
            one = EvidenceAnalysisService(client=recorder, max_output_tokens=limits.get("stage_01")).analyze(snapshot)
    except Exception as exc:
        log.warning("agent: stage 01 failed category=%s type=%s", _category(exc), type(exc).__name__)
        out.status, out.failure_stage, out.failure_category = AgentRun.Status.FAILED, "stage_01", _category(exc)
        out.metadata["stage_01"] = _with_calls(getattr(exc, "metadata", {}), recorder, "stage_01")
        return out
    out.stage_one, out.metadata["stage_01"] = one.result, _with_calls(one.metadata, recorder, "stage_01")
    # Stage 02 decides deterministically (inside the service) whether the evidence permits a classification; when it
    # does not, the model is NOT called and an INSUFFICIENT_EVIDENCE result is returned.
    try:
        with recorder.stage("stage_02"):
            two = StateRecommendationService(client=recorder, max_output_tokens=limits.get("stage_02")).recommend(snapshot, one)
    except Exception as exc:
        log.warning("agent: stage 02 failed category=%s type=%s", _category(exc), type(exc).__name__)
        out.status, out.failure_stage, out.failure_category = AgentRun.Status.PARTIAL, "stage_02", _category(exc)
        out.metadata["stage_02"] = _with_calls(getattr(exc, "metadata", {}), recorder, "stage_02")
        return out
    out.stage_two, out.metadata["stage_02"] = two.result, _with_calls(two.metadata, recorder, "stage_02")
    try:
        with recorder.stage("stage_03"):
            three = InterventionPlanningService(client=recorder, max_output_tokens=limits.get("stage_03")).plan(snapshot, one, two, context)
    except Exception as exc:
        log.warning("agent: stage 03 failed category=%s type=%s", _category(exc), type(exc).__name__)
        out.status, out.failure_stage, out.failure_category = AgentRun.Status.PARTIAL, "stage_03", _category(exc)
        out.metadata["stage_03"] = _with_calls(getattr(exc, "metadata", {}), recorder, "stage_03")
        return out
    out.stage_three, out.metadata["stage_03"] = three.result, _with_calls(three.metadata, recorder, "stage_03")
    return out


# ------------------------------------------------------------------------------- trusted Stage 03 context --
def content_ref(content_id) -> str:
    return f"content.{content_id}"


def build_intervention_context(environment, enrollment, autonomy_mode, now) -> InterventionContext:
    """Trusted backend facts for Stage 03: the AUTHORISED content catalog and the real proposal history.

    `relevant_indicators` / `topic_refs` stay EMPTY: Madar has no content-to-concern or topic source, and one is never
    invented. Until such a source exists, Stage 03's own policy keeps TARGETED_QUIZ / VIDEO_REVISION ineligible.
    `assessment_review_available` is empty for the same reason (no established review capability)."""
    from content.models import ContentItem
    from studentarea.views import _can_quiz, _visible_content

    scope = scope_for(environment.id, enrollment.id)
    items = (_visible_content(enrollment).filter(environment_id=environment.id, kind=ContentItem.Kind.VIDEO)
             .order_by("-published_at")[:MAX_CATALOG])
    catalog = tuple(ContentOption(content_ref(i.id), scope, "VIDEO", published=i.published_at is not None,
                                  quiz_eligible=_can_quiz(i), video_eligible=True) for i in items)
    since = now - timedelta(weeks=HISTORY_LOOKBACK_WEEKS)
    history = tuple(
        HistoryItem(p.intervention_type, scope, p.created_at, p.proposal_id,
                    (content_ref(p.content_id),) if p.content_id else ())
        for p in InterventionProposal.objects.filter(environment=environment, enrollment=enrollment, created_at__gte=since))
    return InterventionContext(catalog=catalog, history=history, autonomy_mode=autonomy_mode)


# --------------------------------------------------------------------------------------------- persistence --
def _audit(run, event, *, proposal=None, actor=None, allowed=None, reason="", detail=None):
    return AgentAuditEvent.objects.create(
        environment_id=run.environment_id, run=run, proposal=proposal, enrollment_id=run.enrollment_id, actor=actor,
        event=event, allowed=allowed, reason=reason, detail=detail or {})


def persist_outcome(run, snapshot, outcome, activation, now):
    """One short transaction: run result, current-pointer swap, proposals and audit events together or not at all."""
    with transaction.atomic():
        run = AgentRun.objects.select_for_update().get(pk=run.pk)
        run.status = outcome.status
        run.snapshot_id, run.reference_time = snapshot.snapshot_id, snapshot.reference_time
        run.evidence_sufficiency = snapshot.sufficiency.value
        run.snapshot = snapshot.to_dict()
        run.stage_one, run.stage_two, run.stage_three = outcome.stage_one, outcome.stage_two, outcome.stage_three
        run.stage_metadata = outcome.metadata
        run.failure_stage, run.failure_category = outcome.failure_stage, outcome.failure_category
        run.completed_at = now
        created = []
        if outcome.status == AgentRun.Status.COMPLETED:
            AgentRun.objects.filter(enrollment_id=run.enrollment_id, is_current=True).exclude(pk=run.pk).update(is_current=False)
            run.is_current = True
            mode = activation.autonomy_mode if activation else AutonomyMode.SUGGEST_ONLY
            initial = (InterventionProposal.Status.PROPOSED if mode == AutonomyMode.SUGGEST_ONLY
                       else InterventionProposal.Status.PENDING_APPROVAL)
            expires = (now + timedelta(hours=activation.approval_ttl_hours)
                       if activation and activation.approval_ttl_hours and mode != AutonomyMode.SUGGEST_ONLY else None)
            for item in (outcome.stage_three or {}).get("interventions", []):
                refs = [r for r in item.get("content_refs", []) if isinstance(r, str) and r.startswith("content.")]
                content_id = int(refs[0].split(".", 1)[1]) if refs and refs[0].split(".", 1)[1].isdigit() else None
                created.append(InterventionProposal.objects.create(
                    environment_id=run.environment_id, run=run, enrollment_id=run.enrollment_id,
                    proposal_id=item["proposal_id"], intervention_type=item["intervention_type"], priority=item["priority"],
                    content_id=content_id, payload=item, status=initial, autonomy_mode=mode, expires_at=expires))
        run.save()
        _audit(run, "run_" + outcome.status, reason=outcome.failure_category,
               detail={"snapshot_id": snapshot.snapshot_id, "failure_stage": outcome.failure_stage,
                       "proposals": len(created)})
        for proposal in created:
            _audit(run, "proposal_created", proposal=proposal, detail={"type": proposal.intervention_type, "status": proposal.status})
    return run, created


def _finish_operation(op, status, error=""):
    op.status = AIOperation.Status.COMPLETED if status == COMPLETED else AIOperation.Status.FAILED
    op.result = "agent-run" if status == COMPLETED else ""
    op.error = error[:255]
    op.completed_at = timezone.now()
    op.save(update_fields=["status", "result", "error", "completed_at"])
    return status


def _stop(run, op, status, category, now, *, stage="gate"):
    """Terminal non-run outcome (gate refused / stage 00 failed): explicit status, audit, no provider call."""
    with transaction.atomic():
        AgentRun.objects.filter(pk=run.pk).update(status=status, failure_stage=stage, failure_category=category, completed_at=now)
        _audit(run, "run_" + status, allowed=False, reason=category, detail={"stage": stage})
    return _finish_operation(op, FAILED, GATE_ERROR if status == AgentRun.Status.REJECTED else FAILED_ERROR)


def run_agent_operation(op, *, client=None, now=None):
    """Worker entry for an already CLAIMED `monitoring_agent` operation. -> COMPLETED / FAILED (strings)."""
    run = AgentRun.objects.select_related("environment__owner", "enrollment__grade", "requested_by").get(operation=op)
    now = (now or timezone.now()).replace(microsecond=0)
    if not AgentRun.objects.filter(pk=run.pk, status=AgentRun.Status.PENDING).update(status=AgentRun.Status.RUNNING):
        return _finish_operation(op, FAILED, FAILED_ERROR)      # already handled by someone else
    gate = agent_gates.check_gates(run.environment, requester=run.requested_by, enrollment=run.enrollment)
    if not gate:                                                   # re-validated at execution time
        return _stop(run, op, AgentRun.Status.REJECTED, gate.reason, now)
    try:
        snapshot = collect_snapshot(run.environment, run.enrollment, now)
        context = build_intervention_context(run.environment, run.enrollment, gate.activation.autonomy_mode, now)
    except CollectionScopeError as exc:
        return _stop(run, op, AgentRun.Status.REJECTED, str(exc), now)
    except Exception as exc:
        log.exception("agent: stage 00 failed type=%s", type(exc).__name__)
        return _stop(run, op, AgentRun.Status.FAILED, "collection_failed", now, stage="stage_00")
    outcome = run_stages(snapshot, context, client=client, run_id=f"agent-run.{run.pk}")         # slow, OUTSIDE any transaction
    # The flag / entitlement / activation may have been withdrawn while the model was working: do not publish then.
    again = agent_gates.check_gates(run.environment, requester=run.requested_by, enrollment=run.enrollment)
    if not again:
        return _stop(run, op, AgentRun.Status.REJECTED, again.reason, now)
    run, created = persist_outcome(run, snapshot, outcome, again.activation, now)
    if outcome.status in (AgentRun.Status.COMPLETED, AgentRun.Status.PARTIAL):
        _finish_operation(op, COMPLETED)
    else:
        _finish_operation(op, FAILED, FAILED_ERROR)
    if outcome.status == AgentRun.Status.COMPLETED and again.activation.autonomy_mode == AutonomyMode.AUTOMATIC_WITHIN_LIMITS:
        from .agent_execution import auto_execute_run
        auto_execute_run(run)
    return COMPLETED if op.status == AIOperation.Status.COMPLETED else FAILED
