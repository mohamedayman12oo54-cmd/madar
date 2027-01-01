"""
Online lessons: who sees which lesson, and turning the weekly timetable into real sessions in time.

THE ACCESS RULE, in one place: a lesson's link is visible to the ACTIVE members of that lesson's group (and their
guardians) only, checked when the link is asked for - never copied into a message, a notification or a list.
"""
import datetime as dt

from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone

from academics.models import Enrollment, Group

from .meeting import JOIN_OPENS_BEFORE, can_join, effective_meeting_url, ends_at_of, join_window
from .models import CancelledSlot, Schedule, SessionInstance, SessionJoin

# A lesson that started this recently still gets created and announced (a server that was briefly down).
LATE_GRACE = dt.timedelta(minutes=10)
# Two sessions of one group this close together are the same lesson.
SAME_LESSON = dt.timedelta(minutes=15)
UPCOMING_DAYS = 7
MAX_ROWS = 20

_ONLINE = Q(meeting_url__gt="") | Q(group__meeting_url__gt="")
_LIVE = [SessionInstance.Status.PLANNED, SessionInstance.Status.OPEN]


def _moment(day, clock):
    return timezone.make_aware(dt.datetime.combine(day, clock))


def _ends(day, schedule):
    return _moment(day, schedule.end_time) if schedule.end_time else None


def _taken(group_id, moment):
    return (SessionInstance.objects.filter(
                group_id=group_id, scheduled_at__range=(moment - SAME_LESSON, moment + SAME_LESSON)).exists()
            or CancelledSlot.objects.filter(group_id=group_id, scheduled_at=moment).exists())


def materialize(now=None, group_ids=None):
    """Create the PLANNED session for every online timetable slot that starts within the next hour (idempotent).
    Returns how many were created."""
    now = now or timezone.now()
    floor, horizon = now - LATE_GRACE, now + JOIN_OPENS_BEFORE + dt.timedelta(minutes=1)
    schedules = Schedule.objects.filter(_ONLINE, environment__owner__is_active=True).select_related("group")
    if group_ids is not None:
        schedules = schedules.filter(group_id__in=group_ids)
    days = {timezone.localtime(floor).date(), timezone.localtime(horizon).date()}
    created = 0
    for schedule in schedules:
        for day in days:
            if day.weekday() != schedule.weekday:
                continue
            moment = _moment(day, schedule.start_time)
            if not floor < moment <= horizon:
                continue
            with transaction.atomic():
                Group.objects.select_for_update().get(pk=schedule.group_id)  # one creator at a time per group
                if _taken(schedule.group_id, moment):
                    continue
                SessionInstance.objects.create(
                    environment_id=schedule.environment_id, group=schedule.group, scheduled_at=moment,
                    ends_at=_ends(day, schedule), meeting_url=schedule.meeting_url)
                created += 1
    return created


def member_sessions(enrollment):
    """Online sessions (planned or running) of MY groups. The queryset every link lookup starts from."""
    return SessionInstance.objects.filter(
        _ONLINE, environment_id=enrollment.environment_id, group__in=enrollment.groups.all(), status__in=_LIVE,
        scheduled_at__gte=timezone.now() - dt.timedelta(days=1),
    ).select_related("group").order_by("scheduled_at")


def _is_over(session, now):
    if session.status == SessionInstance.Status.OPEN:
        return session.is_overdue(now)
    return ends_at_of(session) <= now


def upcoming_rows(enrollment):
    """-> {"enabled", "results"}: the next online lessons of this enrolment, WITHOUT any link. Real sessions first
    come from the database; later days that have no session yet are read from the weekly timetable (id = null)."""
    groups = list(enrollment.groups.all())
    online = [g for g in groups if g.meeting_url]
    now = timezone.now()
    materialize(now, [g.pk for g in groups])
    rows = []
    for s in member_sessions(enrollment)[:MAX_ROWS * 3]:
        if _is_over(s, now) or not effective_meeting_url(s):
            continue
        rows.append({"id": s.pk, "group": s.group.name, "scheduled_at": s.scheduled_at, "ends_at": s.ends_at,
                     "status": s.status, "can_join": can_join(s, now), "opens_at": join_window(s)[0]})
    today = timezone.localdate()
    for schedule in Schedule.objects.filter(_ONLINE, group__in=groups).select_related("group"):
        for offset in range(UPCOMING_DAYS):
            day = today + dt.timedelta(days=offset)
            if day.weekday() != schedule.weekday:
                continue
            moment = _moment(day, schedule.start_time)
            if moment <= now or _taken(schedule.group_id, moment):
                continue
            rows.append({"id": None, "group": schedule.group.name, "scheduled_at": moment,
                         "ends_at": _ends(day, schedule), "status": "planned", "can_join": False,
                         "opens_at": moment - JOIN_OPENS_BEFORE})
    rows.sort(key=lambda r: r["scheduled_at"])
    return {"enabled": bool(online or rows), "results": rows[:MAX_ROWS]}


def teacher_hub(environment, now=None):
    """Everything the teacher's online page shows, in one read: the groups' rooms (their fixed links and weekly
    times) and the online lessons from today for a week. Only the owner of the environment is ever given this."""
    now = now or timezone.now()
    groups = list(Group.objects.filter(environment=environment).select_related("grade")
                  .prefetch_related("schedules").order_by("grade_id", "name"))
    materialize(now, [g.pk for g in groups])
    members = dict(Enrollment.objects.filter(environment=environment, is_active=True, groups__isnull=False)
                   .values_list("groups").annotate(n=Count("pk", distinct=True)))
    rooms = [{
        "group_id": g.pk, "name": g.name, "grade_id": g.grade_id, "grade": g.grade.name,
        "meeting_url": g.meeting_url, "members": members.get(g.pk, 0),
        "slots": [{"weekday": s.weekday, "start_time": s.start_time, "end_time": s.end_time,
                   "has_own_link": bool(s.meeting_url)}
                  for s in sorted(g.schedules.all(), key=lambda s: ((s.weekday - 5) % 7, s.start_time))],
    } for g in groups]
    by_id = {g.pk: g for g in groups}

    today = timezone.localdate(now)
    start = _moment(today, dt.time.min)
    end = start + dt.timedelta(days=UPCOMING_DAYS)
    sessions = list(SessionInstance.objects.filter(
        _ONLINE, Q(scheduled_at__gte=start, scheduled_at__lt=end) | Q(status=SessionInstance.Status.OPEN),
        environment=environment).select_related("group").order_by("scheduled_at"))
    joins = {}
    for join in SessionJoin.objects.filter(session__in=sessions).select_related("enrollment__student") \
            .order_by("first_joined_at"):
        joins.setdefault(join.session_id, []).append(join.enrollment.display_name)

    def row(group, **values):
        return {"group_id": group.pk, "group": group.name, "grade": group.grade.name,
                "members": members.get(group.pk, 0), **values}

    lessons = []
    for s in sessions:
        url = effective_meeting_url(s)
        if not url:
            continue
        if s.status == SessionInstance.Status.CLOSED:
            state = "done"
        elif _is_over(s, now):
            state = "passed"  # never opened, and its time has gone
        elif s.status == SessionInstance.Status.OPEN:
            state = "live"
        else:
            state = "soon" if can_join(s, now) else "upcoming"
        lessons.append(row(by_id[s.group_id], id=s.pk, scheduled_at=s.scheduled_at, ends_at=s.ends_at,
                           state=state, url=url, joined=joins.get(s.pk, [])))
    for schedule in Schedule.objects.filter(_ONLINE, environment=environment).select_related("group"):
        url = schedule.meeting_url or schedule.group.meeting_url
        for offset in range(UPCOMING_DAYS):
            day = today + dt.timedelta(days=offset)
            if day.weekday() != schedule.weekday:
                continue
            moment = _moment(day, schedule.start_time)
            if moment <= now or _taken(schedule.group_id, moment):
                continue
            lessons.append(row(by_id[schedule.group_id], id=None, scheduled_at=moment,
                               ends_at=_ends(day, schedule), state="upcoming", url=url, joined=[]))
    lessons.sort(key=lambda r: (r["scheduled_at"], r["group"]))
    return {"now": now, "rooms": rooms, "lessons": lessons}
