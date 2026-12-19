import subprocess
import sys
import textwrap
from unittest.mock import MagicMock

from llm_obs.tracer import _shutdown_provider


def _run_isolated(code: str) -> subprocess.CompletedProcess[str]:
    """Global OTel providers can be set once per process, so run in a fresh one."""
    return subprocess.run(
        [sys.executable, "-c", textwrap.dedent(code)],
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_configure_registers_atexit_cleanup() -> None:
    result = _run_isolated(
        """
        from unittest.mock import patch
        from llm_obs.tracer import configure

        with patch("llm_obs.tracer.atexit.register") as reg, \\
             patch("llm_obs.tracer.OTLPSpanExporter"), \\
             patch("llm_obs.tracer.OTLPMetricExporter"), \\
             patch("llm_obs.tracer.OTLPLogExporter"):
            configure()
        names = [c.args[0].__name__ for c in reg.call_args_list]
        assert names.count("_shutdown_provider") == 3, names
        print("OK")
        """
    )
    assert result.returncode == 0, result.stderr
    assert "OK" in result.stdout


def test_shutdown_provider_flushes_and_shuts_down() -> None:
    provider = MagicMock()

    _shutdown_provider(provider)

    provider.force_flush.assert_called_once()
    provider.shutdown.assert_called_once()


def test_configure_sets_meter_and_logger_providers() -> None:
    result = _run_isolated(
        """
        import logging
        from unittest.mock import patch
        from opentelemetry import metrics
        from opentelemetry.sdk.metrics import MeterProvider
        from llm_obs.logs import OtelLogHandler
        from llm_obs.tracer import configure

        with patch("llm_obs.tracer.OTLPSpanExporter"), \\
             patch("llm_obs.tracer.OTLPMetricExporter"), \\
             patch("llm_obs.tracer.OTLPLogExporter"):
            configure("svc")
        assert isinstance(metrics.get_meter_provider(), MeterProvider)
        handlers = logging.getLogger("llm_obs").handlers
        assert any(isinstance(h, OtelLogHandler) for h in handlers), handlers
        assert logging.getLogger("llm_obs").propagate is False
        print("OK")
        """
    )
    assert result.returncode == 0, result.stderr
    assert "OK" in result.stdout


def test_configure_keeps_existing_sdk_providers() -> None:
    result = _run_isolated(
        """
        from unittest.mock import patch
        from opentelemetry import metrics, trace
        from opentelemetry.sdk.metrics import MeterProvider
        from opentelemetry.sdk.trace import TracerProvider
        from llm_obs.tracer import configure

        tp = TracerProvider(); trace.set_tracer_provider(tp)
        mp = MeterProvider(); metrics.set_meter_provider(mp)
        with patch("llm_obs.tracer.OTLPSpanExporter") as span_exp, \\
             patch("llm_obs.tracer.OTLPMetricExporter") as metric_exp, \\
             patch("llm_obs.tracer.OTLPLogExporter"):
            configure("svc")
        assert trace.get_tracer_provider() is tp
        assert metrics.get_meter_provider() is mp
        assert not span_exp.called and not metric_exp.called
        print("OK")
        """
    )
    assert result.returncode == 0, result.stderr
    assert "OK" in result.stdout


def test_log_handler_scrubs_and_carries_trace_context() -> None:
    import logging

    from opentelemetry.sdk.logs import LoggerProvider
    from opentelemetry.sdk.logs.export import InMemoryLogRecordExporter, SimpleLogRecordProcessor
    from opentelemetry.sdk.trace import TracerProvider

    from llm_obs.logs import OtelLogHandler

    exporter = InMemoryLogRecordExporter()
    provider = LoggerProvider()
    provider.add_log_record_processor(SimpleLogRecordProcessor(exporter))
    log = logging.getLogger("llm_obs.test_handler")
    log.propagate = False
    log.addHandler(OtelLogHandler(provider))

    tracer = TracerProvider().get_tracer("t")
    with tracer.start_as_current_span("s") as span:
        log.warning("hello a@b.co", extra={"route": "/rag", "question": "pan ABCDE1234F"})

    record = exporter.get_finished_logs()[0].log_record
    assert record.body == "hello [REDACTED_EMAIL]"
    assert record.attributes["question"] == "pan [REDACTED_PAN]"
    assert record.attributes["route"] == "/rag"
    assert record.severity_text == "WARN"
    assert record.trace_id == span.get_span_context().trace_id
