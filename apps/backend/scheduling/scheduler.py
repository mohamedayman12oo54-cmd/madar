"""
Runs the time-based notification work inside the web process, once a minute, so nothing has to be set up for it:
lesson reminders, pushes that need another try, queued platform notices and the automatic guardian warnings.

Every web worker runs its own loop; that is safe (each job claims or de-duplicates its own rows).
`NOTIFICATION_WORKER_MODE=external` turns it off - then run `process_class_reminders`, `process_notifications`,
`process_platform_notices` and `process_guardian_alerts` from cron or with --loop.
"""
import logging
import os
import threading
import time

from django.conf import settings
from django.db import connections
from django.utils import timezone

log = logging.getLogger(__name__)

INTERVAL_SECONDS = 60
ALERTS_EVERY_SECONDS = 60 * 60
ALERT_HOURS = range(9, 21)  # local time: a fee or absence warning must not wake a parent at night
_lock = threading.Lock()
_started_pid = None
_alerts_ran_at = None


def ensure_started(**_signal_kwargs) -> bool:
    """Start the loop once per process (again after a fork). Returns True when a loop was started by this call."""
    global _started_pid
    if getattr(settings, "NOTIFICATION_WORKER_MODE", "external") != "thread" or _started_pid == os.getpid():
        return False
    with _lock:
        if _started_pid == os.getpid():
            return False
        _started_pid = os.getpid()
        threading.Thread(target=_loop, name="class-reminders", daemon=True).start()
    return True


def run_guardian_alerts():
    """The teachers' opt-in automatic warnings, at most hourly and only in the daytime."""
    global _alerts_ran_at
    from parents.guardian_alerts import run_all

    if timezone.localtime().hour not in ALERT_HOURS:
        return 0
    if _alerts_ran_at is not None and time.monotonic() - _alerts_ran_at < ALERTS_EVERY_SECONDS:
        return 0
    _alerts_ran_at = time.monotonic()
    return run_all()


def tick():
    from control.platform_notices import deliver_queued
    from notifications import outbox, webpush

    from .reminders import run_tick

    jobs = [("class reminders", run_tick), ("guardian alerts", run_guardian_alerts), ("other pushes", outbox.deliver)]
    if webpush.enabled():  # without keys they would all be recorded as "no device"
        jobs.append(("platform notices", deliver_queued))
    try:
        for name, job in jobs:
            try:
                result = job()
                if any(result.values()) if isinstance(result, dict) else result:
                    log.info("%s %s", name, result)
            except Exception:  # the loop must survive a database restart or a bad row, and one job another
                log.exception("%s: pass failed", name)
    finally:
        connections.close_all()


def _loop():
    time.sleep(5)  # let the process finish booting
    while True:
        tick()
        time.sleep(INTERVAL_SECONDS)
