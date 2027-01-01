"""Question pictures, copying, analysis, reminders and the Excel export."""
import io
import shutil
import tempfile
import zipfile
from datetime import timedelta
from xml.dom.minidom import parseString

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.utils import timezone

from notifications.models import Notification

from .models import Exam, ExamImage, Question
from .test_exams import T, ExamBase, questions

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64


class ToolsBase(ExamBase):
    def setUp(self):
        super().setUp()
        media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, media, True)
        override = override_settings(MEDIA_ROOT=media)
        override.enable()
        self.addCleanup(override.disable)

    def upload(self, data=PNG, name="q.png", client=None):
        with self.captureOnCommitCallbacks(execute=True):
            return (client or self.client_a).post(
                T + "images/", {"file": SimpleUploadedFile(name, data)}, format="multipart",
                **self.with_env(self.env_a.id))

    def with_picture(self, **kw):
        image_id = self.upload().json()["id"]
        paper = questions(2)
        paper[0]["image_id"] = image_id
        return self.make_exam(questions=paper, **kw), image_id

    def image_url(self, eid, qid):
        return f"/api/v1/student/exams/{eid}/questions/{qid}/image/"

    def see(self, url, client=None):
        r = (client or self.me).get(url, **self.with_env(self.env_a.id))
        if r.status_code == 200:
            b"".join(r.streaming_content)
        return r


class ImageTests(ToolsBase):
    def test_only_real_pictures_are_accepted(self):
        self.assertEqual(self.upload().status_code, 201)
        self.assertEqual(self.upload(b"<svg onload=alert(1)></svg>", "x.png").status_code, 400)
        self.assertEqual(self.upload(PNG + b"0" * (3 * 1024 * 1024)).status_code, 400)
        self.assertEqual(self.upload(client=self.me).status_code, 403)

    def test_the_stored_name_is_random_and_the_teacher_can_view_it(self):
        image_id = self.upload(name="../../evil.php").json()["id"]
        name = ExamImage.objects.get(pk=image_id).file.name
        self.assertTrue(name.startswith(f"exam-images/{self.env_a.id}/") and name.endswith(".png"), name)
        r = self.see(T + f"images/{image_id}/", client=self.client_a)
        self.assertEqual((r.status_code, r["Content-Type"], r["X-Content-Type-Options"]), (200, "image/png", "nosniff"))
        other = self.client_b.get(T + f"images/{image_id}/", **self.with_env(self.env_b.id))
        self.assertEqual(other.status_code, 404)

    def test_another_teachers_picture_cannot_be_attached(self):
        foreign = ExamImage.objects.create(environment=self.env_b, file="x.png", content_type="image/png")
        paper = questions(1)
        paper[0]["image_id"] = foreign.pk
        self.assertEqual(self.t("post", "", {"title": "x", "questions": paper}).status_code, 400)

    def test_student_sees_a_picture_only_with_its_question(self):
        eid, _ = self.with_picture(allow_back=False, shuffle_questions=False)
        q1, q2 = Question.objects.filter(exam_id=eid).order_by("order")
        self.assertEqual(self.see(self.image_url(eid, q1.pk)).status_code, 404)  # not started yet
        self.s("post", f"{eid}/start/")
        self.assertTrue(self.s("get", f"{eid}/question/0/").json()["has_image"])
        self.assertEqual(self.see(self.image_url(eid, q1.pk)).status_code, 200)
        self.assertEqual(self.see(self.image_url(eid, q2.pk)).status_code, 404)  # no picture
        self.assertEqual(self.see(self.image_url(eid, q1.pk), client=self.peer).status_code, 404)
        choice = q1.choices.first().pk
        self.s("post", f"{eid}/answer/", {"question_id": q1.pk, "choice_id": choice})
        self.assertEqual(self.see(self.image_url(eid, q1.pk)).status_code, 404)  # forward only: no going back

    def test_after_submitting_the_picture_follows_the_answer_review(self):
        for reveal, expected in ((True, 200), (False, 404)):
            eid, _ = self.with_picture(reveal_answers=reveal)
            q1 = Question.objects.get(exam_id=eid, order=0)
            self.answer_all(eid)
            self.s("post", f"{eid}/submit/")
            self.assertEqual(self.see(self.image_url(eid, q1.pk)).status_code, expected)

    def test_unused_pictures_are_removed_but_shared_ones_stay(self):
        eid, image_id = self.with_picture()
        copy_id = self.t("post", f"{eid}/duplicate/").json()["id"]
        storage, name = ExamImage.objects.get(pk=image_id).file.storage, ExamImage.objects.get(pk=image_id).file.name
        self.assertEqual(self.t("delete", f"{eid}/").status_code, 204)
        self.assertTrue(ExamImage.objects.filter(pk=image_id).exists())  # the copy still shows it
        self.assertEqual(self.t("delete", f"{copy_id}/").status_code, 204)
        self.assertFalse(ExamImage.objects.filter(pk=image_id).exists())
        self.assertFalse(storage.exists(name))

    def test_old_unsaved_uploads_are_cleared_on_the_next_upload(self):
        stale = self.upload().json()["id"]
        ExamImage.objects.filter(pk=stale).update(created_at=timezone.now() - timedelta(days=2))
        fresh = self.upload().json()["id"]
        self.assertEqual(list(ExamImage.objects.values_list("pk", flat=True)), [fresh])


class DuplicateTests(ToolsBase):
    def test_the_copy_is_a_draft_with_the_same_paper_and_no_audience(self):
        eid, image_id = self.with_picture(duration_minutes=33, opens_at=timezone.now().isoformat())
        r = self.t("post", f"{eid}/duplicate/")
        self.assertEqual(r.status_code, 201, r.content)
        copy, original = r.json(), self.t("get", f"{eid}/").json()
        self.assertEqual(copy["title"], "نسخة من امتحان")
        self.assertEqual((copy["published_at"], copy["opens_at"], copy["closes_at"], copy["group_ids"], copy["attempt_count"]),
                         (None, None, None, [], 0))
        self.assertEqual(copy["duration_minutes"], 33)

        def paper(e):
            return [(q["text"], q["points"], q["image_id"], [(c["text"], c["is_correct"]) for c in q["choices"]])
                    for q in e["questions"]]
        self.assertEqual(paper(copy), paper(original))
        self.assertEqual(copy["questions"][0]["image_id"], image_id)

    def test_only_the_owner_may_copy(self):
        eid = self.make_exam()
        self.assertEqual(self.t("post", f"{eid}/duplicate/", client=self.me).status_code, 403)
        own = self.client_b.post(T + f"{eid}/duplicate/", **self.with_env(self.env_b.id))
        self.assertEqual(own.status_code, 404)


class AnalysisTests(ToolsBase):
    def test_counts_each_student_once_by_the_best_sitting(self):
        eid = self.make_exam(group_ids=[self.g1.id, self.g2.id])
        self.answer_all(eid, correct=False)
        self.s("post", f"{eid}/submit/")
        self.assertEqual(self.t("post", f"{eid}/reopen/", {"enrollment_id": self.e1.id}).status_code, 200)
        st = self.s("post", f"{eid}/start/", {"retake": True}).json()
        for i in range(st["total"]):
            q = self.s("get", f"{eid}/question/{i}/").json()
            right = Question.objects.get(pk=q["question_id"]).choices.get(is_correct=True).pk
            self.s("post", f"{eid}/answer/", {"question_id": q["question_id"], "choice_id": right})
        self.s("post", f"{eid}/submit/")
        st = self.s("post", f"{eid}/start/", client=self.peer).json()  # the peer submits an empty paper
        self.assertTrue(st["total"])
        self.s("post", f"{eid}/submit/", client=self.peer)

        data = self.t("get", f"{eid}/analysis/").json()
        self.assertEqual(data["students"], 2)
        for q in data["questions"]:
            self.assertEqual((q["correct"], q["skipped"], q["correct_percent"]), (1, 1, 50.0))
            self.assertEqual([c["count"] for c in q["choices"]], [1, 0, 0])

    def test_no_sittings(self):
        data = self.t("get", f"{self.make_exam()}/analysis/").json()
        self.assertEqual((data["students"], data["questions"][0]["correct_percent"]), (0, None))
        self.assertEqual(self.t("get", "999999/analysis/").status_code, 404)


class RemindTests(ToolsBase):
    def reminders(self):
        return Notification.objects.filter(title="تذكير: امتحان لم تبدأه")

    def test_only_those_who_have_not_started_and_not_twice_in_a_row(self):
        eid = self.make_exam(group_ids=[self.g1.id, self.g2.id])
        self.s("post", f"{eid}/start/")
        r = self.t("post", f"{eid}/remind/")
        self.assertEqual((r.status_code, r.json()["notified"]), (200, 1), r.content)
        self.assertEqual(list(self.reminders().values_list("enrollment_id", flat=True)), [self.e2.id])
        again = self.t("post", f"{eid}/remind/")
        self.assertEqual((again.status_code, again.json()["code"]), (409, "reminded_recently"))
        Exam.objects.filter(pk=eid).update(reminded_at=timezone.now() - timedelta(hours=7))
        self.assertEqual(self.t("post", f"{eid}/remind/").status_code, 200)

    def test_the_log_keeps_the_publish_row_and_the_reminder_row(self):
        eid = self.make_exam()
        self.t("post", f"{eid}/remind/")
        r = self.client_a.get("/api/v1/notifications/", **self.with_env(self.env_a.id))
        rows = r.json()["results"] if isinstance(r.json(), dict) else r.json()
        self.assertEqual(len([n for n in rows if n["type"] == "new_exam"]), 2, rows)

    def test_guardian_message_says_not_started(self):
        from notifications.outbox import _notification_text

        eid = self.make_exam()
        self.t("post", f"{eid}/remind/")
        title, body = _notification_text(self.reminders().get(), "أحمد")
        self.assertIn("تذكير", title)
        self.assertIn("لم يبدأ أحمد", body)

    def test_refused_when_not_open_or_nobody_is_waiting(self):
        draft = self.make_exam(publish=False)
        self.assertEqual(self.t("post", f"{draft}/remind/").status_code, 400)
        later = self.make_exam(opens_at=(timezone.now() + timedelta(days=1)).isoformat())
        self.assertEqual(self.t("post", f"{later}/remind/").status_code, 400)
        eid = self.make_exam()
        self.s("post", f"{eid}/start/")
        self.assertEqual(self.t("post", f"{eid}/remind/").status_code, 400)
        self.assertFalse(self.reminders().exists())

    def test_results_say_how_many_have_not_started(self):
        eid = self.make_exam(group_ids=[self.g1.id, self.g2.id])
        self.s("post", f"{eid}/start/")
        data = self.t("get", f"{eid}/results/").json()
        self.assertEqual((data["not_started"], data["is_open"], data["reminded_at"]), (1, True, None))


class ExportTests(ToolsBase):
    def test_a_real_workbook_with_names_kept_as_text(self):
        type(self.e1).objects.filter(pk=self.e1.pk).update(student_name='=HYPERLINK("http://x","y") & <b>\x01')
        eid = self.make_exam(group_ids=[self.g1.id, self.g2.id])
        self.answer_all(eid)
        self.s("post", f"{eid}/submit/")
        r = self.t("get", f"{eid}/export/")
        self.assertEqual(r.status_code, 200)
        self.assertIn("attachment", r["Content-Disposition"])
        with zipfile.ZipFile(io.BytesIO(r.content)) as z:
            for name in z.namelist():
                parseString(z.read(name))  # every part is well-formed XML
            students, analysis = z.read("xl/worksheets/sheet1.xml").decode(), z.read("xl/worksheets/sheet2.xml").decode()
        self.assertIn("=HYPERLINK", students)
        self.assertNotIn("<f>", students)
        self.assertIn("سلّم", students)
        self.assertIn("لم يبدأ", students)
        self.assertIn("سؤال 0", analysis)

    def test_owner_only(self):
        eid = self.make_exam()
        self.assertEqual(self.t("get", f"{eid}/export/", client=self.me).status_code, 403)
