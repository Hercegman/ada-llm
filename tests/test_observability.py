import base64
import json

import pytest
import structlog
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from ada_llm.config import Settings
from ada_llm.main import create_app
from ada_llm.observability import metrics, tracing
from ada_llm.observability.logs import add_trace_ids, configure_logging, get_logger


def test_cost_from_token_counts():
    prices = {"api": [0.10, 0.50], "local": [0.0, 0.0]}
    assert metrics.cost_usd(prices, "api", 1_000_000, 1_000_000) == pytest.approx(0.60)
    assert metrics.cost_usd(prices, "api", 1500, 200) == pytest.approx(0.00025)
    assert metrics.cost_usd(prices, "local", 5000, 5000) == 0.0
    assert metrics.cost_usd(prices, "unknown", 5000, 5000) == 0.0


def test_log_lines_are_json_with_bound_context(capsys):
    configure_logging(json_output=True)
    structlog.contextvars.clear_contextvars()
    structlog.contextvars.bind_contextvars(request_id="req-1", tenant="series-demo")
    get_logger("test").info("chat_turn", outcome="answered", total_ms=12)
    line = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert line["event"] == "chat_turn"
    assert line["request_id"] == "req-1"
    assert line["tenant"] == "series-demo"
    assert line["level"] == "info"
    assert line["outcome"] == "answered"
    assert line["timestamp"].endswith("Z")
    structlog.contextvars.clear_contextvars()


def test_trace_ids_are_added_inside_a_span_only():
    assert "trace_id" not in add_trace_ids(None, "info", {})
    provider = TracerProvider()
    with provider.get_tracer("test").start_as_current_span("work"):
        event = add_trace_ids(None, "info", {})
    assert len(event["trace_id"]) == 32
    assert len(event["span_id"]) == 16


def test_spans_carry_genai_attributes():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("test")
    with tracer.start_as_current_span("request"):
        generation = tracer.start_span(
            "chat local",
            attributes={
                tracing.GEN_AI_OPERATION: "chat",
                tracing.GEN_AI_REQUEST_MODEL: "local",
            },
        )
        generation.set_attribute(tracing.GEN_AI_INPUT_TOKENS, 120)
        generation.set_attribute(tracing.GEN_AI_OUTPUT_TOKENS, 14)
        generation.end()
    finished = {span.name: span for span in exporter.get_finished_spans()}
    assert finished["chat local"].attributes["gen_ai.usage.input_tokens"] == 120
    assert finished["chat local"].attributes["gen_ai.request.model"] == "local"
    assert finished["chat local"].parent.span_id == finished["request"].context.span_id


def test_langfuse_otlp_headers():
    assert tracing.otlp_headers(Settings(_env_file=None)) == {}
    headers = tracing.otlp_headers(
        Settings(_env_file=None, langfuse_public_key="pk-test", langfuse_secret_key="sk-test")
    )
    assert base64.b64decode(headers["Authorization"].removeprefix("Basic ")) == b"pk-test:sk-test"
    assert headers["x-langfuse-ingestion-version"] == "4"


def test_tracing_stays_off_without_an_endpoint():
    assert tracing.configure_tracing(create_app(), Settings(_env_file=None)) is False
    assert tracing.current_trace_id() is None


def test_request_id_header_and_metrics_endpoint(capsys):
    client = TestClient(create_app())
    response = client.post("/v1/search", json={"tenant": "x", "query": ""})
    assert response.status_code == 422
    assert len(response.headers["x-request-id"]) == 32
    echoed = client.post(
        "/v1/search", json={"tenant": "x", "query": ""}, headers={"X-Request-ID": "abc-123"}
    )
    assert echoed.headers["x-request-id"] == "abc-123"
    unsafe = client.get("/healthz", headers={"X-Request-ID": "bad id\n"})
    assert unsafe.headers["x-request-id"] != "bad id\n"

    lines = [json.loads(line) for line in capsys.readouterr().out.strip().splitlines()]
    access = [line for line in lines if line["event"] == "http_request"]
    assert access[-1]["request_id"] == "abc-123"
    assert access[-1]["status"] == 422
    assert all(line["path"] != "/healthz" for line in access)

    scraped = client.get("/metrics/")
    assert scraped.status_code == 200
    assert 'ada_http_request_seconds_count{method="POST",route="/v1/search",status="422"}' in (
        scraped.text
    )
    assert "ada_stage_seconds" in scraped.text
