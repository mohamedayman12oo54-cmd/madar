# Stage 02 — State Recommendation (MADAR-ISMA-S02)

Completed as an independently testable **internal capability**, 2026-12-01.
No production API, operation kind, dispatch, database collector, activation, billing,
official-state mutation or Stage 03 was added. All executed tests use synthetic data
and mocked providers. No live LLM requests were made.

This report describes the new Stage 02. Statements in the earlier `EVIDENCE_ANALYSIS.md`
that Stage 02 does not exist describe that earlier delivery; its Stage 01 files and
contracts were preserved without editing.

## Repository state and change ownership

Repository: `D:/project/new_Madar/madar`.
Branch: `main`. HEAD: `019d01adb80a5665a199777a2729b8df033dbc29`.
At discovery, no tracked changes; 15 pre-existing, untracked Stage 01 files (listed below).
All Stage 02 files are new and untracked. No existing file was modified or deleted.
No staging, commits, push, branch switch or deletion was performed. No remote fetch
was performed; this is a local repository assessment.

## Contract discovery and compatibility

Paths below are relative to the repository root.

| Existing source | Discovered contract / compatibility |
|---|---|
| `apps/backend/ai/models.py` | `AIOperation`: lowercase lifecycle states; `state_recommendation` kind; JSON count evidence; `suggested_state` string; `result` text; internal metadata. No Stage 02 JSON result schema exists here. |
| `apps/backend/ai/serializers.py` | `StateRecommendationSubmitSerializer` accepts enrollment, month, optional idempotency key. `AIOperationSerializer` exposes `suggested_state`/text result, not the new model/envelope contract. |
| `apps/backend/ai/views.py`, `apps/backend/ai/urls.py` | `/api/v1/ai/state-recommendations/` gathers monthly counts through `evaluation.views.month_evidence`; authorizes the teacher/environment; creates a legacy operation. Unchanged. |
| `apps/backend/ai/providers.py` | `AIProvider.recommend_state(evidence)` returns `(lowercase_state, rationale)`. `state_from_counts` can suggest `at_risk` from low attendance/recitation alone. This is incompatible with the new academic-risk policy, and is deliberately preserved. |
| `apps/backend/ai/quiz_generation.py` | `LLMQuizProvider.recommend_state` also uses `state_from_counts`, not an LLM state classifier. Unchanged. |
| `apps/backend/ai/dispatch.py`, `apps/backend/ai/processing.py` | Dispatch/claim/complete/fail lifecycle; legacy state branch calls the provider tuple interface and persists suggestion/rationale. Never imports Stage 02. |
| `apps/backend/evaluation/models.py`, `apps/backend/evaluation/serializers.py` | Official `StudentState` belongs to the teacher, with lowercase `good/needs_follow_up/at_risk` and monthly scope. The new historical interface uses uppercase internal states; there is deliberately no automatic production adapter. |
| `apps/web/src/dashboard/EvaluationPage.jsx` | Polls operations, reads `suggested_state`, renders rationale from text `result`, lets the teacher explicitly apply a state. Unchanged. |
| `apps/web/src/lib/aiApi.js` | Existing operation polling/lifecycle contract. Unchanged. |
| `apps/web/src/agent/mockAgent.js`, `StudentAgent.jsx`, `ParentAgent.jsx` | Mock agent UI has imagined state, confidence, topics, actions, autonomy. It is not a Stage 02 result contract and is not connected by this work. |
| `apps/backend/ai/evidence_policy.py` | Approved evidence policy, exact arithmetic, eligibility/sufficiency, `permits_state_recommendation`, trends, persistence. Reused without changes. |
| `apps/backend/ai/evidence_snapshot.py` | Typed authoritative snapshot, opaque authorization scope, evidence index, metric trends, complete verified persistence set. Reused without collectors. |
| `apps/backend/ai/evidence_analysis_contract.py` | Original Stage 01 schema, limited schema-keyword validator, duplicate-key/nonfinite JSON hooks, finding categories, validation and lexical helpers. Reused without replacing the Stage 01 schema. |
| `apps/backend/ai/evidence_analysis_prompt.py` | Safe JSON escaping and single-pass substitution. Reused. |
| `apps/backend/ai/evidence_analysis.py` | `EvidenceAnalysisResult` and existing provider/service convention. A result wrapper does not bypass revalidation of its mutable dictionary. |
| `apps/backend/ai/llm.py` | `LLMRequest`, `LLMResponse`, categorized errors and `LLMClient.complete`. Sole provider seam; adapter owns bounded transport retries. |
| `apps/backend/ai/evidence_testing.py`, `test_evidence_analysis.py` | Existing synthetic builders and mocked response/client conventions. Reused in tests only. |

**Compatibility decision:** the new structured uppercase recommendation is incompatible
with the existing lowercase tuple/text API. It is isolated in the `evidence_state*`
modules, inside the existing internal evidence family. No production serializer or
frontend response contract was extended. The old calculation remains exactly as before.

There is **one** authoritative Stage 02 model schema, `evidence_state_contract.OUTPUT_JSON_SCHEMA`:
the six-field schema supplied with the task, with no additional schema keywords or
fields. The prompt imports that same object. Existing schema utilities support all its
keywords; no general-purpose validator or duplicate schema was added.

## Entry point and output ownership

```python
from ai.evidence_state import StateRecommendationService

# snapshot: trusted EvidenceSnapshot from Stage 00
# stage_one: matching validated Stage 01 dict or EvidenceAnalysisResult
# history: optional HistoricalContext with trusted provenance and authorized scope
result = StateRecommendationService(client=mock_client).recommend(
    snapshot, stage_one, history=history,
)
```

This is a Python capability, **not** an authorized production activation surface.
Tests inject a fake client. Omitting `client` would use the existing configured LLM
client if explicitly called by internal code; nothing in production calls this service.

1. Validate the typed snapshot, exact approved evidence policy, sufficiency consistency,
   and Stage 01 identity/schema/status. Revalidate wrapper metadata when supplied.
2. Derive candidates, risk paths, trends/coverage and historical context deterministically.
3. LOW/INSUFFICIENT: return backend `INSUFFICIENT_EVIDENCE`, null state and
   `NOT_ASSESSED` transition **without constructing or calling the LLM client**.
4. Otherwise build the supplied prompt, make one `LLMClient.complete` call, reject
   truncated/invalid output without repair or a generation retry loop.
5. Add backend-owned fields. Never update the official state or mutate Stage 01.

The LLM owns only `recommendation_status`, `recommended_state`, `summary`,
`justification`, `recommendation_factors`, `limitations`.

The backend adds `previous_recommendation`, `official_state`, `recommendation_transition`,
`evidence_sufficiency`, `trends`, `trend_coverage`, `requires_teacher_review=true`,
`evidence_policy_version`, `state_policy_version`, `evidence_snapshot_id`, and
`backend_limitations` (machine-readable evidence/history/coverage limitation codes).
The last two diagnostic structures (`trend_coverage`, `backend_limitations`) extend the
illustrative final-result example internally so partial evidence cannot silently disappear.
The envelope version is carried in `StateRecommendationResult.metadata`.

The model schema permits only `COMPLETED` and `INCONSISTENT_INPUT`; the latter requires
a null state and is returned with metadata `validation=inconsistent_input`, never as
a completed recommendation. The third status `INSUFFICIENT_EVIDENCE` is backend-only,
not an extension to the model schema. Failed provider/validation paths raise a safe
`StateRecommendationError`; no prior recommendation is substituted as a new result.

The supplied JSON examples illustrate separate contexts: their historical states/trends
differ. Their values are not copied into generated results. Actual outputs derive those
fields from the actual snapshot and verified historical records.

## Explicit classification predicates

All current measurements used in these predicates must be ELIGIBLE under Evidence
Policy 1.2.0. LOW and minimum samples remain the existing Stage 01 definitions.
Severe boundaries use exact rational comparisons against Decimal policy values:
official exams **strictly below 35%**; quizzes **strictly below 30%**.
Equality at either boundary is not severe.

| Risk reason code | Explicit predicate |
|---|---|
| `SEVERE_CORROBORATED_ACADEMIC_WEAKNESS` | Current eligible academic aggregate is severe; its existing minimum sample already requires multiple measurements; a second eligible LOW academic metric exists and academic comparability is established (`NONE` or `RESOLVED` conflict status). |
| `PERSISTENT_ACADEMIC_WEAKNESS` | Current eligible academic metric is LOW and its complete backend `verified` set contains PERSISTENT. RESOLVING does not cancel it. |
| `SIGNIFICANT_ACADEMIC_DECLINE_WITH_SUPPORT` | Current eligible academic metric is LOW; an eligible, comparable, known metric trend is SIGNIFICANTLY_DECLINING; a second comparable eligible LOW academic metric corroborates it. |
| `RECURRING_ACADEMIC_WEAKNESS_WITH_MATERIAL_ENGAGEMENT` | Current eligible academic metric is LOW and its verified set contains RECURRING; at least one current eligible LOW engagement/commitment metric has verified PERSISTENT or RECURRING evidence. |

Each path is an inspectable function and includes the original evidence IDs supporting
it. No path is inferred from Stage 01 prose, the persistence mirror, historical AI states,
or engagement weakness alone. A path **permits** AT_RISK; NEEDS_FOLLOW_UP remains allowed.

GOOD is blocked by any of these reason codes:

- `CURRENT_ACADEMIC_WEAKNESS`: any current eligible LOW academic metric.
- `VERIFIED_ACADEMIC_PROBLEM_HISTORY`: verified PERSISTENT/RECURRING academic history,
  conservatively retained as a follow-up concern even if current performance recovered.
- `SIGNIFICANT_ACADEMIC_DETERIORATION`: verified significant academic decline, including
  a decline into MODERATE performance; this alone does not establish AT_RISK.
- `MATERIAL_ENGAGEMENT_PROBLEM`: current eligible LOW engagement/commitment plus
  verified PERSISTENT/RECURRING evidence.
- `UNRESOLVED_ACADEMIC_CONFLICT`: DETECTED academic conflict.
- `ACADEMIC_COMPARABILITY_NOT_ESTABLISHED`: UNKNOWN/NOT_COMPARABLE academic scope;
  conservative follow-up, not an invented material conflict or risk path.

LOW/INSUFFICIENT blocks all states with `INSUFFICIENT_EVIDENCE_FOR_STATE`.
Without blocking concerns, GOOD and NEEDS_FOLLOW_UP are candidates. Moderate academic
performance and a single LOW engagement signal without verified recurrence/persistence
can allow GOOD. The model still sees that engagement evidence and its limitations.
Material conflict normally permits only follow-up; a within-metric persistent academic
problem or a separately supported recurrence path can independently permit risk.

## Policy decisions and unresolved educational assumptions

This is **proposed state policy 1.0.0 for synthetic evaluation**, not an established
educational standard or an approved production educational classifier.

- Corroboration was not numerically specified in the task. The implemented conservative
  subset is a second comparable LOW academic metric. No new count, percentage or weight
  was invented. A severe average is not proof that every underlying measurement was severe.
- Material engagement was not explicitly represented in the existing snapshot. The
  operational subset above reuses current LOW plus existing persistence/recurrence rules.
  It is a documented interpretation requiring educational review, not an upstream
  approved definition of materiality. Other materiality/corroboration paths stay unsupported.
- A lack of history never becomes STABLE or proof that no problem exists. GOOD may be
  considered on current evidence, with `PROBLEM_HISTORY_NOT_FULLY_ESTABLISHED` and coverage
  limitations preserved. Missing dimensions are not filled with zeroes.
- The PERSISTENT/RECURRING/RESOLVING overlap is inherited from the complete verified set.
  No new precedence or implicit recurrence rule was added.
- The snapshot has aggregates, not source-level lineage proving assessment independence,
  verified historical recommendation provenance, or topic mappings. These are future
  trusted collector/integration responsibilities; no sources were fabricated.
- Existing Stage 01 minimum samples, performance thresholds, priorities, windows and
  collector policies were not changed. There is no weighted student score.

## Trends and transitions

Academic: exams/quizzes. Engagement: attendance/recitation/video. Overall: all five.
Aggregate only known eligible comparable metric trends. No known values => UNKNOWN;
all stable => STABLE; positive + negative => MIXED; positive-only => IMPROVING except
all significantly improving => SIGNIFICANTLY_IMPROVING; symmetric declining rules.
Unknown metrics are excluded and explicitly listed as missing. Every dimension exposes
known/total counts, included/missing metrics, evidence references and a completeness flag.

Historical records must have a supported uppercase state, matching authorized scope,
nonempty provenance reference, expected source (`AI_RECOMMENDATION` or `TEACHER_OFFICIAL`),
and a timezone-aware time. Previous recommendations must precede the snapshot; official
state observations may be at its reference time but never later. Invalid history is
omitted from model data with a reason code. This checks a trusted record's shape/context,
not the truth of provenance: no database lookup is performed.

Recommendation ordering is GOOD < NEEDS_FOLLOW_UP < AT_RISK. Valid previous/current
recommendations yield UNCHANGED/IMPROVED/WORSENED. Missing previous => INITIAL; invalid
previous or null current => NOT_ASSESSED. The official state is never substituted for
previous AI history. A transition alone proves nothing about performance direction.

## Prompt and versions

| Artifact | Version |
|---|---|
| Static system prompt | `MADAR-SR-SC-002` / `1.0.0` |
| Evidence policy | `1.2.0`, imported from its original single source |
| State policy | `1.0.0` |
| Runtime template | `state-recommendation-runtime/1.0.0` |
| Model schema | `madar-state-recommendation-model-output/1.0.0` |
| Backend result envelope | `madar-state-recommendation-result/1.0.0` |

The supplied static prompt is preserved byte-for-byte in `evidence_state_system_prompt.txt`.
SHA-256: `c13bdf32d1b5c8d84e76d5cba1ab311df038a0842906cd56a83ef3570904bd31` (test pinned).
The runtime template preserves the supplied wording with chat transport escapes removed.
For role separation, policy, output schema and backend-computed classification context
are in the system message. Snapshot, validated Stage 01 findings and validated history
are in the user message; system template placeholders point there. Added runtime rules
clarify six-field ownership, null statuses, references, verified sets and advisory scope.
Stage 01 `safe_json`/`render` prevent tag breakout and recursive placeholder expansion.
Opaque scope/provenance references are not sent to the provider. This narrows injection
surfaces; it does not prove resistance to every semantic prompt injection.

## Validation guarantees and limits

Deterministic: strict JSON (no code fences, duplicate keys or nonfinite constants),
supplied schema/no extra fields, Stage 01 snapshot/policy/status consistency, candidate
eligibility, risk eligibility, original evidence existence/eligibility, finding existence
and original-reference closure, category/direction consistency, verified trend and
persistence factor types, status/state consistency, backend-owned metadata.

Neutral observations do not become patterns: a temporal factor needs a verified trend,
a persistence factor needs the corresponding verified classification, and a finding
must match the factor category and independently support it through original evidence.
Topic-only findings cannot become aggregate factor claims; there is no topic-factor enum.

Heuristics: Arabic-script share, numeric literals, common trend/persistence words and
action/plan/confidence expressions. These can miss synonyms, paraphrases, causation,
psychological assumptions or numbers in words, and can reject negated/legitimate wording.
Tests explicitly demonstrate that a valid reference does not prove a sentence's truth
and that a summary can misattribute a real attendance value to an exam. No comprehensive
semantic grounding, Arabic quality, fairness or educational validity is claimed.

The supplied schema allows empty factors/limitations; no unapproved minimum was added to the SCHEMA.

### Recommendation grounding (Stage 05-A hardening)

Discrepancy found: the approved Stage 02 prompt requires the model to "identify the most relevant academic and
engagement factors" and to "provide concise recommendation factors", but the supplied schema has no `minItems` and the
validator accepted a COMPLETED recommendation, including AT_RISK, with `recommendation_factors: []`. Such a result is
not grounded in any cited evidence.

A plain `minItems: 1` cannot be adopted: the factor enum has no type for MODERATE performance, so a snapshot whose eligible
evidence is entirely MODERATE with no determined trend, persistence or conflict (e.g. `moderate_academic`) supports NO
factor, and a mandatory factor would make every COMPLETED recommendation for it impossible (forcing INCONSISTENT_INPUT).

Correction (validator only; the supplied six-field schema is unchanged):

* `COMPLETED_REQUIRES_RECOMMENDATION_FACTOR`: a COMPLETED recommendation must contain at least one valid factor whenever
  the snapshot's eligible evidence supports at least one factor type (`supportable_factor_types`).
* `AT_RISK_REQUIRES_RISK_PATH_FACTOR`: AT_RISK must contain a factor citing evidence of a verified academic risk path.
* Documented exception: when no factor type is supportable, an empty array remains valid. Whether such snapshots should
  instead receive a MODERATE-level factor type (a schema change) is an open product decision.

Every existing factor rule (existence, eligibility, type support, finding closure, text heuristics) still applies, so an
unsupported or fabricated factor never satisfies the requirement. Fixtures modelling a valid completed recommendation
now carry grounded factors (`evidence_testing.grounded_factors`).
Backend limitation codes remain visible even if model prose omits an important limitation.
Snapshot IDs and revalidation are not cryptographic authenticity or tenant authorization.
Typed snapshots and historical records must originate from trusted authorized backend code.
Mutable Stage 01 dictionaries are serialized and revalidated on entry; Stage 02 never mutates
them. The private Stage 01 JSON/text helper imports are covered by the consolidated regression
suite; a future shared-utilities extraction would be a separate compatibility change.

## Executed verification

- Initial targeted run: 72 tests, one error in a test helper (duplicate argument name),
  fixed without changing production behavior.
- Targeted rerun: **72 passed**.
- Added three metadata/classification/decline cases.
- First consolidated run: 780 tests, two Stage 01 single-source-policy checks failed.
  Fixed the new module to import the evidence policy version and use exact Decimal
  severe thresholds consistent with the existing numeric model. No Stage 01 test was edited.
- Final consolidated run: **780 tests passed in 3.401 seconds**; Django system checks:
  **0 issues**. Breakdown: 546 original evidence tests, 75 new Stage 02 tests, 159 existing
  LLM/quiz/content-validation/tutor tests. Provider warning/error logs exercise mocked failures.
- Existing source emits a Python invalid-escape SyntaxWarning during AST inspection;
  it does not fail the tests and existing files were left unchanged.

Run from `apps/backend` with `DJANGO_DEBUG=True`, a local test `DJANGO_SECRET_KEY`,
and placeholder `DB_USER=x DB_PASSWORD=x DB_HOST=localhost`:

```text
python manage.py test ai.test_evidence_policy ai.test_evidence_aggregation ai.test_evidence_snapshot ai.test_evidence_analysis_contract ai.test_evidence_analysis_prompt ai.test_evidence_analysis ai.test_evidence_scenarios ai.test_evidence_state_policy ai.test_evidence_state_contract ai.test_evidence_state ai.test_llm ai.test_quiz_generation ai.test_content_validation ai.test_tutor_prompt
```

**PostgreSQL-dependent tests: NOT RUN.** No isolated PostgreSQL fixture was provisioned
or verified for this task; no production database was accessed. Browser/end-to-end,
live-model quality, and real-world educational validation: **NOT RUN**. Frontend was not
changed and its dependencies are not installed in this checkout.

## Exact file inventory

Created for Stage 02 (all relative to `apps/backend/ai/`):

1. `evidence_state_policy.py`
2. `evidence_state_contract.py`
3. `evidence_state_prompt.py`
4. `evidence_state_system_prompt.txt`
5. `evidence_state.py`
6. `test_evidence_state_policy.py`
7. `test_evidence_state_contract.py`
8. `test_evidence_state.py`
9. `STATE_RECOMMENDATION.md`

Modified existing files: **none**. Deleted files: **none**.

Pre-existing Stage 01 untracked set, preserved separately (same directory):
`EVIDENCE_ANALYSIS.md`, `evidence_aggregation.py`, `evidence_analysis.py`,
`evidence_analysis_contract.py`, `evidence_analysis_prompt.py`, `evidence_policy.py`,
`evidence_snapshot.py`, `evidence_testing.py`, `test_evidence_aggregation.py`,
`test_evidence_analysis.py`, `test_evidence_analysis_contract.py`,
`test_evidence_analysis_prompt.py`, `test_evidence_policy.py`,
`test_evidence_scenarios.py`, `test_evidence_snapshot.py`.

## Production isolation and Stage 03 readiness

Static import checks and legacy-contract tests pass. No existing API, serializer, provider,
worker, dispatch, setting, operation kind, migration, billing capability, grading/video logic,
frontend consumer or teacher-state storage was changed. No activation flag/storage,
approval flow, notification or autonomous action was added.

A future Stage 03 can consume a **COMPLETED** result together with the same snapshot
and preserved validated Stage 01 result; it must handle insufficient/inconsistent/failed
outcomes explicitly. That contract is available for isolated development. Stage 03 itself
is **not implemented**, and this does not establish readiness to deploy the agent.
Remaining dependencies include educational evaluation of the baseline/materiality choices,
authorized collectors and provenance, activation/entitlement/environment gates, persistence
and new operation integration, model quality evaluation, and separately specified intervention
and approval rules. No execution permission is implied by a recommendation or by
`requires_teacher_review=true`.
