"""Section 23 synthetic scenarios and the production-isolation / activation boundary (Section 22).

SYNTHETIC CAPABILITY TESTS. Every scenario here is invented in ai/evidence_testing.py to exercise the contract. None of
them is evidence of educational effectiveness, and none corresponds to data a production source produces today (no
collector, no topic source and no historical aggregate exists yet). Mocked-provider tests elsewhere say nothing about
how a real model would analyse these scenarios."""
import ast
import pathlib

from django.test import SimpleTestCase

from . import evidence_testing as fx
from .evidence_analysis_contract import REQUIRED_STATUS
from .evidence_analysis_prompt import build_evidence_analysis_prompt
from .evidence_policy import ConflictStatus, Eligibility, PerformanceLevel, Sufficiency, permits_state_recommendation
from .evidence_testing import AT, EX, QZ, RE, VI, as_json, empty_output, limitation, topic_finding
from .evidence_analysis_contract import parse_evidence_analysis

H, M, L = Sufficiency.HIGH, Sufficiency.MODERATE, Sufficiency.LOW

# Independent expectations (derived from the approved rules by hand, not from the code under test).
EXPECTED_SUFFICIENCY = {
    "high_academic_and_engagement": H, "moderate_academic": H, "severe_academic_weakness": H,
    "strong_engagement_weak_academic": H, "strong_academic_weak_engagement": H, "material_academic_conflict": M,
    "unknown_academic_comparability": M, "resolved_discrepancy": H, "one_eligible_academic_only": L,
    "eligible_academic_and_engagement": M, "missing_academic": L, "limited_academic": L, "missing_video": H,
    "missing_history": H, "invalid_evidence": M, "stale_evidence": M, "missing_topic_evidence": H,
    "explicit_topic_evidence": M, "prompt_injection": M,
}
REQUIRED_SCENARIOS = tuple(EXPECTED_SUFFICIENCY)


class ScenarioRegistry(SimpleTestCase):
    def test_every_required_scenario_exists(self):
        self.assertEqual(set(fx.SCENARIOS), set(REQUIRED_SCENARIOS))
        self.assertEqual(len(REQUIRED_SCENARIOS), 19)
        for name, build in fx.SCENARIOS.items():
            self.assertTrue(callable(build), name)

    def test_sufficiency_of_each_scenario(self):
        for name, build in fx.SCENARIOS.items():
            with self.subTest(scenario=name):
                self.assertEqual(build().sufficiency, EXPECTED_SUFFICIENCY[name])

    def test_each_scenario_builds_serialises_and_produces_a_prompt(self):
        for name, build in fx.SCENARIOS.items():
            with self.subTest(scenario=name):
                snap = build()
                self.assertEqual(snap.to_json(), build().to_json())                     # deterministic
                prompt = build_evidence_analysis_prompt(snap)
                self.assertIn(snap.snapshot_id, prompt.user)

    def test_each_scenario_accepts_its_empty_analysis_and_rejects_the_wrong_status(self):
        for name, build in fx.SCENARIOS.items():
            snap = build()
            status = REQUIRED_STATUS[snap.sufficiency]
            wrong = next(s for s in ("COMPLETED", "LIMITED_ANALYSIS", "INSUFFICIENT_DATA") if s != status)
            with self.subTest(scenario=name):
                self.assertTrue(parse_evidence_analysis(as_json(empty_output(snap)), snap).ok)
                self.assertFalse(parse_evidence_analysis(as_json(empty_output(snap, wrong)), snap).ok)

    def test_fixtures_are_synthetic_only(self):
        for name, build in fx.SCENARIOS.items():
            self.assertIn("synthetic", build().context.scope.environment_ref, name)       # opaque, invented references


class ScenarioContent(SimpleTestCase):
    def levels(self, snap):
        return {i.indicator: i.performance_level for i in snap.indicators}

    def test_high_academic_and_engagement(self):
        lv = self.levels(fx.high_academic_and_engagement())
        self.assertEqual([lv[EX], lv[QZ], lv[AT], lv[RE], lv[VI]], [PerformanceLevel.HIGH] * 5)

    def test_moderate_academic(self):
        lv = self.levels(fx.moderate_academic())
        self.assertEqual((lv[EX], lv[QZ]), (PerformanceLevel.MODERATE, PerformanceLevel.MODERATE))

    def test_severe_academic_weakness(self):
        snap = fx.severe_academic_weakness()
        self.assertEqual((snap.indicator(EX).value_percent, snap.indicator(QZ).value_percent), (20, 15))
        self.assertEqual({self.levels(snap)[EX], self.levels(snap)[QZ]}, {PerformanceLevel.LOW})
        self.assertEqual(snap.conflict.status, ConflictStatus.NONE)           # weak on both: consistent, not conflicting

    def test_engagement_versus_academic_discrepancies_are_not_academic_conflicts(self):
        for build in (fx.high_attendance_low_academic, fx.low_attendance_high_academic):
            snap = build()
            self.assertEqual(snap.conflict.status, ConflictStatus.NONE)
            self.assertEqual(snap.sufficiency, H)

    def test_conflict_family(self):
        self.assertEqual(fx.conflicting_exam_quiz().conflict.status, ConflictStatus.DETECTED)
        self.assertEqual(fx.unknown_comparability().conflict.status, ConflictStatus.UNKNOWN)
        self.assertEqual(fx.resolved_discrepancy().conflict.status, ConflictStatus.RESOLVED)
        self.assertEqual(fx.unknown_comparability().sufficiency, M)
        self.assertEqual(fx.resolved_discrepancy().sufficiency, H)

    def test_one_eligible_academic_indicator_alone_is_low(self):
        snap = fx.one_academic_only()
        self.assertEqual((snap.indicator(EX).eligibility, snap.sufficiency), (Eligibility.ELIGIBLE, L))

    def test_limited_missing_invalid_and_stale_evidence(self):
        self.assertTrue(all(fx.limited_academic().indicator(i).eligibility == Eligibility.LIMITED for i in (EX, QZ)))
        self.assertEqual(fx.missing_academic().indicator(EX).eligibility, Eligibility.MISSING)
        self.assertEqual(fx.missing_video().indicator(VI).eligibility, Eligibility.MISSING)
        self.assertEqual(fx.invalid_evidence().indicator(EX).eligibility, Eligibility.INVALID)
        self.assertEqual(fx.stale_evidence().indicator(EX).eligibility, Eligibility.STALE)
        self.assertEqual(fx.stale_evidence().indicator(EX).performance_level, PerformanceLevel.UNKNOWN)

    def test_missing_video_does_not_stop_the_analysis(self):
        snap = fx.missing_video()
        self.assertIn(("MISSING_DATA", (VI,)), [(lim.code, lim.indicators) for lim in snap.limitations])
        self.assertEqual(snap.indicator(RE).eligibility, Eligibility.ELIGIBLE)
        out = empty_output(snap)
        out["limitations"] = [limitation("MISSING_DATA", VI, description="لا تتوفر بيانات إكمال الفيديو.")]
        self.assertTrue(parse_evidence_analysis(as_json(out), snap).ok)

    def test_missing_history_leaves_temporal_findings_unsupported(self):
        snap = fx.missing_history()
        self.assertTrue(all(t.evidence_id is None for t in snap.trends))
        self.assertIn("MISSING_HISTORY", [lim.code for lim in snap.limitations])


class TopicScenarios(SimpleTestCase):
    def test_missing_topic_evidence_keeps_topic_findings_empty_and_reports_the_limitation(self):
        snap = fx.missing_topic_evidence()
        self.assertEqual(snap.to_dict()["topic_level_evidence"], {"status": "UNAVAILABLE", "items": []})
        self.assertIn("MISSING_TOPIC_EVIDENCE", [lim.code for lim in snap.limitations])
        out = empty_output(snap)
        out["limitations"] = [limitation("MISSING_TOPIC_EVIDENCE", description="لا تتوفر أدلة على مستوى الموضوعات.")]
        self.assertTrue(parse_evidence_analysis(as_json(out), snap).ok)
        out["topic_level_findings"] = [topic_finding("F001", "topic.fractions", "WEAKNESS", "ev.topic.1")]
        self.assertFalse(parse_evidence_analysis(as_json(out), snap).ok)

    def test_aggregate_scores_never_create_topic_evidence(self):
        for name in ("severe_academic_weakness", "missing_topic_evidence", "material_academic_conflict"):
            self.assertEqual(fx.SCENARIOS[name]().topics, (), name)

    def test_explicit_synthetic_topic_evidence_exercises_the_contract(self):
        snap = fx.explicit_topic_evidence()
        self.assertEqual([t.topic_ref for t in snap.topics], ["topic.fractions", "topic.geometry", "topic.algebra"])
        out = empty_output(snap)
        out["topic_level_findings"] = [topic_finding("F001", "topic.fractions", "WEAKNESS", "ev.topic.1")]
        self.assertTrue(parse_evidence_analysis(as_json(out), snap).ok)
        self.assertNotIn("MISSING_TOPIC_EVIDENCE", [lim.code for lim in snap.limitations])


class ActivationBoundary(SimpleTestCase):
    """Section 22: the activation architecture is documented, NOT implemented. These tests pin what is true today."""

    def test_only_moderate_and_high_may_support_a_future_state_recommendation(self):
        self.assertEqual({s: permits_state_recommendation(s) for s in Sufficiency},
                         {Sufficiency.INSUFFICIENT: False, Sufficiency.LOW: False, Sufficiency.MODERATE: True, Sufficiency.HIGH: True})

    def test_scenarios_with_low_or_insufficient_evidence_would_block_state_classification(self):
        blocked = {n for n, b in fx.SCENARIOS.items() if not permits_state_recommendation(b().sufficiency)}
        self.assertEqual(blocked, {"one_eligible_academic_only", "missing_academic", "limited_academic"})
        self.assertFalse(permits_state_recommendation(fx.nothing_supplied().sufficiency))

    def test_no_new_billing_capability_exists(self):
        from billing import capabilities
        self.assertEqual(capabilities.ALL_CAPABILITIES, frozenset({"ai.quiz_from_video", "ai.video_content_chat", "ai.performance_analysis"}))
        self.assertEqual(capabilities.AI_PERFORMANCE_ANALYSIS, "ai.performance_analysis")

    def test_no_production_operation_kind_or_gate_was_added(self):
        from .models import AIOperation
        from .processing import GATED_KIND_CAPABILITIES
        self.assertEqual({k.value for k in AIOperation.Kind}, {"assistant", "state_recommendation", "quiz_generation", "monitoring_agent"})
        self.assertEqual({k.value for k in GATED_KIND_CAPABILITIES}, {"state_recommendation", "quiz_generation"})

    def test_the_agent_flag_exists_and_is_off_by_default(self):
        # Stage 04 introduced the single global flag. It is read from the environment and defaults to False; the test
        # settings never set it, so it must be False here.
        from django.conf import settings
        self.assertFalse(getattr(settings, "AGENT_FEATURE_ENABLED", None) is not False)

    def test_nothing_outside_the_evidence_modules_imports_them(self):
        backend = pathlib.Path(__file__).resolve().parent.parent
        own = {p.name for p in pathlib.Path(__file__).parent.glob("*evidence_*.py")} | {p.name for p in pathlib.Path(__file__).parent.glob("agent_*.py")} | {p.name for p in pathlib.Path(__file__).parent.glob("test_agent_*.py")}
        offenders = []
        for path in backend.rglob("*.py"):
            if path.name in own or "migrations" in path.parts or "venv" in path.parts:
                continue
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"))
            except (SyntaxError, UnicodeDecodeError):
                continue
            for node in ast.walk(tree):
                names = []
                if isinstance(node, ast.ImportFrom):
                    names = [node.module or ""] + [a.name for a in node.names]
                elif isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                if any("evidence_analysis" in n or "evidence_policy" in n or "evidence_snapshot" in n or "evidence_aggregation" in n
                       or "evidence_testing" in n for n in names):
                    offenders.append(str(path.relative_to(backend)))
        self.assertEqual(offenders, [])

    def test_production_modules_never_import_the_synthetic_fixtures(self):
        for path in pathlib.Path(__file__).parent.glob("evidence_*.py"):
            if path.name == "evidence_testing.py":
                continue
            self.assertNotIn("evidence_testing", path.read_text(encoding="utf-8"), path.name)


class PolicyVersionConsistency(SimpleTestCase):
    """Policy 1.2.0 is defined ONCE and carried everywhere that consumes it."""

    def test_every_scenario_carries_the_same_policy_version_through_snapshot_prompt_and_policy_block(self):
        import json
        from .evidence_policy import DEFAULT_POLICY, POLICY_VERSION
        self.assertEqual(POLICY_VERSION, "1.2.0")
        for name, build in fx.SCENARIOS.items():
            snap = build()
            prompt = build_evidence_analysis_prompt(snap)
            with self.subTest(scenario=name):
                self.assertEqual(snap.policy.version, POLICY_VERSION)
                self.assertEqual(snap.to_dict()["policy_version"], POLICY_VERSION)
                self.assertEqual(json.loads(prompt.policy_block)["policy_version"], POLICY_VERSION)
                self.assertEqual(json.loads(prompt.snapshot_block)["policy_version"], POLICY_VERSION)
                self.assertEqual(empty_output(snap)["policy_version"], POLICY_VERSION)
        self.assertEqual(DEFAULT_POLICY.version, POLICY_VERSION)

    def test_no_other_module_hard_codes_the_policy_version_or_the_collector_numbers(self):
        pkg = pathlib.Path(__file__).parent
        for path in sorted(pkg.glob("evidence_*.py")):
            if path.name in ("evidence_policy.py", "evidence_testing.py"):
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            literals = {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant)}
            self.assertNotIn("1.2.0", literals, path.name)
            self.assertNotIn("1.1.0", literals, path.name)

    def test_the_approved_collector_numbers_live_only_in_the_policy_module(self):
        pkg = pathlib.Path(__file__).parent
        for path in sorted(pkg.glob("evidence_*.py")):
            if path.name in ("evidence_policy.py", "evidence_testing.py"):
                continue
            numbers = {n.value for n in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
                       if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)) and not isinstance(n.value, bool)}
            self.assertFalse(numbers & {95, 72, 14, 30, 60}, (path.name, numbers & {95, 72, 14, 30, 60}))   # thresholds / windows / hours

    def test_the_old_version_is_not_accepted(self):
        snap = fx.moderate_academic()
        self.assertFalse(parse_evidence_analysis(as_json({**empty_output(snap), "policy_version": "1.1.0"}), snap).ok)
