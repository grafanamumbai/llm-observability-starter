# Lunch report (branch `aryan`, not merged)

Commits: `3331bf1` spans · `3a8452f` PII audit + lowercase PAN fix · `80789c2` fault map · `58a98d9` smoke script + X-Trace-Id header · this report.
`uv run pytest`: 59 passed. App rebuilt only with `docker compose up -d --build demo-app`.

## Review first (in order)
1. `demo/demo/server.py`: stage functions `retrieve` / `construct_prompt` / `infer` / `execute_mcp_tool` (spans live here, one level above the original logic, which moved to `_retrieve` etc.), then the three endpoints.
2. The **`http.url` query-string leak** below (Khushee).
3. `sdk/llm_obs/telemetry.py`: PAN regex is now case-insensitive (a deviation from your spec).
4. `docs/fault-map.md`, then `scripts/smoke.py`.

## Task 1: Spans (done, verified)
Trace **`78995a9be7a288ff1c5d61848338951d`** (`/agent`, mcp_retry_loop), from Tempo:
```
POST /agent      llm.route=/agent llm.prompt_version=v1 llm.cost_usd=1.56e-05 gen_ai.tool.name=create_ticket mcp.tool_attempts=3
  rag.retrieve   rag.docs_returned=1 rag.top_score=0.055 llm.route
  prompt.build   llm.prompt_version=v1 llm.route=/agent
  chat mock      gen_ai.operation.name=chat gen_ai.system=mock gen_ai.request.model=mock input_tokens=32 output_tokens=18 llm.cost_usd
  execute_tool create_ticket  (x3, each -> httpx POST -> POST /mcp/tools/create_ticket)
```
Healthy single-attempt example: `9433048ba34f9d51f29c85ab13795fc`. 429 example: `498f739f494a2ed97a1c4b23115d17ef` (request span ERROR, `http.status_code=429`).

- Spans are inside the stage functions, so `/ask` got them for free. Akshat's metric one-liners go inside those `with` blocks. `route` is a parameter of `retrieve` and `construct_prompt`.
- Errors: `record_error()` sets status ERROR plus an `exception` event with the message passed through `T.redact` and cut to 200 chars. I use it instead of `span.record_exception` so a raw message can't slip through. 429s use `reject_rate_limited()` because FastAPI marks 4xx as UNSET, not ERROR.
- No prompt, answer, or question text is on any span.

**Hreday's hook** sits right after the chaos overrides in all three endpoints, so it sees the *final* answer (that's needed to catch `silent_bad`). It's marked `# QUALITY HOOK (Hreday)`:
```python
apply_quality(request_span, check_quality(result["answer"], documents, [d["score"] for d in documents]), route, effective_prompt_version)
```
- answer = `result["answer"]` (str)
- docs = `documents` (list of dicts: `id`, `title`, `content`, `score`)
- scores = `[d["score"] for d in documents]` (cosine floats; may be empty)
- `request_span` is the FastAPI server span; `route` and `effective_prompt_version` are local variables.

## Task 2: PII audit (`uv run python scripts/pii_audit.py`)
After the fix:

| PII shape | value | Tempo | Loki |
|---|---|---|---|
| email | `priya.k@example.org` | pass | pass |
| phone +91 spaces | `+91 98201 55443` | pass | pass |
| phone dashes | `98201-66554` | pass | pass |
| phone 10 digits | `9820188776` | pass | pass |
| PAN upper | `QWERT1234Y` | pass | pass |
| PAN lower | `asdfg5678h` | pass | pass (**was LEAK** in my log line → fixed) |
| 12-digit ID | `4321 8765 2109` | pass | pass |
| PII in 422 request | `err.user@example.net` | pass | pass |
| PII in 429 request | `ratelimit.user@example.net` | pass | pass |
| URL query string | `query.user@example.com` | **LEAK** | pass |
| MCP ticket payload | `ticket.user@example.com` | pass | pass |

- **For Khushee:** `POST /rag?email=query.user@example.com` puts the full URL into the **`http.url`** attribute on the FastAPI server span (`POST /rag`). No endpoint reads query params, but judges could send them. Fix options: in the collector, add a `transform`/`redaction` processor on `attributes["http.url"]` (strip the query or run the regexes). Or in the app, use `FastAPIInstrumentor` `server_request_hook`, or set `OTEL_INSTRUMENTATION_HTTP_CAPTURE_...`. The collector is the safer net.
- Old raw `asdfg5678h` log lines from the first audit run are **still in Loki** (written before the fix). They'll age out; I didn't wipe anything (no `down -v`).
- The script searches raw, URL-encoded and last-10-digits forms. It only covers this session's time window and `service_name="customer-support-demo"`.

## Task 3: Fault map
`docs/fault-map.md`: 8 planted faults plus 3 I found (wrong-topic answers from the mock's keyword matching, chaos being global state, the unused `traceparent` param). Biggest gotchas: `silent_bad` and `mcp_retry_loop` **look perfectly healthy in spans and error rates**. They need Hreday's quality check on the final answer, and an attempts>1 signal.

## Task 4: Smoke (`uv run python scripts/smoke.py`)
Trace ID comes from a new `X-Trace-Id` response header (a small middleware in server.py). Responses had no `traceparent`.
```
request                  route   status trace_id                          note
ask (baseline)           /ask    200    7eb56c77f8edcb5e1eadd63cfb4cb682  answer='Refund requests can be submitted within '
rag (baseline)           /rag    200    5c07f96e690be43368660c52bc011b57  answer='Refund requests can be submitted within '
agent (baseline)         /agent  200    1ea502fc0e386ad93a8dedec96df9aec  answer='Refund requests can be submitted within ' mcp_calls=1
PII in prompt            /rag    200    33d2e290c51c0c7d3fdd6315112b54cd  answer='Refund requests can be submitted within '
no-docs question         /rag    200    49393b7954913eface1d878aceb8f6bb  answer='I could not find enough information in t'
fault: slow_rag          /rag    200    728211af27218e667488d7a968f27729  answer='Refund requests can be submitted within '
fault: poor_retrieval    /rag    200    678668313e87340117357c27bf0147de  answer='I could not find relevant information in'
fault: rate_limit        /ask    429    498f739f494a2ed97a1c4b23115d17ef
fault: mcp_retry_loop    /agent  200    78995a9be7a288ff1c5d61848338951d  answer='Refund requests can be submitted within ' mcp_calls=3
fault: silent_bad        /rag    200    1a5d5d62a8d6806c2f634211155b8c54  answer=''
fault: v2_regression     /ask    200    0ec6e59466c29213b1962a0140a450b3  answer='Your request has been processed. Please '
```

## Decisions I made alone
- **Spans in the stage functions, not the endpoints.** One place, all three routes covered, and the endpoints stay readable. The original bodies were renamed `_retrieve` / `_construct_prompt` / `_infer` / `_execute_mcp_tool`.
- **Request span = the FastAPI server span** (`trace.get_current_span()`). I didn't add a wrapper span. The `/ask` starter span `customer_support.ask` stays, with its attributes switched to T names.
- **Scores:** the retriever computed scores and threw them away. Each doc now carries `"score"`. `poor_retrieval`'s fake doc is scored honestly (it comes out as 0) instead of having no score.
- **Tokens:** `infer` now returns `input_tokens` / `output_tokens` (mock: prompt words/2 and answer words, ×3 for v2; real input from openai/ollama usage). The existing `tokens` total is unchanged, so tests pass. The response JSON gains `input_tokens`, `output_tokens` and `cost_usd`.
- **Mock cost:** `pricing.py` prices `mock` at $0, which would hide the v2 cost regression. Mock is costed as `gpt-4o-mini` (`MOCK_PRICE_AS` env). `gen_ai.request.model` stays `mock`.
- **`mcp.tool_attempts`** is set on each attempt, so it's right even if an attempt raises. Tool spans are siblings under the request span.
- **I didn't reorder `/agent`:** the code runs chat before the tool, so the waterfall shows chat → tool, not tool → chat as in your brief.
- **Only T names on spans.** I briefly added `llm.prompt_chars`, `llm.ttft_ms` and `llm.answer_preview`, then removed them because they aren't in the rulebook. TTFT is available as `result["ttft_ms"]` for Akshat.
- **Logging:** one INFO line per request (`route`, `prompt_version`, redacted question cut to 200 chars) and a WARN on 429. This gives Loki something to correlate and gives the PII audit something to test.
- **Telemetry.py touched** only for the lowercase PAN fix, because that's where `redact()` lives.

## Not verified / stuck
- **Four early `/agent` traces were missing their tool spans** (e.g. `190f8de7b1818270ec334549bb71704e`: 7 spans, `mcp.tool_attempts=1`, no `execute_tool`). All of them were right after a container restart; every later trace is complete (13 spans). The MCP call did happen (uvicorn log). Most likely one export batch was lost during the restart, but I didn't prove that. Worth re-checking after a rebuild.
- Exemplars: no metric instruments exist yet, so nothing to check.
- I didn't check the Grafana UI visually; everything was checked through the Tempo/Loki HTTP APIs.
- The `rag.top_score` threshold (~0.1) is based on a handful of samples.

## For teammates
- **Akshat:** in the spans you have `route`, `prompt_version`, `result["input_tokens"]`, `result["output_tokens"]`, `result["cost_usd"]`, `result["ttft_ms"]` (float ms), `model`, `len(documents)`, `tool_name`, and the attempt count. Model is `"mock"` in mock mode.
- **Hreday:** see the hook above. Answers are blanked/replaced *after* `infer`, so check `result["answer"]` at the hook, not inside the chat span.
- **Khushee:** the `http.url` query-string leak above. Tail-sampling attributes are on the root span: `llm.route`, `llm.prompt_version`, `llm.cost_usd`, `mcp.tool_attempts`, plus span status ERROR for 429.
