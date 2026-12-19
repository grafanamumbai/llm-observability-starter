# Track 4 Observability Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Instrument the mock customer-support demo end to end. That means connected traces, PII redaction, bounded metrics with exemplars, quality-aware tail sampling, dashboards, alerts and mcp-grafana, all running live on this VM. Every fault is detected from the app's behaviour, never from the chaos switch.

**Architecture:**
- **Telemetry path:** the app emits OTel traces, metrics and logs over OTLP to the collector inside `grafana/otel-lgtm`.
- **Quality judgement:** the app judges each request from its content: answer grounding, deflections, retrieval similarity, per-stage latency, and repeated identical MCP calls. It writes the results as span attributes and bounded metrics, which the collector's tail sampler and the Grafana alerts key on.
- **PII:** scrubbed in the app before anything is recorded, and again in the collector with the same patterns.
- **Grafana content:** file-provisioned.

**Tech Stack:**
- Python 3.11.
- FastAPI 0.168, whose native OTel server spans extract `traceparent`.
- opentelemetry-sdk and the OTLP gRPC exporter 1.46.1, for traces, metrics and logs. Already locked, so no new dependencies.
- otelcol-contrib 0.167, Grafana 13, Prometheus (exemplar storage on), Tempo and Loki.
- The `grafana/mcp-grafana` image.

**Spec:** `docs/superpowers/specs/2026-12-19-track4-observability-design.md`. Its "Revision 2" section overrides the rest of the spec.

## Global Constraints

**Detection.** Detection and sampling must never read the active chaos profile. There
is no `chaos_profile` attribute, log field, metric label or sampler policy. The chaos
endpoints and profiles behave exactly as today.

**Model.** Mock only. Do not touch the `LLM_MODE` ollama/openai branches beyond
wrapping them in spans.

**Metric labels.** Only these keys and values are allowed:
- `route`: /ask, /rag, /agent;
- `prompt_version`: v1, v2, other;
- `model`: mock, other;
- `status_class`: 2xx, 4xx, 5xx;
- `outcome`: ok, empty, unanswered, ungrounded, error;
- `tool`: lookup_policy, lookup_pricing, create_ticket, other;
- `token_type`: input, output;
- `stage`: retrieve, prompt, mcp, inference.

Never `user_id`, `session_id`, prompt or answer text, a fingerprint, or `trace_id`.

**PII handling.**
- Replacement tokens: `[REDACTED_EMAIL]`, `[REDACTED_PHONE]`, `[REDACTED_PAN]` and `[REDACTED_ID]`.
- Never record the request body's `email`, `phone`, `pan`, `user_id` or `session_id`.
- The question is recorded only scrubbed and truncated to 200 characters.
- Prompt and completion text are recorded only if `LLM_OBS_CAPTURE_CONTENT=true`, and
  are scrubbed even then.
- The patterns must be RE2-compatible (no lookarounds), and the collector uses the
  identical strings.

**Cost.**
- Mock tokens are priced as `gpt-4o-mini`, via env `MOCK_PRICE_MODEL` (default `gpt-4o-mini`).
- `compute_cost("mock", …)` in the SDK stays at 0.0, because an existing test pins it.
- INR = USD × `USD_INR_RATE` (default 85.0).
- Dashboards label all cost as *estimated*.

**Background traffic.** It never posts to `/admin/chaos`.

**Alerts.**
- 2 m windows, `for: 1m`, evaluated every 1 m, in folder "LLM Support".
- `noDataState: OK`.
- Noise guard: a PromQL `and on() (…) >= N` clause.
- No rule may fire on background traffic alone.

**Tail sampling.**
- `decision_wait: 10s`, healthy baseline 10%, latency threshold 2000 ms.
- Health and docs traces are dropped by a `drop` policy, not a `filter` processor.

**Grafana and secrets.**
- Grafana login is `admin/admin` in the repo and on the VM. mcp-grafana uses the same basic auth.
- Secrets are never committed. Local-only files live in `/root/llm-obs-local/`
  (`override.yml`, `.env`).

**Git.** Commit on the current branch. Do not push.

**Tests.** The host has Python 3.10 and no uv, so tests run in a container. Task 1 creates `/root/llm-obs-local/pytest.sh`:

```bash
#!/bin/sh
exec docker run --rm -v "$PWD":/src -w /src -v llmobs-venv:/venv -v llmobs-uvcache:/root/.cache/uv \
  -e UV_PROJECT_ENVIRONMENT=/venv ghcr.io/astral-sh/uv:python3.11-bookworm-slim uv run --frozen pytest "$@"
```

"Run: X" below means `/root/llm-obs-local/pytest.sh X`, run from the repo root.

**Live stack.**

```bash
C="docker compose --env-file /root/llm-obs-local/.env --project-directory . -f docker-compose.yml -f /root/llm-obs-local/override.yml"
```

Redeploy with `$C up -d --build`. Grafana is at `localhost:3000` (admin/admin). Query
datasources through `localhost:3000/api/datasources/proxy/uid/{prometheus|tempo|loki}/…`.

## Review Focus

1. **Background traffic must not trip alerts.** Every traffic question, with and without the PII suffix, must give outcome `ok`, a grounding score above the threshold, and a retrieval score above the low-relevance threshold, on all three routes. Otherwise silent-failure or poor-retrieval alerts fire constantly. Pinned in Task 3 (`test_traffic_questions_are_healthy`).
2. **Unknown faults:** a confident wrong answer that is not one of the mock's strings must be classed `ungrounded`, and a deflection worded differently must be classed `unanswered`. This is what the "mystery fault" relies on. Pinned in Task 3 (`test_outcome_from_content_not_strings`).
3. **Collector drift:** the collector backstop must use exactly the app's regexes, or the two layers drift. Pinned in Task 8 (`test_collector_redaction_patterns_match_sdk`).
4. **PII on error paths:** a 422 validation error or an exception must leak no PII. Pinned in Task 5 (`test_no_pii_on_error_paths`).
5. **Restarts:** restarting the background traffic must never clear a judge's fault. Pinned in Task 7 (`test_forever_mode_never_posts_chaos`).

---

### Task 1: PII scrubber (SDK + LangChain handler)

**Files:**
- Create: `sdk/llm_obs/redact.py`, `sdk/tests/test_redact.py`, `/root/llm-obs-local/pytest.sh` (local only, `chmod +x`)
- Modify: `sdk/llm_obs/__init__.py`, `sdk/llm_obs/handler.py`, `sdk/tests/test_handler.py`

**Interfaces:**
- Produces:
  - `PATTERNS: dict[str, str]`: ordered, replacement token → RE2-compatible regex. The order is `[REDACTED_EMAIL]`, `[REDACTED_PAN]`, `[REDACTED_ID]` (12-digit Aadhaar style, optionally grouped 4-4-4 by space or hyphen), then `[REDACTED_PHONE]` (international `+CC`, 10-digit, `5+5` spaced, and `(3) 3-4` North American). The implementer writes the regexes; the tests below pin them.
  - `redact(text: str) -> str`
  - `safe_attrs(attrs: Mapping[str, object]) -> dict[str, str | bool | int | float | list[str]]`: drops `None` and redacts every `str`, including inside lists.
  - `LlmObsCallbackHandler`: every prompt, completion, retrieved-context, chain or tool input/output string it records goes through `redact()`, even when `redact_content=False`.

- [ ] **Step 1:** Write the test runner script from Global Constraints. Run `-q`. Expected: the existing suite passes (baseline).
- [ ] **Step 2: Write failing tests:**

```python
@pytest.mark.parametrize("raw,expected", [
    ("mail alex.sharma@example.com now", "mail [REDACTED_EMAIL] now"),
    ("call +91-9876543210", "call [REDACTED_PHONE]"),
    ("call +91 98765 43210", "call [REDACTED_PHONE]"),
    ("call 98765 43210.", "call [REDACTED_PHONE]."),
    ("call 9876543210", "call [REDACTED_PHONE]"),
    ("us +1-202-555-0147", "us [REDACTED_PHONE]"),
    ("us (202) 555-0147", "us [REDACTED_PHONE]"),
    ("pan ABCDE1234F ok", "pan [REDACTED_PAN] ok"),
    ("aadhaar 1234 5678 9012", "aadhaar [REDACTED_ID]"),
    ("Refund within 30 days, $19 per month, order 12345", "Refund within 30 days, $19 per month, order 12345"),
    ("at 2026-12-19T10:00:00Z", "at 2026-12-19T10:00:00Z"),
    ("trace 4bf92f3577b34da6a3ce929d0e0e4736", "trace 4bf92f3577b34da6a3ce929d0e0e4736"),
])
def test_redact(raw, expected): assert redact(raw) == expected

def test_safe_attrs_drops_none_and_redacts_lists():
    assert safe_attrs({"a": None, "b": ["x@y.io"], "c": 3}) == {"b": ["[REDACTED_EMAIL]"], "c": 3}

def test_patterns_have_no_lookarounds():
    assert all("(?=" not in r and "(?!" not in r and "(?<" not in r for r in PATTERNS.values())
```

  In `test_handler.py`, add `test_handler_scrubs_prompt_pii`. With `redact_content=False`, an `on_llm_start` prompt `"mail a@b.co"` records `llm_obs.prompt == "mail [REDACTED_EMAIL]"`.
- [ ] **Step 3:** Run `sdk/tests -v`. Expected: the new tests FAIL.
- [ ] **Step 4:** Implement. Compile the patterns once and apply them in dict order. Export `redact`, `safe_attrs` and `PATTERNS`.
- [ ] **Step 5:** Run `-q`. Expected: PASS.
- [ ] **Step 6:** Commit: `feat(sdk): PII scrubber, applied in LangChain handler too`.

### Task 2: SDK telemetry bootstrap (traces + metrics + logs) and INR

**Files:**
- Modify: `sdk/llm_obs/tracer.py`, `sdk/llm_obs/pricing.py`, `sdk/llm_obs/attributes.py`
- Test: `sdk/tests/test_tracer.py`, `sdk/tests/test_pricing.py`

**Interfaces:**
- Produces:
  - `configure(service_name: str = "llm-app", otlp_endpoint: str = "http://localhost:4317", *, enable_metrics: bool = True, enable_logs: bool = True, metric_export_interval_ms: int = 10_000) -> trace.Tracer`. It sets three global providers:
    - a TracerProvider with a BatchSpanProcessor and the OTLP span exporter;
    - a MeterProvider with a PeriodicExportingMetricReader and `OTLPMetricExporter`;
    - a LoggerProvider with a BatchLogRecordProcessor and `OTLPLogExporter`.

    It attaches an OTel `LoggingHandler` to stdlib logger `"llm_obs"` at INFO, with `propagate=False`.

    If a signal's global provider is already an SDK provider (tests install in-memory ones first), it keeps that provider and adds no exporter.

    It registers an atexit flush for each provider it creates.
  - `usd_to_inr(usd: float, rate: float | None = None) -> float`: the rate defaults to `float(os.getenv("USD_INR_RATE", "85.0"))`.
  - New constants in `attributes.py`, spelled as below:

| Constant | Attribute |
|---|---|
| `GEN_AI_OPERATION_NAME` | `gen_ai.operation.name` |
| `LLM_OBS_COST_INR` | `llm_obs.cost_inr` |
| `LLM_OBS_COST_MICRO_USD` | `llm_obs.cost_micro_usd` (int) |
| `LLM_OBS_TTFT_MS` | `llm_obs.ttft_ms` |
| `LLM_OBS_QUESTION` | `llm_obs.question` |
| `LLM_OBS_ANSWER_OUTCOME` | `llm_obs.answer.outcome` |
| `LLM_OBS_ANSWER_GROUNDING` | `llm_obs.answer.grounding` |
| `RAG_TOP_SCORE` | `rag.top_score` |
| `RAG_LOW_RELEVANCE` | `rag.low_relevance` |
| `RAG_DOCUMENTS_COUNT` | `rag.documents.count` |
| `RAG_DOCUMENT_IDS` | `rag.document_ids` |
| `PROMPT_VERSION` | `prompt.version` |
| `PROMPT_LENGTH` | `prompt.length_chars` |
| `MCP_CALLS` | `mcp.calls` |
| `MCP_DUPLICATE_CALLS` | `mcp.duplicate_calls` |
| `MCP_TOOL_NAME` | `mcp.tool.name` |
| `MCP_ATTEMPT` | `mcp.attempt` |
| `MCP_FINGERPRINT` | `mcp.call.fingerprint` |
| `MCP_RESULT_FOUND` | `mcp.tool.result.found` |

- [ ] **Step 1: Write failing tests.**
  - `test_usd_to_inr_default_rate`: env unset gives `85.0` for 1 USD.
  - `test_usd_to_inr_env_rate`: `USD_INR_RATE=90` gives `90.0`.
  - `test_configure_sets_meter_and_logger_providers`: runs in a subprocess, because global providers can be set only once per process. It patches the three OTLP exporters, then asserts that:
    - the meter provider is the SDK `MeterProvider`;
    - `logging.getLogger("llm_obs").handlers` contains a `LoggingHandler`.
  - Keep `test_configure_registers_atexit_cleanup` passing, patching the new exporters too.
- [ ] **Step 2:** Run `sdk/tests -v`. Expected: the new tests FAIL.
- [ ] **Step 3:** Implement. Import the metric exporter from `opentelemetry.exporter.otlp.proto.grpc.metric_exporter`, the log exporter from `opentelemetry.exporter.otlp.proto.grpc._log_exporter`, and the logs SDK from `opentelemetry.sdk._logs`. Exemplars use the SDK default filter (`trace_based`), with no extra code.
- [ ] **Step 4:** Run `-q`. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(sdk): metrics+logs bootstrap, INR conversion, attribute names`.

### Task 3: Content-based quality rules and scored retrieval

**Files:**
- Create: `demo/demo/quality.py`, `demo/tests/test_quality.py`, `demo/tests/conftest.py` (move `client` and `reset_chaos` fixtures here from `test_server.py`)
- Modify: `demo/demo/server.py` (add `retrieve_with_score`; `retrieve` keeps its signature and delegates), `demo/demo/traffic.py` (add `PII_SUFFIX`)

**Interfaces:**
- Produces, in `demo/demo/quality.py`:
  - **Clamps:**
    - `clamp_prompt_version(v: str | None) -> str`: returns v1, v2 or other.
    - `clamp_model(m) -> str`, `clamp_tool(t) -> str`, `status_class(code: int) -> str`.
  - `content_terms(text: str) -> set[str]`: lowercased `\w+` tokens that are either ≥ 4 letters and not in a small stopword set (e.g. "this", "that", "with", "your", "have", "will", "from", "they", "there", "about", "please"), or contain a digit. Numbers matter: a made-up price or day count must fail grounding.
  - `grounding_score(answer: str, context: list[str]) -> float`: `|terms(answer) ∩ terms(" ".join(context))| / |terms(answer)|`. Returns 0.0 if the answer has no terms or the context is empty.
  - `DEFLECTION_PHRASES: tuple[str, ...]`: at least "could not find", "couldn't find", "unable to", "i don't know", "not sure", "contact support", "cannot help", "no information". Matched case-insensitively.
  - `GROUNDING_THRESHOLD: float` and `LOW_RELEVANCE_THRESHOLD: float`, both measured in Step 4.
  - `classify_outcome(answer: str | None, grounding: float, status_code: int) -> str`. The rules apply in order:
    1. `error` if status ≥ 400;
    2. `empty` if blank;
    3. `unanswered` if any deflection phrase is present;
    4. `ungrounded` if grounding < `GROUNDING_THRESHOLD`;
    5. otherwise `ok`.
  - `is_low_relevance(top_score: float) -> bool`
- Produces, in `server.py`: `async def retrieve_with_score(question: str) -> tuple[list[dict[str, str]], float]`.
  - The top score is the max cosine similarity of the question against the *returned* documents, or 0.0 if there are none.
  - The `slow_rag` sleep moves here.
- `traffic.PII_SUFFIX = " My email is alex.sharma@example.com, phone +91-9876543210, PAN ABCDE1234F."`

- [ ] **Step 1: Write failing tests:**

```python
@pytest.mark.parametrize("v,out", [("v1","v1"),("v2","v2"),("v3","other"),("","other"),(None,"other"),("x"*2000,"other")])
def test_clamp_prompt_version(v, out): assert clamp_prompt_version(v) == out

DOC = "Customers can request a refund within 30 days of purchase. Approved refunds are returned within 5-7 business days."
@pytest.mark.parametrize("answer,ctx,code,out", [
    ("Refund requests can be submitted within 30 days of purchase.", [DOC], 200, "ok"),
    ("", [DOC], 200, "empty"),
    ("Sorry, I am unable to help with that request.", [DOC], 200, "unanswered"),
    ("Your request has been processed. Please contact support.", [DOC], 200, "unanswered"),
    ("Refunds are available within 90 days and cost a $15 processing fee.", [DOC], 200, "ungrounded"),
    ("Our office is open nine to five on weekdays in Mumbai.", [DOC], 200, "ungrounded"),
    ("Refunds within 30 days", [], 200, "ungrounded"),
    ("x", [DOC], 429, "error"),
])
def test_outcome_from_content_not_strings(answer, ctx, code, out):
    assert classify_outcome(answer, grounding_score(answer, ctx), code) == out

async def test_poor_retrieval_is_low_relevance(client):
    client.post("/admin/chaos", json={"profile": "poor_retrieval"})
    _, score = await server.retrieve_with_score("Can I get a refund?")
    assert is_low_relevance(score)

@pytest.mark.parametrize("q", traffic.QUESTIONS)
@pytest.mark.parametrize("with_pii", [False, True])
async def test_traffic_questions_are_healthy(q, with_pii):
    question = redact(q + (traffic.PII_SUFFIX if with_pii else ""))
    docs, score = await server.retrieve_with_score(question)
    assert not is_low_relevance(score)
    result = await server.infer(server.construct_prompt(question, docs, "v1"), "v1")
    g = grounding_score(result["answer"], [d["content"] for d in docs])
    assert classify_outcome(result["answer"], g, 200) == "ok"
```

  The `/agent` variant of the healthy check runs in Task 6, after the tool context exists.
- [ ] **Step 2:** Run `demo/tests/test_quality.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement `quality.py` and `retrieve_with_score`.
- [ ] **Step 4: Measure and set the thresholds.** Write a throwaway script, run in the uv container, that prints:
  - the top score for every traffic question, with and without the PII suffix;
  - the weather-doc score under `poor_retrieval`;
  - the grounding of every normal mock answer against its documents.

  Set `LOW_RELEVANCE_THRESHOLD` halfway between the weather score and the lowest healthy score. Set `GROUNDING_THRESHOLD` halfway between the highest score among the negative test answers and the lowest healthy answer.

  If a traffic question's mock answer is a deflection or scores low, reword the *question* in `traffic.QUESTIONS` so it stays on-topic. Never change the mock answers or chaos code.

  Put the measured numbers in a comment next to each threshold.
- [ ] **Step 5:** Run `-q`. Expected: PASS.
- [ ] **Step 6:** Commit: `feat(demo): content-based answer quality and scored retrieval`.

### Task 4: Request observation layer (metrics, handler span, logs)

**Files:**
- Create: `demo/demo/observe.py`, `demo/tests/test_observe.py`
- Modify: `demo/tests/conftest.py`, `demo/demo/server.py` (wrap the endpoints)

**Interfaces:**
- Consumes: Task 1 `redact` and `safe_attrs`; Task 2 constants and `usd_to_inr`; Task 3 clamps, `grounding_score` and `classify_outcome`.
- Produces, in `demo/demo/observe.py`:
  - **Instruments** from `metrics.get_meter("customer-support-demo")`, with the Prometheus names expected after OTLP translation:

| Instrument | Type, unit | Buckets | Prometheus name |
|---|---|---|---|
| `llm.requests` | counter | — | `llm_requests_total` |
| `llm.request.duration` | histogram, `s` | `[.05,.1,.25,.5,1,2,3,5,10]` | `llm_request_duration_seconds_*` |
| `llm.stage.duration` | histogram, `s` | same | `llm_stage_duration_seconds_*` |
| `llm.ttft` | histogram, `s` | `[.05,.1,.2,.4,.8,1.5,3]` | `llm_ttft_seconds_*` |
| `llm.tokens` | counter | — | `llm_tokens_total` |
| `llm.cost.usd` | counter | — | `llm_cost_usd_total` |
| `llm.cost.inr` | counter | — | `llm_cost_inr_total` |
| `llm.answer.grounding` | histogram | `[0,.1,.2,.3,.4,.5,.6,.7,.8,.9,1]` | `llm_answer_grounding_*` |
| `rag.retrieval.top_score` | histogram | `[0,.1,.2,.3,.4,.5,.6,.8,1]` | `rag_retrieval_top_score_*` |
| `rag.retrieval.low_relevance` | counter | — | `rag_retrieval_low_relevance_total` |
| `mcp.tool.calls` | counter | — | `mcp_tool_calls_total` |
| `mcp.calls_per_request` | histogram | `[1,2,3,5]` | `mcp_calls_per_request_*` |
| `mcp.duplicate_calls` | counter | — | `mcp_duplicate_calls_total` |

  The exact Prometheus names are confirmed live in Task 7.
  - `@dataclass class RequestObservation`:
    - fields: `route`, `prompt_version` (clamped), `status_code=200`, `answer: str | None = None`, `context: list[str]` (default empty), `documents_count=0`, `top_score: float | None = None`, `mcp_calls=0`, `mcp_duplicate_calls=0`, `tool_name: str | None = None`, `cost_usd=0.0`, `input_tokens=0`, `output_tokens=0`;
    - properties `grounding -> float` and `outcome -> str`.
  - `@asynccontextmanager async def observe_request(route: str, prompt_version: str | None, question: str) -> AsyncIterator[RequestObservation]`. It:
    - opens span `customer_support.{route.strip('/')}`;
    - sets `llm_obs.route`, the clamped `prompt.version` and `llm_obs.question` (scrubbed and truncated to 200);
    - on an `HTTPException`, records the status, marks the span ERROR if ≥ 500, and re-raises;
    - on exit, sets `llm_obs.answer.outcome` and `llm_obs.answer.grounding` (only when an answer exists), plus `mcp.calls`, `mcp.duplicate_calls`, `llm_obs.cost_usd`, `llm_obs.cost_micro_usd` and the `rag.*` attributes when known;
    - records `llm.requests`, `llm.request.duration`, `llm.answer.grounding` (when there is an answer) and `mcp.calls_per_request` (when `mcp_calls > 0`), *inside* the span;
    - logs `llm_request_completed` on `logging.getLogger("llm_obs.requests")`: INFO if the outcome is ok, else WARNING. The `extra` holds route, prompt_version, outcome, grounding, status_code, duration_ms, tokens, cost_usd, top_score, mcp_calls, mcp_duplicate_calls and the scrubbed question.
  - **Recording helpers:**
    - `record_stage(route: str, stage: str, seconds: float) -> None`
    - `record_inference(route, prompt_version, model, ttft_s, input_tokens, output_tokens, cost_usd) -> None`
    - `record_retrieval(route, top_score, low_relevance) -> None`
    - `record_mcp_call(tool, status_code) -> None`
    - `record_mcp_duplicate(tool) -> None`
- In `conftest.py`, before importing the app, install:
  - a global SDK `TracerProvider` with `SimpleSpanProcessor(InMemorySpanExporter())`;
  - a `MeterProvider(metric_readers=[InMemoryMetricReader()])`.

  Add fixtures `spans` (cleared before each test) and `metric_reader`.

- [ ] **Step 1: Write failing tests.**
  - `test_observe_request_sets_quality_attributes`: set `answer` to a doc sentence and `context=[DOC]`. The span `customer_support.rag` then has outcome `ok`, grounding > 0.5 and `llm_obs.question == "q [REDACTED_EMAIL]"`, given input `"q a@b.co"`.
  - `test_rejected_request_is_observed`: with chaos `rate_limit`, POST `/ask` gives 429, and:
    - the handler span has outcome `error`;
    - `llm_requests_total` has a point with `status_class="4xx"`;
    - `caplog` has a WARNING from `llm_obs.requests`.
  - `test_metric_labels_bounded`: POST `/ask` with `prompt_version="v9-"+"x"*500`, then normal `/rag`. Every metric point's attribute keys must be within the allowed key set, and their values within the Global Constraints enums.
  - `test_no_chaos_profile_recorded`: with chaos `slow_rag` active, no span attribute key or log `extra` key contains `chaos`.
- [ ] **Step 2:** Run `demo/tests/test_observe.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement. Wrap all three endpoints' bodies in `async with observe_request(...) as obs:`, with the 429 raise inside. Pass the effective version (`v2` under `v2_regression`). Set `obs.answer`, `obs.context` (document contents), `obs.documents_count` and `obs.top_score`. Remove `/ask`'s old hand-written `customer_support.ask` span: the handler span replaces it.
- [ ] **Step 4:** Run `-q`. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(demo): request observation layer with bounded metrics and logs`.

### Task 5: Pipeline spans for retrieval, prompt and inference

**Files:**
- Modify: `demo/demo/server.py`
- Create: `demo/tests/test_tracing.py`

**Interfaces:**
- Consumes: Task 4 helpers; Task 3 `retrieve_with_score`.
- Produces, in `server.py` (each records `record_stage(route, <stage>, elapsed)`):
  - `async def traced_retrieve(question: str, route: str) -> tuple[list[dict[str, str]], float]`
    - span `rag.retrieve`, with `rag.documents.count`, `rag.top_score`, `rag.document_ids` and `rag.low_relevance`;
    - calls `record_retrieval`;
    - stage `retrieve`.
  - `def traced_build_prompt(question: str, documents: list[dict[str, str]], prompt_version: str, route: str, tool_context: str | None = None) -> str`
    - span `prompt.build`, with `prompt.version` and `prompt.length_chars`;
    - appends `"\n\nTool result:\n{tool_context}"` when it is given;
    - stage `prompt`.
  - `async def traced_infer(prompt: str, prompt_version: str, route: str) -> dict[str, Any]`
    - span `chat {model}`, kind CLIENT;
    - calls the module-global `infer`, so monkeypatching still works;
    - reads `input_tokens`/`output_tokens`, falling back to `tokens` and 0;
    - prices with `compute_cost(os.getenv("MOCK_PRICE_MODEL","gpt-4o-mini"), …)` when the model is mock, else `compute_cost(model, …) or 0.0`;
    - sets `gen_ai.operation.name="chat"`, `gen_ai.system`, request and response model, usage tokens, `llm_obs.ttft_ms`, `llm_obs.cost_usd` and `llm_obs.cost_inr`;
    - when `LLM_OBS_CAPTURE_CONTENT=true`, also sets scrubbed `llm_obs.prompt` and `llm_obs.completion`;
    - calls `record_inference`;
    - stage `inference`;
    - returns the result plus `cost_usd`.
  - `infer()`, mock branch: also return `input_tokens = max(1, len(prompt.split()) // 2)` and `output_tokens = len(answer.split())`, both ×3 for v2. `tokens` is their sum, so the existing "v2 == 3× v1" test holds.
  - In all endpoints, the question is scrubbed with `redact()` before retrieval and prompt building.

- [ ] **Step 1: Write failing tests.**
  - `test_rag_span_tree`: one trace ID, with span names including `POST /rag`, `customer_support.rag`, `rag.retrieve`, `prompt.build` and `chat mock`. `chat mock` has `gen_ai.operation.name == "chat"`, input tokens > 0 and `llm_obs.cost_usd > 0`.
  - `test_no_raw_pii_on_spans`: `/rag` and `/ask` with `QUESTIONS[0] + PII_SUFFIX` and the default body PII. The serialised span and event attributes contain none of `alex.sharma@example.com`, `9876543210`, `ABCDE1234F`, `demo-user` or `demo-session`.
  - `test_no_pii_on_error_paths`: POST `/ask` with `question = "x"*2001 + " a@b.co"` (422), and a valid PII question while `infer` is monkeypatched to raise `RuntimeError("boom a@b.co +91-9876543210")`. Use `TestClient(app, raise_server_exceptions=False)` and expect a 500. In both cases, no span attribute or event attribute contains `a@b.co` or `9876543210`. Spans that record exceptions must record a scrubbed message: use `span.record_exception` with redaction, or set status without the message.
  - `test_stage_durations_recorded`: after `/rag`, `llm_stage_duration` has points for stages `retrieve`, `prompt` and `inference` with route `/rag`.
  - `test_prompt_not_captured_by_default`: no `llm_obs.prompt` attribute.
- [ ] **Step 2:** Run `demo/tests/test_tracing.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement for `/ask` and `/rag`.
- [ ] **Step 4:** Run `-q`. Expected: PASS, with all existing tests too.
- [ ] **Step 5:** Commit: `feat(demo): gen_ai inference, retrieval and prompt spans with stage timing`.

### Task 6: `/agent` reorder, MCP spans, `traceparent` and loop fingerprinting

**Files:**
- Modify: `demo/demo/server.py`, `demo/demo/mcp_tools.py`, `demo/tests/test_server.py` (only if the reorder breaks an assertion)
- Test: `demo/tests/test_tracing.py`, `demo/tests/test_quality.py`

**Interfaces:**
- Consumes: Task 5 `traced_*`; Task 4 `record_mcp_call`, `record_mcp_duplicate` and `record_stage`.
- Produces:
  - `def mcp_fingerprint(tool_name: str, payload: dict[str, Any]) -> str`: the first 16 hex characters of sha256 over `tool_name + json.dumps(payload, sort_keys=True)`.
  - `execute_mcp_tool(tool_name, payload, incoming_traceparent=None, *, attempt: int = 1)`:
    - span `mcp.tool {tool_name}`, kind CLIENT, with `mcp.tool.name`, `mcp.attempt`, `mcp.call.fingerprint`, `http.request.method`, `url.path` and `http.response.status_code`;
    - `propagate.inject(headers)` inside the span, with the headers passed to httpx;
    - `record_mcp_call`, and stage `mcp`;
    - ERROR status on an error response.
  - `def summarize_tool_result(tool_name: str, result: dict[str, Any] | None) -> str`: a short, scrubbed context line. Policy title and content; plan name, price and features; or ticket ID and status. Never the email.
  - `/agent` order:
    1. `traced_retrieve`;
    2. choose the tool;
    3. MCP call loop (`attempt=i+1`; count calls whose fingerprint was already seen in this request into `obs.mcp_duplicate_calls`, and call `record_mcp_duplicate` for each);
    4. `traced_build_prompt(..., tool_context=summarize_tool_result(...))`;
    5. `traced_infer`;
    6. chaos answer overrides, exactly as today.

    `obs.context` = the document contents plus the tool summary.
  - `mcp_tools.py`: each tool wraps its body in span `mcp.tool.execute {name}` (INTERNAL), with `mcp.tool.name` and `mcp.tool.result.found`. Never record `customer_email` or `issue`.

- [ ] **Step 1: Write failing tests.** In-process MCP: monkeypatch `server.httpx.AsyncClient` with a factory that returns `httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url=MCP_BASE_URL)`. Wrap it in a fixture `inproc_mcp`.
  - `test_agent_single_connected_trace`: "What is included in the Pro pricing plan?". Assert:
    - one trace ID;
    - spans `mcp.tool lookup_pricing`, `POST /mcp/tools/lookup_pricing` and `mcp.tool.execute lookup_pricing` exist;
    - the server span's parent is the `mcp.tool` span;
    - the `mcp.tool` span starts before `chat mock`.
  - `test_mcp_retry_loop_detected_as_duplicates`: chaos `mcp_retry_loop`. There are 3 `mcp.tool *` spans with the same `mcp.call.fingerprint`, and the handler span has `mcp.calls == 3` and `mcp.duplicate_calls == 2`.
  - `test_ticket_email_not_on_spans`: an escalation question with `customer_email="sam.wilson@example.com"` leaves no trace of that address on any span.
  - In `test_quality.py`, add `test_traffic_questions_are_healthy_on_agent` (with `inproc_mcp`, every traffic question ± PII): the `/agent` response's handler span outcome is `ok`.
- [ ] **Step 2:** Run `demo/tests -v`. Expected: the new tests FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run `-q`. Expected: PASS, including `test_agent_passes_supplied_email_to_mcp` and `test_agent_v2_regression`.
- [ ] **Step 5:** Commit: `feat(demo): /agent tool-before-inference, traceparent MCP spans, loop fingerprints`.

### Task 7: Background traffic, compose wiring and first live deploy

**Files:**
- Modify: `demo/demo/traffic.py`, `docker-compose.yml`, `.env.example`
- Create: `demo/tests/test_traffic.py`

**Interfaces:**
- Produces:
  - **New `traffic.py` flags,** alongside the existing `--requests` and `--interval`:
    - `--forever`;
    - `--chaos-share FLOAT`, default 0.05 (today's behaviour);
    - `--pii-share FLOAT`, default 0.1;
    - `--base-url`, defaulting to env `TRAFFIC_BASE_URL`, else `http://127.0.0.1:8000`.

    With `--forever` or a chaos share of 0, it never posts `/admin/chaos`.
  - `build_payload(rng: random.Random, pii_share: float, prompt_version: str = "v1") -> dict[str, Any]`
  - `run_traffic(total: int, interval: float, *, forever: bool = False, chaos_share: float = 0.05, pii_share: float = 0.1, base_url: str = ..., transport: httpx.AsyncBaseTransport | None = None) -> None`
  - **`docker-compose.yml`:**
    - Add a `traffic` service, built like `demo-app`, with `restart: unless-stopped`, `mem_limit: 128m` and `depends_on: demo-app`. Its command is `uv run --frozen --no-sync python -m demo.traffic --forever --interval ${TRAFFIC_INTERVAL:-1.0} --chaos-share 0 --base-url http://demo-app:8000`.
    - `demo-app` env adds `USD_INR_RATE`, `MOCK_PRICE_MODEL` and `LLM_OBS_CAPTURE_CONTENT=false`, with defaults.
    - `otel-lgtm` adds `GF_SECURITY_ADMIN_PASSWORD: ${GRAFANA_ADMIN_PASSWORD:-admin}`.

- [ ] **Step 1: Write failing tests.**
  - `test_build_payload_pii_share_zero_and_one`
  - `test_forever_mode_never_posts_chaos`: an `httpx.MockTransport` records the paths. Run `run_traffic(0, 0, forever=True, chaos_share=0, transport=...)`, cancel it after 5 requests, then assert `/admin/chaos` is not among the paths.
- [ ] **Step 2:** Run `demo/tests/test_traffic.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run `-q`. Expected: PASS.
- [ ] **Step 5: Live deploy.** Add `traffic: {restart: unless-stopped}` to the override. Run `$C up -d --build` and wait about 60 s. Verify:
  - **Prometheus names:** the `__name__` values include every name in the Task 4 table. Record the real names, and fix Tasks 9–10 queries if any differ.
  - **Exemplars:** `query_exemplars` for `llm_request_duration_seconds_bucket` returns `trace_id` exemplars.
  - **Connected trace:** a Tempo search for `{name="POST /agent"}` finds a trace whose full fetch has `mcp.tool`, the MCP server span and `chat mock` under one trace ID.
  - **Logs → traces:** `{service_name="customer-support-demo"} |= "llm_request_completed"` returns lines. The trace ID field name matches the Loki datasource derived field; fix `dashboards/provisioning/datasources/otel-lgtm.yaml` if not.
  - **Traces → logs:** for a trace ID from Tempo, run the datasource's `tracesToLogsV2` query (`{service_name="customer-support-demo"} | trace_id = "<id>"`, built from its tag mapping) directly against Loki. It returns that request's log line. If it doesn't, fix the mapping or query.
- [ ] **Step 6:** Commit: `feat: background traffic service and compose wiring`.

### Task 8: Collector PII backstop, quality-aware tail sampling and byte-level evidence

**Files:**
- Modify: `docker/otel-lgtm/otelcol-config.yaml`
- Create: `sdk/tests/test_collector_config.py`

**Interfaces:**
- Consumes: Task 1 `PATTERNS`; the span attributes from Tasks 4–6.
- Produces:
  - **`transform/redact`:** one statement per pattern, with exactly the strings in `PATTERNS`.
    - traces: `replace_all_patterns(span.attributes, "value", …)`, and the same for `resource.attributes` and `spanevent.attributes`;
    - logs: `replace_pattern(log.body, …)` and `replace_all_patterns(log.attributes, "value", …)`.
  - **`tail_sampling`:** `decision_wait: 10s`, `num_traces: 50000`, `expected_new_traces_per_sec: 20`. Policies, by name:

| Policy | Type | Rule |
|---|---|---|
| `drop-noise` | `drop` | `string_attribute` `url.path` ∈ {/health, /docs, /openapi.json} |
| `errors` | `status_code` | ERROR |
| `slow` | `latency` | `threshold_ms: 2000` |
| `http-4xx-5xx` | `numeric_attribute` | `http.response.status_code` 400–599 |
| `bad-answers` | `string_attribute` | `llm_obs.answer.outcome` ∈ {empty, unanswered, ungrounded, error} |
| `low-relevance` | `boolean_attribute` | `rag.low_relevance` = true |
| `mcp-duplicates` | `numeric_attribute` | `mcp.duplicate_calls` min 1 |
| `mcp-many-calls` | `numeric_attribute` | `mcp.calls` min 2 |
| `high-cost` | `numeric_attribute` | `llm_obs.cost_micro_usd` min = 2 × the median live v1 `/agent` value (measured from Task 7 traces) |
| `non-v1-prompt` | `string_attribute` | `prompt.version` = v1, with `invert_match: true` (key-present traces only; verify v1 traces are not all kept) |
| `healthy-baseline` | `probabilistic` | 10% |

  - **`service.telemetry.metrics.level: detailed`,** so request-size (byte) metrics exist.
  - **Pipelines:** traces `[transform/redact, tail_sampling, batch]`; logs `[transform/redact, batch]`. Delete the finished "ATTENDEE TODO" comments.

- [ ] **Step 1: Write failing tests.**
  - `test_collector_redaction_patterns_match_sdk`: the regex set in the traces statements and the set in the logs statements each equal `set(PATTERNS.values())`. Parse with PyYAML if importable, else use regex extraction.
  - `test_tail_sampling_policies`: the policy names equal the table above, `decision_wait == "10s"`, and no policy references `chaos`.
- [ ] **Step 2:** Run `sdk/tests/test_collector_config.py -v`. Expected: FAIL.
- [ ] **Step 3:** Edit the YAML. Validate it with `docker run --rm -v $PWD/docker/otel-lgtm/otelcol-config.yaml:/c.yaml --entrypoint /otel-lgtm/otelcol-contrib/otelcol-contrib grafana/otel-lgtm:latest validate --config=/c.yaml`. Expected: exit 0.
- [ ] **Step 4:** Run `-q`. Expected: PASS.
- [ ] **Step 5: Live checks.** Recreate the collector with `$C up -d otel-lgtm`. After 3 minutes of traffic:
  1. **Span savings:** accepted vs. sent span rates show at least 70% dropped.
  2. **Byte savings:** list the detailed byte metric names (gRPC server request size on the OTLP receiver, and HTTP client request body size on `otlp_http/traces`). Record bytes in vs. bytes out per second, and the % saved. Write both pairs of numbers into `docs/sampling-evidence.md`, with the PromQL used.
  3. **Bad answers kept:** set chaos `silent_bad` for 30 s, then reset and wait 15 s. TraceQL `{span.llm_obs.answer.outcome="empty"}` returns traces.
  4. **Healthy traces sampled:** with no chaos, TraceQL `{span.llm_obs.answer.outcome="ok" && span.prompt.version="v1"}` over 5 minutes returns roughly 10% of the request volume, not 100%.
  5. **Backstop:** `$C exec demo-app uv run --frozen --no-sync python -c` with a script that:
     - calls `llm_obs.configure("pii-backstop-test", "http://otel-lgtm:4317", enable_metrics=False, enable_logs=False)`;
     - emits a span with `http.response.status_code=500` (so the sampler keeps it) and `test.pii="x@y.co +91-9876543210 ABCDE1234F 1234 5678 9012"`;
     - force-flushes.

     Tempo shows the attribute fully redacted.
  6. **Sampler metrics:** record the `otelcol_processor_tail_sampling_*` metric names for Task 9.
- [ ] **Step 6:** Commit: `feat(collector): PII backstop and quality-aware tail sampling with byte evidence`.

### Task 9: Provisioned dashboard

**Files:**
- Create: `dashboards/json/llm-support-overview.json` (uid `llm-support`), `dashboards/provisioning/dashboards/llm.yaml` (file provider, path `/otel-lgtm/dashboards-llm`)
- Modify: `docker-compose.yml`. Mount the provider file to `/otel-lgtm/grafana/conf/provisioning/dashboards/llm.yaml` and `./dashboards/json` to `/otel-lgtm/dashboards-llm`. Set `GF_DASHBOARDS_DEFAULT_HOME_DASHBOARD_PATH=/otel-lgtm/dashboards-llm/llm-support-overview.json`.

**Interfaces:**
- Consumes: the metric names from Task 7 and the sampler and byte metric names from Task 8.
- Produces: dashboard `llm-support` with these stable panel IDs, which Task 10 references. Read `[$__rate_interval]` as `[$i]` below.

| id | Panel | Query |
|---|---|---|
| 1 | Requests/s by route | `sum by (route) (rate(llm_requests_total[$i]))` |
| 2 | Error % by route | `sum by (route) (rate(llm_requests_total{status_class!="2xx"}[$i])) / sum by (route) (rate(llm_requests_total[$i]))` |
| 3 | Latency p50/p95/p99 by route (exemplars) | `histogram_quantile(0.95, sum by (le, route) (rate(llm_request_duration_seconds_bucket[$i])))`, plus 0.5 and 0.99 |
| 4 | Stage p95 by stage (exemplars) | `histogram_quantile(0.95, sum by (le, stage) (rate(llm_stage_duration_seconds_bucket[$i])))` |
| 5 | TTFT p95 by prompt_version (exemplars) | `histogram_quantile(0.95, sum by (le, prompt_version) (rate(llm_ttft_seconds_bucket[$i])))` |
| 6 | Tokens/min by token_type | `sum by (token_type) (rate(llm_tokens_total[$i])) * 60` |
| 7 | Est. cost/min, USD and INR | `sum(rate(llm_cost_usd_total[$i]))*60`, and the INR equivalent |
| 8 | Est. cost per request by prompt_version | `sum by (prompt_version)(rate(llm_cost_usd_total[5m])) / sum by (prompt_version)(rate(llm_requests_total{status_class="2xx"}[5m]))` |
| 9 | Outcome mix by route (stacked) | `sum by (route, outcome) (rate(llm_requests_total[$i]))` |
| 10 | Silent-failure ratio | `sum(rate(llm_requests_total{status_class="2xx",outcome!="ok"}[$i])) / sum(rate(llm_requests_total{status_class="2xx"}[$i]))` |
| 11 | Answer grounding p10/p50 by route | `histogram_quantile(0.1, sum by (le, route) (rate(llm_answer_grounding_bucket[$i])))`, and 0.5 |
| 12 | Retrieval top score p50 and low-relevance/s | `histogram_quantile(0.5, sum by (le)(rate(rag_retrieval_top_score_bucket[$i])))`; `sum(rate(rag_retrieval_low_relevance_total[$i]))` |
| 13 | MCP calls/request (avg) and duplicate calls/s | `sum(rate(mcp_calls_per_request_sum[$i])) / sum(rate(mcp_calls_per_request_count[$i]))`; `sum by (tool)(rate(mcp_duplicate_calls_total[$i]))` |
| 14 | Prompt version comparison | tokens/request, p95 latency and non-ok ratio, each `by (prompt_version)` |
| 15 | Recent kept traces (Tempo table) | TraceQL `{resource.service.name="customer-support-demo" && span.llm_obs.route=~"/(ask\|rag\|agent)"}` |
| 16 | Problem request logs (Loki) | `{service_name="customer-support-demo"} \|= "llm_request_completed"`, filtered to WARN by the level field Loki exposes (checked in Task 7) |
| 17 | Spans in vs out | accepted vs sent span rates |
| 18 | Bytes in vs out, and % saved | the Task 8 byte metrics |
| 19 | Kept traces by policy | tail-sampler per-policy metric |
| 20 | Alert list | `alertlist`, folder "LLM Support" |

  Exemplar panels set `"exemplar": true` on their target. Include a text note: "Cost is estimated (mock priced as gpt-4o-mini). Healthy traces are sampled at 10%; outlier exemplars always resolve." The time range is `now-1h`, refreshing every 10 s.

- [ ] **Step 1:** Write the JSON and provider, and add the mounts.
- [ ] **Step 2:** `$C up -d otel-lgtm`. Then delete the temporary dashboard (`DELETE /api/dashboards/uid/llm-test`) and clear the org home preference (`PUT /api/org/preferences {"homeDashboardUID":""}`).
- [ ] **Step 3: Verify.**
  - `GET /api/dashboards/uid/llm-support` returns 200.
  - Every Prometheus panel query, run through the proxy with `$__rate_interval` set to `1m`, returns a series. Panels 10, 13 and 19 may legitimately be 0 or partial while no fault is active.
  - Panel 15 TraceQL returns rows.
  - `http://103.212.136.130:3000/d/llm-support` returns 200.
- [ ] **Step 4:** Commit: `feat(grafana): provisioned LLM Support overview dashboard`.

### Task 10: Provisioned alert rules and the live fault matrix

**Files:**
- Create: `dashboards/provisioning/alerting/llm-alerts.yaml`
- Modify: `docker-compose.yml` (mount to `/otel-lgtm/grafana/conf/provisioning/alerting/llm-alerts.yaml`)

**Interfaces:**
- Consumes: Task 9 panel IDs; Task 7 metric names.
- Produces: group `llm-support` in folder "LLM Support", interval 1 m. Every rule has:
  - A = an instant Prometheus query (120 s range), then C = a threshold on A;
  - `for: 1m`, `noDataState: OK`, `execErrState: Error`;
  - labels `severity` and `route`, plus `stage` where the query has it;
  - annotations `summary`, `description` (stating what to check next, e.g. "see panel 4 for the stage"), `__dashboardUid__: llm-support`, `__panelId__`, `traces_url` and `logs_url`. The URLs are Explore links (`/explore?schemaVersion=1&panes=<urlencoded JSON>`) pre-filled with the TraceQL below and the LogQL `{service_name="customer-support-demo"} |= "llm_request_completed"`, plus the matching filter.

  "Guard ≥ N" below means the query ends `and on() (<volume expr>) >= N`.

| uid | Title | A | C | Panel | TraceQL |
|---|---|---|---|---|---|
| `llm-silent-200` | Silent HTTP 200 failures | `sum(increase(llm_requests_total{status_class="2xx",outcome!="ok"}[2m])) / sum(increase(llm_requests_total{status_class="2xx"}[2m]))`, guard `sum(increase(llm_requests_total[2m])) >= 20` | > 0.10 | 10 | `{span.llm_obs.answer.outcome=~"empty\|unanswered\|ungrounded"}` |
| `llm-poor-retrieval` | Poor retrieval quality | `sum(increase(rag_retrieval_low_relevance_total[2m])) / sum(increase(rag_retrieval_top_score_count[2m]))`, guard on the count ≥ 20 | > 0.20 | 12 | `{span.rag.low_relevance=true}` |
| `llm-mcp-loop` | MCP tool retry loop | `max(sum(increase(mcp_calls_per_request_sum[2m])) / sum(increase(mcp_calls_per_request_count[2m])) > 1.5 or on() sum(increase(mcp_duplicate_calls_total[2m])) / sum(increase(mcp_calls_per_request_count[2m])) > 0.2)`, guard `sum(increase(mcp_calls_per_request_count[2m])) >= 5` | > 0 | 13 | `{span.mcp.duplicate_calls>=1}` |
| `llm-prompt-regression` | Prompt version regression | Per non-v1 version (`by (prompt_version)`, `prompt_version!="v1"`), `or` of four comparisons against a v1 baseline `B(x) = (x{prompt_version="v1"}[2m]) or on() (x{prompt_version="v1"}[2m] offset 1h)`: cost/request > 1.5×B; tokens/request > 1.5×B; non-ok ratio > B + 0.2; p95 latency > 1.5×B. Guard: that version's requests in 2m ≥ 10 | > 0 | 14 | `{span.prompt.version!="v1" && span.llm_obs.route=~"/.*"}` |
| `llm-error-burst` | Error / 429 burst | `sum(increase(llm_requests_total{status_class!="2xx"}[2m])) / sum(increase(llm_requests_total[2m]))`, guard ≥ 20 | > 0.05 | 2 | `{span.http.response.status_code>=400}` |
| `llm-latency-p95` | p95 latency above 2 s | `max(histogram_quantile(0.95, sum by (le, route) (rate(llm_request_duration_seconds_bucket[2m]))))`, guard ≥ 20 | > 2 | 3 | `{resource.service.name="customer-support-demo" && duration>2s}` |
| `llm-stage-slow` | Pipeline stage slow | `max by (stage) (histogram_quantile(0.95, sum by (le, stage) (rate(llm_stage_duration_seconds_bucket[2m]))))`, guard ≥ 20 | > 1.5 | 4 | `{span.rag.documents.count>=0 && duration>1500ms}` (refine per stage name) |

  The implementer writes `llm-prompt-regression` as valid PromQL. If a single expression gets unwieldy, use several A/B/C queries with a math expression. The behaviour is fixed: compare each non-v1 version to v1, same window first, else an hour earlier.

- [ ] **Step 1:** Write and mount the YAML. `$C up -d otel-lgtm`, then confirm `GET /api/v1/provisioning/alert-rules` lists all 7 uids.
- [ ] **Step 2: Quiet baseline.** With background traffic only, wait 5 minutes. `GET /api/prometheus/grafana/api/v1/alerts` shows nothing firing. If something fires, fix the threshold or the traffic question (never the guard) and repeat.
- [ ] **Step 3: Fault matrix.** For each profile, `POST /admin/chaos` it, wait up to 5 minutes, record which alerts fired and how long they took, then reset to `null` and confirm they resolve.

| Profile | Must fire |
|---|---|
| `silent_bad` | `llm-silent-200` |
| `poor_retrieval` | `llm-poor-retrieval` (`llm-silent-200` may also fire) |
| `mcp_retry_loop` | `llm-mcp-loop` |
| `v2_regression` | `llm-prompt-regression` (`llm-silent-200` may also fire) |
| `rate_limit` | `llm-error-burst` |
| `slow_rag` | `llm-latency-p95` and `llm-stage-slow` with `stage="retrieve"` |

- [ ] **Step 4: Unknown-fault check.** Monkeypatching isn't possible live, so send 30 direct requests over 2 minutes with `prompt_version="v3"`, while background traffic keeps running. `llm-prompt-regression` must fire for `prompt_version="other"` only if its metrics actually differ from v1. Record what happened, and make sure no rule errors (`execErrState`).
- [ ] **Step 5:** For one firing alert, confirm its `traces_url` returns 200, and that its TraceQL returns traces through the Tempo API.
- [ ] **Step 6:** Commit: `feat(grafana): provisioned alert rules with noise guards and trace/log links`, with the fault matrix results in the body.

### Task 11: mcp-grafana

**Files:**
- Create: `.mcp.json`, `scripts/mcp_smoke.py` (stdlib only; runs with host `python3`)
- Local only: the T3 MCP server registration

**Interfaces:**
- `.mcp.json` server `grafana`: `docker run --rm -i --network host -e GRAFANA_URL=http://localhost:3000 -e GRAFANA_USERNAME=admin -e GRAFANA_PASSWORD=${GRAFANA_PASSWORD:-admin} grafana/mcp-grafana:latest <stdio flag>`. Confirm the stdio flag with `--help`.
- `scripts/mcp_smoke.py [--call TOOL JSON_ARGS]`: starts that command and sends `initialize`, `notifications/initialized`, then either `tools/list` or one `tools/call`, and prints the results.

- [ ] **Step 1:** `docker pull grafana/mcp-grafana:latest`, then check `--help`.
- [ ] **Step 2:** Write `scripts/mcp_smoke.py`. Run it, and confirm that `tools/list` includes datasource listing, Prometheus, Loki and Tempo/TraceQL tools. Then call:
  - datasource listing, which must show prometheus, tempo and loki;
  - Prometheus `sum(rate(llm_requests_total[5m]))`;
  - Loki `{service_name="customer-support-demo"}`.

  All of these return data.
- [ ] **Step 3:** Load `t3_mcp_server_update` via ToolSearch and register `grafana` with the same command (password `admin`). Confirm it with `t3_mcp_servers_read`.
- [ ] **Step 4: Blind fault diagnosis.** Set chaos `mcp_retry_loop` without looking at its name in the diagnosis. Using only `scripts/mcp_smoke.py` calls (firing alerts, then PromQL, then TraceQL), identify:
  - the firing alert;
  - the route;
  - the repeated tool and its fingerprint in a trace.

  Reset the chaos afterwards. Save the transcript to `docs/mcp-triage-example.md`.
- [ ] **Step 5:** Commit: `feat: mcp-grafana configuration, smoke test and triage example`.

### Task 12: Docs, judging runbook and final verification

**Files:**
- Modify: `README.md`, `docs/demo-guide.md`, `docs/instrumentation.md`, `.env.example`
- Create: `docs/judging-runbook.md`

- [ ] **Step 1: Write the docs.**
  - **README:** the 5 deliverables, the new env vars, the traffic service (and how to stop it), sampling span and byte evidence (link `docs/sampling-evidence.md`), and mcp-grafana setup.
  - **`instrumentation.md`:** the span tree, attribute table, metric table with labels, quality rules (grounding, deflection, low relevance, duplicates, stage latency), and PII (two layers, patterns). Replace the LangChain-only PII text.
  - **`demo-guide.md`:** the walkthrough.
  - **Judging runbook:** a symptom-first triage flow for *any* fault: which alert or panel shows the symptom → which stage or attribute localises it → the TraceQL/LogQL to confirm → the mcp-grafana questions to ask. Then the Task 10 fault matrix as worked examples.
- [ ] **Step 2: Final verification.**
  - Run `-q`: PASS.
  - TraceQL `{span.llm_obs.question=~".*@.*"}` and `{span.llm_obs.question=~".*[0-9]{10}.*"}` return 0 traces.
  - LogQL `{service_name="customer-support-demo"} |~ "[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\\.[A-Za-z]{2,}|[A-Z]{5}[0-9]{4}[A-Z]|9876543210"` returns 0 lines over the last hour.
  - The connected `/agent` trace exists.
  - Exemplars exist.
  - No alert is firing.
- [ ] **Step 3:** Commit: `docs: Track 4 build, runbook and evidence`.
