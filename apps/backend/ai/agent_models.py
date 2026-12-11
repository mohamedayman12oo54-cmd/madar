"""
Persistence for the Intelligent Student Monitoring Agent (pipeline Stage 04).

Nothing here is an educational record. The official `evaluation.StudentState`, grades, attendance, recitation,
ratings and payments are never written by the agent; a run only stores what the agent OBSERVED, RECOMMENDED and
PROPOSED, plus an append-only audit trail.

* AgentActivation   per-environment activation, autonomy mode and the execution limits the teacher configured.
                    Disabled by default; a missing row means "not activated".
* AgentRun          one pipeline execution (one AIOperation of kind `monitoring_agent`): snapshot identity, the
                    validated stage outputs, and an explicit status (partial results are kept, never faked).
* InterventionProposal  one advisory proposal from Stage 03 with its approval / execution lifecycle.
* AgentAuditEvent   append-only: what was proposed, decided, executed or refused, and why.
"""
from django.conf import settings
from django.db import models
from django.db.models import Q

from environments.tenancy import TenantOwnedModel


class AutonomyMode(models.TextChoices):
    SUGGEST_ONLY = "SUGGEST_ONLY", "اقتراح فقط"
    CREATE_WITH_APPROVAL = "CREATE_WITH_APPROVAL", "إنشاء بعد الموافقة"
    AUTOMATIC_WITHIN_LIMITS = "AUTOMATIC_WITHIN_LIMITS", "تلقائي ضمن حدود"


class AgentActivation(models.Model):
    """Explicit, per-environment opt-in. `enabled=False` (the default) keeps the agent off for this environment
    whatever the global flag and the plan say. Limits are NULL until the teacher configures them: a NULL
    `automatic_quiz_weekly_limit` keeps AUTOMATIC execution disabled (no demo number is ever assumed)."""

    environment = models.OneToOneField("environments.Environment", on_delete=models.CASCADE, related_name="agent_activation")
    enabled = models.BooleanField(default=False)
    autonomy_mode = models.CharField(max_length=24, choices=AutonomyMode.choices, default=AutonomyMode.SUGGEST_ONLY)
    # Max quiz executions per enrollment in any rolling 7 days. REQUIRED (non-NULL) for AUTOMATIC execution;
    # enforced for approved manual execution when set.
    quiz_weekly_limit = models.PositiveSmallIntegerField(null=True, blank=True)
    # Minimum hours between two analyses of the same enrollment. NULL = only the duplicate/in-flight guard applies.
    min_analysis_interval_hours = models.PositiveSmallIntegerField(null=True, blank=True)
    # Hours a pending proposal stays approvable. NULL = it does not expire on its own.
    approval_ttl_hours = models.PositiveSmallIntegerField(null=True, blank=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"AgentActivation(env={self.environment_id}, enabled={self.enabled}, mode={self.autonomy_mode})"


class AgentRun(TenantOwnedModel):
    class Status(models.TextChoices):
        PENDING = "pending", "قيد الانتظار"
        RUNNING = "running", "قيد التنفيذ"
        COMPLETED = "completed", "مكتمل"
        PARTIAL = "partial", "مكتمل جزئيًا"
        FAILED = "failed", "فشل"
        REJECTED = "rejected", "مرفوض"

    ACTIVE = (Status.PENDING, Status.RUNNING)

    enrollment = models.ForeignKey("academics.Enrollment", on_delete=models.CASCADE, related_name="agent_runs")
    operation = models.OneToOneField("ai.AIOperation", on_delete=models.CASCADE, related_name="agent_run")
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    # Identity of the evidence every stage of THIS run used. The snapshot is aggregate metrics + opaque refs only.
    snapshot_id = models.CharField(max_length=80, blank=True)
    reference_time = models.DateTimeField(null=True, blank=True)
    evidence_sufficiency = models.CharField(max_length=20, blank=True)
    snapshot = models.JSONField(default=dict, blank=True)
    stage_one = models.JSONField(null=True, blank=True)
    stage_two = models.JSONField(null=True, blank=True)
    stage_three = models.JSONField(null=True, blank=True)
    # Versions, validation outcomes, token usage per stage. Never prompts, never provider text.
    stage_metadata = models.JSONField(default=dict, blank=True)
    failure_stage = models.CharField(max_length=12, blank=True)
    failure_category = models.CharField(max_length=40, blank=True)
    # The newest COMPLETED run of an enrollment. Older ones stay as history; a stale one is never "current".
    is_current = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            # One in-flight run per enrollment: concurrent requests cannot start two pipelines.
            models.UniqueConstraint(fields=["enrollment"], condition=Q(status__in=["pending", "running"]),
                                    name="one_active_agent_run_per_enrollment"),
            models.UniqueConstraint(fields=["enrollment"], condition=Q(is_current=True),
                                    name="one_current_agent_run_per_enrollment"),
        ]
        indexes = [models.Index(fields=["environment", "enrollment", "-created_at"], name="agentrun_env_enr_idx")]


class InterventionProposal(TenantOwnedModel):
    class Status(models.TextChoices):
        PROPOSED = "proposed", "مقترح (استشاري)"
        PENDING_APPROVAL = "pending_approval", "بانتظار الموافقة"
        APPROVED = "approved", "تمت الموافقة"
        REJECTED = "rejected", "مرفوض"
        CANCELLED = "cancelled", "ملغى"
        EXPIRED = "expired", "منتهي"
        EXECUTING = "executing", "قيد التنفيذ"
        COMPLETED = "completed", "منفّذ"
        FAILED = "failed", "فشل التنفيذ"

    run = models.ForeignKey(AgentRun, on_delete=models.CASCADE, related_name="proposals")
    enrollment = models.ForeignKey("academics.Enrollment", on_delete=models.CASCADE, related_name="agent_proposals")
    proposal_id = models.CharField(max_length=80, unique=True)       # backend-owned; model output never sets it
    intervention_type = models.CharField(max_length=32)
    priority = models.CharField(max_length=8)
    content = models.ForeignKey("content.ContentItem", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    payload = models.JSONField(default=dict)                           # validated Stage 03 item (untrusted prose)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PROPOSED)
    autonomy_mode = models.CharField(max_length=24, choices=AutonomyMode.choices)   # the mode in force at creation
    expires_at = models.DateTimeField(null=True, blank=True)
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    decided_at = models.DateTimeField(null=True, blank=True)
    # The existing AI Quiz operation this proposal produced (one proposal -> at most one quiz).
    quiz_operation = models.OneToOneField("ai.AIOperation", on_delete=models.SET_NULL, null=True, blank=True,
                                          related_name="agent_proposal")
    execution_error = models.CharField(max_length=120, blank=True)
    executed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "id"]
        indexes = [models.Index(fields=["environment", "status"], name="agentprop_env_status_idx")]


class AgentAuditEvent(TenantOwnedModel):
    run = models.ForeignKey(AgentRun, on_delete=models.CASCADE, null=True, blank=True, related_name="audit_events")
    proposal = models.ForeignKey(InterventionProposal, on_delete=models.CASCADE, null=True, blank=True, related_name="audit_events")
    enrollment = models.ForeignKey("academics.Enrollment", on_delete=models.CASCADE, null=True, blank=True, related_name="+")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    event = models.CharField(max_length=40)
    allowed = models.BooleanField(null=True)       # for authorization decisions: why execution was allowed / refused
    reason = models.CharField(max_length=60, blank=True)
    detail = models.JSONField(default=dict, blank=True)   # codes and ids only; never student text or provider output
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["environment", "-created_at"], name="agentaudit_env_idx")]
