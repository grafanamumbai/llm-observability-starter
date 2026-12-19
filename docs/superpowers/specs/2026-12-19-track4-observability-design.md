# Track 4 Observability — Design

Date: 2026-12-19 · Status: draft for approval

## Revision 2: robust detection (owner direction, 2026-12-19)

The owner's direction: the starter kit's gaps are part of the challenge. Don't take
them at face value; detect faults from how the app behaves. Everything is inside the
app. **Where this section conflicts with the sections below, this section wins.**

**R1. Detection never reads the fault switch.**
- `llm_obs.chaos_profile` is removed from spans, logs, sampling and alerts.
- A judge's "mystery fault" might not be one of the six profiles. Alerts and sampling
  must catch it by its effects, not by its name.
- `POST /admin/chaos` traces stay, as an audit trail an investigator can find.

**R2. Answer quality comes from the content, not from fixed strings.**
- Every answer gets a **grounding score**: the share of its content words and
  numbers that appear in the context it was given (the retrieved documents plus the
  MCP tool result).
- The outcome is one of:
  - `error`: status ≥ 400;
  - `empty`: blank;
  - `unanswered`: a deflection or refusal phrase, such as "could not find", "unable
    to", "contact support" or "I don't know";
  - `ungrounded`: grounding below a measured threshold;
  - `ok`.
- This catches a confident, off-topic or made-up answer. It no longer relies on
  matching the mock's canned v2 text.
- The grounding score is also a span attribute and a histogram, so drift is visible
  before it crosses a threshold.

**R3. Slowness is located to a stage.**
- A per-stage histogram `llm_stage_duration_seconds{route, stage}`, with stage ∈
  {retrieve, prompt, mcp, inference}.
- A "pipeline stage slow" alert labels the stage, so `slow_rag` (or any other slow
  step) names its root cause in the metric itself.

**R4. Retry loops are detected as repeated identical calls.**
- Each MCP call gets a fingerprint: a hash of the tool plus the sorted payload. Neither
  is a metric label.
- A request records `mcp.calls` and `mcp.duplicate_calls`.
- The loop alert fires on either of these:
  - a high average of calls per request;
  - any duplicate calls.

  Sampling keeps every trace with duplicates.

**R5. Prompt regressions are compared against v1, for any non-v1 version.**
- The regression rule compares every non-v1 version (`v2` or `other`) against v1, on:
  - cost per request;
  - tokens per request;
  - non-ok ratio;
  - p95 latency.
- The v1 baseline comes from the same window when v1 traffic is present, and from an
  hour earlier otherwise.
- Sampling keeps every non-v1 trace.

**R6. Wider PII coverage.**
- Patterns also cover:
  - phones written with spaces or brackets (`98765 43210`, `+91 98765 43210`,
    `(202) 555-0147`);
  - 12-digit Aadhaar-style IDs, replaced with `[REDACTED_ID]`.
- The SDK's LangChain handler scrubs prompts, completions and tool input/output before
  recording them.
- Validation-error and exception paths are tested to leak no PII.
- The regexes contain no lookarounds, so the collector (Go RE2) uses exactly the same patterns.

**R7. Sampling savings are shown in spans and bytes.**
- The collector's self-telemetry runs at `level: detailed`, which reports request sizes.
- The before/after evidence reports both spans and bytes.

**R8. Trace ↔ log correlation is proven both ways.**
- Loki → Tempo via the derived field.
- Tempo → Loki via the trace-to-logs link.

## Intent

Build every mandatory Track 4 deliverable (`PROBLEM_STATEMENT.md`) into this repo and
run it on the owner's VM, so judges can watch it live. At judging, someone triggers a
fault (the app's `/admin/chaos` profiles or similar). The owner must detect it, drill
down through Grafana and an AI assistant using mcp-grafana, and explain the root cause
from live traces, logs and metrics.

Success means a fresh `docker compose up --build` on this repo brings up all of these:
- instrumented code;
- PII redaction;
- tail sampling;
- dashboards and alerts;
- steady background traffic.

Each one must be proven against live data, not only configured.

## Goals

1. **One connected trace** per `/rag` and `/agent` request in Tempo, matching the
   problem statement's waterfall:
   `HTTP server → retrieval → prompt build → MCP tool call (HTTP, W3C traceparent) → MCP tool server → LLM inference (gen_ai.*)`.
   `/ask` and `/rag` show `retrieval → prompt → inference`.
2. **Zero raw PII** (emails, phone numbers, Indian PAN) in Tempo or Loki. Judges will
   grep both. This covers PII inside the free-text question, the request body fields
   `email`/`phone`/`pan`, and MCP tool payloads (`create_ticket` echoes
   `customer_email`). The prompt given to the model is also built from scrubbed text,
   so a future real provider never receives raw PII.
3. **Prometheus metrics** with bounded labels and exemplars:
   - RED (rate, errors, duration);
   - TTFT;
   - p95/p99 latency;
   - input/output tokens;
   - estimated USD and INR cost;
   - every metric split by `prompt_version`.
4. **Quality-aware tail sampling** in `docker/otel-lgtm/otelcol-config.yaml`, with a
   visible before/after span saving.
5. **Grafana Unified Alerting rules**, with noise guards and links to Tempo and Loki, for:
   - silent HTTP 200 failures;
   - poor retrieval;
   - MCP retry loops;
   - v2 prompt regressions;
   - 429 / error bursts;
   - p95 latency.
6. **mcp-grafana** connected to the local Grafana and registered for T3 Code's agents,
   so an assistant can query Prometheus, Loki and Tempo.

## Non-goals

- **No real LLM provider.** The owner's decision: mock only, as the starter kit
  intends. A real provider is added later, when needed. The inference code keeps its
  existing `LLM_MODE` switch (mock/ollama/openai) untouched apart from instrumentation,
  so adding one later is a contained change.
- **The chaos behaviours stay as they are.** They are the faults the judges trigger;
  this work only observes them.
- **No external notification channel** (email, Slack, PagerDuty). Alerts are visible in Grafana.
- **No Caddy or domain exposure.** Access is over the raw IPv4 address.
- **No LangChain usage.** The existing `LlmObsCallbackHandler` stays as it is.

## Anti-goals (failure even if it "works")

- Any raw email, phone or PAN found in Tempo or Loki.
- A metric labelled with `user_id`, `session_id`, prompt or answer text, `trace_id`, or
  any other unbounded value. `prompt_version` is user-supplied, so it is clamped to
  `v1`, `v2`, else `other`.
- Alerts that page on low traffic, or that fire constantly on normal background traffic.
- Breaking the existing test suite or CI (`uv run pytest`).

## Constraints and environment

**The stack.** `grafana/otel-lgtm:latest` provides:
- Grafana 13;
- Prometheus with `--enable-feature=exemplar-storage` and the OTLP receiver;
- Tempo and Loki;
- otelcol-contrib 0.167, with `tail_sampling`, `transform`, `redaction`, `filter` and
  `attributes`.

The image is already local. Only the `mcp-grafana` image is new.

**The pipeline.** The collector config is mounted from
`docker/otel-lgtm/otelcol-config.yaml`. It exports to Tempo (4418), Prometheus
(`/api/v1/otlp`) and Loki (`/otlp`).

**Tracing that already exists.** FastAPI 0.168 emits native server spans (`POST /ask`,
plus `fastapi.*` children) through the global tracer provider that
`llm_obs.configure()` sets. New spans nest under them.

**The running deployment.** These files live outside the repo, in
`/root/llm-obs-local/`:
- `override.yml` sets:
  - Grafana on `0.0.0.0:3000`, with anonymous Viewer access and the admin login
    `admin/admin` (owner's decision);
  - OTLP published only on `127.0.0.1:14317/14318`;
  - `restart: unless-stopped`.
- `.env` holds the Grafana admin password, which mcp-grafana also uses. Secrets never go in git.

The repo's own `docker-compose.yml` stays judge-friendly: standard ports and
`admin/admin` defaults.

**Python.** 3.11, as a uv workspace (`sdk`, `demo`). The ruff/mypy settings in
`pyproject.toml` apply.

**Git.**
- Commit freely on the current branch.
- Push to `develop` on `origin` (the owner's fork) only when the owner says so.
- No PRs. Never push to the upstream starter repo.

## Approaches considered

| Area | Chosen | Rejected and why |
|---|---|---|
| Span instrumentation | Hand-written OTel spans via helpers in `sdk/llm_obs`, `gen_ai.*` semconv | OpenLLMetry/OpenLIT: they patch provider SDKs, but the app uses raw `httpx` / mock, so they would capture nothing |
| Metrics | OTel metrics SDK, OTLP push → collector → Prometheus OTLP receiver; histograms carry exemplars from the active span | `prometheus_client` `/metrics` + scrape: a second pipeline, and exemplars need extra wiring |
| PII | Two layers: an app-side scrubber on everything recorded (and on the prompt), plus a collector `transform` backstop on traces and logs | Collector-only: one missed pattern leaks raw PII into storage |
| Quality signals | The app computes per-request quality attributes; the tail sampler, metrics and alerts read them | Inferring quality inside the collector: it cannot see answer text |
| Grafana content | Dashboards and alert rules provisioned from files mounted into the container | Built in the UI: lost when the container is recreated |
| LLM | Mock only (owner's decision) | A real Cloudflare model on `/agent`: dropped because of the free-tier quota at this traffic volume |
| Traffic | An always-on `traffic` compose service at a low steady rate (owner chose mock; continuous traffic is now free) | Manual runs only: the dashboards are empty and alerts can't fire if someone forgets |

## Design

### 1. App changes

**Order of `/agent`.** The steps become:
1. retrieve;
2. build the prompt;
3. call the MCP tool;
4. run inference.

The tool result (a short, scrubbed summary such as policy title, price or ticket ID) is
appended to the prompt as context. This matches the problem statement's waterfall.
Today's code infers first and ignores the tool result.

**Response shape.** The response fields stay the same: `answer`, `tokens`, `ttft_ms`,
`model`, `tool_name`, `tool_result`, `mcp_calls` and `prompt_version`. Chaos-profile
behaviour is unchanged.

**Pricing.** Mock is priced as `gpt-4o-mini` ($0.15/M input, $0.60/M output) in
`sdk/llm_obs/pricing.py`, and labelled *estimated*. This makes the v2 cost regression
(3× tokens) visible. The mock reports input and output tokens separately:
- input: prompt words / 2;
- output: answer words;
- v2: both ×3.

The existing combined `tokens` response field stays.

**INR.** INR = USD × `USD_INR_RATE`, an env var defaulting to 85.0.

### 2. Tracing (single connected trace)

Spans, all children of the FastAPI server span:

| Span | Kind | Key attributes |
|---|---|---|
| `customer_support.{route}` (handler) | INTERNAL | the quality attributes below |
| `rag.retrieve` | INTERNAL | `rag.documents.count`, `rag.top_score`, `rag.document_ids`, `rag.low_relevance` |
| `prompt.build` | INTERNAL | `prompt.version` (clamped), `prompt.length_chars` |
| `mcp.tool {name}` | CLIENT | `mcp.tool.name`, `mcp.attempt`, `http.request.method`, `url.path`, `http.response.status_code`; injects `traceparent` |
| MCP server side | SERVER (+ INTERNAL `mcp.tool.execute {name}`) | FastAPI native span for `POST /mcp/tools/{name}`, parented through the extracted `traceparent`; `mcp.tool.result.found` |
| `chat {model}` | CLIENT | `gen_ai.operation.name=chat`, `gen_ai.system`, `gen_ai.request.model`, `gen_ai.response.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `llm_obs.ttft_ms`, `llm_obs.cost_usd`, `llm_obs.cost_inr` |

**Quality attributes** on the handler span, for the sampler and for search:
- `llm_obs.route`, `prompt.version`;
- `llm_obs.answer.outcome`, one of:
  - `ok`;
  - `empty`: a blank answer;
  - `ungrounded`: "could not find …" answers, or no documents retrieved;
  - `generic`: the canned v2-regression answer;
- `rag.top_score`, `rag.low_relevance`;
- `mcp.calls`;
- `llm_obs.cost_usd`;
- `llm_obs.chaos_profile`: the active profile (a bounded enum), so a judge's fault is
  directly searchable in Tempo.

**Propagation.**
- **Outbound:** `execute_mcp_tool` calls `opentelemetry.propagate.inject(headers)` inside
  the `mcp.tool` span.
- **Inbound:** the builder verifies that FastAPI's native tracing extracts `traceparent`.
  If it does not, the MCP router extracts the context explicitly and starts its SERVER
  span with it.
- **Acceptance check:** one Tempo trace ID contains the full chain. Under
  `mcp_retry_loop`, it shows three `mcp.tool` siblings.

**Collector filter.** The collector `filter` processor drops `/health`, `/docs` and
`/openapi.json` spans. `/admin/chaos` traces are kept: they show who flipped a fault, and when.

### 3. PII redaction

**App layer.** `sdk/llm_obs/redact.py` is a pure function with unit tests.
- **Patterns:**
  - email;
  - phone: international `+CC` with separators, and 10-digit Indian mobile numbers;
  - PAN: `[A-Z]{5}[0-9]{4}[A-Z]`.
- **Replacements:** `[REDACTED_EMAIL]`, `[REDACTED_PHONE]` and `[REDACTED_PAN]`.
- **Where it runs:** every string attribute and log body the app records goes through
  one `safe_attrs()` helper. The question is scrubbed before retrieval and prompt
  construction.
- **Never recorded:** the request body's `email`, `phone`, `pan`, `user_id` and
  `session_id`.
- **The question:** recorded scrubbed and truncated, as `llm_obs.question` (at most 200
  characters).
- **Prompt and completion text:** not recorded by default (`LLM_OBS_CAPTURE_CONTENT=false`).
  When enabled, they are scrubbed first.

**Collector backstop.** Before `batch`, a `transform` processor runs
`replace_all_patterns` with the same three patterns. It applies to:
- in the traces pipeline: span attributes, resource attributes and span event attributes;
- in the logs pipeline: log body and log attributes.

**Live proof.**
1. Send traffic containing PII. The background generator includes PII in the question
   text for some requests.
2. Query Loki with the regexes, and Tempo with TraceQL regex matches on the
   question, tool and URL attributes.
3. Expect zero hits.

Unit tests and an in-memory exporter test assert the same.

### 4. Logs

**Export.** The OTel logs SDK sends logs through the collector's OTLP gRPC receiver to Loki.

**What gets logged.** One structured `llm_request_completed` log per request: INFO, or
WARN when the outcome is not `ok` or the status is ≥ 400. Fields:
- route, prompt_version, outcome, status code, latency;
- tokens, cost, top score, MCP calls, chaos profile;
- the scrubbed question.

MCP tool calls also log.

**Trace links.** Trace and span IDs come from the active context. The builder verifies
that the Loki → Tempo derived field in the provisioned datasources matches what the
OTLP → Loki path produces, and fixes it if it doesn't.

### 5. Metrics (bounded cardinality, exemplars)

**Provider.** The OTel metrics provider is configured in `sdk/llm_obs`: an OTLP
exporter and a 10 s periodic reader. Names are as they appear in Prometheus.

| Metric | Type | Labels |
|---|---|---|
| `llm_requests_total` | counter | route, prompt_version, status_class, outcome |
| `llm_request_duration_seconds` | histogram | route, prompt_version, status_class |
| `llm_ttft_seconds` | histogram | route, prompt_version, model |
| tokens (`gen_ai_client_token_usage` or `llm_tokens_total`) | histogram or counter | route, prompt_version, model, token_type |
| `llm_cost_usd_total`, `llm_cost_inr_total` | counter | route, prompt_version, model |
| `rag_retrieval_top_score` | histogram (0–1) | route |
| `rag_retrieval_low_relevance_total` | counter | route |
| `mcp_tool_calls_total` | counter | tool, status_class |
| `mcp_calls_per_request` | histogram (1, 2, 3, 5) | tool |

**Allowed label values:**
- route: /ask, /rag, /agent;
- prompt_version: v1, v2, other;
- model: mock, other;
- outcome: ok, empty, ungrounded, generic, error;
- tool: the 3 tools.

That's well under 1,000 series.

**Exemplars.** Histograms recorded inside an active span get exemplars. The builder
verifies the full path:
1. the SDK version supports exemplars;
2. OTLP carries them through the collector;
3. Prometheus stores them;
4. a Grafana panel shows them and links to Tempo.

**Known trade-off.** Tail sampling drops about 90% of healthy traces, so some exemplars
on healthy points link to traces that weren't kept. Every slow, errored and low-quality
trace is kept, so the outlier exemplars resolve. A dashboard note says so.

### 6. Tail sampling

**Pipeline order** (traces): `filter` → `transform/redact` → `tail_sampling` → `batch`.
`tail_sampling` uses `decision_wait: 10s`.

**Keep the trace if any of these match:**
- status ERROR;
- latency > 2000 ms;
- `http.response.status_code` ≥ 400 (catches 429s);
- `llm_obs.answer.outcome` ∈ {empty, ungrounded, generic};
- `rag.low_relevance` = true;
- `mcp.calls` ≥ 2;
- `llm_obs.cost_usd` ≥ the p95 of normal traffic (measured during the build);
- `llm_obs.chaos_profile` present;
- probabilistic 10% (the healthy baseline).

**Proof of savings.**
- **Collector self-metrics** (already scraped):
  - `otelcol_processor_tail_sampling_count_traces_sampled` by policy and decision;
  - accepted vs. sent spans.
- **Dashboard:** a "Sampling savings" row shows spans in vs. out, the % dropped, and
  kept traces by policy.
- **Before/after numbers:** captured with the same traffic, with sampling on and
  bypassed, and recorded in the docs.

### 7. Background traffic

A `traffic` compose service reuses the demo-app image and runs an extended
`demo/demo/traffic.py`:
- `--forever` mode;
- default about 1 request/second across `/ask`, `/rag` and `/agent`;
- normal v1 traffic only, no random chaos, so a fault only ever comes from the judges
  or the owner;
- about 10% of questions contain PII, to prove redaction continuously.

The existing CLI flags and one-shot behaviour stay. Its rate is set by an env var. The
owner can stop it with `docker compose stop traffic`.

### 8. Dashboards (provisioned)

**Files.**
- Dashboard JSON goes in `dashboards/json/`.
- A provider file in `dashboards/provisioning/dashboards/` is mounted as a single file
  next to the image's own provider.

**"LLM Support — Overview"** is set as the home dashboard. It has these sections:
- **RED:** rate and errors by route and status class; p50/p95/p99 latency. Exemplars on.
- **LLM:** TTFT p95; input/output tokens per request; cost per minute in USD and INR;
  cost per request.
- **Quality:**
  - outcome mix by route;
  - silent-failure ratio;
  - retrieval top-score distribution and low-relevance rate;
  - MCP calls per request.
- **v1 vs v2:** cost, tokens, latency and quality side by side.
- **Traces and logs:** a TraceQL table of recent kept traces, and a Loki panel of WARN
  request logs with trace links.
- **Sampling savings:** as in section 6.
- **Alert list.**

The temporary "LLM Demo - Test Dashboard" created during setup is deleted.

### 9. Alerts (Grafana Unified Alerting, provisioned)

**Files.** `dashboards/provisioning/alerting/*.yaml`, mounted into the container.

**Common settings for every rule:**
- folder "LLM Support", one rule group evaluated every 1 m;
- 2-minute query windows and `for: 1m`, so detection takes about 3–4 minutes;
- a minimum-volume noise guard;
- `noDataState: OK`;
- labels `severity` and `route`;
- annotations: `summary`, `description`, `dashboard_uid`/`panel_id`, and Explore links
  pre-filled with the matching TraceQL and LogQL queries.

| Rule | Condition (2 m window) | Noise guard |
|---|---|---|
| Silent 200 failures | share of 2xx with outcome ∈ {empty, ungrounded, generic} > 10% | ≥ 20 requests |
| Poor retrieval | low-relevance retrievals / retrievals > 20% | ≥ 20 retrievals |
| MCP retry loop | avg `mcp_calls_per_request` > 1.5 | ≥ 5 agent requests |
| v2 prompt regression | v2 share of requests > 50% AND (v2 non-ok ratio > 20% OR v2 cost/request > 1.5× v1 cost/request `offset 1h`) | ≥ 10 v2 requests |
| Error / 429 burst | 4xx+5xx share > 5% | ≥ 20 requests |
| Latency | p95 > 2 s on any route | ≥ 20 requests |

**Notifications.** They go to Grafana's default contact point, so nothing is sent
outside. Rule thresholds are checked against live background traffic: no rule may fire
without a fault.

### 10. mcp-grafana

**Install and auth.** As the problem statement specifies: pull the official
`grafana/mcp-grafana` image and connect it to `http://localhost:3000` with the Grafana
admin user (basic auth, `GRAFANA_USERNAME` / `GRAFANA_PASSWORD`).
- In the repo, the defaults are `admin` / `admin`, matching the requirement.
- On this VM, the login is also `admin/admin` (owner's decision).

**Registration.**
- Register it for T3 Code's agents through the T3 MCP server tool, as a stdio server:
  `docker run --rm -i --network host -e GRAFANA_URL=http://localhost:3000 -e GRAFANA_USERNAME=admin -e GRAFANA_PASSWORD=… grafana/mcp-grafana -t stdio`.
- Add `.mcp.json` to the repo with env-var expansion (`${GRAFANA_PASSWORD:-admin}`).
  No secrets go in git.

**Verification.**
1. Through the MCP tools, list datasources and run a PromQL query, a LogQL query and a
   TraceQL search.
2. Trigger a chaos profile and diagnose it end to end through MCP.

### 11. Docs and evidence

- **Docs to update:** `README.md`, `docs/demo-guide.md`, `docs/instrumentation.md` and
  `.env.example`. They cover what was built, how to run it, the env vars, the
  mcp-grafana setup, and the sampling before/after numbers.
- **Judging runbook:** for each chaos profile, which alert fires, which panel shows it,
  and which TraceQL/LogQL query finds it.

## Testing

**Unit tests (pytest, run in CI):**
- the scrubber, including Indian phone formats and a PAN inside a sentence;
- `prompt_version` clamping;
- outcome classification;
- pricing, including mock and USD→INR.

**Integration tests (pytest, with in-memory span and metric exporters):**
- `/rag` and `/agent` produce the expected span tree under one trace ID, with the MCP
  server span parented through `traceparent`;
- no raw PII appears on any span;
- metric labels stay within the allowed enums;
- `/agent` calls the tool before inference.

**Live verification** (script or checklist, against the running stack):
- a connected trace exists;
- zero PII hits in Loki and Tempo;
- exemplars are present;
- the sampling counters are moving;
- each chaos profile fires its alert;
- no alert fires on background traffic alone.

The existing tests must keep passing, adjusted only where the `/agent` order change
requires it.

## Left to the builder

- Bucket boundaries, the cost threshold for sampling, and dashboard layout.
- Token metric form: semconv histogram or a plain counter.
- The exact OTTL, and the Explore-URL encoding in alert annotations.

## Calls made by Claude (not explicitly decided by the owner)

- Reordering `/agent` so the MCP tool runs before inference and its result is fed into
  the prompt.
- Scrubbing the question before it is used to build the prompt.
- An always-on background traffic service at about 1 rps, with about 10% of questions
  containing PII and no random chaos.
- Mock priced as `gpt-4o-mini`; `USD_INR_RATE` default 85.
- The alert thresholds, 2 m windows, `for: 1m` and the noise guards above; the v2 rule
  keys on v2's own quality and cost against v1's cost an hour earlier.
- A 10% healthy sample rate; no external alert notifications.
- Prompt and completion text not captured by default.
