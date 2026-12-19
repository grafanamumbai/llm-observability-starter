"""LLM Observability SDK — public API."""

from llm_obs.handler import LlmObsCallbackHandler
from llm_obs.pricing import compute_cost, known_models
from llm_obs.redact import PATTERNS, record_exception_redacted, redact, safe_attrs
from llm_obs.tracer import configure

__all__ = [
    "LlmObsCallbackHandler",
    "PATTERNS",
    "compute_cost",
    "configure",
    "known_models",
    "record_exception_redacted",
    "redact",
    "safe_attrs",
]
__version__ = "0.1.0"
