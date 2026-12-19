# Tail sampling: before vs after

Measured live on 2026-12-19 with only the background traffic service running (about
1 request/s across `/ask`, `/rag`, `/agent`, no fault active), over a 3-minute window.

| | Before sampling | After sampling | Saved |
|---|---|---|---|
| Spans / s | 8.75 | 0.57 | **93.5 %** |
| Bytes / s | 2,085 | 148 | **92.9 %** |
| Traces / s | 0.91 | 0.05 | 94.4 % |

With a fault active, 100% of the affected traces are kept. During 30 s of `silent_bad`,
all 26 empty-answer traces were kept and searchable with
`{span.llm_obs.answer.outcome="empty"}`.

## How each number is measured (PromQL)

| Number | Query |
|---|---|
| Spans in | `sum(rate(otelcol_receiver_accepted_spans_total{receiver="otlp"}[3m]))` |
| Spans out | `sum(rate(otelcol_exporter_sent_spans_total{exporter="otlp_http/traces"}[3m]))` |
| Bytes in | `sum(rate(otelcol_processor_batch_batch_send_size_bytes_sum{processor="batch/traces-in"}[3m]))` |
| Bytes out | `sum(rate(otelcol_processor_batch_batch_send_size_bytes_sum{processor="batch/traces-out"}[3m]))` |
| Traces in / kept | `sum by (sampled) (rate(otelcol_processor_tail_sampling_global_count_traces_sampled_total[3m]))` |
| Kept, by policy | `sum by (policy) (rate(otelcol_processor_tail_sampling_count_traces_sampled_total{sampled="true"}[3m]))` |

The two byte figures come from two batch processors placed either side of the sampler
(`batch/traces-in` → `tail_sampling` → `batch/traces-out`). Their size metrics are
the trace payload before and after the sampling decision.

The same numbers are on the **LLM Support — Overview** dashboard, in the "Sampling
savings" row.

## What is always kept

The decisions use attributes the app computes from each request's content, so any
fault with these symptoms is kept, whatever caused it:

| Policy | Keeps traces where |
|---|---|
| `errors` | any span has ERROR status |
| `slow` | the trace takes longer than 2 s |
| `http-4xx-5xx` | `http.response.status_code` is 400–599 (rate limits, tool failures) |
| `bad-answers` | `llm_obs.answer.outcome` is `empty`, `unanswered`, `ungrounded`, `off_topic` or `error` |
| `low-relevance` | `rag.low_relevance = true` (retrieval returned off-topic documents) |
| `mcp-duplicates` | the same MCP tool call (same fingerprint) repeated in one request |
| `mcp-many-calls` | two or more MCP calls in one request |
| `high-cost` | estimated cost ≥ 34 micro-USD (about 2× a normal request) |
| `non-v1-prompt` | `prompt.version` is `v2` or any other non-v1 version |
| `healthy-baseline` | 10% of everything else |

`drop-noise` removes `/health`, `/docs`, `/openapi.json` and `/favicon.ico` traces.

The collector also checked its own PII backstop: a test span that skipped the app's
scrubber, carrying `x@y.co +91-9876543210 ABCDE1234F 1234 5678 9012`, reached Tempo
as `[REDACTED_EMAIL] [REDACTED_PHONE] [REDACTED_PAN] [REDACTED_ID]`.
