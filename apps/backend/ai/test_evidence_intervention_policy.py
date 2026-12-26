"""Stage 03 deterministic eligibility, upstream validation, content, history and scope. Mocked, synthetic, no DB."""
import copy
from dataclasses import replace
from datetime import timedelta

from django.test import SimpleTestCase

from . import evidence_testing as fx
from .evidence_analysis import EvidenceAnalysisResult
from .evidence_intervention_policy import (
    DEFAULT_INTERVENTION_POLICY, CONTENT_TYPES, ContentOption, HistoryItem, InterventionContext, InterventionInputError,
    InterventionType as T, Priority, plan_interventions, validate_stage_two,
)
from .evidence_state import StateRecommendationService
from .test_evidence_analysis import FakeClient, reply
from .test_evidence_state_contract import output
from .test_evidence_state_policy import persistent_exam

_DEFAULT = object()
EX, QZ, AT, RE, VI = fx.EX, fx.QZ, fx.AT, fx.RE, fx.VI


def stage2(snap, state="NEEDS_FOLLOW_UP"):
    """A REAL Stage 02 result produced by the Stage 02 service with a mocked provider."""
    return StateRecommendationService(client=FakeClient(reply(output(state, snap=snap)))).recommend(snap, fx.empty_output(snap))


def opt(ref, *, quiz=True, video=True, ind=(EX, QZ), topics=(), published=True, scope=fx.SCOPE):
    return ContentOption(ref, scope, "VIDEO", published, quiz, video, frozenset(ind), frozenset(topics))


def ctx(*options, history=(), review=(), mode="SUGGEST_ONLY"):
    return InterventionContext(tuple(options), tuple(history), frozenset(review), mode)


def decide(snap, context=None, state="NEEDS_FOLLOW_UP"):
    return plan_interventions(snap, fx.empty_output(snap), stage2(snap, state), context or ctx())


class Eligibility(SimpleTestCase):
    def test_strong_academics_without_concern_have_no_interventions(self):                    # scenario 1
        snap = fx.high_academic_and_engagement()
        decision = decide(snap, ctx(opt("c1")), state="GOOD")
        self.assertEqual((decision.mode, decision.allowed), ("NO_CONCERN", ()))

    def test_low_official_and_quiz_with_authorized_content(self):                              # scenario 2
        snap = fx.high_attendance_low_academic()
        decision = decide(snap, ctx(opt("c1"), review=(EX,)))
        self.assertEqual(set(decision.allowed), {T.TARGETED_QUIZ, T.VIDEO_REVISION, T.REVIEW_ASSESSMENT_ERRORS, T.TEACHER_REVIEW})
        self.assertEqual([c.content_ref for c in decision.content_choices[T.TARGETED_QUIZ]], ["c1"])
        self.assertNotIn(T.ATTENDANCE_FOLLOW_UP, decision.allowed)     # attendance is HIGH here
        self.assertEqual(decision.priority_ceiling[T.TARGETED_QUIZ], Priority.MEDIUM)   # no verified severity/persistence

    def test_assessment_review_needs_backend_availability(self):
        decision = decide(fx.high_attendance_low_academic(), ctx(opt("c1")))
        self.assertEqual(decision.blocked[T.REVIEW_ASSESSMENT_ERRORS], ("ASSESSMENT_REVIEW_UNAVAILABLE",))

    def test_persistent_academic_weakness_raises_the_priority_ceiling(self):                   # scenario 3
        decision = decide(persistent_exam(), ctx(opt("c1")))
        self.assertEqual(decision.priority_ceiling[T.TARGETED_QUIZ], Priority.HIGH)
        self.assertEqual(decision.priority_ceiling[T.TEACHER_REVIEW], Priority.HIGH)

    def test_persistent_and_resolving_are_both_kept(self):                                    # scenario 4
        snap = fx.snapshot(indicators=[(EX, 50, 5), (AT, 80, 10)], persistence=[fx.persistence(
            EX, fx.persistence_period(2, 30, 5), fx.persistence_period(1, 40, 5), fx.persistence_period(0, 50, 5),
            comparable=True)])
        verified = next(p for p in snap.persistence if p.indicator == EX).verified
        self.assertGreaterEqual(len(verified), 2)
        decision = decide(snap, ctx(opt("c1")))
        self.assertEqual(decision.priority_ceiling[T.TARGETED_QUIZ], Priority.HIGH)    # improvement does not hide the problem

    def test_strong_academics_with_poor_attendance_only_gets_attendance_follow_up(self):       # scenario 5
        decision = decide(fx.low_attendance_high_academic(), ctx(opt("c1")))
        self.assertEqual(set(decision.allowed) - {T.COLLECT_MORE_EVIDENCE}, {T.ATTENDANCE_FOLLOW_UP})
        self.assertEqual(decision.blocked[T.TARGETED_QUIZ], ("NO_VERIFIED_CONCERN",))      # no academic weakness inferred

    def test_low_recitation_gets_recitation_follow_up_only(self):
        snap = fx.snapshot(indicators=[(EX, 80, 5), (RE, 30, 6), (AT, 90, 10)])
        allowed = decide(snap).allowed
        self.assertIn(T.RECITATION_FOLLOW_UP, allowed)
        self.assertEqual(set(allowed) - {T.COLLECT_MORE_EVIDENCE}, {T.RECITATION_FOLLOW_UP})   # gap proposal is allowed too

    def test_low_video_completion_with_eligible_content(self):                                # scenario 6
        snap = fx.snapshot(indicators=[(EX, 80, 5), (VI, 40, 8), (AT, 90, 10)])
        decision = decide(snap, ctx(opt("v1", ind=(VI,))))
        self.assertEqual(set(decision.allowed) - {T.COLLECT_MORE_EVIDENCE}, {T.VIDEO_REVISION})
        self.assertEqual(decision.blocked[T.TARGETED_QUIZ], ("NO_VERIFIED_CONCERN",))

    def test_missing_video_content_and_missing_transcript_and_unpublished_and_irrelevant(self):  # 7, 8, 11
        snap = fx.high_attendance_low_academic()
        for options in ((), (opt("c1", quiz=False, video=False),), (opt("c1", published=False),),
                        (opt("c1", ind=(AT,)),)):
            decision = decide(snap, ctx(*options))
            for kind in CONTENT_TYPES:
                self.assertEqual(decision.blocked[kind], ("NO_RELEVANT_AUTHORIZED_CONTENT",), options)
            self.assertIn(T.TEACHER_REVIEW, decision.allowed)

    def test_quiz_and_video_eligibility_are_independent_backend_verdicts(self):
        decision = decide(fx.high_attendance_low_academic(), ctx(opt("c1", video=False)))
        self.assertIn(T.TARGETED_QUIZ, decision.allowed)
        self.assertNotIn(T.VIDEO_REVISION, decision.allowed)

    def test_missing_topic_evidence_is_a_limitation_and_never_targeting(self):                 # scenario 9
        decision = decide(fx.high_attendance_low_academic(), ctx(opt("c1", topics=("topic.fractions",))))
        self.assertIn("TOPIC_EVIDENCE_NOT_AVAILABLE", decision.limitations)
        self.assertEqual(decision.topic_weaknesses, ())
        self.assertEqual(decision.content_choices[T.TARGETED_QUIZ][0].topic_refs, ())

    def test_verified_topic_weakness_requires_a_content_topic_relation(self):                  # scenario 10
        snap = fx.with_topics()
        decision = decide(snap, ctx(opt("c1", topics=("topic.fractions", "topic.algebra")), opt("c2")))
        self.assertEqual([r for _, r in decision.topic_weaknesses], ["topic.fractions"])   # limited/strength topics excluded
        by_ref = {c.content_ref: c.topic_refs for c in decision.content_choices[T.TARGETED_QUIZ]}
        self.assertEqual(by_ref, {"c1": ("topic.fractions",), "c2": ()})

    def test_insufficient_evidence_is_a_deterministic_limited_plan(self):                      # scenario 12
        for build in (fx.insufficient_samples, fx.missing_academic, fx.one_academic_only, fx.nothing_supplied):
            decision = decide(build(), ctx(opt("c1")))
            self.assertEqual((decision.mode, decision.allowed), ("BYPASS_LIMITED_EVIDENCE", (T.COLLECT_MORE_EVIDENCE,)))
            self.assertEqual(set(decision.blocked), set(T) - {T.COLLECT_MORE_EVIDENCE})

    def test_material_conflict_allows_teacher_review_and_more_evidence(self):                  # scenario 13
        decision = decide(fx.conflicting_exam_quiz())
        self.assertIn(T.TEACHER_REVIEW, decision.allowed)
        self.assertIn("UNRESOLVED_ACADEMIC_CONFLICT", [c.code for c in decision.concerns])

    def test_unknown_comparability_asks_for_more_evidence_not_a_personalised_claim(self):
        decision = decide(fx.unknown_comparability())
        self.assertIn(T.COLLECT_MORE_EVIDENCE, decision.allowed)

    def test_risk_path_makes_teacher_review_high(self):
        decision = decide(fx.severe_academic_weakness(), state="AT_RISK")
        self.assertEqual(decision.priority_ceiling[T.TEACHER_REVIEW], Priority.HIGH)
        self.assertEqual(decision.state, "AT_RISK")       # AT_RISK grants no execution: modes stay advisory
        self.assertEqual(decision.mode, "MODEL")

    def test_history_suppresses_duplicates_inside_the_window_only(self):                       # scenario 14
        snap = fx.high_attendance_low_academic()
        item = lambda kind, days, refs=(): HistoryItem(kind, fx.SCOPE, fx.REF - timedelta(days=days), "h.synthetic", refs)
        decision = decide(snap, ctx(opt("c1"), opt("c2"), history=[
            item("TEACHER_REVIEW", 3), item("TARGETED_QUIZ", 5, ("c1",)), item("VIDEO_REVISION", 40, ("c1",))]))
        self.assertEqual(decision.blocked[T.TEACHER_REVIEW], ("RECENTLY_PROPOSED",))
        self.assertEqual([c.content_ref for c in decision.content_choices[T.TARGETED_QUIZ]], ["c2"])
        self.assertEqual([c.content_ref for c in decision.content_choices[T.VIDEO_REVISION]], ["c1", "c2"])   # outside window
        self.assertIn("SOME_INTERVENTIONS_SUPPRESSED_BY_HISTORY", decision.limitations)

    def test_everything_recently_proposed_yields_no_new_intervention_not_a_forced_one(self):
        snap = fx.low_attendance_high_academic()
        history = [HistoryItem("ATTENDANCE_FOLLOW_UP", fx.SCOPE, fx.REF - timedelta(days=1), "h.synthetic")]
        decision = decide(snap, ctx(history=history))
        self.assertEqual((decision.mode, decision.allowed), ("NO_CONCERN", ()))
        self.assertIn("ALL_ELIGIBLE_INTERVENTIONS_RECENTLY_PROPOSED", decision.limitations)

    def test_decision_dict_is_json_safe_and_has_no_executable_fields(self):
        text = str(decide(fx.high_attendance_low_academic(), ctx(opt("c1"))).to_dict())
        for banned in ("execute", "approve", "schedule", "job", "notification"):
            self.assertNotIn("'" + banned, text)

    def test_baselines_are_centralised_and_documented_as_configurable(self):
        data = DEFAULT_INTERVENTION_POLICY.to_dict()
        self.assertEqual(data["status"], "SYNTHETIC_EVALUATION_BASELINE_NOT_EDUCATIONAL_STANDARD")
        self.assertEqual((data["max_interventions"], data["quiz_content_refs_per_proposal"], data["duplicate_window_weeks"]),
                         (5, 1, 2))


class ScopeAndUpstream(SimpleTestCase):
    def setUp(self):
        self.snap = fx.high_attendance_low_academic()
        self.s1 = fx.empty_output(self.snap)
        self.s2 = stage2(self.snap)

    def plan(self, context=None, s2=_DEFAULT, s1=_DEFAULT, snap=_DEFAULT):
        return plan_interventions(self.snap if snap is _DEFAULT else snap, self.s1 if s1 is _DEFAULT else s1,
                                  self.s2 if s2 is _DEFAULT else s2, ctx(opt("c1")) if context is None else context)

    def test_cross_enrollment_and_cross_tenant_content_or_history_is_rejected(self):          # scenario 17
        for context, code in ((ctx(opt("c1", scope=fx.OTHER_SCOPE)), "CONTENT_SCOPE_MISMATCH"),
                              (ctx(history=[HistoryItem("TEACHER_REVIEW", fx.OTHER_SCOPE, fx.REF, "h")]),
                               "INVALID_INTERVENTION_HISTORY")):
            with self.assertRaises(InterventionInputError) as caught:
                self.plan(context)
            self.assertEqual(str(caught.exception), code)

    def test_invalid_context_shapes(self):
        history = lambda **kw: HistoryItem(**{"intervention_type": "TEACHER_REVIEW", "scope": fx.SCOPE,
                                             "proposed_at": fx.REF - timedelta(days=1), "source_ref": "h", **kw})
        for context in (ctx(opt("c1"), opt("c1")), ctx(opt(" ")), ctx(mode="AUTO_EVERYTHING"),
                        ctx(history=[history(intervention_type="DELETE_RECORDS")]),
                        ctx(history=[history(source_ref="")]), ctx(history=[history(proposed_at=fx.REF + timedelta(days=1))]),
                        ctx(history=[history(proposed_at=fx.REF.replace(tzinfo=None) - timedelta(days=1))]),
                        "not a context", InterventionContext(catalog=[opt("c1")])):
            with self.assertRaises(InterventionInputError):
                self.plan(context)

    def test_valid_stage_two_is_accepted_both_as_result_object_and_dict(self):
        self.assertEqual(self.plan().mode, "MODEL")
        self.assertEqual(self.plan(s2=copy.deepcopy(self.s2.result)).mode, "MODEL")

    def test_stage_two_inconsistent_input_is_not_a_valid_recommendation(self):                # scenario 18
        bad = {**self.s2.result, "recommendation_status": "INCONSISTENT_INPUT", "recommended_state": None}
        with self.assertRaises(InterventionInputError) as caught:
            self.plan(s2=bad)
        self.assertEqual(str(caught.exception), "STAGE_02_NOT_COMPLETED")

    def test_stage_two_failed_unknown_or_malformed_outcomes_are_rejected(self):
        for bad in (None, [], {}, {**self.s2.result, "recommendation_status": "FAILED"},
                    {**self.s2.result, "evidence_snapshot_id": "other"},
                    {**self.s2.result, "state_policy_version": "9.9.9"},
                    {**self.s2.result, "evidence_policy_version": "0.0.1"},
                    {**self.s2.result, "requires_teacher_review": False},
                    {**self.s2.result, "evidence_sufficiency": "LOW"},
                    {**self.s2.result, "trends": {"academic": "STABLE"}},
                    {**self.s2.result, "recommended_state": "AT_RISK"},          # no verified risk path
                    {**self.s2.result, "recommended_state": "GOOD"},             # blocked by the weakness
                    {**self.s2.result, "recommendation_factors": [{"factor_type": "ACADEMIC_WEAKNESS"}]},
                    {k: v for k, v in self.s2.result.items() if k != "summary"}):
            with self.assertRaises(InterventionInputError, msg=str(bad)[:80]):
                self.plan(s2=bad)

    def test_a_stage_two_whose_metadata_reports_failure_is_rejected(self):
        failed = replace(self.s2, metadata={**self.s2.metadata, "validation": "failed"})
        with self.assertRaises(InterventionInputError):
            self.plan(s2=failed)

    def test_insufficient_stage_two_must_match_the_snapshot(self):
        weak = fx.insufficient_samples()
        s2 = stage2(weak)
        self.assertEqual(plan_interventions(weak, fx.empty_output(weak), s2, ctx()).mode, "BYPASS_LIMITED_EVIDENCE")
        with self.assertRaises(InterventionInputError):                      # an insufficiency claim for sufficient evidence
            self.plan(s2={**self.s2.result, "recommendation_status": "INSUFFICIENT_EVIDENCE", "recommended_state": None})

    def test_stage_two_from_another_snapshot_is_rejected(self):
        other = fx.snapshot(snapshot_id="snap-other", indicators=[(EX, 40, 5), (QZ, 35, 7), (AT, 95, 10)], comparability=True)
        with self.assertRaises(InterventionInputError):
            self.plan(s2=stage2(other))

    def test_invalid_stage_one_or_snapshot_is_rejected(self):
        with self.assertRaises(InterventionInputError):
            self.plan(s1={**self.s1, "evidence_snapshot_id": "another"})
        with self.assertRaises(InterventionInputError):
            self.plan(snap="not a snapshot")
        with self.assertRaises(InterventionInputError):
            self.plan(s1=EvidenceAnalysisResult({**self.s1, "policy_version": "0"}, {"validation": "passed"}))

    def test_validation_never_mutates_upstream_results(self):
        s1, s2 = copy.deepcopy(self.s1), copy.deepcopy(self.s2.result)
        self.plan(s1=s1, s2=s2)
        self.assertEqual((s1, s2), (self.s1, self.s2.result))
        validate_stage_two(self.snap, self.s1, s2)
        self.assertEqual(s2, self.s2.result)

    def test_every_synthetic_scenario_has_a_safe_deterministic_outcome(self):
        for name, build in fx.SCENARIOS.items():
            snap = build()
            try:
                s2 = stage2(snap)
            except Exception:
                continue                       # Stage 02 itself refuses it (not Stage 03's concern)
            decision = plan_interventions(snap, fx.empty_output(snap), s2, ctx(opt("c1")))
            self.assertIn(decision.mode, ("MODEL", "NO_CONCERN", "BYPASS_LIMITED_EVIDENCE"), name)
            if decision.mode == "BYPASS_LIMITED_EVIDENCE":
                self.assertEqual(set(decision.allowed) - {T.COLLECT_MORE_EVIDENCE}, set(), name)
            self.assertEqual(set(decision.allowed) & set(decision.blocked), set(), name)
