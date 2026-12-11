"""
Activation gates for the Intelligent Student Monitoring Agent. ALL must hold, and they are re-checked at every
entry: API submit, worker execution, approval and intervention execution (a queued job never outlives a flag that was
switched off or an entitlement / authorization that was lost).

    1. AGENT_FEATURE_ENABLED            (settings; default False)
    2. billing entitlement              `ai.performance_analysis` (existing capability; no plan was changed)
    3. explicit environment activation  AgentActivation.enabled
    4. the requester is the owner teacher of the environment and the student is an ACTIVE enrollment of it
    (5./6. evidence eligibility and autonomy/approval limits are enforced by the pipeline and agent_execution.)

Presence of real users never activates anything. Failures return a stable reason code, never an exception message.
"""
from dataclasses import dataclass

from django.conf import settings

from billing import capabilities, entitlements

FEATURE_DISABLED = "FEATURE_DISABLED"
NO_ENTITLEMENT = "NO_ENTITLEMENT"
NOT_ACTIVATED = "ENVIRONMENT_NOT_ACTIVATED"
NOT_ENVIRONMENT_OWNER = "REQUESTER_NOT_ENVIRONMENT_OWNER"
ENROLLMENT_NOT_AUTHORIZED = "ENROLLMENT_NOT_AUTHORIZED"


@dataclass(frozen=True)
class GateResult:
    allowed: bool
    reason: str = ""
    activation: object = None

    def __bool__(self):
        return self.allowed


def feature_enabled() -> bool:
    return bool(getattr(settings, "AGENT_FEATURE_ENABLED", False))


def get_activation(environment):
    from .agent_models import AgentActivation

    return AgentActivation.objects.filter(environment=environment).first()


def check_environment_gates(environment) -> GateResult:
    """Gates 1-3. Does not look at a requester or a student."""
    if not feature_enabled():
        return GateResult(False, FEATURE_DISABLED)
    if capabilities.AI_PERFORMANCE_ANALYSIS not in entitlements.decide(environment).capabilities:
        return GateResult(False, NO_ENTITLEMENT)
    activation = get_activation(environment)
    if activation is None or not activation.enabled:
        return GateResult(False, NOT_ACTIVATED)
    return GateResult(True, "", activation)


def check_gates(environment, *, requester, enrollment=None) -> GateResult:
    """Gates 1-4, derived from trusted backend objects. `enrollment` is verified against `environment`; a client-supplied
    id is never trusted: callers load it with an environment-scoped query first and this re-checks the relationship."""
    base = check_environment_gates(environment)
    if not base:
        return base
    if requester is None or environment.owner_id != getattr(requester, "id", None):
        return GateResult(False, NOT_ENVIRONMENT_OWNER)
    if enrollment is not None and (enrollment.environment_id != environment.id or not enrollment.is_active):
        return GateResult(False, ENROLLMENT_NOT_AUTHORIZED)
    return base
