"""Tag existing progress with the video it was recorded against, so a later replacement resets it."""
import hashlib

from django.db import migrations


def fill(apps, schema_editor):
    ContentItem = apps.get_model("content", "ContentItem")
    VideoProgress = apps.get_model("content", "VideoProgress")
    for item in ContentItem.objects.filter(progress__isnull=False).distinct().iterator():
        if item.video_file:
            source = item.video_file.name
        elif item.video_provider != "none" and item.video_ref:
            source = f"{item.video_provider}:{item.video_ref}"
        else:
            continue
        VideoProgress.objects.filter(item=item).update(media_version=hashlib.sha256(source.encode()).hexdigest()[:16])


class Migration(migrations.Migration):
    dependencies = [("content", "0009_videoprogress_media_version_and_more")]
    operations = [migrations.RunPython(fill, migrations.RunPython.noop)]
