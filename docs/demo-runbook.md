# Live demo runbook

> Grafana: http://localhost:3000 (admin/admin) · App: http://localhost:8000 · service: `customer-support-demo`
> Anything marked **(confirm once built)** is a teammate's dashboard/alert/metric that isn't on main yet. Swap in the real name before judging.
> TraceQL queries are tested against our live Tempo. LogQL `| trace_id="..."` is tested against Loki.

---

## 60-second opening pitch

1. **One trace per request, across the MCP boundary.** Every `/rag` and `/agent` call is one Tempo waterfall: request → `rag.retrieve` → `prompt.build` → `chat <model>` → `execute_tool <tool>` → the MCP server's own span. It uses `gen_ai.*` semantic conventions, plus our `llm.*`, `rag.*` and `mcp.*` attributes for cost, prompt version, retrieval score and tool attempts.
2. **PII never leaves the app raw.** Emails, Indian phone numbers, PAN and Aadhaar-style IDs are redacted before they reach Tempo or Loki. One helper (`safe_attr`) for spans and a logging filter for logs. We prove it with `scripts/pii_audit.py`, which greps Tempo and Loki for the raw values.
3. **Bounded-cardinality metrics with exemplars.** RED, TTFT, p95/p99, tokens, USD cost and quality failures, all split by `prompt_version`. A fixed label allow-list in code means no `user_id`, `prompt` or `trace_id` labels. Click a latency spike, get the exact trace. **(confirm once built)**
4. **Tail sampling that keeps what matters.** Healthy traces are sampled down; 100% of error, slow, high-cost and low-quality traces are kept. Before/after span savings shown. **(confirm once built)**
5. **Alerts for failures that return HTTP 200.** Empty or ungrounded answers, runaway MCP retries, v2 cost/quality regression, with low-traffic guards and links to Tempo and Loki. **(confirm once built)**
6. **mcp-grafana** lets an AI assistant query the same Prometheus, Tempo and Loki live while we triage. **(confirm once built)**

---

## First 30 seconds of ANY unknown fault

Open dashboard **"LLM Support — Overview"** **(confirm once built)**, set the range to **last 15 min**, and read these 4 panels in this order:

| # | Panel (confirm once built) | If it moved → go to |
|---|---|---|
| 1 | **Requests & errors by route/status** (`llm_requests_total`) | 429 spike → [rate_limit](#3-rate_limit--429-bursts) |
| 2 | **p95 latency by route + RAG retrieval p95** (`llm_request_duration_seconds`, `rag_retrieval_duration_seconds`) | retrieval up → [slow_rag](#1-slow_rag); only chat/TTFT up → [v2](#6-v2_regression) |
| 3 | **Quality failures by reason** (`llm_quality_failures_total`) | `empty_answer` → [silent_bad](#5-silent_bad--empty-answer-http-200) · `low_retrieval`/`no_docs` → [poor_retrieval](#2-poor_retrieval) · `ungrounded` → [v2](#6-v2_regression) / [wrong-topic](#8-wrong-topic-answer-found) |
| 4 | **Cost/request by prompt_version + MCP attempts** (`llm_cost_usd_total`, `mcp_tool_attempts`) | v2 cost up → [v2](#6-v2_regression) · attempts > 1 → [mcp_retry_loop](#4-mcp_retry_loop) |

Nothing moved? Run the catch-all TraceQL query: `{ resource.service.name = "customer-support-demo" && status = error }`. Then check whether a chaos profile is on: `curl -s localhost:8000/health` → `chaos_profile`.

> Remember: chaos is **global**. One profile affects every route until reset. Reset after rehearsal:
> `curl -s -XPOST localhost:8000/admin/chaos -H 'content-type: application/json' -d '{"profile":null}'`

Rehearsal helper used below: `chaos <profile>` means
```bash
chaos(){ p=null; [ -n "$1" ] && p="\"$1\""; curl -s -XPOST localhost:8000/admin/chaos -H 'content-type: application/json' -d "{\"profile\":$p}"; echo; }
```
Or fire every fault once with trace IDs: `uv run python scripts/smoke.py`.

---

## 1. slow_rag

- **Symptom:** alert **"RAG retrieval slow"** (p95 `rag_retrieval_duration_seconds` > 1s) **(confirm once built)**. Panel 2: retrieval p95 jumps to ~2.1s, request p95 ~2.2s. Errors are flat (still HTTP 200).
- **Drill-down:** panel 2 retrieval line → exemplar dot → trace → **`rag.retrieve` span ≈ 2100 ms** (normally ~0 ms); `chat` is still ~120 ms → Loki logs for that trace.
- **TraceQL:**
  ```
  { resource.service.name = "customer-support-demo" && name = "rag.retrieve" && duration > 1s }
  ```
- **LogQL:**
  ```
  {service_name="customer-support-demo"} | trace_id="<TRACE_ID>"
  ```
- **Ask mcp-grafana:** "In Tempo, which span dominates the duration of slow customer-support-demo traces in the last 15 minutes?"
- **Root cause:** "The retrieval step is stalling for about two seconds before searching the knowledge base. The model itself is fine."
- **Rehearse:** `chaos slow_rag; curl -s -XPOST localhost:8000/rag -H 'content-type: application/json' -d '{"question":"Can you explain your refund policy?"}'; chaos`

## 2. poor_retrieval

- **Symptom:** alert **"Low retrieval quality"** (`llm_quality_failures_total{reason="low_retrieval"}` rate) **(confirm once built)**. Panel 3: `low_retrieval` rises. Latency and errors are flat.
- **Drill-down:** panel 3 → TraceQL below → trace → **`rag.retrieve`: `rag.top_score = 0`, `rag.docs_returned = 1`** (healthy ≈ 0.17–0.33, 2 docs). The answer is "could not find relevant information". On the request span: `llm.quality_reason = "low_retrieval"` **(confirm once built)**.
- **TraceQL:**
  ```
  { resource.service.name = "customer-support-demo" && name = "rag.retrieve" && span.rag.top_score < 0.1 }
  ```
- **LogQL:**
  ```
  {service_name="customer-support-demo"} |= "route=/rag" | trace_id="<TRACE_ID>"
  ```
- **Ask mcp-grafana:** "Show recent customer-support-demo traces where rag.top_score is below 0.1 and what the docs returned were."
- **Root cause:** "Retrieval is returning an irrelevant document, a weather forecast, so the bot can't answer from the knowledge base."
- **Rehearse:** `chaos poor_retrieval; curl -s -XPOST localhost:8000/rag -H 'content-type: application/json' -d '{"question":"Can you explain your refund policy?"}'; chaos`

## 3. rate_limit (429 bursts)

- **Symptom:** alert **"LLM error ratio high"** (429s / all, with min-traffic guard) **(confirm once built)**. Panel 1: `status="429"` spikes on all routes.
- **Drill-down:** panel 1 → TraceQL → trace has **only the request span**: status **ERROR**, `http.status_code = 429`, `llm.route` set, **no child spans** (it failed before retrieval) → Loki shows a `WARN rate limited route=...` line.
- **TraceQL:**
  ```
  { resource.service.name = "customer-support-demo" && span.http.status_code = 429 }
  ```
- **LogQL:**
  ```
  {service_name="customer-support-demo"} |= "rate limited"
  ```
- **Ask mcp-grafana:** "What is the rate of HTTP 429 responses by route for customer-support-demo in the last 15 minutes, and since when?"
- **Root cause:** "Requests are being rate-limited at the front door with 429 before any LLM work happens."
- **Rehearse:** `chaos rate_limit; for i in 1 2 3 4 5; do curl -s -o /dev/null -w '%{http_code}\n' -XPOST localhost:8000/ask -H 'content-type: application/json' -d '{"question":"refund?"}'; done; chaos`

## 4. mcp_retry_loop

- **Symptom:** alert **"MCP runaway retries"** (`mcp_tool_attempts` > 1) **(confirm once built)**. Panel 4: attempts per request goes 1 → 3. **Error rate stays at zero**, because every attempt succeeds.
- **Drill-down:** panel 4 → TraceQL → `/agent` trace → **request span `mcp.tool_attempts = 3`** and **3 sibling `execute_tool <tool>` spans**, each with its own `POST /mcp/tools/<tool>` server span → Loki for the trace.
- **TraceQL:**
  ```
  { resource.service.name = "customer-support-demo" && span.mcp.tool_attempts > 1 }
  ```
- **LogQL:**
  ```
  {service_name="customer-support-demo"} |= "/mcp/tools/" | trace_id="<TRACE_ID>"
  ```
- **Ask mcp-grafana:** "Find /agent traces in the last 15 minutes with more than one execute_tool span and tell me which tool is being repeated."
- **Root cause:** "The agent calls the same MCP tool three times per request even though the first call succeeds. It's a runaway retry loop, and it triples tool load."
- **Rehearse:** `chaos mcp_retry_loop; curl -s -XPOST localhost:8000/agent -H 'content-type: application/json' -d '{"question":"I need help escalating my ticket."}'; chaos`

## 5. silent_bad (empty answer, HTTP 200)

- **Symptom:** alert **"Silent failures: empty answers"** (`llm_quality_failures_total{reason="empty_answer"}`) **(confirm once built)**. Panel 3: `empty_answer` rises. **Panels 1, 2 and 4 are all normal.**
- **Drill-down:** panel 3 → TraceQL → trace: **every span looks healthy** (normal tokens, cost, latency). The proof is the request span's **`llm.answer_grounded = false`, `llm.quality_reason = "empty_answer"`**, which Hreday's quality hook sets **(confirm once built)**. Without the hook this fault is invisible in telemetry. Then check the Loki logs for the trace.
- **TraceQL:**
  ```
  { resource.service.name = "customer-support-demo" && span.llm.quality_reason = "empty_answer" }
  ```
- **LogQL:**
  ```
  {service_name="customer-support-demo"} | trace_id="<TRACE_ID>"
  ```
- **Ask mcp-grafana:** "How many customer-support-demo requests in the last 15 minutes returned HTTP 200 but had llm.quality_reason empty_answer?"
- **Root cause:** "The model answered normally, but the answer is blanked before it reaches the customer, so users get an empty 200."
- **Rehearse:** `chaos silent_bad; curl -s -XPOST localhost:8000/rag -H 'content-type: application/json' -d '{"question":"Can you explain your refund policy?"}'; chaos`

## 6. v2_regression

- **Symptom:** alert **"v2 cost/quality regression"** (cost per request v2 vs v1, or `ungrounded` by `prompt_version`) **(confirm once built)**. Panel 4: v2 cost ≈ 3×. Panel 2: TTFT 360 ms vs 120. Panel 3: `ungrounded` with `prompt_version="v2"`.
- **Drill-down:** panel 4 → exemplar → trace → **`llm.prompt_version = "v2"`** on the request, `prompt.build` and `chat` spans. On `chat`: **`gen_ai.usage.input_tokens` ≈ 138 (v1 ≈ 46), `llm.cost_usd` ≈ 5.3e-5 (v1 ≈ 1.8e-5)**, duration 360 ms. The answer is the generic "Your request has been processed…".
- **TraceQL:**
  ```
  { resource.service.name = "customer-support-demo" && name =~ "chat.*" && span.llm.prompt_version = "v2" }
  ```
  Compare: `{ name =~ "chat.*" && span.llm.prompt_version = "v1" }`
- **LogQL:**
  ```
  {service_name="customer-support-demo"} |= "prompt_version=v2"
  ```
- **Ask mcp-grafana:** "Compare average llm.cost_usd and chat span duration between prompt_version v1 and v2 for the last 30 minutes."
- **Root cause:** "Traffic was switched to the v2 prompt, which asks for long answers. It costs about 3× more tokens, is 3× slower to first token, and gives generic, ungrounded answers."
- **Rehearse:** `chaos v2_regression; curl -s -XPOST localhost:8000/ask -H 'content-type: application/json' -d '{"question":"Can you explain your refund policy?"}'; chaos`

## 7. PII in prompts

- **Symptom:** judges grep Tempo and Loki for an email, phone or PAN they sent. No alert; this is a guardrail check.
- **Drill-down:** run the queries below with the judge's value → expect **zero hits**. Show the redacted log line, `question=... [EMAIL], [PHONE], [PAN] ...`. Then run `uv run python scripts/pii_audit.py` live (pass/fail table).
- **Known gap:** a query string on the URL (`/rag?email=...`) shows up raw in the auto-instrumented **`http.url`** attribute until Khushee's collector redaction lands **(confirm once built)**.
- **TraceQL** (should return nothing once fixed):
  ```
  { resource.service.name = "customer-support-demo" && span.http.url =~ ".*@.*" }
  ```
- **LogQL** (should return nothing; replace with the judge's value):
  ```
  {service_name="customer-support-demo"} |= "priya.k@example.org"
  ```
  Show redaction working: `{service_name="customer-support-demo"} |= "[EMAIL]"`
- **Ask mcp-grafana:** "Search Loki and Tempo for customer-support-demo for the string <value> in the last hour. Are there any matches?"
- **Root cause / line:** "User text is redacted in-process before export: one helper for spans, one logging filter for logs. Nothing user-provided reaches a span any other way."
- **Rehearse:** `curl -s -XPOST localhost:8000/rag -H 'content-type: application/json' -d '{"question":"Refund please, I am priya.k@example.org, +91 98201 55443, PAN asdfg5678h"}'` then run the LogQL above.

## 8. Wrong-topic answer (found)

- **Symptom:** panel 3 `ungrounded` **(confirm once built)**. No chaos profile is involved; it happens naturally on billing and pricing questions.
- **Drill-down:** trace looks healthy (2 docs, normal tokens). The proof is `llm.quality_reason = "ungrounded"` on the request span **(confirm once built)**. The answer talks about refunds while the question was about billing.
- **TraceQL:**
  ```
  { resource.service.name = "customer-support-demo" && span.llm.quality_reason = "ungrounded" }
  ```
- **LogQL:** `{service_name="customer-support-demo"} |= "billing" | trace_id="<TRACE_ID>"`
- **Ask mcp-grafana:** "List recent traces with llm.quality_reason ungrounded and their routes."
- **Root cause:** "The mock model matches keywords anywhere in the prompt, including the retrieved context, so a billing question can get the refund answer."
- **Rehearse:** `curl -s -XPOST localhost:8000/rag -H 'content-type: application/json' -d '{"question":"How long does a billing issue take to resolve?"}'`

## 9. Empty retrieval (found)

- **Symptom:** panel 3 `no_docs` **(confirm once built)**.
- **Drill-down:** `rag.retrieve` shows **`rag.docs_returned = 0`, `rag.top_score = 0`**. The answer is "could not find enough information".
- **TraceQL:** `{ resource.service.name = "customer-support-demo" && span.rag.docs_returned = 0 }`
- **LogQL:** `{service_name="customer-support-demo"} | trace_id="<TRACE_ID>"`
- **Ask mcp-grafana:** "How many traces in the last 15 minutes had rag.docs_returned = 0?"
- **Root cause:** "The question has nothing in common with the knowledge base, so retrieval returns no documents."
- **Rehearse:** `curl -s -XPOST localhost:8000/rag -H 'content-type: application/json' -d '{"question":"zzz qqq"}'`

---

### Cheat sheet: attribute → fault
| Attribute (on span) | Fault it proves |
|---|---|
| `rag.retrieve` duration > 1s | slow_rag |
| `rag.top_score` < 0.1 / `rag.docs_returned` = 0 | poor_retrieval / empty retrieval |
| status ERROR + `http.status_code` = 429 | rate_limit |
| `mcp.tool_attempts` > 1 | mcp_retry_loop |
| `llm.quality_reason` = `empty_answer` | silent_bad (confirm once built) |
| `llm.prompt_version` = v2 + high `llm.cost_usd` / `gen_ai.usage.input_tokens` | v2_regression |
| `llm.quality_reason` = `ungrounded` | v2 / wrong-topic (confirm once built) |
