"""
The "your online lesson starts soon" reminder, to the student and to the guardian, one hour before.

Safe to run as often as you like, from any number of processes: ClassReminder's unique constraint decides who
sends. The message never contains the meeting link - it opens Madar, which checks membership again at that moment.

  student  -> an ordinary Notification (in-app inbox + Web Push through the existing delivery pipeline)
  guardian -> Web Push to the devices the guardian enabled in the portal (a guardian has no account or inbox);
              tapping it opens a signed, expiring pass for that one lesson (class_pass.py)
"""
import logging

from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone

from academics.models import Enrollment
from notifications import webpush
from notifications.delivery import EXPIRED, deliver_pending
from notifications.models import Notification, PushSubscription
from notifications.services import notify_enrollment
from parents.auth import guardian_visible_q
from parents.models import GuardianPushSubscription

from .class_pass import pass_path
from .meeting import JOIN_OPENS_BEFORE, effective_meeting_url, ends_at_of
from .models import ClassReminder, SessionInstance
from .online import _LIVE, _ONLINE, LATE_GRACE, materialize

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
STUDENT, GUARDIAN = ClassReminder.Audience.STUDENT, ClassReminder.Audience.GUARDIAN


def clock(moment) -> str:
    t = timezone.localtime(moment)
    return f"{t.hour % 12 or 12}:{t.minute:02d} {'ص' if t.hour < 12 else 'م'}"


def group_label(name: str) -> str:
    """Teachers often name a group "مجموعة السبت": do not say "مجموعة" twice."""
    return name if name.startswith("مجموعة") else f"مجموعة {name}"


def lead_text(start, now) -> str:
    minutes = round((start - now).total_seconds() / 60)
    if minutes <= 0:
        return "تبدأ الآن"
    if minutes >= 55:
        return "بعد ساعة"
    if minutes == 1:
        return "بعد دقيقة"
    if minutes == 2:
        return "بعد دقيقتين"
    return f"بعد {minutes} {'دقائق' if minutes <= 10 else 'دقيقة'}"


def due_sessions(now):
    return (SessionInstance.objects
            .filter(_ONLINE, status__in=_LIVE, environment__owner__is_active=True,
                    scheduled_at__gt=now - LATE_GRACE, scheduled_at__lte=now + JOIN_OPENS_BEFORE)
            .select_related("group"))


def guardian_devices(enrollment):
    """The devices this guardian enabled - only while the teacher still records the same number for the child."""
    if not enrollment.parent_phone:
        return GuardianPushSubscription.objects.none()
    return GuardianPushSubscription.objects.filter(enrollment=enrollment, parent_phone=enrollment.parent_phone)


def _remind_student(session, enrollment, now):
    try:
        with transaction.atomic():
            reminder = ClassReminder.objects.create(
                environment_id=session.environment_id, session=session, enrollment=enrollment, audience=STUDENT,
                scheduled_at=session.scheduled_at, attempts=1)
            reminder.notification = notify_enrollment(
                enrollment, Notification.Type.CLASS_REMINDER, f"حصة أونلاين {lead_text(session.scheduled_at, now)}",
                f"حصة {group_label(session.group.name)} الساعة {clock(session.scheduled_at)}. اضغط للدخول من داخل مدار.",
                session)
            reminder.save(update_fields=["notification"])
        return 1
    except IntegrityError:  # another process sent it
        return 0


def _queue_guardian(session, enrollment):
    try:
        with transaction.atomic():
            ClassReminder.objects.create(
                environment_id=session.environment_id, session=session, enrollment=enrollment, audience=GUARDIAN,
                scheduled_at=session.scheduled_at)
        return 1
    except IntegrityError:
        return 0


def queue_due(now):
    counts = {"students": 0, "guardians": 0}
    for session in due_sessions(now):
        if not effective_meeting_url(session):
            continue
        members = list(Enrollment.objects.filter(
            environment_id=session.environment_id, is_active=True, groups=session.group_id).select_related("student"))
        done = set(ClassReminder.objects.filter(session=session, scheduled_at=session.scheduled_at)
                   .values_list("enrollment_id", "audience"))
        reachable = set(GuardianPushSubscription.objects
                        .filter(enrollment__in=members, parent_phone=F("enrollment__parent_phone"))
                        .values_list("enrollment_id", flat=True))
        activated = set(Enrollment.objects.filter(pk__in=reachable).filter(guardian_visible_q())
                        .values_list("pk", flat=True))
        for enrollment in members:
            if (enrollment.pk, STUDENT) not in done:
                counts["students"] += _remind_student(session, enrollment, now)
            if enrollment.pk in activated and (enrollment.pk, GUARDIAN) not in done:
                counts["guardians"] += _queue_guardian(session, enrollment)
    return counts


def _retry_failed_students(now):
    """A push service that hiccupped gets another try while the lesson has not started."""
    rows = list(ClassReminder.objects.filter(
        audience=STUDENT, attempts__lt=MAX_ATTEMPTS, session__scheduled_at__gt=now, session__status__in=_LIVE,
        notification__delivery_status=Notification.DeliveryStatus.FAILED,
    ).exclude(notification__delivery_error=EXPIRED).values_list("pk", "notification_id"))
    for pk, notification_id in rows:
        with transaction.atomic():
            if Notification.objects.filter(pk=notification_id, delivery_status=Notification.DeliveryStatus.FAILED) \
                    .update(delivery_status=Notification.DeliveryStatus.PENDING, delivery_error=""):
                ClassReminder.objects.filter(pk=pk).update(attempts=F("attempts") + 1)


def _push_guardian(reminder, now):
    """-> True when at least one of the guardian's devices accepted it."""
    session = reminder.session
    enrollment = Enrollment.objects.filter(pk=reminder.enrollment_id, is_active=True, groups=session.group_id) \
        .filter(guardian_visible_q()).first()
    if enrollment is None:  # left the group or was deactivated since the reminder was queued
        return False
    # A phone shared with the child already got the child's copy.
    shared = set(PushSubscription.objects.filter(user_id=enrollment.student_id).values_list("endpoint", flat=True))
    ttl = max(60, int((ends_at_of(session) - now).total_seconds()))
    title = f"حصة أونلاين {lead_text(session.scheduled_at, now)}"
    body = (f"حصة {enrollment.display_name} ({group_label(session.group.name)}) الساعة {clock(session.scheduled_at)}. "
            "اضغط لعرض رابط الحصة.")
    delivered = False
    for device in guardian_devices(enrollment):
        if device.endpoint in shared:
            delivered = True
            continue
        ok, gone, error = webpush.push(device, title, body, pass_path(session, enrollment),
                                       tag=f"class{session.pk}-{enrollment.pk}", ttl=ttl, urgency="high")
        if ok:
            delivered = True
            GuardianPushSubscription.objects.filter(pk=device.pk).update(last_success_at=timezone.now())
        elif gone:
            device.delete()
        else:
            log.warning("guardian class reminder not accepted: %s", error)
    return delivered


def deliver_guardians(now):
    if not webpush.enabled():
        return 0
    ids = list(ClassReminder.objects.filter(
        audience=GUARDIAN, delivered_at__isnull=True, attempts__lt=MAX_ATTEMPTS, session__status__in=_LIVE,
        session__scheduled_at__gt=now - LATE_GRACE, scheduled_at=F("session__scheduled_at"),
    ).values_list("pk", flat=True))
    sent = 0
    for pk in ids:
        with transaction.atomic():
            reminder = (ClassReminder.objects.select_for_update(skip_locked=True, of=("self",))
                        .select_related("session__group")
                        .filter(pk=pk, delivered_at__isnull=True, attempts__lt=MAX_ATTEMPTS).first())
            if reminder is None:
                continue
            reminder.attempts += 1
            if _push_guardian(reminder, now):
                reminder.delivered_at = timezone.now()
                sent += 1
            reminder.save(update_fields=["attempts", "delivered_at"])
    return sent


def run_tick(now=None):
    """One pass of everything time-based about online lessons."""
    now = now or timezone.now()
    created = materialize(now)
    counts = queue_due(now)
    _retry_failed_students(now)
    # Deliver here too: this also picks up anything whose in-process dispatch was lost by a restart.
    while sum(deliver_pending().values()):
        pass
    return {"sessions": created, **counts, "guardian_pushes": deliver_guardians(now)}
