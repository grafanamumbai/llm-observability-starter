"""Generate dashboards/json/llm-support-overview.json (run: python3 dashboards/build_dashboard.py).

Panel ids are stable: alert rules link to them (__panelId__), so do not renumber.
"""

from __future__ import annotations

import json
from pathlib import Path

PROM = {"type": "prometheus", "uid": "prometheus"}
TEMPO = {"type": "tempo", "uid": "tempo"}
LOKI = {"type": "loki", "uid": "loki"}
RI = "$__rate_interval"
SVC = 'service_name="customer-support-demo"'

_panels: list[dict] = []
_y = 0


def _target(expr: str, legend: str = "", ref: str = "A", exemplar: bool = False) -> dict:
    return {
        "refId": ref,
        "datasource": PROM,
        "expr": expr,
        "legendFormat": legend or "__auto",
        "exemplar": exemplar,
        "range": True,
    }


def row(title: str) -> None:
    global _y
    _panels.append(
        {"type": "row", "title": title, "collapsed": False, "id": 100 + len(_panels),
         "gridPos": {"x": 0, "y": _y, "w": 24, "h": 1}, "panels": []}
    )
    _y += 1


def panel(pid: int, title: str, targets: list[dict], *, x: int, w: int, h: int = 8,
          kind: str = "timeseries", unit: str = "short", ds: dict = PROM,
          description: str = "", stack: bool = False, extra: dict | None = None) -> None:
    p = {
        "id": pid, "type": kind, "title": title, "description": description,
        "datasource": ds, "targets": targets,
        "gridPos": {"x": x, "y": _y, "w": w, "h": h},
        "fieldConfig": {"defaults": {"unit": unit}, "overrides": []},
        "options": {"legend": {"displayMode": "list", "placement": "bottom", "showLegend": True},
                    "tooltip": {"mode": "multi", "sort": "desc"}},
    }
    if stack:
        p["fieldConfig"]["defaults"]["custom"] = {"stacking": {"mode": "normal"}, "fillOpacity": 60}
    if extra:
        p.update(extra)
    _panels.append(p)


def next_line(h: int = 8) -> None:
    global _y
    _y += h


def stat(pid: int, title: str, expr: str, unit: str, *, x: int, w: int = 6,
         thresholds: list[tuple[str, float | None]] | None = None) -> None:
    steps = [{"color": c, "value": v} for c, v in (thresholds or [("green", None)])]
    panel(pid, title, [_target(expr)], x=x, w=w, h=4, kind="stat", unit=unit,
          extra={"options": {"reduceOptions": {"calcs": ["lastNotNull"]}, "colorMode": "background",
                             "graphMode": "area", "textMode": "value"},
                 "fieldConfig": {"defaults": {"unit": unit, "thresholds": {"mode": "absolute", "steps": steps}},
                                 "overrides": []}})


def quantiles(metric: str, by: str) -> list[dict]:
    return [
        _target(f"histogram_quantile({q}, sum by (le, {by}) (rate({metric}_bucket[{RI}])))",
                f"p{int(q * 100)} {{{{{by}}}}}", ref=chr(65 + i), exemplar=True)
        for i, q in enumerate((0.5, 0.95, 0.99))
    ]


# ---------------------------------------------------------------- headline
row("Now")
stat(22, "Requests / s", "sum(rate(llm_requests_total[1m]))", "reqps", x=0)
stat(23, "Errors (4xx/5xx)",
     '(sum(rate(llm_requests_total{status_class!="2xx"}[2m])) or vector(0)) / sum(rate(llm_requests_total[2m]))',
     "percentunit", x=6, thresholds=[("green", None), ("orange", 0.02), ("red", 0.05)])
stat(24, "Silent failures (HTTP 200, bad answer)",
     'sum(rate(llm_requests_total{status_class="2xx",outcome!="ok"}[2m])) / '
     'sum(rate(llm_requests_total{status_class="2xx"}[2m]))',
     "percentunit", x=12, thresholds=[("green", None), ("orange", 0.05), ("red", 0.10)])
stat(25, "Est. inference cost / hour (INR)", "sum(rate(llm_cost_inr_total[5m])) * 3600",
     "currencyINR", x=18)
next_line(4)

# ---------------------------------------------------------------- RED
row("Requests, errors, latency")
panel(1, "Requests / s by route",
      [_target(f"sum by (route) (rate(llm_requests_total[{RI}]))", "{{route}}")],
      x=0, w=8, unit="reqps")
panel(2, "Error ratio by route (4xx + 5xx)",
      [_target(f'(sum by (route) (rate(llm_requests_total{{status_class!="2xx"}}[{RI}])) '
               f"or 0 * sum by (route) (rate(llm_requests_total[{RI}]))) / "
               f"sum by (route) (rate(llm_requests_total[{RI}]))", "{{route}}")],
      x=8, w=8, unit="percentunit")
panel(3, "Latency p50 / p95 / p99 by route",
      quantiles("llm_request_duration_seconds", "route"), x=16, w=8, unit="s",
      description="Dots are exemplars: click one to open that request's trace.")
next_line()
panel(4, "Pipeline stage latency p95 (where time goes)",
      [_target(f"histogram_quantile(0.95, sum by (le, stage) (rate(llm_stage_duration_seconds_bucket[{RI}])))",
               "{{stage}}", exemplar=True)],
      x=0, w=12, unit="s",
      description="retrieve, prompt, mcp (tool calls), inference. A slow stage names the root cause.")
panel(5, "Time to first token p95 by prompt version",
      [_target(f"histogram_quantile(0.95, sum by (le, prompt_version) (rate(llm_ttft_seconds_bucket[{RI}])))",
               "{{prompt_version}}", exemplar=True)],
      x=12, w=12, unit="s")
next_line()

# ---------------------------------------------------------------- tokens & cost
row("Tokens and cost (estimated)")
panel(6, "Tokens / min by type",
      [_target(f"sum by (token_type) (rate(llm_tokens_total[{RI}])) * 60", "{{token_type}}")],
      x=0, w=8)
panel(7, "Est. cost / min (USD and INR)",
      [_target(f"sum(rate(llm_cost_usd_total[{RI}])) * 60", "USD"),
       _target(f"sum(rate(llm_cost_inr_total[{RI}])) * 60", "INR", ref="B")],
      x=8, w=8, unit="short",
      description="Mock tokens priced as gpt-4o-mini (MOCK_PRICE_MODEL); INR = USD x USD_INR_RATE.")
panel(8, "Est. cost per request by prompt version (USD)",
      [_target('sum by (prompt_version) (rate(llm_cost_usd_total[5m])) / '
               'sum by (prompt_version) (rate(llm_requests_total{status_class="2xx"}[5m]))',
               "{{prompt_version}}")],
      x=16, w=8, unit="currencyUSD")
next_line()

# ---------------------------------------------------------------- quality
row("Answer quality (silent failures)")
panel(9, "Answer outcome by route",
      [_target(f"sum by (route, outcome) (rate(llm_requests_total[{RI}]))", "{{route}} {{outcome}}")],
      x=0, w=8, unit="reqps", stack=True,
      description="ok | empty | unanswered (deflection) | ungrounded (not supported by context) | "
                  "off_topic (does not address the question) | error")
panel(10, "Silent-failure ratio (HTTP 200 with a bad answer)",
      [_target(f'sum by (route) (rate(llm_requests_total{{status_class="2xx",outcome!="ok"}}[{RI}])) / '
               f'sum by (route) (rate(llm_requests_total{{status_class="2xx"}}[{RI}]))', "{{route}}")],
      x=8, w=8, unit="percentunit")
panel(11, "Answer grounding p10 / p50 by route",
      [_target(f"histogram_quantile(0.1, sum by (le, route) (rate(llm_answer_grounding_bucket[{RI}])))",
               "p10 {{route}}"),
       _target(f"histogram_quantile(0.5, sum by (le, route) (rate(llm_answer_grounding_bucket[{RI}])))",
               "p50 {{route}}", ref="B")],
      x=16, w=8, unit="percentunit",
      description="Share of the answer's content found in the retrieved documents / tool result.")
next_line()
panel(12, "Retrieval relevance (top score p50) and low-relevance retrievals / s",
      [_target(f"histogram_quantile(0.5, sum by (le, route) (rate(rag_retrieval_top_score_bucket[{RI}])))",
               "top score p50 {{route}}"),
       _target(f"sum by (route) (rate(rag_retrieval_low_relevance_total[{RI}])) "
               f"or 0 * sum by (route) (rate(rag_retrieval_top_score_count[{RI}]))",
               "low relevance/s {{route}}", ref="B")],
      x=0, w=8)
panel(13, "MCP tool calls per agent request, and duplicate calls / s",
      [_target(f"sum(rate(mcp_calls_per_request_sum[{RI}])) / sum(rate(mcp_calls_per_request_count[{RI}]))",
               "avg calls / request"),
       _target(f"sum(rate(mcp_duplicate_calls_total[{RI}])) or vector(0)", "duplicate calls / s", ref="B")],
      x=8, w=8,
      description="A duplicate is the same tool with the same arguments again in one request: a retry loop.")
panel(14, "Prompt version comparison",
      [_target('sum by (prompt_version) (rate(llm_tokens_total[5m])) / '
               'sum by (prompt_version) (rate(llm_requests_total{status_class="2xx"}[5m]))',
               "tokens/request {{prompt_version}}"),
       _target('histogram_quantile(0.95, sum by (le, prompt_version) (rate(llm_request_duration_seconds_bucket[5m])))',
               "p95 s {{prompt_version}}", ref="B"),
       _target('sum by (prompt_version) (rate(llm_requests_total{outcome!="ok"}[5m])) / '
               'sum by (prompt_version) (rate(llm_requests_total[5m]))',
               "non-ok ratio {{prompt_version}}", ref="C")],
      x=16, w=8)
next_line()

# ---------------------------------------------------------------- traces & logs
row("Traces and logs")
panel(15, "Recent kept traces (click a trace ID)",
      [{"refId": "A", "datasource": TEMPO, "queryType": "traceql", "limit": 20, "tableType": "traces",
        "query": '{resource.service.name="customer-support-demo" && span.llm_obs.route=~"/(ask|rag|agent)"}'}],
      x=0, w=12, h=10, kind="table", ds=TEMPO,
      description="Kept by tail sampling: every errored, slow, low-quality, looping or non-v1 trace, "
                  "plus 10% of healthy ones.")
panel(16, "Problem requests (WARN logs, linked to traces)",
      [{"refId": "A", "datasource": LOKI,
        "expr": f'{{{SVC}}} |= "llm_request_completed" | severity_text="WARN"'}],
      x=12, w=12, h=10, kind="logs", ds=LOKI,
      extra={"options": {"showTime": True, "enableLogDetails": True, "sortOrder": "Descending",
                         "wrapLogMessage": False}})
next_line(10)

# ---------------------------------------------------------------- sampling
row("Sampling savings (tail sampling in the collector)")
panel(17, "Spans / s: received vs sent to Tempo",
      [_target('sum(rate(otelcol_receiver_accepted_spans_total{receiver="otlp"}[$__rate_interval]))', "received"),
       _target('sum(rate(otelcol_exporter_sent_spans_total{exporter="otlp_http/traces"}[$__rate_interval]))',
               "sent to Tempo", ref="B")],
      x=0, w=8)
panel(18, "Trace bytes saved",
      [_target('1 - sum(rate(otelcol_processor_batch_batch_send_size_bytes_sum{processor="batch/traces-out"}[5m])) / '
               'sum(rate(otelcol_processor_batch_batch_send_size_bytes_sum{processor="batch/traces-in"}[5m]))',
               "bytes saved"),
       _target('1 - sum(rate(otelcol_exporter_sent_spans_total{exporter="otlp_http/traces"}[5m])) / '
               'sum(rate(otelcol_receiver_accepted_spans_total{receiver="otlp"}[5m]))',
               "spans saved", ref="B")],
      x=8, w=8, unit="percentunit")
panel(19, "Traces kept, by sampling policy",
      [_target('sum by (policy) (rate(otelcol_processor_tail_sampling_count_traces_sampled_total{sampled="true"}[$__rate_interval]))',
               "{{policy}}")],
      x=16, w=8, stack=True)
next_line()

# ---------------------------------------------------------------- alerts & notes
row("Alerts")
panel(20, "Alert rules (LLM Support)", [], x=0, w=16, kind="alertlist", ds=None,
      extra={"options": {"viewMode": "list", "groupMode": "default", "maxItems": 20, "sortOrder": 1,
                         "stateFilter": {"firing": True, "pending": True, "normal": True, "error": True,
                                         "noData": False},
                         "folder": {"title": "LLM Support"}, "showInstances": True}})
panel(21, "Notes", [], x=16, w=8, kind="text", ds=None,
      extra={"options": {"mode": "markdown", "content": (
          "**Cost is estimated**: mock tokens are priced as `gpt-4o-mini`; INR uses `USD_INR_RATE`.\n\n"
          "**Exemplars**: healthy traces are sampled at 10%, so some healthy dots may not open a trace. "
          "Outliers (slow, failed, low-quality) are always kept, so their dots always resolve.\n\n"
          "**Outcomes** are judged from content, not from known fault strings.")}})
next_line()

dashboard = {
    "uid": "llm-support",
    "title": "LLM Support — Overview",
    "tags": ["llm", "track4"],
    "timezone": "browser",
    "schemaVersion": 39,
    "time": {"from": "now-1h", "to": "now"},
    "refresh": "10s",
    "editable": True,
    "panels": _panels,
}

out = Path(__file__).parent / "json" / "llm-support-overview.json"
out.parent.mkdir(exist_ok=True)
out.write_text(json.dumps(dashboard, indent=2) + "\n")
print(f"wrote {out} ({len(_panels)} panels)")
