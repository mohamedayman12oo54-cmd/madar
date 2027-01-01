from django.apps import AppConfig


class LearningConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "learning"

    def ready(self):
        from . import images  # noqa: F401 - deleting an ExamImage row (even by cascade) removes its file
