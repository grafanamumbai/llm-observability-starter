"""PII scrubbing for telemetry.

The same pattern strings are used by the OTel Collector backstop
(docker/otel-lgtm/otelcol-config.yaml), so they must stay RE2-compatible:
no lookarounds or backreferences.
"""

from __future__ import annotations

import re
import traceback
from collections.abc import Mapping

from opentelemetry.trace import Span, Status, StatusCode

AttrValue = str | bool | int | float | list[str]

# Ordered: replacement token -> pattern. Order matters (IDs before phones).
PATTERNS: dict[str, str] = {
    "[REDACTED_EMAIL]": r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}",
    "[REDACTED_PAN]": r"\b[A-Z]{5}[0-9]{4}[A-Z]\b",
    "[REDACTED_ID]": r"\b\d{4}[ -]?\d{4}[ -]?\d{4}\b",
    "[REDACTED_PHONE]": (
        r"(?:\+\d{1,3}[ -]?)?(?:\(\d{3}\)[ -]?\d{3}[ -]?\d{4}\b"
        r"|\b\d{5}[ -]?\d{5}\b"
        r"|\b\d{3}[ -]?\d{3}[ -]?\d{4}\b)"
    ),
}

_COMPILED = [(re.compile(pattern), token) for token, pattern in PATTERNS.items()]


def redact(text: str) -> str:
    """Replace emails, PANs, 12-digit IDs and phone numbers with tokens."""
    for pattern, token in _COMPILED:
        text = pattern.sub(token, text)
    return text


def safe_attrs(attrs: Mapping[str, object]) -> dict[str, AttrValue]:
    """Drop None values and scrub every string (including inside lists)."""
    out: dict[str, AttrValue] = {}
    for key, value in attrs.items():
        if value is None:
            continue
        if isinstance(value, str):
            out[key] = redact(value)
        elif isinstance(value, (list, tuple)):
            out[key] = [redact(str(item)) for item in value]
        elif isinstance(value, (bool, int, float)):
            out[key] = value
        else:
            out[key] = redact(str(value))
    return out


def record_exception_redacted(span: Span, error: BaseException) -> None:
    """Record an exception event and ERROR status with PII scrubbed from the text."""
    message = redact(str(error))
    stacktrace = redact("".join(traceback.format_exception(error)))
    span.record_exception(
        error,
        attributes={"exception.message": message, "exception.stacktrace": stacktrace},
    )
    span.set_status(Status(StatusCode.ERROR, message))
