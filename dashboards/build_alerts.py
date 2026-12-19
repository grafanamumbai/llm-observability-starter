"""Generate dashboards/provisioning/alerting/llm-alerts.yaml (run: python3 dashboards/build_alerts.py).

Every rule:
  * judges symptoms from metrics the app derives from request content (never the chaos switch);
  * has a noise guard: a minimum request volume in the window, so low traffic cannot page;
  * links to the dashboard panel and to Explore pre-filled with the matching TraceQL and LogQL.

Links use --base-url (default http://localhost:3000). Grafana does not expand
environment variables in alerting provisioning files, so a deployment reachable at
another address generates its own copy, e.g.:

    python3 dashboards/build_alerts.py --base-url http://<vm-ip>:3000 --out /path/llm-alerts.yaml

and mounts it over /otel-lgtm/grafana/conf/provisioning/alerting/llm-alerts.yaml.
"""

from __future__ import annotations

import argparse
import json
import urllib.parse
from pathlib import Path

DASHBOARD_UID = "llm-support"
_args = argparse.ArgumentParser(description=__doc__)
_args.add_argument("--base-url", default="http://localhost:3000")
_args.add_argument("--out", type=Path, default=Path(__file__).parent / "provisioning" / "alerting" / "llm-alerts.yaml")
ARGS = _args.parse_args()
BASE = ARGS.base_url.rstrip("/")
LOGS = '{service_name="customer-support-demo"} |= "llm_request_completed"'

W = "[2m]"  # alert window


def explore(datasource: str, query: str, query_type: str | None = None) -> str:
    q: dict = {"refId": "A", "datasource": {"type": datasource, "uid": datasource}}
    if datasource == "tempo":
        q.update({"queryType": "traceql", "query": query, "limit": 20, "tableType": "traces"})
    else:
        q.update({"expr": query})
    panes = {"a": {"datasource": datasource, "queries": [q], "range": {"from": "now-30m", "to": "now"}}}
    return f"{BASE}/explore?schemaVersion=1&orgId=1&panes=" + urllib.parse.quote(
        json.dumps(panes, separators=(",", ":")), safe=""
    )


def prom(ref: str, expr: str) -> dict:
    return {
        "refId": ref,
        "relativeTimeRange": {"from": 3600, "to": 0},
        "datasourceUid": "prometheus",
        "model": {"refId": ref, "expr": expr, "instant": True, "range": False,
                  "intervalMs": 1000, "maxDataPoints": 43200},
    }


def threshold(ref: str, source: str, gt: float) -> dict:
    return {
        "refId": ref,
        "datasourceUid": "__expr__",
        "model": {"refId": ref, "type": "threshold", "expression": source,
                  "conditions": [{"evaluator": {"type": "gt", "params": [gt]}}]},
    }


def math(ref: str, expression: str) -> dict:
    return {"refId": ref, "datasourceUid": "__expr__",
            "model": {"refId": ref, "type": "math", "expression": expression}}


def rule(uid: str, title: str, data: list[dict], condition: str, *, panel: int, severity: str,
         summary: str, description: str, traceql: str, logql: str) -> dict:
    return {
        "uid": uid,
        "title": title,
        "condition": condition,
        "data": data,
        "for": "1m",
        "noDataState": "OK",
        "execErrState": "Error",
        "isPaused": False,
        "labels": {"severity": severity, "team": "llm-support"},
        "annotations": {
            "summary": summary,
            "description": description,
            "__dashboardUid__": DASHBOARD_UID,
            "__panelId__": str(panel),
            "dashboard_url": f"{BASE}/d/{DASHBOARD_UID}?viewPanel={panel}",
            "traces_url": explore("tempo", traceql),
            "logs_url": explore("loki", logql),
        },
    }


def per_route_ratio(bad: str, total: str, guard_metric: str, guard: int) -> str:
    return (
        f"(sum by (route) (increase({bad}{W})) / sum by (route) (increase({total}{W}))) "
        f"and on(route) (sum by (route) (increase({guard_metric}{W})) >= {guard})"
    )


NON_V1 = 'prompt_version!="v1"'
V1_BASE = "[1h]"  # baseline window for v1; background traffic is always v1


def v1_ratio(num: str, den: str) -> str:
    return f'(sum(increase({num}{{prompt_version="v1"}}{V1_BASE})) / sum(increase({den}{V1_BASE})))'


REQ_V1_2XX = 'llm_requests_total{prompt_version="v1",status_class="2xx"}'
COST_BASE = v1_ratio("llm_cost_usd_total", REQ_V1_2XX)
TOKENS_BASE = v1_ratio("llm_tokens_total", REQ_V1_2XX)

rules = [
    rule(
        "llm-silent-200", "Silent HTTP 200 failures",
        [prom("A", per_route_ratio('llm_requests_total{status_class="2xx",outcome!="ok"}',
                                   'llm_requests_total{status_class="2xx"}', "llm_requests_total", 10)),
         threshold("C", "A", 0.10)],
        "C", panel=10, severity="critical",
        summary="{{ $labels.route }}: {{ humanizePercentage $values.A.Value }} of HTTP 200 answers are bad",
        description=("Answers returned with HTTP 200 are empty, deflections, not supported by the retrieved "
                     "context (ungrounded) or do not address the question (off_topic). Check the outcome mix "
                     "(panel 9) and grounding (panel 11); open the traces to see which stage produced it."),
        traceql='{span.llm_obs.answer.outcome=~"empty|unanswered|ungrounded|off_topic"}',
        logql=f'{LOGS} | outcome!="ok"',
    ),
    rule(
        "llm-poor-retrieval", "Poor retrieval quality",
        [prom("A", per_route_ratio("rag_retrieval_low_relevance_total",
                                   "rag_retrieval_top_score_count", "rag_retrieval_top_score_count", 10)),
         threshold("C", "A", 0.20)],
        "C", panel=12, severity="warning",
        summary="{{ $labels.route }}: {{ humanizePercentage $values.A.Value }} of retrievals are off-topic",
        description=("Retrieved documents barely match the question (rag.top_score below threshold). "
                     "Answers built on them become ungrounded or deflect. Check rag.document_ids on the traces."),
        traceql="{span.rag.low_relevance=true}",
        logql=f'{LOGS} | top_score < 0.05',
    ),
    rule(
        "llm-mcp-loop", "MCP tool retry loop",
        [prom("A", f"(sum(increase(mcp_calls_per_request_sum{W})) / sum(increase(mcp_calls_per_request_count{W}))) "
                   f"and on() (sum(increase(mcp_calls_per_request_count{W})) >= 5)"),
         prom("B", f"((sum(increase(mcp_duplicate_calls_total{W})) or vector(0)) / "
                   f"sum(increase(mcp_calls_per_request_count{W}))) "
                   f"and on() (sum(increase(mcp_calls_per_request_count{W})) >= 5)"),
         math("C", "($A > 1.5) || ($B > 0.2)")],
        "C", panel=13, severity="critical",
        summary="Agent requests make {{ humanize $values.A.Value }} MCP calls on average",
        description=("The agent repeats the same MCP tool call (same tool, same arguments) within one request. "
                     "Each repeat adds latency and tool load. Traces show the repeated mcp.tool spans and their "
                     "shared mcp.call.fingerprint."),
        traceql="{span.mcp.duplicate_calls>=1}",
        logql=f"{LOGS} | mcp_duplicate_calls > 0",
    ),
    rule(
        "llm-prompt-regression", "Prompt version regression",
        [prom("A", (
            "count by (prompt_version) ("
            # cost per request vs v1
            f"(sum by (prompt_version) (increase(llm_cost_usd_total{{{NON_V1}}}{W})) / "
            f"sum by (prompt_version) (increase(llm_requests_total{{{NON_V1},status_class=\"2xx\"}}{W}))"
            f" > on() group_left 1.5 * {COST_BASE})"
            # tokens per request vs v1
            f" or (sum by (prompt_version) (increase(llm_tokens_total{{{NON_V1}}}{W})) / "
            f"sum by (prompt_version) (increase(llm_requests_total{{{NON_V1},status_class=\"2xx\"}}{W}))"
            f" > on() group_left 1.5 * {TOKENS_BASE})"
            # bad-answer ratio vs v1
            f" or (sum by (prompt_version) (increase(llm_requests_total{{{NON_V1},outcome!=\"ok\"}}{W})) / "
            f"sum by (prompt_version) (increase(llm_requests_total{{{NON_V1}}}{W}))"
            f" > on() group_left() (0.2 + ((sum(increase(llm_requests_total{{prompt_version=\"v1\",outcome!=\"ok\"}}{V1_BASE})) or vector(0)) "
            f"/ sum(increase(llm_requests_total{{prompt_version=\"v1\"}}{V1_BASE})))))"
            # latency vs v1
            f" or (histogram_quantile(0.95, sum by (le, prompt_version) (increase(llm_request_duration_seconds_bucket{{{NON_V1}}}{W})))"
            f" > on() group_left 1.5 * histogram_quantile(0.95, sum by (le) (increase(llm_request_duration_seconds_bucket{{prompt_version=\"v1\"}}{V1_BASE}))))"
            f") and on(prompt_version) (sum by (prompt_version) (increase(llm_requests_total{{{NON_V1}}}{W})) >= 10)"
        )),
         threshold("C", "A", 0)],
        "C", panel=14, severity="warning",
        summary="Prompt {{ $labels.prompt_version }} is worse than v1 ({{ $values.A.Value }} signal(s): cost, tokens, answer quality or latency)",
        description=("A non-v1 prompt version is serving traffic and is worse than the v1 baseline (last hour) on "
                     "cost or tokens per request (>1.5x), bad-answer ratio (+20 points) or p95 latency (>1.5x). "
                     "Compare versions on panel 14."),
        traceql='{span.prompt.version!="v1" && span.llm_obs.route=~"/(ask|rag|agent)"}',
        logql=f'{LOGS} | prompt_version!="v1"',
    ),
    rule(
        "llm-error-burst", "Error / 429 burst",
        [prom("A", per_route_ratio('llm_requests_total{status_class!="2xx"}', "llm_requests_total",
                                   "llm_requests_total", 10)),
         threshold("C", "A", 0.05)],
        "C", panel=2, severity="critical",
        summary="{{ $labels.route }}: {{ humanizePercentage $values.A.Value }} of requests fail (4xx/5xx)",
        description=("Requests are rejected or failing. Check http.response.status_code on the traces "
                     "(429 = rate limited, 5xx = server or tool failure)."),
        traceql="{span.http.response.status_code>=400}",
        logql=f"{LOGS} | status_code >= 400",
    ),
    rule(
        "llm-latency-p95", "p95 latency above 2 s",
        [prom("A", f"histogram_quantile(0.95, sum by (le, route) (rate(llm_request_duration_seconds_bucket{W}))) "
                   f"and on(route) (sum by (route) (increase(llm_requests_total{W})) >= 10)"),
         threshold("C", "A", 2)],
        "C", panel=3, severity="warning",
        summary="{{ $labels.route }}: p95 latency {{ humanizeDuration $values.A.Value }}",
        description="End-to-end latency is high. The 'Pipeline stage slow' alert and panel 4 show which stage.",
        traceql='{resource.service.name="customer-support-demo" && span.llm_obs.route=~"/(ask|rag|agent)" && duration>2s}',
        logql=f"{LOGS} | duration_ms > 2000",
    ),
    rule(
        "llm-stage-slow", "Pipeline stage slow",
        [prom("A", f"histogram_quantile(0.95, sum by (le, stage) (rate(llm_stage_duration_seconds_bucket{W}))) "
                   f"and on() (sum(increase(llm_requests_total{W})) >= 20)"),
         threshold("C", "A", 1.5)],
        "C", panel=4, severity="warning",
        summary="Stage {{ $labels.stage }}: p95 {{ humanizeDuration $values.A.Value }}",
        description=("One pipeline stage (retrieve, prompt, mcp, inference) is slow; that stage is the root "
                     "cause of the latency. Open the traces and compare span durations."),
        traceql='{name=~"rag.retrieve|prompt.build|chat .*|mcp.tool .*" && duration>1500ms}',
        logql=f"{LOGS} | duration_ms > 1500",
    ),
]

doc = {
    "apiVersion": 1,
    "groups": [{"orgId": 1, "name": "llm-support", "folder": "LLM Support", "interval": "1m", "rules": rules}],
}

out = ARGS.out
out.parent.mkdir(parents=True, exist_ok=True)
# JSON is valid YAML; generated, so keep it machine-exact.
out.write_text("# Generated by dashboards/build_alerts.py - edit that file, not this one.\n"
               + json.dumps(doc, indent=2) + "\n")
print(f"wrote {out} ({len(rules)} rules)")
