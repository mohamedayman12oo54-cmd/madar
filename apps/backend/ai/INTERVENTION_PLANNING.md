# Stage 03 — Personalized Intervention Planning (MADAR-ISMA-S03)

Status: **internal capability, not wired into production.** Nothing here is reachable from an API, `dispatch.py`,
`processing.py` or `AIOperation`; there is no feature flag, migration, operation kind, notification, schedule or quiz call.
Plans are **advisory, non-executed proposals**.

| Item | Value |
|---|---|
| Prompt | `MADAR-SR-IP-003` v1.0.0 (`evidence_intervention_system_prompt.txt`, SHA-256 pinned in tests) |
| Runtime template | `intervention-planning-runtime/1.0.0` |
| Model-output schema | `madar-intervention-plan-model-output/1.0.0` (the supplied five-field schema, verbatim) |
| Result envelope | `madar-intervention-plan-result/1.0.0` |
| Intervention policy | `1.0.0` (a synthetic-evaluation baseline, not an educational standard) |
| Evidence / state policy | `1.2.0` / `1.0.0` (reused unchanged) |

## Files

* `evidence_intervention_policy.py` — policy baselines, backend context types, Stage 02 revalidation, deterministic eligibility.
* `evidence_intervention_contract.py` — output schema and deterministic validator.
* `evidence_intervention_prompt.py`, `evidence_intervention_system_prompt.txt` — prompt construction.
* `evidence_intervention.py` — `InterventionPlanningService`, backend envelope, deterministic bypass outcomes.
* `test_evidence_intervention_{policy,contract}.py`, `test_evidence_intervention.py`.

## Existing contracts discovered (and reused)

| Area | Location | Finding |
|---|---|---|
| Evidence snapshot / policy | `evidence_snapshot.py`, `evidence_policy.py` | Reused. Evidence ids and eligibility come only from here. |
| Stage 01 | `evidence_analysis_contract.py` | `parse_evidence_analysis` revalidates every Stage 01 input. |
| Stage 02 | `evidence_state*.py` | Result dict + `StateRecommendationResult`. Revalidated by recomputing `classify_candidates` and re-running `parse_state_recommendation` on the six model fields. |
| AI Quiz config | `quiz_contract.QuizGenerationConfig` | Only `language`, `question_count` (fixed 10), `difficulty_counts` (fixed 3/3/4), `question_types` (`mcq`), `option_count`. **None are exposed by Stage 03.** One quiz is generated from **one** content item (`AIOperation.content`). |
| Quiz source rules | `quiz_source.py`, `content.models` | Published item; uploaded video needs a READY transcript; external video uses teacher text (min `QUIZ_MIN_SOURCE_CHARS`). These are the **backend's** verdicts, supplied as `ContentOption.quiz_eligible` / `video_eligible`; Stage 03 never re-derives or calls them. |
| Entitlements | `billing/capabilities.py` | `ai.quiz_from_video`, `ai.performance_analysis` granted to every plan: activation gating is a later task. |
| Autonomy / approval / weekly limits | — | **No setting exists anywhere in the backend.** `InterventionContext.autonomy_mode` is informational; `grants_execution` is always `False`. |
| Content ↔ concern / topic | — | **No source exists.** `ContentOption.relevant_indicators` / `topic_refs` are backend assertions that do not exist yet. Without them a quiz/video proposal is not eligible. |
| Intervention history | — | No model. `HistoryItem` is a trusted-backend input (no provenance is shown to the model). |

## Eligibility (deterministic, recomputed — a caller's list is never trusted)

* Upstream checks first: snapshot identity, Stage 01 revalidation, Stage 02 identity/policy/trend/sufficiency/contract
  revalidation, content and history scope. **`INCONSISTENT_INPUT` and any failed Stage 02 are rejected** (`invalid_input`), never
  treated as "no concern". Stage 02 `INSUFFICIENT_EVIDENCE` is accepted only if the snapshot really forbids a state.
* LOW / INSUFFICIENT evidence → `BYPASS_LIMITED_EVIDENCE`: only `COLLECT_MORE_EVIDENCE` (backend-written, cites the non-ELIGIBLE
  indicators, no provider call).
* No verified concern (or everything suppressed by recent history) → `NO_CONCERN`: `NO_INTERVENTION_NEEDED`, no provider call.
* Otherwise `MODEL`, with these reason codes:

| Type | Allowed when | Blocked codes |
|---|---|---|
| `TARGETED_QUIZ` | an ELIGIBLE LOW **academic** indicator + ≥1 published, quiz-eligible content item asserted relevant to it, not proposed within the window | `NO_VERIFIED_CONCERN`, `NO_RELEVANT_AUTHORIZED_CONTENT` |
| `VIDEO_REVISION` | LOW academic indicator **or** LOW video completion + video-eligible relevant content | same |
| `REVIEW_ASSESSMENT_ERRORS` | LOW academic indicator **and** the backend says that indicator's results are reviewable | `NO_VERIFIED_CONCERN`, `ASSESSMENT_REVIEW_UNAVAILABLE` |
| `ATTENDANCE_FOLLOW_UP` / `RECITATION_FOLLOW_UP` | that indicator ELIGIBLE and LOW (engagement alone never creates an academic type) | `NO_VERIFIED_CONCERN` |
| `TEACHER_REVIEW` | academic weakness, detected academic conflict, or a verified risk path | `NO_VERIFIED_CONCERN` |
| `COLLECT_MORE_EVIDENCE` | LOW/INSUFFICIENT evidence, or MODERATE with non-ELIGIBLE metrics, or comparability not established | `NO_VERIFIED_CONCERN` |

Any type recently proposed (`duplicate_window_weeks`, same type; for content types the same content ref) → `RECENTLY_PROPOSED`.
Priority ceiling per type: `HIGH` only when a supporting concern is verified-severe (persistent/recurring problem, significant
deterioration or a Stage 02 risk path), otherwise `MEDIUM`. An `AT_RISK` state alone grants nothing.

## Configurable baselines (`InterventionPolicy`, evaluation values only)

`max_interventions=5`, `max_video_refs=3`, `quiz_content_refs=1` (mirrors the existing one-quiz-per-content pipeline),
`duplicate_window_weeks=2`.

## Validation (deterministic vs heuristic)

*Deterministic:* strict JSON/duplicate keys, schema, enum membership, permitted type, status consistency, limited-evidence scope,
evidence/finding reference existence and eligibility, finding→evidence citation, content authorization/eligibility/relation to
cited indicators and topics, content counts, priority ceiling, duplicates, plan size, topic evidence is a verified weakness,
no extra fields (quiz settings, ids, approval/execution fields).
*Heuristic (keyword, not semantic):* Arabic share, numbers not backed by cited evidence (so no invented quantities/deadlines),
unsupported trend/persistence wording, execution/approval/contact/quiz-question/guarantee/psychological/family wording,
unreferenced student-specific claims in generic parent guidance, topic wording without topic evidence.

## Known limitations and unresolved gaps

* Valid ids do **not** prove the prose is educationally apt or relevant (pinned by a test). Live evaluation (rubric 30/30/20/10/10,
  threshold 90, critical violations invalidate) is **not performed**: no live LLM was called.
* Relevance of content to a concern/topic rests on backend assertions that Madar cannot produce yet.
* Heuristics are lexical: paraphrases and spelled-out numbers can evade them; negations can false-positive.
* Plan size, window and video-ref limits are unvalidated baselines.
* Stage 01's shared `render()` only recognises `[A-Z_]+` placeholders, so `{{STAGE_01_RESULT_JSON}}` is left literal (and not
  reported as unresolved) in **Stage 02's** trusted prompt. Stage 03 has its own digit-aware renderer; Stage 02 was **not**
  changed.

## Remaining dependencies (not in scope)

Approval/autonomy model and weekly limits; authorized content catalog collector with transcript/eligibility verdicts and a
content↔concern/topic source; intervention history storage; database evidence collectors; an operation kind, activation flag,
entitlement/environment gate, persistence and an execution layer that **rechecks** permissions, evidence, quotas and approval
before translating a validated `TARGETED_QUIZ` proposal into a quiz operation; Stage 04 validation/policy enforcement.
