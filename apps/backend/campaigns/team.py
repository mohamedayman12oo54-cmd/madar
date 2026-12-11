"""
The team's side of campaigns (Control Center, `/api/v1/control/campaigns/...`).

Every endpoint declares its permission and the server checks it on each request: reading needs
`campaigns.view` (or `.manage`), anything that changes state needs `campaigns.manage`. Applicants' names, phones
and emails are personal data, so opening the applicant list and exporting it are written to the audit log.
"""
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.http import Http404
from django.utils import timezone
from rest_framework.permissions import SAFE_METHODS
from rest_framework.response import Response

from control import audit
from control.access import HasControlPerm
from control.common import ControlView, clean_search, csv_response, invalid, iso, ordering, paginate

from . import services
from .models import Application, Campaign, new_campaign_token
from .serializers import CampaignWriteSerializer, StatusSerializer

WRITE_FIELDS = list(CampaignWriteSerializer.Meta.fields)

# status -> the statuses the team may move it to (draft is only ever the starting point)
TRANSITIONS = {
    "draft": {"active"},
    "active": {"paused", "closed"},
    "paused": {"active", "closed"},
    "closed": {"active"},
}


class CampaignControlView(ControlView):
    """Reads: view or manage. Writes: manage."""

    def get_permissions(self):
        keys = ("campaigns.view", "campaigns.manage") if self.request.method in SAFE_METHODS else ("campaigns.manage",)
        return [HasControlPerm.require(*keys)()]


# ------------------------------------------------------------------ shaping
def _annotated(qs):
    return qs.select_related("created_by").annotate(
        n_reserved=Count("applications", filter=Q(applications__status="reserved")),
        n_granted=Count("applications", filter=Q(applications__status="granted")),
        n_cancelled=Count("applications", filter=Q(applications__status="cancelled")),
    )


def campaign_row(c):
    used = c.n_reserved + c.n_granted
    return {
        "id": c.id, "title": c.title, "description": c.description, "status": c.status,
        "public_state": services.public_state(c, timezone.now(), used),
        "token": c.token,
        "capacity": c.capacity, "taken": used, "remaining": max(c.capacity - used, 0),
        "reserved": c.n_reserved, "granted": c.n_granted, "cancelled": c.n_cancelled,
        "show_remaining": c.show_remaining,
        "reward_days": c.reward_days, "reward_tiers": c.reward_tiers or [], "extra_fields": c.extra_fields,
        "opens_at": iso(c.opens_at), "closes_at": iso(c.closes_at),
        "success_title": c.success_title, "success_message": c.success_message, "closed_message": c.closed_message,
        "created_by": c.created_by.name if c.created_by else None,
        "created_at": iso(c.created_at), "updated_at": iso(c.updated_at),
    }


def _fetch(pk):
    c = _annotated(Campaign.objects.filter(pk=pk)).first()
    if c is None:
        raise Http404
    return c


def application_row(a):
    return {
        "id": a.id, "name": a.name, "phone": a.phone, "email": a.email, "subject": a.subject, "stage": a.stage,
        "city": a.city, "students_count": a.students_count, "notes": a.notes, "status": a.status,
        "reward_days": a.reward_days,
        "account": {"id": a.user_id, "name": a.user.name} if a.user_id else None,
        "created_at": iso(a.created_at), "granted_at": iso(a.granted_at), "cancelled_at": iso(a.cancelled_at),
    }


def _snapshot(c):
    return {f: getattr(c, f) for f in WRITE_FIELDS}


# ------------------------------------------------------------------ campaigns
class CampaignListCreateView(CampaignControlView):
    def get(self, request):
        qs = _annotated(Campaign.objects.all())
        st = request.query_params.get("status", "")
        if st in Campaign.Status.values:
            qs = qs.filter(status=st)
        s = clean_search(request)
        if s:
            qs = qs.filter(title__icontains=s)
        qs = qs.order_by(*ordering(request, {"created_at": "created_at", "title": "title"}, "-created_at"))
        return Response(paginate(request, qs, campaign_row))

    def post(self, request):
        ser = CampaignWriteSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        c = ser.save(created_by=request.user, status=Campaign.Status.DRAFT)
        audit.record(request, "campaign.create", "campaign", c.id, c.title, after=_snapshot(c))
        return Response(campaign_row(_fetch(c.id)), status=201)


class CampaignDetailView(CampaignControlView):
    def get(self, request, pk):
        return Response(campaign_row(_fetch(pk)))

    def patch(self, request, pk):
        with transaction.atomic():
            # The row lock makes "capacity may not drop below the seats in use" race-free against submissions.
            c = Campaign.objects.select_for_update().filter(pk=pk).first()
            if c is None:
                raise Http404
            before = _snapshot(c)
            ser = CampaignWriteSerializer(c, data=request.data, partial=True)
            ser.is_valid(raise_exception=True)
            ser.save()
            before, after = audit.diff(before, _snapshot(c))
        if after:
            audit.record(request, "campaign.update", "campaign", pk, c.title, before=before, after=after)
        return Response(campaign_row(_fetch(pk)))

    def delete(self, request, pk):
        with transaction.atomic():
            c = Campaign.objects.select_for_update().filter(pk=pk).first()
            if c is None:
                raise Http404
            if c.status != Campaign.Status.DRAFT or c.applications.exists():
                return Response(
                    {"detail": "لا يمكن حذف حملة بدأت أو لها طلبات. أغلقها بدلًا من ذلك.", "code": "campaign_not_deletable"},
                    status=409)
            title = c.title
            c.delete()
        audit.record(request, "campaign.delete", "campaign", pk, title)
        return Response(status=204)


class CampaignStatusView(CampaignControlView):
    def post(self, request, pk):
        ser = StatusSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        target = ser.validated_data["status"]
        with transaction.atomic():
            c = Campaign.objects.select_for_update().filter(pk=pk).first()
            if c is None:
                raise Http404
            if c.status != target:
                if target not in TRANSITIONS.get(c.status, set()):
                    raise invalid(status="لا يمكن الانتقال من هذه الحالة إلى الحالة المطلوبة.")
                if target == "active" and c.closes_at and c.closes_at <= timezone.now():
                    raise invalid(status="وقت الإغلاق مضى. عدّل وقت الإغلاق قبل التفعيل.")
                old, c.status = c.status, target
                c.save(update_fields=["status", "updated_at"])
                audit.record(request, "campaign.status", "campaign", c.id, c.title, before={"status": old},
                             after={"status": target})
        return Response(campaign_row(_fetch(pk)))


class CampaignRotateLinkView(CampaignControlView):
    """A leaked or mis-shared link is dead the instant this runs; the new one is returned."""

    def post(self, request, pk):
        with transaction.atomic():
            c = Campaign.objects.select_for_update().filter(pk=pk).first()
            if c is None:
                raise Http404
            c.token = new_campaign_token()
            c.save(update_fields=["token", "updated_at"])
        audit.record(request, "campaign.rotate_link", "campaign", c.id, c.title)
        return Response(campaign_row(_fetch(pk)))


# ------------------------------------------------------------------ applications
SORTS = {"created_at": "created_at", "name": "name", "students_count": "students_count"}


def _applications(request, pk):
    c = Campaign.objects.filter(pk=pk).first()
    if c is None:
        raise Http404
    qs = Application.objects.filter(campaign=c).select_related("user")
    st = request.query_params.get("status", "")
    if st in Application.Status.values:
        qs = qs.filter(status=st)
    s = clean_search(request)
    if s:
        qs = qs.filter(Q(name__icontains=s) | Q(phone__icontains=s) | Q(email__icontains=s))
    return c, qs.order_by(*ordering(request, SORTS, "-created_at"))


class CampaignApplicationsView(CampaignControlView):
    def get(self, request, pk):
        c, qs = _applications(request, pk)
        audit.record_view(request, "campaign", c.id, c.title)
        body = paginate(request, qs, application_row)
        live = Application.objects.filter(campaign=c).exclude(status="cancelled")
        agg = live.aggregate(reach=Sum("students_count"), days=Sum("reward_days"))
        body["totals"] = {"students_reach": agg["reach"] or 0, "free_days": agg["days"] or 0}
        return Response(body)


class CampaignExportView(CampaignControlView):
    """CSV of the applicants. Exporting personal data needs `campaigns.manage` (not just view) and is audited."""

    def get_permissions(self):
        return [HasControlPerm.require("campaigns.manage")()]

    def get(self, request, pk):
        c, qs = _applications(request, pk)
        audit.record(request, "campaign.export", "campaign", c.id, c.title, note=f"{qs.count()} rows")
        labels = {"reserved": "محجوز", "granted": "مُفعّل", "cancelled": "ملغى"}
        header = ["الاسم", "الهاتف", "البريد", "المادة", "المرحلة", "عدد الطلاب", "المدينة", "ملاحظات", "الحالة",
                  "أيام مجانية", "وقت التسجيل"]
        rows = [[a.name, a.phone, a.email, a.subject, a.stage, a.students_count, a.city, a.notes,
                 labels.get(a.status, a.status), a.reward_days, iso(a.created_at)] for a in qs[:20000]]
        return csv_response(f"campaign-{c.id}-applications.csv", header, rows)


class ApplicationCancelView(CampaignControlView):
    def post(self, request, pk):
        try:
            app = services.cancel_application(pk)
        except Application.DoesNotExist:
            raise Http404
        except services.AlreadyGranted:
            return Response({"detail": "تم تفعيل الأيام المجانية لهذا المعلّم بالفعل ولا يمكن سحبها.",
                             "code": "already_granted"}, status=409)
        audit.record(request, "campaign.application_cancel", "campaign", app.campaign_id, app.name,
                     note=f"application {app.pk}")
        return Response(application_row(Application.objects.select_related("user").get(pk=app.pk)))
