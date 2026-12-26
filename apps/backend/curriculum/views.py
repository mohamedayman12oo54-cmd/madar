"""Teacher-only: manage topics, map lessons and exam questions, read a student's mastery."""
from django.db import IntegrityError, transaction
from rest_framework import generics, serializers, status
from rest_framework.response import Response
from rest_framework.views import APIView

from academics.models import Enrollment, Grade
from accounts.permissions import IsTeacher
from content.models import ContentItem
from environments.tenancy import IsEnvironmentMember
from learning.models import Exam

from .mastery import student_mastery
from .models import ContentTopic, QuestionTopic, Topic

IS_ENV_OWNER = [IsTeacher, IsEnvironmentMember.for_role("owner")]
DUPLICATE = {"name": "هذا الاسم موجود بالفعل."}


class TeacherView(APIView):
    permission_classes = IS_ENV_OWNER

    def own(self, model, pk):
        return generics.get_object_or_404(model.objects.filter(environment=self.request.environment), pk=pk)

    def topics(self, ids):
        rows = list(Topic.objects.filter(environment=self.request.environment, pk__in=ids))
        if len(rows) != len(set(ids)):
            raise serializers.ValidationError({"topic_id": "موضوع غير موجود."})
        return rows


def _topic(t):
    return {"id": t.pk, "grade_id": t.grade_id, "parent_id": t.parent_id, "name": t.name, "order": t.order}


class TopicIn(serializers.Serializer):
    name = serializers.CharField(max_length=150)
    grade_id = serializers.IntegerField(required=False)
    parent_id = serializers.IntegerField(required=False, allow_null=True)
    order = serializers.IntegerField(required=False, min_value=0, max_value=100000)


class TopicListView(TeacherView):
    def get(self, request):
        qs = Topic.objects.filter(environment=request.environment)
        grade_id = request.query_params.get("grade_id", "")
        if grade_id.isdecimal():
            qs = qs.filter(grade_id=int(grade_id[:18]))
        return Response({"results": [_topic(t) for t in qs]})

    def post(self, request):
        ser = TopicIn(data=request.data)
        ser.is_valid(raise_exception=True)
        v = ser.validated_data
        parent = self.own(Topic, v["parent_id"]) if v.get("parent_id") else None
        if parent and parent.parent_id:
            raise serializers.ValidationError({"parent_id": "المفهوم لا يحتوي على مفاهيم فرعية."})
        if not parent and "grade_id" not in v:
            raise serializers.ValidationError({"grade_id": "هذا الحقل مطلوب."})
        grade_id = parent.grade_id if parent else self.own(Grade, v["grade_id"]).pk
        try:
            with transaction.atomic():
                topic = Topic.objects.create(environment=request.environment, grade_id=grade_id, parent=parent,
                                             name=v["name"], order=v.get("order", 0))
        except IntegrityError:
            raise serializers.ValidationError(DUPLICATE)
        return Response(_topic(topic), status=status.HTTP_201_CREATED)


class TopicDetailView(TeacherView):
    def patch(self, request, pk):
        topic = self.own(Topic, pk)
        ser = TopicIn(data=request.data, partial=True)
        ser.is_valid(raise_exception=True)
        for field in ("name", "order"):
            if field in ser.validated_data:
                setattr(topic, field, ser.validated_data[field])
        try:
            with transaction.atomic():
                topic.save()
        except IntegrityError:
            raise serializers.ValidationError(DUPLICATE)
        return Response(_topic(topic))

    def delete(self, request, pk):
        self.own(Topic, pk).delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class LinkIn(serializers.Serializer):
    topic_id = serializers.IntegerField()
    start_seconds = serializers.IntegerField(required=False, allow_null=True, min_value=0, max_value=86400)
    end_seconds = serializers.IntegerField(required=False, allow_null=True, min_value=0, max_value=86400)


class ContentTopicsIn(serializers.Serializer):
    topics = LinkIn(many=True, max_length=50)


class ContentTopicsView(TeacherView):
    """GET lists (suggestions included); PUT replaces, and what the teacher saves is approved."""

    def get(self, request, pk):
        item = self.own(ContentItem, pk)
        return Response({"topics": [{
            "topic_id": l.topic_id, "start_seconds": l.start_seconds, "end_seconds": l.end_seconds,
            "approved": l.approved,
        } for l in ContentTopic.objects.filter(item=item).order_by("topic_id")]})

    @transaction.atomic
    def put(self, request, pk):
        item = self.own(ContentItem, pk)
        ser = ContentTopicsIn(data=request.data)
        ser.is_valid(raise_exception=True)
        links = {l["topic_id"]: l for l in ser.validated_data["topics"]}
        self.topics(list(links))
        ContentTopic.objects.filter(item=item).delete()
        ContentTopic.objects.bulk_create([ContentTopic(item=item, **l) for l in links.values()])
        return self.get(request, pk)


class QuestionIn(serializers.Serializer):
    question_id = serializers.IntegerField()
    topic_ids = serializers.ListField(child=serializers.IntegerField(), max_length=10)


class ExamTopicsIn(serializers.Serializer):
    questions = QuestionIn(many=True, max_length=100)


class ExamTopicsView(TeacherView):
    """Mapping is separate from the exam, so it stays editable after students have sat it."""

    def get(self, request, pk):
        exam = self.own(Exam, pk)
        links = {}
        for l in QuestionTopic.objects.filter(question__exam=exam).order_by("topic_id"):
            links.setdefault(l.question_id, []).append({"topic_id": l.topic_id, "approved": l.approved})
        return Response({"questions": [{"question_id": q.pk, "text": q.text, "topics": links.get(q.pk, [])}
                                       for q in exam.questions.all()]})

    @transaction.atomic
    def put(self, request, pk):
        exam = self.own(Exam, pk)
        ser = ExamTopicsIn(data=request.data)
        ser.is_valid(raise_exception=True)
        rows = {q["question_id"]: q["topic_ids"] for q in ser.validated_data["questions"]}
        if set(rows) - set(exam.questions.values_list("pk", flat=True)):
            raise serializers.ValidationError({"question_id": "سؤال غير موجود في هذا الامتحان."})
        self.topics([t for ids in rows.values() for t in ids])
        QuestionTopic.objects.filter(question_id__in=list(rows)).delete()
        QuestionTopic.objects.bulk_create(
            [QuestionTopic(question_id=q, topic_id=t) for q, ids in rows.items() for t in set(ids)])
        return self.get(request, pk)


class StudentMasteryView(TeacherView):
    def get(self, request, pk):
        return Response({"topics": student_mastery(self.own(Enrollment, pk))})
