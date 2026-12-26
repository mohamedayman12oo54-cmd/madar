"""Each teacher's own topic tree, and how lessons and exam questions map onto it."""
from django.db import models

from environments.tenancy import TenantOwnedModel


class Topic(TenantOwnedModel):
    """A topic, or (with `parent`) a concept inside a topic."""
    grade = models.ForeignKey("academics.Grade", on_delete=models.CASCADE, related_name="topics")
    parent = models.ForeignKey("self", on_delete=models.CASCADE, null=True, blank=True, related_name="concepts")
    name = models.CharField(max_length=150)
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["grade_id", "order", "id"]
        constraints = [
            models.UniqueConstraint(fields=["environment", "grade", "name"],
                                    condition=models.Q(parent__isnull=True), name="uniq_topic_name_per_grade"),
            models.UniqueConstraint(fields=["parent", "name"], name="uniq_concept_name_per_topic"),
        ]


class _Mapping(models.Model):
    topic = models.ForeignKey(Topic, on_delete=models.CASCADE, related_name="+")
    # An AI agent creates mappings with approved=False; only approved ones are ever used.
    approved = models.BooleanField(default=True)

    class Meta:
        abstract = True


class ContentTopic(_Mapping):
    item = models.ForeignKey("content.ContentItem", on_delete=models.CASCADE, related_name="topic_links")
    start_seconds = models.PositiveIntegerField(null=True, blank=True)  # where in the video, optional
    end_seconds = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["item", "topic"], name="uniq_content_topic")]


class QuestionTopic(_Mapping):
    question = models.ForeignKey("learning.Question", on_delete=models.CASCADE, related_name="topic_links")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["question", "topic"], name="uniq_question_topic")]
