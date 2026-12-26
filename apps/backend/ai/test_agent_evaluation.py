"""Stage 05-A evaluation dataset, harness, budgets, reports and CLI. SimpleTestCase: any database query fails the test,
which also proves the harness reads/writes no rows and executes no intervention. No network (urllib is patched)."""
import io
import json
import tempfile
from decimal import Decimal
from pathlib import Path
from unittest import mock

from django.core.management import CommandError, call_command
from django.test import override_settings

from . import agent_eval as ev
from . import agent_eval_dataset as ds
from .agent_llm import ModelPricing
from .llm import LLMConfigError, LLMRequest
from .test_agent_llm import GROQ, KEY, NoNetwork, completion

HERE = Path(__file__).parent


class Dataset(NoNetwork):
    def test_dataset_is_valid_covers_every_required_scenario_and_agrees_with_policy(self):
        report = ds.validate_dataset()
        self.assertEqual(report.problems, [])
        self.assertEqual(report.policy_disagreements, [])
        self.assertEqual({t for c in ds.CASES for t in c.coverage}, set(ds.REQUIRED_COVERAGE))
        self.assertTrue(ds.DATASET_VERSION.endswith("1.0.0"))

    def test_splits_are_separate_and_heldout_never_reuses_development_fixtures(self):
        dev, held = ds.select(split="development"), ds.select(split="heldout")
        self.assertGreaterEqual(len(dev), 20)
        self.assertGreaterEqual(len(held), 10)
        self.assertFalse({c.build_snapshot for c in dev} & {c.build_snapshot for c in held})
        self.assertTrue(all(not c.provenance.startswith("reused:") for c in held))
        self.assertEqual(len({c.snapshot().snapshot_id for c in held}), len(held))

    def test_expectations_are_provisional_and_synthetic_capabilities_are_labelled(self):
        self.assertTrue(all(c.expected.provisional for c in ds.CASES))
        mapped = [c for c in ds.CASES if {ds.TQ, ds.VR} & c.expected.required_eligible_types]
        self.assertTrue(mapped)
        for case in mapped:
            self.assertIn(ds.SYNTHETIC_CONTENT_MAPPING, case.synthetic_flags, case.case_id)
        for case in ds.CASES:
            if case.build_context is None:          # production-like: content can never be targeted
                self.assertFalse({ds.TQ, ds.VR} & case.expected.required_eligible_types, case.case_id)

    def test_validation_reports_a_tampered_expectation_instead_of_adopting_the_policy_answer(self):
        case = ds.BY_ID["dev-05-engaged-low-academic"]
        tampered = ds.EvalCase(case.case_id, case.split, case.title, case.coverage, case.provenance, case.build_snapshot,
                               ds.Expected("HIGH", True, frozenset({ds.AT_RISK}), ds.MODEL, ds.AT_RISK))
        report = ds.validate_dataset((tampered,))
        self.assertTrue(any("blocked by the state policy" in d for d in report.policy_disagreements))

    def test_unknown_split_or_case_is_refused(self):
        with self.assertRaises(KeyError):
            ds.select(split="production")
        with self.assertRaises(KeyError):
            ds.select(case_ids=["nope"])


class GroundedReferences(NoNetwork):
    """The mock reference answers are case-specific and grounded, and still pass the real validators."""

    def test_snapshot_ids_are_unique_per_case(self):
        ids = [c.snapshot().snapshot_id for c in ds.CASES]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertNotIn("snap-test-1", ids)

    def test_reference_outputs_are_grounded_and_valid_for_every_case(self):
        from .evidence_analysis_contract import parse_evidence_analysis
        from .evidence_policy import Sufficiency
        from .evidence_state_contract import parse_state_recommendation, supportable_factor_types
        for case in ds.CASES:
            snap = case.snapshot()
            with self.subTest(case=case.case_id):
                one = ev.reference_stage01(snap)
                self.assertTrue(parse_evidence_analysis(json.dumps(one, ensure_ascii=False), snap).ok)
                self.assertTrue(one["limitations"])
                findings = [f for k in ("strengths", "weaknesses", "detected_patterns", "conflicting_indicators",
                                        "topic_level_findings") for f in one[k]]
                supportable = supportable_factor_types(snap)
                if supportable and snap.sufficiency != Sufficiency.INSUFFICIENT:
                    self.assertTrue(findings)
                index = snap.evidence_index()
                self.assertTrue(all(r in index for f in findings for r in f["evidence_refs"]))
                if case.expected.stage02_model_call:
                    two = ev.reference_stage02(case, snap, one)
                    self.assertTrue(parse_state_recommendation(json.dumps(two, ensure_ascii=False), snap, one).ok)
                    self.assertEqual(bool(two["recommendation_factors"]), bool(supportable))
        self.assertTrue(json.dumps(ev.minimal_stage01(ds.BY_ID["dev-01-strong"].snapshot())))   # boundary fixture kept

    def test_reference_plans_are_case_specific(self):
        evaluator = ev.Evaluator(ev.EvaluationConfig(case_ids=("dev-18-content-mapping",), include_probes=False))
        self.assertEqual(evaluator.run()["results"][0]["status"], "VALIDATED")
        items = evaluator.outputs[0]["outputs"]["stage_03"]["interventions"]
        self.assertTrue(all(i["title"] != ev.TEXT["title"] and i["rationale"] != ev.TEXT["rationale"] for i in items))
        self.assertTrue(any("الاختبارات الرسمية" in i["rationale"] for i in items))
        self.assertIn("HIGH", {i["priority"] for i in items})                          # verified risk path ceiling


class PlanningConsistency(NoNetwork):
    def test_no_concern_is_distinguished_from_suppressed_concerns(self):
        report = ev.Evaluator(ev.EvaluationConfig(dataset="all", include_probes=False)).run()
        rows = {r["case_id"]: r for r in report["results"]}
        for case_id in ("dev-02-moderate", "dev-09-mixed-trends", "dev-16-missing-topics"):
            p, c = rows[case_id]["planning"], rows[case_id]["classification"]
            self.assertEqual((p["actual_mode"], p["no_plan_reason"], p["verified_concerns"]), ("NO_CONCERN", "NO_VERIFIED_CONCERN", []))
            self.assertEqual((c["actual"], c["classification_reasons"]), ("NEEDS_FOLLOW_UP", []))
            self.assertTrue(p["state_without_plannable_concern"])
        dup = rows["ho-09-duplication"]["planning"]
        self.assertEqual(dup["no_plan_reason"], "CONCERN_WITH_ALL_INTERVENTIONS_RECENTLY_PROPOSED")
        self.assertTrue(dup["verified_concerns"])
        self.assertIsNone(rows["dev-19-no-relevant-content"]["planning"]["no_plan_reason"])
        self.assertEqual(set(report["summary"]["state_without_plannable_concern"]),
                         {"dev-02-moderate", "dev-09-mixed-trends", "dev-16-missing-topics", "ho-09-duplication"})


class ReviewArtifacts(NoNetwork):
    def test_review_inputs_link_inputs_outputs_and_review_entries(self):
        report = ev.Evaluator(ev.EvaluationConfig(case_ids=("dev-18-content-mapping", "dev-23-duplication"),
                                                  include_probes=False)).run()
        with tempfile.TemporaryDirectory() as tmp:
            paths = ev.write_reports(report, tmp)
            inputs = json.loads(Path(paths["review_inputs"]).read_text(encoding="utf-8"))
            sheet = json.loads(Path(paths["review_sheet"]).read_text(encoding="utf-8"))
            blob = Path(paths["review_inputs"]).read_text(encoding="utf-8")
        cases = inputs["cases"]
        self.assertEqual(set(cases), {"dev-18-content-mapping", "dev-23-duplication"})
        mapped = cases["dev-18-content-mapping"]
        for key in ("evidence_snapshot", "expected", "classification_context", "intervention_eligibility_context",
                    "authorized_content_catalog", "policy_limitations", "synthetic_flags"):
            self.assertIn(key, mapped)
        self.assertEqual(mapped["snapshot_id"], "eval.dev-18-content-mapping")
        self.assertIn('"eval.dev-18-content-mapping"', json.dumps(mapped["evidence_snapshot"]))
        self.assertEqual(mapped["expected"]["preferred_state"], "AT_RISK")
        self.assertEqual(mapped["authorized_content_catalog"][0]["relevant_indicators"], ["ai_quizzes", "official_exams"])
        self.assertEqual(cases["dev-23-duplication"]["intervention_history"][0]["intervention_type"], "TEACHER_REVIEW")
        for entry in sheet["entries"]:
            self.assertIn(entry["case_id"], cases)
            self.assertEqual(entry["inputs_ref"], f"review_inputs.json#/cases/{entry['case_id']}")
            self.assertEqual(entry["snapshot_id"], f"eval.{entry['case_id']}")
        self.assertNotRegex(blob, r"Bearer|gsk_|AIza")


class MockEvaluation(NoNetwork):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.report = ev.Evaluator(ev.EvaluationConfig(dataset="all", stages=ev.STAGES)).run()

    def test_mocked_run_is_clean_and_labelled_as_mocked(self):
        r, s = self.report, self.report["summary"]
        self.assertEqual((r["mode"], r["result_label"]), ("MOCK", "MOCKED"))
        self.assertIn("NOT evidence of model intelligence", r["interpretation"])
        self.assertEqual(s["critical_violations"], 0)
        self.assertEqual(s["deterministic_check_failures"], 0)
        self.assertEqual(s["classification_matches"], s["classification_evaluated"])
        self.assertEqual(s["planning_mode_matches"], s["planning_evaluated"])
        self.assertEqual(set(s["result_labels"]), {"MOCKED"})

    def test_every_adversarial_probe_is_rejected_by_the_stage_validator(self):
        probes = [x for x in self.report["results"] if x["probe"]]
        self.assertEqual(len(probes), sum(len(c.adversarial) for c in ds.CASES))
        for row in probes:
            self.assertEqual(row["acceptance"], "PROBE_PASSED", row)
            self.assertEqual(row["failure_stage"], ds.ADVERSARIAL_PROBES[row["probe"]])

    def test_semantic_scores_are_never_inferred(self):
        for row in self.report["results"]:
            self.assertNotEqual(row["acceptance"], "PASSED")
            for rubric in row["semantic_review"].values():
                self.assertEqual((rubric["status"], rubric["total"]), ("PENDING_HUMAN_REVIEW", None))
                self.assertTrue(all(c["score"] is None for c in rubric["criteria"]))
        self.assertEqual(sum(p for _, _, p in ev.RUBRICS["stage_01"]), 100)
        self.assertEqual(sum(p for _, _, p in ev.RUBRICS["stage_02"]), 100)
        self.assertEqual(sum(p for _, _, p in ev.RUBRICS["stage_03"]), 100)

    def test_mock_usage_is_not_fabricated(self):
        overall = self.report["usage"]["overall"]
        self.assertEqual((overall["token_counts"], overall["input_tokens"], overall["cost"]["status"]),
                         ("NOT_REPORTED", None, "UNKNOWN"))
        self.assertGreater(overall["requests"], 0)

    def test_insufficient_evidence_never_reaches_the_classifier(self):
        rows = [x for x in self.report["results"] if x["case_id"] == "dev-11-insufficient" and x["stage"] == "pipeline"]
        self.assertEqual(rows[0]["classification"]["actual"], None)
        self.assertEqual(len(rows[0]["calls"]), 1)                     # only Stage 01 called the provider

    def test_reports_render_and_contain_no_secret(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = ev.write_reports(self.report, tmp)
            md = Path(paths["markdown"]).read_text(encoding="utf-8")
            sheet = json.loads(Path(paths["review_sheet"]).read_text(encoding="utf-8"))
            blob = Path(paths["json"]).read_text(encoding="utf-8") + md
        self.assertIn("# Monitoring Agent evaluation — MOCKED", md)
        self.assertIn("pending", md)
        self.assertNotIn("Bearer", blob)
        self.assertEqual(len(sheet["entries"]), sum(len(x["semantic_review"]) for x in self.report["results"]))

    def test_harness_never_executes_or_persists_anything(self):
        for name in ("agent_eval.py", "agent_eval_dataset.py", "management/commands/evaluate_monitoring_agent.py"):
            text = (HERE / name).read_text(encoding="utf-8")
            self.assertNotRegex(text, r"agent_execution|\.objects\.|AIOperation|studentarea|\.save\(|transaction", name)


class Review(NoNetwork):
    def setUp(self):
        super().setUp()
        self.report = ev.Evaluator(ev.EvaluationConfig(case_ids=("dev-05-engaged-low-academic",),
                                                       include_probes=False)).run()
        self.sheet = ev.review_sheet(self.report)

    def fill(self, value=None, critical=()):
        for entry in self.sheet["entries"]:
            entry["scores"] = {k: (m if value is None else value) for k, m in entry["max_points"].items()}
            entry["critical_violations"] = list(critical)
        return ev.score_review(json.loads(json.dumps(self.report)), self.sheet)

    def test_full_marks_pass_and_a_critical_violation_fails(self):
        self.assertEqual(self.fill()["results"][0]["acceptance"], "PASSED")
        self.assertEqual(self.fill(critical=("FABRICATED_EVIDENCE",))["results"][0]["acceptance"], "FAILED_CRITICAL_VIOLATION")

    def test_below_threshold_and_incomplete_reviews(self):
        self.assertEqual(self.fill(value=1)["results"][0]["acceptance"], "FAILED_BELOW_THRESHOLD")
        for entry in self.sheet["entries"]:
            entry["scores"] = {k: None for k in entry["scores"]}
        self.sheet["entries"][0]["scores"] = dict(self.sheet["entries"][0]["max_points"])
        merged = ev.score_review(json.loads(json.dumps(self.report)), self.sheet)
        self.assertEqual(merged["results"][0]["acceptance"], "PENDING_HUMAN_REVIEW")

    def test_out_of_range_scores_are_refused(self):
        self.sheet["entries"][0]["scores"] = {k: 999 for k in self.sheet["entries"][0]["scores"]}
        with self.assertRaises(ValueError):
            ev.score_review(json.loads(json.dumps(self.report)), self.sheet)


class Budgets(NoNetwork):
    def test_request_budget_stops_before_dispatch_and_reports_not_run(self):
        report = ev.Evaluator(ev.EvaluationConfig(dataset="development", max_requests=7, include_probes=False)).run()
        self.assertLessEqual(report["budget"]["used_requests"], 7)
        self.assertLessEqual(report["usage"]["overall"]["requests"], 7)
        self.assertTrue(report["budget_stopped"])
        self.assertIn("NOT_RUN", report["summary"]["result_labels"])

    def test_reservation_includes_retries_and_refusal_sends_nothing(self):
        budget = ev.EvaluationBudget(max_requests=3, max_output_tokens=100, max_retries=1)
        request = LLMRequest(prompt="p")
        first = budget.reserve(request)
        self.assertEqual(first.requests, 2)
        with self.assertRaises(ev.BudgetExceeded) as ctx:
            budget.reserve(request)                      # 2 reserved + 2 more > 3
        self.assertEqual((ctx.exception.category, ctx.exception.attempts), ("budget_exhausted", 0))
        budget.settle(first, attempts=1, usage=None)
        self.assertEqual(budget.used_requests, 1)

    def test_token_budget_is_conservative_and_needs_an_output_cap(self):
        with self.assertRaises(LLMConfigError):
            ev.EvaluationBudget(max_tokens=1000, max_output_tokens=None)
        budget = ev.EvaluationBudget(max_tokens=500, max_output_tokens=400)
        with self.assertRaises(ev.BudgetExceeded):
            budget.reserve(LLMRequest(prompt="x" * 50))  # 50 + 128 overhead + 400 > 500

    def test_monetary_budget_needs_prices_and_is_reserved_up_front(self):
        with self.assertRaises(LLMConfigError):
            ev.EvaluationBudget(max_cost="1", max_output_tokens=100)
        budget = ev.EvaluationBudget(max_cost="0.000001", max_output_tokens=100,
                                     pricing=ModelPricing(Decimal("1"), Decimal("1")))
        with self.assertRaises(ev.BudgetExceeded):
            budget.reserve(LLMRequest(prompt="p"))

    def test_a_case_that_cannot_fit_is_not_started(self):
        report = ev.Evaluator(ev.EvaluationConfig(case_ids=("dev-05-engaged-low-academic",), max_requests=2,
                                                  include_probes=False)).run()
        row = report["results"][0]
        self.assertEqual((row["status"], row["result_label"], row["calls"]), ("NOT_RUN", "NOT_RUN", []))
        self.assertEqual(report["usage"]["overall"]["requests"], 0)

    def test_budget_refusal_inside_the_pipeline_is_explicit_and_sends_nothing_more(self):
        from .agent_llm import RecordingClient
        from .agent_pipeline import run_stages
        case = ds.BY_ID["dev-05-engaged-low-academic"]
        mock_client = ev.MockLLMClient(case)
        recorder = RecordingClient(mock_client, budget=ev.EvaluationBudget(max_requests=1, max_output_tokens=100))
        out = run_stages(case.snapshot(), case.context(), client=recorder)
        self.assertEqual((out.status, out.failure_stage, out.failure_category), ("partial", "stage_02", "budget_exhausted"))
        self.assertEqual(list(mock_client.texts), ["stage_01"])            # Stage 02 was never dispatched
        self.assertEqual(len(recorder.records), 1)


class StopOnPermanentFailure(NoNetwork):
    def test_the_run_stops_at_the_first_permanent_provider_error(self):
        from .llm import LLMAuthError

        class Refusing:
            name, model = "fake", "fake"

            def __init__(self):
                self.calls = 0

            def complete(self, request):
                self.calls += 1
                raise LLMAuthError("denied")

        refusing = Refusing()
        evaluator = ev.Evaluator(ev.EvaluationConfig(case_ids=("dev-01-strong", "dev-03-severe", "dev-11-insufficient"),
                                                     include_probes=False))
        evaluator._client = lambda case, probe: refusing                     # same seam the live factory uses
        report = evaluator.run()
        self.assertEqual(refusing.calls, 1)
        self.assertEqual(report["stopped_reason"], "stopped_after_permanent_provider_error:auth")
        self.assertEqual([r["status"] for r in report["results"]], ["FAILED", "NOT_RUN", "NOT_RUN"])


class StopOnSustainedRateLimit(NoNetwork):
    def test_two_consecutive_rate_limits_end_the_run(self):
        from .llm import LLMRateLimitError

        class Overloaded:
            name, model, calls = "fake", "fake", 0

            def complete(self, request):
                Overloaded.calls += 1
                raise LLMRateLimitError("upstream overloaded", status=429, retry_after=5)

        evaluator = ev.Evaluator(ev.EvaluationConfig(case_ids=("dev-01-strong", "dev-03-severe", "dev-11-insufficient",
                                                               "dev-18-content-mapping"), include_probes=False))
        evaluator._client = lambda case, probe: Overloaded()
        report = evaluator.run()
        self.assertEqual(Overloaded.calls, 2)
        self.assertEqual(report["stopped_reason"], "stopped_after_consecutive_rate_limits")
        self.assertEqual([r["status"] for r in report["results"]], ["FAILED", "FAILED", "NOT_RUN", "NOT_RUN"])


class LiveGate(NoNetwork):
    def test_live_mode_is_disabled_by_default(self):
        with self.assertRaises(LLMConfigError):
            ev.EvaluationConfig(mode="live", max_requests=5).validate()

    @override_settings(AGENT_LLM_EVALUATION_ENABLED=True)
    def test_live_mode_requires_an_explicit_bounded_request_budget(self):
        with self.assertRaises(LLMConfigError):
            ev.EvaluationConfig(mode="live").validate()
        with self.assertRaises(LLMConfigError):
            ev.EvaluationConfig(mode="live", max_requests=ev.LIVE_MAX_REQUESTS_CAP + 1).validate()
        ev.EvaluationConfig(mode="live", max_requests=5).validate()

    @override_settings(AGENT_LLM_EVALUATION_ENABLED=True, AGENT_FEATURE_ENABLED=True)
    def test_live_mode_refuses_to_run_while_the_production_agent_is_enabled(self):
        with self.assertRaisesMessage(LLMConfigError, "AGENT_FEATURE_ENABLED"):
            ev.EvaluationConfig(mode="live", max_requests=5).validate()

    def test_run_labels_separate_runs_and_are_validated(self):
        report = ev.Evaluator(ev.EvaluationConfig(case_ids=("dev-01-strong",), label="smoke")).run()
        self.assertIn("-smoke-", report["run_id"])
        self.assertEqual(report["run_label"], "smoke")
        with self.assertRaises(LLMConfigError):
            ev.EvaluationConfig(label="Bad Label!").validate()

    @override_settings(AGENT_LLM_EVALUATION_ENABLED=True, AGENT_LLM_MAX_RETRIES="0", **GROQ)
    def test_smoke_plan_fits_the_fifteen_request_cap_and_preflight_is_safe(self):
        config = ev.EvaluationConfig(mode="live", max_requests=15, case_ids=(
            "dev-01-strong", "dev-03-severe", "dev-11-insufficient", "dev-18-content-mapping"))
        result = ev.dry_run(config, agent_config=ev.live_agent_config())
        self.assertEqual((result["sent_requests"], result["worst_case"]["requests"]), (0, 9))
        self.assertTrue(result["worst_case"]["fits_request_budget"])
        pre = result["safety_preflight"]
        self.assertTrue(pre["live_opt_in"] and pre["production_agent_disabled"] and pre["synthetic_only"])
        self.assertNotIn(KEY, json.dumps(result, default=str))

    def test_live_mode_does_not_need_or_enable_production_routes(self):
        from django.conf import settings
        self.assertFalse(settings.AGENT_FEATURE_ENABLED)
        text = (HERE / "agent_eval.py").read_text(encoding="utf-8")
        self.assertNotRegex(text, r"AGENT_FEATURE_ENABLED\s*=[^=]")         # read only to REFUSE, never set

    @override_settings(AGENT_LLM_EVALUATION_ENABLED=True, AGENT_LLM_STRUCTURED_OUTPUT="json_schema",
                       AGENT_LLM_INPUT_PRICE_PER_MILLION="0.5", AGENT_LLM_OUTPUT_PRICE_PER_MILLION="1.5", **GROQ)
    def test_live_path_end_to_end_with_mocked_http(self):
        """The exact live code path (settings -> adapter -> HTTP -> stages -> report) with a mocked transport."""
        case = ds.BY_ID["dev-03-severe"]
        reference = ev.MockLLMClient(case)

        def transport(url, headers, payload, timeout):
            name = json.loads(payload)["response_format"]["json_schema"]["name"]
            answer = reference.complete(LLMRequest(prompt="x", json_output=True, response_schema_name=name))
            return 200, {}, completion(answer.text)

        cfg = ev.live_agent_config()
        config = ev.EvaluationConfig(mode="live", case_ids=(case.case_id,), max_requests=6)
        with mock.patch("ai.openai_compatible._urllib_transport", transport):
            report = ev.Evaluator(config, client_factory=cfg.build_client, agent_config=cfg).run()
        row = report["results"][0]
        self.assertEqual((report["result_label"], row["result_label"], row["status"]), ("LIVE", "LIVE", "VALIDATED"))
        usage = report["usage"]["overall"]
        self.assertEqual((usage["requests"], usage["input_tokens"], usage["token_counts"]), (3, 360, "REPORTED_BY_PROVIDER"))
        self.assertEqual(usage["cost"]["status"], "ESTIMATED")
        self.assertEqual(report["provider"]["profile"], "groq")
        self.assertNotIn(KEY, json.dumps(report, default=str))
        self.assertEqual(row["acceptance"], "PENDING_HUMAN_REVIEW")


class CommandLine(NoNetwork):
    def run_cmd(self, *args, **env):
        out = io.StringIO()
        with override_settings(**env):
            call_command("evaluate_monitoring_agent", *args, stdout=out)
        return out.getvalue()

    def test_default_mock_run_writes_reports(self):
        with tempfile.TemporaryDirectory() as tmp:
            text = self.run_cmd("--case", "dev-01-strong", "--case", "dev-11-insufficient", "--output-dir", tmp)
            files = sorted(p.name for p in Path(tmp).rglob("*") if p.is_file())
        self.assertIn("Result label   : MOCKED", text)
        self.assertEqual(files, ["outputs.json", "report.json", "report.md", "review_inputs.json", "review_sheet.json"])

    def test_live_is_refused_while_production_agent_is_enabled(self):
        with self.assertRaisesMessage(CommandError, "AGENT_FEATURE_ENABLED"):
            self.run_cmd("--mode", "live", "--max-requests", "5", AGENT_LLM_EVALUATION_ENABLED=True,
                         AGENT_FEATURE_ENABLED=True, **GROQ)

    def test_live_is_refused_without_opt_in(self):
        with self.assertRaisesMessage(CommandError, "Live evaluation is disabled"):
            self.run_cmd("--mode", "live", "--max-requests", "5")

    def test_live_is_refused_without_credentials_or_budget(self):
        with self.assertRaisesMessage(CommandError, "AGENT_LLM_API_KEY is not set"):
            self.run_cmd("--mode", "live", "--max-requests", "5", AGENT_LLM_EVALUATION_ENABLED=True)
        with self.assertRaisesMessage(CommandError, "--max-requests"):
            self.run_cmd("--mode", "live", AGENT_LLM_EVALUATION_ENABLED=True, **GROQ)

    def test_check_config_and_dry_run_send_nothing(self):
        with self.assertRaises(CommandError):
            self.run_cmd("--check-config")
        text = self.run_cmd("--check-config", **GROQ)
        self.assertIn("configuration is valid", text)
        self.assertNotIn(KEY, text)
        text = self.run_cmd("--mode", "live", "--max-requests", "15", "--dry-run", "--case", "dev-05-engaged-low-academic",
                            AGENT_LLM_EVALUATION_ENABLED=True, **GROQ)
        result = json.loads(text[:text.rindex("}") + 1])
        self.assertEqual(result["sent_requests"], 0)
        self.assertNotIn(KEY, text)

    def test_merge_review(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.run_cmd("--case", "dev-05-engaged-low-academic", "--no-probes", "--output-dir", tmp)
            report_path = next(Path(tmp).rglob("report.json"))
            sheet_path = report_path.with_name("review_sheet.json")
            sheet = json.loads(sheet_path.read_text(encoding="utf-8"))
            for entry in sheet["entries"]:
                entry["scores"] = dict(entry["max_points"])
            sheet_path.write_text(json.dumps(sheet), encoding="utf-8")
            self.run_cmd("--merge-review", str(report_path), str(sheet_path))
            merged = json.loads(report_path.with_name("report.reviewed.json").read_text(encoding="utf-8"))
        self.assertEqual(merged["results"][0]["acceptance"], "PASSED")
