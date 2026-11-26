"""Prometheus metrics. Scraped from /metrics.

Counters only go up (requests, tokens, cost). Histograms record a distribution
(latency), from which Prometheus computes percentiles such as p95.
"""

from prometheus_client import CollectorRegistry, Counter, Histogram, make_asgi_app

REGISTRY = CollectorRegistry()

CHAT_REQUESTS = Counter(
    "ada_chat_requests_total",
    "Chat turns by outcome: answered, refused, blocked, cached, error.",
    ["tenant", "model", "outcome"],
    registry=REGISTRY,
)
REFUSALS = Counter(
    "ada_refusals_total",
    "Refusals by reason: blocked_input, no_context, model_refused.",
    ["reason"],
    registry=REGISTRY,
)
CACHE = Counter(
    "ada_cache_requests_total", "Response cache lookups.", ["result"], registry=REGISTRY
)
TOKENS = Counter(
    "ada_tokens_total", "Tokens by model and direction.", ["model", "direction"], registry=REGISTRY
)
COST = Counter(
    "ada_cost_usd_total",
    "Model spend in US dollars, from token counts.",
    ["model"],
    registry=REGISTRY,
)
UNGROUNDED = Counter(
    "ada_ungrounded_answers_total",
    "Answers that failed the output checks.",
    ["model"],
    registry=REGISTRY,
)
STAGE_SECONDS = Histogram(
    "ada_stage_seconds",
    "Latency per pipeline stage: retrieval, first_token, generation, total.",
    ["stage"],
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 20, 40, 80, 160),
    registry=REGISTRY,
)
HTTP_SECONDS = Histogram(
    "ada_http_request_seconds",
    "HTTP request latency by route and status.",
    ["method", "route", "status"],
    buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120),
    registry=REGISTRY,
)


def metrics_app():
    return make_asgi_app(registry=REGISTRY)


def cost_usd(
    prices: dict[str, list[float]], model: str, input_tokens: int, output_tokens: int
) -> float:
    """Prices are USD per million tokens as [input, output]. Unknown models cost 0."""
    price_in, price_out = prices.get(model, [0.0, 0.0])
    return (input_tokens * price_in + output_tokens * price_out) / 1_000_000
