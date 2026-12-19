# Instrumentation Guide

Add LLM observability to your LangChain applications using the project's instrumentation SDK and OpenTelemetry.

## Prerequisites

- Python 3.11 or later.
- Project dependencies installed using `uv`.
- The local Grafana observability stack running.

From the repository root:

```bash
uv sync
docker compose up --build
```

## Quick Start

### 1. Import the SDK

The SDK is part of this repository. Run your application from the project environment rather than installing a separately published package.

```python
from llm_obs import configure, LlmObsCallbackHandler
```

### 2. Configure the tracer

Call `configure()` once during application startup.

```python
tracer = configure(
    service_name="my-app",
    otlp_endpoint="http://localhost:4317",
)
```

The tracer uses an OpenTelemetry batch span processor to export telemetry through OTLP.

### 3. Attach the callback handler

```python
handler = LlmObsCallbackHandler(
    tracer=tracer,
    route="/chat",
    redact_content=False,
)
```

Pass the handler through LangChain's callback configuration:

```python
answer = chain.invoke(
    {"question": "What is LLM observability?"},
    config={"callbacks": [handler]},
)
```

That's it. Supported LLM calls, chain steps, and tool executions emit OpenTelemetry spans.

---

## What Gets Captured

The SDK records available information about application execution, including:

| Attribute                    | Description                                     |
| ---------------------------- | ----------------------------------------------- |
| `gen_ai.system`              | Detected model provider                         |
| `gen_ai.request.model`       | Model name                                      |
| `gen_ai.usage.input_tokens`  | Input token count                               |
| `gen_ai.usage.output_tokens` | Output token count                              |
| `llm_obs.cost_usd`           | Estimated cost in USD when pricing is available |
| `llm_obs.latency_ms`         | LLM call latency                                |
| `llm_obs.route`              | Application route or logical endpoint           |
| `llm_obs.prompt`             | Prompt content, subject to redaction            |
| `llm_obs.completion`         | Completion content, subject to redaction        |
| `llm_obs.retrieved_context`  | Retrieved context when available                |

Actual attributes depend on the provider and information exposed by the application.

Chain steps can appear as parent spans, with LLM calls and tool executions represented as child spans.

---

## Configuration

You can configure the tracer and callback handler as follows:

```python
tracer = configure(
    service_name="my-app",
    otlp_endpoint="http://localhost:4317",
)

handler = LlmObsCallbackHandler(
    tracer=tracer,
    route="/api/chat",
    redact_content=True,
)
```

The `service_name` identifies your application in telemetry.

The `otlp_endpoint` specifies the OpenTelemetry Collector endpoint.

The `route` parameter provides a logical label for grouping application operations.

---

## PII and Content Redaction

PII is removed in two places, using the same patterns, before anything reaches Tempo or Loki.

**1. In the application (`llm_obs.redact`).** Everything the SDK and the demo record goes
through `redact()` / `safe_attrs()` first: span attributes, log bodies and log fields,
exception messages and stack traces (`record_exception_redacted()`), and the
LangChain handler's prompts, completions, tool input/output and retrieved context,
even with `redact_content=False`.

| Replaced with | Matches |
|---|---|
| `[REDACTED_EMAIL]` | email addresses |
| `[REDACTED_PAN]` | Indian PAN (`ABCDE1234F`) |
| `[REDACTED_ID]` | 12-digit IDs such as Aadhaar (`1234 5678 9012`) |
| `[REDACTED_PHONE]` | `+91-9876543210`, `98765 43210`, `+1-202-555-0147`, `(202) 555-0147`, 10-digit numbers |

The demo never records the request body's `email`, `phone`, `pan`, `user_id` or
`session_id`. The question is recorded only scrubbed and cut to 200 characters. Prompt
and completion text are recorded only when `LLM_OBS_CAPTURE_CONTENT=true`, and are
scrubbed even then. The question is also scrubbed before the prompt is built, so a
model provider never receives raw PII.

**2. In the collector (`transform/redact`).** As a backstop, the collector applies the
same regexes to every span, resource, span-event and log attribute, and to log bodies,
before tail sampling and export. `sdk/tests/test_collector_config.py` fails if the
collector's patterns ever differ from the SDK's.

---

## Demo App Instrumentation (Track 4)

The demo (`demo/demo/server.py`, `observe.py`, `quality.py`) is instrumented by hand
with the OpenTelemetry SDK. `llm_obs.configure()` sets up OTLP export for traces,
metrics and logs.

### One connected trace per request

```text
POST /agent                                  FastAPI server span
└─ customer_support.agent                    handler: quality attributes (below)
   ├─ rag.retrieve                           rag.top_score, rag.document_ids, rag.low_relevance
   ├─ mcp.tool lookup_pricing   (CLIENT)     injects W3C traceparent, mcp.call.fingerprint
   │  └─ POST /mcp/tools/lookup_pricing      MCP server span, parented via traceparent
   │     └─ mcp.tool.execute lookup_pricing  mcp.tool.result.found
   ├─ prompt.build                           prompt.version, prompt.length_chars
   └─ chat mock                 (CLIENT)     gen_ai.* tokens, ttft, estimated cost
```

`/ask` and `/rag` have the same shape without the MCP call. `/agent` calls the tool
*before* the model and puts the tool result in the prompt.

### Quality attributes on the handler span

The app judges every answer from its content, never from which fault is switched on:

| Attribute | Meaning |
|---|---|
| `llm_obs.answer.outcome` | `ok`, `empty`, `unanswered` (a deflection such as "could not find" or "contact support"), `ungrounded` (grounding < 0.6), `off_topic` (shares no content with the question) or `error` (HTTP ≥ 400) |
| `llm_obs.answer.grounding` | share of the answer's content words and numbers found in the retrieved documents and tool result |
| `rag.top_score`, `rag.low_relevance` | lexical relevance of the best returned document (low means below 0.05) |
| `mcp.calls`, `mcp.duplicate_calls` | tool calls in this request, and how many repeated an earlier identical call (same tool and arguments) |
| `llm_obs.cost_usd`, `llm_obs.cost_micro_usd` | estimated cost of the request |
| `prompt.version` | `v1`, `v2` or `other` (user input is clamped) |
| `llm_obs.question` | the question, scrubbed and cut to 200 characters |

### Metrics (Prometheus names)

Labels are limited to bounded values only: `route`, `prompt_version` (v1, v2, other),
`model`, `status_class`, `outcome`, `tool`, `token_type`, `stage`. There are never
labels for user, session, prompt, answer or trace ID. Histograms carry exemplars that
link to traces.

| Metric | Labels |
|---|---|
| `llm_requests_total` | route, prompt_version, status_class, outcome |
| `llm_request_duration_seconds` | route, prompt_version, status_class |
| `llm_stage_duration_seconds` | route, stage (retrieve, prompt, mcp, inference) |
| `llm_ttft_seconds` | route, prompt_version, model |
| `llm_tokens_total` | route, prompt_version, model, token_type |
| `llm_cost_usd_total`, `llm_cost_inr_total` | route, prompt_version, model |
| `llm_answer_grounding` | route, prompt_version |
| `rag_retrieval_top_score`, `rag_retrieval_low_relevance_total` | route |
| `mcp_tool_calls_total` | tool, status_class |
| `mcp_calls_per_request`, `mcp_duplicate_calls_total` | tool |

Cost is estimated: mock tokens are priced as `MOCK_PRICE_MODEL` (default
`gpt-4o-mini`), and INR = USD × `USD_INR_RATE` (default 85).

### Logs

One `llm_request_completed` log per request goes to Loki: INFO when the outcome is
`ok`, WARN otherwise. Its fields (outcome, grounding, tokens, cost, MCP calls, scrubbed
question, ...) are Loki structured metadata, and it carries `trace_id` / `span_id`.
Grafana links a log to its trace, and a trace to its logs.

---

## Span Export Architecture

The telemetry export flow is:

```text
Your LangChain application
        |
        v
LlmObsCallbackHandler
        |
        v
OpenTelemetry TracerProvider
        |
        v
BatchSpanProcessor
        |
        v
OTLP Export
        |
        v
Grafana OTel LGTM Collector
        |
        v
Tempo / Prometheus / Loki
        |
        v
Grafana
```

The SDK uses a batch span processor so spans are exported asynchronously rather than requiring a synchronous export for every operation.

The tracer also registers shutdown cleanup to flush pending spans and shut down the provider when the application exits.

---

## Pricing and Token Usage

The SDK extracts token usage from supported LangChain response metadata, including:

- `llm_output` usage information.
- `AIMessage.usage_metadata`.

It calculates estimated model costs using the built-in pricing table in:

```text
sdk/llm_obs/pricing.py
```

Supported pricing entries include models from OpenAI, Anthropic, and Google.

Mock, demo, and Ollama models use a zero-cost fallback in the SDK. The demo app prices its
mock tokens as `MOCK_PRICE_MODEL` (default `gpt-4o-mini`) so cost dashboards show realistic,
clearly estimated numbers.

For models without a matching pricing entry, cost is unavailable rather than being guessed.

To add or update model pricing, modify the SDK pricing table and its associated tests.

---

## Running the Demo

Start the local stack:

```bash
docker compose up --build
```

Generate mixed offline traffic (no API key required when `LLM_MODE=mock`):

```bash
uv run python demo/demo/traffic.py --requests 100 --interval 0.2
```

Or hit `/ask`, `/rag`, and `/agent` directly via Swagger UI at **http://localhost:8000/docs**.

Then open Grafana:

http://localhost:3000

---

## Grafana MCP Integration

`.mcp.json` registers the official `grafana/mcp-grafana` image (stdio) against
`http://localhost:3000` with the Grafana admin login (`GRAFANA_USERNAME` /
`GRAFANA_PASSWORD`, default `admin` / `admin`). Any MCP client that reads `.mcp.json`
(e.g. Claude Code) picks it up. To check it without an AI client:

```bash
python3 scripts/mcp_smoke.py                                  # list tools
python3 scripts/mcp_smoke.py list_datasources '{}'
python3 scripts/mcp_smoke.py query_prometheus \
  '{"datasourceUid":"prometheus","expr":"sum(rate(llm_requests_total[5m]))","queryType":"instant"}'
```

See [judging-runbook.md](judging-runbook.md) for using it during an incident.

---

## Further Reading

- [Project README](../README.md)
- [Demo Guide](demo-guide.md)
- [Problem Statement](../PROBLEM_STATEMENT.md)
