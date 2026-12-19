"""Request quality rules, judged from content rather than from known fault strings.

Every label value here is bounded, so these helpers are also the cardinality
guard for metric labels.
"""

from __future__ import annotations

import re

PROMPT_VERSIONS = ("v1", "v2")
TOOLS = ("lookup_policy", "lookup_pricing", "create_ticket")

_STOPWORDS = frozenset(
    """this that with your have will from they there about please into than then
    them their what when where which while would could should also only just
    been being were does done here more most some such very can't don't""".split()
)

# Phrases that mean the assistant did not actually answer.
DEFLECTION_PHRASES: tuple[str, ...] = (
    "could not find",
    "couldn't find",
    "unable to",
    "i don't know",
    "i do not know",
    "not sure",
    "contact support",
    "cannot help",
    "can't help",
    "no information",
)

# Thresholds, measured against the mock's healthy traffic and the negative cases in
# demo/tests/test_quality.py (2026-12-19):
#   grounding: healthy answers 0.92-1.00; made-up/off-context answers 0.00-0.38.
#   retrieval: healthy top scores 0.10-0.67 (0.10 with the PII suffix); poor_retrieval 0.00.
GROUNDING_THRESHOLD = 0.6
LOW_RELEVANCE_THRESHOLD = 0.05

_REDACTION_TOKEN = re.compile(r"\[REDACTED_[A-Z]+\]")


def clamp_prompt_version(version: str | None) -> str:
    return version if version in PROMPT_VERSIONS else "other"


def clamp_model(model: str | None) -> str:
    return "mock" if model == "mock" else "other"


def clamp_tool(tool: str | None) -> str:
    return tool if tool in TOOLS else "other"


def status_class(code: int) -> str:
    if code >= 500:
        return "5xx"
    if code >= 400:
        return "4xx"
    return "2xx"


def content_terms(text: str) -> set[str]:
    """Words that carry meaning (>= 4 letters, not stopwords) plus anything with a digit."""
    terms = set()
    for token in re.findall(r"\w+", text.lower()):
        if any(ch.isdigit() for ch in token) or (len(token) >= 4 and token not in _STOPWORDS):
            terms.add(token)
    return terms


def stems(text: str) -> set[str]:
    """Crude, deterministic stems: content words cut to 5 letters ("charged" ~ "charges").

    Redaction tokens are ignored so scrubbed PII never counts as content.
    """
    text = _REDACTION_TOKEN.sub(" ", text or "")
    return {
        token if any(ch.isdigit() for ch in token) else token[:5]
        for token in content_terms(text)
    }


def answer_relevance(question: str, answer: str) -> float:
    """Share of the question's content stems that the answer addresses (0.0 = off-topic)."""
    question_stems = stems(question)
    if not question_stems:
        return 1.0
    return len(question_stems & stems(answer)) / len(question_stems)


def grounding_score(answer: str, context: list[str]) -> float:
    """Share of the answer's content terms that appear in the context it was given."""
    answer_terms = content_terms(answer or "")
    if not answer_terms or not context:
        return 0.0
    context_terms = content_terms(" ".join(context))
    return len(answer_terms & context_terms) / len(answer_terms)


def is_deflection(answer: str) -> bool:
    lowered = answer.lower()
    return any(phrase in lowered for phrase in DEFLECTION_PHRASES)


def classify_outcome(
    answer: str | None, grounding: float, relevance: float, status_code: int
) -> str:
    """Bounded outcome: error, empty, unanswered, ungrounded, off_topic or ok."""
    if status_code >= 400:
        return "error"
    if not answer or not answer.strip():
        return "empty"
    if is_deflection(answer):
        return "unanswered"
    if grounding < GROUNDING_THRESHOLD:
        return "ungrounded"
    if relevance <= 0.0:
        return "off_topic"
    return "ok"


def is_low_relevance(top_score: float) -> bool:
    return top_score < LOW_RELEVANCE_THRESHOLD
