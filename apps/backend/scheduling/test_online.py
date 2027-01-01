from datetime import timedelta

from django.core.exceptions import ValidationError
from django.utils import timezone

from academics.models import Grade, Group
from accounts.testing import make_enrollment
from environments.tenancy_testing import TenantTestCase
from rest_framework.test import APIClient

from .meeting import validate_meeting_url
from .models import AttendanceRecord, Schedule, SessionInstance
from .services import generate_planned_sessions

LINK = "https://us02web.zoom.us/j/123456789?pwd=abc"
S = "/api/v1/scheduling/"
ST = "/api/v1/student/sessions/"


class OnlineBase(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.grade = Grade.objects.create(environment=self.env_a, name="أول", fee_amount=1)
        self.group = Group.objects.create(environment=self.env_a, grade=self.grade, name="G1")
        self.other = Group.objects.create(environment=self.env_a, grade=self.grade, name="G2")
        self.student, self.enr = self.member("201014400001", self.group)
        _, self.absent = self.member("201014400002", self.group)
        self.outsider, _ = self.member("201014400003", self.other)

    def member(self, phone, group):
        student = self.make_student_in(self.env_a, phone, name=phone)
        enr = make_enrollment(self.env_a, student, self.grade)
        enr.groups.add(group)
        return student, enr

    def session(self, open_=True, **extra):
        s = SessionInstance.objects.create(
            environment=self.env_a, group=self.group, scheduled_at=timezone.now(), meeting_url=LINK, **extra)
        if open_:
            s.open()
        return s

    def as_student(self, student, method, url):
        client = APIClient()
        client.force_authenticate(student)
        return getattr(client, method)(url, **self.with_env(self.env_a.id))

    def as_teacher(self, method, url, body=None):
        return getattr(self.client_a, method)(S + url, body or {}, format="json", **self.with_env(self.env_a.id))


class OnlineSessionTests(OnlineBase):
    def test_only_known_meeting_hosts(self):
        for good in (LINK, "https://meet.google.com/abc-defg-hij", "https://teams.microsoft.com/l/x"):
            validate_meeting_url(good)
        for bad in ("http://zoom.us/j/1", "https://zoom.us.evil.com/j", "https://evil.com/zoom.us",
                    "https://zoom.us@evil.com/j", "https://evil.com\\@zoom.us/j", "javascript:alert(1)",
                    "https://zoom.us:8443/j", "https://zoom.us/j 1"):
            with self.assertRaises(ValidationError, msg=bad):
                validate_meeting_url(bad)
        r = self.as_teacher("post", "sessions/", {
            "group_id": self.group.id, "scheduled_at": timezone.now().isoformat(), "meeting_url": "https://evil.com"})
        self.assertEqual(r.status_code, 400)

    def test_list_hides_the_link_and_join_needs_an_open_session(self):
        planned = self.session(open_=False)
        SessionInstance.objects.filter(pk=planned.pk).update(scheduled_at=timezone.now() + timedelta(hours=3))
        planned.refresh_from_db()
        rows = self.as_student(self.student, "get", ST).json()["results"]
        self.assertEqual([r["id"] for r in rows], [planned.pk])
        self.assertNotIn("meeting_url", rows[0])
        self.assertEqual(self.as_student(self.student, "post", f"{ST}{planned.pk}/join/").status_code, 400)
        planned.open()
        r = self.as_student(self.student, "post", f"{ST}{planned.pk}/join/")
        self.assertEqual(r.json()["url"], LINK)
        self.assertFalse(AttendanceRecord.objects.exists())

    def test_another_group_cannot_see_or_join(self):
        s = self.session()
        self.assertEqual(self.as_student(self.outsider, "get", ST).json()["results"], [])
        self.assertEqual(self.as_student(self.outsider, "post", f"{ST}{s.pk}/join/").status_code, 404)

    def test_teacher_confirms_joined_students(self):
        s = self.session()
        self.as_student(self.student, "post", f"{ST}{s.pk}/join/")
        roster = self.as_teacher("get", f"sessions/{s.pk}/roster/").json()["students"]
        self.assertEqual(sorted(bool(r["joined_at"]) for r in roster), [False, True])
        self.assertEqual(self.as_teacher("post", f"sessions/{s.pk}/attendance-from-joins/").json(), {"marked": 1})
        self.assertEqual(AttendanceRecord.objects.get().enrollment, self.enr)

    def test_closing_never_records_a_joined_student_absent(self):
        s = self.session()
        self.as_student(self.student, "post", f"{ST}{s.pk}/join/")
        s.close()
        self.assertEqual(list(AttendanceRecord.objects.values_list("enrollment_id", "status")),
                         [(self.absent.pk, "absent")])

    def test_link_can_be_fixed_while_open_but_time_cannot(self):
        s = self.session()
        new = "https://meet.google.com/abc-defg-hij"
        self.assertEqual(self.as_teacher("patch", f"sessions/{s.pk}/", {"meeting_url": new}).status_code, 200)
        later = (timezone.now() + timedelta(days=1)).isoformat()
        self.assertEqual(self.as_teacher("patch", f"sessions/{s.pk}/", {"scheduled_at": later}).status_code, 400)

    def test_generated_sessions_inherit_the_schedule_link(self):
        tomorrow = timezone.localdate() + timedelta(days=1)
        Schedule.objects.create(environment=self.env_a, group=self.group, weekday=tomorrow.weekday(),
                                start_time="18:00", meeting_url=LINK)
        self.assertEqual(generate_planned_sessions(self.env_a, 1)[0].meeting_url, LINK)


class TeacherOnlineHubTests(OnlineBase):
    """The teacher's online page: rooms, the week's lessons and who joined."""

    def hub(self):
        r = self.as_teacher("get", "online/")
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()

    def test_rooms_show_every_group_with_its_link_times_and_size(self):
        Group.objects.filter(pk=self.group.pk).update(meeting_url=LINK)
        tomorrow = timezone.localdate() + timedelta(days=1)
        Schedule.objects.create(environment=self.env_a, group=self.group, weekday=tomorrow.weekday(),
                                start_time="19:00", end_time="20:00")
        data = self.hub()
        rooms = {r["name"]: r for r in data["rooms"]}
        self.assertEqual((rooms["G1"]["meeting_url"], rooms["G1"]["members"], len(rooms["G1"]["slots"])), (LINK, 2, 1))
        self.assertEqual((rooms["G2"]["meeting_url"], rooms["G2"]["members"], rooms["G2"]["slots"]), ("", 1, []))
        [lesson] = data["lessons"]
        self.assertEqual((lesson["id"], lesson["state"], lesson["url"], lesson["grade"]), (None, "upcoming", LINK, "أول"))

    def test_a_running_lesson_lists_who_joined(self):
        s = self.session()
        self.assertEqual(self.as_student(self.student, "post", f"{ST}{s.pk}/join/").status_code, 200)
        [lesson] = self.hub()["lessons"]
        self.assertEqual((lesson["id"], lesson["state"], lesson["members"]), (s.pk, "live", 2))
        self.assertEqual(lesson["joined"], [self.enr.display_name])

    def test_states_and_in_person_lessons_left_out(self):
        now = timezone.now()
        soon = SessionInstance.objects.create(environment=self.env_a, group=self.group, meeting_url=LINK,
                                              scheduled_at=now + timedelta(minutes=30))
        SessionInstance.objects.create(environment=self.env_a, group=self.other, scheduled_at=now)  # in person
        closed = self.session()
        closed.close()
        states = {x["id"]: x["state"] for x in self.hub()["lessons"]}
        self.assertEqual(states.get(soon.pk), "soon")
        self.assertEqual(states.get(closed.pk), "done")
        self.assertEqual(len(states), 2)

    def test_an_instant_lesson_is_live_once_opened(self):
        Group.objects.filter(pk=self.group.pk).update(meeting_url=LINK)
        made = self.as_teacher("post", "sessions/", {
            "group_id": self.group.id, "scheduled_at": timezone.now().isoformat(),
            "ends_at": (timezone.now() + timedelta(hours=1)).isoformat()})
        self.assertEqual(made.status_code, 201, made.content)
        self.as_teacher("post", f"sessions/{made.json()['id']}/open/")
        [lesson] = self.hub()["lessons"]
        self.assertEqual((lesson["state"], lesson["url"]), ("live", LINK))

    def test_only_the_owner_sees_it(self):
        self.assertEqual(self.as_student(self.student, "get", S + "online/").status_code, 403)
        other = self.client_b.get(S + "online/", **self.with_env(self.env_a.id))
        self.assertEqual(other.status_code, 403)
        mine = self.client_b.get(S + "online/", **self.with_env(self.env_b.id)).json()
        self.assertEqual((mine["rooms"], mine["lessons"]), ([], []))
