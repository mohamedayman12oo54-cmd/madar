"""Deterministic Stage 03 output rejection plus explicitly pinned semantic limits. Mocked, synthetic, no DB."""
import copy
import json

from django.test import SimpleTestCase

from . import evidence_testing as fx
from .evidence_intervention_contract import OUTPUT_JSON_SCHEMA, parse_intervention_plan
from .test_evidence_intervention_policy import ctx, opt, stage2

EX, QZ, AT = fx.EX, fx.QZ, fx.AT
TEXT = {"title": "مراجعة تعليمية مقترحة", "objective": "دعم الطالب بخطوات تعليمية واضحة وهادئة.",
        "rationale": "تشير السجلات المتاحة إلى حاجة تعليمية تستحق الاهتمام."}


def item(kind="TARGETED_QUIZ", refs=(), content=("c1",), priority="MEDIUM", findings=(), **text):
    return {"intervention_type": kind, "priority": priority, **{**TEXT, **text}, "evidence_refs": list(refs),
            "finding_refs": list(findings), "content_refs": list(content)}


def plan(*items, status="COMPLETED", guidance=(), **changes):
    return {"planning_status": status, "summary": "تقترح الخطة خطوات تعليمية مناسبة وفق الأدلة المتاحة.",
            "interventions": list(items), "parent_guidance": list(guidance), "limitations": [], **changes}


def ref(snap, indicator):
    return snap.indicator(indicator).evidence_id


class Contract(SimpleTestCase):
    def setUp(self):
        self.snap = fx.high_attendance_low_academic()
        self.ex, self.qz, self.at = ref(self.snap, EX), ref(self.snap, QZ), ref(self.snap, AT)
        self.context = ctx(opt("c1"), opt("c2", quiz=False), opt("c3", video=False), review=(EX,))

    def check(self, payload, snap=None, context=None, s1=None):
        snap = snap or self.snap
        raw = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        return parse_intervention_plan(raw, snap, fx.empty_output(snap) if s1 is None else s1, stage2(snap),
                                       self.context if context is None else context)

    def errors(self, payload, **kw):
        result = self.check(payload, **kw)
        self.assertFalse(result.ok)
        self.assertIsNone(result.result)
        return " ".join(result.errors)

    def test_schema_is_the_supplied_five_field_contract(self):
        self.assertEqual(set(OUTPUT_JSON_SCHEMA["properties"]),
                         {"planning_status", "summary", "interventions", "parent_guidance", "limitations"})
        self.assertEqual(set(OUTPUT_JSON_SCHEMA["properties"]["interventions"]["items"]["properties"]),
                         {"intervention_type", "priority", "title", "objective", "rationale", "evidence_refs",
                          "finding_refs", "content_refs"})
        from .quiz_contract import QuizGenerationConfig
        for name in QuizGenerationConfig.__dataclass_fields__:             # no arbitrary quiz configuration fields
            self.assertNotIn(name, json.dumps(OUTPUT_JSON_SCHEMA))

    def test_valid_quiz_video_teacher_review_and_assessment_review(self):
        good = plan(item("TARGETED_QUIZ", [self.ex, self.qz], ["c1"]),
                    item("VIDEO_REVISION", [self.ex], ["c1", "c2"]),
                    item("TEACHER_REVIEW", [self.ex, self.qz], []),
                    item("REVIEW_ASSESSMENT_ERRORS", [self.ex], []),
                    guidance=[{"description": "يمكن تشجيع الطالب على مراجعة هادئة ومنتظمة.", "evidence_refs": []}])
        result = self.check(good)
        self.assertTrue(result.ok, result.errors)

    def test_all_backend_executable_or_arbitrary_fields_are_rejected(self):                   # scenarios 21, 22
        for name in ("plan_id", "proposal_id", "approved", "execute", "schedule", "execution_status", "approval_status",
                     "confidence", "quiz_config", "questions", "answer_key", "notify", "weekly_limit_override",
                     "evidence_snapshot_id", "created_at"):
            top = plan(item("TEACHER_REVIEW", [self.ex], []), **{name: 1})
            self.assertFalse(self.check(top).ok, name)
            nested = plan(item("TEACHER_REVIEW", [self.ex], []))
            nested["interventions"][0][name] = 1
            self.assertFalse(self.check(nested).ok, name)

    def test_strict_json_only(self):
        good = json.dumps(plan(item("TEACHER_REVIEW", [self.ex], [])), ensure_ascii=False)
        for raw in ("", "{}", "[]", "null", "```json\n" + good + "\n```", good + good, '{"a":1,"a":2}',
                    good.replace('"MEDIUM"', "NaN"), None, 5):
            self.assertFalse(self.check(raw).ok, str(raw)[:40])

    def test_enums_types_and_required_fields(self):
        base = plan(item("TEACHER_REVIEW", [self.ex], []))
        for mutate in (lambda d: d.update(planning_status="DONE"), lambda d: d.update(summary=""),
                       lambda d: d["interventions"][0].update(priority="URGENT"),
                       lambda d: d["interventions"][0].update(intervention_type="SEND_MESSAGE"),
                       lambda d: d["interventions"][0].update(title=""),
                       lambda d: d["interventions"][0].update(evidence_refs=[self.ex, self.ex]),
                       lambda d: d["interventions"][0].pop("content_refs"), lambda d: d.pop("parent_guidance"),
                       lambda d: d.update(limitations=[""])):
            data = copy.deepcopy(base)
            mutate(data)
            self.assertFalse(self.check(data).ok)

    def test_planning_status_consistency(self):                                               # scenarios 23, 24
        review = item("TEACHER_REVIEW", [self.ex], [])
        self.assertIn("COMPLETED_REQUIRES_INTERVENTION", self.errors(plan()))
        self.assertIn("NO_INTERVENTION_REQUIRES_EMPTY_LIST", self.errors(plan(review, status="NO_INTERVENTION_NEEDED")))
        self.assertTrue(self.check(plan(status="NO_INTERVENTION_NEEDED")).ok)               # an empty justified plan is valid
        self.assertIn("INCONSISTENT_INPUT_MUST_NOT_PROPOSE", self.errors(plan(review, status="INCONSISTENT_INPUT")))
        self.assertIn("INCONSISTENT_INPUT_MUST_NOT_PROPOSE", self.errors(plan(
            status="INCONSISTENT_INPUT", guidance=[{"description": "يمكن تشجيع الطالب بهدوء.", "evidence_refs": []}])))
        self.assertTrue(self.check(plan(status="INCONSISTENT_INPUT")).ok)
        self.assertIn("OUTSIDE_LIMITED_EVIDENCE_SCOPE", self.errors(plan(review, status="LIMITED_EVIDENCE")))

    def test_limited_status_allows_only_the_limited_scope(self):
        snap = fx.snapshot(indicators=[(EX, 40, 5), (AT, 40, 10)], comparability=None)
        decision_ok = [i for i in snap.indicators if i.eligibility.value != "ELIGIBLE"]
        refs = [decision_ok[0].evidence_id]
        result = self.check(plan(item("COLLECT_MORE_EVIDENCE", refs, []), status="LIMITED_EVIDENCE"), snap=snap)
        self.assertTrue(result.ok or "MODEL_PLANNING_NOT_PERMITTED" in result.errors, result.errors)

    def test_unsupported_unpermitted_types_are_rejected(self):                                # scenario 15
        for kind in ("ATTENDANCE_FOLLOW_UP", "RECITATION_FOLLOW_UP", "COLLECT_MORE_EVIDENCE"):
            self.assertIn("INTERVENTION_TYPE_NOT_PERMITTED", self.errors(plan(item(kind, [self.ex], []))), kind)
        self.assertIn("INTERVENTION_TYPE_NOT_PERMITTED", self.errors(
            plan(item("REVIEW_ASSESSMENT_ERRORS", [self.ex], [])), context=ctx(opt("c1"))))

    def test_unauthorized_or_ineligible_content_is_rejected_never_substituted(self):          # scenario 16
        for refs, kind in ((["ghost"], "TARGETED_QUIZ"), (["c2"], "TARGETED_QUIZ"),            # c2 is video-only
                           (["c3"], "VIDEO_REVISION"), (["c1", "ghost"], "VIDEO_REVISION")):    # c3 is quiz-only
            result = self.errors(plan(item(kind, [self.ex], refs)))
            self.assertIn("CONTENT_NOT_AUTHORIZED_OR_ELIGIBLE", result, (kind, refs))
        self.assertIn("CONTENT_NOT_AUTHORIZED_OR_ELIGIBLE", self.errors(
            plan(item("TARGETED_QUIZ", [self.ex], ["c1"])), context=ctx(opt("c9"))))   # the catalog is the only authority

    def test_content_reference_counts_and_type_rules(self):
        self.assertIn("CONTENT_REFERENCE_COUNT_INVALID", self.errors(plan(item("TARGETED_QUIZ", [self.ex], []))))
        self.assertIn("CONTENT_REFERENCE_COUNT_INVALID", self.errors(
            plan(item("TARGETED_QUIZ", [self.ex], ["c1", "c3"]))))                            # one quiz = one content item
        self.assertIn("CONTENT_REFERENCE_COUNT_INVALID", self.errors(plan(item("VIDEO_REVISION", [self.ex], []))))
        self.assertIn("CONTENT_NOT_PERMITTED_FOR_TYPE", self.errors(plan(item("TEACHER_REVIEW", [self.ex], ["c1"]))))
        many = ctx(*(opt(f"v{n}") for n in range(5)))
        self.assertIn("CONTENT_REFERENCE_COUNT_INVALID", self.errors(
            plan(item("VIDEO_REVISION", [self.ex], [f"v{n}" for n in range(4)])), context=many))

    def test_content_must_relate_to_the_cited_evidence(self):
        context = ctx(opt("c1", ind=(EX,)), opt("c4", ind=(QZ,)))
        self.assertIn("CONTENT_NOT_RELATED_TO_CITED_EVIDENCE", self.errors(
            plan(item("TARGETED_QUIZ", [self.ex], ["c4"])), context=context))
        self.assertTrue(self.check(plan(item("TARGETED_QUIZ", [self.ex], ["c1"])), context=context).ok)

    def test_evidence_reference_integrity(self):
        self.assertIn("UNKNOWN_EVIDENCE_REFERENCE", self.errors(plan(item("TEACHER_REVIEW", ["ev.ghost"], []))))
        self.assertIn("EVIDENCE_REFERENCE_REQUIRED", self.errors(plan(item("TEACHER_REVIEW", [], []))))
        self.assertIn("EVIDENCE_NOT_RELEVANT_TO_INTERVENTION_TYPE",
                      self.errors(plan(item("TEACHER_REVIEW", [self.at], []))))               # attendance is HIGH here
        snap = fx.snapshot(indicators=[(EX, 40, 5), (QZ, 35, 7), (AT, 95, 10)], comparability=True)
        missing = ref(snap, fx.VI)                                         # the video indicator exists but is MISSING
        self.assertIn("INELIGIBLE_EVIDENCE", self.errors(
            plan(item("TEACHER_REVIEW", [missing, ref(snap, EX)], [])), snap=snap, context=ctx()))

    def test_quiz_needs_academic_evidence(self):
        snap = fx.snapshot(indicators=[(EX, 80, 5), (fx.VI, 40, 8), (AT, 90, 10)])
        context = ctx(opt("v1", ind=(fx.VI,)))
        text = self.errors(plan(item("TARGETED_QUIZ", [ref(snap, fx.VI)], ["v1"])), snap=snap, context=context)
        self.assertIn("INTERVENTION_TYPE_NOT_PERMITTED", text)           # engagement alone never justifies a quiz

    def test_only_allowed_empty_evidence_form_is_collect_more_evidence(self):
        snap = fx.persistent_attendance()
        gap = [i.evidence_id for i in snap.indicators if i.eligibility.value != "ELIGIBLE"]
        self.assertTrue(gap)
        ok = self.check(plan(item("COLLECT_MORE_EVIDENCE", [], [])), snap=snap, context=ctx())
        self.assertTrue(ok.ok, ok.errors)
        ok = self.check(plan(item("COLLECT_MORE_EVIDENCE", gap[:1], [])), snap=snap, context=ctx())
        self.assertTrue(ok.ok, ok.errors)
        self.assertIn("EVIDENCE_REFERENCE_REQUIRED", self.errors(
            plan(item("ATTENDANCE_FOLLOW_UP", [], [])), snap=snap, context=ctx()))

    def test_finding_references_must_exist_and_their_evidence_must_be_cited(self):
        s1 = fx.empty_output(self.snap)
        s1["weaknesses"] = [fx.finding("F001", "ACADEMIC_PERFORMANCE", self.ex, self.qz)]
        ok = self.check(plan(item("TEACHER_REVIEW", [self.ex, self.qz], [], findings=["F001"])), s1=s1)
        self.assertTrue(ok.ok, ok.errors)
        self.assertIn("UNKNOWN_FINDING_REFERENCE", self.errors(
            plan(item("TEACHER_REVIEW", [self.ex], [], findings=["F999"])), s1=s1))
        self.assertIn("FINDING_EVIDENCE_NOT_CITED", self.errors(
            plan(item("TEACHER_REVIEW", [self.ex], [], findings=["F001"])), s1=s1))

    def test_priority_cannot_exceed_verified_severity(self):
        self.assertIn("PRIORITY_EXCEEDS_VERIFIED_SEVERITY", self.errors(
            plan(item("TEACHER_REVIEW", [self.ex], [], priority="HIGH"))))
        severe = fx.severe_academic_weakness()
        high = plan(item("TEACHER_REVIEW", [ref(severe, EX)], [], priority="HIGH"))
        self.assertTrue(self.check(high, snap=severe, context=ctx()).ok)
        self.assertTrue(self.check(plan(item("TEACHER_REVIEW", [ref(severe, EX)], [], priority="LOW")),
                                   snap=severe, context=ctx()).ok)           # lower than the ceiling is always allowed

    def test_duplicates_and_plan_size(self):
        a = item("TEACHER_REVIEW", [self.ex], [])
        self.assertIn("DUPLICATE_PROPOSAL", self.errors(plan(a, copy.deepcopy(a))))
        quiz = lambda c: item("TARGETED_QUIZ", [self.ex], [c])
        many = ctx(*(opt(f"q{n}") for n in range(7)))
        self.assertTrue(self.check(plan(quiz("q0"), quiz("q1")), context=many).ok)         # different content: distinct
        self.assertIn("DUPLICATE_PROPOSAL", self.errors(plan(quiz("q0"), quiz("q0")), context=many))
        self.assertIn("PLAN_SIZE_EXCEEDS_POLICY_BASELINE", self.errors(
            plan(*(quiz(f"q{n}") for n in range(6))), context=many))

    def test_topic_targeting_needs_verified_topic_evidence_and_related_content(self):
        snap = fx.with_topics()
        weak = next(t for t in snap.topics if t.signal == "WEAKNESS").evidence_id
        strong = next(t for t in snap.topics if t.signal == "STRENGTH").evidence_id
        ex = ref(snap, EX)
        context = ctx(opt("c1", topics=("topic.fractions",)), opt("c2"))
        good = plan(item("TARGETED_QUIZ", [ex, weak], ["c1"], rationale="تشير الأدلة إلى ضعف في هذا الموضوع."))
        self.assertTrue(self.check(good, snap=snap, context=context).ok)
        self.assertIn("CONTENT_NOT_RELATED_TO_CITED_TOPIC", self.errors(
            plan(item("TARGETED_QUIZ", [ex, weak], ["c2"])), snap=snap, context=context))
        self.assertIn("TOPIC_EVIDENCE_NOT_A_VERIFIED_WEAKNESS", self.errors(
            plan(item("TARGETED_QUIZ", [ex, strong], ["c1"])), snap=snap, context=context))
        # No topic evidence cited: the text may not claim topic-level targeting.
        self.assertIn("UNSUPPORTED_TOPIC_TARGETING_HEURISTIC", self.errors(
            plan(item("TARGETED_QUIZ", [ex], ["c1"], title="اختبار مخصص لموضوع الكسور")), snap=snap, context=context))

    def test_responsibility_boundary_heuristics(self):                                        # scenarios 21, 22, 25
        review = lambda **t: plan(item("TEACHER_REVIEW", [self.ex], [], **t))
        for bad in ("سيتم إرسال رسالة إلى ولي الأمر.", "تمت الموافقة على الخطة.", "سنقوم بتنفيذ الخطة فورا.",
                    "يمكن إنشاء اختبار من عشرة أسئلة.", "السؤال 1 ما ناتج الجمع؟", "الإجابة الصحيحة هي ب.",
                    "هذه الخطة تضمن تحسن الطالب.", "نسبة الثقة عالية.", "يبدو أن الطالب يعاني من اكتئاب.",
                    "الطالب كسول وقليل الدافع.", "بسبب ظروف أسرية صعبة.", "سبب الغياب غير معروف.",
                    "سيتم تجاوز الحد الأسبوعي للتدخلات.", "will be executed and approved"):
            self.assertIn("RESPONSIBILITY_BOUNDARY_HEURISTIC", self.errors(review(rationale=bad)), bad)

    def test_text_must_be_arabic_and_numbers_supported(self):
        review = lambda **t: plan(item("TEACHER_REVIEW", [self.ex], [], **t))
        self.assertIn("ARABIC_TEXT_REQUIRED", self.errors(review(title="Review the student")))
        self.assertIn("UNSUPPORTED_NUMBER_HEURISTIC", self.errors(review(rationale="نتيجة الطالب 77 من 100.")))
        self.assertIn("UNSUPPORTED_NUMBER_HEURISTIC", self.errors(review(objective="مراجعة خلال 3 أيام.")))   # no invented deadline
        self.assertTrue(self.check(review(rationale="سجل الاختبارات الرسمية 40 من 5 قياسات.")).ok)

    def test_trend_and_persistence_claims_need_backing_evidence(self):
        review = lambda **t: plan(item("TEACHER_REVIEW", [self.ex], [], **t))
        for word, code in (("تحسن", "IMPROVEMENT"), ("تراجع", "DECLINE"), ("استقرار", "STABILITY"),
                           ("مستمر", "PERSISTENCE"), ("متكرر", "RECURRENCE")):
            self.assertIn(f"UNSUPPORTED_{code}_HEURISTIC", self.errors(review(rationale=f"يوجد {word} في السجلات.")), word)

    def test_parent_guidance_without_evidence_cannot_make_student_specific_claims(self):      # scenario 25
        guide = lambda text, refs=(): plan(item("TEACHER_REVIEW", [self.ex], []),
                                           guidance=[{"description": text, "evidence_refs": list(refs)}])
        self.assertTrue(self.check(guide("يمكن تشجيع الطالب على مراجعة هادئة ومنتظمة.")).ok)
        for bad in ("درجات الطالب منخفضة جدا.", "الطالب يتغيب كثيرا.", "نتيجة الاختبار 40.", "الطالب يعاني من اكتئاب.",
                    "تعاني الأسرة من ظروف أسرية صعبة."):
            self.assertFalse(self.check(guide(bad)).ok, bad)
        self.assertFalse(self.check(guide("يمكن المراجعة بهدوء.", ["ev.ghost"])).ok)
        self.assertTrue(self.check(guide("تشير سجلات الاختبارات الرسمية إلى حاجة للمراجعة.", [self.ex])).ok)

    def test_stage_three_requires_a_permitted_model_mode_and_valid_upstream(self):
        weak = fx.insufficient_samples()
        self.assertIn("MODEL_PLANNING_NOT_PERMITTED", self.errors(plan(), snap=weak, context=ctx()))
        calm = fx.high_academic_and_engagement()
        self.assertIn("MODEL_PLANNING_NOT_PERMITTED", self.errors(plan(status="NO_INTERVENTION_NEEDED"), snap=calm, context=ctx()))
        self.assertIn("STAGE_02_IDENTITY_OR_POLICY_MISMATCH", parse_intervention_plan(
            json.dumps(plan(status="NO_INTERVENTION_NEEDED")), self.snap, fx.empty_output(self.snap),
            {**stage2(self.snap).result, "evidence_snapshot_id": "x"}, self.context).errors)

    def test_known_semantic_limit_valid_references_do_not_prove_relevance_of_the_prose(self):
        # Pinned limitation: references/enum/scope are verified; whether the sentence is educationally apt is NOT.
        unrelated = item("TEACHER_REVIEW", [self.ex], [], rationale="تفيد القراءة اليومية في تنمية الخيال.")
        self.assertTrue(self.check(plan(unrelated)).ok)
