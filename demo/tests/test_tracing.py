import json

from fastapi.testclient import TestClient

from demo import server, traffic
from demo.server import app

RAW_PII = ("alex.sharma@example.com", "9876543210", "ABCDE1234F", "a@b.co", "demo-user", "demo-session")


def _dump(spans) -> str:
    parts = []
    for span in spans.get_finished_spans():
        parts.append(json.dumps(dict(span.attributes or {}), default=str))
        parts.append(repr(span.status.description))
        for event in span.events:
            parts.append(json.dumps(dict(event.attributes or {}), default=str))
    return "\n".join(parts)


def test_rag_span_tree(client, spans):
    assert client.post("/rag", json={"question": traffic.QUESTIONS[0]}).status_code == 200

    finished = spans.get_finished_spans()
    assert len({s.context.trace_id for s in finished}) == 1
    names = {s.name for s in finished}
    assert {"POST /rag", "customer_support.rag", "rag.retrieve", "prompt.build", "chat mock"} <= names

    chat = next(s for s in finished if s.name == "chat mock")
    assert chat.attributes["gen_ai.operation.name"] == "chat"
    assert chat.attributes["gen_ai.usage.input_tokens"] > 0
    assert chat.attributes["llm_obs.cost_usd"] > 0
    assert "llm_obs.prompt" not in chat.attributes


def test_no_raw_pii_on_spans(client, spans):
    question = traffic.QUESTIONS[0] + traffic.PII_SUFFIX
    for route in ("/ask", "/rag"):
        client.post(route, json={"question": question})

    dumped = _dump(spans)
    assert "[REDACTED_EMAIL]" in dumped
    for raw in RAW_PII:
        assert raw not in dumped, raw


def test_no_pii_on_error_paths(spans, monkeypatch):
    with TestClient(app, raise_server_exceptions=False) as client:
        assert client.post("/ask", json={"question": "x" * 2001 + " a@b.co"}).status_code == 422

        async def boom(prompt, prompt_version="v1"):
            raise RuntimeError("boom a@b.co +91-9876543210")

        monkeypatch.setattr(server, "infer", boom)
        assert client.post("/rag", json={"question": "refund a@b.co"}).status_code == 500

    dumped = _dump(spans)
    assert "boom" in dumped  # the exception was recorded...
    for raw in RAW_PII:
        assert raw not in dumped, raw  # ...without its PII


def test_stage_durations_recorded(client, metric_points):
    client.post("/rag", json={"question": traffic.QUESTIONS[1]})
    stages = {
        p.attributes["stage"]
        for p in metric_points()["llm.stage.duration"]
        if p.attributes["route"] == "/rag"
    }
    assert {"retrieve", "prompt", "inference"} <= stages
