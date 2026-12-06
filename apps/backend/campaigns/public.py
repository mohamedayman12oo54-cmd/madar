"""
The public side of a campaign (no login): a teacher opens the link, sees the offer, fills the form.

Security model (enforced here, never by the client):
* The token is an unguessable bearer secret; a draft campaign and an unknown token answer the identical 404, so
  nothing leaks before launch and tokens cannot be probed.
* Power: the link can show the form and add ONE application. It reads nothing about other applicants.
* No oracle: a phone/email that already applied gets the same success answer as a new one.
* Abuse: throttled per IP, per phone and per link; a honeypot field silently swallows bots; capacity is enforced
  under a row lock (see services.submit).
"""
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.throttles import CampaignIPRateThrottle, CampaignLinkRateThrottle, CampaignPhoneRateThrottle

from . import services
from .models import Campaign
from .serializers import PublicApplicationSerializer

INVALID_LINK = "رابط العرض غير صالح أو انتهت صلاحيته."
UNAVAILABLE_TITLES = {
    "full": "اكتمل العدد",
    "closed": "انتهى العرض",
    "paused": "التسجيل متوقف مؤقتًا",
    "upcoming": "العرض لم يبدأ بعد",
}
PAUSED_MESSAGE = "التسجيل متوقف مؤقتًا. حاول مرة أخرى بعد قليل."
UPCOMING_MESSAGE = "هذا العرض لم يبدأ بعد. عُد إلينا في موعد الفتح."


def _find(token):
    """The campaign behind a link, or None. Drafts are invisible."""
    campaign = Campaign.objects.filter(token=(token or "")[:64]).exclude(status=Campaign.Status.DRAFT).first()
    return campaign


def _invalid():
    return Response({"detail": INVALID_LINK, "code": "campaign_invalid"}, status=status.HTTP_404_NOT_FOUND)


def _message_for(campaign, state):
    if state == "paused":
        return PAUSED_MESSAGE
    if state == "upcoming":
        return UPCOMING_MESSAGE
    return campaign.closed_message


class CampaignInfoView(APIView):
    """What the public page shows before anything is typed. Contains only marketing content and form settings."""

    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [CampaignIPRateThrottle]

    def get(self, request, token):
        campaign = _find(token)
        if campaign is None:
            return _invalid()
        now = timezone.now()
        seats = services.taken(campaign)
        state = services.public_state(campaign, now, seats)
        return Response({
            "title": campaign.title,
            "description": campaign.description,
            "state": state,
            "unavailable_title": UNAVAILABLE_TITLES.get(state),
            "unavailable_message": _message_for(campaign, state) if state != "open" else None,
            "reward_days": campaign.reward_days,
            "tiers": campaign.reward_tiers or [],
            "capacity": campaign.capacity if campaign.show_remaining else None,
            "remaining": max(campaign.capacity - seats, 0) if campaign.show_remaining else None,
            "opens_at": campaign.opens_at,
            "closes_at": campaign.closes_at,
            "fields": {k: v for k, v in (campaign.extra_fields or {}).items() if v != "off"},
        })


class CampaignSubmitView(CampaignInfoView):
    throttle_classes = [CampaignIPRateThrottle, CampaignPhoneRateThrottle, CampaignLinkRateThrottle]

    def post(self, request, token):
        campaign = _find(token)
        if campaign is None:
            return _invalid()
        ser = PublicApplicationSerializer(data=request.data, context={"campaign": campaign})
        ser.is_valid(raise_exception=True)
        data = dict(ser.validated_data)

        if data.pop("website", ""):
            # A bot filled the invisible field. Answer like a success so it learns nothing; store nothing.
            return Response(self._success(campaign, data["name"], campaign.reward_days), status=status.HTTP_201_CREATED)

        try:
            result = services.submit(campaign.pk, data)
        except Campaign.DoesNotExist:
            return _invalid()
        except services.CampaignUnavailable as exc:
            return Response(
                {"detail": _message_for(campaign, exc.state), "code": f"campaign_{exc.state}", "state": exc.state,
                 "title": UNAVAILABLE_TITLES.get(exc.state, "")},
                status=status.HTTP_409_CONFLICT,
            )
        # Same body whether the phone/email was new or had already applied: no oracle on who applied.
        return Response(self._success(campaign, data["name"], result.reward_days), status=status.HTTP_201_CREATED)

    @staticmethod
    def _success(campaign, name, days):
        ctx = {"name": name, "days": days, "campaign": campaign.title}
        return {
            "detail": "تم استلام طلبك.",
            "title": services.render_message(campaign.success_title, **ctx),
            "message": services.render_message(campaign.success_message, **ctx),
            "reward_days": days,
        }
