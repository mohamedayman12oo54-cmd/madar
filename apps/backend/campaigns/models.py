"""
Launch campaigns: the Madar team publishes a public link, teachers fill a short form on it, and the first
`capacity` of them are accepted and rewarded with free days of the full product.

Why this is its own app and not part of `control`/`billing`
  * `control` is the team's console (people, support, finance views); this is a product feature with its own
    public surface, so it owns its tables and its public endpoints.
  * `billing` owns what an Environment may use. A campaign never writes a billing table itself: the reward is
    handed to `billing.services.grant_complimentary_days` (BND-1: other apps call Billing's capability, they do
    not reach into its tables).

Money model: a campaign reward is FREE ACCESS TIME. It creates no payment, charge, invoice or recurring
agreement. A percentage off a paid plan is deliberately not modelled here — it would have to touch the Kashier
charge path.

The public link is a bearer secret (`Campaign.token`, 192 bits): it can do exactly two things — show the form,
and add one `Application`. It can be rotated at any moment, which kills the old link at once.
"""
import secrets

from django.conf import settings
from django.db import models
from django.db.models import Q

# Optional form fields the team can switch on/off/require per campaign. Name, phone and email are always asked:
# they are how an application is matched to a teacher's account.
EXTRA_FIELDS = ("subject", "stage", "students_count", "city", "notes")
FIELD_MODES = ("off", "optional", "required")

MAX_TIERS = 5
MAX_REWARD_DAYS = 365


def new_campaign_token():
    return secrets.token_urlsafe(24)


def default_extra_fields():
    return {"subject": "required", "stage": "optional", "students_count": "optional", "city": "optional",
            "notes": "off"}


DEFAULT_SUCCESS_TITLE = "تم تسجيلك بنجاح"
DEFAULT_SUCCESS_MESSAGE = (
    "شكرًا {name}! حجزنا لك {days} يومًا مجانيًا بكل مزايا منصة مدار. "
    "يُفعَّل العرض تلقائيًا على حسابك، وإن لم يكن لديك حساب بعد فسيُضاف فور إنشائه بنفس رقم الهاتف أو البريد "
    "الذي سجّلت به هنا."
)
DEFAULT_CLOSED_MESSAGE = "اكتمل العدد المخصص لهذا العرض. تابعنا ليصلك العرض القادم."


class Campaign(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"          # the link answers 404: nothing is revealed before launch
        ACTIVE = "active", "Active"
        PAUSED = "paused", "Paused"
        CLOSED = "closed", "Closed"

    title = models.CharField(max_length=140)
    description = models.TextField(blank=True, default="")
    token = models.CharField(max_length=64, unique=True, editable=False, default=new_campaign_token)
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.DRAFT)

    # How many teachers are accepted. First come, first served; cancelled applications free their seat.
    capacity = models.PositiveIntegerField()
    show_remaining = models.BooleanField(default=True)

    # Free days every accepted teacher gets; `reward_tiers` lets a bigger teacher (by students_count) get more:
    # [{"min_students": 100, "days": 45}, ...]. The reward is computed ONCE, server-side, at submission and stored
    # on the application, so editing the campaign later never changes what someone was already promised.
    reward_days = models.PositiveSmallIntegerField(default=30)
    reward_tiers = models.JSONField(default=list, blank=True)

    extra_fields = models.JSONField(default=default_extra_fields)
    opens_at = models.DateTimeField(null=True, blank=True)
    closes_at = models.DateTimeField(null=True, blank=True)

    # What the teacher reads after submitting / when the offer is over. Placeholders {name} {days} {campaign}.
    success_title = models.CharField(max_length=120, default=DEFAULT_SUCCESS_TITLE)
    success_message = models.TextField(default=DEFAULT_SUCCESS_MESSAGE)
    closed_message = models.TextField(default=DEFAULT_CLOSED_MESSAGE)

    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"Campaign#{self.pk} {self.title} [{self.status}]"


class Application(models.Model):
    """One teacher's submission. A row occupies a seat unless it is cancelled."""

    class Status(models.TextChoices):
        RESERVED = "reserved", "Reserved"    # accepted; no teacher account to reward yet
        GRANTED = "granted", "Granted"       # the free days were given to the teacher's environment
        CANCELLED = "cancelled", "Cancelled"  # withdrawn by the team before it was granted; the seat is free again

    # PROTECT: personal data and a commercial promise. A campaign with applicants can be closed, never deleted.
    campaign = models.ForeignKey(Campaign, on_delete=models.PROTECT, related_name="applications")

    name = models.CharField(max_length=150)
    phone = models.CharField(max_length=20)            # canonical digits, like accounts.User.phone
    email = models.EmailField()                        # lower-cased
    subject = models.CharField(max_length=100, blank=True, default="")
    stage = models.CharField(max_length=100, blank=True, default="")
    city = models.CharField(max_length=100, blank=True, default="")
    students_count = models.PositiveIntegerField(null=True, blank=True)
    notes = models.CharField(max_length=500, blank=True, default="")

    status = models.CharField(max_length=9, choices=Status.choices, default=Status.RESERVED)
    reward_days = models.PositiveSmallIntegerField()

    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                             related_name="+")
    environment = models.ForeignKey("environments.Environment", null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name="+")

    created_at = models.DateTimeField(auto_now_add=True)
    granted_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            # One live application per phone and per email in a campaign; a cancelled one no longer blocks.
            models.UniqueConstraint(fields=["campaign", "phone"], condition=~Q(status="cancelled"),
                                    name="unique_live_application_phone"),
            models.UniqueConstraint(fields=["campaign", "email"], condition=~Q(status="cancelled"),
                                    name="unique_live_application_email"),
        ]
        indexes = [
            models.Index(fields=["campaign", "status"], name="campaigns_app_camp_status_idx"),
            models.Index(fields=["phone"], name="campaigns_app_phone_idx"),
            models.Index(fields=["email"], name="campaigns_app_email_idx"),
        ]

    def __str__(self):
        return f"Application#{self.pk} {self.name} [{self.status}]"
