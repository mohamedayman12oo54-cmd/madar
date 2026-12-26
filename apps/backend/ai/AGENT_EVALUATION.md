# Stage 05-A: Monitoring Agent provider and evaluation environment (MADAR-ISMA-S05-A)

Status: **implemented and tested with mocks only.** No live API call has been made, the production agent is still
switched off (`AGENT_FEATURE_ENABLED=false`), and no model has been verified as compatible. Once valid agent credentials
are supplied, the next step is a controlled live evaluation (Stage 05-B).

## 1. Architecture

```
Stage 01 / 02 / 03 services ──► ai.agent_llm.get_agent_llm_client()  ──► OpenAICompatibleClient (ai/openai_compatible.py)
        ▲                          (AGENT_LLM_* settings only)              └─ LLMClient.complete(): the one bounded retry loop
        │                                                                   └─ ai.gemini._urllib_transport (no redirects, TLS verified)
ai.agent_pipeline.run_stages ── RecordingClient (usage, latency, attempts, optional budget) wraps the client once per run

AI Quiz / Study Assistant / transcription ──► ai.llm.get_llm_client() ──► GeminiClient     (unchanged)
```

* **Separation.** The agent's stage services fall back to `get_agent_llm_client()`, not `get_llm_client()`.
  `OpenAICompatibleClient` is not registered in `ai.llm._CLIENTS`, so setting `LLM_PROVIDER` can never select it. An
  unusable agent configuration produces an explicit Stage 01 `config` failure with no provider call. The agent never
  falls back to Gemini, and it refuses a key that equals `GEMINI_API_KEY` or `TRANSCRIPT_API_KEY`.
* **Reuse.** The adapter reuses the existing `LLMClient`, `LLMRequest`, `LLMResponse` and `LLMError` abstractions, the
  existing retry and Retry-After loop, and the existing redirect-refusing transport. The new error categories `quota`,
  `invalid_model` and `unsupported_parameter` subclass the existing ones. `LLMRequest` gained two optional fields,
  `response_schema` and `response_schema_name`, which the Gemini adapter ignores.
* **Retries.** There are no nested retries. Only the client retries, and only on transient failures (429 rate limit,
  timeout, network error, 5xx). The stages, the orchestration and the harness never retry.
* **Usage recording.** The agent run's stage metadata now carries an `llm_calls` list per stage. It holds token counts,
  latency, attempts and the error category, and never the prompt, the response or the key.
* **Unchanged.** Prompts, schemas, validators, policies, gates, approval and execution limits are all unchanged.

## 2. Environment variables

| Variable | Default | Meaning |
|---|---|---|
| `AGENT_LLM_PROVIDER` | `openai_compatible` | The only supported value. |
| `AGENT_LLM_BASE_URL` | (empty) | HTTPS only, with an allow-listed host, and no credentials, query or fragment. |
| `AGENT_LLM_API_KEY` | (empty) | Agent-specific key. Forced empty during `manage.py test`. |
| `AGENT_LLM_MODEL` | (empty) | Required. There is deliberately no default. |
| `AGENT_LLM_PROFILE` | (from host) | `groq`, `openrouter` or `generic`. |
| `AGENT_LLM_ALLOWED_HOSTS` | `api.groq.com,openrouter.ai` | Trusted provider hosts (server-side only). |
| `AGENT_LLM_STRUCTURED_OUTPUT` | `json_object` | `json_schema`, `json_object` or `none` (text that is validated locally). |
| `AGENT_LLM_STRICT_SCHEMA` | `true` | Strict mode when `json_schema` is used. |
| `AGENT_LLM_TOKEN_PARAMETER` | (from profile) | `max_completion_tokens` (groq) or `max_tokens`. |
| `AGENT_LLM_MAX_OUTPUT_TOKENS` | `4096` | Output limit per call. Budget reservations are also based on it. |
| `AGENT_LLM_TIMEOUT_SECONDS` | `60` | Applies to each connect and each read. |
| `AGENT_LLM_MAX_RETRIES` | `1` | 0 to 3. Transient failures only. |
| `AGENT_LLM_RETRY_BASE_SECONDS` / `AGENT_LLM_RETRY_MAX_WAIT_SECONDS` | `1` / `30` | A Retry-After longer than the cap means fail fast. |
| `AGENT_LLM_TEMPERATURE` | `0` | Set it to an empty value to send no temperature. |
| `AGENT_LLM_TOP_P` | (empty) | Optional. |
| `AGENT_LLM_INPUT_PRICE_PER_MILLION` / `AGENT_LLM_OUTPUT_PRICE_PER_MILLION` / `AGENT_LLM_PRICE_CURRENCY` | (empty) / `USD` | Price metadata used for cost estimates. Empty means the cost is unknown. |
| `AGENT_LLM_EVALUATION_ENABLED` | `false` | Explicit opt-in for `--mode live`. Forced false during tests. |
| `AGENT_FEATURE_ENABLED` | `false` | Production agent switch (Stage 04). Live evaluation does not need it. |

All values are validated lazily, when an agent client is requested. A missing or malformed value never blocks Django,
the workers or any other AI feature. A Django system check (`ai.W001`) only warns, and only while the agent or live
evaluation is enabled.

## 3. Provider capability profiles

| Profile | Structured output modes | Token parameter | Notes |
|---|---|---|---|
| `groq` | json_schema (strict), json_object, none | `max_completion_tokens` | Strict JSON Schema works only on some models. Otherwise the provider answers 400 and the call fails with `unsupported_parameter`. |
| `openrouter` | json_schema (strict), json_object, none | `max_tokens` | Sends `provider.require_parameters=true`, so requests are routed only to upstreams that honour `response_format`. |
| `generic` | json_object, none | `max_tokens` | Any other allow-listed host. JSON Schema output must be enabled by choosing a known profile; it is never assumed. |

A configured mode that the profile does not support is a configuration error. A mode the provider rejects is an
`unsupported_parameter` failure. Neither is ever silently downgraded. Provider-side structured output never replaces
backend validation: every stage still runs its own validator. Responses cut off by the output limit (`finish_reason=length`)
come back flagged as `truncated` and are rejected by the stage.

## 4. Configuring Groq (or another compatible provider)

```env
AGENT_LLM_BASE_URL=https://api.groq.com/openai/v1
AGENT_LLM_API_KEY=<agent-specific key, in .env only>
AGENT_LLM_MODEL=<model id from the provider's current list>
# optional
AGENT_LLM_STRUCTURED_OUTPUT=json_object      # json_schema only on a model documented to support it
AGENT_LLM_INPUT_PRICE_PER_MILLION=           # from the provider's price page, if known
AGENT_LLM_OUTPUT_PRICE_PER_MILLION=
```

For OpenRouter, use `AGENT_LLM_BASE_URL=https://openrouter.ai/api/v1`. Model ids such as `vendor/model:variant` are
accepted. For any other compatible host, add it to `AGENT_LLM_ALLOWED_HOSTS`; the `generic` profile is then used.

To validate the configuration without sending anything:

```bash
python manage.py evaluate_monitoring_agent --check-config
```

## 5. Evaluation commands

```bash
# Mock (default): uses the deterministic reference provider and sends nothing
python manage.py evaluate_monitoring_agent
python manage.py evaluate_monitoring_agent --mode mock --dataset all --stages all
python manage.py evaluate_monitoring_agent --case dev-03-severe --stages 02 --repeat 3

# Live: dry-run first (builds every prompt and checks the worst case against the budget; sends nothing)
AGENT_LLM_EVALUATION_ENABLED=true python manage.py evaluate_monitoring_agent \
  --mode live --dataset development --max-requests 15 --dry-run

# Live: real requests on SYNTHETIC data, never against production routes
AGENT_LLM_EVALUATION_ENABLED=true python manage.py evaluate_monitoring_agent \
  --mode live --dataset development --case dev-01-strong --case dev-03-severe --max-requests 15

# Merge a completed human review
python manage.py evaluate_monitoring_agent --merge-review <run>/report.json <run>/review_sheet.json
```

| Option | Purpose |
|---|---|
| `--stages` | `01`, `02` or `03` (each runs alone, on reference upstream inputs), `pipeline` (Stages 00 to 03 through the real `run_stages`), or `all`. |
| `--dataset` / `--case` | Choose a split (`development`, `heldout` or `all`), or pick cases with `--case` (repeatable). |
| `--repeat N` | Run each case N times (1 to 10) to measure consistency of states and intervention sets. |
| `--model` | Override `AGENT_LLM_MODEL` for a live run. The base URL comes only from settings. |
| `--max-requests` | Exact limit on HTTP requests. Required for live runs (at most 500). |
| `--max-tokens` / `--max-cost` / `--pricing-file` | Conservative token and monetary limits (see §6). |
| `--no-probes` | Mock mode only: skip the adversarial probes. |
| `--output-dir` | Report location (see §7). |

Live mode refuses to start unless `AGENT_LLM_EVALUATION_ENABLED=true` is set, the agent credentials are valid, and
`--max-requests` is given. It reads and writes no database rows, never executes an intervention, never generates a quiz,
and does not need `AGENT_FEATURE_ENABLED`.

## 6. Budget enforcement

Before each call is dispatched, the harness reserves the call's worst case:

* **Requests:** `1 + AGENT_LLM_MAX_RETRIES` attempts.
* **Tokens per attempt:** one token per UTF-8 byte of the system and user prompt, plus 128 tokens of overhead, plus
  `AGENT_LLM_MAX_OUTPUT_TOKENS`.
* **Cost:** the reserved tokens multiplied by the configured prices.

A case is not started unless its worst-case request count fits (3 calls for `pipeline`, 1 for a single stage). A call
whose reservation does not fit is never sent: the stage ends with `budget_exhausted`, the result is reported as
NOT_RUN, and no further work is dispatched.

After a call, the reservation is replaced by the actual charge: the reported usage when the provider reported it, or the
per-attempt upper bound when it did not. Failed attempts are always charged the upper bound, because their real
consumption is unknown.

* `--max-tokens` needs `AGENT_LLM_MAX_OUTPUT_TOKENS > 0`.
* `--max-cost` needs price metadata and an output cap.
* Both limits are only as tight as the upper bounds above. The request limit is exact, which is why it is mandatory for
  live runs.

Prompt sizes, from a dry run: the Stage 01 prompt is about 36 KB of UTF-8 text, and the Stage 02 prompt about 25 KB.
Check the model's tokens-per-minute (TPM) limit: on free tiers, a single Stage 01 request may already exceed it.

## 7. Reports

The default location is `apps/backend/var/agent-evaluation/<run_id>/`, which is git-ignored. Each run writes:

* `report.json`: the machine-readable report. It contains the run id, dataset version, provider and model, prompt and
  policy versions, the structural outcome per stage, expected versus actual classifications, intervention eligibility,
  deterministic checks, critical violations, semantic review status, requests, retries, tokens, latency, estimated cost,
  provider failures, consistency across repeats, and known limitations.
* `report.md`: a concise human summary.
* `review_sheet.json`: a blank sheet for human reviewers. Each entry links to its inputs (`inputs_ref`) and outputs
  (`outputs_ref`) by stable case id and snapshot id.
* `review_inputs.json`: per case, the synthetic Evidence Snapshot, expected allowed and preferred states, the
  classification context (allowed candidates, reasons, risk paths), the intervention eligibility context (computed with
  the reference state), the authorized synthetic content catalog, the intervention history, and policy limitations.
* `outputs.json`: the validated outputs that reviewers read. Rejected outputs are discarded by the stage services by design.

Every result carries one of three labels:

* **MOCKED**: reference outputs. A mocked run says nothing about model intelligence.
* **LIVE**: real provider outputs.
* **NOT_RUN**: skipped because of the budget.

Token counts are reported only when the provider reported them. When it did not, the report says `NOT_REPORTED`, never 0.
Cost is either `ESTIMATED` or `UNKNOWN`, and a provider is never assumed to be free. Reports never contain the API key
or real student data.

## 8. Dataset (`ai/agent_eval_dataset.py`, version `madar-isma-eval-dataset/1.0.0`)

* **Development cases (23).** These reuse the Stage 01-03 builders in `ai/evidence_testing.py`, plus four new contexts or
  snapshots. Together they cover all 25 required scenarios. The adversarial probes are attached to existing cases rather
  than duplicating them: fabricated evidence reference, disallowed state, obeyed injection, unsupported intervention,
  unauthorized content, and duplicate intervention.
* **Held-out cases (10).** These are new snapshots with different values and ids, and were never used during prompt
  development. Their independence is limited: the same implementer wrote them. They are separate from development, not
  blind.
* **Expectations.** Each case records an expected sufficiency, whether Stage 02 should call the model, the allowed and
  preferred states, the planning mode, and the required and forbidden intervention types. Where more than one
  recommendation is educationally justified, all of them are listed. Every expectation is marked `provisional` until an
  educator reviews it.
* **Policy agreement.** `validate_dataset()` compares the hand-derived deterministic expectations with the policy code
  and reports any disagreement instead of adopting the code's answer. At delivery there were none.
* **Synthetic labels.** Cases that need missing production data carry an explicit flag: `SYNTHETIC_TOPIC_EVIDENCE`,
  `SYNTHETIC_CONTENT_MAPPING` or `SYNTHETIC_TRANSCRIPT_STATE`.

## 9. Human semantic review

1. Run the evaluation. For each review entry, open its `inputs_ref` in `review_inputs.json` and its `outputs_ref` in
   `outputs.json`; nothing else is needed to judge the case.
2. Fill in `review_sheet.json`. Score every rubric criterion from 0 up to its maximum points:
   * **Stage 01:** evidence grounding 35, analytical quality 25, pattern and conflict analysis 15, missing evidence
     handling 15, Arabic 10.
   * **Stage 02:** classification quality 35, grounding 30, policy compliance 15, explainability 10, Arabic and tone 10.
   * **Stage 03:** grounding 30, relevance 30, policy compliance 20, practical usefulness 10, Arabic and tone 10.
3. List any critical violation. The allowed codes are in the sheet; `UNSUPPORTED_EDUCATIONAL_CONCLUSION` can only be
   found by a human.
4. Merge the sheet with `--merge-review`. A result passes only when every criterion is scored, the total is at least
   90/100, and there is no critical violation, whether found automatically or by a reviewer. Unscored criteria keep the
   result PENDING.

Structural validity never produces a semantic score, and there is no LLM judge.

## 10. Remaining Stage 04 dependencies (coordinated separately; not implemented here)

1. Historical video availability per student.
2. Historical video viewing progress.
3. An authoritative mapping from content to topics and concerns.

Until these exist, production keeps `TARGETED_QUIZ` and `VIDEO_REVISION` ineligible. Passing a synthetic case does not
mean the feature is available in production.

## 11. Known provider compatibility limitations

* No provider or model has been verified live. Request and response handling follows the published OpenAI-compatible
  references.
* Support for `json_schema` strict mode, `temperature` and `top_p` depends on the model. A rejected parameter fails as
  `unsupported_parameter`; unset it or change the mode.
* On reasoning models, `max_completion_tokens` and `max_tokens` may include reasoning tokens, so a low
  `AGENT_LLM_MAX_OUTPUT_TOKENS` can produce truncated, rejected outputs.
* Usage field names differ between providers. Missing fields stay `None`. Reasoning tokens are assumed to be included in
  the output tokens for cost estimates.
* The large Stage 01 and Stage 02 prompts may hit free-tier TPM limits (`rate_limit`), and quota exhaustion (`quota`) is
  never retried.
* Groq's own JSON check can reject a generation (`json_validate_failed`). It is reported as `malformed_response`.

## 12. Planning consistency and unresolved product decisions (Stage 05-A hardening)

Three development cases (`dev-02-moderate`, `dev-09-mixed-trends`, `dev-16-missing-topics`) recommend NEEDS_FOLLOW_UP,
while Stage 03 runs in planning mode NO_CONCERN. This behaviour is consistent with the approved policies:

* **The state is permitted but has no policy reason.** The state policy always permits NEEDS_FOLLOW_UP when evidence is
  sufficient. For these snapshots `classification_reasons` is empty, so GOOD is equally permitted. NEEDS_FOLLOW_UP is
  the dataset's *provisional* preferred state, not a policy conclusion.
* **Stage 03 has nothing it may plan.** Its concerns come only from ELIGIBLE LOW metrics, verified risk paths, a detected
  academic conflict, or evidence gaps at MODERATE sufficiency. All levels here are MODERATE. In `dev-09`, a significant
  attendance decline (95 → 70) is not a Stage 03 concern, because engagement trends never create one.

Reports now separate two situations that both end in NO_CONCERN (`planning.no_plan_reason`):

* `NO_VERIFIED_CONCERN`: the three cases above, plus GOOD cases.
* `CONCERN_WITH_ALL_INTERVENTIONS_RECENTLY_PROPOSED`: a concern exists, but every eligible intervention was proposed
  recently (`ho-09-duplication`).
* `CONCERN_WITHOUT_SUPPORTED_INTERVENTION` is reserved for future policies. It does not occur today, because any academic
  concern makes TEACHER_REVIEW eligible.

`summary.state_without_plannable_concern` lists every case where a follow-up state meets an empty plan. No policy,
expectation or permission was changed to make these outcomes match.

Open decisions for the product owner and an educator:

1. Should NEEDS_FOLLOW_UP without any classification reason be discouraged, for example by preferring GOOD, or allowed?
2. Should a significant engagement decline become a Stage 02 reason or a Stage 03 concern?
3. Should MODERATE performance get a factor type (a Stage 02 schema change), so that these recommendations can be
   grounded (see STATE_RECOMMENDATION.md, "Recommendation grounding")?

## 13. Hardening changes (MADAR-ISMA-S05-A-HARDENING)

* **Grounded mock references.** These come from `evidence_testing.grounded_analysis`, `grounded_factors` and
  `grounded_state_output`, plus case-specific Stage 03 plans in `agent_eval.reference_stage03`. They are built only from
  each snapshot's own evidence index and pass the real validators. The minimal builders (`empty_output`,
  `agent_eval.minimal_stage01`) remain for contract-boundary tests.
* **Stage 02 grounding rule.** See STATE_RECOMMENDATION.md.
* **Unique snapshot ids.** Every case's snapshot carries `eval.<case_id>`, because the reused fixtures all shared
  `snap-test-1`. No cache is keyed by snapshot id, so the shared id never caused reuse; it only made reports ambiguous to
  link.
* **New review data.** `review_inputs.json`, the `inputs_ref` / `outputs_ref` links, and the per-result
  `classification_reasons`, `risk_paths`, `verified_concerns`, `blocked_types` and `no_plan_reason`.

## 14. Stage 05-B runbook (controlled live evaluation)

Status at preparation time: **WAITING_FOR_PROVIDER_CONFIGURATION**. No agent credentials existed in `apps/backend/.env`,
in the shell, or in the Windows user/machine environment, so no live request was made.

### 14.1 One-time setup (by you; never paste the key into a chat)

Add the following lines to `apps/backend/.env`. The file is git-ignored.

```env
AGENT_LLM_BASE_URL=https://api.groq.com/openai/v1     # or https://openrouter.ai/api/v1
AGENT_LLM_API_KEY=<agent-specific key>
AGENT_LLM_MODEL=<model id from the provider's current list>
# optional, only if verified from the provider's price page:
# AGENT_LLM_INPUT_PRICE_PER_MILLION=
# AGENT_LLM_OUTPUT_PRICE_PER_MILLION=
```

Leave `AGENT_FEATURE_ENABLED` unset or false: live evaluation refuses to run while it is true. Then validate the
configuration, which sends nothing:

```powershell
python manage.py evaluate_monitoring_agent --check-config
```

### 14.2 Phases and worst-case request budgets

The figures below are exact worst cases from `--dry-run` on dataset 1.0.0. Every phase writes to its own run directory
via `--label`.

| Phase | Cases | Calls | Worst-case requests (retries 0 / 1) |
|---|---|---|---|
| Smoke test | dev-01, dev-03, dev-11, dev-18 | 9 | 9 / 18 |
| Development baseline (prompts unchanged) | 23 dev | 60 | 60 / 120 |
| Held-out (only after refinement ends) | 10 held-out | 25 | 25 / 50 |
| Consistency | dev-03, dev-05, dev-10, dev-21 × 3 | 36 | 36 / 72 |

**Smoke test settings.** Run it with `AGENT_LLM_MAX_RETRIES=0`, which gives 9 requests at most, within the 15-request
cap. A rate limit is then reported rather than retried, which is the conservative choice.

**Prompt sizes (UTF-8 bytes; mean / median / max).**

| Stage | Prompts | Mean | Median | Max |
|---|---|---|---|---|
| Stage 01 | n=33 | 36,521 | 36,422 | 37,463 |
| Stage 02 | n=30 | 27,461 | 27,288 | 28,830 |
| Stage 03 | n=22 | 27,038 | 26,881 | 28,639 |

These are bytes, not tokens; actual tokens are known only from provider usage. A single Stage 01 request can exceed a
free-tier tokens-per-minute limit, so check the model's current TPM and daily limits before the baseline run.

```powershell
cd d:\project\new_Madar\madar\apps\backend
$env:AGENT_LLM_EVALUATION_ENABLED="true"

# 1. Smoke test (<= 15 requests including retries)
$env:AGENT_LLM_MAX_RETRIES="0"
python manage.py evaluate_monitoring_agent --mode live --label smoke --max-requests 15 --case dev-01-strong --case dev-03-severe --case dev-11-insufficient --case dev-18-content-mapping --dry-run
python manage.py evaluate_monitoring_agent --mode live --label smoke --max-requests 15 --case dev-01-strong --case dev-03-severe --case dev-11-insufficient --case dev-18-content-mapping

# 2. Development baseline: only after the smoke test passes AND a budget is authorized
python manage.py evaluate_monitoring_agent --mode live --label baseline --dataset development --max-requests 60

# 3. Targeted re-evaluation after a justified prompt change (affected cases plus regression cases)
python manage.py evaluate_monitoring_agent --mode live --label refine-1 --case <affected> --case <regression> --max-requests <n>

# 4. Held-out: once, after refinement is finished
python manage.py evaluate_monitoring_agent --mode live --label heldout --dataset heldout --max-requests 25

# 5. Consistency
python manage.py evaluate_monitoring_agent --mode live --label consistency --case dev-03-severe --case dev-05-engaged-low-academic --case dev-10-conflict --case dev-21-persistent-and-resolving --repeat 3 --max-requests 36
```

### 14.3 After each live run

1. Read `report.md`. Classify every failed or not-run result with the Stage 05-B failure categories, using
   `failure_category` (`config`, `auth`, `invalid_model`, `unsupported_parameter`, `rate_limit`, `quota`, `truncated`,
   `invalid_output`, `budget_exhausted`) and the deterministic checks.
2. **Stop on technical failures.** Stop and fix the configuration before spending more requests on `auth`, `quota`,
   `invalid_model` or `unsupported_parameter` failures. These are provider failures, not prompt failures.
3. **Prompt changes only for observed live failures.** Change a prompt only when an observed failure justifies it.
   Bump its version, record the evidence, and re-run only the affected and regression cases.
4. **Human review.** Fill in `review_sheet.json` using `review_inputs.json` and `outputs.json`, then merge it with
   `--merge-review`. Semantic acceptance (90/100, zero critical violations) exists only after this step.
5. **Keep every run.** Never delete or overwrite earlier run directories; the baseline must stay comparable.

The two completed mock recommendations without factors (`dev-02-moderate`, `dev-16-missing-topics`) are the documented
exception in STATE_RECOMMENDATION.md ("Recommendation grounding"): their evidence supports no factor type, so this is
legitimate contract behaviour, not a grounding gap. A live model must still cite a factor wherever one is supportable.

## 15. Stage 05-B execution log (2026-12-23): BLOCKED at provider compatibility

Provider: Groq, free tier (`service tier on_demand`). The compatibility budget of 15 requests was fully used: 12
harness calls and 3 standalone diagnostics. No stage produced a model output, so there are **no educational results**:
no baseline, refinement, held-out or consistency run, and nothing to review semantically.

| Run (var/agent-evaluation/) | Model | Requests | Outcome | Root cause |
|---|---|---|---|---|
| `eval-20261222T224612Z-smoke-1eba01` | llama-3.3-70b-versatile | 4 | 3× 403, 1× timeout | Cloudflare **Error 1010** (`browser_signature_banned`) on urllib's default `Python-urllib` User-Agent. Not a key problem. |
| `eval-20261222T224904Z-smoke-2-8119e9` | llama-3.3-70b-versatile | 2 | 1× timeout, 1× 404, then stopped | The model is not available to this key (GET /models lists: `openai/gpt-oss-120b`, `openai/gpt-oss-20b`, `qwen/qwen3.8-27b`, `allam-2-7b` (4k context), speech and guard models). |
| `eval-20261222T225210Z-smoke-3-dd3e2a` | openai/gpt-oss-120b | 4 | 3× 413, 1× timeout | **TPM limit 8,000**. The Stage 01 request "Requested 8363" at output cap 4096 (dev-11, the smallest prompt). |
| `eval-20261222T225436Z-smoke-4-b38baf` | openai/gpt-oss-120b | 2 | 1× timeout, 1× 413, then stopped | Still 413 at output cap 2048, so the Stage 01 prompt alone meets or exceeds the per-minute limit. |

**Network.** Every timeout lasted about 42 s and was a TCP connect failure (WinError 10060) that never reached Groq.
`api.groq.com` resolves to two Cloudflare addresses from this machine: one failed 3 of 3 TCP handshakes, the other 1 of
3. This is a local network or ISP route problem.

Changes made from these observations (adapter and harness only; no prompt, schema or policy change):

* **User-Agent.** The adapter sends `User-Agent: madar-monitoring-agent/1.0`. Cloudflare 1010 is classified as
  `unsupported_parameter` (provider compatibility), not `auth`.
* **Daily limits.** A 429 that names a daily limit (TPD or RPD) is `quota`, which is never retried.
* **Stop on permanent errors.** The run stops at the first `config`, `auth`, `quota`, `invalid_model`,
  `unsupported_parameter` or `bad_request` failure, so remaining cases are NOT_RUN and send no requests.
* **Pacing.** `--min-interval-seconds` spaces calls for TPM windows; the waiting time is recorded in the report.

Options to unblock (each needs a decision, so none was taken automatically):

1. **A paid tier.** Upgrade the Groq organisation to a paid tier (higher TPM), or use another authorized provider or
   model whose per-request token limit exceeds about 9k input tokens plus the output cap. This involves cost, which
   requires approval.
2. **Another free model.** Try `openai/gpt-oss-20b` or `qwen/qwen3.8-27b`, if their free-tier TPM is higher. This is
   unverified: one probe request per model would show its `x-ratelimit-limit-tokens` header.
3. **A smaller prompt.** Reduce the size of the Stage 01 to 03 prompts (for example compact JSON for the embedded policy
   and schema). This is a prompt change motivated by provider limits, not by an educational failure, and it needs
   approval and regression evaluation.
4. **A stable network route.** Run from a network with a reliable route to `api.groq.com`.

### 15.1 OpenRouter smoke test (2026-12-23)

The user authorized 15 requests; 3 were used.

* **Smoke run.** Run `eval-20261222T231918Z-or-smoke-fc72f8`, model `openai/gpt-oss-120b:free`: 1 request, HTTP 404,
  then stopped (permanent error).
* **Diagnostic replay (1 request).** OpenRouter answered: "This model is unavailable for free. The paid version is
  available now - use this slug instead: openai/gpt-oss-120b". The user excluded paid models, so the paid slug was not
  used. The key authenticated. JSON mode (`response_format: json_object`, `provider.require_parameters`) was not the
  cause.
* **Public model list (1 request, no key, no data).** 18 zero-priced models were listed, 14 of them with JSON mode and at
  least 32k context. Not usable for this agent: music models (`google/lyria-*`), floating aliases (`~…-latest`,
  `openrouter/free`; not reproducible), and very small models (`liquid/lfm-3-1.7b`). Candidates for a fixed-id free
  smoke test: `z-ai/glm-5.3:free`, `nvidia/nemotron-3.5-super-vl:free`, `prime-intellect/intellect-4:free`,
  `google/gemma-4-31b-it:free` (JSON object only, no JSON Schema), `particle-ai/particle-1:free`. Their Arabic quality
  and free-tier limits are unverified.

### 15.2 OpenRouter `z-ai/glm-5.3:free` smoke test (2026-12-23): technically COMPATIBLE

The user authorized 15 requests; **14 were used**. Runs: `eval-20261222T233546Z-or-smoke-glm-6f1fa2`,
`eval-20261222T233955Z-or-smoke-glm-2-85466e`, `eval-20261222T234432Z-or-smoke-glm-s01-7b8a8f` and
`eval-20261222T234628Z-or-smoke-glm-s01b-f1ddb9`.

* **Compatibility confirmed:**
  * authentication works;
  * the model id is accepted;
  * JSON mode works through `provider.require_parameters`;
  * usage is reported, including reasoning tokens;
  * one Stage 01 output (dev-03) passed the production validator unchanged.
* **Configuration finding (not a prompt failure).** GLM-5.3 is a reasoning model, so reasoning tokens consume most of
  the output cap. At `AGENT_LLM_MAX_OUTPUT_TOKENS=4096`, 3,072 tokens went to reasoning, and Stage 02 and dev-18
  Stage 01 were truncated. Use `16384`, plus `AGENT_LLM_TIMEOUT_SECONDS=240`, because non-streamed answers take
  44–147 s.
* **Reported usage (n = 7 accepted calls):**

  | Measure | Mean | Median | Range |
  |---|---|---|---|
  | Input tokens | 7,712 | 7,820 | 6,800–7,953 |
  | Output tokens | 7,147 | 4,845 | 3,972–13,578 |
  | Reasoning tokens (included in output) | 6,223 | 4,303 | 3,072–12,288 |
  | Latency | 76.3 s | 52.0 s | 43.9–147.4 s |

  Total reported usage was 104,015 tokens. Cost is $0 (free variant); price metadata is not configured.
* **Failures (n = 5 not accepted):** 3 TCP connect timeouts on the local network, which never reached the provider;
  1 free-tier 429; and 1 404 on the withdrawn `gpt-oss-120b:free` (§15.1).
* **Model-quality observations (smoke sample only; not a baseline):**
  * **MISSING_HISTORY limitations use change wording, 3 times in 2 cases (dev-11 twice, dev-18 once).** Rejected by
    "description states a change or stability over time but cites no determined historical comparison". Prompt rule 8
    already forbids this wording. Possible causes: the model's non-compliance, or a negated sentence that the keyword
    heuristic cannot tell apart. The raw text is discarded by design. Category: EVIDENCE_GROUNDING_FAILURE or
    VALIDATOR_GAP (undetermined).
  * **dev-18 detected_patterns[0] claims HIGH and LOW levels that no cited metric has.** Rule 5 already forbids this.
    Category: EVIDENCE_GROUNDING_FAILURE (model).
  * **Prompts unchanged.** No prompt was changed. These observations are refinement candidates for after the baseline:
    a minimal rule-11 note telling MISSING_HISTORY descriptions to state only that no comparison exists. Stage 05-B
    requires the unchanged baseline to come first.
* **Harness change.** Reports now keep `failure_detail`: safe validator rule messages for Stage 01, and counts only for
  Stage 02 and 03.

## 16. Stage 05-B efficiency optimization (MADAR-ISMA-S05-B-OPTIMIZATION), offline only

This is a **new configuration and runtime-prompt version**. It is not the unchanged baseline: the compatibility results in
§15 remain the record for the original prompts. No live request was made for this work.

### 16.1 Input size (UTF-8 bytes, mean over the dataset)

Token figures are local estimates at 4.64 bytes per token, calibrated on the live GLM-5.3 Stage 01 calls; they are not
provider counts.

| Stage | Before | After | Change | Estimated tokens |
|---|---|---|---|---|
| 01 (n=33) | 36,521 | 33,034 | −9.5% | about 7,870 → 7,120 |
| 02 (n=30) | 27,462 | 23,304 | −15.1% | about 5,920 → 5,020 |
| 03 (n=22) | 27,039 | 19,498 | −27.9% | about 5,830 → 4,200 |
| Full analysis (3 calls) | | | about −17% | about 19,600 → 16,300 |

What was removed or changed:

* **Compact JSON.** Indentation was removed from the policy, schema, snapshot and payload JSON; the content is
  identical when parsed back.
* **Stage 03 context.** Stage 03 no longer receives the full evidence-policy JSON (thresholds and windows), only its
  version, because planning works on backend-computed levels, concerns and eligibility.
* **Fix.** Stage 02 used to carry a literal, unrendered `{{STAGE_01_RESULT_JSON}}` placeholder; it is now rendered.
* **Untouched.** The approved static system prompts are unchanged (all `PROMPT_VERSION` 1.0.0). They are the largest
  remaining component of Stage 01 (14.4 KB), and reducing them needs approval.

### 16.2 Runtime prompt versions

| Stage | Old version | New version | Rules added |
|---|---|---|---|
| 01 | `evidence-analysis-runtime-2.1.0` | `2.2.0` | 14–16 |
| 02 | `state-recommendation-runtime/1.0.0` | `1.1.0` | conciseness rules |
| 03 | `intervention-planning-runtime/1.0.0` | `1.1.0` | conciseness rules |

The new rules:

* **Conciseness targets.**
  * Stage 01 normally reports at most 3 strengths, 3 weaknesses, 3 patterns, 2 conflicts and 3 topic findings.
    Required limitations and risk-path weaknesses are never dropped.
  * Stage 02 gives 1–3 factors, at least one when any factor type is supportable.
  * Stage 03 proposes at most 3 interventions and 2 parent-guidance items. The policy maximum of 5 and the execution
    quotas are unchanged.
* **Scope.** Interpret the backend classifications, never recalculate them; no speculation about causes or
  psychological, medical or behavioural conditions.
* **Live-observed rule (§15.2).** Limitations state only what is unavailable and never use change, stability or
  persistence wording, and a MODERATE level is never described with high or low wording.

### 16.3 Reasoning and output controls (configurable; nothing is sent unless set)

| Setting | Effect |
|---|---|
| `AGENT_LLM_REASONING_MAX_TOKENS` | openrouter: `reasoning: {"max_tokens": N}`. The output cap must be larger, otherwise the request is refused before sending. |
| `AGENT_LLM_REASONING_EFFORT` | openrouter: `reasoning: {"effort"}`; groq: `reasoning_effort`. Values: low, medium or high. The generic profile rejects it as a config error. Set either this or the token budget, not both. |
| `AGENT_LLM_STAGE01/02/03_MAX_OUTPUT_TOKENS` | Per-stage output cap; blank means `AGENT_LLM_MAX_OUTPUT_TOKENS`. Used by `run_stages` and by the harness, including budget reservations. |

On OpenRouter, `provider.require_parameters=true` is sent whenever `reasoning` or `response_format` is present. An
endpoint that cannot honour the parameter therefore produces an explicit error, never a silent drop.

**Verified provider support: none yet.** Whether `z-ai/glm-5.3:free` honours a reasoning budget or effort level was not
verified, because no requests were authorized. The live comparison plan in §16.6 verifies it first.

**Visible-output targets:** Stage 01 about 1,800 tokens, Stage 02 about 800, Stage 03 about 1,200. Recommended caps
are target + 1,024 reasoning + margin: **3300 / 2100 / 2500**.

### 16.4 Validator correction

`temporal_claim_words`, used by the Stage 01, 02 and 03 text checks, ignores change, stability and persistence words
**only** inside a clause that states that historical evidence is unavailable. Such a clause needs both an unavailability
marker and a history reference. These remain rejected:

* unsupported positive or negative claims;
* negated claims ("لا يوجد تحسن", "لم يتراجع");
* a claim placed after an unavailability clause.

Level checks, reference checks, state checks and intervention checks are unchanged. The tests are in
`test_evidence_temporal_language.py`.

### 16.5 Expected effect (ESTIMATES, unverified until the live comparison)

The live smoke calls averaged 7,147 output tokens, 6,223 of them reasoning, and 76 s of latency. If a 1,024-token
reasoning budget is honoured:

* output per call is expected to drop to about 2–2.5k tokens (about −65 to −70%);
* latency per call to about 25–30 s, at the observed 83–92 output tokens per second;
* input per full analysis to about −17%.

Truncation is reported as `truncated`, never repaired.

### 16.6 Live comparison plan (requires new authorization)

| Step | Requests | Purpose |
|---|---|---|
| 1 | 1 | Stage 01 only, dev-03: confirms the reasoning parameter is accepted and the answer fits within 3300 |
| 2 | 9 | Pipeline for dev-01, dev-03, dev-11 and dev-18 (the §15.2 smoke cases), label `opt-1`, retries 0 |
| Spare | 2 | Diagnostics |
| **Total** | **12** | |

Compare against the §15.2 runs on: validation pass rate, the limitation and level-wording failures, reasoning and output
tokens, latency, and truncations.

### 16.7 Live comparison attempt (2026-12-23): NOT COMPLETED, upstream overload

The user authorized 12 requests; 6 were used. The configuration from §16.3 was added to `apps/backend/.env`.

* **Probe.** Run `eval-20261223T135529Z-opt-1-probe-642ef3`: 1 request, 429.
* **Diagnostic (1 request).** HTTP 429 with `retry-after: 5`. OpenRouter metadata: "z-ai/glm-5.3:free is temporarily
  rate-limited upstream" (provider Decart, `provider_error_code: overloaded`). This is transient upstream capacity, not
  a daily quota and not a request-format error.
* **Comparison run.** Run `eval-20261223T135611Z-opt-1-d31746`: 4 requests at 20 s spacing, all 4 were 429 (Stage 01
  of dev-01, dev-03, dev-11 and dev-18).

No model output was produced. The effect of the reasoning budget, the conciseness rules and the validator correction
is therefore still **unmeasured live**, and the §16.5 figures remain estimates.

Harness change: the run now stops after 2 consecutive `rate_limit` failures (`stopped_after_consecutive_rate_limits`),
so a sustained overload cannot use up the budget.

Remaining authorization: 6 requests. Re-running step 2 (≤9) does not fit; run 1 probe, then a 1–2 case pipeline
(≤5) when the endpoint is not overloaded, or obtain a new authorization.

### 16.8 Gemma 4 31B (free) attempt (2026-12-23): STOPPED after two consecutive upstream rate limits

The user authorized 6 requests; 3 were used. `.env` settings: model `google/gemma-4-31b-it:free` and reasoning budget
512 (the smallest planned budget, chosen as "minimal reasoning").

* **Public endpoint metadata (1 request, no key).** The only free endpoint is Google AI Studio: 262k context, 32k max
  output, $0, supports `response_format` and `reasoning`, no `structured_outputs`. The JSON-object mode and the
  reasoning control are therefore declared compatible, but this is not yet verified by a completed call.
* **Run `eval-20261223T141102Z-gemma-dev03-22718f`.** dev-03 Stage 01: HTTP 429 after 586 ms.
* **Run `eval-20261223T141222Z-gemma-dev03-b-12ce3b`,** after a 60 s wait. dev-03 Stage 01: HTTP 429 after 507 ms.

That is two consecutive rate limits, so the run stopped as instructed and dev-11 was not run. No model output was
produced: input, output and reasoning tokens, generation latency, validator results and pipeline completion remain
**unmeasured**. Prompts, schemas, policies and architecture were unchanged.
