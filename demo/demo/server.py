
import asyncio
import hashlib
import json
import os
import re
import time
from collections.abc import Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Any


import httpx
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from opentelemetry import propagate, trace
from opentelemetry.trace import Span, SpanKind, Status, StatusCode
from llm_obs import attributes as attrs
from llm_obs import compute_cost, configure, record_exception_redacted, redact
from llm_obs.pricing import usd_to_inr

from .mcp_tools import router as mcp_router
from .observe import (
    RequestObservation,
    observe_request,
    record_inference,
    record_mcp_call,
    record_mcp_duplicate,
    record_retrieval,
    record_stage,
)
from .quality import clamp_prompt_version, is_low_relevance, stems


# ---------------------------------------------------------
# Configuration
# ---------------------------------------------------------

LLM_MODE = os.getenv("LLM_MODE", "mock").lower()
MCP_BASE_URL = os.getenv("MCP_BASE_URL", "http://127.0.0.1:8000")
OTLP_ENDPOINT = os.getenv("OTLP_ENDPOINT", "http://localhost:4317")

ACTIVE_CHAOS_PROFILE: str | None = None

tracer = trace.get_tracer("customer-support-demo")


# ---------------------------------------------------------
# Customer Support Knowledge Base
# ---------------------------------------------------------

KNOWLEDGE_BASE = [
    {
        "id": "refund-policy",
        "title": "Refund Policy",
        "content": (
            "Customers can request a refund within 30 days of purchase. "
            "Refund requests must include the order ID. Approved refunds "
            "are returned to the original payment method within 5-7 business days."
        ),
    },
    {
        "id": "billing-sla",
        "title": "Billing Support SLA",
        "content": (
            "Billing queries receive an initial response within 24 business "
            "hours. Duplicate charges and failed payments are treated as "
            "high-priority billing incidents."
        ),
    },
    {
        "id": "pricing-tiers",
        "title": "Pricing Tiers",
        "content": (
            "Basic costs $19 per month and includes 1 user. Pro costs "
            "$49 per month and includes 5 users. Enterprise pricing is "
            "custom and includes dedicated support."
        ),
    },
    {
        "id": "ticket-escalation",
        "title": "Ticket Escalation",
        "content": (
            "Customers can request escalation when an issue remains "
            "unresolved after the initial support response. Critical "
            "account access and payment issues should be marked urgent."
        ),
    },
]


# ---------------------------------------------------------
# Request and response models
# ---------------------------------------------------------

class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    prompt_version: str = "v1"
    user_id: str = "demo-user"
    session_id: str = "demo-session"
    email: str = "alex@example.com"
    phone: str = "+91-9876543210"
    pan: str = "ABCDE1234F"


class AgentRequest(AskRequest):
    customer_email: str | None = None
    issue: str = "Customer needs help with a billing question"


class ChaosRequest(BaseModel):
    profile: str | None = None


VALID_CHAOS_PROFILES = {
    None,
    "slow_rag",
    "poor_retrieval",
    "rate_limit",
    "mcp_retry_loop",
    "silent_bad",
    "v2_regression",
}

def relevance_score(question: str, document: dict[str, str]) -> float:
    """Lexical relevance of a document to a question, in [0, 1].

    Each question stem found in the document counts once, or twice when it is in
    the title; 1.0 means every question stem appears in the title.
    """
    question_stems = stems(question)
    if not question_stems:
        return 0.0
    title_stems = stems(document["title"])
    body_stems = stems(document["content"])
    weight = sum(
        2 if stem in title_stems else 1 if stem in body_stems else 0
        for stem in question_stems
    )
    return weight / (2 * len(question_stems))


# ---------------------------------------------------------
# Pipeline stage 1: Retrieve
# ---------------------------------------------------------

async def retrieve_with_score(question: str) -> tuple[list[dict[str, str]], float]:
    """Retrieve relevant documents and the best similarity of the question to them.

    The score is measured against whatever was actually returned, so a retrieval
    fault that returns off-topic documents is visible as a low score.
    """

    if ACTIVE_CHAOS_PROFILE == "slow_rag":
        await asyncio.sleep(2.1)

    if ACTIVE_CHAOS_PROFILE == "poor_retrieval":
        documents = [
            {
                "id": "irrelevant-document",
                "title": "Unrelated Information",
                "content": "The weather forecast is sunny today.",
            }
        ]
    else:
        ranked = sorted(
            ((relevance_score(question, document), document) for document in KNOWLEDGE_BASE),
            key=lambda item: item[0],
            reverse=True,
        )
        best = ranked[0][0]
        # Keep the best document plus any close runner-up; never pad with weak matches.
        documents = [
            document
            for score, document in ranked[:2]
            if score > 0 and score >= 0.5 * best
        ]

    top_score = max(
        (relevance_score(question, document) for document in documents),
        default=0.0,
    )
    return documents, top_score


async def retrieve(question: str) -> list[dict[str, str]]:
    """Retrieve relevant customer-support documents."""

    documents, _ = await retrieve_with_score(question)
    return documents

# ---------------------------------------------------------
# Pipeline stage 2: Construct prompt
# ---------------------------------------------------------

def construct_prompt(
    question: str,
    documents: list[dict[str, str]],
    prompt_version: str = "v1",
) -> str:
    """Build the prompt using retrieved knowledge-base content."""

    # TODO(attendee): Add a span around prompt construction.
    # TODO(attendee): Capture prompt version and prompt length.

    context = "\n".join(
        f"{document['title']}: {document['content']}"
        for document in documents
    )

    if prompt_version == "v2":
        return (
            "You are a customer support assistant. "
            "Answer the customer using the context below. "
            "Be detailed and repeat relevant information where possible. "
            "Provide a lengthy explanation.\n\n"
            f"Context:\n{context}\n\n"
            f"Customer question: {question}"
        )

    return (
        "You are a helpful customer support assistant. "
        "Answer briefly using only the supplied context. "
        "If the context does not contain the answer, say so.\n\n"
        f"Context:\n{context}\n\n"
        f"Customer question: {question}"
    )


# The mock "model" answers the customer's question from the supplied context,
# like a real LLM would: it picks the topic the question asks about, then answers
# only if the context covers that topic.
_MOCK_TOPICS: tuple[tuple[tuple[str, ...], tuple[str, ...], str], ...] = (
    (
        ("refun",),
        ("refund policy", "refund requests", "request a refund"),
        "Refund requests can be submitted within 30 days of purchase. "
        "Approved refunds are returned within 5-7 business days.",
    ),
    (
        ("billi", "charg", "payme", "invoi", "dupli"),
        ("billing",),
        "Billing queries receive an initial response within 24 business hours. "
        "Duplicate charges are high priority.",
    ),
    (
        ("prici", "price", "plan", "cost", "tier"),
        ("pricing", "per month"),
        "Our Basic plan costs $19/month, Pro costs $49/month, "
        "and Enterprise pricing is custom.",
    ),
    (
        ("escal", "ticke", "urgen", "unres"),
        ("escalat",),
        "You can request ticket escalation if your issue remains unresolved. "
        "Critical payment and account access issues should be marked urgent.",
    ),
)

_NO_RELEVANT_INFO = (
    "I could not find relevant information in the customer "
    "support knowledge base to answer that question."
)
_NOT_ENOUGH_INFO = (
    "I could not find enough information in the customer "
    "support knowledge base to answer that question."
)


def mock_answer(prompt: str) -> str:
    """Deterministic offline answer for a prompt built by construct_prompt()."""
    context, marker, question = prompt.rpartition("Customer question:")
    if not marker:
        context = question = prompt
    context_lower = context.lower()

    # Irrelevant context must not produce a confident customer-support answer.
    if "weather forecast" in context_lower:
        return _NO_RELEVANT_INFO

    question_stems = stems(question)
    for keywords, context_markers, answer in _MOCK_TOPICS:
        asked = any(stem.startswith(keywords) for stem in question_stems)
        if asked and any(m in context_lower for m in context_markers):
            return answer
    return _NOT_ENOUGH_INFO


# ---------------------------------------------------------
# Pipeline stage 3: Infer
# ---------------------------------------------------------

async def infer(
    prompt: str,
    prompt_version: str = "v1",
) -> dict[str, Any]:
    """Generate an answer using mock, Ollama, or OpenAI mode."""

    start_time = time.perf_counter()

    
    if LLM_MODE == "mock":
        answer = mock_answer(prompt)

        # Simulated time-to-first-token for offline observability exercises.
        simulated_ttft_ms = 120.0 if prompt_version == "v1" else 360.0

        await asyncio.sleep(simulated_ttft_ms / 1000)

        input_tokens = max(1, len(prompt.split()) // 2)
        output_tokens = len(answer.split())

        if prompt_version == "v2":
            input_tokens *= 3
            output_tokens *= 3

        token_count = input_tokens + output_tokens


    elif LLM_MODE == "ollama":
        async with httpx.AsyncClient(timeout=60) as client:
            response = await client.post(
                os.getenv("OLLAMA_URL", "http://localhost:11434/api/generate"),
                json={
                    "model": os.getenv("OLLAMA_MODEL", "llama3.2"),
                    "prompt": prompt,
                    "stream": False,
                },
            )
            response.raise_for_status()
            result = response.json()

        answer = result.get("response", "")
        input_tokens = result.get("prompt_eval_count", 0)
        output_tokens = result.get("eval_count", 0)
        token_count = input_tokens + output_tokens

    elif LLM_MODE == "openai":
        api_key = os.getenv("OPENAI_API_KEY")

        if not api_key:
            raise HTTPException(
                status_code=503,
                detail="OPENAI_API_KEY is required when LLM_MODE=openai",
            )

        async with httpx.AsyncClient(timeout=60) as client:
            response = await client.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {api_key}"},
                json={
                    "model": os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
                    "messages": [{"role": "user", "content": prompt}],
                },
            )
            response.raise_for_status()
            result = response.json()

        answer = result["choices"][0]["message"]["content"]
        usage = result.get("usage", {})
        input_tokens = usage.get("prompt_tokens", 0)
        output_tokens = usage.get("completion_tokens", 0)
        token_count = usage.get("total_tokens", input_tokens + output_tokens)

    else:
        raise HTTPException(
            status_code=500,
            detail=f"Unsupported LLM_MODE: {LLM_MODE}",
        )

    elapsed_ms = (time.perf_counter() - start_time) * 1000

    return {
        "answer": answer,
        "tokens": token_count,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "ttft_ms": (
            simulated_ttft_ms
            if LLM_MODE == "mock"
            else round(elapsed_ms, 2)
        ),
        "model": LLM_MODE,
    }


# ---------------------------------------------------------
# Pipeline stage 4: Execute MCP tool
# ---------------------------------------------------------

def mcp_fingerprint(tool_name: str, payload: dict[str, Any]) -> str:
    """Stable identity of a tool call; identical repeats within a request are a loop."""
    raw = tool_name + json.dumps(payload, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


async def execute_mcp_tool(
    tool_name: str,
    payload: dict[str, Any],
    incoming_traceparent: str | None = None,
    *,
    attempt: int = 1,
    route: str = "/agent",
) -> dict[str, Any]:
    """Call the local MCP-style HTTP tool router, propagating W3C trace context."""

    allowed_tools = {
        "lookup_policy",
        "lookup_pricing",
        "create_ticket",
    }

    if tool_name not in allowed_tools:
        raise HTTPException(status_code=400, detail="Unknown MCP tool")

    path = f"/mcp/tools/{tool_name}"
    started = time.perf_counter()
    with pipeline_span(f"mcp.tool {tool_name}", kind=SpanKind.CLIENT) as span:
        span.set_attributes(
            {
                attrs.MCP_TOOL_NAME: tool_name,
                attrs.MCP_ATTEMPT: attempt,
                attrs.MCP_FINGERPRINT: mcp_fingerprint(tool_name, payload),
                "http.request.method": "POST",
                "url.path": path,
            }
        )
        headers: dict[str, str] = {}
        propagate.inject(headers)  # traceparent of this client span

        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.post(f"{MCP_BASE_URL}{path}", json=payload, headers=headers)

        span.set_attribute("http.response.status_code", response.status_code)
        record_mcp_call(tool_name, response.status_code)
        if response.is_error:
            span.set_status(Status(StatusCode.ERROR, f"HTTP {response.status_code}"))
    record_stage(route, "mcp", time.perf_counter() - started)

    if response.is_error:
        raise HTTPException(
            status_code=response.status_code,
            detail="MCP tool request failed",
        )

    return response.json()


def summarize_tool_result(tool_name: str, result: dict[str, Any] | None) -> str:
    """Short, PII-free tool context for the prompt (never echoes the customer's email)."""
    if not result:
        return f"{tool_name}: no result"
    if tool_name == "lookup_pricing" and result.get("found"):
        price = result.get("monthly_price")
        price_text = f"${price} per month" if price is not None else "custom pricing"
        features = ", ".join(result.get("features", []))
        return redact(f"{result.get('name')} plan: {price_text} ({features})")
    if tool_name == "create_ticket" and result.get("created"):
        return f"Ticket {result.get('ticket_id')} created, status {result.get('status')}"
    if result.get("found"):
        return redact(f"{result.get('title')}: {result.get('content')}")
    return redact(f"{tool_name}: {result.get('message', 'no match')}")


# ---------------------------------------------------------
# FastAPI application
# ---------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Minimal tracing setup for the /ask example.
    configure(
        service_name="customer-support-demo",
        otlp_endpoint=OTLP_ENDPOINT,
    )
    yield


app = FastAPI(
    title="Customer Support AI Demo",
    description="Offline-first LLM observability workshop application",
    version="1.0.0",
    lifespan=lifespan,
)

app.include_router(mcp_router)


# ---------------------------------------------------------
# Health endpoint
# ---------------------------------------------------------

_CONSOLE = Path(__file__).with_name("console.html")


@app.get("/console", include_in_schema=False)
async def console() -> FileResponse:
    """Small demo page: fault buttons, test requests and pre-filled Grafana links."""
    return FileResponse(_CONSOLE, media_type="text/html")


@app.get("/health")
async def health():
    return {
        "status": "healthy",
        "llm_mode": LLM_MODE,
        "chaos_profile": ACTIVE_CHAOS_PROFILE,
    }


# ---------------------------------------------------------
# Ask endpoint
# ---------------------------------------------------------

GENERIC_ANSWER = "Your request has been processed. Please contact support."


# ---------------------------------------------------------
# Traced pipeline stages
# ---------------------------------------------------------

@contextmanager
def pipeline_span(name: str, kind: SpanKind = SpanKind.INTERNAL) -> Iterator[Span]:
    """A span whose exceptions are recorded with PII scrubbed (never the raw message)."""
    with tracer.start_as_current_span(
        name, kind=kind, record_exception=False, set_status_on_exception=False
    ) as span:
        try:
            yield span
        except Exception as exc:
            record_exception_redacted(span, exc)
            raise


def _capture_content() -> bool:
    return os.getenv("LLM_OBS_CAPTURE_CONTENT", "false").lower() == "true"


async def traced_retrieve(question: str, route: str) -> tuple[list[dict[str, str]], float]:
    started = time.perf_counter()
    with pipeline_span("rag.retrieve") as span:
        documents, top_score = await retrieve_with_score(question)
        low = is_low_relevance(top_score)
        span.set_attributes(
            {
                attrs.RAG_DOCUMENTS_COUNT: len(documents),
                attrs.RAG_TOP_SCORE: round(top_score, 3),
                attrs.RAG_DOCUMENT_IDS: [document["id"] for document in documents],
                attrs.RAG_LOW_RELEVANCE: low,
            }
        )
        record_retrieval(route, top_score, low)
    record_stage(route, "retrieve", time.perf_counter() - started)
    return documents, top_score


def traced_build_prompt(
    question: str,
    documents: list[dict[str, str]],
    prompt_version: str,
    route: str,
    tool_context: str | None = None,
) -> str:
    started = time.perf_counter()
    with pipeline_span("prompt.build") as span:
        prompt = construct_prompt(question, documents, prompt_version)
        if tool_context:
            prompt = prompt.replace(
                "\n\nCustomer question:",
                f"\n\nTool result:\n{tool_context}\n\nCustomer question:",
            )
        span.set_attributes(
            {
                attrs.PROMPT_VERSION: clamp_prompt_version(prompt_version),
                attrs.PROMPT_LENGTH: len(prompt),
            }
        )
    record_stage(route, "prompt", time.perf_counter() - started)
    return prompt


def _estimated_cost(model: str, input_tokens: int, output_tokens: int) -> float:
    priced_as = os.getenv("MOCK_PRICE_MODEL", "gpt-4o-mini") if model == "mock" else model
    return compute_cost(priced_as, input_tokens, output_tokens) or 0.0


async def traced_infer(prompt: str, prompt_version: str, route: str) -> dict[str, Any]:
    started = time.perf_counter()
    model = LLM_MODE
    with pipeline_span(f"chat {model}", kind=SpanKind.CLIENT) as span:
        span.set_attributes(
            {
                attrs.GEN_AI_OPERATION_NAME: "chat",
                attrs.GEN_AI_SYSTEM: LLM_MODE,
                attrs.GEN_AI_REQUEST_MODEL: model,
                attrs.PROMPT_VERSION: clamp_prompt_version(prompt_version),
            }
        )
        result = dict(await infer(prompt, prompt_version))

        response_model = str(result.get("model", model))
        input_tokens = int(result.get("input_tokens", result.get("tokens", 0)))
        output_tokens = int(result.get("output_tokens", 0))
        cost_usd = _estimated_cost(response_model, input_tokens, output_tokens)
        ttft_ms = float(result.get("ttft_ms", 0.0))

        span.set_attributes(
            {
                attrs.GEN_AI_RESPONSE_MODEL: response_model,
                attrs.GEN_AI_USAGE_INPUT_TOKENS: input_tokens,
                attrs.GEN_AI_USAGE_OUTPUT_TOKENS: output_tokens,
                attrs.LLM_OBS_TTFT_MS: ttft_ms,
                attrs.LLM_OBS_COST_USD: cost_usd,
                attrs.LLM_OBS_COST_INR: usd_to_inr(cost_usd),
            }
        )
        if _capture_content():
            span.set_attributes(
                {
                    attrs.LLM_OBS_PROMPT: redact(prompt),
                    attrs.LLM_OBS_COMPLETION: redact(str(result.get("answer", ""))),
                }
            )
        record_inference(
            route, prompt_version, response_model, ttft_ms / 1000,
            input_tokens, output_tokens, cost_usd,
        )
    record_stage(route, "inference", time.perf_counter() - started)
    result["cost_usd"] = cost_usd
    return result


def effective_version(requested: str) -> str:
    return "v2" if ACTIVE_CHAOS_PROFILE == "v2_regression" else requested


def apply_answer_faults(result: dict[str, Any]) -> None:
    """Chaos behaviour on the final answer (unchanged from the starter kit)."""
    if ACTIVE_CHAOS_PROFILE == "silent_bad":
        result["answer"] = ""
    if ACTIVE_CHAOS_PROFILE == "v2_regression":
        result["answer"] = GENERIC_ANSWER


def raise_if_rate_limited() -> None:
    if ACTIVE_CHAOS_PROFILE == "rate_limit":
        raise HTTPException(status_code=429, detail="Simulated rate limit")


def observe_result(obs: RequestObservation, result: dict[str, Any]) -> None:
    obs.answer = result.get("answer")
    obs.cost_usd = float(result.get("cost_usd", 0.0))
    obs.input_tokens = int(result.get("input_tokens", result.get("tokens", 0)))
    obs.output_tokens = int(result.get("output_tokens", 0))


def observe_documents(
    obs: RequestObservation, documents: list[dict[str, str]], top_score: float
) -> None:
    obs.documents_count = len(documents)
    obs.top_score = top_score
    obs.context = [document["content"] for document in documents]


@app.post("/ask")
async def ask(request: AskRequest):
    """Basic customer-support question endpoint."""

    version = effective_version(request.prompt_version)

    async with observe_request("/ask", version, request.question) as obs:
        raise_if_rate_limited()

        question = redact(request.question)
        documents, top_score = await traced_retrieve(question, "/ask")
        observe_documents(obs, documents, top_score)

        prompt = traced_build_prompt(question, documents, version, "/ask")
        result = await traced_infer(prompt, version, "/ask")
        apply_answer_faults(result)
        observe_result(obs, result)

        return {
            **result,
            "retrieved_documents": len(documents),
            "prompt_version": version,
        }


# ---------------------------------------------------------
# RAG endpoint
# ---------------------------------------------------------

@app.post("/rag")
async def rag(request: AskRequest):
    version = effective_version(request.prompt_version)

    async with observe_request("/rag", version, request.question) as obs:
        raise_if_rate_limited()

        question = redact(request.question)
        documents, top_score = await traced_retrieve(question, "/rag")
        observe_documents(obs, documents, top_score)

        prompt = traced_build_prompt(question, documents, version, "/rag")
        result = await traced_infer(prompt, version, "/rag")
        apply_answer_faults(result)
        observe_result(obs, result)

        return {
            **result,
            "sources": [document["id"] for document in documents],
            "prompt_version": version,
        }


# ---------------------------------------------------------
# Agent endpoint
# ---------------------------------------------------------

def choose_tool(request: AgentRequest) -> tuple[str, dict[str, Any]]:
    question_lower = request.question.lower()

    if "price" in question_lower or "pricing" in question_lower:
        return "lookup_pricing", {"tier": "pro"}
    if "ticket" in question_lower or "escalat" in question_lower:
        return "create_ticket", {
            "customer_email": request.customer_email or request.email,
            "issue": request.issue,
            "priority": "normal",
        }
    return "lookup_policy", {"topic": request.question}


@app.post("/agent")
async def agent(
    request: AgentRequest,
    traceparent: str | None = Header(default=None),
):
    version = effective_version(request.prompt_version)

    async with observe_request("/agent", version, request.question) as obs:
        raise_if_rate_limited()

        question = redact(request.question)
        documents, top_score = await traced_retrieve(question, "/agent")

        tool_name, tool_payload = choose_tool(request)
        obs.tool_name = tool_name
        tool_result = None
        retry_count = 3 if ACTIVE_CHAOS_PROFILE == "mcp_retry_loop" else 1
        seen: set[str] = set()

        for attempt in range(1, retry_count + 1):
            fingerprint = mcp_fingerprint(tool_name, tool_payload)
            if fingerprint in seen:
                obs.mcp_duplicate_calls += 1
                record_mcp_duplicate(tool_name)
            seen.add(fingerprint)
            tool_result = await execute_mcp_tool(
                tool_name,
                tool_payload,
                incoming_traceparent=traceparent,
                attempt=attempt,
            )
            obs.mcp_calls = attempt

        tool_context = summarize_tool_result(tool_name, tool_result)
        observe_documents(obs, documents, top_score)
        obs.context.append(tool_context)

        prompt = traced_build_prompt(
            question, documents, version, "/agent", tool_context=tool_context
        )
        result = await traced_infer(prompt, version, "/agent")

        apply_answer_faults(result)
        observe_result(obs, result)

        return {
            **result,
            "tool_name": tool_name,
            "tool_result": tool_result,
            "mcp_calls": retry_count,
            "prompt_version": version,
        }


# ---------------------------------------------------------
# Chaos profile administration
# ---------------------------------------------------------

@app.post("/admin/chaos")
async def set_chaos(request: ChaosRequest):
    global ACTIVE_CHAOS_PROFILE

    if request.profile not in VALID_CHAOS_PROFILES:
        raise HTTPException(
            status_code=400,
            detail={
                "message": "Unknown chaos profile",
                "available_profiles": sorted(
                    profile for profile in VALID_CHAOS_PROFILES if profile
                ),
            },
        )

    ACTIVE_CHAOS_PROFILE = request.profile

    return {
        "active_profile": ACTIVE_CHAOS_PROFILE,
        "message": (
            "Chaos profile disabled"
            if ACTIVE_CHAOS_PROFILE is None
            else f"Chaos profile '{ACTIVE_CHAOS_PROFILE}' enabled"
        ),
    }
