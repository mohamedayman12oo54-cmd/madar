"""Online groups: the hour-before reminder to students and guardians, and who can get the link."""
import base64
import datetime as dt
import json
import os
from unittest import mock

import http_ece
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from django.core import signing
from django.test import override_settings
from django.utils import timezone
from py_vapid import Vapid
from rest_framework.test import APIClient

from academics.models import Grade, Group
from accounts.testing import make_enrollment
from environments.tenancy_testing import TenantTestCase
from notifications.delivery import deliver_pending
from notifications.models import Notification, PushSubscription
from parents.auth import issue_session
from parents.models import GuardianPushSubscription

from .class_pass import issue_pass
from .models import CancelledSlot, ClassReminder, Schedule, SessionInstance, SessionJoin
from .reminders import lead_text, run_tick
from .services import generate_planned_sessions

LINK = "https://teams.microsoft.com/l/meetup-join/19%3ameeting_abc%40thread.v2/0"
PASS_URL = "/api/v1/scheduling/class-pass/"
PARENT = "/api/v1/parent/"


def _b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _keys():
    v = Vapid()
    v.generate_keys()
    public = v.public_key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return {"VAPID_PUBLIC_KEY": _b64(public),
            "VAPID_PRIVATE_KEY": _b64(v.private_key.private_numbers().private_value.to_bytes(32, "big"))}


KEYS = _keys()


class _Online(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.grade = Grade.objects.create(environment=self.env_a, name="أول", fee_amount=1)
        self.group = Group.objects.create(environment=self.env_a, grade=self.grade, name="السبت", meeting_url=LINK)
        self.other = Group.objects.create(environment=self.env_a, grade=self.grade, name="الأحد")
        self.student, self.enr = self.member("201014400001", self.group, "201700000001")
        self.outsider, self.outsider_enr = self.member("201014400003", self.other, "201700000003")
        # A lesson 59 minutes from now, on today's (or tomorrow's) timetable.
        self.start = (timezone.localtime() + dt.timedelta(minutes=59)).replace(second=0, microsecond=0)
        end = self.start + dt.timedelta(hours=2)
        self.slot = Schedule.objects.create(
            environment=self.env_a, group=self.group, weekday=self.start.weekday(), start_time=self.start.time(),
            end_time=end.time() if end.date() == self.start.date() else None)

    def member(self, phone, group, parent_phone):
        student = self.make_student_in(self.env_a, phone, name=phone)
        student.is_active = student.is_verified = True
        student.save(update_fields=["is_active", "is_verified"])
        enr = make_enrollment(self.env_a, student, self.grade)
        enr.parent_phone = parent_phone
        enr.save(update_fields=["parent_phone"])
        enr.groups.add(group)
        return student, enr

    def as_student(self, student, method, url, body=None):
        client = APIClient()
        client.force_authenticate(student)
        return getattr(client, method)(url, body or {}, format="json", **self.with_env(self.env_a.id))

    def guardian(self, enr):
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION="Parent " + issue_session(enr))
        return client

    def device(self, enr, n=1):
        return GuardianPushSubscription.objects.create(
            enrollment=enr, parent_phone=enr.parent_phone, endpoint=f"https://fcm.googleapis.com/fcm/send/g{n}",
            p256dh="p", auth="a")


class ReminderTests(_Online):
    def test_one_reminder_per_member_however_often_the_worker_runs(self):
        first = run_tick()
        second = run_tick()
        self.assertEqual((first["sessions"], first["students"]), (1, 1))
        self.assertEqual((second["sessions"], second["students"]), (0, 0))
        note = Notification.objects.get()
        self.assertEqual((note.recipient, note.type), (self.student, "class_reminder"))
        self.assertNotIn("teams.microsoft", note.title + note.body)
        self.assertEqual(note.student_path(), "/learn/online")
        self.assertEqual(note.delivery_status, "sent")

    def test_nothing_is_sent_more_than_an_hour_ahead(self):
        self.assertEqual(run_tick(timezone.now() - dt.timedelta(minutes=10))["students"], 0)
        self.assertFalse(SessionInstance.objects.exists())

    def test_an_in_person_group_gets_no_reminder(self):
        Group.objects.filter(pk=self.group.pk).update(meeting_url="")
        self.assertEqual(run_tick()["students"], 0)

    def test_a_student_added_after_the_first_pass_is_still_reminded(self):
        run_tick()
        _, late = self.member("201014400009", self.group, "")
        self.assertEqual(run_tick()["students"], 1)
        self.assertTrue(ClassReminder.objects.filter(enrollment=late).exists())

    def test_deleting_the_upcoming_lesson_cancels_it_and_it_is_not_recreated(self):
        run_tick(timezone.now())
        session = SessionInstance.objects.get()
        r = self.client_a.delete(f"/api/v1/scheduling/sessions/{session.pk}/", **self.with_env(self.env_a.id))
        self.assertEqual(r.status_code, 204)
        self.assertEqual(CancelledSlot.objects.count(), 1)
        self.assertEqual(run_tick()["sessions"], 0)
        self.assertEqual(generate_planned_sessions(self.env_a, 1, today=self.start.date())[:1], [])

    def test_a_moved_lesson_is_announced_again_with_the_new_time_and_the_old_slot_stays_empty(self):
        run_tick()
        session = SessionInstance.objects.get()
        later = session.scheduled_at + dt.timedelta(days=2)
        r = self.client_a.patch(
            f"/api/v1/scheduling/sessions/{session.pk}/",
            {"scheduled_at": later.isoformat(), "ends_at": (later + dt.timedelta(hours=1)).isoformat()},
            format="json", **self.with_env(self.env_a.id))
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(run_tick()["sessions"], 0)
        self.assertEqual(run_tick(later - dt.timedelta(minutes=30))["students"], 1)

    def test_removing_the_weekly_slot_removes_the_lessons_it_made(self):
        generate_planned_sessions(self.env_a, 3)
        self.assertTrue(SessionInstance.objects.exists())
        r = self.client_a.delete(f"/api/v1/scheduling/schedules/{self.slot.pk}/", **self.with_env(self.env_a.id))
        self.assertEqual(r.status_code, 204)
        self.assertFalse(SessionInstance.objects.filter(scheduled_at__gt=timezone.now()).exists())
        self.assertEqual(run_tick()["students"], 0)

    def test_a_reminder_that_could_not_be_sent_in_time_is_dropped_not_delivered_late(self):
        with override_settings(NOTIFICATION_WORKER_MODE="external"):
            run_tick()
        session = SessionInstance.objects.get()
        Notification.objects.update(delivery_status="pending")
        SessionInstance.objects.filter(pk=session.pk).update(scheduled_at=timezone.now() - dt.timedelta(minutes=20))
        self.assertEqual(deliver_pending()["expired"], 1)

    def test_lead_text(self):
        now = timezone.now()
        for minutes, text in ((0, "تبدأ الآن"), (1, "بعد دقيقة"), (2, "بعد دقيقتين"), (7, "بعد 7 دقائق"),
                              (40, "بعد 40 دقيقة"), (59, "بعد ساعة")):
            self.assertEqual(lead_text(now + dt.timedelta(minutes=minutes), now), text)

    def test_the_teacher_log_shows_one_line_per_lesson(self):
        self.member("201014400010", self.group, "")
        run_tick()
        rows = self.client_a.get("/api/v1/notifications/", **self.with_env(self.env_a.id)).json()["results"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["lesson"]["recipient_count"], 2)
        self.assertEqual(rows[0]["lesson"]["group"], "السبت")


@override_settings(**KEYS)
class GuardianPushTests(_Online):
    def test_the_guardian_gets_a_push_with_a_pass_and_never_the_raw_link(self):
        self.device(self.enr)
        with mock.patch("notifications.webpush._send_one", return_value=(True, False, "")) as send:
            result = run_tick()
            again = run_tick()
        self.assertEqual((result["guardians"], result["guardian_pushes"]), (1, 1))
        self.assertEqual((again["guardians"], again["guardian_pushes"]), (0, 0))
        payload = json.loads(send.call_args.args[1])
        self.assertTrue(payload["url"].startswith("/join-class#"))
        self.assertNotIn("teams", json.dumps(payload))
        self.assertEqual(send.call_args.kwargs["urgency"], "high")

    def test_guardians_of_other_groups_and_changed_numbers_get_nothing(self):
        self.device(self.outsider_enr, 2)
        self.device(self.enr, 1)
        self.enr.parent_phone = "201799999999"
        self.enr.save(update_fields=["parent_phone"])
        with mock.patch("notifications.webpush._send_one", return_value=(True, False, "")):
            self.assertEqual(run_tick()["guardians"], 0)

    def test_a_failed_guardian_push_is_retried_then_given_up(self):
        self.device(self.enr)
        with mock.patch("notifications.webpush._send_one", return_value=(False, False, "push 503")):
            for _ in range(5):
                run_tick()
        self.assertEqual(ClassReminder.objects.get(audience="guardian").attempts, 3)

    def test_a_real_encrypted_push_reaches_the_device_and_decrypts_to_the_reminder(self):
        """Nothing mocked but the network call: VAPID signing + RFC 8291 encryption as a push service sees it."""
        private = ec.generate_private_key(ec.SECP256R1())
        public = private.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        secret = os.urandom(16)
        PushSubscription.objects.create(user=self.student, endpoint="https://fcm.googleapis.com/fcm/send/s1",
                                        p256dh=_b64(public), auth=_b64(secret))
        response = mock.Mock(status_code=201, text="")
        with mock.patch("pywebpush.requests.post", return_value=response) as post:
            run_tick()
        post.assert_called_once()
        headers = {k.lower(): v for k, v in post.call_args.kwargs["headers"].items()}
        self.assertTrue(headers["authorization"].startswith("vapid t="))
        self.assertEqual(headers["urgency"], "high")
        self.assertGreater(int(headers["ttl"]), 60)
        plain = http_ece.decrypt(post.call_args.kwargs["data"], private_key=private, auth_secret=secret,
                                 version="aes128gcm")
        message = json.loads(plain)
        self.assertEqual(message["url"], "/learn/online")
        self.assertIn("أونلاين", message["title"])


class AccessTests(_Online):
    def session(self, minutes=30):
        start = timezone.now() + dt.timedelta(minutes=minutes)
        return SessionInstance.objects.create(environment=self.env_a, group=self.group, scheduled_at=start,
                                              ends_at=start + dt.timedelta(hours=1))

    def test_members_get_the_group_link_an_hour_before_and_outsiders_never(self):
        Schedule.objects.all().delete()
        s = self.session()
        rows = self.as_student(self.student, "get", "/api/v1/student/sessions/").json()
        self.assertEqual([(r["id"], r["can_join"]) for r in rows["results"]], [(s.pk, True)])
        self.assertNotIn("teams.microsoft", json.dumps(rows))
        r = self.as_student(self.student, "post", f"/api/v1/student/sessions/{s.pk}/join/")
        self.assertEqual(r.json()["url"], LINK)
        self.assertFalse(SessionJoin.objects.exists())  # half an hour early is not attendance
        self.assertEqual(self.as_student(self.outsider, "get", "/api/v1/student/sessions/").json(),
                         {"enabled": False, "results": []})
        self.assertEqual(
            self.as_student(self.outsider, "post", f"/api/v1/student/sessions/{s.pk}/join/").status_code, 404)

    def test_the_link_is_closed_long_before_and_after_the_lesson(self):
        for minutes in (180, -90):
            s = self.session(minutes)
            r = self.as_student(self.student, "post", f"/api/v1/student/sessions/{s.pk}/join/")
            self.assertEqual(r.status_code, 400, minutes)

    def test_leaving_the_group_ends_access_at_once(self):
        s = self.session()
        self.enr.groups.remove(self.group)
        self.assertEqual(self.as_student(self.student, "post", f"/api/v1/student/sessions/{s.pk}/join/").status_code, 404)

    def test_the_timetable_shows_coming_days_without_any_link(self):
        rows = self.as_student(self.student, "get", "/api/v1/student/sessions/").json()
        self.assertTrue(rows["enabled"] and rows["results"])
        self.assertNotIn("teams", json.dumps(rows))

    def test_guardian_sees_and_joins_only_the_childs_group(self):
        s = self.session()
        overview = self.guardian(self.enr).get(PARENT + "overview/").json()
        self.assertIn(s.pk, [r["id"] for r in overview["online"]["results"]])
        self.assertNotIn("teams.microsoft", json.dumps(overview))
        self.assertEqual(self.guardian(self.enr).post(f"{PARENT}sessions/{s.pk}/join/").json()["url"], LINK)
        self.assertEqual(self.guardian(self.outsider_enr).post(f"{PARENT}sessions/{s.pk}/join/").status_code, 404)

    def test_the_pass_works_only_while_everything_it_was_issued_for_still_holds(self):
        s = self.session()
        token = issue_pass(s, self.enr)
        anon = APIClient()
        ok = anon.post(PASS_URL, {"token": token}, format="json")
        self.assertEqual((ok.status_code, ok.json()["url"]), (200, LINK))
        for bad in (token[:-2] + "xx", issue_pass(s, self.outsider_enr), signing.dumps({"s": s.pk}, salt="x"), "abc"):
            self.assertEqual(anon.post(PASS_URL, {"token": bad}, format="json").status_code, 404, bad)
        self.enr.parent_phone = "201788888888"
        self.enr.save(update_fields=["parent_phone"])
        self.assertEqual(anon.post(PASS_URL, {"token": token}, format="json").status_code, 404)

    def test_an_expired_lesson_pass_gives_no_link(self):
        s = self.session()
        token = issue_pass(s, self.enr)
        SessionInstance.objects.filter(pk=s.pk).update(status="closed")
        body = APIClient().post(PASS_URL, {"token": token}, format="json").json()
        self.assertEqual((body["state"], body["url"]), ("ended", None))

    def test_a_bad_stored_link_is_never_handed_out(self):
        Group.objects.filter(pk=self.group.pk).update(meeting_url="https://evil.example/x")
        s = self.session()
        self.assertEqual(self.as_student(self.student, "post", f"/api/v1/student/sessions/{s.pk}/join/").status_code, 400)


@override_settings(**KEYS)
class DeviceEndpointTests(_Online):
    BODY = {"endpoint": "https://fcm.googleapis.com/fcm/send/abc", "p256dh": "p", "auth": "a"}

    def test_guardian_subscribe_test_and_unsubscribe(self):
        c = self.guardian(self.enr)
        self.assertTrue(c.get(PARENT + "push/public-key/").json()["enabled"])
        self.assertEqual(c.post(PARENT + "push/subscribe/", self.BODY, format="json").status_code, 201)
        with mock.patch("notifications.webpush._send_one", return_value=(True, False, "")):
            self.assertTrue(c.post(PARENT + "push/test/", self.BODY, format="json").json()["sent"])
        other = self.guardian(self.outsider_enr)
        other.post(PARENT + "push/unsubscribe/", self.BODY, format="json")
        self.assertEqual(GuardianPushSubscription.objects.count(), 1)
        c.post(PARENT + "push/unsubscribe/", self.BODY, format="json")
        self.assertFalse(GuardianPushSubscription.objects.exists())

    def test_guardian_cannot_point_the_server_at_an_internal_address(self):
        r = self.guardian(self.enr).post(PARENT + "push/subscribe/",
                                         {**self.BODY, "endpoint": "https://169.254.169.254/x"}, format="json")
        self.assertEqual(r.status_code, 400)

    def test_guardian_devices_are_capped(self):
        c = self.guardian(self.enr)
        for n in range(8):
            c.post(PARENT + "push/subscribe/", {**self.BODY, "endpoint": self.BODY["endpoint"] + str(n)}, format="json")
        self.assertEqual(GuardianPushSubscription.objects.count(), 5)

    def test_a_user_can_only_test_their_own_device(self):
        PushSubscription.objects.create(user=self.student, endpoint=self.BODY["endpoint"], p256dh="p", auth="a")
        with mock.patch("notifications.webpush._send_one", return_value=(True, False, "")) as send:
            theirs = self.as_student(self.outsider, "post", "/api/v1/notifications/push/test/", self.BODY).json()
            mine = self.as_student(self.student, "post", "/api/v1/notifications/push/test/", self.BODY).json()
        self.assertEqual((theirs["sent"], theirs["reason"], mine["sent"]), (False, "not_subscribed", True))
        send.assert_called_once()


class GroupSetupTests(_Online):
    def create(self, **body):
        return self.client_a.post("/api/v1/academics/groups/", {"name": "جديدة", "grade_id": self.grade.pk, **body},
                                  format="json", **self.with_env(self.env_a.id))

    def test_creating_an_online_group_with_its_timetable_in_one_step(self):
        slots = [{"weekday": d, "start_time": "19:00", "end_time": "21:00"} for d in (5, 0, 2)]
        r = self.create(meeting_url=LINK, slots=slots)
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()["meeting_url"], LINK)
        self.assertEqual(Schedule.objects.filter(group_id=r.json()["id"]).count(), 3)

    def test_bad_link_or_bad_slot_creates_nothing(self):
        before = Group.objects.count()
        self.assertEqual(self.create(meeting_url="https://evil.com/x").status_code, 400)
        self.assertEqual(self.create(slots=[{"weekday": 5, "start_time": "21:00", "end_time": "19:00"}]).status_code, 400)
        self.assertEqual(self.create(slots=[{"weekday": 5, "start_time": "19:00", "end_time": "21:00"}] * 2).status_code, 400)
        self.assertEqual(Group.objects.count(), before)

    def test_only_the_owner_reads_or_changes_the_link(self):
        url = f"/api/v1/academics/groups/{self.group.pk}/"
        self.assertEqual(self.client_b.get(url, **self.with_env(self.env_b.id)).status_code, 404)
        self.assertIn(self.as_student(self.student, "get", url).status_code, (401, 403))
        r = self.client_a.patch(url, {"meeting_url": ""}, format="json", **self.with_env(self.env_a.id))
        self.assertEqual((r.status_code, r.json()["meeting_url"]), (200, ""))
