"""The collector's PII backstop must use exactly the app's patterns."""

import re
from pathlib import Path

import yaml

from llm_obs.redact import PATTERNS

CONFIG = Path(__file__).resolve().parents[2] / "docker" / "otel-lgtm" / "otelcol-config.yaml"


def _load() -> dict:
    return yaml.safe_load(CONFIG.read_text())


def _regexes(statements: list[str]) -> set[str]:
    found = set()
    for statement in statements:
        literals = re.findall(r'"((?:[^"\\]|\\.)*)"', statement)
        # pattern is the literal just before the replacement token
        found.add(literals[-2].replace("\\\\", "\\"))
    return found


def test_collector_redaction_patterns_match_sdk() -> None:
    processor = _load()["processors"]["transform/redact"]
    expected = set(PATTERNS.values())

    for group in processor["trace_statements"]:
        assert _regexes(group["statements"]) == expected
    log_statements = [s for group in processor["log_statements"] for s in group["statements"]]
    assert _regexes([s for s in log_statements if "log.body" in s]) == expected
    assert _regexes([s for s in log_statements if "log.attributes" in s]) == expected


def test_redaction_runs_before_sampling_and_export() -> None:
    pipelines = _load()["service"]["pipelines"]
    assert pipelines["traces"]["processors"][0] == "transform/redact"
    assert pipelines["logs"]["processors"][0] == "transform/redact"


def test_tail_sampling_policies() -> None:
    sampling = _load()["processors"]["tail_sampling"]
    names = {policy["name"] for policy in sampling["policies"]}
    assert sampling["decision_wait"] == "10s"
    assert {
        "drop-noise", "admin-audit", "errors", "slow", "http-4xx-5xx", "bad-answers", "low-relevance",
        "mcp-duplicates", "mcp-many-calls", "high-cost", "non-v1-prompt", "healthy-baseline",
    } == names
    # Decisions never read which fault is active (no policy keys on a chaos attribute).
    keys = [
        settings.get("key", "")
        for policy in sampling["policies"]
        for settings in policy.values()
        if isinstance(settings, dict)
    ]
    assert not [key for key in keys if "chaos" in key]
