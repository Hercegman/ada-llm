"""Build the training and test sets for Ada-mini by distillation.

Distillation: a stronger "teacher" model answers under the production prompt, and
its good answers become the lessons for the small "student" model. Each answer is
checked by the same output guardrail the service uses, so only grounded, correctly
cited answers are kept.

One example is built like this:
1. Pick a catalogue row. The teacher writes a question that the row answers.
2. Run the real search for that question, so the sources look like production:
   the right row among distractors.
3. The teacher answers with the production system prompt. Keep the example only
   if the answer is grounded and cites the picked row.
4. For a share of the questions the picked row is removed from the sources, and
   the target is the fixed refusal sentence. This teaches when not to answer.

Rows used by the retrieval gold set are never used here, and the split into train
and test is by row, so no row appears on both sides.

Usage: python -m ada_llm.finetune.dataset --items 1500 --teacher api
"""

import argparse
import asyncio
import hashlib
import json
import random
import sys
from collections import Counter
from pathlib import Path

import psycopg

from ada_llm.chat.guardrails import check_input, check_output
from ada_llm.chat.llm import ChatModel, GatewayModel, LLMError
from ada_llm.chat.prompts import CANARY, REFUSAL, load_prompt, user_message
from ada_llm.config import get_settings
from ada_llm.evals.retrieval import load_gold
from ada_llm.ingest.store import find_tenant
from ada_llm.retrieval.runtime import make_embedder, make_reranker, search_config
from ada_llm.retrieval.search import search

QUESTION_PROMPT = (
    "You write test questions for a film and series catalogue assistant. Read the "
    "catalogue entry and write ONE question a viewer might ask that this entry answers. "
    "Do not use the title. Refer to the plot, people or setting. Reply with the question only."
)


def in_test_split(group: str, test_share: float) -> bool:
    """Deterministic split by row: the same row always lands on the same side."""
    bucket = int(hashlib.sha256(group.encode()).hexdigest()[:8], 16) / 0xFFFFFFFF
    return bucket < test_share


async def complete(llm: ChatModel, model: str, messages: list[dict], max_tokens: int) -> str:
    parts = [delta.text async for delta in llm.stream(messages, model=model, max_tokens=max_tokens)]
    return "".join(parts).strip()


async def build(args: argparse.Namespace) -> int:
    settings = get_settings()
    picker = random.Random(args.seed)  # noqa: S311  (sampling, not security)
    held_out: dict[str, set[str]] = {}
    for question in load_gold(args.gold):
        held_out.setdefault(question.tenant, set()).update(question.expected)

    llm = GatewayModel(
        settings.gateway_url, settings.gateway_api_key, timeout_s=settings.chat_timeout_s
    )
    embedder, reranker = make_embedder(settings), make_reranker(settings)
    prompt = load_prompt("answer", settings.prompt_version)
    system = prompt.system(max_sentences=settings.max_answer_sentences)
    tenants = [name.strip() for name in args.tenants.split(",") if name.strip()]
    per_tenant = args.items // len(tenants)
    args.out.mkdir(parents=True, exist_ok=True)
    outcomes: Counter[str] = Counter()

    with (
        (args.out / "train.jsonl").open("w", encoding="utf-8") as train,
        (args.out / "test.jsonl").open("w", encoding="utf-8") as test,
    ):
        async with await psycopg.AsyncConnection.connect(settings.database_url) as conn:
            for tenant in tenants:
                tenant_id = await find_tenant(conn, tenant)
                if tenant_id is None:
                    print(f"No such tenant: {tenant}", file=sys.stderr)
                    return 2
                cur = await conn.execute(
                    "SELECT source_id, title, description FROM catalogue_items "
                    "WHERE tenant_id = %s ORDER BY source_id",
                    (tenant_id,),
                )
                rows = [r for r in await cur.fetchall() if r[0] not in held_out.get(tenant, set())]
                await conn.commit()
                for source_id, title, description in picker.sample(
                    rows, min(per_tenant, len(rows))
                ):
                    group = f"{tenant}:{source_id}"
                    entry = f"{title}\n{description[: args.entry_chars]}"
                    try:
                        question = await complete(
                            llm,
                            args.teacher,
                            [
                                {"role": "system", "content": QUESTION_PROMPT},
                                {"role": "user", "content": entry},
                            ],
                            80,
                        )
                        question = question.splitlines()[0].strip() if question else ""
                        if not question.endswith("?") or not check_input(question).allowed:
                            outcomes["bad_question"] += 1
                            continue
                        hits = await search(
                            conn,
                            tenant_id,
                            question,
                            embedder=embedder,
                            config=search_config(settings),
                            reranker=reranker,
                            top_k=settings.chat_top_k,
                        )
                        refuse = picker.random() < args.refusal_share
                        if refuse:
                            hits = [hit for hit in hits if hit.source_id != source_id]
                        elif all(hit.source_id != source_id for hit in hits):
                            outcomes["row_not_retrieved"] += 1
                            continue
                        if not hits:
                            outcomes["no_sources"] += 1
                            continue
                        user = user_message(question, hits)
                        if refuse:
                            target = REFUSAL
                        else:
                            target = await complete(
                                llm,
                                args.teacher,
                                [
                                    {"role": "system", "content": system},
                                    {"role": "user", "content": user},
                                ],
                                settings.max_output_tokens,
                            )
                            verdict = check_output(
                                target, [hit.text for hit in hits], refusal=REFUSAL, canary=CANARY
                            )
                            cited = {hits[n - 1].source_id for n in verdict.cited}
                            if verdict.refused or not verdict.grounded or source_id not in cited:
                                outcomes["answer_rejected"] += 1
                                continue
                    except LLMError as exc:
                        print(f"Teacher failed: {exc}", file=sys.stderr)
                        return 1
                    example = {
                        "messages": [
                            {"role": "system", "content": system.replace(CANARY, "ada-train")},
                            {"role": "user", "content": user},
                            {"role": "assistant", "content": target},
                        ],
                        "group": group,
                        "kind": "refusal" if refuse else "answer",
                    }
                    side = test if in_test_split(group, args.test_share) else train
                    side.write(json.dumps(example, ensure_ascii=False) + "\n")
                    side.flush()
                    outcomes["test" if side is test else "train"] += 1
                    outcomes["refusal" if refuse else "answer"] += 1
                    done = outcomes["train"] + outcomes["test"]
                    if done % 10 == 0:
                        print(f"  {done} examples kept", flush=True)
    print(f"Wrote {args.out}/train.jsonl and test.jsonl: {dict(outcomes)}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m ada_llm.finetune.dataset", description=__doc__)
    parser.add_argument("--tenants", default="series-demo,movies-demo")
    parser.add_argument("--items", type=int, default=1500, help="catalogue rows to try")
    parser.add_argument("--teacher", default="api", help="gateway model that writes the lessons")
    parser.add_argument("--refusal-share", type=float, default=0.2)
    parser.add_argument("--test-share", type=float, default=0.1)
    parser.add_argument("--entry-chars", type=int, default=1500)
    parser.add_argument("--seed", type=int, default=11)
    parser.add_argument("--gold", type=Path, default=Path("evals/gold/retrieval.jsonl"))
    parser.add_argument("--out", type=Path, default=Path("data/finetune"))
    return asyncio.run(build(parser.parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main())
