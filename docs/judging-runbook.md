# Judging runbook: triage any fault

Detection never reads the chaos switch. Every alert and sampling decision comes from what
the requests *did*: answer content, retrieval relevance, per-stage latency, repeated
tool calls, status codes and cost. So the same flow works for a fault nobody has seen
before.

Grafana: **http://localhost:3000** (admin / admin) → home dashboard **LLM Support — Overview**.

**Shortcut:** http://localhost:8000/console has buttons for every fault and test request, and one-click links to every query below.

## 1. Symptom: which alert or panel moved?

| Alert (folder "LLM Support") | Means | Look at |
|---|---|---|
| **Silent HTTP 200 failures** | ≥ 10% of HTTP 200 answers on a route are empty, deflect, aren't supported by the context (ungrounded) or don't address the question (off_topic) | panels 9 (outcome mix), 10, 11 (grounding) |
| **Poor retrieval quality** | ≥ 20% of retrievals returned documents that barely match the question | panel 12 |
| **MCP tool retry loop** | agent requests average > 1.5 tool calls, or > 20% of calls are exact repeats | panel 13 |
| **Prompt version regression** | a non-v1 prompt is worse than v1 on cost, tokens, bad answers or latency | panels 8, 14 |
| **Error / 429 burst** | ≥ 5% of a route's requests fail (4xx/5xx) | panel 2 |
| **p95 latency above 2 s** | a route is slow end to end | panels 3, 4 |
| **Pipeline stage slow** | one stage (retrieve, prompt, mcp, inference) has p95 > 1.5 s; the `stage` label is the root cause | panel 4 |

Each rule needs a minimum volume (10 requests per route, or 5 agent requests, in 2
minutes) and must hold for 1 minute, so a single odd request never pages. It fires
about 1.5–3 minutes after a fault starts. Each alert links to its dashboard panel
(`dashboard_url`), to Tempo with the matching TraceQL (`traces_url`), and to Loki with
the matching LogQL (`logs_url`).

## 2. Localise: which route, stage, version or tool?

- The alert's labels: `route`, `stage` or `prompt_version`.
- Panel 4 (stage p95): which step holds the time.
- Panel 9 (outcome by route): *what kind* of bad answer.
- Panel 14: v1 against any other prompt version.

## 3. Confirm with traces and logs

| Question | TraceQL (Tempo) / LogQL (Loki) |
|---|---|
| Which answers are bad, and how? | `{span.llm_obs.answer.outcome!="ok" && span.llm_obs.route=~"/.*"}`, then read `llm_obs.answer.grounding`, `rag.document_ids` and `llm_obs.question` |
| Did retrieval return the wrong documents? | `{span.rag.low_relevance=true}`; look at `rag.top_score` and `rag.document_ids` on `rag.retrieve` |
| Is the agent looping? | `{span.mcp.duplicate_calls>=1}`; the repeated `mcp.tool *` spans share one `mcp.call.fingerprint` |
| Which stage is slow? | `{name="rag.retrieve" && duration>1s}` (or `prompt.build`, `chat mock`, `mcp.tool .*`) |
| What's being rejected? | `{span.http.response.status_code>=400}` |
| Is it one prompt version? | `{span.prompt.version!="v1" && span.llm_obs.route=~"/.*"}` |
| Who changed something? | `{name="POST /admin/chaos"}` shows when the fault switch was flipped (audit trail) |
| Logs for the bad requests | `{service_name="customer-support-demo"} \|= "llm_request_completed" \| outcome!="ok"` |

In a trace, "Logs for this span" opens the request's log line. In Loki, the `trace_id`
field links back to the trace. Exemplar dots on the latency panels open the exact slow
request.

## 4. Ask the assistant (mcp-grafana)

Ask the AI assistant connected to `mcp-grafana`:

1. "List firing alerts in Grafana and their labels."
2. "Query Prometheus: `sum by (route, outcome) (rate(llm_requests_total[5m]))` and
   `histogram_quantile(0.95, sum by (le, stage) (rate(llm_stage_duration_seconds_bucket[5m])))`."
3. "Search Tempo for `{span.llm_obs.answer.outcome!="ok"}` (or the alert's TraceQL) and fetch one trace."
4. "Query Loki for the matching `llm_request_completed` WARN lines."
5. "Explain the root cause from these."

[mcp-triage-example.md](mcp-triage-example.md) has a full investigation done only through MCP.

## 5. Worked examples (live results)

| Fault | Expected alert | Root cause the evidence shows | Live-verified |
|---|---|---|---|
| `silent_bad` | Silent HTTP 200 failures (all routes) | HTTP 200 with an empty answer. `chat mock` still reports normal output tokens, so the model answered and the answer was lost **after inference** | yes: fired ~2.5 min after the fault started |
| `poor_retrieval` | Poor retrieval quality (+ silent failures) | `rag.retrieve` returns `irrelevant-document` with `rag.top_score` 0; answers become "could not find…" | queries checked; not yet seen firing |
| `mcp_retry_loop` | MCP tool retry loop | `/agent` makes 3 identical `mcp.tool` calls (same `mcp.call.fingerprint`); `mcp.duplicate_calls=2` | queries checked; not yet seen firing |
| `v2_regression` | Prompt version regression (+ silent failures) | Clients send v1 but spans say `prompt.version=v2`: a server-side prompt change. Tokens and cost 3×, TTFT 120 → 360 ms, canned deflection answers | queries checked; not yet seen firing |
| `rate_limit` | Error / 429 burst | Every route returns 429 before retrieval runs (no child spans) | queries checked; not yet seen firing |
| `slow_rag` | Pipeline stage slow (`stage=retrieve`) + p95 latency | Only `rag.retrieve` takes ~2.1 s; the other stages are normal | queries checked; not yet seen firing |

## Healthy baseline

With only background traffic (about 1 request/s, 10% containing PII), no alert fires or
goes pending. This was checked for 5 minutes before the fault matrix. Background answers
are 100% `ok`, healthy traces are sampled at 10%, and searching Tempo and Loki for
emails, phone numbers or PANs returns nothing.
