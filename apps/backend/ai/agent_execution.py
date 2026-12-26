"""
Controlled execution of agent proposals (Stage 04): submit, approval lifecycle, autonomy modes, quotas, and the adapter
that turns an APPROVED `TARGETED_QUIZ` proposal into an ordinary, existing AI Quiz operation.

Authority model (fail closed wherever it is not defined)
* The model proposes; it never authorises. Autonomy mode, limits and approval are read from backend rows only.
* SUGGEST_ONLY            nothing is ever executed.
* CREATE_WITH_APPROVAL    execute only after the environment's owner teacher approved THAT proposal.
* AUTOMATIC_WITHIN_LIMITS only TARGETED_QUIZ (`AUTOMATIC_TYPES`), only when the teacher configured a weekly limit
                          (NULL = automatic disabled); an approved proposal also remains executable manually.
* Only the environment owner can approve/reject/cancel/execute. A guardian principal is read-only (parents/auth.py) and a
  guardian is never an approver: Madar defines no parent authority over teacher-owned actions.
* Every non-quiz intervention type is ADVISORY: no capability exists to execute it, so `execute` refuses it.
* The agent never writes grades, attendance, recitation, ratings, official states or payments: nothing here touches them.

Every decision (allowed or refused, with a stable reason code) is written to the append-only AgentAuditEvent table.
Quota and duplicate protection run inside one transaction holding a row lock on the environment's AgentActivation, so
concurrent requests are serialised and cannot exceed a limit or create two quiz operations from one proposal.
"""
import logging
from dataclasses import dataclass
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone

from billing import capabilities, entitlements

from . import agent_gates
from .agent_models import AgentActivation, AgentAuditEvent, AgentRun, AutonomyMode, InterventionProposal
from .dispatch import dispatch
from .models import AIOperation

log = logging.getLogger(__name__)

Status = InterventionProposal.Status
QUIZ = "TARGETED_QUIZ"
AUTOMATIC_TYPES = frozenset({QUIZ})
EXECUTABLE_TYPES = frozenset({QUIZ})
WEEK = timedelta(days=7)

# stable reason codes (never user prose)
NOT_EXECUTABLE_TYPE, MODE_SUGGEST_ONLY, NOT_APPROVED = "NOT_EXECUTABLE_TYPE", "AUTONOMY_SUGGEST_ONLY", "NOT_APPROVED"
EXPIRED, RUN_STALE, ALREADY_EXECUTED = "PROPOSAL_EXPIRED", "RUN_NOT_CURRENT", "ALREADY_EXECUTED"
CONTENT_UNAVAILABLE, QUOTA_EXCEEDED = "CONTENT_NOT_AUTHORIZED_OR_READY", "WEEKLY_LIMIT_REACHED"
AUTO_NOT_CONFIGURED, AUTO_TYPE_DENIED = "AUTOMATIC_LIMIT_NOT_CONFIGURED", "AUTOMATIC_TYPE_NOT_PERMITTED"
NO_QUIZ_CAPABILITY, BAD_TRANSITION = "NO_QUIZ_CAPABILITY", "INVALID_STATE_TRANSITION"
ANALYSIS_TOO_SOON, KEY_CONFLICT, NO_SUCH = "ANALYSIS_TOO_SOON", "IDEMPOTENCY_CONFLICT", "NOT_FOUND"


class Refused(Exception):
    """A decision to refuse; `reason` is a stable code."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Outcome:
    ok: bool
    reason: str = ""
    proposal: object = None
    run: object = None
    created: bool = False


def audit(environment_id, event, *, run=None, proposal=None, enrollment_id=None, actor=None, allowed=None, reason="", detail=None):
    return AgentAuditEvent.objects.create(
        environment_id=environment_id, run=run, proposal=proposal,
        enrollment_id=enrollment_id or (proposal.enrollment_id if proposal else (run.enrollment_id if run else None)),
        actor=actor, event=event, allowed=allowed, reason=reason, detail=detail or {})


# ----------------------------------------------------------------------------------------------- settings --
LIMITS = {"quiz_weekly_limit": (1, 50), "min_analysis_interval_hours": (1, 720), "approval_ttl_hours": (1, 720)}


def update_activation(environment, user, data):
    """Teacher-side activation / autonomy / limits. Unknown or invalid values are refused, never coerced."""
    gate = agent_gates.GateResult(True) if agent_gates.feature_enabled() else agent_gates.GateResult(False, agent_gates.FEATURE_DISABLED)
    if not gate:
        raise Refused(gate.reason)
    if environment.owner_id != getattr(user, "id", None):
        raise Refused(agent_gates.NOT_ENVIRONMENT_OWNER)
    changes = {}
    if "enabled" in data:
        if not isinstance(data["enabled"], bool):
            raise Refused("INVALID_VALUE")
        changes["enabled"] = data["enabled"]
    if "autonomy_mode" in data:
        if data["autonomy_mode"] not in AutonomyMode.values:
            raise Refused("INVALID_VALUE")
        changes["autonomy_mode"] = data["autonomy_mode"]
    for key, (low, high) in LIMITS.items():
        if key in data:
            value = data[key]
            if value is not None and (isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high):
                raise Refused("INVALID_VALUE")
            changes[key] = value
    with transaction.atomic():
        activation, _ = AgentActivation.objects.select_for_update().get_or_create(environment=environment)
        for key, value in changes.items():
            setattr(activation, key, value)
        activation.updated_by = user
        activation.save()
        audit(environment.id, "settings_changed", actor=user, detail={k: v for k, v in changes.items()})
    return activation


# ------------------------------------------------------------------------------------------- submit analysis --
def submit_analysis(environment, requester, enrollment, *, idempotency_key=None, now=None):
    """Create a pending `monitoring_agent` operation + run, or return the one already in flight / already submitted.
    Never calls a model. The worker re-validates every gate when it runs."""
    now = now or timezone.now()
    gate = agent_gates.check_gates(environment, requester=requester, enrollment=enrollment)
    if not gate:
        return Outcome(False, gate.reason)
    if idempotency_key:
        previous = AIOperation.objects.filter(environment=environment, requested_by=requester, idempotency_key=idempotency_key).first()
        if previous is not None:
            run = AgentRun.objects.filter(operation=previous).first()
            if run is None or run.enrollment_id != enrollment.id:
                return Outcome(False, KEY_CONFLICT)
            return Outcome(True, run=run)
    active = AgentRun.objects.filter(enrollment=enrollment, status__in=AgentRun.ACTIVE).first()
    if active is not None:
        return Outcome(True, run=active)
    hours = gate.activation.min_analysis_interval_hours
    if hours:
        last = AgentRun.objects.filter(enrollment=enrollment, status__in=(AgentRun.Status.COMPLETED, AgentRun.Status.PARTIAL)).first()
        if last is not None and last.created_at > now - timedelta(hours=hours):
            return Outcome(False, ANALYSIS_TOO_SOON, run=last)
    try:
        with transaction.atomic():
            op = AIOperation.objects.create(
                environment=environment, requested_by=requester, kind=AIOperation.Kind.MONITORING_AGENT,
                enrollment=enrollment, idempotency_key=idempotency_key or None, prompt=f"agent-analysis enrollment#{enrollment.id}")
            run = AgentRun.objects.create(environment=environment, enrollment=enrollment, operation=op, requested_by=requester)
            audit(environment.id, "analysis_requested", run=run, actor=requester, allowed=True)
    except IntegrityError:
        # Lost a race: another request created the in-flight run (or the same key). Return that one.
        existing = AgentRun.objects.filter(enrollment=enrollment, status__in=AgentRun.ACTIVE).first()
        if existing is None:
            raise
        return Outcome(True, run=existing)
    dispatch(op.id)
    return Outcome(True, run=run, created=True)


# ------------------------------------------------------------------------------------------ approval lifecycle --
def _load_for_update(environment, proposal_id):
    proposal = (InterventionProposal.objects.select_for_update().select_related("run", "enrollment", "environment__owner")
                .filter(environment=environment, proposal_id=proposal_id).first())
    if proposal is None:
        raise Refused(NO_SUCH)                       # also what a foreign environment's id gets: no existence leak
    return proposal


def _expire_if_due(proposal, now):
    if proposal.status in (Status.PENDING_APPROVAL, Status.APPROVED) and proposal.expires_at and proposal.expires_at <= now:
        proposal.status = Status.EXPIRED
        proposal.save(update_fields=["status"])
        audit(proposal.environment_id, "proposal_expired", proposal=proposal, allowed=False, reason=EXPIRED)
        return True
    return False


def _decide(environment, user, proposal_id, event, source, target, *, now=None):
    now = now or timezone.now()
    try:
        with transaction.atomic():
            proposal = _load_for_update(environment, proposal_id)
            gate = agent_gates.check_gates(environment, requester=user, enrollment=proposal.enrollment)
            if not gate:
                raise Refused(gate.reason)
            if _expire_if_due(proposal, now):
                return Outcome(False, EXPIRED)         # returned (not raised) so the EXPIRED row + its audit event commit
            if proposal.status not in source:
                raise Refused(BAD_TRANSITION)
            if event == "proposal_approved" and not proposal.run.is_current:
                raise Refused(RUN_STALE)               # a newer analysis superseded this proposal's evidence
            proposal.status, proposal.decided_by, proposal.decided_at = target, user, now
            proposal.save(update_fields=["status", "decided_by", "decided_at"])
            audit(environment.id, event, proposal=proposal, actor=user, allowed=True)
            return Outcome(True, proposal=proposal)
    except Refused as refused:
        audit(environment.id, event + "_refused", actor=user, allowed=False, reason=refused.reason, detail={"proposal_id": proposal_id})
        return Outcome(False, refused.reason)


def approve(environment, user, proposal_id, *, now=None):
    """Approval is bound to ONE proposal row and consumed by a status transition: it cannot be reused for another
    proposal and cannot be applied twice (PENDING_APPROVAL -> APPROVED happens once, under a row lock)."""
    return _decide(environment, user, proposal_id, "proposal_approved", (Status.PENDING_APPROVAL,), Status.APPROVED, now=now)


def reject(environment, user, proposal_id, *, now=None):
    return _decide(environment, user, proposal_id, "proposal_rejected", (Status.PENDING_APPROVAL, Status.APPROVED), Status.REJECTED, now=now)


def cancel(environment, user, proposal_id, *, now=None):
    return _decide(environment, user, proposal_id, "proposal_cancelled", (Status.PROPOSED, Status.PENDING_APPROVAL, Status.APPROVED), Status.CANCELLED, now=now)


# ----------------------------------------------------------------------------------------------- execution --
def _quiz_source(proposal):
    """The existing quiz prerequisites for the proposal's content, re-derived NOW (never trusted from proposal time)."""
    from content.models import ContentItem
    from .quiz_source import QuizSourceError, prepare_quiz_source

    item = None
    if proposal.content_id:
        item = ContentItem.visible_to(proposal.enrollment).filter(
            environment_id=proposal.environment_id, kind=ContentItem.Kind.VIDEO, pk=proposal.content_id).first()
    if item is None:
        raise Refused(CONTENT_UNAVAILABLE)
    try:
        return item, prepare_quiz_source(item)
    except QuizSourceError:
        raise Refused(CONTENT_UNAVAILABLE) from None


def execute_proposal(environment, actor, proposal_id, *, auto=False, now=None):
    """Execute ONE proposal through the existing AI Quiz pipeline. All checks run now, under locks, in this order."""
    now = now or timezone.now()
    try:
        with transaction.atomic():
            activation = AgentActivation.objects.select_for_update().filter(environment=environment).first()
            proposal = _load_for_update(environment, proposal_id)
            gate = agent_gates.check_gates(environment, requester=actor, enrollment=proposal.enrollment)
            if not gate:
                raise Refused(gate.reason)
            if proposal.intervention_type not in EXECUTABLE_TYPES:
                raise Refused(NOT_EXECUTABLE_TYPE)
            if proposal.quiz_operation_id or proposal.status in (Status.EXECUTING, Status.COMPLETED):
                raise Refused(ALREADY_EXECUTED)
            if _expire_if_due(proposal, now):
                return Outcome(False, EXPIRED)         # returned (not raised) so the EXPIRED row + its audit event commit
            if not proposal.run.is_current:
                raise Refused(RUN_STALE)
            mode = activation.autonomy_mode
            if mode == AutonomyMode.SUGGEST_ONLY:
                raise Refused(MODE_SUGGEST_ONLY)
            if auto:
                if mode != AutonomyMode.AUTOMATIC_WITHIN_LIMITS:
                    raise Refused(NOT_APPROVED)
                if proposal.intervention_type not in AUTOMATIC_TYPES:
                    raise Refused(AUTO_TYPE_DENIED)
                if not activation.quiz_weekly_limit:
                    raise Refused(AUTO_NOT_CONFIGURED)
                if proposal.status not in (Status.PENDING_APPROVAL, Status.APPROVED):
                    raise Refused(NOT_APPROVED)
            elif proposal.status != Status.APPROVED:
                raise Refused(NOT_APPROVED)
            if capabilities.AI_QUIZ_FROM_VIDEO not in entitlements.decide(environment).capabilities:
                raise Refused(NO_QUIZ_CAPABILITY)
            item, source = _quiz_source(proposal)
            if activation.quiz_weekly_limit:
                used = InterventionProposal.objects.filter(
                    enrollment_id=proposal.enrollment_id, intervention_type=QUIZ,
                    status__in=(Status.EXECUTING, Status.COMPLETED), executed_at__gt=now - WEEK).count()
                if used >= activation.quiz_weekly_limit:
                    raise Refused(QUOTA_EXCEEDED)
            op = AIOperation.objects.create(
                environment=environment, requested_by=actor, kind=AIOperation.Kind.QUIZ_GENERATION,
                enrollment=proposal.enrollment, content=item, idempotency_key=f"agent-{proposal.proposal_id}"[:64],
                prompt=f"quiz content#{item.id}", evidence=source.as_evidence())
            proposal.status, proposal.quiz_operation, proposal.executed_at = Status.EXECUTING, op, now
            proposal.save(update_fields=["status", "quiz_operation", "executed_at"])
            audit(environment.id, "execution_allowed", proposal=proposal, actor=actor, allowed=True,
                  detail={"auto": auto, "mode": mode, "operation_id": op.id})
    except IntegrityError:
        audit(environment.id, "execution_refused", actor=actor, allowed=False, reason=ALREADY_EXECUTED, detail={"proposal_id": proposal_id})
        return Outcome(False, ALREADY_EXECUTED)
    except Refused as refused:
        audit(environment.id, "execution_refused", actor=actor, allowed=False, reason=refused.reason,
              detail={"proposal_id": proposal_id, "auto": auto})
        return Outcome(False, refused.reason)
    dispatch(op.id)
    return Outcome(True, proposal=proposal)


def auto_execute_run(run):
    """AUTOMATIC_WITHIN_LIMITS: try every proposal of a freshly completed run; each is checked independently."""
    owner = run.environment.owner
    for proposal in run.proposals.filter(intervention_type__in=AUTOMATIC_TYPES, status=Status.PENDING_APPROVAL):
        try:
            execute_proposal(run.environment, owner, proposal.proposal_id, auto=True)
        except Exception:
            log.exception("agent: automatic execution failed unexpectedly")


# ------------------------------------------------------------------------------------------------ progress --
def sync_proposal(proposal):
    """Reflect the real outcome of the quiz operation. 'Executing' means generation was REQUESTED; only a completed
    operation with a persisted Quiz is reported as completed - a proposal is never shown as a generated quiz earlier."""
    if proposal.status != Status.EXECUTING or proposal.quiz_operation_id is None:
        return proposal
    op = proposal.quiz_operation
    if op.status == AIOperation.Status.COMPLETED and hasattr(op, "quiz"):
        proposal.status = Status.COMPLETED
    elif op.status == AIOperation.Status.FAILED:
        proposal.status, proposal.execution_error = Status.FAILED, "quiz_generation_failed"
    else:
        return proposal
    proposal.save(update_fields=["status", "execution_error"])
    audit(proposal.environment_id, "execution_" + proposal.status, proposal=proposal, allowed=proposal.status == Status.COMPLETED,
          reason=proposal.execution_error)
    return proposal


def on_operation_finished(op):
    """Hook called by ai.processing when a quiz operation ends, so the proposal does not wait for someone to open it."""
    if op.kind != AIOperation.Kind.QUIZ_GENERATION:
        return
    proposal = InterventionProposal.objects.filter(quiz_operation=op).select_related("quiz_operation").first()
    if proposal is not None:
        sync_proposal(proposal)
