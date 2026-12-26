"""Video availability history.

The history is DERIVED from the same rule that authorises playback (`ContentItem.audience()` /
`visible_to()`): after any change, we compare who may watch now with the windows that are open, then open
and close windows to match. So every sync is idempotent and the history cannot drift into a second rule.
"""
from django.db import transaction
from django.utils import timezone

from academics.models import Enrollment

from .models import ContentAvailability, ContentItem, VideoProgress


def _is_listed(item):
    return item.kind == ContentItem.Kind.VIDEO and item.published_at is not None and bool(item.media_version)


def _open(pairs):
    """pairs: iterable of (item, enrollment_id, available_from, estimated)."""
    ContentAvailability.objects.bulk_create(
        [ContentAvailability(environment_id=item.environment_id, item=item, item_ref=item.pk,
                             item_title=item.title, enrollment_id=eid, available_from=start, estimated=est)
         for item, eid, start, est in pairs],
        ignore_conflicts=True,  # a concurrent sync already opened it
    )


def _close(queryset):
    queryset.filter(available_until__isnull=True).update(available_until=timezone.now())


def sync_item(item_id):
    item = ContentItem.objects.filter(pk=item_id).first()
    if item is None:
        return
    reset_stale_progress(item)
    if item.kind != ContentItem.Kind.VIDEO:
        return
    wanted = set(item.audience().values_list("pk", flat=True)) if _is_listed(item) else set()
    open_rows = ContentAvailability.objects.filter(item=item, available_until__isnull=True)
    current = set(open_rows.values_list("enrollment_id", flat=True))
    _close(ContentAvailability.objects.filter(item=item, enrollment_id__in=current - wanted))
    now = timezone.now()
    _open((item, eid, now, False) for eid in wanted - current)


def sync_enrollment(enrollment_id):
    enrollment = Enrollment.objects.filter(pk=enrollment_id).first()  # fresh: no stale groups cache
    if enrollment is None:
        return
    items = {}
    if enrollment.is_active:
        items = {i.pk: i for i in ContentItem.visible_to(enrollment).filter(kind=ContentItem.Kind.VIDEO)
                 if i.media_version}
    open_rows = ContentAvailability.objects.filter(enrollment=enrollment, available_until__isnull=True)
    current = set(open_rows.values_list("item_id", flat=True))
    _close(open_rows.exclude(item_id__in=list(items)))
    now = timezone.now()
    _open((items[pk], enrollment.pk, now, False) for pk in set(items) - current)


def close_item(item_id):
    _close(ContentAvailability.objects.filter(item_id=item_id))


def schedule_item(item_id):
    # After commit, so a half-applied change (grades set, groups not yet) is never recorded.
    # robust: a history failure is logged and must not fail the teacher's action.
    transaction.on_commit(lambda: sync_item(item_id), robust=True)


def schedule_enrollment(enrollment_id):
    transaction.on_commit(lambda: sync_enrollment(enrollment_id), robust=True)


def reset_stale_progress(item):
    """A replaced video is a different lesson: progress on the old file must not count for the new one.
    Old watch sessions stay, tagged with the version they were recorded against."""
    version = item.media_version
    if not version:
        return
    VideoProgress.objects.filter(item=item).exclude(media_version__in=["", version]).update(
        position_seconds=0, duration_seconds=0, percent=0, completed=False,
        watched_ranges=[], watched_percent=0, media_version=version)


def backfill():
    """Windows for what is available TODAY and has none yet. Start dates are a best estimate
    (flagged `estimated`): past group moves and deactivations were never recorded."""
    created = 0
    for item in ContentItem.objects.filter(kind=ContentItem.Kind.VIDEO, published_at__isnull=False):
        if not _is_listed(item):
            continue
        have = set(ContentAvailability.objects.filter(item=item).values_list("enrollment_id", flat=True))
        rows = []
        for e in item.audience():
            if e.pk not in have:
                start = max(d for d in (item.published_at, item.processed_at, e.created_at) if d)
                rows.append((item, e.pk, start, True))
        _open(rows)
        created += len(rows)
    return created
