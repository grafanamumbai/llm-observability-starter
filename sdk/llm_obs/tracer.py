"""OTel provider setup (traces, metrics, logs) for LLM observability."""

from __future__ import annotations

import atexit
import logging
from typing import Any

from opentelemetry import metrics, trace
from opentelemetry.exporter.otlp.proto.grpc.log_exporter import OTLPLogExporter
from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
from opentelemetry.logs import get_logger_provider, set_logger_provider
from opentelemetry.sdk.logs import LoggerProvider
from opentelemetry.sdk.logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import SERVICE_NAME, Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

from llm_obs.logs import OtelLogHandler

# Application loggers under this name are exported to Loki over OTLP.
EXPORTED_LOGGER = "llm_obs"


def _shutdown_provider(provider: Any) -> None:
    """Flush pending telemetry and shut down the provider on process exit."""
    try:
        provider.force_flush()
    finally:
        provider.shutdown()


def configure(
    service_name: str = "llm-app",
    otlp_endpoint: str = "http://localhost:4317",
    *,
    enable_metrics: bool = True,
    enable_logs: bool = True,
    metric_export_interval_ms: int = 10_000,
) -> trace.Tracer:
    """Set up OTLP-exporting trace, metric and log providers and return a Tracer.

    Call once at application startup. If a signal already has an SDK provider
    (for example an in-memory one installed by tests), it is kept unchanged.
    Export is batched/periodic, so the request path is never blocked.
    """
    resource = Resource.create({SERVICE_NAME: service_name})

    if not isinstance(trace.get_tracer_provider(), TracerProvider):
        tracer_provider = TracerProvider(resource=resource)
        tracer_provider.add_span_processor(
            BatchSpanProcessor(OTLPSpanExporter(endpoint=otlp_endpoint, insecure=True))
        )
        trace.set_tracer_provider(tracer_provider)
        atexit.register(_shutdown_provider, tracer_provider)

    if enable_metrics and not isinstance(metrics.get_meter_provider(), MeterProvider):
        reader = PeriodicExportingMetricReader(
            OTLPMetricExporter(endpoint=otlp_endpoint, insecure=True),
            export_interval_millis=metric_export_interval_ms,
        )
        meter_provider = MeterProvider(resource=resource, metric_readers=[reader])
        metrics.set_meter_provider(meter_provider)
        atexit.register(_shutdown_provider, meter_provider)

    if enable_logs:
        logger_provider = get_logger_provider()
        if not isinstance(logger_provider, LoggerProvider):
            logger_provider = LoggerProvider(resource=resource)
            logger_provider.add_log_record_processor(
                BatchLogRecordProcessor(OTLPLogExporter(endpoint=otlp_endpoint, insecure=True))
            )
            set_logger_provider(logger_provider)
            atexit.register(_shutdown_provider, logger_provider)

        app_logger = logging.getLogger(EXPORTED_LOGGER)
        app_logger.setLevel(logging.INFO)
        app_logger.propagate = False
        if not any(isinstance(h, OtelLogHandler) for h in app_logger.handlers):
            app_logger.addHandler(OtelLogHandler(logger_provider))

    return trace.get_tracer(
        "llm_obs",
        schema_url="https://opentelemetry.io/schemas/1.24.0",
    )
