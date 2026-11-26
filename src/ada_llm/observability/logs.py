"""Structured logging: one JSON object per line, with request, tenant and trace ids.

A structured log is data, not prose. Every line carries the same keys, so
"all errors for tenant X in trace Y" is a filter, not a text search.
"""

import logging
import sys

import structlog
from opentelemetry import trace


def add_trace_ids(_logger: object, _method: str, event: dict) -> dict:
    """Stamp the current trace on every line, so a log line links to its trace."""
    context = trace.get_current_span().get_span_context()
    if context.is_valid:
        event["trace_id"] = format(context.trace_id, "032x")
        event["span_id"] = format(context.span_id, "016x")
    return event


def configure_logging(*, json_output: bool = True, level: str = "INFO") -> None:
    renderer = (
        structlog.processors.JSONRenderer()
        if json_output
        else structlog.dev.ConsoleRenderer(colors=False)
    )
    structlog.configure(
        processors=[
            # Values bound for this request (request_id, tenant) come first.
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            add_trace_ids,
            structlog.processors.format_exc_info,
            renderer,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(
            logging.getLevelNamesMapping().get(level.upper(), logging.INFO)
        ),
        logger_factory=structlog.PrintLoggerFactory(file=sys.stdout),
        cache_logger_on_first_use=False,
    )


def get_logger(name: str) -> structlog.stdlib.BoundLogger:
    return structlog.get_logger(name)
