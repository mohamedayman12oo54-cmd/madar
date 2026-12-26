"""Everything reaches the phone: guardians, teachers and support requesters, not only the student."""
import datetime as dt
import json
from unittest import mock

from django.db import transaction
from django.test import override_settings
from django.utils import timezone

from control import support_services
from control.models import TicketCategory
from parents.guardian_alerts import run_all
from parents.models import GuardianAlertSettings, GuardianMessage, GuardianPushSubscription
from scheduling import scheduler
from scheduling.test_reminders import KEYS, _Online

from . import outbox
from .models import Notification, PendingPush, PushSubscription
from .services import notify_absent, notify_enrollment, notify_many

SEND = "notifications.webpush._send_one"


def _sent(mocked):
    """[(endpoint, payload)] of every push handed to the push service."""
    return [(c.args[0].endpoint, json.loads(c.args[1])) for c in mocked.call_args_list]


@override_settings(**KEYS)
class OutboxTests(_Online):
    def deliver(self, ok=(True, False, "")):
        with mock.patch(SEND, return_value=ok) as send:
            outbox.deliver()
        return _sent(send)

    def user_device(self, user, name):
        return PushSubscription.objects.create(user=user, endpoint=f"https://fcm.googleapis.com/fcm/send/{name}",
                                               p256dh="p", auth="a")

    def test_every_notification_about_the_child_reaches_only_that_childs_guardian(self):
        mine, other = self.device(self.enr, 1), self.device(self.outsider_enr, 2)
        for type_ in Notification.Type.values:
            if type_ not in ("class_reminder", "session_opened", "session_reopened"):
                notify_enrollment(self.enr, type_, "عنوان", "نص")
        sent = self.deliver()
        self.assertEqual(len(sent), 7)
        self.assertEqual({e for e, _ in sent}, {mine.endpoint})
        self.assertNotIn(other.endpoint, {e for e, _ in sent})
        for _, payload in sent:
            self.assertEqual(payload["url"], "/parent")
            self.assertIn(self.enr.display_name, payload["title"])
        self.assertFalse(PendingPush.objects.exists())
        self.assertEqual(self.deliver(), [])  # once only

    def test_a_message_to_many_students_reaches_each_childs_own_guardian(self):
        self.device(self.enr, 1)
        self.device(self.outsider_enr, 2)
        notify_many([self.enr, self.outsider_enr], Notification.Type.BROADCAST, "إجازة", "لا توجد حصة غدًا")
        sent = self.deliver()
        self.assertEqual(len(sent), 2)
        self.assertIn("إجازة: لا توجد حصة غدًا", sent[0][1]["body"])

    def test_the_guardian_is_told_who_was_absent_not_that_they_were(self):
        from scheduling.models import SessionInstance

        self.device(self.enr)
        session = SessionInstance.objects.create(environment=self.env_a, group=self.group, scheduled_at=timezone.now())
        notify_absent(self.enr, session)
        (_, payload), = self.deliver()
        self.assertIn(f"سُجّل غياب {self.enr.display_name}", payload["body"])
        self.assertNotIn("غيابك", payload["title"] + payload["body"])

    def test_a_lesson_reminder_is_not_sent_twice_to_the_guardian(self):
        notify_enrollment(self.enr, Notification.Type.CLASS_REMINDER, "تذكير")
        self.assertFalse(PendingPush.objects.exists())

    def test_nothing_after_the_guardians_number_changes_or_the_child_is_deactivated(self):
        self.device(self.enr)
        notify_enrollment(self.enr, Notification.Type.ABSENT, "غياب")
        self.enr.parent_phone = "201799999999"
        self.enr.save(update_fields=["parent_phone"])
        self.assertEqual(self.deliver(), [])
        self.enr.parent_phone = "201700000001"
        self.enr.is_active = False
        self.enr.save(update_fields=["parent_phone", "is_active"])
        notify_enrollment(self.enr, Notification.Type.ABSENT, "غياب")
        self.assertEqual(self.deliver(), [])

    def test_the_teachers_message_reaches_the_guardians_phone_even_one_shared_with_the_child(self):
        device = self.device(self.enr)
        PushSubscription.objects.create(user=self.student, endpoint=device.endpoint, p256dh="p", auth="a")
        notify_enrollment(self.enr, Notification.Type.ABSENT, "غياب")
        self.assertEqual(self.deliver(), [])  # the phone already shows the child's own copy
        r = self.client_a.post("/api/v1/guardian-messages/",
                               {"enrollment_id": self.enr.pk, "kind": "warning", "title": "السلوك",
                                "body": "نرجو المتابعة"}, format="json", **self.with_env(self.env_a.id))
        self.assertEqual(r.status_code, 201, r.content)
        (_, payload), = self.deliver()  # the child does not get this one, so the phone must
        self.assertEqual(payload["body"], "السلوك: نرجو المتابعة")
        self.assertIn(self.enr.display_name, payload["title"])
        self.assertFalse(Notification.objects.filter(title="السلوك").exists())  # never in the child's inbox

    def test_an_automatic_warning_reaches_the_guardians_phone_once(self):
        self.device(self.enr)
        self.grade.fee_amount = 200
        self.grade.save(update_fields=["fee_amount"])
        GuardianAlertSettings.objects.create(environment=self.env_a, enabled=True, unpaid_after_day=1)
        self.assertEqual(run_all(), 2)
        self.assertEqual(run_all(), 0)
        (_, payload), = self.deliver()
        self.assertEqual(payload["title"], f"تذكير بمصروفات الشهر — {self.enr.display_name}")

    def test_the_scheduler_runs_the_automatic_warnings_only_in_the_daytime(self):
        noon = timezone.localtime().replace(hour=12)
        with mock.patch("parents.guardian_alerts.run_all", return_value=0) as run:
            scheduler._alerts_ran_at = None
            with mock.patch("django.utils.timezone.localtime", return_value=noon.replace(hour=2)):
                scheduler.run_guardian_alerts()
            self.assertEqual(run.call_count, 0)
            with mock.patch("django.utils.timezone.localtime", return_value=noon):
                scheduler.run_guardian_alerts()
                scheduler.run_guardian_alerts()  # not again within the hour
        self.assertEqual(run.call_count, 1)
        scheduler._alerts_ran_at = None

    def test_a_guardians_reply_reaches_the_teachers_phone(self):
        self.user_device(self.teacher_a, "teacher")
        self.user_device(self.teacher_b, "other-teacher")
        message = GuardianMessage.objects.create(environment=self.env_a, enrollment=self.enr, kind="note",
                                                 title="ملاحظة", body="نص")
        r = self.guardian(self.enr).post(f"/api/v1/parent/messages/{message.pk}/reply/", {"body": "شكرًا"},
                                         format="json")
        self.assertEqual(r.status_code, 201, r.content)
        (endpoint, payload), = self.deliver()
        self.assertTrue(endpoint.endswith("/teacher"))
        self.assertEqual((payload["body"], payload["url"]), ("شكرًا", "/app/students"))

    def test_a_support_answer_reaches_the_requester_and_an_internal_note_does_not(self):
        self.user_device(self.student, "student")
        team = self.make_student_in(self.env_a, "201014400099", name="الدعم")
        team.role = "team"
        team.save(update_fields=["role"])
        ticket = support_services.create_ticket(
            subject="لا يعمل الفيديو", description="التفاصيل", kind="ticket", requester=self.student,
            category=TicketCategory.objects.create(name="تقني"), requester_kind="student")
        support_services.internal_note(ticket, team, "سر داخلي")
        self.assertEqual(self.deliver(), [])
        support_services.staff_reply(ticket, team, "تم الإصلاح")
        (_, payload), = self.deliver()
        self.assertEqual(payload["url"], "/learn/support")
        self.assertNotIn("سر داخلي", json.dumps(payload, ensure_ascii=False))

    def test_an_unreachable_push_service_is_retried_later_then_given_up(self):
        self.device(self.enr)
        notify_enrollment(self.enr, Notification.Type.ABSENT, "غياب")
        now = timezone.now()
        with mock.patch(SEND, return_value=(False, False, "push 503")) as send:
            outbox.deliver(now)
            outbox.deliver(now)  # not before its time
            self.assertEqual(send.call_count, 1)
            for hour in range(1, 8):
                outbox.deliver(now + dt.timedelta(hours=hour))
        self.assertEqual(send.call_count, outbox.MAX_ATTEMPTS)
        self.assertFalse(PendingPush.objects.exists())

    def test_a_dead_subscription_is_removed_and_old_events_are_not_sent_late(self):
        self.device(self.enr)
        notify_enrollment(self.enr, Notification.Type.ABSENT, "غياب")
        self.deliver((False, True, "push 410"))
        self.assertFalse(GuardianPushSubscription.objects.exists())
        self.device(self.enr)
        notify_enrollment(self.enr, Notification.Type.ABSENT, "غياب")
        PendingPush.objects.update(created_at=timezone.now() - dt.timedelta(days=3))
        self.assertEqual(self.deliver(), [])
        self.assertFalse(PendingPush.objects.exists())

    def test_an_action_that_is_rolled_back_pushes_nothing(self):
        try:
            with transaction.atomic():
                notify_enrollment(self.enr, Notification.Type.ABSENT, "غياب")
                raise RuntimeError
        except RuntimeError:
            pass
        self.assertFalse(PendingPush.objects.exists())

    def test_pushes_wake_a_sleeping_phone(self):
        self.user_device(self.student, "student")
        notify_enrollment(self.enr, Notification.Type.ABSENT, "غياب")
        from .delivery import deliver_pending

        with mock.patch("pywebpush.webpush") as vendor:
            deliver_pending()
        self.assertEqual(vendor.call_args.kwargs["headers"], {"Urgency": "high"})
        self.assertEqual(vendor.call_args.kwargs["ttl"], 48 * 60 * 60)
