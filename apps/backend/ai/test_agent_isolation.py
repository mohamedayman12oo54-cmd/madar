"""Static guarantees for Stage 04 (no database): provider seam, official-record immutability, legacy paths untouched,
production defaults. These read source text, so they fail loudly if a later change breaks a boundary."""
import re
from pathlib import Path

from django.test import SimpleTestCase

HERE = Path(__file__).parent
AGENT_FILES = ("agent_gates.py", "agent_collectors.py", "agent_pipeline.py", "agent_execution.py", "agent_views.py")
OFFICIAL = ("StudentState", "MonthlyRating", "PrivateNote", "AttendanceRecord", "RecitationRecord", "MonthlyPayment",
            "PaymentAttempt", "Attempt", "QuizAttempt")
WRITES = (".create(", ".bulk_create(", ".update(", ".delete(", ".save(", "get_or_create(", "update_or_create(")


def source(name):
    return (HERE / name).read_text(encoding="utf-8")


class Boundaries(SimpleTestCase):
    def test_orchestration_never_talks_to_a_provider_directly(self):
        for name in AGENT_FILES:
            text = source(name)
            self.assertNotRegex(text, r"(?i)import\s+(google|genai)|from\s+(google|\.gemini)|GeminiClient|requests\.|urllib", name)

    def test_only_the_stage_services_reach_the_llm_client(self):
        for name in AGENT_FILES:
            self.assertNotIn("get_llm_client", source(name), name)
            self.assertNotIn("LLMRequest", source(name), name)

    def test_agent_code_never_writes_official_educational_records(self):
        for name in AGENT_FILES:
            for lineno, line in enumerate(source(name).splitlines(), 1):
                if line.lstrip().startswith("#"):
                    continue
                for model in OFFICIAL:
                    if re.search(rf"\b{model}\b\.objects\b.*({'|'.join(re.escape(w) for w in WRITES)})", line):
                        self.fail(f"{name}:{lineno} writes {model}")

    def test_collectors_only_import_models_to_read(self):
        text = source("agent_collectors.py")
        self.assertNotRegex(text, r"\.(create|bulk_create|update|delete|save)\(")

    def test_legacy_state_recommendation_path_is_not_rewired(self):
        for name in ("dispatch.py", "providers.py", "serializers.py"):
            self.assertNotIn("agent_", source(name), name)
        views = source("views.py")
        self.assertNotIn("agent_", views.replace("from .agent_views", ""))
        self.assertIn("recommend_state", source("processing.py"))           # legacy branch still present

    def test_processing_only_adds_the_agent_branch_and_the_progress_hook(self):
        text = source("processing.py")
        self.assertEqual(len(re.findall(r"agent_pipeline|agent_execution", text)), 2)

    def test_agent_runs_are_not_exposed_through_the_legacy_serializer(self):
        self.assertNotIn("monitoring_agent", source("serializers.py"))

    def test_the_flag_defaults_to_disabled_in_settings_and_env_example(self):
        settings_text = (HERE.parent / "config" / "settings.py").read_text(encoding="utf-8")
        self.assertRegex(settings_text, r'AGENT_FEATURE_ENABLED = env_bool\("AGENT_FEATURE_ENABLED", False\)')
        example = (HERE.parent / ".env.example").read_text(encoding="utf-8")
        self.assertRegex(example, r"# AGENT_FEATURE_ENABLED=false")

    def test_no_new_billing_capability_or_plan_entitlement_was_added(self):
        text = (HERE.parent / "billing" / "capabilities.py").read_text(encoding="utf-8")
        self.assertEqual(len(re.findall(r'^[A-Z_]+ = "ai\.', text, re.M)), 3)
        for name in AGENT_FILES:
            self.assertNotIn("capabilities.", source(name).replace("capabilities.AI_", "").replace("capabilities.ALL", ""), name)

    def test_models_reuse_the_existing_quiz_pipeline_not_a_new_generator(self):
        text = source("agent_execution.py")
        self.assertIn("AIOperation.Kind.QUIZ_GENERATION", text)
        self.assertIn("prepare_quiz_source", text)
        self.assertNotIn("quiz_prompt", text)
        self.assertNotIn("LLMQuizProvider", text)
