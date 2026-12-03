"""A local page to watch enriched media: player, subtitles, chapters, summary
and scene search. For demos on one machine, not for production: it has no
authentication and serves files from the media directory.

    uv run python -m ada_llm.media view --tenant media-demo
"""

import re
from pathlib import Path
from typing import Any

import psycopg
from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from ada_llm.config import Settings
from ada_llm.ingest.store import find_tenant
from ada_llm.media.cache import ArtifactStore, RunLog
from ada_llm.media.fetch import media_path
from ada_llm.media.pipeline import MediaConfig, context_for, run
from ada_llm.media.sources import MediaSource, load_sources
from ada_llm.media.store import search_scenes
from ada_llm.media.subtitles import parse_srt, to_vtt
from ada_llm.retrieval.runtime import make_embedder

PAGE = Path(__file__).with_name("viewer.html")
# Browsers play H.264 in a QuickTime file when it is announced as MP4.
MEDIA_TYPES = {
    ".mov": "video/mp4",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".mp3": "audio/mpeg",
}
VIEW_TARGETS = ["subtitles", "translate", "summary", "captions", "scenes"]
FRAME = re.compile(r"kf_\d{8}\.jpg")


def _no_transcriber():
    raise RuntimeError("the viewer only reads finished results: run the pipeline first")


async def _item(source: MediaSource, root: Path, config: MediaConfig) -> dict[str, Any] | None:
    """Everything the page shows for one title, read from the stage cache."""
    try:
        ctx = context_for(
            source, root, config, transcriber=_no_transcriber, llm=None, log=lambda _: None
        )
        data, _ = await run(ctx, ArtifactStore(root), RunLog(root), VIEW_TARGETS)
    except Exception:  # not fetched or not processed yet: leave it out
        return None
    language = data["asr"]["language"]
    tracks = [{"kind": "asr", "lang": language, "label": f"{language} (speech recognition)"}]
    tracks += [
        {"kind": "mt", "lang": lang, "label": f"{lang} (machine translation)"}
        for lang in data["translate"]
    ]
    return {
        "id": source.id,
        "title": source.title,
        "language": language,
        "is_video": media_path(root, source).suffix != ".mp3",
        "duration_s": data["probe"]["duration_s"],
        "license": source.license,
        "attribution": source.attribution,
        "page_url": source.page_url,
        "summary": data["summary"].get("summary", ""),
        "keywords": data["summary"].get("keywords", []),
        "chapters": data["chapters"],
        "tracks": tracks,
        "shots": [
            {"t": c["t"], "file": c["file"], "caption": c.get(language) or c.get("hr", "")}
            for c in data["captions"]
        ],
    }


def build_app(settings: Settings, tenant: str, config: MediaConfig) -> Starlette:
    root = Path(settings.media_dir)
    sources = {s.id: s for s in load_sources(settings.media_sources)}
    embedder = make_embedder(settings, settings.media_embedding_model)

    def source_for(item_id: str) -> MediaSource:
        if item_id not in sources:
            raise HTTPException(404, "unknown item")
        return sources[item_id]

    async def page(_: Request) -> Response:
        return HTMLResponse(PAGE.read_text(encoding="utf-8"))

    async def items(_: Request) -> Response:
        rows = [await _item(s, root, config) for s in sources.values()]
        return JSONResponse([row for row in rows if row])

    async def media(request: Request) -> Response:
        path = media_path(root, source_for(request.path_params["item"]))
        if not path.exists():
            raise HTTPException(404, "not fetched")
        return FileResponse(
            path, media_type=MEDIA_TYPES.get(path.suffix, "application/octet-stream")
        )

    async def subtitles(request: Request) -> Response:
        source = source_for(request.path_params["item"])
        kind, lang = request.path_params["kind"], request.path_params["lang"]
        if kind not in ("asr", "mt") or not lang.isalpha():
            raise HTTPException(404, "unknown track")
        path = root / source.id / "out" / f"{kind}.{lang}.srt"
        if not path.exists():
            raise HTTPException(404, "no such track")
        vtt = to_vtt(parse_srt(path.read_text(encoding="utf-8")))
        return Response(vtt, media_type="text/vtt; charset=utf-8")

    async def frame(request: Request) -> Response:
        source = source_for(request.path_params["item"])
        name = request.path_params["file"]
        path = root / source.id / "keyframes" / name
        if not FRAME.fullmatch(name) or not path.exists():
            raise HTTPException(404, "no such frame")
        return FileResponse(path, media_type="image/jpeg")

    async def search(request: Request) -> Response:
        query = request.query_params.get("q", "").strip()[:300]
        if not query:
            return JSONResponse([])
        async with await psycopg.AsyncConnection.connect(settings.database_url) as conn:
            tenant_id = await find_tenant(conn, tenant)
            if tenant_id is None:
                raise HTTPException(404, f"unknown tenant {tenant!r}: run `index` first")
            hits = await search_scenes(conn, tenant_id, query, embedder=embedder, top_k=8)
        return JSONResponse(
            [
                {
                    "id": h.source_id,
                    "title": h.title,
                    "start": h.start_s,
                    "end": h.end_s,
                    "chapter": h.chapter,
                    "text": h.text.split("\n")[1] if "\n" in h.text else h.text,
                    "kind": h.kind,
                    "score": h.score,
                }
                for h in hits
            ]
        )

    return Starlette(
        routes=[
            Route("/", page),
            Route("/api/items", items),
            Route("/api/search", search),
            Route("/media/{item}", media),
            Route("/subs/{item}/{kind}.{lang}.vtt", subtitles),
            Route("/frames/{item}/{file}", frame),
        ]
    )
