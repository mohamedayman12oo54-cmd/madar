"""
The guardian's one-tap entry to ONE lesson, carried by the reminder notification.

A guardian has no account and their portal session does not outlive the browser tab, so the notification carries a
signed pass instead. It names one session and one child, is useless after the lesson ends, and every use re-checks
that the child is still in the group, still active, and that the teacher still records the same guardian number.
It travels in the URL FRAGMENT, which browsers never send to a server, so it stays out of access logs.
"""
from django.core import signing
from django.utils.crypto import constant_time_compare, salted_hmac
from django.utils import timezone
from rest_framework import serializers
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from academics.models import Enrollment
from accounts.throttles import ClassPassRateThrottle
from parents.auth import guardian_visible_q

from .meeting import can_join, effective_meeting_url, ends_at_of, join_window
from .models import SessionInstance

SALT = "scheduling.class-pass"
MAX_AGE_SECONDS = 24 * 60 * 60
INVALID = "هذا الرابط لم يعد صالحًا. ادخل من صفحة متابعة ولي الأمر."


def _phone_mark(phone):
    return salted_hmac(SALT, phone).hexdigest()[:16]


def issue_pass(session, enrollment) -> str:
    return signing.dumps({"s": session.pk, "e": enrollment.pk, "p": _phone_mark(enrollment.parent_phone)}, salt=SALT)


def pass_path(session, enrollment) -> str:
    return f"/join-class#{issue_pass(session, enrollment)}"


def read_pass(token):
    """-> (session, enrollment) or None."""
    try:
        data = signing.loads(token, salt=SALT, max_age=MAX_AGE_SECONDS)
        session_id, enrollment_id, mark = int(data["s"]), int(data["e"]), str(data["p"])
    except (signing.BadSignature, KeyError, TypeError, ValueError):
        return None
    session = SessionInstance.objects.filter(pk=session_id).select_related("group", "environment").first()
    if session is None:
        return None
    enrollment = (Enrollment.objects
                  .filter(pk=enrollment_id, is_active=True, environment_id=session.environment_id,
                          groups=session.group_id)
                  .filter(guardian_visible_q()).select_related("student").first())
    if enrollment is None or not enrollment.parent_phone \
            or not constant_time_compare(mark, _phone_mark(enrollment.parent_phone)):
        return None
    return session, enrollment


class PassSerializer(serializers.Serializer):
    token = serializers.CharField(max_length=300)


class ClassPassView(APIView):
    """Public by design (the pass IS the credential). POST so the pass is never part of a logged URL."""

    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [ClassPassRateThrottle]

    def post(self, request):
        ser = PassSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        found = read_pass(ser.validated_data["token"])
        url = effective_meeting_url(found[0]) if found else ""
        if not url:
            return Response({"detail": INVALID, "code": "not_found"}, status=404)
        session, enrollment = found
        now = timezone.now()
        joinable = can_join(session, now)
        if joinable:
            state = "open"
        elif session.status == SessionInstance.Status.CLOSED or now >= ends_at_of(session):
            state = "ended"
        else:
            state = "early"
        return Response({
            "state": state, "student_name": enrollment.display_name, "group": session.group.name,
            "teacher_environment": session.environment.name, "scheduled_at": session.scheduled_at,
            "opens_at": join_window(session)[0], "url": url if joinable else None,
        })
