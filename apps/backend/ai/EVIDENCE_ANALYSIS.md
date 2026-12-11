# Educational Evidence Analysis — Stage 00 foundation + Stage 01 (policy 1.2.0)

Tasks `MADAR-ISMA-S01-RECONCILIATION` and `MADAR-ISMA-S01-FINALIZATION`. Prompt `MADAR-SR-EA-001` v1.0.0 (unchanged). Policy `1.2.0`. Runtime template `evidence-analysis-runtime-2.1.0`. Output schema: the original, `madar-educational-evidence-analysis-output/original-1.0`.
Status: **internal capability, not wired into production**. Nothing here is reachable from an API, from `dispatch.py`,
from `processing.py` or from any `AIOperation` kind. Stage 02 / 03 do not exist.

## Modules (all in `ai/`)

| Module | Role |
|---|---|
| `evidence_policy.py` | Approved policy 1.2.0 (versioned dataclass) and the pure rules: level, eligibility + freshness, trend, recurrence/persistence, academic conflict, sufficiency. |
| `evidence_aggregation.py` | `MEAN_NORMALIZED_SCORES`, count ratios, distinct-video completion. Operates only on already-selected records. |
| `evidence_snapshot.py` | Typed, deterministic Evidence Snapshot builder: explicit reference time, half-open windows, tenant guard, like-for-like trends. |
| `evidence_analysis_contract.py` | The authoritative output schema (verbatim), its validator, and the deterministic semantic checks. |
| `evidence_analysis_prompt.py` | Static prompt (verbatim), the original runtime template, safe rendering. |
| `evidence_analysis.py` | `EvidenceAnalysisService.analyze(snapshot)` through `ai.llm.LLMClient`; one call, no repair, no retry loop. |
| `evidence_testing.py` | Synthetic fixtures (test-support only). |

## Reconciliation with the original design artifacts

### Output schema (field level)
The authoritative schema is now stored verbatim in `evidence_analysis_contract.py` (`_AUTHORITATIVE_SCHEMA_JSON`) and
`OUTPUT_JSON_SCHEMA` is parsed from it. The first Stage 01 delivery had derived its own schema (the original was not
available); **every** nested definition differed and was replaced:

| Area | First delivery (derived) | Authoritative (now) |
|---|---|---|
| `finding_id` | `^[A-Za-z0-9][A-Za-z0-9_.:-]{0,39}$` | `^F[0-9]{3,}$` |
| finding fields | `category` (ACADEMIC/ENGAGEMENT), `indicator`, `description`, `evidence_basis`, `evidence_refs`, `numerical_claims` | `category` (5 values), `claim_type` (OBSERVATION/INTERPRETATION), `description`, `evidence_refs` |
| `detected_patterns` | own object (`pattern_type`, `indicators`, `trend`) | the same `finding` definition (TEMPORAL_CHANGE / PROBLEM_PERSISTENCE are *categories*) |
| `conflicting_indicators` | `indicators[]`, `evidence_basis`, claims | `finding_id`, `description`, `evidence_refs` (min 2) |
| `topic_level_findings` | `direction` | `finding_type` (STRENGTH/WEAKNESS) |
| `limitations` | `finding_id`, `limitation_type`, `indicators`, `evidence_refs` | `type`, `description`, `affected_metrics` (lower-case metric names) |
| limitation types | 9 own values (e.g. `INTERPRETATION_CAVEAT`) | the 9 authoritative values |
| extras | `maxLength`/`maxItems`, id patterns | none (no keyword the original did not have) |
| validator | `type/enum/required/properties/items/minItems/maxItems/uniqueItems/minLength/maxLength/pattern` | adds `$ref`/`$defs`; **fails closed** on any other keyword; strict `$` (a trailing newline does not match) |

Checks that the first delivery had and that no longer have a field to attach to were dropped (structured numeric
claims, `evidence_basis`). Their replacements: prose-number check, `claim_type` vs LIMITED evidence, category vs cited metric.

### Runtime template
The original template is now `RUNTIME_TEMPLATE`, verbatim, with exactly its three placeholders. Differences from sending
it as one user message (deliberate):
1. Policy, schema and the template's instructions go in the provider's **system** field; only the `Analyze only … </evidence_snapshot>`
   section (a literal slice, `USER_TEMPLATE`) plus the closing line is the **user** message. In the system rendering the
   snapshot placeholder is replaced by a pointer.
2. Single-pass substitution (a value containing `{{…}}` is never expanded); unknown placeholders raise.
3. JSON payloads escape `<`, `>`, `&`, U+2028/2029 (still valid JSON), so no runtime string can forge a tag. Tags are not the only defence.
4. The first delivery's `<<<…>>>` fences were removed; `RUNTIME_RULES` (compatible additions) were rewritten for the new schema.
5. The schema in the prompt is the contract's own object (single source), proven by a test; there is no separate provider-side
   generation schema because `LLMRequest` has no schema field (the Gemini client only requests `application/json`).

### Static prompt vs the 20 required behaviours
All 20 are present in the unchanged text (each has an assertion in `test_evidence_analysis_prompt.py`). **No prompt change was
needed, so `PROMPT_VERSION` stays `1.0.0`**; a pinned SHA-256 makes any future edit visible. `RUNTIME_TEMPLATE_VERSION`
is now `evidence-analysis-runtime-2.1.0` (policy 1.2.0 changed the runtime rules and the policy configuration, not the static prompt).

### Policy 1.0.0 → 1.1.0 and renamed vocabulary
Persistence period 14 days × 3 (was unresolved); recurrence ≥ 2; material academic conflict ≥ 30 pp; sufficiency rewritten
(single eligible academic = LOW; limited non-academic evidence alone = INSUFFICIENT; HIGH needs verified comparability);
`RECITATION` is `STUDY_COMMITMENT`; indicators are lower-case (`official_exams`…); trend values are
`SIGNIFICANTLY_IMPROVING/IMPROVING/STABLE/DECLINING/SIGNIFICANTLY_DECLINING/UNKNOWN`; persistence values are
`ISOLATED/RECURRING/PERSISTENT/RESOLVING/UNKNOWN` (`NOT_PERSISTENT` removed — migration: none stored anywhere);
performance level gained `UNKNOWN`; status mapping is now strict (MODERATE → COMPLETED only).

### Policy 1.1.0 → 1.2.0: what changed in the internal contracts
`policy_version` 1.2.0 (single constant, `POLICY_VERSION`); the prompt-facing policy JSON gained `problem_identity_policy`,
`resolving_policy`, `isolated_policy` and `collector_policies` (all other 1.1.0 values unchanged). `PersistencePeriodInput.problem_keys`
was REMOVED (identity is derived, never supplied; nothing stored it, no migration); `PersistenceInput.comparable_scope` was added;
`PersistenceResult` / the snapshot carry `verified` (all verified values) next to the single-valued `classification`;
`PersistencePeriodResult` carries the exact period value. `RUNTIME_RULES` were rewritten (runtime template 2.1.0); the static
prompt, the output schema and the runtime template text are unchanged. `EvidenceItem.persistence_set` was added for validation.

## Policy 1.2.0 — approved decisions and their status
IMPLEMENTED = pure logic + tests exist. DEFERRED = approved, awaiting the database-integration task (no collector exists).

| § | Decision | Status | Where |
|---|---|---|---|
| 2.1 | Exact arithmetic everywhere; displayed percentages truncated to 2 decimals (changes toward zero); display never an input | IMPLEMENTED | `evidence_policy` numeric model; snapshot `value_precision` block |
| 2.2 | Deterministic metric-level problem keys (`LOW_OFFICIAL_EXAM_PERFORMANCE`, `LOW_AI_QUIZ_PERFORMANCE`, `LOW_RECITATION`, `LOW_ATTENDANCE`, `LOW_VIDEO_COMPLETION`), only from ELIGIBLE + LOW | IMPLEMENTED (pure); collector DEFERRED | `PROBLEM_KEY`, `problem_keys_for` |
| 2.3 | RESOLVING: 3 consecutive eligible comparable 14-day periods, established problem, >= 5 pp at both steps | IMPLEMENTED | `classify_persistence` |
| 2.4 | ISOLATED: latest 3 eligible comparable periods, problem in exactly one | IMPLEMENTED | `classify_persistence` |
| 2.5 | Persistence on the LATEST three periods; no skipping of ineligible / missing periods; recurrence >= 2 kept | IMPLEMENTED | `classify_persistence` |
| 2.6 | INSUFFICIENT: limited factual observations allowed, status stays INSUFFICIENT_DATA | IMPLEMENTED (with a contract limitation, below) | `_check_insufficient` |
| 2.7 | `LATEST_COMPLETED_ATTEMPT` | IMPLEMENTED (pure selection); collector DEFERRED | `select_latest_completed_attempts` |
| 2.8 | Video: completed at >= 95 %, available >= 72 h | IMPLEMENTED (pure); collector DEFERRED | `evaluate_video_candidates` |
| 2.9 | Context-aware strength / weakness validation | IMPLEMENTED | `_check_direction` |
| 2.10 | LIMITED evidence supports descriptive observations, not interpretations | IMPLEMENTED | `_check_claim_strength` |
| 2.11 | UNKNOWN trend establishes nothing | IMPLEMENTED | `_resolve`, `_check_text` |
| 2.12 | Topic evidence optional; no mapping invented | IMPLEMENTED (unchanged) | — |

### Persistence classifications overlap — documented, no precedence rule
PERSISTENT, RECURRING, ISOLATED (the occurrence pattern) and RESOLVING (the trajectory) can hold together: attendance 30 → 40 → 50
is LOW in every period (PERSISTENT) and improves by >= 5 pp twice (RESOLVING); 50 → 56 → 70 is ISOLATED and RESOLVING. The snapshot
publishes every independently verified value (`problem_persistence.verified_classifications`); `classification` is only a
single-valued mirror (order PERSISTENT, RECURRING, ISOLATED, RESOLVING) kept for single-valued consumers. Output validation checks a
claim against the verified SET. RESOLVING never means "gone" or "good" and never supports a strength about current performance.
Interpretations that are NOT in the approved text and are therefore listed as open: "previously established" = the problem key is in
the OLDEST of the three periods; an older occurrence turns ISOLATED into RECURRING; PERSISTENT implies RECURRING.

### INSUFFICIENT evidence — the contract limitation
The authoritative schema has no neutral-observation array. A limited factual observation therefore lives in `detected_patterns`
(claim_type OBSERVATION, the metric's own category), which suggests a "pattern" it is not. It is NOT forced into strengths /
weaknesses, no schema field was added, and the convention is enforced: only a LIMITED metric item may be cited; no temporal or
persistence category; no INTERPRETATION; no evaluative wording (keyword heuristic); a LIMITED_EVIDENCE limitation per cited metric and
an INSUFFICIENT_EVIDENCE limitation are required. Strengths, weaknesses, conflicts and topic findings stay empty. A schema change (a
dedicated `observations` array) would be cleaner and needs a documented compatibility decision.

### Numeric precision — approved (2.1)
Canonical values are exact rationals; classification, trends, conflicts and persistence use them. Displayed values are floored to 2
decimals (changes truncated toward zero): 66.666… shows as 66.66; 54.999 shows as 54.99 and is LOW. Because every threshold is a
multiple of 0.01, a displayed value can never sit on the other side of a boundary than its level (property-tested). One residual
effect is mitigated, not removed: two displayed values can differ from the classified change (71.001 / 66.009 show as 71.00 / 66.00,
a visible +5.00, while the exact change is 4.992 → STABLE). The published `change_percentage_points` (4.99) is authoritative; the
snapshot says so (`value_precision`) and the runtime rules tell the model never to recompute a change from displayed values.

## Remaining open items (conservative behaviour in place; see `POLICY_GAPS`)
* **Comparability** (trend periods, exam vs quiz scope, persistence periods): asserted only by trusted backend input; default UNKNOWN.
* **Student-level (MIXED) trend**: not implemented; metric-level trends are authoritative.
* **Freshness timestamp**: staleness is judged from the evidence timestamp supplied with a metric; none supplied = not judged.
* **Problem identity scope**: metric-level only; "explicitly verified" non-metric problems and topic-level problems are not supported.
* **Collectors** (database): approved collector policies exist only as pure logic over already-fetched facts.

## Approved decisions awaiting the database-integration task
* Collectors that read `learning.Attempt` (→ `select_latest_completed_attempts`; never `best_attempt`, never `services.percent()`, which
  returns 0 for "no attempt"), `studentarea.QuizAttempt` (one attempt per quiz), attendance / recitation records, and video progress
  (→ `evaluate_video_candidates`: environment, published, assigned, availability timestamp >= 72 h, tracking validity, progress).
* Supplying evidence timestamps, comparability assertions and (for videos) availability timestamps: **never invented** — missing means
  excluded / UNKNOWN, not zero.

## Data dependencies (verified against the code)
Exams `learning.Attempt` · AI quizzes `studentarea.QuizAttempt` (one attempt per quiz) · attendance `scheduling.AttendanceRecord` ·
recitation `scheduling.RecitationRecord` · video `content.VideoProgress` — all exist, **no collector reads them yet**.
**No topic data exists** (no question↔topic relation in `learning`, `studentarea`, `content` or `academics`): topic evidence stays
optional and only fixture-backed. No historical or per-period aggregates exist either.

## What the deterministic validation does and does not prove
Proves: JSON/schema validity, identity and policy match, reference existence, evidence-eligibility constraints, category↔metric
consistency, strengths/weaknesses↔what they claim (current level, verified trend direction, verified persistence set),
temporal/persistence claims↔backend classification, limitation↔snapshot truth,
status↔sufficiency, finding-id uniqueness, no extra (state / confidence / action) fields.
Does **not** prove: that a sentence is true of the evidence it cites, that a number is attributed to the right metric, Arabic quality,
fairness, absence of invented causes, absence of paraphrased recommendations. The lexical checks (numbers in prose, change /
stability / persistence words, state / recommendation / confidence expressions) are heuristics: numbers spelled in words and
paraphrases bypass them; a flagged word can reject legitimate text. `test_known_limitation_*` tests pin these gaps. Level wording (HIGH / LOW claims) and evaluative wording under INSUFFICIENT evidence are
keyword checks too (inflected forms of the listed words are matched; synonyms are not).
A single ```` ```json ```` fence is tolerated (same convention as `quiz_contract`); the prompt asks for raw JSON.

## Test taxonomy
* Deterministic unit tests (policy, aggregation, snapshot, validator, prompt): no DB, no network.
* Mocked-provider tests (`test_evidence_analysis.py`): prove pipeline handling only — **not** model quality.
* Database integration, live-LLM evaluation, end-to-end, real-world validation: **not run / not built** (need an isolated PostgreSQL and an
  authorised test key; live evaluation must stay opt-in).

Run (no DB needed): `DJANGO_SECRET_KEY=<60+ chars> DJANGO_DEBUG=True DB_USER=x DB_PASSWORD=x DB_HOST=localhost python manage.py test ai.test_evidence_policy ai.test_evidence_aggregation ai.test_evidence_snapshot ai.test_evidence_analysis_contract ai.test_evidence_analysis_prompt ai.test_evidence_analysis ai.test_evidence_scenarios`

## Future production activation architecture (documented only — nothing below is implemented)
Approved capability: **`ai.performance_analysis`** (existing; no new capability, no plan change, the existing State Recommendation is
untouched). Every gate must pass, in this order, before any production LLM request:

1. a **global agent feature flag**, disabled by default — *does not exist yet* (a test pins that no such setting is present);
2. the existing **`ai.performance_analysis` entitlement** (today granted to every plan and trial, so it can never be the only gate);
3. **explicit teacher-environment-level activation** (storage not built);
4. an **authorised requester ↔ student relationship** (existing tenancy rules; collectors not built);
5. **stage-specific evidence eligibility and sufficiency** — Stage 01 only runs on evidence the snapshot builder accepted; a future state
   classification may run only when `permits_state_recommendation(sufficiency)` is true (MODERATE or HIGH; LOW and INSUFFICIENT never);
6. the applicable **autonomy and approval restrictions** (Stage 03; not built).

Real user presence alone activates nothing. With any gate closed there is no provider call. A future *limited* analysis on LOW
evidence would need its own explicit authorisation and a cost cap. The flag, the activation storage and the `AIOperation`
integration belong to a later integration task. `permits_state_recommendation` is a policy fact, not a switch: nothing calls it.

## Synthetic scenarios (Section 23)
`evidence_testing.SCENARIOS` holds all 19 required scenarios (invented numbers, opaque `*.synthetic.*` scope references). They test the
CONTRACT; they are not evidence of educational effectiveness and do not correspond to any data a production source yields today.
Expected sufficiency per scenario is asserted in `test_evidence_scenarios.py` from independently written expectations.

## Conflict-boundary interaction (approved thresholds)
HIGH (>= 85) and LOW (< 55 for exams, < 50 for quizzes) are always more than 30 points apart (smallest possible gap: 30.01 for
quiz-HIGH vs exam-LOW, 35.01 the other way). So "difference below 30" and "exactly 30" cannot co-occur with the required opposite levels.
They are tested on the generic calculation (a test-only policy with `conflict_require_opposite_levels=False`), and the unreachability
is itself asserted (`ConflictBoundaries`). No impossible fixture is fabricated.

## Section 24 coverage map
A thresholds/samples/zero/100/null/invalid/precision: `ThresholdNeighbourhood`, `LevelBoundaries`, `NumericPrecision`, `MinimumSampleBoundaries`, `MissingVersusZero`, `EligibilityRules` (policy).
B sufficiency: `SufficiencyTruthTable` (every count x conflict-state combination), `SufficiencyPolicy`.
C conflict: `AcademicConflict`, `ConflictBoundaries`, scenarios.
D aggregation: `test_evidence_aggregation.py` (incl. the approved 78.75 example, `PreselectedRecords`).
E temporal: `TrendBoundaries`, `LikeForLikeTrends`, `ExactWindowBoundariesAndTimezones`, `EligibilityRules` (freshness).
F persistence/recurrence: `RecurrenceAndPersistence`, `NonConsecutivePersistence`, snapshot `Persistence_`.
G contract: `SchemaReconciliation`, `SchemaValidatorKeywords`, `SchemaCompliance`, `References`, `IdentityAndVersion`, `TopicFindings`, `CategoryEnumerations`.
H prompt: `test_evidence_analysis_prompt.py` (incl. `PrivacyAndSubstitution`). Correct construction narrows the injection surface; it does not eliminate the risk.
I provider failures (mocked only): `ProviderFailures`, `MalformedAndInvalidResponses`, `RejectedBeforeDownstreamUse`.
J regression: the 159 database-independent legacy tests (`test_llm`, `test_quiz_generation`, `test_content_validation`, `test_tutor_prompt`).

## Future integration (out of scope here)
New `AIOperation.Kind` + migration; capability gate (`billing.capabilities`) **plus** a separate explicit activation flag and
per-environment authorisation (the existing `ai.performance_analysis` capability is granted to every plan); collectors using
`environments.tenancy`; Stage 02/03 consume `EvidenceAnalysisResult.result` together with the same `EvidenceSnapshot`.
