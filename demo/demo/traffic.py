
"""Generate synthetic customer-support traffic for the observability demo."""

import argparse
import asyncio
import os
import random
import uuid
from typing import Any

import httpx

BASE_URL = "http://127.0.0.1:8000"

QUESTIONS = [
    "Can I get a refund for my recent purchase?",
    "How long does a billing issue take to resolve?",
    "What is included in the Pro pricing plan?",
    "I need help escalating my support ticket.",
    "Why was I charged twice this month?",
    "Can you explain your refund policy?",
]

# Appended to some background questions so PII redaction is exercised continuously.
PII_SUFFIX = (
    " My email is alex.sharma@example.com, phone +91-9876543210, PAN ABCDE1234F."
)

CHAOS_PROFILES = [
    "slow_rag",
    "poor_retrieval",
    "rate_limit",
    "mcp_retry_loop",
    "silent_bad",
    "v2_regression",
]

FAKE_CUSTOMERS = [
    {
        "email": "alex.sharma@example.com",
        "phone": "+91-9876543210",
        "pan": "ABCDE1234F",
    },
    {
        "email": "riya.patel@example.com",
        "phone": "+91-9123456780",
        "pan": "FGHIJ5678K",
    },
    {
        "email": "sam.wilson@example.com",
        "phone": "+1-202-555-0147",
        "pan": "KLMNO9012P",
    },
]


def build_payload(
    rng: random.Random, pii_share: float, prompt_version: str = "v1"
) -> dict[str, Any]:
    """One synthetic request body; a share of questions carry PII in free text."""
    customer = rng.choice(FAKE_CUSTOMERS)
    question = rng.choice(QUESTIONS)
    if rng.random() < pii_share:
        question += PII_SUFFIX

    return {
        "question": question,
        "user_id": f"user-{uuid.uuid4().hex[:8]}",
        "session_id": f"session-{uuid.uuid4().hex[:8]}",
        "email": customer["email"],
        "phone": customer["phone"],
        "pan": customer["pan"],
        "prompt_version": prompt_version,
    }


async def send_request(
    client: httpx.AsyncClient,
    endpoint: str,
    payload: dict[str, Any],
    chaos_profile: str | None = None,
) -> None:
    try:
        if chaos_profile:
            await client.post("/admin/chaos", json={"profile": chaos_profile})

        response = await client.post(endpoint, json=payload)
        print(
            f"{endpoint:8} | "
            f"chaos={chaos_profile or 'none':16} | "
            f"status={response.status_code}",
            flush=True,
        )

    except httpx.HTTPError as exc:
        print(f"{endpoint} | request failed: {exc}", flush=True)


def pick_endpoint(rng: random.Random, chaos_profile: str | None) -> str:
    if chaos_profile == "mcp_retry_loop":
        return "/agent"
    if chaos_profile in {"slow_rag", "poor_retrieval"}:
        return "/rag"
    if chaos_profile in {"rate_limit", "v2_regression"}:
        return "/ask"
    return rng.choice(["/ask", "/rag", "/agent"])


async def run_traffic(
    total_requests: int,
    interval: float,
    *,
    forever: bool = False,
    chaos_share: float = 0.05,
    pii_share: float = 0.1,
    base_url: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    seed: int | None = None,
) -> None:
    """Send synthetic traffic.

    With chaos_share == 0 (always the case for --forever background traffic) the
    generator never touches /admin/chaos, so it cannot clear a fault someone else set.
    """
    rng = random.Random(seed)
    uses_chaos = chaos_share > 0 and not forever

    async with httpx.AsyncClient(
        base_url=base_url or BASE_URL,
        timeout=30.0,
        transport=transport,
    ) as client:
        if uses_chaos:
            # Reset any previously active chaos profile.
            await client.post("/admin/chaos", json={"profile": None})

        sent = 0
        while forever or sent < total_requests:
            chaos_profile = (
                rng.choice(CHAOS_PROFILES)
                if uses_chaos and rng.random() < chaos_share
                else None
            )
            payload = build_payload(
                rng,
                pii_share,
                prompt_version="v2" if chaos_profile == "v2_regression" else "v1",
            )
            await send_request(client, pick_endpoint(rng, chaos_profile), payload, chaos_profile)
            sent += 1

            # Reset chaos after each request to avoid contaminating
            # subsequent normal requests.
            if chaos_profile:
                await client.post("/admin/chaos", json={"profile": None})

            await asyncio.sleep(interval)

    print(f"\nFinished generating {sent} requests.")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Generate synthetic customer-support traffic."
    )
    parser.add_argument("--requests", type=int, default=100)
    parser.add_argument("--interval", type=float, default=0.2)
    parser.add_argument("--forever", action="store_true", help="run until stopped; never posts /admin/chaos")
    parser.add_argument("--chaos-share", type=float, default=0.05)
    parser.add_argument("--pii-share", type=float, default=0.1)
    parser.add_argument("--base-url", default=os.getenv("TRAFFIC_BASE_URL", BASE_URL))
    args = parser.parse_args()

    asyncio.run(
        run_traffic(
            args.requests,
            args.interval,
            forever=args.forever,
            chaos_share=args.chaos_share,
            pii_share=args.pii_share,
            base_url=args.base_url,
        )
    )


if __name__ == "__main__":
    main()
