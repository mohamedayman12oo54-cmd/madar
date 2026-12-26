"""
Web Push delivery (RFC 8030 / 8291 / VAPID 8292).

How a message reaches a closed app: the browser gave us a subscription (an endpoint on Google's / Apple's
/ Mozilla's push service plus encryption keys). We encrypt the payload for that device, sign it with our
VAPID key and POST it to the endpoint; the push service wakes the device's service worker (public/sw.js),
which shows the notification. No Firebase account and no per-message cost.
"""
import json
import logging

from django.conf import settings
from django.utils import timezone

from scheduling.meeting import ends_at_of

from .models import PushSubscription
from .providers import DeliveryResult, PushProvider

log = logging.getLogger(__name__)

TTL_SECONDS = 48 * 60 * 60  # keep trying for two days if the phone is off
# "high" wakes a sleeping phone at once; "normal" may wait for Android's next maintenance window, which is why
# notifications seemed to arrive only when the app was opened. Every push here is one the person must see.
URGENCY = "high"
GONE = {404, 410}  # the push service says this subscription no longer exists


def enabled() -> bool:
    return bool(settings.VAPID_PUBLIC_KEY and settings.VAPID_PRIVATE_KEY)


def _send_one(sub, payload: str, ttl: int = TTL_SECONDS, urgency: str = URGENCY):
    """-> (ok, gone, error). Network/vendor details stay inside this function (and are patched in tests)."""
    from pywebpush import WebPushException, webpush

    try:
        webpush(
            subscription_info=sub.info(), data=payload, ttl=ttl, timeout=10, headers={"Urgency": urgency},
            vapid_private_key=settings.VAPID_PRIVATE_KEY,
            vapid_claims={"sub": settings.VAPID_CONTACT},
        )
        return True, False, ""
    except WebPushException as e:
        status = getattr(getattr(e, "response", None), "status_code", None)
        return False, status in GONE, f"push {status or 'error'}"
    except Exception as e:  # network down, bad key, ...
        return False, False, type(e).__name__


def _payload(title, body, url, tag):
    return json.dumps({"title": title[:150], "body": body[:300], "url": url, "tag": tag}, ensure_ascii=False)


def push(device, title, body="", url="/", tag="", ttl=TTL_SECONDS, urgency=URGENCY):
    """Push to ONE subscribed device (anything with `.info()`). -> (ok, gone, error)"""
    return _send_one(device, _payload(title, body, url, tag), ttl=ttl, urgency=urgency)


def send_test(device, url):
    """The "send me a test notification" button: says plainly why it did not work."""
    if not enabled():
        return {"sent": False, "reason": "server_off"}
    if device is None:
        return {"sent": False, "reason": "not_subscribed"}
    ok, gone, _err = push(device, "إشعارات مدار تعمل ✅", "هذه رسالة تجريبية. ستصلك تنبيهات مدار هنا.", url,
                          tag="test", ttl=300, urgency="high")
    if gone:
        device.delete()
    return {"sent": ok, "reason": "" if ok else ("expired" if gone else "unreachable")}


def send_to_user(user_id: int, title: str, body: str = "", url: str = "/", tag: str = "",
                 ttl: int = TTL_SECONDS, urgency: str = URGENCY) -> dict:
    """Push to every device of one user. Dead subscriptions are removed. Returns counts."""
    payload = _payload(title, body, url, tag)
    options = {} if (ttl, urgency) == (TTL_SECONDS, URGENCY) else {"ttl": ttl, "urgency": urgency}
    sent = failed = removed = 0
    for sub in PushSubscription.objects.filter(user_id=user_id):
        ok, gone, _err = _send_one(sub, payload, **options)
        if ok:
            sent += 1
            PushSubscription.objects.filter(pk=sub.pk).update(last_success_at=timezone.now())
        elif gone:
            sub.delete()
            removed += 1
        else:
            failed += 1
    return {"sent": sent, "failed": failed, "removed": removed}


class WebPushProvider(PushProvider):
    """Plugs into the existing worker (`process_notifications`): a Notification row is delivered to its
    recipient's devices. A recipient with no subscribed device is NOT a failure — the in-app inbox still
    has the message — only a device we could not reach is."""

    def send(self, notification) -> DeliveryResult:
        url = notification.student_path()  # an exam / material / video opens directly; the rest the inbox
        extra = {}
        if notification.type == notification.Type.CLASS_REMINDER and notification.session_id:
            # A lesson reminder is urgent and worthless once the lesson is over.
            left = (ends_at_of(notification.session) - timezone.now()).total_seconds()
            extra = {"ttl": max(60, int(left)), "urgency": "high"}
        r = send_to_user(notification.recipient_id, notification.title, notification.body, url,
                         tag=f"n{notification.pk}", **extra)
        if r["failed"] and not r["sent"]:
            return DeliveryResult(success=False, error="تعذّر الوصول إلى جهاز المستلم")
        return DeliveryResult(success=True)
