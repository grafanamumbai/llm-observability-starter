# LLM Observability Starter Kit

A lightweight, self-hosted observability starter kit for LLM applications. Monitor traces, model usage, latency, errors, and AI workflows locally using OpenTelemetry and Grafana.

The project helps developers understand what happens inside their AI applications, troubleshoot issues, and explore LLM observability without depending on external monitoring platforms.

## What This Build Adds (Track 4)

| Deliverable | Where |
|---|---|
| **One connected trace** per request: API → retrieval → prompt → MCP tool (W3C `traceparent`) → LLM (`gen_ai.*`) | `demo/demo/server.py`, `observe.py`; [instrumentation guide](docs/instrumentation.md#demo-app-instrumentation-track-4) |
| **PII redaction** (email, phone, PAN, Aadhaar-style IDs) in the app *and* in the collector, before Tempo and Loki | `sdk/llm_obs/redact.py`, `docker/otel-lgtm/otelcol-config.yaml` |
| **Bounded metrics with exemplars**: RED, p50/p95/p99, TTFT, tokens, estimated USD/INR cost, per `prompt_version` | `demo/demo/observe.py` |
| **Quality-aware tail sampling**: keeps 100% of errored, slow, costly, low-quality, looping and non-v1 traces; 10% of healthy ones (−93% spans, −93% bytes) | `docker/otel-lgtm/otelcol-config.yaml`, [evidence](docs/sampling-evidence.md) |
| **Silent-failure and drift detection**: answers judged from content (grounding, relevance, deflection); retrieval relevance; repeated identical MCP calls; per-stage latency; any non-v1 prompt vs v1 | `demo/demo/quality.py` |
| **Dashboard and 7 Grafana alert rules** with noise guards and links to traces and logs (provisioned) | `dashboards/` |
| **mcp-grafana** for AI-assisted triage | `.mcp.json`, `scripts/mcp_smoke.py`, [runbook](docs/judging-runbook.md) |

Faults are detected from what the app *does*, never by reading the chaos switch, so a
fault nobody has seen before is caught by its symptoms.

## The Problem

Teams building AI applications often lack visibility into their systems:

- **Limited visibility:** It is difficult to understand what happens inside LLM calls, chains, and tool executions.
- **Debugging challenges:** Slow responses, failed requests, and unexpected model behavior are difficult to investigate.
- **Usage and cost tracking:** Developers need visibility into token usage and estimated model costs.
- **Lack of centralized monitoring:** Teams need a shared place to inspect traces, metrics, and logs.
- **Vendor dependency:** Teams may prefer to keep their observability data within their own infrastructure.

## Architecture

The starter kit uses OpenTelemetry and the lightweight `grafana/otel-lgtm` stack.

```mermaid
flowchart LR
    A["FastAPI Support AI<br/>/ask · /rag · /agent · MCP"] --> B["OpenTelemetry + llm_obs SDK"]
    B --> C["OTLP<br/>4317 / 4318"]
    C --> D["Grafana OTel LGTM"]
    D --> E["Grafana<br/>Dashboards and Exploration"]
    F["Developers"] --> E
```

The `grafana/otel-lgtm` container provides a local observability stack with Grafana, Tempo, Loki, Prometheus, and an OpenTelemetry Collector.

## Quick Start

### Prerequisites

- Docker Desktop
- Python 3.11+
- Git

### 1. Clone the repository

```bash
git clone https://github.com/grafanamumbai/llm-observability-starter.git
cd llm-observability-starter
```

### 2. Configure environment variables (optional)

`LLM_MODE=mock` is enabled by default so no OpenAI API key is required. Optionally copy `.env.example`:

```bash
cp .env.example .env
```

### 3. Start the stack

```bash
docker compose up --build -d
```

*(If local Docker hits a TLS proxy during build, run `DOCKER_BUILDKIT=0 docker compose build`.)*

This starts the `grafana/otel-lgtm` stack (with the dashboard and alerts provisioned),
the offline `demo-app` (`http://localhost:8000`), and a `traffic` container that sends
about 1 request/s so dashboards and alerts always have data. Pause it with
`docker compose stop traffic`.

### 4. Explore Grafana

Open Grafana at **http://localhost:3000** (`admin` / `admin`). The home dashboard is
**LLM Support — Overview**. Swagger API docs are at **http://localhost:8000/docs**.

Inject a fault and watch it get detected:

```bash
curl -X POST localhost:8000/admin/chaos -H 'Content-Type: application/json' -d '{"profile":"mcp_retry_loop"}'
```

**Demo console:** http://localhost:8000/console has fault buttons, test requests and one-click Grafana queries.

For a walkthrough, see [docs/demo-guide.md](docs/demo-guide.md). For triaging any fault,
see [docs/judging-runbook.md](docs/judging-runbook.md).

## Instrumentation

The SDK provides a callback handler for instrumenting LangChain applications.

Example:

```python
from llm_obs import configure, LlmObsCallbackHandler

tracer = configure(
    service_name="my-app",
    otlp_endpoint="http://localhost:4317",
)

handler = LlmObsCallbackHandler(
    tracer=tracer,
    route="/chat",
)

answer = chain.invoke(
    {"question": "What is LLM observability?"},
    config={"callbacks": [handler]},
)
```

The handler captures telemetry from supported LLM, chain, and tool execution events.

See [docs/instrumentation.md](docs/instrumentation.md) for setup instructions and examples.

## Grafana MCP Setup

This project supports integration with the Grafana MCP server (`mcp-grafana`) so AI assistants and MCP-compatible clients can interact with Grafana.

`.mcp.json` registers the official `grafana/mcp-grafana` image (stdio) against
`http://localhost:3000` with `admin` / `admin` (override with `GRAFANA_USERNAME` /
`GRAFANA_PASSWORD`). MCP clients that read `.mcp.json` pick it up. To check it without
an AI client:

```bash
python3 scripts/mcp_smoke.py                       # list tools
python3 scripts/mcp_smoke.py list_datasources '{}'
```

## Configuration

Environment variables and local configuration are documented in `.env.example`:

| Variable | Default | Purpose |
|---|---|---|
| `LLM_MODE` | `mock` | `mock`, `ollama` or `openai` |
| `MOCK_PRICE_MODEL` | `gpt-4o-mini` | price used to estimate mock-token cost |
| `USD_INR_RATE` | `85.0` | INR conversion for cost metrics |
| `LLM_OBS_CAPTURE_CONTENT` | `false` | record scrubbed prompt and completion text on spans |
| `TRAFFIC_INTERVAL` | `1.0` | seconds between background requests |
| `GRAFANA_ADMIN_PASSWORD` | `admin` | Grafana admin password |
| `GRAFANA_PUBLIC_URL` | `http://localhost:3000` | Grafana root URL (for links) |

Alert links point at `http://localhost:3000`. For another address, regenerate them with
`python3 dashboards/build_alerts.py --base-url http://<host>:3000`.

The OpenTelemetry endpoints exposed by the local stack are:

| Component        | Endpoint                |
| ---------------- | ----------------------- |
| Grafana          | `http://localhost:3000` |
| OTLP gRPC        | `localhost:4317`        |
| OTLP HTTP        | `http://localhost:4318` |
| Demo application | `http://localhost:8000` |

## Project Structure

```text
llm-observability-starter/
│
├── sdk/
│   ├── llm_obs/
│   │   ├── handler.py
│   │   ├── pricing.py
│   │   ├── tracer.py
│   │   ├── logs.py
│   │   ├── redact.py
│   │   └── attributes.py
│   └── tests/
│
├── demo/
│   └── demo/
│       ├── server.py
│       ├── observe.py
│       ├── quality.py
│       ├── mcp_tools.py
│       └── traffic.py
│
├── dashboards/
│   ├── build_dashboard.py      # generates json/llm-support-overview.json
│   ├── build_alerts.py         # generates provisioning/alerting/llm-alerts.yaml
│   ├── json/
│   └── provisioning/
│
├── docs/
│   ├── demo-guide.md
│   ├── instrumentation.md
│   ├── judging-runbook.md
│   └── sampling-evidence.md
│
├── scripts/
│   └── mcp_smoke.py
│
├── docker-compose.yml
├── .env.example
├── PROBLEM_STATEMENT.md
└── README.md
```

## Running Tests

Install the project dependencies:

```bash
uv sync
```

Run the test suite:

```bash
uv run pytest
```

## Problem Statement

For the project's goals, expected functionality, and contribution context, see [PROBLEM_STATEMENT.md](PROBLEM_STATEMENT.md).

## Ground Rules for Participants

- **Work locally or in your own private copy/fork.** Do **not** push finished dashboards, instrumentation solutions, or pull requests back to this starter repository.
- Review [PROBLEM_STATEMENT.md](PROBLEM_STATEMENT.md) for mandatory Track 4 deliverables and judging criteria.

## License

See the repository for license information.
