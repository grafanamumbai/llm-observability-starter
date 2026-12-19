"""PII leak audit: send fake PII in many shapes, then grep Tempo and Loki for the raw values.

    uv run python scripts/pii_audit.py

Needs the stack running (app :8000, Grafana :3000 admin/admin). Exit code 1 if anything leaks.
"""

from __future__ import annotations

import base64
import json
import sys
import time
import urllib.parse
import urllib.request

APP = "http://localhost:8000"
GRAFANA = "http://localhost:3000/api/datasources/proxy/uid"
AUTH = {"Authorization": "Basic " + base64.b64encode(b"admin:admin").decode()}

# (label, raw value) - all fake.
PII = [
    ("email", "priya.k@example.org"),
    ("phone +91 spaces", "+91 98201 55443"),
    ("phone dashes", "98201-66554"),
    ("phone 10 digits", "9820188776"),
    ("PAN upper", "QWERT1234Y"),
    ("PAN lower", "asdfg5678h"),
    ("12-digit ID", "4321 8765 2109"),
    ("error request (422)", "err.user@example.net"),
    ("error request (429)", "ratelimit.user@example.net"),
    ("URL query string", "query.user@example.com"),
    ("MCP ticket payload", "ticket.user@example.com"),
]


def http(method: str, url: str, body: dict | None = None, headers: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def send() -> None:
    q = "Help with my refund. Contact me: " + ", ".join(v for _, v in PII[:7])
    for route in ("/ask", "/rag", "/agent"):
        print(route, http("POST", APP + route, {"question": q})[0])
    # 422: question too long -> validation error, PII in body
    print("422", http("POST", APP + "/rag", {"question": PII[7][1] + " x" * 1200})[0])
    # 429: PII on a rate-limited request
    http("POST", APP + "/admin/chaos", {"profile": "rate_limit"})
    print("429", http("POST", APP + "/agent", {"question": f"refund {PII[8][1]}"})[0])
    http("POST", APP + "/admin/chaos", {"profile": None})
    # Query string (no endpoint reads it, but auto-instrumentation may record the URL)
    qs = urllib.parse.urlencode({"email": PII[9][1]})
    print("qs", http("POST", f"{APP}/rag?{qs}", {"question": "refund policy?"})[0])
    # create_ticket: email travels in the MCP request/response bodies
    print("ticket", http("POST", APP + "/agent", {
        "question": "Please escalate my ticket", "customer_email": PII[10][1]})[0])


def tempo_dump(start: int) -> str:
    q = urllib.parse.urlencode({"q": "{}", "limit": 200, "start": start, "end": int(time.time()) + 5})
    _, body = http("GET", f"{GRAFANA}/tempo/api/search?{q}", headers=AUTH)
    ids = [t["traceID"] for t in json.loads(body).get("traces", [])]
    return "\n".join(http("GET", f"{GRAFANA}/tempo/api/traces/{i}", headers=AUTH)[1] for i in ids)


def loki_dump(start: int) -> str:
    q = urllib.parse.urlencode({
        "query": '{service_name="customer-support-demo"}', "limit": 5000,
        "start": f"{start}000000000", "end": f"{int(time.time()) + 5}000000000"})
    return http("GET", f"{GRAFANA}/loki/loki/api/v1/query_range?{q}", headers=AUTH)[1]


def variants(v: str) -> list[str]:
    # Raw, URL-encoded (query strings), and digits-only forms.
    out = {v, urllib.parse.quote(v), urllib.parse.quote_plus(v)}
    digits = "".join(c for c in v if c.isdigit())
    if len(digits) >= 10:
        out.add(digits[-10:])
    return sorted(out)


def main() -> int:
    start = int(time.time()) - 5
    send()
    print("waiting 20s for export...")
    time.sleep(20)
    tempo, loki = tempo_dump(start), loki_dump(start)
    print(f"\n| PII shape | value | Tempo | Loki |\n|---|---|---|---|")
    leaked = False
    for label, v in PII:
        t = any(x in tempo for x in variants(v))
        lk = any(x in loki for x in variants(v))
        leaked |= t or lk
        print(f"| {label} | `{v}` | {'LEAK' if t else 'pass'} | {'LEAK' if lk else 'pass'} |")
    print(f"\n(searched {len(tempo)} bytes of traces, {len(loki)} bytes of logs)")
    return 1 if leaked else 0


if __name__ == "__main__":
    sys.exit(main())
