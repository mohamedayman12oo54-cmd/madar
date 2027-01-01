from django.apps import AppConfig


class AiConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "ai"
    verbose_name = "AI"

    def ready(self):
        # Monitoring Agent provider (Stage 05-A): a WARNING only, and only when the agent or live evaluation is enabled.
        # Missing agent credentials never block start-up (see ai.agent_llm.check_agent_llm_config).
        from django.core import checks

        from .agent_llm import check_agent_llm_config

        checks.register(check_agent_llm_config)
