import pytest

from llm_obs.redact import PATTERNS, redact, safe_attrs


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("mail alex.sharma@example.com now", "mail [REDACTED_EMAIL] now"),
        ("call +91-9876543210", "call [REDACTED_PHONE]"),
        ("call +91 98765 43210", "call [REDACTED_PHONE]"),
        ("call 98765 43210.", "call [REDACTED_PHONE]."),
        ("call 9876543210", "call [REDACTED_PHONE]"),
        ("us +1-202-555-0147", "us [REDACTED_PHONE]"),
        ("us (202) 555-0147", "us [REDACTED_PHONE]"),
        ("pan ABCDE1234F ok", "pan [REDACTED_PAN] ok"),
        ("aadhaar 1234 5678 9012", "aadhaar [REDACTED_ID]"),
        (
            "Refund within 30 days, $19 per month, order 12345",
            "Refund within 30 days, $19 per month, order 12345",
        ),
        ("at 2026-12-19T10:00:00Z", "at 2026-12-19T10:00:00Z"),
        ("trace 4bf92f3577b34da6a3ce929d0e0e4736", "trace 4bf92f3577b34da6a3ce929d0e0e4736"),
    ],
)
def test_redact(raw: str, expected: str) -> None:
    assert redact(raw) == expected


def test_safe_attrs_drops_none_and_redacts_lists() -> None:
    assert safe_attrs({"a": None, "b": ["x@y.io"], "c": 3}) == {
        "b": ["[REDACTED_EMAIL]"],
        "c": 3,
    }


def test_patterns_have_no_lookarounds() -> None:
    assert all(
        "(?=" not in r and "(?!" not in r and "(?<" not in r for r in PATTERNS.values()
    )
