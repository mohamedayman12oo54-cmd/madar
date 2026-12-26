from django.apps import AppConfig


class SchedulingConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "scheduling"

    def ready(self):
        from django.core.signals import request_started

        from .scheduler import ensure_started

        # Also start the reminder loop from the first request: a server that forks after loading (gunicorn
        # --preload) does not carry the thread started in wsgi.py into its workers.
        request_started.connect(ensure_started, dispatch_uid="scheduling.class-reminders")
