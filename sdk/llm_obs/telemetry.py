"""Shared team telemetry: OTel setup, auto-instrumentation, PII redaction, name rulebook.

    from llm_obs.telemetry import setup_telemetry, instrument_app, safe_attr, redact
    from llm_obs import telemetry as T   # T.SPAN_RETRIEVE, T.RAG_DOCS_RETURNED, ...
"""

from __future__ import annotations

import logging
import os
import re
from typing import Any

from opentelemetry import _logs, metrics, trace
from opentelemetry.exporter.otlp.proto.grpc._log_exporter import OTLPLogExporter
from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter
from opentelemetry.instrumentation.logging.handler import LoggingHandler
from opentelemetry.sdk._logs import LoggerProvider
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics._internal.exemplar import TraceBasedExemplarFilter
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import SERVICE_NAME, Resource

from llm_obs import attributes as _a
from llm_obs.tracer import configure

# ---------------------------------------------------------------------------
# Rulebook: span names
# ---------------------------------------------------------------------------
SPAN_RETRIEVE = "rag.retrieve"
SPAN_PROMPT = "prompt.build"
SPAN_CHAT = "chat {model}"  # SPAN_CHAT.format(model=...)
SPAN_TOOL = "execute_tool {tool}"  # SPAN_TOOL.format(tool=...)

# Span attributes (gen_ai.* reused from llm_obs.attributes)
GEN_AI_SYSTEM = _a.GEN_AI_SYSTEM
GEN_AI_OPERATION_NAME = "gen_ai.operation.name"
GEN_AI_REQUEST_MODEL = _a.GEN_AI_REQUEST_MODEL
GEN_AI_USAGE_INPUT_TOKENS = _a.GEN_AI_USAGE_INPUT_TOKENS
GEN_AI_USAGE_OUTPUT_TOKENS = _a.GEN_AI_USAGE_OUTPUT_TOKENS
GEN_AI_TOOL_NAME = "gen_ai.tool.name"
LLM_ROUTE = "llm.route"
LLM_PROMPT_VERSION = "llm.prompt_version"  # "v1" | "v2"
LLM_COST_USD = "llm.cost_usd"  # float
LLM_ANSWER_GROUNDED = "llm.answer_grounded"  # bool
LLM_QUALITY_REASON = "llm.quality_reason"
RAG_DOCS_RETURNED = "rag.docs_returned"  # int
RAG_TOP_SCORE = "rag.top_score"  # float
MCP_TOOL_ATTEMPTS = "mcp.tool_attempts"  # int

# Quality reasons
REASON_EMPTY_ANSWER = "empty_answer"
REASON_NO_DOCS = "no_docs"
REASON_LOW_RETRIEVAL = "low_retrieval"
REASON_UNGROUNDED = "ungrounded"

# Metric names -> the ONLY label keys allowed on them
M_REQUESTS = "llm_requests_total"
M_REQUEST_DURATION = "llm_request_duration_seconds"
M_RETRIEVAL_DURATION = "rag_retrieval_duration_seconds"
M_TTFT = "llm_ttft_seconds"
M_TOKENS = "llm_tokens_total"  # type = "input" | "output"
M_COST = "llm_cost_usd_total"
M_QUALITY_FAILURES = "llm_quality_failures_total"
M_TOOL_ATTEMPTS = "mcp_tool_attempts"

ALLOWED_LABELS: dict[str, frozenset[str]] = {
    M_REQUESTS: frozenset({"route", "prompt_version", "status"}),
    M_REQUEST_DURATION: frozenset({"route", "prompt_version"}),
    M_RETRIEVAL_DURATION: frozenset({"route"}),
    M_TTFT: frozenset({"route", "model"}),
    M_TOKENS: frozenset({"model", "type", "prompt_version"}),
    M_COST: frozenset({"model", "prompt_version"}),
    M_QUALITY_FAILURES: frozenset({"route", "reason", "prompt_version"}),
    M_TOOL_ATTEMPTS: frozenset({"tool"}),
}


def labels(metric: str, **attrs: Any) -> dict[str, Any]:
    """Return attrs if every key is allowed for `metric`, else raise ValueError.

    Use as: counter.add(1, labels(M_REQUESTS, route="/rag", prompt_version="v1", status="ok"))
    """
    bad = set(attrs) - ALLOWED_LABELS[metric]
    if bad:
        raise ValueError(f"labels {sorted(bad)} not allowed on {metric}")
    return attrs


# ---------------------------------------------------------------------------
# PII redaction
# ---------------------------------------------------------------------------
_PII = [
    (re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), "[EMAIL]"),
    # Case-insensitive: users type PANs in lowercase too (found in PII audit).
    (re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b", re.IGNORECASE), "[PAN]"),
    # Aadhaar before phone so a 12-digit run isn't half-eaten as a phone number.
    (re.compile(r"(?<!\d)\d{4}[ -]?\d{4}[ -]?\d{4}(?!\d)"), "[ID]"),
    (re.compile(r"(?<![\w+])(?:\+91[ -]?|0)?[6-9]\d{4}[ -]?\d{5}(?!\d)"), "[PHONE]"),
]


def redact(text: Any) -> Any:
    """Replace emails/phones/PAN/Aadhaar in strings. Non-strings returned unchanged."""
    if not isinstance(text, str):
        return text
    for pattern, repl in _PII:
        text = pattern.sub(repl, text)
    return text


def safe_attr(span: trace.Span, key: str, value: Any) -> None:
    """The only way user-provided data goes onto a span."""
    span.set_attribute(key, redact(value))


class RedactingFilter(logging.Filter):
    """Redacts the log message and stamps trace_id/span_id on every record."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.name.startswith(("opentelemetry", "grpc")):
            return False  # exporter errors must not re-enter the exporter
        record.msg = redact(record.getMessage())
        record.args = None
        ctx = trace.get_current_span().get_span_context()
        record.trace_id = format(ctx.trace_id, "032x") if ctx.is_valid else ""
        record.span_id = format(ctx.span_id, "016x") if ctx.is_valid else ""
        return True


# ---------------------------------------------------------------------------
# Setup
# ---------------------------------------------------------------------------
_state: tuple[trace.Tracer, metrics.Meter, logging.Logger] | None = None


def setup_telemetry(service_name: str) -> tuple[trace.Tracer, metrics.Meter, logging.Logger]:
    """Configure traces, metrics (with exemplars), and logs over OTLP. Idempotent."""
    global _state
    if _state:
        return _state

    endpoint = os.getenv("OTLP_ENDPOINT", "http://localhost:4317")
    resource = Resource.create({SERVICE_NAME: service_name})

    configure(service_name=service_name, otlp_endpoint=endpoint)
    tracer = trace.get_tracer(service_name)

    metrics.set_meter_provider(
        MeterProvider(
            resource=resource,
            metric_readers=[
                PeriodicExportingMetricReader(
                    OTLPMetricExporter(endpoint=endpoint, insecure=True),
                    export_interval_millis=10_000,
                )
            ],
            exemplar_filter=TraceBasedExemplarFilter(),
        )
    )
    meter = metrics.get_meter(service_name)

    log_provider = LoggerProvider(resource=resource)
    log_provider.add_log_record_processor(
        BatchLogRecordProcessor(OTLPLogExporter(endpoint=endpoint, insecure=True))
    )
    _logs.set_logger_provider(log_provider)
    handler = LoggingHandler(level=logging.INFO, logger_provider=log_provider)
    handler.addFilter(RedactingFilter())
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(handler)
    # ponytail: filter only on the OTLP handler; console handlers still see raw text.

    _state = (tracer, meter, logging.getLogger(service_name))
    return _state


def instrument_app(app: Any) -> None:
    """FastAPI server spans + httpx client spans (injects W3C traceparent)."""
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

    FastAPIInstrumentor.instrument_app(app)
    if not HTTPXClientInstrumentor().is_instrumented_by_opentelemetry:
        HTTPXClientInstrumentor().instrument()
