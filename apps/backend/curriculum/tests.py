from academics.models import Grade
from accounts.testing import make_enrollment
from content.models import ContentItem
from environments.tenancy_testing import TenantTestCase
from learning.models import Answer, Attempt, Exam
from studentarea.models import Quiz, QuizAttempt
from django.utils import timezone

API = "/api/v1/curriculum/"


class CurriculumTests(TenantTestCase):
    def setUp(self):
        super().setUp()
        self.grade = Grade.objects.create(environment=self.env_a, name="أول", fee_amount=1)
        self.student = self.make_student_in(self.env_a, "201014400001", name="أحمد")
        self.enr = make_enrollment(self.env_a, self.student, self.grade)

    def call(self, method, url, body=None, client=None, env=None):
        return getattr(client or self.client_a, method)(
            API + url, body or {}, format="json", **self.with_env((env or self.env_a).id))

    def topic(self, name="الجبر", **extra):
        r = self.call("post", "topics/", {"name": name, "grade_id": self.grade.id, **extra})
        self.assertEqual(r.status_code, 201, r.content)
        return r.json()["id"]

    def exam_body(self, *texts):
        return {"title": "امتحان", "enrollment_ids": [self.enr.id], "questions": [
            {"text": t, "choices": [{"text": "صح", "is_correct": True}, {"text": "غلط"}]} for t in texts]}

    def make_exam(self, *texts):
        r = self.client_a.post("/api/v1/exams/", self.exam_body(*texts), format="json", **self.with_env(self.env_a.id))
        self.assertEqual(r.status_code, 201, r.content)
        return Exam.objects.latest("id")

    def map_all(self, exam, topic_id):
        return self.call("put", f"exams/{exam.pk}/topics/", {"questions": [
            {"question_id": q.pk, "topic_ids": [topic_id]} for q in exam.questions.all()]})

    def test_names_are_unique_and_concepts_are_one_level(self):
        topic = self.topic()
        dup = self.call("post", "topics/", {"name": "الجبر", "grade_id": self.grade.id})
        self.assertEqual(dup.status_code, 400)
        concept = self.topic("التحليل", parent_id=topic)
        deeper = self.call("post", "topics/", {"name": "x", "parent_id": concept})
        self.assertEqual(deeper.status_code, 400)

    def test_another_teacher_cannot_use_or_see_my_topics(self):
        topic = self.topic()
        r = self.call("delete", f"topics/{topic}/", client=self.client_b, env=self.env_b)
        self.assertEqual(r.status_code, 404)
        r = self.call("get", f"students/{self.enr.pk}/mastery/", client=self.client_b, env=self.env_b)
        self.assertEqual(r.status_code, 404)

    def test_mapping_survives_editing_an_unanswered_exam(self):
        topic = self.topic()
        exam = self.make_exam("س1", "س2")
        self.assertEqual(self.map_all(exam, topic).status_code, 200)
        r = self.client_a.put(f"/api/v1/exams/{exam.pk}/", self.exam_body("س1", "جديد"), format="json",
                              **self.with_env(self.env_a.id))
        self.assertEqual(r.status_code, 200, r.content)
        rows = self.call("get", f"exams/{exam.pk}/topics/").json()["questions"]
        self.assertEqual([len(q["topics"]) for q in rows], [1, 0])

    def test_mastery_from_exam_and_quiz_answers(self):
        topic, untouched = self.topic(), self.topic("الهندسة")
        exam = self.make_exam("س1", "س2")
        self.map_all(exam, topic)
        q1 = exam.questions.first()
        attempt = Attempt.objects.create(exam=exam, enrollment=self.enr, deadline_at=timezone.now(),
                                         submitted_at=timezone.now())
        Answer.objects.create(attempt=attempt, question=q1, choice=q1.choices.get(is_correct=True))
        item = ContentItem.objects.create(environment=self.env_a, title="درس")
        self.call("put", f"content/{item.pk}/topics/", {"topics": [{"topic_id": topic}]})
        quiz = Quiz.objects.create(environment=self.env_a, enrollment=self.enr, content=item,
                                   questions=[{"q": "a", "options": ["x", "y"], "answer_index": 0}])
        QuizAttempt.objects.create(environment=self.env_a, quiz=quiz, answers=[0], score=1, total=1)
        rows = {t["topic_id"]: t for t in self.call("get", f"students/{self.enr.pk}/mastery/").json()["topics"]}
        self.assertEqual((rows[topic]["correct"], rows[topic]["answered"], rows[topic]["precision"]), (2, 3, "lesson"))
        self.assertIsNone(rows[untouched]["percent"])
