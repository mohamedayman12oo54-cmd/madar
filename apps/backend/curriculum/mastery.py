"""Per-topic mastery of ONE student, computed from stored answers (never stored itself).

Exams are mapped per question (`precision: "question"`). AI quizzes are mapped through their lesson, so a
lesson covering several topics counts each answer towards all of them (`precision: "lesson"`).
"""
from collections import defaultdict

from django.utils import timezone

from content.models import ContentItem, VideoProgress
from learning.models import Answer, Attempt, Exam
from studentarea.models import QuizAttempt

from .models import ContentTopic, QuestionTopic, Topic


def _answers(enrollment):
    """Yields (topic_id, correct, when, precision)."""
    latest = {}  # exam_id -> latest FINISHED sitting: what the student knows now
    for a in Attempt.objects.filter(enrollment=enrollment, submitted_at__isnull=False).order_by("number"):
        latest[a.exam_id] = a
    chosen = {(r.attempt_id, r.question_id): bool(r.choice and r.choice.is_correct)
              for r in Answer.objects.filter(attempt__in=latest.values()).select_related("choice")}
    by_exam = defaultdict(list)
    for link in QuestionTopic.objects.filter(approved=True, question__exam_id__in=list(latest)) \
            .select_related("question"):
        by_exam[link.question.exam_id].append(link)
    for exam_id, links in by_exam.items():
        attempt = latest[exam_id]
        for link in links:  # an unanswered question counts as wrong, as it does in the score
            yield link.topic_id, chosen.get((attempt.pk, link.question_id), False), attempt.submitted_at, "question"

    lesson_topics = defaultdict(list)
    for item_id, topic_id in ContentTopic.objects.filter(
            approved=True, topic__environment_id=enrollment.environment_id).values_list("item_id", "topic_id"):
        lesson_topics[item_id].append(topic_id)
    for attempt in QuizAttempt.objects.filter(quiz__enrollment=enrollment).select_related("quiz"):
        topics = lesson_topics.get(attempt.quiz.content_id, ())
        for question, answer in zip(attempt.quiz.questions, attempt.answers):
            for topic_id in topics:
                yield topic_id, answer == question["answer_index"], attempt.submitted_at, "lesson"


def _percent(pair):
    return round(pair[0] * 100 / pair[1]) if pair[1] else None


def student_mastery(enrollment):
    total, monthly, precision, last = defaultdict(lambda: [0, 0]), defaultdict(lambda: [0, 0]), {}, {}
    for topic_id, correct, when, kind in _answers(enrollment):
        month = timezone.localtime(when).strftime("%Y-%m")
        for bucket in (total[topic_id], monthly[topic_id, month]):
            bucket[0] += correct
            bucket[1] += 1
        precision[topic_id] = "lesson" if "lesson" in (kind, precision.get(topic_id)) else kind
        last[topic_id] = max(when, last.get(topic_id, when))

    videos = {i.pk: i for i in ContentItem.visible_to(enrollment).filter(kind=ContentItem.Kind.VIDEO)}
    watched = dict(VideoProgress.objects.filter(enrollment=enrollment).values_list("item_id", "watched_percent"))
    taken = set(Attempt.objects.filter(enrollment=enrollment).values_list("exam_id", flat=True))
    open_exams = set(Exam.visible_to(enrollment).exclude(pk__in=taken)
                     .exclude(closes_at__lt=timezone.now()).values_list("pk", flat=True))
    topic_videos, topic_exams = defaultdict(list), defaultdict(set)
    for link in ContentTopic.objects.filter(approved=True, item_id__in=list(videos)):
        item = videos[link.item_id]
        topic_videos[link.topic_id].append({
            "item_id": item.pk, "title": item.title, "start_seconds": link.start_seconds,
            "watched_percent": watched.get(item.pk, 0) if item.tracking == "full" else None,
        })
    for topic_id, exam_id in QuestionTopic.objects.filter(approved=True, question__exam_id__in=list(open_exams)) \
            .values_list("topic_id", "question__exam_id"):
        topic_exams[topic_id].add(exam_id)

    rows = []
    for t in Topic.objects.filter(environment_id=enrollment.environment_id, grade_id=enrollment.grade_id):
        rows.append({
            "topic_id": t.pk, "parent_id": t.parent_id, "name": t.name,
            "percent": _percent(total[t.pk]) if t.pk in total else None,  # None = no evidence yet, not zero
            "correct": total[t.pk][0] if t.pk in total else 0,
            "answered": total[t.pk][1] if t.pk in total else 0,
            "precision": precision.get(t.pk), "last_activity": last.get(t.pk),
            "history": [{"month": m, "percent": _percent(v)}
                        for (tid, m), v in sorted(monthly.items()) if tid == t.pk],
            "videos": topic_videos.get(t.pk, []), "untaken_exam_ids": sorted(topic_exams.get(t.pk, ())),
        })
    return rows
