# Demo Guide

This guide walks through running the LLM Observability Starter Kit locally and exploring telemetry in Grafana.

## 1. Prerequisites

Make sure you have:

- Docker Desktop installed and running.
- Python 3.11 or later.
- `uv` installed.
- The repository cloned locally.

## 2. Configure the environment

From the project root, copy the example environment file:

```bash
cp .env.example .env
```

Review `.env` and configure any required values for your environment.

## 3. Start the stack

Run:

```bash
docker compose up --build -d
```

This starts three containers:

- `otel-lgtm`: Grafana, Prometheus, Tempo, Loki and the OpenTelemetry Collector, with the
  dashboard and alert rules provisioned;
- `demo-app`: the customer-support API on port 8000;
- `traffic`: steady background traffic (about 1 request/s). It never changes fault
  settings. Pause it with `docker compose stop traffic`.

## 4. Open Grafana

Visit http://localhost:3000 (`admin` / `admin`). The home dashboard is
**LLM Support — Overview**:

- **Now**: requests/s, error rate, silent-failure rate, estimated cost per hour (INR).
- **Requests, errors, latency**: RED by route, p50/p95/p99 with exemplars, and the
  pipeline stage that holds the time.
- **Tokens and cost**: tokens/min, estimated USD/INR, and cost per request by prompt version.
- **Answer quality**: outcome mix, silent-failure ratio, grounding, retrieval relevance,
  MCP calls per request, and v1 vs other prompt versions.
- **Traces and logs**: recent kept traces and WARN request logs, each linked to its trace.
- **Sampling savings**: spans and bytes before and after tail sampling, and what each policy kept.
- **Alerts**: the seven rules in folder "LLM Support".

Click an exemplar dot on a latency panel to open that request's trace. From a trace,
"Logs for this span" opens its Loki log.

## 5. Generate extra traffic or a fault

The quickest way is the demo console at http://localhost:8000/console: one button per fault, test requests, and one-click links to the Grafana queries. The commands below do the same by hand.

Background traffic runs on its own. For a burst:

```bash
docker compose exec demo-app uv run --frozen --no-sync python -m demo.traffic --requests 200 --interval 0.1
```

To inject a fault (the judges' tool), use one of `slow_rag`, `poor_retrieval`,
`rate_limit`, `mcp_retry_loop`, `silent_bad` or `v2_regression`:

```bash
curl -X POST localhost:8000/admin/chaos -H 'Content-Type: application/json' -d '{"profile":"silent_bad"}'
curl -X POST localhost:8000/admin/chaos -H 'Content-Type: application/json' -d '{"profile":null}'   # clear
```

The matching alert fires within about 2–3 minutes. See [judging-runbook.md](judging-runbook.md).

## 6. Explore observability data

- **Tempo**: `{span.llm_obs.answer.outcome!="ok"}` finds bad answers;
  `{span.mcp.duplicate_calls>=1}` finds retry loops; `{span.rag.low_relevance=true}` finds
  poor retrieval.
- **Loki**: `{service_name="customer-support-demo"} |= "llm_request_completed" | outcome!="ok"`.
- **Prometheus**: `sum by (route, outcome) (rate(llm_requests_total[5m]))`.

Searching Tempo and Loki for PII returns nothing: emails, phone numbers, PAN and
Aadhaar-style IDs are redacted before storage, even though about 10% of background
questions contain them.

## 7. Understand the architecture

The local setup uses the following flow:

1. The demo application generates telemetry.
2. The instrumentation SDK creates OpenTelemetry spans.
3. OTLP sends telemetry to the OpenTelemetry Collector.
4. The Grafana LGTM stack processes and stores the telemetry.
5. Grafana provides the interface for exploring traces, metrics, and logs.

The stack uses `grafana/otel-lgtm`, which provides Grafana, Tempo, Loki, Prometheus, and an OpenTelemetry Collector.

## 8. Grafana MCP integration

`.mcp.json` runs the official `grafana/mcp-grafana` image against
`http://localhost:3000` (admin / admin). MCP clients that read `.mcp.json` pick it up
automatically. To check it by hand:

```bash
python3 scripts/mcp_smoke.py                       # lists the ~90 tools
python3 scripts/mcp_smoke.py list_datasources '{}'
```

An example investigation done only through MCP is in
[mcp-triage-example.md](mcp-triage-example.md).

## 9. Stop the stack

When you finish the demo, stop the containers:

```bash
docker compose down
```

To remove any persistent volumes as well:

```bash
docker compose down -v
```

**Note:** The second command deletes persistent local telemetry data. Use it only when you want a clean reset.
