"""OpenTelemetry tracing.

A trace is the story of one request: a tree of timed spans (HTTP request, retrieval,
SQL queries, model call). Spans are exported over OTLP to any backend that speaks it,
for example Langfuse or Jaeger. With no endpoint configured nothing is exported and
the calls below cost almost nothing, so tests and CI need no backend.

Attribute names for model calls follow the OpenTelemetry GenAI conventions. They are
still marked "Development" upstream, so they live here in one place.
"""

import base64
from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import FastAPI
from opentelemetry import trace
from opentelemetry.trace import Span, Status, StatusCode

from ada_llm.config import Settings

GEN_AI_OPERATION = "gen_ai.operation.name"
GEN_AI_PROVIDER = "gen_ai.provider.name"
GEN_AI_REQUEST_MODEL = "gen_ai.request.model"
GEN_AI_INPUT_TOKENS = "gen_ai.usage.input_tokens"
GEN_AI_OUTPUT_TOKENS = "gen_ai.usage.output_tokens"

_tracer = trace.get_tracer("ada_llm")
_configured = False


def otlp_headers(settings: Settings) -> dict[str, str]:
    """Langfuse authenticates OTLP with basic auth built from its two keys."""
    headers: dict[str, str] = {}
    if settings.langfuse_public_key and settings.langfuse_secret_key:
        pair = f"{settings.langfuse_public_key}:{settings.langfuse_secret_key}".encode()
        headers["Authorization"] = "Basic " + base64.b64encode(pair).decode()
        headers["x-langfuse-ingestion-version"] = "4"
    return headers


def configure_tracing(app: FastAPI, settings: Settings) -> bool:
    """Turn on export and auto-instrumentation when an OTLP endpoint is set."""
    global _configured
    if not settings.otlp_endpoint:
        return False
    if not _configured:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.instrumentation.psycopg import PsycopgInstrumentor
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        provider = TracerProvider(
            resource=Resource.create(
                {"service.name": "ada-llm", "deployment.environment.name": settings.env}
            )
        )
        exporter = OTLPSpanExporter(
            endpoint=settings.otlp_endpoint.rstrip("/") + "/v1/traces",
            headers=otlp_headers(settings),
        )
        provider.add_span_processor(BatchSpanProcessor(exporter))
        trace.set_tracer_provider(provider)
        PsycopgInstrumentor().instrument()
        _configured = True
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    FastAPIInstrumentor.instrument_app(app, excluded_urls="healthz,readyz,metrics")
    return True


@contextmanager
def span(name: str, **attributes: str | int | float | bool) -> Iterator[Span]:
    """A timed span. An exception marks it as failed and is raised again."""
    with _tracer.start_as_current_span(name, attributes=attributes) as current:
        try:
            yield current
        except Exception as exc:
            current.set_status(Status(StatusCode.ERROR, type(exc).__name__))
            raise


def start_span(name: str, **attributes: str | int | float | bool) -> Span:
    """A span the caller ends by hand. For code that yields while the span is open."""
    return _tracer.start_span(name, attributes=attributes)


def fail(target: Span, exc: Exception) -> None:
    target.set_status(Status(StatusCode.ERROR, type(exc).__name__))


def current_trace_id() -> str | None:
    context = trace.get_current_span().get_span_context()
    return format(context.trace_id, "032x") if context.is_valid else None
