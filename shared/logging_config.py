"""
Logging configuration for both the query service and the ingestion worker.

Call configure_logging() once at process startup (before any loggers are used).

Two output formats are supported, controlled by the LOG_FORMAT env var:
  - "text" (default) — human-readable, good for local development
  - "json" — structured JSON lines, good for CloudWatch Logs Insights queries

Why JSON in production?
  CloudWatch Logs Insights can filter and aggregate structured fields directly:
    fields @timestamp, level, logger, message
    | filter level = "ERROR"
    | sort @timestamp desc
  Plain-text logs require regex parsing for the same queries.

Uvicorn access logs are left in their default format — they are separate from
the application logger and are already handled by uvicorn's own logging config.
"""

import json
import logging
import sys
from datetime import datetime, timezone


class _JsonFormatter(logging.Formatter):
    """Emit one JSON object per log record on a single line.

    Fields emitted:
      timestamp  ISO-8601 UTC (matches CloudWatch's native timestamp format)
      level      DEBUG / INFO / WARNING / ERROR / CRITICAL
      logger     dotted logger name (e.g. "ingestion.pdf_parser")
      message    formatted log message
      exc_info   exception traceback as a string (only when an exception is attached)
    """

    def format(self, record: logging.LogRecord) -> str:
        payload: dict = {
            "timestamp": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            payload["exc_info"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(service_name: str = "sip") -> None:
    """Set up root-level logging for the calling service.

    Args:
        service_name: Used as the root logger namespace to avoid stomping on
                      third-party library loggers (e.g. "query" or "worker").

    Reads LOG_FORMAT from the environment via shared.config.settings.
    Call this once at the top of main.py / celery_app.py, before importing
    any modules that use logging.getLogger(__name__).
    """
    # Import here to avoid a circular import (config imports nothing from shared).
    from shared.config import settings

    use_json = settings.log_format.lower() == "json"

    formatter: logging.Formatter
    if use_json:
        formatter = _JsonFormatter()
    else:
        formatter = logging.Formatter(
            "%(asctime)s  %(levelname)-8s  %(name)s  %(message)s",
            datefmt="%H:%M:%S",
        )

    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(formatter)

    # Configure the service root logger so all child loggers inherit the format.
    root = logging.getLogger(service_name)
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    root.propagate = False

    # Silence noisy third-party libraries regardless of format.
    for noisy in ("httpx", "sentence_transformers", "urllib3", "botocore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
