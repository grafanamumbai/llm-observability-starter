# Fault map (Track 4 demo app)

What's planted, how to fire it, and what it looks like in telemetry **with the
manual spans on branch `aryan`**. Do not fix these; judges inject them live.

**How faults work:** one process-global `ACTIVE_CHAOS_PROFILE` in
`demo/demo/server.py`, set by `POST /admin/chaos {"profile": "<name>"}`. It stays on
**for every request on every route** until reset with `{"profile": null}`. There is no
env var or probability inside the app. `traffic.py` picks a fault for 5% of requests
(`random() < 0.05`), sends one request, then resets.

Fire any fault once:
```bash
curl -s -XPOST localhost:8000/admin/chaos -H 'content-type: application/json' -d '{"profile":"slow_rag"}'
curl -si -XPOST localhost:8000/rag -H 'content-type: application/json' -d '{"question":"Can you explain your refund policy?"}' | grep -i x-trace-id
curl -s -XPOST localhost:8000/admin/chaos -H 'content-type: application/json' -d '{"profile":null}'
```
Or fire them all: `uv run python scripts/smoke.py` (prints trace IDs).

Telemetry columns below were checked against real traces from `scripts/smoke.py`
(trace IDs in `docs/aryan-lunch-report.md`). Metrics and alerts don't exist yet; the
"should catch it" column is the plan for Akshat/Hreday.

| # | Fault | Where (file: function) | Trigger | Looks like now (spans) | Should catch it |
|---|---|---|---|---|---|
| 1 | Slow RAG | server.py: `_retrieve` (`asyncio.sleep(2.1)`) | profile `slow_rag` (traffic.py sends to `/rag`) | `rag.retrieve` takes ~2100 ms (normally ~0 ms); request ~2.2 s; still HTTP 200 | `rag_retrieval_duration_seconds` p95 > 1s; `llm_request_duration_seconds` p95; tail-sample "slow" policy |
| 2 | Poor retrieval | server.py: `_retrieve` (returns one "weather forecast" doc) | profile `poor_retrieval` (`/rag`) | `rag.docs_returned=1`, `rag.top_score=0`; mock answer "could not find relevant information"; HTTP 200 | quality reason `low_retrieval` -> `llm_quality_failures_total{reason="low_retrieval"}`; `llm.answer_grounded=false` |
| 3 | Empty retrieval (natural) | server.py: `_retrieve` (drops docs with score <= 0) | Off-topic question, e.g. `"zzz qqq"`; no chaos needed | `rag.docs_returned=0`, `rag.top_score=0`; "could not find enough information"; HTTP 200 | quality reason `no_docs` |
| 4 | 429 bursts | server.py: each endpoint calls `reject_rate_limited` | profile `rate_limit` (traffic.py sends to `/ask`; affects all three routes) | Only the FastAPI request span exists: status **ERROR**, `http.status_code=429`, `llm.route` set; no child spans. A `rate limited route=...` WARN log | `llm_requests_total{status="429"}` rate / error ratio alert; tail-sample "error" policy |
| 5 | Runaway MCP retry loop | server.py: `agent` (`retry_count = 3`) | profile `mcp_retry_loop`, `/agent` only | 3 sibling `execute_tool <tool>` spans, each with its own httpx client span and `/mcp/tools/*` server span; request span `mcp.tool_attempts=3` (normally 1). All attempts **succeed**: no errors, so it's invisible to error-rate alerts | `mcp_tool_attempts{tool}` histogram / attempts > 1 alert; TraceQL `{ span.mcp.tool_attempts > 1 }` |
| 6 | PII in prompts | Request models `AskRequest`/`AgentRequest` (default email/phone/PAN); traffic.py `FAKE_CUSTOMERS`; users type PII into `question` | Always on; any request with PII in `question` | `question` only goes to logs through `T.redact` + `RedactingFilter`; never on spans. `create_ticket` sends `customer_email` to the MCP tool and **echoes it back in the HTTP response body** (not in telemetry). **Leak:** a query string on any URL goes into `http.url` on the FastAPI span (see report) | `scripts/pii_audit.py` (greps Tempo + Loki for raw values) |
| 7 | Silent empty answer (HTTP 200) | server.py: endpoints (`result["answer"] = ""`) | profile `silent_bad` (traffic.py picks a random route) | **Spans look completely healthy**: the answer is blanked *after* `chat mock` ends, so tokens/cost are normal. Only the response body is empty | Hreday's hook (runs on the final answer) -> `empty_answer` -> `llm_quality_failures_total`; `llm.answer_grounded=false` |
| 8 | v2 prompt regression | server.py: endpoints force `effective_prompt_version="v2"`; `_construct_prompt` v2 template ("be detailed... lengthy"); `_infer` mock: TTFT 360 ms vs 120, tokens ×3 | profile `v2_regression` (traffic.py sends to `/ask` with `prompt_version=v2`); or just send `"prompt_version":"v2"` with no chaos for cost/latency only | `llm.prompt_version=v2` on request/prompt/chat spans; `chat mock` 360 ms; input tokens 138 vs 46; `llm.cost_usd` ≈3× (5.3e-5 vs 1.8e-5). With the chaos profile the answer is also replaced by generic "Your request has been processed..." (not grounded) | `llm_cost_usd_total` / `llm_tokens_total` by `prompt_version`; `llm_ttft_seconds`; quality `ungrounded` by `prompt_version` |
| 9 | Wrong-topic answer (found, not listed) | server.py: `_infer` mock matches keywords in the **whole prompt incl. context**, and "refund policy" is usually in the retrieved context | Always on. Billing/pricing questions often get the refund answer (smoke: "How long does a billing issue take" -> refund answer) | Looks healthy: docs=2, normal tokens. Silent hallucination | Grounding check (does the answer overlap with the question/docs?) -> `ungrounded` |
| 10 | Chaos is global state (found) | server.py: `ACTIVE_CHAOS_PROFILE` global | Any profile left on | Affects **concurrent** requests on all routes, not just the one traffic.py meant | Dashboards should not assume a fault hits one route |
| 11 | Incoming `traceparent` ignored (found) | server.py: `agent` takes a `traceparent` header and `execute_mcp_tool(incoming_traceparent=...)` ignores it | Always | Harmless now: FastAPI auto-instrumentation already continues an incoming W3C `traceparent` | n/a |

Notes
- `/agent` order is retrieve -> prompt -> **chat -> tool(s)** (the LLM runs before the tool, and the tool result is never fed back into the answer). The waterfall shows that order; I didn't reorder the code.
- `rag.top_score` is a cosine similarity over the toy hash embedding. Healthy questions score about 0.17–0.33; the faults score 0. A threshold of ~0.1 separates them in the smoke run, but that's only a few samples.
- Mock cost is computed as if the model were `gpt-4o-mini` (`MOCK_PRICE_AS` env), because `pricing.py` prices `mock` at $0.
