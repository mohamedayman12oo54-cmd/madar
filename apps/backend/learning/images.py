"""Pictures attached to exam questions. Same rules as the other private media: a random stored name, the file's
own leading bytes decide its type (never the name or the browser's claim), and no public URL."""
from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db.models.signals import post_delete
from django.dispatch import receiver
from django.http import FileResponse, Http404
from django.utils import timezone

from .models import ExamImage, Question

MAX_BYTES = 3 * 1024 * 1024
# An uploaded picture that no saved question uses is removed after this long (the teacher closed the form).
ORPHAN_AFTER = timedelta(hours=24)


def sniff(head: bytes):
    """The image type from the file's first bytes, or None. SVG is deliberately not accepted (it can run script)."""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    return None


def create(environment, upload) -> ExamImage:
    if upload is None:
        raise ValidationError("لم يتم إرفاق صورة.")
    if not 0 < upload.size <= MAX_BYTES:
        raise ValidationError(f"حجم الصورة يجب ألا يتجاوز {MAX_BYTES // (1024 * 1024)} ميجابايت.")
    head = upload.read(16)
    upload.seek(0)
    content_type = sniff(head)
    if content_type is None:
        raise ValidationError("الصيغ المسموحة: PNG أو JPG أو WEBP.")
    purge_orphans(environment)
    return ExamImage.objects.create(environment=environment, file=upload, content_type=content_type)


def purge_orphans(environment, ids=None):
    """Delete pictures no question uses: old unsaved uploads, or (`ids`) the ones an exam just released."""
    unused = ExamImage.objects.filter(environment=environment).exclude(
        pk__in=Question.objects.filter(image__isnull=False).values("image_id"))
    unused = unused.filter(pk__in=ids) if ids is not None else unused.filter(created_at__lt=timezone.now() - ORPHAN_AFTER)
    for image in unused:
        image.delete()


@receiver(post_delete, sender=ExamImage)
def _remove_file(sender, instance, **kwargs):
    if instance.file:
        instance.file.delete(save=False)


def serve(image: ExamImage):
    try:
        handle = image.file.open("rb")
    except (FileNotFoundError, ValueError):
        raise Http404
    response = FileResponse(handle, content_type=image.content_type)
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Disposition"] = "inline"
    return response
