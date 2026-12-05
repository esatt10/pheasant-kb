"""Bounded OTLP application logs. Console collection remains the platform's job."""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any


def safe_message(message: str) -> str:
    message = re.sub(r"(?i)\bBearer\s+[^\s,;]+", "Bearer [redacted]", message)
    message = re.sub(
        r"(?i)([?&](?:token|key|code|sig|password|api_key|access_token)=)[^&\s]+",
        r"\1[redacted]",
        message,
    )
    message = re.sub(
        r"(?i)((?:https?|postgres(?:ql)?|nats)://)[^\s/@]+:[^\s/@]+@", r"\1[redacted]@", message
    )
    message = re.sub(
        r"\b(?:sk-(?:proj-)?[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{24,})", "[redacted]", message
    )
    return message[:4096]


class LogExport(logging.Handler):
    def __init__(self, settings: Any, resource: Any) -> None:
        super().__init__(level=logging.INFO)
        try:  # `opentelemetry.sdk._logs` is deprecated from 1.46 in favour of `logs`
            from opentelemetry.sdk.logs import LoggerProvider
            from opentelemetry.sdk.logs.export import BatchLogRecordProcessor
        except ImportError:
            from opentelemetry.sdk._logs import LoggerProvider
            from opentelemetry.sdk._logs.export import BatchLogRecordProcessor

        from pheasant.telemetry.tracing import exporter

        self.provider = LoggerProvider(resource=resource)
        self.provider.add_log_record_processor(
            BatchLogRecordProcessor(
                exporter(settings, "logs"), max_queue_size=2048, export_timeout_millis=5000
            )
        )
        self.handler = _record_bridge(self.provider)
        logging.getLogger().addHandler(self)

    def emit(self, record: logging.LogRecord) -> None:
        if not record.name.startswith("pheasant"):
            return
        try:
            # Copy only standard fields: arbitrary logging extras can contain credentials.
            clean = logging.LogRecord(
                record.name,
                record.levelno,
                Path(record.pathname).name,
                record.lineno,
                safe_message(record.getMessage()),
                (),
                None,
                record.funcName,
            )
            if record.exc_info and record.exc_info[0]:
                clean.msg += " [" + record.exc_info[0].__name__ + "]"
            self.handler.emit(clean)
        except Exception:
            # Never log an export failure through this same handler.
            pass

    def flush(self) -> None:
        """``logging``'s flush: never wait for an export here.

        ``logging.shutdown`` calls it -- and ``logging.config.dictConfig``
        calls that while it holds ``logging``'s module lock (uvicorn does at
        start). Waiting for the exporter there deadlocks: the export thread's
        HTTP client checks a log level, which needs that same lock. Every
        region with an OTLP endpoint hung before serving its first request.
        Records are delivered by the processor's own thread, and
        :meth:`drain` (``Tracing.flush`` / ``shutdown``) waits for them.
        """

    def drain(self, timeout_millis: int = 2000) -> None:
        if getattr(self, "provider", None) is not None:
            self.provider.force_flush(timeout_millis=timeout_millis)

    def shutdown(self) -> None:
        logging.getLogger().removeHandler(self)
        self.provider.shutdown()


#: ``logging`` levels to OpenTelemetry severity numbers (the data model's
#: DEBUG 5, INFO 9, WARN 13, ERROR 17, FATAL 21).
_SEVERITIES = ((logging.DEBUG, 5), (logging.INFO, 9), (logging.WARNING, 13), (logging.ERROR, 17))


def _record_bridge(provider: Any) -> Any:
    """What turns a cleaned ``logging`` record into an OTLP log record.

    The SDK shipped one (``LoggingHandler``) until 1.46 removed it; where it is
    gone the record is emitted through the provider's own logger, with the
    current span's context so a log keeps the trace it was written in.
    """
    import importlib.util

    if importlib.util.find_spec("opentelemetry.sdk.logs") is not None:
        return _Bridge(provider)  # 1.46+: the public module, and no handler in it
    from opentelemetry.sdk._logs import LoggingHandler

    return LoggingHandler(logger_provider=provider)


class _Bridge:
    def __init__(self, provider: Any) -> None:
        try:
            from opentelemetry.logs import LogRecord, SeverityNumber
        except ImportError:
            from opentelemetry._logs import LogRecord, SeverityNumber
        self.provider, self.record, self.severity = provider, LogRecord, SeverityNumber

    def emit(self, record: logging.LogRecord) -> None:
        import time

        from opentelemetry import context

        number = next((n for level, n in _SEVERITIES if record.levelno <= level), 21)
        self.provider.get_logger(record.name).emit(
            self.record(
                timestamp=int(record.created * 1e9),
                observed_timestamp=time.time_ns(),
                context=context.get_current(),
                severity_text=record.levelname,
                severity_number=self.severity(number),
                body=record.getMessage(),
                attributes={
                    "code.file.path": record.pathname,
                    "code.function.name": record.funcName,
                    "code.line.number": record.lineno,
                },
            )
        )
