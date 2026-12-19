"""Bridge stdlib logging to OTel logs (exported to Loki), with PII scrubbing.

opentelemetry-sdk 1.46 no longer ships a logging handler, so this is a small one.
The active span's trace and span IDs are attached automatically.
"""

from __future__ import annotations

import logging

from opentelemetry.logs import LoggerProvider, SeverityNumber

from llm_obs.redact import redact, safe_attrs

_STD_ATTRS = set(vars(logging.makeLogRecord({}))) | {"message", "asctime"}

_SEVERITY = {
    logging.DEBUG: SeverityNumber.DEBUG,
    logging.INFO: SeverityNumber.INFO,
    logging.WARNING: SeverityNumber.WARN,
    logging.ERROR: SeverityNumber.ERROR,
    logging.CRITICAL: SeverityNumber.FATAL,
}


class OtelLogHandler(logging.Handler):
    """Emit stdlib log records as OTel log records; `extra` fields become attributes."""

    def __init__(self, logger_provider: LoggerProvider, level: int = logging.INFO) -> None:
        super().__init__(level=level)
        self._provider = logger_provider

    def emit(self, record: logging.LogRecord) -> None:
        try:
            extras = {k: v for k, v in vars(record).items() if k not in _STD_ATTRS}
            extras["logger.name"] = record.name
            self._provider.get_logger(record.name).emit(
                timestamp=int(record.created * 1e9),
                severity_number=_SEVERITY.get(record.levelno, SeverityNumber.INFO),
                severity_text="WARN" if record.levelname == "WARNING" else record.levelname,
                body=redact(record.getMessage()),
                attributes=safe_attrs(extras),
            )
        except Exception:  # never let telemetry break the app
            self.handleError(record)
