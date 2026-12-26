"""Availability history, watch sessions, and the publish rule."""
import uuid

from academics.models import Grade, Group
from accounts.testing import make_enrollment
from environments.tenancy_testing import TenantTestCase

from . import availability
from .models import ContentAvailability, ContentItem, VideoProgress, WatchSession
from .video_views import _record

C = "/api/v1/content/"


class HistoryTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.grade = Grade.objects.create(environment=self.env_a, name="أول", fee_amount=1)
        self.group = Group.objects.create(environment=self.env_a, grade=self.grade, name="G1")
        self.student = self.make_student_in(self.env_a, "201014400001", name="أحمد")
        self.enr = make_enrollment(self.env_a, self.student, self.grade)

    def call(self, method, url, body=None):
        with self.captureOnCommitCallbacks(execute=True):
            return getattr(self.client_a, method)(url, body or {}, format="json", **self.with_env(self.env_a.id))

    def video(self, publish=True, **targets):
        body = {"title": "درس", "video_provider": "youtube", "video_ref": "dQw4w9WgXcQ", **targets}
        pk = self.call("post", C, body).json()["id"]
        if publish:
            self.assertEqual(self.call("post", f"{C}{pk}/publish/").status_code, 200)
        return ContentItem.objects.get(pk=pk)

    def windows(self):
        return list(ContentAvailability.objects.order_by("id").values_list("available_until", flat=True))

    def test_publish_needs_a_video(self):
        pk = self.call("post", C, {"title": "x", "grade_ids": [self.grade.id]}).json()["id"]
        self.assertEqual(self.call("post", f"{C}{pk}/publish/").status_code, 400)

    def test_window_follows_group_membership_and_activation(self):
        self.video(group_ids=[self.group.id])
        self.assertEqual(self.windows(), [])
        with self.captureOnCommitCallbacks(execute=True):
            self.enr.groups.add(self.group)
        self.assertEqual(self.windows(), [None])
        for active in (False, True):
            with self.captureOnCommitCallbacks(execute=True):
                self.enr.is_active = active
                self.enr.save()
        self.assertEqual([w is None for w in self.windows()], [False, True])

    def test_retargeting_that_keeps_the_student_keeps_one_window(self):
        item = self.video(grade_ids=[self.grade.id])
        self.call("patch", f"{C}{item.pk}/", {"grade_ids": [], "enrollment_ids": [self.enr.id]})
        self.assertEqual(self.windows(), [None])

    def test_deleting_group_or_video_closes_but_keeps_history(self):
        with self.captureOnCommitCallbacks(execute=True):
            self.enr.groups.add(self.group)
        item = self.video(group_ids=[self.group.id])
        with self.captureOnCommitCallbacks(execute=True):
            self.group.delete()
        self.assertIsNotNone(self.windows()[0])
        other = self.video(grade_ids=[self.grade.id])
        self.call("delete", f"{C}{other.pk}/")
        self.assertEqual(ContentAvailability.objects.filter(available_until__isnull=True).count(), 0)
        self.assertEqual(ContentAvailability.objects.filter(item_ref=other.pk).count(), 1)
        self.assertIsNotNone(item.pk)

    def test_backfill_is_marked_estimated_and_repeatable(self):
        self.video(grade_ids=[self.grade.id])
        ContentAvailability.objects.all().delete()
        self.assertEqual(availability.backfill(), 1)
        self.assertEqual(availability.backfill(), 0)
        self.assertTrue(ContentAvailability.objects.get().estimated)

    def test_watched_time_differs_from_furthest_point(self):
        item = self.video(grade_ids=[self.grade.id])
        key = uuid.uuid4()
        base = {"duration_seconds": 600, "session_id": key}
        _record(item, self.enr, {**base, "position_seconds": 10, "ranges": [[0, 10]]})
        row = _record(item, self.enr, {**base, "position_seconds": 600, "ranges": [[590, 600], [5, 30]]})
        self.assertEqual((row.percent, row.watched_percent), (100, 7))
        self.assertEqual(WatchSession.objects.get().watched_seconds, 40)

    def test_replacing_the_video_resets_progress_and_ignores_stale_reports(self):
        item = self.video(grade_ids=[self.grade.id])
        old = item.media_version
        _record(item, self.enr, {"position_seconds": 600, "duration_seconds": 600, "ranges": [[0, 600]]})
        self.call("patch", f"{C}{item.pk}/", {"video_provider": "youtube", "video_ref": "aaaaaaaaaaa"})
        self.assertEqual(VideoProgress.objects.get().percent, 0)
        item.refresh_from_db()
        row = _record(item, self.enr, {"position_seconds": 300, "duration_seconds": 600,
                                        "ranges": [[0, 300]], "media_version": old})
        self.assertEqual(row.watched_percent, 0)

    def test_history_endpoint_is_tenant_scoped(self):
        self.video(grade_ids=[self.grade.id])
        url = f"{C}students/{self.enr.pk}/history/"
        self.assertEqual(len(self.call("get", url).json()["availability"]), 1)
        r = self.client_b.get(url, **self.with_env(self.env_b.id))
        self.assertEqual(r.status_code, 404)
