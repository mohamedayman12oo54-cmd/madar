# Stage 04 — Pipeline integration, validation and controlled execution (MADAR-ISMA-S04)

Status: **implemented, disabled by default** (`AGENT_FEATURE_ENABLED=false`). Nothing was deployed or activated; the new
migration was created but not applied anywhere.

## What was added

| Area | Where |
|---|---|
| Activation gates | `agent_gates.py` |
| Evidence collectors (pure builders + scoped DB reads) | `agent_collectors.py` |
| Orchestration, persistence, worker entry | `agent_pipeline.py` |
| Approval lifecycle, autonomy modes, quotas, quiz adapter, audit | `agent_execution.py` |
| Models: `AgentActivation`, `AgentRun`, `InterventionProposal`, `AgentAuditEvent` (+ operation kind `monitoring_agent`) | `agent_models.py`, `models.py`, `migrations/0006_*` |
| Teacher API `/api/v1/ai/agent/…` | `agent_views.py`, `urls.py` |
| Worker hook (agent branch + quiz progress sync) | `processing.py` (two small additions) |
| Frontend API client (no screens redesigned) | `apps/web/src/lib/agentApi.js` |

Legacy State Recommendation (`providers.recommend_state`, `/state-recommendations/`) and the Study Assistant / AI Quiz
paths are untouched; the old count-based `at_risk` rule remains exactly as it was.

## Activation gates (all must hold; re-checked at API, in the worker, after the model call, at approval and at execution)

1. `AGENT_FEATURE_ENABLED` (settings/env, default **False**). While off, every `/ai/agent/*` route except `status` is 404.
2. Existing capability `ai.performance_analysis` (no capability or plan was added or changed).
3. Explicit `AgentActivation.enabled` for the environment (no row = off).
4. Requester is the environment **owner** teacher and the student is an **active** enrollment of that environment.
5. Evidence eligibility is enforced by Stage 02/03 themselves; 6. autonomy/approval/limits by `agent_execution.py`.

## Pipeline

`submit_analysis` (API) → pending `AIOperation(kind=monitoring_agent)` + `AgentRun` (one in-flight run per enrollment is a DB
constraint) → worker claims it (`processing.claim`) → gates → `collect_snapshot` → **one** `EvidenceSnapshot` → Stage 01 →
Stage 02 (the service itself bypasses the model for LOW/INSUFFICIENT evidence) → Stage 03 → gates again → one short
transaction persists the run, proposals and audit events. No transaction is held across an LLM call; no extra retry loop exists
(transport retries stay in `LLMClient`); a failed later stage never reruns an earlier one.

| Outcome | Run status | Kept |
|---|---|---|
| gate refused / scope violation | `rejected` | nothing |
| Stage 00 or 01 failure | `failed` | nothing downstream runs |
| Stage 02 or 03 failure | `partial` | valid earlier stages; no fabricated result; not "current" |
| all stages valid | `completed` | becomes the single `is_current` run; the previous one stays as history |

## Collectors — decisions and limitations (nothing invented)

* Windows: primary 30 d, previous 30 d, persistence 3 × 14 d; half-open, anchored at an explicit reference time.
* Exams / AI quizzes: latest completed attempt per distinct assessment; absent attempts are absent, never 0. Madar's grading is read only.
* Attendance / recitation: records of **closed** sessions only; system-written absences (`auto_marked`) count (existing domain rule).
* Video: distinct published, targeted videos, ≥ 72 h available, ≥ 95 % progress. **Limitation:** audience-assignment history is not
  stored, so availability = max(publication, enrollment creation) (possible overestimate); progress has no history, so previous
  windows get no video evidence; a tracked video with no progress row counts as not completed. These are product decisions to confirm.
* Comparability of periods and of exams vs quizzes is **never asserted** → trends stay UNKNOWN; PERSISTENT/RECURRING work without it.
* No topic evidence; no content↔concern mapping exists, so `relevant_indicators` stay empty and Stage 03's own policy keeps
  `TARGETED_QUIZ` / `VIDEO_REVISION` ineligible in production **until such a source exists** (the adapter below is ready for it).
* The snapshot carries opaque refs (`env.<id>`, `enr.<id>`) and no student name.

## Autonomy, approval, execution

* `SUGGEST_ONLY` (default): proposals are advisory (`proposed`), nothing executes.
* `CREATE_WITH_APPROVAL`: proposals are `pending_approval`; only the environment owner can approve/reject/cancel; execution needs `approved`.
* `AUTOMATIC_WITHIN_LIMITS`: only `TARGETED_QUIZ`, only when `quiz_weekly_limit` is configured (NULL = automatic disabled).
* Only `TARGETED_QUIZ` is executable; every other type is advisory (no execution capability exists).
* Guardians are read-only and never approvers (no parent authority over teacher-owned actions is defined). Parents have no agent route.
* Approval is a status transition on one proposal row under a lock: it cannot be replayed or reused for another proposal; a newer
  analysis makes older proposals stale; optional TTL expires them.
* Execution re-derives everything: gates, mode, status, expiry, current run, content published + targeted + quiz source ready
  (`prepare_quiz_source`), `ai.quiz_from_video`, weekly quota (row-locked), one quiz operation per proposal (`OneToOne`).
* The quiz is an ordinary `quiz_generation` operation (existing pipeline, config, validation); statuses distinguish
  `pending_approval` → `approved` → `executing` (generation requested) → `completed` (operation completed **and** a Quiz exists).

Limits are teacher-configured and NULL until set: `quiz_weekly_limit`, `min_analysis_interval_hours`, `approval_ttl_hours`. No demo value is a default.

## API (owner teacher only)

`GET status/` · `GET|PUT settings/` · `POST analyses/` · `GET runs/<id>/` · `GET enrollments/<id>/` · `GET proposals/` ·
`POST proposals/<id>/{approve|reject|cancel|execute}/` · `GET activity/`. The official teacher state and the AI recommendation are
separate, labelled objects; there is no confidence figure. Refusals return `{code, detail}` with a stable code.

## Not done / blocked (documented, fail closed)

* Student/parent agent screens (`apps/web/src/agent/*`) are a dev-only mock whose fields (confidence %, topics, autonomy) have no
  backend source and no authorized student/parent route; they were not wired. Only the API client + tests exist.
* Parent approvals, notifications for proposals, topic-level evidence, content relevance, comparability assertions: no backend support.
* Concurrency (row locks, simultaneous quota requests) is designed for PostgreSQL but was **not executed** on PostgreSQL.
* Semantic correctness of model prose is not guaranteed by structural/lexical validation; a teacher reviews every result.

## Stage 05-A — independent provider and evaluation

The three stages now obtain their client from `ai.agent_llm.get_agent_llm_client()` (AGENT_LLM_* settings, OpenAI-compatible
adapter), never from the AI Quiz / Gemini client; `run_stages` builds it once per run and records `llm_calls` (usage, latency,
attempts) in each stage's metadata. Missing agent credentials are an explicit Stage 01 `config` failure, never a Gemini fallback.
Evaluation harness, dataset and CLI: see [AGENT_EVALUATION.md](AGENT_EVALUATION.md).
