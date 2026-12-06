"""
Campaign business rules. Views stay thin: everything that decides who gets a seat and a reward lives here.

Concurrency: a seat is a counted resource, so `submit` runs under a row lock on the campaign. Two teachers
submitting the last seat at the same instant serialise on that lock; exactly one wins and the other gets
`CampaignUnavailable("full")`. Lock order everywhere is campaign -> application -> subscription (billing), and
no path takes them in another order, so these cannot deadlock against each other or against checkout/renewal
(which only ever take the subscription).

A failure while REWARDING never loses or blocks an application, and never blocks a teacher's signup: each grant
runs in its own savepoint, is logged, and leaves the application `reserved` so it can be granted later.
"""
import logging
from dataclasses import dataclass

from django.core.exceptions import ObjectDoesNotExist
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from accounts.models import User
from billing.services import grant_complimentary_days

from .models import Application, Campaign

logger = logging.getLogger("campaigns")
SOURCE = "campaign"


class CampaignUnavailable(Exception):
    """The campaign cannot take an application right now. `state` is one of
    draft | closed | paused | upcoming | full."""

    def __init__(self, state):
        self.state = state
        super().__init__(state)


class AlreadyGranted(Exception):
    """The application's reward was already given; it can no longer be withdrawn."""


@dataclass(frozen=True)
class Submission:
    application: Application
    created: bool       # False: this phone/email had already applied (nothing new was stored)
    reward_days: int


def taken(campaign):
    """Seats in use: every application that is not cancelled."""
    return Application.objects.filter(campaign=campaign).exclude(status=Application.Status.CANCELLED).count()


def public_state(campaign, now, seats_taken):
    """open | upcoming | paused | closed | full | draft — the single place that decides if a link takes applications."""
    if campaign.status == Campaign.Status.DRAFT:
        return "draft"
    if campaign.status == Campaign.Status.CLOSED or (campaign.closes_at and now >= campaign.closes_at):
        return "closed"
    if campaign.status == Campaign.Status.PAUSED:
        return "paused"
    if campaign.opens_at and now < campaign.opens_at:
        return "upcoming"
    if seats_taken >= campaign.capacity:
        return "full"
    return "open"


def reward_for(campaign, students_count):
    """Free days for an applicant: the campaign's base, or the best tier their `students_count` reaches."""
    days = campaign.reward_days
    if students_count is not None:
        for tier in campaign.reward_tiers or []:
            if students_count >= tier["min_students"]:
                days = max(days, tier["days"])
    return days


def render_message(template, *, name, days, campaign):
    """Plain substitution of {name} {days} {campaign} — never str.format / templates, so a stray brace or a hostile
    name can neither raise nor reach into any object."""
    return (template or "").replace("{name}", name).replace("{days}", str(days)).replace("{campaign}", campaign)


# ------------------------------------------------------------------ submit
def submit(campaign_id, data, now=None):
    """Accept one teacher's application (already validated by the serializer). Returns a `Submission`.
    Raises `CampaignUnavailable`; raises `Campaign.DoesNotExist` if the campaign vanished meanwhile."""
    now = now or timezone.now()
    with transaction.atomic():
        campaign = Campaign.objects.select_for_update().get(pk=campaign_id)
        state = public_state(campaign, now, taken(campaign))
        if state != "open":
            raise CampaignUnavailable(state)

        reward = reward_for(campaign, data.get("students_count"))
        live = Application.objects.filter(campaign=campaign).exclude(status=Application.Status.CANCELLED)
        existing = live.filter(Q(phone=data["phone"]) | Q(email=data["email"])).first()
        if existing is not None:
            return Submission(existing, False, reward)

        fields = {k: data[k] for k in ("name", "phone", "email", "subject", "stage", "city", "notes",
                                       "students_count") if k in data}
        try:
            with transaction.atomic():
                app = Application.objects.create(campaign=campaign, reward_days=reward, **fields)
        except IntegrityError:  # unreachable under the campaign lock; kept so a constraint can never become a 500
            existing = live.filter(Q(phone=data["phone"]) | Q(email=data["email"])).first()
            if existing is None:
                raise
            return Submission(existing, False, reward)

        _grant_if_account_exists(app, now)
        return Submission(app, True, reward)


# ------------------------------------------------------------------ rewarding
def _owned_environment(user):
    try:
        return user.owned_environment
    except ObjectDoesNotExist:
        return None


def _grant_application(app_id, user, environment, now):
    """Give the application's free days to `environment`, exactly once. Returns the application, or None when it
    is no longer `reserved` (already granted, or cancelled by the team a moment ago)."""
    app = Application.objects.select_for_update().get(pk=app_id)
    if app.status != Application.Status.RESERVED:
        return None
    grant_complimentary_days(environment=environment, days=app.reward_days, source=SOURCE,
                             source_ref=str(app.pk), now=now)
    app.status = Application.Status.GRANTED
    app.user = user
    app.environment = environment
    app.granted_at = now
    app.save(update_fields=["status", "user", "environment", "granted_at"])
    return app


def _grant_if_account_exists(app, now):
    """The applicant may already be a teacher on Madar: reward them at once. Matching by phone or email is safe
    because the only effect is a benefit to that account — nothing is revealed and nothing can be taken."""
    teachers = User.objects.filter(role=User.Role.TEACHER, is_active=True)
    user = teachers.filter(phone=app.phone).first() or teachers.filter(email__iexact=app.email).first()
    environment = _owned_environment(user) if user else None
    if environment is None:
        return
    try:
        with transaction.atomic():
            _grant_application(app.pk, user, environment, now)
    except Exception:  # noqa: BLE001 - the application is already safe; rewarding can be retried later
        logger.exception("campaign reward failed for application %s", app.pk)
        return
    app.refresh_from_db()


def claim_for_new_teacher(user, environment, verified_channel, now=None):
    """Called inside teacher signup, right after the account and its trial exist. Rewards every `reserved`
    application made with the contact the teacher has just PROVED they control (`verified_channel` is the OTP
    channel that was confirmed: a phone code proves the phone, an email code proves the email — never the other).
    Never raises: a campaign problem must not stop someone from creating an account. Returns how many were granted."""
    if verified_channel == "phone" and user.phone:
        match = Q(phone=user.phone)
    elif verified_channel == "email" and user.email:
        match = Q(email=user.email.strip().lower())
    else:
        return 0
    now = now or timezone.now()
    granted = 0
    try:
        ids = list(Application.objects.filter(match, status=Application.Status.RESERVED)
                   .order_by("created_at", "id").values_list("pk", flat=True))
    except Exception:  # noqa: BLE001
        logger.exception("campaign claim lookup failed for user %s", user.pk)
        return 0
    for pk in ids:
        try:
            with transaction.atomic():
                if _grant_application(pk, user, environment, now):
                    granted += 1
        except Exception:  # noqa: BLE001
            logger.exception("campaign claim failed for application %s", pk)
    return granted


# ------------------------------------------------------------------ team actions
def cancel_application(app_id, now=None):
    """Withdraw an application that has not been rewarded yet; its seat becomes free. Idempotent. A granted
    application cannot be withdrawn (the free days are already on the teacher's account)."""
    now = now or timezone.now()
    with transaction.atomic():
        app = Application.objects.select_for_update().get(pk=app_id)
        if app.status == Application.Status.GRANTED:
            raise AlreadyGranted()
        if app.status == Application.Status.CANCELLED:
            return app
        app.status = Application.Status.CANCELLED
        app.cancelled_at = now
        app.save(update_fields=["status", "cancelled_at"])
        return app
