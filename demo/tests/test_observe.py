from demo import traffic

ALLOWED = {
    "route": {"/ask", "/rag", "/agent"},
    "prompt_version": {"v1", "v2", "other"},
    "model": {"mock", "other"},
    "status_class": {"2xx", "4xx", "5xx"},
    "outcome": {"ok", "empty", "unanswered", "ungrounded", "off_topic", "error"},
    "tool": {"lookup_policy", "lookup_pricing", "create_ticket", "other"},
    "token_type": {"input", "output"},
    "stage": {"retrieve", "prompt", "mcp", "inference"},
}


def _handler_span(spans, name):
    return next(s for s in spans.get_finished_spans() if s.name == name)


def test_rag_handler_span_has_quality_and_scrubbed_question(client, spans):
    response = client.post("/rag", json={"question": traffic.QUESTIONS[0] + " a@b.co"})
    assert response.status_code == 200

    span = _handler_span(spans, "customer_support.rag")
    assert span.attributes["llm_obs.answer.outcome"] == "ok"
    assert span.attributes["llm_obs.answer.grounding"] > 0.6
    assert span.attributes["llm_obs.question"].endswith("[REDACTED_EMAIL]")


def test_rejected_request_is_observed(client, spans, logs, metric_points):
    client.post("/admin/chaos", json={"profile": "rate_limit"})
    assert client.post("/ask", json={"question": "Can I get a refund?"}).status_code == 429

    assert _handler_span(spans, "customer_support.ask").attributes["llm_obs.answer.outcome"] == "error"
    points = metric_points()["llm.requests"]
    assert any(p.attributes["status_class"] == "4xx" and p.attributes["outcome"] == "error" for p in points)
    warn = [r.log_record for r in logs.get_finished_logs() if r.log_record.severity_text == "WARN"]
    assert warn and warn[-1].attributes["route"] == "/ask"


def test_metric_labels_bounded(client, metric_points):
    client.post("/ask", json={"question": "refund?", "prompt_version": "v9-" + "x" * 500})
    client.post("/rag", json={"question": traffic.QUESTIONS[2]})

    collected = metric_points()
    assert {"llm.requests", "llm.request.duration", "llm.answer.grounding"} <= collected.keys()
    for name, points in collected.items():
        if not name.startswith(("llm.", "rag.", "mcp.")):
            continue
        for point in points:
            for key, value in point.attributes.items():
                assert key in ALLOWED, (name, key)
                assert value in ALLOWED[key], (name, key, value)


def test_no_chaos_profile_recorded(client, spans, logs):
    client.post("/admin/chaos", json={"profile": "poor_retrieval"})
    client.post("/rag", json={"question": "refund?"})

    assert logs.get_finished_logs(), "request log was not emitted"
    keys = [k for s in spans.get_finished_spans() for k in (s.attributes or {})]
    keys += [k for r in logs.get_finished_logs() for k in (r.log_record.attributes or {})]
    assert not [k for k in keys if "chaos" in k]
