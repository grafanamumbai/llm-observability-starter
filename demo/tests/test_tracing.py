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


import httpx  # noqa: E402
import pytest  # noqa: E402



@pytest.fixture
def inproc_mcp(monkeypatch):
    """Serve MCP_BASE_URL from the app itself, in-process (TestClient has no real socket)."""
    real_client = httpx.AsyncClient

    def factory(*args, **kwargs):
        kwargs.pop("transport", None)
        return real_client(*args, transport=httpx.ASGITransport(app=app), **kwargs)

    monkeypatch.setattr(server.httpx, "AsyncClient", factory)


def test_agent_single_connected_trace(client, spans, inproc_mcp):
    response = client.post("/agent", json={"question": "What is included in the Pro pricing plan?"})
    assert response.status_code == 200

    finished = spans.get_finished_spans()
    assert len({s.context.trace_id for s in finished}) == 1
    by_name = {s.name: s for s in finished}
    client_span = by_name["mcp.tool lookup_pricing"]
    server_span = by_name["POST /mcp/tools/lookup_pricing"]
    assert "mcp.tool.execute lookup_pricing" in by_name
    assert server_span.parent.span_id == client_span.context.span_id
    assert client_span.start_time < by_name["chat mock"].start_time  # tool before inference


def test_mcp_retry_loop_detected_as_duplicates(client, spans, inproc_mcp):
    client.post("/admin/chaos", json={"profile": "mcp_retry_loop"})
    spans.clear()
    client.post("/agent", json={"question": "Can I get a refund for my recent purchase?"})

    calls = [s for s in spans.get_finished_spans() if s.name.startswith("mcp.tool lookup")]
    assert len(calls) == 3
    assert len({s.attributes["mcp.call.fingerprint"] for s in calls}) == 1
    handler = next(s for s in spans.get_finished_spans() if s.name == "customer_support.agent")
    assert handler.attributes["mcp.calls"] == 3
    assert handler.attributes["mcp.duplicate_calls"] == 2


def test_ticket_email_not_on_spans(client, spans, inproc_mcp):
    client.post(
        "/agent",
        json={"question": "I need help escalating my support ticket.", "customer_email": "sam.wilson@example.com"},
    )
    assert "sam.wilson@example.com" not in _dump(spans)


@pytest.mark.parametrize("question", traffic.QUESTIONS)
@pytest.mark.parametrize("with_pii", [False, True])
def test_traffic_questions_are_healthy_on_agent(client, spans, inproc_mcp, question, with_pii):
    asked = question + (traffic.PII_SUFFIX if with_pii else "")
    assert client.post("/agent", json={"question": asked}).status_code == 200
    handler = next(s for s in spans.get_finished_spans() if s.name == "customer_support.agent")
    assert handler.attributes["llm_obs.answer.outcome"] == "ok"
