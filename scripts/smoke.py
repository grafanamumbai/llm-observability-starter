"""Smoke test: hit every route, a PII request, and every planted fault once.

    uv run python scripts/smoke.py [--base http://localhost:8000]

Prints: request | HTTP status | trace ID. The trace ID comes from the X-Trace-Id
response header the app sets (demo/demo/server.py: trace_id_header). Paste it into
Grafana -> Explore -> Tempo -> TraceQL, or open
http://localhost:3000/explore and search by trace ID.
Chaos is always reset afterwards, even on failure.
"""

from __future__ import annotations

import argparse
import json
import urllib.error
import urllib.request

PII_Q = "Refund please. I'm priya.k@example.org, +91 98201 55443, PAN asdfg5678h"

# (label, chaos profile or None, route, question)
CASES = [
    ("ask (baseline)", None, "/ask", "Can I get a refund for my recent purchase?"),
    ("rag (baseline)", None, "/rag", "How long does a billing issue take to resolve?"),
    ("agent (baseline)", None, "/agent", "What is included in the Pro pricing plan?"),
    ("PII in prompt", None, "/rag", PII_Q),
    ("no-docs question", None, "/rag", "zzz qqq"),
    ("fault: slow_rag", "slow_rag", "/rag", "Can you explain your refund policy?"),
    ("fault: poor_retrieval", "poor_retrieval", "/rag", "Can you explain your refund policy?"),
    ("fault: rate_limit", "rate_limit", "/ask", "Can I get a refund?"),
    ("fault: mcp_retry_loop", "mcp_retry_loop", "/agent", "I need help escalating my ticket."),
    ("fault: silent_bad", "silent_bad", "/rag", "Can you explain your refund policy?"),
    ("fault: v2_regression", "v2_regression", "/ask", "Can you explain your refund policy?"),
]


def post(base: str, path: str, body: dict) -> tuple[int, str, dict]:
    req = urllib.request.Request(
        base + path, data=json.dumps(body).encode(), method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.headers.get("X-Trace-Id", "-"), json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("X-Trace-Id", "-"), {}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://localhost:8000")
    base = ap.parse_args().base

    rows = []
    try:
        for label, chaos, route, question in CASES:
            post(base, "/admin/chaos", {"profile": chaos})
            status, tid, body = post(base, route, {"question": question})
            note = ""
            if body:
                note = f"answer={body.get('answer', '')[:40]!r}"
                if "mcp_calls" in body:
                    note += f" mcp_calls={body['mcp_calls']}"
            rows.append((label, route, status, tid, note))
    finally:
        post(base, "/admin/chaos", {"profile": None})

    print(f"{'request':24} {'route':7} {'status':6} {'trace_id':32}  note")
    for label, route, status, tid, note in rows:
        print(f"{label:24} {route:7} {status:<6} {tid:32}  {note}")


if __name__ == "__main__":
    main()
