"""Online sessions, phase 1: the teacher's own Zoom / Meet / Teams link."""
from datetime import timedelta
from urllib.parse import urlsplit

from django.core.exceptions import ValidationError
from django.utils import timezone

# Children open these: only known meeting providers, so a link can never lead to an arbitrary site.
ALLOWED_HOSTS = ("zoom.us", "meet.google.com", "teams.microsoft.com", "teams.live.com", "teams.cloud.microsoft")
MESSAGE = "ضع رابط Zoom أو Google Meet أو Microsoft Teams يبدأ بـ https://"


def validate_meeting_url(value):
    if not value:
        return
    # Browsers read "\" as "/", Python does not: the two could disagree about which host this is.
    if "\\" in value or any(ch.isspace() or not ch.isprintable() for ch in value):
        raise ValidationError(MESSAGE)
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        raise ValidationError(MESSAGE)
    host = (parts.hostname or "").lower()
    if (parts.scheme != "https" or parts.username is not None or parts.password is not None or port is not None
            or not any(host == h or host.endswith("." + h) for h in ALLOWED_HOSTS)):
        raise ValidationError(MESSAGE)


# A lesson's link is handed out from this long before it starts (the reminder goes out at the same moment).
JOIN_OPENS_BEFORE = timedelta(minutes=60)
# A lesson with no end time is treated as this long.
DEFAULT_LENGTH = timedelta(hours=2)


def effective_meeting_url(session) -> str:
    """The link of one session: its own, else its group's. Re-validated on the way OUT, so a value that reached the
    database some other way (a shell, an old import) is never handed to a child."""
    for url in (session.meeting_url, session.group.meeting_url):
        if url:
            try:
                validate_meeting_url(url)
            except ValidationError:
                return ""
            return url
    return ""


def ends_at_of(session):
    return session.ends_at or session.scheduled_at + DEFAULT_LENGTH


def join_window(session):
    return session.scheduled_at - JOIN_OPENS_BEFORE, ends_at_of(session)


def can_join(session, now=None) -> bool:
    """A closed lesson is over. An open one (the teacher is running it) is always joinable; a planned one from an hour
    before its start until its end."""
    now = now or timezone.now()
    if session.status == "closed":
        return False
    if session.status == "open":
        return not session.is_overdue(now)
    opens, ends = join_window(session)
    return opens <= now < ends
