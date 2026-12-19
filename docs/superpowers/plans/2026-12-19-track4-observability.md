# Track 4 Observability Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Instrument the mock customer-support demo end to end. That means connected traces, PII redaction, bounded metrics with exemplars, quality-aware tail sampling, dashboards, alerts and mcp-grafana, and running it all live on this VM.

**Architecture:** The app emits OTel traces, metrics and logs over OTLP to the collector inside `grafana/otel-lgtm`. Quality is decided in the app: each request's handler span gets attributes such as answer outcome, retrieval score, MCP call count and cost. The collector's tail sampler, the Prometheus metrics and the Grafana alerts all key on those attributes. PII is scrubbed twice: in the app before anything is recorded, and again in the collector as a backstop. Grafana content is file-provisioned.

**Tech Stack:** Python 3.11, FastAPI 0.168 (native OTel server spans, which extract `traceparent`), opentelemetry-sdk / OTLP gRPC exporter 1.46.1 (traces, metrics and logs; already locked, no new dependencies), otelcol-contrib 0.167, Grafana 13, Prometheus (exemplar storage on), Tempo, Loki, and the `grafana/mcp-grafana` image.

**Spec:** `docs/superpowers/specs/2026-12-19-track4-observability-design.md`

## Global Constraints

- **LLM:** mock only. Do not touch the `LLM_MODE` ollama/openai branches beyond wrapping them in spans.
- **Metric labels:** only `route` ∈ {/ask, /rag, /agent}, `prompt_version` ∈ {v1, v2, other}, `model` ∈ {mock, other}, `status_class` ∈ {2xx, 4xx, 5xx}, `outcome` ∈ {ok, empty, ungrounded, generic, error}, `tool` ∈ {lookup_policy, lookup_pricing, create_ticket, other}, `token_type` ∈ {input, output}. Never `user_id`, `session_id`, prompt or answer text, or `trace_id`.
- **PII replacements:** `[REDACTED_EMAIL]`, `[REDACTED_PHONE]`, `[REDACTED_PAN]`. Never record the request body's `email`, `phone`, `pan`, `user_id` or `session_id` on spans or logs. Record the question only scrubbed and truncated to 200 characters.
- **Captured content:** prompt and completion text are not recorded unless `LLM_OBS_CAPTURE_CONTENT=true`, and are scrubbed even then.
- **Cost:** price mock tokens as `gpt-4o-mini` via env `MOCK_PRICE_MODEL` (default `gpt-4o-mini`). The SDK's `compute_cost("mock", …)` stays 0.0, because an existing test pins it. INR = USD × `USD_INR_RATE` (default 85.0). All cost is labelled *estimated* in dashboards.
- **Chaos behaviour:** `/admin/chaos` profiles behave exactly as today.
- **Background traffic:** never posts to `/admin/chaos`.
- **Alerts:**
  - 2 m windows, `for: 1m`, evaluated every 1 m in folder "LLM Support";
  - `noDataState: OK`;
  - noise guard via PromQL `and on() (…) >= N`;
  - no rule may fire on background traffic alone.
- **Health and docs traces:** dropped by a tail-sampling `drop` policy rather than a `filter` processor. A filter would only drop the server span and leave its `fastapi.*` children orphaned. This is a deliberate refinement of spec §2/§6.
- **Tail sampling:** `decision_wait: 10s`, healthy baseline 10%, latency threshold 2000 ms.
- **Grafana login:** `admin/admin` in the repo and on the VM. mcp-grafana uses the same basic auth.
- **Secrets:** never committed. Local-only files live in `/root/llm-obs-local/` (`override.yml`, `.env`).
- **Git:** commit on the current branch; do not push.
- **Running tests.** The host has Python 3.10 and no uv, so tests run in a container. Task 1 creates `/root/llm-obs-local/pytest.sh` (outside the repo):

  ```bash
  #!/bin/sh
  exec docker run --rm -v "$PWD":/src -w /src -v llmobs-venv:/venv -v llmobs-uvcache:/root/.cache/uv \
    -e UV_PROJECT_ENVIRONMENT=/venv ghcr.io/astral-sh/uv:python3.11-bookworm-slim uv run --frozen pytest "$@"
  ```

  Every "Run:" line below means `/root/llm-obs-local/pytest.sh <args>`, run from the repo root.
- **Live stack command:**
  ```bash
  C="docker compose --env-file /root/llm-obs-local/.env --project-directory . -f docker-compose.yml -f /root/llm-obs-local/override.yml"
  ```
  Redeploy with `$C up -d --build`. Grafana is at `localhost:3000` (admin/admin). Proxy datasource queries through `localhost:3000/api/datasources/proxy/uid/{prometheus|tempo|loki}/…`.

## Review Focus

1. **Background traffic must not trip alerts.** Every traffic question, with and without the PII suffix, must give outcome `ok` and a retrieval score above the low-relevance threshold on all three routes. Otherwise "silent failure" or "poor retrieval" fires all the time. Pinned in Task 3 (`test_traffic_questions_are_healthy`).
2. **Collector patterns must equal the app's patterns.** The collector backstop must use exactly the app's regexes (RE2-compatible, no lookarounds), or the two layers drift. Pinned in Task 8 (`test_collector_redaction_patterns_match_sdk`).
3. **User-supplied `prompt_version`** values like `"v3"`, `""` or a 2 KB string must clamp to `other` in metric labels and spans. Pinned in Task 3 (`test_clamp_prompt_version`) and Task 4 (`test_metric_labels_bounded`).
4. **A traffic restart must not clear a judge's fault.** Restarting the background traffic service must not post to `/admin/chaos`. Pinned in Task 7 (`test_forever_mode_never_posts_chaos`).
5. **A 429 or 4xx must still be observed.** A request rejected by the `rate_limit` chaos profile still produces a handler span, a `status_class="4xx"` metric and a WARN log. Pinned in Task 4 (`test_rejected_request_is_observed`).

---

### Task 1: PII scrubber

**Files:**
- Create: `sdk/llm_obs/redact.py`, `sdk/tests/test_redact.py`, `/root/llm-obs-local/pytest.sh` (local only, `chmod +x`)

**Interfaces:**
- Produces:
  - `PATTERNS: dict[str, str]`: ordered `{"[REDACTED_EMAIL]": EMAIL, "[REDACTED_PAN]": PAN, "[REDACTED_PHONE]": PHONE}` (replacement → RE2-compatible regex).
  - `redact(text: str) -> str`
  - `safe_attrs(attrs: Mapping[str, object]) -> dict[str, str | bool | int | float | list[str]]`: drops `None` values and redacts every `str` and every `str` inside a list.

  The regexes, applied in this order:
  - EMAIL `[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}`
  - PAN `\b[A-Z]{5}[0-9]{4}[A-Z]\b`
  - PHONE `(?:\+\d{1,3}[\s-]?)?\b\d(?:[\s-]?\d){9}\b`

- [ ] **Step 1: Write the test runner script** shown in Global Constraints. Then run `/root/llm-obs-local/pytest.sh -q`. Expected: the existing suite passes (this is the baseline).
- [ ] **Step 2: Write failing tests** in `sdk/tests/test_redact.py`:

```python
@pytest.mark.parametrize("raw,expected", [
    ("mail alex.sharma@example.com now", "mail [REDACTED_EMAIL] now"),
    ("call +91-9876543210", "call [REDACTED_PHONE]"),
    ("call 9876543210.", "call [REDACTED_PHONE]."),
    ("us +1-202-555-0147", "us [REDACTED_PHONE]"),
    ("pan ABCDE1234F ok", "pan [REDACTED_PAN] ok"),
    ("Refund within 30 days, $19 per month", "Refund within 30 days, $19 per month"),
])
def test_redact(raw, expected): assert redact(raw) == expected

def test_redact_all_three_in_one_sentence():
    out = redact("I am riya.patel@example.com, +91-9123456780, PAN FGHIJ5678K")
    assert "@" not in out and "9123456780" not in out and "FGHIJ5678K" not in out

def test_safe_attrs_drops_none_and_redacts_lists():
    assert safe_attrs({"a": None, "b": ["x@y.io"], "c": 3}) == {"b": ["[REDACTED_EMAIL]"], "c": 3}
```

- [ ] **Step 3:** Run `sdk/tests/test_redact.py -v`. Expected: FAIL (ImportError).
- [ ] **Step 4:** Implement `sdk/llm_obs/redact.py` (compile `PATTERNS` once, apply in dict order). Export `redact` and `safe_attrs` from `llm_obs/__init__.py`.
- [ ] **Step 5:** Run `sdk/tests/test_redact.py -v`. Expected: PASS.
- [ ] **Step 6:** Commit: `git add sdk/llm_obs/redact.py sdk/llm_obs/__init__.py sdk/tests/test_redact.py && git commit -m "feat(sdk): PII scrubber"`

### Task 2: SDK telemetry bootstrap (traces + metrics + logs) and INR

**Files:**
- Modify: `sdk/llm_obs/tracer.py`, `sdk/llm_obs/pricing.py`, `sdk/llm_obs/attributes.py`
- Test: `sdk/tests/test_tracer.py`, `sdk/tests/test_pricing.py`

**Interfaces:**
- Produces:
  - `configure(service_name: str = "llm-app", otlp_endpoint: str = "http://localhost:4317", *, enable_metrics: bool = True, enable_logs: bool = True, metric_export_interval_ms: int = 10_000) -> trace.Tracer`
    - Sets the global TracerProvider (BatchSpanProcessor + OTLP), the MeterProvider (PeriodicExportingMetricReader + OTLPMetricExporter, interval as given), and the LoggerProvider (BatchLogRecordProcessor + OTLPLogExporter).
    - Attaches an OTel `LoggingHandler` to the stdlib logger named `"llm_obs"`, at INFO, with propagation to the root logger off.
    - If a provider of that signal is already an SDK provider (tests install in-memory ones first), keep it and do not add exporters.
    - Registers the atexit flush for each provider it creates.
  - `usd_to_inr(usd: float, rate: float | None = None) -> float`: `rate` defaults to `float(os.getenv("USD_INR_RATE", "85.0"))`.
  - In `attributes.py`: add constants for every new attribute named in spec §2, for example:
    - `GEN_AI_OPERATION_NAME = "gen_ai.operation.name"`, `LLM_OBS_COST_INR = "llm_obs.cost_inr"`, `LLM_OBS_TTFT_MS = "llm_obs.ttft_ms"`;
    - `LLM_OBS_ANSWER_OUTCOME = "llm_obs.answer.outcome"`, `LLM_OBS_CHAOS_PROFILE = "llm_obs.chaos_profile"`, `LLM_OBS_QUESTION = "llm_obs.question"`;
    - `LLM_OBS_COST_MICRO_USD = "llm_obs.cost_micro_usd"` (int, for the sampler);
    - `RAG_TOP_SCORE = "rag.top_score"`, `RAG_LOW_RELEVANCE = "rag.low_relevance"`, `RAG_DOCUMENTS_COUNT = "rag.documents.count"`, `RAG_DOCUMENT_IDS = "rag.document_ids"`;
    - `PROMPT_VERSION = "prompt.version"`, `PROMPT_LENGTH = "prompt.length_chars"`;
    - `MCP_CALLS = "mcp.calls"`, `MCP_TOOL_NAME = "mcp.tool.name"`, `MCP_ATTEMPT = "mcp.attempt"`, `MCP_RESULT_FOUND = "mcp.tool.result.found"`.

- [ ] **Step 1: Write failing tests.**
  - `test_usd_to_inr_default_rate`: `usd_to_inr(1.0) == 85.0` with env unset (monkeypatch `delenv`).
  - `test_usd_to_inr_env_rate`: with `USD_INR_RATE=90`, the result is `90.0`.
  - `test_configure_sets_meter_and_logger_providers`: patch the three OTLP exporters and `atexit.register`, call `configure()`, then assert `isinstance(metrics.get_meter_provider(), sdk MeterProvider)` and that `logging.getLogger("llm_obs").handlers` contains an OTel `LoggingHandler`. Mark it to run in a subprocess (`pytest` + `subprocess.run([sys.executable, "-c", ...])`), because global providers can be set only once per process.
  - The existing `test_configure_registers_atexit_cleanup` must still pass. Patch the metric and log exporters there too.
- [ ] **Step 2:** Run `sdk/tests -v`. Expected: the new tests FAIL.
- [ ] **Step 3:** Implement as specified. Imports:
  - `opentelemetry.sdk.metrics.MeterProvider` and `opentelemetry.sdk.metrics.export.PeriodicExportingMetricReader`;
  - `opentelemetry.exporter.otlp.proto.grpc.metric_exporter.OTLPMetricExporter`;
  - `opentelemetry.sdk._logs` (`LoggerProvider`, `LoggingHandler`) and `opentelemetry.sdk._logs.export.BatchLogRecordProcessor`;
  - `opentelemetry.exporter.otlp.proto.grpc._log_exporter.OTLPLogExporter`.

  Exemplars need no code: the SDK default exemplar filter is `trace_based`.
- [ ] **Step 4:** Run `-q` (full suite). Expected: PASS.
- [ ] **Step 5:** Commit: `git commit -am "feat(sdk): metrics+logs bootstrap, INR conversion, attribute names"`, adding any new files.

### Task 3: Quality rules and scored retrieval

**Files:**
- Create: `demo/demo/quality.py`, `demo/tests/test_quality.py`
- Modify: `demo/demo/server.py` (add `retrieve_with_score`; `retrieve` keeps its signature and delegates to it)

**Interfaces:**
- Produces, in `demo/demo/quality.py`:
  - `clamp_prompt_version(v: str | None) -> str`: returns `"v1"`, `"v2"` or `"other"`.
  - `clamp_model(m: str | None) -> str`: returns `"mock"` or `"other"`.
  - `clamp_tool(t: str | None) -> str`
  - `status_class(code: int) -> str`: returns `"2xx"`, `"4xx"` or `"5xx"`.
  - `GENERIC_ANSWER = "Your request has been processed. Please contact support."`; `server.py` must use this constant in both places it sets the canned answer.
  - `classify_outcome(answer: str | None, documents_count: int, status_code: int) -> str`. Rules, in order:
    1. `"error"` if status ≥ 400;
    2. `"empty"` if blank;
    3. `"generic"` if it equals `GENERIC_ANSWER`;
    4. `"ungrounded"` if `"could not find"` is in the lowercased answer, or `documents_count == 0`;
    5. else `"ok"`.
  - `LOW_RELEVANCE_THRESHOLD: float`. Set in Step 5 to a value below the minimum top score of every traffic question (with and without the PII suffix) and above the `poor_retrieval` weather-doc score.
  - `is_low_relevance(top_score: float) -> bool`
- Produces, in `server.py`: `async def retrieve_with_score(question: str) -> tuple[list[dict[str, str]], float]`.
  - The top score is the max cosine similarity of the question against the *returned* documents. It is 0.0 if none are returned.
  - So the `poor_retrieval` weather doc gets its real, low score.
  - The `slow_rag` sleep moves here.

- [ ] **Step 1: Write failing tests** in `demo/tests/test_quality.py`:

```python
@pytest.mark.parametrize("v,out", [("v1","v1"),("v2","v2"),("v3","other"),("","other"),(None,"other"),("x"*2000,"other")])
def test_clamp_prompt_version(v, out): assert clamp_prompt_version(v) == out

@pytest.mark.parametrize("ans,docs,code,out", [
    ("Refunds within 30 days", 2, 200, "ok"), ("", 2, 200, "empty"), ("  ", 2, 200, "empty"),
    (GENERIC_ANSWER, 2, 200, "generic"), ("I could not find relevant information", 1, 200, "ungrounded"),
    ("Some answer", 0, 200, "ungrounded"), ("x", 2, 429, "error")])
def test_classify_outcome(ans, docs, code, out): assert classify_outcome(ans, docs, code) == out

async def test_poor_retrieval_is_low_relevance(client):
    client.post("/admin/chaos", json={"profile": "poor_retrieval"})
    docs, score = await server.retrieve_with_score("Can I get a refund?")
    assert is_low_relevance(score)

@pytest.mark.parametrize("q", traffic.QUESTIONS)
@pytest.mark.parametrize("with_pii", [False, True])
@pytest.mark.parametrize("route", ["/ask", "/rag", "/agent"])
def test_traffic_questions_are_healthy(client, q, with_pii, route):
    question = q + (traffic.PII_SUFFIX if with_pii else "")
    docs, score = asyncio.run(server.retrieve_with_score(redact(question)))
    assert not is_low_relevance(score)
    r = client.post(route, json={"question": question})
    assert r.status_code == 200 and classify_outcome(r.json()["answer"], len(docs), 200) == "ok"
```

  Move the `client` and `reset_chaos` fixtures from `test_server.py` into `demo/tests/conftest.py`. Add `PII_SUFFIX = " My email is alex.sharma@example.com, phone +91-9876543210, PAN ABCDE1234F."` to `demo/demo/traffic.py`. The `/agent` call here uses the real in-process MCP router through `MCP_BASE_URL`; if that fails under TestClient, monkeypatch `execute_mcp_tool` as `test_agent_endpoint` does.
- [ ] **Step 2:** Run `demo/tests/test_quality.py -v`. Expected: FAIL (ImportError).
- [ ] **Step 3:** Implement `quality.py` and `retrieve_with_score`.
- [ ] **Step 4: Measure the threshold.** Print the scores with
  `docker run … uv run python -c "import asyncio; from demo import server, traffic; from llm_obs import redact; ..."`
  for each question ± the PII suffix, and for the weather doc. Set `LOW_RELEVANCE_THRESHOLD` halfway between the weather-doc score and the lowest healthy score. If any traffic question gives a non-`ok` answer (for example "Why was I charged twice this month?" should hit billing), reword that question in `traffic.QUESTIONS` so it stays on-topic. Do **not** change the mock answer rules.
- [ ] **Step 5:** Run `-q`. Expected: PASS.
- [ ] **Step 6:** Commit: `feat(demo): quality rules and scored retrieval`.

### Task 4: Request observation layer (metrics, handler span, logs)

**Files:**
- Create: `demo/demo/observe.py`, `demo/tests/test_observe.py`
- Modify: `demo/tests/conftest.py`

**Interfaces:**
- Consumes: Task 1 `redact`, `safe_attrs`; Task 2 attribute constants, `usd_to_inr`; Task 3 clamps, `classify_outcome`, `status_class`.
- Produces, in `demo/demo/observe.py`:
  - Module-level instruments from `metrics.get_meter("customer-support-demo")`:
    - `llm.requests` (counter, `{request}`);
    - `llm.request.duration` (histogram, `s`, buckets `[.05,.1,.25,.5,1,2,3,5,10]`);
    - `llm.ttft` (histogram, `s`, buckets `[.05,.1,.2,.4,.8,1.5,3]`);
    - `llm.tokens` (counter, `{token}`);
    - `llm.cost.usd`, `llm.cost.inr` (counters);
    - `rag.retrieval.top_score` (histogram, buckets `[0,.1,.2,.3,.4,.5,.6,.8,1]`);
    - `rag.retrieval.low_relevance` (counter);
    - `mcp.tool.calls` (counter);
    - `mcp.calls_per_request` (histogram, buckets `[1,2,3,5]`).

    Prometheus then shows `llm_requests_total`, `llm_request_duration_seconds_*`, `llm_ttft_seconds_*`, `llm_tokens_total`, `llm_cost_usd_total`, `llm_cost_inr_total`, `rag_retrieval_top_score_*`, `rag_retrieval_low_relevance_total`, `mcp_tool_calls_total` and `mcp_calls_per_request_*`. Verify the exact names live in Task 7 and fix any dashboard queries to match.
  - `@dataclass class RequestObservation`:
    - fields: `route: str`, `prompt_version: str` (clamped), `status_code: int = 200`, `answer: str | None = None`, `documents_count: int = 0`, `top_score: float | None = None`, `mcp_calls: int = 0`, `tool_name: str | None = None`, `cost_usd: float = 0.0`, `input_tokens: int = 0`, `output_tokens: int = 0`;
    - property `outcome -> str`.
  - `@asynccontextmanager async def observe_request(route: str, prompt_version: str | None, question: str, chaos_profile: str | None) -> AsyncIterator[RequestObservation]`. It:
    - opens span `customer_support.{route.strip('/')}`;
    - sets `llm_obs.route`, the clamped `prompt.version`, `llm_obs.question` (scrubbed and truncated to 200) and `llm_obs.chaos_profile` (only when set);
    - on an `HTTPException`, records `status_code`, marks the span ERROR if ≥ 500, and re-raises;
    - on exit, sets the quality attributes (`llm_obs.answer.outcome`, `mcp.calls`, `llm_obs.cost_usd`, `llm_obs.cost_micro_usd` = `round(cost_usd*1e6)`, and `rag.top_score`/`rag.low_relevance` when known);
    - records `llm.requests` and `llm.request.duration` *inside* the span, so exemplars attach;
    - records `mcp.calls_per_request` when `mcp_calls > 0`;
    - emits one log on `logging.getLogger("llm_obs.requests")`: INFO if the outcome is ok, else WARN. The message is `llm_request_completed`, and `extra` holds route, prompt_version, outcome, status_code, duration_ms, tokens, cost_usd, top_score, mcp_calls, chaos_profile and the redacted question.
  - `record_inference(route: str, prompt_version: str, model: str, ttft_s: float, input_tokens: int, output_tokens: int, cost_usd: float) -> None`
  - `record_retrieval(route: str, top_score: float, low_relevance: bool) -> None`
  - `record_mcp_call(tool: str, status_code: int) -> None`
- In `demo/tests/conftest.py`, before importing the app:
  - install a global SDK `TracerProvider` with a `SimpleSpanProcessor(InMemorySpanExporter())`;
  - install a global `MeterProvider(metric_readers=[InMemoryMetricReader()])`;
  - expose fixtures `spans` (clears, then returns the exporter) and `metric_reader`.

  Because of Task 2's keep-existing rule, `configure()` in the app's lifespan leaves these in place.

- [ ] **Step 1: Write failing tests** in `demo/tests/test_observe.py`:
  - `test_observe_request_sets_quality_attributes`: inside `observe_request("/rag", "v1", "q a@b.co", None)`, set `answer="ok answer"` and `documents_count=2`. The handler span `customer_support.rag` then has `llm_obs.answer.outcome == "ok"`, `prompt.version == "v1"`, and `llm_obs.question == "q [REDACTED_EMAIL]"`.
  - `test_rejected_request_is_observed`: with `client` and chaos `rate_limit`, POST `/ask` gives 429. Then:
    - a span `customer_support.ask` has outcome `error`;
    - `llm_requests_total` has a data point with `status_class="4xx"`;
    - a WARN record from `llm_obs.requests` is captured (`caplog`).
  - `test_metric_labels_bounded`: POST `/ask` with `prompt_version="v9-" + "x"*500`, plus normal `/rag`. Collect all data points from `metric_reader` and assert every attribute key is in the allowed key set, and every value is in the Global Constraints enums.
- [ ] **Step 2:** Run `demo/tests/test_observe.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement `observe.py` and the conftest providers. Wrap all three endpoints' bodies in `async with observe_request(...) as obs:`, setting `obs.answer`, `obs.documents_count` and `obs.top_score`. For `prompt_version`, pass the effective version (`v2` under `v2_regression`). Note that the 429 raise must sit *inside* the context. Remove `/ask`'s old hand-written `customer_support.ask` span: the handler span replaces it, with the same name. No other pipeline changes yet: Task 5 adds the child spans.
- [ ] **Step 4:** Run `-q`. Expected: PASS.
- [ ] **Step 5:** Commit: `feat(demo): request observation layer with bounded metrics and logs`.

### Task 5: Pipeline spans for retrieval, prompt and inference (`/ask`, `/rag`)

**Files:**
- Modify: `demo/demo/server.py`
- Create: `demo/tests/test_tracing.py`

**Interfaces:**
- Consumes: Task 4 `observe_request`, `record_inference`, `record_retrieval`; Task 3 `retrieve_with_score`.
- Produces, in `server.py`:
  - `async def traced_retrieve(question: str, route: str) -> tuple[list[dict[str, str]], float]`
    - span `rag.retrieve`, with `rag.documents.count`, `rag.top_score`, `rag.document_ids` and `rag.low_relevance`;
    - calls `record_retrieval`.
  - `def traced_build_prompt(question: str, documents: list[dict[str, str]], prompt_version: str, tool_context: str | None = None) -> str`
    - span `prompt.build`, with `prompt.version` and `prompt.length_chars`;
    - appends `"\n\nTool result:\n{tool_context}"` when it is given;
    - delegates to `construct_prompt`.
  - `async def traced_infer(prompt: str, prompt_version: str, route: str) -> dict[str, Any]`
    - span `chat {model}`, kind CLIENT;
    - calls the module-global `infer` (so tests' monkeypatch still works);
    - reads `input_tokens`/`output_tokens` from the result, falling back to `tokens` and 0;
    - prices with `compute_cost(os.getenv("MOCK_PRICE_MODEL","gpt-4o-mini"), in, out)` when the model is mock, and with `compute_cost(model, …) or 0.0` otherwise;
    - sets the `gen_ai.*` attributes (`gen_ai.operation.name="chat"`, `gen_ai.system=LLM_MODE`, request and response model = `result["model"]`, usage tokens), plus `llm_obs.ttft_ms`, `llm_obs.cost_usd` and `llm_obs.cost_inr`;
    - when `LLM_OBS_CAPTURE_CONTENT=true`, also sets `llm_obs.prompt` and `llm_obs.completion`, both scrubbed;
    - calls `record_inference`;
    - returns the result plus a `cost_usd` key.
  - `infer()`, mock branch: also return `input_tokens = max(1, len(prompt.split()) // 2)` and `output_tokens = len(answer.split())`, both ×3 for v2. `tokens` = their sum, so the existing "v2 == 3× v1" test holds.
  - Endpoints: scrub the question with `redact()` *before* retrieval and prompt building. 

- [ ] **Step 1: Write failing tests** in `demo/tests/test_tracing.py`:
  - `test_rag_span_tree`: POST `/rag` (normal). All spans share one `trace_id`, and the names include `POST /rag`, `customer_support.rag`, `rag.retrieve`, `prompt.build` and `chat mock`. The `chat mock` span has `gen_ai.operation.name == "chat"`, `gen_ai.usage.input_tokens > 0` and `llm_obs.cost_usd > 0`.
  - `test_no_raw_pii_on_spans`: POST `/rag` and `/ask` with `question = traffic.QUESTIONS[0] + traffic.PII_SUFFIX` and the default body PII. Serialise every span's attributes and event attributes to one string, then assert that none of `"alex.sharma@example.com"`, `"9876543210"`, `"ABCDE1234F"`, `"demo-user"` or `"demo-session"` appear.
  - `test_prompt_not_captured_by_default`: no span has `llm_obs.prompt`.
- [ ] **Step 2:** Run `demo/tests/test_tracing.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement as specified for `/ask` and `/rag`.
- [ ] **Step 4:** Run `-q`. Expected: PASS, with all existing `test_server.py` tests passing too.
- [ ] **Step 5:** Commit: `feat(demo): gen_ai inference, retrieval and prompt spans`.

### Task 6: `/agent` reorder, MCP client and server spans, and `traceparent`

**Files:**
- Modify: `demo/demo/server.py`, `demo/demo/mcp_tools.py`, `demo/tests/test_server.py` (only if the reorder breaks an assertion)
- Test: `demo/tests/test_tracing.py`

**Interfaces:**
- Consumes: Task 5 `traced_*`; Task 4 `record_mcp_call`.
- Produces:
  - `execute_mcp_tool(tool_name, payload, incoming_traceparent=None, *, attempt: int = 1)`:
    - opens span `mcp.tool {tool_name}`, kind CLIENT, with `mcp.tool.name`, `mcp.attempt`, `http.request.method="POST"`, `url.path` and `http.response.status_code`;
    - `propagate.inject(headers)` inside that span, with the headers passed to `httpx`;
    - calls `record_mcp_call`;
    - marks the span ERROR on an error response.
  - `def summarize_tool_result(tool_name: str, result: dict[str, Any] | None) -> str`: a short, scrubbed context line. The policy title and content; the plan name and price; or the ticket ID and status. Never the email.
  - `/agent` order becomes:
    1. `traced_retrieve`;
    2. pick the tool;
    3. MCP call(s), with `attempt=i+1`;
    4. `traced_build_prompt(..., tool_context=summarize_tool_result(...))`;
    5. `traced_infer`;
    6. chaos answer overrides, exactly as today.

    Set `obs.mcp_calls = retry_count` and `obs.tool_name`.
  - `mcp_tools.py`: each tool function wraps its body in span `mcp.tool.execute {name}` (INTERNAL) and sets `mcp.tool.name` and `mcp.tool.result.found`. Never record `customer_email` or `issue`. The FastAPI native SERVER span already extracts `traceparent`, so nothing more is needed.

- [ ] **Step 1: Write failing tests** in `demo/tests/test_tracing.py`.
  - `test_agent_single_connected_trace`: `/agent` calls `MCP_BASE_URL` over real HTTP, which TestClient doesn't serve. So monkeypatch `server.httpx.AsyncClient` with a factory that returns `httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url=...)`. Then POST `/agent` with question "What is included in the Pro pricing plan?" and assert:
    - exactly one trace ID across all spans;
    - spans named `mcp.tool lookup_pricing`, `POST /mcp/tools/lookup_pricing` and `mcp.tool.execute lookup_pricing` exist;
    - the `POST /mcp/tools/…` server span's parent is the `mcp.tool` span's span ID;
    - the `mcp.tool` span's start time is before the `chat mock` span's start (tool before inference).
  - `test_mcp_retry_loop_three_tool_spans`: same setup with chaos `mcp_retry_loop`. Assert 3 `mcp.tool *` spans in one trace, and that the handler span has `mcp.calls == 3`.
  - `test_ticket_email_not_on_spans`: an `/agent` question containing "escalate my ticket", with `customer_email="sam.wilson@example.com"`. The serialised span attributes contain no `sam.wilson@example.com`.
- [ ] **Step 2:** Run `demo/tests/test_tracing.py -v`. Expected: the new tests FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run `-q`. Expected: PASS, including `test_agent_passes_supplied_email_to_mcp` and `test_agent_v2_regression`.
- [ ] **Step 5:** Commit: `feat(demo): /agent tool-before-inference with traceparent-propagated MCP spans`.

### Task 7: Background traffic, compose wiring and first live deploy

**Files:**
- Modify: `demo/demo/traffic.py`, `docker-compose.yml`, `.env.example`
- Create: `demo/tests/test_traffic.py`

**Interfaces:**
- Consumes: Task 3 `PII_SUFFIX`.
- Produces:
  - `traffic.py` CLI keeps `--requests` and `--interval`, and adds:
    - `--forever` (ignores `--requests`);
    - `--chaos-share FLOAT` (default 0.05: the current behaviour);
    - `--pii-share FLOAT` (default 0.1);
    - `--base-url` (default env `TRAFFIC_BASE_URL`, else `http://127.0.0.1:8000`).

    When `--forever` is set or `--chaos-share` is 0, it never POSTs `/admin/chaos`: no reset at start, none after a request.
  - `def build_payload(rng: random.Random, pii_share: float, prompt_version: str = "v1") -> dict[str, Any]`. With probability `pii_share`, the question gets `PII_SUFFIX`.
  - `docker-compose.yml`:
    - `traffic` service: same build as `demo-app`; command `uv run --frozen --no-sync python -m demo.traffic --forever --interval ${TRAFFIC_INTERVAL:-1.0} --chaos-share 0 --base-url http://demo-app:8000`; `depends_on: demo-app`; `restart: unless-stopped`; `mem_limit: 128m`.
    - `demo-app` environment adds `USD_INR_RATE`, `MOCK_PRICE_MODEL` and `LLM_OBS_CAPTURE_CONTENT=false`, with defaults.
    - `otel-lgtm` adds `GF_SECURITY_ADMIN_PASSWORD: ${GRAFANA_ADMIN_PASSWORD:-admin}`.

- [ ] **Step 1: Write failing tests** in `demo/tests/test_traffic.py`:
  - `test_build_payload_pii_share_zero_and_one`: with `pii_share=0`, the question doesn't end with `PII_SUFFIX`; with `1`, it does.
  - `test_forever_mode_never_posts_chaos`: run `run_traffic(...)` with a mocked `httpx.MockTransport` that records request paths, `forever=True`, cancelled after 5 requests via `asyncio.wait_for`. No recorded path equals `/admin/chaos`.
- [ ] **Step 2:** Run `demo/tests/test_traffic.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement the refactor (`run_traffic(total, interval, *, forever, chaos_share, pii_share, base_url, transport=None)`) and the compose changes.
- [ ] **Step 4:** Run `-q`. Expected: PASS.
- [ ] **Step 5: Live deploy.** Add `traffic: {restart: unless-stopped}` to `/root/llm-obs-local/override.yml`, then run `$C up -d --build`. Wait about 60 s. Verify each of these through the Grafana proxy:
  - **Prometheus label values** for `__name__` include `llm_requests_total`, `llm_request_duration_seconds_bucket`, `llm_ttft_seconds_bucket`, `llm_tokens_total`, `llm_cost_usd_total` and `mcp_calls_per_request_bucket`. Record the actual names; if the suffixes differ, note them for Tasks 9–10.
  - **Exemplars:** `GET /api/v1/query_exemplars?query=llm_request_duration_seconds_bucket&start=…&end=…` returns at least one exemplar with a `trace_id` label.
  - **Connected trace:** a Tempo search for `{name="POST /agent"}` returns a trace whose full fetch contains `mcp.tool`, the MCP `POST /mcp/tools/` server span and `chat mock`, all under one trace ID.
  - **Loki:** `{service_name="customer-support-demo"} |= "llm_request_completed"` returns lines. Check that the trace ID field name matches the datasource's derived field (`trace_id`). If it doesn't, fix `dashboards/provisioning/datasources/otel-lgtm.yaml` and redeploy.
- [ ] **Step 6:** Commit: `feat: background traffic service and compose wiring`.

### Task 8: Collector PII backstop and quality-aware tail sampling

**Files:**
- Modify: `docker/otel-lgtm/otelcol-config.yaml`
- Create: `sdk/tests/test_collector_config.py`

**Interfaces:**
- Consumes: Task 1 `PATTERNS`; Task 4 span attributes.
- Produces:
  - `transform/redact` processor:
    - traces: `replace_all_patterns(span.attributes, "value", <regex>, <replacement>)`, likewise for `resource.attributes` and `spanevent.attributes`;
    - logs: `replace_pattern(log.body, …)` plus `replace_all_patterns(log.attributes, …)`;
    - one statement per pattern, using exactly `PATTERNS`, escaped for YAML.
  - `tail_sampling` processor with `decision_wait: 10s`, `num_traces: 50000` and `expected_new_traces_per_sec: 20`. Policies:
    - `drop-noise`: type `drop`, containing a `string_attribute` on `url.path` with values `/health`, `/docs` and `/openapi.json`;
    - `errors`: `status_code` ERROR;
    - `slow`: `latency` with `threshold_ms: 2000`;
    - `http-4xx-5xx`: `numeric_attribute` on `http.response.status_code`, min 400, max 599;
    - `bad-answers`: `string_attribute` on `llm_obs.answer.outcome` with values `empty`, `ungrounded`, `generic`, `error`;
    - `low-relevance`: `boolean_attribute` on `rag.low_relevance` = true;
    - `mcp-retries`: `numeric_attribute` on `mcp.calls`, min 2;
    - `high-cost`: `numeric_attribute` on `llm_obs.cost_micro_usd`, min = 2 × the median v1 `/agent` cost in micro-USD, measured from the live traces of Task 7;
    - `v2`: `string_attribute` on `prompt.version` = v2;
    - `chaos`: `string_attribute` on `llm_obs.chaos_profile` with the 6 profile names;
    - `healthy-baseline`: `probabilistic` at `sampling_percentage: 10`.
  - The traces pipeline runs `[transform/redact, tail_sampling, batch]`; the logs pipeline runs `[transform/redact, batch]`. Remove the "ATTENDEE TODO" comments that are now done.

- [ ] **Step 1: Write the failing test** `test_collector_redaction_patterns_match_sdk`. It loads the YAML (PyYAML is available via langchain-core; if not, use regex extraction), collects every regex string in `transform/redact` statements, and asserts that the set for traces and the set for logs each equal `set(PATTERNS.values())`. Also add `test_tail_sampling_keeps_quality_policies`: the policy names include all of `errors`, `slow`, `bad-answers`, `low-relevance`, `mcp-retries`, `v2`, `chaos` and `healthy-baseline`, and `decision_wait == "10s"`.
- [ ] **Step 2:** Run `sdk/tests/test_collector_config.py -v`. Expected: FAIL.
- [ ] **Step 3:** Edit the YAML. Validate it with `docker run --rm -v $PWD/docker/otel-lgtm/otelcol-config.yaml:/c.yaml --entrypoint /otel-lgtm/otelcol-contrib/otelcol-contrib grafana/otel-lgtm:latest validate --config=/c.yaml`. Expected: exit 0.
- [ ] **Step 4:** Run `-q`. Expected: PASS.
- [ ] **Step 5: Live check.** Run `$C up -d otel-lgtm` (recreate). After 3 minutes of traffic:
  - **Savings:** `sum(rate(otelcol_receiver_accepted_spans_total[5m]))` vs. `sum(rate(otelcol_exporter_sent_spans_total{exporter="otlp_http/traces"}[5m]))` shows a reduction of at least 70%. Record both numbers.
  - **Faults are kept:** set chaos `silent_bad` for 30 s, reset it, then wait 15 s. A TraceQL search `{span.llm_obs.answer.outcome="empty"}` returns traces.
  - **Backstop works:** emit one span that bypasses the app scrubber. Use `$C exec demo-app uv run --frozen --no-sync python -c` with a script that calls `llm_obs.configure("pii-backstop-test", "http://otel-lgtm:4317", enable_metrics=False, enable_logs=False)`, starts a span with attribute `test.pii="x@y.co +91-9876543210 ABCDE1234F"`, and calls `force_flush()` on the provider. Then a TraceQL search for `{resource.service.name="pii-backstop-test"}` shows the attribute as `[REDACTED_EMAIL] [REDACTED_PHONE] [REDACTED_PAN]`. This works because the span is kept by the `healthy-baseline` policy, or retried until it is.
  - **Name the processor metrics:** list the `otelcol_processor_tail_sampling_*` names from Prometheus label values, for Task 9.
- [ ] **Step 6:** Commit: `feat(collector): PII backstop and quality-aware tail sampling`.

### Task 9: Provisioned dashboard

**Files:**
- Create: `dashboards/json/llm-support-overview.json` (uid `llm-support`), `dashboards/provisioning/dashboards/llm.yaml` (file provider, path `/otel-lgtm/dashboards-llm`)
- Modify: `docker-compose.yml`. Mount the provider file to `/otel-lgtm/grafana/conf/provisioning/dashboards/llm.yaml` and `./dashboards/json` to `/otel-lgtm/dashboards-llm`, and set `GF_DASHBOARDS_DEFAULT_HOME_DASHBOARD_PATH=/otel-lgtm/dashboards-llm/llm-support-overview.json`.

**Interfaces:**
- Consumes: the metric names confirmed in Task 7 Step 5 and the sampler metric names from Task 8 Step 5.
- Produces: dashboard uid `llm-support` with stable panel IDs, which Task 10 annotations reference:

| id | Panel | Query (Prometheus unless noted) |
|---|---|---|
| 1 | Requests/s by route | `sum by (route) (rate(llm_requests_total[$__rate_interval]))` |
| 2 | Error % by route | `sum by (route) (rate(llm_requests_total{status_class!="2xx"}[$__rate_interval])) / sum by (route) (rate(llm_requests_total[$__rate_interval]))` |
| 3 | Latency p50/p95/p99 by route (exemplars on) | `histogram_quantile(0.95, sum by (le, route) (rate(llm_request_duration_seconds_bucket[$__rate_interval])))`, plus 0.5 and 0.99 |
| 4 | TTFT p95 by prompt_version (exemplars on) | `histogram_quantile(0.95, sum by (le, prompt_version) (rate(llm_ttft_seconds_bucket[$__rate_interval])))` |
| 5 | Tokens/min by token_type | `sum by (token_type) (rate(llm_tokens_total[$__rate_interval])) * 60` |
| 6 | Est. cost per minute, USD and INR | `sum(rate(llm_cost_usd_total[$__rate_interval]))*60`, and the INR equivalent |
| 7 | Est. cost per request, v1 vs v2 | `sum by (prompt_version)(rate(llm_cost_usd_total[5m])) / sum by (prompt_version)(rate(llm_requests_total{status_class="2xx"}[5m]))` |
| 8 | Answer outcome mix by route (stacked) | `sum by (route, outcome) (rate(llm_requests_total[$__rate_interval]))` |
| 9 | Silent-failure ratio (2xx non-ok) | `sum(rate(llm_requests_total{status_class="2xx",outcome=~"empty\|ungrounded\|generic"}[$__rate_interval])) / sum(rate(llm_requests_total{status_class="2xx"}[$__rate_interval]))` |
| 10 | Retrieval top score p50 and low-relevance rate | `histogram_quantile(0.5, sum by (le)(rate(rag_retrieval_top_score_bucket[$__rate_interval])))`; `sum(rate(rag_retrieval_low_relevance_total[$__rate_interval]))` |
| 11 | MCP calls per agent request (avg) | `sum(rate(mcp_calls_per_request_sum[$__rate_interval])) / sum(rate(mcp_calls_per_request_count[$__rate_interval]))` |
| 12 | v1 vs v2: tokens per request, latency p95, non-ok ratio | three queries grouped by `prompt_version` |
| 13 | Recent kept traces (Tempo table) | TraceQL `{resource.service.name="customer-support-demo" && span.llm_obs.route=~"/(ask\|rag\|agent)"}` |
| 14 | Problem request logs (Loki) | `{service_name="customer-support-demo"} \| severity_text="WARN"`, or the level field Loki actually exposes (check in Task 7) |
| 15 | Spans in vs spans out (sampling) | accepted vs sent span rates (Task 8) |
| 16 | % spans dropped by sampling | `1 - sent/accepted` |
| 17 | Kept traces by policy | the tail sampler's per-policy metric (Task 8 name) |
| 18 | Alert list | `alertlist` panel, folder "LLM Support" |

  Each exemplar-enabled panel has `"exemplar": true` on its target, and the dashboard carries a text note: "Healthy traces are sampled at 10%; outlier exemplars always resolve". Time range is `now-1h`, with 10 s refresh.

- [ ] **Step 1:** Write the JSON and provider, and add the mounts.
- [ ] **Step 2:** `$C up -d otel-lgtm`. Then:
  - delete the temporary dashboard: `curl -u admin:admin -X DELETE localhost:3000/api/dashboards/uid/llm-test`;
  - reset the org home preference: `PUT /api/org/preferences {"homeDashboardUID":""}`.
- [ ] **Step 3: Verify.**
  - `GET /api/dashboards/uid/llm-support` returns 200.
  - For every Prometheus panel query, run it through `/api/ds/query` (or the proxy `query` with `$__rate_interval` replaced by `1m`) and confirm non-empty results. Expected exceptions while no fault is active: panel 9 (0, and present), panel 17 (if the metric is per decision).
  - Panel 13 TraceQL returns rows; panel 14 LogQL returns rows after a fault.
  - Render check: `http://103.212.136.130:3000/d/llm-support` returns 200.
- [ ] **Step 4:** Commit: `feat(grafana): provisioned LLM Support overview dashboard`.

### Task 10: Provisioned alert rules and the live fault matrix

**Files:**
- Create: `dashboards/provisioning/alerting/llm-alerts.yaml`
- Modify: `docker-compose.yml` (mount it to `/otel-lgtm/grafana/conf/provisioning/alerting/llm-alerts.yaml`)

**Interfaces:**
- Consumes: Task 9 dashboard uid and panel IDs; Task 7 metric names.
- Produces: rule group `llm-support` in folder "LLM Support", every 1 m. Each rule has:
  - query A (Prometheus, instant, `relativeTimeRange` 120 s), then C (a threshold expression on A);
  - `for: 1m`, `noDataState: OK`, `execErrState: Error`;
  - labels `severity` and `route`;
  - annotations `summary`, `description`, `__dashboardUid__: llm-support`, `__panelId__`, `traces_url` and `logs_url`. The two URLs are Grafana Explore links (`/explore?schemaVersion=1&panes=<urlencoded JSON>`), pre-filled with the TraceQL and LogQL shown below.

| uid | Title | A (PromQL) | C | Panel | TraceQL for `traces_url` |
|---|---|---|---|---|---|
| `llm-silent-200` | Silent HTTP 200 failures | `(sum(increase(llm_requests_total{status_class="2xx",outcome=~"empty\|ungrounded\|generic"}[2m])) / sum(increase(llm_requests_total{status_class="2xx"}[2m]))) and on() (sum(increase(llm_requests_total[2m])) >= 20)` | > 0.10 | 9 | `{span.llm_obs.answer.outcome=~"empty\|ungrounded\|generic"}` |
| `llm-poor-retrieval` | Poor retrieval quality | `(sum(increase(rag_retrieval_low_relevance_total[2m])) / sum(increase(rag_retrieval_top_score_count[2m]))) and on() (sum(increase(rag_retrieval_top_score_count[2m])) >= 20)` | > 0.20 | 10 | `{span.rag.low_relevance=true}` |
| `llm-mcp-retry-loop` | MCP tool retry loop | `(sum(increase(mcp_calls_per_request_sum[2m])) / sum(increase(mcp_calls_per_request_count[2m]))) and on() (sum(increase(mcp_calls_per_request_count[2m])) >= 5)` | > 1.5 | 11 | `{span.mcp.calls>=2}` |
| `llm-v2-regression` | v2 prompt regression | `(sum(increase(llm_requests_total{prompt_version="v2"}[2m])) / sum(increase(llm_requests_total[2m])) > 0.5) and on() ((sum(increase(llm_requests_total{prompt_version="v2",outcome!="ok"}[2m])) / sum(increase(llm_requests_total{prompt_version="v2"}[2m])) > 0.2) or on() ((sum(increase(llm_cost_usd_total{prompt_version="v2"}[2m])) / sum(increase(llm_requests_total{prompt_version="v2",status_class="2xx"}[2m]))) > 1.5 * (sum(increase(llm_cost_usd_total{prompt_version="v1"}[2m] offset 1h)) / sum(increase(llm_requests_total{prompt_version="v1",status_class="2xx"}[2m] offset 1h))))) and on() (sum(increase(llm_requests_total{prompt_version="v2"}[2m])) >= 10)` | > 0 | 12 | `{span.prompt.version="v2"}` |
| `llm-error-burst` | Error / 429 burst | `(sum(increase(llm_requests_total{status_class!="2xx"}[2m])) / sum(increase(llm_requests_total[2m]))) and on() (sum(increase(llm_requests_total[2m])) >= 20)` | > 0.05 | 2 | `{span.http.response.status_code>=400}` |
| `llm-latency-p95` | p95 latency above 2 s | `max(histogram_quantile(0.95, sum by (le, route) (rate(llm_request_duration_seconds_bucket[2m])))) and on() (sum(increase(llm_requests_total[2m])) >= 20)` | > 2 | 3 | `{resource.service.name="customer-support-demo" && duration>2s}` |

  The LogQL for every `logs_url` is `{service_name="customer-support-demo"} |= "llm_request_completed"`, plus the matching outcome or route filter. Make the noise-guard `and on()` the whole query's last clause, as written.

- [ ] **Step 1:** Write the YAML and mount it. `$C up -d otel-lgtm`, then confirm `GET /api/v1/provisioning/alert-rules` lists all 6 uids.
- [ ] **Step 2: Quiet baseline.** With only background traffic, wait 5 minutes. `GET /api/prometheus/grafana/api/v1/alerts` shows no firing rule. If one fires, fix the threshold or traffic (not the guard) and repeat.
- [ ] **Step 3: Fault matrix.** For each profile, set it with `curl -X POST localhost:8000/admin/chaos -d '{"profile":"<p>"}' -H 'Content-Type: application/json'`. Wait up to 5 minutes and record which alert(s) fire and the time to fire. Then reset with `{"profile":null}` and wait for the alerts to resolve. Expected:

| Profile | Must fire |
|---|---|
| `silent_bad` | `llm-silent-200` |
| `poor_retrieval` | `llm-poor-retrieval` (`llm-silent-200` may also fire) |
| `mcp_retry_loop` | `llm-mcp-retry-loop` |
| `v2_regression` | `llm-v2-regression` (`llm-silent-200` may also fire) |
| `rate_limit` | `llm-error-burst` |
| `slow_rag` | `llm-latency-p95` |

- [ ] **Step 4:** Open one firing alert's `traces_url` (curl the Explore URL, expect 200) and confirm the TraceQL returns traces via the Tempo API.
- [ ] **Step 5:** Commit: `feat(grafana): provisioned alert rules with noise guards and trace/log links`. Put the fault matrix results in the commit message body.

### Task 11: mcp-grafana

**Files:**
- Create: `.mcp.json`
- Local only: the T3 MCP server registration

**Interfaces:**
- `.mcp.json`:

```json
{"mcpServers": {"grafana": {"command": "docker", "args": ["run", "--rm", "-i", "--network", "host",
  "-e", "GRAFANA_URL=http://localhost:3000", "-e", "GRAFANA_USERNAME=admin",
  "-e", "GRAFANA_PASSWORD=${GRAFANA_PASSWORD:-admin}", "grafana/mcp-grafana:latest", "-t", "stdio"]}}}
```

  Use the image's real flag for stdio transport. Check it with `docker run --rm grafana/mcp-grafana:latest --help` and adjust.

- [ ] **Step 1:** `docker pull grafana/mcp-grafana:latest`.
- [ ] **Step 2: Smoke-test over stdio.** Pipe a JSON-RPC `initialize`, `notifications/initialized` and `tools/list` into the container command, and capture the output. Expected: the tool list includes datasource listing, Prometheus query, Loki query and a Tempo/TraceQL tool. Then call:
  - `list_datasources` (expect prometheus, tempo and loki);
  - a Prometheus instant query for `sum(rate(llm_requests_total[5m]))`;
  - a Loki query for `{service_name="customer-support-demo"}`.

  Each returns data. Save this smoke script as `scripts/mcp_smoke.py` (stdlib only, run with host `python3`) and commit it.
- [ ] **Step 3:** Load the `t3_mcp_server_update` tool via ToolSearch and register server `grafana` with the same command, args and env (password `admin`). Confirm with `t3_mcp_servers_read`.
- [ ] **Step 4: Fault check through MCP.** Set chaos `mcp_retry_loop` and wait until the alert fires. Through `scripts/mcp_smoke.py`'s helper, query the firing alerts or the `mcp_calls_per_request` ratio, and find one TraceQL trace with `mcp.calls>=2`. Reset the chaos.
- [ ] **Step 5:** Commit: `feat: mcp-grafana configuration and smoke test`.

### Task 12: Docs, judging runbook and final verification

**Files:**
- Modify: `README.md`, `docs/demo-guide.md`, `docs/instrumentation.md`, `.env.example`
- Create: `docs/judging-runbook.md`

- [ ] **Step 1: Update the docs.**
  - **README:** what's built (5 deliverables); new env vars (`USD_INR_RATE`, `MOCK_PRICE_MODEL`, `LLM_OBS_CAPTURE_CONTENT`, `TRAFFIC_INTERVAL`, `GRAFANA_ADMIN_PASSWORD`); the traffic service and how to stop it; sampling before/after numbers from Task 8; mcp-grafana setup.
  - **`instrumentation.md`:** the span tree, attribute table, metric table with labels, and PII section (two layers, patterns). Replace the outdated LangChain-only PII text with both.
  - **`demo-guide.md`:** the new walkthrough.
  - **Judging runbook:** per chaos profile, the alert, the dashboard panel, the TraceQL, the LogQL, the mcp-grafana prompt to ask, and the expected root-cause explanation. Use the fault matrix from Task 10.
- [ ] **Step 2: Final verification (live).** Run `-q` (full suite: PASS). Then:
  - TraceQL `{span.llm_obs.question=~".*@.*"}` and `{span.llm_obs.question=~".*[0-9]{10}.*"}` return 0 traces;
  - LogQL `{service_name="customer-support-demo"} |~ "[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\\.[A-Za-z]{2,}|[A-Z]{5}[0-9]{4}[A-Z]|9876543210"` over the last hour returns 0 lines;
  - the connected `/agent` trace exists;
  - exemplars exist;
  - no alert is firing.
- [ ] **Step 3:** Commit: `docs: Track 4 build, runbook and evidence`.
