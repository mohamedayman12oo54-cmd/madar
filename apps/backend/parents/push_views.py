"""Notifications on a guardian's device. Each call is for the ONE child of the guardian session."""
from django.conf import settings
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.throttles import GuardianPushTestThrottle
from notifications import webpush
from notifications.push_views import SubscribeSerializer

from .auth import IsParent
from .models import MAX_DEVICES_PER_CHILD, GuardianPushSubscription


class GuardianPushKeyView(APIView):
    permission_classes = [IsParent]

    def get(self, request):
        return Response({"enabled": webpush.enabled(), "public_key": settings.VAPID_PUBLIC_KEY})


class GuardianPushSubscribeView(APIView):
    permission_classes = [IsParent]

    def post(self, request):
        ser = SubscribeSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        d = ser.validated_data
        enrollment = request.user.enrollment
        GuardianPushSubscription.objects.update_or_create(
            enrollment=enrollment, endpoint=d["endpoint"],
            defaults={"parent_phone": enrollment.parent_phone, "p256dh": d["p256dh"], "auth": d["auth"],
                      "user_agent": (request.META.get("HTTP_USER_AGENT") or "")[:200]})
        keep = list(GuardianPushSubscription.objects.filter(enrollment=enrollment)
                    .order_by("-updated_at").values_list("pk", flat=True)[:MAX_DEVICES_PER_CHILD])
        GuardianPushSubscription.objects.filter(enrollment=enrollment).exclude(pk__in=keep).delete()
        return Response({"subscribed": True}, status=status.HTTP_201_CREATED)


def _endpoint_of(request):
    value = request.data.get("endpoint") if isinstance(request.data, dict) else None
    return value if isinstance(value, str) else ""


class GuardianPushUnsubscribeView(APIView):
    permission_classes = [IsParent]

    def post(self, request):
        GuardianPushSubscription.objects.filter(
            enrollment=request.user.enrollment, endpoint=_endpoint_of(request)).delete()
        return Response({"subscribed": False})


class GuardianPushTestView(APIView):
    permission_classes = [IsParent]
    throttle_classes = [GuardianPushTestThrottle]

    def post(self, request):
        device = GuardianPushSubscription.objects.filter(
            enrollment=request.user.enrollment, endpoint=_endpoint_of(request)).first()
        return Response(webpush.send_test(device, "/parent"))
