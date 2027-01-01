"""
Phone notifications for everything that is NOT a student's `Notification` row, so that nothing reaches only the
screen of an open app:

* guardians  - every notification the portal shows about their child, plus the teacher's messages and warnings;
* teachers   - a guardian's reply;
* teachers and students - an answer from the support team.

(The student's own copy is `notifications.delivery`; lesson reminders to guardians are `scheduling.reminders`,
which have their own timing rules.)

The event that causes a push writes a `PendingPush` row in the SAME transaction, so a rolled-back action sends
nothing and a restart loses nothing. Delivery claims each row with `SELECT ... FOR UPDATE SKIP LOCKED`, sends,
and deletes it. The text is built at delivery time from the current records, and every permission is checked
then: a child who was deactivated, or a guardian number the teacher changed, stops getting pushes immediately.
"""
import logging
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from . import dispatch, webpush
from .models import Notification, PendingPush

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 5
PARENT_URL = "/parent"
Source = PendingPush.Source


def enqueue(source, object_ids, kick=True) -> None:
    """Call inside the transaction that created the objects. `kick=False` when the caller already started delivery."""
    rows = [PendingPush(source=source, object_id=pk) for pk in object_ids]
    if rows:
        PendingPush.objects.bulk_create(rows, ignore_conflicts=True)
        if kick:
            dispatch.kick()


# --------------------------------------------------------------------------- who receives it
def _to_guardian(enrollment_id, make_text, tag, skip_child_devices):
    """-> True when there is nothing left to do, False to try again later."""
    from academics.models import Enrollment
    from parents.auth import guardian_visible_q
    from parents.models import GuardianPushSubscription
    from scheduling.reminders import guardian_devices

    enrollment = (Enrollment.objects.filter(pk=enrollment_id, is_active=True).filter(guardian_visible_q())
                  .select_related("student").first())
    if enrollment is None:
        return True
    devices = list(guardian_devices(enrollment))
    if skip_child_devices:  # a phone shared with the child already shows the child's copy of this event
        shared = set(enrollment.student.push_subscriptions.values_list("endpoint", flat=True))
        devices = [d for d in devices if d.endpoint not in shared]
    if not devices:
        return True
    title, body = make_text(enrollment.display_name)
    delivered = unreachable = False
    for device in devices:
        ok, gone, error = webpush.push(device, title, body, PARENT_URL, tag=tag)
        if ok:
            delivered = True
            GuardianPushSubscription.objects.filter(pk=device.pk).update(last_success_at=timezone.now())
        elif gone:
            device.delete()
        else:
            unreachable = True
            log.warning("guardian push not accepted: %s", error)
    return delivered or not unreachable


def _to_user(user_id, title, body, url, tag):
    r = webpush.send_to_user(user_id, title, body, url, tag=tag)
    return bool(r["sent"]) or not r["failed"]


# --------------------------------------------------------------------------- what it says
def _notification_text(n, child):
    """The student's notification says "you"; the guardian's must name the child."""
    from scheduling.reminders import group_label

    T = Notification.Type
    if n.type in (T.ABSENT, T.NOT_STUDIED) and n.session is not None:
        what = f"{group_label(n.session.group.name)} بتاريخ {timezone.localtime(n.session.scheduled_at):%Y-%m-%d}"
        if n.type == T.ABSENT:
            return f"غياب — {child}", f"سُجّل غياب {child} في حصة {what}."
        return f"لم يذاكر الدرس — {child}", f"سُجّل أن {child} لم يذاكر الدرس في حصة {what}."
    if n.type == T.NEW_EXAM and n.exam is not None:
        from learning.views import REMINDER_TITLE

        if n.title == REMINDER_TITLE:
            return f"تذكير امتحان — {child}", f"لم يبدأ {child} امتحان «{n.exam.title}» بعد."
        return f"امتحان متاح — {child}", f"امتحان «{n.exam.title}» متاح الآن."
    if n.type == T.RATING_PUBLISHED:
        return f"التقييم الشهري — {child}", "تم نشر التقييم الشهري. اضغط للاطلاع عليه."
    if n.type == T.BROADCAST:
        return f"رسالة من المعلّم — {child}", f"{n.title}: {n.body}" if n.body else n.title
    return f"{n.title} — {child}", n.body


def _guardian_notification(pk):
    n = (Notification.objects.filter(pk=pk).exclude(type=Notification.Type.CLASS_REMINDER)
         .select_related("session__group", "exam").first())
    if n is None or n.enrollment_id is None:
        return True
    return _to_guardian(n.enrollment_id, lambda child: _notification_text(n, child), f"gn{n.pk}",
                        skip_child_devices=True)


def _guardian_message(pk):
    from parents.models import GuardianMessage

    m = GuardianMessage.objects.filter(pk=pk).first()
    if m is None:
        return True

    def text(child):
        if m.auto_key:  # an automatic alert: its title already says what it is about
            return f"{m.title} — {child}", m.body
        kind = "تنبيه" if m.kind == GuardianMessage.Kind.WARNING else "رسالة"
        return f"{kind} من المعلّم — {child}", f"{m.title}: {m.body}"

    return _to_guardian(m.enrollment_id, text, f"gm{m.pk}", skip_child_devices=False)


def _guardian_reply(pk):
    from parents.models import GuardianReply

    r = GuardianReply.objects.filter(pk=pk).select_related("environment", "enrollment__student").first()
    if r is None or r.read_at is not None:
        return True
    return _to_user(r.environment.owner_id, f"رد من ولي أمر {r.enrollment.display_name}", r.body,
                    "/app/students", f"gr{r.pk}")


def _support_reply(pk):
    from control.models import TicketMessage

    m = (TicketMessage.objects.filter(pk=pk, kind=TicketMessage.Kind.AGENT)
         .select_related("ticket__requester").first())
    if m is None:
        return True
    user = m.ticket.requester
    if user is None or not user.is_active:
        return True
    url = {"teacher": "/app/support", "student": "/learn/support"}.get(user.role)
    if url is None:
        return True
    return _to_user(user.pk, "رد من فريق دعم مدار", f"{m.ticket.number}: {m.ticket.subject}", url, f"sr{m.pk}")


HANDLERS = {
    Source.GUARDIAN_NOTIFICATION: _guardian_notification,
    Source.GUARDIAN_MESSAGE: _guardian_message,
    Source.GUARDIAN_REPLY: _guardian_reply,
    Source.SUPPORT_REPLY: _support_reply,
}


# --------------------------------------------------------------------------- delivery
def deliver(now=None) -> dict:
    """One pass over everything due. -> {"done": n, "retry": n, "expired": n}"""
    now = now or timezone.now()
    cutoff = now - timedelta(hours=getattr(settings, "NOTIFICATION_MAX_AGE_HOURS", 48))
    counts = {"done": 0, "retry": 0, "expired": PendingPush.objects.filter(created_at__lt=cutoff).delete()[0]}
    if not webpush.enabled():
        return counts
    ids = list(PendingPush.objects.filter(next_attempt_at__lte=now).order_by("pk").values_list("pk", flat=True))
    for pk in ids:
        try:
            with transaction.atomic():
                row = (PendingPush.objects.select_for_update(skip_locked=True)
                       .filter(pk=pk, next_attempt_at__lte=now).first())
                if row is None:  # another worker has it, or already dealt with it
                    continue
                if HANDLERS[row.source](row.object_id) or row.attempts + 1 >= MAX_ATTEMPTS:
                    row.delete()
                    counts["done"] += 1
                else:
                    row.attempts += 1
                    row.next_attempt_at = now + timedelta(minutes=row.attempts)
                    row.save(update_fields=["attempts", "next_attempt_at"])
                    counts["retry"] += 1
        except Exception:  # one bad row must not hold back everyone else's notifications
            log.exception("pending push %s failed", pk)
            row = PendingPush.objects.filter(pk=pk).first()
            if row is not None:
                if row.attempts + 1 >= MAX_ATTEMPTS:
                    row.delete()
                else:
                    PendingPush.objects.filter(pk=pk).update(
                        attempts=row.attempts + 1, next_attempt_at=now + timedelta(minutes=row.attempts + 1))
    return counts
