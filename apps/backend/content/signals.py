"""Every change that can alter who may watch a video ends in an availability sync."""
from django.db.models.signals import m2m_changed, post_save, pre_delete
from django.dispatch import receiver

from academics.models import Enrollment, Group

from . import availability
from .models import ContentItem

_CHANGED = ("post_add", "post_remove", "post_clear")


@receiver(post_save, sender=ContentItem)
def _item_saved(sender, instance, **kwargs):
    availability.schedule_item(instance.pk)


@receiver(pre_delete, sender=ContentItem)
def _item_deleted(sender, instance, **kwargs):
    availability.close_item(instance.pk)


@receiver(m2m_changed, sender=ContentItem.target_grades.through)
@receiver(m2m_changed, sender=ContentItem.target_groups.through)
@receiver(m2m_changed, sender=ContentItem.target_enrollments.through)
def _targets_changed(sender, instance, action, reverse, pk_set, **kwargs):
    if action not in _CHANGED:
        return
    for item_id in ((pk_set or ()) if reverse else (instance.pk,)):
        availability.schedule_item(item_id)


@receiver(post_save, sender=Enrollment)
def _enrollment_saved(sender, instance, **kwargs):
    availability.schedule_enrollment(instance.pk)


@receiver(m2m_changed, sender=Enrollment.groups.through)
def _membership_changed(sender, instance, action, reverse, pk_set, **kwargs):
    if reverse and action == "pre_clear":
        for enrollment_id in instance.member_enrollments.values_list("pk", flat=True):
            availability.schedule_enrollment(enrollment_id)
    elif action in _CHANGED:
        for enrollment_id in ((pk_set or ()) if reverse else (instance.pk,)):
            availability.schedule_enrollment(enrollment_id)


@receiver(pre_delete, sender=Group)
def _group_deleted(sender, instance, **kwargs):
    # Cascaded M2M rows send no m2m_changed: note who is affected before they vanish.
    for enrollment_id in instance.member_enrollments.values_list("pk", flat=True):
        availability.schedule_enrollment(enrollment_id)
    for item_id in instance.content_items.values_list("pk", flat=True):
        availability.schedule_item(item_id)
