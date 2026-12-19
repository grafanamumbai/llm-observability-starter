import pytest

from demo import server, traffic
from demo.quality import (
    answer_relevance,
    clamp_prompt_version,
    classify_outcome,
    grounding_score,
    is_low_relevance,
)
from llm_obs import redact

DOC = (
    "Customers can request a refund within 30 days of purchase. Approved refunds "
    "are returned within 5-7 business days."
)
QUESTION = "Can I get a refund for my recent purchase?"


@pytest.mark.parametrize(
    "v,out",
    [("v1", "v1"), ("v2", "v2"), ("v3", "other"), ("", "other"), (None, "other"), ("x" * 2000, "other")],
)
def test_clamp_prompt_version(v, out):
    assert clamp_prompt_version(v) == out


def _outcome(question, answer, context, code=200):
    return classify_outcome(
        answer, grounding_score(answer, context), answer_relevance(question, answer), code
    )


@pytest.mark.parametrize(
    "question,answer,ctx,code,out",
    [
        (QUESTION, "Refund requests can be submitted within 30 days of purchase.", [DOC], 200, "ok"),
        (QUESTION, "", [DOC], 200, "empty"),
        (QUESTION, "Sorry, I am unable to help with that request.", [DOC], 200, "unanswered"),
        (QUESTION, "Your request has been processed. Please contact support.", [DOC], 200, "unanswered"),
        (QUESTION, "Refunds are available within 90 days and cost a $15 processing fee.", [DOC], 200, "ungrounded"),
        (QUESTION, "Our office is open nine to five on weekdays in Mumbai.", [DOC], 200, "ungrounded"),
        (QUESTION, "Refunds within 30 days", [], 200, "ungrounded"),
        (
            "What is included in the Pro pricing plan?",
            "Refund requests can be submitted within 30 days of purchase.",
            [DOC],
            200,
            "off_topic",
        ),
        (QUESTION, "x", [DOC], 429, "error"),
    ],
)
def test_outcome_from_content_not_strings(question, answer, ctx, code, out):
    assert _outcome(question, answer, ctx, code) == out


async def test_poor_retrieval_is_low_relevance(client):
    client.post("/admin/chaos", json={"profile": "poor_retrieval"})
    _, score = await server.retrieve_with_score(QUESTION)
    assert is_low_relevance(score)


EXPECTED_DOC = {
    "Can I get a refund for my recent purchase?": "refund-policy",
    "How long does a billing issue take to resolve?": "billing-sla",
    "What is included in the Pro pricing plan?": "pricing-tiers",
    "I need help escalating my support ticket.": "ticket-escalation",
    "Why was I charged twice this month?": "billing-sla",
    "Can you explain your refund policy?": "refund-policy",
}


@pytest.mark.parametrize("question", traffic.QUESTIONS)
@pytest.mark.parametrize("with_pii", [False, True])
async def test_traffic_questions_are_healthy(question, with_pii):
    asked = redact(question + (traffic.PII_SUFFIX if with_pii else ""))
    docs, score = await server.retrieve_with_score(asked)
    assert docs and docs[0]["id"] == EXPECTED_DOC[question]
    assert not is_low_relevance(score)

    result = await server.infer(server.construct_prompt(asked, docs, "v1"), "v1")
    assert _outcome(asked, result["answer"], [d["content"] for d in docs]) == "ok", result["answer"]
