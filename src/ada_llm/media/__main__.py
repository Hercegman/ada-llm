"""CLI for media enrichment.

fetch    download media and reference subtitles listed in the sources file
run      run stages for one item or all, reusing cached results
status   last event of every stage per item
eval     ASR word error rate and translation chrF against human references
index    load enriched items into Postgres for a tenant (runs missing stages)
search   find scenes for a tenant
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

import psycopg

from ada_llm.chat.llm import GatewayModel
from ada_llm.config import Settings, get_settings
from ada_llm.ingest.store import ensure_tenant, find_tenant
from ada_llm.media.asr import WhisperTranscriber
from ada_llm.media.cache import ArtifactStore, RunLog
from ada_llm.media.fetch import fetch_source
from ada_llm.media.metrics import chrf, wer
from ada_llm.media.pipeline import LLM_STAGES, STAGES, MediaConfig, context_for, plan, run
from ada_llm.media.search_eval import first_relevant, load_gold, summarize
from ada_llm.media.sources import MediaSource, load_sources
from ada_llm.media.store import load_asset, search_scenes
from ada_llm.media.subtitles import parse_srt
from ada_llm.media.types import timecode
from ada_llm.retrieval.runtime import make_embedder


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m ada_llm.media",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--sources", help="sources TOML file (default ADA_MEDIA_SOURCES)")
    sub = parser.add_subparsers(dest="command", required=True)

    for name in ("fetch", "run", "status", "eval", "index"):
        cmd = sub.add_parser(name)
        cmd.add_argument("ids", nargs="*", help="item ids, default all")
        if name == "index":
            cmd.add_argument("--tenant", required=True, help="tenant slug, e.g. media-demo")
        if name in ("run", "index"):
            cmd.add_argument(
                "--until",
                action="append",
                choices=STAGES,
                help="target stage, repeatable (default: every stage)",
            )
            cmd.add_argument("--force", action="append", choices=STAGES, default=[])
            if name == "index":
                continue
            cmd.add_argument("--asr-model", help="override ADA_ASR_MODEL")
            cmd.add_argument("--llm-model", help="override ADA_MEDIA_LLM_MODEL")
    search = sub.add_parser("search")
    search.add_argument("--tenant", required=True)
    search.add_argument("--limit", type=int, default=5)
    search.add_argument("query")
    view = sub.add_parser("view", help="local page: player, subtitles, chapters, search")
    view.add_argument("--tenant", required=True)
    view.add_argument("--host", default="127.0.0.1")
    view.add_argument("--port", type=int, default=8765)
    gold = sub.add_parser("eval-search", help="score scene search on a gold set")
    gold.add_argument("--tenant", required=True)
    gold.add_argument("--gold", default="evals/gold/scenes.jsonl")
    gold.add_argument("--k", type=int, default=5)
    gold.add_argument("--misses", action="store_true", help="print the queries that missed")
    return parser


def _select(sources: list[MediaSource], ids: list[str]) -> list[MediaSource]:
    if not ids:
        return sources
    known = {s.id: s for s in sources}
    missing = [i for i in ids if i not in known]
    if missing:
        raise SystemExit(f"unknown ids: {', '.join(missing)}")
    return [known[i] for i in ids]


def _config(settings: Settings, args: argparse.Namespace) -> MediaConfig:
    return MediaConfig(
        asr_model=getattr(args, "asr_model", None) or settings.asr_model,
        asr_beam_size=settings.asr_beam_size,
        asr_vad=settings.asr_vad,
        llm_model=getattr(args, "llm_model", None) or settings.media_llm_model,
        translate_to=tuple(x.strip() for x in settings.media_translate_to.split(",") if x),
    )


def _transcriber(settings: Settings, config: MediaConfig):
    def build() -> WhisperTranscriber:
        return WhisperTranscriber(
            config.asr_model,
            threads=settings.asr_threads,
            beam_size=config.asr_beam_size,
            vad=config.asr_vad,
            cache_dir=settings.whisper_cache_dir,
        )

    return build


async def _run(settings: Settings, items: list[MediaSource], args: argparse.Namespace) -> int:
    root = Path(settings.media_dir)
    config = _config(settings, args)
    targets = args.until or list(STAGES)
    llm = None
    if set(plan(targets)) & LLM_STAGES:
        llm = GatewayModel(
            settings.gateway_url, settings.gateway_api_key, timeout_s=settings.chat_timeout_s
        )

    transcriber = _transcriber(settings, config)
    store, runs = ArtifactStore(root), RunLog(root)
    failed = 0
    for source in items:
        ctx = context_for(source, root, config, transcriber=transcriber, llm=llm)
        try:
            _, results = await run(ctx, store, runs, targets, force=tuple(args.force))
        except Exception as exc:  # one bad item must not stop the others
            print(f"{source.id}: FAILED {type(exc).__name__}: {exc}", file=sys.stderr)
            failed += 1
            continue
        for r in results:
            extra = {k: r.meta[k] for k in ("tokens_in", "tokens_out") if k in r.meta}
            print(f"{source.id}: {r.stage:<10} {r.status:<7} {r.seconds:>8.1f}s {extra or ''}")
    return 1 if failed else 0


INDEX_TARGETS = ["subtitles", "summary", "scenes"]


async def _index(settings: Settings, items: list[MediaSource], args: argparse.Namespace) -> int:
    root = Path(settings.media_dir)
    config = _config(settings, args)
    llm = GatewayModel(
        settings.gateway_url, settings.gateway_api_key, timeout_s=settings.chat_timeout_s
    )
    embedder = make_embedder(settings, settings.media_embedding_model)
    store, runs = ArtifactStore(root), RunLog(root)
    failed = 0
    async with await psycopg.AsyncConnection.connect(settings.database_url) as conn:
        tenant_id = await ensure_tenant(conn, args.tenant)
        await conn.commit()
        for source in items:
            ctx = context_for(
                source, root, config, transcriber=_transcriber(settings, config), llm=llm
            )
            try:
                data, results = await run(ctx, store, runs, INDEX_TARGETS)
                asset_id = await load_asset(
                    conn,
                    tenant_id,
                    source,
                    sha256=ctx.sha256,
                    data=data,
                    stage_keys={r.stage: r.key[:16] for r in results},
                    embedder=embedder,
                )
            except Exception as exc:  # one bad item must not stop the others
                print(f"{source.id}: FAILED {type(exc).__name__}: {exc}", file=sys.stderr)
                failed += 1
                continue
            print(f"{source.id}: asset {asset_id}, {len(data['scenes'])} scenes")
    return 1 if failed else 0


async def _search(settings: Settings, args: argparse.Namespace) -> int:
    embedder = make_embedder(settings, settings.media_embedding_model)
    async with await psycopg.AsyncConnection.connect(settings.database_url) as conn:
        tenant_id = await find_tenant(conn, args.tenant)
        if tenant_id is None:
            raise SystemExit(f"unknown tenant {args.tenant!r}")
        hits = await search_scenes(conn, tenant_id, args.query, embedder=embedder, top_k=args.limit)
    for hit in hits:
        span = f"{timecode(hit.start_s)}-{timecode(hit.end_s)}"
        body = hit.text.split("\n", 1)[-1]
        print(f"{hit.score:.4f}  {hit.title} [{span}]  {hit.chapter}\n        {body[:160]}")
    return 0


async def _eval_search(settings: Settings, args: argparse.Namespace) -> int:
    embedder = make_embedder(settings, settings.media_embedding_model)
    gold = load_gold(args.gold)
    ranks: dict[str, tuple[str, int | None]] = {}
    async with await psycopg.AsyncConnection.connect(settings.database_url) as conn:
        tenant_id = await find_tenant(conn, args.tenant)
        if tenant_id is None:
            raise SystemExit(f"unknown tenant {args.tenant!r}")
        for row in gold:
            hits = await search_scenes(conn, tenant_id, row.query, embedder=embedder, top_k=args.k)
            rank = first_relevant(row, [(h.source_id, h.start_s, h.end_s) for h in hits])
            ranks[row.id] = (row.type, rank)
            if args.misses and rank != 1:
                top = f"{hits[0].source_id} {timecode(hits[0].start_s)}" if hits else "nothing"
                print(f"{row.id} [{row.type}] rank={rank} {row.query!r} -> {top}")
    for name, scores in summarize(ranks, args.k).items():
        print(json.dumps({"group": name, **scores}))
    return 0


def _status(settings: Settings, items: list[MediaSource]) -> int:
    runs = RunLog(Path(settings.media_dir))
    for source in items:
        latest = runs.latest(source.id)
        print(source.id)
        for stage in STAGES:
            entry = latest.get(stage)
            if entry:
                detail = entry.get("error") or f"{entry.get('seconds', '')}s"
                print(f"  {stage:<10} {entry['status']:<8} {entry['at']}  {detail}")
            else:
                print(f"  {stage:<10} -")
    return 0


def _srt_text(path: Path) -> str:
    return " ".join(c.text for c in parse_srt(path.read_text("utf-8")))


def _eval(settings: Settings, items: list[MediaSource]) -> int:
    """Compare our outputs with human references, when the source has them.

    WER of our speech recognition against official subtitles or a reference text.
    chrF of our machine translated subtitles against human subtitles.
    """
    root = Path(settings.media_dir)
    rows = []
    for source in items:
        folder = root / source.id
        for language in sorted(set(source.subtitles) | set(source.transcripts)):
            text_ref = folder / f"transcript.{language}.txt"
            subs_ref = folder / f"subs.{language}.srt"
            ours_asr = folder / "out" / f"asr.{language}.srt"
            ours_mt = folder / "out" / f"mt.{language}.srt"
            reference = (
                text_ref.read_text("utf-8")
                if text_ref.exists()
                else _srt_text(subs_ref)
                if subs_ref.exists()
                else ""
            )
            if reference and ours_asr.exists():
                result = wer(reference, _srt_text(ours_asr))
                rows.append(
                    {
                        "id": source.id,
                        "metric": f"wer.{language}",
                        "value": result.wer,
                        "ref_words": result.ref_words,
                        "hyp_words": result.hyp_words,
                    }
                )
            if subs_ref.exists() and ours_mt.exists():
                score = chrf(_srt_text(subs_ref), _srt_text(ours_mt))
                rows.append({"id": source.id, "metric": f"chrf.{language}", "value": score})
    for row in rows:
        print(json.dumps({**row, "value": round(row["value"], 3)}, ensure_ascii=False))
    if not rows:
        print("nothing to compare: run the asr, subtitles and translate stages first")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    settings = get_settings()
    if args.command == "search":
        return asyncio.run(_search(settings, args))
    if args.command == "view":
        import uvicorn

        from ada_llm.media.viewer import build_app

        app = build_app(settings, args.tenant, _config(settings, args))
        print(f"open http://{args.host}:{args.port}")
        uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
        return 0
    if args.command == "eval-search":
        return asyncio.run(_eval_search(settings, args))
    items = _select(load_sources(args.sources or settings.media_sources), args.ids)
    if args.command == "fetch":
        for source in items:
            manifest = fetch_source(
                source, Path(settings.media_dir), user_agent=settings.media_user_agent
            )
            print(f"{source.id}: {manifest['bytes'] / 1e6:.0f} MB sha256 {manifest['sha256'][:12]}")
        return 0
    if args.command == "run":
        return asyncio.run(_run(settings, items, args))
    if args.command == "index":
        return asyncio.run(_index(settings, items, args))
    if args.command == "status":
        return _status(settings, items)
    return _eval(settings, items)


if __name__ == "__main__":
    sys.exit(main())
