"""Test telemetry: in-memory providers installed before the app configures OTLP ones.

llm_obs.configure() keeps an existing SDK provider, so the app's lifespan leaves
these in place and nothing is exported over the network during tests.
"""

import pytest
from opentelemetry import metrics, trace
from opentelemetry.logs import set_logger_provider
from opentelemetry.sdk.logs import LoggerProvider
from opentelemetry.sdk.logs.export import InMemoryLogRecordExporter, SimpleLogRecordProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

SPAN_EXPORTER = InMemorySpanExporter()
METRIC_READER = InMemoryMetricReader()
LOG_EXPORTER = InMemoryLogRecordExporter()

_tracer_provider = TracerProvider()
_tracer_provider.add_span_processor(SimpleSpanProcessor(SPAN_EXPORTER))
trace.set_tracer_provider(_tracer_provider)
metrics.set_meter_provider(MeterProvider(metric_readers=[METRIC_READER]))
_logger_provider = LoggerProvider()
_logger_provider.add_log_record_processor(SimpleLogRecordProcessor(LOG_EXPORTER))
set_logger_provider(_logger_provider)

from fastapi.testclient import TestClient  # noqa: E402

from demo.server import app  # noqa: E402


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture(autouse=True)
def reset_chaos(client):
    """Ensure each test starts without an active chaos profile."""
    client.post("/admin/chaos", json={"profile": None})
    yield
    client.post("/admin/chaos", json={"profile": None})


@pytest.fixture
def spans():
    SPAN_EXPORTER.clear()
    return SPAN_EXPORTER


@pytest.fixture
def logs():
    LOG_EXPORTER.clear()
    return LOG_EXPORTER


@pytest.fixture
def metric_points():
    """Return a function that collects all current metric data points by metric name."""

    def collect() -> dict[str, list]:
        data = METRIC_READER.get_metrics_data()
        out: dict[str, list] = {}
        for resource_metrics in data.resource_metrics if data else []:
            for scope_metrics in resource_metrics.scope_metrics:
                for metric in scope_metrics.metrics:
                    out.setdefault(metric.name, []).extend(metric.data.data_points)
        return out

    return collect
