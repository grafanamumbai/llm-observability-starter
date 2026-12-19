## What we built

Track 4: Observability for AI. We instrumented the customer-support demo app (`/ask`, `/rag`, `/agent`, MCP tools) and wired it into the `grafana/otel-lgtm` stack. Status below is as of commit `b02c21e`; anything not done is listed under [Not finished](#not-finished-honest-list).

### Flow

```mermaid
flowchart LR
    A["FastAPI Support AI<br/>/ask · /rag · /agent · MCP"] --> B["OpenTelemetry + llm_obs SDK"]
    B --> C["OTLP<br/>4317 / 4318"]
    C --> D["Grafana OTel LGTM<br/>(collector: redact + tail sampling)"]
    D --> E["Grafana<br/>Dashboards and Exploration"]
    F["Developers"] --> E
```

### Deliverable 1: Cross-boundary OTel instrumentation and PII guardrails

- **What we did:** One span per stage (`rag.retrieve`, `prompt.build`, `chat <model>`, `execute_tool <tool>`) so a `/rag` or `/agent` request renders as one Tempo waterfall, including the MCP server's own span. Spans use `gen_ai.*` plus `llm.*`, `rag.*`, `mcp.*` attributes (cost, prompt version, retrieval score, tool attempts). PII is redacted in three places: `safe_attr` for spans, `RedactingFilter` for logs, and a collector `transform/redact` net that also strips URL query strings.
- **Files:** `demo/demo/server.py` (stage functions), `sdk/llm_obs/telemetry.py` (`redact`, `safe_attr`, `RedactingFilter`, `instrument_app`), `docker/otel-lgtm/otelcol-config.yaml` (`transform/redact`), `scripts/pii_audit.py`.
- **How to verify:** `uv run python scripts/smoke.py`, then paste a printed trace ID into Grafana -> Explore -> Tempo. Run `uv run python scripts/pii_audit.py` (greps Tempo and Loki for raw email, phone, PAN, ID; expect all rows `pass`).

### Deliverable 2: Bounded-cardinality metrics and exemplars

- **What we did:** A metrics module with explicit histogram views and a fixed label allow-list (no `prompt`, `user_id` or `trace_id` labels).
- **Files:** `demo/demo/metrics.py`, `demo/demo/test_metrics.py`, `sdk/llm_obs/telemetry.py` (`labels()`).
- **How to verify:** `uv run pytest`. **Not yet verified end to end:** see the not-finished list.

### Deliverable 3: Quality-aware tail sampling

- **What we did:** Collector pipeline `memory_limiter -> transform/redact -> tail_sampling -> batch`, `decision_wait: 10s`. Keep a trace if ANY of: status ERROR, duration > 1500 ms, `llm.cost_usd` > 2.5e-5, `llm.answer_grounded == false`, `rag.docs_returned == 0`, `rag.top_score < 0.05`, `mcp.tool_attempts >= 3`. Otherwise 10% probabilistic. Applies to traces only.
- **Files:** `docker/otel-lgtm/otelcol-config.yaml`, `scripts/sampling.sh`, `scripts/reload_collector.sh`, `docs/collector.md`.
- **How to verify:** `bash scripts/sampling.sh status`, then `off` / `on` (hot-reloads), and compare span counts after `scripts/smoke.py` or `demo/demo/traffic.py`. Apply config edits with `bash scripts/reload_collector.sh`.

### Deliverable 4: Silent failure and drift detection, Grafana alerting

- **What we did:** The detection signals are planned and documented per fault (see the fault table below), and the runbook has the TraceQL and LogQL for each. The quality hook and the Grafana alert rules are **not built yet**.
- **Files:** `docs/fault-map.md`, `docs/demo-runbook.md`.
- **How to verify:** Nothing to verify in Grafana yet. The TraceQL in the runbook works for span-level faults.

### Deliverable 5: Grafana MCP and live mystery fault demo

- **What we did:** A triage runbook: what to look at in the first 30 seconds, then per-fault symptom, drill-down, TraceQL, LogQL, a prompt for `mcp-grafana`, and the one-line root cause. `scripts/reset_stack.sh` reminds you to re-create the `mcp-grafana` service-account token after a Grafana reset.
- **Files:** `docs/demo-runbook.md`, `scripts/reset_stack.sh`.
- **How to verify:** Fire a fault (`curl -XPOST localhost:8000/admin/chaos -H 'content-type: application/json' -d '{"profile":"slow_rag"}'`), follow the runbook, then reset with `{"profile":null}`. The `mcp-grafana` connection itself is not documented in the repo yet.

### How to run it

```bash
git clone https://github.com/akshat280706/llm-observability-starter.git
cd llm-observability-starter
cp .env.example .env            # LLM_MODE=mock, no API key needed
docker compose up --build -d    # LGTM stack + demo-app
uv sync
uv run python demo/demo/traffic.py --requests 100 --interval 0.2
uv run python scripts/smoke.py  # every route, a PII request, every fault once; prints trace IDs
uv run pytest
```

- Grafana: http://localhost:3000 (admin/admin) · App: http://localhost:8000
- `scripts/smoke.py` prints `request | route | status | trace_id` for 11 cases and always resets chaos afterwards. Take a trace ID to Grafana -> Explore -> Tempo.
- Do **not** run `docker compose down` or `up --build` on `otel-lgtm`: its data lives in the container's writable layer (see `docs/collector.md`).

### Faults we detect and which signal catches each

Details and triggers: [`docs/fault-map.md`](docs/fault-map.md). Drill-down steps: [`docs/demo-runbook.md`](docs/demo-runbook.md).

| Fault | How it fires | Signal that catches it | Status |
|---|---|---|---|
| Slow RAG | profile `slow_rag` | `rag.retrieve` span ~2100 ms; tail-sample slow policy | Spans and sampling work. Metric/alert not built |
| Poor retrieval | profile `poor_retrieval` | `rag.top_score` < 0.1, `rag.docs_returned=1`; tail-sample `top_score < 0.05` | Spans and sampling work. Metric/alert not built |
| Empty retrieval | question like `zzz qqq` | `rag.docs_returned = 0`; tail-sample policy | Spans and sampling work |
| 429 bursts | profile `rate_limit` | Request span ERROR with `http.status_code=429`, no child spans; tail-sample error policy; WARN log in Loki | Spans, logs, sampling work. Error-ratio alert not built |
| Runaway MCP retry loop | profile `mcp_retry_loop` | `mcp.tool_attempts = 3`, 3 sibling `execute_tool` spans; tail-sample `>= 3` | Spans and sampling work. Attempts>1 alert not built. Invisible to error-rate alerts |
| PII in prompts | any request | `scripts/pii_audit.py` (Tempo + Loki), collector `transform/redact` | Working, audit passes |
| Silent empty answer (HTTP 200) | profile `silent_bad` | Needs the quality hook (`llm.quality_reason = empty_answer`). Spans alone look healthy | **Not detected yet** |
| v2 prompt regression | profile `v2_regression` | `llm.prompt_version=v2`, ~3x `llm.cost_usd`, TTFT 360 vs 120 ms, input tokens 138 vs 46; tail-sample cost policy | Spans and sampling work. Cost/quality alert not built |
| Wrong-topic answer | natural (billing questions) | Needs grounding check (`ungrounded`) | **Not detected yet** |

### Not finished (honest list)

- [ ] **Metrics are not wired into the app.** `demo/demo/metrics.py` exists with tests, but `server.py` does not call it, so nothing reaches Prometheus yet. No exemplars checked.
- [ ] **No Grafana dashboards.** `dashboards/provisioning/` only has the datasource file. The runbook's "LLM Support: Overview" dashboard and its four panels do not exist.
- [ ] **No Grafana alert rules.** None of the alerts named in the runbook are built (retrieval slow, low retrieval quality, error ratio, MCP retries, empty answers, v2 regression), so no noise guards or trace/log links either.
- [ ] **Quality hook not enabled.** The `apply_quality(...)` calls in `server.py` are commented out, so `silent_bad` (empty 200) and wrong-topic answers are not detected, and `llm.answer_grounded` / `llm.quality_reason` are never set. The `answer_grounded == false` tail-sampling policy therefore never fires.
- [ ] **No tail-sampling before/after numbers.** `docs/collector.md` points to `docs/sampling-results.md`, which does not exist.
- [ ] **`mcp-grafana` setup is not documented or verified.** `scripts/reset_stack.sh` references `docs/mcp-grafana-setup.md`, which does not exist.
- [ ] **Redaction is slightly weaker in the collector** than in Python: RE2 has no lookbehind, so it uses `\b`.
- [ ] **Not checked in the Grafana UI.** Telemetry was checked through the Tempo and Loki HTTP APIs only.
- [ ] **Possible lost spans after restart.** Four early `/agent` traces were missing their tool spans right after a container restart. Not proven, re-check after a rebuild.
- [ ] The `rag.top_score` threshold (~0.1) comes from a handful of samples.

### Screenshots

> Replace each placeholder with an image in `docs/img/` and update the path.

| What | Placeholder |
|---|---|
| Tempo waterfall for one `/agent` request (API -> retrieve -> prompt -> chat -> tool -> MCP server) | `![Tempo waterfall](docs/img/tempo-waterfall.png)` |
| `scripts/smoke.py` output with trace IDs | `![smoke output](docs/img/smoke-output.png)` |
| `scripts/pii_audit.py` pass/fail table | `![PII audit](docs/img/pii-audit.png)` |
| Tail sampling on vs off (span counts) | `![sampling before/after](docs/img/sampling-before-after.png)` |
| Grafana overview dashboard | `![dashboard](docs/img/dashboard-overview.png)` |
| Grafana alert rule firing, with trace link | `![alert](docs/img/alert-firing.png)` |
| `mcp-grafana` answering a triage question | `![mcp-grafana triage](docs/img/mcp-grafana-triage.png)` |