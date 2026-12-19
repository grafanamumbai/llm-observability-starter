from llm_obs.telemetry import ALLOWED_LABELS, labels, redact
import pytest


def test_email():
    assert redact("mail alex.sharma@example.com now") == "mail [EMAIL] now"

@pytest.mark.parametrize("p", ["+91-9876543210", "+91 98765 43210", "09876543210", "9876543210", "98765-43210"])
def test_phone(p):
    assert redact(f"call {p}.") == "call [PHONE]."

def test_pan():
    assert redact("PAN ABCDE1234F") == "PAN [PAN]"
    assert redact("pan abcde1234f") == "pan [PAN]"

def test_aadhaar():
    assert redact("id 1234 5678 9012") == "id [ID]"
    assert redact("id 123456789012") == "id [ID]"

def test_no_pii_and_non_strings():
    assert redact("How do refunds work in 30 days?") == "How do refunds work in 30 days?"
    assert redact(None) is None and redact(42) == 42

def test_labels_guard():
    assert labels("mcp_tool_attempts", tool="x") == {"tool": "x"}
    with pytest.raises(ValueError):
        labels("llm_requests_total", user_id="u")
    assert all("trace_id" not in v for v in ALLOWED_LABELS.values())
