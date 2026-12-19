"""Per-request observation: handler span, quality attributes, bounded metrics, one log.

Everything recorded here is either a bounded enum (see demo.quality) or scrubbed
of PII. Metrics are recorded while the request span is current, so histogram
points carry exemplars that link to the trace.
"""

from __future__ import annotations

import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from fastapi import HTTPException
from opentelemetry import metrics, trace
from opentelemetry.trace import Span, Status, StatusCode

from llm_obs import attributes as attrs
from llm_obs.pricing import usd_to_inr
from llm_obs.redact import record_exception_redacted, redact, safe_attrs

from .quality import (
    answer_relevance,
    clamp_model,
    clamp_prompt_version,
    clamp_tool,
    classify_outcome,
    grounding_score,
    is_low_relevance,
    status_class,
)

SERVICE = "customer-support-demo"
QUESTION_MAX_CHARS = 200
STAGES = ("retrieve", "prompt", "mcp", "inference")

tracer = trace.get_tracer(SERVICE)
meter = metrics.get_meter(SERVICE)
log = logging.getLogger("llm_obs.requests")

_LATENCY_BUCKETS = [0.05, 0.1, 0.25, 0.5, 1, 2, 3, 5, 10]

REQUESTS = meter.create_counter("llm.requests", unit="{request}", description="Requests by outcome")
REQUEST_DURATION = meter.create_histogram(
    "llm.request.duration", unit="s", explicit_bucket_boundaries_advisory=_LATENCY_BUCKETS
)
STAGE_DURATION = meter.create_histogram(
    "llm.stage.duration", unit="s", explicit_bucket_boundaries_advisory=_LATENCY_BUCKETS
)
TTFT = meter.create_histogram(
    "llm.ttft", unit="s", explicit_bucket_boundaries_advisory=[0.05, 0.1, 0.2, 0.4, 0.8, 1.5, 3]
)
TOKENS = meter.create_counter("llm.tokens", unit="{token}")
COST_USD = meter.create_counter("llm.cost.usd", description="Estimated inference cost, USD")
COST_INR = meter.create_counter("llm.cost.inr", description="Estimated inference cost, INR")
GROUNDING = meter.create_histogram(
    "llm.answer.grounding",
    explicit_bucket_boundaries_advisory=[0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1],
)
RETRIEVAL_SCORE = meter.create_histogram(
    "rag.retrieval.top_score",
    explicit_bucket_boundaries_advisory=[0, 0.05, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.8, 1],
)
LOW_RELEVANCE = meter.create_counter("rag.retrieval.low_relevance")
MCP_CALLS = meter.create_counter("mcp.tool.calls")
MCP_CALLS_PER_REQUEST = meter.create_histogram(
    "mcp.calls_per_request", explicit_bucket_boundaries_advisory=[1, 2, 3, 5]
)
MCP_DUPLICATES = meter.create_counter("mcp.duplicate_calls")


@dataclass
class RequestObservation:
    """What a request handler learned; turned into telemetry when the request ends."""

    route: str
    prompt_version: str
    question: str = ""  # already scrubbed
    status_code: int = 200
    answer: str | None = None
    context: list[str] = field(default_factory=list)
    documents_count: int = 0
    top_score: float | None = None
    mcp_calls: int = 0
    mcp_duplicate_calls: int = 0
    tool_name: str | None = None
    cost_usd: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0

    @property
    def grounding(self) -> float:
        return grounding_score(self.answer or "", self.context)

    @property
    def relevance(self) -> float:
        return answer_relevance(self.question, self.answer or "")

    @property
    def outcome(self) -> str:
        return classify_outcome(self.answer, self.grounding, self.relevance, self.status_code)


@asynccontextmanager
async def observe_request(
    route: str, prompt_version: str | None, question: str
) -> AsyncIterator[RequestObservation]:
    """Wrap one request in a handler span and record its outcome on exit."""
    obs = RequestObservation(
        route=route,
        prompt_version=clamp_prompt_version(prompt_version),
        question=redact(question)[:QUESTION_MAX_CHARS],
    )
    started = time.perf_counter()
    with tracer.start_as_current_span(
        f"customer_support.{route.strip('/')}",
        record_exception=False,
        set_status_on_exception=False,
    ) as span:
        span.set_attributes(
            safe_attrs(
                {
                    attrs.LLM_OBS_ROUTE: route,
                    attrs.PROMPT_VERSION: obs.prompt_version,
                    attrs.LLM_OBS_QUESTION: obs.question,
                }
            )
        )
        try:
            yield obs
        except HTTPException as exc:
            obs.status_code = exc.status_code
            if exc.status_code >= 500:
                span.set_status(Status(StatusCode.ERROR, f"HTTP {exc.status_code}"))
            raise
        except Exception as exc:
            obs.status_code = 500
            record_exception_redacted(span, exc)
            raise
        finally:
            _finish(span, obs, time.perf_counter() - started)


def _finish(span: Span, obs: RequestObservation, duration_s: float) -> None:
    outcome = obs.outcome
    quality: dict[str, object] = {
        attrs.LLM_OBS_ANSWER_OUTCOME: outcome,
        attrs.MCP_CALLS: obs.mcp_calls,
        attrs.MCP_DUPLICATE_CALLS: obs.mcp_duplicate_calls,
        attrs.LLM_OBS_COST_USD: obs.cost_usd,
        attrs.LLM_OBS_COST_MICRO_USD: round(obs.cost_usd * 1_000_000),
        "http.response.status_code": obs.status_code,
    }
    if obs.answer is not None:
        quality[attrs.LLM_OBS_ANSWER_GROUNDING] = round(obs.grounding, 3)
    if obs.top_score is not None:
        quality[attrs.RAG_TOP_SCORE] = round(obs.top_score, 3)
        quality[attrs.RAG_LOW_RELEVANCE] = is_low_relevance(obs.top_score)
    span.set_attributes(safe_attrs(quality))

    labels = {
        "route": obs.route,
        "prompt_version": obs.prompt_version,
        "status_class": status_class(obs.status_code),
    }
    REQUESTS.add(1, {**labels, "outcome": outcome})
    REQUEST_DURATION.record(duration_s, labels)
    if obs.answer is not None and obs.status_code < 400:
        GROUNDING.record(obs.grounding, {"route": obs.route, "prompt_version": obs.prompt_version})
    if obs.mcp_calls > 0:
        MCP_CALLS_PER_REQUEST.record(obs.mcp_calls, {"tool": clamp_tool(obs.tool_name)})

    level = logging.INFO if outcome == "ok" else logging.WARNING
    log.log(
        level,
        "llm_request_completed",
        extra={
            "route": obs.route,
            "prompt_version": obs.prompt_version,
            "outcome": outcome,
            "grounding": round(obs.grounding, 3),
            "status_code": obs.status_code,
            "duration_ms": round(duration_s * 1000, 1),
            "input_tokens": obs.input_tokens,
            "output_tokens": obs.output_tokens,
            "cost_usd": obs.cost_usd,
            "top_score": obs.top_score,
            "mcp_calls": obs.mcp_calls,
            "mcp_duplicate_calls": obs.mcp_duplicate_calls,
            "tool": obs.tool_name,
            "question": obs.question,
        },
    )


def record_stage(route: str, stage: str, seconds: float) -> None:
    STAGE_DURATION.record(seconds, {"route": route, "stage": stage})


def record_inference(
    route: str,
    prompt_version: str,
    model: str,
    ttft_s: float,
    input_tokens: int,
    output_tokens: int,
    cost_usd: float,
) -> None:
    labels = {
        "route": route,
        "prompt_version": clamp_prompt_version(prompt_version),
        "model": clamp_model(model),
    }
    TTFT.record(ttft_s, labels)
    TOKENS.add(input_tokens, {**labels, "token_type": "input"})
    TOKENS.add(output_tokens, {**labels, "token_type": "output"})
    COST_USD.add(cost_usd, labels)
    COST_INR.add(usd_to_inr(cost_usd), labels)


def record_retrieval(route: str, top_score: float, low_relevance: bool) -> None:
    RETRIEVAL_SCORE.record(top_score, {"route": route})
    if low_relevance:
        LOW_RELEVANCE.add(1, {"route": route})


def record_mcp_call(tool: str, status_code: int) -> None:
    MCP_CALLS.add(1, {"tool": clamp_tool(tool), "status_class": status_class(status_code)})


def record_mcp_duplicate(tool: str) -> None:
    MCP_DUPLICATES.add(1, {"tool": clamp_tool(tool)})
