"""Generation report: run gold questions through the whole chat pipeline and score the answers.

Scores are deterministic checks, so a run needs no judge model:

answered_rate        answerable questions that got an answer instead of a refusal
cites_expected_rate  of those answers, how many cite a row the gold set expects
grounded_rate        of those answers, how many pass the citation and support checks
refusal_accuracy     unanswerable questions that were correctly refused

Several configurations can run side by side for an offline A/B test: the same
questions, a different prompt version or model, one table.

Usage: python -m ada_llm.evals.generation [--prompts v1,v2] [--models local,api] [--strict]
"""

import argparse
import asyncio
import json
import random
import statistics
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path

import psycopg

from ada_llm.chat.cache import NoCache
from ada_llm.chat.llm import ChatModel, GatewayModel
from ada_llm.chat.service import ChatConfig, answer
from ada_llm.config import Settings, get_settings
from ada_llm.evals.metrics import percentile
from ada_llm.evals.retrieval import load_gold
from ada_llm.ingest.store import find_tenant
from ada_llm.observability.metrics import cost_usd
from ada_llm.retrieval.models import Embedder, Reranker
from ada_llm.retrieval.runtime import make_embedder, make_reranker, search_config

GATED = ("answered_rate", "cites_expected_rate", "grounded_rate", "refusal_accuracy")


@dataclass
class Case:
    id: str
    tenant: str
    question: str
    expected: list[str]  # empty means the catalogue cannot answer it


@dataclass
class Summary:
    model: str
    prompt: str
    answerable: int
    unanswerable: int
    answered_rate: float
    cites_expected_rate: float
    grounded_rate: float
    refusal_accuracy: float
    errors: int
    p50_s: float
    p95_s: float
    input_tokens: int
    output_tokens: int
    cost_usd: float


def load_cases(gold: Path, unanswerable: Path, per_tenant: int, seed: int) -> list[Case]:
    """A fixed sample: the same seed always picks the same questions."""
    picker = random.Random(seed)  # noqa: S311  (sampling, not security)
    by_tenant: dict[str, list[Case]] = {}
    for question in load_gold(gold):
        if question.type != "multi":
            case = Case(question.id, question.tenant, question.question, question.expected)
            by_tenant.setdefault(question.tenant, []).append(case)
    cases = [
        case
        for tenant in sorted(by_tenant)
        for case in picker.sample(by_tenant[tenant], min(per_tenant, len(by_tenant[tenant])))
    ]
    for line in unanswerable.read_text(encoding="utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            cases.append(Case(row["id"], row["tenant"], row["question"], []))
    return cases


def summarise(model: str, prompt: str, rows: list[dict], prices: dict) -> Summary:
    def rate(part: list, whole: list) -> float:
        return len(part) / len(whole) if whole else 0.0

    answerable = [row for row in rows if row["expected"]]
    unanswerable = [row for row in rows if not row["expected"]]
    answered = [row for row in answerable if row["done"] and not row["done"]["refused"]]
    cites = [
        row
        for row in answered
        if {c["source_id"] for c in row["done"]["citations"]} & set(row["expected"])
    ]
    grounded = [row for row in answered if row["done"]["grounded"] and not row["done"]["blocked"]]
    # A question that errored is left out of the rates and counted in `errors`.
    answerable = [row for row in answerable if row["done"]]
    unanswerable = [row for row in unanswerable if row["done"]]
    refused = [row for row in unanswerable if row["done"]["refused"]]
    seconds = [row["seconds"] for row in rows]
    tokens_in = sum(row["done"]["usage"]["input_tokens"] for row in rows if row["done"])
    tokens_out = sum(row["done"]["usage"]["output_tokens"] for row in rows if row["done"])
    return Summary(
        model,
        prompt,
        len(answerable),
        len(unanswerable),
        rate(answered, answerable),
        rate(cites, answered),
        rate(grounded, answered),
        rate(refused, unanswerable),
        sum(1 for row in rows if not row["done"]),
        statistics.median(seconds) if seconds else 0.0,
        percentile(seconds, 0.95),
        tokens_in,
        tokens_out,
        cost_usd(prices, model, tokens_in, tokens_out),
    )


async def run_config(
    cases: list[Case],
    *,
    settings: Settings,
    model: str,
    prompt: str,
    llm: ChatModel,
    embedder: Embedder,
    reranker: Reranker,
) -> list[dict]:
    async def connect() -> psycopg.AsyncConnection:
        return await psycopg.AsyncConnection.connect(settings.database_url)

    async with await connect() as conn:
        tenant_ids = {
            slug: await find_tenant(conn, slug) for slug in sorted({case.tenant for case in cases})
        }
    config = ChatConfig(
        model=model,
        prompt_version=prompt,
        top_k=settings.chat_top_k,
        max_context_tokens=settings.max_context_tokens,
        max_output_tokens=settings.max_output_tokens,
        max_sentences=settings.max_answer_sentences,
        min_rerank_score=settings.min_rerank_score,
    )
    rows: list[dict] = []
    for number, case in enumerate(cases, start=1):
        started = time.perf_counter()
        done, failure = None, ""
        async for event in answer(
            case.question,
            tenant_id=tenant_ids[case.tenant],
            tenant=case.tenant,
            connect=connect,
            embedder=embedder,
            reranker=reranker,
            llm=llm,
            cache=NoCache(),
            search_config=search_config(settings),
            config=config,
        ):
            if event.name == "done":
                done = event.data
            elif event.name == "error":
                failure = f" ({event.data.get('message', '')})"
        seconds = time.perf_counter() - started
        rows.append(
            {**asdict(case), "model": model, "prompt": prompt, "done": done, "seconds": seconds}
        )
        state = "error" if done is None else ("refused" if done["refused"] else "answered")
        print(
            f"  [{model} {prompt}] {number}/{len(cases)} {case.id}: "
            f"{state} {seconds:.0f}s{failure}",
            flush=True,
        )
    return rows


def failures(summary: Summary, thresholds: dict) -> list[str]:
    return [
        f"{name} {getattr(summary, name):.2f} is below {thresholds[name]:.2f}"
        for name in GATED
        if name in thresholds and getattr(summary, name) < thresholds[name]
    ]


def render(summaries: list[Summary], thresholds: dict) -> str:
    lines = [
        "# Generation report",
        "",
        f"- Questions per run: {summaries[0].answerable} answerable, "
        f"{summaries[0].unanswerable} unanswerable.",
        "- Scores are deterministic checks, not a judge model.",
        "",
        "| Model | Prompt | Answered | Cites expected | Grounded | Refusal accuracy "
        "| Errors | p50 s | p95 s | Tokens in | Tokens out | Cost USD | Gate |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for item in summaries:
        gate = "FAIL" if failures(item, thresholds) else "pass"
        lines.append(
            f"| {item.model} | {item.prompt} | {item.answered_rate:.2f} "
            f"| {item.cites_expected_rate:.2f} | {item.grounded_rate:.2f} "
            f"| {item.refusal_accuracy:.2f} | {item.errors} | {item.p50_s:.1f} | {item.p95_s:.1f} "
            f"| {item.input_tokens} | {item.output_tokens} | {item.cost_usd:.4f} | {gate} |"
        )
    lines.append("")
    for item in summaries:
        for problem in failures(item, thresholds):
            lines.append(f"- {item.model} {item.prompt}: {problem}")
    return "\n".join(lines) + "\n"


async def _run(args: argparse.Namespace) -> int:
    settings = get_settings()
    cases = load_cases(args.gold, args.unanswerable, args.per_tenant, args.seed)
    thresholds = json.loads(args.thresholds.read_text(encoding="utf-8"))
    embedder, reranker = make_embedder(settings), make_reranker(settings)
    llm = GatewayModel(
        settings.gateway_url,
        settings.gateway_api_key,
        timeout_s=settings.chat_timeout_s,
        temperature=0.0,
    )
    summaries: list[Summary] = []
    details: list[dict] = []
    for model in args.models.split(","):
        for prompt in args.prompts.split(","):
            rows = await run_config(
                cases,
                settings=settings,
                model=model.strip(),
                prompt=prompt.strip(),
                llm=llm,
                embedder=embedder,
                reranker=reranker,
            )
            details += rows
            summaries.append(summarise(model.strip(), prompt.strip(), rows, settings.model_prices))
    report = render(summaries, thresholds)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "generation_report.md").write_text(report, encoding="utf-8")
    (args.out / "generation_report.json").write_text(
        json.dumps({"summaries": [asdict(s) for s in summaries], "details": details}, indent=1),
        encoding="utf-8",
    )
    print(report)
    failed = any(failures(summary, thresholds) for summary in summaries)
    errored = sum(summary.errors for summary in summaries)
    if errored:
        print(f"{errored} questions errored. The run is incomplete.", file=sys.stderr)
    return 1 if (failed or errored) and args.strict else 0


def main(argv: list[str] | None = None) -> int:
    settings = get_settings()
    parser = argparse.ArgumentParser(prog="python -m ada_llm.evals.generation", description=__doc__)
    parser.add_argument("--gold", type=Path, default=Path("evals/gold/retrieval.jsonl"))
    parser.add_argument("--unanswerable", type=Path, default=Path("evals/gold/unanswerable.jsonl"))
    parser.add_argument("--thresholds", type=Path, default=Path("evals/thresholds.json"))
    parser.add_argument(
        "--per-tenant", type=int, default=10, help="answerable questions per tenant"
    )
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--models", default=settings.chat_model)
    parser.add_argument("--prompts", default=settings.prompt_version)
    parser.add_argument("--out", type=Path, default=Path("artifacts/generation"))
    parser.add_argument("--strict", action="store_true", help="exit 1 when a gate fails")
    return asyncio.run(_run(parser.parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main())
